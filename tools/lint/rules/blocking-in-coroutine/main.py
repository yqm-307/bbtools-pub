"""Flag direct thread-blocking sleep calls in coroutine code."""
from pathlib import Path
import re
import sys

if __name__ == '__main__':
    tools = Path(__file__).resolve().parents[3]
    sys.path[:0] = [str(tools / 'lint/core'), str(tools / 'git-hooks/core')]

import scanner

RULE = 'blocking-in-coroutine'

STD_SLEEP_RE = re.compile(r'\bstd\s*::\s*this_thread\s*::\s*sleep_(?:for|until)\s*\(')
POSIX_SLEEP_RE = re.compile(r'(?P<global>::\s*(?:sleep|usleep|nanosleep)\s*\()|(?P<bare>\b(?:usleep|nanosleep)\s*\()')

STD_MSG = 'std::this_thread::sleep_* 会阻塞 worker 线程；协程内请改用 bbtco_sleep(ms)（R-409）'
POSIX_MSG = 'POSIX 阻塞休眠会卡死 worker 线程；协程内请改用 bbtco_sleep(ms)（R-409）'

IGNORE = re.compile(
    r'(?:bbt-lint:\s*ignore(?:-next-line)?\s+blocking-in-coroutine\b|'
    r'NOLINT(?:NEXTLINE)?\(blocking-in-coroutine\))'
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


NON_QUALIFIER_KEYWORDS = frozenset({
    'return', 'co_return', 'bbt_co_return', 'else', 'do', 'throw', 'case',
    'delete', 'new', 'and', 'or', 'not', 'xor', 'bitand', 'bitor', 'compl',
    'co_await', 'bbt_co_await', 'co_yield', 'bbt_co_yield',
})


def _prev_token(code, pos):
    i = pos - 1
    while i >= 0 and code[i].isspace():
        i -= 1
    if i < 0:
        return '', ''
    ch = code[i]
    if ch.isalnum() or ch == '_':
        start = i
        while start > 0 and (code[start - 1].isalnum() or code[start - 1] == '_'):
            start -= 1
        return ch, code[start:i + 1]
    return ch, ''


def check(source, options):
    ignored = ignored_lines(source.text)
    code = source.code
    for match in STD_SLEEP_RE.finditer(code):
        line = source.line(match.start())
        if line not in ignored:
            symbol = re.sub(r'\s+', '', match[0]).rstrip('(')
            yield line, STD_MSG, symbol

    for match in POSIX_SLEEP_RE.finditer(code):
        prev, prev_word = _prev_token(code, match.start())
        if match['global']:
            # Exclude qualified calls like `ns :: sleep(1)` or `Trait<T> :: sleep(1)`,
            # while still flagging `return ::sleep(1)` / `else ::sleep(1)`.
            if prev in ('>', '.') or (prev_word and prev_word not in NON_QUALIFIER_KEYWORDS):
                continue
        else:
            # Exclude member or qualified calls like `obj . usleep(1)`, `ptr -> usleep(1)`, `ns :: usleep(1)`.
            if prev in ('.', '>', ':'):
                continue
        line = source.line(match.start())
        if line not in ignored:
            symbol = re.sub(r'\s+', '', match[0]).rstrip('(')
            yield line, POSIX_MSG, symbol


if __name__ == '__main__':
    from hook import check_changed_lines
    from runner import guarded

    sys.exit(guarded(lambda: check_changed_lines(RULE)))
