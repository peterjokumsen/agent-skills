"""Offline checks for the distributed OpenCode Markdown command templates."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
COMMANDS = ROOT / "commands/opencode"
AGENTS = {
    "review": "plan", "commit": "plan", "handoff": "plan",
    "workflow": "plan",
    "affected": "build", "infra-check": "build", "pr": "build",
    "monitor": "build", "implement": "build", "cleanup": "build",
    "sonar": "build",
}
SKILL_REFERENCES = {
    "pr": {"create-pr", "stack-pr", "monitor-pr", "sonar-scan"},
    "monitor": {"monitor-pr"},
    "implement": {"create-pr", "stack-pr", "monitor-pr", "sonar-scan"},
    "sonar": {"sonar-scan"},
}


class OpenCodeCommandTests(unittest.TestCase):
    def test_exact_command_inventory(self):
        self.assertEqual(
            {p.name for p in COMMANDS.iterdir()
             if p.is_file() and p.suffix in (".md", ".py")},
            {name + ".md" for name in AGENTS} | {"cleanup_plan.py"},
        )

    def test_command_frontmatter_and_arguments(self):
        for name, agent in AGENTS.items():
            with self.subTest(command=name):
                file = COMMANDS / (name + ".md")
                self.assertTrue(file.is_file())
                self.assertFalse(file.is_symlink())
                raw = file.read_text(encoding="utf-8")
                match = re.fullmatch(
                    r"---\ndescription: ([^\n:]+)\nagent: (plan|build)\n---\n\n(.+)\n",
                    raw, re.S,
                )
                self.assertIsNotNone(match, "Expected supported Markdown frontmatter")
                description, actual_agent, body = match.groups()
                self.assertTrue(description.strip())
                self.assertEqual(actual_agent, agent)
                self.assertEqual(body.count("$ARGUMENTS"), 1)
                self.assertNotIn("!`", body, "No pre-prompt shell execution")
                self.assertIn("AGENTS.md", body)

    def test_skill_routing_references_exist(self):
        skill_names = sorted(
            path.name for path in (ROOT / "skills").iterdir() if path.is_dir()
        )
        pattern = "|".join(re.escape(skill) for skill in skill_names)
        for name in AGENTS:
            body = (COMMANDS / (name + ".md")).read_text(encoding="utf-8")
            references = set(re.findall(rf"`({pattern})`", body))
            with self.subTest(command=name):
                self.assertEqual(references, SKILL_REFERENCES.get(name, set()))
                for skill in references:
                    self.assertTrue((ROOT / "skills" / skill / "SKILL.md").is_file())

    def test_sonar_command_safety_contract(self):
        body = (COMMANDS / "sonar.md").read_text(encoding="utf-8")
        safeguards = (
            "Default invocation is planning/read-only preflight",
            "`--fix` explicitly authorizes bounded source remediation",
            "Do not use `--submit` or any cloud upload unless the user explicitly authorizes",
            "existing developer environment token",
            "never as CLI arguments",
            "do not perform credential lookup",
            "Never create Sonar projects",
            "settings/exclusions/quality gates/plans/paid services",
            "official main or pull-request analysis",
            "arbitrary fallback scans",
            "Connected Mode or manual verification",
            "Never claim a pass",
            "Do not hide or suppress findings",
            "weaken tests or modify unrelated code",
            "Preserve repository remediation limits and any existing attempt budget",
            "explicit user consent",
            "never automatically resubmit in a loop",
            "advisory only",
            "repository-native wrapper around the pinned shared `sonar-local` binary",
            "exact binary version check",
            "canonical v1 result contract",
            "Do not duplicate scanner, Sonar API or tool installation logic",
            "capability evidence",
            "exact task revision attribution",
            "preflight-ready",
            "actual scan findings or gate",
            "do not add v2 or older-contract compatibility",
            "offline preflight records capability as not-evaluated",
            "pinned shared CLI verify cloud capability immediately before uploading",
        )
        for safeguard in safeguards:
            with self.subTest(safeguard=safeguard):
                self.assertIn(safeguard, body)

    def test_workflow_commands_integrate_optional_preflight(self):
        for name in ("pr", "implement"):
            body = (COMMANDS / (name + ".md")).read_text(encoding="utf-8")
            with self.subTest(command=name):
                self.assertIn("optional repository-local Sonar preflight", body)
                self.assertIn("advisory", body)
                self.assertIn("duplicate scans", body)
                self.assertIn("exact-head CI/Sonar", body)
                self.assertIn("missing local evidence as a pass", body)
                self.assertIn("pinned shared `sonar-local` binary", body)
                self.assertIn("canonical v1", body)
                self.assertIn("preflight-ready", body)
                self.assertIn("scanner", body)
        body = (COMMANDS / "workflow.md").read_text(encoding="utf-8")
        self.assertIn("optional repository-local Sonar preflight", body)
        self.assertIn("cloud-upload authorization", body)
        self.assertIn("duplicate-scan avoidance", body)
        self.assertIn("advisory versus authoritative exact-head evidence", body)
        self.assertIn("pinned shared binary", body)
        self.assertIn("exact binary version-check", body)
        self.assertIn("canonical v1 result contract", body)
        self.assertIn("preflight-ready versus actual scan findings/gate", body)

    def test_workflow_audit_report_contract(self):
        body = (COMMANDS / "workflow.md").read_text(encoding="utf-8")
        headings = re.findall(r"^## (.+)$", body, re.M)
        self.assertEqual(headings, [
            "Applicable sources and precedence",
            "Effective runbook",
            "Evidence and gaps",
            "Approval boundaries",
        ])
        # A workflow audit describes commands but must not invoke them.
        self.assertIn("Do not execute discovered workflow or validation commands", body)
        self.assertIn("Return the report in chat and stop", body)

    def test_cleanup_safety_contract(self):
        body = (COMMANDS / "cleanup.md").read_text(encoding="utf-8")
        self.assertIn("## Inspect and preview", body)
        self.assertIn("## Apply confirmed plan", body)
        self.assertTrue((COMMANDS / "cleanup_plan.py").is_file())
        safeguards = (
            "No cleanup is authorized by invocation alone",
            "explicit confirmation of the exact plan before any cleanup mutation",
            "Never treat arguments as confirmation",
            "open PR heads and bases",
            "git merge-base --is-ancestor",
            "current or main worktree",
            "locked worktrees",
            "detached HEAD worktrees",
            "untracked or ignored files",
            "confirm no session/process needs the listed worktrees",
            "git worktree prune --dry-run --verbose",
            "git remote prune --dry-run",
            "immediately before each operation",
            "git worktree remove -- <path>",
            "git worktree remove --force -- <exact-path>",
            "git branch -d -- <branch>",
            "Never force branch deletion",
            "delete tags or remote branches",
            "Honor Git refusals",
            "safe_to_remove",
            "requires_review",
            "in_use",
            "identical",
            "disposable_generated",
            "unique",
            "modified",
            "deleted",
            "unknown",
            "main worktree",
            "executable mode",
            "never follow symlinks",
            "must not print file contents",
            "generated_artifacts",
            "exact repository-relative paths of untracked or ignored files",
            "staged index blob",
            "symlink fingerprints bind a digest",
            "configuration can never reclassify tracked changes as disposable",
            "`--only-worktree` removes only the named worktrees and no branches",
            "`--only-branch` deletes only the named branches and never removes unrelated worktrees",
            "refreshed external session/policy/freshness evidence",
            "Never reuse the pre-attempt external snapshot",
            "--confirm-force <exact-path>=<force-digest>",
            "Supported CLI workflow",
            "without first attempting a failing normal removal",
            "without requiring a failed normal removal first",
            "the planner skips or refuses the mutation and no filesystem/Git change occurs",
            "preservation suggestions",
            "separately confirm the candidate-specific discard digest",
            "--confirm-discard <exact-path>=<discard-digest>",
            "never authorizes losing unpublished commits",
            "Never double-force, unlock, or force an unexpected refusal",
            "fresh revalidation of files, worktree state, usage, branch/HEAD and repository identity",
            "immutable fingerprints",
            "reclassifies local files and compares candidate/file fingerprints",
            "never automatically overwrite, merge, clean, or discard",
            "A matching main-worktree copy is preservation evidence",
            "cleanup_plan.py",
            "evidence-schema",
            "exact plan digest",
            "separate worktree removal and local branch cleanup plans",
            "independent of branch retention",
            "squash and rebase merges",
            "without automatically retaining unused worktrees",
            "ignored/generated artifacts",
            "remediation suggestions",
            "assume-unchanged",
            "skip-worktree",
            "sparse-index",
            "freshness",
            "captured_at",
            "nonce",
            "rejects reused or stale evidence",
            "does not require unrelated PR/stack/integration evidence",
            "refuses to overwrite existing plan output files",
            "reused/changed tips",
            "active stack dependencies",
            "fingerprints",
            "skips changed candidates",
            "only normal non-forced Git deletion",
        )
        for safeguard in safeguards:
            with self.subTest(safeguard=safeguard):
                self.assertIn(safeguard, body)
        self.assertLess(body.index("explicit confirmation of the exact plan"),
                        body.index("## Apply confirmed plan"))

    def test_installation_catalog_includes_all_commands(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for name in AGENTS:
            with self.subTest(command=name):
                self.assertIn(f"commands/opencode/{name}.md", readme)


if __name__ == "__main__":
    unittest.main()
