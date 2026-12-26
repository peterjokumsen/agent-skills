#!/usr/bin/env python3
"""Read-only, bounded PR check monitor. Print one JSON report."""
import argparse
import json
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit, urlunsplit

SHA = re.compile(r"^[0-9a-f]{40}$")
REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PENDING = {"QUEUED", "IN_PROGRESS", "PENDING", "WAITING", "REQUESTED", "EXPECTED"}
FAILURE = {"FAILURE", "FAILED", "ERROR", "CANCELLED", "TIMED_OUT",
           "ACTION_REQUIRED", "STALE", "STARTUP_FAILURE"}
NONPASS = FAILURE | {"SKIPPED", "NEUTRAL"}


class MonitorError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def gh_json(args, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise MonitorError(124, "Watch deadline expired")
    try:
        result = subprocess.run(
            ["gh", *args], capture_output=True, text=True,
            timeout=min(remaining, 60), check=False,
        )
    except subprocess.TimeoutExpired:
        raise MonitorError(124, "GitHub CLI request timed out") from None
    except OSError:
        raise MonitorError(2, "GitHub CLI could not be started") from None
    if result.returncode:
        # Never echo arbitrary stderr (may contain credentials).
        raise MonitorError(2, f"GitHub CLI failed (exit {result.returncode})")
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise MonitorError(2, "GitHub CLI returned malformed JSON") from None


def candidate(repo, pr, deadline):
    data = gh_json(["api", f"repos/{repo}/pulls/{pr}"], deadline)
    try:
        if data["number"] != pr or data["base"]["repo"]["full_name"].lower() != repo.lower():
            raise ValueError
        result = {
            "number": pr, "url": data["html_url"], "state": data["state"],
            "draft": data["draft"], "head": data["head"]["sha"],
            "base": data["base"]["sha"], "head_ref": data["head"]["ref"],
            "base_ref": data["base"]["ref"],
            "head_repo": data["head"]["repo"]["full_name"],
        }
        if not all(SHA.fullmatch(result[k]) for k in ("head", "base")):
            raise ValueError
        if result["state"] not in ("open", "closed"):
            raise ValueError
    except (KeyError, TypeError, AttributeError, ValueError):
        raise MonitorError(2, "Invalid or incomplete PR identity") from None
    return result


def verify_identity(first, current):
    if current["state"] != "open":
        raise MonitorError(3, "PR is closed or merged")
    if any(first[k] != current[k] for k in ("head", "head_ref", "head_repo")):
        raise MonitorError(4, "PR head changed; revalidate new candidate")
    if any(first[k] != current[k] for k in ("base", "base_ref")):
        raise MonitorError(5, "PR base changed; revalidate new candidate")


def normalize_check(item):
    kind = item.get("__typename")
    if kind == "CheckRun" or (kind is None and "name" in item):
        name, link = item["name"], item.get("detailsUrl")
        status = item["status"].upper()
        state = item.get("conclusion") or status
        state = state.upper() if status == "COMPLETED" else status
    elif kind == "StatusContext" or (kind is None and "context" in item):
        name, link = item["context"], item.get("targetUrl")
        state = item["state"].upper()
    else:
        raise ValueError
    if not isinstance(name, str) or not name or state not in PENDING | NONPASS | {"SUCCESS"}:
        raise ValueError
    # Expose only ordinary HTTP(S) check links; no credentials or fragments from
    # arbitrary log output. Treat external links as untrusted data.
    if isinstance(link, str):
        try:
            parts = urlsplit(link)
            if parts.scheme in ("http", "https") and parts.hostname and not parts.username and not parts.password:
                link = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
            else:
                link = None
        except ValueError:
            link = None
    else:
        link = None
    return {"name": name, "state": state, "link": link}


def checks(repo, pr, head, deadline):
    data = gh_json(["pr", "view", str(pr), "--repo", repo, "--json",
                    "headRefOid,statusCheckRollup"], deadline)
    try:
        if data["headRefOid"] != head:
            raise MonitorError(4, "Check rollup head changed")
        raw = data["statusCheckRollup"]
        if not isinstance(raw, list):
            raise ValueError
        return [normalize_check(item) for item in raw]
    except (KeyError, TypeError, AttributeError, ValueError):
        raise MonitorError(2, "Invalid or unsupported check rollup") from None


def evaluate(records, required, observe_only):
    by_name = {name: [c for c in records if c["name"] == name] for name in required}
    missing = [name for name, found in by_name.items() if not found]
    ambiguous = [name for name, found in by_name.items() if len(found) > 1]
    selected = [c for c in records if c["name"] in required] if required else records
    failed = [c for c in selected if c["state"] in (NONPASS if required else FAILURE)]
    pending = [c for c in selected if c["state"] in PENDING]
    report = {"checks": records, "required": required, "missing": missing,
              "ambiguous": ambiguous, "failed": failed, "pending": pending}
    if failed:
        return "failed", 1, report
    if not records or missing or ambiguous:
        return "unregistered", 6, report
    if pending:
        return "pending", 8, report
    if not required or observe_only:
        return "observed_only", 6, report
    return "passed", 0, report


def monitor(args):
    started = time.monotonic()
    deadline = started + args.timeout
    registration_deadline = min(deadline, started + args.registration_grace)
    report = {"repo": args.repo, "pr": args.pr, "status": "unverified"}
    try:
        first = candidate(args.repo, args.pr, deadline)
        report["candidate"] = first
        verify_identity(first, first)
        while True:
            current = candidate(args.repo, args.pr, deadline)
            verify_identity(first, current)
            records = checks(args.repo, args.pr, first["head"], deadline)
            verify_identity(first, candidate(args.repo, args.pr, deadline))
            status, code, details = evaluate(records, args.require_check, args.observe_only)
            report.update(details, status=status)
            now = time.monotonic()
            if args.snapshot or code in (0, 1) or status == "observed_only":
                break
            if status == "unregistered" and now >= registration_deadline:
                break
            if now >= deadline:
                raise MonitorError(124, "Watch deadline expired")
            limit = registration_deadline if status == "unregistered" else deadline
            time.sleep(min(args.interval, max(0, limit - now)))
    except MonitorError as error:
        code = error.code
        report.update(status={3: "closed", 4: "stale_head", 5: "changed_base",
                              124: "timeout"}.get(code, "unverified"),
                      message=str(error))
    except KeyboardInterrupt:
        code = 130
        report.update(status="cancelled", message="Watch cancelled")
    report["exit_code"] = code
    report["elapsed_seconds"] = round(time.monotonic() - started, 2)
    print(json.dumps(report, indent=2))
    return code


def positive(value):
    parsed = float(value)
    if not 0 < parsed < float("inf"):
        raise argparse.ArgumentTypeError("must be finite and positive")
    return parsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--require-check", action="append", default=[])
    parser.add_argument("--timeout", type=positive, default=1800)
    parser.add_argument("--registration-grace", type=positive, default=180)
    parser.add_argument("--interval", type=positive, default=15)
    parser.add_argument("--snapshot", action="store_true")
    parser.add_argument("--observe-only", action="store_true")
    args = parser.parse_args()
    if not REPO.fullmatch(args.repo) or args.pr < 1:
        parser.error("Expected OWNER/REPO and positive PR number")
    if any(not name.strip() for name in args.require_check):
        parser.error("Required check names cannot be empty")
    args.require_check = list(dict.fromkeys(args.require_check))
    return monitor(args)


if __name__ == "__main__":
    sys.exit(main())
