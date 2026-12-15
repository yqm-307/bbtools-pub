"""Iterator, unique pointer and buffer checks via real clangd; C++ inputs are never run."""

import json

from test_design_borrow_batch import CHAIN, vector_case
from test_design_borrow_guidance import CJK, HEAD
from test_design_vector_append import ALL_CHECKS as PRIOR_CHECKS
from test_design_vector_borrow import BorrowFixture, cdb_entry, invariant_report


ITERATOR = 'design.vector-iterator-borrow'
UNIQUE = 'design.unique-reset-borrow'
LENGTH = 'design.buffer-length-origin'
CHECKS = {'I01': ITERATOR, 'U01': UNIQUE, 'L01': LENGTH}
HEADERS = ''.join(f'#include <{name}>\n' for name in (
    'vector', 'iterator', 'memory', 'string', 'string_view', 'ostream', 'sstream', 'iostream',
))


def unique_case(borrow, change='p.reset()', use='r'):
    return f'''#include <memory>
int example() {{
    auto p = std::make_unique<int>(1);  // owner
    {borrow};                         // borrow
    {change};                         // change
    return {use};                     // use
}}
'''


# Reserve need not grow here: I01 is a conservative mutation clue, not a proof
# of invalidation. erase deliberately obtains its argument independently of i.
ITERATOR_OPERATIONS = {
    'push_back': ('auto i = v.begin()', 'v.push_back(2)'),
    'emplace_back': ('auto i = v.cbegin()', 'v.emplace_back(2)'),
    'clear': ('auto i = v.begin()', 'v.clear()'),
    'reserve': ('auto i = v.cbegin()', 'v.reserve(1)'),
    'resize': ('auto i = v.begin()', 'v.resize(2)'),
    'erase': ('std::vector<int>::const_iterator i = v.cbegin()', 'v.erase(v.cbegin())'),
}
ITERATOR_FILES = {f'iterator-{method}.cpp': vector_case(borrow, change, use='*i')
                  for method, (borrow, change) in ITERATOR_OPERATIONS.items()}
UNIQUE_FILES = {
    'unique-get.cpp': unique_case('int* r = p.get()', 'p.reset(new int(2))', '*r'),
    'unique-star.cpp': unique_case('const int& r = *p'),
}


def length_case(signature, setup):
    return f'''#include <ostream>
#include <sstream>
#include <string>
int example({signature}) {{
{setup}    const std::string a = "abc";
    const std::string b = "xyz";
    out.write(     // use
        a.data(),  // buffer
        b.size()); // length
    return 0;
}}
'''


# Equal-sized values still have distinct provenance; this rule does not prove OOB.
LENGTH_FILES = {
    'length-stream-ref.cpp': length_case('std::ostream& out', ''),
    'length-ostringstream.cpp': length_case('', '    std::ostringstream out;\n'),
}
POSITIVE_FILES = {**ITERATOR_FILES, **UNIQUE_FILES, **LENGTH_FILES}

CONTROLS = {
    'iterator-controls.cpp': '''#include <vector>
int other_owner_and_early_read() {
    std::vector<int> v{1}, other{2};
    auto i = v.begin();
    other.clear();
    int before = *i;
    v.clear();
    auto fresh = v.cbegin();
    return before + (fresh == v.cend());
}
int bool_specialization() {
    std::vector<bool> v{true};
    auto i = v.begin();
    v.clear();
    return *i;
}
int not_a_local_owner(std::vector<int>& v) {
    auto i = v.begin();
    v.clear();
    return *i;
}
int not_a_value_borrow() {
    std::vector<int> v{1};
    const auto& i = v.begin();
    v.clear();
    return *i;
}
struct Lookalike {
    int* begin();
    void clear();
};
int not_std_vector() {
    Lookalike v;
    auto i = v.begin();
    v.clear();
    return *i;
}
''',
    'unique-controls.cpp': '''#include <memory>
int other_owner_and_early_read() {
    auto p = std::make_unique<int>(1), other = std::make_unique<int>(2);
    auto r = p.get();
    other.reset();
    int before = *r;
    p.reset(new int(3));
    auto fresh = p.get();
    return before + *fresh;
}
int by_value_and_converted_temporary() {
    auto p = std::make_unique<int>(1);
    auto copy = *p;
    const long& converted = *p;
    p.reset();
    return copy + int(converted);
}
int not_a_local_owner(std::unique_ptr<int>& p) {
    auto r = p.get();
    p.reset();
    return *r;
}
struct Lookalike {
    int* get();
    void reset();
};
int not_std_unique_ptr() {
    Lookalike p;
    auto r = p.get();
    p.reset();
    return *r;
}
''',
    'length-controls.cpp': '''#include <ostream>
#include <sstream>
#include <string>
struct Lookalike { void write(const char*, std::streamsize); };
int excluded(std::ostream& out, const std::string& parameter) {
    const std::string a = "abc", b = "xyz";
    const std::wstring wa = L"abc", wb = L"xyz";
    std::wostringstream wide;
    Lookalike fake;
    fake.write(a.data(), b.size());
    wide.write(wa.data(), wb.size());
    out.write(a.data(), a.size());
    out.write(a.data(), b.size() - 1);
    const char* buffer = a.data();
    auto length = b.size();
    const std::string& alias = a;
    out.write(buffer, b.size());
    out.write(a.data(), length);
    out.write(alias.data(), b.size());
    out.write(a.data(), parameter.size());
    return 0;
}
''',
}


def rebind(source, use, assignment, change):
    return source.replace(f'    return {use};',
                          f'    int prior = {use}; // first use\n'
                          f'    {assignment};     // rebind\n'
                          f'    {change};\n'
                          f'    return prior + {use};')


REBIND_FILES = {
    'rebind-iterator.cpp': rebind(ITERATOR_FILES['iterator-push_back.cpp'], '*i',
                                  'i = v.begin()', 'v.push_back(3)'),
    'rebind-pointer.cpp': rebind(UNIQUE_FILES['unique-get.cpp'], '*r',
                                 'r = p.get()', 'p.reset(new int(3))'),
}


def marker_lines(source):
    return {line.partition('// ')[2].strip(): n for n, line in enumerate(source.splitlines(), 1)
            if '// ' in line}


class RemainingSafetyAcceptance(BorrowFixture):
    def assert_complete(self, report, files):
        self.assertCountEqual(report['coverage']['tus'], list(files))
        self.assertEqual(report['coverage']['missing_inputs'], [])
        self.assertEqual(report['coverage']['disabled'], [])
        self.assertIs(report['coverage']['complete'], True)

    def assert_length_sites(self, report):
        rows = [row for row in report['findings'] if row['key'] == LENGTH]
        self.assertCountEqual([row['file'] for row in rows], LENGTH_FILES)
        for row in rows:
            name = row['file']
            with self.subTest(file=name):
                sites = marker_lines(LENGTH_FILES[name])
                self.assertEqual((row['status'], row['severity'], row['line']),
                                 ('candidate', 'warn', sites['use']))
                for role in ('buffer', 'length', 'use'):
                    fact = row['facts'][role]
                    self.assertEqual((fact['path'], fact['line']), (name, sites[role]))

    def test_opt_in_filters_do_not_start_clangd(self):
        self.fixture(POSITIVE_FILES)
        report = self.report(CHECKS, clangd_starts=0)
        for key in CHECKS.values():
            self.assert_check(report, key, 'disabled')
        self.assertCountEqual(report['coverage']['disabled'], CHECKS.values())
        self.assertIs(report['coverage']['complete'], False)
        self.assertEqual(report['coverage']['tus'], [])
        self.assertEqual(report['coverage']['missing_inputs'], [])
        self.assertEqual(report['findings'], [])
        self.assertNotIn('guidance', report)

    def test_exact_candidates_and_controls_match_single_and_shared_scan(self):
        files = {**POSITIVE_FILES, **CONTROLS}
        self.fixture(files, *CHECKS.values())
        combined = self.report(CHECKS, clangd_starts=1)
        self.assert_complete(combined, files)
        self.assertCountEqual([row['key'] for row in combined['checks']], CHECKS.values())
        self.assertTrue(all(row['key'] in CHECKS.values() for row in combined['findings']))
        for alias, key in CHECKS.items():
            with self.subTest(alias=alias):
                single = self.report((alias,), clangd_starts=1)
                self.assert_complete(single, files)
                self.assert_check(single, key, 'candidate')
                self.assertEqual(single['checks'], [row for row in combined['checks'] if row['key'] == key])
                self.assertEqual(single['checks'][0]['source_ref'], alias)
                self.assertEqual(single['provenance'][key], combined['provenance'][key])
                self.assertCountEqual(single['findings'],
                                      [row for row in combined['findings'] if row['key'] == key])
                if key == LENGTH:
                    self.assert_length_sites(single)
                    continue
                operations = ({f'iterator-{op}.cpp': op for op in ITERATOR_OPERATIONS}
                              if key == ITERATOR else dict.fromkeys(UNIQUE_FILES, 'reset'))
                for row in self.assert_chains(single, key, files, dict.fromkeys(operations, CHAIN)):
                    self.assertEqual(row['facts'].get('operation'), operations[row['file']])
        self.assertEqual(list(self.root.rglob('*.o')), [])

    def test_rebinding_ends_old_association_and_preserves_earlier_use(self):
        self.fixture(REBIND_FILES, ITERATOR, UNIQUE)
        report = self.report(('I01', 'U01'), status=2, clangd_starts=1)
        self.assertCountEqual(report['coverage']['tus'], REBIND_FILES)
        expected = {ITERATOR: ('rebind-iterator.cpp', 'push_back'),
                    UNIQUE: ('rebind-pointer.cpp', 'reset')}
        gaps = report['coverage']['missing_inputs']
        self.assertEqual({(gap['key'], gap['code']) for gap in gaps},
                         {(key, 'BORROW_FLOW') for key in expected})
        self.assertEqual(len(report['findings']), len(expected))
        for key, (name, operation) in expected.items():
            with self.subTest(key=key):
                self.assert_gaps(report, key, (name,))
                site = marker_lines(REBIND_FILES[name])['rebind']
                self.assertTrue(any(gap['key'] == key and f'{name}:{site}:' in gap['detail']
                                    for gap in gaps), gaps)
                rows = self.assert_chains(report, key, REBIND_FILES,
                                          {name: [('owner', 'borrow', 'change', 'first use')]})
                self.assertEqual(rows[0]['facts'].get('operation'), operation)

    def test_rebinding_rhs_uses_old_borrow_before_flow_ends(self):
        iterator = 'rebind-iterator-rhs.cpp'
        pointer = 'rebind-pointer-rhs.cpp'
        files = {
            iterator: vector_case('auto i = v.begin()', 'v.clear()', use='*i').replace(
                '    return *i;', '    i = i + 1;  // rhs use\n    return *i;'),
            pointer: ('int* next(int);\n' + unique_case('int* r = p.get()', use='*r')).replace(
                '    return *r;', '    r = next(*r);  // rhs use\n    return *r;'),
        }
        self.fixture(files, ITERATOR, UNIQUE)
        report = self.report(('I01', 'U01'), status=2, clangd_starts=1)
        self.assertCountEqual(report['coverage']['tus'], files)
        gaps = report['coverage']['missing_inputs']
        self.assertCountEqual([(gap['key'], gap['code']) for gap in gaps],
                              [(ITERATOR, 'BORROW_FLOW'), (UNIQUE, 'BORROW_FLOW')])
        for key, name, operation in ((ITERATOR, iterator, 'clear'), (UNIQUE, pointer, 'reset')):
            with self.subTest(key=key):
                self.assert_gaps(report, key, (name,))
                site = marker_lines(files[name])['rhs use']
                self.assertTrue(any(gap['key'] == key and f'{name}:{site}:' in gap['detail']
                                    for gap in gaps), gaps)
                # Exactly one candidate, on the RHS line; the later use must not
                # be attributed to the old owner after rebinding.
                rows = self.assert_chains(report, key, files,
                                          {name: [('owner', 'borrow', 'change', 'rhs use')]})
                self.assertEqual(rows[0]['facts'].get('operation'), operation)

    def test_const_iterator_converted_from_begin_is_a_borrow(self):
        name = 'iterator-converted-const.cpp'
        files = {name: vector_case('std::vector<int>::const_iterator i = v.begin()',
                                   'v.clear()', use='*i')}
        self.fixture(files, ITERATOR)
        report = self.report(('I01',), clangd_starts=1)
        self.assert_complete(report, files)
        rows = self.assert_chains(report, ITERATOR, files, {name: CHAIN})
        self.assertEqual(rows[0]['facts'].get('operation'), 'clear')

    def test_missing_compile_command_retains_other_candidates(self):
        missing = 'length-without-command.cpp'
        files = {**LENGTH_FILES, missing: LENGTH_FILES['length-stream-ref.cpp']}
        self.fixture(files, LENGTH)
        self.write_database([cdb_entry(self.root, name) for name in LENGTH_FILES])
        report = self.report(('L01',), status=2, clangd_starts=1)
        self.assert_gaps(report, LENGTH, (missing,))
        self.assertCountEqual(report['coverage']['tus'], LENGTH_FILES)
        self.assert_length_sites(report)

    def test_bilingual_guidance_examples_compile_and_rescan(self):
        hits = {'I01': 'iterator-push_back.cpp', 'U01': 'unique-get.cpp', 'L01': 'length-stream-ref.cpp'}
        files = {name: POSITIVE_FILES[name] for name in hits.values()}
        self.fixture(files, *CHECKS.values())
        reports = {lang: self.report(CHECKS, lang=lang, clangd_starts=1) for lang in ('en', 'zh')}
        for lang, why, bad in (('en', 'Why:', 'Bad example:'), ('zh', '原因：', '错误示例：')):
            with self.subTest(lang=lang):
                report = reports[lang]
                self.assert_complete(report, files)
                rows = report['findings']
                self.assertCountEqual([(row['file'], row['key']) for row in rows],
                                      [(name, CHECKS[alias]) for alias, name in hits.items()])
                guides = report['guidance']
                self.assertEqual(set(guides), set(CHECKS.values()))
                options = [arg for alias in CHECKS for arg in ('--check', alias)]
                p = self.run_lint('--design', '--lang', lang, '--format', 'diagnostic', *options)
                self.assertEqual(p.returncode, 0, (p.stdout, p.stderr))
                headers = list(HEAD.finditer(p.stdout))
                self.assertEqual([(m[1], int(m[2]), m[3]) for m in headers],
                                 [(row['file'], row['line'], row['key']) for row in rows])
                for n, (header, row) in enumerate(zip(headers, rows)):
                    end = headers[n + 1].start() if n + 1 < len(headers) else len(p.stdout)
                    block = p.stdout[header.end():end]
                    guide = guides[row['key']]
                    self.assertNotIn('facts', guide)
                    self.assertNotIn('evidence', guide)
                    self.assertTrue(guide['solutions'], guide)
                    prose = [row['message'], guide['title'], guide['why'], guide['caveats']]
                    examples = [guide['bad_example']]
                    for fix in guide['solutions']:
                        prose.extend((fix['intent'], fix['advice']))
                        examples.append(fix['example'])
                    self.assertIn(why, block)
                    self.assertIn(bad, block)
                    for text in prose:
                        if lang == 'zh':
                            self.assertRegex(text, CJK)
                        else:
                            self.assertNotRegex(text, CJK)
                            self.assertRegex(text, r'[A-Za-z]')
                        self.assertIn(text, block)
                    for example in examples:
                        self.assertTrue(example.strip())
                        for line in example.splitlines():
                            self.assertIn(line.strip(), block)
        self.assertEqual(invariant_report(reports['en']), invariant_report(reports['zh']))

        # The JSON code is shared across languages and was verified in both diagnostic outputs.
        guide_files, bad = {}, {}
        for alias, key in CHECKS.items():
            guide = reports['en']['guidance'][key]
            bad[f'examples/{alias}-bad.cpp'] = key
            bodies = {'bad': guide['bad_example'], **{
                f'fix-{i}': fix['example'] for i, fix in enumerate(guide['solutions'], 1)}}
            for kind, body in bodies.items():
                guide_files[f'examples/{alias}-{kind}.cpp'] = HEADERS + 'int f() {\n' + body + '\n}\n'
        scan_checks = {**PRIOR_CHECKS, **CHECKS}
        self.fixture(guide_files, *scan_checks.values(),
                     extra='[scope]\nexclude = ' + json.dumps(list(files)) + '\n')
        for name in guide_files:
            with self.subTest(example=name):
                p = self.run_cmd('/usr/bin/c++', '-std=c++17', '-fsyntax-only', '-Werror=return-type',
                                 str(self.root / name), timeout=15)
                self.assertEqual(p.returncode, 0, (p.stdout, p.stderr))
        rescanned = self.report(scan_checks, clangd_starts=1)
        self.assert_complete(rescanned, guide_files)
        observed = {(row['file'], row['key']) for row in rescanned['findings']}
        self.assertTrue(set(bad.items()) <= observed, (bad, observed))
        self.assertEqual({name for name, _ in observed}, set(bad), 'no recommended example may hit')
        self.assertEqual(list(self.root.rglob('*.o')), [])
