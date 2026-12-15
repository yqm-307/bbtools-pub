"""Vector borrow checks with real clangd; C++ fixtures are never run.

Local b01/g17 controls follow Safe C commit 19a12260d5981746c9125b0f1b85d2a18f81db62.
These checks test local behavior, not whether the original samples produce diagnostics.
"""

import json
import os
import re
import shutil
import sys
import unittest
from copy import deepcopy

from _support import lint_entry
from design_fixtures import CDB_DEFAULT, DesignCase, design_config


VECTOR_KEY = 'design.vector-borrow-invalidation'
B01 = '''#include <vector>
int old_reference() {
    std::vector<int> v{1};  // owner
    int& x = v[0];          // borrow
    v.push_back(2);         // change
    return x;              // use
}
'''
G17 = '''#include <vector>
int reacquired_reference() {
    std::vector<int> v{1};
    v.push_back(2);
    int& x = v[0];
    return x;
}
'''
VECTOR_CONTROLS = '''#include <vector>
int read_int(int value) { return value; }

int reserved() {
    std::vector<int> v{1};    // owner reserved
    v.reserve(100);
    auto& x = v.front();     // borrow reserved
    v.push_back(2);           // change reserved
    int a = read_int(x);     // use argument
    v.push_back(3);
    return a + x;            // use return
}
int reference_assignment() {
    std::vector<int> v{1};    // owner assigned
    int& x = v[0];           // borrow assigned
    x = 7;                   // assigns through the reference, never rebinds
    v.push_back(2);           // change assigned
    return x;                // use assigned
}
int copy_value() {
    std::vector<int> v{1};
    int x = v[0];
    v.push_back(2);
    return x;
}
long conversion_binds_temporary() {
    std::vector<int> v{1};
    const long& x = v[0];
    v.push_back(2);
    return x;
}
int another_owner() {
    std::vector<int> v{1}, other{2};
    auto& x = v.front();
    other.push_back(3);
    return x;
}
int earlier_read() {
    std::vector<int> v{1};
    int& x = v[0];
    int value = x;
    v.push_back(2);
    return value;
}
int shadowed_owner() {
    std::vector<int> v{1};
    int& x = v[0];
    {
        std::vector<int> v{2};
        v.push_back(3);
        (void)x;
    }
    return x;
}
int shadowed_borrow() {
    std::vector<int> v{1};
    int& x = v[0];
    v.push_back(2);
    {
        int x = 3;
        return x;
    }
}
namespace custom {
struct vector {
    int value{1};
    int& front() { return value; }
    void push_back(int) {}
};
}
int unrelated_type() {
    custom::vector v;
    auto& x = v.front();
    v.push_back(2);
    return x;
}
'''
BRANCH = '''#include <vector>
int mutually_exclusive(bool change) {
    std::vector<int> v{1};
    auto& x = v.front();
    if (change) {
        v.push_back(2);
        return 0;
    } else {
        return x;
    }
}
'''

GOTO = '''#include <vector>
int jumps_over_change() {
    std::vector<int> v{1};
    int& x = v[0];
    goto skip;
    v.push_back(2);
skip: ;
    return x;
}
'''

VECTOR_FILES = {'b01-push-back.cpp': B01, 'g17-ref-reacquire.cpp': G17,
                'vector-controls.cpp': VECTOR_CONTROLS}
VECTOR_CHAINS = {
    'b01-push-back.cpp': [('owner', 'borrow', 'change', 'use')],
    'vector-controls.cpp': [
        ('owner reserved', 'borrow reserved', 'change reserved', 'use argument'),
        ('owner reserved', 'borrow reserved', 'change reserved', 'use return'),
        ('owner assigned', 'borrow assigned', 'change assigned', 'use assigned'),
    ],
}


def cdb_entry(root, name, *flags, driver='/usr/bin/c++'):
    path = str(root / name)
    return {'directory': str(root), 'file': path,
            'arguments': [driver, '-std=c++17', *flags, '-c', path, '-o', path + '.o']}


def invariant_report(report):
    """Mask only localizable prose; preserve schema, source evidence and example code."""
    result = deepcopy(report)
    for row in result['findings']:
        if 'message' in row:
            row['message'] = None
    for guide in result.get('guidance', {}).values():
        for field in guide.keys() & {'title', 'why', 'caveats'}:
            guide[field] = None
        for solution in guide['solutions']:
            for field in solution.keys() & {'intent', 'advice'}:
                solution[field] = None
    return result


class BorrowFixture(DesignCase):
    def setUp(self):
        super().setUp()
        self.clangd = shutil.which('clangd')
        self.assertTrue(self.clangd, 'real clangd is required for borrow acceptance tests')

    def write_database(self, entries):
        self.put(CDB_DEFAULT, json.dumps(entries))

    def fixture(self, files, *keys, extra=''):
        self.put_tree(files)
        self.write_database([cdb_entry(self.root, name) for name in files])
        self.put('.config/lint.toml', design_config(rules=keys, cdb=True) + extra)

    def run_lint(self, *args, observe=False):
        source_before = {p: p.read_bytes() for p in self.root.rglob('*.cpp')}
        tool = str(lint_entry(self.tools))
        launcher = [tool]
        if observe:
            # Observe the real CLI's process boundary without replacing clangd or its AST.
            launcher = ['-c', '''import os, runpy, sys
script = sys.argv.pop(1)
sys.argv[0] = script
def audit(event, args):
    if event == 'subprocess.Popen':
        print('QA_POPEN ' + os.path.realpath(args[0]), file=sys.stderr)
sys.addaudithook(audit)
runpy.run_path(script, run_name='__main__')
''', tool]
        p = self.run_cmd(sys.executable, '-I', *launcher, '--root', str(self.root),
                         '--config', str(self.root / '.config/lint.toml'), *args, timeout=30)
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob('*.cpp')}, source_before)
        return p

    def report(self, keys=(), *, status=0, clangd_starts=None, lang='en'):
        options = [arg for key in keys for arg in ('--check', key)]
        p = self.run_lint('--design', '--format', 'json', '--lang', lang, *options,
                          observe=clangd_starts is not None)
        self.assertEqual(p.returncode, status, (p.stdout, p.stderr))
        self.assertTrue(p.stdout.strip(), f'design report missing: {p.stderr}')
        if clangd_starts is not None:
            launched = [line.removeprefix('QA_POPEN ') for line in p.stderr.splitlines()
                        if line.startswith('QA_POPEN ')]
            self.assertEqual(launched, [os.path.realpath(self.clangd)] * clangd_starts)
        return json.loads(p.stdout)

    def assert_check(self, report, key, status):
        observed = [row for row in report['checks'] if row['key'] == key]
        self.assertEqual(len(observed), 1, observed)
        self.assertEqual(observed[0]['class'], 'clue')
        self.assertIs(observed[0]['enabled'], status != 'disabled')
        self.assertEqual(observed[0]['status'], status, observed)
        self.assertNotRegex(observed[0]['source_ref'], r'^R\d')
        self.assertTrue(observed[0]['source_ref'])

    def assert_chains(self, report, key, files, chains):
        expected = {}
        for name, sets in chains.items():
            markers = {line.partition('// ')[2].strip(): n
                       for n, line in enumerate(files[name].splitlines(), 1) if '// ' in line}
            for chain in sets:
                sites = {edge: markers[marker]
                         for edge, marker in zip(('owner', 'borrow', 'change', 'use'), chain)}
                expected[name, sites['use']] = sites
        rows = [row for row in report['findings'] if row['key'] == key]
        self.assertCountEqual([(row['file'], row['line']) for row in rows], list(expected))
        for row in rows:
            with self.subTest(key=key, file=row['file'], line=row['line']):
                self.assertEqual((row['status'], row['severity']), ('candidate', 'warn'))
                for edge, line in expected[row['file'], row['line']].items():
                    evidence = row['facts'][edge]
                    self.assertEqual((evidence['path'], evidence['line']), (row['file'], line))
        return rows

    def assert_gaps(self, report, key, files):
        self.assert_check(report, key, 'uncovered')
        self.assertIs(report['coverage']['complete'], False)
        gaps = [row for row in report['coverage']['missing_inputs'] if row['key'] == key]
        for file in files:
            self.assertTrue(any(file in gap['detail'] for gap in gaps), (file, gaps))
        self.assertTrue(all(gap['code'] and gap['detail'] for gap in gaps), gaps)


class VectorBorrowAcceptance(BorrowFixture):
    def test_omitted_empty_and_filtered_disabled_do_not_start_clangd(self):
        self.fixture({'b01-push-back.cpp': B01}, VECTOR_KEY)
        for design in ('', '[design]\nrules = []\n'):
            config = design_config().partition('[design]')[0] + design
            self.put('.config/lint.toml', config)
            for keys in ((), (VECTOR_KEY,)):
                with self.subTest(design=design, keys=keys):
                    report = self.report(keys, clangd_starts=0)
                    self.assert_check(report, VECTOR_KEY, 'disabled')
                    self.assertEqual(report['findings'], [])
                    self.assertEqual(report['coverage']['tus'], [])
                    self.assertEqual(report['coverage']['missing_inputs'], [])

    def test_complete_chains_controls_and_language(self):
        self.fixture(VECTOR_FILES, VECTOR_KEY)
        en = self.report((VECTOR_KEY,), clangd_starts=1)
        self.assert_check(en, VECTOR_KEY, 'candidate')
        self.assertEqual(en['checks'][0]['source_ref'], 'B01')
        self.assertIs(en['coverage']['complete'], True)
        self.assertCountEqual(en['coverage']['tus'], list(VECTOR_FILES))
        rows = self.assert_chains(en, VECTOR_KEY, VECTOR_FILES, VECTOR_CHAINS)
        for row in rows:
            message = row['message'].lower()
            self.assertRegex(message, r'(may|might|could|possible).*reallocat')
            self.assertRegex(message, r'cop(y|ied)|reacquir|re-acquir|take a (new|fresh)|retak')

        zh = self.report((VECTOR_KEY,), lang='zh')
        for row in zh['findings']:
            self.assertRegex(row['message'], r'可能.*(扩容|重分配|重新分配|失效)')
            self.assertRegex(row['message'], r'复制|拷贝|重新(取|获取|绑定)')
        self.assertEqual(invariant_report(en), invariant_report(zh),
                         'only diagnostic and guidance wording is localized')

        diagnostic = self.run_lint('--design', '--check', VECTOR_KEY, '--lang', 'zh',
                                   '--format', 'diagnostic')
        self.assertEqual(diagnostic.returncode, 0, (diagnostic.stdout, diagnostic.stderr))
        headers = re.findall(r'^([^\n:]+):(\d+): 候选 \[' + re.escape(VECTOR_KEY) + r'\]',
                             diagnostic.stdout, re.MULTILINE)
        self.assertCountEqual([(name, int(line)) for name, line in headers],
                              [(row['file'], row['line']) for row in rows])

    def test_mixed_coverage_keeps_candidates_without_guessing(self):
        good = 'b01-push-back.cpp'
        files = {good: B01, 'no-command.cpp': B01, 'conflict.cpp': B01,
                 'parse-error.cpp': B01 + '\n#error QA_EXPECTED_PARSE_ERROR\n',
                 'untrusted-option.cpp': B01, 'branch.cpp': BRANCH, 'goto.cpp': GOTO,
                 'excluded.cpp': B01}
        self.fixture(files, VECTOR_KEY, extra='[scope]\nexclude = ["excluded.cpp"]\n')
        sentinel = self.root / 'driver-executed'
        driver = self.put('driver', '#!/bin/sh\ntouch "' + str(sentinel) + '"\n')
        driver.chmod(0o700)
        self.write_database([
            cdb_entry(self.root, good, driver=str(driver)),
            cdb_entry(self.root, 'conflict.cpp', '-DQA_MODE=1'),
            cdb_entry(self.root, 'conflict.cpp', '-DQA_MODE=2'),
            cdb_entry(self.root, 'parse-error.cpp'),
            cdb_entry(self.root, 'untrusted-option.cpp', '@untrusted.rsp', driver=str(driver)),
            cdb_entry(self.root, 'branch.cpp'), cdb_entry(self.root, 'goto.cpp'),
            cdb_entry(self.root, 'excluded.cpp'),
        ])
        report = self.report((VECTOR_KEY,), status=2, clangd_starts=1)
        with self.subTest(evidence='valid candidate only'):
            self.assert_chains(report, VECTOR_KEY, files, {good: VECTOR_CHAINS[good]})
        with self.subTest(evidence='coverage gaps'):
            self.assert_gaps(report, VECTOR_KEY,
                             ('no-command.cpp', 'conflict.cpp', 'parse-error.cpp',
                              'untrusted-option.cpp', 'branch.cpp', 'goto.cpp'))
            self.assertTrue(any(row['key'] == VECTOR_KEY and row['code'] == 'BORROW_FLOW'
                                and 'goto.cpp' in row['detail']
                                for row in report['coverage']['missing_inputs']))
        self.assertCountEqual(report['coverage']['tus'], [good, 'branch.cpp', 'goto.cpp'])
        self.assertEqual(report['coverage']['files_scanned'], len(files) - 1)
        self.assertNotIn('excluded.cpp', json.dumps(report['coverage']))
        self.assertFalse(sentinel.exists(), 'build database driver must not execute')
        self.assertEqual(list(self.root.rglob('*.o')), [], 'output targets must not be written')

    def test_no_database_never_uses_old_guessing_fallback(self):
        self.put_tree({'b01-push-back.cpp': B01})
        for configured in (False, True):
            with self.subTest(explicit_missing_path=configured):
                self.put_design_config(rules=(VECTOR_KEY,), cdb=configured)
                report = self.report((VECTOR_KEY,), status=2, clangd_starts=0)
                self.assert_gaps(report, VECTOR_KEY, ('b01-push-back.cpp',))
                self.assertEqual(report['coverage']['tus'], [])
                self.assertEqual(report['findings'], [])

    def test_analyzer_unavailable_or_unresponsive_is_uncovered(self):
        self.fixture({'b01-push-back.cpp': B01}, VECTOR_KEY)
        config = self.root / '.config/lint.toml'
        config.write_text(config.read_text().replace('timeout_seconds = 60', 'timeout_seconds = 1'))
        empty_path = self.base / 'empty-path'
        empty_path.mkdir()
        timeout_path = self.base / 'timeout-path'
        timeout_path.mkdir()
        # Deliberate no-LSP fault injection; only happy paths use real clangd results.
        fake = timeout_path / 'clangd'
        fake.write_text(f'#!{sys.executable}\nimport time\ntime.sleep(30)\n')
        fake.chmod(0o700)
        for path in (empty_path, timeout_path):
            with self.subTest(path=path.name):
                self.env['PATH'] = str(path)
                report = self.report((VECTOR_KEY,), status=2)
                self.assert_gaps(report, VECTOR_KEY, ('b01-push-back.cpp',))
                self.assertEqual(report['coverage']['tus'], [])
                self.assertEqual(report['findings'], [])


if __name__ == '__main__':
    unittest.main()
