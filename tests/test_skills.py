"""Offline checks for the repository's simple, single-line skill frontmatter."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"


class SkillStructureTests(unittest.TestCase):
    def test_catalog_and_skills(self):
        folders = sorted(p for p in SKILLS.iterdir() if p.is_dir())
        self.assertTrue(folders, "No skill directories found")
        catalog = (ROOT / "README.md").read_text(encoding="utf-8")
        for folder in folders:
            with self.subTest(skill=folder.name):
                file = folder / "SKILL.md"
                self.assertTrue(file.is_file())
                self.assertIn(f"skills/{folder.name}/SKILL.md", catalog)
                raw = file.read_text(encoding="utf-8")
                match = re.match(r"\A---\n(.*?)\n---\n(.+)", raw, re.S)
                self.assertIsNotNone(match, "Missing frontmatter or body")
                frontmatter, body = match.groups()
                for field in ("name", "description"):
                    values = re.findall(rf"^{field}: (.+)$", frontmatter, re.M)
                    self.assertEqual(len(values), 1, f"Expected one {field}")
                    value = values[0].strip()
                    self.assertTrue(value)
                    if field == "name":
                        self.assertRegex(value, r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
                        self.assertLessEqual(len(value), 64)
                        self.assertEqual(value, folder.name)
                    else:
                        self.assertLessEqual(len(value), 1024)
                self.assertLessEqual(len(raw.splitlines()), 500)
                for target in re.findall(r"\]\(([^)]+)\)", body):
                    if "://" in target or target.startswith("#"):
                        continue
                    path = (folder / target.split("#", 1)[0]).resolve()
                    self.assertIn(folder.resolve(), path.parents)
                    self.assertTrue(path.is_file(), f"Missing resource: {target}")

    def test_optional_agent_icons(self):
        for metadata in SKILLS.glob("*/agents/openai.yaml"):
            skill = metadata.parent.parent
            for icon in re.findall(r"^\s+icon_(?:small|large):\s*(\S+)\s*$",
                                   metadata.read_text(encoding="utf-8"), re.M):
                with self.subTest(skill=skill.name, icon=icon):
                    path = (skill / icon).resolve()
                    self.assertIn(skill.resolve(), path.parents)
                    self.assertTrue(path.is_file())


if __name__ == "__main__":
    unittest.main()
