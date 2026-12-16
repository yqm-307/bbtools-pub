"""Unit and integration tests for tools/lint/gen_co_change.py."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from _support import GitCase, config_text

GEN_TOOL = Path(__file__).resolve().parents[1] / "gen_co_change.py"


class GenCoChangeTests(GitCase):
    def _run_gen(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        run_env = self.env if env is None else env
        return subprocess.run(
            [sys.executable, "-B", str(GEN_TOOL), *args],
            capture_output=True,
            text=True,
            env=run_env,
            check=False,
        )

    def _commit_files(self, mapping: dict[str, str], msg: str) -> None:
        for rel, content in mapping.items():
            self.put(rel, content, root=self.repo)
            self.git("add", rel)
        self.git("commit", "-qm", msg)

    def test_git_backend_computes_pairs_filters_mega_commit_pure_rename_and_deleted(self):
        # 5 co-changed commits of a.cc + b.cc
        for i in range(5):
            self._commit_files(
                {"a.cc": f"// a {i}\n", "b.cc": f"// b {i}\n"},
                f"pair {i}",
            )
        # 1 solo commit on b.cc
        self._commit_files({"b.cc": "// b solo\n"}, "solo b")

        # Mega-commit touching 6 files (> max_files_per_commit=4): must be skipped
        for i in range(5):
            self._commit_files(
                {f"bulk_{j}.cc": f"// bulk {i} {j}\n" for j in range(6)},
                f"mega {i}",
            )

        # Non-vacuous R100 test: bounce the SAME destination filename back and forth 5 times
        # alongside a.cc. Without R100 filtering, move_target.cc would have 5 revs & 5 shared
        # commits with a.cc (exceeding min_revs=5 and min_shared=4).
        payload = "// identical pure-rename payload\n" * 10
        self._commit_files({"move_tmp.cc": payload}, "seed move")
        for i in range(5):
            self.git("mv", "move_tmp.cc", "move_target.cc")
            self.put("a.cc", f"// a during pure rename {i}\n", root=self.repo)
            self.git("add", "a.cc")
            self.git("commit", "-qm", f"pure rename to target {i}")
            if i < 4:
                self.git("mv", "move_target.cc", "move_tmp.cc")
                self.git("commit", "-qm", f"pure rename back {i}")

        # Deleted file that co-changed 5 times with c.cc before deletion
        for i in range(5):
            self._commit_files(
                {"c.cc": f"// c {i}\n", "gone.cc": f"// gone {i}\n"},
                f"gone pair {i}",
            )
        self.git("rm", "-q", "gone.cc")
        self.git("commit", "-qm", "remove gone")

        out_path = self.repo / ".config" / "co-change.json"
        proc = self._run_gen(
            "--repo", str(self.repo),
            "--backend", "git",
            "--min-shared", "4",
            "--min-revs", "5",
            "--max-files-per-commit", "4",
            "-o", str(out_path),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], 1)
        pairs = {(p["a"], p["b"]): p for p in data["pairs"]}

        self.assertIn(("a.cc", "b.cc"), pairs)
        ab = pairs[("a.cc", "b.cc")]
        self.assertEqual(ab["shared"], 5)
        # a.cc had 5 + 5 = 10 revs, b.cc had 6 revs -> 2*5/(10+6) = 0.625
        self.assertAlmostEqual(ab["degree"], round(10 / 16, 4), places=4)

        self.assertFalse(any("bulk_" in k[0] or "bulk_" in k[1] for k in pairs))
        self.assertNotIn(("a.cc", "move_target.cc"), pairs)
        self.assertNotIn(("c.cc", "gone.cc"), pairs)

        # --include-deleted surfaces the deleted partner
        out_inc = self.repo / ".config" / "co-change-inc.json"
        proc_inc = self._run_gen(
            "--repo", str(self.repo),
            "--backend", "git",
            "--min-shared", "4",
            "--min-revs", "5",
            "--max-files-per-commit", "4",
            "--include-deleted",
            "-o", str(out_inc),
        )
        self.assertEqual(proc_inc.returncode, 0, proc_inc.stderr)
        inc_pairs = {(p["a"], p["b"]) for p in json.loads(out_inc.read_text(encoding="utf-8"))["pairs"]}
        self.assertIn(("c.cc", "gone.cc"), inc_pairs)

    def test_subdir_repo_spaces_unicode_modified_rename_merges_and_env_isolation(self):
        # Files with spaces and non-ASCII UTF-8 names inside a subdirectory
        f1 = "sub dir/模块 a.cc"
        f2 = "sub dir/模块 b.cc"
        for i in range(4):
            self._commit_files({f1: f"// a {i}\n", f2: f"// b {i}\n"}, f"utf8 pair {i}")

        # Modified rename (R<100): rename tmp -> f1 while editing content alongside f2
        self._commit_files({"sub dir/old_mod.cc": "// base\n" * 6}, "seed mod rename")
        self.git("rm", "-q", f1)
        self.git("mv", "sub dir/old_mod.cc", f1)
        self.put(f1, "// base\n" * 5 + "// modified during rename\n", root=self.repo)
        self.put(f2, "// b modified with rename\n", root=self.repo)
        self.git("add", f1, f2)
        self.git("commit", "-qm", "modified rename")

        # Merge commit must be skipped (create side branch touching m1/m2, merge)
        base_branch = self.git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        self.git("checkout", "-qb", "side")
        self._commit_files({"m1.cc": "// m1\n"}, "side m1")
        self.git("checkout", "-q", base_branch)
        self._commit_files({"m2.cc": "// m2\n"}, "main m2")
        self.git("merge", "--no-ff", "-qm", "merge side", "side")

        # Pass --repo pointing to subdirectory AND poison GIT_DIR to verify env isolation
        out_path = self.repo / ".config" / "subdir.json"
        poisoned_env = {**self.env, "GIT_DIR": "/nonexistent/poisoned.git"}
        proc = self._run_gen(
            "--repo", str(self.repo / "sub dir"),
            "--backend", "git",
            "--min-shared", "4",
            "--min-revs", "4",
            "--top", "1",
            "-o", str(out_path),
            env=poisoned_env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(len(data["pairs"]), 1)
        pair = data["pairs"][0]
        self.assertEqual((pair["a"], pair["b"]), (f1, f2))
        self.assertEqual(pair["shared"], 5)

        # --max-commits restricts history window
        out_win = self.repo / ".config" / "win.json"
        proc_win = self._run_gen(
            "--repo", str(self.repo),
            "--backend", "git",
            "--min-shared", "4",
            "--min-revs", "4",
            "--max-commits", "2",
            "-o", str(out_win),
        )
        self.assertEqual(proc_win.returncode, 0, proc_win.stderr)
        self.assertEqual(json.loads(out_win.read_text(encoding="utf-8"))["pairs"], [])

    def test_generated_export_consumed_by_co_change_hook_rule(self):
        for i in range(5):
            self._commit_files(
                {"alpha.cc": f"// a {i}\n", "beta.cc": f"// b {i}\n"},
                f"pair {i}",
            )
        out_path = self.repo / ".config" / "co-change.json"
        proc = self._run_gen(
            "--repo", str(self.repo),
            "--backend", "git",
            "--min-shared", "4",
            "--min-revs", "5",
            "-o", str(out_path),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

        self.git("config", "core.hooksPath", str(self.tools / "git-hooks" / "hooks"))
        self.put(
            ".config/lint.toml",
            config_text(scan=(), commit=("co-change",), push=()),
            root=self.repo,
        )
        self.git("add", ".config/lint.toml", ".config/co-change.json")
        self.git("commit", "-qm", "enable co-change")

        self.put("alpha.cc", "// solo edit\n", root=self.repo)
        self.git("add", "alpha.cc")
        commit_proc = self.run_cmd("git", "commit", "-qm", "touch alpha only", cwd=self.repo)
        self.assertEqual(commit_proc.returncode, 0, commit_proc.stderr)
        self.assertIn("WARN co-change", commit_proc.stderr)
        self.assertIn("beta.cc", commit_proc.stderr)

    def test_auto_fallback_and_gitfault_backend_selection(self):
        for i in range(5):
            self._commit_files(
                {"x.cc": f"// x {i}\n", "y.cc": f"// y {i}\n"},
                f"xy {i}",
            )
        git_bin = shutil.which("git")
        self.assertIsNotNone(git_bin)
        with tempfile.TemporaryDirectory() as fake_bin:
            fake_bin_path = Path(fake_bin)
            (fake_bin_path / "git").symlink_to(git_bin)
            isolated_env = {**self.env, "PATH": fake_bin}

            out_auto = fake_bin_path / "auto.json"
            p_auto = self._run_gen(
                "--repo", str(self.repo),
                "--backend", "auto",
                "--min-shared", "4",
                "--min-revs", "5",
                "-o", str(out_auto),
                env=isolated_env,
            )
            self.assertEqual(p_auto.returncode, 0, p_auto.stderr)
            self.assertIn("(git)", p_auto.stdout)
            self.assertEqual(len(json.loads(out_auto.read_text(encoding="utf-8"))["pairs"]), 1)

            p_missing = self._run_gen(
                "--repo", str(self.repo),
                "--backend", "gitfault",
                "-o", str(fake_bin_path / "fail.json"),
                env=isolated_env,
            )
            self.assertEqual(p_missing.returncode, 1)
            self.assertIn("gitfault not found", p_missing.stderr)

            stub = fake_bin_path / "gitfault"
            stub.write_text(
                f"#!{sys.executable}\n"
                "import json\n"
                "print(json.dumps([{'a': 'x.cc', 'b': 'y.cc', 'shared': 9, 'degree': 0.9, 'extra': 1}]))\n",
                encoding="utf-8",
            )
            stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
            out_gf = fake_bin_path / "gf.json"
            p_gf = self._run_gen(
                "--repo", str(self.repo),
                "--backend", "auto",
                "-o", str(out_gf),
                env=isolated_env,
            )
            self.assertEqual(p_gf.returncode, 0, p_gf.stderr)
            self.assertIn("(gitfault)", p_gf.stdout)
            gf_data = json.loads(out_gf.read_text(encoding="utf-8"))
            self.assertEqual(gf_data, {
                "schema_version": 1,
                "pairs": [{"a": "x.cc", "b": "y.cc", "shared": 9, "degree": 0.9}],
            })

            # Malformed gitfault output fails cleanly without traceback
            stub.write_text(f"#!{sys.executable}\nprint('not-json')\n", encoding="utf-8")
            p_bad = self._run_gen(
                "--repo", str(self.repo),
                "--backend", "gitfault",
                "-o", str(fake_bin_path / "bad.json"),
                env=isolated_env,
            )
            self.assertEqual(p_bad.returncode, 1)
            self.assertIn("malformed JSON", p_bad.stderr)

    def test_empty_repo_non_git_dir_and_invalid_thresholds(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            non_git = tmp_path / "plain"
            non_git.mkdir()
            self.assertEqual(self._run_gen("--repo", str(non_git), "--backend", "git").returncode, 1)

            empty_git = tmp_path / "empty_git"
            empty_git.mkdir()
            subprocess.run(["git", "init", "-q", str(empty_git)], env=self.env, check=True)
            self.assertEqual(self._run_gen("--repo", str(empty_git), "--backend", "git").returncode, 1)

        self.assertEqual(self._run_gen("--repo", str(self.repo), "--min-shared", "0").returncode, 2)
        self.assertEqual(self._run_gen("--repo", str(self.repo), "--top", "0").returncode, 2)


if __name__ == "__main__":
    unittest.main()
