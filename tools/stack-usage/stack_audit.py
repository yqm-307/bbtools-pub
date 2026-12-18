#!/usr/bin/env python3
"""Apply bbtools stack-risk presets and combine independent evidence without recalculation."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

TOOLKIT = Path(__file__).resolve().parents[2] / 'third-party/bbt-agent-toolkit'
AST_OPTIONS = {
    'warn_bytes': 256, 'regular_bytes': 512, 'high_bytes': 1024,
    'unknown_warn_bytes': 512, 'unknown_regular_bytes': 512, 'unknown_high_bytes': 1024,
    'non_coroutine_warn_bytes': 2048, 'non_coroutine_regular_bytes': 2048, 'non_coroutine_high_bytes': 2048,
}
FRAME_WARN, FRAME_HIGH = 1024, 2048
BUDGET_EXITS = dict(WITHIN_MODEL=0, EXCEEDS=1, UNKNOWN=2, STALE=2, UNSUPPORTED=2, ERROR=2)
REPORT_TOOLS = {'ast': 'bbt-check', 'frames': 'su-audit'}
AST_RULES = {'S01': 'design.large-auto-object', 'S03': 'design.dynamic-stack-allocation'}
AST_COUNTS = ('scanned_tus', 'target_tus', 'missing_compile_commands',
              'known_layout_objects', 'unknown_layout_objects')
AST_CONTEXT_FAILURES = ('PREPARE', 'INSPECT', 'PUBLISH_CONTEXT')
BUDGET_ENTRY_ORDER = ('WITHIN_MODEL', 'UNKNOWN', 'EXCEEDS')


def objects(value, field):
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f'expected an array of objects: {field}')
    return value


def unknown_edges(value):
    edges = value.get('unknown_edges', [])
    if not isinstance(edges, list) or any(not isinstance(edge, str) for edge in edges):
        raise ValueError('expected unknown_edges to be an array of strings')
    return edges


def stack_checks(report):
    checks = report.get('checks')
    if not isinstance(checks, list) or any(not isinstance(check, str) for check in checks):
        raise ValueError('expected AST checks to list the enabled rule IDs')
    return tuple(rule for rule in AST_RULES if rule in checks)


def validate_stack_coverage(report, status):
    coverage = report.get('stack_coverage', {})
    if not isinstance(coverage, dict):
        raise ValueError('invalid AST stack_coverage')
    files = coverage.get('missing_command_files', [])
    if not isinstance(files, list) or any(not isinstance(file, str) for file in files):
        raise ValueError('invalid AST missing_command_files')
    if status != 2:
        for key in AST_COUNTS:
            count = coverage.get(key)
            if type(count) is not int or count < 0:
                raise ValueError(f'expected a nonnegative integer for AST stack_coverage.{key}')
        if (not coverage['scanned_tus'] or coverage['scanned_tus'] != coverage['target_tus']
                or coverage['missing_compile_commands']
                or coverage['unknown_layout_objects'] or files):
            raise ValueError('AST stack_coverage contradicts a completed report')


def report_exit(kind, report, *, require_both_ast_rules=False):
    if not isinstance(report, dict) or type(report.get('schema_version')) is not int or report['schema_version'] != 1:
        raise ValueError(f'expected {kind} report schema_version 1')
    if kind == 'budget':
        budget_status = report.get('status')
        status = BUDGET_EXITS.get(budget_status)
        if status is None:
            raise ValueError('unrecognized stack_budget status')
        entries = objects(report.get('entries'), 'entries')
        if not entries and budget_status in ('WITHIN_MODEL', 'EXCEEDS'):
            raise ValueError(f'stack_budget {budget_status} requires at least one entry')
        if unknown_edges(report) and budget_status == 'WITHIN_MODEL':
            raise ValueError('stack_budget WITHIN_MODEL report has unknown_edges')
        entry_statuses = set()
        for entry in entries:
            entry_status = entry.get('status')
            if entry_status not in BUDGET_ENTRY_ORDER:
                raise ValueError('unrecognized stack_budget entry status')
            entry_statuses.add(entry_status)
            if unknown_edges(entry) and entry_status == 'WITHIN_MODEL':
                raise ValueError('stack_budget WITHIN_MODEL entry has unknown_edges')
        # Stack budget owns this precedence; do not recompute the byte totals
        # or the selected paths from its evidence.
        if entry_statuses and budget_status != max(entry_statuses, key=BUDGET_ENTRY_ORDER.index):
            raise ValueError('stack_budget status contradicts the entry statuses')
        return status
    if not isinstance(report.get('tool'), dict) or report['tool'].get('name') != REPORT_TOOLS[kind]:
        raise ValueError(f'expected a {REPORT_TOOLS[kind]} report')
    status = report.get('exit')
    if type(status) is not int or status not in (0, 1, 2):
        raise ValueError(f'invalid {kind} report exit code')
    gaps = objects(report.get('gaps'), 'gaps')
    if gaps and status != 2:
        raise ValueError(f'{kind} report declares gaps without an incomplete exit code')
    fields = ('findings',) if kind == 'ast' else ('frames', 'unbounded_dynamic', 'bounded_dynamic')
    for field in fields:
        for row in objects(report.get(field), field):
            required = (('id', 'file', 'line', 'message') if kind == 'ast' else
                        ('bytes', 'qualifier', 'priority', 'source_file', 'line', 'column', 'signature', 'object_path'))
            if not set(required) <= row.keys():
                raise ValueError(f'incomplete {field} record')
    if kind == 'frames':
        if not isinstance(report.get('build_config'), str) or not report['build_config'].strip():
            raise ValueError('missing frame build configuration')
        if not isinstance(report.get('build_dir'), str) or not isinstance(report.get('coverage'), dict):
            raise ValueError('missing frame build directory or coverage')
    else:
        enabled = stack_checks(report)
        # Before check selection (e.g. a bad --root), a live run can have
        # input gaps but no rules. Keep the reason, not a coverage claim.
        preflight_failed = require_both_ast_rules and status == 2 and not report['checks'] and gaps
        if not enabled and not preflight_failed:
            raise ValueError('AST report did not enable S01 or S03')
        if require_both_ast_rules and len(enabled) != len(AST_RULES) and not preflight_failed:
            raise ValueError('AST preset requires both S01 and S03 in checks')
        validate_stack_coverage(report, status)
        guides = report.get('guidance', {})
        if not isinstance(guides, dict):
            raise ValueError('invalid AST guidance')
        for key in AST_RULES.values():
            if key in guides:
                for fix in objects(guides[key].get('solutions'), 'solutions'):
                    if not {'intent', 'advice'} <= fix.keys():
                        raise ValueError(f'incomplete guidance for {key}')
    return status


class Audit:
    def __init__(self, mode):
        self.result: dict = dict(schema_version=1, tool=dict(name='stack-audit'), mode=mode,
                                 reports=dict(ast=None, frames=[], budget=None), gaps=[], exit=0)

    def gap(self, source, code, reason, **where):
        self.result['gaps'].append(dict(id='S07', source=source, code=code, reason=reason, **where))

    def add(self, kind, report, process_exit=None):
        status = report_exit(kind, report, require_both_ast_rules=self.result['mode'] == 'ast')
        if process_exit is not None and process_exit != status:
            raise ValueError(f'{kind} process exited {process_exit}, report declared {status}')
        self.result['exit'] = max(self.result['exit'], status)
        if kind == 'frames':
            self.result['reports'][kind].append(report)
        else:
            self.result['reports'][kind] = report
        if kind == 'budget':
            self.budget_gaps(report)
            return
        no_command = (report.get('stack_coverage') or {}).get('missing_command_files', [])
        input_events = set()
        for gap in report['gaps']:
            code = gap.get('code', 'INCOMPLETE')
            rule = gap.get('id')
            ast_gap = rule in ('INPUT', 'S01', 'S03', 'S07') or code in AST_CONTEXT_FAILURES
            if kind == 'ast' and (code == 'A07' or rule == 'A07' or not ast_gap):
                continue  # A07 and other rule-specific inputs remain only in the raw AST report.
            if kind == 'ast' and rule in ('INPUT', 'S07'):
                # A mixed run publishes both IDs for the same shared input failure.
                event = (code, gap.get('file'), gap.get('line'), gap.get('reason'))
                if event in input_events:
                    continue
                input_events.add(event)
            if code == 'NO_AST' and gap.get('file') in no_command:
                code = 'NO_COMPILE_COMMAND'
            where = {key: gap[key] for key in ('file', 'line') if key in gap}
            if kind == 'frames':
                where['build_config'] = report['build_config']
            self.gap(kind, code, gap.get('reason', 'coverage incomplete'), **where)

    def budget_gaps(self, report):
        for entry in report['entries']:
            for edge in unknown_edges(entry):
                self.gap('budget', 'UNKNOWN_EDGE', edge, entry=entry.get('name'))
        for edge in unknown_edges(report):
            self.gap('budget', 'UNKNOWN_EDGE', edge)
        status = report['status']
        if status not in ('WITHIN_MODEL', 'EXCEEDS'):
            self.gap('budget', 'BUDGET_' + status, report.get('error') or f'stack_budget reported {status}')

    def failure(self, kind, origin, error):
        self.gap(kind, 'REPORT_INPUT', str(error), file=str(origin))
        self.result['exit'] = 2

    def load(self, kind, path):
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
            # The documented ast/frames commands emit a single-layer wrapper.
            # Unwrap it here; native toolkit reports and strict budgets stay raw.
            wrapped = (isinstance(value, dict) and isinstance(value.get('tool'), dict)
                       and value['tool'].get('name') == 'stack-audit')
            if not wrapped:
                self.add(kind, value)
                return
            if kind == 'budget' or value.get('schema_version') != 1 or value.get('mode') != kind:
                raise ValueError(f'expected a native {kind} report or matching single-layer stack-audit report')
            raw = value['reports'][kind]
            if kind == 'frames':
                (raw,) = objects(raw, 'frames')
            if raw is None:
                raise ValueError(f'wrapped {kind} report contains no engine output')
            self.add(kind, raw, value['exit'])
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
            self.failure(kind, path, error)

    def run(self, kind, script, args):
        try:
            if not script.is_file():
                raise ValueError('toolkit lacks this command; select a compatible trusted --toolkit-root')
            proc = subprocess.run([sys.executable, '-IB', str(script), *args, '--format', 'json'],
                                  stdout=subprocess.PIPE, text=True, check=False)
            self.add(kind, json.loads(proc.stdout), proc.returncode)
        except (OSError, ValueError, TypeError, AttributeError, RecursionError) as error:
            self.failure(kind, script, error)


def run_ast(audit, args):
    toolkit = args.toolkit_root.resolve()
    script = toolkit / 'tools/lint/bbt_check.py'
    if script.resolve().is_relative_to(args.root.resolve()):
        audit.failure('ast', script, 'use a trusted toolkit outside the scanned source tree')
        return
    argv = ['--root', str(args.root), '--check', 'S01', '--check', 'S03', '--lang', args.lang]
    for key, value in AST_OPTIONS.items():
        argv.extend(('--option', f'S01.{key}={value}'))
    if args.cdb is not None:
        argv.extend(('--cdb', str(args.cdb)))
    for flag, values in (('--tu', args.tu), ('--plugin', args.plugin)):
        for value in values:
            argv.extend((flag, value))
    audit.run('ast', script, argv)


def run_frames(audit, args):
    script = args.toolkit_root.resolve() / 'tools/stack-usage/su_audit.py'
    audit.run('frames', script, ['--build-dir', str(args.build_dir), '--build-config', args.build_config,
                                 '--warn-bytes', str(FRAME_WARN), '--high-bytes', str(FRAME_HIGH),
                                 '--top', str(args.top)])


def emit_text(report):
    print('bbtools stack audit: independent source, function-frame and entry-budget evidence')
    reports = report['reports']
    if ast := reports['ast']:
        enabled = stack_checks(ast)
        if enabled:
            coverage = json.dumps(ast.get('stack_coverage', {}), ensure_ascii=False)
            print(f"{'/'.join(enabled)}: source clues; {coverage}")
        for row in ast['findings']:
            if row.get('id') in enabled:
                print(f"  {row['file']}:{row['line']} [{row['id']}] {row['message']}")
        for rule in enabled:
            if guide := ast.get('guidance', {}).get(AST_RULES[rule]):
                for fix in guide['solutions']:
                    print(f"  {fix['intent']}: {fix['advice']}")
    for frames in reports['frames']:
        print(f"S04 {frames['build_config']} ({frames['build_dir']}): {json.dumps(frames['coverage'])}")
        for key in ('frames', 'unbounded_dynamic', 'bounded_dynamic'):
            for row in frames[key]:
                print(f"  {row['bytes']} B {row['qualifier']} {row['priority'] or '-'} "
                      f"{row['source_file']}:{row['line']}:{row['column']}: {row['signature']} [{row['object_path']}]")
    if budget := reports['budget']:
        print(f"S06: {budget['status']}")
        for entry in budget['entries']:
            print(f"  {entry.get('name', '?')}: {entry['status']}")
            for key in ('critical_path', 'static_critical_path', 'unknown_edges'):
                if value := entry.get(key):
                    print(f'    {key}: {json.dumps(value, ensure_ascii=False)}')
    for gap in report['gaps']:
        site = ':'.join(str(gap[key]) for key in ('build_config', 'file', 'line', 'entry') if gap.get(key) is not None)
        print(f"S07 {gap['source']}/{gap['code']} {site}: {gap['reason']}")


def parser():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument('--toolkit-root', type=Path, default=TOOLKIT, help='trusted toolkit checkout')
    cli.add_argument('--format', choices=('text', 'json'), default='text')
    modes = cli.add_subparsers(dest='mode', required=True)
    ast = modes.add_parser('ast', allow_abbrev=False, help='run source rules with bbtools thresholds')
    ast.add_argument('--root', required=True, type=Path)
    ast.add_argument('--cdb', type=Path)
    ast.add_argument('--tu', action='append', default=[])
    ast.add_argument('--plugin', action='append', default=[])
    ast.add_argument('--lang', choices=('en', 'zh'), default='en')
    frames = modes.add_parser('frames', allow_abbrev=False, help='rank one build configuration')
    frames.add_argument('--build-dir', required=True, type=Path)
    frames.add_argument('--build-config', required=True)
    frames.add_argument('--top', type=int, default=20)
    bundle = modes.add_parser('bundle', allow_abbrev=False, help='combine saved JSON reports')
    bundle.add_argument('--ast-report', type=Path)
    bundle.add_argument('--frames-report', type=Path, action='append', default=[])
    bundle.add_argument('--budget-report', type=Path)
    for mode in (ast, frames, bundle):
        mode.add_argument('--format', choices=('text', 'json'), default=argparse.SUPPRESS)
    for mode in (ast, frames):
        mode.add_argument('--toolkit-root', type=Path, default=argparse.SUPPRESS)
    return cli


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    audit = Audit(args.mode)
    if args.mode == 'ast':
        run_ast(audit, args)
    elif args.mode == 'frames':
        if not args.build_config.strip() or args.top < 1:
            cli.error('frames requires a nonempty build configuration and positive --top')
        run_frames(audit, args)
    else:
        if not (args.ast_report or args.frames_report or args.budget_report):
            cli.error('bundle requires at least one input report')
        if args.ast_report:
            audit.load('ast', args.ast_report)
        for path in args.frames_report:
            audit.load('frames', path)
        if args.budget_report:
            audit.load('budget', args.budget_report)
    if args.format == 'json':
        print(json.dumps(audit.result, ensure_ascii=False, sort_keys=True))
    else:
        emit_text(audit.result)
    return audit.result['exit']


if __name__ == '__main__':
    sys.exit(main())
