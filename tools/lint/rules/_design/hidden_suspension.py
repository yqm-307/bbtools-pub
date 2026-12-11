"""Candidate paths from ordinary-return boundaries to declared suspension anchors."""
from dataclasses import dataclass
from fnmatch import fnmatchcase
import hashlib
from pathlib import Path
import re
from types import SimpleNamespace
from urllib.parse import unquote, urlparse

from configuration import string_list
from design import Check, quote
from design_ast import (AstError, analyze, body, call_ref, children, commands, function,
                        source_range, types)
from design_git import History, HistoryUnavailable

KEY = 'design.hidden-suspension'
ASYNC_TYPE = re.compile(r'\bbbt::coroutine::detail::AsyncOperation\s*<')
MAX_LOOKUPS = 384
MAX_HOPS = 3


def matches(path, patterns):
    return any(fnmatchcase(path, pattern) for pattern in patterns)


def reference(text):
    path, sep, row = text.rpartition(':') if isinstance(text, str) else ('', '', '')
    if not sep or not path or Path(path).is_absolute() or '..' in Path(path).parts or not row.isdecimal() or int(row) < 1:
        raise ValueError(f'{KEY}: expected a repository-relative path:line')
    return path, int(row)


def options(ctx):
    cfg = ctx.design.get(KEY, {})
    roots = string_list(cfg.get('roots', []), f'{KEY}.roots')
    boundaries = string_list(cfg.get('boundaries', []), f'{KEY}.boundaries')
    subjects = string_list(cfg.get('subjects', []), f'{KEY}.subjects')
    anchors = cfg.get('anchors', [])
    if not isinstance(anchors, list):
        raise ValueError(f'{KEY}.anchors must be an array of tables')
    for anchor in anchors:
        if (not isinstance(anchor, dict) or set(anchor) - {'symbol', 'arity', 'contract', 'declaration'}
                or not isinstance(anchor.get('symbol'), str) or not re.fullmatch(r'\w+(?:::\w+)+', anchor['symbol'])
                or type(anchor.get('arity')) is not int or anchor['arity'] < 0):
            raise ValueError(f'{KEY}: invalid anchor (expected qualified symbol, arity and contract)')
        reference(anchor.get('contract'))
        if 'declaration' in anchor:
            reference(anchor['declaration'])
    return roots, boundaries, subjects, anchors


def walk_functions(node, scope=()):
    kind = node['kind']
    if kind in ('Lambda', 'FunctionTemplate', 'ClassTemplate'):
        return
    if kind in ('Namespace', 'CXXRecord', 'Record') and node.get('detail'):
        scope = (*scope, node['detail'])
    if function(node) and node.get('detail') and 'range' in node:
        yield node, scope
        return
    for child in children(node):
        yield from walk_functions(child, scope)


def walk_calls(node):
    if node['kind'] in ('Lambda', 'CXXRecord', 'Record') or function(node):
        return
    if (callee := call_ref(node)) is not None:
        yield node, callee
    for child in children(node):
        yield from walk_calls(child)


def qualified_name(fn, scope, text, compound):
    start = fn['range']['start']
    end = compound['range']['start'] if compound else fn['range']['end']
    signature = source_range(text, {'start': start, 'end': end})
    name = re.escape(fn['detail'])
    match = re.search(rf'(?<![\w~])((?:\w+::)*{name})\s*\(', signature)
    if match is None:
        return None, None
    preceding = signature[:match.end(1) - 1].split('\n')
    column = len(preceding[-1].encode('utf-16-le')) // 2
    if len(preceding) == 1:
        column += start['character']
    position = {'line': start['line'] + len(preceding) - 1, 'character': column}
    return '::'.join((*scope, match[1])), position


def as_location(root, reply):
    if not isinstance(reply, list) or len(reply) != 1:
        return None
    location = reply[0]
    uri = urlparse(location.get('uri', ''))
    if uri.scheme != 'file' or uri.netloc or 'range' not in location:
        return None
    path = Path(unquote(uri.path)).resolve()
    if not path.is_relative_to(root):
        return None
    start = location['range']['start']
    return path.relative_to(root).as_posix(), start['line'] + 1, start['character'] + 1


def site(location):
    path, row, column = location
    return {'path': path, 'line': row, 'column': column}


@dataclass(frozen=True)
class Function:
    symbol: str
    declaration: tuple
    definition: tuple
    return_type: str
    calls: tuple


class Evidence:
    def __init__(self, root, sources, declarations, subjects, specs):
        self.root = root
        self.sources = sources | declarations
        self.declarations = declarations
        self.subjects = frozenset(subjects)
        self.names_of_interest = {name.rsplit('::', 1)[-1] for name in (*subjects, *(a['symbol'] for a in specs))}
        self.functions = {}
        self.names = {}
        self.signatures = {}
        self.lookups = 0
        self.limit_hit = False

    def declaration(self, lookup, position):
        if self.lookups >= MAX_LOOKUPS:
            self.limit_hit = True
            return None
        self.lookups += 1
        return as_location(self.root, lookup('declaration', position))

    def inspect(self, path, tree, lookup):
        for fn, scope in walk_functions(tree):
            compound = body(fn)
            symbol, pos = qualified_name(fn, scope, self.sources[path], compound)
            proto = next((n for n in children(fn) if n['kind'] == 'FunctionProto'), None)
            if not symbol or not proto:
                continue
            if self.subjects and symbol not in self.subjects and fn['detail'] not in self.names_of_interest:
                continue
            arity = sum(n['kind'] == 'ParmVar' for n in children(proto))
            name_width = len(fn['detail'].encode('utf-16-le')) // 2
            spelling = path, pos['line'] + 1, pos['character'] - name_width + 2
            self.signatures.setdefault((symbol, arity), set()).add(spelling)
            if path in self.declarations:
                continue
            target = self.declaration(lookup, pos)
            if target is None:
                continue
            self.names.setdefault((symbol, arity), set()).add(target)
            if compound is None:
                continue
            if self.subjects and symbol not in self.subjects:
                continue
            type_node = next((n for n in children(proto) if n.get('role') == 'type'), None)
            type_parts = types(type_node) if type_node else []
            return_type = type_parts[-1] if type_parts else ''
            calls = []
            for call, callee in walk_calls(compound):
                name = callee.get('detail') or ''
                if not re.fullmatch(r'\w+', name) or 'range' not in callee:
                    continue
                if self.subjects and name not in self.names_of_interest:
                    continue
                end = callee['range']['end']
                if end['character'] == 0:
                    continue
                destination = self.declaration(lookup, {**end, 'character': end['character'] - 1})
                call_start = call['range']['start']
                call_types = types(call)
                calls.append(((path, call_start['line'] + 1, call_start['character'] + 1), name, destination,
                              call_types[-1] if call_types else ''))
            definition = path, pos['line'] + 1, pos['character'] + 1
            self.functions.setdefault(target, set()).add(Function(symbol, target, definition, return_type, tuple(calls)))

    def paths(self, function, anchors, route=()):
        for call_site, name, target, return_type in function.calls:
            step = {'call': site(call_site), 'target': site(target) if target else None, 'name': name,
                    'return_type': return_type}
            path = (*route, step)
            if target in anchors:
                if not return_type:
                    yield path, None
                elif not ASYNC_TYPE.search(return_type):
                    yield path, target
            elif len(path) < MAX_HOPS and len(definitions := self.functions.get(target, ())) == 1:
                (callee,) = definitions
                if callee.declaration != function.declaration and not any(
                        part['target'] == site(callee.declaration) for part in route):
                    if callee.return_type and not ASYNC_TYPE.search(callee.return_type):
                        yield from self.paths(callee, anchors, path)
            else:
                yield path, None


def anchor_locations(history, result, evidence, specs):
    anchors = {}
    for spec in specs:
        contract = reference(spec['contract'])
        text = history.text(contract[0]).splitlines()
        if contract[1] > len(text) or not text[contract[1] - 1].strip():
            raise ValueError(f'{KEY}: missing suspension contract line: {spec["contract"]}')
        signature = spec['symbol'], spec['arity']
        if 'declaration' in spec:
            expected = reference(spec['declaration'])
            candidates = {target for target in evidence.signatures.get(signature, ()) if target[:2] == expected}
        else:
            candidates = evidence.names.get(signature, set())
        if len(candidates) != 1:
            result.gap('NO_BOUNDARY_DECL', f'cannot bind one declaration for {spec["symbol"]}')
            continue
        (target,) = candidates
        if target in anchors:
            raise ValueError(f'{KEY}: duplicate anchor for {spec["symbol"]}')
        anchors[target] = (spec['symbol'], quote(*contract, text[contract[1] - 1].strip()))
    return anchors


def delta(ctx, declaration, changed):
    if not ctx.baseline:
        return 'inventory'
    if declaration[0] in changed['added']:
        return 'new'
    # Without a baseline parse, even an indirect header can change the active path.
    if not changed['changed']:
        return 'existing'
    return 'unknown'


def changes(history):
    names = history.git('diff', '--name-status', '-z', '--find-renames', '--no-ext-diff', '--no-textconv',
                        history.base, history.tip, '--').split('\0')
    changed, added = set(), set()
    records = iter(names[:-1])
    for status in records:
        path = next(records)
        changed.add(path)
        if status.startswith(('R', 'C')):
            changed.add(next(records))
        elif status == 'A':
            added.add(path)
    return {'changed': changed, 'added': added}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pinned_dependency(ctx, history, sources):
    pin_file = ctx.design[KEY].get('coroutine_pin_file')
    if pin_file is None:
        return None
    if not isinstance(pin_file, str) or Path(pin_file).is_absolute() or '..' in Path(pin_file).parts:
        raise ValueError(f'{KEY}: invalid coroutine_pin_file')
    pin = history.text(pin_file).strip()
    if not re.fullmatch(r'[0-9a-f]{40}', pin) or ctx.cdb is None:
        raise HistoryUnavailable('a valid coroutine pin and compilation database are required')
    cache = (ctx.cdb.parent / 'CMakeCache.txt').read_text(encoding='utf-8')
    keys = 'CMAKE_HOME_DIRECTORY|BBT_COROUTINE_SOURCE_DIR|BBT_COROUTINE_PINNED_SHA|BBT_REVIEW_SOURCE_SHA'
    entries = dict(re.findall(rf'^({keys}):\w+=(.*)$', cache, re.M))
    dependency = Path(entries.get('BBT_COROUTINE_SOURCE_DIR', ''))
    if (entries.get('CMAKE_HOME_DIRECTORY') != str(ctx.root) or entries.get('BBT_COROUTINE_PINNED_SHA') != pin
            or entries.get('BBT_REVIEW_SOURCE_SHA') != history.tip or not dependency.is_absolute()):
        raise HistoryUnavailable('CMake cache does not bind the analysis to this source root and coroutine pin')
    dependency = dependency.resolve()
    head = history.git('-C', str(dependency), 'rev-parse', 'HEAD').strip()
    dirty = history.git('-C', str(dependency), 'status', '--porcelain', '--untracked-files=all')
    if head != pin or dirty:
        raise HistoryUnavailable('coroutine checkout does not match the clean pinned dependency')
    selected, _ = commands(ctx.root, ctx.cdb, sources)
    for path, item in selected.items():
        args = item['arguments']
        includes = {Path(args[i + 1]) for i, arg in enumerate(args[:-1]) if arg in ('-I', '-isystem', '-iquote')}
        if dependency not in includes:
            raise HistoryUnavailable(f'{path}: compilation command does not include the pinned dependency')
        # Check all explicit search roots, not just those preceding the pin in argv:
        # quote, user and system includes use separate search orders.
        alternatives = includes | {ctx.root, (ctx.root / path).parent}
        for root in sorted(alternatives - {dependency}):
            namespace = root / 'bbt/coroutine'
            try:
                namespace.lstat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            # Any competing namespace can hide transitive headers via directory links.
            raise HistoryUnavailable(f'{path}: competing coroutine include namespace {namespace}')
    return dependency, pin, head


def check_dependency_links(root, text, links):
    headers = set()
    for item in links or ():
        include = source_range(text, item['range']).strip('<>"')
        if not include.startswith('bbt/coroutine/'):
            continue
        uri = urlparse(item.get('target', ''))
        target = Path(unquote(uri.path)).resolve()
        if uri.scheme != 'file' or uri.netloc or target != (root / include).resolve():
            raise HistoryUnavailable(f'{include} does not resolve to the pinned coroutine checkout')
        headers.add(include)
    return headers


def run(ctx, result):
    roots, boundaries, subjects, specs = options(ctx)
    if not roots or not boundaries or not specs:
        result.gap('NO_BOUNDARY_DECL', 'declare analysis roots, boundary paths and suspension anchors')
        return
    try:
        history = History(SimpleNamespace(root=ctx.root, cfg=ctx.cfg, baseline=ctx.baseline or 'HEAD'))
        dirty = history.git('status', '--porcelain', '-z', '--untracked-files=all', '--ignore-submodules=all')
        config = ctx.path.resolve() if ctx.path else None
        if any(entry and not (entry.startswith('?? ') and (ctx.root / entry[3:]).resolve() == config)
               for entry in dirty.split('\0')):
            raise HistoryUnavailable('the source snapshot must match HEAD; only the review profile may be untracked')
        changed = changes(history) if ctx.baseline else {'changed': set(), 'added': set()}
    except HistoryUnavailable as error:
        result.gap('NO_HISTORY', str(error))
        return
    sources = {p: text for p, text in ctx.sources.items() if matches(p, roots)}
    tool_root = Path(__file__).resolve().parents[4]
    if (tool_root / '.git').exists():
        result.provenance['tool_head'] = history.git('-C', str(tool_root), 'rev-parse', 'HEAD').strip()
        result.provenance['tool_dirty'] = bool(history.git('-C', str(tool_root), 'status', '--porcelain'))
    result.provenance.update(head=history.tip, base=history.base if ctx.baseline else None,
                             rule_sha256=digest(Path(__file__)), config_sha256=digest(ctx.path),
                             compilation_database_sha256=digest(ctx.cdb) if ctx.cdb else None,
                             selected_roots=sorted(sources), subjects=subjects)
    if not sources:
        result.gap('NO_AST', 'no source file matched the configured analysis roots')
        return
    if 'cdb' in ctx.design and ctx.cdb is None:
        result.gap('NO_BUILD_DB', 'the selected snapshot has no configured compilation database')
        return
    try:
        dependency = pinned_dependency(ctx, history, sources)
    except (HistoryUnavailable, AstError, OSError) as error:
        result.gap('BUILD_SNAPSHOT_UNVERIFIED', str(error))
        return
    declaration_paths = {reference(spec['declaration'])[0] for spec in specs if 'declaration' in spec}
    try:
        declarations = {path: history.text(path) for path in sorted(declaration_paths - sources.keys())}
    except HistoryUnavailable as error:
        result.gap('NO_BOUNDARY_DECL', str(error))
        return
    evidence = Evidence(ctx.root, sources, declarations, subjects, specs)
    dependency_links = {}
    try:
        parsed = set()
        for path, _tree, errors, links in analyze(ctx.root, ctx.cdb, sources, ctx.cfg['timeout_seconds'],
                                                  inspect=evidence.inspect, declaration_sources=declarations):
            if errors:
                result.gap('NO_AST', f'{path}: {"; ".join(errors)}')
                ctx.partial.add(path)
            else:
                parsed.add(path)
                if dependency and (headers := check_dependency_links(dependency[0], evidence.sources[path], links)):
                    dependency_links[path] = sorted(headers)
                if path not in declarations:
                    ctx.tus.add(path)
        for path in sorted((sources.keys() | declarations.keys()) - parsed):
            result.gap('NO_AST', f'{path}: not parsed in the selected configuration')
            ctx.partial.add(path)
    except (AstError, OSError) as error:
        result.gap('NO_AST', str(error))
    except HistoryUnavailable as error:
        result.gap('BUILD_SNAPSHOT_UNVERIFIED', str(error))
        return
    if dependency:
        if not dependency_links:
            result.gap('BUILD_SNAPSHOT_UNVERIFIED', 'no direct coroutine includes resolved in the parsed files')
            return
        _, pin, head = dependency
        result.provenance.update(coroutine_pin=pin, coroutine_source_head=head,
                                 observed_coroutine_includes=dependency_links)
    if evidence.limit_hit:
        result.gap('CALL_UNRESOLVED', 'declaration lookup budget exhausted')
    observed = {fn.symbol for group in evidence.functions.values() for fn in group}
    result.provenance['observed_subjects'] = sorted(observed & set(subjects))
    for symbol in sorted(set(subjects) - observed):
        result.gap('NO_AST', f'configured subject definition was not identified: {symbol}')
    try:
        anchors = anchor_locations(history, result, evidence, specs)
    except HistoryUnavailable as error:
        result.gap('NO_CONTRACT', str(error))
        return
    for _, definitions in sorted(evidence.functions.items()):
        if len(definitions) != 1:
            result.gap('CALL_UNRESOLVED', 'one declaration has several observed definitions', uncovered=False)
            continue
        (fn,) = definitions
        if ASYNC_TYPE.search(fn.return_type):
            continue
        boundary = matches(fn.declaration[0], boundaries)
        paths = list(evidence.paths(fn, anchors))
        relevant = [(route, target) for route, target in paths if target is not None
                    and (boundary or matches(target[0], boundaries))]
        unresolved = [route[-1] for route, target in paths if target is None]
        if (boundary or fn.symbol in evidence.subjects) and unresolved:
            result.gap('CALL_UNRESOLVED', f'{fn.symbol}: {len(unresolved)} unresolved or out-of-scope paths',
                       uncovered=False)
        if not fn.return_type:
            if boundary or fn.symbol in evidence.subjects or relevant:
                result.gap('NO_AST', f'{fn.symbol}: cannot identify a return type')
            continue
        for route, target in relevant:
            anchor, contract = anchors[target]
            boundary_site = fn.declaration if boundary else target
            path_files = {fn.declaration[0], fn.definition[0], target[0], contract['path']}
            path_files.update(step['call']['path'] for step in route)
            path_files.update(step['target']['path'] for step in route)
            facts = dict(boundary=site(boundary_site), declaration=site(fn.declaration),
                         definition=site(fn.definition), return_type=fn.return_type,
                         path=list(route), unresolved=unresolved, anchor=anchor,
                         affected=bool(path_files & changed['changed']),
                         delta=delta(ctx, boundary_site, changed))
            result.add(fn.definition[0], fn.definition[1], fn.symbol,
                       'ordinary return type with a path to a declared suspension anchor', facts,
                       contract=contract,
                       missing=['CALL_UNRESOLVED'] if unresolved else ())


CHECKS = [Check('R-408', 'hidden-suspension', 'clue', run,
                options=('roots', 'boundaries', 'subjects', 'anchors', 'coroutine_pin_file'),
                missing_codes=('CALL_UNRESOLVED', 'BUILD_SNAPSHOT_UNVERIFIED'))]
