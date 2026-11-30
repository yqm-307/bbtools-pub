"""从真实仓的固定提交重建校准集 cases.jsonl：真实候选对（人工标注）+ 由真实类派生的对照样本。

    python3 -I build_cases.py --snap co-442=<bbtools-coroutine>@e85241b ... [--out cases.jsonl]

真实候选与规则同口径（protocol.Tree.candidates，min_shared=3，全部类都算「改动涉及」）。
派生样本只测稳健性（改名、删方法的拷贝为正例，只转调的包装为反例），阈值以真实样本为准。
标注表 DUP/GRAY 之外的真实候选一律标 not；新增候选先人工复核再提交。
"""
import argparse
import copy
from fnmatch import fnmatchcase
import json
from pathlib import Path, PurePosixPath
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import protocol  # noqa: E402

DUP = {frozenset({'CoPollEvent', 'WaitNode'})}
GRAY = {frozenset({'CoMutex', 'CoRWMutex'}), frozenset({'CoCond', 'CoMutex'}), frozenset({'CoCond', 'CoRWMutex'}),
        frozenset({'Buffer', 'EventRingBuffer'}), frozenset({'MongoDbResource', 'RedisNetResource'})}
# infra 各客户端各写一份关闭状态机，是否该收编有争议
GRAY_SHARED = {'_BeginClose', '_WaitReleased'}
# 只在这些快照里保留同名对的多个版本（WaitNode 随提交漂移）
KEEP_DRIFT = {'WaitNode'}
VERB = {'Trigger': 'Fire', 'Regist': 'Arm', 'UnRegist': 'Disarm', 'CommitPark': 'Park', 'Notify': 'Wake',
        'Wait': 'Block', 'Read': 'Pull', 'Write': 'Push', 'Lock': 'Acquire', 'UnLock': 'Release',
        'Consume': 'Take', 'Reserve': 'Prepare', 'Is': 'Check', 'Try': 'Attempt', 'Begin': 'Start',
        'Add': 'Put', 'Remove': 'Drop'}


def label(a, b, shared):
    names = frozenset({a['type'], b['type']})
    if names in DUP:
        return 'dup'
    if names in GRAY or GRAY_SHARED <= set(shared):
        return 'gray'
    return 'not'


def rename(name, rng, p):
    if rng.random() >= p:
        return name
    lead, core = ('_', name[1:]) if name.startswith('_') else ('', name)
    for verb, new in VERB.items():
        if core.startswith(verb):
            return lead + new + core[len(verb):]
    return lead + 'Do' + core


def drifted_copy(card, new_type, rng, keep, rename_p, phase_rename, doc):
    out = copy.deepcopy(card)
    out.update(type=new_type, file=card['file'].rsplit('/', 1)[0] + f'/{new_type}.hpp', doc=doc)
    kept = [m for m in card['methods'] if rng.random() < keep] or card['methods'][:3]
    mapping = {m: rename(m, rng, rename_p) for m in kept}
    pmap = {p: (f'ST_{p[:4]}' if phase_rename else p) for p in card['phase_enum']}
    dropped = set(rng.sample(card['phase_enum'], k=min(1, len(card['phase_enum']))))
    out['methods'] = sorted(mapping.values())
    out['phase_enum'] = [pmap[p] for p in card['phase_enum'] if p not in dropped]
    out['method_facts'] = {mapping[m]: {'phases': [pmap[p] for p in f['phases'] if p not in dropped],
                                        'calls': [c.replace(card['type'], new_type) for c in f['calls']]}
                           for m, f in card['method_facts'].items() if m in mapping}
    return out


def forwarding_wrapper(card, new_type, rng):
    kept = [m for m in card['methods'] if rng.random() < 0.8] or card['methods'][:3]
    return {'type': new_type, 'file': card['file'].rsplit('/', 1)[0] + f'/{new_type}.hpp', 'doc': '',
            'methods': sorted(kept), 'phase_enum': [],
            'method_facts': {m: {'phases': [], 'calls': [f'm_impl->{m}']} for m in kept}}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--snap', action='append', required=True, metavar='NAME=REPO@REV')
    parser.add_argument('--include', default='bbt/' + '*', help='只收这些路径（fnmatch）')
    parser.add_argument('--exclude', action='append', default=['*/lockfree/*'])
    parser.add_argument('--bases', type=int, default=10, help='派生样本的基类个数')
    parser.add_argument('--out', type=Path, default=Path(__file__).resolve().parent / 'cases.jsonl')
    args = parser.parse_args()

    cases, seen, pool = [], set(), []
    for spec in args.snap:
        name, rest = spec.split('=', 1)
        repo, rev = rest.rsplit('@', 1)
        texts = {p: t for p, t in protocol.read_tree(rev, args.exclude, cwd=repo).items()
                 if fnmatchcase(p, args.include)}
        tree = protocol.Tree(texts)
        touched = {k.split(':', 1)[0].rsplit('.', 1)[0] for k in tree.classes}
        for shared, a, b in tree.candidates(touched, 3):
            pair = frozenset((a, b))
            if pair in seen and not any(k.endswith(':' + n) for k in pair for n in KEEP_DRIFT):
                continue
            seen.add(pair)
            ka, kb = sorted(pair)
            ca, cb = tree.card(ka), tree.card(kb)
            # 同名类不少（infra 有多个 Client），id 带上所在目录
            tag = '~'.join(f'{PurePosixPath(c["file"]).parent.name}/{c["type"]}' for c in (ca, cb))
            cases.append({'id': f'real/{name}/{tag}', 'kind': 'real',
                          'label': label(ca, cb, shared), 'source': f'{name}@{rev}', 'shared': shared,
                          'a': ca, 'b': cb})
        for key in tree.classes:
            card = tree.card(key)
            if card['type'] in {'CoPollEvent', 'WaitNode'} or len(card['method_facts']) < 5:
                continue
            richness = sum(len(f['calls']) + 3 * len(f['phases']) for f in card['method_facts'].values())
            pool.append((-richness, card['file'], card))

    pool.sort(key=lambda x: x[:2])
    bases, modules, names = [], set(), set()
    for _, path, card in pool:
        module = '/'.join(path.split('/')[:3])
        if card['type'] in names or (module in modules and len(bases) >= args.bases // 2):
            continue
        bases.append(card)
        modules.add(module)
        names.add(card['type'])
        if len(bases) == args.bases:
            break
    rng = random.Random(20261130)
    for card in bases:
        t = card['type']
        first = card['doc'].split('。')[0].replace(t, t + '2')
        for kind, lab, other in (
                ('syn-light', 'dup', drifted_copy(card, t + 'Lite', rng, 0.8, 0.2, False, first)),
                ('syn-heavy', 'dup', drifted_copy(card, 'Fast' + t, rng, 0.6, 0.6, True, '')),
                ('syn-wrapper', 'not', forwarding_wrapper(card, t + 'Handle', rng))):
            cases.append({'id': f'{kind}/{t}', 'kind': kind, 'label': lab, 'source': 'derived',
                          'shared': sorted(set(card['methods']) & set(other['methods'])), 'a': card, 'b': other})

    ids = [case['id'] for case in cases]
    if len(set(ids)) != len(ids):
        sys.exit(f'duplicate case ids: {sorted({i for i in ids if ids.count(i) > 1})}')
    with open(args.out, 'w', encoding='utf-8') as f:
        for case in cases:
            f.write(json.dumps(case, ensure_ascii=False, sort_keys=True) + '\n')
    counts = {}
    for case in cases:
        counts[f'{case["kind"]}:{case["label"]}'] = counts.get(f'{case["kind"]}:{case["label"]}', 0) + 1
    print(json.dumps(counts, ensure_ascii=False, sort_keys=True))
    print('bases:', ', '.join(c['type'] for c in bases))


if __name__ == '__main__':
    main()
