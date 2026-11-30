"""候选筛选与协议卡片：规则与 calibration/ 共用，保证校准的就是线上问的。

机械部分只抽事实不下结论：类的方法表、阶段枚举、每个方法用到的阶段与调用。
ponytail: 词法抽取（复用 core/cpp.py），宏展开、模板特化和跨目录实现会漏抽；需要时换 clangd 事实后端。
"""
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'core'))
from cpp import EXTENSIONS, HEADERS, Source, without_templates  # noqa: E402

# 太通用的方法名不算「共用协议」的证据
GENERIC = {'Create', 'operator', 'Get', 'Set', 'Init', 'Reset', 'Clear', 'Size', 'Empty',
           'Start', 'Stop', 'Close'}
NOT_CALLS = {'if', 'for', 'while', 'switch', 'return', 'sizeof', 'static_cast', 'reinterpret_cast',
             'const_cast', 'dynamic_cast', 'catch', 'decltype', 'noexcept', 'alignof', 'defined'}
QUALIFIER_CALLS = {'noexcept', 'throw', 'decltype', 'alignas', '__attribute__', '__declspec'}
ENUM = re.compile(r'\benum\s+(?:class\s+|struct\s+)?(\w+)\s*(?::\s*[\w:]+\s*)?\{([^{}]*)\}')
TOKENS = re.compile(r'->|[()]|~?\b[A-Za-z_]\w*')
TO_BODY = re.compile(r'[^;{]*\{')
MIN_METHODS = 4
MAX_METHODS, MAX_FACTS, MAX_CALLS, MAX_DOC = 40, 25, 10, 400

# 校准选定的问法（calibration/README.md 的 v7）：五选一关系，取 reimplements 的概率
QUESTION_ID = 'relation'
QUESTION = {
    'type': 'choice',
    'instructions': 'How is `type_b` related to `type_a`?',
    'criteria': {
        'reimplements': {'what': 'Both own the same lifecycle or protocol logic, written twice',
                         'not_for': 'One forwarding calls to the other'},
        'shared_boilerplate': {'what': 'Each repeats a small convention (a closed flag, IsClosed, '
                                       'a start/stop hook) but their core logic differs',
                               'not_for': 'The same lifecycle phases and transitions written twice'},
        'delegates': {'what': 'One holds or calls the other and forwards to it',
                      'not_for': 'Both containing their own CAS / state logic'},
        'same_interface': {'what': 'Same method names because they satisfy one interface or concept, '
                                   'with different semantics',
                           'not_for': 'Matching internal phases and transitions'},
        'unrelated': 'Overlap in names is coincidental',
    },
}


def reimplements(answer):
    """choice 答复里 reimplements 的概率；形状不对返回 None。"""
    probs = answer.get('probabilities') if isinstance(answer, dict) else None
    p = probs.get('reimplements') if isinstance(probs, dict) else None
    return float(p) if isinstance(p, (int, float)) and not isinstance(p, bool) and 0 <= p <= 1 else None


def read_tree(tree, excludes, cwd=None):
    """一个 Git tree 里的全部 C/C++ 普通文件文本（不跟随软链，不读工作区）。"""
    listing = subprocess.run(['git', 'ls-tree', '-r', '-z', tree], cwd=cwd, capture_output=True,
                             check=True, timeout=30).stdout.decode('utf-8', 'replace')
    paths = []
    for entry in filter(None, listing.split('\0')):
        header, path = entry.split('\t', 1)
        if (header.split()[0] in ('100644', '100755') and PurePosixPath(path).suffix in EXTENSIONS
                and '\n' not in path and not any(fnmatchcase(path, x) for x in excludes)):
            paths.append(path)
    blob = subprocess.run(['git', 'cat-file', '--batch'], cwd=cwd, capture_output=True, check=True,
                          timeout=60, input=''.join(f'{tree}:{p}\n' for p in paths).encode()).stdout
    texts, i = {}, 0
    for path in paths:
        end = blob.index(b'\n', i)
        header = blob[i:end].split()
        if len(header) != 3:
            i = end + 1
            continue
        size = int(header[2])
        texts[path] = blob[end + 1:end + 1 + size].decode('utf-8', 'replace')
        i = end + 2 + size
    return texts


def method_name(signature, owner):
    """声明里最后一个顶层参数表前的名字；构造、析构、运算符返回 None。"""
    name = last = None
    depth = 0
    for token in TOKENS.findall(without_templates(signature).split('{', 1)[0]):
        if token == '->' and depth == 0:
            break
        if token == '(':
            if depth == 0 and last not in QUALIFIER_CALLS:
                name = last
            depth += 1
        elif token == ')':
            depth -= 1
        elif depth == 0:
            last = token
    if not name or name == 'operator' or name.lstrip('~') == owner:
        return None
    return name


def _doc(text, start):
    before = re.sub(r'template\s*<[^{};]*>\s*$', '', text[:start].rstrip()).rstrip()
    m = re.search(r'/\*\*((?:(?!\*/)[\s\S])*)\*/$', before)
    return re.sub(r'^\s*\*\s?', '', m[1], flags=re.M).strip()[:MAX_DOC] if m else ''


class Tree:
    """一棵源码树里的类、枚举与方法体。texts: {仓内路径: 文本}。"""

    def __init__(self, texts):
        self.sources = {p: Source(p, t, lambda q: q in texts) for p, t in texts.items()}
        self.enums = {}
        for path, src in self.sources.items():
            for m in ENUM.finditer(src.code):
                members = [e.split('=')[0].strip() for e in m[2].split(',')]
                self.enums.setdefault(m[1], []).append((path, [e for e in members if e]))
        self.classes = {}
        # 类名 -> 直接基类名；收全部类，方法少的中间层也要记，才能沿继承链排除
        self.bases = {}
        for path, src in self.sources.items():
            if not src.valid:
                continue
            for cls in src.classes:
                head = src.code[cls['start']:src.code.index('{', cls['start'])]
                if ':' in head:
                    self.bases.setdefault(cls['name'], set()).update(re.findall(r'\w+', head.split(':', 1)[1]))
                if PurePosixPath(path).suffix not in HEADERS:
                    continue
                methods = {}
                for op in cls['operations']:
                    name = method_name(op.signature, cls['name'])
                    if name and name not in GENERIC:
                        methods.setdefault(name, op.body)
                if len(methods) >= MIN_METHODS:
                    self.classes[f'{path}:{cls["name"]}'] = {
                        'path': path, 'name': cls['name'], 'line': src.line(cls['start']),
                        'start': cls['start'], 'methods': methods}

    def _ancestors(self, name):
        """name 的全部直接与间接基类名（同名类合并，宁可多排除）。"""
        seen, todo = set(), [name]
        while todo:
            for base in self.bases.get(todo.pop(), ()):
                if base not in seen:
                    seen.add(base)
                    todo.append(base)
        return seen

    def candidates(self, touched, min_shared):
        """touched: 本次改动的文件路径去掉扩展名。返回 [(共用方法, 改动侧 key, 另一侧 key)]。

        同文件的类、以及一方直接或间接继承另一方（实现接口、覆写基类）不是平行实现，不交给 Jev。
        """
        def stem(key):
            return key.split(':', 1)[0].rsplit('.', 1)[0]
        up = {c['name']: self._ancestors(c['name']) for c in self.classes.values()}
        pairs = {}
        for a in (k for k in self.classes if stem(k) in touched):
            ca = self.classes[a]
            ma = ca['methods'].keys()
            for b, cb in self.classes.items():
                if (cb['path'] == ca['path'] or frozenset((a, b)) in pairs
                        or cb['name'] in up[ca['name']] or ca['name'] in up[cb['name']]):
                    continue
                shared = sorted(ma & cb['methods'].keys())
                if len(shared) >= min_shared:
                    pairs[frozenset((a, b))] = (shared, a, b)
        return sorted(pairs.values(), key=lambda x: (-len(x[0]), x[1], x[2]))

    def _bodies(self, cls):
        """同目录源文件里 `Name::Method(...) {` 的定义体，缺省用类内联体。"""
        folder = str(PurePosixPath(cls['path']).parent)
        define = re.compile(r'\b' + cls['name'] + r'\s*(?:<[^;{}()]*>)?\s*::\s*(\w+)\s*\(')
        bodies = {}
        for path, src in self.sources.items():
            if str(PurePosixPath(path).parent) != folder or not src.valid:
                continue
            for m in define.finditer(src.code):
                close = src.pairs.get(m.end() - 1)
                if m[1] not in cls['methods'] or close is None:
                    continue
                tail = TO_BODY.match(src.code, close + 1)
                if tail and (opening := tail.end() - 1) in src.pairs:
                    bodies.setdefault(m[1], src.code[opening + 1:src.pairs[opening]])
        return {name: bodies.get(name) or inline or '' for name, inline in cls['methods'].items()}

    def _phases(self, cls, bodies):
        used = Counter(e for body in bodies.values()
                       for e in re.findall(r'\b(\w+)::[A-Z][A-Z0-9_]+\b', body) if e in self.enums)
        if not used or used.most_common(1)[0][1] < 2:
            return []
        defs = self.enums[used.most_common(1)[0][0]]
        folder = str(PurePosixPath(cls['path']).parent)
        return next((m for p, m in defs if str(PurePosixPath(p).parent) == folder), defs[0][1])

    def card(self, key):
        """交给 Jev 的协议卡片；字段与 calibration/cases.jsonl 一致。"""
        cls = self.classes[key]
        bodies = self._bodies(cls)
        phases = self._phases(cls, bodies)
        facts = {}
        for name in sorted(bodies)[:MAX_FACTS]:
            calls = []
            for call in re.findall(r'([\w.\->:]*\w)\s*\(', bodies[name]):
                if re.split(r'::|\.|->', call)[-1] not in NOT_CALLS and call not in calls:
                    calls.append(call)
            facts[name] = {'phases': [p for p in phases if re.search(r'::' + p + r'\b', bodies[name])],
                           'calls': calls[:MAX_CALLS]}
        return {'type': cls['name'], 'file': cls['path'],
                'doc': _doc(self.sources[cls['path']].text, cls['start']),
                'methods': sorted(cls['methods'])[:MAX_METHODS], 'phase_enum': phases,
                'method_facts': facts}
