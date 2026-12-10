#!/usr/bin/env python3
"""Read-only CMake target dependency (fan-in, fan-out, SCC) inspector.

Supports two explicit input sources (never mixes them silently):
1. ``--root DIR``: static parse of ``CMakeLists.txt`` and ``*.cmake`` files under ``DIR``.
   Does not evaluate ``if()``/``option()`` branches, macros/functions, or variables /
   generator expressions; dynamic tokens are recorded in ``unresolved_edges``.
2. ``--graphviz FILE``: parse a ``.dot`` file exported by
   ``cmake --graphviz=<file.dot>`` for a fixed build configuration.

Pure Python stdlib. Never invokes CMake or modifies the target repository.
"""

from __future__ import annotations

import argparse
from collections import defaultdict, deque
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import sys

SCHEMA_VERSION = 1

DEFAULT_EXCLUDES = (
    ".git/*",
    ".git",
    "build/*",
    "build",
    "build-*/*",
    "build-*",
    "third-party/*",
    "third-party",
    ".worktrees/*",
    ".worktrees",
    ".ci-work/*",
    ".ci-work",
    "out/*",
    "out",
)

VISIBILITY_KEYWORDS = frozenset({
    "PUBLIC",
    "PRIVATE",
    "INTERFACE",
    "LINK_PUBLIC",
    "LINK_PRIVATE",
    "LINK_INTERFACE_LIBRARIES",
})

TARGET_LINK_IGNORED_FLAGS = frozenset({
    "optimized",
    "debug",
    "general",
})

LIBRARY_TYPE_TOKENS = frozenset({
    "STATIC",
    "SHARED",
    "MODULE",
    "OBJECT",
    "INTERFACE",
    "UNKNOWN",
    "IMPORTED",
    "GLOBAL",
    "EXCLUDE_FROM_ALL",
})

DYNAMIC_TOKEN_RE = re.compile(r"\$\{[^}]*\}|\$<[^>]*>|\$ENV\{[^}]*\}|\$CACHE\{[^}]*\}")


def _is_excluded(rel_posix: str, excludes: tuple[str, ...]) -> bool:
    parts = rel_posix.split("/")
    for pattern in excludes:
        if fnmatchcase(rel_posix, pattern):
            return True
        if "/" not in pattern and any(fnmatchcase(part, pattern) for part in parts):
            return True
    return False


def _match_bracket_open(text: str, pos: int) -> int | None:
    """If text[pos:] starts a CMake bracket `[=*[`, return the count of `=`, else None."""
    if pos >= len(text) or text[pos] != "[":
        return None
    j = pos + 1
    while j < len(text) and text[j] == "=":
        j += 1
    if j < len(text) and text[j] == "[":
        return j - pos - 1
    return None


def parse_cmake_commands(text: str) -> list[tuple[str, int, list[str]]]:
    """Extract top-level CMake command invocations as ``(lower_name, line, args)``."""
    commands: list[tuple[str, int, list[str]]] = []
    n = len(text)
    i = 0
    line = 1

    def advance_to(new_i: int) -> None:
        nonlocal i, line
        line += text.count("\n", i, new_i)
        i = new_i

    while i < n:
        ch = text[i]
        if ch.isspace():
            if ch == "\n":
                line += 1
            i += 1
            continue
        if ch == "#":
            eq_count = _match_bracket_open(text, i + 1)
            if eq_count is not None:
                close_seq = "]" + ("=" * eq_count) + "]"
                end = text.find(close_seq, i + 3 + eq_count)
                advance_to(n if end == -1 else end + len(close_seq))
            else:
                end = text.find("\n", i)
                advance_to(n if end == -1 else end + 1)
            continue
        if ch.isalpha() or ch == "_":
            start = i
            start_line = line
            while i < n and (text[i].isalnum() or text[i] == "_"):
                i += 1
            name = text[start:i]
            while i < n and text[i] in " \t\r\n":
                if text[i] == "\n":
                    line += 1
                i += 1
            if i < n and text[i] == "(":
                i += 1
                args: list[str] = []
                depth = 1
                while i < n and depth > 0:
                    c = text[i]
                    if c.isspace():
                        if c == "\n":
                            line += 1
                        i += 1
                        continue
                    if c == "#":
                        eq_count = _match_bracket_open(text, i + 1)
                        if eq_count is not None:
                            close_seq = "]" + ("=" * eq_count) + "]"
                            end = text.find(close_seq, i + 3 + eq_count)
                            advance_to(n if end == -1 else end + len(close_seq))
                        else:
                            end = text.find("\n", i)
                            advance_to(n if end == -1 else end + 1)
                        continue
                    if c == "(":
                        depth += 1
                        args.append("(")
                        i += 1
                        continue
                    if c == ")":
                        depth -= 1
                        if depth > 0:
                            args.append(")")
                        i += 1
                        continue
                    if c == '"':
                        i += 1
                        buf: list[str] = []
                        while i < n and text[i] != '"':
                            if text[i] == "\\" and i + 1 < n:
                                nxt = text[i + 1]
                                if nxt == "\n":
                                    line += 1
                                else:
                                    buf.append(nxt)
                                i += 2
                            else:
                                if text[i] == "\n":
                                    line += 1
                                buf.append(text[i])
                                i += 1
                        if i < n and text[i] == '"':
                            i += 1
                        args.append("".join(buf))
                        continue
                    eq_count = _match_bracket_open(text, i)
                    if eq_count is not None:
                        content_start = i + 2 + eq_count
                        close_seq = "]" + ("=" * eq_count) + "]"
                        end = text.find(close_seq, content_start)
                        if end == -1:
                            args.append(text[content_start:])
                            advance_to(n)
                        else:
                            args.append(text[content_start:end])
                            advance_to(end + len(close_seq))
                        continue
                    # Unquoted argument
                    tok_start = i
                    while i < n and not text[i].isspace() and text[i] not in '()#"':
                        if text[i] == "\\" and i + 1 < n:
                            i += 2
                        else:
                            i += 1
                    args.append(text[tok_start:i])
                commands.append((name.lower(), start_line, args))
            continue
        i += 1
    return commands


def _is_dynamic_token(token: str) -> bool:
    return bool(DYNAMIC_TOKEN_RE.search(token)) or token.startswith("$")


def _extract_target_and_deps(args: list[str]) -> tuple[str | None, list[tuple[str, str]]]:
    """Parse ``target_link_libraries`` arguments into ``(target, [(visibility, dep)])``."""
    if not args:
        return None, []
    src = args[0]
    visibility = "PLAIN"
    deps: list[tuple[str, str]] = []
    for raw in args[1:]:
        if raw in ("(", ")"):
            continue
        if raw in VISIBILITY_KEYWORDS:
            visibility = raw
            continue
        if raw in TARGET_LINK_IGNORED_FLAGS:
            continue
        deps.append((visibility, raw))
    return src, deps


def _resolve_alias(name: str, aliases: dict[str, str]) -> str:
    seen: set[str] = set()
    cur = name
    while cur in aliases and cur not in seen:
        seen.add(cur)
        cur = aliases[cur]
    return cur


def _empty_graph(source: str, input_path: str) -> dict:
    return {
        "source": source,
        "input": input_path,
        "targets": {},       # canonical_name -> {kind, file, line, aliases}
        "aliases": {},       # alias -> canonical_name
        "edges": [],         # [{from, to, raw_to, visibility, file, line}]
        "unresolved_edges": [],
        "files_scanned": 0,
        "caveats": [],
    }


def load_from_cmake_root(root: Path, excludes: tuple[str, ...]) -> dict:
    if not root.is_dir():
        raise ValueError(f"--root does not exist or is not a directory: {root}")
    root_resolved = root.resolve()
    cmake_files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root_resolved, followlinks=False):
        dir_rel = Path(dirpath).relative_to(root_resolved).as_posix()
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            full_dir = Path(dirpath) / dname
            if full_dir.is_symlink():
                continue
            rel_dir = dname if dir_rel == "." else f"{dir_rel}/{dname}"
            if _is_excluded(rel_dir, excludes):
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            if fname != "CMakeLists.txt" and not fname.endswith(".cmake"):
                continue
            fpath = Path(dirpath) / fname
            if fpath.is_symlink() or not fpath.is_file():
                continue
            try:
                resolved_file = fpath.resolve()
                if not resolved_file.is_relative_to(root_resolved):
                    continue
            except OSError:
                continue
            rel = fpath.relative_to(root_resolved).as_posix()
            if _is_excluded(rel, excludes):
                continue
            cmake_files.append(fpath)
    cmake_files.sort(key=lambda p: p.relative_to(root_resolved).as_posix())

    if not cmake_files:
        raise ValueError(f"no CMakeLists.txt or *.cmake found under {root_resolved}")

    graph = _empty_graph("cmake-files", str(root_resolved))
    graph["files_scanned"] = len(cmake_files)
    graph["caveats"] = [
        "static CMakeLists.txt/*.cmake parse does not evaluate if()/option() branches, macros/functions, or variables",
        "symlinks are skipped; for an exact configured target graph, export cmake --graphviz=<file.dot> and pass --graphviz",
    ]

    raw_links: list[tuple[str, int, str, str, str]] = []
    aliases: dict[str, str] = {}

    for path in cmake_files:
        rel = path.relative_to(root_resolved).as_posix()
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise ValueError(f"failed to read {rel}: {exc}") from exc

        for cmd, line_no, args in parse_cmake_commands(text):
            if cmd == "add_library" and args:
                name = args[0]
                if not name or _is_dynamic_token(name):
                    graph["unresolved_edges"].append({
                        "file": rel,
                        "line": line_no,
                        "target": name or "<empty>",
                        "raw_token": name,
                        "reason": "empty_token" if not name else "dynamic_target_name",
                    })
                    continue
                if len(args) >= 3 and args[1] == "ALIAS":
                    alias_target = args[2]
                    if not alias_target or _is_dynamic_token(alias_target):
                        graph["unresolved_edges"].append({
                            "file": rel,
                            "line": line_no,
                            "target": name,
                            "raw_token": alias_target,
                            "reason": "empty_token" if not alias_target else "dynamic_alias_target",
                        })
                    else:
                        aliases[name] = alias_target
                    continue
                kind_tokens = [tok for tok in args[1:3] if tok in LIBRARY_TYPE_TOKENS]
                is_imported = "IMPORTED" in kind_tokens
                graph["targets"].setdefault(name, {
                    "kind": "imported_library" if is_imported else "library",
                    "file": rel,
                    "line": line_no,
                    "aliases": [],
                })
            elif cmd == "add_executable" and args:
                name = args[0]
                if not name or _is_dynamic_token(name):
                    graph["unresolved_edges"].append({
                        "file": rel,
                        "line": line_no,
                        "target": name or "<empty>",
                        "raw_token": name,
                        "reason": "empty_token" if not name else "dynamic_target_name",
                    })
                    continue
                if len(args) >= 3 and args[1] == "ALIAS":
                    alias_target = args[2]
                    if not alias_target or _is_dynamic_token(alias_target):
                        graph["unresolved_edges"].append({
                            "file": rel,
                            "line": line_no,
                            "target": name,
                            "raw_token": alias_target,
                            "reason": "empty_token" if not alias_target else "dynamic_alias_target",
                        })
                    else:
                        aliases[name] = alias_target
                    continue
                is_imported = any(tok == "IMPORTED" for tok in args[1:3])
                graph["targets"].setdefault(name, {
                    "kind": "imported_executable" if is_imported else "executable",
                    "file": rel,
                    "line": line_no,
                    "aliases": [],
                })
            elif cmd == "target_link_libraries" and args:
                src, deps = _extract_target_and_deps(args)
                if not src or _is_dynamic_token(src):
                    graph["unresolved_edges"].append({
                        "file": rel,
                        "line": line_no,
                        "target": src or "<empty>",
                        "raw_token": src or "",
                        "reason": "empty_token" if not src else "dynamic_source_target",
                    })
                    continue
                for vis, dep in deps:
                    if not dep:
                        graph["unresolved_edges"].append({
                            "file": rel,
                            "line": line_no,
                            "target": src,
                            "raw_token": "",
                            "reason": "empty_token",
                        })
                        continue
                    if _is_dynamic_token(dep):
                        reason = "generator_expression" if "$<" in dep else "cmake_variable"
                        graph["unresolved_edges"].append({
                            "file": rel,
                            "line": line_no,
                            "target": src,
                            "raw_token": dep,
                            "reason": reason,
                        })
                        continue
                    if dep.startswith("-"):
                        graph["unresolved_edges"].append({
                            "file": rel,
                            "line": line_no,
                            "target": src,
                            "raw_token": dep,
                            "reason": "linker_flag",
                        })
                        continue
                    raw_links.append((rel, line_no, src, vis, dep))

    # Resolve aliases to canonical names
    resolved_aliases: dict[str, str] = {}
    for alias, target in sorted(aliases.items()):
        canonical = _resolve_alias(target, aliases)
        resolved_aliases[alias] = canonical
        if canonical in graph["targets"] and alias not in graph["targets"][canonical]["aliases"]:
            graph["targets"][canonical]["aliases"].append(alias)
    graph["aliases"] = resolved_aliases

    for rel, line_no, src, vis, dep in raw_links:
        src_canonical = _resolve_alias(src, resolved_aliases)
        dep_canonical = _resolve_alias(dep, resolved_aliases)
        graph["edges"].append({
            "from": src_canonical,
            "to": dep_canonical,
            "raw_to": dep,
            "visibility": vis,
            "file": rel,
            "line": line_no,
        })
    return graph


DOT_NODE_RE = re.compile(r'^\s*(?:"([^"]+)"|([A-Za-z0-9_]+))\s*\[(.*)\]\s*;?\s*$')
DOT_EDGE_RE = re.compile(
    r'^\s*(?:"([^"]+)"|([A-Za-z0-9_]+))\s*->\s*(?:"([^"]+)"|([A-Za-z0-9_]+))(?:\s*\[(.*)\])?\s*;?\s*$'
)
DOT_LABEL_RE = re.compile(r'\blabel\s*=\s*"((?:[^"\\]|\\.)*)"')
DOT_STYLE_RE = re.compile(r'\bstyle\s*=\s*"?([A-Za-z0-9_-]+)"?')

DOT_STYLE_TO_VISIBILITY = {
    "solid": "PUBLIC",
    "dashed": "INTERFACE",
    "dotted": "PRIVATE",
}


def _strip_dot_line_comment(line: str) -> str:
    """Strip a trailing ``// ...`` comment outside double-quoted DOT strings."""
    in_quotes = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_quotes:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_quotes = False
            i += 1
        else:
            if ch == '"':
                in_quotes = True
                i += 1
            elif ch == "/" and i + 1 < n and line[i + 1] == "/":
                return line[:i]
            else:
                i += 1
    return line


def _count_unquoted_braces(line: str) -> tuple[int, int]:
    opens = 0
    closes = 0
    in_quotes = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_quotes:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_quotes = False
        else:
            if ch == '"':
                in_quotes = True
            elif ch == "{":
                opens += 1
            elif ch == "}":
                closes += 1
        i += 1
    return opens, closes


def load_from_graphviz(dot_path: Path) -> dict:
    if not dot_path.is_file():
        raise ValueError(f"--graphviz file does not exist: {dot_path}")
    resolved = dot_path.resolve()
    try:
        text = resolved.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ValueError(f"failed to read {resolved}: {exc}") from exc

    graph = _empty_graph("cmake-graphviz", str(resolved))
    graph["files_scanned"] = 1
    graph["caveats"] = [
        "derived from a fixed-configuration CMake --graphviz export",
        "edges reflect the exported CMake configuration only, not other option() combinations",
    ]

    node_labels: dict[str, str] = {}
    raw_edges: list[tuple[int, str, str, str]] = []
    saw_digraph = False
    legend_depth = 0
    pending_legend = False

    for line_no, raw_line in enumerate(text.splitlines(), 1):
        cleaned = _strip_dot_line_comment(raw_line)
        stripped = cleaned.strip()
        if not stripped or stripped.startswith("#"):
            continue

        if legend_depth > 0:
            opens, closes = _count_unquoted_braces(cleaned)
            legend_depth += opens - closes
            if legend_depth < 0:
                legend_depth = 0
            continue
        if pending_legend:
            opens, closes = _count_unquoted_braces(cleaned)
            if opens > 0:
                legend_depth = opens - closes
                pending_legend = False
            continue
        if re.match(r'^subgraph\s+"?clusterLegend"?\b', stripped):
            opens, closes = _count_unquoted_braces(cleaned)
            if opens > 0:
                legend_depth = max(0, opens - closes)
            else:
                pending_legend = True
            continue

        if stripped.startswith("digraph") or stripped.startswith("strict digraph"):
            saw_digraph = True
            continue
        edge_match = DOT_EDGE_RE.match(cleaned)
        if edge_match:
            src_q, src_u, dst_q, dst_u, attrs = edge_match.groups()
            src_id = src_q if src_q is not None else src_u
            dst_id = dst_q if dst_q is not None else dst_u
            vis = "PUBLIC"
            if attrs:
                style_match = DOT_STYLE_RE.search(attrs)
                if style_match:
                    vis = DOT_STYLE_TO_VISIBILITY.get(style_match.group(1).lower(), style_match.group(1).upper())
            raw_edges.append((line_no, src_id, dst_id, vis))
            continue
        node_match = DOT_NODE_RE.match(cleaned)
        if node_match:
            node_q, node_u, attrs = node_match.groups()
            node_id = node_q if node_q is not None else node_u
            if node_id.lower() in ("graph", "node", "edge"):
                continue
            label_match = DOT_LABEL_RE.search(attrs)
            if label_match:
                raw_label = label_match.group(1).replace("\\n", "\n")
                label_lines = [part.strip() for part in raw_label.splitlines() if part.strip()]
                label = label_lines[0] if label_lines else ""
                if not label:
                    graph["unresolved_edges"].append({
                        "file": resolved.name,
                        "line": line_no,
                        "target": node_id,
                        "raw_token": "",
                        "reason": "empty_graphviz_label",
                    })
                    continue
                node_labels[node_id] = label
                graph["targets"].setdefault(label, {
                    "kind": "graphviz_target",
                    "file": resolved.name,
                    "line": line_no,
                    "aliases": [],
                })

    if not saw_digraph and not node_labels and not raw_edges:
        raise ValueError(f"not a valid Graphviz digraph file: {resolved}")

    for line_no, src_id, dst_id, vis in raw_edges:
        src_name = node_labels.get(src_id)
        dst_name = node_labels.get(dst_id)
        if src_name is None or dst_name is None:
            graph["unresolved_edges"].append({
                "file": resolved.name,
                "line": line_no,
                "target": src_name or src_id,
                "raw_token": dst_name or dst_id,
                "reason": "undeclared_graphviz_node",
            })
            continue
        graph["edges"].append({
            "from": src_name,
            "to": dst_name,
            "raw_to": dst_name,
            "visibility": vis,
            "file": resolved.name,
            "line": line_no,
        })
    return graph


def _tarjan_sccs(nodes: list[str], adj: dict[str, set[str]]) -> list[list[str]]:
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    sys.setrecursionlimit(max(sys.getrecursionlimit(), len(nodes) * 4 + 1000))

    def strongconnect(v: str) -> None:
        nonlocal index_counter
        indices[v] = index_counter
        lowlink[v] = index_counter
        index_counter += 1
        stack.append(v)
        on_stack.add(v)

        for w in sorted(adj.get(v, ())):
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])

        if lowlink[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            comp.sort()
            if len(comp) >= 2 or (len(comp) == 1 and comp[0] in adj.get(comp[0], ())):
                sccs.append(comp)

    for node in sorted(nodes):
        if node not in indices:
            strongconnect(node)
    sccs.sort(key=lambda c: (-len(c), c[0]))
    return sccs


def _cycle_witness(members: list[str], adj: dict[str, set[str]]) -> list[str]:
    """Return a shortest directed cycle inside an SCC as ``[v0, v1, ..., v0]``."""
    member_set = set(members)
    start = members[0]
    if start in adj.get(start, ()):
        return [start, start]
    queue: deque[list[str]] = deque()
    visited: set[str] = set()
    for nxt in sorted(adj.get(start, ())):
        if nxt in member_set:
            if nxt == start:
                return [start, start]
            visited.add(nxt)
            queue.append([start, nxt])
    while queue:
        path = queue.popleft()
        tail = path[-1]
        for nxt in sorted(adj.get(tail, ())):
            if nxt not in member_set:
                continue
            if nxt == start:
                return path + [start]
            if nxt not in visited:
                visited.add(nxt)
                queue.append(path + [nxt])
    return members + [members[0]]


def _reachable(start: str, adj: dict[str, set[str]]) -> list[str]:
    visited: set[str] = set()
    queue: deque[str] = deque(sorted(adj.get(start, ())))
    while queue:
        cur = queue.popleft()
        if cur in visited or cur == start:
            continue
        visited.add(cur)
        for nxt in sorted(adj.get(cur, ())):
            if nxt not in visited and nxt != start:
                queue.append(nxt)
    return sorted(visited)


def analyze_graph(
    graph: dict,
    requested_targets: list[str],
    exclude_target_globs: tuple[str, ...] = (),
) -> dict:
    aliases = graph["aliases"]
    aliases_by_target: dict[str, list[str]] = defaultdict(list)
    for alias_name, canonical_name in aliases.items():
        aliases_by_target[canonical_name].append(alias_name)

    def _target_excluded(name: str) -> bool:
        candidates = [name, *aliases_by_target.get(name, ())]
        return any(fnmatchcase(cand, pat) for cand in candidates for pat in exclude_target_globs)

    defined_targets = {
        name for name, meta in graph["targets"].items()
        if not _target_excluded(name) and not meta["kind"].startswith("imported_")
    }

    adj_out: dict[str, set[str]] = defaultdict(set)
    adj_in: dict[str, set[str]] = defaultdict(set)
    edge_sites: dict[tuple[str, str], list[dict]] = defaultdict(list)

    all_nodes: set[str] = set(defined_targets)
    for edge in graph["edges"]:
        src, dst = edge["from"], edge["to"]
        if _target_excluded(src) or _target_excluded(dst):
            continue
        all_nodes.add(src)
        all_nodes.add(dst)
        adj_out[src].add(dst)
        adj_in[dst].add(src)
        edge_sites[(src, dst)].append({
            "file": edge["file"],
            "line": edge["line"],
            "visibility": edge["visibility"],
            "raw_to": edge["raw_to"],
        })

    # Compute SCCs over the directed dependency graph
    sccs_raw = _tarjan_sccs(sorted(all_nodes), adj_out)
    sccs: list[dict] = []
    for members in sccs_raw:
        witness = _cycle_witness(members, adj_out)
        witness_edges = []
        for u, v in zip(witness, witness[1:]):
            sites = edge_sites.get((u, v), [])
            witness_edges.append({
                "from": u,
                "to": v,
                "sites": sites,
            })
        sccs.append({
            "members": members,
            "size": len(members),
            "witness_cycle": witness,
            "witness_edges": witness_edges,
        })

    # Resolve requested targets
    resolved_requests: list[tuple[str, str]] = []
    for req in requested_targets:
        canonical = _resolve_alias(req, aliases)
        if _target_excluded(canonical) or any(fnmatchcase(req, pat) for pat in exclude_target_globs):
            raise ValueError(f"requested target is excluded by --exclude-target: {req}")
        if canonical not in all_nodes and canonical not in graph["targets"]:
            raise ValueError(f"target not found in graph: {req}")
        resolved_requests.append((req, canonical))

    def _target_summary(name: str) -> dict:
        direct_out = sorted(adj_out.get(name, ()))
        direct_in = sorted(adj_in.get(name, ()))
        trans_out = _reachable(name, adj_out)
        trans_in = _reachable(name, adj_in)
        meta = graph["targets"].get(name)
        return {
            "target": name,
            "defined": name in defined_targets,
            "kind": meta["kind"] if meta else "external_or_undeclared",
            "location": f"{meta['file']}:{meta['line']}" if meta else None,
            "aliases": list(meta["aliases"]) if meta else [],
            "fan_in": len(direct_in),
            "fan_out": len(direct_out),
            "direct_dependers": [
                {"target": dep, "sites": edge_sites[(dep, name)]}
                for dep in direct_in
            ],
            "direct_dependencies": [
                {
                    "target": dep,
                    "internal": dep in defined_targets,
                    "sites": edge_sites[(name, dep)],
                }
                for dep in direct_out
            ],
            "transitive_dependers": trans_in,
            "transitive_dependencies": trans_out,
        }

    if resolved_requests:
        target_reports = []
        for req, canonical in resolved_requests:
            item = _target_summary(canonical)
            item["requested_as"] = req
            target_reports.append(item)
    else:
        target_reports = [
            _target_summary(name)
            for name in sorted(
                defined_targets,
                key=lambda n: (-len(adj_in.get(n, ())), n),
            )
        ]

    return {
        "schema_version": SCHEMA_VERSION,
        "source": graph["source"],
        "input": graph["input"],
        "coverage": {
            "files_scanned": graph["files_scanned"],
            "defined_targets": len(defined_targets),
            "total_nodes": len(all_nodes),
            "direct_edges": sum(len(v) for v in adj_out.values()),
            "unresolved_edge_count": len(graph["unresolved_edges"]),
            "excluded_target_globs": list(exclude_target_globs),
            "caveats": list(graph["caveats"]),
        },
        "targets": target_reports,
        "sccs": sccs,
        "unresolved_edges": graph["unresolved_edges"],
    }


def format_text(report: dict) -> str:
    cov = report["coverage"]
    lines = [
        f"Source: {report['source']} ({report['input']})",
        (
            f"Coverage: files={cov['files_scanned']}, defined_targets={cov['defined_targets']}, "
            f"direct_edges={cov['direct_edges']}, unresolved_edges={cov['unresolved_edge_count']}"
        ),
    ]
    for caveat in cov["caveats"]:
        lines.append(f"Caveat: {caveat}")
    lines.append("")
    for item in report["targets"]:
        alias_note = f" (aliases: {', '.join(item['aliases'])})" if item["aliases"] else ""
        lines.append(
            f"Target: {item['target']}{alias_note} "
            f"[fan_in={item['fan_in']}, fan_out={item['fan_out']}]"
        )
        if item["location"]:
            lines.append(f"  defined: {item['location']}")
        if item["direct_dependers"]:
            dep_str = ", ".join(d["target"] for d in item["direct_dependers"])
            lines.append(f"  direct_dependers ({item['fan_in']}): {dep_str}")
        else:
            lines.append("  direct_dependers (0): <none>")
        if item["direct_dependencies"]:
            out_str = ", ".join(
                f"{d['target']}{'' if d['internal'] else ' [ext]'}"
                for d in item["direct_dependencies"]
            )
            lines.append(f"  direct_dependencies ({item['fan_out']}): {out_str}")
        else:
            lines.append("  direct_dependencies (0): <none>")
        if item["transitive_dependers"]:
            lines.append(
                f"  transitive_dependers ({len(item['transitive_dependers'])}): "
                + ", ".join(item["transitive_dependers"])
            )
        if item["transitive_dependencies"]:
            lines.append(
                f"  transitive_dependencies ({len(item['transitive_dependencies'])}): "
                + ", ".join(item["transitive_dependencies"])
            )
    lines.append("")
    if report["sccs"]:
        lines.append(f"Dependency Cycles / SCCs ({len(report['sccs'])}):")
        for scc in report["sccs"]:
            lines.append(f"  - members ({scc['size']}): {', '.join(scc['members'])}")
            lines.append(f"    witness: {' -> '.join(scc['witness_cycle'])}")
    else:
        lines.append("Dependency Cycles / SCCs (0): none detected in observed edges")

    if report["unresolved_edges"]:
        lines.append("")
        lines.append(f"Unresolved Edges ({len(report['unresolved_edges'])}):")
        for edge in report["unresolved_edges"][:20]:
            lines.append(
                f"  - {edge['file']}:{edge['line']} {edge['target']} -> {edge['raw_token']} "
                f"({edge['reason']})"
            )
        if len(report["unresolved_edges"]) > 20:
            lines.append(f"  ... ({len(report['unresolved_edges']) - 20} more)")
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Read-only CMake target fan-in, fan-out, and dependency cycle (SCC) inspector."
    )
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument(
        "--root",
        type=Path,
        help="Repository root for static CMakeLists.txt and *.cmake parsing",
    )
    src.add_argument("--graphviz", type=Path, help="CMake --graphviz .dot export file")
    ap.add_argument(
        "--target",
        action="append",
        default=[],
        help="Target name or alias to inspect (repeatable; default lists all defined targets)",
    )
    ap.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Additional relative path globs to exclude when scanning --root (repeatable)",
    )
    ap.add_argument(
        "--exclude-target",
        action="append",
        default=[],
        help="Target name globs to omit from graph analysis, e.g. '*_header_selfcheck' (repeatable)",
    )
    ap.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text)",
    )
    ap.add_argument(
        "--fail-on-cycle",
        action="store_true",
        help="Exit 1 if any dependency cycle (SCC) is detected (default exits 0)",
    )
    ap.add_argument("-o", "--output", type=Path, help="Write report to file instead of stdout")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.root is not None:
            excludes = DEFAULT_EXCLUDES + tuple(args.exclude)
            graph = load_from_cmake_root(args.root, excludes)
        else:
            graph = load_from_graphviz(args.graphviz)
        report = analyze_graph(
            graph,
            requested_targets=args.target,
            exclude_target_globs=tuple(args.exclude_target),
        )
    except ValueError as exc:
        print(f"cmake_deps: {exc}", file=sys.stderr)
        return 2

    rendered = (
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.format == "json"
        else format_text(report)
    )
    if args.output is not None:
        try:
            args.output.write_text(rendered, encoding="utf-8")
        except OSError as exc:
            print(f"cmake_deps: failed to write {args.output}: {exc}", file=sys.stderr)
            return 2
    else:
        sys.stdout.write(rendered)

    if args.fail_on_cycle and report["sccs"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
