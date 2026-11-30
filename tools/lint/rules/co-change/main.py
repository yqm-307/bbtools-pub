"""共变关联提示（git-change 规则，启发式 warn/notice 级）。

读仓库的耦合导出（.config/co-change.json，由 gitfault 等工具从 git 历史挖出的共变对），
对本次改动的文件 A，若存在强共变伙伴 B 且本次未改 B，提示 review 检查 B 是否需同步。
规则本身纯 stdlib，只消费稳定 schema 的导出，不运行时依赖产导出的工具（gitfault 可换）。

导出 schema：{"schema_version": 1, "pairs": [{"a", "b", "shared", "degree"}]}，degree∈[0,1]。
白名单：scope.exclude 同时作用于改动文件与伙伴（被排除的路径不建议检查）。
声明边界：共变是历史统计启发式——新文件无历史则无候选；mega-commit 噪声由产导出工具排除；
阈值（min_degree 百分比 / min_shared 次数）过滤弱关联。固定 warn/notice，不阻断。
"""
import fnmatch
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'git-hooks/core'))
from runner import guarded, rule_input, report, git  # noqa: E402
from staged import files, contexts  # noqa: E402

EXPORT_PATH = '.config/co-change.json'


def _read_export(tree):
    p = git('show', f'{tree}:{EXPORT_PATH}', check=False)
    if p.returncode != 0:
        return None
    try:
        data = json.loads(p.stdout)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get('schema_version') != 1:
        return None
    pairs = data.get('pairs')
    return pairs if isinstance(pairs, list) else None


def _adjacency(pairs, min_degree, min_shared):
    adj = {}
    for p in pairs:
        if not isinstance(p, dict):
            continue
        a, b, shared, degree = p.get('a'), p.get('b'), p.get('shared'), p.get('degree')
        if not (isinstance(a, str) and isinstance(b, str)):
            continue
        if isinstance(shared, bool) or not isinstance(shared, int) or shared < 0:
            continue
        if (isinstance(degree, bool) or not isinstance(degree, (int, float))
                or not math.isfinite(degree) or not 0 <= degree <= 1):
            continue  # degree 须为 [0,1] 有限实数，拒 NaN/Inf/布尔/越界
        if shared < min_shared or degree * 100 < min_degree:
            continue
        adj.setdefault(a, []).append((b, degree, shared))
        adj.setdefault(b, []).append((a, degree, shared))
    return adj


def check():
    problems = []
    for ctx in contexts(rule_input()):
        cfg = ctx['config']
        opts = cfg['rules'].get('co-change', {}).get('options', {})
        min_degree = opts.get('min_degree', 50)
        min_shared = opts.get('min_shared', 4)
        pairs = _read_export(ctx['tree'])
        if not pairs:
            continue
        adj = _adjacency(pairs, min_degree, min_shared)
        changed = set(files(ctx))
        if len(changed) > opts.get('max_changed', 20):
            continue  # mega-commit（整仓格式/批量导入）跳过，避免假关联噪声
        excludes = cfg['scope']['exclude']  # scope.exclude 同样作用于伙伴：被排除的路径不建议检查
        for a in sorted(changed):
            for b, degree, shared in sorted(adj.get(a, []), key=lambda x: -x[1]):
                if b in changed:
                    continue  # 本次已改，无需提示
                if any(fnmatch.fnmatchcase(b, pat) for pat in excludes):
                    continue  # 伙伴级白名单（scope.exclude）
                problems.append(
                    f'{a}: 与 {b} 历史共变 {degree * 100:.0f}%（{shared} 次同改），'
                    f'本次未改 {b}，review 建议检查是否需同步')
    return report('E-CO-CHANGE', problems)


if __name__ == '__main__':
    sys.exit(guarded(check))