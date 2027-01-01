"""Offline release planning against real, disposable Git histories; no live writes."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import release_skills as release

REPO = "owner/repository"
SHA = "a" * 40


class ReleasePlanningTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        original = Path.cwd()
        self.addCleanup(os.chdir, original)
        os.chdir(folder.name)
        release.git("init", "-q", "-b", "main")
        release.git("config", "user.name", "Test")
        release.git("config", "user.email", "test@example.invalid")
        self.write("skills/create-pr/SKILL.md", "create")
        self.write("skills/monitor-pr/SKILL.md", "monitor")
        self.commit("legacy release")
        self.legacy = release.commit("HEAD")
        release.git("tag", release.LEGACY_TAG)

    def write(self, path, text):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message="refactor(skills): update"):
        release.git("add", "-A")
        release.git("commit", "-qm", message)
        return release.commit("HEAD")

    def plan(self, publications=None, candidate=None):
        return release.plan_releases(
            candidate or release.commit("HEAD"),
            publications or {}, legacy_sha=self.legacy,
        )

    def test_migration_releases_changed_and_new_only(self):
        self.write("skills/create-pr/references/example.md", "new reference")
        self.write("skills/stack-pr/SKILL.md", "stack")
        candidate = self.commit()
        self.assertEqual(self.plan(), [
            release.Release("create-pr", "create-pr/v1.1.2", candidate, "v1.1.1"),
            release.Release("stack-pr", "stack-pr/v1.0.0", candidate, None),
        ])

    def test_docs_only_and_unchanged_skills_do_not_release(self):
        self.write("README.md", "changed")
        self.commit("feat: docs only")
        self.assertEqual(self.plan(), [])

    def test_missed_commits_are_included_and_reverts_are_not(self):
        self.write("skills/create-pr/SKILL.md", "changed")
        self.write("skills/monitor-pr/SKILL.md", "temporary")
        self.commit()
        self.write("skills/monitor-pr/SKILL.md", "monitor")
        self.commit("docs: next CI")
        self.assertEqual([r.tag for r in self.plan()], ["create-pr/v1.1.2"])

    def test_numeric_version_and_partial_publication(self):
        self.write("skills/create-pr/SKILL.md", "changed")
        self.write("skills/monitor-pr/SKILL.md", "changed")
        self.commit()
        release.git("tag", "create-pr/v1.1.9")
        release.git("tag", "create-pr/v1.1.10")
        publications = {"create-pr/v1.1.9": "published", "create-pr/v1.1.10": "published"}
        self.assertEqual([r.tag for r in self.plan(publications)], ["monitor-pr/v1.1.2"])
        self.write("skills/create-pr/SKILL.md", "changed again")
        self.commit()
        self.assertEqual([r.tag for r in self.plan(publications)],
                         ["create-pr/v1.1.11", "monitor-pr/v1.1.2"])

    def test_deleted_skill_is_not_released(self):
        Path("skills/monitor-pr/SKILL.md").unlink()
        self.commit()
        self.assertEqual(self.plan(), [])

    def test_same_candidate_tag_without_release_can_be_recovered(self):
        self.write("skills/create-pr/SKILL.md", "changed")
        sha = self.commit()
        release.git("tag", "create-pr/v1.1.2")
        self.assertEqual(self.plan(), [release.Release("create-pr", "create-pr/v1.1.2", sha, None)])
        self.assertEqual(self.plan({"create-pr/v1.1.2": "published"}), [])

    def test_older_unpublished_tag_fails_closed(self):
        self.write("skills/create-pr/SKILL.md", "changed")
        self.commit()
        release.git("tag", "create-pr/v1.1.2")
        self.write("README.md", "later")
        self.commit()
        with self.assertRaisesRegex(ValueError, "Unpublished or draft tag"):
            self.plan()

    def test_draft_or_release_without_tag_fails_closed(self):
        self.write("skills/create-pr/SKILL.md", "changed")
        self.commit()
        with self.assertRaisesRegex(ValueError, "without matching local tag"):
            self.plan({"create-pr/v1.1.2": "published"})
        release.git("tag", "create-pr/v1.1.2")
        with self.assertRaisesRegex(ValueError, "Unpublished or draft tag"):
            self.plan({"create-pr/v1.1.2": "draft"})

    def test_invalid_candidate_and_changed_migration_tag_fails_closed(self):
        self.write("README.md", "later")
        self.commit()
        with self.assertRaisesRegex(ValueError, "validated CI SHA"):
            self.plan(candidate=self.legacy)
        release.git("tag", "-f", release.LEGACY_TAG)
        with self.assertRaisesRegex(ValueError, "recorded commit"):
            self.plan()

    def test_nonancestor_version_tag_fails_closed(self):
        release.git("checkout", "-qb", "other")
        self.write("skills/create-pr/SKILL.md", "different branch")
        self.commit()
        release.git("tag", "create-pr/v1.1.2")
        release.git("checkout", "-q", "main")
        with self.assertRaises(subprocess.CalledProcessError):
            self.plan({"create-pr/v1.1.2": "published"})

    def test_new_bundle_starts_independently_at_v1(self):
        self.write("commands/opencode/review.md", "review")
        candidate = self.commit()
        self.assertEqual(self.plan(), [
            release.Release("opencode-commands", "opencode-commands/v1.0.0", candidate, None)
        ])

    def test_bundle_only_changes_and_catch_up(self):
        path = "commands/opencode/review.md"
        tag = "opencode-commands/v1.0.9"
        self.write(path, "initial")
        self.commit()
        release.git("tag", tag)
        published = {tag: "published"}
        self.write("README.md", "docs only")
        self.commit()
        self.assertEqual(self.plan(published), [])
        self.write(path, "changed")
        self.commit()
        self.write("README.md", "later CI")
        candidate = self.commit()
        self.assertEqual(self.plan(published), [
            release.Release("opencode-commands", "opencode-commands/v1.0.10", candidate, tag)
        ])

    def test_skill_and_bundle_versions_are_independent(self):
        self.write("commands/opencode/review.md", "initial")
        self.commit()
        tag = "opencode-commands/v1.0.0"
        release.git("tag", tag)
        self.write("skills/create-pr/SKILL.md", "changed")
        candidate = self.commit()
        published = {tag: "published"}
        self.assertEqual(self.plan(published), [
            release.Release("create-pr", "create-pr/v1.1.2", candidate, "v1.1.1")
        ])
        self.write("commands/opencode/review.md", "changed")
        candidate = self.commit()
        self.assertEqual([r.tag for r in self.plan(published)],
                         ["create-pr/v1.1.2", "opencode-commands/v1.0.1"])

    def test_bundle_recovery_and_conflicts(self):
        self.write("commands/opencode/review.md", "initial")
        candidate = self.commit()
        tag = "opencode-commands/v1.0.0"
        with self.assertRaisesRegex(ValueError, "without matching local tag"):
            self.plan({tag: "published"})
        release.git("tag", tag)
        self.assertEqual(self.plan(), [
            release.Release("opencode-commands", tag, candidate, None)
        ])
        self.assertEqual(self.plan({tag: "published"}), [])
        with self.assertRaisesRegex(ValueError, "Unpublished or draft tag"):
            self.plan({tag: "draft"})
        self.write("README.md", "later")
        self.commit()
        with self.assertRaisesRegex(ValueError, "Unpublished or draft tag"):
            self.plan()

    def test_sonar_skill_and_command_bundle_version_independently(self):
        skill_path = "skills/sonar-scan/SKILL.md"
        command_path = "commands/opencode/sonar.md"
        self.write(skill_path, "sonar")
        self.write(command_path, "sonar")
        candidate = self.commit("feat(skills): add sonar skill and command")
        self.assertEqual(self.plan(), [
            release.Release("opencode-commands", "opencode-commands/v1.0.0",
                            candidate, None),
            release.Release("sonar-scan", "sonar-scan/v1.0.0", candidate, None),
        ])
        release.git("tag", "opencode-commands/v1.0.0")
        release.git("tag", "sonar-scan/v1.0.0")
        published = {
            "opencode-commands/v1.0.0": "published",
            "sonar-scan/v1.0.0": "published",
        }
        self.write(skill_path, "sonar changed")
        candidate = self.commit("fix(sonar-scan): refine guidance")
        self.assertEqual(self.plan(published), [
            release.Release("sonar-scan", "sonar-scan/v1.0.1", candidate,
                            "sonar-scan/v1.0.0"),
        ])
        release.git("tag", "sonar-scan/v1.0.1")
        published["sonar-scan/v1.0.1"] = "published"
        self.write("README.md", "documentation only")
        self.commit("docs: update README")
        self.assertEqual(self.plan(published), [])

    def test_sonar_script_fixtures_and_docs_release_independently(self):
        skill_fixture = "skills/sonar-scan/scripts/fixtures/example.json"
        command_path = "commands/opencode/sonar.md"
        self.write("skills/sonar-scan/SKILL.md", "sonar")
        self.write(skill_fixture, "{}")
        self.write(command_path, "sonar")
        candidate = self.commit("feat(skills): add sonar wrapper fixture")
        self.assertEqual(self.plan(), [
            release.Release("opencode-commands", "opencode-commands/v1.0.0",
                            candidate, None),
            release.Release("sonar-scan", "sonar-scan/v1.0.0", candidate, None),
        ])
        release.git("tag", "opencode-commands/v1.0.0")
        release.git("tag", "sonar-scan/v1.0.0")
        published = {
            "opencode-commands/v1.0.0": "published",
            "sonar-scan/v1.0.0": "published",
        }
        self.write(skill_fixture, '{"updated": true}')
        candidate = self.commit("fix(sonar-scan): update fixture")
        self.assertEqual(self.plan(published), [
            release.Release("sonar-scan", "sonar-scan/v1.0.1", candidate,
                            "sonar-scan/v1.0.0"),
        ])
        release.git("tag", "sonar-scan/v1.0.1")
        published["sonar-scan/v1.0.1"] = "published"
        self.write("README.md", "documentation only")
        self.write("docs/global-agents.md", "documentation only")
        self.commit("docs: update sonar guidance")
        self.assertEqual(self.plan(published), [])
        self.write(command_path, "updated sonar command")
        candidate = self.commit("feat(commands): update sonar command")
        self.assertEqual(self.plan(published), [
            release.Release("opencode-commands", "opencode-commands/v1.0.1",
                            candidate, "opencode-commands/v1.0.0"),
        ])

    def test_cleanup_helper_change_releases_only_opencode_bundle(self):
        helper = "commands/opencode/cleanup_plan.py"
        self.write(helper, "planner v1")
        candidate = self.commit("fix(cleanup): add deterministic planner")
        self.assertEqual(self.plan(), [
            release.Release("opencode-commands", "opencode-commands/v1.0.0",
                            candidate, None),
        ])
        tag = "opencode-commands/v1.0.0"
        release.git("tag", tag)
        published = {tag: "published"}
        self.write(helper, "planner v2")
        self.write("tests/test_cleanup_plan.py", "test")
        self.write("README.md", "documentation")
        candidate = self.commit("fix(cleanup): refine planner")
        self.assertEqual(self.plan(published), [
            release.Release("opencode-commands", "opencode-commands/v1.0.1",
                            candidate, tag),
        ])

    def test_removed_bundle_is_not_released(self):
        path = "commands/opencode/review.md"
        self.write(path, "initial")
        self.commit()
        tag = "opencode-commands/v1.0.0"
        release.git("tag", tag)
        Path(path).unlink()
        self.commit()
        self.assertEqual(self.plan({tag: "published"}), [])

    def test_reserved_bundle_name_cannot_be_skill(self):
        self.write("skills/opencode-commands/SKILL.md", "collision")
        self.commit()
        with self.assertRaisesRegex(ValueError, "Reserved command bundle name"):
            self.plan()

    def test_invalid_tag_fails_closed(self):
        release.git("tag", "create-pr/v01.1.2")
        with self.assertRaisesRegex(ValueError, "Invalid release tag"):
            self.plan()


class ReleasePublishingTests(unittest.TestCase):
    def setUp(self):
        self.release = release.Release("create-pr", "create-pr/v1.1.2", SHA, "v1.1.1")

    @patch.object(release, "command", side_effect=["", "https://example.invalid/release", SHA])
    def test_release_targets_validated_sha_without_global_latest(self, command):
        release.publish(REPO, self.release)
        args = command.call_args_list[1].args
        self.assertEqual(args[:5], ("gh", "api", "--method", "POST", f"repos/{REPO}/releases"))
        self.assertIn(f"tag_name={self.release.tag}", args)
        self.assertIn(f"target_commitish={SHA}", args)
        self.assertIn("make_latest=false", args)
        self.assertEqual(command.call_args_list[2].args,
                         ("gh", "api", f"repos/{REPO}/git/ref/tags/{self.release.tag}", "--jq", ".object.sha"))

    @patch.object(release, "command", side_effect=["", "https://example.invalid/release", SHA])
    def test_bundle_release_metadata_points_to_commands(self, command):
        bundle = release.Release("opencode-commands", "opencode-commands/v1.0.0", SHA, None)
        release.publish(REPO, bundle)
        args = command.call_args_list[1].args
        self.assertIn("name=opencode-commands v1.0.0", args)
        self.assertIn(f"body=Version of `commands/opencode` at commit `{SHA}`.", args)

    @patch.object(release, "command", side_effect=["", "https://example.invalid/release", "b" * 40])
    def test_wrong_tag_target_is_not_reported_successful(self, _command):
        with self.assertRaisesRegex(ValueError, "validated SHA"):
            release.publish(REPO, self.release)

    @patch.object(release, "command", return_value="b" * 40)
    def test_remote_conflicting_tag_prevents_publication(self, command):
        with self.assertRaisesRegex(ValueError, "conflicting target"):
            release.publish(REPO, self.release)
        command.assert_called_once()

    @patch.object(release, "command", side_effect=[SHA, "https://example.invalid/release", SHA])
    def test_recover_existing_tag_at_candidate(self, command):
        release.publish(REPO, self.release)
        self.assertEqual(command.call_count, 3)

    @patch.object(release, "command", side_effect=subprocess.CalledProcessError(1, "gh"))
    def test_api_failure_propagates(self, _command):
        with self.assertRaises(subprocess.CalledProcessError):
            release.publish(REPO, self.release)

    @patch.object(release, "command", return_value="create-pr/v1.1.2\tfalse\nmonitor-pr/v1.1.2\ttrue")
    def test_fetch_all_releases_including_drafts(self, command):
        self.assertEqual(release.published_releases(REPO),
                         {"create-pr/v1.1.2": "published", "monitor-pr/v1.1.2": "draft"})
        self.assertIn("--paginate", command.call_args.args)

    @patch.object(release, "published_releases", return_value={})
    @patch.object(release, "plan_releases", return_value=[])
    @patch.object(release, "command")
    @patch.object(release, "publish")
    def test_no_changes_no_publication(self, publish, command, _plan, _list):
        release.run(REPO, SHA)
        publish.assert_not_called()
        command.assert_not_called()

    @patch.object(release, "published_releases", return_value={})
    @patch.object(release, "plan_releases")
    @patch.object(release, "command", side_effect=[SHA, "b" * 40])
    @patch.object(release, "publish")
    def test_main_advancing_between_skills_stops_publication(self, publish, _command, plan, _list):
        second = release.Release("monitor-pr", "monitor-pr/v1.1.2", SHA, "v1.1.1")
        plan.return_value = [self.release, second]
        release.run(REPO, SHA)
        publish.assert_called_once_with(REPO, self.release)


if __name__ == "__main__":
    unittest.main()
