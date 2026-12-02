#!/usr/bin/env python3
"""Validate a lexical lint report and its process status."""

import json
import re
import sys
from collections import Counter
from pathlib import Path


LEXICAL_GAP = re.compile(
    r"incomplete: (?:unterminated or unsupported literal/comment|"
    r"preprocessor branches/macros not expanded|unmatched delimiter|"
    r"unclosed delimiter|unclassified member of [A-Za-z_][A-Za-z_0-9]*|"
    r"unsupported type declaration)"
)


class ReportError(ValueError):
    """The lint process did not produce a trustworthy coverage report."""


def validate_report(report, status):
    if not isinstance(report, dict) or report.get("schema_version") != 1:
        raise ReportError("invalid lint report schema")
    coverage = report.get("coverage")
    findings = report.get("findings")
    if not isinstance(coverage, dict) or not isinstance(findings, list):
        raise ReportError("lint report is missing coverage or findings")
    files = coverage.get("files_scanned")
    partial = coverage.get("partial_files")
    if not isinstance(files, int) or files <= 0:
        raise ReportError("lint coverage scanned no C++ files")
    if not isinstance(partial, list) or any(not isinstance(path, str) or not path for path in partial):
        raise ReportError("lint report has invalid partial_files")
    coverage_rules = report.get("coverage_rules", ["T000"])
    if (not isinstance(coverage_rules, list)
            or any(not isinstance(rule, str) or not rule for rule in coverage_rules)
            or "T000" not in coverage_rules):
        raise ReportError("lint report has invalid coverage_rules")
    if status not in (0, 2):
        raise ReportError(f"lint failed with status {status}")

    gaps = set()
    for finding in findings:
        if not isinstance(finding, dict):
            raise ReportError("lint report has an invalid finding")
        path = finding.get("file")
        rule = finding.get("rule")
        message = finding.get("message")
        if (not isinstance(path, str) or not path or not isinstance(rule, str) or not rule
                or not isinstance(message, str) or not message):
            raise ReportError("lint report has an invalid finding")
        if rule in coverage_rules:
            if rule == "T000" and not LEXICAL_GAP.fullmatch(message):
                raise ReportError("T000 reported an input error or unknown coverage gap")
            if rule != "T000" and not message.startswith("incomplete: "):
                raise ReportError(f"{rule} reported an unknown coverage gap")
            gaps.add(path)

    if set(partial) != gaps or (status == 2) != bool(gaps):
        raise ReportError("lint coverage and exit status do not match findings")
    summary = report.get("summary")
    if summary is not None:
        expected_summary = {
            "findings": len(findings),
            "candidate_findings": sum(finding["rule"] not in coverage_rules for finding in findings),
            "coverage_findings": sum(finding["rule"] in coverage_rules for finding in findings),
        }
        if summary != expected_summary:
            raise ReportError("lint report summary does not match findings")
    for key, predicate in (
            ("candidate_counts", lambda rule: rule not in coverage_rules),
            ("coverage_counts", lambda rule: rule in coverage_rules)):
        counts = report.get(key)
        if counts is not None:
            expected = dict(Counter(finding["rule"] for finding in findings if predicate(finding["rule"])))
            if counts != expected:
                raise ReportError(f"lint report {key} does not match findings")
    return files, partial, findings


def main(argv):
    if len(argv) != 3:
        print("usage: check_report.py REPORT STATUS", file=sys.stderr)
        return 2
    try:
        report = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        status = int(argv[2])
        files, partial, findings = validate_report(report, status)
    except (OSError, ValueError, ReportError) as error:
        print(f"lint report: {error}", file=sys.stderr)
        return 2
    if partial:
        print(f"::warning::lint coverage incomplete: {len(partial)} of {files} C++ files")
    coverage_rules = set(report.get("coverage_rules", ["T000"]))
    candidates = sum(finding["rule"] not in coverage_rules for finding in findings)
    print(f"lint coverage: files={files}, partial={len(partial)}, "
          f"findings={len(findings)}, candidates={candidates}, "
          f"coverage_gaps={len(findings) - candidates}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
