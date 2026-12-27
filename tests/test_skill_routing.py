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

    def test_three_skills_in_install_guidance(self):
        readme = read("README.md")
        for name in ("create-pr", "monitor-pr", "stack-pr"):
            self.assertIn(name, readme)
        self.assertIn("skills/stack-pr", readme)

if __name__ == "__main__":
    unittest.main()
