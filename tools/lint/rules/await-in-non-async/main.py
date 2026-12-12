"""Flag `bbt_co_await` inside named C++ functions whose signature does not declare `bbt_co_async`."""
from pathlib import Path
import re
import sys

if __name__ == '__main__':
    tools = Path(__file__).resolve().parents[3]
    sys.path[:0] = [str(tools / 'lint/core'), str(tools / 'git-hooks/core')]

import scanner

RULE = 'await-in-non-async'
AWAIT_RE = re.compile(r'\bbbt_co_await\b')
ASYNC_DECL_RE = re.compile(r'\b(?:bbt_co_async\s*\(|AsyncOperation\s*<)')
CONTROL_BEFORE_PAREN_RE = re.compile(r'(?:^|[\s;{}])(?:if|for|while|switch|catch)(?:\s+constexpr)?\s*$')
CONTROL_PLAIN_RE = re.compile(r'(?:^|[\s;{}])(?:else|try|do)\s*$')
MACRO_LAMBDA_RE = re.compile(r'\b(?:bbtco_ref|bbtco_defer)\s*$')
OPERATOR_NAME_RE = re.compile(
    r'((?:[A-Za-z_]\w*\s*::\s*)*operator\s*(?:\(\s*\)|\[\s*\]|[^\w\s(;{}]+|\w+))\s*$'
)
FUNC_NAME_RE = re.compile(r'((?:[A-Za-z_]\w*\s*::\s*)*~?[A-Za-z_]\w*)\s*$')
ACCESS_PREFIX_RE = re.compile(r'^(?:(?:public|private|protected)\s*:\s*)+')
TYPE_DEF_RE = re.compile(r'\b(?:namespace|class|struct|union|enum)\b')
ROOT_ENTRIES = {'bbtco_main', 'main'}
LAMBDA_PREFIX_WORDS = {'return', 'co_return', 'bbt_co_return'}
IGNORE = re.compile(
    r'(?:bbt-lint:\s*ignore(?:-next-line)?\s+await-in-non-async\b|'
    r'NOLINT(?:NEXTLINE)?\(await-in-non-async\))'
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


def _skip_ws_back(code, i):
    while i >= 0 and code[i].isspace():
        i -= 1
    return i


def _skip_balanced_angles_back(code, i):
    """If `code[i] == '>'`, walk backward across balanced `<...>` to the index before `<`."""
    if i < 0 or code[i] != '>':
        return i
    depth = 0
    j = i
    while j >= 0:
        if code[j] == '>':
            depth += 1
        elif code[j] == '<':
            depth -= 1
            if depth == 0:
                return j - 1
        elif code[j] in ';{}':
            return i
        j -= 1
    return i


def _is_ctor_init_brace(code, open_brace):
    """Return True if `{...}` at `open_brace` looks like a ctor member initializer `: m{...}` / `, m{...}`."""
    i = _skip_ws_back(code, open_brace - 1)
    if i < 0:
        return False
    # Allow template base initializer e.g. `: Base<T>{x}`.
    if code[i] == '>':
        i = _skip_ws_back(code, _skip_balanced_angles_back(code, i))
    # Expect an identifier (possibly qualified with `::`).
    if i < 0 or not (code[i].isalnum() or code[i] == '_'):
        return False
    while i >= 0 and (code[i].isalnum() or code[i] == '_' or code[i] == ':' or code[i].isspace()):
        if code[i] == ':':
            if i > 0 and code[i - 1] == ':':
                i -= 2
                continue
            return True
        if code[i].isspace():
            prev = _skip_ws_back(code, i)
            if prev >= 0 and code[prev] == ',':
                return True
            if prev >= 0 and code[prev] == ':' and not (prev > 0 and code[prev - 1] == ':'):
                return True
            if prev >= 0 and code[prev] == ':' and prev > 0 and code[prev - 1] == ':':
                i = prev - 2
                continue
            return False
        i -= 1
    return i >= 0 and code[i] == ','


def _find_statement_start(code, opening, close_to_open):
    """Find the nearest statement boundary before `opening`, skipping matched `()`/`[]` and ctor-init `{}`."""
    i = opening - 1
    while i >= 0:
        ch = code[i]
        if ch in ')]}' and i in close_to_open:
            open_pos = close_to_open[i]
            if ch == '}':
                if _is_ctor_init_brace(code, open_pos):
                    i = open_pos - 1
                    continue
                return i + 1
            i = open_pos - 1
            continue
        if ch in ';{(':
            return i + 1
        i -= 1
    return 0


def _strip_qualifiers_back(code, stmt_start, end_idx, close_to_open):
    """Walk backward from `end_idx` past trailing qualifiers and `noexcept(...)`."""
    i = _skip_ws_back(code, end_idx)
    while i >= stmt_start:
        if code[i] == ')' and i in close_to_open:
            open_p = close_to_open[i]
            if open_p < stmt_start:
                break
            j = _skip_ws_back(code, open_p - 1)
            if j >= stmt_start and re.search(r'\bnoexcept\s*$', code[max(stmt_start, j - 16):j + 1]):
                i = _skip_ws_back(code, j - len('noexcept'))
                continue
            break
        if code[i] in '&*':
            i = _skip_ws_back(code, i - 1)
            continue
        word_match = re.search(
            r'\b(?:const|volatile|mutable|noexcept|override|final|constexpr)\s*$',
            code[max(stmt_start, i - 16):i + 1],
        )
        if word_match:
            i = _skip_ws_back(code, i - len(word_match[0].strip()))
            continue
        break
    return i


def _is_lambda_bracket(code, stmt_start, open_bracket):
    """Distinguish a lambda `[capture]` from an array declarator `arr[2]`."""
    prev = _skip_ws_back(code, open_bracket - 1)
    if prev < stmt_start:
        return True
    ch = code[prev]
    if ch == ']':
        return False
    if ch.isalnum() or ch == '_':
        start = prev
        while start > stmt_start and (code[start - 1].isalnum() or code[start - 1] == '_'):
            start -= 1
        word = code[start:prev + 1]
        return word in LAMBDA_PREFIX_WORDS or word.startswith('bbtco')
    return True


def _trim_expr_prefix(code, pairs, start, end):
    """Advance past top-level `=` / `?` / ternary `:` prefixes (e.g. `p->cb = [...] {`)."""
    expr_start = start
    ternary_depth = 0
    angle = 0
    i = start
    while i < end:
        ch = code[i]
        if ch in '([{' and i in pairs:
            close_pos = pairs[i]
            if close_pos >= end:
                return start
            i = close_pos + 1
            continue
        if ch == '<':
            if re.search(r'\boperator\s*$', code[expr_start:i]):
                i += 2 if (i + 1 < end and code[i + 1] in '<=') else 1
                continue
            if i + 1 < end and code[i + 1] in '<=':
                i += 2
                continue
            angle += 1
        elif ch == '>':
            if re.search(r'\boperator\s*$', code[expr_start:i]):
                i += 2 if (i + 1 < end and code[i + 1] in '>=') else 1
                continue
            if angle > 0:
                angle -= 1
        elif ch == '=' and angle == 0:
            prev = code[i - 1] if i > expr_start else ''
            nxt = code[i + 1] if i + 1 < end else ''
            if nxt == '=':
                i += 2
                continue
            if prev not in ('=', '!', '<', '>') and not re.search(r'\boperator\s*[+\-*/%^&|~<>!]*$', code[expr_start:i]):
                expr_start = i + 1
        elif ch == '?' and angle == 0:
            ternary_depth += 1
            expr_start = i + 1
        elif ch == ':' and angle == 0:
            if i + 1 < end and code[i + 1] == ':':
                i += 2
                continue
            if ternary_depth > 0:
                ternary_depth -= 1
                expr_start = i + 1
        i += 1
    return expr_start


def _scan_top_level(code, pairs, start, end, close_to_open):
    """Find top-level `->` trailing return and ctor-init `:` within `code[start:end]`."""
    arrow_pos = None
    ctor_colon_pos = None
    angle = 0
    i = start
    while i < end:
        ch = code[i]
        if ch in '([{' and i in pairs:
            close_pos = pairs[i]
            if close_pos >= end:
                return None, None, True
            i = close_pos + 1
            continue
        if ch == '<':
            if re.search(r'\boperator\s*$', code[start:i]):
                i += 2 if (i + 1 < end and code[i + 1] in '<=') else 1
                continue
            if i + 1 < end and code[i + 1] in '<=':
                i += 2
                continue
            angle += 1
        elif ch == '>':
            if re.search(r'\boperator\s*$', code[start:i]):
                i += 2 if (i + 1 < end and code[i + 1] in '>=') else 1
                continue
            if angle > 0:
                angle -= 1
        elif ch == '-' and i + 1 < end and code[i + 1] == '>' and angle == 0:
            before = code[start:i]
            if not re.search(r'\boperator\s*$', before):
                lhs = _strip_qualifiers_back(code, start, i - 1, close_to_open)
                if lhs >= start and code[lhs] in (')', ']') and lhs in close_to_open:
                    if arrow_pos is None:
                        arrow_pos = i
            i += 2
            continue
        elif ch == ':' and angle == 0:
            if i + 1 < end and code[i + 1] == ':':
                i += 2
                continue
            if arrow_pos is None and ctor_colon_pos is None:
                lhs = _strip_qualifiers_back(code, start, i - 1, close_to_open)
                if lhs >= start and code[lhs] == ')' and lhs in close_to_open:
                    ctor_colon_pos = i
                    break
        i += 1
    return arrow_pos, ctor_colon_pos, False


def _strip_leading_templates(text):
    """Remove leading `template <...>` clauses so `template <class T>` is not mistaken for a class body."""
    i = 0
    n = len(text)
    while i < n:
        match = re.match(r'\s*template\s*<', text[i:])
        if not match:
            break
        j = i + match.end() - 1
        depth = 0
        while j < n:
            if text[j] == '<':
                depth += 1
            elif text[j] == '>':
                depth -= 1
                if depth == 0:
                    j += 1
                    break
            j += 1
        else:
            break
        i = j
    return text[i:]


def _extract_func_name(before_p):
    """Extract function, constructor, destructor, template specialization, or operator name."""
    cleaned = _strip_leading_templates(before_p).rstrip()
    op_match = OPERATOR_NAME_RE.search(cleaned)
    if op_match:
        return re.sub(r'\s+', '', op_match[1])
    # Strip trailing template arguments on function specializations e.g. `Foo<int>`.
    if cleaned.endswith('>'):
        idx = _skip_balanced_angles_back(cleaned, len(cleaned) - 1)
        cleaned = cleaned[:idx + 1].rstrip()
    name_match = FUNC_NAME_RE.search(cleaned)
    if not name_match:
        return None
    return re.sub(r'\s+', '', name_match[1])


def _classify_block(code, pairs, opening, close_to_open):
    """Return `('control', None)`, `('lambda', None)`, `('skip', None)`, or `('func', (name, return_region))`."""
    stmt_start = _find_statement_start(code, opening, close_to_open)
    while stmt_start < opening and code[stmt_start].isspace():
        stmt_start += 1
    acc = ACCESS_PREFIX_RE.match(code[stmt_start:opening])
    if acc:
        stmt_start += acc.end()
    stmt_start = _trim_expr_prefix(code, pairs, stmt_start, opening)
    while stmt_start < opening and code[stmt_start].isspace():
        stmt_start += 1
    raw = code[stmt_start:opening].strip()
    if not raw or CONTROL_PLAIN_RE.search(raw) or raw.endswith(':'):
        return 'control', None
    if MACRO_LAMBDA_RE.search(raw):
        return 'lambda', None

    arrow_pos, ctor_colon_pos, unbalanced = _scan_top_level(code, pairs, stmt_start, opening, close_to_open)
    if unbalanced:
        return 'control', None

    sig_end = opening
    trailing_return = ''
    if ctor_colon_pos is not None:
        sig_end = ctor_colon_pos
    elif arrow_pos is not None:
        sig_end = arrow_pos
        trailing_return = code[arrow_pos + 2:opening]

    end_idx = _strip_qualifiers_back(code, stmt_start, sig_end - 1, close_to_open)
    if end_idx < stmt_start:
        return 'control', None

    # Parameterless lambda: `[capture] [mutable|constexpr|noexcept] [-> Ret] {`
    if code[end_idx] == ']' and end_idx in close_to_open:
        open_b = close_to_open[end_idx]
        if open_b >= stmt_start and _is_lambda_bracket(code, stmt_start, open_b):
            return 'lambda', None
        return 'control', None

    if code[end_idx] != ')' or end_idx not in close_to_open:
        stripped = _strip_leading_templates(code[stmt_start:sig_end])
        if TYPE_DEF_RE.search(stripped):
            return 'skip', None
        return 'control', None

    open_p = close_to_open[end_idx]
    if open_p < stmt_start:
        return 'control', None

    before_p_idx = _skip_ws_back(code, open_p - 1)
    # C++20 generic lambda `[capture]<typename T>(params)` or C++17 `[capture](params)`
    if before_p_idx >= stmt_start and code[before_p_idx] == '>':
        maybe_bracket = _skip_ws_back(code, _skip_balanced_angles_back(code, before_p_idx))
        if maybe_bracket >= stmt_start and code[maybe_bracket] == ']' and maybe_bracket in close_to_open:
            return 'lambda', None
    if before_p_idx >= stmt_start and code[before_p_idx] == ']' and before_p_idx in close_to_open:
        return 'lambda', None

    before_p = code[stmt_start:open_p]
    if CONTROL_BEFORE_PAREN_RE.search(before_p):
        return 'control', None

    fn_name = _extract_func_name(before_p)
    if not fn_name:
        return 'skip', None
    return_region = f'{before_p} {trailing_return}'
    return 'func', (fn_name, return_region)


def check(source, options):
    if source.path.suffix == '.c':
        return
    code, pairs = source.code, source.pairs
    close_to_open = {end: start for start, end in pairs.items()}
    brace_spans = sorted(
        ((start, end) for start, end in pairs.items() if code[start] == '{'),
        key=lambda span: span[0],
        reverse=True,
    )
    barriers = tuple(source.review_barriers())
    ignored = ignored_lines(source.text)

    for match in AWAIT_RE.finditer(code):
        pos = match.start()
        line = source.line(pos)
        if line in ignored or any(a <= pos < b for a, b in barriers):
            continue
        enclosing = [span for span in brace_spans if span[0] < pos < span[1]]
        for opening, _ in enclosing:
            kind, info = _classify_block(code, pairs, opening, close_to_open)
            if kind == 'control':
                continue
            if kind in ('lambda', 'skip'):
                break
            fn_name, return_region = info
            short_name = fn_name.rsplit('::', 1)[-1]
            if short_name in ROOT_ENTRIES or ASYNC_DECL_RE.search(return_region):
                break
            yield (
                line,
                f'{fn_name}: 函数体内使用 bbt_co_await 但声明未返回 bbt_co_async(...)；请改为 bbt_co_async 声明或核对挂起边界（R-408）',
                fn_name,
            )
            break


if __name__ == '__main__':
    from hook import check_changed_lines
    from runner import guarded

    sys.exit(guarded(lambda: check_changed_lines(RULE)))
