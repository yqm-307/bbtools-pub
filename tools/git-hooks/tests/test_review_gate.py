import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest

SOURCE = Path(__file__).resolve().parents[1]
CORE = SOURCE / "core"
sys.path.insert(0, str(CORE))
import review_gate
from runner import RuleFail


class ReviewGateTest(unittest.TestCase):
    def write_executable(self, path, payload):
        path.write_text(
            "#!/usr/bin/env python3\n"
            "import json\n"
            f"print(json.dumps({json.dumps(payload)}))\n"
        )
        path.chmod(0o755)

    def git(self, repo, *args):
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    def make_context(self, repo, base, head):
        return {
            "config": {"timeout_seconds": 30},
            "updates": [{
                "ref": "refs/heads/topic",
                "oid": head,
                "remote_ref": "refs/heads/topic",
                "old": base,
            }],
            "remote": "origin",
        }

    def test_pi_config_uses_resolved_url_and_env_key(self):
        config = review_gate.pi_models_config("review", "deepseek-flash", "https://review.invalid/v1")
        entry = config["providers"]["review"]
        self.assertEqual(entry["baseUrl"], "https://review.invalid/v1")
        self.assertEqual(entry["apiKey"], "$BBT_REVIEW_API_KEY")
        self.assertEqual(entry["models"][0]["id"], "deepseek-flash")

    def test_pi_command_is_read_only_and_session_backed(self):
        command = review_gate.build_pi_command(
            "pi", "review", "deepseek-flash", "medium",
            Path("/tmp/review-prompt.md"), Path("/tmp/review-session"),
        )
        self.assertIn("--session-dir", command)
        self.assertEqual(command[command.index("--tools") + 1], "read,grep,find,ls")
        self.assertIn("--system-prompt", command)
        self.assertIn("禁止 exec", command[command.index("--system-prompt") + 1])
        self.assertIn("相对路径", command[command.index("--system-prompt") + 1])
        self.assertNotIn("--no-session", command)
        self.assertNotIn("bash", command)
        self.assertNotIn("edit", command)
        self.assertNotIn("write", command)

    def test_review_rules_are_numbered_and_extensible(self):
        rules = review_gate.REVIEW_RULES.read_text(encoding="utf-8")
        rule_ids = re.findall(r"^### (R-\d{3}) ", rules, re.MULTILINE)

        self.assertGreaterEqual(len(rule_ids), 30)
        self.assertEqual(len(rule_ids), len(set(rule_ids)))
        self.assertIn("R-001", rule_ids)
        self.assertIn("R-703", rule_ids)
        self.assertIn("实现与声明分离", rules)
        self.assertIn("模板实现", rules)
        self.assertIn("struct 和 class", rules)
        self.assertIn("位置—条件—依据—影响—最小修法", rules)

    def test_lane_prompts_scope_the_rule_sections(self):
        lane = next(item for item in review_gate.REVIEW_LANES if item["id"] == "mechanical")
        rules = review_gate.rules_text(Path("/tmp/does-not-exist"), lane)
        prompt = review_gate.build_prompt(Path("/tmp/does-not-exist"), "base", "head", ["src/review.cc"], "diff", {}, lane)

        self.assertIn("### R-202 非模板实现与声明分离", rules)
        self.assertIn("### R-301 名称表达行为、单位和方向", rules)
        self.assertNotIn("### R-401 每个跨边界对象都有明确 owner", rules)
        self.assertNotIn("### R-601 错误只在改变结果的层处理", rules)
        self.assertIn("禁止调用 `exec`、`bash`、`sh`、shell", prompt)

    def test_document_changes_use_one_active_lane(self):
        self.assertEqual(
            [lane["id"] for lane in review_gate.active_review_lanes(["docs/review.md"], "diff")],
            ["mechanical"],
        )
        self.assertEqual(
            [lane["id"] for lane in review_gate.active_review_lanes(["src/review.cc"], "diff")],
            [lane["id"] for lane in review_gate.REVIEW_LANES],
        )
        self.assertEqual(
            [lane["id"] for lane in review_gate.active_review_lanes(["src/review.cc"], "x" * (review_gate.MECHANICAL_DIFF_LIMIT + 1))],
            ["contract", "lifecycle", "behavior"],
        )
        self.assertEqual(
            [lane["id"] for lane in review_gate.active_review_lanes(["tools/lint/lint.py"], "diff")],
            ["contract", "lifecycle", "behavior"],
        )

    def test_active_lanes_survive_single_lane_selection(self):
        original = review_gate.REVIEW_LANES
        review_gate.REVIEW_LANES = (original[1],)
        try:
            self.assertEqual(
                [lane["id"] for lane in review_gate.active_review_lanes(["tools/lint/lint.py"], "diff")],
                ["contract"],
            )
        finally:
            review_gate.REVIEW_LANES = original

    def test_mechanical_prompt_bounds_large_diff(self):
        lane = next(item for item in review_gate.REVIEW_LANES if item["id"] == "mechanical")
        prompt = review_gate.build_prompt(
            Path("/tmp/does-not-exist"),
            "base",
            "head",
            ["src/review.cc"],
            "x" * (review_gate.MECHANICAL_DIFF_LIMIT + 1),
            {},
            lane,
        )

        self.assertIn("省略完整 diff", prompt)
        self.assertNotIn("x" * (review_gate.MECHANICAL_DIFF_LIMIT + 1), prompt)

    def test_findings_reference_numbered_rules(self):
        review = {
            "schema_version": 1,
            "verdict": "fail",
            "findings": [{
                "rule_id": "R-205",
                "priority": "P1",
                "path": "include/request.hpp",
                "line": 10,
                "summary": "type role mismatch",
                "evidence": "state is publicly mutable",
            }],
            "checked": [],
            "not_checked": [],
            "verification_gaps": [],
        }
        review_gate.validate_review(review)

        review["findings"][0]["rule_id"] = "R-999"
        with self.assertRaises(review_gate.GateError):
            review_gate.validate_review(review)

    def test_non_blocking_findings_do_not_block(self):
        review = {
            "schema_version": 1,
            "verdict": "fail",
            "findings": [{
                "rule_id": "R-304",
                "priority": "P3",
                "path": "docs/review.md",
                "line": 10,
                "summary": "documentation consistency",
                "evidence": "two descriptions differ",
            }],
            "checked": ["changed files"],
            "not_checked": [],
            "verification_gaps": [],
        }
        self.assertEqual(
            review_gate.evaluate(review, {"status": "ok", "action": "continue"}),
            (True, "review has non-blocking P2/P3 finding(s)"),
        )

    def test_malformed_finding_location_is_rejected(self):
        review = {
            "schema_version": 1,
            "verdict": "fail",
            "findings": [{
                "rule_id": "R-304",
                "priority": "P3",
                "path": "/tmp/review.md",
                "line": "10",
                "summary": "bad location",
                "evidence": "invalid path and line",
            }],
            "checked": [],
            "not_checked": [],
            "verification_gaps": [],
        }
        with self.assertRaises(review_gate.GateError):
            review_gate.validate_review(review)

    def test_document_only_changes_skip_cpp_lint(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-docs-test-") as raw:
            report = review_gate.run_lint(Path(raw), ["docs/review.md"], 30)

        self.assertEqual(report["coverage"]["mode"], "not_applicable")
        self.assertEqual(report["findings"], [])

    def write_guarded_snapshot(self, root):
        (root / "guard.hpp").write_text("#if defined(FEATURE)\nint enabled;\n#endif\n", encoding="utf-8")
        (root / "weird.hpp").write_text("struct Weird { int x : 3; };\n", encoding="utf-8")

    def test_gate_lint_report_keeps_preprocessor_t000_evidence(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-lint-inputs-") as raw:
            root = Path(raw)
            self.write_guarded_snapshot(root)
            report = review_gate.run_lint(root, ["guard.hpp", "weird.hpp"], 30)

        self.assertEqual(report["coverage"]["mode"], "lexical_candidates_not_semantic_validation")
        self.assertEqual(report["coverage"]["partial_files"], ["guard.hpp", "weird.hpp"])
        coverage = {finding["file"]: finding["message"] for finding in report["findings"] if finding["rule"] == "T000"}
        self.assertIn("preprocessor", coverage["guard.hpp"])
        self.assertIn("unclassified member", coverage["weird.hpp"])

    def test_plain_lint_still_fails_incomplete_coverage(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-lint-inputs-") as raw:
            root = Path(raw)
            self.write_guarded_snapshot(root)
            command = [sys.executable, "-B", str(review_gate.LINT_ENTRY), "--root", str(root), "--format", "json"]
            plain = subprocess.run(command, capture_output=True, text=True, timeout=30)
            evidence = subprocess.run([*command, "--review-evidence"], capture_output=True, text=True, timeout=30)

        self.assertEqual(plain.returncode, 2)
        self.assertEqual(evidence.returncode, 0)
        self.assertEqual(json.loads(plain.stdout), json.loads(evidence.stdout))

    def test_gate_lint_rejects_failed_scan_inputs(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-lint-inputs-") as raw:
            root = Path(raw)
            (root / "good.cc").write_text("int good;\n", encoding="utf-8")
            with self.assertRaises(review_gate.GateError):
                review_gate.run_lint(root, ["missing.cc", "good.cc"], 30)
            invalid = root / "bad.cc"
            for data in (b"\xff\xfe\n", b"int broken() {\n"):
                with self.subTest(data=data):
                    invalid.write_bytes(data)
                    with self.assertRaises(review_gate.GateError):
                        review_gate.run_lint(root, ["bad.cc"], 30)
            invalid.unlink()
            invalid.symlink_to(root / "good.cc")
            with self.assertRaises(review_gate.GateError):
                review_gate.run_lint(root, ["bad.cc"], 30)
            invalid.unlink()
            (root / ".config").mkdir()
            (root / ".config/lint.toml").write_text("scan = [\n", encoding="utf-8")
            with self.assertRaises(review_gate.GateError):
                review_gate.run_lint(root, ["good.cc"], 30)

    def test_gate_lint_missing_rejects_only_non_deleted_cpp(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-lint-inputs-") as raw:
            root = Path(raw)
            (root / "good.cc").write_text("int good;\n", encoding="utf-8")
            report = review_gate.run_lint(root, ["good.cc", "removed.cc"], 30, deleted=["removed.cc"])

        self.assertEqual(report["coverage"]["mode"], "lexical_candidates_not_semantic_validation")
        self.assertEqual(report["changed_files"], ["good.cc", "removed.cc"])
        with tempfile.TemporaryDirectory(prefix="bbt-review-lint-inputs-") as raw:
            root = Path(raw)
            (root / "good.cc").write_text("int good;\n", encoding="utf-8")
            with self.assertRaises(review_gate.GateError):
                review_gate.run_lint(root, ["good.cc", "removed.cc"], 30)
            with self.assertRaises(review_gate.GateError):
                review_gate.run_lint(root, ["good.cc", "removed.cc"], 30, deleted=())

    def test_review_lanes_run_with_separate_profiles(self):
        calls = []
        original = review_gate.invoke_review_agent

        def fake_invoke(prompt, snapshot, timeout, *, model=None, thinking=None, session_name="review-gate"):
            calls.append((model, thinking, session_name, threading.current_thread().name))
            return {
                "schema_version": 1,
                "verdict": "pass",
                "findings": [],
                "checked": [session_name],
                "not_checked": [],
                "verification_gaps": [],
            }

        review_gate.invoke_review_agent = fake_invoke
        try:
            with tempfile.TemporaryDirectory(prefix="bbt-review-lanes-test-") as raw:
                lane_reviews = review_gate.run_lane_reviews(
                    Path(raw), "base", "head", ["change.cc"], "diff", {}, 30,
                )
        finally:
            review_gate.invoke_review_agent = original

        self.assertEqual(len(lane_reviews), 4)
        self.assertEqual(len(calls), 4)
        self.assertIn("low", {thinking for _, thinking, _, _ in calls})
        self.assertIn("high", {thinking for _, thinking, _, _ in calls})
        self.assertEqual(
            {session for _, _, session, _ in calls},
            {f"review-gate-{lane['id']}" for lane in review_gate.REVIEW_LANES},
        )
        self.assertGreaterEqual(len({thread for _, _, _, thread in calls}), 2)

    def test_fake_agent_and_jev_allow(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-gate-test-") as raw:
            root = Path(raw)
            repo = root / "repo"
            repo.mkdir()
            for args in (("init", "-q", "-b", "main"),
                         ("config", "user.name", "test"),
                         ("config", "user.email", "test@example.invalid")):
                subprocess.run(["git", *args], cwd=repo, check=True)
            (repo / "change.cc").write_text("int value() { return 1; }\n")
            (repo / "removed.cc").write_text("int removed() { return 1; }\n")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
            base = self.git(repo, "rev-parse", "HEAD")
            (repo / "change.cc").write_text("int value() { return 2; }\n")
            subprocess.run(["git", "rm", "-q", "removed.cc"], cwd=repo, check=True)
            subprocess.run(["git", "add", "change.cc"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "change"], cwd=repo, check=True)
            head = self.git(repo, "rev-parse", "HEAD")
            pi = root / "pi"
            jev = root / "jev"
            self.write_executable(pi, {
                "schema_version": 1,
                "verdict": "pass",
                "findings": [],
                "checked": ["diff"],
                "not_checked": [],
                "verification_gaps": [],
            })
            self.write_executable(jev, {"status": "ok", "action": "continue", "scores": {"quality": 0.9}})
            old_env = os.environ.copy()
            old_cwd = os.getcwd()
            os.environ.update({
                "BBT_REVIEW_PI": str(pi),
                "BBT_REVIEW_JEV": str(jev),
                "BBT_REVIEW_BASE_URL": "https://review.invalid/v1",
                "BBT_REVIEW_API_KEY": "test-key",
            })
            try:
                os.chdir(repo)
                self.assertEqual(review_gate.check(self.make_context(repo, base, head)), 0)
            finally:
                os.chdir(old_cwd)
                os.environ.clear()
                os.environ.update(old_env)

    def test_jev_retry_blocks(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-gate-test-") as raw:
            root = Path(raw)
            repo = root / "repo"
            repo.mkdir()
            for args in (("init", "-q", "-b", "main"),
                         ("config", "user.name", "test"),
                         ("config", "user.email", "test@example.invalid")):
                subprocess.run(["git", *args], cwd=repo, check=True)
            (repo / "change.cc").write_text("int value() { return 1; }\n")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
            base = self.git(repo, "rev-parse", "HEAD")
            (repo / "change.cc").write_text("int value() { return 2; }\n")
            subprocess.run(["git", "add", "change.cc"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "change"], cwd=repo, check=True)
            head = self.git(repo, "rev-parse", "HEAD")
            pi = root / "pi"
            jev = root / "jev"
            self.write_executable(pi, {
                "schema_version": 1,
                "verdict": "pass",
                "findings": [],
                "checked": ["diff"],
                "not_checked": [],
                "verification_gaps": [],
            })
            self.write_executable(jev, {"status": "ok", "action": "retry", "scores": {"quality": 0.2}})
            old_env = os.environ.copy()
            old_cwd = os.getcwd()
            os.environ.update({
                "BBT_REVIEW_PI": str(pi),
                "BBT_REVIEW_JEV": str(jev),
                "BBT_REVIEW_BASE_URL": "https://review.invalid/v1",
                "BBT_REVIEW_API_KEY": "test-key",
            })
            try:
                os.chdir(repo)
                with self.assertRaises(RuleFail):
                    review_gate.check(self.make_context(repo, base, head))
            finally:
                os.chdir(old_cwd)
                os.environ.clear()
                os.environ.update(old_env)


if __name__ == "__main__":
    unittest.main()
