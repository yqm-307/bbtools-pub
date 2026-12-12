"""Integration tests use owned local repositories only; never contact a remote service."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]


class HooksTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='bbt-hooks-')
        self.root = Path(self.temp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.tools = self.root / 'tools/git-hooks'
        shutil.copytree(SOURCE, self.tools, ignore=shutil.ignore_patterns('__pycache__', 'tests'))
        shutil.copytree(SOURCE.parent / 'lint', self.tools.parent / 'lint', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(SOURCE.parent / 'format', self.tools.parent / 'format',
                        ignore=shutil.ignore_patterns('__pycache__', 'tests'))
        (self.root / 'docs').mkdir(parents=True, exist_ok=True)
        shutil.copy2(SOURCE.parents[1] / 'docs' / 'review.md', self.root / 'docs' / 'review.md')
        self.env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        for key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR'):
            self.env.pop(key, None)
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.put('.clang-format', 'BasedOnStyle: LLVM\n')
        self.put('seed.txt', 'base\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD').stdout.strip()
        self.git('config', 'core.hooksPath', str(self.tools / 'hooks'))

    def tearDown(self):
        self.temp.cleanup()

    def run_cmd(self, *args, ok=True, input=None):
        p = subprocess.run(args, cwd=self.repo, env=self.env, input=input,
                           text=True, capture_output=True, timeout=20)
        if ok:
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def git(self, *args, **kw):
        return self.run_cmd('git', *args, **kw)

    def put(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def setting(self, text):
        self.put('.config/bbt-git-hooks.toml', text)

    def commit(self, text='change', ok=True):
        return self.git('commit', '-qm', text, ok=ok)

    def candidate(self):
        self.put('seed.txt', 'changed\n')
        self.git('add', 'seed.txt')
        self.commit()
        return self.git('rev-parse', 'HEAD').stdout.strip()

    def new_ticket(self, sha, base=None, ok=True):
        return self.run_cmd(sys.executable, '-I', str(self.tools.parent / 'lint/rules/review-ticket/new.py'),
                            '--commit', sha, '--base', base or self.base, ok=ok)

    def ticket_file(self, sha):
        return next((self.repo / '.config/review-tickets').glob(f'*/{sha}.json'))

    def fill(self, sha, **override):
        """Fill the generated skeleton as a reviewer would, then commit it as a ticket-only commit."""
        path = self.ticket_file(sha)
        ticket = json.loads(path.read_text())
        ticket.update(result='pass', reviewer='tester', summary='reviewed base..commit')
        for check in ticket['checks']:
            check.update(status='pass', summary='ok', evidence={'reviewer': 'tester', 'scope': 'base..commit'})
        ticket.update(override)
        path.write_text(json.dumps(ticket))
        self.git('add', '.config/review-tickets')
        self.commit('ticket')
        return self.git('rev-parse', 'HEAD').stdout.strip()

    def push_check(self, tip, old=None, extra='', remote=None, url=None):
        data = f'refs/heads/topic {tip} refs/heads/topic {old or self.base}\n' + extra
        args = [sys.executable, '-I', str(self.tools / 'stages/push/main.py')]
        if remote:
            args += [remote, url or '']
        return self.run_cmd(*args, ok=False, input=data)

    def test_commit_pass_and_index_not_worktree(self):
        self.put('hello.hpp', 'int Hello();\n')
        self.git('add', 'hello.hpp')
        self.put('hello.hpp', '// unstaged invalid comment\n')
        self.commit()
        self.assertEqual(self.git('show', 'HEAD:hello.hpp').stdout, 'int Hello();\n')

    def test_fail_fast_and_message_skip(self):
        self.put('hello.hpp', '// comment\nint Hello();  \n')
        self.git('add', 'hello.hpp')
        p = self.commit(ok=False)
        self.assertIn('FAIL whitespace', p.stderr)
        self.assertNotIn('PASS format', p.stderr)
        self.commit('temporary\n\n--skip-rules whitespace,format,comment-form')

    def test_unknown_skip_even_with_all(self):
        self.git('add', 'seed.txt')
        p = self.git('commit', '--allow-empty', '-qm', 'x\n\n--skip-rules all,typo', ok=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('unknown skip rules', p.stderr)

    def test_missing_tool_and_config_error(self):
        self.put('hello.hpp', 'int Hello();\n')
        self.git('add', 'hello.hpp')
        self.setting('[format]\nbinary="missing-bbt-formatter"\n')
        p = self.commit(ok=False)
        self.assertIn('ERROR format', p.stderr)
        self.assertNotIn('PASS comment-form', p.stderr)
        self.setting('typo=true\n')
        self.assertIn('unknown key', self.commit(ok=False).stderr)

    def test_deleted_and_unusual_filenames(self):
        for name in ('空 格.hpp', 'line\nbreak.hpp'):
            self.put(name, 'int Hello();\n')
            self.git('add', name)
        self.commit()
        self.git('rm', '空 格.hpp', 'line\nbreak.hpp')
        self.commit('delete')

    def test_comment_strings_and_body_shape(self):
        self.setting('[commit]\nrules=["comment-form"]\n')
        self.put('x.cc', 'const char* s = R"tag(http://hi /* fine */)tag";\n')
        self.git('add', 'x.cc')
        self.commit()
        self.put('x.cc', '/**\n bad body\n */\nint X();\n')
        self.git('add', 'x.cc')
        self.assertNotEqual(self.commit(ok=False).returncode, 0)

    def probe_meta(self, **override):
        meta = dict(id='probe', name='probe name', description='probe description',
                    interface='git-change', kind='auto', fix='probe fix', docs='docs/x.md')
        meta.update(override)
        (self.tools.parent / 'lint/rules/probe/meta.toml').write_text(
            ''.join(f'{k} = "{v}"\n' for k, v in meta.items()))

    def test_missing_crashing_timeout_rule_stops(self):
        self.put('seed.txt', 'changed\n')
        self.git('add', 'seed.txt')
        self.setting('[commit]\nrules=["probe","format"]\n')
        p = self.commit(ok=False)
        self.assertIn('missing script', p.stderr)
        rule = self.tools.parent / 'lint/rules/probe/main.py'
        rule.parent.mkdir(parents=True)
        rule.write_text('raise RuntimeError("injected")\n')
        p = self.commit(ok=False)
        self.assertIn('missing meta.toml', p.stderr)
        self.probe_meta()
        p = self.commit(ok=False)
        self.assertIn('without a valid report', p.stderr)
        self.assertIn('RuntimeError: injected', p.stderr)
        self.assertNotIn('PASS format', p.stderr)
        self.setting('timeout_seconds=1\n[commit]\nrules=["probe","format"]\n')
        rule.write_text('import time; time.sleep(10)\n')
        p = self.commit(ok=False)
        self.assertIn('timeout', p.stderr)
        self.assertNotIn('PASS format', p.stderr)

    def test_per_rule_timeout_override_keeps_global_limit_for_other_rules(self):
        self.put('seed.txt', 'changed\n')
        self.git('add', 'seed.txt')
        for name, delay in (('probe-slow', 2), ('probe-fast', 2)):
            rule = self.tools.parent / f'lint/rules/{name}/main.py'
            rule.parent.mkdir(parents=True, exist_ok=True)
            rule.write_text(f'import time; time.sleep({delay})\n')
            meta = dict(id=name, name=f'{name} name', description=f'{name} description',
                        interface='git-change', kind='auto', fix=f'{name} fix', docs='docs/x.md')
            (self.tools.parent / f'lint/rules/{name}/meta.toml').write_text(
                ''.join(f'{k} = "{v}"\n' for k, v in meta.items()))
        self.setting(
            'schema_version = 2\n'
            'timeout_seconds = 1\n'
            '[commit]\n'
            'rules = ["probe-slow", "probe-fast"]\n'
            '[rules.probe-slow]\n'
            'timeout_seconds = 5\n'
        )
        p = self.commit(ok=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('PASS probe-slow', p.stderr)
        self.assertIn('probe-fast: timeout', p.stderr)

    def test_report_protocol_rendering_and_meta_validation(self):
        self.put('seed.txt', 'changed\n')
        self.git('add', 'seed.txt')
        self.setting('[commit]\nrules=["whitespace","probe","format"]\n')
        rule = self.tools.parent / 'lint/rules/probe/main.py'
        rule.parent.mkdir(parents=True)
        rule.write_text('import json,sys\nprint(json.dumps({"code":"E-PROBE","problems":["a.cc:3: bad"]}))\nsys.exit(1)\n')
        self.probe_meta()
        p = self.commit(ok=False)
        for text in ('FAIL probe  [E-PROBE]', 'probe name (auto)', '问题：a.cc:3: bad', '怎么办：probe fix',
                     '规范（pub 仓库）：docs/x.md', '已通过：whitespace', '未运行：format'):
            self.assertIn(text, p.stderr)
        rule.write_text('import json,sys\nprint(json.dumps({"code":"bad","problems":[]}))\nsys.exit(1)\n')
        self.assertIn('without a valid report', self.commit(ok=False).stderr)
        for bad in (dict(kind='sync'), dict(stage='push'), dict(id='other'), dict(fix=' ')):
            self.probe_meta(**bad)
            self.assertIn('probe:', self.commit(ok=False).stderr, bad)
        meta = self.tools.parent / 'lint/rules/probe/meta.toml'
        meta.write_text(meta.read_text() + 'extra = "x"\n')
        self.assertIn('unknown', self.commit(ok=False).stderr)

    def severity_rule(self, name):
        rule = self.tools.parent / f'lint/rules/{name}/main.py'
        rule.parent.mkdir(parents=True, exist_ok=True)
        rule.write_text('import json,sys\nprint(json.dumps({"code":"E-PROBE","problems":["a.cc:3: bad"]}))\nsys.exit(1)\n')
        meta = dict(id=name, name='probe name', description='probe description',
                    interface='git-change', kind='auto', fix='probe fix', docs='docs/x.md')
        (self.tools.parent / f'lint/rules/{name}/meta.toml').write_text(
            ''.join(f'{k} = "{v}"\n' for k, v in meta.items()))

    def test_error_level_collects_failures_and_runs_rest(self):
        self.put('seed.txt', 'changed\n')
        self.git('add', 'seed.txt')
        self.severity_rule('probe')
        self.setting('schema_version=2\n[commit]\nrules=["probe","whitespace"]\n[rules.probe]\nlevel="error"\n')
        p = self.commit(ok=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('FAIL probe', p.stderr)
        self.assertIn('PASS whitespace', p.stderr)
        self.assertIn('未通过的阻断规则：probe', p.stderr)
        self.assertIn('怎么办：probe fix', p.stderr)

    def test_error_level_collects_multiple_failures(self):
        self.put('seed.txt', 'changed\n')
        self.git('add', 'seed.txt')
        self.severity_rule('probe-a')
        self.severity_rule('probe-b')
        self.setting('schema_version=2\n[commit]\nrules=["probe-a","probe-b"]\n[rules.probe-a]\nlevel="error"\n[rules.probe-b]\nlevel="error"\n')
        p = self.commit(ok=False)
        self.assertIn('未通过的阻断规则：probe-a, probe-b', p.stderr)

    def test_fatal_still_fails_fast(self):
        self.put('seed.txt', 'changed\n')
        self.git('add', 'seed.txt')
        self.severity_rule('probe')
        self.setting('[commit]\nrules=["probe","whitespace"]\n')
        p = self.commit(ok=False)
        self.assertIn('FAIL probe', p.stderr)
        self.assertNotIn('PASS whitespace', p.stderr)

    def test_warn_and_notice_do_not_block_and_not_pass(self):
        self.put('seed.txt', 'changed\n')
        self.git('add', 'seed.txt')
        self.severity_rule('probe')
        self.severity_rule('probe-n')
        self.setting('schema_version=2\n[commit]\nrules=["probe","probe-n","whitespace"]\n'
                     '[rules.probe]\nlevel="warn"\n[rules.probe-n]\nlevel="notice"\n')
        p = self.commit()
        self.assertIn('WARN probe', p.stderr)
        self.assertIn('问题：a.cc:3: bad', p.stderr)
        self.assertIn('NOTE probe-n', p.stderr)
        self.assertNotIn('PASS probe', p.stderr)
        self.assertIn('PASS whitespace', p.stderr)

    def test_invalid_and_legacy_level_rejected(self):
        self.put('seed.txt', 'changed\n')
        self.git('add', 'seed.txt')
        self.severity_rule('probe')
        for bad in ('block', 'info'):
            self.setting(f'schema_version=2\n[commit]\nrules=["probe"]\n[rules.probe]\nlevel="{bad}"\n')
            self.assertIn('level must be one of', self.commit(ok=False).stderr)

    def test_error_level_cannot_be_skipped_when_enforced(self):
        self.put('seed.txt', 'changed\n')
        self.git('add', 'seed.txt')
        self.severity_rule('probe')
        self.severity_rule('probe-w')
        self.setting('schema_version=2\nenforce_blocks=true\n[commit]\nrules=["probe","probe-w"]\n'
                     '[rules.probe]\nlevel="error"\n[rules.probe-w]\nlevel="warn"\n')
        p = self.git('commit', '-qm', 'x\n\n--skip-rules probe', ok=False)
        self.assertIn('mandatory rules cannot be skipped: probe', p.stderr)
        # warn 级允许跳过：skip 生效不报 mandatory；probe(error) 违规仍阻断提交
        p = self.git('commit', '-qm', 'x\n\n--skip-rules probe-w', ok=False)
        self.assertNotIn('mandatory rules cannot be skipped', p.stderr)
        self.assertIn('SKIP probe-w', p.stderr)
        self.assertIn('FAIL probe', p.stderr)

    def test_every_shipped_rule_has_valid_meta_and_docs(self):
        sys.path.insert(0, str(SOURCE / 'core'))
        try:
            import runner
        finally:
            sys.path.remove(str(SOURCE / 'core'))
        names = set()
        for rule in runner.RULES.iterdir():
            if rule.is_dir() and not rule.name.startswith('_'):
                meta = runner.load_meta('push', rule.name)
                self.assertTrue((SOURCE.parents[1] / meta['docs']).is_file(), meta['docs'])
                names.add(rule.name)
        canonical = {'T000', 'T101', 'T102', 'T201', 'T202', 'T301', 'T302', 'T303', 'T304',
                     'T401', 'T501', 'T601', 'co-change', 'comment-form', 'coroutine-sugar', 'doc-link', 'format', 'func-naming',
                     'header-implementation', 'jev-parallel-protocol', 'llm-review', 'new-root', 'retired-symbol',
                     'review-gate', 'review-ticket', 'secrets', 'template-layout', 'third-party-layout', 'whitespace'}
        self.assertLessEqual(canonical, names, '存量规则缺失：目录被删除或改名时须同步本测试')
        self.assertLessEqual(
            names,
            canonical | {
                'nested-type-alias',
                'async-implementation-style',
                'type-role',
                'await-in-non-async',
                'blocking-in-coroutine',
                'nested-struct-in-class',
            },
            '新增规则须在此登记并附 meta/docs',
        )
        runner.HOME = SOURCE  # the template must itself be a loadable skeleton
        template = runner.tomllib.loads((SOURCE.parent / 'lint/rules/_template/meta.toml').read_text())
        self.assertEqual(set(template), runner.META_KEYS)

    def test_ticket_flow_missing_pending_pass(self):
        self.setting('[push]\nrules=["review-ticket","llm-review"]\n')
        code = self.candidate()
        p = self.push_check(code)
        self.assertIn('E-TICKET-MISSING', p.stderr)
        self.assertIn('怎么办：', p.stderr)
        self.assertIn('new.py', p.stderr)
        self.assertEqual(self.push_check(self.base).returncode, 0)  # nothing new
        self.new_ticket(code)
        skeleton = json.loads(self.ticket_file(code).read_text())
        self.assertEqual([c['id'] for c in skeleton['checks']], ['llm-review'])
        self.git('add', '.config/review-tickets')
        self.commit('ticket skeleton')
        p = self.push_check(self.git('rev-parse', 'HEAD').stdout.strip())
        self.assertIn('E-TICKET-PENDING', p.stderr)
        self.fill(code)
        tip = self.git('rev-parse', 'HEAD').stdout.strip()
        p = self.push_check(tip)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('PASS review-ticket', p.stderr)
        self.assertIn('PASS llm-review', p.stderr)

    def test_ticket_result_commit_base_and_amend(self):
        self.setting('[push]\nrules=["review-ticket"]\n')
        code = self.candidate()
        self.new_ticket(code)
        tip = self.fill(code, result='fail')
        self.assertIn('E-TICKET-REVIEW-FAILED', self.push_check(tip).stderr)
        self.git('commit', '--amend', '-qm', 'ticket')
        path = self.ticket_file(code)
        for override, text in ((dict(commit=self.base), 'E-TICKET-INVALID'),
                               (dict(base=code), 'E-TICKET-BASE'),
                               (dict(date='2020-01-01'), '不一致'),
                               (dict(checks=[dict(id='llm-review', kind='attested', status='pending')]), '未通过'),
                               (dict(reviewer=''), 'reviewer')):
            ticket = dict(schema_version=1, date=path.parent.name, commit=code, base=self.base, result='pass',
                          reviewer='tester', summary='s', checks=[])
            ticket.update(override)
            path.write_text(json.dumps(ticket))
            self.git('add', '.config/review-tickets')
            self.git('commit', '--amend', '-qm', 'ticket')
            p = self.push_check(self.git('rev-parse', 'HEAD').stdout.strip())
            self.assertIn(text, p.stderr, (override, p.stderr))
        # amending the reviewed code commit makes the old ticket stale: it is looked up by the new hash
        self.git('reset', '-q', '--hard', code)
        self.git('commit', '--amend', '-qm', 'reworded')
        newer = self.git('rev-parse', 'HEAD').stdout.strip()
        self.assertIn('E-TICKET-MISSING', self.push_check(newer).stderr)

    def test_llm_review_evidence_required(self):
        self.setting('[push]\nrules=["llm-review"]\n')
        code = self.candidate()
        self.new_ticket(code)
        tip = self.fill(code, checks=[])
        self.assertIn('E-LLM-REVIEW-MISSING', self.push_check(tip).stderr)
        path = self.ticket_file(code)
        ticket = json.loads(path.read_text())
        ticket['checks'] = [dict(id='llm-review', kind='attested', status='pass', summary='ok')]
        path.write_text(json.dumps(ticket))
        self.git('add', '.config/review-tickets')
        self.git('commit', '--amend', '-qm', 'ticket')
        p = self.push_check(self.git('rev-parse', 'HEAD').stdout.strip())
        self.assertIn('E-LLM-REVIEW-INCOMPLETE', p.stderr)
        self.assertIn('evidence.reviewer', p.stderr)

    def test_ticket_only_push_needs_no_new_ticket(self):
        self.setting('[push]\nrules=["review-ticket"]\n')
        code = self.candidate()
        self.new_ticket(code)
        tip = self.fill(code)
        self.assertEqual(self.push_check(tip, old=code).returncode, 0)

    def test_secrets_and_push_format_run_live(self):
        self.setting('[push]\nrules=["secrets","format"]\n')
        key = 'AKIA' + 'ABCDEFGHIJKLMNOP'
        self.put('conf.txt', f'id = {key}\n')
        self.git('add', 'conf.txt')
        self.commit('with key')
        p = self.push_check(self.git('rev-parse', 'HEAD').stdout.strip())
        self.assertIn('E-SECRETS', p.stderr)
        self.assertIn('conf.txt:1', p.stderr)
        self.assertNotIn(key, p.stderr + p.stdout)
        self.put('conf.txt', f'id = {key}  # bbt-secrets:allow\nuser_name = password_input\nsecret: ${{SECRET_FROM_ENV}}\n')
        self.git('add', 'conf.txt')
        self.commit('allowed')
        self.assertEqual(self.push_check(self.git('rev-parse', 'HEAD').stdout.strip()).returncode, 0)
        self.put('bad.hpp', 'int   Hello( );\n')
        self.git('add', 'bad.hpp')
        self.git('commit', '-qm', 'unformatted\n\n--skip-rules all')
        p = self.push_check(self.git('rev-parse', 'HEAD').stdout.strip())
        self.assertIn('E-FORMAT', p.stderr)
        self.assertIn('PASS secrets', p.stderr)
        self.assertIn('未通过：format', p.stderr)

    def test_real_local_push_uses_pushed_ref_not_head(self):
        remote = self.root / 'remote.git'
        self.git('init', '--bare', '-q', str(remote))
        self.git('remote', 'add', 'origin', str(remote))  # named remote: new-branch range excludes origin/*
        self.setting('[push]\nrules=["review-ticket","llm-review"]\n')
        self.git('add', '.config')
        self.commit('config')
        base = self.git('rev-parse', 'HEAD').stdout.strip()
        self.git('push', '-q', '--no-verify', 'origin', 'main:main')
        self.put('seed.txt', 'changed\n')
        self.git('add', 'seed.txt')
        self.commit('change')
        code = self.git('rev-parse', 'HEAD').stdout.strip()
        p = self.git('push', 'origin', 'main:topic', ok=False)
        self.assertIn('E-TICKET-MISSING', p.stderr)
        self.new_ticket(code, base=base)
        tip = self.fill(code)
        self.git('checkout', '--detach', self.base)
        self.git('push', 'origin', 'main:topic')
        actual = self.git('--git-dir', str(remote), 'rev-parse', 'refs/heads/topic').stdout.strip()
        self.assertEqual(actual, tip)
        self.git('checkout', 'main')
        self.put('seed.txt', 'newer\n')
        self.git('add', 'seed.txt')
        self.git('commit', '-qm', 'new\n\n--skip-rules all')
        p = self.git('push', 'origin', 'main:topic', ok=False)
        self.assertIn('E-TICKET-MISSING', p.stderr)

    def squash_merge(self, source, message='squash'):
        """Reproduce a squash-merge shape: same tree as `source`, no ancestry link."""
        self.git('checkout', source, '--', '.')
        self.git('add', '-A')
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD').stdout.strip()

    def feature_with_published_ticket(self, tamper=None):
        """Issue #36 topology: ticket squash-merged into main, then inherited by the pushed feature.

        Returns (tip, x, c): push tip, the out-of-history reviewed commit X, the new code commit C.
        `tamper` may be 'modify', 'delete' or None.
        """
        base = self.base
        # idempotent setup: discard leftovers from an earlier call in the same test
        self.git('checkout', '-q', 'main')
        self.git('reset', '-q', '--hard', base)
        for branch in ('feature', 'topic-work'):
            self.git('branch', '-D', branch, ok=False)
        self.git('remote', 'remove', 'origin', ok=False)
        self.git('remote', 'add', 'origin', 'https://example.invalid/x.git')
        # mainline side branch: X code + ticket TA (like the pre-squash branch)
        self.git('checkout', '-qb', 'topic-work')
        self.put('x.txt', 'code x\n')
        self.git('add', 'x.txt')
        self.commit('code x')
        x = self.git('rev-parse', 'HEAD').stdout.strip()
        self.new_ticket(x)
        ta = self.fill(x, merge_review={'unresolved_p1': [], 'explained_p1': [], 'notes': []})
        # squash into main: tree == ta but X is not an ancestor
        self.git('checkout', '-q', 'main')
        m = self.squash_merge(ta)
        self.assertEqual(self.git('merge-base', '--is-ancestor', x, m, ok=False).returncode, 1)
        self.git('update-ref', 'refs/remotes/origin/main', m)
        # feature branch diverges before the ticket was published, then merges main
        self.git('checkout', '-qb', 'feature', base)
        self.put('d.txt', 'diverge\n')
        self.git('add', 'd.txt')
        self.commit('diverge')
        self.git('merge', '-q', '-m', 'merge main', m)
        if tamper == 'modify':
            path = self.ticket_file(x)
            ticket = json.loads(path.read_text())
            ticket['summary'] = 'tampered inherited ticket'
            path.write_text(json.dumps(ticket))
            self.git('add', '.config/review-tickets')
            self.commit('tamper')
        elif tamper == 'delete':
            path = self.ticket_file(x)
            self.git('rm', '-q', str(path.relative_to(self.repo)))
            self.commit('delete inherited ticket')
        # new code + its own ticket
        self.put('c.txt', 'new code\n')
        self.git('add', 'c.txt')
        self.commit('new code c')
        c = self.git('rev-parse', 'HEAD').stdout.strip()
        self.new_ticket(c)
        tip = self.fill(c)
        self.git('update-ref', 'refs/remotes/origin/topic', base)  # old remote tip lacks the ticket
        return tip, x, c

    def test_published_ticket_inherited_from_mainline_is_not_new(self):
        self.setting('[push]\nrules=["review-ticket","llm-review"]\n')
        tip, x, c = self.feature_with_published_ticket()
        url = 'https://example.invalid/x.git'
        p = self.push_check(tip, old=self.base, remote='origin', url=url)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('PASS review-ticket', p.stderr)
        self.assertIn('PASS llm-review', p.stderr)
        # the mainline may advance after the feature merged it: inheritance still holds
        self.git('checkout', '-q', 'main')
        self.put('ahead.txt', 'mainline moved\n')
        self.git('add', 'ahead.txt')
        self.commit('mainline advanced')
        self.git('update-ref', 'refs/remotes/origin/main', self.git('rev-parse', 'HEAD').stdout.strip())
        self.git('checkout', '-q', 'feature')
        self.assertEqual(self.push_check(tip, old=self.base, remote='origin', url=url).returncode, 0)
        # fetchurl/pushurl 分离时 hook 收到的是 pushurl，与 pushurl 一致即可继承
        self.git('config', 'remote.origin.pushurl', 'https://push.invalid/x.git')
        p = self.push_check(tip, old=self.base, remote='origin', url='https://push.invalid/x.git')
        self.assertEqual(p.returncode, 0, p.stderr)
        # pushing through a URL that does not match the tracking refs grants no exemption
        p = self.push_check(tip, old=self.base, remote='origin', url='https://elsewhere.invalid/y.git')
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('E-TICKET-INVALID', p.stderr)

    def test_inherited_ticket_tampering_and_deletion_still_fail(self):
        self.setting('[push]\nrules=["review-ticket"]\n')
        url = 'https://example.invalid/x.git'
        for tamper in ('modify', 'delete'):
            with self.subTest(tamper):
                tip, x, c = self.feature_with_published_ticket(tamper=tamper)
                p = self.push_check(tip, old=self.base, remote='origin', url=url)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn('E-TICKET-PUBLISHED', p.stderr, (tamper, p.stderr))
                # control: the same push without tampering passes
        tip, x, c = self.feature_with_published_ticket()
        self.assertEqual(self.push_check(tip, old=self.base, remote='origin', url=url).returncode, 0)

    def test_new_branch_push_exclusion_requires_matching_push_url(self):
        """Pushing a commit already on the fetch remote as a new branch validates nothing
        only when the push URL matches the tracking refs; a mismatched push target must
        validate the full history instead of inheriting the exclusion."""
        self.setting('[push]\nrules=["review-ticket"]\n')
        self.git('remote', 'add', 'origin', 'https://example.invalid/x.git')
        self.put('seed.txt', 'changed\n')
        self.git('add', 'seed.txt')
        self.commit('code without ticket')  # simulates content that reached the remote unchecked
        tip = self.git('rev-parse', 'HEAD').stdout.strip()
        self.git('update-ref', 'refs/remotes/origin/main', tip)
        # matching push target: the content is published already, nothing new to validate
        p = self.push_check(tip, old='0' * 40, remote='origin', url='https://example.invalid/x.git')
        self.assertEqual(p.returncode, 0, p.stderr)
        # mismatched push target: full history is validated, the unticketed commit is rejected
        p = self.push_check(tip, old='0' * 40, remote='origin', url='https://elsewhere.invalid/y.git')
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('E-TICKET-MISSING', p.stderr)

    def test_merged_duplicate_published_tickets_are_rejected(self):
        """Two branches may each publish one ticket for the same commit at different date
        paths; merging them must not let either copy inherit, because the merged tip then
        carries two tickets for one commit."""
        self.setting('[push]\nrules=["review-ticket"]\n')
        self.git('remote', 'add', 'origin', 'https://example.invalid/x.git')
        url = 'https://example.invalid/x.git'
        self.put('x.txt', 'code x\n')
        self.git('add', 'x.txt')
        self.commit('code x')
        x = self.git('rev-parse', 'HEAD').stdout.strip()
        # branch A: ticket for X at today's date path
        self.new_ticket(x)
        ta = self.fill(x)
        original = self.ticket_file(x).read_text()
        self.git('update-ref', 'refs/remotes/origin/a', ta)
        # branch B: same review recorded at a different date path
        self.git('checkout', '-qb', 'branch-b', x)
        ticket = json.loads(original)
        other_date = '2026-12-01'
        ticket['date'] = other_date
        other = self.repo / '.config/review-tickets' / other_date / f'{x}.json'
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text(json.dumps(ticket))
        self.git('add', '.config/review-tickets')
        self.commit('ticket on other date')
        tb = self.git('rev-parse', 'HEAD').stdout.strip()
        self.git('update-ref', 'refs/remotes/origin/b', tb)
        # merge both published branches: tip carries both paths
        self.git('checkout', '-qb', 'feature', x)
        self.git('merge', '-q', '-m', 'merge a', ta)
        self.git('merge', '-q', '-m', 'merge b', tb)
        tip = self.git('rev-parse', 'HEAD').stdout.strip()
        self.assertEqual(len(self.git('ls-tree', '-r', '--name-only', tip, '--', '.config/review-tickets').stdout.splitlines()), 2)
        p = self.push_check(tip, old='0' * 40, remote='origin', url=url)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('有多份 ticket', p.stderr)

    def test_published_ticket_copied_to_another_path_is_rejected(self):
        """Inheritance is decided per path: a byte-identical copy of a published ticket at a
        new path is a duplicate ticket for the same commit, never an inherited one."""
        self.setting('[push]\nrules=["review-ticket"]\n')
        url = 'https://example.invalid/x.git'
        tip, x, c = self.feature_with_published_ticket()
        original = self.ticket_file(x)
        copy_path = self.repo / '.config/review-tickets' / '2026-12-08' / f'{x}.json'
        copy_path.parent.mkdir(parents=True, exist_ok=True)
        copy_path.write_text(original.read_text())
        self.git('add', '.config/review-tickets')
        self.commit('duplicate ticket copy')
        p = self.push_check(self.git('rev-parse', 'HEAD').stdout.strip(), old=self.base,
                            remote='origin', url=url)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('有多份 ticket', p.stderr)

    def test_unpublished_ticket_for_out_of_history_commit_is_rejected(self):
        """New tickets never skip validation: a copy of a published ticket under another
        path, or a ticket for an object outside the push history, is not inherited."""
        self.setting('[push]\nrules=["review-ticket"]\n')
        tip, x, c = self.feature_with_published_ticket()
        phantom = self.git('commit-tree', '4b825dc642cb6eb9a060e54bf8d69288fbee4904',
                           '-m', 'not in push history').stdout.strip()
        path = self.repo / '.config/review-tickets' / '2026-12-09' / f'{phantom}.json'
        ticket = json.loads(self.ticket_file(c).read_text())
        ticket.update(commit=phantom)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(ticket))
        self.git('add', '.config/review-tickets')
        self.commit('phantom ticket')
        p = self.push_check(self.git('rev-parse', 'HEAD').stdout.strip(), old=self.base,
                            remote='origin', url='https://example.invalid/x.git')
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('E-TICKET-INVALID', p.stderr)
        self.assertIn('不在本次推送目标的历史中', p.stderr)

    def test_published_ticket_cannot_be_modified_deleted_or_tampered_with_code(self):
        for rules in ('review-ticket', 'review-gate'):
            with self.subTest(rules):
                self.git('reset', '-q', '--hard', self.base)
                self.setting(f'[push]\nrules=["{rules}"]\n')
                code = self.candidate()
                self.new_ticket(code)
                tip = self.fill(code)
                # The ticket of `code` is now published at the remote tip `tip`;
                # every tamper case below is a later fast-forward push of its own.
                path = self.ticket_file(code)
                rel = str(path.relative_to(self.repo))
                for name in ('modify', 'delete', 'modify mixed with new code'):
                    with self.subTest(name):
                        if name == 'delete':
                            self.git('rm', '-q', rel)
                        else:
                            tampered = json.loads(path.read_text())
                            tampered['summary'] = 'tampered after publication'
                            path.write_text(json.dumps(tampered))
                            self.git('add', rel)
                        if name == 'modify mixed with new code':
                            self.put('seed.txt', 'tampered push\n')
                            self.git('add', 'seed.txt')
                        self.commit(name)
                        p = self.push_check(self.git('rev-parse', 'HEAD').stdout.strip(), old=tip)
                        self.assertIn('E-TICKET-PUBLISHED', p.stderr, (name, rules, p.stderr))
                        self.git('reset', '-q', '--hard', tip)
                # control: a brand-new ticket added in its own fast-forward push is still accepted
                if rules == 'review-ticket':
                    self.put('seed.txt', 'second change\n')
                    self.git('add', 'seed.txt')
                    self.commit('second change')
                    code2 = self.git('rev-parse', 'HEAD').stdout.strip()
                    self.new_ticket(code2, base=code)
                    tip2 = self.fill(code2)
                    p = self.push_check(tip2, old=tip)
                    self.assertEqual(p.returncode, 0, ('首次补票必须仍然放行', p.stderr))
                self.git('reset', '-q', '--hard', self.base)

    def test_deleted_ref_and_new_ticket_guards(self):
        self.setting('[push]\nrules=["review-ticket"]\n')
        self.assertEqual(self.push_check('0' * 40).returncode, 0)
        code = self.candidate()
        self.assertIn('strict ancestor', self.new_ticket(code, base=code, ok=False).stderr)
        self.new_ticket(code)
        self.assertIn('already exists', self.new_ticket(code, ok=False).stderr)


    def test_cli_skip_and_bad_push_input(self):
        self.put('hello.hpp', '// bad\n')
        self.git('add', 'hello.hpp')
        self.run_cmd(sys.executable, '-I', str(self.tools / 'stages/commit/main.py'),
                     '--skip-rules', 'comment-form')
        p = self.run_cmd(sys.executable, '-I', str(self.tools / 'stages/push/main.py'),
                         input='invalid\n', ok=False)
        self.assertEqual(p.returncode, 2)


if __name__ == '__main__':
    unittest.main()
