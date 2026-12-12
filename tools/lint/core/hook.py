"""Git blob adapter for source rules; no checkout or temporary source tree."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'git-hooks/core'))
from runner import git, guarded, rule_input, report
from staged import added_lines, contexts, files, text
from cpp import EXTENSIONS, Source
from scan import Scan


def check():
    ctx = rule_input()
    rule = sys.argv[1]
    scan = Scan(Path.cwd(), ctx['config'], [rule])
    for change in contexts(ctx):
        entries = git('ls-tree', '-r', '-z', change['tree']).stdout.split('\0')
        modes = {}
        for entry in entries:
            if entry:
                header, path = entry.split('\t', 1)
                modes[path] = header.split()[0]
        for path in files(change):
            if Path(path).suffix not in EXTENSIONS or not scan.included(path):
                continue
            if modes.get(path) == '120000':
                scan.emit(path, 1, 'T000', 'incomplete: symlink source not followed')
                continue
            scan.text(path, text(change, path), lambda p: p.as_posix() in modes)
    problems = [f'{r["file"]}:{r["line"]}: {r["rule"]} {r["message"]}' for r in scan.rows]
    if scan.partial:
        for problem in problems:
            print(problem, file=sys.stderr)
        return 2
    return report('E-' + rule.upper(), problems)


def check_changed_lines(rule):
    """Run a single `cpp` rule in git-change hook mode, reporting only newly added/edited lines."""
    ctx = rule_input()
    scan = Scan(Path.cwd(), ctx['config'], [rule])
    rule_check = next((fn, opts) for r, fn, opts in scan.checks if r == rule)
    fn, options = rule_check
    span_fn = getattr(sys.modules.get(fn.__module__), 'check_spans', None)
    parse_errors = []

    for change in contexts(ctx):
        entries = git('ls-tree', '-r', '-z', change['tree']).stdout.split('\0')
        modes = {}
        for entry in entries:
            if entry:
                header, path = entry.split('\t', 1)
                modes[path] = header.split()[0]
        for path in files(change):
            if Path(path).suffix not in EXTENSIONS or not scan.included(path):
                continue
            if modes.get(path) == '120000':
                parse_errors.append(f'{path}:1: symlink source not followed')
                continue
            added = added_lines(change, path)
            if not added:
                continue
            source = Source(path, text(change, path), lambda p: p.as_posix() in modes)
            if not source.valid or source.has_lexical_error:
                detail = '; '.join(msg for _, msg, _ in source.issues) or 'lexical parse failed'
                parse_errors.append(f'{path}:1: {detail}')
                continue
            if callable(span_fn):
                for start_line, end_line, message, symbol in span_fn(source, options):
                    if any(start_line <= ln <= end_line for ln in added):
                        scan.emit(path, start_line, rule, message, symbol)
            else:
                for line, message, symbol in fn(source, options):
                    if line in added:
                        scan.emit(path, line, rule, message, symbol)

    if parse_errors:
        for err in parse_errors:
            print(err, file=sys.stderr)
        return 2
    problems = [f'{r["file"]}:{r["line"]}: {r["rule"]} {r["message"]}' for r in scan.rows]
    return report('E-' + rule.upper(), problems)


if __name__ == '__main__':
    sys.exit(guarded(check))
