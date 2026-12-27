"""Offline regression checks for the CI-to-release trust boundary."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/release.yml").read_text()
CI = (ROOT / ".github/workflows/ci.yml").read_text()
SHA = "a" * 40


class ReleaseWorkflowTests(unittest.TestCase):
    def test_only_completed_main_ci_triggers_release(self):
        trigger = WORKFLOW.split("\non:\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(trigger, "  workflow_run:\n    workflows: [ci]\n"
                                  "    types: [completed]\n    branches: [main]")
        self.assertNotIn("workflow_call:", CI)
        self.assertNotIn("uses: ./.github/workflows/ci.yml", WORKFLOW)

    def test_trusted_ci_event_required(self):
        gate = WORKFLOW.split("    if: >-\n", 1)[1].split("\n    runs-on:", 1)[0]
        for condition in (
            "github.repository == 'peterjokumsen/agent-skills'",
            "github.event.workflow_run.conclusion == 'success'",
            "github.event.workflow_run.head_branch == 'main'",
            "github.event.workflow_run.head_repository.id == github.event.repository.id",
            "(github.event.workflow_run.event == 'push' ||",
            "github.event.workflow_run.event == 'workflow_dispatch')",
        ):
            with self.subTest(condition=condition):
                self.assertIn(condition, gate)
        self.assertIn("VALIDATED_SHA: ${{ github.event.workflow_run.head_sha }}", WORKFLOW)
        self.assertNotIn("$GITHUB_SHA", WORKFLOW)
        self.assertIn("if: steps.candidate.outputs.current == 'true'", WORKFLOW)
        checkout = WORKFLOW.split("uses: actions/checkout", 1)[1].split("      - name:", 1)[0]
        self.assertNotIn("ref:", checkout)
        self.assertNotIn("repository:", checkout)
        self.assertIn("if: steps.checkout-candidate.outputs.current == 'true'", WORKFLOW)
        self.assertIn("fetch-depth: 0", WORKFLOW)
        self.assertIn("persist-credentials: false", WORKFLOW)
        self.assertIn("run: python3 scripts/release_skills.py", WORKFLOW)
        self.assertIn("contents: write", WORKFLOW)
        self.assertNotIn("pull-requests: write", WORKFLOW)
        self.assertNotIn("issues: write", WORKFLOW)
        self.assertNotIn("release-please", WORKFLOW)
        self.assertIn("cancel-in-progress: false", WORKFLOW)
        self.assertNotIn("actions/download-artifact", WORKFLOW)

    def run_candidate_guard(self, validated, head, gh_exit=0):
        match = re.search(r"^        run: \|\n((?:^          .*\n)+)", WORKFLOW, re.M)
        self.assertIsNotNone(match, "Candidate guard is missing")
        script = textwrap.dedent(match.group(1))
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            gh = folder / "gh"
            gh.write_text('#!/bin/sh\n[ "$FAKE_GH_EXIT" = 0 ] || exit "$FAKE_GH_EXIT"\n'
                          'printf "%s\\n" "$FAKE_HEAD_SHA"\n')
            gh.chmod(0o755)
            output = folder / "output"
            env = dict(os.environ, PATH=temp + os.pathsep + os.environ["PATH"],
                       VALIDATED_SHA=validated, FAKE_HEAD_SHA=head,
                       FAKE_GH_EXIT=str(gh_exit), GITHUB_OUTPUT=str(output),
                       GITHUB_REPOSITORY="peterjokumsen/agent-skills")
            result = subprocess.run(["bash", "-c", script], env=env,
                                    capture_output=True, text=True, timeout=5)
            return result.returncode, output.read_text() if output.exists() else ""

    def test_matching_commit_allows_release(self):
        self.assertEqual(self.run_candidate_guard(SHA, SHA), (0, "current=true\n"))

    def test_stale_commit_skips_release(self):
        self.assertEqual(self.run_candidate_guard(SHA, "b" * 40),
                         (0, "current=false\n"))

    def test_missing_or_invalid_commit_fails_closed(self):
        for invalid in ("", "not-a-sha"):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.run_candidate_guard(invalid, SHA), (1, ""))

    def test_invalid_main_head_fails_closed(self):
        self.assertEqual(self.run_candidate_guard(SHA, "not-a-sha"), (1, ""))

    def test_candidate_guard_precedes_checkout_and_publishing(self):
        guard = WORKFLOW.index("id: candidate")
        checkout = WORKFLOW.index("uses: actions/checkout")
        publish = WORKFLOW.index("run: python3 scripts/release_skills.py")
        self.assertLess(guard, checkout)
        verification = WORKFLOW.index("id: checkout-candidate")
        self.assertLess(checkout, verification)
        self.assertLess(verification, publish)
        self.assertEqual(WORKFLOW.count("if: steps.candidate.outputs.current == 'true'"), 2)
        self.assertEqual(WORKFLOW.count("if: steps.checkout-candidate.outputs.current == 'true'"), 1)

    def run_checkout_guard(self, validated, checked_out, git_exit=0):
        section = WORKFLOW.split("id: checkout-candidate", 1)[1]
        match = re.search(r"^        run: \|\n((?:^          .*\n)+)", section, re.M)
        self.assertIsNotNone(match)
        script = textwrap.dedent(match.group(1))
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            git = folder / "git"
            git.write_text('#!/bin/sh\n[ "$FAKE_GIT_EXIT" = 0 ] || exit "$FAKE_GIT_EXIT"\n'
                           'printf "%s\\n" "$FAKE_HEAD_SHA"\n')
            git.chmod(0o755)
            output = folder / "output"
            env = dict(os.environ, PATH=temp + os.pathsep + os.environ["PATH"],
                       VALIDATED_SHA=validated, FAKE_HEAD_SHA=checked_out,
                       FAKE_GIT_EXIT=str(git_exit), GITHUB_OUTPUT=str(output))
            result = subprocess.run(["bash", "-c", script], env=env,
                                    capture_output=True, text=True, timeout=5)
            return result.returncode, output.read_text() if output.exists() else ""

    def test_checkout_matching_candidate_allows_execution(self):
        self.assertEqual(self.run_checkout_guard(SHA, SHA), (0, "current=true\n"))

    def test_checkout_different_candidate_skips_execution(self):
        self.assertEqual(self.run_checkout_guard(SHA, "b" * 40), (0, "current=false\n"))

    def test_checkout_guard_errors_fail_closed(self):
        self.assertEqual(self.run_checkout_guard("", SHA), (1, ""))
        code, output = self.run_checkout_guard(SHA, SHA, git_exit=2)
        self.assertNotEqual(code, 0)
        self.assertEqual(output, "")

    def test_api_failure_does_not_authorize_release(self):
        code, output = self.run_candidate_guard(SHA, SHA, gh_exit=2)
        self.assertNotEqual(code, 0)
        self.assertEqual(output, "")


if __name__ == "__main__":
    unittest.main()
