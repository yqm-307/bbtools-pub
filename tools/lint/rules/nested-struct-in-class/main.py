"""Surface non-trivial nested struct/class definitions inside enclosing classes for review (R-208)."""
import re

from cpp import members, method, without_templates
import scanner

RULE = 'nested-struct-in-class'
IGNORE = re.compile(
    r'(?:bbt-lint:\s*ignore(?:-next-line)?\s+nested-struct-in-class\b|'
    r'NOLINT(?:NEXTLINE)?\(nested-struct-in-class\))'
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


def _is_member_function(signature):
    plain = without_templates(signature)
    before_params = plain.split('(', 1)[0]
    if (not method(plain)
            or re.search(r'\(\s*[*&]', plain)
            or re.search(r'\b(?:decltype|alignas)\b', before_params)
            or '=' in before_params):
        return False
    return True


def check(source, options):
    if source.path.suffix == '.c':
        return
    min_fields = options.get('min_fields', 4)
    code, pairs = source.code, source.pairs
    barriers = tuple(source.review_barriers())
    ignored = ignored_lines(source.text)

    classes = source.classes
    for inner in classes:
        # Skip function-local structs/classes defined inside member function bodies.
        if source.in_body(inner['start']):
            continue
        ancestors = sorted(
            (
                other for other in classes
                if other['start'] < inner['start'] < inner['end'] < other['end']
            ),
            key=lambda c: c['start'],
        )
        if not ancestors or not any(code[a['start']:].startswith('class') for a in ancestors):
            continue

        line = source.line(inner['start'])
        if line in ignored or any(a <= inner['end'] and inner['start'] < b for a, b in barriers):
            continue

        brace_pos = code.find('{', inner['start'], inner['end'])
        decl_head = code[inner['start']:brace_pos] if brace_pos != -1 else ''
        inner_kind = 'class' if decl_head.startswith('class') else 'struct'
        default_access = 'private' if inner_kind == 'class' else 'public'

        sections = set()
        if brace_pos != -1:
            members(code, brace_pos + 1, inner['end'], pairs, default_access, sections)

        real_ops = [op for op in inner['operations'] if _is_member_function(op.signature)]
        # Non-static function pointer fields classified as operations count as data fields instead.
        fn_ptr_fields = sum(
            1 for op in inner['operations']
            if not _is_member_function(op.signature) and not re.search(r'\bstatic\b', op.signature)
        )
        field_count = len(inner['fields']) + fn_ptr_fields

        reasons = []
        if real_ops:
            reasons.append(f'{len(real_ops)} 个成员函数')
        if field_count >= min_fields:
            reasons.append(f'{field_count} 个字段')
        if ':' in decl_head:
            reasons.append('含继承')
        if sections & {'private', 'protected'}:
            reasons.append('含访问控制区段')

        if not reasons:
            continue

        symbol = '::'.join([*(a['name'] for a in ancestors), inner['name']])
        yield (
            line,
            f'{symbol}: 复杂类内嵌 {inner_kind}（{"、".join(reasons)}），核对是否应抽至模块 detail/ 支撑头（R-208）',
            symbol,
        )
