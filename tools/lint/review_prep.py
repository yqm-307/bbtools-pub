#!/usr/bin/env python3
"""Read-only diff-scoped C/C++ review pre-screen: bundle lint & optional clang-tidy clues by R-xxx."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

LINT_ROOT = Path(__file__).resolve().parent
PUB_ROOT = LINT_ROOT.parents[1]
TOOLKIT_ROOT = PUB_ROOT / 'third-party' / 'bbt-agent-toolkit'
CLANG_TIDY_TOOL = TOOLKIT_ROOT / 'tools' / 'clang-tidy' / 'clang_tidy_diff.py'
CLANG_TIDY_PRESET = TOOLKIT_ROOT / 'standards' / 'cpp' / 'clang-tidy.yaml'

sys.path.insert(0, str(LINT_ROOT / 'core'))
from configuration import load_config, validate  # noqa: E402
from cpp import EXTENSIONS, Source  # noqa: E402
from scan import Scan  # noqa: E402

HUNK_RE = re.compile(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@')

DEFAULT_RULES = (
    'coroutine-sugar',
    'await-in-non-async',
    'blocking-in-coroutine',
    'async-implementation-style',
    'nested-type-alias',
    'header-implementation',
    'type-role',
    'T101',
    'nested-struct-in-class',
    'T401',
)

RULE_TO_REVIEW = {
    'header-implementation': 'R-202',
    'type-role': 'R-205',
    'T101': 'R-205',
    'T401': 'R-206',
    'nested-type-alias': 'R-207',
    'nested-struct-in-class': 'R-208',
    'async-implementation-style': 'R-403',
    'await-in-non-async': 'R-408',
    'coroutine-sugar': 'R-409',
    'blocking-in-coroutine': 'R-409',
}

# Rules anchored on a type or function header whose finding remains relevant when any line
# inside that enclosing declaration was modified in the diff.
SPAN_RULES = {'type-role', 'T101', 'T401', 'nested-struct-in-class', 'header-implementation'}


class PrepError(RuntimeError):
    """Raised when CLI arguments, Git snapshots, or configuration are invalid."""


def _validate_ref(ref: str, label: str) -> str:
    if not ref or ref.startswith('-') or any(ch in ref for ch in ('\0', '\n', '\r')):
        raise PrepError(f'invalid git ref for {label}: {ref!r}')
    return ref


def _run_git_bytes(root: Path, args: list[str]) -> bytes:
    proc = subprocess.run(
        ['git', '-C', str(root), '-c', 'core.quotepath=false', *args],
        capture_output=True,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode('utf-8', errors='replace').strip() or f'exit {proc.returncode}'
        raise PrepError(f'git {" ".join(args)} failed: {err}')
    return proc.stdout


def _run_git(root: Path, args: list[str]) -> str:
    return _run_git_bytes(root, args).decode('utf-8', errors='replace')


def _unquote_git_path(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        inner = raw[1:-1]
        return bytes(inner, 'utf-8').decode('unicode_escape').encode('latin1').decode('utf-8')
    return raw


def parse_diff_added_lines(diff_text: str) -> tuple[dict[str, set[int]], set[str]]:
    """Parse unified -U0 diff into `({rel_path: added_1based_lines}, binary_paths)`."""
    result: dict[str, set[int]] = {}
    binary_paths: set[str] = set()
    current_path: str | None = None
    header_dst: str | None = None
    in_header = False
    for raw_line in diff_text.splitlines():
        line = raw_line.rstrip('\r\n')
        if line.startswith('diff --git '):
            current_path = None
            header_dst = None
            in_header = True
            # Best-effort parse destination path for binary files (no `+++ ` header).
            parts = line[len('diff --git '):]
            marker = ' b/'
            idx = parts.rfind(marker)
            if idx != -1:
                header_dst = _unquote_git_path(parts[idx + len(marker):])
            continue
        if in_header and line.startswith('Binary files ') and line.endswith(' differ'):
            if header_dst:
                binary_paths.add(header_dst)
            continue
        if in_header and line.startswith('+++ '):
            target_raw = line[4:]
            if target_raw.endswith('\t'):
                target_raw = target_raw[:-1]
            target = _unquote_git_path(target_raw)
            if target == '/dev/null':
                current_path = None
            elif target.startswith('b/'):
                current_path = target[2:]
            else:
                current_path = target
            continue
        if line.startswith('@@ '):
            in_header = False
            if current_path is None:
                continue
            match = HUNK_RE.match(line)
            if not match:
                continue
            start = int(match.group(1))
            count = int(match.group(2)) if match.group(2) is not None else 1
            if count <= 0:
                continue
            result.setdefault(current_path, set()).update(range(start, start + count))
    return result, binary_paths


def _parse_name_status_z(raw: bytes) -> list[tuple[str, str]]:
    """Parse `git diff --name-status -z --no-renames` into `[(status, path), ...]`."""
    tokens = raw.decode('utf-8', errors='replace').split('\0')
    pairs: list[tuple[str, str]] = []
    i = 0
    while i + 1 < len(tokens):
        status = tokens[i]
        path = tokens[i + 1]
        i += 2
        if status and path:
            pairs.append((status, path))
    return pairs


def _load_target_config(root: Path, config_path: str | None) -> dict:
    if config_path:
        path = Path(config_path)
        if not path.is_absolute():
            path = (Path.cwd() / path).resolve()
        if not path.is_file():
            raise PrepError(f'lint config not found: {path}')
        try:
            return load_config(path)
        except ValueError as exc:
            raise PrepError(str(exc)) from exc
    default_path = root / '.config' / 'lint.toml'
    if default_path.is_file():
        try:
            return load_config(default_path)
        except ValueError as exc:
            raise PrepError(str(exc)) from exc
    return validate({
        'schema_version': 2,
        'timeout_seconds': 60,
        'scan': {'rules': []},
        'commit': {'rules': []},
        'push': {'rules': []},
        'scope': {'exclude': []},
        'exclude': [],
        'rules': {},
    })


def _enclosing_decl_range(
    source: Source,
    rule: str,
    line_no: int,
    symbol: str,
    header_defs: dict[tuple[int, str], tuple[int, int]],
) -> tuple[int, int]:
    """Return `(start_line, end_line)` for declaration-level findings so edits inside trigger them."""
    if rule in ('type-role', 'T101', 'T401', 'nested-struct-in-class'):
        leaf = symbol.rsplit('::', 1)[-1] if symbol else ''
        exact = [
            (source.line(cls['start']), source.line(cls['end']))
            for cls in source.classes
            if source.line(cls['start']) == line_no and (not leaf or cls['name'] == leaf)
        ]
        if exact:
            return max(exact, key=lambda span: span[1] - span[0])
        fallback = [
            (source.line(cls['start']), source.line(cls['end']))
            for cls in source.classes
            if source.line(cls['start']) == line_no
        ]
        if fallback:
            return max(fallback, key=lambda span: span[1] - span[0])
    if rule == 'header-implementation':
        if (line_no, symbol) in header_defs:
            return header_defs[(line_no, symbol)]
        for (open_line, _), span in header_defs.items():
            if open_line == line_no:
                return span
    return line_no, line_no


def _run_optional_clang_tidy(
    *,
    root: Path,
    base_sha: str,
    head_sha: str,
    compile_db: str | None,
    tidy_config: str | None,
    excludes: list[str],
    allow_dirty: bool,
) -> tuple[list[dict], list[dict]]:
    if not compile_db:
        return [], [{
            'code': 'clang_tidy_not_run',
            'location': '',
            'message': '未传入 --compile-db，跳过差异级 clang-tidy（R-401 现代 C++17 检查由人工审查补足）',
        }]
    if not CLANG_TIDY_TOOL.is_file():
        return [], [{
            'code': 'clang_tidy_tool_missing',
            'location': str(CLANG_TIDY_TOOL),
            'message': '固定版 toolkit 缺少 tools/clang-tidy/clang_tidy_diff.py，跳过 clang-tidy',
        }]

    cmd = [
        sys.executable,
        '-IB',
        str(CLANG_TIDY_TOOL),
        '--root',
        str(root),
        '--compile-db',
        compile_db,
        '--base',
        base_sha,
        '--head',
        head_sha,
        '--format',
        'json',
        '--fail-on',
        'never',
    ]
    if allow_dirty:
        cmd.append('--allow-dirty')
    if tidy_config:
        cmd.extend(['--config-file', tidy_config])
    elif not (root / '.clang-tidy').is_file() and CLANG_TIDY_PRESET.is_file():
        cmd.extend(['--config-file', str(CLANG_TIDY_PRESET)])
    for pattern in excludes:
        cmd.extend(['--exclude', pattern])

    proc = subprocess.run(cmd, capture_output=True, text=True)
    findings: list[dict] = []
    gaps: list[dict] = []

    data: dict | None = None
    if proc.returncode in (0, 1, 2) and proc.stdout.strip():
        try:
            parsed = json.loads(proc.stdout)
            if isinstance(parsed, dict) and 'findings' in parsed:
                data = parsed
        except json.JSONDecodeError:
            data = None

    if data is None:
        detail = proc.stderr.strip() or proc.stdout.strip() or f'exit {proc.returncode}'
        gaps.append({
            'code': 'clang_tidy_failed',
            'location': compile_db,
            'message': f'clang-tidy 差异检查未完成（exit {proc.returncode}）：{detail[:300]}',
        })
        return findings, gaps

    for item in data.get('findings', []):
        check = item.get('check') or 'clang-tidy'
        findings.append({
            'review_rule': 'R-401',
            'rule': f'clang-tidy:{check}',
            'file': item['file'],
            'line': item['line'],
            'symbol': check,
            'message': item['message'],
            'source': 'clang-tidy',
        })
    for unc in data.get('uncovered', []):
        gaps.append({
            'code': 'clang_tidy_uncovered',
            'location': unc.get('file', ''),
            'message': f'clang-tidy 未覆盖（{unc.get("reason", "unknown")}）',
        })
    compile_errors = data.get('compile_errors', [])
    for ce in compile_errors:
        loc = f'{ce["file"]}:{ce["line"]}' if ce.get('file') else ''
        gaps.append({
            'code': 'clang_tidy_compile_error',
            'location': loc,
            'message': f'clang-tidy 编译错误：{ce.get("message", "")}',
        })
    tool_errors = data.get('tool_errors', [])
    for te in tool_errors:
        gaps.append({
            'code': 'clang_tidy_tool_error',
            'location': '',
            'message': te,
        })
    if proc.returncode == 2 and not compile_errors and not tool_errors:
        detail = proc.stderr.strip() or 'clang-tidy exited 2 without error details'
        gaps.append({
            'code': 'clang_tidy_failed',
            'location': compile_db,
            'message': f'clang-tidy 差异检查返回异常退出码 2：{detail[:300]}',
        })
    return findings, gaps


def _render_markdown(payload: dict) -> str:
    lines = [
        '# 变更审查候选预筛简报',
        '',
        f'- **唯一审查规则真源**：`{payload["review_rules_doc"]}`（以下机器候选仅作线索，须由独立审查者按对应 `R-xxx` 语义分诊）',
        f'- **审查范围**：`{payload["base"][:12]}..{payload["head"][:12]}`（涉及 {len(payload["changed_cxx_files"])} 个 C/C++ 文件）',
        f'- **汇总**：候选 **{payload["counts"]["findings"]}** 条，覆盖缺口 **{payload["counts"]["gaps"]}** 项',
        '',
    ]
    if payload['findings']:
        lines.append('## 按规则编号分组的候选线索')
        lines.append('')
        grouped: dict[str, list[dict]] = {}
        for item in payload['findings']:
            grouped.setdefault(item['review_rule'], []).append(item)
        for review_rule in sorted(grouped.keys()):
            lines.append(f'### {review_rule}')
            for item in grouped[review_rule]:
                sym = f' `{item["symbol"]}`' if item.get('symbol') else ''
                lines.append(f'- `{item["file"]}:{item["line"]}` [{item["rule"]}]{sym}：{item["message"]}')
            lines.append('')
    else:
        lines.append('## 候选线索')
        lines.append('')
        lines.append('本次变更范围内未命中机器候选线索（不等于无行为/设计风险，仍须按 `docs/review.md` 完成语义审查）。')
        lines.append('')

    lines.append('## 覆盖缺口与未检查项')
    lines.append('')
    if payload['gaps']:
        for gap in payload['gaps']:
            loc = f'（`{gap["location"]}`）' if gap.get('location') else ''
            lines.append(f'- `[{gap["code"]}]`{loc}：{gap["message"]}')
    else:
        lines.append('- 无工具级覆盖缺口。')
    return '\n'.join(lines) + '\n'


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Read-only diff-scoped C/C++ review pre-screen mapped to docs/review.md.'
    )
    parser.add_argument('--root', default='.', help='Target Git repository root (default: .)')
    parser.add_argument('--base', required=True, help='Base git revision')
    parser.add_argument('--head', required=True, help='Head git revision')
    parser.add_argument('--config', help='Optional lint.toml path (default: <root>/.config/lint.toml if present)')
    parser.add_argument(
        '--rules',
        help='Comma-separated C++ lint rule IDs (default: curated review candidate set)',
    )
    parser.add_argument(
        '--compile-db',
        help='Optional build directory or compile_commands.json to also run pinned toolkit clang-tidy diff',
    )
    parser.add_argument('--tidy-config', help='Optional .clang-tidy YAML config override')
    parser.add_argument(
        '--include-unchanged-lines',
        action='store_true',
        help='Keep findings on untouched lines within changed files (default: changed lines/declarations only)',
    )
    parser.add_argument(
        '--allow-dirty',
        action='store_true',
        help='Pass --allow-dirty to clang-tidy diff when inspecting against a non-clean worktree',
    )
    parser.add_argument('--format', choices=('markdown', 'json'), default='markdown')
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    try:
        toplevel = Path(_run_git(root, ['rev-parse', '--show-toplevel']).strip()).resolve()
        if root != toplevel:
            raise PrepError(f'--root ({root}) must be the Git repository root ({toplevel})')
        base_sha = _run_git(
            root, ['rev-parse', '--verify', '--end-of-options', f'{_validate_ref(args.base, "--base")}^{{commit}}']
        ).strip()
        head_sha = _run_git(
            root, ['rev-parse', '--verify', '--end-of-options', f'{_validate_ref(args.head, "--head")}^{{commit}}']
        ).strip()
        cfg = _load_target_config(root, args.config)

        rules = (
            [r.strip() for r in args.rules.split(',') if r.strip()]
            if args.rules
            else list(DEFAULT_RULES)
        )
        scan = Scan(root, cfg, rules)
        rule_checks = [(r, fn, opts) for r, fn, opts in scan.checks if r != 'T000']
        header_def_fn = None
        for r, fn, _ in rule_checks:
            if r == 'header-implementation':
                header_def_fn = getattr(sys.modules.get(fn.__module__), 'definitions', None)
                break

        diff_text = _run_git(
            root,
            [
                '-c', 'diff.noprefix=false',
                '-c', 'diff.mnemonicPrefix=false',
                'diff',
                '--no-ext-diff',
                '--no-textconv',
                '--no-renames',
                '--inter-hunk-context=0',
                '--src-prefix=a/',
                '--dst-prefix=b/',
                '-U0',
                '--no-color',
                base_sha,
                head_sha,
            ],
        )
        added_map, binary_paths = parse_diff_added_lines(diff_text)
        name_status_raw = _run_git_bytes(
            root,
            ['diff', '--name-status', '-z', '--no-renames', base_sha, head_sha],
        )
        non_deleted_paths = {
            path for status, path in _parse_name_status_z(name_status_raw)
            if not status.startswith('D')
        }
        entries = _run_git(root, ['ls-tree', '-r', '-z', head_sha]).split('\0')
        modes: dict[str, str] = {}
        for entry in entries:
            if entry:
                header, path = entry.split('\t', 1)
                modes[path] = header.split()[0]

        changed_cxx: list[str] = []
        findings: list[dict] = []
        gaps: list[dict] = []
        candidate_paths = sorted(set(added_map.keys()) | non_deleted_paths)

        for path in candidate_paths:
            if Path(path).suffix not in EXTENSIONS or not scan.included(path):
                continue
            changed_cxx.append(path)
            if modes.get(path) == '120000':
                gaps.append({
                    'code': 'symlink_not_followed',
                    'location': path,
                    'message': '符号链接源文件未跟随检查',
                })
                continue
            raw_blob = _run_git_bytes(root, ['show', f'{head_sha}:{path}'])
            if path in binary_paths or b'\x00' in raw_blob:
                gaps.append({
                    'code': 'binary_source_skipped',
                    'location': path,
                    'message': '二进制或含 NUL 字节的 C/C++ 文件未做词法检查',
                })
                continue
            added_lines = added_map.get(path, set())
            if not added_lines and not args.include_unchanged_lines:
                continue
            try:
                blob = raw_blob.decode('utf-8')
            except UnicodeDecodeError as exc:
                gaps.append({
                    'code': 'non_utf8_source',
                    'location': path,
                    'message': f'源码不是合法 UTF-8，跳过词法检查：{exc}',
                })
                continue
            source = Source(path, blob, lambda p: p.as_posix() in modes)
            if not source.valid or source.has_lexical_error:
                detail = '; '.join(msg for _, msg, _ in source.issues) or '词法解析失败'
                gaps.append({
                    'code': 'lexical_parse_failed',
                    'location': path,
                    'message': detail,
                })
                continue
            if source.issues:
                reasons = '；'.join(dict.fromkeys(msg for _, msg, _ in source.issues))
                gaps.append({
                    'code': 'lexical_partial_coverage',
                    'location': path,
                    'message': f'词法覆盖不完整（{len(source.issues)} 处：{reasons}），相关候选需人工复核',
                })
            header_defs: dict[tuple[int, str], tuple[int, int]] = {}
            if callable(header_def_fn):
                for start, opening, end, sym, _ in header_def_fn(source):
                    header_defs[(source.line(opening), sym)] = (source.line(start), source.line(end))
            for rule, fn, opts in rule_checks:
                span_fn = getattr(sys.modules.get(fn.__module__), 'check_spans', None)
                if callable(span_fn):
                    entries_iter = (
                        (start_ln, end_ln, msg, sym)
                        for start_ln, end_ln, msg, sym in span_fn(source, opts)
                    )
                else:
                    entries_iter = (
                        (line_no, None, msg, sym)
                        for line_no, msg, sym in fn(source, opts)
                    )
                for line_no, explicit_end, message, symbol in entries_iter:
                    if not args.include_unchanged_lines:
                        if explicit_end is not None:
                            if not any(line_no <= ln <= explicit_end for ln in added_lines):
                                continue
                        elif rule in SPAN_RULES:
                            s_line, e_line = _enclosing_decl_range(source, rule, line_no, symbol, header_defs)
                            if not any(s_line <= ln <= e_line for ln in added_lines):
                                continue
                        elif line_no not in added_lines:
                            continue
                    before = len(scan.rows)
                    scan.emit(path, line_no, rule, message, symbol)
                    if len(scan.rows) > before:
                        findings.append({
                            'review_rule': RULE_TO_REVIEW.get(rule, 'R-000'),
                            'rule': rule,
                            'file': path,
                            'line': line_no,
                            'symbol': symbol,
                            'message': message,
                            'source': 'pub-lint',
                        })

        if changed_cxx:
            tidy_findings, tidy_gaps = _run_optional_clang_tidy(
                root=root,
                base_sha=base_sha,
                head_sha=head_sha,
                compile_db=args.compile_db,
                tidy_config=args.tidy_config,
                excludes=cfg['scope']['exclude'],
                allow_dirty=args.allow_dirty,
            )
            findings.extend(tidy_findings)
            gaps.extend(tidy_gaps)
    except (PrepError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2

    findings.sort(key=lambda x: (x['review_rule'], x['file'], x['line'], x['rule']))
    payload = {
        'schema_version': 1,
        'review_rules_doc': 'docs/review.md',
        'root': str(root),
        'base': base_sha,
        'head': head_sha,
        'changed_cxx_files': changed_cxx,
        'rules': rules,
        'findings': findings,
        'gaps': gaps,
        'counts': {
            'changed_cxx_files': len(changed_cxx),
            'findings': len(findings),
            'gaps': len(gaps),
        },
    }
    if args.format == 'json':
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(_render_markdown(payload), end='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
