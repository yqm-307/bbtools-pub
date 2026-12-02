"""Directory-discovered rules. Metadata, not dispatch tables, defines extensions."""
import importlib.util
from pathlib import Path
import re
import sys
import tomllib

RULES = Path(__file__).resolve().parents[1] / 'rules'
META_KEYS = {'id', 'name', 'description', 'interface', 'kind', 'fix', 'docs'}
OPTIONAL_KEYS = {'default_enabled', 'options', 'report_class', 'hook_interface'}
ID = re.compile(r'[A-Za-z][A-Za-z0-9-]*')
# auto: 现场确定性检查；attested: 只核对提交的证据；jev: 交 Jev 模型判定，只告警，出错不阻塞。
KINDS = ('auto', 'attested', 'jev')
REPORT_CLASSES = ('candidate', 'coverage')


def load_meta(rule):
    if not isinstance(rule, str) or not ID.fullmatch(rule):
        raise ValueError(f'{rule!r}: invalid rule ID')
    path = RULES / rule / 'meta.toml'
    if not path.is_file():
        raise ValueError(f'{rule}: missing meta.toml ({path}); copy rules/_template/ to start a rule')
    meta = tomllib.loads(path.read_text(encoding='utf-8'))
    missing = META_KEYS - set(meta)
    unknown = set(meta) - META_KEYS - OPTIONAL_KEYS
    if missing or unknown:
        raise ValueError(f'{rule}: missing {sorted(missing)}, unknown {sorted(unknown)} meta keys')
    if any(not isinstance(meta[k], str) or not meta[k].strip() for k in META_KEYS):
        raise ValueError(f'{rule}: required meta values must be nonempty strings')
    if (meta['id'] != rule or meta['kind'] not in KINDS
            or meta['interface'] not in ('cpp', 'git-change', 'git-push')):
        raise ValueError(f'{rule}: invalid id/interface/kind')
    if 'hook_interface' in meta and (meta['interface'] != 'cpp' or meta['hook_interface'] != 'git-change'):
        raise ValueError(f'{rule}: hook_interface = "git-change" requires a cpp scan interface')
    if meta.get('report_class', 'candidate') not in REPORT_CLASSES:
        raise ValueError(f'{rule}: invalid report_class')
    if meta['kind'] == 'jev' and meta['interface'] == 'cpp':
        raise ValueError(f'{rule}: jev rules need a Git interface; full scans never call models')
    if type(meta.get('default_enabled', False)) is not bool:
        raise ValueError(f'{rule}: default_enabled must be boolean')
    options = meta.get('options', {})
    if not isinstance(options, dict) or any(type(v) is not int or v < 1 for v in options.values()):
        raise ValueError(f'{rule}: option defaults must be positive integers')
    return meta


def is_jev(rule):
    return (RULES / rule / 'meta.toml').is_file() and load_meta(rule)['kind'] == 'jev'


def defaults():
    return [p.name for p in sorted(RULES.iterdir()) if p.is_dir() and not p.name.startswith(('_', '.'))
            and load_meta(p.name).get('default_enabled', False)]


def load_check(rule):
    path = RULES / rule / 'main.py'
    spec = importlib.util.spec_from_file_location('lint_rule_' + rule.replace('-', '_'), path)
    if spec is None or spec.loader is None:
        raise ValueError(f'{rule}: cannot load {path}')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    if not callable(getattr(module, 'check', None)):
        raise ValueError(f'{rule}: main.py must export check(source, options)')
    return module.check
