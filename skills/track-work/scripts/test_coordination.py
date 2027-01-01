"""Offline behavioral tests for optional coordination repository integration."""
import copy
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import track_work as cli  # noqa: E402
from test_track_work import (  # noqa: E402
    FakeClient, make_issue, make_project, test_env,
)
from track_work_coordination import (  # noqa: E402
    parse_coordination, parse_coordination_plan, render_coordination,
)
from track_work_core import RepositoryGuard, TrackWorkError, resolve_config  # noqa: E402
from track_work_github import GhClient  # noqa: E402

NOW = datetime(2027, 1, 2, tzinfo=timezone.utc)
COORD_REPO = "acme/coordination"
COORD_REPO_ID = f"repo-{COORD_REPO}"


class CoordinationClient(FakeClient):
    """Fake GitHub adapter with private coordination repositories and faults."""

    def __init__(self, project, issues, repositories=None, repo_labels=None):
        super().__init__(project, issues, repo_labels=repo_labels)
        self.repositories = {
            COORD_REPO: {
                "id": COORD_REPO_ID, "nameWithOwner": COORD_REPO,
                "isPrivate": True, "viewerPermission": "WRITE",
            },
        }
        if repositories:
            self.repositories.update(copy.deepcopy(repositories))
        self.repository_calls = []
        self.repository_responses = []
        self.list_repo_issues_calls = []
        self.list_repo_issues_hook = None
        self.create_issue_calls = []
        self.create_issue_hook = None
        self.create_issue_pre_hook = None
        self.fail_create_ambiguous_once = False
        self.fail_create_ambiguous_before_add_once = False
        self.fail_create_permission = False
        self.fail_update_repos = set()
        self.fail_label_repos = set()
        self.fail_ensure_label_repos = set()
        self.fail_list_repo = None
        self._next_number = max(
            [issue.number for issue in issues] + [100]
        ) + 1

    def get_repository(self, repo):
        self.repository_calls.append(repo)
        if self.repository_responses:
            response = self.repository_responses.pop(0)
            if response is not None:
                return copy.deepcopy(response)
        if repo not in self.repositories:
            raise TrackWorkError("repo_not_found", f"Repository not found: {repo}", 2)
        return copy.deepcopy(self.repositories[repo])

    def list_repo_issues(self, repo, expected_repository_id=None):
        self.list_repo_issues_calls.append(repo)
        if self.fail_list_repo is not None and repo in self.fail_list_repo:
            raise TrackWorkError("api_error", "simulated repository issue list failure", 4)
        if repo not in self.repositories:
            raise TrackWorkError("repo_not_found", f"Repository not found: {repo}", 2)
        issues = [
            copy.deepcopy(issue) for issue in self.issues.values()
            if issue.repo == repo
        ]
        if self.list_repo_issues_hook is not None:
            issues = self.list_repo_issues_hook(
                self, len(self.list_repo_issues_calls), issues
            )
        return issues

    def ensure_label(self, repo, name, create, repository_guard=None):
        if repo in self.fail_ensure_label_repos:
            raise TrackWorkError("permission_denied", "label write denied", 3)
        return super().ensure_label(repo, name, create)

    def create_issue(self, repo, title, body, label_ids=None,
                     repository_guard=None):
        self.create_issue_calls.append((repo, title, body, list(label_ids or [])))
        if self.create_issue_pre_hook is not None:
            self.create_issue_pre_hook(self)
        if self.fail_create_ambiguous_before_add_once:
            self.fail_create_ambiguous_before_add_once = False
            raise TrackWorkError("api_error", "ambiguous pre-create failure", 4)
        if self.fail_create_permission:
            raise TrackWorkError("permission_denied", "issue creation denied", 3)
        repository = self.repositories.get(repo)
        if repository is None:
            raise TrackWorkError("repo_not_found", f"Repository not found: {repo}", 2)
        number = self._next_number
        self._next_number += 1
        labels = [
            str(label_id).split(":", 2)[-1] for label_id in (label_ids or [])
        ]
        issue = make_issue(
            repo, number, body=body, labels=labels,
            repo_private=bool(repository.get("isPrivate")),
        )
        issue.title = title
        self.issues[issue.ref] = issue
        if self.create_issue_hook is not None:
            self.create_issue_hook(self, issue)
        if self.fail_create_ambiguous_once:
            self.fail_create_ambiguous_once = False
            raise TrackWorkError("api_error", "ambiguous issue creation response", 4)
        return copy.deepcopy(issue)

    def update_issue_body(self, issue_id, body, repository_guard=None):
        issue = self._issue_by_id(issue_id)
        if issue.repo in self.fail_update_repos:
            raise TrackWorkError("permission_denied", "issue body write denied", 3)
        super().update_issue_body(issue_id, body)

    def add_issue_labels(self, issue_id, label_ids, repository_guard=None):
        issue = self._issue_by_id(issue_id)
        if issue.repo in self.fail_label_repos:
            raise TrackWorkError("permission_denied", "issue label write denied", 3)
        super().add_issue_labels(issue_id, label_ids)


def coordinate_args(repo=COORD_REPO, **overrides):
    values = {
        "coordination_repository": repo,
        "coordination_label": None,
    }
    values.update(overrides)
    return values


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def coordination_body(initiative, next_action="Implement shared change",
                      repo_private=True, number=50):
    return render_coordination(initiative, {
        "status": "In progress",
        "next_action": next_action,
        "waiting_on": "Agent",
        "sources": ["acme/app#1"],
        "decisions": None,
        "blockers": None,
        "discussion": None,
    }, "2027-01-01T00:00:00Z") + "\n"


class CoordinationConfigTests(unittest.TestCase):
    def test_coordination_config_precedence_merge_and_neutral_values(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = root / "repo"
            (repo / ".git").mkdir(parents=True)
            xdg = root / "xdg"
            write_json(xdg / "track-work" / "config.json", {
                "version": 1,
                "project_url": "https://github.com/users/owner/projects/7",
                "coordination": {
                    "repository": "acme/first-coordination",
                    "label": "initiative-board",
                },
            })
            env = test_env(root)
            env["XDG_CONFIG_HOME"] = str(xdg)
            args = {"config": None}
            config = resolve_config(args, cwd=repo, env=env)
            self.assertEqual(config.coordination_repository, "acme/first-coordination")
            self.assertEqual(config.coordination_label, "initiative-board")
            write_json(repo / ".github" / "track-work.json", {
                "version": 1,
                "project_url": "https://github.com/users/owner/projects/7",
                "coordination": {"label": "second-board"},
            })
            config = resolve_config(args, cwd=repo, env=env)
            self.assertEqual(config.coordination_repository, "acme/first-coordination")
            self.assertEqual(config.coordination_label, "second-board")
            env["TRACK_WORK_COORDINATION_REPOSITORY"] = "org/second-coordination"
            config = resolve_config(args, cwd=repo, env=env)
            self.assertEqual(config.coordination_repository, "org/second-coordination")
            config = resolve_config(
                {"config": None, "coordination_repository": "person/third-coordination",
                 "coordination_label": "cli-board"},
                cwd=repo, env=env,
            )
            self.assertEqual(config.coordination_repository, "person/third-coordination")
            self.assertEqual(config.coordination_label, "cli-board")

    def test_legacy_configuration_remains_valid_and_disabled_without_coordination(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            legacy = root / "legacy.json"
            write_json(legacy, {
                "owner": "owner", "project": "Tracker",
                "tracking_label": "legacy-tracked",
            })
            config = resolve_config(
                {"config": str(legacy)}, cwd=root, env=test_env(root)
            )
            self.assertEqual(config.tracking_label, "legacy-tracked")
            self.assertIsNone(config.coordination_repository)
            self.assertIsNone(config.coordination_label)

    def test_coordination_config_rejects_invalid_values(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"coordination": "acme/coord"},
                {"coordination": {"repository": "not-a-repo"}},
                {"coordination": {"repository": "acme/coord", "unknown": True}},
                {"coordination": {"label": "orphan-label"}},
                {"coordination": {"repository": "acme/coord", "label": "bad\nlabel"}},
                {"coordination": {"repository": "acme/coord", "token": "x"}},
            ]
            for index, coordination in enumerate(cases):
                path = root / f"bad-{index}.json"
                write_json(path, {
                    "version": 1,
                    "project_url": "https://github.com/users/owner/projects/7",
                    **coordination,
                })
                with self.subTest(index=index):
                    with self.assertRaises(TrackWorkError) as ctx:
                        resolve_config(
                            {"config": str(path)}, cwd=root, env=test_env(root)
                        )
                    self.assertEqual(ctx.exception.kind, "config_invalid")

    def test_setup_preserves_coordination_and_does_not_require_it(self):
        project = make_project()
        for with_coordination in (False, True):
            with self.subTest(with_coordination=with_coordination):
                client = CoordinationClient(project, [])
                with tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    env = test_env(root)
                    args = [
                        "setup", "--project-url", project.url,
                        "--non-interactive", "--save",
                    ]
                    if with_coordination:
                        args += [
                            "--coordination-repository", "acme/coord",
                            "--coordination-label", "coordination",
                        ]
                    report = cli.run(
                        args, client=client, cwd=root, env=env, interactive=False
                    )
                    self.assertTrue(report["saved"])
                    saved = json.loads(
                        (Path(env["XDG_CONFIG_HOME"]) / "track-work" / "config.json")
                        .read_text(encoding="utf-8")
                    )
                    if with_coordination:
                        self.assertEqual(saved["coordination"], {
                            "repository": "acme/coord", "label": "coordination",
                        })
                        self.assertEqual(
                            report["configuration"]["coordination"],
                            {"repository": "acme/coord", "label": "coordination"},
                        )
                    else:
                        self.assertNotIn("coordination", saved)
                    self.assertEqual(client.repository_calls, [])
                    self.assertEqual(client.create_issue_calls, [])


class CoordinationDisabledModeTests(unittest.TestCase):
    def test_normal_update_does_not_call_coordination_even_when_configured(self):
        issue = make_issue("acme/app", 1)
        project = make_project()
        client = CoordinationClient(project, [issue])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            base_args = [
                "update", "--issue", "acme/app#1",
                "--status", "In progress", "--next-action", "Act",
            ]
            without = cli.run(
                base_args + ["--owner", "owner", "--project", "Tracker"],
                client=client, cwd=root, env=test_env(root), now=NOW,
            )
            self.assertNotIn("coordination", without)
            self.assertEqual(client.repository_calls, [])
            self.assertEqual(client.list_repo_issues_calls, [])
            configured = cli.run(
                base_args + [
                    "--owner", "owner", "--project", "Tracker",
                    "--coordination-repository", COORD_REPO,
                ],
                client=client, cwd=root, env=test_env(root), now=NOW,
            )
            self.assertNotIn("coordination", configured)
            self.assertEqual(client.repository_calls, [])
            self.assertEqual(client.list_repo_issues_calls, [])
            self.assertEqual(client.create_issue_calls, [])


class CoordinationBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.project = make_project()
        self.issues = [make_issue("acme/app", 1)]
        self.client = CoordinationClient(self.project, self.issues)

    def run_coordinate(self, extra, root=None, env=None, client=None, now=NOW):
        temp = None
        if root is None:
            temp = tempfile.TemporaryDirectory()
            self.addCleanup(temp.cleanup)
            root = Path(temp.name)
        if env is None:
            env = test_env(root)
        return cli.run(
            ["coordinate", "--coordination-repository", COORD_REPO] + extra,
            client=client or self.client, cwd=root, env=env, now=now,
        )

    def create_args(self):
        return [
            "--initiative", "initiative-1",
            "--coordination-status", "In progress",
            "--coordination-next-action", "Implement shared change",
            "--coordination-waiting-on", "Agent",
            "--coordination-source", "acme/app#1",
            "--coordination-decisions", "Keep source issues canonical",
            "--coordination-blockers", "None yet",
        ]

    def test_create_is_idempotent_and_keeps_single_managed_section(self):
        created = self.run_coordinate(self.create_args())
        self.assertTrue(created["ok"])
        outcome = created["coordination"]
        self.assertEqual(outcome["action"], "created")
        self.assertEqual(outcome["sync_status"], "synced")
        self.assertEqual(len(self.client.issues), 2)
        created_issue = self.client.issues[f"{COORD_REPO}#101"]
        self.assertIn("Initiative ID:** initiative-1", created_issue.body)
        self.assertIn("Source issues and PRs:** acme/app#1", created_issue.body)
        self.assertEqual(created_issue.body.count("track-work:coordination:start"), 1)
        body_after_create = created_issue.body
        writes = len(self.client.body_calls)
        second = self.run_coordinate(self.create_args(), now=NOW)
        self.assertEqual(second["coordination"]["action"], "unchanged")
        self.assertEqual(second["coordination"]["sync_status"], "unchanged")
        self.assertEqual(len(self.client.issues), 2)
        self.assertEqual(len(self.client.body_calls), writes)
        self.assertEqual(len(self.client.create_issue_calls), 1)
        self.assertEqual(self.client.issues[f"{COORD_REPO}#101"].body, body_after_create)

    def test_adoption_and_updates_preserve_human_content_and_verify_readback(self):
        adopted = make_issue(
            COORD_REPO, 7, body="Owner notes before agent section.\n",
            repo_private=True,
        )
        self.client.issues[adopted.ref] = adopted
        args = [
            "--coordination-issue", f"{COORD_REPO}#7",
            "--initiative", "initiative-adopt",
            "--coordination-status", "In progress",
            "--coordination-next-action", "Adopt issue",
            "--coordination-waiting-on", "Peter",
            "--coordination-source", "acme/app#1",
        ]
        first = self.run_coordinate(args)
        self.assertEqual(first["coordination"]["action"], "adopted")
        body = self.client.issues[adopted.ref].body
        self.assertTrue(body.startswith("Owner notes before agent section.\n\n"))
        self.assertIn("Initiative ID:** initiative-adopt", body)
        update = [
            "--coordination-issue", f"{COORD_REPO}#7",
            "--coordination-next-action", "Verify outcome",
            "--coordination-blockers", "",
        ]
        second = self.run_coordinate(update)
        self.assertEqual(second["coordination"]["action"], "updated")
        self.assertIn("Next action:** Verify outcome", self.client.issues[adopted.ref].body)
        self.assertTrue(
            self.client.issues[adopted.ref].body.startswith(
                "Owner notes before agent section.\n\n"
            )
        )
        writes = len(self.client.body_calls)
        third = self.run_coordinate(update)
        self.assertEqual(third["coordination"]["action"], "unchanged")
        self.assertEqual(len(self.client.body_calls), writes)
        conflict = self.run_coordinate([
            "--coordination-issue", f"{COORD_REPO}#7",
            "--initiative", "different-initiative",
            "--coordination-status", "Blocked",
        ])
        self.assertFalse(conflict["ok"])
        self.assertEqual(
            conflict["coordination"]["errors"][0]["kind"], "coordination_conflict"
        )

    def test_duplicate_prevention_and_explicit_adoption_conflict(self):
        args = self.create_args()
        self.run_coordinate(args)
        duplicate = make_issue(
            COORD_REPO, 55,
            body="<!-- track-work:coordination:start -->\n"
                 "## Agent-managed coordination\n\n"
                 "- **Initiative ID:** initiative-1\n"
                 "<!-- track-work:coordination:end -->\n",
            repo_private=True,
        )
        self.client.issues[duplicate.ref] = duplicate
        result = self.run_coordinate(args)
        self.assertFalse(result["ok"])
        self.assertEqual(
            result["coordination"]["errors"][0]["kind"], "duplicate_coordination"
        )
        writes = len(self.client.body_calls)
        self.assertEqual(writes, 0)
        extra = make_issue(
            COORD_REPO, 56, body="Human content\n", repo_private=True
        )
        self.client.issues[extra.ref] = extra
        adoption = self.run_coordinate([
            "--coordination-issue", f"{COORD_REPO}#56",
            "--initiative", "initiative-1",
            "--coordination-status", "In progress",
            "--coordination-next-action", "Adopt duplicate",
            "--coordination-waiting-on", "Agent",
            "--coordination-source", "acme/app#1",
        ])
        self.assertFalse(adoption["ok"])
        self.assertEqual(
            adoption["coordination"]["errors"][0]["kind"], "duplicate_coordination"
        )

    def test_ambiguous_create_recovers_by_readback_without_duplicates(self):
        self.client.fail_create_ambiguous_once = True
        result = self.run_coordinate(self.create_args())
        self.assertTrue(result["ok"])
        self.assertEqual(result["coordination"]["action"], "created")
        self.assertEqual(len(self.client.create_issue_calls), 1)
        self.assertEqual(len([
            issue for issue in self.client.issues.values()
            if issue.repo == COORD_REPO
        ]), 1)
        retry = self.run_coordinate(self.create_args())
        self.assertTrue(retry["ok"])
        self.assertEqual(retry["coordination"]["action"], "unchanged")
        self.assertEqual(len(self.client.create_issue_calls), 1)

    def test_privacy_visibility_and_permission_fail_closed(self):
        for repository_info in (
            {"id": COORD_REPO_ID, "nameWithOwner": COORD_REPO, "isPrivate": False,
             "viewerPermission": "WRITE"},
            {"id": COORD_REPO_ID, "nameWithOwner": COORD_REPO,
             "viewerPermission": "WRITE"},
        ):
            client = CoordinationClient(self.project, self.issues, {
                COORD_REPO: repository_info,
            })
            result = self.run_coordinate(self.create_args(), client=client)
            self.assertFalse(result["ok"])
            self.assertEqual(
                result["coordination"]["errors"][0]["kind"], "privacy_violation"
            )
            self.assertEqual(client.create_issue_calls, [])
        read_only = CoordinationClient(self.project, self.issues, {
            COORD_REPO: {
                "id": COORD_REPO_ID, "nameWithOwner": COORD_REPO,
                "isPrivate": True, "viewerPermission": "READ",
            },
        })
        denied = self.run_coordinate(self.create_args(), client=read_only)
        self.assertFalse(denied["ok"])
        self.assertEqual(
            denied["coordination"]["errors"][0]["kind"], "permission_denied"
        )
        planned = self.run_coordinate(
            ["--dry-run"] + self.create_args(), client=read_only
        )
        self.assertTrue(planned["ok"])
        self.assertEqual(planned["coordination"]["action"], "would_create")
        self.assertEqual(read_only.create_issue_calls, [])
        wrong_repo = self.run_coordinate([
            "--coordination-issue", "acme/app#1",
            "--initiative", "initiative-1",
            "--coordination-status", "In progress",
            "--coordination-next-action", "Act",
            "--coordination-waiting-on", "Agent",
            "--coordination-source", "acme/app#1",
        ])
        self.assertFalse(wrong_repo["ok"])
        self.assertEqual(
            wrong_repo["coordination"]["errors"][0]["kind"], "validation_error"
        )

    def test_validation_malformed_markers_and_private_source_publication(self):
        for bad in (
            {"initiative": "bad id"},
            {"initiative": "init", "sources": []},
            {"initiative": "init", "sources": ["#1"]},
            {"initiative": "init", "discussion": "not-a-url"},
            {"initiative": "init", "status": "line\nbreak"},
            {"initiative": "init", "unknown": "x"},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(TrackWorkError):
                    parse_coordination_plan(bad)
        malformed = make_issue(
            COORD_REPO, 9,
            body="<!-- track-work:coordination:start -->\n"
                 "<!-- track-work:coordination:start -->\n"
                 "<!-- track-work:coordination:end -->\n",
            repo_private=True,
        )
        self.client.issues[malformed.ref] = malformed
        result = self.run_coordinate(self.create_args())
        self.assertFalse(result["ok"])
        self.assertEqual(
            result["coordination"]["errors"][0]["kind"], "coordination_malformed"
        )
        self.assertEqual(self.client.create_issue_calls, [])
        # Private coordination references must not leak into public source handovers.
        public_client = CoordinationClient(
            self.project, [make_issue("acme/app", 2)]
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaises(TrackWorkError) as ctx:
                cli.run([
                    "update", "--owner", "owner", "--project", "Tracker",
                    "--issue", "acme/app#2", "--status", "In progress",
                    "--next-action", f"See {COORD_REPO}#1",
                    "--coordination-repository", COORD_REPO,
                ], client=public_client, cwd=root, env=test_env(root), now=NOW)
            self.assertEqual(ctx.exception.kind, "privacy_violation")
            self.assertEqual(
                public_client.body_calls, []
            )

    def test_concurrent_edit_fails_closed_without_overwrite(self):
        adopted = make_issue(
            COORD_REPO, 8,
            body="Human content\n\n"
                 "<!-- track-work:coordination:start -->\n"
                 "## Agent-managed coordination\n\n"
                 "- **Initiative ID:** initiative-race\n"
                 "- **Status:** In progress\n"
                 "- **Next action:** Old action\n"
                 "- **Waiting on:** Agent\n"
                 "- **Source issues and PRs:** acme/app#1\n"
                 "- **Decisions:** None recorded\n"
                 "- **Blockers:** None recorded\n"
                 "- **Discussion:** Not recorded\n"
                 "- **Last meaningful update:** 2027-01-01T00:00:00Z\n"
                 "<!-- track-work:coordination:end -->\n",
            repo_private=True,
        )
        self.client.issues[adopted.ref] = adopted

        def mutate(_client):
            current = self.client.issues[adopted.ref]
            current.body = current.body + "\nConcurrent human edit\n"

        self.client.get_issue_hook_at = 2
        self.client.get_issue_hook_at_hook = mutate
        result = self.run_coordinate([
            "--coordination-issue", f"{COORD_REPO}#8",
            "--coordination-next-action", "New action",
        ])
        self.assertFalse(result["ok"])
        self.assertEqual(
            result["coordination"]["errors"][0]["kind"], "concurrent_edit"
        )
        self.assertEqual(self.client.body_calls, [])
        self.assertIn("Concurrent human edit", self.client.issues[adopted.ref].body)

    def test_partial_failure_and_retry_source_updates_remain_truthful(self):
        source = make_issue("acme/app", 3)
        project = make_project()
        client = CoordinationClient(project, [source])
        client.fail_update_repos.add(COORD_REPO)
        created = make_issue(
            COORD_REPO, 12, body="Human text\n", repo_private=True
        )
        client.issues[created.ref] = created
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            plan_path = root / "plan.json"
            write_json(plan_path, {
                "items": [{
                    "issue": "acme/app#3",
                    "status": "In progress",
                    "next_action": "Implement scope",
                    "waiting_on": "Agent",
                }],
                "coordination": {
                    "initiative": "initiative-3",
                    "issue": f"{COORD_REPO}#12",
                    "status": "In progress",
                    "next_action": "Track implementation",
                    "waiting_on": "Agent",
                    "sources": ["acme/app#3"],
                },
            })
            env = test_env(root)
            report = cli.run([
                "reconcile", "--owner", "owner", "--project", "Tracker",
                "--input", str(plan_path),
                "--coordination-repository", COORD_REPO,
            ], client=client, cwd=root, env=env, now=NOW)
            self.assertFalse(report["ok"])
            self.assertTrue(report["partial"])
            self.assertEqual(report["results"][0]["sync_status"], "synced")
            self.assertEqual(
                report["results"][0]["project"]["action"], "added"
            )
            self.assertIn(
                "**Status:** In progress",
                client.issues["acme/app#3"].body,
            )
            self.assertEqual(report["coordination"]["sync_status"], "failed")
            self.assertEqual(
                report["coordination"]["errors"][0]["kind"], "permission_denied"
            )
            self.assertNotIn("acme/coordination", client.issues["acme/app#3"].body)
            writes = len(client.body_calls)
            client.fail_update_repos.clear()
            retried = cli.run([
                "reconcile", "--owner", "owner", "--project", "Tracker",
                "--input", str(plan_path),
                "--coordination-repository", COORD_REPO,
            ], client=client, cwd=root, env=env, now=NOW)
            self.assertTrue(retried["ok"])
            self.assertEqual(retried["results"][0]["sync_status"], "unchanged")
            self.assertEqual(retried["coordination"]["action"], "adopted")
            self.assertEqual(len(client.body_calls), writes + 1)
            third = cli.run([
                "reconcile", "--owner", "owner", "--project", "Tracker",
                "--input", str(plan_path),
                "--coordination-repository", COORD_REPO,
            ], client=client, cwd=root, env=env, now=NOW)
            self.assertTrue(third["ok"])
            self.assertEqual(third["coordination"]["action"], "unchanged")
            self.assertEqual(len(client.body_calls), writes + 1)

    def test_label_failure_is_partial_and_retry_converges(self):
        client = CoordinationClient(self.project, self.issues)
        existing = make_issue(
            COORD_REPO, 13, body="Human text\n", repo_private=True
        )
        client.issues[existing.ref] = existing
        client.fail_label_repos.add(COORD_REPO)
        args = [
            "--coordination-issue", f"{COORD_REPO}#13",
            "--initiative", "initiative-label",
            "--coordination-status", "In progress",
            "--coordination-next-action", "Track work",
            "--coordination-waiting-on", "Agent",
            "--coordination-source", "acme/app#1",
            "--coordination-label", "coordination",
        ]
        result = self.run_coordinate(args, client=client)
        self.assertFalse(result["ok"])
        self.assertEqual(result["coordination"]["sync_status"], "partial")
        self.assertEqual(
            result["coordination"]["errors"][0]["stage"], "coordination_label"
        )
        self.assertIn("Initiative ID:** initiative-label", existing.body)
        client.fail_label_repos.clear()
        retry = self.run_coordinate(args, client=client)
        self.assertTrue(retry["ok"])
        self.assertEqual(retry["coordination"]["action"], "updated")
        issue = client.issues[existing.ref]
        self.assertIn("coordination", issue.labels)
        writes = len(client.body_calls)
        third = self.run_coordinate(args, client=client)
        self.assertTrue(third["ok"])
        self.assertEqual(third["coordination"]["action"], "unchanged")
        self.assertEqual(len(client.body_calls), writes)

    def test_mutation_revalidation_blocks_changed_repository_evidence(self):
        private_write = {
            "id": COORD_REPO_ID, "nameWithOwner": COORD_REPO,
            "isPrivate": True, "viewerPermission": "WRITE",
        }
        for changed, expected_kind in (
            ({**private_write, "isPrivate": False}, "privacy_violation"),
            ({**private_write, "nameWithOwner": "acme/other"}, "validation_error"),
            ({**private_write, "viewerPermission": "READ"}, "permission_denied"),
            ({"id": COORD_REPO_ID, "nameWithOwner": COORD_REPO,
              "isPrivate": True}, "permission_denied"),
        ):
            with self.subTest(expected_kind=expected_kind, changed=changed):
                client = CoordinationClient(self.project, self.issues)
                client.repository_responses = [private_write, changed]
                result = self.run_coordinate(self.create_args(), client=client)
                self.assertFalse(result["ok"])
                self.assertEqual(
                    result["coordination"]["errors"][0]["kind"], expected_kind
                )
                self.assertEqual(client.create_issue_calls, [])
        # Revalidate before label creation and before body mutation as well.
        label_client = CoordinationClient(self.project, self.issues)
        label_client.repository_responses = [private_write, {
            **private_write, "viewerPermission": "READ",
        }]
        label_result = self.run_coordinate(
            self.create_args() + ["--coordination-label", "coordination"],
            client=label_client,
        )
        self.assertFalse(label_result["ok"])
        self.assertEqual(
            label_result["coordination"]["errors"][0]["kind"], "permission_denied"
        )
        self.assertEqual(label_client.ensure_label_calls, [])
        self.assertEqual(label_client.create_issue_calls, [])
        existing = make_issue(
            COORD_REPO, 14,
            body="Human content\n\n" + coordination_body("initiative-existing"),
            repo_private=True,
        )
        update_client = CoordinationClient(self.project, self.issues)
        update_client.issues[existing.ref] = existing
        update_client.repository_responses = [private_write, {
            **private_write, "isPrivate": False,
        }]
        update_result = self.run_coordinate([
            "--coordination-issue", f"{COORD_REPO}#14",
            "--coordination-next-action", "Changed action",
        ], client=update_client)
        self.assertFalse(update_result["ok"])
        self.assertEqual(
            update_result["coordination"]["errors"][0]["kind"], "privacy_violation"
        )
        self.assertEqual(update_client.body_calls, [])
        # Revalidate immediately before adding a label after creation succeeds.
        label_add_client = CoordinationClient(self.project, self.issues)
        label_add_client.repository_responses = [
            private_write, private_write, private_write,
            {**private_write, "viewerPermission": "READ"},
        ]
        partial = self.run_coordinate(
            self.create_args() + ["--coordination-label", "coordination"],
            client=label_add_client,
        )
        self.assertFalse(partial["ok"])
        outcome = partial["coordination"]
        self.assertEqual(outcome["action"], "created")
        self.assertEqual(outcome["sync_status"], "partial")
        self.assertEqual(outcome["issue"], f"{COORD_REPO}#101")
        self.assertEqual(outcome["errors"][0]["stage"], "coordination_label")
        self.assertEqual(outcome["errors"][0]["kind"], "permission_denied")
        self.assertEqual(label_add_client.label_add_calls, [])
        self.assertIn(
            "Initiative ID:** initiative-1",
            label_add_client.issues[f"{COORD_REPO}#101"].body,
        )

    def test_mutation_revalidation_blocks_changed_target_identity(self):
        existing = make_issue(
            COORD_REPO, 15,
            body=coordination_body("initiative-target"),
            repo_private=True,
        )
        self.client.issues[existing.ref] = existing

        def mutate_identity(client):
            client.issues[existing.ref].id = "different-issue-id"

        self.client.get_issue_hook_at = 2
        self.client.get_issue_hook_at_hook = mutate_identity
        result = self.run_coordinate([
            "--coordination-issue", f"{COORD_REPO}#15",
            "--coordination-next-action", "Updated action",
        ])
        self.assertFalse(result["ok"])
        self.assertEqual(
            result["coordination"]["errors"][0]["kind"], "concurrent_edit"
        )
        self.assertEqual(self.client.body_calls, [])
        # Target identity is also revalidated before label mutation.
        label_issue = make_issue(
            COORD_REPO, 16,
            body=coordination_body("initiative-label-target"),
            repo_private=True,
        )
        label_client = CoordinationClient(self.project, self.issues)
        label_client.issues[label_issue.ref] = label_issue

        def mutate_label_identity(client):
            client.issues[label_issue.ref].id = "different-label-issue-id"

        label_client.get_issue_hook_at = 2
        label_client.get_issue_hook_at_hook = mutate_label_identity
        label_result = self.run_coordinate([
            "--coordination-issue", f"{COORD_REPO}#16",
            "--coordination-label", "coordination",
        ], client=label_client)
        self.assertFalse(label_result["ok"])
        self.assertEqual(label_result["coordination"]["action"], "failed")
        self.assertIn(
            label_result["coordination"]["errors"][0]["kind"],
            ("concurrent_edit", "privacy_violation"),
        )
        self.assertEqual(label_client.label_add_calls, [])

    def test_title_credentials_rejected_before_any_mutation(self):
        credential_args = self.create_args() + [
            "--coordination-title", "ghp_abcdefghijklmnopqrstuvwxyz",
        ]
        with self.assertRaises(TrackWorkError) as ctx:
            self.run_coordinate(credential_args)
        self.assertEqual(ctx.exception.kind, "privacy_violation")
        self.assertEqual(self.client.repository_calls, [])
        self.assertEqual(self.client.create_issue_calls, [])
        generated = self.run_coordinate([
            "--initiative", "ghp_abcdefghijklmnopqrstuvwxyz",
            "--coordination-status", "In progress",
            "--coordination-next-action", "Act",
            "--coordination-waiting-on", "Agent",
            "--coordination-source", "acme/app#1",
        ])
        self.assertFalse(generated["ok"])
        self.assertEqual(
            generated["coordination"]["errors"][0]["kind"], "privacy_violation"
        )
        self.assertEqual(self.client.create_issue_calls, [])
        self.assertEqual(self.client.body_calls, [])

    def test_duplicate_uniqueness_before_and_after_creation(self):
        def inject_on_second_list(client, call_index, issues):
            if call_index == 2:
                duplicate = make_issue(
                    COORD_REPO, 51, body=coordination_body("initiative-1"),
                    repo_private=True,
                )
                client.issues[duplicate.ref] = duplicate
                return [
                    copy.deepcopy(issue) for issue in client.issues.values()
                    if issue.repo == COORD_REPO
                ]
            return issues

        self.client.list_repo_issues_hook = inject_on_second_list
        pre = self.run_coordinate(self.create_args())
        self.assertFalse(pre["ok"])
        self.assertEqual(
            pre["coordination"]["errors"][0]["kind"], "duplicate_coordination"
        )
        self.assertEqual(self.client.create_issue_calls, [])
        self.assertIn(f"{COORD_REPO}#51", self.client.issues)
        self.assertNotIn(
            f"{COORD_REPO}#101", self.client.issues
        )
        post_client = CoordinationClient(self.project, self.issues)

        def inject_after_create(client, created):
            duplicate = make_issue(
                COORD_REPO, 200, body=created.body, repo_private=True,
            )
            client.issues[duplicate.ref] = duplicate

        post_client.create_issue_hook = inject_after_create
        post = self.run_coordinate(self.create_args(), client=post_client)
        self.assertFalse(post["ok"])
        outcome = post["coordination"]
        self.assertEqual(outcome["errors"][0]["kind"], "duplicate_coordination")
        self.assertIn(f"{COORD_REPO}#101", outcome["errors"][0]["message"])
        self.assertIn(f"{COORD_REPO}#200", outcome["errors"][0]["message"])
        self.assertIn("No coordination issue was selected", outcome["errors"][0]["message"])
        self.assertEqual(len(post_client.create_issue_calls), 1)
        self.assertEqual(post_client.body_calls, [])
        self.assertIn(f"{COORD_REPO}#101", post_client.issues)
        self.assertIn(f"{COORD_REPO}#200", post_client.issues)

    def test_ambiguous_creation_reports_duplicates_and_conflicts_without_selection(self):
        client = CoordinationClient(self.project, self.issues)
        client.fail_create_ambiguous_once = True

        def add_duplicate(_client, created):
            duplicate = make_issue(
                COORD_REPO, 201, body=created.body, repo_private=True,
            )
            client.issues[duplicate.ref] = duplicate

        client.create_issue_hook = add_duplicate
        result = self.run_coordinate(self.create_args(), client=client)
        self.assertFalse(result["ok"])
        self.assertEqual(
            result["coordination"]["errors"][0]["kind"], "duplicate_coordination"
        )
        self.assertIn(f"{COORD_REPO}#101", result["coordination"]["errors"][0]["message"])
        self.assertIn(f"{COORD_REPO}#201", result["coordination"]["errors"][0]["message"])
        self.assertEqual(client.body_calls, [])
        self.assertIn(f"{COORD_REPO}#101", client.issues)
        self.assertIn(f"{COORD_REPO}#201", client.issues)
        conflict_client = CoordinationClient(self.project, self.issues)
        conflict_body = coordination_body(
            "initiative-1", next_action="Different concurrent action"
        )

        def add_conflict(client_instance):
            conflict = make_issue(
                COORD_REPO, 52, body=conflict_body, repo_private=True,
            )
            client_instance.issues[conflict.ref] = conflict

        conflict_client.create_issue_pre_hook = add_conflict
        conflict_client.fail_create_ambiguous_before_add_once = True
        conflict = self.run_coordinate(self.create_args(), client=conflict_client)
        self.assertFalse(conflict["ok"])
        self.assertEqual(
            conflict["coordination"]["errors"][0]["kind"], "coordination_conflict"
        )
        self.assertEqual(conflict_client.body_calls, [])
        self.assertEqual(
            conflict_client.issues[f"{COORD_REPO}#52"].body, conflict_body
        )

    def test_creation_label_failure_reports_partial_identity_and_retry_converges(self):
        client = CoordinationClient(self.project, self.issues)
        client.fail_label_repos.add(COORD_REPO)
        args = self.create_args() + ["--coordination-label", "coordination"]
        partial = self.run_coordinate(args, client=client)
        self.assertFalse(partial["ok"])
        outcome = partial["coordination"]
        self.assertEqual(outcome["action"], "created")
        self.assertEqual(outcome["sync_status"], "partial")
        self.assertEqual(outcome["issue"], f"{COORD_REPO}#101")
        self.assertEqual(outcome["url"], f"https://github.com/{COORD_REPO}/issues/101")
        self.assertEqual(outcome["label"], "failed")
        self.assertEqual(outcome["errors"][0]["stage"], "coordination_label")
        self.assertEqual(len([
            issue for issue in client.issues.values() if issue.repo == COORD_REPO
        ]), 1)
        self.assertNotIn("coordination", client.issues[f"{COORD_REPO}#101"].labels)
        client.fail_label_repos.clear()
        retry = self.run_coordinate(args, client=client)
        self.assertTrue(retry["ok"])
        self.assertEqual(retry["coordination"]["action"], "updated")
        self.assertEqual(retry["coordination"]["sync_status"], "synced")
        self.assertEqual(retry["coordination"]["issue"], f"{COORD_REPO}#101")
        self.assertEqual(len(client.create_issue_calls), 1)
        self.assertIn("coordination", client.issues[f"{COORD_REPO}#101"].labels)
        writes = len(client.body_calls)
        third = self.run_coordinate(args, client=client)
        self.assertTrue(third["ok"])
        self.assertEqual(third["coordination"]["action"], "unchanged")
        self.assertEqual(third["coordination"]["sync_status"], "unchanged")
        self.assertEqual(len(client.create_issue_calls), 1)
        self.assertEqual(len(client.body_calls), writes)

    def test_unavailable_coordination_does_not_hide_source_failure_or_success(self):
        client = CoordinationClient(
            self.project, [make_issue("acme/app", 4)]
        )
        client.fail_list_repo = {COORD_REPO}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report = cli.run([
                "update", "--owner", "owner", "--project", "Tracker",
                "--issue", "acme/app#4", "--status", "In progress",
                "--next-action", "Continue", "--waiting-on", "Agent",
                "--coordination-repository", COORD_REPO,
                "--initiative", "initiative-4",
            ], client=client, cwd=root, env=test_env(root), now=NOW)
            self.assertFalse(report["ok"])
            self.assertEqual(report["results"][0]["sync_status"], "synced")
            self.assertEqual(report["coordination"]["sync_status"], "failed")
            self.assertIn("acme/app#4", client.issues)
            self.assertIn("**Status:** In progress", client.issues["acme/app#4"].body)
            self.assertEqual(report["coordination"]["errors"][0]["stage"], "coordination")


class CoordinationGithubClientTests(unittest.TestCase):
    def fake_gh(self, temp, responses):
        script = Path(temp) / "gh"
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "payload = sys.stdin.read()\n"
            "with open(os.environ['FAKE_GH_LOG'], 'a') as fh:\n"
            "    fh.write(payload + '\\n')\n"
            "items = json.loads(os.environ['FAKE_GH_RESPONSES'])\n"
            "counter = os.environ['FAKE_GH_COUNTER']\n"
            "index = 0\n"
            "if os.path.exists(counter):\n"
            "    with open(counter) as fh:\n"
            "        index = json.load(fh)['index']\n"
            "item = items[min(index, len(items) - 1)]\n"
            "with open(counter, 'w') as fh:\n"
            "    json.dump({'index': index + 1}, fh)\n"
            "sys.stdout.write(item.get('stdout', ''))\n"
            "sys.stderr.write(item.get('stderr', ''))\n"
            "sys.exit(item.get('returncode', 0))\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        return {
            "PATH": f"{temp}{os.pathsep}{os.environ.get('PATH', '')}",
            "FAKE_GH_RESPONSES": json.dumps(responses),
            "FAKE_GH_COUNTER": str(Path(temp) / "counter.json"),
            "FAKE_GH_LOG": str(Path(temp) / "calls.log"),
        }

    def with_env(self, env, callback):
        old = dict(os.environ)
        try:
            os.environ.update(env)
            return callback()
        finally:
            os.environ.clear()
            os.environ.update(old)

    def run_with_responses(self, responses, callback):
        with tempfile.TemporaryDirectory() as temp:
            env = self.fake_gh(temp, responses)
            log = Path(temp) / "calls.log"
            error = None
            result = None
            try:
                result = self.with_env(env, lambda: callback(GhClient()))
            except TrackWorkError as exc:
                error = exc
            calls = log.read_text(encoding="utf-8") if log.exists() else ""
            return result, error, calls

    def repo_info(self, **overrides):
        value = {
            "id": "R1", "nameWithOwner": COORD_REPO,
            "isPrivate": True, "viewerPermission": "WRITE",
        }
        value.update(overrides)
        return value

    def assert_no_mutations(self, calls):
        for token in ("createIssue", "createLabel", "addLabelsToLabelable",
                      "updateIssue"):
            self.assertNotIn(token, calls)

    def test_repository_issue_list_create_and_pagination(self):
        repo = {"id": "R1", "nameWithOwner": COORD_REPO, "isPrivate": True,
                "viewerPermission": "WRITE"}
        issue_node = {
            "id": "I1", "number": 5, "title": "Coordination",
            "url": f"https://github.com/{COORD_REPO}/issues/5",
            "state": "OPEN", "stateReason": None, "closed": False,
            "closedAt": None, "body": "Body",
            "labels": {"nodes": [{"name": "coord"}]},
            "repository": {"id": "R1", "nameWithOwner": COORD_REPO, "isPrivate": True},
        }
        created_node = dict(issue_node, id="I2", number=6,
                            url=f"https://github.com/{COORD_REPO}/issues/6",
                            body="Created body")
        with tempfile.TemporaryDirectory() as temp:
            env = self.fake_gh(temp, [
                {"stdout": json.dumps({"data": {"repository": repo}})},
                {"stdout": json.dumps({"data": {"repository": {
                    "id": "R1", "nameWithOwner": COORD_REPO, "isPrivate": True,
                    "issues": {
                        "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
                        "nodes": [issue_node],
                    },
                }}})},
                {"stdout": json.dumps({"data": {"repository": {
                    "id": "R1", "nameWithOwner": COORD_REPO, "isPrivate": True,
                    "issues": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [],
                    },
                }}})},
                {"stdout": json.dumps({"data": {"repository": repo}})},
                {"stdout": json.dumps({"data": {"createIssue": {"issue": created_node}}})},
            ])
            outcome = self.with_env(env, lambda: (
                GhClient().get_repository(COORD_REPO),
                GhClient().list_repo_issues(COORD_REPO),
                GhClient().create_issue(
                    COORD_REPO, "Coord", "Created body", label_ids=["L1"]
                ),
            ))
            info, issues, created = outcome
            self.assertTrue(info["isPrivate"])
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0].body, "Body")
            self.assertEqual(issues[0].labels, ["coord"])
            self.assertEqual((created.number, created.body), (6, "Created body"))
            calls = (Path(temp) / "calls.log").read_text(encoding="utf-8")
            self.assertIn('"labelIds": ["L1"]', calls)
            self.assertIn("states:[OPEN,CLOSED]", calls)

    def test_repository_lookup_maps_missing_visibility_failure_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            env = self.fake_gh(temp, [{
                "returncode": 1,
                "stdout": json.dumps({"errors": [{
                    "type": "NOT_FOUND", "message": "Could not resolve to a Repository",
                }]}),
            }])
            with self.assertRaises(TrackWorkError) as ctx:
                self.with_env(env, lambda: GhClient().get_repository("acme/missing"))
            self.assertEqual(ctx.exception.kind, "repo_not_found")

    def test_gh_client_mutations_fail_closed_on_invalid_repository_evidence(self):
        guard = RepositoryGuard(COORD_REPO, "R1")
        scenarios = [
            ("public", self.repo_info(isPrivate=False), "privacy_violation"),
            ("missing_visibility", {
                key: value for key, value in self.repo_info().items()
                if key != "isPrivate"
            }, "privacy_violation"),
            ("read_only", self.repo_info(viewerPermission="READ"),
             "permission_denied"),
            ("missing_permission", {
                key: value for key, value in self.repo_info().items()
                if key != "viewerPermission"
            }, "permission_denied"),
            ("changed_id", self.repo_info(id="R2"), "validation_error"),
            ("missing_id", {
                key: value for key, value in self.repo_info().items()
                if key != "id"
            }, "validation_error"),
            ("identity_mismatch",
             self.repo_info(nameWithOwner="acme/other"), "validation_error"),
        ]
        operations = {
            "create_issue": lambda client: client.create_issue(
                COORD_REPO, "Coord", "Body", repository_guard=guard
            ),
            "ensure_label": lambda client: client.ensure_label(
                COORD_REPO, "coordination", True, repository_guard=guard
            ),
            "add_issue_labels": lambda client: client.add_issue_labels(
                "I1", ["L1"], repository_guard=guard
            ),
            "update_issue_body": lambda client: client.update_issue_body(
                "I1", "Body", repository_guard=guard
            ),
        }
        for scenario, repo, expected_kind in scenarios:
            for name, operation in operations.items():
                with self.subTest(scenario=scenario, operation=name):
                    payload = dict(repo)
                    if name == "ensure_label":
                        payload["label"] = None
                    response = {
                        "stdout": json.dumps({"data": {"repository": payload}})
                    }
                    _result, error, calls = self.run_with_responses(
                        [response], operation
                    )
                    self.assertIsNotNone(error)
                    if scenario == "identity_mismatch" and name in (
                        "create_issue", "add_issue_labels", "update_issue_body"
                    ):
                        self.assertIn(
                            error.kind, ("validation_error", "malformed_response")
                        )
                    else:
                        self.assertEqual(error.kind, expected_kind)
                    self.assert_no_mutations(calls)

    def test_gh_client_authorized_private_mutations_and_readbacks(self):
        guard = RepositoryGuard(COORD_REPO, "R1")
        issue_node = {
            "id": "I2", "number": 6, "title": "Coord",
            "url": f"https://github.com/{COORD_REPO}/issues/6",
            "state": "OPEN", "stateReason": None, "closed": False,
            "closedAt": None, "body": "Body",
            "labels": {"nodes": []},
            "repository": {"id": "R1", "nameWithOwner": COORD_REPO,
                           "isPrivate": True},
        }
        created, error, calls = self.run_with_responses([
            {"stdout": json.dumps({"data": {"repository": self.repo_info()}})},
            {"stdout": json.dumps({"data": {"createIssue": {
                "issue": issue_node}}})},
        ], lambda client: client.create_issue(
            COORD_REPO, "Coord", "Body", repository_guard=guard
        ))
        self.assertIsNone(error)
        self.assertEqual((created.ref, created.repo_id), (f"{COORD_REPO}#6", "R1"))
        self.assertIn("createIssue", calls)
        self.assertIn('"repositoryId": "R1"', calls)

        label, error, calls = self.run_with_responses([
            {"stdout": json.dumps({"data": {"repository": {
                **self.repo_info(),
                "label": {"id": "L1", "name": "coordination"},
            }}})},
        ], lambda client: client.ensure_label(
            COORD_REPO, "coordination", True, repository_guard=guard
        ))
        self.assertIsNone(error)
        self.assertEqual(label, "L1")
        self.assert_no_mutations(calls)

        created_label, error, calls = self.run_with_responses([
            {"stdout": json.dumps({"data": {"repository": {
                **self.repo_info(), "label": None,
            }}})},
            {"stdout": json.dumps({"data": {"createLabel": {
                "label": {"id": "L2", "name": "coordination"},
            }}})},
        ], lambda client: client.ensure_label(
            COORD_REPO, "coordination", True, repository_guard=guard
        ))
        self.assertIsNone(error)
        self.assertEqual(created_label, "L2")
        self.assertIn("createLabel", calls)
        self.assertIn('"repositoryId": "R1"', calls)

        recovered_label, error, calls = self.run_with_responses([
            {"stdout": json.dumps({"data": {"repository": {
                **self.repo_info(), "label": None,
            }}})},
            {"returncode": 1, "stdout": json.dumps({
                "errors": [{"type": "API", "message": "ambiguous create"}],
            })},
            {"stdout": json.dumps({"data": {"repository": {
                **self.repo_info(),
                "label": {"id": "L3", "name": "coordination"},
            }}})},
        ], lambda client: client.ensure_label(
            COORD_REPO, "coordination", True, repository_guard=guard
        ))
        self.assertIsNone(error)
        self.assertEqual(recovered_label, "L3")
        self.assertIn("createLabel", calls)

        _result, error, calls = self.run_with_responses([
            {"stdout": json.dumps({"data": {"repository": self.repo_info()}})},
            {"stdout": json.dumps({"data": {"addLabelsToLabelable": {
                "labelable": {"id": "I1"},
            }}})},
        ], lambda client: client.add_issue_labels(
            "I1", ["L1"], repository_guard=guard
        ))
        self.assertIsNone(error)
        self.assertIn("addLabelsToLabelable", calls)

        _result, error, calls = self.run_with_responses([
            {"stdout": json.dumps({"data": {"repository": self.repo_info()}})},
            {"stdout": json.dumps({"data": {"updateIssue": {
                "issue": {"id": "I1", "body": "New body"},
            }}})},
        ], lambda client: client.update_issue_body(
            "I1", "New body", repository_guard=guard
        ))
        self.assertIsNone(error)
        self.assertIn("updateIssue", calls)

    def test_gh_client_readback_and_list_bind_repository_identity(self):
        guard = RepositoryGuard(COORD_REPO, "R1")
        issue_node = {
            "id": "I2", "number": 6, "title": "Coord",
            "url": f"https://github.com/{COORD_REPO}/issues/6",
            "state": "OPEN", "stateReason": None, "closed": False,
            "closedAt": None, "body": "Body",
            "labels": {"nodes": []},
            "repository": {"id": "R1", "nameWithOwner": COORD_REPO,
                           "isPrivate": True},
        }
        for label, overrides, kind in (
            ("changed_repo_id", {"id": "R2"}, "read_back_mismatch"),
            ("missing_repo_id", {}, "read_back_mismatch"),
        ):
            with self.subTest(label=label):
                repository = {"id": "R1", "nameWithOwner": COORD_REPO,
                              "isPrivate": True}
                repository.update(overrides)
                if label == "missing_repo_id":
                    repository.pop("id")
                created_node = {
                    **issue_node, "repository": repository,
                }
                _result, error, calls = self.run_with_responses([
                    {"stdout": json.dumps({"data": {
                        "repository": self.repo_info(),
                    }})},
                    {"stdout": json.dumps({"data": {"createIssue": {
                        "issue": created_node,
                    }}})},
                ], lambda client: client.create_issue(
                    COORD_REPO, "Coord", "Body", repository_guard=guard
                ))
                self.assertEqual(error.kind, kind)
                self.assertIn("createIssue", calls)
        for repo_overrides, expected_kind in (
            ({"id": "R2"}, "validation_error"),
            ({}, "validation_error"),
            ({"isPrivate": False}, "privacy_violation"),
        ):
            repository = self.repo_info()
            repository.update(repo_overrides)
            if expected_kind == "validation_error" and not repo_overrides:
                repository.pop("id")
            response = {"stdout": json.dumps({"data": {"repository": {
                **repository,
                "issues": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": [issue_node],
                },
            }}})}
            _result, error, _calls = self.run_with_responses(
                [response],
                lambda client: client.list_repo_issues(
                    COORD_REPO, expected_repository_id="R1"
                ),
            )
            self.assertIsNotNone(error, repo_overrides)
            self.assertEqual(error.kind, expected_kind)

    def test_gh_client_coordinate_end_to_end_binds_repository_id(self):
        def repo_response(repo_id="R1"):
            return {"stdout": json.dumps({"data": {
                "repository": self.repo_info(id=repo_id),
            }})}

        def list_response(nodes=None):
            return {"stdout": json.dumps({"data": {"repository": {
                **self.repo_info(),
                "issues": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": list(nodes or []),
                },
            }}})}

        expected_body = render_coordination("initiative-1", {
            "status": "In progress", "next_action": "Act",
            "waiting_on": "Agent", "sources": ["acme/app#1"],
            "decisions": None, "blockers": None, "discussion": None,
        }, "2027-01-02T00:00:00Z") + "\n"
        issue_node = {
            "id": "I101", "number": 101, "title": "Coordination: initiative-1",
            "url": f"https://github.com/{COORD_REPO}/issues/101",
            "state": "OPEN", "stateReason": None, "closed": False,
            "closedAt": None, "body": expected_body,
            "labels": {"nodes": []},
            "repository": {"id": "R1", "nameWithOwner": COORD_REPO,
                           "isPrivate": True},
        }
        args = [
            "coordinate", "--coordination-repository", COORD_REPO,
            "--initiative", "initiative-1",
            "--coordination-status", "In progress",
            "--coordination-next-action", "Act",
            "--coordination-waiting-on", "Agent",
            "--coordination-source", "acme/app#1",
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = self.fake_gh(root, [
                repo_response(),
                list_response(),
                list_response(),
                repo_response(),
                repo_response(),
                {"stdout": json.dumps({"data": {"createIssue": {
                    "issue": issue_node,
                }}})},
                {"stdout": json.dumps({"data": {"i0": {"issue": issue_node}}})},
                list_response([issue_node]),
            ])
            env.update(test_env(root))
            report = self.with_env(env, lambda: cli.run(
                args, client=GhClient(), cwd=root, env=env, now=NOW,
            ))
            self.assertTrue(report["ok"])
            self.assertEqual(report["coordination"]["action"], "created")
            self.assertEqual(report["coordination"]["issue"], f"{COORD_REPO}#101")
            calls = (root / "calls.log").read_text(encoding="utf-8")
            self.assertEqual(calls.count("createIssue"), 1)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = self.fake_gh(root, [
                repo_response("R1"),
                list_response(),
                list_response(),
                repo_response("R1"),
                repo_response("R2"),
            ])
            env.update(test_env(root))
            report = self.with_env(env, lambda: cli.run(
                args, client=GhClient(), cwd=root, env=env, now=NOW,
            ))
            self.assertFalse(report["ok"])
            outcome = report["coordination"]
            self.assertEqual(outcome["action"], "failed")
            self.assertEqual(
                outcome["errors"][0]["kind"], "validation_error"
            )
            calls = (root / "calls.log").read_text(encoding="utf-8")
            self.assertNotIn("createIssue", calls)

    def test_gh_client_preserves_public_repository_tracking(self):
        public_repo = {
            "id": "RPUB", "nameWithOwner": "acme/public",
            "isPrivate": False, "viewerPermission": "READ",
        }
        label, error, calls = self.run_with_responses([
            {"stdout": json.dumps({"data": {"repository": {
                **public_repo,
                "label": {"id": "LPUB", "name": "work-tracked"},
            }}})},
        ], lambda client: client.ensure_label(
            "acme/public", "work-tracked", True
        ))
        self.assertIsNone(error)
        self.assertEqual(label, "LPUB")
        self.assert_no_mutations(calls)

        created_label, error, calls = self.run_with_responses([
            {"stdout": json.dumps({"data": {"repository": {
                **public_repo, "label": None,
            }}})},
            {"stdout": json.dumps({"data": {"createLabel": {
                "label": {"id": "LNEW", "name": "work-tracked"},
            }}})},
        ], lambda client: client.ensure_label(
            "acme/public", "work-tracked", True
        ))
        self.assertIsNone(error)
        self.assertEqual(created_label, "LNEW")
        self.assertIn("createLabel", calls)
        self.assertIn('"repositoryId": "RPUB"', calls)

        _result, error, calls = self.run_with_responses([
            {"stdout": json.dumps({"data": {"addLabelsToLabelable": {
                "labelable": {"id": "I1"},
            }}})},
        ], lambda client: client.add_issue_labels("I1", ["LPUB"]))
        self.assertIsNone(error)
        self.assertIn("addLabelsToLabelable", calls)
        self.assertNotIn("repository(owner", calls)

        _result, error, calls = self.run_with_responses([
            {"stdout": json.dumps({"data": {"updateIssue": {
                "issue": {"id": "I1", "body": "Body"},
            }}})},
        ], lambda client: client.update_issue_body("I1", "Body"))
        self.assertIsNone(error)
        self.assertIn("updateIssue", calls)
        self.assertNotIn("repository(owner", calls)


if __name__ == "__main__":
    unittest.main()
