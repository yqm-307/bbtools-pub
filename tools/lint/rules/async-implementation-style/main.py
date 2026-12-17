"""Find explicit binds in recognizable async definitions."""
import re

RULE = 'async-implementation-style'
ASYNC = re.compile(r'\bbbt_co_async\b')
IDENT_END = re.compile(r'([A-Za-z_]\w*)\s*$')
OP_SUFFIX = re.compile(r'\b(operator\s*(?:\(\s*\)|\[\s*\]|[^\w\s(;{}]+|\w+))\s*$')
TOKEN = re.compile(r'\bbbt_co_bind\s*\(|[({\[]')
CONTROL = re.compile(r'\b(?:if|for|while|switch|catch)(?:\s+constexpr)?\s*$')
BLOCK = re.compile(r'\b(?:else|try|do)\s*$')
QUAL_WORD = re.compile(r'\b(?:const|volatile|noexcept|override|final)\s*$')


def _skip_ws_back(code, i):
    while i >= 0 and code[i].isspace():
        i -= 1
    return i


def _strip_qualifiers_back(code, start, end_idx, close_to_open):
    i = _skip_ws_back(code, end_idx)
    while i >= start:
        if code[i] == ')' and i in close_to_open:
            open_p = close_to_open[i]
            if open_p < start:
                break
            j = _skip_ws_back(code, open_p - 1)
            if j >= start and re.search(r'\bnoexcept\s*$', code[max(start, j - 16):j + 1]):
                i = _skip_ws_back(code, j - len('noexcept'))
                continue
            break
        if code[i] in '&*':
            i = _skip_ws_back(code, i - 1)
            continue
        match = QUAL_WORD.search(code[max(start, i - 16):i + 1])
        if match:
            i = _skip_ws_back(code, i - len(match[0].strip()))
            continue
        break
    return i


def _is_operator_kw(code, pos, i):
    j = _skip_ws_back(code, i - 1)
    if j < pos + 7:
        return False
    start = j - 7
    if code[start:j + 1] != 'operator':
        return False
    return start == pos or not (code[start - 1].isalnum() or code[start - 1] == '_')


def _mask_parens_and_brackets(text):
    """Replace balanced `(...)` and `[...]` regions with spaces for template-head boundary checks."""
    out = list(text)
    stack = []
    for idx, ch in enumerate(text):
        if ch in '([':
            stack.append((ch, idx))
        elif ch in ')]' and stack:
            opener, start = stack[-1]
            if (opener == '(' and ch == ')') or (opener == '[' and ch == ']'):
                stack.pop()
                if not stack:
                    for k in range(start + 1, idx):
                        out[k] = ' '
    return ''.join(out)


def _is_valid_template_head(text, lt_idx):
    """Check whether `<` at `lt_idx` opens an outermost qualifier template-id (not a comparison inside `<...>`)."""
    j = _skip_ws_back(text, lt_idx - 1)
    if j < 0:
        return False
    m = IDENT_END.search(text[:j + 1])
    if not m:
        return False
    # Walk back over any `ns::` chain attached to this identifier.
    head = m.start(1)
    while True:
        k = _skip_ws_back(text, head - 1)
        if k >= 1 and text[k - 1:k + 1] == '::':
            k2 = _skip_ws_back(text, k - 2)
            m2 = IDENT_END.search(text[:k2 + 1]) if k2 >= 0 else None
            if not m2:
                return False
            head = m2.start(1)
            continue
        break
    prefix = _mask_parens_and_brackets(text[:head])
    prefix = prefix.replace('<<', '  ').replace('<=', '  ').replace('->', '  ')
    while re.search(r'[A-Za-z_]\w*\s*<[^<>]*>', prefix):
        prefix = re.sub(r'[A-Za-z_]\w*\s*<[^<>]*>', ' T ', prefix)
    tail = prefix.rsplit('>', 1)[-1]
    if '<' in tail or ',' in tail:
        return False
    stripped = tail.strip()
    if not stripped:
        return True
    if '>' in prefix and stripped[0] not in '*&' and not (stripped[0].isalpha() or stripped[0] == '_'):
        return False
    if stripped[-1] in '*&':
        before_ptr = stripped.rstrip('*& \t\r\n')
        if not before_ptr:
            return '>' in prefix
        if before_ptr[-1] in ')]':
            return True
        return bool(IDENT_END.search(before_ptr))
    return bool(IDENT_END.search(stripped))


def _is_nested_template_head(text, lt_idx):
    """Check whether `<` inside a template-arg list is preceded by a template-id (not `2 * N < 3`)."""
    j = _skip_ws_back(text, lt_idx - 1)
    if j < 0:
        return False
    m = IDENT_END.search(text[:j + 1])
    if not m:
        return False
    head = m.start(1)
    while True:
        k = _skip_ws_back(text, head - 1)
        if k >= 1 and text[k - 1:k + 1] == '::':
            k2 = _skip_ws_back(text, k - 2)
            m2 = IDENT_END.search(text[:k2 + 1]) if k2 >= 0 else None
            if not m2:
                return False
            head = m2.start(1)
            continue
        break
    prev = _skip_ws_back(text, head - 1)
    if prev < 0:
        return True
    return text[prev] not in '*/%+-&|^?!~=:'


def _blank_inner_templates(text):
    """Blank nested `ident<...>` argument lists with spaces while preserving string indices."""
    s = text
    while True:
        m = re.search(r'[A-Za-z_]\w*\s*(<[^<>]*>)', s)
        if not m:
            return s
        a, b = m.span(1)
        s = s[:a] + ' ' * (b - a) + s[b:]


def _match_template_open_back(text, gt_idx):
    """Given `>` at `gt_idx`, find the matching `<` of a qualifier template-id, tolerating `<` comparisons."""
    scan = _blank_inner_templates(text[:gt_idx])
    depth = 1
    i = gt_idx - 1
    paren = 0
    bracket = 0
    while i >= 0:
        ch = scan[i]
        if ch == ')':
            paren += 1
        elif ch == '(' and paren > 0:
            paren -= 1
        elif ch == ']':
            bracket += 1
        elif ch == '[' and bracket > 0:
            bracket -= 1
        elif paren == 0 and bracket == 0:
            if ch == '>':
                if i > 0 and scan[i - 1] == '-':
                    i -= 2
                    continue
                depth += 1
            elif ch == '<':
                if i + 1 < len(scan) and scan[i + 1] == '=':
                    i -= 1
                    continue
                if i > 0 and scan[i - 1] == '<':
                    i -= 2
                    continue
                if depth > 1:
                    if _is_nested_template_head(scan, i):
                        depth -= 1
                elif _is_valid_template_head(text, i):
                    return i
        i -= 1
    return -1


def _peel_qualifiers_back(text):
    """Peel trailing `ns::Cls<...>::` qualifier chain right-to-left, stripping template arguments."""
    parts = []
    i = _skip_ws_back(text, len(text) - 1)
    while i >= 1 and text[i - 1:i + 1] == '::':
        i = _skip_ws_back(text, i - 2)
        if i < 0:
            break
        if text[i] == '>':
            lt = _match_template_open_back(text, i)
            if lt < 0:
                break
            i = _skip_ws_back(text, lt - 1)
            if i < 0:
                break
        m = IDENT_END.search(text[:i + 1])
        if not m:
            break
        parts.append(m[1])
        i = _skip_ws_back(text, m.start(1) - 1)
    parts.reverse()
    return ''.join(f'{p}::' for p in parts)


def _extract_name(before_p):
    op_match = OP_SUFFIX.search(before_p)
    if op_match:
        qual = _peel_qualifiers_back(before_p[:op_match.start()])
        return qual + re.sub(r'\s+', '', op_match[1])
    name_match = re.search(r'(~?[A-Za-z_]\w*)\s*$', before_p)
    if not name_match:
        return None
    qual = _peel_qualifiers_back(before_p[:name_match.start(1)])
    return qual + name_match[1]


DECL_START_KW = re.compile(r'\b(?:template|namespace|using|typedef|extern|bbt_co_async)\b')


def _brace_inside_trailing_template(code, pairs, close_to_open, arrow_pos, brace_open):
    """Determine structurally whether `{` after `->` is a brace-init inside a template arg rather than the body."""
    if brace_open not in pairs:
        return False
    brace_close = pairs[brace_open]
    # A braced-init-list inside a template argument never contains `;`, whereas function bodies with statements do.
    if ';' in code[brace_open + 1:brace_close]:
        return False
    # Must have a `<` between `->` and this `{` outside parens/brackets.
    has_lt = False
    k = arrow_pos + 2
    while k < brace_open:
        c = code[k]
        if c in '([' and k in pairs:
            k = pairs[k] + 1
            continue
        if c == '<':
            has_lt = True
            break
        k += 1
    if not has_lt:
        return False
    # Scan past this `{...}` up to the next top-level `{` / `;` / `}` without crossing into a following declaration.
    n = len(code)
    j = brace_close + 1
    saw_gt = False
    while j < n:
        c = code[j]
        if c in '([{' and j in pairs:
            if c == '{':
                if saw_gt:
                    lhs = _strip_qualifiers_back(code, brace_close + 1, j - 1, close_to_open)
                    if lhs >= brace_close + 1 and code[lhs] == ')' and lhs in close_to_open:
                        return False
                    return True
                j = pairs[j] + 1
                continue
            j = pairs[j] + 1
            continue
        if c == '-' and j + 1 < n and code[j + 1] == '>':
            lhs = _strip_qualifiers_back(code, brace_close + 1, j - 1, close_to_open)
            if lhs >= brace_close + 1 and code[lhs] == ')' and lhs in close_to_open:
                return False
            j += 2
            continue
        if c in ';}':
            return False
        if not saw_gt and (c.isalpha() or c == '_'):
            kw = DECL_START_KW.match(code, j)
            if kw:
                return False
        if c == '>':
            saw_gt = True
        j += 1
    return False


def _match_async_def(code, pairs, close_to_open, marker_end):
    """Locate `(func_name, body_open, body_close)` for `bbt_co_async T f(...) {` or legacy `bbt_co_async(T) f(...) {`."""
    n = len(code)
    pos = marker_end
    while pos < n and code[pos].isspace():
        pos += 1
    if pos < n and code[pos] == '(' and pos in pairs:
        pos = pairs[pos] + 1

    arrow_pos = None
    opening = None
    i = pos
    while i < n:
        ch = code[i]
        if ch in '([' and i in pairs:
            i = pairs[i] + 1
            continue
        if ch == '-' and i + 1 < n and code[i + 1] == '>':
            if not _is_operator_kw(code, pos, i) and arrow_pos is None:
                lhs = _strip_qualifiers_back(code, pos, i - 1, close_to_open)
                if lhs >= pos and code[lhs] == ')' and lhs in close_to_open and close_to_open[lhs] >= pos:
                    arrow_pos = i
            i += 2
            continue
        if ch == '{':
            if arrow_pos is not None:
                if _brace_inside_trailing_template(code, pairs, close_to_open, arrow_pos, i):
                    i = pairs[i] + 1
                    continue
                opening = i
                break
            lhs = _strip_qualifiers_back(code, pos, i - 1, close_to_open)
            if lhs >= pos and code[lhs] == ')' and lhs in close_to_open and close_to_open[lhs] >= pos:
                opening = i
                break
            if i in pairs:
                i = pairs[i] + 1
                continue
            return None
        if ch in ';}':
            return None
        i += 1

    if opening is None or opening not in pairs:
        return None
    sig_end = arrow_pos if arrow_pos is not None else opening
    end_idx = _strip_qualifiers_back(code, pos, sig_end - 1, close_to_open)
    if end_idx < pos or code[end_idx] != ')' or end_idx not in close_to_open:
        return None
    open_p = close_to_open[end_idx]
    if open_p < pos:
        return None
    before_p = code[pos:open_p].rstrip()
    if not before_p:
        return None
    name = _extract_name(before_p)
    if not name:
        return None
    return name, opening, pairs[opening]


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
    close_to_open = {end: start for start, end in pairs.items()}
    barriers = tuple(source.review_barriers())
    ignored = set(source.review_ignored_lines(RULE))
    for marker in ASYNC.finditer(code):
        if source.in_arguments(marker.start()):
            continue
        matched = _match_async_def(code, pairs, close_to_open, marker.end())
        if not matched:
            continue
        name, opening, end = matched
        if any(a <= end and marker.start() < b for a, b in barriers):
            continue
        for offset in binds(code, pairs, opening + 1, end):
            line = source.line(offset)
            if line not in ignored:
                yield line, (f'{name}: bbt_co_bind call in a bbt_co_async body; '
                             'review whether laziness or lifetime requires the bind'), name
