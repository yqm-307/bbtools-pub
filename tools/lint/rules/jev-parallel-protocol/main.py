"""同协议平行实现（kind = jev，只告警）。

候选（机械）：本次改动涉及的类，与仓内另一文件的类共用 ≥ min_shared 个非通用方法名，且互不继承。
判定（Jev）：两边的协议卡片按正反两种顺序各问一次「二者是什么关系」，取 reimplements 概率的
较小值 s；s ≥ warn_pct% 告警，review_pct% ≤ s < warn_pct% 标为待人工，其余不报。
问法与阈值来自 calibration/ 的校准集；改问法、卡片字段，或 Jev 升级后，先重跑 calibration/calibrate.py。
Jev 不可用、超时、答复不合法、超出 max_pairs 或时间预算的对记为 errors，由 hook 收集，不阻塞。
边界：方法名都改掉的重写拿不到候选；类按头文件识别，宏和模板可能漏抽。
"""
import concurrent.futures as cf
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / 'git-hooks/core'))
sys.path.insert(0, str(HERE.parents[1] / 'core'))
sys.path.insert(0, str(HERE))
from runner import git, guarded, report, rule_input  # noqa: E402
from staged import contexts, files  # noqa: E402
from configuration import rule_options, rule_timeout  # noqa: E402
from cpp import EXTENSIONS  # noqa: E402
from registry import load_meta  # noqa: E402
import jev  # noqa: E402
import protocol  # noqa: E402

RULE = 'jev-parallel-protocol'
WORKERS = 4
# 给 hook 收尾留的余量：超出预算的对记 error，而不是让 runner 杀进程
MARGIN_SECONDS = 5


def judge(tree, pair, opts, deadline, audit):
    """一对候选的 s 值；Jev 出任何问题都抛 JevError。"""
    _, a, b = pair
    ca, cb = tree.card(a), tree.card(b)
    scores = []
    for tag, x, y in (('ab', ca, cb), ('ba', cb, ca)):
        remaining = int(deadline - time.monotonic())
        if remaining < 2:
            raise jev.JevError('out of time budget')
        answers = jev.ask({'type_a': x, 'type_b': y}, {protocol.QUESTION_ID: protocol.QUESTION},
                          min(opts['call_timeout'], remaining), audit, f'{RULE}|{a}~{b}|{tag}')
        p = protocol.reimplements(answers[protocol.QUESTION_ID])
        if p is None:
            raise jev.JevError('answer has no reimplements probability')
        scores.append(p)
    return min(scores)


def describe(tree, pair, s, opts):
    shared, a, b = pair
    ca, cb = tree.classes[a], tree.classes[b]
    where = f'{ca["path"]}:{ca["line"]}: {ca["name"]} 与 {cb["path"]} 的 {cb["name"]}'
    names = ', '.join(shared[:8]) + (' …' if len(shared) > 8 else '')
    if s * 100 >= opts['warn_pct']:
        return f'{where} 疑似把同一协议写了两遍（Jev s={s:.2f}；共用 {names}）'
    return f'{where} 是否重写同一协议需人工判断（Jev s={s:.2f}；共用 {names}）'


def check():
    started = time.monotonic()
    ctx = rule_input()
    audit = Path(git('rev-parse', '--path-format=absolute', '--git-common-dir').stdout.strip()) / 'bbt-lint/jev.jsonl'
    problems, errors = [], []
    for change in contexts(ctx):
        cfg = change['config']
        opts = rule_options(cfg, RULE, load_meta(RULE))
        if not opts['review_pct'] <= opts['warn_pct'] <= 100:
            raise ValueError(f'{RULE}: need review_pct <= warn_pct <= 100')
        touched = {p.rsplit('.', 1)[0] for p in files(change) if Path(p).suffix in EXTENSIONS}
        if not touched:
            continue
        tree = protocol.Tree(protocol.read_tree(change['tree'], cfg['scope']['exclude']))
        pairs = tree.candidates(touched, opts['min_shared'])
        if len(pairs) > opts['max_pairs']:
            skipped = ', '.join(f'{a.split(":")[1]}~{b.split(":")[1]}' for _, a, b in pairs[opts['max_pairs']:])
            errors.append(f'未判定 {len(pairs) - opts["max_pairs"]} 对（超过 max_pairs）：{skipped}')
            pairs = pairs[:opts['max_pairs']]
        deadline = started + rule_timeout(cfg, RULE) - MARGIN_SECONDS
        with cf.ThreadPoolExecutor(WORKERS) as pool:
            futures = {pool.submit(judge, tree, pair, opts, deadline, audit): pair for pair in pairs}
            for future in cf.as_completed(futures):
                pair = futures[future]
                try:
                    s = future.result()
                except jev.JevError as exc:
                    _, a, b = pair
                    errors.append(f'{a.split(":")[1]}~{b.split(":")[1]} 未判定：Jev {exc}')
                    continue
                if s * 100 >= opts['review_pct']:
                    problems.append(describe(tree, pair, s, opts))
    return report('E-JEV-PARALLEL-PROTOCOL', sorted(dict.fromkeys(problems)), errors=errors)


if __name__ == '__main__':
    sys.exit(guarded(check))
