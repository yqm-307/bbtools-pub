"""jev 规则与 jev-parallel-protocol 的真实 Git 回归；Jev 用 PATH 上的假 CLI 替身，不联网。

kind = jev 的约定：只允许 warn/notice；Jev 不可用、超时、崩溃、坏报告都打印 ERROR 并在结尾汇总，
hook 仍按其余规则决定退出码。规则只对改动涉及、与另一文件共用 ≥3 个方法名且互不继承的类问 Jev。
"""
import json
import shutil
import sys
import unittest

from _support import GitCase, config_text

RULE = 'jev-parallel-protocol'
FAKE_JEV = '''#!{python}
import json, os, sys, time
req = json.load(sys.stdin)
a, b = req['state']['type_a']['type'], req['state']['type_b']['type']
with open(os.environ['FAKE_JEV_LOG'], 'a') as f:
    f.write(json.dumps([a, b]) + '\\n')
mode = os.environ.get('FAKE_JEV_MODE', 'ok')
if mode == 'down':
    print(json.dumps({{'error': 'http_503'}}))
    sys.exit(2)
if mode == 'slow':
    time.sleep(30)
table = json.loads(os.environ.get('FAKE_JEV_P', '{{}}'))
p = table.get(a + '~' + b, table.get('*', 0.0))
print(json.dumps({{'answers': {{'relation': {{'type': 'choice', 'choice': 'reimplements', 'confidence': 0.9,
                                       'probabilities': {{'reimplements': p, 'unrelated': 1 - p}}}}}}}}))
'''


def header(name, methods, base=''):
    body = ''.join(f'    int {m}(int x);\n' for m in methods)
    return f'#pragma once\nclass {name}{base} {{\npublic:\n{body}}};\n'


PROTOCOL = ['Trigger', 'Regist', 'UnRegist', 'CommitPark']


class JevRuleCase(GitCase):
    def setUp(self):
        super().setUp()
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        (self.bin / 'git').symlink_to(shutil.which('git'))
        fake = self.bin / 'jev'
        fake.write_text(FAKE_JEV.format(python=sys.executable))
        fake.chmod(0o755)
        self.log = self.base / 'jev-calls.jsonl'
        self.log.touch()
        # PATH 只留替身与 git：本机真实的 jev 永远不会被调到
        self.env.update(PATH=str(self.bin), FAKE_JEV_LOG=str(self.log))
        self.configure(commit=(RULE,))
        self.put('wait/Event.hpp', header('Event', PROTOCOL + ['GetFd']), root=self.repo)
        self.put('wait/Poller.hpp', header('Poller', PROTOCOL + ['Poll']), root=self.repo)
        self.put('wait/Other.hpp', header('Other', ['Trigger', 'Send', 'Recv', 'Flush']), root=self.repo)
        self.commit_all('seed')

    def configure(self, commit, extra='', timeout=60):
        text = config_text(scan=(), commit=commit, push=(), extra=extra)
        self.put('.config/lint.toml', text.replace('timeout_seconds = 60', f'timeout_seconds = {timeout}'),
                 root=self.repo)
        self.git('add', '.config/lint.toml')

    def add_node(self, base=''):
        self.put('wait/Node.hpp', header('Node', PROTOCOL + ['Owner'], base), root=self.repo)
        self.git('add', '.')

    def calls(self):
        return [tuple(json.loads(line)) for line in self.log.read_text().splitlines()]

    def run_hook(self, **fake):
        self.env.update({f'FAKE_JEV_{k.upper()}': v for k, v in fake.items()})
        p = self.commit_hook()
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stderr

    def test_warns_new_parallel_protocol(self):
        self.add_node()
        err = self.run_hook(p=json.dumps({'*': 0.9}))
        self.assertIn(f'WARN {RULE}', err)
        self.assertIn('E-JEV-PARALLEL-PROTOCOL', err)
        self.assertIn('wait/Node.hpp:2: Node 与 wait/Event.hpp 的 Event 疑似把同一协议写了两遍', err)
        self.assertIn('wait/Poller.hpp 的 Poller', err)
        self.assertNotIn(f'PASS {RULE}', err)
        # 每对正反各问一次；只共用 1 个方法的 Other 不交给 Jev
        self.assertEqual(sorted(self.calls()), sorted([('Node', 'Event'), ('Event', 'Node'),
                                                       ('Node', 'Poller'), ('Poller', 'Node')]))
        audit = (self.repo / '.git/bbt-lint/jev.jsonl').read_text().splitlines()
        self.assertEqual(len(audit), 4)
        self.assertTrue(all(json.loads(row)['error'] is None for row in audit))

    def test_review_band(self):
        self.add_node()
        err = self.run_hook(p=json.dumps({'*': 0.45}))
        self.assertIn('需人工判断（Jev s=0.45', err)
        self.assertNotIn('疑似', err)

    def test_takes_lower_order(self):
        self.add_node()
        err = self.run_hook(p=json.dumps({'Node~Event': 0.95, 'Event~Node': 0.1,
                                          'Node~Poller': 0.1, 'Poller~Node': 0.95}))
        self.assertIn(f'PASS {RULE}', err)

    def test_below_review_passes(self):
        self.add_node()
        self.assertIn(f'PASS {RULE}', self.run_hook(p=json.dumps({'*': 0.29})))

    def test_inheritance_and_unrelated_are_not_candidates(self):
        self.put('wait/Other.hpp', header('Other', ['Trigger', 'Send', 'Recv', 'Flush', 'Drain']), root=self.repo)
        self.git('add', '.')
        self.assertIn(f'PASS {RULE}', self.run_hook(p=json.dumps({'*': 0.9})))
        self.put('wait/Event.hpp', header('Event', PROTOCOL + ['GetFd', 'Close']), root=self.repo)
        self.put('wait/Poller.hpp', header('Poller', PROTOCOL + ['Poll'], ' : public Event'), root=self.repo)
        self.git('add', '.')
        self.git('commit', '-qm', 'derive')
        self.put('wait/Poller.hpp', header('Poller', PROTOCOL + ['Poll', 'Wake'], ' : public Event'),
                 root=self.repo)
        self.git('add', '.')
        self.assertIn(f'PASS {RULE}', self.run_hook(p=json.dumps({'*': 0.9})))
        self.assertEqual(self.calls(), [])

    def test_indirect_inheritance_is_not_candidate(self):
        # Node -> Mid -> Event；Mid 方法太少不进候选，但继承链要经过它
        self.put('wait/Mid.hpp', header('Mid', ['Tick'], ' : public Event'), root=self.repo)
        self.add_node(' : public Mid')
        self.run_hook(p=json.dumps({'*': 0.9}))
        self.assertEqual(sorted(self.calls()), [('Node', 'Poller'), ('Poller', 'Node')])

    def test_jev_down_is_collected_not_blocking(self):
        self.add_node()
        err = self.run_hook(mode='down')
        self.assertIn(f'ERROR {RULE}（jev，未阻塞）：Node~Event 未判定：Jev http_503', err)
        self.assertIn('Jev 规则出错 2 条（未阻塞', err)
        self.assertNotIn(f'PASS {RULE}', err)
        self.assertNotIn(f'WARN {RULE}', err)

    def test_jev_missing(self):
        (self.bin / 'jev').unlink()
        self.add_node()
        self.assertIn('Jev jev CLI not found on PATH', self.run_hook())

    def test_max_pairs_reports_unjudged(self):
        self.configure((RULE,), extra=f'[rules.{RULE}.options]\nmax_pairs = 1\n')
        self.add_node()
        err = self.run_hook(p=json.dumps({'*': 0.9}))
        self.assertIn('未判定 1 对（超过 max_pairs）：Node~Poller', err)
        self.assertIn('Node 与 wait/Event.hpp 的 Event 疑似', err)

    def test_warning_only(self):
        self.configure((RULE,), extra=f'[rules.{RULE}]\nlevel = "error"\n')
        self.add_node()
        p = self.commit_hook()
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn('warning-only', p.stderr)
        self.assertEqual(self.calls(), [])


class JevKindRunnerCase(GitCase):
    """框架层：任何 jev 规则的超时、崩溃和坏报告都不阻塞，其余规则照常跑。"""

    def add_rule(self, rule, body, interface='git-change'):
        folder = self.tools / 'lint/rules' / rule
        folder.mkdir()
        (folder / 'meta.toml').write_text(
            f'id = "{rule}"\nname = "{rule} 测试"\ndescription = "测试用 jev 规则"\n'
            f'interface = "{interface}"\nkind = "jev"\nfix = "无"\ndocs = "tools/lint/README.md"\n')
        (folder / 'main.py').write_text(body)

    def test_failures_collected_and_later_rules_run(self):
        self.add_rule('jev-slow', 'import time\ntime.sleep(30)\n')
        self.add_rule('jev-crash', 'import sys\nprint("boom", file=sys.stderr)\nsys.exit(2)\n')
        self.add_rule('jev-garbage', 'import sys\nprint("not json")\nsys.exit(1)\n')
        text = config_text(scan=(), commit=('jev-slow', 'jev-crash', 'jev-garbage', 'whitespace'), push=())
        text = text.replace('timeout_seconds = 60', 'timeout_seconds = 2').rstrip() + '\n'
        self.put('.config/lint.toml', text, root=self.repo)
        self.put('a.txt', 'ok\n', root=self.repo)
        self.git('add', '.')
        p = self.commit_hook()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('ERROR jev-slow（jev，未阻塞）：timeout: killed after 2s', p.stderr)
        self.assertIn('ERROR jev-crash（jev，未阻塞）：exit 2: boom', p.stderr)
        self.assertIn('ERROR jev-garbage（jev，未阻塞）：jev-garbage: exited 1 without a valid report', p.stderr)
        self.assertIn('Jev 规则出错 3 条（未阻塞，已逐条打印）：jev-slow, jev-crash, jev-garbage', p.stderr)
        self.assertIn('PASS whitespace', p.stderr)

    def test_summary_survives_fatal_exit(self):
        self.add_rule('jev-crash', 'import sys\nprint("boom", file=sys.stderr)\nsys.exit(2)\n')
        text = config_text(scan=(), commit=('jev-crash', 'whitespace'), push=()).rstrip() + '\n'
        self.put('.config/lint.toml', text, root=self.repo)
        self.put('a.txt', 'bad \n', root=self.repo)
        self.git('add', '.')
        p = self.commit_hook()
        # 退出码由 fatal 的 whitespace 决定，jev 汇总仍要打印
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn('FAIL whitespace', p.stderr)
        self.assertIn('Jev 规则出错 1 条（未阻塞，已逐条打印）：jev-crash', p.stderr)

    def test_jev_kind_rejects_cpp_interface(self):
        self.add_rule('jev-cpp', 'def check(source, options):\n    return []\n', interface='cpp')
        self.put('.config/lint.toml', config_text(scan=(), commit=('jev-cpp',), push=()), root=self.repo)
        self.git('add', '.')
        p = self.commit_hook()
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn('jev rules need a Git interface', p.stderr)

    def test_non_jev_timeout_still_blocks(self):
        folder = self.tools / 'lint/rules/slow-auto'
        folder.mkdir()
        (folder / 'meta.toml').write_text(
            'id = "slow-auto"\nname = "慢规则"\ndescription = "测试"\ninterface = "git-change"\n'
            'kind = "auto"\nfix = "无"\ndocs = "tools/lint/README.md"\n')
        (folder / 'main.py').write_text('import time\ntime.sleep(30)\n')
        text = config_text(scan=(), commit=('slow-auto',), push=())
        self.put('.config/lint.toml', text.replace('timeout_seconds = 60', 'timeout_seconds = 2'), root=self.repo)
        self.git('add', '.')
        p = self.commit_hook()
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn('slow-auto: timeout; remaining rules not run', p.stderr)


if __name__ == '__main__':
    unittest.main()
