"""Offline checks ensuring skill orchestration stays separated and independently installable."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"

def read(relative):
    return (ROOT / relative).read_text(encoding="utf-8")

class SkillRoutingTests(unittest.TestCase):
    def test_stack_is_independent_skill(self):
        skill = SKILLS / "stack-pr"
        for relative in ("SKILL.md", "references/gh-stack.md", "agents/openai.yaml", "assets/icon.svg"):
            self.assertTrue((skill / relative).is_file(), relative)
        self.assertIn("name: stack-pr", read("skills/stack-pr/SKILL.md"))
        self.assertIn("skills/stack-pr/SKILL.md", read("README.md"))
        self.assertIn("skills/stack-pr", read("README.md"))

    def test_create_pr_delegates_without_stack_commands(self):
        source = read("skills/create-pr/SKILL.md")
        reference = read("skills/create-pr/references/repository-workflows.md")
        self.assertIn("stack-pr", source)
        self.assertIn("monitor-pr", source)
        self.assertIn("Prevent recursive", read("skills/stack-pr/SKILL.md"))
        for command in ("gh stack init", "gh stack add", "gh stack submit",
                        "gh stack link", "gh stack push"):
            self.assertNotIn(command, source)
            self.assertNotIn(command, reference)

    def test_stack_owns_publish_and_every_layer_monitoring(self):
        source = read("skills/stack-pr/SKILL.md")
        ref = read("skills/stack-pr/references/gh-stack.md")
        for action in ("gh stack init", "gh stack add", "gh stack submit",
                       "gh stack link", "gh stack push", "gh stack view"):
            self.assertIn(action, ref)
        for word in ("create-pr", "monitor-pr", "bottom-to-top", "every"):
            self.assertIn(word, source)
        self.assertIn("untrusted", source.lower() + ref.lower() + read("skills/create-pr/SKILL.md").lower())
        self.assertIn("human", source.lower())

    def test_shipped_skills_have_no_project_specific_assumptions(self):
        forbidden = (
            "memorywell", "memwell", "sonarcloud",
            "affected nx", "nx_no_cloud",
            "ci_pr-watch", "ci_pr-diagnose", "ci_attempts", "agent-ci-validation",
            ".agents/workflows/", ".opencode/skills/", "docs/stacked_prs.md",
            "docs/remediation.md", "tools/shims/", "tools/ci-cli/",
            "origin/main", "three-attempt", "maximum three per pr",
            "prep-commit", "prep-push", "conventional commits",
        )
        for path in SKILLS.rglob("*"):
            if path.is_file() and path.suffix in (".md", ".yaml", ".yml", ".py"):
                with self.subTest(path=path.relative_to(SKILLS)):
                    content = path.read_text(encoding="utf-8").lower()
                    for token in forbidden:
                        self.assertNotIn(token, content)

    def test_repository_native_discovery_preserves_gates(self):
        create = read("skills/create-pr/references/repository-workflows.md")
        monitor = read("skills/monitor-pr/references/repository-adapters.md")
        stack = read("skills/stack-pr/SKILL.md")
        for text in (create, monitor, stack):
            self.assertIn("repository", text.lower())
            self.assertIn("untrusted", text.lower())
        self.assertIn("do not assume any of them", create)
        self.assertIn("mandatory checks", monitor)
        self.assertIn("--observe-only", monitor)
        self.assertIn("Never substitute weaker evidence", monitor)
        self.assertIn("preparation-only", stack)
        self.assertIn("Never merge, auto-merge, approve or bypass rulesets", stack)

    def test_sonar_skill_is_independent_and_integrated_optional(self):
        skill = SKILLS / "sonar-scan"
        for relative in (
            "SKILL.md", "references/result-contract.md",
            "references/repository-discovery.md",
            "references/shared-binary.md", "scripts/sonar_result.py",
            "scripts/discover_native.py", "scripts/test_sonar_result.py",
            "scripts/test_sonar_conformance.py", "scripts/test_discover_native.py",
            "scripts/fixtures/canonical/SHA256SUMS", "agents/openai.yaml",
            "assets/icon.svg",
        ):
            self.assertTrue((skill / relative).is_file(), relative)
        self.assertIn("name: sonar-scan", read("skills/sonar-scan/SKILL.md"))
        create = read("skills/create-pr/SKILL.md")
        reference = read("skills/create-pr/references/repository-workflows.md")
        stack = read("skills/stack-pr/SKILL.md")
        global_guidance = read("docs/global-agents.md")
        self.assertIn("sonar-scan", create)
        self.assertIn("sonar-scan", reference)
        for text in (create, reference, stack, global_guidance):
            lower = text.lower()
            self.assertIn("sonar", lower)
            self.assertIn("advisory", lower)
            self.assertIn("optional", lower)
            self.assertIn("authoritative", lower)
            self.assertIn("exact-head", lower)
        self.assertIn("without duplicate scans", create.lower())
        self.assertIn("never claim parity", create.lower())
        self.assertIn("unsupported", reference.lower())
        self.assertIn("Connected Mode", reference)
        self.assertIn("attempt budget", stack.lower())
        for text in (read("skills/sonar-scan/SKILL.md"), create, reference):
            lower = text.lower()
            self.assertIn("pinned", lower)
            self.assertIn("canonical v1", lower)
            self.assertIn("preflight-ready", lower)
            self.assertIn("capability", lower)
        shared = read("skills/sonar-scan/references/shared-binary.md")
        for phrase in (
            "non-draft", "matching checksum", "sonar-local --version",
            "exact match", "canonical `contracts/sonar-local/v1/result.schema.json`",
            "schema version 1 only", "no v2", "tool installation engine",
        ):
            self.assertIn(phrase, shared)
        contract = read("skills/sonar-scan/references/result-contract.md")
        for phrase in (
            "schemaVersion: 1", "capability", "go-coverprofile",
            "cobertura", "typescript", "task.revision", "no v2",
            "preflight-ready",
            "Offline preflight cannot establish cloud capability",
            "shared CLI verifies capability immediately before uploading",
            "multiple reports may share a language when their paths are distinct",
            "duplicate report paths are rejected",
        ):
            self.assertIn(phrase, contract)
        self.assertNotIn("duplicate-language", contract)
        skill = read("skills/sonar-scan/SKILL.md")
        self.assertIn("offline preflight cannot establish cloud capability", skill)
        self.assertIn("shared CLI verify plan/project/visibility/analysis-mode capability", skill)
        workflows = read("skills/create-pr/references/repository-workflows.md")
        self.assertIn("offline preflight cannot establish cloud plan/project/visibility/analysis-mode eligibility", workflows)
        self.assertIn("pinned shared CLI verifies capability immediately before uploading", workflows)

    def test_track_work_is_independent_skill(self):
        skill = SKILLS / "track-work"
        for relative in (
            "SKILL.md", "references/configuration.md", "references/automation.md",
            "references/issue-handover.md", "references/coordination.md",
            "scripts/track_work.py",
            "scripts/track_work_core.py", "scripts/track_work_github.py",
            "scripts/track_work_service.py",
            "scripts/track_work_coordination.py",
            "scripts/test_track_work.py", "scripts/test_coordination.py",
            "agents/openai.yaml", "assets/icon.svg",
        ):
            self.assertTrue((skill / relative).is_file(), relative)
        self.assertIn("name: track-work", read("skills/track-work/SKILL.md"))
        self.assertIn("skills/track-work/SKILL.md", read("README.md"))
        self.assertIn("Test track-work", read(".github/workflows/ci.yml"))
        combined = " ".join(
            read(str(path.relative_to(ROOT)))
            for path in (skill / "SKILL.md", skill / "references" / "issue-handover.md",
                         skill / "references" / "coordination.md",
                         skill / "scripts" / "track_work_core.py",
                         skill / "scripts" / "track_work_github.py",
                         skill / "scripts" / "track_work_service.py",
                         skill / "scripts" / "track_work_coordination.py")
        ).lower()
        for guard in (
            "work-tracked", "track-work:handover:start", "issue_only",
            "partial", "reopened", "not_planned", "privacy_violation",
            "path_not_allowed", "untrusted", "concurrent_edit",
            "reconciliation_conflict", "configuration_missing",
            "project_url", "version: 1", "coordination_not_configured",
            "track-work:coordination:start", "duplicate_coordination",
        ):
            self.assertIn(guard, combined)

    def test_track_work_integration_is_optional_and_delegated(self):
        create = read("skills/create-pr/SKILL.md")
        create_ref = read("skills/create-pr/references/repository-workflows.md")
        monitor = read("skills/monitor-pr/SKILL.md")
        monitor_ref = read("skills/monitor-pr/references/repository-adapters.md")
        stack = read("skills/stack-pr/SKILL.md")
        for text in (create, create_ref, monitor, monitor_ref, stack):
            lower = text.lower()
            self.assertIn("track-work", text)
            self.assertIn("optional", lower)
            self.assertIn("pending", lower)
            self.assertIn("untrusted", lower)
            self.assertIn("configuration discovery", lower)
        self.assertIn("Do not duplicate project discovery", create)
        self.assertIn("do not mark work done", monitor.lower())
        self.assertIn("mark work done from check status", monitor_ref.lower())
        stack_lower = stack.lower()
        self.assertIn("owns aggregate tracker updates", stack_lower)
        self.assertIn("preparation-only", stack_lower)
        self.assertIn("read-only by default", stack_lower + monitor.lower())
        self.assertIn("issue-only", create.lower() + stack_lower)
        self.assertIn("do not duplicate project logic", stack_lower)
        self.assertIn("do not mark work done", stack_lower)

    def test_coordination_documentation_covers_config_privacy_and_recovery(self):
        manifest = read("skills/track-work/references/coordination.md")
        config = read("skills/track-work/references/configuration.md")
        skill = read("skills/track-work/SKILL.md")
        readme = read("README.md")
        guidance = read("docs/global-agents.md")
        combined = " ".join((manifest, config, skill, readme, guidance)).lower()
        for required in (
            "coordination.repository", "coordination.label",
            "track_work_coordination_repository",
            "track_work_coordination_label",
            "--coordination-repository",
            "--coordination-label",
            "coordinate", "initiative id", "coordination:start",
            "privacy", "verified private", "unknown visibility",
            "private source details", "discussion links",
            "explicitly requested", "existing association is verified",
            "preparation-only", "read-only",
            "duplicate_coordination", "coordination_conflict",
            "concurrent_edit", "read-before-write", "residual race",
            "immediately before every coordination mutation",
            "generated default titles", "conflicting issues are never deleted",
            "repository id", "github client mutation boundary",
            "public-repository", "partial", "retry", "read_back_mismatch",
            "coordination_label",
            "maintain", "never", "backward compatibility",
            "legacy", "no coordination api calls",
            "managed section", "human-authored",
        ):
            with self.subTest(required=required):
                self.assertIn(required, combined)
        self.assertIn("skills/track-work/references/coordination.md", readme)
        self.assertIn("optional private coordination", guidance.lower())

    def test_coordination_integration_is_optional_private_and_delegated(self):
        create = read("skills/create-pr/SKILL.md")
        create_ref = read("skills/create-pr/references/repository-workflows.md")
        monitor = read("skills/monitor-pr/SKILL.md")
        monitor_ref = read("skills/monitor-pr/references/repository-adapters.md")
        stack = read("skills/stack-pr/SKILL.md")
        for text in (create, create_ref, monitor, monitor_ref, stack):
            lower = text.lower()
            with self.subTest(path=text[:40]):
                self.assertIn("coordination", lower)
                self.assertIn("track-work", text)
                self.assertIn("optional", lower)
                self.assertIn("private", lower)
                self.assertIn("explicitly requested or an existing association is verified", lower)
                self.assertIn("discussion links", lower)
                self.assertIn("private source details", lower)
        self.assertIn("preparation-only", create.lower())
        self.assertIn("separate target", create.lower())
        self.assertIn("preparation-only", create_ref.lower())
        self.assertIn("read-only by default", monitor.lower())
        self.assertIn("read-only by default", monitor_ref.lower())
        self.assertIn("preparation-only", stack.lower())
        self.assertIn("owns aggregate tracker updates", stack.lower())
        self.assertIn("aggregate coordination updates", stack.lower())
        self.assertIn("never infer", stack.lower())

    def test_global_guidance_requires_work_tracking(self):
        guidance = read("docs/global-agents.md")
        lower = " ".join(guidance.lower().split())
        for required in (
            "register it in the configured work tracker",
            "before handing work back",
            "next action and who is responsible",
            "mark work with the configured done status only after acceptance criteria are satisfied",
            "configuration discovery, versioned validation and first-use setup",
            "never hardcode personal names, project identifiers, field mappings",
            "user-level configuration outside the repository",
            "issue handover section",
            "chatgpt-readable record",
            "closed-not-planned issues are not proof of completion",
            "issue-only updates",
            "report partial or failed synchronization explicitly",
            "never publish private conversation links",
            "track-work",
            "field-level reconciliation",
            "aggregate handover or project-item timestamps",
            "actionable conflict diagnostics",
            "re-read and validate current issue content",
            "fail closed on concurrent human or agent edits",
            "malformed handover markers",
            "unchanged reconciliation must remain write-free",
            "closed-not-planned",
            "retry failed handover updates",
        ):
            self.assertIn(required, lower)

    def test_skills_in_install_guidance(self):
        readme = read("README.md")
        for name in ("create-pr", "monitor-pr", "stack-pr", "sonar-scan", "track-work"):
            self.assertIn(name, readme)
        self.assertIn("skills/stack-pr", readme)
        self.assertIn("skills/sonar-scan", readme)
        self.assertIn("skills/track-work", readme)
        self.assertIn("Local Sonar preflight (optional)", readme)

if __name__ == "__main__":
    unittest.main()
