"""Offline conformance against pinned canonical v1 examples and fixtures."""
import hashlib
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sonar_result  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CANONICAL = FIXTURES / "canonical"
CONSUMER = FIXTURES / "consumer"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class CanonicalContractConformanceTests(unittest.TestCase):
    def test_canonical_fixture_manifest_digests_match(self):
        manifest = (CANONICAL / "SHA256SUMS").read_text(encoding="utf-8")
        listed = {}
        for line in manifest.splitlines():
            digest, relative = line.split("  ", 1)
            listed[relative] = digest
        actual = {}
        for path in sorted(CANONICAL.rglob("*.json")):
            relative = path.relative_to(CANONICAL).as_posix()
            actual[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(set(listed), set(actual))
        for relative, digest in actual.items():
            self.assertEqual(listed[relative], digest, relative)

    def test_canonical_examples_and_fixtures_conform(self):
        compatibility = load(CANONICAL / "fixtures" / "compatibility.json")
        self.assertEqual(compatibility["contract"], "sonar-local-result")
        self.assertEqual(compatibility["version"], 1)
        for case in compatibility["cases"]:
            path = CANONICAL / "fixtures" / case["file"]
            data = load(path)
            with self.subTest(file=case["file"]):
                if case["valid"] and case.get("runtimeValid") is True:
                    sonar_result.validate_result(data)
                    report = sonar_result.evaluate_result(data)
                    self.assertNotEqual(report["classification"], "invalid")
                else:
                    with self.assertRaises(sonar_result.ContractError) as ctx:
                        sonar_result.validate_result(data)
                    expected_code = {
                        "invalid-unknown-version.json": "unsupported-contract",
                        "invalid-semantic-findings-total.json":
                            "findings-total-mismatch",
                    }.get(case["file"], "schema-invalid")
                    self.assertEqual(ctx.exception.code, expected_code)

    def test_authentic_released_examples_validate_and_classify(self):
        expected = {
            "example-preflight.json": ("preflight-ready", 0),
            "example-preflight-mixed.json": ("preflight-ready", 0),
            "example-preflight-python.json": ("preflight-ready", 0),
            "example-preflight-typescript.json": ("preflight-ready", 0),
            "example-submit-findings.json": ("findings", 5),
            "example-failure.json": ("incomplete-coverage", 3),
        }
        for name, (classification, exit_code) in expected.items():
            data = load(CANONICAL / name)
            with self.subTest(example=name):
                report = sonar_result.evaluate_result(data)
                self.assertEqual(report["classification"], classification)
                self.assertEqual(report["exitCode"], exit_code)
                self.assertTrue(report["advisory"])
                self.assertFalse(report["authoritative"])
        python_example = load(CANONICAL / "example-preflight-python.json")
        self.assertEqual(python_example["scope"]["reports"][0]["language"],
                         "python")
        self.assertEqual(python_example["scope"]["reports"][0]["format"],
                         "cobertura")
        typescript_example = load(
            CANONICAL / "example-preflight-typescript.json"
        )
        self.assertEqual(
            typescript_example["scope"]["reports"][0]["language"],
            "typescript",
        )
        findings_example = load(CANONICAL / "example-submit-findings.json")
        report = sonar_result.evaluate_result(findings_example)
        self.assertEqual(report["capability"]["plan"], "PAID")
        self.assertEqual(
            report["task"]["revision"],
            findings_example["candidate"]["commitSha"],
        )

    def test_consumer_fixtures_cover_python_typescript_and_gate_failure(self):
        expected = {
            "mixed-python-go-javascript-preflight.json":
                ("preflight-ready", 0),
            "python-typescript-preflight.json": ("preflight-ready", 0),
            "multi-project-same-language-preflight.json":
                ("preflight-ready", 0),
            "submit-gate-failed.json": ("gate-failed", 4),
        }
        for name, (classification, exit_code) in expected.items():
            data = load(CONSUMER / name)
            with self.subTest(fixture=name):
                report = sonar_result.evaluate_result(data)
                self.assertEqual(report["classification"], classification)
                self.assertEqual(report["exitCode"], exit_code)
                expected_formats = {
                    "mixed-python-go-javascript-preflight.json": {
                        "go-coverprofile", "lcov", "cobertura",
                    },
                    "python-typescript-preflight.json": {
                        "lcov", "cobertura",
                    },
                    "multi-project-same-language-preflight.json": {
                        "lcov", "cobertura",
                    },
                    "submit-gate-failed.json": {"lcov", "cobertura"},
                }[name]
                self.assertEqual(
                    {item["format"] for item in data["scope"]["reports"]},
                    expected_formats,
                )
        gate_failed = load(CONSUMER / "submit-gate-failed.json")
        report = sonar_result.evaluate_result(gate_failed)
        self.assertEqual(report["gate"]["status"], "failed")
        self.assertEqual(report["findingsTotal"], 1)


if __name__ == "__main__":
    unittest.main()
