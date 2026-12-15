"""Tests for await-in-non-async, blocking-in-coroutine, nested-struct-in-class,
changed-line git hooks for coroutine-sugar / nested-type-alias, and review_prep.py.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from _support import GitCase, LintCase, config_text

PUB_ROOT = Path(__file__).resolve().parents[3]
REVIEW_PREP = PUB_ROOT / 'tools' / 'lint' / 'review_prep.py'


class AwaitInNonAsyncTest(LintCase):
    def scan_rule(self, text):
        self.put('conn.cc', text)
        self.lint_config(config_text(scan=('await-in-non-async',)))
        return self.findings(self.scan_json(), 'await-in-non-async')

    def test_catches_real_send_body_pattern_and_nested_control_block(self):
        rows = self.scan_rule(
            'Result SendBody(Conn& conn) {\n'
            '  if (conn.Ready()) {\n'
            '    auto r = bbt_co_await conn.CoWrite(buf);\n'
            '    return r;\n'
            '  }\n'
            '  return Result::Ok();\n'
            '}\n'
        )
        self.assertEqual([(r['line'], r['symbol']) for r in rows], [(3, 'SendBody')])

    def test_catches_templates_async_params_ctors_operators_and_array_init(self):
        rows = self.scan_rule(
            'template <class T> void TplFoo(T x) { bbt_co_await Run(x); }\n'
            'template <> void SpecFoo<int>() { bbt_co_await Run(); }\n'
            'void WrapOp(AsyncOperation<int> op) { bbt_co_await op; }\n'
            'void WrapMacro(bbt_co_async(int) op) { bbt_co_await op; }\n'
            'Foo::Foo(int x) : a{x}, b(2) { bbt_co_await Run(); }\n'
            'class Bar {\n'
            ' public:\n'
            '  Bar(int x) : m{x} { bbt_co_await Run(); }\n'
            '  void operator()(int x) { bbt_co_await Run(); }\n'
            '};\n'
            'int& operator<<(int& os, int x) { bbt_co_await Run(); return os; }\n'
            'auto operator<(const Foo& a, const Foo& b) -> bool { bbt_co_await Run(); return true; }\n'
            'auto DeclRet(Conn& c) -> decltype(c.Read()) { return bbt_co_await c.Read(); }\n'
            'void WithArray() { int arr[2]{ bbt_co_await GetInt(), 0 }; }\n'
        )
        self.assertEqual(
            [(r['line'], r['symbol']) for r in rows],
            [
                (1, 'TplFoo'),
                (2, 'SpecFoo'),
                (3, 'WrapOp'),
                (4, 'WrapMacro'),
                (5, 'Foo::Foo'),
                (8, 'Bar'),
                (9, 'operator()'),
                (11, 'operator<<'),
                (12, 'operator<'),
                (13, 'DeclRet'),
                (14, 'WithArray'),
            ],
            rows,
        )

    def test_allows_async_functions_lambdas_macro_lambdas_and_bbtco_main(self):
        rows = self.scan_rule(
            'bbt_co_async(Result) SendBody(Conn& conn) {\n'
            '  auto r = bbt_co_await conn.CoWrite(buf);\n'
            '  bbt_co_return r;\n'
            '}\n'
            'auto Trailing(Conn& conn) -> bbt_co_async(Result) {\n'
            '  auto r = bbt_co_await conn.CoWrite(buf);\n'
            '  bbt_co_return r;\n'
            '}\n'
            'void Start(Conn& conn) {\n'
            '  bbtco [&conn]() { bbt_co_await conn.CoWrite(buf); };\n'
            '  bbtco [&conn] { bbt_co_await conn.CoWrite(buf); };\n'
            '  bbtco [&conn]() -> decltype(conn.CoWrite(buf)) { bbt_co_await conn.CoWrite(buf); };\n'
            '  bbtco_ref { bbt_co_await conn.CoWrite(buf); };\n'
            '  bbtco_defer { bbt_co_await conn.CoWrite(buf); };\n'
            '  bbtco_ev_r(fd) [=](int, short) { bbt_co_await conn.CoWrite(buf); };\n'
            '  auto f = [&conn] -> decltype(conn.CoWrite(buf)) { bbt_co_await conn.CoWrite(buf); };\n'
            '  this->m_cb = [this]() { bbt_co_await Handle(); };\n'
            '  p->on_msg = [this] { bbt_co_await Handle(); };\n'
            '  auto cb = flag ? GetFallback() : [this]() { bbt_co_await Handle(); };\n'
            '}\n'
            'void bbtco_main() {\n'
            '  bbt_co_await Run();\n'
            '}\n'
        )
        self.assertEqual(rows, [])

    def test_allows_annotation_marker_and_still_catches_unmarked(self):
        rows = self.scan_rule(
            'bbt_co_async Result SendBody(Conn& conn) {\n'
            '  return bbt_co_await conn.CoWrite(buf);\n'
            '}\n'
            'template <class T>\n'
            'bbt_co_async std::optional<T> Load(T value) {\n'
            '  return bbt_co_await Fetch(value);\n'
            '}\n'
            'bbt_co_async result<void> Client::Connect() const {\n'
            '  return bbt_co_await DoConnect();\n'
            '}\n'
            'Result MissingMarker(Conn& conn) {\n'
            '  return bbt_co_await conn.CoWrite(buf);\n'
            '}\n'
        )
        self.assertEqual(
            [(r['line'], r['symbol']) for r in rows],
            [(12, 'MissingMarker')],
        )

    def test_suppression_comment_and_string_ignored(self):
        rows = self.scan_rule(
            'void Legacy() {\n'
            '  // bbt-lint: ignore-next-line await-in-non-async -- internal helper\n'
            '  bbt_co_await Run();\n'
            '  const char* s = "bbt_co_await Run();";\n'
            '}\n'
        )
        self.assertEqual(rows, [])


class BlockingInCoroutineTest(LintCase):
    def scan_rule(self, text):
        self.put('worker.cc', text)
        self.lint_config(config_text(scan=('blocking-in-coroutine',)))
        return self.findings(self.scan_json(), 'blocking-in-coroutine')

    def test_catches_thread_blocking_sleep_and_ignores_member_or_ns_calls(self):
        rows = self.scan_rule(
            'void Run(Timer& t, Timer* p) {\n'
            '  std::this_thread::sleep_for(std::chrono::milliseconds(10));\n'
            '  ::sleep(1);\n'
            '  usleep(1000);\n'
            '  :: usleep(500);\n'
            '  if (flag) return ::sleep(1);\n'
            '  else ::usleep(1);\n'
            '  bbtco_sleep(10);\n'
            '  t.sleep(10);\n'
            '  ns :: sleep(1);\n'
            '  ns :: usleep(1);\n'
            '  t . usleep(1);\n'
            '  p\n'
            '    ->nanosleep(1);\n'
            '}\n'
        )
        self.assertEqual([r['line'] for r in rows], [2, 3, 4, 5, 6, 7], rows)

    def test_ignore_comment_suppresses(self):
        rows = self.scan_rule(
            'void NativeThread() {\n'
            '  // bbt-lint: ignore-next-line blocking-in-coroutine -- runs on OS thread\n'
            '  std::this_thread::sleep_for(std::chrono::milliseconds(5));\n'
            '}\n'
        )
        self.assertEqual(rows, [])


class NestedStructInClassTest(LintCase):
    def scan_rule(self, text, extra=''):
        self.put('Scheduler.hpp', text)
        self.lint_config(config_text(scan=('nested-struct-in-class',), extra=extra))
        return self.findings(self.scan_json(), 'nested-struct-in-class')

    def test_catches_stateful_large_inherited_protected_and_skips_local_and_fnptr(self):
        rows = self.scan_rule(
            'class Scheduler {\n'
            '  struct TinyPair { int a; int b; };\n'
            '  struct Callbacks { void (*on_done)(int); };\n'
            '  struct BatchStartGate {\n'
            '    void Wait();\n'
            '    int count{0};\n'
            '  };\n'
            '  struct WorkerRecord {\n'
            '    int id{0};\n'
            '    int state{0};\n'
            '    int queue_len{0};\n'
            '    int load{0};\n'
            '  };\n'
            '  struct Derived : Base { int x; };\n'
            '  struct Middle {\n'
            '    struct Deep {\n'
            '     protected:\n'
            '      int secret{0};\n'
            '    };\n'
            '  };\n'
            '  // bbt-lint: ignore-next-line nested-struct-in-class -- intentional\n'
            '  struct Ignored { void Run(); };\n'
            '  void Handle() {\n'
            '    struct LocalGuard { ~LocalGuard() {} };\n'
            '    (void)LocalGuard{};\n'
            '  }\n'
            '};\n'
        )
        self.assertEqual(
            [(r['line'], r['symbol']) for r in rows],
            [
                (4, 'Scheduler::BatchStartGate'),
                (8, 'Scheduler::WorkerRecord'),
                (14, 'Scheduler::Derived'),
                (16, 'Scheduler::Middle::Deep'),
            ],
            rows,
        )

    def test_min_fields_option_override(self):
        rows = self.scan_rule(
            'class Box { struct Pair { int a; int b; }; };\n',
            extra='[rules.nested-struct-in-class]\noptions = { min_fields = 2 }\n',
        )
        self.assertEqual([(r['line'], r['symbol']) for r in rows], [(1, 'Box::Pair')])


class ChangedLinesHookAndReviewPrepTest(GitCase):
    def test_changed_lines_hooks_commit_push_isolation_exclude_symlink_and_multiline_alias(self):
        self.put(
            'legacy.cc',
            'void Old() {\n'
            '  detail::Hook_Sleep(1);\n'
            '  std::map<\n'
            '    std::string,\n'
            '    std::vector<int>> multi_var;\n'
            '  std::this_thread::sleep_for(std::chrono::milliseconds(1));\n'
            '  bbt_co_await OldOp();\n'
            '}\n',
            root=self.repo,
        )
        self.put(
            '.config/lint.toml',
            config_text(
                commit=(
                    'coroutine-sugar',
                    'nested-type-alias',
                    'await-in-non-async',
                    'blocking-in-coroutine',
                    'nested-struct-in-class',
                ),
                push=('blocking-in-coroutine',),
                extra=(
                    '[[exclude]]\n'
                    'rule = "blocking-in-coroutine"\n'
                    'path = "legacy.cc"\n'
                    'symbol = "::sleep"\n'
                    'reason = "test exclusion"\n'
                ),
            ),
            root=self.repo,
        )
        self.commit_all('baseline with legacy')
        base_tip = self.git('rev-parse', 'HEAD').stdout.strip()

        # Touch only a clean new line + nested-struct-in-class (defaults to warn in hook).
        self.put(
            'legacy.cc',
            'class Holder { struct Inner { void Run(); }; };\n'
            'void Old() {\n'
            '  detail::Hook_Sleep(1);\n'
            '  std::map<\n'
            '    std::string,\n'
            '    std::vector<int>> multi_var;\n'
            '  std::this_thread::sleep_for(std::chrono::milliseconds(1));\n'
            '  bbt_co_await OldOp();\n'
            '  ::sleep(1);\n'
            '  int clean_new_line = 42;\n'
            '}\n',
            root=self.repo,
        )
        self.git('add', 'legacy.cc')
        # Add an unstaged violation in worktree; commit hook must inspect index only.
        self.put(
            'legacy.cc',
            (self.repo / 'legacy.cc').read_text(encoding='utf-8') + 'void Dirty() { usleep(1); }\n',
            root=self.repo,
        )
        p_clean = self.commit_hook()
        self.assertEqual(p_clean.returncode, 0, p_clean.stderr)
        self.assertIn('WARN nested-struct-in-class', p_clean.stderr)
        self.assertNotIn('usleep', p_clean.stderr)

        # Edit line 6 of multi-line template declaration to reach depth 3 while line 4 is untouched.
        self.put(
            'legacy.cc',
            'class Holder { struct Inner { void Run(); }; };\n'
            'void Old() {\n'
            '  detail::Hook_Sleep(1);\n'
            '  std::map<\n'
            '    std::string,\n'
            '    std::vector<std::pair<int, int>>> multi_var;\n'
            '  std::this_thread::sleep_for(std::chrono::milliseconds(1));\n'
            '  bbt_co_await OldOp();\n'
            '  ::sleep(1);\n'
            '  int clean_new_line = 42;\n'
            '}\n',
            root=self.repo,
        )
        self.git('add', 'legacy.cc')
        p_alias = self.commit_hook()
        self.assertEqual(p_alias.returncode, 1, p_alias.stderr)
        self.assertIn('legacy.cc:4: nested-type-alias', p_alias.stderr)

        # Push hook path catches newly committed blocking call (`usleep`, not excluded).
        self.put('push_bad.cc', 'void PushFn() { usleep(10); }\n', root=self.repo)
        self.git('reset', '-q', 'legacy.cc')
        self.git('checkout', '-q', '--', 'legacy.cc')
        self.git('add', 'push_bad.cc')
        self.git('commit', '-qm', 'add push_bad')
        tip = self.git('rev-parse', 'HEAD').stdout.strip()
        p_push = self.push_hook(tip, old=base_tip)
        self.assertEqual(p_push.returncode, 1, p_push.stderr)
        self.assertIn('push_bad.cc:1: blocking-in-coroutine', p_push.stderr)

        # Symlink source in staged commit must fail closed with exit 2.
        os.symlink('push_bad.cc', self.repo / 'linked.cc')
        self.git('add', 'linked.cc')
        p_sym = self.commit_hook()
        self.assertEqual(p_sym.returncode, 2, p_sym.stderr)
        self.assertIn('linked.cc:1: symlink', p_sym.stderr)
        self.git('reset', '-q', 'linked.cc')
        (self.repo / 'linked.cc').unlink()

        # Unterminated string literal in changed file must fail closed with exit 2.
        self.put('broken.cc', 'void Bad() { const char* s = "unterminated;\n}\n', root=self.repo)
        self.git('add', 'broken.cc')
        p_lex = self.commit_hook()
        self.assertEqual(p_lex.returncode, 2, p_lex.stderr)
        self.assertIn('broken.cc:1:', p_lex.stderr)

    def test_review_prep_spans_excludes_binary_non_utf8_markdown_and_bad_ref(self):
        self.put(
            'api.hpp',
            '#pragma once\n'
            'template <typename T>\n'
            'int Compute(T x)\n'
            '{\n'
            '  if (x > 0) return 1;\n'
            '  return 0;\n'
            '}\n'
            'int InlineBrace(int x) { int a{1};\n'
            '  if (x > 0) return a;\n'
            '  return 0;\n'
            '}\n'
            'struct Outer { struct Tiny { int x; };\n'
            '  void Run();\n'
            '};\n',
            root=self.repo,
        )
        self.put(
            'alias.cc',
            'std::map<\n'
            '  std::string,\n'
            '  std::vector<int>> table;\n',
            root=self.repo,
        )
        self.put(
            '.config/lint.toml',
            config_text(
                extra=(
                    '[scope]\n'
                    'exclude = ["tests/*"]\n\n'
                    '[[exclude]]\n'
                    'rule = "blocking-in-coroutine"\n'
                    'path = "alias.cc"\n'
                    'symbol = "::sleep"\n'
                    'reason = "allowed in fixture"\n'
                ),
            ),
            root=self.repo,
        )
        self.commit_all('base')
        base_sha = self.git('rev-parse', 'HEAD').stdout.strip()

        # Edit template signature line (line 3), body line after same-line `{}` (line 9),
        # and line 13 inside `Outer` (not `Tiny`); also bump multi-line alias to 3 layers.
        self.put(
            'api.hpp',
            '#pragma once\n'
            'template <typename T>\n'
            'int Compute(T x, int y)\n'
            '{\n'
            '  if (x > 0) return 1;\n'
            '  return 0;\n'
            '}\n'
            'int InlineBrace(int x) { int a{1};\n'
            '  if (x > 1) return a;\n'
            '  return 0;\n'
            '}\n'
            'struct Outer { struct Tiny { int x; };\n'
            '  void RunNow();\n'
            '};\n',
            root=self.repo,
        )
        self.put(
            'alias.cc',
            'std::map<\n'
            '  std::string,\n'
            '  std::vector<std::pair<int, int>>> table;\n'
            'void Suppressed() { ::sleep(1); }\n',
            root=self.repo,
        )
        (self.repo / 'bin.cc').write_bytes(b'int x = 0;\x00binary\n')
        (self.repo / 'bad_utf8.cc').write_bytes(b'int y = 1; // \xff\xfe\n')
        os.symlink('alias.cc', self.repo / 'sym.cc')
        self.put('tests/ignored.cc', 'void Ignored() { usleep(1); }\n', root=self.repo)
        self.commit_all('edits with spans and edge files')
        head_sha = self.git('rev-parse', 'HEAD').stdout.strip()

        proc = subprocess.run(
            [sys.executable, '-IB', str(REVIEW_PREP),
             '--root', str(self.repo), '--base', base_sha, '--head', head_sha, '--format', 'json'],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        pairs = {(f['review_rule'], f['rule'], f['file'], f['symbol']) for f in data['findings']}
        self.assertIn(('R-202', 'header-implementation', 'api.hpp', 'Compute'), pairs)
        self.assertIn(('R-202', 'header-implementation', 'api.hpp', 'InlineBrace'), pairs)
        self.assertIn(('R-205', 'type-role', 'api.hpp', 'Outer'), pairs)
        self.assertIn(('R-207', 'nested-type-alias', 'alias.cc', 'std::map'), pairs)
        # Excluded symbol (`::sleep`) and excluded scope (`tests/*`) must not appear.
        self.assertFalse(any(f['file'].startswith('tests/') for f in data['findings']))
        self.assertFalse(any(f['rule'] == 'blocking-in-coroutine' for f in data['findings']))

        gap_codes = {(g['code'], g['location']) for g in data['gaps']}
        self.assertIn(('binary_source_skipped', 'bin.cc'), gap_codes)
        self.assertIn(('non_utf8_source', 'bad_utf8.cc'), gap_codes)
        self.assertIn(('symlink_not_followed', 'sym.cc'), gap_codes)
        self.assertIn(('clang_tidy_not_run', ''), gap_codes)

        # Markdown rendering succeeds and groups by R-xxx.
        proc_md = subprocess.run(
            [sys.executable, '-IB', str(REVIEW_PREP),
             '--root', str(self.repo), '--base', base_sha, '--head', head_sha, '--format', 'markdown'],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc_md.returncode, 0, proc_md.stderr)
        self.assertIn('### R-202', proc_md.stdout)
        self.assertIn('### R-207', proc_md.stdout)
        self.assertIn('[binary_source_skipped]', proc_md.stdout)

        # Invalid git ref fails closed with exit 2.
        proc_bad = subprocess.run(
            [sys.executable, '-IB', str(REVIEW_PREP),
             '--root', str(self.repo), '--base', '--bad-ref', '--head', head_sha],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc_bad.returncode, 2)

    def test_review_prep_preserves_valid_clang_tidy_findings_when_another_tu_fails_compile(self):
        if not shutil.which('clang-tidy') or not shutil.which('g++'):
            self.skipTest('clang-tidy and g++ required for real clang-tidy integration test')

        self.put(
            'good.hpp',
            '#pragma once\n'
            '#include <string>\n'
            'struct Base { virtual ~Base() = default; virtual void Run(std::string s) = 0; };\n',
            root=self.repo,
        )
        self.put('good.cc', '#include "good.hpp"\n', root=self.repo)
        self.put('broken_tu.cc', 'int seed = 0;\n', root=self.repo)
        self.commit_all('base')
        base_sha = self.git('rev-parse', 'HEAD').stdout.strip()

        self.put(
            'good.hpp',
            '#pragma once\n'
            '#include <string>\n'
            'struct Base { virtual ~Base() = default; virtual void Run(std::string s) = 0; };\n'
            'struct BadEntity : Base {\n'
            '  void Run(std::string s);\n'
            '};\n',
            root=self.repo,
        )
        self.put(
            'good.cc',
            '#include "good.hpp"\n'
            '#include <memory>\n'
            'void BadEntity::Run(std::string s) {\n'
            '  auto p = std::unique_ptr<int>(new int(1));\n'
            '  (void)p; (void)s;\n'
            '}\n',
            root=self.repo,
        )
        # Deliberately uncompilable TU alongside the valid TU: clang_tidy_diff.py exits 2
        # while still emitting JSON findings for good.cc + compile_errors for broken_tu.cc.
        self.put('broken_tu.cc', 'int seed = unknown_symbol_xyz;\n', root=self.repo)
        self.commit_all('valid TU plus broken TU')
        head_sha = self.git('rev-parse', 'HEAD').stdout.strip()

        cdb = self.repo / 'build'
        cdb.mkdir()
        (cdb / 'compile_commands.json').write_text(
            json.dumps([
                {
                    'directory': str(self.repo),
                    'command': f'g++ -std=c++17 -c {self.repo}/good.cc -o {cdb}/good.o',
                    'file': str(self.repo / 'good.cc'),
                },
                {
                    'directory': str(self.repo),
                    'command': f'g++ -std=c++17 -c {self.repo}/broken_tu.cc -o {cdb}/broken_tu.o',
                    'file': str(self.repo / 'broken_tu.cc'),
                },
            ]),
            encoding='utf-8',
        )
        proc = subprocess.run(
            [sys.executable, '-IB', str(REVIEW_PREP),
             '--root', str(self.repo), '--base', base_sha, '--head', head_sha,
             '--compile-db', str(cdb), '--format', 'json'],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        rules = {(f['review_rule'], f['rule']) for f in data['findings']}
        self.assertIn(('R-401', 'clang-tidy:modernize-use-override'), rules)
        self.assertIn(('R-401', 'clang-tidy:modernize-make-unique'), rules)
        self.assertTrue(
            any(g['code'] == 'clang_tidy_compile_error' and 'broken_tu.cc' in g['location'] for g in data['gaps']),
            data['gaps'],
        )


if __name__ == '__main__':
    unittest.main()
