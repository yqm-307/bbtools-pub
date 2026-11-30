"""从 gitfault 共变分析生成 co-change 规则的稳定导出（数据生产者适配器）。

用法：python3 tools/lint/gen_co_change.py [--repo PATH] [--top N] [-o OUTPUT]
需先安装 gitfault（pip install gitfault，MIT）。co-change 规则只消费导出的稳定 schema，
不运行时依赖 gitfault——换 code-maat 或自研 miner 时，只要产出同一 schema 即可。

导出 schema：{"schema_version": 1, "pairs": [{"a", "b", "shared", "degree"}]}，degree∈[0,1]。
"""
import argparse
import json
import subprocess
import sys


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--repo', default='.', help='目标仓库路径')
    ap.add_argument('--top', type=int, default=500, help='最多导出共变对数')
    ap.add_argument('--min-shared', type=int, default=4, help='最少同改次数')
    ap.add_argument('--min-revs', type=int, default=5, help='每文件最少修订数')
    ap.add_argument('-o', '--output', default='.config/co-change.json')
    args = ap.parse_args()
    p = subprocess.run(['gitfault', 'coupling', '--json', '--top', str(args.top),
                        '--min-shared', str(args.min_shared), '--min-revs', str(args.min_revs),
                        '-C', args.repo], capture_output=True, text=True)
    if p.returncode != 0:
        sys.exit(f'gitfault failed: {p.stderr.strip() or p.returncode}')
    raw = json.loads(p.stdout)
    pairs = [{'a': x['a'], 'b': x['b'], 'shared': x['shared'], 'degree': x['degree']} for x in raw]
    with open(args.output, 'w', encoding='utf-8') as fh:
        json.dump({'schema_version': 1, 'pairs': pairs}, fh, ensure_ascii=False, indent=2)
    print(f'wrote {len(pairs)} pairs -> {args.output}')


if __name__ == '__main__':
    main()