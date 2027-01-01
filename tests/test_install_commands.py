"""Offline checks for the OpenCode command installer script."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/install-commands.sh"
COMMANDS = ROOT / "commands/opencode"
COMMAND_FILES = sorted(
    path for path in COMMANDS.iterdir()
    if path.is_file() and path.suffix in (".md", ".py")
)


class InstallCommandsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tmp = Path(self.temp.name)
        self.destination = self.tmp / "commands"

    def run_script(self, *args, env=None, cwd=None, script=SCRIPT):
        full_env = os.environ.copy()
        if env is not None:
            full_env.update(env)
        return subprocess.run(
            [str(script), *args],
            cwd=cwd or self.tmp,
            env=full_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def assert_commands_installed(self, destination, extra=()):
        self.assertEqual(
            sorted(path.name for path in destination.iterdir() if path.is_file()),
            sorted([path.name for path in COMMAND_FILES] + list(extra)),
        )
        for source in COMMAND_FILES:
            target = destination / source.name
            self.assertTrue(target.is_file())
            self.assertFalse(target.is_symlink())
            self.assertEqual(target.read_bytes(), source.read_bytes())

    def test_script_is_executable(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))

    def test_fresh_install_uses_custom_destination_from_any_cwd(self):
        result = self.run_script("--destination", str(self.destination))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"Installed {len(COMMAND_FILES)}", result.stdout)
        self.assert_commands_installed(self.destination)

    def test_cleanup_helper_is_installed_beside_command(self):
        result = self.run_script("--destination", str(self.destination))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.destination / "cleanup_plan.py").read_bytes(),
            (COMMANDS / "cleanup_plan.py").read_bytes(),
        )
        self.assertEqual(
            (self.destination / "cleanup.md").read_bytes(),
            (COMMANDS / "cleanup.md").read_bytes(),
        )

    def test_short_destination_flag_and_equals_form(self):
        short_destination = self.tmp / "short-d"
        result = self.run_script("-d", str(short_destination))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_commands_installed(short_destination)

        equals_destination = self.tmp / "equals-d"
        result = self.run_script(f"--destination={equals_destination}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_commands_installed(equals_destination)

    def test_default_destination_uses_xdg_config_home(self):
        config_home = self.tmp / "xdg"
        result = self.run_script(env={"XDG_CONFIG_HOME": str(config_home)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_commands_installed(config_home / "opencode/commands")

    def test_default_destination_falls_back_to_home_config(self):
        home = self.tmp / "home"
        env = os.environ.copy()
        env.pop("XDG_CONFIG_HOME", None)
        env["HOME"] = str(home)
        result = subprocess.run(
            [str(SCRIPT)],
            cwd=self.tmp,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_commands_installed(home / ".config/opencode/commands")

    def test_relative_destination_resolves_against_cwd(self):
        result = self.run_script("-d", "relative/commands")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_commands_installed(self.tmp / "relative/commands")

    def test_rerun_is_idempotent(self):
        first = self.run_script("-d", str(self.destination))
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.run_script("-d", str(self.destination))
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn(
            f"Installed 0, up to date {len(COMMAND_FILES)}, overwritten 0, skipped 0.",
            second.stdout,
        )
        self.assert_commands_installed(self.destination)

    def test_differing_file_is_skipped_without_force(self):
        self.destination.mkdir()
        conflict = self.destination / COMMAND_FILES[0].name
        conflict.write_text("custom command\n", encoding="utf-8")
        result = self.run_script("-d", str(self.destination))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Skipped existing", result.stderr)
        self.assertIn("--force", result.stderr)
        self.assertEqual(conflict.read_text(encoding="utf-8"), "custom command\n")
        self.assertEqual(
            sorted(path.name for path in self.destination.iterdir()),
            [path.name for path in COMMAND_FILES],
        )

    def test_force_overwrites_differing_file_without_following_symlinks(self):
        self.destination.mkdir()
        outside = self.tmp / "outside.txt"
        outside.write_text("do not touch\n", encoding="utf-8")
        conflict = self.destination / COMMAND_FILES[0].name
        conflict.symlink_to(outside)
        result = self.run_script("-d", str(self.destination), "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Overwrote", result.stdout)
        self.assertFalse(conflict.is_symlink())
        self.assertEqual(conflict.read_bytes(), COMMAND_FILES[0].read_bytes())
        self.assertEqual(outside.read_text(encoding="utf-8"), "do not touch\n")
        self.assert_commands_installed(self.destination)

    def test_force_overwrites_regular_differing_file(self):
        self.destination.mkdir()
        conflict = self.destination / COMMAND_FILES[0].name
        conflict.write_text("custom command\n", encoding="utf-8")
        result = self.run_script("-d", str(self.destination), "-f")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Overwrote", result.stdout)
        self.assertEqual(conflict.read_bytes(), COMMAND_FILES[0].read_bytes())
        self.assert_commands_installed(self.destination)

    def test_unrelated_files_are_preserved(self):
        self.destination.mkdir()
        unrelated = self.destination / "sync.md"
        unrelated.write_text("local command\n", encoding="utf-8")
        result = self.run_script("-d", str(self.destination))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "local command\n")
        self.assert_commands_installed(self.destination, extra=["sync.md"])

    def test_directory_conflict_fails_even_with_force(self):
        self.destination.mkdir()
        conflict = self.destination / COMMAND_FILES[0].name
        conflict.mkdir()
        result = self.run_script("-d", str(self.destination), "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("directory conflict", result.stderr)
        self.assertTrue(conflict.is_dir())

    def test_help_lists_usage_without_creating_destination(self):
        config_home = self.tmp / "help-config"
        result = self.run_script(
            "--help", env={"XDG_CONFIG_HOME": str(config_home)}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Usage: install-commands.sh", result.stdout)
        self.assertIn("--destination", result.stdout)
        self.assertFalse(config_home.exists())

    def test_invalid_arguments_fail(self):
        cases = [
            ("--unknown",),
            ("-d",),
            ("--destination=",),
            ("unexpected",),
            ("--", "unexpected"),
        ]
        for args in cases:
            with self.subTest(args=args):
                result = self.run_script(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("install-commands:", result.stderr)

    def test_missing_or_empty_source_fails(self):
        for files in (False, True):
            with self.subTest(files=files):
                tree = self.tmp / f"tree-{files}"
                scripts = tree / "scripts"
                scripts.mkdir(parents=True)
                script = scripts / "install-commands.sh"
                shutil.copy2(SCRIPT, script)
                if files:
                    (tree / "commands/opencode").mkdir(parents=True)
                result = self.run_script(
                    "-d", str(self.destination), script=script
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("install-commands:", result.stderr)


if __name__ == "__main__":
    unittest.main()
