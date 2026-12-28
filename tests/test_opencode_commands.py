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
    "monitor": "build", "implement": "build",
}
SKILL_REFERENCES = {
    "pr": {"create-pr", "stack-pr", "monitor-pr"},
    "monitor": {"monitor-pr"},
    "implement": {"create-pr", "stack-pr", "monitor-pr"},
}


class OpenCodeCommandTests(unittest.TestCase):
    def test_exact_command_inventory(self):
        self.assertEqual(
            {p.name for p in COMMANDS.iterdir()},
            {name + ".md" for name in AGENTS},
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
        for name in AGENTS:
            body = (COMMANDS / (name + ".md")).read_text(encoding="utf-8")
            references = set(re.findall(r"`([a-z]+-pr)`", body))
            with self.subTest(command=name):
                self.assertEqual(references, SKILL_REFERENCES.get(name, set()))
                for skill in references:
                    self.assertTrue((ROOT / "skills" / skill / "SKILL.md").is_file())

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

    def test_installation_catalog_includes_all_commands(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for name in AGENTS:
            with self.subTest(command=name):
                self.assertIn(f"commands/opencode/{name}.md", readme)


if __name__ == "__main__":
    unittest.main()
