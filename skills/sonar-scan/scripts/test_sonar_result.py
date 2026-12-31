"""Offline tests for the canonical v1 local Sonar result evaluator."""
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
NOT_EVALUATED_CAPABILITY = {
    "plan": "not-evaluated",
    "projectVisibility": "not-evaluated",
    "analysisMode": "not-evaluated",
    "branchAnalysis": "not-evaluated",
}


def report(language, fmt, path, digest, size=100):
    return {
        "language": language,
        "format": fmt,
        "path": path,
        "status": "available",
        "bytes": size,
        "sha256": digest,
    }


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
        "generatedAt": "2026-12-31T12:00:00Z",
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
            "authConfigured": False,
        },
        "scope": {
            "coverage": "full",
            "reports": [
                report("go", "go-coverprofile", "coverage/go/coverage.out",
                       DIGEST_A),
                report("javascript", "lcov", "coverage/web/lcov.info",
                       DIGEST_B),
            ],
        },
        "capability": copy.deepcopy(NOT_EVALUATED_CAPABILITY),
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
            "checks remain authoritative.",
        ],
    }
    if mode == "submit":
        data["submission"] = {
            "requested": True,
            "uploadAttempted": True,
            "authConfigured": True,
        }
        data["capability"] = {
            "plan": "PAID",
            "projectVisibility": "private",
            "analysisMode": "ci-based",
            "branchAnalysis": "eligible",
        }
        data["task"] = {
            "id": "task-1",
            "status": "SUCCESS",
            "analysisId": "analysis-1",
            "revision": SHA_A,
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
            data["task"] = {
                "id": "task-1",
                "status": "IN_PROGRESS",
                "analysisId": "",
                "revision": SHA_A,
            }
            data["gate"] = {
                "status": "not-evaluated",
                "rawStatus": "",
                "conditions": [],
            }
            data["findingsStatus"] = "unavailable"
        if status == "blocked":
            data["submission"] = {
                "requested": True,
                "uploadAttempted": False,
                "authConfigured": False,
            }
            data["capability"] = {
                "plan": "FREE",
                "projectVisibility": "public",
                "analysisMode": "ci-based",
                "branchAnalysis": "ineligible",
            }
            data["scope"] = {"coverage": "unavailable", "reports": []}
            data["task"] = None
            data["gate"] = {
                "status": "not-evaluated",
                "rawStatus": "",
                "conditions": [],
            }
            data["findingsStatus"] = "not-evaluated"
    return data


def run_cli(data=None, args=(), env=None, raw=None, stdin=None):
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "result.json"
        if raw is not None:
            path.write_text(raw, encoding="utf-8")
        elif data is not None:
            path.write_text(json.dumps(data), encoding="utf-8")
        full_env = os.environ.copy()
        if env:
            full_env.update(env)
        result_arg = "-" if stdin is not None else "result.json"
        command = [
            sys.executable, str(SCRIPT),
            "--repo-root", temp, "--result", result_arg, *args,
        ]
        completed = subprocess.run(
            command, input=stdin, capture_output=True, text=True,
            timeout=10, env=full_env,
        )
        report_data = json.loads(completed.stdout)
        return completed, report_data


class ResultEvaluationTests(unittest.TestCase):
    def test_preflight_ready_is_advisory_not_analysis_pass(self):
        completed, report_data = run_cli(
            result(), args=["--runner-exit-code", "0"]
        )
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(report_data["classification"], "preflight-ready")
        self.assertTrue(report_data["advisory"])
        self.assertFalse(report_data["authoritative"])
        self.assertTrue(report_data["scope"]["complete"])
        self.assertEqual(report_data["capability"], NOT_EVALUATED_CAPABILITY)
        self.assertIn("no cloud analysis ran", report_data["summary"])

    def test_submitted_analysis_pass_is_still_advisory(self):
        data = result("submit", "passed")
        completed, report_data = run_cli(
            data, args=["--runner-exit-code", "0"]
        )
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(report_data["classification"], "analysis-passed")
        self.assertFalse(report_data["authoritative"])
        self.assertEqual(report_data["gate"]["status"], "passed")
        self.assertEqual(report_data["task"]["revision"], SHA_A)
        self.assertIn("Not authoritative PR evidence", report_data["summary"])

    def test_findings_output_is_concise_and_sanitized(self):
        data = result("submit", "findings")
        data["findings"][0] = finding(
            link="https://user:pass@sonar.example/issues?"
                 "issues=1&token=private-value#fragment",
            message="Avoid token=private-value and Authorization: Bearer secret",
        )
        completed, report_data = run_cli(
            data, args=["--runner-exit-code", "5"]
        )
        self.assertEqual(completed.returncode, 5)
        self.assertEqual(report_data["classification"], "findings")
        self.assertEqual(report_data["findings"][0]["location"],
                         "src/example.py:12")
        self.assertEqual(report_data["findings"][0]["rule"], "example:Rule")
        dumped = json.dumps(report_data)
        self.assertNotIn("private-value", dumped)
        self.assertNotIn("user:pass", dumped)
        self.assertNotIn("fragment", dumped)

    def test_gate_failed_reports_conditions_and_exit_4(self):
        data = result("submit", "gate-failed")
        completed, report_data = run_cli(
            data, args=["--runner-exit-code", "4"]
        )
        self.assertEqual(completed.returncode, 4)
        self.assertEqual(report_data["classification"], "gate-failed")
        self.assertEqual(report_data["gate"]["conditions"][0]["metricKey"],
                         "new_coverage")

    def test_blocked_missing_or_rejected_credentials(self):
        for code in ("auth-missing", "auth-rejected"):
            with self.subTest(code=code):
                data = result("submit", "blocked")
                data["diagnostics"] = [{
                    "code": code,
                    "severity": "error",
                    "message": "Developer credential is missing or rejected.",
                }]
                completed, report_data = run_cli(
                    data, args=["--runner-exit-code", "2"]
                )
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(report_data["classification"], "blocked")
                self.assertEqual(report_data["diagnostics"][0]["code"], code)

    def test_plan_isolation_unavailable_is_blocked(self):
        data = result("submit", "blocked")
        data["diagnostics"] = [{
            "code": "plan-isolation-unavailable",
            "severity": "error",
            "message": "Current plan cannot isolate local branch analysis.",
        }]
        completed, report_data = run_cli(data)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(report_data["classification"], "blocked")
        self.assertEqual(report_data["capability"]["plan"], "FREE")
        self.assertIn("plan-isolation-unavailable",
                      report_data["diagnostics"][0]["code"])

    def test_missing_or_malformed_json_is_invalid(self):
        for raw, code in (("", "malformed-json"), ("{not json", "malformed-json"),
                          ("[]", "schema-invalid")):
            with self.subTest(raw=raw, code=code):
                completed, report_data = run_cli(raw=raw)
                self.assertEqual(completed.returncode, 1)
                self.assertEqual(report_data["classification"], "invalid")
                self.assertEqual(report_data["error"]["code"], code)
        with tempfile.TemporaryDirectory() as temp:
            completed = subprocess.run(
                [sys.executable, str(SCRIPT), "--repo-root", temp,
                 "--result", "missing.json"],
                capture_output=True, text=True, timeout=10,
            )
        report_data = json.loads(completed.stdout)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(report_data["error"]["code"], "result-missing")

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
                    report_data = json.loads(completed.stdout)
                    self.assertEqual(completed.returncode, 1)
                    self.assertEqual(report_data["error"]["code"],
                                     "unsafe-result-path")

    def test_stdin_result_is_supported(self):
        completed, report_data = run_cli(stdin=json.dumps(result()))
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(report_data["classification"], "preflight-ready")

    def test_unknown_contract_versions_or_names_are_rejected(self):
        for change in (
            {"schemaVersion": 2},
            {"contract": "another-contract"},
        ):
            with self.subTest(change=change):
                data = result()
                data.update(change)
                completed, report_data = run_cli(data)
                self.assertEqual(completed.returncode, 1)
                self.assertEqual(report_data["error"]["code"],
                                 "unsupported-contract")
        legacy = result()
        del legacy["capability"]
        legacy["scope"]["reports"][0].pop("format")
        completed, report_data = run_cli(legacy)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(report_data["error"]["code"], "schema-invalid")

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
        data = result()
        data["scope"]["reports"][0]["format"] = "lcov"
        cases.append(data)
        data = result()
        data["scope"]["reports"][0]["language"] = "python"
        cases.append(data)
        data = result()
        data["capability"]["plan"] = "FREE"
        data["capability"].update({
            "projectVisibility": "public",
            "analysisMode": "ci-based",
            "branchAnalysis": "eligible",
        })
        cases.append(data)
        data = result()
        data["capability"]["branchAnalysis"] = "eligible"
        cases.append(data)
        data = result()
        data["capability"]["plan"] = "OSS"
        data["capability"].update({
            "projectVisibility": "private",
            "analysisMode": "ci-based",
            "branchAnalysis": "eligible",
        })
        cases.append(data)
        data = result()
        data["capability"].update({
            "plan": "PAID",
            "projectVisibility": "private",
            "analysisMode": "automatic",
            "branchAnalysis": "eligible",
        })
        cases.append(data)
        data = result("submit", "passed")
        del data["task"]["revision"]
        cases.append(data)
        data = result("submit", "passed")
        data["task"]["revision"] = "b" * 40
        cases.append(data)
        data = result("submit", "passed")
        data["task"]["revision"] = "not-a-sha"
        cases.append(data)
        data = result("submit", "passed")
        data["task"]["analysisId"] = ""
        cases.append(data)
        data = result("submit", "findings")
        data["task"] = None
        cases.append(data)
        data = result("submit", "findings")
        data["findings"][0]["file"] = "../outside.py"
        cases.append(data)
        data = result()
        data["diagnostics"] = [{
            "code": "", "severity": "error", "message": "broken",
        }]
        cases.append(data)
        data = result()
        data["scope"]["reports"][0]["sha256"] = ""
        cases.append(data)
        data = result()
        data["scope"]["reports"][0]["status"] = "missing"
        cases.append(data)
        for case in cases:
            with self.subTest(case=case.get("status")):
                completed, report_data = run_cli(case)
                self.assertEqual(completed.returncode, 1)
                self.assertEqual(report_data["classification"], "invalid")

    def test_runner_exit_code_mismatch_is_invalid(self):
        completed, report_data = run_cli(
            result(), args=["--runner-exit-code", "3"]
        )
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(report_data["classification"], "invalid")
        self.assertEqual(report_data["reasons"][0]["code"],
                         "runner-exit-mismatch")

    def test_stale_candidate_and_provenance_mismatch(self):
        args = ["--expected-commit", "c" * 40]
        completed, report_data = run_cli(result(), args=args)
        self.assertEqual(completed.returncode, 3)
        self.assertEqual(report_data["classification"], "stale-candidate")
        self.assertIn("stale-candidate",
                      [item["code"] for item in report_data["reasons"]])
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
                completed, report_data = run_cli(result(), args=[flag, value])
                self.assertEqual(completed.returncode, 3)
                self.assertEqual(report_data["classification"],
                                 "provenance-mismatch")

    def test_incomplete_or_partial_coverage_cannot_pass(self):
        mutations = []
        data = result()
        data["scope"]["coverage"] = "partial"
        data["scope"]["reports"][1].update({
            "status": "stale", "bytes": 0, "sha256": "",
        })
        mutations.append(data)
        data = result()
        data["scope"] = {"coverage": "unavailable", "reports": []}
        mutations.append(data)
        data = result()
        data["scope"]["reports"][0]["path"] = "../outside.info"
        mutations.append(("invalid", data))
        for case in mutations:
            kind = "invalid" if isinstance(case, tuple) else "coverage"
            payload = case[1] if isinstance(case, tuple) else case
            with self.subTest(coverage=payload["scope"]):
                completed, report_data = run_cli(payload)
                if kind == "invalid":
                    self.assertEqual(completed.returncode, 1)
                    self.assertEqual(report_data["classification"], "invalid")
                else:
                    self.assertEqual(completed.returncode, 3)
                    self.assertEqual(report_data["classification"],
                                     "incomplete-coverage")
                    self.assertFalse(report_data["scope"]["complete"])

    def test_multiple_coverage_reports_of_same_language_are_valid(self):
        data = result()
        data["scope"]["reports"] = [
            report("typescript", "lcov", "apps/a/lcov.info", DIGEST_A),
            report("typescript", "lcov", "apps/b/lcov.info", DIGEST_B),
            report("python", "cobertura", "services/a/coverage.xml", DIGEST_A),
            report("python", "cobertura", "services/b/coverage.xml", DIGEST_B),
        ]
        completed, report_data = run_cli(data)
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(report_data["classification"], "preflight-ready")
        self.assertTrue(report_data["scope"]["complete"])
        self.assertEqual(len(report_data["scope"]["reports"]), 4)

    def test_malformed_enum_values_fail_structurally(self):
        locations = (
            ("mode", lambda d: d.__setitem__("mode", ["preflight"])),
            ("status", lambda d: d.__setitem__("status", {"value": "passed"})),
            ("language", lambda d: d["scope"]["reports"][0].__setitem__(
                "language", ["go"])),
            ("format", lambda d: d["scope"]["reports"][0].__setitem__(
                "format", {"value": "lcov"})),
            ("capability", lambda d: d["capability"].__setitem__(
                "plan", ["PAID"])),
            ("gate", lambda d: d["gate"].__setitem__(
                "status", {"value": "passed"})),
            ("diagnostic", lambda d: d.__setitem__(
                "diagnostics", [{
                    "code": "x", "severity": ["error"], "message": "m",
                }])),
        )
        for label, mutate in locations:
            with self.subTest(label=label):
                data = result()
                mutate(data)
                completed, report_data = run_cli(data)
                self.assertEqual(completed.returncode, 1)
                self.assertEqual(completed.stderr, "")
                self.assertEqual(report_data["classification"], "invalid")
                self.assertEqual(report_data["error"]["code"], "schema-invalid")

    def test_duplicate_coverage_report_paths_are_rejected(self):
        cases = []
        data = result()
        data["scope"]["reports"][1]["path"] = (
            data["scope"]["reports"][0]["path"]
        )
        cases.append(data)
        data = result()
        data["scope"]["reports"] = [
            report("typescript", "lcov", "coverage/ts/lcov.info", DIGEST_A),
            report("typescript", "lcov", "coverage/ts/lcov.info", DIGEST_B),
        ]
        cases.append(data)
        for payload in cases:
            with self.subTest(reports=payload["scope"]["reports"]):
                completed, report_data = run_cli(payload)
                self.assertEqual(completed.returncode, 1)
                self.assertEqual(report_data["classification"], "invalid")
                self.assertEqual(report_data["error"]["code"],
                                 "duplicate-coverage-report")

    def test_duplicate_finding_identifiers_are_rejected_before_fix(self):
        data = result("submit", "findings")
        duplicate = finding()
        data["findings"].append(duplicate)
        data["findingsTotal"] = 2
        completed, report_data = run_cli(
            data,
            args=["--fix-attempts", "0", "--max-fix-attempts", "2"],
        )
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(report_data["classification"], "invalid")
        self.assertEqual(report_data["error"]["code"], "duplicate-finding")
        self.assertNotIn("remediation", report_data)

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
                completed, report_data = run_cli(data)
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(report_data["classification"], "unsafe-target")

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
                completed, report_data = run_cli(data)
                self.assertEqual(completed.returncode, 3)
                self.assertEqual(report_data["classification"], "unavailable")
                self.assertFalse(report_data["authoritative"])

    def test_contradictory_or_missing_evidence_never_passes(self):
        data = result("preflight", "passed")
        data["gate"]["status"] = "passed"
        completed, report_data = run_cli(data)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(report_data["classification"], "invalid")

        data = result("preflight", "passed")
        data["capability"] = {
            "plan": "PAID",
            "projectVisibility": "private",
            "analysisMode": "ci-based",
            "branchAnalysis": "eligible",
        }
        completed, report_data = run_cli(data)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(report_data["classification"], "invalid")

        data = result("submit", "unavailable")
        data["diagnostics"] = [{
            "code": "task-timeout",
            "severity": "error",
            "message": "Timed out waiting for the task.",
        }]
        completed, report_data = run_cli(data)
        self.assertEqual(completed.returncode, 3)
        self.assertEqual(report_data["classification"], "unavailable")

        data = result("submit", "passed")
        data["task"]["status"] = "FAILED"
        completed, report_data = run_cli(data)
        self.assertEqual(completed.returncode, 3)
        self.assertEqual(report_data["classification"], "unavailable")

        data = result("submit", "passed")
        data["candidate"]["clean"] = False
        completed, report_data = run_cli(data)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(report_data["classification"], "blocked")

        data = result("submit", "passed")
        data["capability"] = {
            "plan": "FREE",
            "projectVisibility": "public",
            "analysisMode": "ci-based",
            "branchAnalysis": "ineligible",
        }
        completed, report_data = run_cli(data)
        self.assertEqual(completed.returncode, 3)
        self.assertEqual(report_data["classification"], "unavailable")

        data = result("submit", "findings")
        data["gate"]["status"] = "failed"
        data["gate"]["rawStatus"] = "ERROR"
        completed, report_data = run_cli(data)
        self.assertEqual(completed.returncode, 3)
        self.assertEqual(report_data["classification"], "unavailable")

    def test_remediation_budget_fix_and_exhaustion(self):
        data = result("submit", "findings")
        completed, report_data = run_cli(
            data,
            args=["--fix-attempts", "0", "--max-fix-attempts", "2"],
        )
        self.assertEqual(completed.returncode, 5)
        self.assertEqual(report_data["remediation"]["decision"], "fix")
        self.assertEqual(report_data["remediation"]["attemptsRemaining"], 2)

        completed, report_data = run_cli(
            data,
            args=["--fix-attempts", "2", "--max-fix-attempts", "2"],
        )
        self.assertEqual(completed.returncode, 6)
        self.assertEqual(report_data["remediation"]["decision"], "exhausted")
        self.assertIn("Remediation exhausted", report_data["summary"])

        data = result("submit", "gate-failed")
        completed, report_data = run_cli(
            data,
            args=["--fix-attempts", "0", "--max-fix-attempts", "2"],
        )
        self.assertEqual(completed.returncode, 4)
        self.assertEqual(report_data["remediation"]["decision"], "stop")

        completed, report_data = run_cli(data, args=["--fix-attempts", "1"])
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(report_data["error"]["code"], "invalid-arguments")

    def test_cli_never_echoes_environment_credentials(self):
        data = result("submit", "blocked")
        data["diagnostics"] = [{
            "code": "auth-rejected",
            "severity": "error",
            "message": "token=environment-secret rejected",
        }]
        completed, report_data = run_cli(
            data, env={"SONAR_TOKEN": "environment-secret"}
        )
        self.assertEqual(completed.returncode, 2)
        self.assertNotIn("environment-secret", completed.stdout)


if __name__ == "__main__":
    unittest.main()
