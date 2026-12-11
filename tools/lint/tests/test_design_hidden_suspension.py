"""CLI evidence for configured C++17 hidden-suspension boundaries."""
import json
import sys
import unittest

from _support import GitCase, lint_entry
from design_fixtures import design_config


KEY = 'design.hidden-suspension'
CONFIG = f'''[design."{KEY}"]
roots = ['api.cc']
boundaries = ['api.hpp', 'added_api.hpp']
anchors = [{{symbol = 'demo::Wait', contract = 'contract.md:1', arity = 0}}]
'''
HEADER = '''#pragma once
namespace bbt::coroutine::detail {
template<class T> struct AsyncOperation {};
}
namespace demo {
enum class CloseMode { Seal, Drain };
int Close(CloseMode mode);
int Pure();
bbt::coroutine::detail::AsyncOperation<int> ReadAsync();
int ReadDeferred();
}
'''
SOURCE = '''#include "api.hpp"

namespace demo {
static void Wait() {}
static void Delegate() { Wait(); }
int Close(CloseMode mode) {
    if (mode == CloseMode::Drain) Delegate();
    return 1;
}
int Pure() { return 2; }
bbt::coroutine::detail::AsyncOperation<int> ReadAsync() { Delegate(); return {}; }
int ReadDeferred() {
    auto later = [] { Delegate(); };
    (void)later;
    return 3;
}
}
'''


class HiddenSuspensionCLI(GitCase):
    def fixture(self, *, design_extra='', rule_extra='', header=HEADER, source=SOURCE):
        self.cfg = self.put('.config/lint.toml', design_config(
            rules=(KEY,), extra=design_extra + CONFIG + rule_extra), root=self.repo)
        self.put('api.hpp', header, root=self.repo)
        self.put('api.cc', source, root=self.repo)
        self.put('contract.md', 'demo::Wait may suspend the current coroutine.\n',
                 root=self.repo)
        self.commit_all('declare suspension contract and API')
        return self.git('rev-parse', 'HEAD').stdout.strip()

    def report(self, *, baseline=None):
        args = [sys.executable, '-I', str(lint_entry(self.tools)),
                '--root', str(self.repo), '--design', '--check', KEY,
                '--config', str(self.cfg), '--format', 'json']
        if baseline is not None:
            args += ['--baseline', baseline]
        head = self.git('rev-parse', 'HEAD').stdout
        self.assertEqual(self.git('status', '--porcelain').stdout, '')
        proc = self.run_cmd(*args, cwd=self.repo)
        self.assertEqual(self.git('rev-parse', 'HEAD').stdout, head)
        self.assertEqual(self.git('status', '--porcelain').stdout, '')
        self.assertTrue(proc.stdout.strip(), f'rc={proc.returncode}: {proc.stderr}')
        return proc, json.loads(proc.stdout)

    def rows(self, report, status=None):
        return [row for row in report['findings']
                if row['key'] == KEY and (status is None or row['status'] == status)]

    def check(self, report):
        (check,) = [row for row in report['checks'] if row['key'] == KEY]
        return check

    def assert_gap(self, report, code):
        coverage = report['coverage']
        self.assertIs(coverage['complete'], False, coverage)
        self.assertIn((KEY, code), {(row['key'], row['code'])
                                   for row in coverage['missing_inputs']}, coverage)
        self.assertEqual(self.rows(report, 'violation'), [])

    def test_inventory_follows_delegate_but_not_deferred_lambda(self):
        self.fixture()
        proc, report = self.report()
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        self.assertIs(report['coverage']['complete'], True, report['coverage'])
        self.assertEqual(self.check(report)['class'], 'clue')
        rows = self.rows(report, 'candidate')
        # Private helpers, the async-returning API, and an uncalled lambda
        # must not be candidates. A mode parameter does not make Close a violation.
        self.assertEqual([row['symbol'] for row in rows], ['demo::Close'], rows)
        self.assertEqual(self.rows(report, 'violation'), [])
        facts = rows[0]['facts']
        self.assertEqual(facts['delta'], 'inventory')
        self.assertEqual(facts['declaration']['path'], 'api.hpp')
        self.assertEqual(facts['return_type'], 'int')
        self.assertEqual([step['name'] for step in facts['path']], ['Delegate', 'Wait'])
        self.assertEqual(facts['unresolved'], [])

    def test_baseline_distinguishes_unchanged_changed_and_added_declarations(self):
        # A non-source suffix does not rule out a transitive build input.
        source = '#if __has_include("flags.txt")\n#include "flags.txt"\n#endif\n' + SOURCE
        baseline = self.fixture(source=source)
        with self.subTest(change='same tree'):
            proc, report = self.report(baseline='HEAD')
            self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
            self.assertEqual(self.deltas(report), {'demo::Close': ('existing', False)})

        self.put('flags.txt', '#define DEMO_FEATURE 1\n', root=self.repo)
        self.commit_all('add an include input without changing observed path files')
        with self.subTest(change='non-source-suffix include'):
            proc, report = self.report(baseline=baseline)
            self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
            self.assertEqual(self.deltas(report), {'demo::Close': ('unknown', False)})

        self.put('added_api.hpp', '#pragma once\nnamespace demo { int ReadNew(); }\n',
                 root=self.repo)
        self.put('api.cc', '#include "added_api.hpp"\n' +
                 source.replace('int Pure() { return 2; }',
                                'int Pure() { Delegate(); return 2; }') +
                 'int demo::ReadNew() { Delegate(); return 4; }\n', root=self.repo)
        self.commit_all('add an API and introduce a path in an existing API')
        proc, report = self.report(baseline=baseline)
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        self.assertEqual(self.deltas(report), {'demo::Close': ('unknown', True),
                                               'demo::Pure': ('unknown', True),
                                               'demo::ReadNew': ('new', True)})

    def deltas(self, report):
        self.assertEqual(self.rows(report, 'violation'), [])
        return {row['symbol']: (row['facts']['delta'], row['facts']['affected'])
                for row in self.rows(report, 'candidate')}

    def test_missing_configured_build_db_is_not_a_violation(self):
        self.fixture(design_extra='cdb = "absent.json"\n')
        proc, report = self.report()
        self.assertEqual(proc.returncode, 2, (proc.stdout, proc.stderr))
        self.assert_gap(report, 'NO_BUILD_DB')
        self.assertEqual(self.rows(report, 'candidate'), [])

    def test_unavailable_baseline_is_not_a_new_violation(self):
        self.fixture()
        proc, report = self.report(baseline='1' * 40)
        self.assertEqual(proc.returncode, 2, (proc.stdout, proc.stderr))
        self.assert_gap(report, 'NO_HISTORY')
        for row in self.rows(report, 'candidate'):
            self.assertEqual(row['facts']['delta'], 'unknown', row)

    def test_unresolved_subject_call_is_reported_with_known_path(self):
        self.fixture(
            rule_extra="subjects = ['demo::Close', 'demo::Delegate', 'demo::Forward']\n",
            header=HEADER.replace('int Close(CloseMode mode);',
                                  'int Close(CloseMode mode);\nvoid Forward();'),
            source=SOURCE.replace('if (mode == CloseMode::Drain) Delegate();',
                                  'if (mode == CloseMode::Drain) Delegate();\n'
                                  '    else Forward();'))
        _, report = self.report()
        self.assertEqual(self.rows(report, 'violation'), [])
        rows = self.rows(report, 'candidate')
        self.assertEqual([row['symbol'] for row in rows], ['demo::Close'], report)
        self.assertEqual([step['name'] for step in rows[0]['facts']['path']],
                         ['Delegate', 'Wait'])
        with self.subTest(evidence='coverage'):
            self.assert_gap(report, 'CALL_UNRESOLVED')
        with self.subTest(evidence='candidate'):
            self.assertEqual((rows[0]['missing'],
                              [step['name'] for step in rows[0]['facts']['unresolved']]),
                             (['CALL_UNRESOLVED'], ['Forward']), rows[0])


if __name__ == '__main__':
    unittest.main()
