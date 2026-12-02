from pathlib import Path
import sys
from contextlib import redirect_stdout
import json
from io import StringIO
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_report import ReportError, validate_report


class CheckReportTest(unittest.TestCase):
    def report(self, *, partial=None, findings=None):
        return {
            "schema_version": 1,
            "coverage": {
                "files_scanned": 3,
                "partial_files": partial or [],
            },
            "findings": findings or [],
        }

    def test_clean_report(self):
        files, partial, findings = validate_report(self.report(), 0)
        self.assertEqual((files, partial, findings), (3, [], []))

    def test_lexical_gap_matches_partial_file(self):
        finding = {
            "file": "src/macro.cc",
            "rule": "T000",
            "message": "incomplete: preprocessor branches/macros not expanded",
        }
        result = validate_report(
            self.report(partial=["src/macro.cc"], findings=[finding]), 2)
        self.assertEqual(result[1], ["src/macro.cc"])

    def test_unknown_t000_gap_fails_closed(self):
        finding = {
            "file": "src/bad.cc",
            "rule": "T000",
            "message": "incomplete: parser gave up",
        }
        with self.assertRaises(ReportError):
            validate_report(self.report(partial=["src/bad.cc"], findings=[finding]), 2)

    def test_status_and_partial_must_agree(self):
        with self.assertRaises(ReportError):
            validate_report(self.report(partial=["src/macro.cc"]), 0)

    def test_report_keeps_coverage_and_candidates_distinct(self):
        findings = [
            {
                "file": "src/macro.cc",
                "rule": "T000",
                "message": "incomplete: preprocessor branches/macros not expanded",
            },
            {
                "file": "src/name.cc",
                "rule": "func-naming",
                "message": "candidate Foo: [first-word] review",
            },
        ]
        files, partial, result = validate_report(
            self.report(partial=["src/macro.cc"], findings=findings), 2)
        self.assertEqual(files, 3)
        self.assertEqual(partial, ["src/macro.cc"])
        self.assertEqual(sum(row["rule"] != "T000" for row in result), 1)

    def test_unknown_coverage_rule_shape_fails_closed(self):
        finding = {
            "file": "src/parser.cc",
            "rule": "T900",
            "message": "parser gap",
        }
        report = self.report(partial=["src/parser.cc"], findings=[finding])
        report["coverage_rules"] = ["T000", "T900"]
        with self.assertRaises(ReportError):
            validate_report(report, 2)

    def test_main_reports_candidate_and_coverage_counts(self):
        report = self.report(
            partial=["src/macro.cc"],
            findings=[
                {
                    "file": "src/macro.cc",
                    "rule": "T000",
                    "message": "incomplete: preprocessor branches/macros not expanded",
                },
                {
                    "file": "src/name.cc",
                    "rule": "func-naming",
                    "message": "candidate Foo: [first-word] review",
                },
            ],
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text(json.dumps(report), encoding="utf-8")
            output = StringIO()
            with redirect_stdout(output):
                from check_report import main
                status = main(["check_report.py", str(path), "2"])
        self.assertEqual(status, 0)
        self.assertIn("findings=2, candidates=1, coverage_gaps=1", output.getvalue())


if __name__ == "__main__":
    unittest.main()
