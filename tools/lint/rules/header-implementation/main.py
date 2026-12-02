"""Report recognizable function definitions in interface headers for human review."""
from pathlib import Path
import re
import sys

if __name__ == '__main__':
    tools = Path(__file__).resolve().parents[3]
    sys.path[:0] = [str(tools / 'lint/core'), str(tools / 'git-hooks/core')]
from cpp import HEADERS, Source

RULE = 'header-implementation'
FUNCTION = re.compile(r'\b(~?\w+)\s*\([^;{}]*\)\s*(?:const\s*|noexcept\s*|override\s*|final\s*|&\s*)*(?:->\s*[^;{}]+)?$')
CONTROL = {'if', 'for', 'while', 'switch', 'catch', 'requires'}
NONTRIVIAL = re.compile(r'\b(?:if|for|while|switch|try|new|delete|lock_guard|unique_lock|scoped_lock|make_unique|make_shared)\b|\.lock\s*\(')


def definitions(source):
    if source.path.suffix not in HEADERS or source.path.name.startswith('__T'):
        return
    for opening, end in sorted(source.pairs.items()):
        if source.code[opening] != '{':
            continue
        start = max(source.code.rfind(c, 0, opening) for c in ';{}') + 1
        prefix = source.code[start:opening].strip()
        match = FUNCTION.search(prefix)
        if not match or match[1] in CONTROL or re.search(r'\b(?:constexpr|consteval)\b', prefix):
            continue
        if source.in_body(opening):
            continue
        start = source.code.find(prefix, start)
        template = bool(re.search(r'\btemplate\s*<', prefix))
        for cls in source.classes:
            if cls['start'] < opening < cls['end']:
                pos = cls['start']
                begin = max(source.code.rfind(c, 0, pos) for c in ';{}') + 1
                template |= bool(re.search(r'\btemplate\s*<', source.code[begin:pos]))
        clue = NONTRIVIAL.search(source.code, opening + 1, end)
        if not template and not clue:
            continue
        evidence = 'template body' if not clue or template else f'nontrivial body ({clue[0].strip()})'
        target = f'__T{source.path.stem}.hpp' if template else '.cc（header-only 模块用实现头）'
        yield start, opening, end, match[1], f'{match[1]} 实现在接口头中 [{evidence}]，建议评估移到 {target}'


def check(source, options):
    barriers = tuple(source.review_barriers())
    ignored = set(source.review_ignored_lines(RULE))
    for start, opening, end, symbol, message in definitions(source):
        line = source.line(opening)
        if line not in ignored and not any(a <= end and start < b for a, b in barriers):
            yield line, message, symbol


def check_git():
    from runner import report, rule_input
    from scan import Scan
    from staged import added_lines, contexts, cxx_files, text

    args = rule_input()
    scan = Scan(Path.cwd(), args['config'], [RULE])
    for ctx in contexts(args):
        for path in cxx_files(ctx):
            header = Path(path)
            if header.suffix in HEADERS and not header.name.startswith('__T'):
                source = Source(path, text(ctx, path), lambda _: False)
                added = added_lines(ctx, path)
                ignored = set(source.review_ignored_lines(RULE))
                # Keep the legacy changed-line filter and advisory coverage behavior.
                for start, opening, end, symbol, message in definitions(source):
                    line = source.line(opening)
                    first, last = source.line(start), source.line(end)
                    if line not in ignored and any(n in added for n in range(first, last + 1)):
                        scan.emit(path, line, RULE, message, symbol)
    return report('E-HEADER-IMPLEMENTATION',
                  [f'{r["file"]}:{r["line"]}: {r["message"]}' for r in scan.rows])


if __name__ == '__main__':
    from runner import guarded
    sys.exit(guarded(check_git))
