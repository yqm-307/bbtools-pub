"""Borrow guidance via the real CLI and clangd; C++ examples are never run."""

import json
import re
from collections import Counter

from _support import config_text
from test_design_borrow_batch import (
    BATCH_FILES, CHECKS, POP_KEY, STORAGE_KEY, STRING_KEY,
)
from test_design_vector_append import ALL_CHECKS, APPEND_CHECKS, APPEND_FILES
from test_design_vector_borrow import BorrowFixture, G17, invariant_report


# Reuse the P5 inputs rather than testing guidance against its own example text.
HITS = dict(zip(CHECKS, (
    'b01-push-back.cpp', 'b22-view-append.cpp', 'b06-pop-back.cpp',
    'owner-02-ref-across-resize.cpp', 'string-assign.cpp',
)))
FIVE_HITS = {name: BATCH_FILES[name] for name in HITS.values()}
CJK = r'[\u3400-\u9fff]'
HEAD = re.compile(r'^([^\n:]+\.cpp):(\d+): [^\n\[]+\[(design\.[^\]]+)\] ', re.M)
ROLES = {'owner': '所有者', 'borrow': '借用', 'change': '修改', 'use': '使用'}
GUIDE_PROSE = ('title', 'why', 'caveats')
SOLUTION_PROSE = ('intent', 'advice')


class BorrowGuidanceAcceptance(BorrowFixture):
    def output(self, fmt, lang, keys=(), *, status=0):
        args = ['--design', '--lang', lang]
        if fmt is not None:
            args += ['--format', fmt]
        for key in keys:
            args += ['--check', key]
        p = self.run_lint(*args)
        self.assertEqual(p.returncode, status, (p.stdout, p.stderr))
        return p.stdout

    def assert_complete(self, report, files):
        self.assertIs(report['coverage']['complete'], True, report['coverage'])
        self.assertEqual(report['coverage']['missing_inputs'], [])
        self.assertCountEqual(report['coverage']['tus'], list(files))

    def assert_string(self, obj, field, lang=None):
        self.assertIn(field, obj)
        value = obj[field]
        self.assertIsInstance(value, str)
        self.assertTrue(value.strip(), field)
        if lang == 'zh':
            self.assertRegex(value, CJK)
        elif lang == 'en':
            self.assertNotRegex(value, CJK)
            self.assertRegex(value, r'[A-Za-z]')

    def guides(self, report, lang):
        self.assertIn('guidance', report, 'findings must have associated P5.1 guidance')
        guides = report['guidance']
        self.assertIsInstance(guides, dict)
        self.assertEqual(set(guides), {row['key'] for row in report['findings']})
        for key, guide in guides.items():
            with self.subTest(key=key, lang=lang):
                self.assertIsInstance(guide, dict)
                self.assertNotIn('evidence', guide, 'evidence belongs to each finding')
                self.assertNotIn('facts', guide, 'facts belong to each finding')
                for field in GUIDE_PROSE:
                    self.assert_string(guide, field, lang)
                self.assert_string(guide, 'bad_example')
                self.assertIsInstance(guide.get('solutions'), list)
                self.assertTrue(guide['solutions'], key)
                for solution in guide['solutions']:
                    self.assertIsInstance(solution, dict)
                    for field in SOLUTION_PROSE:
                        self.assert_string(solution, field, lang)
                    self.assert_string(solution, 'example')
                intents = [s['intent'] for s in guide['solutions']]
                self.assertEqual(len(set(intents)), len(intents), 'solutions distinguish intents')
        return guides

    def test_json_localizes_only_prose_and_all_published_examples_are_checkable(self):
        self.fixture(FIVE_HITS, *CHECKS.values())
        # Reject duplicate JSON members before the decoder can silently overwrite one.
        def unique_members(pairs):
            obj = dict(pairs)
            self.assertEqual(len(pairs), len(obj), 'repeated JSON member')
            return obj

        en = json.loads(self.output('json', 'en', CHECKS), object_pairs_hook=unique_members)
        zh = self.report(CHECKS, lang='zh')
        for report in (en, zh):
            self.assert_complete(report, FIVE_HITS)
            self.assertCountEqual([(row['file'], row['key']) for row in report['findings']],
                                  [(name, CHECKS[alias]) for alias, name in HITS.items()])
        examples = self.guides(en, 'en')
        self.guides(zh, 'zh')
        self.assertEqual(invariant_report(en), invariant_report(zh),
                         'including source positions, facts, fingerprints, counts and example code')

        for alias in ('B01', 'B22', 'S19'):
            key = CHECKS[alias]
            for lang, guide, old, new in (
                ('en', examples[key], r'(?i)\b(old|original|snapshot|copy|preserve)\b',
                 r'(?i)\b(new|updated|current|fresh|reacquir\w*)\b'),
                ('zh', zh['guidance'][key], r'原|旧|复制|快照', r'新|当前|变更后|修改后|重新'),
            ):
                with self.subTest(alias=alias, lang=lang):
                    intents = [item['intent'] for item in guide['solutions']]
                    self.assertTrue(any(a != b and re.search(old, a) and re.search(new, b)
                                        for a in intents for b in intents), intents)
        caveats = examples[CHECKS['B01']]['caveats']
        self.assertRegex(caveats, r'(?i)\bcost\w*\b|expensive')
        self.assertRegex(caveats, r'(?i)non[- ]?copyable|not copyable|cannot (be copied|copy)|move-only|'
                                  r'\bcop(?:y|ies|ying)\b[^.]*\bunavailable\b')
        self.assertIn('reserve', caveats)
        chinese_caveats = zh['guidance'][CHECKS['B01']]['caveats']
        self.assertRegex(chinese_caveats, r'成本|开销')
        self.assertRegex(chinese_caveats, r'(不可|不能|无法)(复制|拷贝)')
        self.assertIn('reserve', chinese_caveats)

        self.assert_examples(examples, CHECKS, CHECKS, FIVE_HITS)

    def test_append_guidance_in_both_languages_and_examples_rescan(self):
        hits = {'V03': 'v03-front.cpp', 'V04': 'v04-emplace_back.cpp', 'V05': 'v05-back.cpp'}
        files = {name: APPEND_FILES[name] for name in hits.values()}
        self.fixture(files, *APPEND_CHECKS.values())
        reports = {}
        for lang, why, bad in (('en', r'(?im)^\s*(why|reason):', r'(?im)^\s*(bad|incorrect) example:'),
                               ('zh', r'(?m)^\s*原因：', r'(?m)^\s*错误示例')):
            report = reports[lang] = self.report(APPEND_CHECKS, lang=lang, clangd_starts=1)
            with self.subTest(lang=lang):
                self.assert_complete(report, files)
                self.assertCountEqual([(row['file'], row['key']) for row in report['findings']],
                                      [(name, APPEND_CHECKS[alias]) for alias, name in hits.items()])
                guides = self.guides(report, lang)
                detail = self.output('diagnostic', lang, APPEND_CHECKS)
                headers = list(HEAD.finditer(detail))
                self.assertEqual([(m[1], int(m[2]), m[3]) for m in headers],
                                 [(row['file'], row['line'], row['key']) for row in report['findings']])
                for i, (header, row) in enumerate(zip(headers, report['findings'])):
                    block = detail[header.end():headers[i + 1].start() if i + 1 < len(headers) else len(detail)]
                    guide = guides[row['key']]
                    self.assert_string(row, 'message', lang)
                    self.assertIn(row['message'], block)
                    self.assertRegex(block, why)
                    self.assertRegex(block, bad)
                    for fragment in (guide['why'], guide['caveats'], *guide['bad_example'].splitlines(),
                                     *(part for sol in guide['solutions'] for part in
                                       (sol['intent'], sol['advice'], *sol['example'].splitlines()))):
                        self.assertIn(fragment.strip(), block)
        self.assertEqual(invariant_report(reports['en']), invariant_report(reports['zh']))
        self.assert_examples(reports['en']['guidance'], APPEND_CHECKS, ALL_CHECKS, files)

    def assert_examples(self, examples, example_checks, scan_checks, previous_files):
        headers = '#include <vector>\n#include <string>\n#include <string_view>\n'
        files, bad = {}, {}
        for alias, key in example_checks.items():
            guide = examples[key]
            bad[f'examples/{alias}-bad.cpp'] = key
            bodies = {'bad': guide['bad_example'], **{
                f'fix-{n}': sol['example'] for n, sol in enumerate(guide['solutions'], 1)}}
            for kind, body in bodies.items():
                files[f'examples/{alias}-{kind}.cpp'] = headers + 'int f() {\n' + body + '\n}\n'
        self.fixture(files, *scan_checks.values(),
                     extra='[scope]\nexclude = ' + json.dumps(list(previous_files)) + '\n')
        for name in files:
            with self.subTest(example=name):
                p = self.run_cmd('/usr/bin/c++', '-std=c++17', '-fsyntax-only',
                                 '-Werror=return-type', str(self.root / name), timeout=15)
                self.assertEqual(p.returncode, 0, (name, p.stdout, p.stderr))
        parsed = self.report(scan_checks, clangd_starts=1)
        self.assert_complete(parsed, files)
        observed = {(row['file'], row['key']) for row in parsed['findings']}
        self.assertTrue(set(bad.items()) <= observed, (bad, observed))
        self.assertEqual({name for name, _ in observed}, set(bad), 'no recommended example may hit')
        self.assertEqual(list(self.root.rglob('*.o')), [], 'syntax-only; no objects produced')

    def test_diagnostic_expands_at_first_hit_per_key_without_losing_evidence(self):
        # Put repeated B06 findings on both sides of other keys in sorted report order.
        # Share the declaration line and separate the remaining evidence by > a normal frame.
        repeated = ('#include <vector>\nint repeated() {\n'
                    '    std::vector<int> fixture_vec{42}; int& fixture_ref = fixture_vec.back();\n'
                    + '\n' * 7 + '    fixture_vec.pop_back();\n' + '\n' * 7
                    + ''.join(f'    int observed{i} = fixture_ref;\n' for i in range(9))
                    + '    return fixture_ref;\n}\n')
        files = {name: source for name, source in FIVE_HITS.items() if name != HITS['B06']}
        files.update({'a-pop.cpp': repeated, 'z-pop.cpp': repeated})
        files.update({name: BATCH_FILES[name] for name in ('owner-04-ref-across-clear.cpp', 'string-clear.cpp')})
        self.fixture(files, *CHECKS.values())
        report = self.report(CHECKS, lang='zh', clangd_starts=1)
        self.assert_complete(report, files)
        rows = report['findings']
        counts = Counter(row['key'] for row in rows)
        self.assertEqual(counts,
                         {key: 20 if key == POP_KEY else 2 if key in (STORAGE_KEY, STRING_KEY) else 1
                          for key in CHECKS.values()})
        self.assertEqual(len({(row['file'], row['line'], row['key']) for row in rows}), len(rows))
        for name in ('a-pop.cpp', 'z-pop.cpp'):
            expected = [n for n, line in enumerate(repeated.splitlines(), 1)
                        if ' = fixture_ref;' in line or 'return fixture_ref;' in line]
            self.assertEqual([r['line'] for r in rows if r['key'] == POP_KEY and r['file'] == name], expected)
        guide = self.guides(report, 'zh')
        detail = self.output('diagnostic', 'zh', CHECKS)
        self.assertEqual(detail, self.output(None, 'zh', CHECKS))
        headers = list(HEAD.finditer(detail))
        self.assertEqual([(m[1], int(m[2]), m[3]) for m in headers],
                         [(r['file'], r['line'], r['key']) for r in rows])
        seen = set()
        for i, (row, head) in enumerate(zip(rows, headers)):
            key = row['key']
            with self.subTest(key=key, file=row['file'], line=row['line']):
                block = detail[head.end():headers[i + 1].start() if i + 1 < len(headers) else len(detail)]
                self.assertIn(row['message'], block)
                marker = re.search(r'^\s*错误示例', block, re.M)
                evidence = block[:marker.start()] if marker else block
                sites = {}
                for role, label in ROLES.items():
                    fact = row['facts'][role]
                    self.assertEqual(fact['path'], row['file'])
                    sites.setdefault(fact['line'], []).append(label)
                for line, labels in sites.items():
                    source = files[row['file']].splitlines()[line - 1].strip()
                    frame = re.findall(r'^\s*[>+]?\s*' + str(line) + r'\s*\|\s*' +
                                       re.escape(source) + r'(.*)$', evidence, re.M)
                    self.assertEqual(len(frame), 1, (line, source, block))
                    for label in labels:
                        self.assertIn(label, frame[0])
                if key in (STORAGE_KEY, STRING_KEY):
                    self.assertIn(row['facts']['operation'], row['message'])
                for label in ('原因：', '错误示例', '注意：'):
                    self.assertEqual(len(re.findall(r'^\s*' + label, block, re.M)), int(key not in seen))
                if key not in seen:
                    entry = guide[key]
                    offset = 0
                    for fragment in [entry['title'], entry['why'], *entry['bad_example'].splitlines(),
                                     *(part for solution in entry['solutions']
                                       for part in (solution['intent'], solution['advice'],
                                                    *solution['example'].splitlines())), entry['caveats']]:
                        at = block.find(fragment, offset)
                        self.assertGreaterEqual(at, offset, (fragment, block))
                        offset = at + len(fragment)
                seen.add(key)
        text = self.output('text', 'zh', CHECKS)
        expected_hits = [
            f"{row['file']}:{row['line']} {row['key']} {row['status'].upper()} {row['symbol']} {row['message']}"
            for row in rows]
        expected_summaries = [
            f".:1 {row['key']} {row['status'].upper()} {row['slug']} findings={counts[row['key']]}"
            for row in report['checks']]
        self.assertEqual(text.splitlines(), expected_hits + expected_summaries)

    def test_b06_english_detail(self):
        name = HITS['B06']
        self.fixture({name: FIVE_HITS[name]}, POP_KEY)
        report = self.report((POP_KEY,))
        self.assertEqual(len(report['findings']), 1)
        guide = self.guides(report, 'en')[POP_KEY]
        text = self.output('diagnostic', 'en', (POP_KEY,))
        hit = HEAD.search(text)
        if hit is None:
            self.fail(text)
        self.assertEqual((hit[1], int(hit[2]), hit[3]), (name, report['findings'][0]['line'], POP_KEY))
        block = text[hit.end():]
        self.assertRegex(block, r'(?im)^\s*(why|reason):')
        self.assertRegex(block, r'(?im)^\s*(bad|incorrect) example:')
        self.assertRegex(block, r'(?im)^\s*(note|caveats?):')
        self.assertIn(guide['why'], block)
        self.assertIn(guide['caveats'], block)
        for fix in guide['solutions']:
            self.assertIn(fix['intent'], block)
            self.assertIn(fix['advice'], block)
        self.assertNotRegex(block, r'原因：|错误示例|注意：|所有者')

    def test_no_guidance_for_no_hit_disabled_or_gap_only_and_ordinary_scan(self):
        name = HITS['B01']
        key = CHECKS['B01']
        cases = [('clean', G17, (key,), True, 0, 'not_reported'),
                 ('disabled', FIVE_HITS[name], (), True, 0, 'disabled'),
                 ('gap', FIVE_HITS[name], (key,), False, 2, 'uncovered')]
        for case, source, enabled, cdb, status, check_status in cases:
            with self.subTest(case=case):
                self.fixture({name: source}, *enabled)
                if not cdb:
                    (self.root / 'build-vscode/compile_commands.json').unlink()
                report = self.report((key,), status=status, clangd_starts=int(bool(enabled) and cdb))
                self.assert_check(report, key, check_status)
                self.assertEqual(report['findings'], [])
                self.assertNotIn('guidance', report)
                detail = self.output('diagnostic', 'zh', (key,), status=status)
                self.assertNotRegex(detail, r'原因：|错误示例|注意：')
        self.fixture(FIVE_HITS, *CHECKS.values())
        self.put('.config/lint.toml', config_text())  # ordinary scan uses its own config schema
        scan = self.run_lint('--format', 'json', observe=True)
        self.assertEqual(scan.returncode, 0, (scan.stdout, scan.stderr))
        self.assertNotIn('QA_POPEN ', scan.stderr, 'ordinary scan must not start AST analysis')
        report = json.loads(scan.stdout)
        self.assertEqual(report['schema_version'], 1)
        self.assertNotIn('guidance', report)
        self.assertNotIn('checks', report)
        self.assertFalse(any(row.get('rule') in CHECKS.values() for row in report['findings']))
