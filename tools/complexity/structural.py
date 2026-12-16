"""Pinned lizard measurements over a working tree or an immutable git tree."""
from collections import Counter, defaultdict
from contextlib import redirect_stderr
from fnmatch import fnmatchcase
import importlib.metadata
import io
import os
from pathlib import Path
import re
import subprocess

from common import VERSION, METRICS, AnalysisError, require, digest, safe_path, read_text, classify


def glob_match(path, pattern):
    def match(parts, masks):
        if not masks:
            return not parts
        if masks[0] == '**':
            return match(parts, masks[1:]) or bool(parts and match(parts[1:], masks))
        return bool(parts and fnmatchcase(parts[0], masks[0]) and match(parts[1:], masks[1:]))
    return match(path.split('/'), pattern.split('/'))


def selected(path, scope):
    return any(glob_match(path, p) for p in scope['include']) and not any(glob_match(path, p) for p in scope['exclude'])


def git(root, *args):
    p = subprocess.run(['git', '-C', str(root), *args], capture_output=True, timeout=30)
    require(p.returncode == 0, 'Git operation failed: ' + args[0])
    return p.stdout


def resolve_base(root, ref, mode):
    commit = git(root, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}').decode().strip()
    if mode == 'merge-base':
        commit = git(root, 'merge-base', 'HEAD', commit).decode().strip()
    return commit


def git_renames(root, base):
    paths = git(root, 'diff', '--relative', '--no-ext-diff', '--no-textconv', '--ignore-submodules=all',
                '--name-status', '-z', '--find-renames=90%', '--diff-filter=R', base, '--')
    fields = paths.decode().split('\0')[:-1]
    return dict(zip(fields[2::3], fields[1::3], strict=True))


def git_tree(root, commit, path=None):
    args = ('-rz',) if path is None else ('-z',)
    paths = () if path is None else (path,)
    entries = git(root, '--literal-pathspecs', 'ls-tree', *args, '--end-of-options', commit, *paths)
    for entry in filter(None, entries.decode().split('\0')):
        metadata, name = entry.split('\t', 1)
        mode, kind, oid = metadata.split()
        yield name, mode, kind, oid


def git_source_oid(path, mode, kind, oid):
    require(mode in ('100644', '100755') and kind == 'blob', 'Unsupported git source: ' + path)
    return oid


def read_git_source(root, oid, limit):
    require(int(git(root, 'cat-file', '-s', oid)) <= limit, 'File byte budget exceeded')
    return git(root, 'cat-file', 'blob', oid).decode('utf-8')


def sources(root, config, commit=None):
    scope = config['scope']
    if commit:
        return {path: git_source_oid(path, mode, kind, oid)
                for path, mode, kind, oid in git_tree(root, commit) if selected(path, scope)}
    # Only a mask ending in /** can prove that all descendants are excluded.
    excluded_subtrees = [p[:-3] for p in scope['exclude'] if p.endswith('/**')]
    files = {}
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d != '.git' and not Path(directory, d).is_symlink()
                         and not any(glob_match(Path(directory, d).relative_to(root).as_posix(), p)
                                     for p in excluded_subtrees))
        for name in sorted(names):
            path = (Path(directory) / name).relative_to(root).as_posix()
            if selected(path, scope):
                files[path] = None
    return files


def evaluator(version):
    return {'backend': 'lizard', 'version': version, 'metrics': list(METRICS), 'policy_version': VERSION}


def supports_parameter_rename(text):
    # lizard can omit template headers from both the name and the line range.
    return re.search(r'\btemplate\b', text) is None


def scan(root, config, commit=None, backend=None, backend_version=None):
    try:
        if backend is None:
            import lizard
            version = importlib.metadata.version('lizard')
        else:
            lizard = backend
            version = backend_version
        from lizard_languages import get_reader_for
    except (ImportError, importlib.metadata.PackageNotFoundError) as e:
        raise AnalysisError('lizard is missing; use the documented environment') from e
    require(version == config['structural']['backend_version'], 'lizard version does not match configuration')
    analyzer = lizard.FileAnalyzer(lizard.get_extensions(['cognitive']))
    limits = config['limits']
    files = sources(root, config, commit)
    report = {'schema_version': 1, 'tool_version': VERSION, 'kind': 'structural',
              'evaluator': evaluator(version),
              'scope': config['scope'], 'revision': commit or 'working-tree',
              'observations': [], 'semantic_status': 'not_evaluated',
              'coverage': {'files_total': len(files), 'files_scanned': 0, 'skipped': []}}
    total = 0
    for index, (path, oid) in enumerate(sorted(files.items())):
        try:
            require(index < limits['max_files'], 'File-count budget exceeded')
            require(Path(path).suffix in ('.cc', '.cpp', '.cxx', '.hpp', '.h', '.hh', '.hxx', '.c'), 'Unsupported source extension')
            if oid:
                text = read_git_source(root, oid, limits['max_file_bytes'])
            else:
                text = read_text(safe_path(root, path), limits['max_file_bytes'])
            total += len(text.encode())
            require(total <= limits['max_total_bytes'], 'Total byte budget exceeded')
            diagnostics = io.StringIO()
            with redirect_stderr(diagnostics):
                parsed = analyzer.analyze_source_code(path, text)
            require(not diagnostics.getvalue(), 'lizard emitted a diagnostic')
            counts = Counter(f.long_name for f in parsed.function_list)
            lines = text.splitlines()
            reader = get_reader_for(path)
            rename_supported = supports_parameter_rename(text)
            rows = []
            for f in parsed.function_list:
                snippet = '\n'.join(lines[f.start_line - 1:f.end_line])
                tokens = [t for t in reader.generate_tokens(snippet)
                          if t.strip() and not t.startswith(('//', '/*'))]
                metrics = {name: getattr(f, name) for name in METRICS}
                code_digest = digest(tokens)
                ambiguous = counts[f.long_name] > 1
                unit = f.long_name + (' [body:' + code_digest[:16] + ']' if ambiguous else '')
                rows.append({'path': path, 'unit': unit, 'line': f.start_line,
                             'identity': 'content_disambiguated' if ambiguous else 'symbol',
                             'parameter_rename_supported': rename_supported,
                             'end_line': f.end_line, 'metrics': metrics, 'code_digest': code_digest})
            require(len({r['unit'] for r in rows}) == len(rows), 'Identical ambiguous functions cannot be paired safely')
            report['observations'].extend(rows)
            report['coverage']['files_scanned'] += 1
        except (OSError, UnicodeError, ValueError, IndexError, RecursionError) as e:
            report['coverage']['skipped'].append({'path': path, 'reason': str(e)})
    if not files:
        report['coverage']['skipped'].append({'path': '', 'reason': 'No matching sources; check scope'})
    return report


_IDENTIFIER = r'[A-Za-z_]\w*'
_CV = 'const|volatile'
_TYPE_PREFIX = _CV + '|struct|class|enum|union|typename'
_BUILTIN = 'bool|char|char8_t|char16_t|char32_t|double|float|int|long|short|signed|unsigned|void|wchar_t'
_QUALIFIED_TYPE = rf'(?::: )?(?!(?:{_TYPE_PREFIX}) ){_IDENTIFIER}(?: :: {_IDENTIFIER})*'
_SIMPLE_PARAMETER = re.compile(
    rf'((?:(?:{_TYPE_PREFIX}) )*(?:(?:{_BUILTIN})(?: (?:{_BUILTIN}))*|{_QUALIFIED_TYPE})'
    rf'(?: (?:{_CV}|\*|&&?))*) (?!(?:{_TYPE_PREFIX}|{_BUILTIN})$){_IDENTIFIER}')


def parameter_rename_key(row):
    """Keep types and member qualifiers. Complex declarators use exact names only."""
    if not row.get('parameter_rename_supported') or row.get('identity') == 'content_disambiguated':
        return None
    name, _, tail = row['unit'].partition('(')
    params, close, qualifiers = tail.partition(')')
    if not close or any(q not in ('const', '&', '&&') for q in qualifiers.split()):
        return None
    types = []
    for parameter in params.split(','):
        declaration = _SIMPLE_PARAMETER.fullmatch(' '.join(parameter.split()))
        if declaration is None:
            return None
        types.append(declaration[1])
    return row['path'], name, tuple(types), qualifiers.strip()


def index_functions(rows, key_for):
    index = defaultdict(list)
    for location, row in rows.items():
        key = key_for(row)
        if key is not None:
            index[key].append(location)
    return index


def match_functions(current, previous, renamed_paths):
    pairs = {key: key for key in current.keys() & previous.keys()}
    matched = set(pairs)
    uncertain = set()
    if len(pairs) == min(len(current), len(previous)):
        return pairs, uncertain

    def pair_unique(key_for, *, mark_uncertain=False):
        old_index = index_functions(previous, key_for)
        for key, locations in index_functions(current, key_for).items():
            prior = old_index.get(key, ())
            if len(locations) == len(prior) == 1:
                new, old = locations[0], prior[0]
                if new not in pairs and old not in matched:
                    pairs[new] = old
                    matched.add(old)
            elif mark_uncertain and any(old not in matched for old in prior):
                uncertain.update(locations)

    pair_unique(parameter_rename_key, mark_uncertain=True)

    # A Git file rename outranks content that may have been copied into a new file.
    for key in current.keys() - pairs.keys():
        path, unit = key
        prior = renamed_paths.get(path), unit
        if prior in previous and prior not in matched:
            pairs[key] = prior
            matched.add(prior)
    pair_unique(lambda row: (row['unit'], row['code_digest']))
    return pairs, uncertain


def compare(report, old, config, *, renamed_paths=None):
    comparable = old is None or (old.get('evaluator') == report['evaluator'] and old.get('scope') == report['scope'])
    previous = {}
    for row in old['observations'] if old else []:
        require(isinstance(row, dict) and all(k in row for k in ('path', 'unit', 'metrics', 'code_digest')), 'Malformed baseline observation')
        key = row['path'], row['unit']
        require(key not in previous, 'Duplicate baseline function')
        require(set(row['metrics']) == set(METRICS) and all(type(n) is int and n >= 0 for n in row['metrics'].values()), 'Malformed baseline metrics')
        previous[key] = row
    findings = []
    current = {(row['path'], row['unit']): row for row in report['observations']}
    pairs, uncertain = match_functions(current, previous, renamed_paths or {}) if comparable else ({}, set())
    for key, row in current.items():
        before = previous.get(pairs.get(key))
        for metric, after in row['metrics'].items():
            threshold = config['structural']['thresholds'][metric]
            if after <= threshold:
                continue
            prior = before['metrics'][metric] if before else None
            matched_identity = not (old and before is None and
                                    (key in uncertain or row.get('identity') == 'content_disambiguated'))
            status, warning = classify(after, prior, threshold, old is None, comparable and matched_identity)
            rule = 'structural.' + metric
            findings.append({'finding_id': digest([rule, row['path'], row['unit']]), 'rule': rule,
                             'unit': row['unit'], 'path': row['path'], 'line': row['line'],
                             'before': prior, 'after': after, 'threshold': threshold,
                             'status': status, 'warning': warning,
                             'evidence_digest': digest([report['evaluator'], row['code_digest']])})
    report['baseline_revision'] = old.get('revision') if old else None
    report['unmatched_baseline'] = [{'path': p, 'unit': u, 'status': 'not_observed'}
                                    for p, u in sorted(previous.keys() - set(pairs.values()))]
    report['comparison_status'] = 'comparable' if comparable else 'not_comparable'
    return findings
