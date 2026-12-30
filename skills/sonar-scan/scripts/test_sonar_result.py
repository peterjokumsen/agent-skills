"""Offline tests for the versioned local Sonar result evaluator."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("sonar_result.py")
SHA_A = "a" * 40
SHA_B = "b" * 40
DIGEST_A = "1" * 64
DIGEST_B = "2" * 64


def finding(key="issue-1", **overrides):
    item = {
        "key": key,
        "rule": "example:Rule",
        "type": "CODE_SMELL",
        "severity": "MAJOR",
        "file": "src/example.py",
        "line": 12,
        "message": "Simplify this expression.",
        "link": "https://sonar.example/project/issues?id=project&issues=" + key,
    }
    item.update(overrides)
    return item


def result(mode="preflight", status="passed"):
    exit_code = {
        "passed": 0, "invalid": 1, "blocked": 2,
        "unavailable": 3, "gate-failed": 4, "findings": 5,
    }[status]
    data = {
        "schemaVersion": 1,
        "contract": "sonar-local-result",
        "mode": mode,
        "status": status,
        "exitCode": exit_code,
        "advisory": True,
        "generatedAt": "2026-12-30T12:00:00Z",
        "candidate": {
            "commitSha": SHA_A,
            "branch": "feature/example",
            "clean": True,
            "baseline": {"branch": "main", "commitSha": SHA_B},
        },
        "project": {
            "key": "example_project",
            "organization": "example-org",
            "hostUrl": "https://sonar.example",
            "targetBranch": "local-aaaaaaaaaaaa-0123456789abcdef",
            "namespacePrefix": "local-",
        },
        "submission": {
            "requested": False,
            "uploadAttempted": False,
            "authConfigured": True,
        },
        "scope": {
            "coverage": "full",
            "reports": [
                {
                    "language": "go",
                    "path": "coverage/go/coverage.out",
                    "status": "available",
                    "bytes": 321,
                    "sha256": DIGEST_A,
                },
                {
                    "language": "javascript",
                    "path": "coverage/web/coverage.info",
                    "status": "available",
                    "bytes": 654,
                    "sha256": DIGEST_B,
                },
            ],
        },
        "task": None,
        "gate": {
            "status": "not-evaluated",
            "rawStatus": "",
            "conditions": [],
        },
        "findingsStatus": "not-evaluated",
        "findingsTotal": 0,
        "findings": [],
        "diagnostics": [],
        "limitations": [
            "Advisory local preflight only; required CI jobs and exact-head "
            "checks remain authoritative."
        ],
    }
    if mode == "submit":
        data["submission"] = {
            "requested": True,
            "uploadAttempted": True,
            "authConfigured": True,
        }
        data["task"] = {
            "id": "task-1",
            "status": "SUCCESS",
            "analysisId": "analysis-1",
        }
        data["gate"] = {
            "status": "passed",
            "rawStatus": "OK",
            "conditions": [{
                "metricKey": "new_coverage",
                "status": "OK",
                "actualValue": "88.5",
                "errorThreshold": "80",
                "comparator": "LT",
            }],
        }
        data["findingsStatus"] = "available"
        if status == "gate-failed":
            data["gate"]["status"] = "failed"
            data["gate"]["rawStatus"] = "ERROR"
        if status == "findings":
            data["findings"] = [finding()]
            data["findingsTotal"] = 1
        if status == "unavailable":
            data["findingsStatus"] = "unavailable"
    return data


def run_cli(data=None, args=(), env=None, raw=None):
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "result.json"
        if raw is not None:
            path.write_text(raw, encoding="utf-8")
        elif data is not None:
            path.write_text(json.dumps(data), encoding="utf-8")
        full_env = os.environ.copy()
        if env:
            full_env.update(env)
        command = [
            sys.executable, str(SCRIPT),
            "--repo-root", temp, "--result", "result.json", *args,
        ]
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=10, env=full_env
        )
        report = json.loads(completed.stdout)
        return completed, report


class ResultEvaluationTests(unittest.TestCase):
    def test_preflight_ready_is_advisory_not_analysis_pass(self):
        completed, report = run_cli(result(), args=["--runner-exit-code", "0"])
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(report["classification"], "preflight-ready")
        self.assertTrue(report["advisory"])
        self.assertFalse(report["authoritative"])
        self.assertTrue(report["scope"]["complete"])
        self.assertIn("no cloud analysis ran", report["summary"])

    def test_submitted_analysis_pass_is_still_advisory(self):
        data = result("submit", "passed")
        completed, report = run_cli(data, args=["--runner-exit-code", "0"])
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(report["classification"], "analysis-passed")
        self.assertFalse(report["authoritative"])
        self.assertEqual(report["gate"]["status"], "passed")
        self.assertIn("Not authoritative PR evidence", report["summary"])

    def test_findings_output_is_concise_and_sanitized(self):
        data = result("submit", "findings")
        data["findings"][0] = finding(
            link="https://user:pass@sonar.example/issues?"
                 "issues=1&token=private-value#fragment",
            message="Avoid token=private-value and Authorization: Bearer secret",
        )
        completed, report = run_cli(data, args=["--runner-exit-code", "5"])
        self.assertEqual(completed.returncode, 5)
        self.assertEqual(report["classification"], "findings")
        self.assertEqual(report["findings"][0]["location"],
                         "src/example.py:12")
        self.assertEqual(report["findings"][0]["rule"], "example:Rule")
        dumped = json.dumps(report)
        self.assertNotIn("private-value", dumped)
        self.assertNotIn("user:pass", dumped)
        self.assertNotIn("fragment", dumped)

    def test_gate_failed_reports_conditions_and_exit_4(self):
        data = result("submit", "gate-failed")
        completed, report = run_cli(data, args=["--runner-exit-code", "4"])
        self.assertEqual(completed.returncode, 4)
        self.assertEqual(report["classification"], "gate-failed")
        self.assertEqual(report["gate"]["conditions"][0]["metricKey"],
                         "new_coverage")

    def test_blocked_missing_or_rejected_credentials(self):
        for code in ("auth-missing", "auth-rejected"):
            with self.subTest(code=code):
                data = result("submit", "blocked")
                data["submission"]["authConfigured"] = False
                data["submission"]["uploadAttempted"] = False
                data["scope"]["coverage"] = "unavailable"
                data["scope"]["reports"] = []
                data["diagnostics"] = [{
                    "code": code,
                    "severity": "error",
                    "message": "Developer credential is missing or rejected.",
                }]
                completed, report = run_cli(data, args=["--runner-exit-code", "2"])
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(report["classification"], "blocked")
                self.assertEqual(report["diagnostics"][0]["code"], code)

    def test_plan_isolation_unavailable_is_blocked(self):
        data = result("submit", "blocked")
        data["diagnostics"] = [{
            "code": "plan-isolation-unavailable",
            "severity": "error",
            "message": "Current plan cannot isolate local branch analysis.",
        }]
        completed, report = run_cli(data)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(report["classification"], "blocked")
        self.assertIn("plan-isolation-unavailable",
                      report["diagnostics"][0]["code"])

    def test_missing_or_malformed_json_is_invalid(self):
        for raw, code in (("", "malformed-json"), ("{not json", "malformed-json"),
                          ("[]", "schema-invalid")):
            with self.subTest(raw=raw, code=code):
                completed, report = run_cli(raw=raw)
                self.assertEqual(completed.returncode, 1)
                self.assertEqual(report["classification"], "invalid")
                self.assertEqual(report["error"]["code"], code)
        with tempfile.TemporaryDirectory() as temp:
            completed = subprocess.run(
                [sys.executable, str(SCRIPT), "--repo-root", temp,
                 "--result", "missing.json"],
                capture_output=True, text=True, timeout=10,
            )
        report = json.loads(completed.stdout)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(report["error"]["code"], "result-missing")

    def test_result_path_cannot_traverse_or_escape_repository_root(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            outside = Path(temp) / "outside.json"
            outside.write_text(json.dumps(result()), encoding="utf-8")
            for value in ("../outside.json", str(outside)):
                with self.subTest(value=value):
                    completed = subprocess.run(
                        [sys.executable, str(SCRIPT), "--repo-root", str(root),
                         "--result", value],
                        capture_output=True, text=True, timeout=10,
                    )
                    report = json.loads(completed.stdout)
                    self.assertEqual(completed.returncode, 1)
                    self.assertEqual(report["error"]["code"],
                                     "unsafe-result-path")

    def test_unknown_contract_versions_or_names_are_rejected(self):
        for change in (
            {"schemaVersion": 2},
            {"contract": "another-contract"},
        ):
            with self.subTest(change=change):
                data = result()
                data.update(change)
                completed, report = run_cli(data)
                self.assertEqual(completed.returncode, 1)
                self.assertEqual(report["error"]["code"], "unsupported-contract")

    def test_schema_and_exit_invariants_fail_closed(self):
        cases = []
        data = result()
        data["extra"] = True
        cases.append(data)
        data = result()
        del data["candidate"]["branch"]
        cases.append(data)
        data = result()
        data["exitCode"] = 5
        cases.append(data)
        data = result()
        data["advisory"] = False
        cases.append(data)
        data = result("submit", "findings")
        data["findingsTotal"] = 2
        cases.append(data)
        data = result()
        data["scope"]["reports"][0]["bytes"] = -1
        cases.append(data)
        for case in cases:
            with self.subTest(case=case.get("status")):
                completed, report = run_cli(case)
                self.assertEqual(completed.returncode, 1)
                self.assertEqual(report["classification"], "invalid")

    def test_runner_exit_code_mismatch_is_invalid(self):
        completed, report = run_cli(
            result(), args=["--runner-exit-code", "3"]
        )
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(report["classification"], "invalid")
        self.assertEqual(report["reasons"][0]["code"], "runner-exit-mismatch")

    def test_stale_candidate_and_provenance_mismatch(self):
        args = ["--expected-commit", "c" * 40]
        completed, report = run_cli(result(), args=args)
        self.assertEqual(completed.returncode, 3)
        self.assertEqual(report["classification"], "stale-candidate")
        self.assertIn("stale-candidate",
                      [item["code"] for item in report["reasons"]])
        for flag, value in (
            ("--expected-branch", "other-branch"),
            ("--expected-baseline-branch", "other-base"),
            ("--expected-baseline-commit", "d" * 40),
            ("--expected-project", "other_project"),
            ("--expected-organization", "other-org"),
            ("--expected-host", "https://other.example"),
            ("--expected-target", "local-aaaaaaaaaaaa-ffffffffffffffff"),
        ):
            with self.subTest(flag=flag):
                completed, report = run_cli(result(), args=[flag, value])
                self.assertEqual(completed.returncode, 3)
                self.assertEqual(report["classification"],
                                 "provenance-mismatch")

    def test_incomplete_or_partial_coverage_cannot_pass(self):
        mutations = []
        data = result()
        data["scope"]["coverage"] = "partial"
        mutations.append(data)
        data = result()
        data["scope"]["reports"].pop()
        mutations.append(data)
        data = result()
        data["scope"]["reports"][0]["status"] = "stale"
        mutations.append(data)
        data = result()
        data["scope"]["reports"][0]["bytes"] = 0
        mutations.append(data)
        data = result()
        data["scope"]["reports"][0]["sha256"] = ""
        mutations.append(data)
        data = result()
        data["scope"]["reports"][0]["path"] = "../outside.info"
        mutations.append(data)
        data = result()
        data["scope"]["reports"][1]["language"] = "go"
        mutations.append(data)
        for case in mutations:
            with self.subTest(coverage=case["scope"]):
                completed, report = run_cli(case)
                self.assertEqual(completed.returncode, 3)
                self.assertEqual(report["classification"],
                                 "incomplete-coverage")
                self.assertFalse(report["scope"]["complete"])

    def test_unsafe_targets_are_blocked(self):
        for target in (
            "main", "master", "pull/123",
            "local-aaaaaaaaaaaa-short",
            "local-aaaaaaaaaaaa-000000000000",
            "local-bbbbbbbbbbbb-0123456789abcdef",
            "feature-branch",
        ):
            with self.subTest(target=target):
                data = result("preflight", "passed")
                data["project"]["targetBranch"] = target
                completed, report = run_cli(data)
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(report["classification"], "unsafe-target")

    def test_unavailable_timeout_race_and_unknown_evidence(self):
        for code in ("task-timeout", "analysis-attribution",
                     "gate-status-unknown", "findings-invalid"):
            with self.subTest(code=code):
                data = result("submit", "unavailable")
                data["diagnostics"] = [{
                    "code": code,
                    "severity": "error",
                    "message": "Evidence is unknown or stale.",
                }]
                completed, report = run_cli(data)
                self.assertEqual(completed.returncode, 3)
                self.assertEqual(report["classification"], "unavailable")
                self.assertFalse(report["authoritative"])

    def test_contradictory_or_missing_evidence_never_passes(self):
        data = result("preflight", "passed")
        data["gate"]["status"] = "passed"
        completed, report = run_cli(data)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(report["classification"], "invalid")

        data = result("preflight", "passed")
        data["scope"]["coverage"] = "partial"
        data["scope"]["reports"] = []
        completed, report = run_cli(data)
        self.assertEqual(completed.returncode, 3)
        self.assertEqual(report["classification"], "incomplete-coverage")

        data = result("submit", "passed")
        data["task"] = None
        completed, report = run_cli(data)
        self.assertEqual(completed.returncode, 3)
        self.assertEqual(report["classification"], "unavailable")

        data = result("submit", "passed")
        data["candidate"]["clean"] = False
        completed, report = run_cli(data)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(report["classification"], "blocked")

        data = result("submit", "findings")
        data["gate"]["status"] = "failed"
        data["gate"]["rawStatus"] = "ERROR"
        completed, report = run_cli(data)
        self.assertEqual(completed.returncode, 3)
        self.assertEqual(report["classification"], "unavailable")

    def test_remediation_budget_fix_and_exhaustion(self):
        data = result("submit", "findings")
        completed, report = run_cli(
            data,
            args=["--fix-attempts", "0", "--max-fix-attempts", "2"],
        )
        self.assertEqual(completed.returncode, 5)
        self.assertEqual(report["remediation"]["decision"], "fix")
        self.assertEqual(report["remediation"]["attemptsRemaining"], 2)

        completed, report = run_cli(
            data,
            args=["--fix-attempts", "2", "--max-fix-attempts", "2"],
        )
        self.assertEqual(completed.returncode, 6)
        self.assertEqual(report["remediation"]["decision"], "exhausted")
        self.assertIn("Remediation exhausted", report["summary"])

        data = result("submit", "gate-failed")
        completed, report = run_cli(
            data,
            args=["--fix-attempts", "0", "--max-fix-attempts", "2"],
        )
        self.assertEqual(completed.returncode, 4)
        self.assertEqual(report["remediation"]["decision"], "stop")

        completed, report = run_cli(data, args=["--fix-attempts", "1"])
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(report["error"]["code"], "invalid-arguments")

    def test_cli_never_echoes_environment_credentials(self):
        data = result("submit", "blocked")
        data["submission"]["authConfigured"] = False
        data["diagnostics"] = [{
            "code": "auth-rejected",
            "severity": "error",
            "message": "token=environment-secret rejected",
        }]
        completed, report = run_cli(
            data, env={"SONAR_TOKEN": "environment-secret"}
        )
        self.assertEqual(completed.returncode, 2)
        self.assertNotIn("environment-secret", completed.stdout)


if __name__ == "__main__":
    unittest.main()
