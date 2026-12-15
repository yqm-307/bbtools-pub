"""C++17 behavioral equivalents, parsed by real clangd, never run.

The local contract is narrower than the Safe C owner model: standard vector
instead of ownvec, and a local string rather than a vector element for owner-19.
"""

from test_design_string_view_borrow import B22, VIEW_CHAINS, VIEW_KEY
from test_design_vector_borrow import B01, VECTOR_CHAINS, VECTOR_KEY, BorrowFixture, cdb_entry


POP_KEY = 'design.vector-pop-borrow'
STORAGE_KEY = 'design.vector-storage-borrow'
STRING_KEY = 'design.string-storage-borrow'
CHECKS = {'B01': VECTOR_KEY, 'B22': VIEW_KEY, 'B06': POP_KEY,
          'V02': STORAGE_KEY, 'S19': STRING_KEY}
CHAIN = [('owner', 'borrow', 'change', 'use')]


def vector_case(borrow, change, *, element='int', value='1', use='r'):
    return f'''#include <vector>
#include <string>
int example() {{
    std::vector<{element}> v{{{value}}};     // owner
    {borrow};                              // borrow
    {change};                              // change
    return {use};                          // use
}}
'''


POP_FILES = {
    'b06-pop-back.cpp': vector_case('int& r = v.back()', 'v.pop_back()'),
    'owner-36-pop-back-ref.cpp': vector_case(
        'std::string& r = v.back()', 'v.pop_back()', element='std::string',
        value="std::string(40, 'a')", use='int(r.size())'),
}
STORAGE_FILES = {
    'owner-02-ref-across-resize.cpp': vector_case('int& r = v.front()', 'v.resize(100)'),
    'owner-03-ref-across-reserve.cpp': vector_case('const int& r = v[0]', 'v.reserve(100)'),
    'owner-04-ref-across-clear.cpp': vector_case(
        'std::string& r = v[0]', 'v.clear()', element='std::string',
        value="std::string(100, 'x')", use='int(r.size())'),
    'vector-first-change.cpp': '''#include <vector>
int example() {
    std::vector<int> v{1};     // owner
    auto& r = v.back();        // borrow
    r = 2;
    { v.resize(100); }         // change
    int n = r;                 // first use
    v.clear();
    return n + r;              // use
}
''',
}
SHARED_USE = '''#include <vector>
int example() {
    std::vector<int> v{1};     // owner
    auto& r = v.back();        // borrow
    v.pop_back();              // pop
    v.reserve(100);            // reserve
    return r;                  // use
}
'''
VECTOR_CONTROLS = '''#include <vector>
int pop_keeps_other_elements() {
    std::vector<int> v{1, 2};
    auto& front = v.front();
    auto& indexed = v[0];
    v.pop_back();
    return front + indexed;
}
int copied_or_reacquired() {
    std::vector<int> v{1};
    auto copy = v.back();
    v.reserve(100);
    auto& fresh = v.back();
    return copy + fresh;
}
int other_owner() {
    std::vector<int> v{1};
    auto& r = v.back();
    {
        std::vector<int> v{2};
        v.pop_back();
        v.clear();
    }
    return r;
}
int used_only_before_change() {
    std::vector<int> v{1};
    auto& r = v.back();
    int n = r;
    v.pop_back();
    v.clear();
    return n;
}
'''


def string_case(change, *, later_change=''):
    return f'''#include <string>
#include <string_view>
char example() {{
    std::string s(40, 'a');    // owner
    std::string_view sv = s;   // borrow
    {change};                 // change
{later_change}    return sv[30];          // use
}}
'''


STRING_OPERATIONS = {
    'owner-19-string-view-across-assign.cpp': ('operator=', "s = std::string(400, 'b')"),
    'string-assign-literal.cpp': ('operator=', 's = "replacement"'),
    'string-assign-char.cpp': ('operator=', "s = 'b'"),
    'string-assign.cpp': ('assign', "s.assign(400, 'b')"),
    'string-append.cpp': ('append', "s.append(400, 'b')"),
    'string-push-back.cpp': ('push_back', "s.push_back('b')"),
    'string-clear.cpp': ('clear', 's.clear()'),
    'string-resize.cpp': ('resize', 's.resize(400)'),
    'string-reserve.cpp': ('reserve', 's.reserve(400)'),
}
STRING_FILES = {
    name: string_case(change, later_change='    s.reserve(800);\n' if operation == 'operator=' else '')
    for name, (operation, change) in STRING_OPERATIONS.items()
}
STRING_CONTROLS = '''#include <string>
#include <string_view>
#include <vector>
char other_owner() {
    std::string s(40, 'a'), other(40, 'b');
    std::string_view sv = s;
    other.assign(400, 'c');
    return sv[30];
}
char copied_or_reacquired() {
    std::string s(40, 'a');
    std::string copy = s;
    s.resize(400);
    std::string_view fresh = s;
    return copy[30] + fresh[30];
}
char used_only_before_change() {
    std::string s(40, 'a');
    std::string_view sv = s;
    char c = sv[30];
    s.clear();
    return c;
}
char not_a_local_string_owner() {
    std::vector<std::string> v{std::string(40, 'a')};
    std::string_view sv = v[0];
    v[0] = std::string(400, 'b');
    return sv[30];
}
char explicit_assignment_call() {
    std::string s(40, 'a');
    std::string_view sv = s;
    s.operator=(std::string(400, 'b'));
    return sv[30];
}
'''

BATCH_FILES = {'b01-push-back.cpp': B01, 'b22-view-append.cpp': B22,
               **POP_FILES, **STORAGE_FILES, **STRING_FILES,
               'vector-shared-use.cpp': SHARED_USE,
               'vector-batch-controls.cpp': VECTOR_CONTROLS, 'string-mutation-controls.cpp': STRING_CONTROLS}
CHAINS = {
    VECTOR_KEY: {'b01-push-back.cpp': VECTOR_CHAINS['b01-push-back.cpp']},
    VIEW_KEY: VIEW_CHAINS,
    POP_KEY: {**dict.fromkeys(POP_FILES, CHAIN), 'vector-shared-use.cpp': [
        ('owner', 'borrow', 'pop', 'use')]},
    STORAGE_KEY: {**dict.fromkeys(STORAGE_FILES, CHAIN),
                  'vector-first-change.cpp': [('owner', 'borrow', 'change', 'first use'), *CHAIN],
                  'vector-shared-use.cpp': [('owner', 'borrow', 'reserve', 'use')]},
    STRING_KEY: dict.fromkeys(STRING_FILES, CHAIN),
}
OPERATIONS = {
    POP_KEY: dict.fromkeys(CHAINS[POP_KEY], 'pop_back'),
    STORAGE_KEY: {'owner-02-ref-across-resize.cpp': 'resize',
                  'owner-03-ref-across-reserve.cpp': 'reserve',
                  'owner-04-ref-across-clear.cpp': 'clear', 'vector-first-change.cpp': 'resize',
                  'vector-shared-use.cpp': 'reserve'},
    STRING_KEY: {name: operation for name, (operation, _) in STRING_OPERATIONS.items()},
}


class BorrowBatchAcceptance(BorrowFixture):
    def assert_batch_findings(self, report, files, alias, chains):
        key = CHECKS[alias]
        self.assertEqual(next(row for row in report['checks'] if row['key'] == key)['source_ref'], alias)
        rows = self.assert_chains(report, key, files, chains)
        for row in rows:
            with self.subTest(alias=alias, file=row['file'], line=row['line']):
                if key in OPERATIONS:
                    self.assertEqual(row['facts'].get('operation'), OPERATIONS[key][row['file']])
                else:
                    self.assertNotIn('operation', row['facts'])
        return rows

    def assert_complete_scan(self, report, files):
        self.assertCountEqual(report['coverage']['tus'], list(files))
        self.assertEqual(report['coverage']['missing_inputs'], [])
        self.assertIs(report['coverage']['complete'], True)

    def test_five_aliases_share_analyzer_and_match_single_selection(self):
        self.fixture(BATCH_FILES, *CHECKS.values())
        combined = self.report(tuple(CHECKS), clangd_starts=1)
        self.assert_complete_scan(combined, BATCH_FILES)
        self.assertCountEqual([row['key'] for row in combined['checks']], list(CHECKS.values()))
        for alias, key in CHECKS.items():
            with self.subTest(alias=alias):
                single = self.report((alias,), clangd_starts=1)
                self.assert_complete_scan(single, BATCH_FILES)
                self.assert_check(single, key, 'candidate')
                self.assertEqual(single['checks'], [row for row in combined['checks'] if row['key'] == key])
                self.assertEqual(single['provenance'][key], combined['provenance'][key])
                rows = self.assert_batch_findings(combined, BATCH_FILES, alias, CHAINS[key])
                self.assertCountEqual(single['findings'], rows)
        self.assertTrue(all(row['key'] in CHECKS.values() for row in combined['findings']))
        self.assertEqual(list(self.root.rglob('*.o')), [], 'fixtures are parsed, not compiled')

    def test_explicit_filter_does_not_enable_checks(self):
        name = 'b01-push-back.cpp'
        files = {name: B01, **POP_FILES, **STORAGE_FILES, **STRING_FILES,
                 'b22-view-append.cpp': B22}
        for enabled in ((), (VECTOR_KEY,)):
            with self.subTest(enabled=enabled):
                self.fixture(files, *enabled)
                report = self.report(tuple(CHECKS), clangd_starts=len(enabled))
                for key in CHECKS.values():
                    self.assert_check(report, key, 'candidate' if key in enabled else 'disabled')
                self.assertCountEqual(report['coverage']['disabled'], set(CHECKS.values()) - set(enabled))
                self.assertCountEqual(report['coverage']['tus'], list(files) if enabled else [])
                self.assertEqual(report['coverage']['missing_inputs'], [])
                self.assertIs(report['coverage']['complete'], False)
                self.assertCountEqual([row['key'] for row in report['findings']], list(enabled))

    def test_plain_view_rebind_keeps_earlier_use_but_ends_old_loan(self):
        # Reuse one path: fixture() overwrites the CDB but does not remove old TUs.
        name = 'string-assign.cpp'
        for alias, key, change in (('S19', STRING_KEY, "s.assign(400, 'b')"),
                                   ('B22', VIEW_KEY, "s += std::string(400, 'b')")):
            with self.subTest(alias=alias):
                files = {name: string_case(change).replace(
                    '    return sv[30];          // use',
                    '    char old = sv[30];      // use\n'
                    '    sv = std::string_view{s};\n'
                    f'    {change};\n'
                    '    return old + sv[30];')}
                self.fixture(files, key)
                report = self.report((alias,), status=2, clangd_starts=1)
                self.assert_gaps(report, key, (name,))
                self.assertCountEqual(report['coverage']['tus'], list(files))
                self.assertEqual({(row['key'], row['code']) for row in report['coverage']['missing_inputs']},
                                 {(key, 'BORROW_FLOW')})
                self.assert_batch_findings(report, files, alias, {name: CHAIN})

    def test_gaps_keep_valid_candidates_without_guessing(self):
        good = {'b06-pop-back.cpp': POP_FILES['b06-pop-back.cpp'],
                'owner-02-ref-across-resize.cpp': STORAGE_FILES['owner-02-ref-across-resize.cpp'],
                'string-assign.cpp': STRING_FILES['string-assign.cpp']}
        conditional = good['owner-02-ref-across-resize.cpp'].replace(
            'int example()', 'int example(bool grow)').replace('v.resize(100);', 'if (grow) v.resize(100);')
        files = {**good, 'without-command.cpp': good['b06-pop-back.cpp'], 'conditional-resize.cpp': conditional}
        aliases = ('B06', 'V02', 'S19')
        self.fixture(files, *(CHECKS[alias] for alias in aliases))
        self.write_database([cdb_entry(self.root, name) for name in files if name != 'without-command.cpp'])
        report = self.report(aliases, status=2, clangd_starts=1)
        self.assertCountEqual(report['coverage']['tus'], [*good, 'conditional-resize.cpp'])
        for alias, name in zip(aliases, good):
            with self.subTest(alias=alias):
                key = CHECKS[alias]
                gaps = ['without-command.cpp']
                if alias == 'V02':
                    gaps.append('conditional-resize.cpp')
                self.assert_gaps(report, key, gaps)
                self.assert_batch_findings(report, files, alias, {name: CHAIN})
        self.assertEqual({row['key'] for row in report['coverage']['missing_inputs']
                          if row['code'] == 'BORROW_FLOW'}, {STORAGE_KEY})
