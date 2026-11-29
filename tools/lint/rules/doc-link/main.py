"""Markdown 文件引用识别工具（git-change 规则，启发式 warn/notice 级）。

本质：识别本次改动 .md 里的相对文件引用（链接），输出「目标不存在 / 锚点无对应标题」
的候选，交由白名单抑制误报——不是零缺陷判决。固定 warn/notice（参照 header-implementation），
不进阻断门禁；消费仓用 scope.exclude（文件级）与行内 `doc-link:allow`（行级）做白名单。

不内置仓库结构假设（不硬编码 third-party 等路径）：submodule 未初始化等导致的候选由
消费仓白名单处理，规则本身不关心仓布局。

解析为词法启发式，声明边界：不实现完整 CommonMark。已知局限——嵌套强调的极端组合、
HTML 块内链接、参考链接间接引用 [text][label] 仅查定义本身、链接目标内未转义换行、
反引号串配对的极端情形。这些长尾按 pub 启发式哲学作已声明局限（误报走白名单，漏报同
T 系列/func-naming 的「复杂语法可能漏报」）。纯 Python 标准库，读不可变 tree。
"""
import os
import re
import string
import sys
import unicodedata
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'git-hooks/core'))
from runner import guarded, rule_input, report, git  # noqa: E402
from staged import files, contexts  # noqa: E402

FENCE_OPEN_RE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')
LINK_START_RE = re.compile(r'!?\[[^\]\n]*\]\(')
REF_DEF_RE = re.compile(r'^\s{0,3}\[[^\]\n]+\]:\s*(<[^>]*>|\S+)')
BACKTICK_RUN_RE = re.compile(r'`+')
SCHEME_RE = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]*:')
ATX_RE = re.compile(r'^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$')
SETEXT_RE = re.compile(r'^ {0,3}(=+|-+)\s*$')
ALLOW = 'doc-link:allow'
_PUNCT = set(string.punctuation)


def _mask_fences(text):
    """把 fenced code block 掩成空白（保留换行）。闭栏须同字符、长度≥开栏、前导空格≤3。"""
    out = []
    in_fence = False
    fchar = ''
    flen = 0
    for line in text.split('\n'):
        if not in_fence:
            m = FENCE_OPEN_RE.match(line)
            if m:
                run, info = m.group(1), m.group(2)
                if run[0] == '`' and '`' in info:
                    out.append(line)  # 反引号开栏 info 不得含反引号：不是合法开栏
                    continue
                in_fence, fchar, flen = True, run[0], len(run)
                out.append(' ' * len(line))
                continue
            out.append(line)
        else:
            if re.match(r'^ {0,3}' + re.escape(fchar) + '{' + str(flen) + ',}[ \t]*$', line):
                in_fence = False
            out.append(' ' * len(line))
    return '\n'.join(out)


def _mask_inline_code(text):
    """把行内代码 span 掩成空白（可跨行）；反引号串等长配对，span 内部的反引号不再参与配对。"""
    runs = [(m.start(), m.end()) for m in BACKTICK_RUN_RE.finditer(text)]
    chars = list(text)
    consumed = [False] * len(runs)
    for a in range(len(runs)):
        if consumed[a]:
            continue
        s1, e1 = runs[a]
        n = e1 - s1
        for b in range(a + 1, len(runs)):
            if consumed[b]:
                continue
            s2, e2 = runs[b]
            if e2 - s2 == n:
                for k in range(s1, e2):
                    if chars[k] != '\n':
                        chars[k] = ' '
                for c in range(a, b + 1):  # span 内部反引号一并消费，避免与外部孤悬反引号重新配对
                    if s1 <= runs[c][0] < e2:
                        consumed[c] = True
                break
    return ''.join(chars)


def _mask(text):
    """链接提取用掩码：围栏 + 行内代码都抹掉（代码里的不是可点击引用）。"""
    return _mask_inline_code(_mask_fences(text))


def _unescape(s):
    out = []
    i = 0
    while i < len(s):
        if s[i] == '\\' and i + 1 < len(s) and s[i + 1] in _PUNCT:
            out.append(s[i + 1])
            i += 2
        else:
            out.append(s[i])
            i += 1
    return ''.join(out)


def _slug(text):
    """GitHub 风格标题 slug：剥离行内代码定界符（保留内容）/链接/强调，去标点（保留 _-），小写，空白转连字符。"""
    text = re.sub(r'`([^`]*)`', r'\1', text)
    text = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', text)
    for _ in range(3):
        text = re.sub(r'\*+([^*]+)\*+', r'\1', text)
        text = re.sub(r'(?<!\w)__([^_]+)__(?!\w)', r'\1', text)
        text = re.sub(r'(?<!\w)_([^_]+)_(?!\w)', r'\1', text)
    text = text.strip().lower()
    out = []
    for ch in text:
        if ch in ' \t\n':
            out.append('-')
        elif ch in '_-':
            out.append(ch)
        elif unicodedata.category(ch)[0] in ('L', 'N', 'M'):
            out.append(ch)
    return ''.join(out)


def _heading_slugs(fenced):
    """按文档顺序生成 slug 集合（输入仅掩围栏、保留行内代码内容）；碰撞顺延 -1/-2。"""
    bases = []
    prev = ''
    for line in fenced.split('\n'):
        atx = ATX_RE.match(line)
        if atx:
            bases.append(_slug(atx.group(2)))
        elif SETEXT_RE.match(line) and prev.strip() and not ATX_RE.match(prev):
            bases.append(_slug(prev))
        prev = line
    used = set()
    for base in bases:
        cand, n = base, 0
        while cand in used:
            n += 1
            cand = f'{base}-{n}'
        used.add(cand)
    return used


def _scan_dest(text, pos):
    """从 '(' 后扫描链接目标：尖括号或任意深度平衡括号；可选 "..."/'...'/(...) 标题。返回 (dest, 合法)。"""
    n = len(text)
    while pos < n and text[pos] in ' \t':
        pos += 1
    if pos < n and text[pos] == '<':
        end = text.find('>', pos + 1)
        if end == -1 or '\n' in text[pos + 1:end]:
            return None, False
        dest = text[pos + 1:end]
        pos = end + 1
    else:
        start = pos
        depth = 0
        while pos < n:
            c = text[pos]
            if c == '\\' and pos + 1 < n:
                pos += 2
                continue
            if c == '(':
                depth += 1
            elif c == ')':
                if depth == 0:
                    break
                depth -= 1
            elif c in ' \t\n':
                break
            pos += 1
        dest = text[start:pos]
    while pos < n and text[pos] in ' \t\n':
        pos += 1
    if pos < n and text[pos] in '"\'(':
        close_q = ')' if text[pos] == '(' else text[pos]
        pos += 1
        while pos < n:
            c = text[pos]
            if c == '\\' and pos + 1 < n:
                pos += 2
                continue
            if c == close_q:
                break
            pos += 1
        if pos >= n:
            return None, False
        pos += 1
        while pos < n and text[pos] in ' \t\n':
            pos += 1
    if pos < n and text[pos] == ')':
        return _unescape(dest), True
    return None, False


def _link_target(raw):
    s = raw.strip()
    if not s:
        return None, None
    if s.startswith('<') and s.endswith('>'):
        s = s[1:-1]
    if not s or s.startswith('//') or SCHEME_RE.match(s):
        return None, None
    if s.startswith('#'):
        return None, unquote(s[1:])
    path, _, frag = s.partition('#')
    path = unquote(path.split('?', 1)[0])
    return (path or None), (unquote(frag) or None)


def _iter_links(masked):
    for m in LINK_START_RE.finditer(masked):
        dest, ok = _scan_dest(masked, m.end())
        if ok and dest:
            yield masked.count('\n', 0, m.start()) + 1, dest
    for lineno, line in enumerate(masked.split('\n'), 1):
        rm = REF_DEF_RE.match(line)
        if rm:
            yield lineno, rm.group(1)


def _exists(tree, path):
    return git('cat-file', '-e', f'{tree}:{path}', check=False).returncode == 0


def _read(tree, path):
    p = git('show', f'{tree}:{path}', check=False)
    return p.stdout if p.returncode == 0 else None


def check_doc_links(tree, paths):
    """识别 tree 中 paths（.md）的相对文件引用候选，返回问题列表。可独立复用于历史证明。"""
    problems = []
    slug_cache = {}
    for p in paths:
        if not p.endswith('.md'):
            continue
        text = _read(tree, p)
        if text is None:
            continue
        orig_lines = text.split('\n')
        masked = _mask(text)
        base_dir = os.path.dirname(p)
        for lineno, raw in _iter_links(masked):
            if lineno - 1 < len(orig_lines) and ALLOW in orig_lines[lineno - 1]:
                continue  # 行级白名单
            path, frag = _link_target(raw)
            if path is None and frag is None:
                continue
            dest = os.path.normpath(os.path.join(base_dir, path)).replace(os.sep, '/') if path else p
            if not _exists(tree, dest):
                problems.append(f'{p}:{lineno}: 相对链接目标不存在: {raw}')
                continue
            if frag and dest.endswith('.md'):
                if dest not in slug_cache:
                    slug_cache[dest] = _heading_slugs(_mask_fences(_read(tree, dest)))
                if frag not in slug_cache[dest]:
                    problems.append(f'{p}:{lineno}: 锚点不对应任何标题: {raw}')
    return problems


def check():
    problems = []
    for ctx in contexts(rule_input()):
        md = [p for p in files(ctx) if p.endswith('.md')]
        problems.extend(check_doc_links(ctx['tree'], md))
    return report('E-DOC-LINK', problems)


if __name__ == '__main__':
    sys.exit(guarded(check))