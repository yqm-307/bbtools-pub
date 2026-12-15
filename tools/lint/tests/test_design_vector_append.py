"""Local C++17 vector append equivalents, parsed by real clangd, never run."""

from test_design_borrow_batch import (
    BATCH_FILES, CHAIN, CHAINS as OLD_CHAINS, CHECKS as OLD_CHECKS, OPERATIONS as OLD_OPERATIONS,
    vector_case,
)
from test_design_vector_borrow import VECTOR_KEY, BorrowFixture


EMPLACE_KEY = 'design.vector-emplace-borrow'
RESULT_KEY = 'design.vector-emplace-result-borrow'
PUSH_KEY = 'design.vector-push-borrow'
APPEND_CHECKS = {'V03': EMPLACE_KEY, 'V04': RESULT_KEY, 'V05': PUSH_KEY}
ALL_CHECKS = {**OLD_CHECKS, **APPEND_CHECKS}

EMPLACE_FILES = {
    f'v03-{name}.cpp': vector_case(f'auto& r = v{access}', 'v.emplace_back(2)')
    for name, access in (('index', '[0]'), ('front', '.front()'), ('back', '.back()'), ('at', '.at(0)'))
}
RESULT_FILES = {
    f'v04-{operation}.cpp': vector_case('auto& r = v.emplace_back(2)', f'{{ v.{operation}(3); }}')
    for operation in ('push_back', 'emplace_back')
}
PUSH_FILES = {
    f'v05-{name}.cpp': vector_case(f'const auto& r = v.{access}', 'v.push_back(2)')
    for name, access in (('back', 'back()'), ('at', 'at(0)'))
}
# Legacy-only positives detect accidental widening of V05 and regressions in B01.
LEGACY_PUSH_FILES = {
    f'legacy-push-{name}.cpp': vector_case(f'auto& r = v{access}', 'v.push_back(2)')
    for name, access in (('index', '[0]'), ('front', '.front()'))
}

RESULT_ONLY = '''#include <vector>
int emplace_establishes_the_borrow() {
    std::vector<int> v{1};
    v.push_back(2);
    auto& r = v.emplace_back(3);
    return r;
}
'''

APPEND_CONTROLS = '''#include <vector>
int other_owner_emplace_result() {
    std::vector<int> v{1}, other{2};
    auto& inserted = v.emplace_back(3);
    other.push_back(4);
    other.emplace_back(5);
    return inserted;
}
int other_owner_element_refs() {
    std::vector<int> v{1}, other{2};
    auto& indexed = v[0];
    auto& last = v.back();
    other.emplace_back(3);
    other.push_back(4);
    return indexed + last;
}
int early_use_only_element() {
    std::vector<int> v{1};
    auto& old = v.at(0);
    int first = old;
    v.push_back(3);
    v.emplace_back(4);
    return first;
}
int early_use_only_emplace_result() {
    std::vector<int> v{1};
    auto& inserted = v.emplace_back(2);
    int value = inserted;
    v.push_back(3);
    v.emplace_back(4);
    return value;
}
int copies_and_conversion_temporary() {
    std::vector<int> v{1};
    auto copy = v.at(0);
    auto inserted = v.emplace_back(2);
    const long& temporary = v.back();
    v.push_back(3);
    v.emplace_back(4);
    return int(copy + inserted + temporary);
}
int bool_is_not_a_vector_element_reference() {
    std::vector<bool> v{true};
    const auto& proxy = v.back();
    v.push_back(false);
    v.emplace_back(true);
    return bool(proxy);
}
int bool_emplace_returns_a_proxy_value() {
    std::vector<bool> v{true};
    const auto& proxy = v.emplace_back(false);
    v.push_back(true);
    return bool(proxy);
}
std::vector<int> nonlocal{1};
int not_local(std::vector<int>& parameter) {
    auto& last = nonlocal.back();
    nonlocal.push_back(2);
    auto& front = parameter.front();
    parameter.emplace_back(2);
    auto& inserted = parameter.emplace_back(3);
    parameter.push_back(4);
    return last + front + inserted;
}
namespace custom {
struct vector {
    int value{1};
    int& back() { return value; }
    int& emplace_back(int) { return value; }
    void push_back(int) {}
};
}
int not_std_vector() {
    custom::vector v;
    auto& last = v.back();
    v.emplace_back(2);
    auto& inserted = v.emplace_back(3);
    v.push_back(4);
    return last + inserted;
}
'''
APPEND_FILES = {**EMPLACE_FILES, **RESULT_FILES, **PUSH_FILES, **LEGACY_PUSH_FILES,
                'v04-establish-only.cpp': RESULT_ONLY,
                'vector-append-controls.cpp': APPEND_CONTROLS}
APPEND_CHAINS = {EMPLACE_KEY: dict.fromkeys(EMPLACE_FILES, CHAIN),
                 RESULT_KEY: dict.fromkeys(RESULT_FILES, CHAIN),
                 PUSH_KEY: dict.fromkeys(PUSH_FILES, CHAIN)}
BATCH_CHAINS = {**OLD_CHAINS, **APPEND_CHAINS,
                VECTOR_KEY: {**OLD_CHAINS[VECTOR_KEY], **dict.fromkeys(LEGACY_PUSH_FILES, CHAIN)}}
OPERATIONS = {**OLD_OPERATIONS, EMPLACE_KEY: dict.fromkeys(EMPLACE_FILES, 'emplace_back'),
              RESULT_KEY: {f'v04-{op}.cpp': op for op in ('push_back', 'emplace_back')},
              PUSH_KEY: dict.fromkeys(PUSH_FILES, 'push_back')}

NESTED_FILES = {
    'nested-v03.cpp': vector_case('auto& r = v.front()', 'int n = (v.emplace_back(2), 0)', use='r + n'),
    'nested-v04.cpp': vector_case('auto& r = v.emplace_back(2)', 'auto& fresh = v.emplace_back(3)',
                                  use='r + fresh'),
    'nested-v04-same-declaration.cpp': '''#include <vector>
int example() {
    std::vector<int> v;
    int &r = v.emplace_back(1), n = (v.push_back(2), 0);
    return r+n;
}
''',
    'nested-v05.cpp': vector_case('auto& r = v.back()', 'int n = (v.push_back(2), 0)', use='r + n'),
}


class VectorAppendAcceptance(BorrowFixture):
    def assert_complete(self, report, files):
        self.assertCountEqual(report['coverage']['tus'], list(files))
        self.assertEqual(report['coverage']['missing_inputs'], [])
        self.assertIs(report['coverage']['complete'], True)

    def test_append_aliases_are_explicit_opt_in(self):
        self.fixture(APPEND_FILES)
        report = self.report(APPEND_CHECKS, clangd_starts=0)
        self.assertCountEqual([row['key'] for row in report['checks']], APPEND_CHECKS.values())
        for key in APPEND_CHECKS.values():
            self.assert_check(report, key, 'disabled')
        self.assertCountEqual(report['coverage']['disabled'], APPEND_CHECKS.values())
        self.assertEqual(report['coverage']['tus'], [])
        self.assertEqual(report['coverage']['missing_inputs'], [])
        self.assertEqual(report['findings'], [])
        self.assertNotIn('guidance', report)

    def test_append_chains_and_legacy_compatibility_in_shared_scan(self):
        files = {**BATCH_FILES, **APPEND_FILES}
        self.fixture(files, *OLD_CHECKS.values())
        old = self.report(OLD_CHECKS, clangd_starts=1)
        self.assert_complete(old, files)
        for key in OLD_CHECKS.values():
            self.assert_chains(old, key, files, BATCH_CHAINS[key])

        self.fixture(files, *ALL_CHECKS.values())
        combined = self.report(ALL_CHECKS, clangd_starts=1)
        self.assert_complete(combined, files)
        self.assertCountEqual([row['key'] for row in combined['checks']], ALL_CHECKS.values())
        self.assertTrue(all(row['key'] in ALL_CHECKS.values() for row in combined['findings']))
        for alias, key in ALL_CHECKS.items():
            with self.subTest(alias=alias):
                selected = old if alias in OLD_CHECKS else self.report((alias,), clangd_starts=1)
                self.assert_complete(selected, files)
                self.assert_check(selected, key, 'candidate')
                self.assertEqual([row for row in selected['checks'] if row['key'] == key],
                                 [row for row in combined['checks'] if row['key'] == key])
                self.assertEqual(next(row for row in selected['checks'] if row['key'] == key)['source_ref'], alias)
                self.assertEqual(selected['provenance'][key], combined['provenance'][key])
                rows = self.assert_chains(combined, key, files, BATCH_CHAINS[key])
                self.assertCountEqual([row for row in selected['findings'] if row['key'] == key], rows)
                for row in rows:
                    if key in OPERATIONS:
                        self.assertEqual(row['facts'].get('operation'), OPERATIONS[key][row['file']])
                    else:
                        self.assertNotIn('operation', row['facts'])
        self.assertEqual(list(self.root.rglob('*.o')), [])

    def test_nested_changes_require_gaps_not_findings(self):
        self.fixture(NESTED_FILES, *APPEND_CHECKS.values())
        for alias, key in APPEND_CHECKS.items():
            with self.subTest(alias=alias):
                report = self.report((alias,), status=2, clangd_starts=1)
                self.assertEqual(report['findings'], [])
                self.assertCountEqual(report['coverage']['tus'], NESTED_FILES)
                expected = [f'nested-{alias.lower()}.cpp']
                if alias == 'V04':
                    expected.append('nested-v04-same-declaration.cpp')
                self.assert_gaps(report, key, expected)
                for gap in report['coverage']['missing_inputs']:
                    self.assertEqual((gap['key'], gap['code']), (key, 'BORROW_FLOW'))
                    self.assertTrue(any(name in gap['detail'] for name in expected), gap)
