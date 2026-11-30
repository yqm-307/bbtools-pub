"""Real Git regression for co-change：共变关联提示（warn/notice 级，读耦合导出）。

co-change 固定 warn/notice：发现「改了 A 但未改强耦合 B」时输出 WARN 但提交放行（exit 0）；
无候选 PASS。导出 .config/co-change.json 由 gitfault 等工具产出，规则只消费稳定 schema。
白名单：scope.exclude（改动文件级）+ [[exclude]] rule=co-change path=B（伙伴级）。
"""
import json
import unittest

from _support import GitCase, config_text

EXPORT = {
    'schema_version': 1,
    'pairs': [
        {'a': 'a.cc', 'b': 'b.cc', 'shared': 10, 'degree': 0.8},   # 强共变
        {'a': 'a.cc', 'b': 'c.cc', 'shared': 5, 'degree': 0.3},    # 低于 50% 阈值
        {'a': 'a.cc', 'b': 'd.cc', 'shared': 2, 'degree': 0.9},    # 低于 min_shared=4
    ],
}


class CoChangeCase(GitCase):
    def setUp(self):
        super().setUp()
        self.git('config', 'core.hooksPath', str(self.tools / 'git-hooks' / 'hooks'))
        self.put('.config/lint.toml', config_text(scan=(), commit=('co-change',), push=()), root=self.repo)
        self.put('.config/co-change.json', json.dumps(EXPORT), root=self.repo)
        for f in ('a.cc', 'b.cc', 'c.cc', 'd.cc'):
            self.put(f, '// seed\n', root=self.repo)
        self.git('add', '.')
        self.git('commit', '-qm', 'seed')
        self.head_before = self.git('rev-parse', 'HEAD').stdout.strip()

    def commit(self, message='change', ok=True):
        p = self.run_cmd('git', 'commit', '-qm', message, cwd=self.repo)
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def change(self, *files):
        for f in files:
            self.put(f, '// changed\n', root=self.repo)
            self.git('add', f)

    def assert_warns(self, p, needle):
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('WARN co-change', p.stderr)
        self.assertIn('E-CO-CHANGE', p.stderr)
        self.assertIn(needle, p.stderr)
        self.assertNotIn('PASS co-change', p.stderr)

    def test_warns_unchanged_partner(self):
        self.change('a.cc')
        p = self.commit('change a only')
        self.assert_warns(p, 'b.cc')
        self.assertNotIn('c.cc', p.stderr)   # 低于度阈值
        self.assertNotIn('d.cc', p.stderr)   # 低于 shared 阈值

    def test_no_warn_when_partner_changed(self):
        self.change('a.cc', 'b.cc')
        p = self.commit('change a and b')
        self.assertIn('PASS co-change', p.stderr)   # b 已改，无需提示

    def test_no_export_passes(self):
        self.git('rm', '-q', '.config/co-change.json')
        self.change('a.cc')
        p = self.commit('no export')
        self.assertIn('PASS co-change', p.stderr)

    def test_invalid_export_schema_passes(self):
        self.put('.config/co-change.json', json.dumps({'schema_version': 2, 'pairs': []}), root=self.repo)
        self.git('add', '.config/co-change.json')
        self.change('a.cc')
        p = self.commit('bad schema')
        self.assertIn('PASS co-change', p.stderr)

    def test_partner_exclude_whitelist(self):
        self.put('.config/lint.toml',
                 config_text(scan=(), commit=('co-change',), push=(),
                             extra='[scope]\nexclude = ["b.cc"]\n'),
                 root=self.repo)
        self.git('add', '.config/lint.toml')
        self.change('a.cc')
        p = self.commit('partner excluded')
        self.assertIn('PASS co-change', p.stderr)

    def test_scope_exclude_changed_file(self):
        self.put('.config/lint.toml',
                 config_text(scan=(), commit=('co-change',), push=(),
                             extra='[scope]\nexclude = ["a.cc"]\n'), root=self.repo)
        self.git('add', '.config/lint.toml')
        self.change('a.cc')
        p = self.commit('scope excluded')
        self.assertIn('PASS co-change', p.stderr)

    def test_warn_only_enforced(self):
        self.put('.config/lint.toml',
                 config_text(scan=(), commit=('co-change',), push=(),
                             extra='[rules.co-change]\nlevel = "error"\n'), root=self.repo)
        self.git('add', '.config/lint.toml')
        self.change('a.cc')
        p = self.commit('try error', ok=False)
        self.assertNotEqual(p.returncode, 0, p.stderr)
        self.assertIn('warning-only', p.stderr)

    def test_threshold_option(self):
        # min_degree=90 时 0.8 的 b.cc 也被过滤
        self.put('.config/lint.toml',
                 config_text(scan=(), commit=('co-change',), push=(),
                             extra='[rules.co-change.options]\nmin_degree = 90\n'), root=self.repo)
        self.git('add', '.config/lint.toml')
        self.change('a.cc')
        p = self.commit('high threshold')
        self.assertIn('PASS co-change', p.stderr)

    def test_mega_commit_skipped(self):
        # max_changed=2，改 3 个文件（超阈值）→ 视为 sweep 跳过，即便 a.cc 有强耦合伙伴
        self.put('.config/lint.toml',
                 config_text(scan=(), commit=('co-change',), push=(),
                             extra='[rules.co-change.options]\nmax_changed = 2\n'), root=self.repo)
        self.git('add', '.config/lint.toml')
        self.change('a.cc', 'c.cc', 'd.cc')
        p = self.commit('mega commit')
        self.assertIn('PASS co-change', p.stderr)

    def test_invalid_degree_values_skipped(self):
        # degree 越界/NaN/布尔均须跳过，不产生错误候选
        bad = {'schema_version': 1, 'pairs': [
            {'a': 'a.cc', 'b': 'b.cc', 'shared': 10, 'degree': 2},
            {'a': 'a.cc', 'b': 'c.cc', 'shared': 10, 'degree': float('nan')},
            {'a': 'a.cc', 'b': 'd.cc', 'shared': 10, 'degree': True},
        ]}
        self.put('.config/co-change.json', json.dumps(bad), root=self.repo)
        self.git('add', '.config/co-change.json')
        self.change('a.cc')
        p = self.commit('invalid degree')
        self.assertIn('PASS co-change', p.stderr)


if __name__ == '__main__':
    unittest.main()