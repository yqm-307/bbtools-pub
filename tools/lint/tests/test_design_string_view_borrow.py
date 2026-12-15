"""Check local string_view behavior with real clangd; C++ fixtures are never run.

The local b22 case follows Safe C commit 19a12260d5981746c9125b0f1b85d2a18f81db62.
Its result does not establish whether the original sample produces a diagnostic.
"""

import json
import unittest

from test_design_vector_borrow import (B01, VECTOR_CHAINS, VECTOR_KEY, BorrowFixture)


VIEW_KEY = 'design.string-view-invalidation'
B22 = '''#include <string>
#include <string_view>
char old_view() {
    std::string s = "hello";         // owner
    std::string_view sv = s;          // borrow
    s += std::string(100, 'x');       // change
    return sv[0];                     // use
}
'''
VIEW_CONTROLS = '''#include <string>
#include <string_view>
char new_view() {
    std::string s = "hello";
    s += std::string(100, 'x');
    std::string_view sv = s;
    return sv[0];
}
char different_owner() {
    std::string s = "hello", other = "world";
    std::string_view sv = s;
    other += std::string(100, 'x');
    return sv[0];
}
char copy_string() {
    std::string s = "hello";
    std::string copy = s;
    s += std::string(100, 'x');
    return copy[0];
}
'''
VIEW_FILES = {'b22-view-append.cpp': B22, 'string-view-controls.cpp': VIEW_CONTROLS}
VIEW_CHAINS = {'b22-view-append.cpp': [('owner', 'borrow', 'change', 'use')]}


class StringViewBorrowAcceptance(BorrowFixture):
    def test_view_assignment_rebinds_instead_of_using_old_borrow(self):
        rebound = 'view-rebound.cpp'
        files = {'b22-view-append.cpp': B22, rebound: B22.replace(
            '    return sv[0];',
            '    sv = std::string_view{s};\n    return sv[0];',
        )}
        self.fixture(files, VIEW_KEY)
        p = self.run_lint('--design', '--check', VIEW_KEY, '--format', 'json')
        self.assertEqual(p.returncode, 2, (p.stdout, p.stderr))
        self.assertTrue(p.stdout.strip(), p.stderr)
        report = json.loads(p.stdout)
        self.assertCountEqual(report['coverage']['tus'], list(files))
        # Keep the known positive: treating assignment as an irrelevant write
        # may falsely report the rebound view; dropping all view analysis also fails.
        self.assert_chains(report, VIEW_KEY, files, VIEW_CHAINS)
        gaps = report['coverage']['missing_inputs']
        self.assert_gaps(report, VIEW_KEY, (rebound,))
        self.assertEqual({(row['key'], row['code']) for row in gaps},
                         {(VIEW_KEY, 'BORROW_FLOW')})

    def test_independent_enablement_and_shared_real_analyzer(self):
        good_vector = 'b01-push-back.cpp'
        files = {good_vector: B01, **VIEW_FILES}
        findings = []
        cases = ((VECTOR_KEY,), (VIEW_KEY,), (VECTOR_KEY, VIEW_KEY))
        for selected in cases:
            with self.subTest(enabled=selected):
                self.fixture(files, *selected)
                report = self.report(clangd_starts=1)
                for key, alias, chains in ((VECTOR_KEY, 'B01', {good_vector: VECTOR_CHAINS[good_vector]}),
                                           (VIEW_KEY, 'B22', VIEW_CHAINS)):
                    enabled = key in selected
                    self.assert_check(report, key, 'candidate' if enabled else 'disabled')
                    check = next(row for row in report['checks'] if row['key'] == key)
                    self.assertEqual(check['source_ref'], alias)
                    self.assert_chains(report, key, files, chains if enabled else {})
                self.assertCountEqual(report['coverage']['tus'], list(files))
                self.assertEqual(report['coverage']['missing_inputs'], [])
                if len(selected) == 2:
                    # The unfiltered inventory includes disabled legacy checks.
                    legacy = [row for row in report['checks'] if row['key'] not in selected]
                    self.assertTrue(legacy)
                    for row in legacy:
                        self.assertEqual((row['enabled'], row['status']), (False, 'disabled'))
                    self.assertCountEqual(report['coverage']['disabled'],
                                          [row['key'] for row in legacy])
                    self.assertEqual(report['coverage']['partial'], [])
                    self.assertEqual(report['coverage']['manual_pending'], [])
                    self.assertIs(report['coverage']['complete'], False)
                    self.assertCountEqual(report['findings'], findings)

                    scoped = self.report(selected, clangd_starts=1)
                    self.assertEqual(scoped['checks'], [row for row in report['checks']
                                                       if row['key'] in selected])
                    self.assertIs(scoped['coverage']['complete'], True)
                    self.assertEqual(scoped['coverage']['disabled'], [])
                    self.assertCountEqual(scoped['coverage']['tus'], list(files))
                    self.assertCountEqual(scoped['findings'], findings)
                else:
                    findings.extend(report['findings'])

    def test_trial_check_requires_its_own_real_database(self):
        self.put_tree({'b22-view-append.cpp': B22})
        self.put_design_config(rules=(VIEW_KEY,))
        report = self.report((VIEW_KEY,), status=2, clangd_starts=0)
        self.assert_gaps(report, VIEW_KEY, ('b22-view-append.cpp',))
        self.assertEqual(report['findings'], [])


if __name__ == '__main__':
    unittest.main()
