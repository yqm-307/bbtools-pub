"""用规则线上的同一问法回放校准集，复核 meta.toml 的 warn_pct / review_pct（需要真实 Jev）。

    python3 -I calibrate.py [--cases cases.jsonl] [--out results.jsonl]

每个样本按正反两种顺序各问一次，取 reimplements 概率的较小值 s（与 main.py 相同）。
结果逐条追加到 --out，已有答复的请求跳过，网关抖动后重跑即可续上；要整套重来先删掉 --out。
判读：真实「不是」的最高分要低于 review_pct，真实重复的最低分要高于 warn_pct，
阈值附近不能有真实样本；派生样本只看稳健性，不据此调阈值。
"""
import argparse
import concurrent.futures as cf
import json
from pathlib import Path
import sys
import time
import tomllib

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / 'core'))
sys.path.insert(0, str(HERE.parent))
import jev  # noqa: E402
import protocol  # noqa: E402

WORKERS = 4
TIMEOUT = 30
SCAN = [x / 10 for x in range(1, 10)]


def ask(case, order):
    x, y = (case['a'], case['b']) if order == 'ab' else (case['b'], case['a'])
    state, questions = {'type_a': x, 'type_b': y}, {protocol.QUESTION_ID: protocol.QUESTION}
    started = time.monotonic()
    try:
        try:
            answers = jev.ask(state, questions, TIMEOUT)
        except jev.JevError:  # 网关偶发 503，重试一次
            time.sleep(3)
            answers = jev.ask(state, questions, TIMEOUT)
    except jev.JevError as exc:
        return {'error': str(exc)}
    p = protocol.reimplements(answers[protocol.QUESTION_ID])
    return {'p': p, 'ms': int((time.monotonic() - started) * 1000)} if p is not None else {'error': 'no p'}


def group(case):
    return f'{case["kind"]}:{case["label"]}'


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--cases', type=Path, default=HERE / 'cases.jsonl')
    parser.add_argument('--out', type=Path, default=HERE / 'results.jsonl')
    args = parser.parse_args()
    cases = [json.loads(line) for line in args.cases.read_text().splitlines()]
    done = {}
    if args.out.exists():
        for line in args.out.read_text().splitlines():
            row = json.loads(line)
            if 'p' in row:
                done[(row['id'], row['order'])] = row['p']
    jobs = [(c, o) for c in cases for o in ('ab', 'ba') if (c['id'], o) not in done]
    print(f'cases={len(cases)} requests={len(jobs)}', flush=True)
    errors = 0
    with cf.ThreadPoolExecutor(WORKERS) as pool, open(args.out, 'a', encoding='utf-8') as out:
        futures = {pool.submit(ask, c, o): (c, o) for c, o in jobs}
        for future in cf.as_completed(futures):
            case, order = futures[future]
            row = {'id': case['id'], 'group': group(case), 'order': order, **future.result()}
            out.write(json.dumps(row, ensure_ascii=False) + '\n')
            out.flush()
            if 'p' in row:
                done[(case['id'], order)] = row['p']
            else:
                errors += 1
    print(f'errors={errors}')

    options = tomllib.loads((HERE.parent / 'meta.toml').read_text())['options']
    warn, review = options['warn_pct'] / 100, options['review_pct'] / 100
    scores = {}
    for case in cases:
        if (case['id'], 'ab') in done and (case['id'], 'ba') in done:
            s = min(done[(case['id'], 'ab')], done[(case['id'], 'ba')])
            scores.setdefault(group(case), []).append((s, case['id']))
    print(f'\ngroup            n    min   max   >=warn({warn})  >=review({review})')
    for name, rows in sorted(scores.items()):
        values = [s for s, _ in rows]
        print(f'{name:15} {len(rows):3}  {min(values):.2f}  {max(values):.2f}  '
              f'{sum(s >= warn for s in values):3}  {sum(s >= review for s in values):3}')
    print('\nT    ' + '  '.join(f'{name:>12}' for name in sorted(scores)))
    for t in SCAN:
        print(f'{t:.1f}  ' + '  '.join(f'{sum(s >= t for s, _ in rows):>5}/{len(rows):<6}'
                                     for _, rows in sorted(scores.items())))
    print('\n真实样本中 s >= review 的（逐条人工核对标注）：')
    for name, rows in sorted(scores.items()):
        if name.startswith('real:'):
            for s, case_id in sorted(rows, reverse=True):
                if s >= review:
                    print(f'  {s:.2f}  {name}  {case_id}')
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())
