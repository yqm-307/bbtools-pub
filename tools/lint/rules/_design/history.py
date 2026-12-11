"""Read-only, immutable Git evidence for design history checks."""
from collections import defaultdict
from fnmatch import fnmatchcase
from functools import cached_property
import json
from pathlib import Path
import re
import subprocess
import sys

from cpp import EXTENSIONS, LEXEMES, blank
from design import Check
from design_git import History, HistoryUnavailable


def history_check(check):
    def run(ctx, result):
        if not ctx.baseline:
            result.gap('NO_BASELINE', 'select the baseline commit with --baseline')
            return
        try:
            if not hasattr(ctx, 'history'):
                ctx.history = History(ctx)
            check(ctx, result, ctx.history)
        except HistoryUnavailable as error:
            result.gap('NO_HISTORY', str(error), uncovered=result.check.kind != 'manual')
            result.reason = 'NO_HISTORY'
    return run


@history_check
def retired(ctx, result, history):
    declarations = ctx.cfg['retired']
    if not declarations:
        result.gap('NO_RETIRED_DECL', 'declare retired identifiers and path scopes with [[retired]]')
        return
    script = Path(__file__).resolve().parents[1] / 'retired-symbol/main.py'
    data = dict(config=ctx.cfg, base=history.base, tree=history.tip)
    p = history.call([sys.executable, '-I', str(script)], input=json.dumps(data))
    if p.returncode == 0:
        if p.stdout.strip() or p.stderr.strip():
            raise ValueError('retired-symbol produced unexpected output: ' + (p.stderr or p.stdout).strip())
        return
    if p.returncode != 1:
        raise ValueError(f'retired-symbol exit {p.returncode}: {(p.stderr or p.stdout).strip()}')
    report = json.loads(p.stdout)
    if report.get('code') != 'E-RETIRED-SYMBOL' or not report.get('problems'):
        raise ValueError('invalid retired-symbol report')
    for problem in report['problems']:
        match = re.fullmatch(r'(.+):(\d+): 已退役标识符 (\w+)', problem)
        if not match:
            raise ValueError(f'unrecognized retired-symbol finding: {problem}')
        path, line, symbol = match.groups()
        rule_index, item = next((i, d) for i, d in enumerate(declarations)
                                if symbol in d['symbols'] and fnmatchcase(path, d['path']))
        contract = ctx.config_quote('[[retired]]', 'symbols', occurrence=rule_index)
        if not contract:
            result.gap('NO_RETIRED_DECL', 'retired declaration cannot be quoted')
            continue
        result.add(path, int(line), symbol, 'retired spelling on a Git-added source line',
                   dict(retired_symbol=symbol, scope_glob=item['path'], new_lines=[int(line)], matched_spelling=symbol,
                        skipped_contexts=['comment', 'literal', 'include operand'], compat_exception=False),
                   contract=contract, status='violation')


def normalized(raw):
    return LEXEMES.sub(lambda m: '' if m[0].startswith(('//', '/*')) else m[0], raw).strip()


def duplicates(history, selector):
    locations = defaultdict(list)
    for path in history.changed:
        lines = history.text(path).splitlines()
        for n in history.added(path):
            raw = lines[n - 1].strip()
            if selector.match(raw):
                locations[normalized(raw)].append(dict(path=path, line=n))
    return [(text, sites) for text, sites in sorted(locations.items()) if len({s['path'] for s in sites}) > 1]


@history_check
def cochange(ctx, result, history):
    result.gap('EXTERNAL_UNKNOWN', 'Git history does not show independent downstream consumers', uncovered=False)
    for text, sites in duplicates(history, re.compile(r'case\s+[^:]+:\s*(?:return|\w+\s*=)')):
        files = [s['path'] for s in sites]
        changes = {}
        for path in files:
            for change in history.log(path):
                if history.has_addition(change['commit'], path, text):
                    changes.setdefault(change['commit'], set()).add(path)
        shared = [dict(commit=oid, files=sorted(paths)) for oid, paths in changes.items() if len(paths) > 1]
        if not shared:
            continue
        result.add(files[0], sites[0]['line'], text, 'same mapping text added to more than one file in the same change',
                   dict(change_set=shared, modules=[], mapping_duplicates=sites, independent_tests=[], knowledge_kind=None))


@history_check
def repeated(ctx, result, history):
    for text, sites in duplicates(history, re.compile(r'(?:static\s+)?constexpr\s.+[=\{]')):
        result.gap('TEXT_ONLY', 'identical changed declarations do not prove shared knowledge', uncovered=False)
        result.add(sites[0]['path'], sites[0]['line'], text, 'matching declaration text added in separate files',
                   dict(duplicate_pairs=sites, knowledge_kind=None, contract_refs=[],
                        change_history=history.log(*(s['path'] for s in sites))), missing=['TEXT_ONLY'])


@history_check
def old_implementation(ctx, result, history):
    result.gap('EXTERNAL_UNKNOWN', 'external consumers and ABI use are not established by source text', uncovered=False)
    if any(re.search(r'\b(?:dlsym|GetProcAddress|register_via_loader)\s*\(', s) for s in ctx.sources.values()):
        result.gap('DYNAMIC_UNKNOWN', 'observed loader spelling; registration targets require inspection', uncovered=False)
    tracked = history.git('ls-tree', '-r', '--name-only', '-z', history.tip).split('\0')
    texts = {p: history.text(p) for p in tracked if Path(p).suffix in EXTENSIONS}
    tokens = {p: LEXEMES.sub(lambda m: blank(m[0]), text) for p, text in texts.items()}
    for path in history.changed:
        candidates = []
        for n, raw in enumerate(tokens[path].splitlines(), 1):
            match = re.match(r'(?:[\w:*&<>]+\s+)+(\b(?:old_|legacy_)\w*)\s*\([^;{}]*\)\s*\{', raw.strip())
            if not match:
                continue
            name = match[1]
            refs = [dict(path=p, line=i) for p, text in tokens.items() for i, value in enumerate(text.splitlines(), 1)
                    if re.search(r'\b' + re.escape(name) + r'\b', value)
                    and ((p, i) != (path, n) or len(re.findall(r'\b' + re.escape(name) + r'\b', value)) > 1)]
            if not refs:
                candidates.append(dict(name=name, line=n))
        if candidates:
            result.add(path, candidates[0]['line'], candidates[0]['name'], 'legacy spellings with no other tracked C++ text matches',
                       dict(old_impl=candidates, refs=[], abi_export=None, dynamic_registration=None,
                            template_instantiation=None, external_consumers=None, replacement=None, deletion_risk=None),
                       missing=['EXTERNAL_UNKNOWN'])


CHECKS = [Check('2.4', 'cochanged-mapping', 'manual', cochange, missing_codes=('EXTERNAL_UNKNOWN',)),
          Check('5.1', 'retired-symbol', 'contract', retired, missing_codes=('NO_RETIRED_DECL',)),
          Check('5.2', 'repeated-declaration', 'clue', repeated, missing_codes=('EXTERNAL_UNKNOWN', 'TEXT_ONLY')),
          Check('5.3', 'legacy-implementation', 'manual', old_implementation,
                missing_codes=('EXTERNAL_UNKNOWN', 'DYNAMIC_UNKNOWN'))]
