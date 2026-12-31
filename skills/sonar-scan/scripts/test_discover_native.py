"""Offline tests for read-only native Sonar runner discovery."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("discover_native.py")


def run_discovery(root, *args):
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--repo-root", str(root), *args],
        capture_output=True, text=True, timeout=10,
    )
    return completed, json.loads(completed.stdout)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def executable(self, relative, text="#!/bin/sh\nexit 0\n"):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
        return path

    def doc(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_documented_executable_runner_is_supported(self):
        self.doc("AGENTS.md", "Run `./scripts/sonar-local` before publishing.\n")
        self.executable("scripts/sonar-local")
        completed, report = run_discovery(self.root)
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(report["status"], "supported")
        self.assertEqual(report["runner"]["kind"], "executable")
        self.assertEqual(report["runner"]["path"], "scripts/sonar-local")
        self.assertIsNone(report["fallback"])
        self.assertFalse((self.root / "changed").exists())


    def test_documented_wrapper_around_pinned_binary_is_supported(self):
        self.doc(
            "docs/sonar-local.md",
            "# Local Sonar wrapper\n"
            "Run `./scripts/sonar-local` around the pinned `sonar-local` "
            "binary v1.2.3 and verify `sonar-local --version` before use.\n",
        )
        self.executable("scripts/sonar-local", "#!/bin/sh\nexit 0\n")
        completed, report = run_discovery(self.root)
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(report["status"], "supported")
        self.assertEqual(report["runner"]["path"], "scripts/sonar-local")
        self.assertNotIn("installed", report)
        self.assertFalse((self.root / "dist").exists())

    def test_documented_package_script_is_supported(self):
        self.doc("README.md", "Run `pnpm sonar:local` for local preflight.\n")
        (self.root / "package.json").write_text(json.dumps({
            "scripts": {"sonar:local": "node tools/sonar-local.mjs"},
        }), encoding="utf-8")
        (self.root / "pnpm-lock.yaml").write_text("lockfileVersion: 9\n",
                                                  encoding="utf-8")
        completed, report = run_discovery(self.root)
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(report["runner"]["kind"], "package-script")
        self.assertEqual(report["runner"]["script"], "sonar:local")
        self.assertEqual(report["runner"]["packageManager"], "pnpm")
        self.assertEqual(report["runner"]["commandHint"], "pnpm sonar:local")

    def test_unsupported_repository_reports_fallback(self):
        self.doc("README.md", "# Example project\nNo local scanner.\n")
        completed, report = run_discovery(self.root)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(report["status"], "unsupported")
        self.assertIn("Connected Mode", report["fallback"])
        self.assertIn("never claim a local Sonar pass", report["fallback"])

    def test_undocumented_executable_is_not_guessed(self):
        self.doc("README.md", "# Example project\n")
        self.executable("scripts/sonar-local")
        completed, report = run_discovery(self.root)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(report["status"], "unsupported")
        self.assertEqual(report["candidates"], [])

    def test_multiple_documented_runners_are_ambiguous(self):
        self.doc("AGENTS.md",
                 "Use `scripts/sonar-local` or `tools/sonar-preflight`.\n")
        self.executable("scripts/sonar-local")
        self.executable("tools/sonar-preflight")
        completed, report = run_discovery(self.root)
        self.assertEqual(completed.returncode, 3)
        self.assertEqual(report["status"], "ambiguous")
        self.assertEqual(len(report["candidates"]), 2)

    def test_escaping_symlink_is_rejected(self):
        self.doc("AGENTS.md", "Run `scripts/sonar-local`.\n")
        outside = Path(self.temp.name).parent / "outside-sonar-local"
        outside.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        outside.chmod(0o755)
        try:
            link = self.root / "scripts/sonar-local"
            link.parent.mkdir(parents=True)
            os.symlink(outside, link)
            completed, report = run_discovery(self.root)
            self.assertEqual(completed.returncode, 2)
            self.assertEqual(report["status"], "unsupported")
        finally:
            outside.unlink(missing_ok=True)

    def test_explicit_documented_entry_point_allows_other_names(self):
        self.doc("CONTRIBUTING.md", "Run `tools/preflight.sh` locally.\n")
        self.executable("tools/preflight.sh")
        completed, report = run_discovery(
            self.root, "--entry-point", "tools/preflight.sh"
        )
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(report["status"], "supported")
        self.assertEqual(report["runner"]["path"], "tools/preflight.sh")

    def test_explicit_unsafe_or_undocumented_entry_point_is_rejected(self):
        self.executable("tools/preflight.sh")
        for entry in ("../preflight.sh", "/tmp/preflight.sh",
                      "tools/preflight.sh"):
            with self.subTest(entry=entry):
                completed, report = run_discovery(
                    self.root, "--entry-point", entry
                )
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(report["status"], "unsupported")
        self.doc("AGENTS.md", "Use `tools/preflight.sh`.\n")
        (self.root / "tools/preflight.sh").chmod(0o644)
        completed, report = run_discovery(
            self.root, "--entry-point", "tools/preflight.sh"
        )
        self.assertEqual(completed.returncode, 2)
        self.assertIn("not executable", report["reason"])


if __name__ == "__main__":
    unittest.main()
