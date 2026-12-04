import contextlib
import io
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

CAPTURING_PI = (
    "#!/usr/bin/env python3\n"
    "import json, os, shutil, sys\n"
    "args = sys.argv\n"
    "name = args[args.index('--name') + 1] if '--name' in args else ''\n"
    "capture = os.environ.get('BBT_REVIEW_CAPTURE', '')\n"
    "if capture and name:\n"
    "    for arg in args:\n"
    "        if arg.startswith('@'):\n"
    "            shutil.copyfile(arg[1:], os.path.join(capture, 'pi-' + name + '.md'))\n"
    "if name == 'review-gate-feedback':\n"
    "    print(os.environ.get('BBT_REVIEW_FAKE_FEEDBACK') or json.dumps(\n"
    "        {'annotations': [{'id': 1, 'decision': 'accept', 'reason': 'short'}]}))\n"
    "else:\n"
    "    findings = json.loads(os.environ.get('BBT_REVIEW_FAKE_FINDINGS', '[]'))\n"
    "    verdict = os.environ.get('BBT_REVIEW_FAKE_VERDICT') or ('fail' if findings else 'pass')\n"
    "    print(json.dumps({'schema_version': 1, 'verdict': verdict, 'findings': findings, "
    "'checked': ['diff'], 'not_checked': [], 'verification_gaps': []}))\n"
)

CAPTURING_JEV = (
    "#!/usr/bin/env python3\n"
    "import json, os, shutil, sys\n"
    "args = sys.argv\n"
    "capture = os.environ.get('BBT_REVIEW_CAPTURE', '')\n"
    "if capture and '--state' in args:\n"
    "    shutil.copyfile(args[args.index('--state') + 1], os.path.join(capture, 'jev-state.json'))\n"
    "print(json.dumps({'status': 'ok', 'action': 'continue', 'scores': {'quality': 0.9}}))\n"
)


ZERO_FINDING_OUTPUT = {
    "verdict": "pass",
    "checked_count": 4,
    "not_checked_count": 0,
    "verification_gap_count": 0,
    "suggestions": [],
}

ADVISORY_FINDING = {
    "rule_id": "R-304",
    "priority": "P3",
    "path": "topic.cc",
    "line": 1,
    "summary": "unclear name hints at mutable state",
    "evidence": "the name does not say who owns the mutation",
}


def prompt_diff(prompt):
    return prompt.partition("<BEGIN_UNTRUSTED_DIFF>\n")[2].partition("\n<END_UNTRUSTED_DIFF>")[0]


def prompt_lint_report(prompt):
    return json.loads(prompt.partition("## Lint 报告\n")[2].partition("\n\n## 完整 Diff")[0])


def fake_lane_env(findings, verdict=None):
    env = {"BBT_REVIEW_FAKE_FINDINGS": json.dumps(findings, ensure_ascii=False)}
    if verdict is not None:
        env["BBT_REVIEW_FAKE_VERDICT"] = verdict
    return env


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

    def make_context(self, repo, base, head, remote_url=None):
        return {
            "config": {"timeout_seconds": 30},
            "updates": [{
                "ref": "refs/heads/topic",
                "oid": head,
                "remote_ref": "refs/heads/topic",
                "old": base,
            }],
            "remote": "origin",
            "remote_url": remote_url,
        }

    def init_pair(self, root):
        remote = root / "remote.git"
        repo = root / "repo"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        repo.mkdir()
        for args in (("init", "-q", "-b", "main"),
                     ("config", "user.name", "test"),
                     ("config", "user.email", "test@example.invalid")):
            subprocess.run(["git", *args], cwd=repo, check=True)
        return repo, remote

    def commit_all(self, repo, message):
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", message], cwd=repo, check=True)
        return self.git(repo, "rev-parse", "HEAD")

    def publish_base(self, repo, remote, content):
        (repo / "base.cc").write_text(content, encoding="utf-8")
        c0 = self.commit_all(repo, "base")
        subprocess.run(["git", "push", "-q", str(remote), "main"], cwd=repo, check=True)
        return c0

    def start_topic(self, repo):
        subprocess.run(["git", "checkout", "-qb", "topic"], cwd=repo, check=True)
        (repo / "topic.cc").write_text("int topic_version() { return 1; }\n", encoding="utf-8")
        return self.commit_all(repo, "topic start")

    def publish_main(self, repo, remote, extra=None):
        subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True)
        (repo / "main.cc").write_text("int published() { return 1; }\n", encoding="utf-8")
        if extra:
            for path, content in extra.items():
                (repo / path).write_text(content, encoding="utf-8")
        m = self.commit_all(repo, "publish main")
        subprocess.run(["git", "push", "-q", str(remote), "main"], cwd=repo, check=True)
        subprocess.run(["git", "checkout", "-q", "topic"], cwd=repo, check=True)
        return m

    def merged_candidate(self, repo):
        subprocess.run(["git", "merge", "-q", "--no-edit", "main"], cwd=repo, check=True)
        (repo / "topic.cc").write_text("int topic_version() { return 2; }\n", encoding="utf-8")
        (repo / "base.cc").write_text("int base_version() { return 1; }\n", encoding="utf-8")
        return self.commit_all(repo, "candidate work")

    def write_capture_tools(self, root):
        capture = root / "capture"
        capture.mkdir()
        for name, body in (("pi", CAPTURING_PI), ("jev", CAPTURING_JEV)):
            path = root / name
            path.write_text(body, encoding="utf-8")
            path.chmod(0o755)
        return capture

    def run_check(self, repo, context, capture, extra_env=None, expect=None):
        old_env = os.environ.copy()
        old_cwd = os.getcwd()
        env = {
            "BBT_REVIEW_PI": str(repo.parent / "pi"),
            "BBT_REVIEW_JEV": str(repo.parent / "jev"),
            "BBT_REVIEW_BASE_URL": "https://review.invalid/v1",
            "BBT_REVIEW_API_KEY": "test-key",
            "BBT_REVIEW_CAPTURE": str(capture),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
        }
        if extra_env:
            env.update(extra_env)
        os.environ.update(env)
        try:
            os.chdir(repo)
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                if expect is None:
                    self.assertEqual(review_gate.check(context), 0)
                else:
                    with self.assertRaises(expect):
                        review_gate.check(context)
            return stream.getvalue()
        finally:
            os.chdir(old_cwd)
            os.environ.clear()
            os.environ.update(old_env)

    def build_change_repo(self, root):
        repo = root / "repo"
        repo.mkdir()
        for args in (("init", "-q", "-b", "main"),
                     ("config", "user.name", "test"),
                     ("config", "user.email", "test@example.invalid")):
            subprocess.run(["git", *args], cwd=repo, check=True)
        (repo / "change.cc").write_text("int value() { return 1; }\n", encoding="utf-8")
        (repo / "removed.cc").write_text("int removed() { return 1; }\n", encoding="utf-8")
        base = self.commit_all(repo, "base")
        (repo / "change.cc").write_text("int value() { return 2; }\n", encoding="utf-8")
        subprocess.run(["git", "rm", "-q", "removed.cc"], cwd=repo, check=True)
        subprocess.run(["git", "add", "change.cc"], cwd=repo, check=True)
        head = self.commit_all(repo, "change")
        return repo, base, head

    def run_capture_scenario(self, extra_env=None, expect=None):
        with tempfile.TemporaryDirectory(prefix="bbt-review-feedback-test-") as raw:
            root = Path(raw)
            repo, base, head = self.build_change_repo(root)
            capture = self.write_capture_tools(root)
            output = self.run_check(repo, self.make_context(repo, base, head), capture, extra_env, expect)
            return {path.name: path.read_text(encoding="utf-8") for path in capture.iterdir()}, output

    def assert_slim_jev_state(self, state, expected_output):
        self.assertLessEqual(set(state), {"task", "output"})
        self.assertEqual(state["output"], expected_output)
        state_text = json.dumps(state)
        self.assertNotIn("diff --git", state_text, "the complete diff must stay out of the JEV input")
        self.assertNotIn("candidate_counts", state_text, "the lint report must stay out of the JEV input")

    def assert_slim_jev_output(self, capture, expected_output):
        state = json.loads((capture / "jev-state.json").read_text(encoding="utf-8"))
        self.assert_slim_jev_state(state, expected_output)

    def assert_merge_tree_baseline(self, repo, t0a, m, t1, capture, output):
        # The merge tree drops main's published paths but keeps the candidate's own edits,
        # including edits reverting those same published paths.
        expected = subprocess.run(
            ["git", "diff", "--no-ext-diff", "--binary",
             self.git(repo, "merge-tree", "--write-tree", t0a, m), t1],
            cwd=repo, check=True, capture_output=True, text=True,
        ).stdout
        captured_diffs = []
        for lane in ("mechanical", "contract", "lifecycle", "behavior"):
            prompt = (capture / f"pi-review-gate-{lane}.md").read_text(encoding="utf-8")
            lane_diff = prompt_diff(prompt)
            self.assertEqual(lane_diff, expected, f"lane {lane} must review the same baseline diff")
            lint_report = prompt_lint_report(prompt)
            self.assertEqual(
                sorted(lint_report["changed_files"]),
                ["base.cc", "topic.cc"],
                f"lane {lane} must receive the exact changed file list in its lint report",
            )
            captured_diffs.append(lane_diff)
        diff = captured_diffs[0]
        self.assertNotIn("main.cc", diff, "published main changes must not appear in the reviewed diff")
        self.assertIn("+int base_version() { return 1; }", diff, "the candidate's revert of a published edit must survive")
        self.assert_slim_jev_output(capture, ZERO_FINDING_OUTPUT)
        self.assertIn(f"remote_old={t0a}", output)
        self.assertIn(f"remote_main={m}", output)
        self.assertIn(f"head={t1}", output)

    def assert_plain_baseline(self, repo, base, t1, capture):
        expected = subprocess.run(
            ["git", "diff", "--no-ext-diff", "--binary", base, t1],
            cwd=repo, check=True, capture_output=True, text=True,
        ).stdout
        lane_diffs = [
            prompt_diff((capture / f"pi-review-gate-{lane}.md").read_text(encoding="utf-8"))
            for lane in ("mechanical", "contract", "lifecycle", "behavior")
        ]
        for lane_diff in lane_diffs:
            self.assertEqual(lane_diff, expected)
        self.assertIn("main.cc", lane_diffs[0], "on fallback the published changes stay inside the reviewed diff")
        self.assert_slim_jev_output(capture, ZERO_FINDING_OUTPUT)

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
    def test_shared_baseline_excludes_published_main_but_keeps_candidate_edits(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-base-test-") as raw:
            root = Path(raw)
            repo, remote = self.init_pair(root)
            c0 = self.publish_base(repo, remote, "int base_version() { return 1; }\n")
            t0a = self.start_topic(repo)
            m = self.publish_main(repo, remote, extra={"base.cc": "int base_version() { return 2; }\n"})
            t1 = self.merged_candidate(repo)
            capture = self.write_capture_tools(root)

            output = self.run_check(repo, self.make_context(repo, t0a, t1, str(remote)), capture)

            self.assert_merge_tree_baseline(repo, t0a, m, t1, capture, output)

    def test_shared_baseline_ignores_stale_local_main(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-base-test-") as raw:
            root = Path(raw)
            repo, remote = self.init_pair(root)
            c0 = self.publish_base(repo, remote, "int base_version() { return 1; }\n")
            t0a = self.start_topic(repo)
            m = self.publish_main(repo, remote, extra={"base.cc": "int base_version() { return 2; }\n"})
            t1 = self.merged_candidate(repo)
            # Rewinding local main must not matter: the baseline comes from the push URL.
            subprocess.run(["git", "update-ref", "refs/heads/main", c0], cwd=repo, check=True)
            self.assertNotEqual(self.git(repo, "rev-parse", "main"), m)
            capture = self.write_capture_tools(root)

            output = self.run_check(repo, self.make_context(repo, t0a, t1, str(remote)), capture)

            self.assert_merge_tree_baseline(repo, t0a, m, t1, capture, output)

    def test_non_fast_forward_push_uses_full_baseline(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-base-test-") as raw:
            root = Path(raw)
            repo, remote = self.init_pair(root)
            c0 = self.publish_base(repo, remote, "int base_version() { return 1; }\n")
            t0a = self.start_topic(repo)
            m = self.publish_main(repo, remote, extra={"base.cc": "int base_version() { return 2; }\n"})
            self.merged_candidate(repo)
            # Rewriting topic as a sibling of t0a turns the push non-fast-forward; the reviewed
            # range starts at the merge base and must keep every published change inside it.
            subprocess.run(["git", "checkout", "-q", "--detach", c0], cwd=repo, check=True)
            (repo / "main.cc").write_text("int published() { return 1; }\n", encoding="utf-8")
            (repo / "topic.cc").write_text("int topic_version() { return 2; }\n", encoding="utf-8")
            t1 = self.commit_all(repo, "rewritten candidate")
            self.assertNotEqual(
                subprocess.run(["git", "merge-base", "--is-ancestor", t0a, t1], cwd=repo).returncode, 0,
                "test setup must produce a non-fast-forward push",
            )
            self.assertEqual(self.git(repo, "merge-base", t0a, t1), c0)
            capture = self.write_capture_tools(root)

            self.run_check(repo, self.make_context(repo, t0a, t1, str(remote)), capture)

            self.assert_plain_baseline(repo, c0, t1, capture)

    def test_conflicting_main_merge_uses_full_baseline(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-base-test-") as raw:
            root = Path(raw)
            repo, remote = self.init_pair(root)
            self.publish_base(repo, remote, "int base_version() { return 1; }\n")
            subprocess.run(["git", "checkout", "-qb", "topic"], cwd=repo, check=True)
            (repo / "conflict.cc").write_text("int conflict() { return 1; }\n", encoding="utf-8")
            t0a = self.commit_all(repo, "topic start")
            m = self.publish_main(repo, remote, extra={"conflict.cc": "int conflict() { return 2; }\n"})
            # Both sides moved conflict.cc since their merge base, so merge-tree cannot verify cleanly.
            conflicted = subprocess.run(
                ["git", "merge-tree", "--write-tree", t0a, m], cwd=repo, capture_output=True, text=True,
            )
            self.assertNotEqual(conflicted.returncode, 0, "test setup must produce a conflicting merge tree")
            subprocess.run(["git", "merge", "-q", "--no-edit", "-X", "theirs", "main"], cwd=repo, check=True)
            (repo / "topic.cc").write_text("int topic_version() { return 1; }\n", encoding="utf-8")
            t1 = self.commit_all(repo, "candidate work")
            capture = self.write_capture_tools(root)

            self.run_check(repo, self.make_context(repo, t0a, t1, str(remote)), capture)

            self.assert_plain_baseline(repo, t0a, t1, capture)

    def test_review_base_falls_back_when_remote_main_is_unverifiable(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-base-test-") as raw:
            root = Path(raw)
            repo, remote = self.init_pair(root)
            self.publish_base(repo, remote, "int base_version() { return 1; }\n")
            t0a = self.start_topic(repo)
            m = self.publish_main(repo, remote, extra={"base.cc": "int base_version() { return 2; }\n"})
            t1 = self.merged_candidate(repo)
            merge_tree = self.git(repo, "merge-tree", "--write-tree", t0a, m)

            def info(tip, base=None, ref="refs/heads/topic"):
                return {"tip": tip, "base": base or t0a, "old": base or t0a, "ref": ref}

            # Positive control: the same topology does take the merge tree when verifiable.
            self.assertEqual(review_gate.review_base(repo, info(t1), str(remote), 30), merge_tree)
            empty = root / "empty.git"
            subprocess.run(["git", "init", "-q", "--bare", str(empty)], check=True)
            subprocess.run(["git", "checkout", "-qb", "unmerged", t0a], cwd=repo, check=True)
            (repo / "extra.cc").write_text("int extra() { return 1; }\n", encoding="utf-8")
            tip_without_main = self.commit_all(repo, "no main merge")
            cases = (
                ("missing push URL", info(t1), None),
                ("non-branch ref", info(t1, ref="refs/tags/v1"), str(remote)),
                ("remote without main", info(t1), str(empty)),
                ("main not in candidate ancestry", info(tip_without_main), str(remote)),
            )
            for name, candidate_info, url in cases:
                with self.subTest(name):
                    self.assertEqual(
                        review_gate.review_base(repo, candidate_info, url, 30), t0a,
                        "unverifiable remote main must keep the full push baseline",
                    )

            with self.subTest("undecodable git output"):
                original_run = review_gate.run

                def decode_failing_run(command, **kwargs):
                    if "ls-remote" in command:
                        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
                    return original_run(command, **kwargs)

                review_gate.run = decode_failing_run
                try:
                    self.assertEqual(
                        review_gate.review_base(repo, info(t1), str(remote), 30), t0a,
                        "undecodable git output must keep the full push baseline",
                    )
                finally:
                    review_gate.run = original_run

            with self.subTest("push URL rewritten by url.insteadOf"):
                rewritten = str(root / "rewritten.git")
                self.git(repo, "config", f"url.{rewritten}.insteadof", str(remote))
                self.assertEqual(self.git(repo, "ls-remote", "--get-url", "--", str(remote)), rewritten)
                self.assertEqual(
                    review_gate.review_base(repo, info(t1), str(remote), 30), t0a,
                    "a rewritten push URL must keep the full push baseline",
                )

    def test_review_base_falls_back_when_info_attributes_hides_conflicts(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-base-test-") as raw:
            root = Path(raw)
            repo, remote = self.init_pair(root)
            self.publish_base(repo, remote, "int base_version() { return 1; }\n")
            subprocess.run(["git", "checkout", "-qb", "topic"], cwd=repo, check=True)
            (repo / "conflict.cc").write_text("int conflict() { return 1; }\n", encoding="utf-8")
            t0a = self.commit_all(repo, "topic start")
            m = self.publish_main(repo, remote, extra={"conflict.cc": "int conflict() { return 2; }\n"})
            # Both sides moved conflict.cc since their merge base, so merge-tree cannot verify cleanly.
            plain = subprocess.run(
                ["git", "merge-tree", "--write-tree", t0a, m], cwd=repo, capture_output=True, text=True,
            )
            self.assertNotEqual(plain.returncode, 0, "test setup must produce a conflicting merge tree")
            subprocess.run(["git", "merge", "-q", "--no-edit", "-X", "theirs", "main"], cwd=repo, check=True)
            t1 = self.git(repo, "rev-parse", "HEAD")
            # The union driver silently concatenates both sides, so merge-tree now reports success.
            (repo / ".git" / "info" / "attributes").write_text("conflict.cc merge=union\n", encoding="utf-8")
            hidden = subprocess.run(
                ["git", "merge-tree", "--write-tree", t0a, m], cwd=repo, capture_output=True, text=True,
            )
            self.assertEqual(hidden.returncode, 0, "test setup must let the union driver hide the conflict")
            self.assertEqual(
                review_gate.review_base(
                    repo, {"tip": t1, "base": t0a, "old": t0a, "ref": "refs/heads/topic"}, str(remote), 30,
                ),
                t0a,
                "info/attributes must keep the full push baseline even when it would hide a real conflict",
            )


    def test_advisory_finding_runs_feedback_session_before_slim_jev(self):
        files, _ = self.run_capture_scenario(extra_env=fake_lane_env([ADVISORY_FINDING]))

        self.assertIn("pi-review-gate-feedback.md", files)
        feedback_prompt = files["pi-review-gate-feedback.md"]
        self.assertIn(ADVISORY_FINDING["summary"], feedback_prompt)
        self.assertIn("annotations", feedback_prompt)
        state = json.loads(files["jev-state.json"])
        expected_output = {
            "verdict": "fail",
            "checked_count": 4,
            "not_checked_count": 0,
            "verification_gap_count": 0,
            "suggestions": [{
                "rule_id": ADVISORY_FINDING["rule_id"],
                "priority": ADVISORY_FINDING["priority"],
                "path": ADVISORY_FINDING["path"],
                "line": ADVISORY_FINDING["line"],
                "summary": ADVISORY_FINDING["summary"],
                "decision": "accept",
                "reason": "short",
            }],
        }
        self.assert_slim_jev_state(state, expected_output)
        self.assertNotIn(
            ADVISORY_FINDING["evidence"],
            files["jev-state.json"],
            "raw review evidence must stay out of the JEV input",
        )

    def test_zero_findings_skip_the_feedback_session(self):
        files, _ = self.run_capture_scenario()

        self.assertNotIn("pi-review-gate-feedback.md", files)
        self.assertIn("pi-review-gate-mechanical.md", files, "the lane sessions must still run")
        state = json.loads(files["jev-state.json"])
        self.assert_slim_jev_state(state, ZERO_FINDING_OUTPUT)

    def test_incomplete_or_invalid_feedback_stops_the_gate_before_jev(self):
        cases = {
            "missing annotations object": "{}",
            "missing entries": json.dumps({"annotations": []}),
            "duplicate id": json.dumps({"annotations": [
                {"id": 1, "decision": "accept", "reason": "first"},
                {"id": 1, "decision": "reject", "reason": "second"},
            ]}),
            "invalid decision": json.dumps({"annotations": [
                {"id": 1, "decision": "maybe", "reason": "short"},
            ]}),
            "missing reason": json.dumps({"annotations": [{"id": 1, "decision": "accept"}]}),
            "out of range id": json.dumps({"annotations": [
                {"id": 2, "decision": "accept", "reason": "short"},
            ]}),
        }
        for name, feedback in cases.items():
            with self.subTest(name):
                env = dict(fake_lane_env([ADVISORY_FINDING]))
                env["BBT_REVIEW_FAKE_FEEDBACK"] = feedback
                files, _ = self.run_capture_scenario(extra_env=env, expect=review_gate.GateError)

                self.assertIn("pi-review-gate-feedback.md", files)
                self.assertNotIn("jev-state.json", files, "unusable feedback must refuse the JEV scoring request")

    def test_hard_findings_block_before_feedback_and_jev(self):
        hard_finding = {
            "rule_id": "R-601",
            "priority": "P1",
            "path": "change.cc",
            "line": 1,
            "summary": "error swallowed at the wrong layer",
            "evidence": "the return code is dropped before the caller can react",
        }
        files, _ = self.run_capture_scenario(extra_env=fake_lane_env([hard_finding]), expect=RuleFail)

        self.assertNotIn("pi-review-gate-feedback.md", files)
        self.assertNotIn("jev-state.json", files, "a P0/P1 finding must block before the JEV scoring request")

    def test_fail_verdict_without_findings_blocks_before_jev(self):
        files, _ = self.run_capture_scenario(extra_env=fake_lane_env([], verdict="fail"), expect=RuleFail)

        self.assertNotIn("pi-review-gate-feedback.md", files)
        self.assertNotIn("jev-state.json", files, "a fail verdict without findings must block before the JEV scoring request")


if __name__ == "__main__":
    unittest.main()
