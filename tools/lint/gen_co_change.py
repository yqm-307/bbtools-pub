"""生成 co-change 规则消费的稳定共变导出（数据生产者适配器）。

用法：
  python3 tools/lint/gen_co_change.py [--repo PATH] [--backend auto|gitfault|git] \
    [--top N] [--min-shared N] [--min-revs N] [-o OUTPUT]

后端说明：
- gitfault：调用外部 gitfault（MIT）生成共变对。
- git：纯 Python 标准库调用本地 git log 统计历史共变（默认跳过 merge、超过
  --max-files-per-commit 的大提交以及 R100 纯重命名条目；degree 采用
  对称 Dice 系数 2 * shared / (revs[a] + revs[b]) ∈ [0, 1]）。
- auto（默认）：优先使用 PATH 中的 gitfault，缺失时自动回退到纯标准库 git 后端。

导出 schema：{"schema_version": 1, "pairs": [{"a", "b", "shared", "degree"}]}，degree∈[0,1]。
"""

from __future__ import annotations

import argparse
from collections import Counter
from itertools import combinations
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

COMMIT_MARKER = b"\x1e"


def _clean_git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_REPLACE_OBJECTS="1",
    )
    return env


def _run_git(repo: Path, *args: str) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        env=_clean_git_env(),
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(err or f"git {args[0]} exited {proc.returncode}")
    return proc.stdout


def _repo_root(repo: Path) -> Path:
    if not repo.is_dir():
        raise RuntimeError(f"repository path does not exist: {repo}")
    out = _run_git(repo, "rev-parse", "--show-toplevel")
    return Path(out.decode("utf-8", errors="replace").strip())


def _decode_path(raw: bytes) -> str | None:
    """Decode a Git path strictly as UTF-8; return None for non-UTF-8 paths."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _tracked_files_at_head(repo_root: Path) -> set[str]:
    out = _run_git(repo_root, "ls-tree", "-r", "--full-tree", "--name-only", "-z", "HEAD")
    tracked: set[str] = set()
    for chunk in out.split(b"\x00"):
        if not chunk:
            continue
        decoded = _decode_path(chunk)
        if decoded is not None:
            tracked.add(decoded)
    return tracked


def _parse_name_status_z(raw: bytes) -> list[list[tuple[str, tuple[str | None, ...]]]]:
    """Parse ``git log --no-merges -M --name-status -z --format=%x1e`` into commit entry lists."""
    commits: list[list[tuple[str, tuple[str | None, ...]]]] = []
    tokens = raw.split(b"\x00")
    i = 0
    n = len(tokens)
    current: list[tuple[str, tuple[str | None, ...]]] | None = None

    while i < n:
        tok = tokens[i]
        if not tok:
            i += 1
            continue
        stripped = tok.lstrip(b"\r\n")
        if stripped.startswith(COMMIT_MARKER):
            if current is not None:
                commits.append(current)
            current = []
            rest = stripped[1:].lstrip(b"\r\n")
            if not rest:
                i += 1
                continue
            status_bytes = rest
        else:
            status_bytes = stripped

        if current is None:
            current = []

        status = status_bytes.decode("ascii", errors="replace")
        if not status:
            i += 1
            continue
        code = status[0]
        if code in ("R", "C"):
            if i + 2 >= n:
                break
            old_path = _decode_path(tokens[i + 1])
            new_path = _decode_path(tokens[i + 2])
            current.append((status, (old_path, new_path)))
            i += 3
        else:
            if i + 1 >= n:
                break
            path = _decode_path(tokens[i + 1])
            current.append((status, (path,)))
            i += 2

    if current is not None:
        commits.append(current)
    return commits


def mine_with_git(
    repo: Path,
    *,
    top: int,
    min_shared: int,
    min_revs: int,
    max_files_per_commit: int,
    max_commits: int,
    include_deleted: bool,
) -> list[dict]:
    repo_root = _repo_root(repo)
    # Verify repository has at least one commit on HEAD
    _run_git(repo_root, "rev-parse", "--verify", "HEAD^{commit}")

    tracked = None if include_deleted else _tracked_files_at_head(repo_root)

    log_args = [
        "log",
        "--no-merges",
        "--no-show-signature",
        "--no-relative",
        "--no-ext-diff",
        "--no-textconv",
        "-M",
        "--name-status",
        "-z",
        "--format=%x1e",
    ]
    if max_commits > 0:
        log_args.insert(1, f"-n{max_commits}")
    raw = _run_git(repo_root, *log_args)
    commits = _parse_name_status_z(raw)

    revs: Counter[str] = Counter()
    shared: Counter[tuple[str, str]] = Counter()

    for entries in commits:
        if not entries:
            continue
        if max_files_per_commit > 0 and len(entries) > max_files_per_commit:
            continue  # 跳过大提交（整仓格式化/批量迁移）

        touched: set[str] = set()
        for status, paths in entries:
            if status in ("R100", "C100"):
                continue  # 过滤纯重命名与纯复制噪声
            path = paths[-1]  # 对 R<100>/C<100> 计新路径，不制造旧名与新名的假共变
            if path is None:
                continue  # 跳过无法编码为合法 UTF-8 JSON 的路径
            if tracked is not None and path not in tracked:
                continue
            touched.add(path)

        if not touched:
            continue
        for path in touched:
            revs[path] += 1
        if len(touched) >= 2:
            for a, b in combinations(sorted(touched), 2):
                shared[(a, b)] += 1

    pairs: list[dict] = []
    for (a, b), count in shared.items():
        if count < min_shared:
            continue
        if revs[a] < min_revs or revs[b] < min_revs:
            continue
        degree = round((2.0 * count) / (revs[a] + revs[b]), 4)
        degree = min(1.0, max(0.0, degree))
        pairs.append({"a": a, "b": b, "shared": count, "degree": degree})

    pairs.sort(key=lambda item: (-item["degree"], -item["shared"], item["a"], item["b"]))
    return pairs[:top]


def mine_with_gitfault(repo: Path, *, top: int, min_shared: int, min_revs: int) -> list[dict]:
    if shutil.which("gitfault") is None:
        raise RuntimeError("gitfault not found on PATH; use --backend git or install gitfault")
    repo_root = _repo_root(repo)
    proc = subprocess.run(
        [
            "gitfault",
            "coupling",
            "--json",
            "--top",
            str(top),
            "--min-shared",
            str(min_shared),
            "--min-revs",
            str(min_revs),
            "-C",
            str(repo_root),
        ],
        capture_output=True,
        text=True,
        env=_clean_git_env(),
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"gitfault failed: {proc.stderr.strip() or proc.returncode}")
    try:
        raw = json.loads(proc.stdout)
        if not isinstance(raw, list):
            raise TypeError("expected JSON list")
        return [
            {"a": x["a"], "b": x["b"], "shared": x["shared"], "degree": x["degree"]}
            for x in raw
        ]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise RuntimeError(f"gitfault returned malformed JSON: {exc}") from exc


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", default=".", help="目标仓库路径（仓根或仓内子目录）")
    ap.add_argument(
        "--backend",
        choices=("auto", "gitfault", "git"),
        default="auto",
        help="共变统计后端：auto 优先 gitfault，缺失时回退纯标准库 git（默认：auto）",
    )
    ap.add_argument("--top", type=int, default=500, help="最多导出共变对数（>= 1）")
    ap.add_argument("--min-shared", type=int, default=4, help="最少同改次数（>= 1）")
    ap.add_argument("--min-revs", type=int, default=5, help="每文件最少修订数（>= 1）")
    ap.add_argument(
        "--max-files-per-commit",
        type=int,
        default=20,
        help="git 后端跳过的单提交最大文件数（防 mega-commit 噪声，0 表示不限，默认 20）",
    )
    ap.add_argument(
        "--max-commits",
        type=int,
        default=0,
        help="git 后端最多回溯提交数（0 表示不限，默认 0）",
    )
    ap.add_argument(
        "--include-deleted",
        action="store_true",
        help="git 后端保留 HEAD 中已删除文件的历史共变对（默认只输出当前仍跟踪的文件）",
    )
    ap.add_argument("-o", "--output", default=".config/co-change.json", help="导出 JSON 路径")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.top < 1 or args.min_shared < 1 or args.min_revs < 1 or args.max_files_per_commit < 0 or args.max_commits < 0:
        print("gen_co_change: invalid numeric threshold", file=sys.stderr)
        return 2

    repo = Path(args.repo)
    chosen = args.backend
    if chosen == "auto":
        chosen = "gitfault" if shutil.which("gitfault") is not None else "git"

    try:
        if chosen == "gitfault":
            pairs = mine_with_gitfault(
                repo,
                top=args.top,
                min_shared=args.min_shared,
                min_revs=args.min_revs,
            )
        else:
            pairs = mine_with_git(
                repo,
                top=args.top,
                min_shared=args.min_shared,
                min_revs=args.min_revs,
                max_files_per_commit=args.max_files_per_commit,
                max_commits=args.max_commits,
                include_deleted=args.include_deleted,
            )
    except RuntimeError as exc:
        print(f"gen_co_change: {exc}", file=sys.stderr)
        return 1

    out_path = Path(args.output)
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps({"schema_version": 1, "pairs": pairs}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        print(f"gen_co_change: failed to write {out_path}: {exc}", file=sys.stderr)
        return 1

    print(f"wrote {len(pairs)} pairs ({chosen}) -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
