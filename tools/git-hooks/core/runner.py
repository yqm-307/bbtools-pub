"""Local Git hook execution: explicit order, isolated rules, fail closed."""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tomllib

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME.parent / 'lint/core'))
import registry
from configuration import BLOCKING, CONFIG as LINT_CONFIG, load_config, validate

META_KEYS = registry.META_KEYS
CONFIG = '.config/bbt-git-hooks.toml'
DEFAULTS = {
    'schema_version': 1,
    'commit': {'rules': ['whitespace', 'format', 'comment-form', 'template-layout']},
    'push': {'rules': ['review-ticket', 'llm-review', 'format', 'secrets']},
    'scope': {'exclude': []},
    'timeout_seconds': 60,
    'format': {'binary': 'clang-format'},
}


RULES = HOME.parent / 'lint/rules'
REPORT_CODE = re.compile(r'E-[A-Z0-9]+(-[A-Z0-9]+)*')


class HookError(Exception):
    pass


class RuleFail(Exception):
    """A rule violation: becomes the standard report (exit 1), unlike HookError (tool error, exit 2)."""

    def __init__(self, code, problems, fix=None):
        super().__init__(code)
        self.code, self.problems, self.fix = code, problems, fix


def git(*args, check=True):
    p = subprocess.run(['git', *args], capture_output=True, text=True, timeout=30)
    if check and p.returncode:
        raise HookError(p.stderr.strip() or f'git {args} failed ({p.returncode})')
    return p


def config():
    root = Path(git('rev-parse', '--show-toplevel').stdout.strip())
    result = copy.deepcopy(DEFAULTS)
    path = root / CONFIG
    unified = root / LINT_CONFIG
    if unified.exists() and path.exists():
        raise HookError(f'keep one configuration: {LINT_CONFIG} or {CONFIG}, not both')
    if unified.exists() or (path.exists() and tomllib.loads(path.read_text()).get('schema_version') == 2):
        result = load_config(unified if unified.exists() else path)
        os.chdir(root)
        return result
    if path.exists():
        def merge(dst, src):
            for key, value in src.items():
                if key not in dst or type(value) is not type(dst[key]):
                    raise HookError(f'{CONFIG}: unknown key or invalid type: {key}')
                if isinstance(value, dict):
                    merge(dst[key], value)
                else:
                    dst[key] = value
        merge(result, tomllib.loads(path.read_text()))
    if result['schema_version'] != 1 or result['timeout_seconds'] <= 0:
        raise HookError('invalid schema_version or timeout_seconds')
    for stage in ('commit', 'push'):
        rules = result[stage]['rules']
        if any(not isinstance(r, str) or not re.fullmatch(r'[a-z][a-z0-9-]*', r) for r in rules):
            raise HookError(f'{stage}: invalid rule ID')
        if len(set(rules)) != len(rules):
            raise HookError(f'{stage}: duplicate rule ID')
    if any(not isinstance(p, str) for p in result['scope']['exclude']):
        raise HookError('scope.exclude must contain strings')
    os.chdir(root)
    result['schema_version'] = 2
    return validate(result)


def load_meta(stage, rule):
    meta = registry.load_meta(rule)
    if meta['interface'] == 'git-push' and stage != 'push':
        raise HookError(f'{rule}: requires push context')
    return meta


def parse_report(rule, text, jev=False):
    """jev 规则的报告可多带 errors[]（未判定的条目）；problems 与 errors 至少一个非空。"""
    try:
        rep = json.loads(text)
    except ValueError:
        rep = None
    keys = {'code', 'problems', 'fix', 'errors'} if jev else {'code', 'problems', 'fix'}
    errors = rep.get('errors', []) if isinstance(rep, dict) else None
    ok = (isinstance(rep, dict) and {'code', 'problems'} <= set(rep) <= keys
          and isinstance(rep['code'], str) and REPORT_CODE.fullmatch(rep['code'])
          and isinstance(rep['problems'], list) and isinstance(errors, list)
          and (rep['problems'] or errors)
          and all(isinstance(x, str) and x for x in rep['problems'] + errors)
          and isinstance(rep.get('fix', ''), str))
    if not ok:
        raise HookError(f'{rule}: exited 1 without a valid report on stdout '
                        '(one JSON object: code "E-...", problems[], optional fix)')
    return rep


def jev_outcome(rule, name, level, code, out, err):
    """jev 规则只告警：发现按 level 打印；超时、崩溃、坏报告和未判定条目都记成 error，不阻塞。"""
    if err:
        sys.stderr.write(err)
    if code == 0:
        return []
    if code != 1:
        detail = (err or '').strip().splitlines()
        reason = 'timeout' if code is None else f'exit {code}'
        errors = [f'{reason}: {detail[-1]}' if detail else reason]
    else:
        try:
            rep = parse_report(rule, out, jev=True)
        except HookError as exc:
            rep = {'problems': [], 'errors': [str(exc)]}
        errors = rep.get('errors', [])
        if rep['problems'] and level == 'warn':
            print(f'WARN {rule}  [{rep["code"]}]  {name}', file=sys.stderr)
            for problem in rep['problems']:
                print(f'  问题：{problem}', file=sys.stderr)
        elif rep['problems']:
            print(f'NOTE {rule}  [{rep["code"]}]  {name}: {len(rep["problems"])} 条候选', file=sys.stderr)
    for error in errors:
        print(f'ERROR {rule}（jev，未阻塞）：{error}', file=sys.stderr)
    return errors


def render(rule, meta, rep, passed, skipped, pending):
    lines = [f'FAIL {rule}  [{rep["code"]}]  {meta["name"]} ({meta["kind"]})']
    lines += [f'  问题：{x}' for x in rep['problems']]
    lines.append(f'  怎么办：{rep.get("fix") or meta["fix"]}')
    lines.append(f'  规范（pub 仓库）：{meta["docs"]}')
    summary = f'  已通过：{", ".join(passed) or "无"}    未通过：{rule} ({meta["kind"]})    未运行：{", ".join(pending) or "无"}'
    if skipped:
        summary += f'    已跳过：{", ".join(skipped)}'
    lines.append(summary)
    return '\n'.join(lines)


def skip_rules(values, known):
    tokens = {t for value in values for t in re.split(r'[,\s]+', value) if t}
    unknown = tokens - set(known) - {'all'}
    if unknown:
        raise HookError(f'unknown skip rules: {sorted(unknown)}')
    return set(known) if 'all' in tokens else tokens


def message_skips(path):
    values = []
    for line in Path(path).read_text().splitlines():
        if line.startswith('#') and '>8' in line:
            break
        if line.startswith('--skip-rules'):
            match = re.fullmatch(r'--skip-rules\s+(.+)', line)
            if not match:
                raise HookError('expected --skip-rules rule-name[,rule-name]')
            values.append(match[1])
    return values


def level_of(cfg, rule):
    return cfg['rules'].get(rule, {}).get('level', 'fatal')


def execute(stage, cfg, skipped, context):
    """jev 出错汇总放在 finally：fatal 提前返回、退出 2、HookError 时也要打印。"""
    jev_errors = []
    try:
        return run_rules(stage, cfg, skipped, context, jev_errors)
    finally:
        if jev_errors:
            print(f'Jev 规则出错 {len(jev_errors)} 条（未阻塞，已逐条打印）：'
                  + ', '.join(dict.fromkeys(rule for rule, _ in jev_errors)), file=sys.stderr)


def run_rules(stage, cfg, skipped, context, jev_errors):
    rules = cfg[stage]['rules']
    passed, skip_list, failures = [], [], []
    for i, rule in enumerate(rules):
        if rule in skipped:
            print(f'SKIP {rule}', file=sys.stderr)
            skip_list.append(rule)
            continue
        script = RULES / rule / 'main.py'
        if not script.is_file():
            raise HookError(f'{rule}: missing script {script}')
        meta = load_meta(stage, rule)
        command = [sys.executable, '-I', str(script)]
        if meta.get('hook_interface', meta['interface']) == 'cpp':
            command = [sys.executable, '-I', str(HOME.parent / 'lint/core/hook.py'), rule]
        level = level_of(cfg, rule)
        jev = meta['kind'] == 'jev'
        failed = advisory = False
        # Kill the rule process group on timeout, including formatter children.
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE if jev else None, text=True, start_new_session=True) as p:
            try:
                out, err = p.communicate(json.dumps(context), timeout=cfg['timeout_seconds'])
                code = p.returncode
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.communicate()
                if not jev:
                    raise HookError(f'{rule}: timeout; remaining rules not run') from None
                out, err, code = '', f'killed after {cfg["timeout_seconds"]}s\n', None
            if jev:
                errors = jev_outcome(rule, meta['name'], level, code, out, err)
                jev_errors += [(rule, e) for e in errors]
                if code == 0:
                    print(f'PASS {rule}', file=sys.stderr)
                    passed.append(rule)
                continue
            if p.returncode == 1:
                rep = parse_report(rule, out)
                if level in BLOCKING:
                    failed = True
                    failures.append((rule, meta, rep))
                    if level == 'fatal':
                        pending = [r for r in rules[i + 1:] if r not in skipped]
                        print(render(rule, meta, rep, passed, skip_list, pending), file=sys.stderr)
                        return 1
                    print(f'FAIL {rule}  [{rep["code"]}]  {meta["name"]} (error, 继续执行其余规则)', file=sys.stderr)
                elif level == 'warn':
                    advisory = True
                    print(f'WARN {rule}  [{rep["code"]}]  {meta["name"]}', file=sys.stderr)
                    for problem in rep['problems']:
                        print(f'  问题：{problem}', file=sys.stderr)
                else:  # notice: 一行简注，不逐条展开
                    advisory = True
                    print(f'NOTE {rule}  [{rep["code"]}]  {meta["name"]}: {len(rep["problems"])} 条候选', file=sys.stderr)
            if p.returncode not in (0, 1):
                print(f'ERROR {rule}: remaining rules not run', file=sys.stderr)
                return 2
        if failed or advisory:
            continue
        print(f'PASS {rule}', file=sys.stderr)
        passed.append(rule)
    if failures:
        print('未通过的阻断规则：' + ', '.join(rule for rule, _, _ in failures), file=sys.stderr)
        for rule, meta, rep in failures:
            print(f'FAIL {rule}  [{rep["code"]}]  {meta["name"]} ({meta["kind"]})', file=sys.stderr)
            for problem in rep['problems']:
                print(f'  问题：{problem}', file=sys.stderr)
            print(f'  怎么办：{rep.get("fix") or meta["fix"]}', file=sys.stderr)
        return 1
    return 0


def snapshot(cfg):
    """Freeze the actual index, including the temporary index used by commit --only."""
    tree = git('write-tree').stdout.strip()
    head = git('rev-parse', '--verify', 'HEAD', check=False)
    base = head.stdout.strip() if head.returncode == 0 else git('hash-object', '-t', 'tree', '/dev/null').stdout.strip()
    # Compare against HEAD, not intersected merge parents: incoming changes are checked too.
    return {'config': cfg, 'tree': tree, 'base': base}


def push_updates(text):
    updates = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) != 4:
            raise HookError('malformed pre-push input')
        local_ref, oid, remote_ref, old = fields
        if not all(re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', x) for x in (oid, old)):
            raise HookError('invalid push object ID')
        updates.append({'ref': local_ref, 'oid': oid, 'remote_ref': remote_ref, 'old': old})
    return updates


def entry(stage):
    parser = argparse.ArgumentParser()
    parser.add_argument('--skip-rules', action='append', default=[], metavar='RULE[,RULE]')
    if stage == 'commit':
        parser.add_argument('message_file', nargs='?')
    else:
        parser.add_argument('remote', nargs='?')
        parser.add_argument('url', nargs='?')
    args = parser.parse_args()
    cfg = config()
    values = args.skip_rules
    if stage == 'commit' and args.message_file:
        values += message_skips(args.message_file)
    skipped = skip_rules(values, cfg[stage]['rules'])
    if cfg['enforce_blocks']:
        mandatory = sorted(r for r in skipped if level_of(cfg, r) in BLOCKING)
        if mandatory:
            raise HookError(f'mandatory rules cannot be skipped: {", ".join(mandatory)}')
    context = snapshot(cfg) if stage == 'commit' else {
        'config': cfg, 'updates': push_updates(sys.stdin.read()),
        'remote': args.remote, 'remote_url': args.url}
    return execute(stage, cfg, skipped, context)


def guarded(call):
    try:
        return call()
    except RuleFail as exc:
        return report(exc.code, exc.problems, exc.fix)
    except (HookError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2


def rule_input():
    return json.load(sys.stdin)


def report(code, problems, fix=None, errors=None):
    """Emit the standard failure report on stdout; the runner renders it. Returns the rule exit code."""
    if not problems and not errors:
        return 0
    body = {'code': code, 'problems': problems}
    if fix:
        body['fix'] = fix
    if errors:
        body['errors'] = errors
    print(json.dumps(body, ensure_ascii=False))
    return 1
