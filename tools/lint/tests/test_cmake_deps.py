"""Unit tests for tools/lint/cmake_deps.py (fan-in, fan-out, SCC, unresolved edges)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "cmake_deps.py"


def run_tool(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(TOOL), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class CMakeDepsTests(unittest.TestCase):
    def test_static_parse_aliases_direct_and_transitive_fan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cmake").mkdir()
            (root / "cmake" / "Common.cmake").write_text(
                "#[[ block comment with add_library(fake_lib STATIC x.cc) ]]\n"
                "add_library(demo_common STATIC common.cc)\n"
                "add_library(demo::common ALIAS demo_common)\n",
                encoding="utf-8",
            )
            (root / "CMakeLists.txt").write_text(
                "add_library(demo_net STATIC net.cc)\n"
                "add_library(demo::net ALIAS demo_net)\n"
                "target_link_libraries(demo_net PUBLIC demo::common PRIVATE Threads::Threads)\n"
                "\n"
                "add_library(demo_http STATIC http.cc)\n"
                "add_library(demo::http ALIAS demo_http)\n"
                "target_link_libraries(demo_http PUBLIC demo::net)\n"
                "\n"
                "add_library(demo_rpc STATIC rpc.cc)\n"
                "target_link_libraries(demo_rpc PRIVATE demo::net)\n"
                "\n"
                "add_executable(demo_app app.cc)\n"
                "target_link_libraries(demo_app PRIVATE demo::http)\n"
                "\n"
                "add_library(demo_net_header_selfcheck STATIC check.cc)\n"
                "target_link_libraries(demo_net_header_selfcheck PRIVATE demo::net)\n",
                encoding="utf-8",
            )

            proc = run_tool(
                "--root", str(root),
                "--target", "demo::net",
                "--exclude-target", "*_header_selfcheck",
                "--format", "json",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["schema_version"], 1)
            self.assertEqual(data["source"], "cmake-files")
            self.assertEqual(data["sccs"], [])
            self.assertEqual(len(data["targets"]), 1)

            net = data["targets"][0]
            self.assertEqual(net["target"], "demo_net")
            self.assertEqual(net["requested_as"], "demo::net")
            self.assertEqual(net["aliases"], ["demo::net"])
            self.assertEqual(net["fan_in"], 2)
            self.assertEqual([d["target"] for d in net["direct_dependers"]], ["demo_http", "demo_rpc"])
            self.assertEqual(net["transitive_dependers"], ["demo_app", "demo_http", "demo_rpc"])
            self.assertEqual(net["fan_out"], 2)
            deps = {d["target"]: d["internal"] for d in net["direct_dependencies"]}
            self.assertEqual(deps, {"demo_common": True, "Threads::Threads": False})

    def test_scc_cycle_detection_and_witness(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CMakeLists.txt").write_text(
                "add_library(mod_a STATIC a.cc)\n"
                "add_library(mod_b STATIC b.cc)\n"
                "add_library(mod_c STATIC c.cc)\n"
                "add_library(mod_leaf STATIC leaf.cc)\n"
                "target_link_libraries(mod_a PUBLIC mod_b)\n"
                "target_link_libraries(mod_b PUBLIC mod_c)\n"
                "target_link_libraries(mod_c PRIVATE mod_a mod_leaf)\n",
                encoding="utf-8",
            )

            proc_default = run_tool("--root", str(root), "--format", "json")
            self.assertEqual(proc_default.returncode, 0, proc_default.stderr)
            data = json.loads(proc_default.stdout)
            self.assertEqual(len(data["sccs"]), 1)
            scc = data["sccs"][0]
            self.assertEqual(scc["members"], ["mod_a", "mod_b", "mod_c"])
            witness = scc["witness_cycle"]
            self.assertEqual(witness[0], witness[-1])
            self.assertEqual(set(witness), {"mod_a", "mod_b", "mod_c"})
            self.assertEqual(len(scc["witness_edges"]), len(witness) - 1)
            for edge in scc["witness_edges"]:
                self.assertTrue(edge["sites"], f"missing edge site for {edge}")

            proc_fail = run_tool("--root", str(root), "--fail-on-cycle", "--format", "text")
            self.assertEqual(proc_fail.returncode, 1)
            self.assertIn("Dependency Cycles / SCCs (1):", proc_fail.stdout)
            self.assertIn("witness:", proc_fail.stdout)

    def test_unresolved_dynamic_tokens_and_linker_flags_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CMakeLists.txt").write_text(
                "add_library(mod_x STATIC x.cc)\n"
                "add_library(mod_y STATIC y.cc)\n"
                "target_link_libraries(mod_x\n"
                "  PUBLIC mod_y ${EXTRA_LIB} $<LINK_ONLY:secret_dep>\n"
                "  PRIVATE -lpthread)\n",
                encoding="utf-8",
            )
            proc = run_tool("--root", str(root), "--target", "mod_x", "--format", "json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["targets"][0]["fan_out"], 1)
            self.assertEqual(data["targets"][0]["direct_dependencies"][0]["target"], "mod_y")

            reasons = {e["raw_token"]: e["reason"] for e in data["unresolved_edges"]}
            self.assertEqual(reasons["${EXTRA_LIB}"], "cmake_variable")
            self.assertEqual(reasons["$<LINK_ONLY:secret_dep>"], "generator_expression")
            self.assertEqual(reasons["-lpthread"], "linker_flag")
            self.assertEqual(data["coverage"]["unresolved_edge_count"], 3)

    def test_graphviz_mode_parses_edges_cycle_and_undeclared_nodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            dot = Path(tmp) / "graph.dot"
            dot.write_text(
                'digraph "demo" {\n'
                '  node [ fontsize = "12" ];\n'
                '  "node0" [ label = "app_bin", shape = egg ];\n'
                '  "node1" [ label = "core_lib", shape = polygon ];\n'
                '  "node2" [ label = "proto_lib\\n(STATIC)", shape = polygon ];\n'
                '  "node0" -> "node1" [ style = dotted ];\n'
                '  "node1" -> "node2" [ style = solid ];\n'
                '  "node2" -> "node1" [ style = dashed ];\n'
                '  "node0" -> "node_missing" [ style = solid ];\n'
                '}\n',
                encoding="utf-8",
            )
            out_file = Path(tmp) / "out.json"
            proc = run_tool("--graphviz", str(dot), "--target", "core_lib", "--format", "json", "-o", str(out_file))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(data["source"], "cmake-graphviz")
            core = data["targets"][0]
            self.assertEqual(core["fan_in"], 2)
            self.assertEqual([d["target"] for d in core["direct_dependers"]], ["app_bin", "proto_lib"])
            self.assertEqual(core["direct_dependencies"][0]["target"], "proto_lib")
            self.assertEqual(core["direct_dependencies"][0]["sites"][0]["visibility"], "PUBLIC")
            self.assertEqual(len(data["sccs"]), 1)
            self.assertEqual(data["sccs"][0]["members"], ["core_lib", "proto_lib"])
            self.assertEqual(len(data["unresolved_edges"]), 1)
            self.assertEqual(data["unresolved_edges"][0]["reason"], "undeclared_graphviz_node")

    def test_error_exit_codes_for_missing_inputs_and_unknown_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty_dir = Path(tmp) / "empty"
            empty_dir.mkdir()
            self.assertEqual(run_tool("--root", str(empty_dir)).returncode, 2)
            self.assertEqual(run_tool("--root", str(Path(tmp) / "nope")).returncode, 2)

            bad_dot = Path(tmp) / "bad.dot"
            bad_dot.write_text("not a dot file\n", encoding="utf-8")
            self.assertEqual(run_tool("--graphviz", str(bad_dot)).returncode, 2)

            valid_dir = Path(tmp) / "valid"
            valid_dir.mkdir()
            (valid_dir / "CMakeLists.txt").write_text("add_library(only_one STATIC a.cc)\n", encoding="utf-8")
            proc = run_tool("--root", str(valid_dir), "--target", "missing_target")
            self.assertEqual(proc.returncode, 2)
            self.assertIn("target not found", proc.stderr)

            proc_excl = run_tool("--root", str(valid_dir), "--target", "only_one", "--exclude-target", "only_*")
            self.assertEqual(proc_excl.returncode, 2)
            self.assertIn("excluded", proc_excl.stderr)

    def test_graphviz_real_cmake_legend_trailing_comments_and_empty_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            dot = Path(tmp) / "real_cmake.dot"
            dot.write_text(
                'digraph "bbtools" {\n'
                'node [\n'
                '  fontsize = "12"\n'
                '];\n'
                'subgraph clusterLegend {\n'
                '  label = "Legend";\n'
                '  "legendNode0" [ label = "Executable", shape = egg ];\n'
                '  "legendNode1" [ label = "Static Library", shape = octagon ];\n'
                '  "legendNode0" -> "legendNode1" [ style = solid ];\n'
                '}\n'
                '    "node0" [ label = "app", shape = egg ];\n'
                '    "node1" [ label = "core", shape = octagon ];\n'
                '    "node2" [ label = "", shape = octagon ];\n'
                '    "node0" -> "node1" [ style = dotted ] // app -> core\n'
                '}\n',
                encoding="utf-8",
            )
            proc = run_tool("--graphviz", str(dot), "--format", "json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            names = {t["target"] for t in data["targets"]}
            self.assertEqual(names, {"app", "core"})
            core = next(t for t in data["targets"] if t["target"] == "core")
            self.assertEqual(core["fan_in"], 1)
            self.assertEqual([d["target"] for d in core["direct_dependers"]], ["app"])
            self.assertEqual(core["direct_dependers"][0]["sites"][0]["visibility"], "PRIVATE")
            self.assertEqual(len(data["unresolved_edges"]), 1)
            self.assertEqual(data["unresolved_edges"][0]["reason"], "empty_graphviz_label")

    def test_case_sensitive_keywords_empty_quoted_arg_self_loop_and_multi_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CMakeLists.txt").write_text(
                "add_library(interface STATIC i.cc)\n"
                "add_library(public STATIC p.cc)\n"
                "add_library(app STATIC a.cc)\n"
                "target_link_libraries(app PRIVATE interface debug public \"\")\n"
                "target_link_libraries(app PUBLIC app)\n",
                encoding="utf-8",
            )
            proc = run_tool("--root", str(root), "--target", "app", "--format", "json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            app = data["targets"][0]
            deps = {d["target"] for d in app["direct_dependencies"]}
            self.assertEqual(deps, {"interface", "public", "app"})
            self.assertEqual(len(data["sccs"]), 1)
            self.assertEqual(data["sccs"][0]["members"], ["app"])
            self.assertEqual(data["sccs"][0]["witness_cycle"], ["app", "app"])
            self.assertEqual(len(data["unresolved_edges"]), 1)
            self.assertEqual(data["unresolved_edges"][0]["reason"], "empty_token")

            proc_txt = run_tool("--root", str(root), "--target", "app", "--format", "text")
            self.assertEqual(proc_txt.returncode, 0, proc_txt.stderr)
            self.assertIn("transitive_dependencies", proc_txt.stdout)

    def test_symlinks_are_skipped_without_reading_outside_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside.cmake"
            outside.write_text("add_library(leaked_target STATIC x.cc)\n", encoding="utf-8")
            root = base / "repo"
            root.mkdir()
            (root / "CMakeLists.txt").write_text("add_library(safe_lib STATIC s.cc)\n", encoding="utf-8")
            (root / "leak.cmake").symlink_to(outside)
            (root / "dup.cmake").symlink_to(root / "CMakeLists.txt")

            proc = run_tool("--root", str(root), "--format", "json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["coverage"]["files_scanned"], 1)
            names = {t["target"] for t in data["targets"]}
            self.assertEqual(names, {"safe_lib"})


if __name__ == "__main__":
    unittest.main()
