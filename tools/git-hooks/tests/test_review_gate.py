import contextlib
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unicodedata
import unittest
from unittest.mock import patch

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
    "call_log = os.environ.get('BBT_REVIEW_PI_CALL_LOG', '')\n"
    "if call_log:\n"
    "    with open(call_log, 'a', encoding='utf-8') as stream:\n"
    "        stream.write(name + '\\n')\n"
    "if name == 'review-gate-feedback':\n"
    "    print(os.environ.get('BBT_REVIEW_FAKE_FEEDBACK') or json.dumps(\n"
    "        {'annotations': [{'id': 1, 'decision': 'accept', 'reason': 'short'}]}))\n"
    "else:\n"
    "    lane = name[len('review-gate-'):] if name.startswith('review-gate-') else ''\n"
    "    override = json.loads(os.environ.get('BBT_REVIEW_FAKE_BY_LANE', '{}')).get(lane, {})\n"
    "    findings = override.get('findings', json.loads(os.environ.get('BBT_REVIEW_FAKE_FINDINGS', '[]')))\n"
    "    verdict = override.get('verdict') or os.environ.get('BBT_REVIEW_FAKE_VERDICT') or ('fail' if findings else 'pass')\n"
    "    print(json.dumps({'schema_version': 1, 'verdict': verdict, 'findings': findings, "
    "'checked': ['diff'], 'not_checked': [], 'verification_gaps': []}))\n"
)

CAPTURING_JEV = (
    "#!/usr/bin/env python3\n"
    "import json, os, shutil, sys\n"
    "args = sys.argv\n"
    "capture = os.environ.get('BBT_REVIEW_CAPTURE', '')\n"
    "kind = ''\n"
    "if '--state' in args:\n"
    "    state_path = args[args.index('--state') + 1]\n"
    "    kind = json.loads(open(state_path).read()).get('output', {}).get('kind', '')\n"
    "    if capture:\n"
    "        count = len([p for p in os.listdir(capture) if p.startswith('jev-state-')])\n"
    "        shutil.copyfile(state_path, os.path.join(capture, 'jev-state.json'))\n"
    "        shutil.copyfile(state_path, os.path.join(capture, 'jev-state-%d.json' % count))\n"
    "per_kind = os.environ.get('BBT_REVIEW_FAKE_JEV_BY_KIND', '')\n"
    "flat = os.environ.get('BBT_REVIEW_FAKE_JEV', '')\n"
    "if per_kind:\n"
    "    payload = json.loads(per_kind)[kind]\n"
    "    if isinstance(payload, dict) and 'by_line' in payload:\n"
    "        line = json.loads(open(state_path).read()).get('output', {}).get('line')\n"
    "        payload = payload['by_line'][str(line)]\n"
    "    print(json.dumps(payload))\n"
    "elif flat:\n"
    "    print(flat)\n"
    "else:\n"
    "    print(json.dumps({'status': 'ok', 'action': 'continue', "
    "'scores': {'grounding': 0.9, 'response': 0.9}, "
    "'answers': {'grounding': {'confidence': 0.9}, 'response': {'confidence': 0.9}}}))\n"
)


ZERO_FINDING_OUTPUT = {
    "kind": "coverage",
    "checked_count": 4,
    "checked_examples": [
        "[mechanical] diff",
        "[contract] diff",
        "[lifecycle] diff",
        "[behavior] diff",
    ],
    "not_checked_count": 0,
    "verification_gap_count": 0,
    "limitations": [],
    "verification_gaps": [],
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


class ReviewBackendTest(unittest.TestCase):
    prompt = "审查候选快照\n"
    review = {"schema_version": 1, "verdict": "pass", "findings": [],
              "checked": ["diff"], "not_checked": [], "verification_gaps": []}
    pi_key = "fake-pi-key-do-not-forward"

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.snapshot = root / "snapshot"
        self.snapshot.mkdir()
        (self.snapshot / "AGENTS.md").write_text("# Candidate configuration\n", encoding="utf-8")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        for name in ("pi", "codex", "agy"):
            executable = bin_dir / name
            executable.touch(mode=0o700)
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(root), "PATH": str(bin_dir),
            "BBT_REVIEW_BASE_URL": "https://pi.invalid/v1", "BBT_REVIEW_API_KEY": self.pi_key,
            "BBT_REVIEW_CODEX_MODEL": "codex-test-model", "BBT_REVIEW_AGY_MODEL": "agy-test-model",
        }, clear=True))
        self.spawn = self.enterContext(patch.object(review_gate.subprocess, "run"))

    def invoke(self):
        return review_gate.invoke_review_agent(
            self.prompt, self.snapshot, 30, model="pi-lane-model", thinking="low", session_name="test-lane",
        )

    def result(self, command, stdout="", *, stderr="", code=0):
        return subprocess.CompletedProcess(command, code, stdout, stderr)

    def assert_native_call(self, command, kwargs, backend):
        self.assertIn(Path(command[0]), (Path(backend), Path(os.environ["PATH"]) / backend))
        cwd = Path(kwargs["cwd"]).resolve()
        self.assertFalse(cwd.is_relative_to(self.snapshot.resolve()))
        self.assertEqual(list(cwd.iterdir()), [])
        child_env = kwargs.get("env")
        self.assertIsNotNone(child_env)
        self.assertNotIn("BBT_REVIEW_API_KEY", child_env)
        self.assertNotIn(self.pi_key, child_env.values())
        self.assertNotIn(self.pi_key, repr(command))
        self.assertNotIn(self.pi_key, kwargs.get("input") or "")

    def assert_review_command(self, command, backend):
        self.assertNotIn(self.prompt.strip(), " ".join(command))
        self.assertIn(os.environ[f"BBT_REVIEW_{backend.upper()}_MODEL"], command)
        self.assertNotIn("pi-lane-model", command)

    def test_pi_is_default_and_can_be_selected_explicitly(self):
        self.spawn.side_effect = lambda command, **_: self.result(command, json.dumps(self.review))
        for selection in (None, "pi"):
            with self.subTest(selection=selection):
                if selection is not None:
                    os.environ["BBT_REVIEW_BACKEND"] = selection
                self.spawn.reset_mock()
                self.assertEqual(self.invoke(), self.review)
                self.spawn.assert_called_once()
                call = self.spawn.call_args
                self.assertEqual(Path(call.args[0][0]).name, "pi")
                self.assertEqual(call.kwargs["env"]["BBT_REVIEW_API_KEY"], self.pi_key)

    def test_unknown_backend_is_rejected_before_spawning(self):
        os.environ["BBT_REVIEW_BACKEND"] = "unknown"
        self.spawn.side_effect = lambda command, **_: self.result(command, json.dumps(self.review))
        with self.assertRaises(review_gate.GateError):
            self.invoke()
        self.spawn.assert_not_called()

    def test_codex_uses_chatgpt_login_and_final_message_file(self):
        os.environ["BBT_REVIEW_BACKEND"] = "codex"
        for case in ("success", "api-key-login", "exec-failed", "malformed-message"):
            with self.subTest(case=case):
                def fake_run(command, **kwargs):
                    self.assert_native_call(command, kwargs, "codex")
                    if self.spawn.call_count == 1:
                        self.assertEqual(command[1:], ["login", "status"])
                        status = "Logged in using an API key" if case == "api-key-login" else "Logged in using ChatGPT"
                        return self.result(command, stderr=status)
                    self.assertEqual(command[1], "exec")
                    self.assert_review_command(command, "codex")
                    self.assertIn(self.prompt.strip(), kwargs["input"])
                    self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
                    output = Path(kwargs["cwd"]) / command[command.index("--output-last-message") + 1]
                    output.write_text("{bad json}" if case == "malformed-message" else json.dumps(self.review),
                                      encoding="utf-8")
                    return self.result(command, '{"decoy": true}', code=int(case == "exec-failed"))

                self.spawn.reset_mock(side_effect=True)
                self.spawn.side_effect = fake_run
                if case == "success":
                    self.assertEqual(self.invoke(), self.review)
                else:
                    with self.assertRaises(review_gate.GateError):
                        self.invoke()
                self.assertEqual(self.spawn.call_count, 1 if case == "api-key-login" else 2)

    def test_agy_consumes_only_the_final_stream_result(self):
        os.environ["BBT_REVIEW_BACKEND"] = "agy"
        for case, status, response, code in (
            ("success", "SUCCESS", json.dumps(self.review), 0),
            ("cli-failed", "SUCCESS", json.dumps(self.review), 1),
            ("status-failed", "ERROR", json.dumps(self.review), 0),
            ("non-string-response", "SUCCESS", self.review, 0),
            ("malformed-response", "SUCCESS", "{bad json}", 0),
        ):
            with self.subTest(case=case):
                def fake_run(command, **kwargs):
                    self.assert_native_call(command, kwargs, "agy")
                    self.assert_review_command(command, "agy")
                    self.assertIn("--sandbox", command)
                    settings = json.loads(command[command.index("--settings") + 1])
                    self.assertEqual(settings["toolPermission"], "strict")
                    self.assertLessEqual({"command(*)", "write_file(*)", "read_file(*)", "mcp(*)",
                                          "read_url(*)", "execute_url(*)", "download_url(*)"},
                                         set(settings["permissions"]["deny"]))
                    for flag, value in (("--input-format", "stream-json"),
                                        ("--output-format", "stream-json"), ("--print", "")):
                        self.assertEqual(command[command.index(flag) + 1], value)
                    stdin = kwargs["input"]
                    self.assertTrue(stdin.endswith("\n"))
                    self.assertEqual(len(stdin.splitlines()), 1)
                    event = json.loads(stdin)
                    self.assertEqual(event["event"], "user")
                    self.assertIn(self.prompt.strip(), event["message"]["content"])
                    events = (
                        {"event": "init"},
                        {"event": "step_update", "result": {"status": "SUCCESS", "response": '{"decoy": true}'}},
                        {"event": "result", "result": {"status": status, "response": response}},
                    )
                    return self.result(command, "".join(json.dumps(item) + "\n" for item in events), code=code)

                self.spawn.reset_mock(side_effect=True)
                self.spawn.side_effect = fake_run
                if case == "success":
                    self.assertEqual(self.invoke(), self.review)
                else:
                    with self.assertRaises(review_gate.GateError):
                        self.invoke()
                self.spawn.assert_called_once()

    def test_native_mechanical_lane_sends_large_document_diff_in_full(self):
        os.environ["BBT_REVIEW_BACKEND"] = "agy"
        diff = "--- a/guide.md\n+++ b/guide.md\n@@ -1 +1 @@\n-old\n+" + "x" * 20_001 + "末尾"

        def fake_run(command, **kwargs):
            self.assert_native_call(command, kwargs, "agy")
            prompt = json.loads(kwargs["input"])["message"]["content"]
            self.assertEqual(prompt_diff(prompt), diff)
            self.assertNotIn("末尾", " ".join(command))
            event = {"event": "result", "result": {"status": "SUCCESS", "response": json.dumps(self.review)}}
            return self.result(command, json.dumps(event) + "\n")

        self.spawn.side_effect = fake_run
        reviews = review_gate.run_lane_reviews(self.snapshot, "base", "head", ["guide.md"], diff, {}, 30)
        self.assertEqual([(lane["id"], result) for lane, result in reviews], [("mechanical", self.review)])
        self.spawn.assert_called_once()


class ReviewGateTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"BBT_REVIEW_BACKEND": "pi"}))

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

    def write_ticket(self, repo, base, code, findings=()):
        groups = {"unresolved_p1": [], "explained_p1": [], "notes": []}
        for finding in findings:
            row = {key: finding[key] for key in ("rule_id", "priority", "path", "line", "summary")}
            if finding["priority"] == "P1":
                decision = finding.get("decision", "wontfix")
                row.update({"decision": decision, "reason": finding.get("reason", "记录合并前需人工核对的既有风险")})
                if finding.get("group") is not None:
                    group = finding["group"]
                elif decision == "accept":
                    group = "unresolved_p1"
                else:
                    group = "explained_p1"
            else:
                group = "notes"
            groups[group].append(row)
        ticket = {
            "schema_version": 1,
            "date": datetime.date.today().isoformat(),
            "commit": code,
            "base": base,
            "result": "pass",
            "reviewer": "test-review",
            "summary": "覆盖候选改动范围",
            "checks": [{"id": "lint", "kind": "auto", "status": "pass", "summary": "ok", "evidence": {}}],
            "merge_review": groups,
        }
        ticket_path = repo / ".config" / "review-tickets" / ticket["date"] / f"{code}.json"
        ticket_path.parent.mkdir(parents=True, exist_ok=True)
        ticket_path.write_text(json.dumps(ticket, ensure_ascii=False), encoding="utf-8")
        return ticket_path

    def commit_ticket(self, repo, base, code, findings=()):
        self.write_ticket(repo, base, code, findings)
        return self.commit_all(repo, "ticket")

    def run_capture_scenario(self, extra_env=None, expect=None, ticket_findings=None, draft_findings=None):
        with tempfile.TemporaryDirectory(prefix="bbt-review-feedback-test-") as raw:
            root = Path(raw)
            repo, base, head = self.build_change_repo(root)
            if draft_findings is not None:
                self.write_ticket(repo, base, head, draft_findings)  # written but never committed
            if ticket_findings is not None:
                head = self.commit_ticket(repo, base, head, ticket_findings)
            capture = self.write_capture_tools(root)
            output = self.run_check(repo, self.make_context(repo, base, head), capture, extra_env, expect)
            return {path.name: path.read_text(encoding="utf-8") for path in capture.iterdir()}, output

    def advisory_resume_setup(self, root):
        repo, base, code = self.build_change_repo(root)
        first_tip = self.commit_ticket(repo, base, code)
        capture = self.write_capture_tools(root)
        pi_calls = root / "pi-calls.log"
        first_finding = {**ADVISORY_FINDING, "priority": "P2"}
        second_finding = {**ADVISORY_FINDING, "priority": "P3"}
        return repo, base, code, first_tip, capture, pi_calls, first_finding, second_finding

    def pending_file(self, repo):
        return Path(self.git(repo, "rev-parse", "--absolute-git-dir")) / "bbt-review" / "pending"

    def read_pending(self, repo):
        checksum, _, data = self.pending_file(repo).read_bytes().partition(b"\n")
        self.assertEqual(checksum.decode("ascii"), hashlib.sha256(data).hexdigest(),
                         "the saved pending round must carry a matching checksum")
        return json.loads(data)

    def write_pending(self, repo, data, *, checksum=None, file_mode=0o600, dir_mode=0o700):
        path = self.pending_file(repo)
        payload = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode("utf-8")
        path.parent.mkdir(mode=0o700, exist_ok=True)
        os.chmod(path.parent, dir_mode)
        path.write_bytes((checksum or hashlib.sha256(payload).hexdigest()).encode("ascii") + b"\n" + payload)
        os.chmod(path, file_mode)

    def assert_slim_jev_state(self, state, expected_output):
        self.assertLessEqual(set(state), {"task", "output"})
        self.assertEqual(state["output"], expected_output)
        state_text = json.dumps(state)
        self.assertNotIn("diff --git", state_text, "the complete diff must stay out of the JEV input")
        self.assertNotIn("candidate_counts", state_text, "the lint report must stay out of the JEV input")

    def assert_slim_jev_output(self, capture, expected_output):
        state = json.loads((capture / "jev-state.json").read_text(encoding="utf-8"))
        self.assert_slim_jev_state(state, expected_output)

    def assert_merge_tree_baseline(self, repo, t0a, m, t1, capture, output, tip=None):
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
        self.assertIn(f"head={tip or t1}", output)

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
        self.assertEqual(
            set().union(*review_gate.LANE_RULE_IDS.values()),
            set(review_gate.REVIEW_RULE_IDS),
        )
        for new_id in ("R-106", "R-208", "R-209", "R-408", "R-409", "R-410", "R-606"):
            self.assertIn(new_id, rule_ids)

    def test_lane_prompts_scope_the_rule_sections(self):
        lane = next(item for item in review_gate.REVIEW_LANES if item["id"] == "mechanical")
        rules = review_gate.rules_text(Path("/tmp/does-not-exist"), lane)
        prompt = review_gate.build_prompt(Path("/tmp/does-not-exist"), "base", "head", ["src/review.cc"], "diff", {}, lane)

        self.assertIn("### R-202 非模板实现与声明分离", rules)
        self.assertIn("### R-301 名称表达行为、单位和方向", rules)
        self.assertIn("## 3. 命名、头文件和可读性", rules)
        self.assertNotIn("### R-401 每个跨边界对象都有明确 owner", rules)
        self.assertNotIn("### R-601 错误只在改变结果的层处理", rules)
        contract_lane = next(item for item in review_gate.REVIEW_LANES if item["id"] == "contract")
        contract_rules = review_gate.rules_text(Path("/tmp/does-not-exist"), contract_lane)
        self.assertIn("### R-106 禁止用运行时拒参的统一选项对象伪装能力一致", contract_rules)
        self.assertIn("### R-209 单实体唯一性", contract_rules)
        self.assertNotIn("## 3. 命名、头文件和可读性", contract_rules)
        expected_owners = {
            "R-106": "contract",
            "R-410": "lifecycle",
            "R-411": "lifecycle",
            "R-606": "behavior",
        }
        for item in review_gate.REVIEW_LANES:
            rendered = review_gate.rules_text(Path("/tmp/does-not-exist"), item)
            rendered_ids = set(re.findall(r"^### (R-\d{3}) ", rendered, re.MULTILINE))
            self.assertEqual(rendered_ids, review_gate.LANE_RULE_IDS[item["id"]])
            for rule_id, owner in expected_owners.items():
                if item["id"] == owner:
                    self.assertIn(f"### {rule_id} ", rendered)
                else:
                    self.assertNotIn(f"### {rule_id} ", rendered)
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
            (True, "材料评分通过；推送不等于同意合并"),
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
            tip = self.commit_ticket(repo, base, head)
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
            self.write_executable(jev, {
                "status": "ok",
                "action": "continue",
                "scores": {"grounding": 0.9, "response": 0.9},
                "answers": {"grounding": {"confidence": 0.9}, "response": {"confidence": 0.9}},
            })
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
                self.assertEqual(review_gate.check(self.make_context(repo, base, tip)), 0)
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
            tip = self.commit_ticket(repo, base, head)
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
                    review_gate.check(self.make_context(repo, base, tip))
            finally:
                os.chdir(old_cwd)
                os.environ.clear()
                os.environ.update(old_env)

    def test_ticket_completion_resumes_same_pi_review_when_only_ticket_advances(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-resume-test-") as raw:
            root = Path(raw)
            repo, base, code, first_tip, capture, pi_calls, first_finding, second_finding = self.advisory_resume_setup(root)

            with self.assertRaises(RuleFail) as failure:
                self.run_check(
                    repo,
                    self.make_context(repo, base, first_tip),
                    capture,
                    extra_env={
                        "BBT_REVIEW_FAKE_FINDINGS": json.dumps([first_finding], ensure_ascii=False),
                        "BBT_REVIEW_PI_CALL_LOG": str(pi_calls),
                    },
                )
            self.assertEqual(failure.exception.code, "E-TICKET-MERGE-REVIEW")
            self.assertEqual(len(pi_calls.read_text(encoding="utf-8").splitlines()), 4)

            second_tip = self.commit_ticket(repo, base, code, [first_finding])
            second_output = self.run_check(
                repo,
                self.make_context(repo, base, second_tip),
                capture,
                extra_env={
                    "BBT_REVIEW_FAKE_FINDINGS": json.dumps([second_finding], ensure_ascii=False),
                    "BBT_REVIEW_PI_CALL_LOG": str(pi_calls),
                },
            )

            self.assertIn("PASS review-gate", second_output)
            pi_call_names = pi_calls.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(pi_call_names), 4, "ticket-only retry must reuse the complete Pi result")
            self.assertEqual(
                set(pi_call_names),
                {"review-gate-mechanical", "review-gate-contract", "review-gate-lifecycle", "review-gate-behavior"},
            )
            jev_states = sorted(capture.glob("jev-state-[0-9]*.json"))
            self.assertEqual(len(jev_states), 1, "ticket completion must still run JEV once")
            state = json.loads(jev_states[0].read_text(encoding="utf-8"))
            self.assertEqual(state["output"]["kind"], "coverage")

    def test_repeated_ticket_completion_does_not_extend_the_review_window(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-resume-window-test-") as raw:
            root = Path(raw)
            repo, base, code, first_tip, capture, pi_calls, first_finding, second_finding = self.advisory_resume_setup(root)
            later_finding = {**second_finding, "line": 2}
            findings = [first_finding, later_finding]
            saved_at = 1_700_000_000.0
            clock = {"now": saved_at}
            with patch.object(review_gate.pending_review, "time", SimpleNamespace(time=lambda: clock["now"])):
                with self.assertRaises(RuleFail) as first_failure:
                    self.run_check(
                        repo,
                        self.make_context(repo, base, first_tip),
                        capture,
                        extra_env={
                            "BBT_REVIEW_FAKE_FINDINGS": json.dumps(findings, ensure_ascii=False),
                            "BBT_REVIEW_PI_CALL_LOG": str(pi_calls),
                        },
                    )
                self.assertEqual(first_failure.exception.code, "E-TICKET-MERGE-REVIEW")

                # Half an hour later the ticket still lacks one record: this round resumes, then saves again.
                clock["now"] = saved_at + 1800
                second_tip = self.commit_ticket(repo, base, code, [first_finding])
                with self.assertRaises(RuleFail) as second_failure:
                    self.run_check(
                        repo,
                        self.make_context(repo, base, second_tip),
                        capture,
                        extra_env={
                            "BBT_REVIEW_FAKE_FINDINGS": json.dumps(findings, ensure_ascii=False),
                            "BBT_REVIEW_PI_CALL_LOG": str(pi_calls),
                        },
                    )
                self.assertEqual(second_failure.exception.code, "E-TICKET-MERGE-REVIEW")
                self.assertEqual(len(pi_calls.read_text(encoding="utf-8").splitlines()), 4,
                                 "a ticket commit inside the window must reuse the first round")
                self.assertEqual(self.read_pending(repo)["created"], saved_at,
                                 "a resumed round must keep the first review's deadline")

                # One hour after the first review the same, now complete, ticket must be reviewed again.
                clock["now"] = saved_at + 3601
                third_tip = self.commit_ticket(repo, base, code, findings)
                self.run_check(
                    repo,
                    self.make_context(repo, base, third_tip),
                    capture,
                    extra_env={
                        "BBT_REVIEW_FAKE_FINDINGS": json.dumps(findings, ensure_ascii=False),
                        "BBT_REVIEW_PI_CALL_LOG": str(pi_calls),
                    },
                )
                self.assertEqual(len(pi_calls.read_text(encoding="utf-8").splitlines()), 8,
                                 "the pending round expires one hour after the first review, not one hour after the last ticket")

    def test_stale_or_broken_pending_round_is_a_cache_miss_and_reruns_pi(self):
        # The unchanged round is reused by the test above; here each case breaks exactly one condition
        # of an otherwise real pending round, so no other check can explain the cache miss.
        cases = {
            "invalid JSON": lambda case: case.update(raw=b'{"identity":'),
            "missing created field": lambda case: case["payload"].pop("created"),
            "missing tip field": lambda case: case["payload"].pop("tip"),
            "created older than one hour": lambda case: case["payload"].update(created=case["now"] - 3601),
            "changed review identity": lambda case: case["payload"].update(identity="0" * 64),
            "checksum mismatch": lambda case: case.update(checksum=hashlib.sha256(b"{}").hexdigest()),
            "pending file readable by others": lambda case: case.update(file_mode=0o644),
            "private directory readable by others": lambda case: case.update(dir_mode=0o750),
            "ticket commit not immediately after the reviewed tip": lambda case: case.update(extra_commit=True),
        }
        for name, break_one in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory(prefix="bbt-review-pending-miss-test-") as raw:
                root = Path(raw)
                repo, base, code, first_tip, capture, pi_calls, first_finding, second_finding = self.advisory_resume_setup(root)
                with self.assertRaises(RuleFail) as first_failure:
                    self.run_check(
                        repo,
                        self.make_context(repo, base, first_tip),
                        capture,
                        extra_env={
                            "BBT_REVIEW_FAKE_FINDINGS": json.dumps([first_finding], ensure_ascii=False),
                            "BBT_REVIEW_PI_CALL_LOG": str(pi_calls),
                        },
                    )
                self.assertEqual(first_failure.exception.code, "E-TICKET-MERGE-REVIEW")
                self.assertEqual(len(pi_calls.read_text(encoding="utf-8").splitlines()), 4)

                pending = self.read_pending(repo)
                case = {"payload": pending, "raw": None, "checksum": None, "file_mode": 0o600,
                        "dir_mode": 0o700, "extra_commit": False, "now": pending["created"]}
                break_one(case)
                if case["extra_commit"]:
                    subprocess.run(["git", "commit", "-qm", "unrelated", "--allow-empty"], cwd=repo, check=True)
                self.write_pending(
                    repo,
                    case["raw"] if case["raw"] is not None else case["payload"],
                    checksum=case["checksum"],
                    file_mode=case["file_mode"],
                    dir_mode=case["dir_mode"],
                )
                second_tip = self.commit_ticket(repo, base, code, [first_finding])

                with self.assertRaises(RuleFail) as second_failure:
                    self.run_check(
                        repo,
                        self.make_context(repo, base, second_tip),
                        capture,
                        extra_env={
                            "BBT_REVIEW_FAKE_FINDINGS": json.dumps([second_finding], ensure_ascii=False),
                            "BBT_REVIEW_PI_CALL_LOG": str(pi_calls),
                        },
                    )
                self.assertEqual(second_failure.exception.code, "E-TICKET-MERGE-REVIEW")
                self.assertEqual(len(pi_calls.read_text(encoding="utf-8").splitlines()), 8,
                                 "a pending round whose required condition is broken must not be reused")

    def test_pending_review_save_error_keeps_merge_review_failure(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-save-error-test-") as raw:
            root = Path(raw)
            repo, base, _, first_tip, capture, pi_calls, first_finding, _ = self.advisory_resume_setup(root)
            with patch.object(review_gate.pending_review, "save", side_effect=OSError("disk full")):
                with self.assertRaises(RuleFail) as failure:
                    self.run_check(
                        repo,
                        self.make_context(repo, base, first_tip),
                        capture,
                        extra_env={
                            "BBT_REVIEW_FAKE_FINDINGS": json.dumps([first_finding], ensure_ascii=False),
                            "BBT_REVIEW_PI_CALL_LOG": str(pi_calls),
                        },
                    )
            self.assertEqual(failure.exception.code, "E-TICKET-MERGE-REVIEW")

    def test_shared_baseline_excludes_published_main_but_keeps_candidate_edits(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-base-test-") as raw:
            root = Path(raw)
            repo, remote = self.init_pair(root)
            c0 = self.publish_base(repo, remote, "int base_version() { return 1; }\n")
            t0a = self.start_topic(repo)
            m = self.publish_main(repo, remote, extra={"base.cc": "int base_version() { return 2; }\n"})
            t1 = self.merged_candidate(repo)
            tip = self.commit_ticket(repo, t0a, t1)
            capture = self.write_capture_tools(root)

            output = self.run_check(repo, self.make_context(repo, t0a, tip, str(remote)), capture)

            self.assert_merge_tree_baseline(repo, t0a, m, t1, capture, output, tip=tip)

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
            tip = self.commit_ticket(repo, t0a, t1)
            capture = self.write_capture_tools(root)

            output = self.run_check(repo, self.make_context(repo, t0a, tip, str(remote)), capture)

            self.assert_merge_tree_baseline(repo, t0a, m, t1, capture, output, tip=tip)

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
            tip = self.commit_ticket(repo, c0, t1)
            capture = self.write_capture_tools(root)

            self.run_check(repo, self.make_context(repo, t0a, tip, str(remote)), capture)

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
            tip = self.commit_ticket(repo, t0a, t1)
            capture = self.write_capture_tools(root)

            self.run_check(repo, self.make_context(repo, t0a, tip, str(remote)), capture)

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


    def test_advisory_finding_registers_in_notes_without_feedback_or_scoring(self):
        files, output = self.run_capture_scenario(
            extra_env=fake_lane_env([ADVISORY_FINDING]),
            ticket_findings=[ADVISORY_FINDING],
        )

        self.assertNotIn(
            "pi-review-gate-feedback.md", files,
            "P2/P3 findings are registered in ticket notes and never enter the feedback session",
        )
        state = json.loads(files["jev-state.json"])
        self.assert_slim_jev_state(state, ZERO_FINDING_OUTPUT)
        self.assertNotIn(
            ADVISORY_FINDING["evidence"],
            files["jev-state.json"],
            "raw review evidence must stay out of the JEV input",
        )
        self.assertNotIn(
            ADVISORY_FINDING["summary"],
            files["jev-state.json"],
            "P2/P3 notes are registered for merge review but never sent to JEV scoring",
        )
        self.assertIn("PASS review-gate", output)

    def test_zero_findings_skip_the_feedback_session(self):
        files, _ = self.run_capture_scenario()

        self.assertNotIn("pi-review-gate-feedback.md", files)
        self.assertIn("pi-review-gate-mechanical.md", files, "the lane sessions must still run")
        state = json.loads(files["jev-state.json"])
        self.assert_slim_jev_state(state, ZERO_FINDING_OUTPUT)

    P1_FINDING = {
        "rule_id": "R-601",
        "priority": "P1",
        "path": "change.cc",
        "line": 1,
        "summary": "error swallowed at the wrong layer",
        "evidence": "the return code is dropped before the caller can react",
    }

    P1_FINDING_SECOND = {
        "rule_id": "R-601",
        "priority": "P1",
        "path": "change.cc",
        "line": 2,
        "summary": "partial failure loses the later write",
        "evidence": "the loop continues after a failed flush",
    }

    def test_lane_fail_without_findings_is_not_masked_by_other_lanes_notes(self):
        env = dict(fake_lane_env([ADVISORY_FINDING]))
        env["BBT_REVIEW_FAKE_BY_LANE"] = json.dumps({
            "lifecycle": {"verdict": "fail", "findings": []},
        })
        files, _ = self.run_capture_scenario(
            extra_env=env,
            expect=RuleFail,
            ticket_findings=[ADVISORY_FINDING],
        )
        self.assertNotIn(
            "jev-state.json", files,
            "a lane failing without findings must stop the merge even when another lane only reports notes",
        )

    def test_stale_ticket_p1_is_scored_with_ticket_source_without_live_findings(self):
        files, output = self.run_capture_scenario(
            extra_env=fake_lane_env([self.P1_FINDING]),
            ticket_findings=[self.P1_FINDING, self.P1_FINDING_SECOND],
        )

        self.assertIn("PASS review-gate", output)
        states = [
            json.loads(files[f"jev-state-{number}.json"])["output"]
            for number in range(3)
        ]
        self.assertEqual([state["kind"] for state in states], ["coverage", "p1", "p1"])
        live, stale = states[1], states[2]
        self.assertEqual(live["line"], self.P1_FINDING["line"])
        self.assertNotIn("source", live, "a finding still alive in this round is scored as-is, without the ticket-only marker")
        self.assertEqual(stale["line"], self.P1_FINDING_SECOND["line"])
        self.assertEqual(stale["source"], "ticket")
        self.assertNotIn(
            self.P1_FINDING_SECOND["evidence"],
            files["jev-state-2.json"],
            "stale ticket entries are scored from the ticket record, not from new review evidence",
        )

    def test_stale_ticket_p1_low_score_blocks_push(self):
        low = {
            "status": "ok", "action": "continue",
            "scores": {"grounding": 0.5, "response": 0.9},
            "answers": {"grounding": {"confidence": 0.9}, "response": {"confidence": 0.9}},
        }
        env = dict(fake_lane_env([self.P1_FINDING]))
        env["BBT_REVIEW_FAKE_JEV_BY_KIND"] = json.dumps({
            "coverage": self.HIGH_JEV,
            "p1": {"by_line": {"1": self.HIGH_JEV, "2": low}},
        })
        files, _ = self.run_capture_scenario(
            extra_env=env,
            expect=RuleFail,
            ticket_findings=[self.P1_FINDING, self.P1_FINDING_SECOND],
        )
        state = json.loads(files["jev-state.json"])["output"]
        self.assertEqual(state["kind"], "p1")
        self.assertEqual(state["line"], self.P1_FINDING_SECOND["line"])
        self.assertEqual(state["source"], "ticket")

    def test_added_ticket_only_push_scores_p1_without_rerunning_review(self):
        with tempfile.TemporaryDirectory(prefix="bbt-review-feedback-test-") as raw:
            root = Path(raw)
            repo, base, code = self.build_change_repo(root)
            tip = self.commit_ticket(repo, base, code, [self.P1_FINDING])
            capture = self.write_capture_tools(root)
            # The code commit is already published; only the ticket commit is new in this push.
            context = self.make_context(repo, code, tip)
            self.run_check(repo, context, capture)
            files = {path.name: path.read_text(encoding="utf-8") for path in capture.iterdir()}

        self.assertNotIn(
            "pi-review-gate-mechanical.md", files,
            "a ticket-only addition must be scored directly, without rerunning the code review",
        )
        self.assertEqual(
            [name for name in files if name.startswith("jev-state-")],
            ["jev-state-0.json"],
            "exactly one P1 candidate must be scored for the added ticket",
        )
        state = json.loads(files["jev-state-0.json"])["output"]
        self.assertEqual(state["kind"], "p1")
        self.assertEqual(state["source"], "ticket")
        self.assertEqual(state["line"], self.P1_FINDING["line"])

    def test_registered_p1_skips_feedback_and_gets_scored_per_item(self):
        files, output = self.run_capture_scenario(
            extra_env=fake_lane_env([self.P1_FINDING]),
            ticket_findings=[self.P1_FINDING],
        )

        self.assertNotIn(
            "pi-review-gate-feedback.md", files,
            "already recorded P1 findings are read from the ticket, never re-annotated",
        )
        state = json.loads(files["jev-state.json"])
        # The P1 scoring request runs after coverage, so its state file is the last capture.
        self.assert_slim_jev_state(state, {
            "kind": "p1",
            **{key: self.P1_FINDING[key] for key in ("rule_id", "priority", "path", "line", "summary")},
            "decision": "wontfix",
            "reason": "记录合并前需人工核对的既有风险",
            "ticket_summary": self.P1_FINDING["summary"],
        })
        self.assertIn("PASS review-gate", output)

    HIGH_JEV = {
        "status": "ok", "action": "continue",
        "scores": {"grounding": 0.9, "response": 0.9},
        "answers": {"grounding": {"confidence": 0.9}, "response": {"confidence": 0.9}},
    }

    def test_p1_decisions_land_in_their_ticket_groups(self):
        reasons = {
            "accept": "认可待修，合并前由后续提交修复",
            "reject": "调用方从不以空输入触发该路径，判断不成立",
            "wontfix": "属实但本次保留，合并时需人工核对",
        }
        for decision in ("accept", "reject", "wontfix"):
            with self.subTest(decision):
                finding = {**self.P1_FINDING, "decision": decision, "reason": reasons[decision]}
                files, output = self.run_capture_scenario(
                    extra_env=fake_lane_env([self.P1_FINDING]),
                    ticket_findings=[finding],
                )
                self.assertIn("PASS review-gate", output)
                state = json.loads(files["jev-state.json"])
                self.assertEqual(state["output"]["decision"], decision)

    def test_ticket_groups_and_drafts_do_not_pass(self):
        cases = {
            "accept in explained group": [
                {**self.P1_FINDING, "decision": "accept", "reason": "认可待修",
                 "group": "explained_p1"}
            ],
            "wontfix in unresolved group": [
                {**self.P1_FINDING, "decision": "wontfix", "reason": "属实但本次保留",
                 "group": "unresolved_p1"}
            ],
        }
        for name, findings in cases.items():
            with self.subTest(name):
                files, _ = self.run_capture_scenario(
                    extra_env=fake_lane_env([self.P1_FINDING]),
                    expect=RuleFail,
                    ticket_findings=findings,
                )
                self.assertNotIn(
                    "jev-state.json", files,
                    "an invalid or missing ticket must stop before any JEV scoring request",
                )

    def test_uncommitted_ticket_draft_does_not_pass(self):
        files, _ = self.run_capture_scenario(
            extra_env=fake_lane_env([self.P1_FINDING]),
            expect=RuleFail,
            draft_findings=[self.P1_FINDING],
        )
        self.assertNotIn(
            "jev-state.json", files,
            "a ticket written to the worktree but never committed must stop before any JEV scoring request",
        )

    def p1_scoring_env(self, low_payload):
        env = dict(fake_lane_env([self.P1_FINDING, self.P1_FINDING_SECOND]))
        env["BBT_REVIEW_FAKE_JEV_BY_KIND"] = json.dumps({
            "coverage": self.HIGH_JEV,
            "p1": {"by_line": {"1": self.HIGH_JEV, "2": low_payload}},
        })
        return env

    def test_p1_scoring_blocks_on_low_score_even_with_high_confidence(self):
        low = {
            "status": "ok", "action": "continue",
            "scores": {"grounding": 0.5, "response": 0.9},
            "answers": {"grounding": {"confidence": 0.9}, "response": {"confidence": 0.9}},
        }
        files, _ = self.run_capture_scenario(
            extra_env=self.p1_scoring_env(low),
            expect=RuleFail,
            ticket_findings=[self.P1_FINDING, self.P1_FINDING_SECOND],
        )
        # Coverage passed and a high-score P1 preceded it, yet the low-score P1 still blocks.
        state = json.loads(files["jev-state.json"])
        self.assertEqual(state["output"]["kind"], "p1")
        self.assertEqual(state["output"]["line"], self.P1_FINDING_SECOND["line"])

    def test_p1_scoring_blocks_on_low_confidence_even_with_high_scores(self):
        low = {
            "status": "ok", "action": "continue",
            "scores": {"grounding": 0.9, "response": 0.9},
            "answers": {"grounding": {"confidence": 0.9}, "response": {"confidence": 0.2}},
        }
        files, _ = self.run_capture_scenario(
            extra_env=self.p1_scoring_env(low),
            expect=RuleFail,
            ticket_findings=[self.P1_FINDING, self.P1_FINDING_SECOND],
        )
        state = json.loads(files["jev-state.json"])
        self.assertEqual(state["output"]["kind"], "p1")
        self.assertEqual(state["output"]["line"], self.P1_FINDING_SECOND["line"])

    def test_jev_reading_validation(self):
        review = {
            "verdict": "pass",
            "checked": ["[mechanical] check"],
            "not_checked": [],
            "verification_gaps": [],
            "findings": [],
        }
        cases = {
            "missing grounding score": {
                "status": "ok", "action": "continue",
                "scores": {"response": 0.9},
                "answers": {"grounding": {"confidence": 0.9}, "response": {"confidence": 0.9}},
            },
            "out of range score": {
                "status": "ok", "action": "continue",
                "scores": {"grounding": 1.5, "response": 0.9},
                "answers": {"grounding": {"confidence": 0.9}, "response": {"confidence": 0.9}},
            },
            "invalid confidence": {
                "status": "ok", "action": "continue",
                "scores": {"grounding": 0.9, "response": 0.9},
                "answers": {"grounding": {"confidence": True}, "response": {"confidence": 0.9}},
            },
            "missing confidence": {
                "status": "ok", "action": "continue",
                "scores": {"grounding": 0.9, "response": 0.9},
                "answers": {"response": {"confidence": 0.9}},
            },
        }
        for name, payload in cases.items():
            with self.subTest(name):
                captured = self.patch_jev_run(payload=json.dumps(payload))
                with self.assertRaises(review_gate.GateError):
                    review_gate.run_jev(review, [], 30)
                self.assertEqual(len(captured), 1, "the reading check must run against the real response")

    def patch_jev_run(self, payload=None):
        calls = []

        def fake_run(command, **kwargs):
            state_arg = command[command.index("--state") + 1]
            calls.append((json.loads(Path(state_arg).read_text(encoding="utf-8")), command))
            return subprocess.CompletedProcess(command, 0, stdout=payload or '{"status": "ok", "action": "continue", '
                                            '"scores": {"grounding": 0.9, "response": 0.9}, '
                                            '"answers": {"grounding": {"confidence": 0.9}, '
                                            '"response": {"confidence": 0.9}}}', stderr="")

        original_run = review_gate.run
        review_gate.run = fake_run
        self.addCleanup(setattr, review_gate, "run", original_run)
        return calls

    def test_jev_state_samples_and_truncates_checked_examples_and_limitations(self):
        padded = "[mechanical] " + "x" * 400
        review = {
            "verdict": "pass",
            "checked": [
                "[mechanical] first mechanical check",
                padded,
                "[mechanical] third mechanical check",
                "[mechanical] fourth mechanical check",
                "[contract] contract check",
                "[lifecycle] lifecycle check",
                "[behavior] behavior check",
                "[extra] extra check",
            ],
            "not_checked": [
                "[mechanical] mechanical limitation",
                "[mechanical] second mechanical limitation",
                "[contract] contract limitation",
            ],
            "verification_gaps": [
                "[mechanical] first mechanical gap",
                "[mechanical] second mechanical gap",
                "[lifecycle] lifecycle verification gap",
                "[behavior] behavior verification gap",
                "[extra] extra verification gap",
            ],
            "findings": [],
        }
        captured = self.patch_jev_run()

        review_gate.run_jev(review, [], 30)

        self.assertEqual(len(captured), 1)
        state, _ = captured[0]
        expected_output = {
            "kind": "coverage",
            "checked_count": len(review["checked"]),
            "checked_examples": [
                "[mechanical] first mechanical check",
                padded.strip()[:240],
                "[mechanical] third mechanical check",
                "[contract] contract check",
                "[lifecycle] lifecycle check",
                "[behavior] behavior check",
            ],
            "not_checked_count": len(review["not_checked"]),
            "verification_gap_count": len(review["verification_gaps"]),
            "limitations": [
                "[mechanical] mechanical limitation",
                "[contract] contract limitation",
            ],
            "verification_gaps": review["verification_gaps"],
        }
        self.assert_slim_jev_state(state, expected_output)

    def test_empty_checked_examples_refuses_jev_before_the_request(self):
        review = {
            "verdict": "pass",
            "checked": [],
            "not_checked": [],
            "verification_gaps": [],
            "findings": [],
        }

        def forbidden_run(command, **kwargs):
            raise AssertionError("empty checked evidence must never reach the JEV process")

        original_run = review_gate.run
        review_gate.run = forbidden_run
        try:
            with self.assertRaises(review_gate.GateError):
                review_gate.run_jev(review, [], 30)
        finally:
            review_gate.run = original_run

    def test_merge_rejects_a_lane_without_checked_evidence(self):
        mechanical = next(lane for lane in review_gate.REVIEW_LANES if lane["id"] == "mechanical")
        contract = next(lane for lane in review_gate.REVIEW_LANES if lane["id"] == "contract")

        def lane_review(checked):
            return {
                "schema_version": 1,
                "verdict": "pass",
                "findings": [],
                "checked": checked,
                "not_checked": [],
                "verification_gaps": [],
            }

        for name, checked in (("empty list", []), ("whitespace only", ["   "])):
            with self.subTest(name):
                with self.assertRaises(review_gate.GateError) as failure:
                    review_gate.merge_lane_reviews([
                        (mechanical, lane_review(checked)),
                        (contract, lane_review(["real check"])),
                    ])
                self.assertIn("[mechanical] review lane has no checked evidence", str(failure.exception))

    def test_over_budget_state_refuses_jev_before_the_request(self):
        gap_body = "未运行集成验证因为测试环境缺少真实的依赖服务" * 6
        review = {
            "verdict": "pass",
            "checked": ["[mechanical] check"],
            "not_checked": [],
            "verification_gaps": [f"[behavior] {gap_body}"] * review_gate.JEV_MAX_LIST_ITEMS,
            "findings": [],
        }
        for gap in review["verification_gaps"]:
            self.assertLessEqual(len(gap), 200, "test setup must stay under the per-gap limit")
        self.assertLessEqual(len(review["verification_gaps"]), review_gate.JEV_MAX_LIST_ITEMS)
        self.assertGreater(
            len(json.dumps({"verification_gaps": review["verification_gaps"]}, ensure_ascii=True)),
            review_gate.JEV_STATE_BUDGET,
            "test setup must blow the budget through many short escaped entries, not one giant entry",
        )

        captured = self.patch_jev_run()
        with self.assertRaises(review_gate.GateError) as failure:
            review_gate.run_jev(review, [], 30)

        self.assertIn("input budget", str(failure.exception))
        self.assertEqual(captured, [])

    def test_too_many_verification_gaps_refuses_jev_before_the_request(self):
        review = {
            "verdict": "pass",
            "checked": ["[mechanical] check"],
            "not_checked": [],
            "verification_gaps": [f"[behavior] gap {number}" for number in range(review_gate.JEV_MAX_LIST_ITEMS + 1)],
            "findings": [],
        }

        captured = self.patch_jev_run()
        with self.assertRaises(review_gate.GateError) as failure:
            review_gate.run_jev(review, [], 30)

        self.assertIn("verification gaps", str(failure.exception))
        self.assertEqual(captured, [])

    def test_verification_gap_counts_and_lengths_at_the_boundaries(self):
        def review_with(gaps):
            return {
                "verdict": "pass",
                "checked": ["[mechanical] check"],
                "not_checked": [],
                "verification_gaps": gaps,
                "findings": [],
            }

        captured = self.patch_jev_run()
        limit_gaps = [f"[behavior] gap {number}" for number in range(review_gate.JEV_MAX_LIST_ITEMS)]
        review_gate.run_jev(review_with(limit_gaps), [], 30)

        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][0]["output"]["verification_gaps"], limit_gaps)

        exact = "[behavior] " + "x" * (review_gate.JEV_GAP_MAX_CHARS - len("[behavior] "))
        captured.clear()
        review_gate.run_jev(review_with([exact]), [], 30)

        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][0]["output"]["verification_gaps"], [exact])

        inflated = "x" * (review_gate.JEV_GAP_MAX_CHARS - 2) + "⑴"
        self.assertLessEqual(len(inflated), review_gate.JEV_GAP_MAX_CHARS)
        self.assertEqual(
            len(unicodedata.normalize("NFKC", inflated)), review_gate.JEV_GAP_MAX_CHARS + 1,
            "test setup must blow the cap only after NFKC normalization",
        )
        captured.clear()
        with self.assertRaises(review_gate.GateError) as failure:
            review_gate.run_jev(review_with([inflated]), [], 30)

        self.assertIn(str(review_gate.JEV_GAP_MAX_CHARS), str(failure.exception))
        self.assertEqual(captured, [])

    def test_jev_policy_defaults_to_shared_file_and_env_overrides(self):
        review = {
            "verdict": "pass",
            "checked": ["[mechanical] check"],
            "not_checked": [],
            "verification_gaps": [],
            "findings": [],
        }
        policies = []

        def fake_run(command, **kwargs):
            policies.append(command[command.index("--policy") + 1])
            return subprocess.CompletedProcess(command, 0, stdout='{"status": "ok", "action": "continue", '
                                            '"scores": {"grounding": 0.9, "response": 0.9}, '
                                            '"answers": {"grounding": {"confidence": 0.9}, '
                                            '"response": {"confidence": 0.9}}}', stderr="")

        original_run = review_gate.run
        review_gate.run = fake_run
        old_policy = os.environ.pop("BBT_REVIEW_JEV_POLICY", None)
        try:
            review_gate.run_jev(review, [], 30)
            os.environ["BBT_REVIEW_JEV_POLICY"] = "custom-policy"
            review_gate.run_jev(review, [], 30)
        finally:
            review_gate.run = original_run
            if old_policy is None:
                os.environ.pop("BBT_REVIEW_JEV_POLICY", None)
            else:
                os.environ["BBT_REVIEW_JEV_POLICY"] = old_policy

        self.assertEqual(len(policies), 2)
        default_policy = policies[0]
        self.assertTrue(os.path.isabs(default_policy), "the default JEV policy must be an absolute path")
        self.assertEqual(
            Path(default_policy).parts[-3:],
            ("rules", "review-gate", "review-score.json"),
            "the default JEV policy must be the shared review-score.json",
        )
        self.assertEqual(Path(default_policy).resolve(), review_gate.REVIEW_SCORE_POLICY)
        self.assertEqual(policies[1], "custom-policy", "the env override must replace the default policy")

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
                env = dict(fake_lane_env([self.P1_FINDING]))
                env["BBT_REVIEW_FAKE_FEEDBACK"] = feedback
                files, _ = self.run_capture_scenario(extra_env=env, expect=review_gate.GateError)

                self.assertIn("pi-review-gate-feedback.md", files)
                self.assertNotIn("jev-state.json", files, "unusable feedback must refuse the JEV scoring request")

    def test_hard_findings_block_before_feedback_and_jev(self):
        hard_finding = {
            "rule_id": "R-601",
            "priority": "P0",
            "path": "change.cc",
            "line": 1,
            "summary": "error swallowed at the wrong layer",
            "evidence": "the return code is dropped before the caller can react",
        }
        files, _ = self.run_capture_scenario(extra_env=fake_lane_env([hard_finding]), expect=RuleFail)

        self.assertNotIn("pi-review-gate-feedback.md", files)
        self.assertNotIn("jev-state.json", files, "a P0 finding must block before the JEV scoring request")

    def test_fail_verdict_without_findings_blocks_before_jev(self):
        files, _ = self.run_capture_scenario(extra_env=fake_lane_env([], verdict="fail"), expect=RuleFail)

        self.assertNotIn("pi-review-gate-feedback.md", files)
        self.assertNotIn("jev-state.json", files, "a fail verdict without findings must block before the JEV scoring request")

    def test_non_cxx_prompt_avoids_caller_search_contradiction_and_converges(self):
        lane = next(item for item in review_gate.REVIEW_LANES if item["id"] == "behavior")
        non_cxx = review_gate.build_prompt(
            Path("/tmp/does-not-exist"), "base", "head",
            ["tools/change-impact/qa-brief.sh", "README.md"], "diff", {}, lane,
        )
        self.assertIn("不要寻找 C++ 调用方", non_cxx)
        self.assertNotIn("搜索调用方和兄弟路径", non_cxx)
        self.assertNotIn("必须检查变更文件以及相关调用方或兄弟路径", non_cxx)
        self.assertIn("立即返回 JSON", non_cxx)
        self.assertIn("尽快返回 JSON", non_cxx)

        cxx = review_gate.build_prompt(
            Path("/tmp/does-not-exist"), "base", "head",
            ["src/worker.cc"], "diff", {}, lane,
        )
        self.assertIn("直接调用方和兄弟路径", cxx)
        self.assertIn("尽快返回 JSON", cxx)

    def test_check_uses_per_rule_timeout_override(self):
        observed_timeouts = []
        original_lanes = review_gate.run_lane_reviews
        original_jev = review_gate.run_jev

        def fake_lanes(snapshot, base, head, changed, diff, lint_report, timeout):
            observed_timeouts.append(("lanes", timeout))
            return [(review_gate.REVIEW_LANES[0], {
                "schema_version": 1,
                "verdict": "pass",
                "findings": [],
                "checked": ["diff"],
                "not_checked": [],
                "verification_gaps": [],
            })]

        def fake_jev(review, p1s, timeout):
            observed_timeouts.append(("jev", timeout))
            return {
                "status": "ok",
                "action": "continue",
                "scores": {"overall": 0.9, "grounding": 0.9, "response": 0.9},
                "answers": {"grounding": {"confidence": 0.9}, "response": {"confidence": 0.9}},
            }

        review_gate.run_lane_reviews = fake_lanes
        review_gate.run_jev = fake_jev
        try:
            with tempfile.TemporaryDirectory(prefix="bbt-review-timeout-test-") as raw:
                root = Path(raw)
                repo, base, head = self.build_change_repo(root)
                ctx = self.make_context(repo, base, head)
                ctx["config"] = {
                    "timeout_seconds": 60,
                    "rules": {"review-gate": {"timeout_seconds": 300}},
                }
                old_cwd = os.getcwd()
                try:
                    os.chdir(repo)
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(review_gate.check(ctx), 0)
                finally:
                    os.chdir(old_cwd)
        finally:
            review_gate.run_lane_reviews = original_lanes
            review_gate.run_jev = original_jev

        self.assertEqual(observed_timeouts, [("lanes", 300), ("jev", 300)])


if __name__ == "__main__":
    unittest.main()
