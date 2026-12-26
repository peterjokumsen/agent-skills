"""Offline checks for synchronized repository-wide release metadata."""
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ReleaseConfigTests(unittest.TestCase):
    def test_single_package_and_tag_format(self):
        config = json.loads((ROOT / "release-please-config.json").read_text())
        self.assertEqual(set(config["packages"]), {"."})
        package = config["packages"]["."]
        self.assertEqual(package["release-type"], "simple")
        self.assertEqual(package["initial-version"], "1.0.0")
        self.assertFalse(package["include-component-in-tag"])
        self.assertTrue(package["include-v-in-tag"])

    def test_manifest_matches_version_file(self):
        manifest = json.loads((ROOT / ".release-please-manifest.json").read_text())
        version = (ROOT / "version.txt").read_text().strip()
        self.assertRegex(version, r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
        if not manifest:
            self.assertEqual(version, "0.0.0", "Empty manifest is pre-release only")
        else:
            self.assertEqual(manifest, {".": version})
            self.assertNotEqual(version, "0.0.0")


if __name__ == "__main__":
    unittest.main()
