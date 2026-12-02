"""Surface direct declaration facts about structs that may be entities."""
import re
from cpp import members, method, without_templates

RULE = 'type-role'
STRUCT = re.compile(r'\bstruct\s+((?:[A-Za-z_]\w*\s*::\s*)*[A-Za-z_]\w*)\s*'
                    r'(?:final\s*)?(?::\s*([^:;={}][^;={}]*))?\s*\{')
CALLABLE = re.compile(r'(?:\boperator\s*[^\s(]+|~?\b[A-Za-z_]\w*)\s*$')


def member_evidence(entries, name):
    for entry in entries:
        signature = without_templates(entry.signature)
        before_params = signature.split('(', 1)[0]
        member = CALLABLE.search(before_params)
        if (not method(signature) or not member
                or re.search(r'\b(?:static|decltype|alignas)\b', before_params)
                or re.search(r'\(\s*[*&]', signature)
                or '=' in before_params):
            continue
        member_name = member[0].strip()
        if member.start() == 0 and member_name not in (name, '~' + name) and not member_name.startswith('operator'):
            continue
        if member_name == name:
            yield 'constructor'
        elif member_name == '~' + name:
            yield 'destructor'
        else:
            yield 'member function'
        if re.search(r'\bvirtual\b', before_params):
            yield 'virtual function'


def check(source, options):
    code, pairs = source.code, source.pairs
    barriers = tuple(source.review_barriers())
    ignored = set(source.review_ignored_lines(RULE))
    for match in STRUCT.finditer(code):
        opening = match.end() - 1
        end = pairs[opening]
        if re.search(r'\benum\s*$', code[:match.start()]):
            continue
        if source.in_arguments(match.start()) or any(a <= end and match.start() < b for a, b in barriers):
            continue
        line = source.line(match.start())
        if line in ignored:
            continue
        name = re.sub(r'\s+', '', match[1])
        sections = set()
        entries = members(code, opening + 1, end, pairs, 'public', sections)
        evidence = {f'{section} section' for section in sections - {'public'}}
        if match[2]:
            evidence.add('base class: ' + ' '.join(match[2].split()))
        evidence.update(member_evidence(entries, name.rsplit('::', 1)[-1]))
        if evidence:
            yield line, f'{name}: struct has {", ".join(sorted(evidence))}; review whether class better fits its role', name
