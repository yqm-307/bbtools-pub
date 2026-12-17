"""Snapshot and immutable Git fixtures for mechanical review candidates."""
import json

from _support import GitCase, LintCase, config_text

ASYNC = 'async-implementation-style'
ROLE = 'type-role'
HEADER = 'header-implementation'
RULES = (ASYNC, ROLE, HEADER)
HEADER_BODY = 'int compute(int x) { if (x) return x; return 0; }\n'
ASYNC_BODY = 'bbt_co_async(int) read() { return bbt_co_bind(task); }\n'
ROLE_BODY = 'struct Owner : std::enable_shared_from_this<Owner> { void Close(); };\n'


class MechanicalScanTest(LintCase):
    def setUp(self):
        super().setUp()
        self.lint_config(config_text(scan=RULES))

    def test_stable_machine_report_and_text(self):
        self.put('src/a.cc', ASYNC_BODY + ROLE_BODY)
        self.put('include/api.hpp', HEADER_BODY)
        first = self.scan('--format', 'json')
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, self.scan('--format', 'json').stdout)
        report = json.loads(first.stdout)
        self.assertEqual(report['schema_version'], 1)
        self.assertEqual(report['candidate_counts'], {r: 1 for r in RULES})
        rows = report['findings']
        self.assertEqual([(r['rule'], r['file'], r['line'], r['symbol']) for r in rows], [
            (HEADER, 'include/api.hpp', 1, 'compute'), (ASYNC, 'src/a.cc', 1, 'read'),
            (ROLE, 'src/a.cc', 2, 'Owner'),
        ])
        for row, evidence in zip(rows, ('nontrivial body (if)', 'bbt_co_bind call', 'base class: std::enable_shared_from_this')):
            self.assertIn(evidence, row['message'])
        text = self.scan('--format', 'text')
        self.assertEqual(text.returncode, 0, text.stderr)
        for rule in RULES:
            self.assertIn(rule, text.stdout)

    def test_async_attribution_and_lexical_noise(self):
        self.put('a.cc',
                 'bbt_co_async(int) ns::read(int x) const\n'
                 '{\n'
                 '    if (x) { return bbt_co_bind(task); }\n'
                 '    if constexpr (true) { return bbt_co_bind(constexpr_task); }\n'
                 '    auto nested = [] { return bbt_co_bind(other); };\n'
                 '    // return bbt_co_bind(comment);\n'
                 '    auto literal = R"(return bbt_co_bind(string);)";\n'
                 '    bbt_co_return bbt_co_await read_direct();\n'
                 '}\n'
                 'int regular() { return bbt_co_bind(task); }\n'
                 'bbt_co_async(int) declared();\n'
                 'bbt_co_async(int) direct() { bbt_co_return bbt_co_await read_direct(); }\n'
                 'WRAP(bbt_co_async(int) generated() { return bbt_co_bind(task); })\n')
        rows = self.findings(self.scan_json(), ASYNC)
        self.assertEqual([(r['line'], r['symbol']) for r in rows], [
            (3, 'ns::read'),
            (4, 'ns::read'),
        ])

    def test_async_new_annotation_syntax(self):
        self.put('modern.cc',
                 'bbt_co_async result<std::vector<int>> ns::Client::Get(int x) const noexcept\n'
                 '{\n'
                 '    if (x) {\n'
                 '        auto task = bbt_co_bind(work, x);\n'
                 '        return bbt_co_await std::move(task).Run();\n'
                 '    }\n'
                 '    return bbt_co_await Fetch(x);\n'
                 '}\n'
                 'bbt_co_async auto FetchTrailing(int x) -> result<int>\n'
                 '{\n'
                 '    bbt_co_fire bbt_co_bind(notify, x);\n'
                 '    return bbt_co_await Fetch(x);\n'
                 '}\n'
                 'bbt_co_async std::function<void()> MakeCb()\n'
                 '{\n'
                 '    auto op = bbt_co_bind(work);\n'
                 '    return {};\n'
                 '}\n'
                 'bbt_co_async std::integral_constant<bool, 1 < 2> GetCmp()\n'
                 '{\n'
                 '    auto op = bbt_co_bind(work);\n'
                 '    return {};\n'
                 '}\n'
                 'bbt_co_async std::integral_constant<bool, 1 < 2> DeclaredCmp();\n'
                 'int RegularAfterCmpDecl() { auto t = bbt_co_bind(task); return 0; }\n'
                 'bbt_co_async int ns::A<T>::operator()() { auto op = bbt_co_bind(work); return 0; }\n'
                 'bbt_co_async bool ns::A<T>::operator<(int x) { auto op = bbt_co_bind(work, x); return false; }\n'
                 'bbt_co_async int ns::A<1 < 2>::operator()() { auto op = bbt_co_bind(work); return 0; }\n'
                 'bbt_co_async int ns::A2<1 < 2>::operator()() { auto op = bbt_co_bind(work); return 0; }\n'
                 'bbt_co_async int ns::A < 1 < 2 >::operator()() { auto op = bbt_co_bind(work); return 0; }\n'
                 'bbt_co_async bool ns::A<2 * N < 3>::operator<(int) { auto op = bbt_co_bind(work); return {}; }\n'
                 'bbt_co_async bool ns::A<2*N<3>::operator<(int) { auto op = bbt_co_bind(work); return {}; }\n'
                 'bbt_co_async bool ns::A<2 * kVal<int> < 3>::operator<(int) { auto op = bbt_co_bind(work); return {}; }\n'
                 'bbt_co_async bool ns::A<2 * kVal<int> * N < 3>::operator<(int) { auto op = bbt_co_bind(work); return {}; }\n'
                 'bbt_co_async auto TrailingBrace() -> Box<int{}> {\n'
                 '    auto op = bbt_co_bind(work);\n'
                 '    return {};\n'
                 '}\n'
                 'bbt_co_async auto TrailingTernary() -> Box<int{} ? 1 : 2> {\n'
                 '    auto op = bbt_co_bind(work);\n'
                 '    return {};\n'
                 '}\n'
                 'bbt_co_async auto TrailingMultiBrace() -> Box<int{} + int{}> {\n'
                 '    auto op = bbt_co_bind(work);\n'
                 '    return {};\n'
                 '}\n'
                 'template<class T> struct FollowingTemplate {};\n'
                 'bbt_co_async auto TrailingTernaryBrace() -> Box<int{} ? int{1} : 2> {\n'
                 '    auto op = bbt_co_bind(work);\n'
                 '    return {};\n'
                 '}\n'
                 'template<class T> struct FollowingTemplate2 {};\n'
                 'bbt_co_async int DeclaredOnly();\n'
                 'int RegularAfterDecl() { auto t = bbt_co_bind(task); return 0; }\n'
                 'bbt_co_async int CleanDirect() { return bbt_co_await Fetch(1); }\n'
                 'WRAP(bbt_co_async int Generated() { auto t = bbt_co_bind(task); return 0; })\n')
        rows = self.findings(self.scan_json(), ASYNC)
        self.assertEqual([(r['line'], r['symbol']) for r in rows], [
            (4, 'ns::Client::Get'),
            (11, 'FetchTrailing'),
            (16, 'MakeCb'),
            (21, 'GetCmp'),
            (26, 'ns::A::operator()'),
            (27, 'ns::A::operator<'),
            (28, 'ns::A::operator()'),
            (29, 'ns::A2::operator()'),
            (30, 'ns::A::operator()'),
            (31, 'ns::A::operator<'),
            (32, 'ns::A::operator<'),
            (33, 'ns::A::operator<'),
            (34, 'ns::A::operator<'),
            (36, 'TrailingBrace'),
            (40, 'TrailingTernary'),
            (44, 'TrailingMultiBrace'),
            (49, 'TrailingTernaryBrace'),
        ])

    def test_type_role_direct_evidence(self):
        self.put('a.cc', ROLE_BODY +
                 'struct Hidden { private: protected: };\n'
                 'struct Life { Life() = default; virtual ~Life(); };\n'
                 'struct State { int value; static void Factory(); void (*callback)(); };\n'
                 'struct Options { int count = f(); };\n'
                 'struct Outer { struct Inner { void Run(); }; int count; };\n'
                 'enum struct Token : int { Valid };\n'
                 'class Record { public: int value; };\n')
        rows = {r['symbol']: r['message'] for r in self.findings(self.scan_json(), ROLE)}
        self.assertEqual(set(rows), {'Owner', 'Hidden', 'Life', 'Inner'})
        self.assertIn('private section, protected section', rows['Hidden'])
        self.assertIn('constructor, destructor, virtual function', rows['Life'])
        self.assertIn('member function', rows['Inner'])

    def test_preprocessing_and_unbalanced_input(self):
        self.put('a.cc', '#define GENERATED \\\n' + ASYNC_BODY +
                 '#if 0\n' + ASYNC_BODY + ROLE_BODY + '#endif\n' +
                 'bbt_co_async(int) branched() {\n#if A\nreturn bbt_co_bind(task);\n#endif\n}\n')
        self.put('broken.hpp', 'struct Broken { void Run();\n')
        run = self.scan('--format', 'json')
        self.assertEqual(run.returncode, 2, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report['candidate_counts'], {})
        self.assertEqual(report['coverage']['partial_files'], ['a.cc', 'broken.hpp'])

    def test_exclusions_and_reasoned_line_directives(self):
        self.lint_config(config_text(scan=RULES, extra=''.join(
            f'[[exclude]]\nrule = "{rule}"\npath = "excluded.hpp"\nsymbol = "{symbol}"\nreason = "intentional"\n'
            for rule, symbol in zip(RULES, ('read', 'Owner', 'compute')))))
        self.put('excluded.hpp', ASYNC_BODY + ROLE_BODY + HEADER_BODY)
        self.put('inline.hpp', ''.join(f'// bbt-lint: ignore-next-line {rule} -- explicit reason\n' + body
                                      for rule, body in zip(RULES, (ASYNC_BODY, ROLE_BODY, HEADER_BODY))))
        self.put('kept.cc', f'// bbt-lint: ignore-next-line {ASYNC} --  \n' + ASYNC_BODY +
                 f'auto s = R"(\n// bbt-lint: ignore-next-line {ROLE} -- raw string\n)"; ' + ROLE_BODY)
        report = self.scan_json()
        self.assertEqual(report['coverage']['suppressed'], {r: 1 for r in RULES})
        self.assertEqual([(r['rule'], r['file']) for r in report['findings']], [(ASYNC, 'kept.cc'), (ROLE, 'kept.cc')])

    def test_header_exemptions_and_default_scan(self):
        self.put('__Tapi.hpp', HEADER_BODY)
        self.put('api.hpp', 'constexpr int f(int x) { if (x) return 1; return 0; }\n'
                 'int get() { return 0; }\n'
                 'template <typename T> T identity(T x) { return x; }\n')
        self.put('a.cc', HEADER_BODY + ASYNC_BODY + ROLE_BODY)
        self.assertEqual([r['symbol'] for r in self.findings(self.scan_json(), HEADER)], ['identity'])
        self.lint_config('schema_version = 2\n')
        self.assertTrue(set(RULES).isdisjoint(self.scan_json()['config']['scan']['rules']))


class MechanicalHookTest(GitCase):
    def settings(self, level=None, extra='', rules=RULES):
        levels = '' if level is None else f'[rules.{HEADER}]\nlevel = "{level}"\n'
        self.put('.config/lint.toml', config_text(commit=rules, push=rules, extra=levels + extra), root=self.repo)

    def test_header_levels_and_legacy_config(self):
        self.put('api.hpp', HEADER_BODY, root=self.repo)
        self.git('add', 'api.hpp')
        legacy = self.put('.config/bbt-git-hooks.toml',
                          f'schema_version = 1\n[commit]\nrules = ["{HEADER}"]\n', root=self.repo)
        result = self.commit_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'WARN {HEADER}', result.stderr)
        legacy.unlink()
        for level, status, label in ((None, 0, 'WARN'), ('warn', 0, 'WARN'), ('notice', 0, 'NOTE'),
                                     ('error', 1, 'FAIL'), ('fatal', 1, 'FAIL')):
            with self.subTest(level=level):
                self.settings(level, rules=(HEADER, 'whitespace'))
                result = self.commit_hook()
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn(f'{label} {HEADER}', result.stderr)
                self.assertEqual('PASS whitespace' in result.stderr, level != 'fatal')

    def test_candidates_use_index_and_push_objects(self):
        self.settings()
        source = self.put('a.cc', ASYNC_BODY + ROLE_BODY, root=self.repo)
        self.git('add', 'a.cc')
        source.write_text('int clean;\n')
        commit = self.commit_hook()
        self.assertEqual(commit.returncode, 0, commit.stderr)
        self.git('commit', '-qm', 'candidate')
        tip = self.git('rev-parse', 'HEAD').stdout.strip()
        pushed = self.push_hook(tip)
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        for result in (commit, pushed):
            for rule in (ASYNC, ROLE):
                self.assertIn(f'WARN {rule}', result.stderr)

    def test_header_changed_range_and_symbol_suppression(self):
        self.settings('error', rules=(HEADER,))
        self.put('api.hpp', HEADER_BODY, root=self.repo)
        self.commit_all()
        self.put('api.hpp', HEADER_BODY + 'int unrelated();\n', root=self.repo)
        self.git('add', 'api.hpp')
        self.assertIn(f'PASS {HEADER}', self.commit_hook().stderr)
        self.put('api.hpp', HEADER_BODY.replace('return 0', 'return 1'), root=self.repo)
        self.git('add', 'api.hpp')
        self.assertEqual(self.commit_hook().returncode, 1)
        self.settings('error', rules=(HEADER,), extra=f'[[exclude]]\nrule = "{HEADER}"\n'
                      'path = "api.hpp"\nsymbol = "compute"\nreason = "header-only module"\n')
        result = self.commit_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'PASS {HEADER}', result.stderr)
