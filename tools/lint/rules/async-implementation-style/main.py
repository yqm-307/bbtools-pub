"""Find explicit binds in recognizable async definitions."""
import re

RULE = 'async-implementation-style'
ASYNC = re.compile(r'\bbbt_co_async\s*\(')
FUNCTION = re.compile(r'\s*((?:[A-Za-z_]\w*\s*::\s*)*[A-Za-z_]\w*)\s*\(')
BODY = re.compile(r'\s*(?:(?:const|volatile|noexcept|override|final)\b\s*|&&?\s*)*\{')
TOKEN = re.compile(r'\bbbt_co_bind\s*\(|[({\[]')
CONTROL = re.compile(r'\b(?:if|for|while|switch|catch)(?:\s+constexpr)?\s*$')
BLOCK = re.compile(r'\b(?:else|try|do)\s*$')


def binds(code, pairs, start, end):
    """Walk the function and ordinary control blocks, skipping nested callable bodies."""
    i = start
    while match := TOKEN.search(code, i, end):
        opening = match.end() - 1
        close = pairs[opening]
        if match[0].startswith('bbt_co_bind'):
            yield match.start()
        elif match[0] == '(' and CONTROL.search(code[i:opening]):
            i = close + 1
            if block := re.match(r'\s*\{', code[i:end]):
                opening = i + block.end() - 1
                close = pairs[opening]
                yield from binds(code, pairs, opening + 1, close)
            else:
                continue
        elif match[0] == '{' and BLOCK.search(code[i:opening]):
            yield from binds(code, pairs, opening + 1, close)
        i = close + 1


def check(source, options):
    # ponytail: explicit, paired signatures only. Inspect expanded code for macro-generated definitions.
    code, pairs = source.code, source.pairs
    barriers = tuple(source.review_barriers())
    ignored = set(source.review_ignored_lines(RULE))
    for marker in ASYNC.finditer(code):
        if source.in_arguments(marker.start()):
            continue
        function = FUNCTION.match(code, pairs[marker.end() - 1] + 1)
        if not function:
            continue
        body = BODY.match(code, pairs[function.end() - 1] + 1)
        if not body:
            continue
        opening = body.end() - 1
        end = pairs[opening]
        if any(a <= end and marker.start() < b for a, b in barriers):
            continue
        name = re.sub(r'\s+', '', function[1])
        for offset in binds(code, pairs, opening + 1, end):
            line = source.line(offset)
            if line not in ignored:
                yield line, (f'{name}: bbt_co_bind call in a bbt_co_async body; '
                             'review whether laziness or lifetime requires the bind'), name
