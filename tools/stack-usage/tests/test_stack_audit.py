"""Bundle/CMake contracts and integration with the fixed toolkit submodule."""
import json
import os
import shlex
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PUB = Path(__file__).resolve().parents[3]
AUDIT = PUB / 'tools/stack-usage/stack_audit.py'

class StackAudit(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def call(self, *args, format='json'):
        env = os.environ.copy()
        env.pop('BBT_TOOLKIT_ROOT', None)
        p = subprocess.run([sys.executable, '-IB',str(AUDIT),'--format',format,*map(str,args)],
                           text=True,capture_output=True,timeout=30,env=env)
        if format != 'json':
            return p.returncode, p.stdout
        try:
            report = json.loads(p.stdout)
        except json.JSONDecodeError:
            self.fail(f'{args!r}: exit {p.returncode}\n{p.stdout}\n{p.stderr}')
        self.assertEqual(report['exit'], p.returncode, report)
        return p.returncode, report

    def save(self, name, value):
        path = self.root/name
        path.write_text(json.dumps(value))
        return path

    def test_ast_default_toolkit_unknown_preset(self):
        (self.root/'a.cc').write_text('void f(){ char a[511], b[512], c[1024]; }\n')
        db = self.save('compile_commands.json',[dict(directory=str(self.root),file='a.cc',
                                                    arguments=['g++','-std=c++17','-c','a.cc'])])
        code, r = self.call('ast', '--root', self.root, '--cdb', db)
        self.assertEqual(code,0,r)
        self.assertEqual({x['symbol']:x['facts']['priority'] for x in r['reports']['ast']['findings']},
                         dict(b='regular',c='high'))
        report = self.save('wrapped-ast.json', r)
        status, bundle = self.call('bundle', '--ast-report', report)
        self.assertEqual((status,bundle['reports']['ast']),(0,r['reports']['ast']))

    def test_frames_rejects_missing_explicit_toolkit(self):
        toolkit = self.root / 'missing-toolkit'
        status, report = self.call('frames', '--toolkit-root', toolkit,
                                   '--build-dir', self.root, '--build-config', 'Debug')
        self.assertEqual(status, 2, report)
        self.assertEqual(report['reports']['frames'], [])
        gap, = report['gaps']
        self.assertEqual((gap['id'], gap['source'], gap['code'], gap['file']),
                         ('S07', 'frames', 'REPORT_INPUT', str(toolkit / 'tools/stack-usage/su_audit.py')))

    def test_bundle_separation_and_existing_exceeds_exit(self):
        ast = dict(schema_version=1, tool=dict(name='bbt-check'), exit=2, findings=[],
                   checks=['S01', 'S03'],
                   stack_coverage=dict(missing_command_files=['missing.cc']), gaps=[
                       dict(id='A07', code='A07', reason='effect is unknown'),
                       dict(id='S07', code='STACK_LAYOUT_UNKNOWN', reason='layout is unknown'),
                       dict(id='INPUT', code='NO_AST', file='missing.cc', reason='missing command'),
                   ])
        frames = dict(schema_version=1, tool=dict(name='su-audit'), build_config='Debug',
                      build_dir=str(self.root), coverage={}, exit=2,
                      gaps=[dict(code='MISSING_SU', file=str(self.root), reason='no .su files')],
                      frames=[], bounded_dynamic=[], unbounded_dynamic=[])
        critical_path = [dict(symbol='entry', bytes=2048), dict(symbol='helper', bytes=512)]
        budget = dict(schema_version=1, status='EXCEEDS', entries=[dict(name='entry', status='EXCEEDS',
                      critical_path=critical_path, unknown_edges=['unresolved function pointer'])],
                      unknown_edges=['unresolved external call'])
        a, f, b = (self.save(name, value) for name, value in [('a.json',ast),('f.json',frames),('b.json',budget)])
        code, r = self.call('bundle','--budget-report',b)
        self.assertEqual(code,1,r)
        self.assertEqual(r['reports']['budget'],budget)
        self.assertCountEqual([(g['code'], g['reason']) for g in r['gaps']], [
            ('UNKNOWN_EDGE', 'unresolved function pointer'), ('UNKNOWN_EDGE', 'unresolved external call'),
        ])
        code, r = self.call('bundle','--ast-report',a,'--frames-report',f,'--budget-report',b)
        self.assertEqual(code,2,r)
        self.assertEqual(r['reports'],dict(ast=ast,frames=[frames],budget=budget))
        self.assertCountEqual([(g['id'], g['source'], g['code']) for g in r['gaps']], [
            ('S07', 'ast', 'STACK_LAYOUT_UNKNOWN'), ('S07', 'ast', 'NO_COMPILE_COMMAND'),
            ('S07', 'frames', 'MISSING_SU'), ('S07', 'budget', 'UNKNOWN_EDGE'),
            ('S07', 'budget', 'UNKNOWN_EDGE'),
        ])
        code, text = self.call('bundle','--budget-report',b,format='text')
        self.assertEqual(code,1,text)
        self.assertIn('S06: EXCEEDS', text)
        path, = [line.split('critical_path: ', 1)[1] for line in text.splitlines()
                 if line.lstrip().startswith('critical_path: ')]
        self.assertEqual(json.loads(path), budget['entries'][0]['critical_path'])
        self.assertIn('unresolved function pointer', text)
        self.assertIn('unresolved external call', text)
        for output in (json.dumps(r), text):
            self.assertNotRegex(output, r'\b(?:SAFE|PROVEN_SAFE)\b|保证不爆栈')

    def test_bundle_keeps_context_failures_regardless_of_package(self):
        gaps = [
            dict(id='third-party-prepare', code='PREPARE', file='.', line=1,
                 reason='third-party-prepare: could not load declarations'),
            dict(id='alternate-inspector', code='INSPECT', file='demo.cc', line=4,
                 reason='alternate-inspector: could not inspect the AST'),
            dict(id='custom-domain', code='PUBLISH_CONTEXT', file='.', line=1,
                 reason='custom-domain: could not publish stack domains'),
        ]
        ast = dict(schema_version=1, tool=dict(name='bbt-check'), exit=2,
                   checks=['S01', 'S03'], findings=[], gaps=gaps)
        path = self.save('context-errors.json', ast)
        status, report = self.call('bundle', '--ast-report', path)
        self.assertEqual(status, 2, report)
        self.assertEqual(report['reports']['ast'], ast)
        self.assertCountEqual(report['gaps'], [dict(g, id='S07', source='ast') for g in gaps])
        status, text = self.call('bundle', '--ast-report', path, format='text')
        self.assertEqual(status, 2, text)
        self.assertCountEqual([line for line in text.splitlines() if line.startswith('S07 ')], [
            f"S07 ast/{g['code']} {g['file']}:{g['line']}: {g['reason']}" for g in gaps
        ])

    def test_bundle_deduplicates_shared_ast_input_gap_without_merging_distinct_gaps(self):
        shared = dict(code='NO_BUILD_DB', file='a.cc', line=1, reason='compilation database missing')
        events = [shared, dict(shared, file='b.cc'), dict(shared, reason='alternate database missing')]
        ast = dict(schema_version=1, tool=dict(name='bbt-check'), exit=2, checks=['B01', 'S01'],
                   findings=[], gaps=[dict(shared, id='INPUT'), *(dict(g, id='S07') for g in events)])
        path = self.save('mixed-ast.json', ast)
        status, report = self.call('bundle', '--ast-report', path)
        self.assertEqual(status, 2, report)
        self.assertEqual(report['reports']['ast'], ast)
        self.assertCountEqual(report['gaps'], [dict(g, id='S07', source='ast') for g in events])
        status, text = self.call('bundle', '--ast-report', path, format='text')
        self.assertEqual(status, 2, text)
        self.assertCountEqual([line for line in text.splitlines() if line.startswith('S07 ')], [
            f"S07 ast/{g['code']} {g['file']}:{g['line']}: {g['reason']}" for g in events
        ])

    def completed_ast(self, rule):
        return dict(schema_version=1, tool=dict(name='bbt-check'), exit=0, checks=[rule],
                    findings=[], gaps=[], stack_coverage=dict(scanned_tus=1, target_tus=1,
                        missing_compile_commands=0, missing_command_files=[],
                        known_layout_objects=0, unknown_layout_objects=0))

    def assert_rejected_report(self, kind, value):
        path = self.save(f'{kind}.json', value)
        status, report = self.call('bundle', f'--{kind}-report', path)
        self.assertEqual(status, 2, report)
        self.assertIsNone(report['reports'][kind])
        self.assertEqual([(g['id'], g['source'], g['code'], g['file']) for g in report['gaps']],
                         [('S07', kind, 'REPORT_INPUT', str(path))])
        return report['gaps'][0]['reason']

    def test_bundle_rejects_non_stack_and_incomplete_successful_ast_reports(self):
        ast = self.completed_ast('B01')
        self.assert_rejected_report('ast', ast)  # Coverage fields cannot substitute for enabled rules.
        del ast['stack_coverage']  # Ordinary native B01 output has no stack coverage.
        self.assert_rejected_report('ast', ast)
        for field in ('scanned_tus', 'target_tus', 'missing_compile_commands',
                      'known_layout_objects', 'unknown_layout_objects'):
            with self.subTest(missing_count=field):
                ast = self.completed_ast('S01')
                del ast['stack_coverage'][field]
                self.assertIn(field, self.assert_rejected_report('ast', ast))

    def test_bundle_displays_only_the_enabled_stack_rule(self):
        for enabled, disabled in (('S01', 'S03'), ('S03', 'S01')):
            with self.subTest(enabled=enabled):
                ast = self.completed_ast(enabled)
                ast['findings'] = [dict(id=enabled, file='sample.cc', line=7, message='source finding')]
                path = self.save('single-rule.json', ast)
                status, report = self.call('bundle', '--ast-report', path)
                self.assertEqual(status, 0, report)
                self.assertEqual(report['reports']['ast'], ast)
                self.assertEqual(report['gaps'], [])
                status, text = self.call('bundle', '--ast-report', path, format='text')
                self.assertEqual(status, 0, text)
                self.assertIn(f'{enabled}: source clues;', text)
                self.assertIn(f'sample.cc:7 [{enabled}] source finding', text)
                self.assertNotIn(disabled, text)

    def test_bundle_rejects_budget_status_that_contradicts_entries(self):
        self.assert_rejected_report('budget', dict(schema_version=1, status='WITHIN_MODEL', entries=[
            dict(name='entry', status='EXCEEDS', unknown_edges=['unresolved function pointer']),
        ]))

    def test_bundle_rejects_budget_without_entries_or_with_unknown_edges_in_within_model(self):
        for state in ('WITHIN_MODEL', 'EXCEEDS'):
            with self.subTest(empty_entries=state):
                self.assert_rejected_report('budget', dict(schema_version=1, status=state, entries=[]))

        edges = ['unresolved function pointer']
        entry = dict(name='entry', status='WITHIN_MODEL')
        for location, fields in (
            ('entry', dict(entries=[dict(entry, unknown_edges=edges)])),
            ('report', dict(entries=[entry], unknown_edges=edges)),
        ):
            with self.subTest(unknown_edges=location):
                self.assert_rejected_report('budget', dict(schema_version=1, status='WITHIN_MODEL', **fields))

    def test_bad_input_and_all_budget_states(self):
        wrong = self.save('bad.json',{'status':'WITHIN_MODEL'})
        code, r = self.call('bundle','--budget-report',wrong)
        self.assertEqual((code,r['gaps'][0]['id']),(2,'S07'))
        for state, expected in [('WITHIN_MODEL',0),('EXCEEDS',1),('UNKNOWN',2),('STALE',2),('UNSUPPORTED',2),('ERROR',2)]:
            with self.subTest(state=state):
                entries = [dict(name='entry', status=state)] if state in ('WITHIN_MODEL', 'EXCEEDS') else []
                data = dict(schema_version=1, status=state, entries=entries)
                path = self.save('state.json', data)
                code, r = self.call('bundle', '--budget-report', path)
                self.assertEqual((code, r['reports']['budget']), (expected, data))

    def cmake_build(self, config, *, enabled):
        module = PUB / 'tools/stack-usage/bbt_stack_usage.cmake'
        (self.root / 'CMakeLists.txt').write_text(f'''cmake_minimum_required(VERSION 3.15)
project(su_audit LANGUAGES CXX)
include("{module.as_posix()}")
add_library(sample STATIC a.cc)
bbt_stack_usage_enable(sample)
add_library(control OBJECT b.cc)
target_link_libraries(control PRIVATE sample)
''')
        (self.root / 'a.cc').write_text('''extern void escape(void*);
void several() { char a[240], b[240], c[240], d[240], e[240];
    escape(a); escape(b); escape(c); escape(d); escape(e); }
int optimized() { char big[2048]; big[0] = 1; return big[0]; }
''')
        (self.root / 'b.cc').write_text('int control() { return 1; }\n')
        build = self.root / f'{config}-{enabled}'
        generator = 'Ninja' if shutil.which('ninja') else 'Unix Makefiles'
        commands = [
            ['cmake', '-S', str(self.root), '-B', str(build), '-G', generator,
             f'-DCMAKE_BUILD_TYPE={config}', '-DCMAKE_CXX_COMPILER=g++',
             '-DCMAKE_CXX_FLAGS_DEBUG=-O0', '-DCMAKE_CXX_FLAGS_RELEASE=-O2',
             '-DCMAKE_EXPORT_COMPILE_COMMANDS=ON', *(['-DBBT_STACK_USAGE_AUDIT=ON'] if enabled else [])],
            ['cmake', '--build', str(build), '--parallel', '2'],
        ]
        for cmd in commands:
            proc = subprocess.run(cmd, text=True, capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 0, f'{cmd!r}\n{proc.stdout}\n{proc.stderr}')
        return build

    def test_real_cmake_gnu_target_only(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                build = self.cmake_build('Debug', enabled=enabled)
                commands = {Path(row['file']).name: shlex.split(row['command']) for row in
                            json.loads((build / 'compile_commands.json').read_text())}
                for flag in ('-fstack-usage', '-Wframe-larger-than=1024', '-Wstack-usage=1024'):
                    self.assertEqual(flag in commands['a.cc'], enabled, commands)
                    self.assertNotIn(flag, commands['b.cc'])
                self.assertCountEqual([p.name for p in build.rglob('*.su')], ['a.cc.su'] if enabled else [])

    def test_cmake_frames_default_toolkit_and_bundle_keep_debug_release_separate(self):
        reports, wrapped = [], []
        for config in ('Debug', 'Release'):
            build = self.cmake_build(config, enabled=True)
            status, report = self.call('frames', '--build-dir', build, '--build-config', config)
            self.assertEqual(status, 0, report)
            raw, = report['reports']['frames']
            self.assertEqual((raw['build_config'], raw['build_dir']), (config, str(build.resolve())))
            self.assertEqual(raw['thresholds_bytes'], dict(warn=1024, high=2048))
            su, = build.rglob('*.su')
            row, = [line for line in su.read_text().splitlines() if 'void several()' in line]
            location, size, qualifier = row.split('\t')
            source, line, column, signature = location.split(':', 3)
            frame, = [f for f in raw['frames'] if f['signature'] == signature]
            self.assertGreaterEqual(int(size), 1200)
            self.assertEqual(qualifier, 'static')
            self.assertEqual((frame['source_file'], frame['line'], frame['column'], frame['bytes'],
                              frame['qualifier']), (source, int(line), int(column), int(size), qualifier))
            self.assertEqual(any(f['signature'] == 'int optimized()' for f in raw['frames']), config == 'Debug')
            wrong = 'Release' if config == 'Debug' else 'Debug'
            status, mismatch = self.call('frames', '--build-dir', build, '--build-config', wrong)
            self.assertEqual(status, 2, mismatch)
            self.assertEqual([g['code'] for g in mismatch['gaps']], ['BUILD_CONFIG_MISMATCH'])
            reports.append(raw)
            wrapped.append(self.save(f'{config}.json', report))
        status, bundle = self.call('bundle', '--frames-report', wrapped[0], '--frames-report', wrapped[1])
        self.assertEqual((status, bundle['reports']['frames']), (0, reports))


if __name__ == '__main__':
    unittest.main(verbosity=2)