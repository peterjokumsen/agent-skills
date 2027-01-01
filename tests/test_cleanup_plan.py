"""Offline regression tests for the deterministic OpenCode /cleanup planner.

All Git operations run against disposable repositories and local bare remotes.
No live GitHub API calls, remote network access or real user worktrees are used.
"""
import datetime
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLANNER_PATH = ROOT / "commands" / "opencode" / "cleanup_plan.py"

spec = importlib.util.spec_from_file_location("cleanup_plan", PLANNER_PATH)
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)

OWNER = "owner/repo"
FORK = "forker/repo"


class GitFixture:
    def __init__(self, testcase):
        self.test = testcase
        self.temp = tempfile.TemporaryDirectory()
        testcase.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.origin = self.base / "origin.git"
        self.fork = self.base / "fork.git"
        self.work = self.base / "repo"
        self.freshness_counter = 0
        self.git("init", "--bare", "-q", "-b", "main", str(self.origin))
        self.git("init", "--bare", "-q", "-b", "main", str(self.fork))
        self.git("init", "-q", "-b", "main", str(self.work))
        self.git("config", "user.name", "Test", cwd=self.work)
        self.git("config", "user.email", "test@example.invalid", cwd=self.work)
        self.git("config", "core.autocrlf", "false", cwd=self.work)
        self.write("README.md", "initial\n", self.work)
        self.commit("initial", self.work)
        self.git("remote", "add", "origin", str(self.origin), cwd=self.work)
        self.git("push", "-q", "-u", "origin", "main", cwd=self.work)

    def git(self, *args, cwd=None, check=True):
        result = subprocess.run(
            ["git", *map(str, args)],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "GIT_TERMINAL_PROMPT": "0",
                "LC_ALL": "C",
                "GIT_AUTHOR_NAME": "Test",
                "GIT_AUTHOR_EMAIL": "test@example.invalid",
                "GIT_COMMITTER_NAME": "Test",
                "GIT_COMMITTER_EMAIL": "test@example.invalid",
            },
        )
        if check and result.returncode != 0:
            raise AssertionError(
                "git %s failed (%s): %s" % (
                    " ".join(map(str, args)), result.returncode,
                    result.stderr or result.stdout,
                )
            )
        return result.stdout.strip()

    def write(self, relative, content, root):
        path = Path(root) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def commit(self, message, root):
        self.git("add", "-A", cwd=root)
        self.git("commit", "-q", "-m", message, cwd=root)
        return self.git("rev-parse", "HEAD", cwd=root)

    def add_branch(self, branch, *, start="main", filename=None, content="change\n"):
        filename = filename or ("%s.txt" % branch.replace("/", "-"))
        self.git("worktree", "add", "-q", "-b", branch,
                 str(self.base / "worktrees" / branch.replace("/", "-")), start,
                 cwd=self.work)
        path = self.base / "worktrees" / branch.replace("/", "-")
        self.write(filename, content, path)
        tip = self.commit("add %s" % branch, path)
        return path, tip

    def add_clean_pushed_worktree(self, branch):
        path, tip = self.add_branch(branch)
        self.git("push", "-q", "-u", "origin", branch, cwd=path)
        return path, tip

    def branch_tip(self, branch):
        return self.git("rev-parse", branch, cwd=self.work)

    def remote_tip(self, branch, remote="origin"):
        output = self.git("ls-remote", "--heads", remote, "refs/heads/" + branch, cwd=self.work)
        return output.split()[0] if output else None

    def advance_main(self, filename="main-extra.txt", content="main\n"):
        self.write(filename, content, self.work)
        sha = self.commit("advance main", self.work)
        self.git("push", "-q", "origin", "main", cwd=self.work)
        return sha

    def squash_merge_commit(self, branch):
        """Create a squash-like commit on main and publish it."""
        tip = self.branch_tip(branch)
        self.write("squashed.txt", "squashed %s\n" % branch, self.work)
        sha = self.commit("squash %s" % branch, self.work)
        self.git("push", "-q", "origin", "main", cwd=self.work)
        return sha, tip

    def rebase_merge_commit(self, branch):
        """Create a rebased commit on main and publish it."""
        tip = self.branch_tip(branch)
        self.write("rebased.txt", "rebased %s\n" % branch, self.work)
        sha = self.commit("rebase %s" % branch, self.work)
        self.git("push", "-q", "origin", "main", cwd=self.work)
        return sha, tip

    def merge_main(self, branch):
        self.git("merge", "-q", "--no-ff", branch, "-m", "merge %s" % branch, cwd=self.work)
        self.git("push", "-q", "origin", "main", cwd=self.work)
        return self.git("rev-parse", "HEAD", cwd=self.work)

    def freshness(self, captured_at=None, nonce=None):
        if captured_at is None:
            captured_at = datetime.datetime.now(
                datetime.timezone.utc
            ).isoformat().replace("+00:00", "Z")
        if nonce is None:
            self.freshness_counter += 1
            nonce = "fresh-%08d" % self.freshness_counter
        return {"captured_at": captured_at, "nonce": nonce}

    def external(self, **overrides):
        data = {
            "freshness": self.freshness(),
            "repository": {
                "identity": OWNER,
                "verified": True,
                "stale": False,
            },
            "remotes": {
                "origin": {
                    "repository": OWNER,
                    "verified": True,
                    "stale": False,
                },
            },
            "integration": {
                "branch": "main",
                "remote": "origin",
            },
            "protected_branches": ["main"],
            "pr_status": {
                "status": "available",
                "verified": True,
                "stale": False,
                "repository": OWNER,
            },
            "prs": [],
            "stack_status": {
                "status": "available",
                "verified": True,
                "stale": False,
                "repository": OWNER,
            },
            "stacks": [],
            "in_use_worktrees": [],
            "in_use_branches": [],
        }
        data.update(overrides)
        return data

    def pr(self, **overrides):
        data = {
            "number": 1,
            "repository": OWNER,
            "base_repository": OWNER,
            "base_ref": "main",
            "head_repository": OWNER,
            "head_ref": "feature",
            "head_sha": None,
            "state": "open",
            "merged": False,
            "merge_commit_sha": None,
            "verified": True,
            "stale": False,
        }
        data.update(overrides)
        return data


def find_worktree(plan, path, eligible=None):
    path = os.path.realpath(str(path))
    sections = ("eligible", "excluded") if eligible is None else (eligible,)
    for section in sections:
        for item in plan["worktrees"][section]:
            if os.path.realpath(item["path"]) == path:
                return item
    return None


def find_branch(plan, branch, eligible=None):
    sections = ("eligible", "excluded") if eligible is None else (eligible,)
    for section in sections:
        for item in plan["branches"][section]:
            if item["branch"] == branch:
                return item
    return None


class CleanupPlannerTests(unittest.TestCase):
    def setUp(self):
        self.fixture = GitFixture(self)
        self.f = self.fixture

    def plan(self, external=None, repo=None):
        return cleanup.plan_repository(
            repo or self.f.work,
            external if external is not None else self.f.external(),
        )

    def apply(self, plan, external_loader, confirm_unused=None):
        if confirm_unused is None:
            confirm_unused = [
                item["path"] for item in plan["worktrees"]["eligible"]
            ]
        return cleanup.apply_plan(
            plan,
            confirm_plan=plan["plan_digest"],
            confirm_unused=confirm_unused,
            repo_path=self.f.work,
            external_loader=external_loader,
        )

    def test_pushed_open_pr_worktree_is_removable_but_branch_is_retained(self):
        path, tip = self.f.add_clean_pushed_worktree("feature")
        pr = self.f.pr(head_ref="feature", head_sha=tip, state="open", merged=False)
        plan = self.plan(self.f.external(prs=[pr]))

        worktree = find_worktree(plan, path, "eligible")
        self.assertIsNotNone(worktree)
        self.assertIn("verified-pushed", worktree["reasons"])
        self.assertIn("unused-confirmation-required", worktree["reasons"])
        self.assertTrue(worktree["requires_unused_confirmation"])
        self.assertEqual(worktree["evidence"]["published"]["remote"], "origin")

        branch = find_branch(plan, "feature", "excluded")
        self.assertIn("open-pr-head", branch["reasons"])
        self.assertIn("pushed-not-merged", branch["reasons"])

        result = self.apply(plan, lambda: self.f.external(prs=[pr]))
        self.assertEqual(result["actions"][0]["status"], "removed")
        self.assertFalse(path.exists())
        self.assertIsNotNone(self.f.remote_tip("feature"))
        self.assertEqual(self.f.branch_tip("feature"), tip)

    def test_pushed_branch_without_pr_removes_worktree_only(self):
        path, _tip = self.f.add_clean_pushed_worktree("feature")
        plan = self.plan()
        self.assertIsNotNone(find_worktree(plan, path, "eligible"))
        branch = find_branch(plan, "feature", "excluded")
        self.assertIn("pushed-not-merged", branch["reasons"])
        self.assertNotIn("open-pr-head", branch["reasons"])

    def test_normal_merge_allows_both_removals(self):
        path, tip = self.f.add_branch("feature")
        merge_sha = self.f.merge_main("feature")
        plan = self.plan()
        worktree = find_worktree(plan, path, "eligible")
        self.assertIn("verified-merged", worktree["reasons"])
        branch = find_branch(plan, "feature", "eligible")
        self.assertEqual(branch["evidence"]["merged"]["kind"], "ancestry")
        self.assertEqual(branch["evidence"]["merged"]["integration_tip"], merge_sha)
        self.assertEqual(branch["evidence"]["merged"]["local_tip"], tip)

        result = self.apply(plan, lambda: self.f.external())
        self.assertEqual(
            [a["status"] for a in result["actions"]],
            ["removed", "deleted"],
        )
        self.assertFalse(path.exists())
        self.assertNotIn("feature", self.f.git("branch", "--format=%(refname:short)", cwd=self.f.work))

    def test_squash_merge_pr_allows_worktree_and_safe_branch_attempt(self):
        path, tip = self.f.add_branch("feature")
        merge_sha, _ = self.f.squash_merge_commit("feature")
        self.assertNotEqual(self.f.work.joinpath("squashed.txt").exists(), False)
        # Confirm the local branch tip is not an ancestor of main.
        self.assertNotEqual(
            subprocess.run(
                ["git", "-C", str(self.f.work), "merge-base", "--is-ancestor", tip, merge_sha],
            ).returncode, 0,
        )
        pr = self.f.pr(
            number=7, head_ref="feature", head_sha=tip, state="closed",
            merged=True, merge_commit_sha=merge_sha,
        )
        plan = self.plan(self.f.external(prs=[pr]))
        worktree = find_worktree(plan, path, "eligible")
        self.assertIn("verified-merged-pr", worktree["reasons"])
        branch = find_branch(plan, "feature", "eligible")
        self.assertEqual(branch["evidence"]["merged"]["kind"], "merged-pr")
        self.assertEqual(branch["evidence"]["merged"]["head_sha"], tip)
        self.assertEqual(branch["evidence"]["merged"]["merge_commit_sha"], merge_sha)

        result = self.apply(plan, lambda: self.f.external(prs=[pr]))
        self.assertEqual(result["actions"][0]["status"], "removed")
        self.assertEqual(result["actions"][1]["status"], "retained")
        self.assertEqual(result["actions"][1]["reason"], "git-refused-safe-branch-delete")
        self.assertFalse(path.exists())
        self.assertEqual(self.f.branch_tip("feature"), tip)

    def test_rebase_merge_pr_allows_worktree_and_branch_eligibility(self):
        path, tip = self.f.add_branch("feature")
        merge_sha, _ = self.f.rebase_merge_commit("feature")
        pr = self.f.pr(
            number=8, head_ref="feature", head_sha=tip, state="merged",
            merged=True, merge_commit_sha=merge_sha,
        )
        plan = self.plan(self.f.external(prs=[pr]))
        self.assertIsNotNone(find_worktree(plan, path, "eligible"))
        branch = find_branch(plan, "feature", "eligible")
        self.assertEqual(branch["evidence"]["merged"]["kind"], "merged-pr")

    def test_changed_or_reused_pr_head_does_not_justify_cleanup(self):
        path, old_tip = self.f.add_branch("feature")
        merge_sha = self.f.advance_main("squash.txt", "squashed\n")
        self.f.write("later.txt", "later\n", path)
        new_tip = self.f.commit("later local commit", path)
        self.assertNotEqual(old_tip, new_tip)
        pr = self.f.pr(
            number=9, head_ref="feature", head_sha=old_tip, state="closed",
            merged=True, merge_commit_sha=merge_sha,
        )
        plan = self.plan(self.f.external(prs=[pr]))
        worktree = find_worktree(plan, path, "excluded")
        self.assertIn("reused-branch-or-changed-pr-head", worktree["reasons"])
        self.assertIn("unpushed-commits", worktree["reasons"])
        branch = find_branch(plan, "feature", "excluded")
        self.assertIn("reused-branch-or-changed-pr-head", branch["reasons"])
        self.assertIn("unpushed-commits", branch["reasons"])

    def test_unpushed_commits_protect_worktree_and_branch(self):
        path, _tip = self.f.add_clean_pushed_worktree("feature")
        self.f.write("unpushed.txt", "unpushed\n", path)
        self.f.commit("unpushed", path)
        plan = self.plan()
        worktree = find_worktree(plan, path, "excluded")
        self.assertIn("unpushed-commits", worktree["reasons"])
        self.assertIn("not-published-or-merged", worktree["reasons"])
        branch = find_branch(plan, "feature", "excluded")
        self.assertIn("unpushed-commits", branch["reasons"])

    def test_deleted_upstream_alone_is_not_cleanup_proof(self):
        path, tip = self.f.add_clean_pushed_worktree("feature")
        self.f.git("push", "-q", "origin", ":feature", cwd=self.f.work)
        self.f.git("fetch", "-q", "--prune", "origin", cwd=self.f.work)
        plan = self.plan()
        worktree = find_worktree(plan, path, "excluded")
        self.assertIn("upstream-gone", worktree["reasons"])
        branch = find_branch(plan, "feature", "excluded")
        self.assertIn("not-merged", branch["reasons"])
        # The local commits are still unique; a gone upstream is not proof.
        self.assertEqual(self.f.branch_tip("feature"), tip)

    def test_dirty_untracked_and_ignored_files_are_distinguished(self):
        self.f.write(".gitignore", "generated/\n", self.f.work)
        self.f.commit("ignore generated", self.f.work)
        self.f.git("push", "-q", "origin", "main", cwd=self.f.work)

        dirty_path, _ = self.f.add_clean_pushed_worktree("dirty")
        self.f.write("README.md", "changed\n", dirty_path)
        self.f.write("untracked.txt", "untracked\n", dirty_path)
        self.f.write("generated/out.txt", "generated\n", dirty_path)
        pushed_dirty = self.f.branch_tip("dirty")

        # The generated directory is ignored by inspectable status.
        status = self.f.git("status", "--porcelain=v1", "--ignored=matching", cwd=dirty_path)
        self.assertIn("!! generated/", status)

        plan = self.plan()
        worktree = find_worktree(plan, dirty_path, "excluded")
        for reason in ("unstaged-changes", "untracked-files", "ignored-files"):
            self.assertIn(reason, worktree["reasons"])
        self.assertIn("generated/", worktree["details"]["ignored"])
        self.assertIn("remediation", worktree["details"]["ignored_remediation"].lower())
        self.assertEqual(self.f.branch_tip("dirty"), pushed_dirty)

        # Even with a stale/different external flag, apply revalidates and keeps it.
        result = self.apply(
            plan,
            lambda: self.f.external(),
            confirm_unused=[item["path"] for item in plan["worktrees"]["eligible"]],
        )
        for action in result["actions"]:
            self.assertNotEqual(action.get("path"), os.path.realpath(str(dirty_path)))
        self.assertTrue(dirty_path.exists())
        self.assertTrue((dirty_path / "generated/out.txt").exists())

    def test_only_ignored_generated_file_blocks_cleanup(self):
        self.f.write(".gitignore", "generated/\n", self.f.work)
        self.f.commit("ignore generated", self.f.work)
        self.f.git("push", "-q", "origin", "main", cwd=self.f.work)
        path, _ = self.f.add_clean_pushed_worktree("feature")
        self.f.write("generated/artifact.bin", "binary\n", path)
        plan = self.plan()
        item = find_worktree(plan, path, "excluded")
        self.assertEqual(item["reasons"], ["ignored-files"])
        self.assertIn("ignored_remediation", item["details"])

    def test_active_stack_dependency_preserves_branch_but_not_worktree(self):
        base_path, base_tip = self.f.add_clean_pushed_worktree("feat/base")
        child_path, child_tip = self.f.add_clean_pushed_worktree("feat/child")
        external = self.f.external(
            prs=[
                self.f.pr(
                    number=10, head_ref="feat/child", head_sha=child_tip,
                    base_ref="feat/base", state="open", merged=False,
                ),
            ],
            stacks=[{
                "id": "stack-1", "repository": OWNER, "active": True,
                "verified": True, "stale": False,
                "branches": ["feat/base", "feat/child"],
            }],
        )
        plan = self.plan(external)
        self.assertIsNotNone(find_worktree(plan, base_path, "eligible"))
        self.assertIsNotNone(find_worktree(plan, child_path, "eligible"))
        base_branch = find_branch(plan, "feat/base", "excluded")
        self.assertIn("open-pr-base", base_branch["reasons"])
        self.assertIn("active-stack-dependency", base_branch["reasons"])
        child_branch = find_branch(plan, "feat/child", "excluded")
        self.assertIn("open-pr-head", child_branch["reasons"])
        self.assertIn("active-stack-dependency", child_branch["reasons"])

    def test_active_sessions_protect_worktree_and_branch(self):
        path, _tip = self.f.add_clean_pushed_worktree("feature")
        external = self.f.external(
            in_use_worktrees=[str(path)],
            in_use_branches=["feature"],
        )
        plan = self.plan(external)
        worktree = find_worktree(plan, path, "excluded")
        self.assertIn("active-session", worktree["reasons"])
        self.assertIn("active-session-branch", worktree["reasons"])
        branch = find_branch(plan, "feature", "excluded")
        self.assertIn("active-session", branch["reasons"])

    def test_remote_and_fork_identity_and_branch_without_upstream(self):
        # Push without configuring an upstream, on a fork remote with verified identity.
        path, tip = self.f.add_branch("feature")
        self.f.git("remote", "add", "fork", str(self.f.fork), cwd=self.f.work)
        self.f.git("push", "-q", "fork", "feature", cwd=self.f.work)
        pr = self.f.pr(
            number=11, head_ref="feature", head_sha=tip,
            head_repository=FORK, state="open", merged=False,
        )
        external = self.f.external(prs=[pr])
        external["remotes"]["fork"] = {
            "repository": FORK, "verified": True, "stale": False,
        }
        plan = self.plan(external)
        worktree = find_worktree(plan, path, "eligible")
        self.assertIsNotNone(worktree)
        self.assertEqual(worktree["evidence"]["published"]["repository"], FORK)
        self.assertEqual(worktree["evidence"]["published"]["remote"], "fork")

        # A second pushed branch without configured upstream or PR still proves
        # publication from the unique verified remote of the authoritative repo.
        plain_path, plain_tip = self.f.add_branch("plain")
        self.f.git("push", "-q", "origin", "plain", cwd=self.f.work)
        plain_plan = self.plan(external)
        plain_worktree = find_worktree(plain_plan, plain_path, "eligible")
        self.assertIsNotNone(plain_worktree)
        self.assertEqual(plain_worktree["evidence"]["published"]["repository"], OWNER)
        self.assertEqual(plain_worktree["evidence"]["published"]["local_tip"], plain_tip)

        # A contradictory remote repository identity fails closed.
        bad_external = self.f.external(prs=[pr])
        bad_external["remotes"]["fork"] = {
            "repository": "other/repo", "verified": True, "stale": False,
        }
        bad_plan = self.plan(bad_external)
        self.assertIsNotNone(find_worktree(bad_plan, path, "excluded"))

    def test_ambiguous_remote_proof_fails_closed(self):
        path, tip = self.f.add_branch("feature")
        self.f.git("remote", "add", "fork", str(self.f.fork), cwd=self.f.work)
        self.f.git("push", "-q", "origin", "feature", cwd=self.f.work)
        # Make the fork branch point at a different commit with the same name.
        self.f.git("checkout", "-q", "-b", "other", "main", cwd=self.f.work)
        self.f.write("fork.txt", "fork\n", self.f.work)
        self.f.commit("fork commit", self.f.work)
        self.f.git("push", "-q", "fork", "other:feature", cwd=self.f.work)
        self.f.git("checkout", "-q", "main", cwd=self.f.work)

        external = self.f.external()
        external["remotes"]["fork"] = {
            "repository": FORK, "verified": True, "stale": False,
        }
        plan = self.plan(external)
        worktree = find_worktree(plan, path, "excluded")
        self.assertIn("ambiguous-remote-proof", worktree["reasons"])
        self.assertEqual(self.f.branch_tip("feature"), tip)

    def test_protected_current_main_detached_locked_and_in_progress_worktrees(self):
        # Protected branch worktree.
        protected_path, _ = self.f.add_clean_pushed_worktree("release/1")
        # Detached linked worktree.
        detached_path = self.f.base / "worktrees" / "detached"
        self.f.git("worktree", "add", "-q", "--detach", str(detached_path), "main",
                   cwd=self.f.work)
        # Locked linked worktree.
        locked_path, _ = self.f.add_clean_pushed_worktree("locked-feature")
        self.f.git("worktree", "lock", "--reason", "do not remove", str(locked_path),
                   cwd=self.f.work)
        # In-progress operation marker in a clean pushed linked worktree.
        progress_path, _ = self.f.add_clean_pushed_worktree("progress")
        git_dir = Path(self.f.git("rev-parse", "--absolute-git-dir", cwd=progress_path))
        (git_dir / "MERGE_HEAD").write_text(self.f.branch_tip("main") + "\n")
        # A linked worktree whose directory disappeared (prunable/inaccessible).
        missing_path = self.f.base / "worktrees" / "missing"
        self.f.git("worktree", "add", "-q", "-b", "missing-feature", str(missing_path),
                   "main", cwd=self.f.work)
        shutil.rmtree(missing_path)

        external = self.f.external(protected_branches=["main", "release/*"])
        plan = self.plan(external)
        self.assertIn("main-worktree", find_worktree(plan, self.f.work, "excluded")["reasons"])
        self.assertIn("protected-branch", find_worktree(plan, protected_path, "excluded")["reasons"])
        self.assertIn("locked-worktree", find_worktree(plan, locked_path, "excluded")["reasons"])
        self.assertIn("detached-worktree", find_worktree(plan, detached_path, "excluded")["reasons"])
        progress_item = find_worktree(plan, progress_path, "excluded")
        self.assertIn("git-operation-in-progress", progress_item["reasons"])
        self.assertIn("merge", progress_item["details"]["in_progress"])
        missing_item = find_worktree(plan, missing_path, "excluded")
        self.assertIn("inaccessible-worktree", missing_item["reasons"])
        self.assertIn("prunable-worktree", missing_item["reasons"])

        # Calling the planner from a linked worktree marks it current.
        current_plan = self.plan(external, repo=progress_path)
        self.assertIsNotNone(find_worktree(current_plan, progress_path, "excluded"))
        self.assertIn("current-worktree", find_worktree(current_plan, progress_path, "excluded")["reasons"])

    def test_submodules_block_worktree_removal(self):
        subrepo = self.f.base / "subrepo"
        self.f.git("init", "-q", "-b", "main", str(subrepo))
        self.f.git("config", "user.name", "Test", subrepo)
        self.f.git("config", "user.email", "test@example.invalid", subrepo)
        self.f.write("sub.txt", "sub\n", subrepo)
        self.f.commit("sub", subrepo)
        self.f.git("-c", "protocol.file.allow=always", "submodule", "add", "-q",
                   str(subrepo), "sub", cwd=self.f.work)
        self.f.commit("add submodule", self.f.work)
        self.f.git("push", "-q", "origin", "main", cwd=self.f.work)
        path, _ = self.f.add_branch("feature")
        plan = self.plan()
        item = find_worktree(plan, path, "excluded")
        self.assertIn("submodules-present", item["reasons"])

    def test_stale_and_unavailable_evidence_fails_closed(self):
        path, tip = self.f.add_clean_pushed_worktree("feature")
        open_pr = self.f.pr(head_ref="feature", head_sha=tip)

        unavailable = self.f.external(
            prs=[open_pr],
            pr_status={
                "status": "unavailable", "verified": False,
                "stale": False, "repository": OWNER,
            },
        )
        plan = self.plan(unavailable)
        self.assertIsNotNone(find_worktree(plan, path, "eligible"))
        self.assertIn("pr-evidence-unavailable", find_branch(plan, "feature", "excluded")["reasons"])

        stale_stack = self.f.external(
            prs=[open_pr],
            stack_status={
                "status": "stale", "verified": True,
                "stale": True, "repository": OWNER,
            },
        )
        plan = self.plan(stale_stack)
        self.assertIsNotNone(find_worktree(plan, path, "eligible"))
        self.assertIn("stack-evidence-stale", find_branch(plan, "feature", "excluded")["reasons"])

        stale_tip = self.f.external(
            integration={"branch": "main", "remote": "origin", "remote_tip": "a" * 40}
        )
        plan = self.plan(stale_tip)
        self.assertIn("integration-evidence-stale", find_branch(plan, "feature", "excluded")["reasons"])
        self.assertIsNotNone(find_worktree(plan, path, "eligible"))

        contradictory_pr = self.f.pr(head_ref="feature", head_sha=tip, state="open", merged=True)
        plan = self.plan(self.f.external(prs=[contradictory_pr]))
        self.assertIn("pr-state-contradictory", find_branch(plan, "feature", "excluded")["reasons"])
        self.assertIsNotNone(find_worktree(plan, path, "eligible"))

        bad_policy = self.f.external(protected_branches="not-a-list")
        plan = self.plan(bad_policy)
        self.assertIn("policy-evidence-invalid", find_branch(plan, "feature", "excluded")["reasons"])
        self.assertIn("policy-evidence-invalid", find_worktree(plan, path, "excluded")["reasons"])

        stale_integration_remote = self.f.external()
        stale_integration_remote["remotes"]["origin"] = {
            "repository": OWNER, "verified": True, "stale": True,
        }
        plan = self.plan(stale_integration_remote)
        self.assertIn("remote-evidence-stale", find_worktree(plan, path, "excluded")["reasons"])
        self.assertIn("integration-evidence-stale", find_branch(plan, "feature", "excluded")["reasons"])

        # A stale fork remote fails closed for a branch without upstream/PR
        # because publication could live on either verified remote.
        plain_path, _ = self.f.add_branch("plain")
        self.f.git("push", "-q", "origin", "plain", cwd=self.f.work)
        self.f.git("remote", "add", "fork", str(self.f.fork), cwd=self.f.work)
        stale_fork = self.f.external()
        stale_fork["remotes"]["fork"] = {
            "repository": FORK, "verified": True, "stale": True,
        }
        plan = self.plan(stale_fork)
        self.assertIn("remote-evidence-stale", find_worktree(plan, plain_path, "excluded")["reasons"])

    def test_ambiguous_or_contradictory_pr_evidence_fails_closed(self):
        path, tip = self.f.add_clean_pushed_worktree("feature")
        pr1 = self.f.pr(number=1, head_ref="feature", head_sha=tip, head_repository=OWNER)
        pr2 = self.f.pr(number=2, head_ref="feature", head_sha=tip, head_repository=FORK)
        external = self.f.external(prs=[pr1, pr2])
        external["remotes"]["fork"] = {
            "repository": FORK, "verified": True, "stale": False,
        }
        plan = self.plan(external)
        self.assertIn("ambiguous-pr-evidence", find_branch(plan, "feature", "excluded")["reasons"])
        self.assertIsNotNone(find_worktree(plan, path, "eligible"))

        wrong_repo = self.f.pr(
            head_ref="feature", head_sha=tip, base_repository="other/repo",
        )
        plan = self.plan(self.f.external(prs=[wrong_repo]))
        self.assertIn("pr-repository-mismatch", find_branch(plan, "feature", "excluded")["reasons"])

    def test_confirmation_and_unused_paths_are_required(self):
        path, _ = self.f.add_clean_pushed_worktree("feature")
        plan = self.plan()

        with self.assertRaisesRegex(cleanup.EvidenceError, "exact plan digest"):
            cleanup.apply_plan(
                plan,
                confirm_plan="0" * 64,
                confirm_unused=[path],
                repo_path=self.f.work,
                external_loader=lambda: self.f.external(),
            )
        with self.assertRaisesRegex(cleanup.EvidenceError, "confirmed unused worktrees"):
            cleanup.apply_plan(
                plan,
                confirm_plan=plan["plan_digest"],
                confirm_unused=[],
                repo_path=self.f.work,
                external_loader=lambda: self.f.external(),
            )
        self.assertTrue(path.exists())
        self.assertIsNotNone(self.f.remote_tip("feature"))

        tampered = json.loads(json.dumps(plan))
        tampered["worktrees"]["eligible"][0]["path"] = str(self.f.base / "elsewhere")
        with self.assertRaisesRegex(cleanup.EvidenceError, "plan digest"):
            cleanup.apply_plan(
                tampered,
                confirm_plan=tampered["plan_digest"],
                confirm_unused=[tampered["worktrees"]["eligible"][0]["path"]],
                repo_path=self.f.work,
                external_loader=lambda: self.f.external(),
            )

    def test_revalidation_skips_changed_candidates(self):
        self.f.write(".gitignore", "generated/\n", self.f.work)
        self.f.commit("ignore generated", self.f.work)
        self.f.git("push", "-q", "origin", "main", cwd=self.f.work)
        path, _ = self.f.add_clean_pushed_worktree("feature")
        plan = self.plan()
        # Simulate a race after planning: an ignored/generated file appears.
        self.f.write("generated/out.txt", "out\n", path)
        result = self.apply(plan, lambda: self.f.external())
        action = next(item for item in result["actions"] if item.get("path") == os.path.realpath(str(path)))
        self.assertEqual(action["status"], "skipped")
        self.assertEqual(action["reason"], "candidate-changed")
        self.assertIn("ignored-files", action["details"]["reasons"])
        self.assertTrue(path.exists())

    def test_revalidation_skips_branch_that_moved_after_plan(self):
        path, _ = self.f.add_branch("feature")
        self.f.merge_main("feature")
        plan = self.plan()
        self.assertIsNotNone(find_worktree(plan, path, "eligible"))
        self.assertIsNotNone(find_branch(plan, "feature", "eligible"))
        self.f.write("after-plan.txt", "new local commit\n", path)
        moved_tip = self.f.commit("move branch after planning", path)
        result = self.apply(plan, lambda: self.f.external())
        self.assertEqual([a["status"] for a in result["actions"]], ["skipped", "skipped"])
        self.assertTrue(path.exists())
        self.assertEqual(self.f.branch_tip("feature"), moved_tip)

    def test_revalidation_rechecks_external_evidence_between_mutations(self):
        first_path, _ = self.f.add_clean_pushed_worktree("first")
        second_path, _ = self.f.add_clean_pushed_worktree("second")
        plan = self.plan()
        self.assertEqual(len(plan["worktrees"]["eligible"]), 2)
        calls = {"count": 0}

        def loader():
            calls["count"] += 1
            if calls["count"] == 1:
                return self.f.external()
            return self.f.external(in_use_worktrees=[str(second_path)])

        result = self.apply(plan, loader)
        actions = {item.get("path"): item for item in result["actions"]}
        self.assertEqual(actions[os.path.realpath(str(first_path))]["status"], "removed")
        self.assertEqual(actions[os.path.realpath(str(second_path))]["status"], "skipped")
        self.assertEqual(actions[os.path.realpath(str(second_path))]["reason"], "candidate-changed")
        self.assertTrue(second_path.exists())

    def test_worktree_removal_succeeds_even_when_branch_deletion_is_refused(self):
        path, tip = self.f.add_branch("feature")
        merge_sha = self.f.advance_main("squash.txt", "squash\n")
        pr = self.f.pr(
            number=12, head_ref="feature", head_sha=tip, state="closed",
            merged=True, merge_commit_sha=merge_sha,
        )
        plan = self.plan(self.f.external(prs=[pr]))
        result = self.apply(plan, lambda: self.f.external(prs=[pr]))
        self.assertEqual(result["actions"][0]["kind"], "worktree")
        self.assertEqual(result["actions"][0]["status"], "removed")
        self.assertEqual(result["actions"][1]["kind"], "branch")
        self.assertEqual(result["actions"][1]["status"], "retained")
        self.assertEqual(result["actions"][1]["reason"], "git-refused-safe-branch-delete")
        self.assertFalse(path.exists())
        self.assertEqual(self.f.branch_tip("feature"), tip)

    def test_branch_checked_out_in_retained_worktree_cannot_be_deleted(self):
        path, _ = self.f.add_branch("feature")
        self.f.merge_main("feature")
        self.f.write("dirty.txt", "dirty\n", path)
        plan = self.plan()
        self.assertIsNone(find_branch(plan, "feature", "eligible"))
        branch = find_branch(plan, "feature", "excluded")
        self.assertIn("checked-out-in-retained-worktree", branch["reasons"])

    def test_prune_scope_preview_is_preserved(self):
        path, _ = self.f.add_clean_pushed_worktree("feature")
        external = self.f.external(prune={
            "worktree_metadata": [{"path": "/missing/worktree", "reason": "gone"}],
            "remote_tracking_refs": [{"remote": "origin", "ref": "refs/remotes/origin/old"}],
        })
        plan = self.plan(external)
        self.assertEqual(plan["prune"]["worktree_metadata"][0]["path"], "/missing/worktree")
        self.assertIn("refs/remotes/origin/old", cleanup.format_plan(plan))
        self.assertIsNotNone(find_worktree(plan, path, "eligible"))

    def test_plan_output_separates_worktrees_and_branches_with_evidence(self):
        path, tip = self.f.add_clean_pushed_worktree("feature")
        plan = self.plan()
        text = cleanup.format_plan(plan)
        self.assertIn("Worktree removal plan", text)
        self.assertIn("Local branch cleanup plan", text)
        self.assertIn("Plan digest:", text)
        self.assertIn(tip, text)
        self.assertIn(str(path), text)
        self.assertEqual(plan["confirmations_required"]["plan_digest"], plan["plan_digest"])
        self.assertEqual(
            plan["confirmations_required"]["unused_worktrees"],
            [os.path.realpath(str(path))],
        )

    def test_cli_plan_and_apply_round_trip(self):
        path, _ = self.f.add_clean_pushed_worktree("feature")
        evidence_file = self.f.base / "evidence.json"
        plan_file = self.f.base / "plan.json"
        evidence_file.write_text(json.dumps(self.f.external()), encoding="utf-8")
        plan_result = subprocess.run(
            [
                "python3", str(PLANNER_PATH), "plan",
                "--repo", str(self.f.work),
                "--external-evidence", str(evidence_file),
                "--output", str(plan_file),
                "--format", "json",
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(plan_result.returncode, 0, plan_result.stderr)
        plan = json.loads(plan_result.stdout)
        self.assertEqual(plan, json.loads(plan_file.read_text(encoding="utf-8")))
        self.assertIsNotNone(find_worktree(plan, path, "eligible"))

        apply_result = subprocess.run(
            [
                "python3", str(PLANNER_PATH), "apply",
                "--repo", str(self.f.work),
                "--plan", str(plan_file),
                "--external-evidence", str(evidence_file),
                "--confirm-plan", plan["plan_digest"],
                "--confirm-unused", str(path),
                "--format", "json",
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(apply_result.returncode, 0, apply_result.stderr)
        result = json.loads(apply_result.stdout)
        self.assertEqual(result["actions"][0]["status"], "removed")
        self.assertFalse(path.exists())

    def test_cli_confines_evidence_plan_and_output_paths(self):
        evidence_file = self.f.base / "evidence.json"
        evidence_file.write_text(json.dumps(self.f.external()), encoding="utf-8")

        escape_link = self.f.base / "escape.json"
        escape_link.symlink_to("/etc/hosts")
        result = subprocess.run(
            [
                "python3", str(PLANNER_PATH), "plan",
                "--repo", str(self.f.work),
                "--external-evidence", str(escape_link),
            ],
            capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("escapes allowed", result.stderr)

        outside_output = "/etc/cleanup-plan-should-not-exist.json"
        result = subprocess.run(
            [
                "python3", str(PLANNER_PATH), "plan",
                "--repo", str(self.f.work),
                "--external-evidence", str(evidence_file),
                "--output", outside_output,
            ],
            capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("escapes allowed", result.stderr)
        self.assertFalse(Path(outside_output).exists())

        outside = self.f.base / "outside.txt"
        outside.write_text("do not overwrite\n", encoding="utf-8")
        output_link = self.f.base / "plan-link.json"
        output_link.symlink_to(outside)
        result = subprocess.run(
            [
                "python3", str(PLANNER_PATH), "plan",
                "--repo", str(self.f.work),
                "--external-evidence", str(evidence_file),
                "--output", str(output_link),
            ],
            capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to overwrite", result.stderr)
        self.assertEqual(outside.read_text(encoding="utf-8"), "do not overwrite\n")

        existing_output = self.f.base / "existing-plan.json"
        existing_output.write_text("keep this\n", encoding="utf-8")
        result = subprocess.run(
            [
                "python3", str(PLANNER_PATH), "plan",
                "--repo", str(self.f.work),
                "--external-evidence", str(evidence_file),
                "--output", str(existing_output),
            ],
            capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to overwrite", result.stderr)
        self.assertEqual(existing_output.read_text(encoding="utf-8"), "keep this\n")

        link_dir = self.f.base / "escape-dir"
        link_dir.symlink_to("/etc")
        result = subprocess.run(
            [
                "python3", str(PLANNER_PATH), "plan",
                "--repo", str(self.f.work),
                "--external-evidence", str(link_dir / "hosts"),
            ],
            capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("escapes allowed", result.stderr)


    def test_assume_unchanged_hidden_modification_preserves_worktree(self):
        path, _ = self.f.add_branch("assume")
        self.f.write("tracked.txt", "original\n", path)
        self.f.commit("add tracked", path)
        self.f.git("push", "-q", "origin", "assume", cwd=path)
        self.f.git("update-index", "--assume-unchanged", "tracked.txt", cwd=path)
        self.f.write("tracked.txt", "hidden modification\n", path)
        self.assertNotIn("tracked.txt", self.f.git("status", "--porcelain=v1", cwd=path))
        plan = self.plan()
        item = find_worktree(plan, path, "excluded")
        self.assertIn("assume-unchanged-files-present", item["reasons"])
        self.assertEqual(item["details"]["assume_unchanged"], ["tracked.txt"])
        result = self.apply(plan, lambda: self.f.external())
        self.assertEqual(result["actions"], [])
        self.assertTrue(path.exists())
        self.assertEqual((path / "tracked.txt").read_text(encoding="utf-8"), "hidden modification\n")

    def test_skip_worktree_hidden_modification_preserves_worktree(self):
        path, _ = self.f.add_branch("skip")
        self.f.write("skip.txt", "original\n", path)
        self.f.commit("add skip", path)
        self.f.git("push", "-q", "origin", "skip", cwd=path)
        self.f.git("update-index", "--skip-worktree", "skip.txt", cwd=path)
        self.f.write("skip.txt", "hidden skip\n", path)
        plan = self.plan()
        item = find_worktree(plan, path, "excluded")
        self.assertIn("skip-worktree-files-present", item["reasons"])
        self.assertEqual(item["details"]["skip_worktree"], ["skip.txt"])
        result = self.apply(plan, lambda: self.f.external())
        self.assertEqual(result["actions"], [])
        self.assertEqual((path / "skip.txt").read_text(encoding="utf-8"), "hidden skip\n")

    def test_sparse_index_state_preserves_worktree(self):
        keep_path, _ = self.f.add_branch("sparse")
        self.f.write("keep/file.txt", "keep\n", keep_path)
        self.f.write("drop/file.txt", "drop\n", keep_path)
        self.f.commit("add sparse tree", keep_path)
        self.f.git("push", "-q", "origin", "sparse", cwd=keep_path)
        self.f.git("sparse-checkout", "init", "--cone", "--sparse-index", cwd=keep_path)
        self.f.git("sparse-checkout", "set", "keep", cwd=keep_path)
        plan = self.plan()
        item = find_worktree(plan, keep_path, "excluded")
        self.assertIn("sparse-index-or-checkout-active", item["reasons"])
        self.assertTrue(item["details"]["sparse_index"])
        self.assertEqual(item["details"]["sparse_entries"], ["drop/"])
        result = self.apply(plan, lambda: self.f.external())
        self.assertEqual(result["actions"], [])

    def test_stale_evidence_reuse_is_blocked_between_mutations(self):
        first_path, _ = self.f.add_clean_pushed_worktree("first")
        second_path, _ = self.f.add_clean_pushed_worktree("second")
        shared = self.f.external()
        plan = self.plan()
        result = self.apply(plan, lambda: shared)
        actions = {action.get("path"): action for action in result["actions"]}
        self.assertEqual(actions[os.path.realpath(str(first_path))]["status"], "removed")
        self.assertEqual(
            actions[os.path.realpath(str(second_path))]["reason"],
            "stale-evidence-reused",
        )
        self.assertFalse(first_path.exists())
        self.assertTrue(second_path.exists())

    def test_old_or_invalid_freshness_evidence_blocks_mutations(self):
        path, _ = self.f.add_clean_pushed_worktree("feature")
        old_time = (
            datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(minutes=10)
        ).isoformat().replace("+00:00", "Z")
        old_external = self.f.external(
            freshness=self.f.freshness(captured_at=old_time, nonce="old-nonce-123")
        )
        plan = self.plan()
        result = self.apply(plan, lambda: old_external)
        self.assertEqual(result["actions"][0]["status"], "skipped")
        self.assertEqual(result["actions"][0]["reason"], "stale-evidence")
        self.assertTrue(path.exists())

        invalid_external = self.f.external()
        invalid_external.pop("freshness")
        invalid_plan = self.plan(invalid_external)
        self.assertIn(
            "evidence-freshness-invalid",
            find_worktree(invalid_plan, path, "excluded")["reasons"],
        )
        self.assertFalse(invalid_plan["worktrees"]["eligible"])

    def test_missing_pr_stack_and_integration_do_not_block_published_worktree(self):
        path, _ = self.f.add_clean_pushed_worktree("feature")
        unavailable = {
            "status": "unavailable", "verified": True,
            "stale": False, "repository": OWNER,
        }
        external = self.f.external(
            pr_status=unavailable,
            stack_status=unavailable,
            integration={"branch": "missing", "remote": "origin"},
        )
        plan = self.plan(external)
        worktree = find_worktree(plan, path, "eligible")
        self.assertIsNotNone(worktree)
        self.assertIn("verified-pushed", worktree["reasons"])
        branch = find_branch(plan, "feature", "excluded")
        for reason in (
            "pr-evidence-unavailable", "stack-evidence-unavailable",
            "integration-evidence-unavailable",
        ):
            self.assertIn(reason, branch["reasons"])
        result = self.apply(plan, lambda: self.f.external(**{
            key: external[key] for key in ("pr_status", "stack_status", "integration")
        }))
        self.assertEqual(result["actions"][0]["status"], "removed")
        self.assertFalse(path.exists())

    def test_missing_pr_evidence_does_not_block_exact_ancestry_worktree(self):
        path, _ = self.f.add_branch("merged")
        self.f.merge_main("merged")
        unavailable = {
            "status": "unavailable", "verified": True,
            "stale": False, "repository": OWNER,
        }
        plan = self.plan(self.f.external(pr_status=unavailable))
        worktree = find_worktree(plan, path, "eligible")
        self.assertIn("verified-merged", worktree["reasons"])
        branch = find_branch(plan, "merged", "excluded")
        self.assertIn("pr-evidence-unavailable", branch["reasons"])

    def test_git_argument_validation_blocks_option_injection(self):
        executor = cleanup.GitCleanupExecutor(self.f.work)
        with self.assertRaisesRegex(cleanup.EvidenceError, "branch name"):
            executor.delete_branch("--help")
        with self.assertRaisesRegex(cleanup.EvidenceError, "worktree path"):
            executor.remove_worktree("-rf")
        with self.assertRaisesRegex(cleanup.EvidenceError, "unsafe git option"):
            cleanup._run_git(self.f.work, "status", "--upload-pack=evil")
        with self.assertRaisesRegex(cleanup.EvidenceError, "git argument"):
            cleanup._run_git(self.f.work, "status", "bad\nargument")
        self.assertEqual(
            cleanup.collect_remote_heads(self.f.work, "--upload-pack=evil")["status"],
            "stale",
        )

    def test_cli_stale_evidence_prevents_batch_stale_reuse(self):
        first_path, _ = self.f.add_clean_pushed_worktree("first")
        second_path, _ = self.f.add_clean_pushed_worktree("second")
        evidence_file = self.f.base / "evidence.json"
        plan_file = self.f.base / "plan.json"
        evidence_file.write_text(json.dumps(self.f.external()), encoding="utf-8")
        plan_result = subprocess.run(
            [
                "python3", str(PLANNER_PATH), "plan",
                "--repo", str(self.f.work),
                "--external-evidence", str(evidence_file),
                "--output", str(plan_file),
                "--format", "json",
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(plan_result.returncode, 0, plan_result.stderr)
        plan = json.loads(plan_result.stdout)
        self.assertEqual(len(plan["worktrees"]["eligible"]), 2)
        apply_result = subprocess.run(
            [
                "python3", str(PLANNER_PATH), "apply",
                "--repo", str(self.f.work),
                "--plan", str(plan_file),
                "--external-evidence", str(evidence_file),
                "--confirm-plan", plan["plan_digest"],
                "--confirm-unused", str(first_path),
                "--confirm-unused", str(second_path),
                "--format", "json",
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(apply_result.returncode, 0, apply_result.stderr)
        result = json.loads(apply_result.stdout)
        self.assertEqual([action["status"] for action in result["actions"]], ["removed", "skipped"])
        self.assertEqual(result["actions"][1]["reason"], "stale-evidence-reused")
        self.assertFalse(first_path.exists())
        self.assertTrue(second_path.exists())

    def test_cli_rejects_missing_confirmation_without_mutation(self):
        path, _ = self.f.add_clean_pushed_worktree("feature")
        evidence_file = self.f.base / "evidence.json"
        plan_file = self.f.base / "plan.json"
        evidence_file.write_text(json.dumps(self.f.external()), encoding="utf-8")
        subprocess.run(
            [
                "python3", str(PLANNER_PATH), "plan",
                "--repo", str(self.f.work),
                "--external-evidence", str(evidence_file),
                "--output", str(plan_file),
                "--format", "json",
            ],
            capture_output=True, text=True, check=True,
        )
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
        apply_result = subprocess.run(
            [
                "python3", str(PLANNER_PATH), "apply",
                "--repo", str(self.f.work),
                "--plan", str(plan_file),
                "--external-evidence", str(evidence_file),
                "--confirm-plan", "wrong",
                "--confirm-unused", str(path),
            ],
            capture_output=True, text=True,
        )
        self.assertNotEqual(apply_result.returncode, 0)
        self.assertIn("exact plan digest", apply_result.stderr)
        self.assertTrue(path.exists())


class CleanupHelperTests(unittest.TestCase):
    def test_repository_and_freshness_validation_helpers(self):
        self.assertTrue(cleanup.is_full_sha("A" * 40))
        self.assertFalse(cleanup.is_full_sha("not-a-sha"))
        self.assertEqual(cleanup.parse_remote_repository("https://github.com/Owner/Repo.git"), "owner/repo")
        self.assertEqual(cleanup.parse_remote_repository("git@github.com:Owner/Repo.git"), "owner/repo")
        self.assertIsNone(cleanup.parse_remote_repository(None))
        self.assertIsNone(cleanup.parse_remote_repository("https://example.com/owner/repo"))
        self.assertIsNone(cleanup.parse_remote_repository("https://github.com/onlyowner"))
        self.assertEqual(cleanup.normalize_repository({"identity": "https://github.com/Owner/Repo.git"}), "owner/repo")
        self.assertEqual(cleanup.normalize_repository("github.com/Owner/Repo"), "owner/repo")
        self.assertIsNone(cleanup.normalize_repository(None))
        self.assertIsNone(cleanup._parse_iso_utc("bad-date"))
        self.assertIsNone(cleanup._parse_iso_utc("2027-01-01T00:00:00"))
        self.assertIsNone(cleanup._freshness_record({})["captured_at"])
        self.assertEqual(cleanup._freshness_record({"freshness": {"nonce": "short", "captured_at": "2027-01-01T00:00:00Z"}})["status"], "invalid")
        self.assertEqual(cleanup._freshness_record({"freshness": {"nonce": "fresh-nonce", "captured_at": "bad"}})["status"], "invalid")
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._validate_control_free([], "label")
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._validate_control_free("bad\x01value", "label")
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._validate_control_free("bad\tvalue", "label")
        self.assertEqual(cleanup._validate_control_free("ok\tvalue", "label", allow_tab=True), "ok\tvalue")
        for invalid in ("-branch", "/branch", "branch/", "branch.", "a..b", "a@{b", "a//b", "with space", "a.lock"):
            with self.subTest(branch=invalid):
                with self.assertRaises(cleanup.EvidenceError):
                    cleanup._validate_branch_name(invalid)
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._validate_remote_name(["--help"])
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._validate_worktree_path_operand("relative/path")
        absent_repo = self_absent_path()
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._run_git(absent_repo, "status")

    def test_path_and_file_helpers_reject_unsafe_inputs(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        root_file = root / "file.json"
        root_file.write_text("{}", encoding="utf-8")
        roots = [root]
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._confined_existing_path("", roots)
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._confined_existing_path(str(root_file), roots, expect_directory=True)
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._confined_existing_path(str(root), roots)
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._walk_confined_entries(root, ["..", "etc"])
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._walk_confined_entries(root, ["missing"])
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._safe_filename("bad name")
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._safe_filename("..")
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._write_new_confined_file(str(root_file / "nested.json"), roots, "{}")
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._write_new_confined_file(str(root / "bad name.json"), roots, "{}")
        with self.assertRaises((OSError, cleanup.EvidenceError)):
            cleanup._load_json_file(str(root / "missing.json"), roots)
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._load_json_file(str(root), roots)

    def test_porcelain_and_parsing_helpers(self):
        worktree_output = (
            "worktree /repo\0HEAD " + "a" * 40 + "\0branch refs/heads/main\0locked busy\0\0"
            "worktree /detached\0HEAD " + "b" * 40 + "\0detached\0bare\0prunable gone\0"
        )
        records = cleanup.parse_worktree_porcelain(worktree_output)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["lock_reason"], "busy")
        self.assertTrue(records[1]["detached"])
        self.assertTrue(records[1]["bare"])
        self.assertTrue(records[1]["prunable"])

        status = cleanup.parse_status_porcelain(
            b"R  new.txt\0old.txt\0UU conflict.txt\0?? new-untracked.txt\0!! ignored/\0 M unstaged.txt\0"
        )
        self.assertIn("new.txt", status["staged"])
        self.assertIn("conflict.txt", status["conflicted"])
        self.assertIn("new-untracked.txt", status["untracked"])
        self.assertIn("ignored/", status["ignored"])
        self.assertIn("unstaged.txt", status["unstaged"])
        with self.assertRaises(cleanup.EvidenceError):
            cleanup.parse_status_porcelain(b"bad")
        self.assertEqual(
            cleanup._parse_ls_files_verbose("h one\0S two\0s three\0H four\0"),
            (["one", "three"], ["three", "two"]),
        )
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._parse_ls_files_verbose("bad")
        self.assertEqual(
            cleanup._parse_sparse_entries("040000 abc 0\tdir/\x00100644 def 0\tfile\x00"),
            ["dir/"],
        )
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._parse_sparse_entries("malformed")
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._parse_remote_heads("malformed")
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._parse_remote_heads("a" * 40 + "\trefs/tags/v1")
        with self.assertRaises(cleanup.EvidenceError):
            cleanup._parse_remote_heads("a" * 40 + "\trefs/heads/main\n" + "b" * 40 + "\trefs/heads/main")
        self.assertIsNone(cleanup._parse_branch_line("\t\t\t\t\t"))
        parsed = cleanup._parse_branch_line(
            "feature\t" + "a" * 40 + "\trefs/remotes/origin/feature\torigin\trefs/remotes/origin/other\t[gone]"
        )
        self.assertEqual(parsed["upstream_ref"], "other")
        self.assertTrue(parsed["upstream_gone"])

    def test_normalization_error_paths(self):
        repo = "owner/repo"
        self.assertFalse(cleanup._normalize_pr_entry([])["raw_valid"])
        minimal = {
            "number": 1, "repository": repo, "base_repository": repo,
            "head_repository": repo, "head_ref": "f", "base_ref": "main",
            "head_sha": "a" * 40, "state": "open", "merged": False,
            "verified": True, "stale": False,
        }
        broken = dict(minimal)
        broken.update({
            "repository": "bad", "base_repository": None, "head_repository": None,
            "head_ref": None, "base_ref": None, "head_sha": "bad",
            "verified": False, "stale": True, "contradictory": True,
            "state": "bogus", "merged": "not-bool",
        })
        self.assertIn("pr-evidence-unverified", cleanup._normalize_pr_entry(broken)["errors"])
        merged_broken = dict(minimal)
        merged_broken.update({"state": "merged", "merged": True, "merge_commit_sha": None})
        self.assertIn("pr-merge-commit-invalid", cleanup._normalize_pr_entry(merged_broken)["errors"])
        closed_merged = dict(minimal)
        closed_merged.update({"state": "closed", "merged": True, "merge_commit_sha": "b" * 40})
        self.assertTrue(cleanup._normalize_pr_entry(closed_merged)["is_merged"])
        closed_merged_raw = dict(closed_merged)
        closed_merged_raw.update({"merged": None, "merged_at": "2027-01-01T00:00:00Z"})
        self.assertTrue(cleanup._normalize_pr_entry(closed_merged_raw)["is_merged"])

        self.assertFalse(cleanup._normalize_stack_entry([])["active"])
        bad_stack = cleanup._normalize_stack_entry({
            "repository": None, "verified": False, "stale": True,
            "contradictory": True, "active": "yes", "branches": [{"branch": "a"}, {"name": "b"}, "c", None],
        })
        for error in (
            "stack-repository-identity-invalid", "stack-evidence-unverified",
            "stack-evidence-stale", "stack-evidence-contradictory",
            "stack-active-status-invalid", "stack-branches-invalid",
        ):
            self.assertIn(error, bad_stack["errors"])
        self.assertEqual(bad_stack["branches"], ["a", "b", "c"])

        for raw, expected in (
            (None, "unavailable"), ({}, "unavailable"),
            ({"status": "unavailable"}, "unavailable"),
            ({"status": "available", "verified": False}, "unavailable"),
            ({"status": "available", "verified": True, "repository": "other/repo"}, "contradiction"),
            ({"status": "available", "verified": True, "repository": repo}, "available"),
        ):
            self.assertEqual(cleanup._status_block(raw, "pr", repo)["status"], expected)
        self.assertEqual(cleanup._remote_identity(None, None)[1], "unavailable")
        self.assertEqual(cleanup._remote_identity({"repository": "bad"}, None)[1], "unavailable")
        verified_remote = {"repository": repo, "verified": True, "stale": False}
        self.assertIsNone(cleanup._remote_identity(verified_remote, "git@github.com:owner/repo.git")[1])
        self.assertEqual(cleanup._remote_identity(verified_remote, "git@github.com:other/repo.git")[1], "unavailable")
        patterns, valid = cleanup._policy_patterns({"protected_branches": "bad"}, ["main"])
        self.assertFalse(valid)
        self.assertEqual(patterns, ["main"])
        self.assertEqual(cleanup._in_use_evidence({"in_use_worktrees": "bad"}, "in_use_worktrees"), ([], False))
        self.assertEqual(cleanup._prune_evidence({"prune": {"worktree_metadata": "bad"}}), {"worktree_metadata": [], "remote_tracking_refs": []})

    def test_evidence_error_paths_and_merged_commit_unavailable(self):
        fixture = GitFixture(self)
        _path, tip = fixture.add_branch("feature")
        fixture.advance_main("squash.txt", "squash\n")
        unknown_commit = "b" * 40
        pr = fixture.pr(
            number=3, head_ref="feature", head_sha=tip,
            state="closed", merged=True, merge_commit_sha=unknown_commit,
        )
        plan = cleanup.plan_repository(fixture.work, fixture.external(prs=[pr]))
        branch = find_branch(plan, "feature", "excluded")
        self.assertIn("merge-commit-unavailable", branch["reasons"])

        fixture.git("remote", "add", "broken", str(fixture.base / "does-not-exist.git"), cwd=fixture.work)
        external = fixture.external(integration={"branch": "missing", "remote": "origin"})
        plan = cleanup.plan_repository(fixture.work, external)
        self.assertIn(
            "integration-evidence-unavailable",
            find_branch(plan, "feature", "excluded")["reasons"],
        )

        for key in ("prs", "stacks"):
            broken_external = fixture.external()
            broken_external[key] = "bad"
            plan = cleanup.plan_repository(fixture.work, broken_external)
            self.assertIn(plan["evidence"]["pr"]["status"], ("available", "unavailable"))
        bad_plan_external = fixture.external()
        bad_plan_external["freshness"] = "bad"
        plan = cleanup.plan_repository(fixture.work, bad_plan_external)
        self.assertIn("evidence-freshness-invalid", plan["evidence"]["worktree_block_reasons"])

    def test_apply_error_paths_and_cli_formatting(self):
        fixture = GitFixture(self)
        path, _ = fixture.add_clean_pushed_worktree("feature")
        plan = cleanup.plan_repository(fixture.work, fixture.external())
        with self.assertRaisesRegex(cleanup.EvidenceError, "exactly match"):
            cleanup.apply_plan(
                plan, confirm_plan=plan["plan_digest"],
                confirm_unused=[str(path), str(fixture.base / "extra")],
                repo_path=fixture.work,
                external_loader=lambda: fixture.external(),
            )
        with self.assertRaisesRegex(cleanup.EvidenceError, "invalid plan"):
            cleanup.apply_plan([], confirm_plan="x", confirm_unused=[], repo_path=fixture.work,
                               external_loader=lambda: fixture.external())

        def broken_loader():
            raise OSError("unavailable")

        result = cleanup.apply_plan(
            plan, confirm_plan=plan["plan_digest"], confirm_unused=[str(path)],
            repo_path=fixture.work, external_loader=broken_loader,
        )
        self.assertEqual(result["actions"][0]["reason"], "evidence-unavailable")
        self.assertIn("skipped", cleanup.format_apply_result(result))

        future = fixture.freshness(
            captured_at=(
                datetime.datetime.now(datetime.timezone.utc)
                + datetime.timedelta(minutes=10)
            ).isoformat().replace("+00:00", "Z"),
            nonce="future-nonce-123",
        )
        result = cleanup.apply_plan(
            plan, confirm_plan=plan["plan_digest"], confirm_unused=[str(path)],
            repo_path=fixture.work, external_loader=lambda: fixture.external(freshness=future),
        )
        self.assertEqual(result["actions"][0]["reason"], "evidence-from-future")

        schema = subprocess.run(
            ["python3", str(PLANNER_PATH), "evidence-schema", "--format", "text"],
            capture_output=True, text=True,
        )
        self.assertEqual(schema.returncode, 0, schema.stderr)
        self.assertIn("freshness", schema.stdout)
        text_plan = cleanup.format_plan(cleanup.plan_repository(fixture.work, fixture.external()))
        self.assertIn("Worktree removal plan", text_plan)

        evidence_file = fixture.base / "evidence.json"
        evidence_file.write_text(json.dumps(fixture.external()), encoding="utf-8")
        bad_cli = subprocess.run(
            ["python3", str(PLANNER_PATH), "plan", "--repo", str(fixture.work),
             "--external-evidence", str(evidence_file), "--output", str(fixture.base / "plan.json"),
             "--format", "bogus"],
            capture_output=True, text=True,
        )
        self.assertNotEqual(bad_cli.returncode, 0)
        bad_plan_file = fixture.base / "bad-plan.json"
        bad_plan_file.write_text("not-json", encoding="utf-8")
        bad_apply = subprocess.run(
            ["python3", str(PLANNER_PATH), "apply", "--repo", str(fixture.work),
             "--plan", str(bad_plan_file), "--external-evidence", str(evidence_file),
             "--confirm-plan", "x"],
            capture_output=True, text=True,
        )
        self.assertNotEqual(bad_apply.returncode, 0)


def self_absent_path():
    return str(Path(tempfile.gettempdir()) / "definitely-missing-cleanup-repo")


if __name__ == "__main__":
    unittest.main()
