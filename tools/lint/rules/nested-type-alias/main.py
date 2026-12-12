"""Find deep template spellings in ordinary C++ declarations, without expanding aliases."""
from pathlib import Path
import re
import sys

if __name__ == '__main__':
    tools = Path(__file__).resolve().parents[3]
    sys.path[:0] = [str(tools / 'lint/core'), str(tools / 'git-hooks/core')]

import scanner

RULE = 'nested-type-alias'

# Work on Source.code: offsets survive masking of comments, literals and directives.
TOKEN = re.compile(r'(?:(?P<arrow>->)\s*)?(?P<name>(?:[A-Za-z_]\w*\s*::\s*)*[A-Za-z_]\w*)'
                   r'(?P<opening>\s*<(?![=<]))?|\d\w*|::|<<|<=|>=|\S')
TRAILING_END = re.compile(r'\s*(?:(?:override|final)\s*)*(?=[;{=])')
DECLARATOR = re.compile(r'\s*(?:(?:const\b|volatile\b|[&*])\s*)*(?:[A-Za-z_]\w*|(?=[,)]))')
IGNORE = re.compile(
    r'(?:bbt-lint:\s*ignore(?:-next-line)?\s+nested-type-alias\b|'
    r'NOLINT(?:NEXTLINE)?\(nested-type-alias\))'
)


def ignored_lines(text):
    ignored = set()
    comments, _ = scanner.scan(text)
    for comment in comments:
        for offset, line in enumerate(comment.text.splitlines()):
            line_no = comment.start + offset
            for match in IGNORE.finditer(line):
                if 'next-line' in match[0].lower() or 'NOLINTNEXTLINE' in match[0]:
                    ignored.add(line_no + 1)
                else:
                    ignored.add(line_no)
    return ignored


def check_spans(source, options):
    if source.path.suffix == '.c':
        return
    ignored = ignored_lines(source.text)
    stack = []
    peak = 0
    alias = False
    previous = ''
    for token in TOKEN.finditer(source.code):
        word = token[0]
        if word in (';', '{', '}', 'using', 'typedef'):
            stack.clear()
            alias = word in ('using', 'typedef')
        elif not alias and token['opening'] and token['name'] not in ('template', 'operator'):
            if not stack:
                peak = 0
            stack.append(token)
            peak = max(peak, len(stack))
        elif stack and word == '>':
            opening = stack.pop()
            if not stack and peak >= 3 and (DECLARATOR.match(source.code, token.end())
                    or opening['arrow'] and TRAILING_END.match(source.code, token.end())):
                start_line = source.line(opening.start('name'))
                end_line = source.line(token.end())
                if start_line not in ignored:
                    yield (start_line,
                           end_line,
                           f'裸类型嵌套 {peak} 层；请给内层组合取业务别名，保留外层所有权。',
                           ''.join(opening['name'].split()))
        elif stack and not (word in (',', '*', '&', '::', 'const', 'volatile')
                            or previous != '>' and (token['name'] or word[0].isdigit())):
            # Do not carry template depth through expressions such as a < b < c > d, or across statements.
            stack.clear()
        previous = word


def check(source, options):
    for start_line, _, message, symbol in check_spans(source, options):
        yield start_line, message, symbol


if __name__ == '__main__':
    from hook import check_changed_lines
    from runner import guarded

    sys.exit(guarded(lambda: check_changed_lines(RULE)))
