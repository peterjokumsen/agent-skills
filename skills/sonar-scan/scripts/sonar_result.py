#!/usr/bin/env python3
"""Validate and summarize a versioned local Sonar preflight result."""
import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

CONTRACT = "sonar-local-result"
SCHEMA_VERSION = 1
STATUS_EXIT = {
    "passed": 0,
    "invalid": 1,
    "blocked": 2,
    "unavailable": 3,
    "gate-failed": 4,
    "findings": 5,
}
STATUS_RANK = {
    "invalid": 1,
    "blocked": 2,
    "unavailable": 3,
    "gate-failed": 4,
    "findings": 5,
    "passed": 100,
}
MODES = {"preflight", "submit"}
COVERAGE_STATES = {"full", "partial", "unavailable"}
REPORT_STATES = {"available", "missing", "invalid", "stale"}
LANGUAGES = {"go", "javascript"}
GATE_STATES = {"not-evaluated", "passed", "failed", "warning", "unknown"}
FINDINGS_STATES = {"not-evaluated", "available", "unavailable"}
FINDING_TYPES = {"BUG", "VULNERABILITY", "CODE_SMELL", "SECURITY_HOTSPOT"}
SEVERITIES = {"INFO", "MINOR", "MAJOR", "CRITICAL", "BLOCKER"}
DIAGNOSTIC_SEVERITIES = {"info", "warning", "error"}
SHA40 = re.compile(r"^[0-9a-f]{40}$")
SHA256 = re.compile(r"^[a-f0-9]{64}$")
TARGET_SUFFIX = re.compile(r"^([a-f0-9]{12})-([a-z0-9]{12,32})$")
TOKEN_ASSIGNMENT = re.compile(
    r"(?i)\b(token|password|login|secret|apikey|api_key)\s*[=:]\s*[^\s&\"']+"
)
AUTHORIZATION = re.compile(
    r"(?i)(authorization\s*[:=]\s*)(?:bearer\s+)?[^\s,;]+"
)
SENSITIVE_QUERY = {"token", "password", "secret", "login", "authorization",
                   "apikey", "api_key"}

TOP_LEVEL = (
    "schemaVersion", "contract", "mode", "status", "exitCode", "advisory",
    "generatedAt", "candidate", "project", "submission", "scope", "task",
    "gate", "findingsStatus", "findingsTotal", "findings", "diagnostics",
    "limitations",
)
CANDIDATE_KEYS = ("commitSha", "branch", "clean", "baseline")
BASELINE_KEYS = ("branch", "commitSha")
PROJECT_KEYS = ("key", "organization", "hostUrl", "targetBranch",
                "namespacePrefix")
SUBMISSION_KEYS = ("requested", "uploadAttempted", "authConfigured")
SCOPE_KEYS = ("coverage", "reports")
REPORT_KEYS = ("language", "path", "status", "bytes", "sha256")
TASK_KEYS = ("id", "status", "analysisId")
GATE_KEYS = ("status", "rawStatus", "conditions")
CONDITION_KEYS = ("metricKey", "status", "actualValue", "errorThreshold",
                  "comparator")
FINDING_KEYS = ("key", "rule", "type", "severity", "file", "line", "message",
                "link")
IMPACT_KEYS = ("softwareQuality", "severity")
DIAGNOSTIC_KEYS = ("code", "severity", "message")

CLASS_RANK = {
    "invalid": 1,
    "unsafe-target": 2,
    "blocked": 2,
    "stale-candidate": 3,
    "provenance-mismatch": 3,
    "incomplete-coverage": 3,
    "unavailable": 3,
    "gate-failed": 4,
    "findings": 5,
    "preflight-ready": 100,
    "analysis-passed": 100,
}
CLASS_ORDER = {
    "invalid": 0,
    "unsafe-target": 0,
    "blocked": 1,
    "stale-candidate": 0,
    "provenance-mismatch": 1,
    "incomplete-coverage": 2,
    "unavailable": 3,
    "gate-failed": 0,
    "findings": 0,
    "preflight-ready": 0,
    "analysis-passed": 0,
}
CLASS_EXIT = {
    "invalid": 1,
    "unsafe-target": 2,
    "blocked": 2,
    "stale-candidate": 3,
    "provenance-mismatch": 3,
    "incomplete-coverage": 3,
    "unavailable": 3,
    "gate-failed": 4,
    "findings": 5,
    "preflight-ready": 0,
    "analysis-passed": 0,
}


class ContractError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _redact(value):
    if not isinstance(value, str):
        return ""
    value = TOKEN_ASSIGNMENT.sub(r"\1=[redacted]", value)
    return AUTHORIZATION.sub(r"\1[redacted]", value)


def _schema_error(message):
    raise ContractError("schema-invalid", message)


def _exact_keys(value, required, where, optional=()):
    if not isinstance(value, dict):
        _schema_error(f"{where} must be an object")
    required = set(required)
    allowed = required | set(optional)
    missing = sorted(required - set(value))
    extra = sorted(set(value) - allowed)
    if missing:
        _schema_error(f"{where} is missing required field(s): {', '.join(missing)}")
    if extra:
        _schema_error(f"{where} has unexpected field(s): {', '.join(extra)}")
    return value


def _string(value, where):
    if not isinstance(value, str):
        _schema_error(f"{where} must be a string")
    return value


def _boolean(value, where):
    if not isinstance(value, bool):
        _schema_error(f"{where} must be a boolean")
    return value


def _integer(value, where, minimum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        _schema_error(f"{where} must be an integer")
    if minimum is not None and value < minimum:
        _schema_error(f"{where} must be >= {minimum}")
    return value


def _array(value, where):
    if not isinstance(value, list):
        _schema_error(f"{where} must be an array")
    return value


def _enum(value, allowed, where):
    if value not in allowed:
        _schema_error(f"{where} has unsupported value {value!r}")
    return value


def validate_result(value):
    """Validate the versioned result schema and core semantic invariants."""
    if not isinstance(value, dict):
        _schema_error("result must be a JSON object")
    if "schemaVersion" not in value or "contract" not in value:
        _schema_error("result must declare schemaVersion and contract")
    version = value.get("schemaVersion")
    if isinstance(version, bool) or version != SCHEMA_VERSION:
        raise ContractError(
            "unsupported-contract",
            f"Unsupported schemaVersion {version!r}; expected {SCHEMA_VERSION}",
        )
    if value.get("contract") != CONTRACT:
        raise ContractError(
            "unsupported-contract",
            f"Unsupported contract {value.get('contract')!r}; expected {CONTRACT!r}",
        )
    _exact_keys(value, TOP_LEVEL, "result")
    _enum(value["mode"], MODES, "mode")
    _enum(value["status"], set(STATUS_EXIT), "status")
    exit_code = _integer(value["exitCode"], "exitCode")
    if exit_code != STATUS_EXIT[value["status"]]:
        _schema_error(
            f"exitCode {exit_code} does not match status {value['status']!r}"
        )
    if value["advisory"] is not True:
        _schema_error("advisory must be true")
    generated_at = _string(value["generatedAt"], "generatedAt")
    try:
        parsed = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timezone is required")
    except ValueError:
        _schema_error("generatedAt must be an RFC 3339 date-time")

    candidate = _exact_keys(value["candidate"], CANDIDATE_KEYS, "candidate")
    _string(candidate["commitSha"], "candidate.commitSha")
    _string(candidate["branch"], "candidate.branch")
    _boolean(candidate["clean"], "candidate.clean")
    baseline = _exact_keys(candidate["baseline"], BASELINE_KEYS,
                           "candidate.baseline")
    _string(baseline["branch"], "candidate.baseline.branch")
    _string(baseline["commitSha"], "candidate.baseline.commitSha")

    project = _exact_keys(value["project"], PROJECT_KEYS, "project")
    for key in PROJECT_KEYS:
        _string(project[key], f"project.{key}")

    submission = _exact_keys(value["submission"], SUBMISSION_KEYS, "submission")
    for key in SUBMISSION_KEYS:
        _boolean(submission[key], f"submission.{key}")

    scope = _exact_keys(value["scope"], SCOPE_KEYS, "scope")
    _enum(scope["coverage"], COVERAGE_STATES, "scope.coverage")
    for index, raw_report in enumerate(_array(scope["reports"],
                                              "scope.reports")):
        where = f"scope.reports[{index}]"
        report = _exact_keys(raw_report, REPORT_KEYS, where)
        _enum(report["language"], LANGUAGES, f"{where}.language")
        _string(report["path"], f"{where}.path")
        _enum(report["status"], REPORT_STATES, f"{where}.status")
        _integer(report["bytes"], f"{where}.bytes", minimum=0)
        sha = _string(report["sha256"], f"{where}.sha256")
        if not (sha == "" or SHA256.fullmatch(sha)):
            _schema_error(f"{where}.sha256 must be empty or a lowercase SHA-256")

    task = value["task"]
    if task is not None:
        task = _exact_keys(task, TASK_KEYS, "task")
        for key in TASK_KEYS:
            _string(task[key], f"task.{key}")

    gate = _exact_keys(value["gate"], GATE_KEYS, "gate")
    _enum(gate["status"], GATE_STATES, "gate.status")
    _string(gate["rawStatus"], "gate.rawStatus")
    for index, raw_condition in enumerate(_array(gate["conditions"],
                                                 "gate.conditions")):
        where = f"gate.conditions[{index}]"
        condition = _exact_keys(raw_condition, CONDITION_KEYS, where)
        for key in CONDITION_KEYS:
            _string(condition[key], f"{where}.{key}")

    _enum(value["findingsStatus"], FINDINGS_STATES, "findingsStatus")
    findings_total = _integer(value["findingsTotal"], "findingsTotal",
                              minimum=0)
    findings = _array(value["findings"], "findings")
    if findings_total != len(findings):
        raise ContractError(
            "findings-total-mismatch",
            f"findingsTotal {findings_total} does not match {len(findings)} findings",
        )
    for index, raw_finding in enumerate(findings):
        where = f"findings[{index}]"
        finding = _exact_keys(raw_finding, FINDING_KEYS, where,
                              optional=("impacts",))
        for key in ("key", "rule", "file", "message", "link"):
            _string(finding[key], f"{where}.{key}")
        _enum(finding["type"], FINDING_TYPES, f"{where}.type")
        _enum(finding["severity"], SEVERITIES, f"{where}.severity")
        if finding["line"] is not None:
            _integer(finding["line"], f"{where}.line", minimum=1)
        if "impacts" in finding:
            for impact_index, raw_impact in enumerate(
                    _array(finding["impacts"], f"{where}.impacts")):
                impact_where = f"{where}.impacts[{impact_index}]"
                impact = _exact_keys(raw_impact, IMPACT_KEYS, impact_where)
                for key in IMPACT_KEYS:
                    _string(impact[key], f"{impact_where}.{key}")

    for index, raw_diagnostic in enumerate(
            _array(value["diagnostics"], "diagnostics")):
        where = f"diagnostics[{index}]"
        diagnostic = _exact_keys(raw_diagnostic, DIAGNOSTIC_KEYS, where)
        _string(diagnostic["code"], f"{where}.code")
        _enum(diagnostic["severity"], DIAGNOSTIC_SEVERITIES,
              f"{where}.severity")
        _string(diagnostic["message"], f"{where}.message")

    limitations = _array(value["limitations"], "limitations")
    if not limitations:
        _schema_error("limitations must disclose advisory semantics")
    for index, limitation in enumerate(limitations):
        _string(limitation, f"limitations[{index}]")
    return value


def _safe_relative_path(path):
    if not isinstance(path, str) or not path or path.startswith("/"):
        return False
    if "\\" in path or "\x00" in path:
        return False
    parts = path.split("/")
    return not any(part in ("", ".", "..") for part in parts)


def _safe_http_url(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parts = urlsplit(value)
        if (parts.scheme in ("http", "https") and parts.hostname
                and parts.username is None and parts.password is None):
            return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except ValueError:
        pass
    return None


def _safe_link(value):
    if not isinstance(value, str) or not value:
        return ""
    try:
        parts = urlsplit(value)
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.password is not None):
            return ""
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        safe_pairs = [
            (key, "[redacted]" if key.lower() in SENSITIVE_QUERY else item)
            for key, item in pairs
        ]
        return urlunsplit((parts.scheme, parts.netloc, parts.path,
                           urlencode(safe_pairs), ""))
    except ValueError:
        return ""


def validate_target(prefix, target, candidate_sha):
    """Return a refusal reason for an unsafe/invalid isolated target, else None."""
    if (not isinstance(prefix, str) or not prefix or not prefix.endswith("-")
            or any(char.isspace() for char in prefix)):
        return "target namespace prefix must be nonempty and dash-suffixed"
    if not isinstance(target, str) or not target:
        return "isolated target branch is missing"
    lower = target.lower()
    if (target in ("main", "master") or lower.startswith("pull/")
            or "pullrequest" in lower):
        return "target must not be an official branch or pull-request target"
    if not target.startswith(prefix):
        return f"target must use reserved namespace {prefix!r}"
    if not isinstance(candidate_sha, str) or not re.fullmatch(
            r"^[a-f0-9]{12,40}$", candidate_sha):
        return "candidate commit SHA is missing or invalid"
    match = TARGET_SUFFIX.fullmatch(target[len(prefix):])
    if match is None:
        return "target must match <namespace><candidate-sha12>-<unique-run-id>"
    if match.group(1) != candidate_sha[:12]:
        return "target commit prefix does not match the candidate commit"
    run_id = match.group(2)
    if run_id == "0" * len(run_id):
        return "target unique run identifier must not be a placeholder"
    return None


def _coverage_state(scope):
    issues = []
    reports = scope["reports"]
    by_language = {}
    for report in reports:
        language = report["language"]
        if language in by_language:
            issues.append(f"duplicate {language} coverage report")
        by_language[language] = report
        if not _safe_relative_path(report["path"]):
            issues.append(f"{language} coverage path is unsafe")
        if report["status"] != "available":
            issues.append(f"{language} coverage is {report['status']}")
        elif report["bytes"] <= 0:
            issues.append(f"{language} coverage is empty")
        if (report["status"] == "available"
                and not SHA256.fullmatch(report["sha256"])):
            issues.append(f"{language} coverage digest is invalid")
    if scope["coverage"] != "full":
        issues.append(f"declared coverage scope is {scope['coverage']}, not full")
    if set(by_language) != LANGUAGES:
        missing = sorted(LANGUAGES - set(by_language))
        if missing:
            issues.append(f"missing declared coverage for: {', '.join(missing)}")
    if len(reports) != len(LANGUAGES):
        issues.append("declared full coverage must contain one report per language")
    complete = not issues
    return complete, issues


def remediation_decision(classification, finding_count, attempts_used,
                         max_attempts):
    """Bound remediation attempts without resetting the caller's budget."""
    if attempts_used is None and max_attempts is None:
        return None
    if attempts_used is None or max_attempts is None:
        raise ValueError("both attempts_used and max_attempts are required")
    if isinstance(attempts_used, bool) or not isinstance(attempts_used, int) \
            or attempts_used < 0:
        raise ValueError("attempts_used must be a non-negative integer")
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) \
            or max_attempts < 1:
        raise ValueError("max_attempts must be a positive integer")
    eligible = (
        (classification == "findings" and finding_count > 0)
        or (classification == "gate-failed" and finding_count > 0)
    )
    result = {
        "eligible": eligible,
        "attemptsUsed": attempts_used,
        "maxAttempts": max_attempts,
        "attemptsRemaining": max(0, max_attempts - attempts_used),
    }
    if not eligible:
        result.update(
            decision="stop",
            reason="no scoped actionable analyzer findings to remediate",
        )
    elif attempts_used >= max_attempts:
        result.update(
            decision="exhausted",
            reason="remediation attempt budget exhausted; findings remain",
        )
    else:
        result.update(
            decision="fix",
            reason="scoped actionable findings remain within attempt budget",
        )
    return result


def _error_report(code, message, runner_exit_code=None):
    message = _redact(message)
    reason = {"code": code, "message": message}
    return {
        "adapter": {
            "name": "sonar-scan",
            "contract": CONTRACT,
            "schemaVersion": SCHEMA_VERSION,
            "advisoryOnly": True,
            "authoritative": False,
        },
        "advisory": True,
        "authoritative": False,
        "classification": "invalid",
        "status": "invalid",
        "exitCode": 1,
        "runnerExitCode": runner_exit_code,
        "runnerExitCodeMatches": None,
        "error": reason,
        "reasons": [reason],
        "summary": f"Invalid local Sonar result ({code}): {message}",
        "findings": [],
        "diagnostics": [],
        "limitations": [],
    }


def _expected_map(options):
    return {
        "commit": getattr(options, "expected_commit", None),
        "branch": getattr(options, "expected_branch", None),
        "baseline_branch": getattr(options, "expected_baseline_branch", None),
        "baseline_commit": getattr(options, "expected_baseline_commit", None),
        "project": getattr(options, "expected_project", None),
        "organization": getattr(options, "expected_organization", None),
        "host": getattr(options, "expected_host", None),
        "target": getattr(options, "expected_target", None),
    }


def evaluate_result(data, expected=None, runner_exit_code=None,
                    fix_attempts=None, max_fix_attempts=None):
    """Validate and evaluate a result document into an advisory report."""
    validate_result(data)
    expected = expected or {}
    issues = {"invalid": [], "blocked": [], "unavailable": []}

    def add(kind, code, message):
        issues[kind].append({"code": code, "message": _redact(message)})

    status = data["status"]
    mode = data["mode"]
    candidate = data["candidate"]
    baseline = candidate["baseline"]
    project = data["project"]
    submission = data["submission"]
    coverage_complete, coverage_issues = _coverage_state(data["scope"])
    pass_like = status in ("passed", "gate-failed", "findings")

    if runner_exit_code is not None and runner_exit_code != data["exitCode"]:
        add(
            "invalid",
            "runner-exit-mismatch",
            f"runner exited {runner_exit_code} but result exitCode is "
            f"{data['exitCode']}",
        )

    commit_valid = SHA40.fullmatch(candidate["commitSha"]) is not None
    baseline_valid = SHA40.fullmatch(baseline["commitSha"]) is not None
    expected_commit = expected.get("commit")
    if expected_commit is not None and (
            not commit_valid or candidate["commitSha"] != expected_commit):
        add(
            "unavailable",
            "stale-candidate",
            f"result candidate {candidate['commitSha']!r} does not match "
            f"expected candidate {expected_commit!r}",
        )
    for key, actual, label in (
        ("branch", candidate["branch"], "candidate branch"),
        ("baseline_branch", baseline["branch"], "baseline branch"),
        ("baseline_commit", baseline["commitSha"], "baseline commit"),
        ("project", project["key"], "project"),
        ("organization", project["organization"], "organization"),
        ("host", project["hostUrl"], "host"),
        ("target", project["targetBranch"], "target"),
    ):
        wanted = expected.get(key)
        if wanted is not None and actual != wanted:
            add(
                "unavailable",
                "provenance-mismatch",
                f"result {label} {actual!r} does not match expected {wanted!r}",
            )

    if not candidate["clean"] and pass_like:
        add("blocked", "dirty-candidate",
            "passed analysis cannot use a dirty working tree")
    if pass_like:
        if not commit_valid:
            add("blocked", "candidate-invalid",
                "candidate commit SHA must be a lowercase 40-character SHA")
        if not baseline_valid:
            add("blocked", "candidate-invalid",
                "baseline commit SHA must be a lowercase 40-character SHA")
        if not candidate["branch"].strip() or not baseline["branch"].strip():
            add("blocked", "candidate-invalid",
                "candidate and baseline branches are required")
        if not _safe_http_url(project["hostUrl"]):
            add("unavailable", "host-invalid",
                "project hostUrl must be an absolute http(s) URL without credentials")
        if not project["key"].strip() or not project["organization"].strip():
            add("blocked", "project-invalid",
                "project key and organization are required")

    target = project["targetBranch"]
    if target or pass_like:
        target_error = validate_target(
            project["namespacePrefix"], target, candidate["commitSha"]
        )
        if target_error:
            add("blocked", "unsafe-target", target_error)

    if not coverage_complete:
        for issue in coverage_issues:
            add("unavailable", "coverage-incomplete", issue)

    if mode == "preflight":
        if status in ("gate-failed", "findings"):
            add("invalid", "preflight-inconsistent",
                "preflight result cannot claim an analysis gate or findings")
        if status == "passed":
            if submission["requested"] or submission["uploadAttempted"]:
                add("invalid", "preflight-inconsistent",
                    "preflight result must not request or attempt upload")
            if data["task"] is not None:
                add("invalid", "preflight-inconsistent",
                    "preflight result must not contain an analysis task")
            if data["gate"]["status"] != "not-evaluated":
                add("invalid", "preflight-inconsistent",
                    "preflight result cannot evaluate a quality gate")
            if (data["findingsStatus"] != "not-evaluated"
                    or data["findingsTotal"] != 0):
                add("invalid", "preflight-inconsistent",
                    "preflight result cannot evaluate analyzer findings")
    else:
        if status in ("passed", "findings", "gate-failed"):
            if not (submission["requested"] and submission["uploadAttempted"]
                    and submission["authConfigured"]):
                add("unavailable", "submission-inconsistent",
                    "submitted analysis lacks requested/attempted/authenticated evidence")
            task = data["task"]
            if (task is None or not task["id"].strip()
                    or not task["analysisId"].strip()
                    or task["status"].upper() != "SUCCESS"):
                add("unavailable", "task-evidence-missing",
                    "submitted analysis lacks a successful exact task/analysis id")
            if status == "passed":
                if data["gate"]["status"] != "passed":
                    add("unavailable", "gate-evidence-inconsistent",
                        "passed analysis requires a passing quality gate")
                if (data["findingsStatus"] != "available"
                        or data["findingsTotal"] != 0):
                    add("unavailable", "findings-evidence-inconsistent",
                        "passed analysis requires available findings with total 0")
            elif status == "findings":
                if data["gate"]["status"] != "passed":
                    add("unavailable", "gate-evidence-inconsistent",
                        "findings status requires a passing quality gate")
                if (data["findingsStatus"] != "available"
                        or data["findingsTotal"] <= 0
                        or not data["findings"]):
                    add("unavailable", "findings-evidence-inconsistent",
                        "findings status requires available nonempty findings")
            elif status == "gate-failed":
                if data["gate"]["status"] not in ("failed", "warning"):
                    add("unavailable", "gate-evidence-inconsistent",
                        "gate-failed status requires failed or warning gate evidence")
                if data["findingsStatus"] != "available":
                    add("unavailable", "findings-evidence-inconsistent",
                        "gate-failed status requires available findings evidence")

    candidates = []

    def consider(classification):
        candidates.append((
            CLASS_RANK[classification],
            CLASS_ORDER[classification],
            classification,
        ))

    if issues["invalid"]:
        consider("invalid")
    if issues["blocked"]:
        if any(item["code"] == "unsafe-target" for item in issues["blocked"]):
            consider("unsafe-target")
        if any(item["code"] != "unsafe-target" for item in issues["blocked"]):
            consider("blocked")
    if issues["unavailable"]:
        codes = {item["code"] for item in issues["unavailable"]}
        if "stale-candidate" in codes:
            consider("stale-candidate")
        if "provenance-mismatch" in codes:
            consider("provenance-mismatch")
        if "coverage-incomplete" in codes:
            consider("incomplete-coverage")
        consider("unavailable")

    if status == "invalid":
        consider("invalid")
    elif status == "blocked":
        consider("blocked")
    elif status == "unavailable":
        if "coverage-incomplete" in {
                item["code"] for item in issues["unavailable"]}:
            consider("incomplete-coverage")
        consider("unavailable")
    elif status == "gate-failed":
        consider("gate-failed")
    elif status == "findings":
        consider("findings")
    elif status == "passed" and not any(issues.values()):
        consider("preflight-ready" if mode == "preflight" else "analysis-passed")

    if not candidates:
        consider("unavailable")
    classification = min(candidates, key=lambda item: (item[0], item[1]))[2]
    exit_code = CLASS_EXIT[classification]

    remediation = remediation_decision(
        classification, data["findingsTotal"], fix_attempts, max_fix_attempts
    )
    if remediation and remediation["decision"] == "exhausted":
        exit_code = 6

    safe_findings = []
    for finding in data["findings"]:
        item = {
            "key": finding["key"],
            "rule": finding["rule"],
            "type": finding["type"],
            "severity": finding["severity"],
            "file": finding["file"],
            "line": finding["line"],
            "message": _redact(finding["message"]),
            "link": _safe_link(finding["link"]),
            "location": (
                f"{finding['file']}:{finding['line']}"
                if finding["line"] is not None else finding["file"]
            ),
        }
        if "impacts" in finding:
            item["impacts"] = finding["impacts"]
        safe_findings.append(item)

    diagnostics = [
        {
            "code": item["code"],
            "severity": item["severity"],
            "message": _redact(item["message"]),
        }
        for item in data["diagnostics"]
    ]
    reasons = []
    for kind in ("invalid", "blocked", "unavailable"):
        for item in issues[kind]:
            reasons.append({"kind": kind, **item})
    short_sha = candidate["commitSha"][:12] or "<unknown>"
    branch = candidate["branch"] or "<unknown>"
    target_name = project["targetBranch"] or "<none>"
    gate = data["gate"]
    if classification == "preflight-ready":
        summary = (
            f"Advisory preflight ready for {short_sha} on {branch} with full "
            "coverage; no cloud analysis ran."
        )
    elif classification == "analysis-passed":
        summary = (
            f"Advisory local analysis passed for {short_sha} on {branch} at "
            f"{target_name}; gate {gate['rawStatus'] or gate['status']}; "
            "0 findings. Not authoritative PR evidence."
        )
    elif classification == "findings":
        summary = (
            f"Advisory local analysis returned {data['findingsTotal']} "
            f"finding(s) for {short_sha} at {target_name}; gate {gate['status']}."
        )
    elif classification == "gate-failed":
        summary = (
            f"Advisory local quality gate {gate['rawStatus'] or gate['status']} "
            f"for {short_sha} at {target_name}; "
            f"{data['findingsTotal']} finding(s)."
        )
    elif classification in ("blocked", "unsafe-target"):
        detail = "; ".join(item["message"] for item in reasons[:3])
        summary = f"Local Sonar preflight blocked for {short_sha}: {detail}"
    else:
        detail = "; ".join(item["message"] for item in reasons[:3])
        if not detail:
            detail = "; ".join(
                f"{item['code']}: {item['message']}"
                for item in diagnostics[:3]
            ) or "no trustworthy local evidence"
        summary = (
            f"Local Sonar evidence {classification} for {short_sha}: {detail}. "
            "No pass is claimed."
        )
    if remediation and remediation["decision"] == "exhausted":
        summary += (
            f" Remediation exhausted after {remediation['attemptsUsed']}/"
            f"{remediation['maxAttempts']} attempt(s)."
        )

    report = {
        "adapter": {
            "name": "sonar-scan",
            "contract": CONTRACT,
            "schemaVersion": SCHEMA_VERSION,
            "advisoryOnly": True,
            "authoritative": False,
        },
        "advisory": True,
        "authoritative": False,
        "classification": classification,
        "status": status,
        "resultStatus": status,
        "exitCode": exit_code,
        "resultExitCode": data["exitCode"],
        "runnerExitCode": runner_exit_code,
        "runnerExitCodeMatches": (
            None if runner_exit_code is None
            else runner_exit_code == data["exitCode"]
        ),
        "summary": summary,
        "mode": mode,
        "candidate": candidate,
        "project": project,
        "submission": submission,
        "scope": {
            "coverage": data["scope"]["coverage"],
            "complete": coverage_complete,
            "reports": data["scope"]["reports"],
        },
        "task": data["task"],
        "gate": gate,
        "findingsStatus": data["findingsStatus"],
        "findingsTotal": data["findingsTotal"],
        "findings": safe_findings,
        "diagnostics": diagnostics,
        "reasons": reasons,
        "limitations": [_redact(item) for item in data["limitations"]],
        "remediation": remediation,
    }
    return report


def _read_result(path):
    try:
        if path == "-":
            raw = sys.stdin.read()
        else:
            file_path = Path(path)
            if file_path.stat().st_size > 5 * 1024 * 1024:
                raise ContractError("result-too-large",
                                    "result JSON exceeds 5 MiB")
            raw = file_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ContractError("result-missing",
                            f"result file not found: {path}") from None
    except (OSError, UnicodeError) as error:
        raise ContractError("result-unreadable",
                            f"could not read result: {error}") from None
    try:
        return json.loads(raw)
    except (ValueError, TypeError) as error:
        raise ContractError("malformed-json",
                            f"result is not valid JSON: {error}") from None


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", required=True,
                        help="Result JSON path, or - for stdin")
    parser.add_argument("--runner-exit-code", type=int)
    parser.add_argument("--expected-commit")
    parser.add_argument("--expected-branch")
    parser.add_argument("--expected-baseline-branch")
    parser.add_argument("--expected-baseline-commit")
    parser.add_argument("--expected-project")
    parser.add_argument("--expected-organization")
    parser.add_argument("--expected-host")
    parser.add_argument("--expected-target")
    parser.add_argument("--fix-attempts", type=int)
    parser.add_argument("--max-fix-attempts", type=int)
    return parser.parse_args(argv)


def main(argv=None):
    options = _parse_args(argv)
    if ((options.fix_attempts is None) != (options.max_fix_attempts is None)):
        report = _error_report(
            "invalid-arguments",
            "--fix-attempts and --max-fix-attempts must be supplied together",
            options.runner_exit_code,
        )
        print(json.dumps(report, indent=2))
        return report["exitCode"]
    try:
        data = _read_result(options.result)
        report = evaluate_result(
            data,
            expected=_expected_map(options),
            runner_exit_code=options.runner_exit_code,
            fix_attempts=options.fix_attempts,
            max_fix_attempts=options.max_fix_attempts,
        )
    except ContractError as error:
        report = _error_report(error.code, error.message,
                               options.runner_exit_code)
    except ValueError as error:
        report = _error_report("invalid-arguments", str(error),
                               options.runner_exit_code)
    print(json.dumps(report, indent=2))
    return report["exitCode"]


if __name__ == "__main__":
    sys.exit(main())
