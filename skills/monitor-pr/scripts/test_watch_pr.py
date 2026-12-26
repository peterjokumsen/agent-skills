"""Offline end-to-end tests against a fake gh executable; no live mutation."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("watch_pr.py")
FAKE = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
p = Path(os.environ['FAKE_GH_COUNTER'])
counts = json.loads(p.read_text()) if p.exists() else {'api': 0, 'pr': 0}
kind = sys.argv[1]
i = counts[kind]
counts[kind] += 1
p.write_text(json.dumps(counts))
data = json.loads(os.environ['FAKE_GH_DATA'])[kind]
item = data[min(i, len(data)-1)]
if item == 'error':
    print('secret=private-test-value', file=sys.stderr)
    sys.exit(1)
if item == 'invalid':
    print('not json')
else:
    print(json.dumps(item))
"""


def pr(head="a", base="b", state="open", base_ref="main"):
    return {"number": 5, "html_url": "https://github.com/a/b/pull/5",
            "state": state, "draft": False,
            "head": {"sha": head*40, "ref": "feature", "repo": {"full_name": "a/b"}},
            "base": {"sha": base*40, "ref": base_ref, "repo": {"full_name": "a/b"}}}


def check(name="CI", state="SUCCESS"):
    return {"__typename": "CheckRun", "name": name,
            "status": "IN_PROGRESS" if state == "IN_PROGRESS" else "COMPLETED",
            "conclusion": state, "detailsUrl": "https://github.com/a/b/actions/runs/1/job/2"}


def rollup(*checks, head="a"):
    return {"headRefOid": head*40, "statusCheckRollup": list(checks)}


class WatchTests(unittest.TestCase):
    def run_case(self, api=None, rolls=None, flags=None, required=True):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "gh"
            fake.write_text(FAKE)
            fake.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       FAKE_GH_COUNTER=str(Path(tmp) / "counter"),
                       FAKE_GH_DATA=json.dumps({"api": api or [pr()],
                                                "pr": rolls or [rollup(check())]}))
            cmd = [sys.executable, str(SCRIPT), "--repo", "a/b", "--pr", "5",
                   "--timeout", "5", "--registration-grace", "1", "--interval", ".05"]
            if required:
                cmd.extend(["--require-check", "CI"])
            cmd.extend(flags or [])
            out = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=10)
            self.assertNotIn("private-test-value", out.stdout + out.stderr)
            report = json.loads(out.stdout)
            self.assertEqual(out.returncode, report["exit_code"])
            return report

    def test_success(self):
        self.assertEqual(self.run_case()["status"], "passed")

    def test_registration_then_pass(self):
        self.assertEqual(self.run_case(rolls=[rollup(), rollup(check())])["exit_code"], 0)

    def test_pending_then_pass(self):
        self.assertEqual(self.run_case(rolls=[rollup(check(state="IN_PROGRESS")), rollup(check())])["exit_code"], 0)

    def test_missing(self):
        self.assertEqual(self.run_case(rolls=[rollup()])["exit_code"], 6)

    def test_missing_explicit_gate(self):
        self.assertEqual(self.run_case(flags=["--require-check", "Sonar"])["missing"], ["Sonar"])

    def test_non_success(self):
        for state in ["FAILURE", "SKIPPED", "NEUTRAL", "CANCELLED", "TIMED_OUT"]:
            with self.subTest(state=state):
                self.assertEqual(self.run_case(rolls=[rollup(check(state=state))])["exit_code"], 1)

    def test_duplicate(self):
        self.assertEqual(self.run_case(rolls=[rollup(check(), check())], flags=["--snapshot"])["ambiguous"], ["CI"])

    def test_unknown_policy(self):
        self.assertEqual(self.run_case(required=False)["status"], "observed_only")

    def test_observe_only(self):
        self.assertEqual(self.run_case(flags=["--observe-only"])["exit_code"], 6)

    def test_pending_snapshot(self):
        self.assertEqual(self.run_case(rolls=[rollup(check(state="IN_PROGRESS"))], flags=["--snapshot"])["exit_code"], 8)

    def test_stale_head(self):
        self.assertEqual(self.run_case(api=[pr(), pr(), pr(head="c")])["exit_code"], 4)

    def test_changed_base(self):
        self.assertEqual(self.run_case(api=[pr(), pr(), pr(base="c")])["exit_code"], 5)

    def test_retarget_same_sha(self):
        self.assertEqual(self.run_case(api=[pr(), pr(), pr(base_ref="parent")])["exit_code"], 5)

    def test_closed(self):
        self.assertEqual(self.run_case(api=[pr(state="closed")])["exit_code"], 3)

    def test_stale_rollup(self):
        self.assertEqual(self.run_case(rolls=[rollup(check(), head="c")])["exit_code"], 4)

    def test_cli_and_json_errors(self):
        for value in ["error", "invalid"]:
            self.assertEqual(self.run_case(rolls=[value])["exit_code"], 2)

    def test_external_status(self):
        status = {"__typename": "StatusContext", "context": "CI", "state": "SUCCESS",
                  "targetUrl": "https://sonar.example/check"}
        self.assertEqual(self.run_case(rolls=[rollup(status)])["exit_code"], 0)

    def test_optional_failure_visible(self):
        result = self.run_case(rolls=[rollup(check(), check("optional", "FAILURE"))])
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["checks"][1]["state"], "FAILURE")

    def test_link_removes_query_and_fragment(self):
        c = check(state="FAILURE")
        c["detailsUrl"] += "?token=private-test-value#private-test-value"
        result = self.run_case(rolls=[rollup(c)])
        self.assertEqual(result["failed"][0]["link"], "https://github.com/a/b/actions/runs/1/job/2")

    def test_unknown_policy_skipped_not_verified(self):
        result = self.run_case(rolls=[rollup(check(state="SKIPPED"))], required=False)
        self.assertEqual(result["exit_code"], 6)
        self.assertEqual(result["checks"][0]["state"], "SKIPPED")

    def test_timeout(self):
        result = self.run_case(rolls=[rollup(check(state="IN_PROGRESS"))],
                               flags=["--timeout", ".4"])
        self.assertEqual(result["exit_code"], 124)


if __name__ == "__main__":
    unittest.main()
