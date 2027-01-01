"""Offline behavior tests for track-work; no live GitHub access or writes."""
import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import track_work as tw  # noqa: E402

NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)


def make_issue(repo, number, state="OPEN", closed_at=None):
    return tw.IssueInfo(
        id=f"issue-{repo}-{number}", ref=f"{repo}#{number}",
        number=number, title=f"Issue {number}", url=f"https://github.com/{repo}/issues/{number}",
        state=state, closed_at=closed_at, repo=repo,
    )


def make_project(viewer_can_update=True):
    options = {
        "Status": [("s_backlog", "Backlog"), ("s_progress", "In progress"),
                   ("s_review", "Review"), ("s_action", "Action required"),
                   ("s_blocked", "Blocked"), ("s_done", "Done")],
        "Priority": [("p0", "P0"), ("p1", "P1"), ("p2", "P2"), ("p3", "P3")],
        "Waiting on": [("w_peter", "Peter"), ("w_agent", "Agent"),
                       ("w_ci", "CI"), ("w_dependency", "Dependency")],
    }
    fields = {
        name: tw.ProjectField(
            id=f"field_{name.lower().replace(' ', '_')}", name=name,
            data_type="SINGLE_SELECT",
            options=[tw.FieldOption(oid, oname) for oid, oname in opts],
        )
        for name, opts in options.items()
    }
    fields["Next action"] = tw.ProjectField("field_next_action", "Next action", "TEXT")
    fields["Discussion"] = tw.ProjectField("field_discussion", "Discussion", "TEXT")
    return tw.Project(
        id="PVT_test", number=7, title="Tracker", url="https://github.com/users/owner/projects/7",
        public=False, viewer_can_update=viewer_can_update, fields=fields, items=[],
        views=[{"id": "v1", "number": 1, "name": "My attention", "layout": "TABLE_LAYOUT",
                "filter": "waiting:Peter -status:Done", "group_by": []}],
        workflows=[{"id": "wf1", "number": 1, "name": "Item closed", "enabled": True}],
    )


def make_item(item_id, issue, values=None, archived=False):
    return tw.ProjectItem(
        id=item_id, content_type="ISSUE", content_id=issue.id, issue_url=issue.url,
        repo=issue.repo, state=issue.state, closed_at=issue.closed_at,
        archived=archived, values=dict(values or {}),
    )


class FakeClient:
    """In-memory adapter exercising the service behavior without network calls."""

    def __init__(self, project, issues, fail_add_ambiguous_once=False):
        self.project = project
        self.issues = {issue.ref: issue for issue in issues}
        self.fail_add_ambiguous_once = fail_add_ambiguous_once
        self.add_calls = 0
        self.set_calls = []
        self.archive_calls = []
        self.lookup = None

    def find_project(self, owner, selector_type, selector):
        self.lookup = (owner, selector_type, selector)
        if selector_type == "number" and selector == self.project.number:
            return {"id": self.project.id, "number": self.project.number,
                    "title": self.project.title, "url": self.project.url}
        if selector_type == "title" and selector == self.project.title:
            return {"id": self.project.id, "number": self.project.number,
                    "title": self.project.title, "url": self.project.url}
        raise tw.TrackWorkError("project_not_found", "Configured GitHub Project was not found", 2)

    def get_project(self, project_id):
        if project_id != self.project.id:
            raise tw.TrackWorkError("project_not_found", "Configured GitHub Project was not found", 2)
        return copy.deepcopy(self.project)

    def resolve_issues(self, refs):
        result = {}
        for ref in refs:
            issue = self.issues.get(ref.key)
            if issue is None:
                raise tw.TrackWorkError("issue_not_found", f"Issue not found: {ref.key}", 2)
            result[ref.key] = issue
        return result

    def add_item(self, project_id, content_id):
        self.add_calls += 1
        issue = next(i for i in self.issues.values() if i.id == content_id)
        if self.fail_add_ambiguous_once:
            self.fail_add_ambiguous_once = False
            self.project.items.append(
                make_item(f"item-{len(self.project.items) + 1}", issue)
            )
            raise tw.TrackWorkError("api_error", "GitHub API returned an error", 4)
        item = make_item(f"item-{len(self.project.items) + 1}", issue)
        self.project.items.append(item)
        return item.id

    def set_field(self, project_id, item_id, field_id, value):
        item = next(i for i in self.project.items if i.id == item_id)
        field_obj = next(f for f in self.project.fields.values() if f.id == field_id)
        if "singleSelectOptionId" in value:
            option = next(
                o for o in field_obj.options if o.id == value["singleSelectOptionId"]
            )
            resolved = option.name
        else:
            resolved = value["text"]
        item.values[field_obj.name] = resolved
        self.set_calls.append((field_obj.name, resolved, item_id))

    def archive_item(self, project_id, item_id):
        item = next(i for i in self.project.items if i.id == item_id)
        item.archived = True
        self.archive_calls.append(item_id)


def spec(ref, **fields):
    return tw.ItemSpec(tw.parse_ref(ref), fields)


class ConfigAndReferenceTests(unittest.TestCase):
    def write_json(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def test_config_precedence_and_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            xdg = root / "xdg"
            repo_cwd = root / "repo"
            (repo_cwd / "src").mkdir(parents=True)
            self.write_json(
                xdg / "track-work" / "config.json",
                {"owner": "owner", "project": "Global"},
            )
            self.write_json(
                repo_cwd / ".github" / "track-work.json",
                {"project": "Repo Title"},
            )
            env = {"XDG_CONFIG_HOME": str(xdg), "HOME": str(root)}
            args = {"config": None, "owner": None, "project": None,
                    "project_number": None, "project_url": None}
            config = tw.resolve_config(args, cwd=repo_cwd / "src", env=env)
            self.assertEqual((config.owner, config.selector_type, config.selector),
                             ("owner", "title", "Repo Title"))
            env["TRACK_WORK_PROJECT"] = "Env Title"
            config = tw.resolve_config(args, cwd=repo_cwd / "src", env=env)
            self.assertEqual(config.selector, "Env Title")
            self.assertEqual(config.sources[-1], "env:TRACK_WORK_PROJECT")
            args["project_number"] = 9
            args["project"] = None
            config = tw.resolve_config(args, cwd=repo_cwd / "src", env=env)
            self.assertEqual((config.selector_type, config.selector), ("number", 9))
            self.assertEqual(config.sources[-1], "cli:project_number")

    def test_explicit_config_replaces_discovery_and_supports_url(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            explicit = root / "config.json"
            self.write_json(explicit, {
                "project_url": "https://github.com/users/owner/projects/12"
            })
            args = {"config": str(explicit), "owner": None, "project": None,
                    "project_number": None, "project_url": None}
            config = tw.resolve_config(args, cwd=root, env={})
            self.assertEqual((config.owner, config.selector_type, config.selector),
                             ("owner", "number", 12))
            self.assertEqual(config.sources, [str(explicit)])

    def test_config_rejects_invalid_values_and_conflicts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"unknown": "x", "owner": "owner", "project": "T"},
                {"owner": "owner", "project": "T", "project_number": 1},
                {"project": "T"},
                {"owner": "bad owner", "project": "T"},
                {"owner": "other", "project_url": "https://github.com/users/a/projects/1"},
                {"owner": "owner", "project_url": "https://example.com/x"},
                {"owner": "owner", "project_number": True},
            ]
            for index, data in enumerate(cases):
                with self.subTest(data=data):
                    path = root / f"{index}.json"
                    self.write_json(path, data)
                    args = {"config": str(path), "owner": None, "project": None,
                            "project_number": None, "project_url": None}
                    with self.assertRaises(tw.TrackWorkError) as ctx:
                        tw.resolve_config(args, cwd=root, env={})
                    self.assertEqual(ctx.exception.exit_code, 2)
            missing = root / "missing.json"
            args = {"config": str(missing), "owner": None, "project": None,
                    "project_number": None, "project_url": None}
            with self.assertRaises(tw.TrackWorkError) as ctx:
                tw.resolve_config(args, cwd=root, env={})
            self.assertEqual(ctx.exception.kind, "config_invalid")

    def test_parse_ref_accepts_supported_forms_and_rejects_others(self):
        cases = [
            ("https://github.com/owner/repo/issues/12", None, "owner/repo", 12),
            ("https://github.com/owner/repo/issues/12/", None, "owner/repo", 12),
            ("owner/repo#7", None, "owner/repo", 7),
            ("42", "owner/repo", "owner/repo", 42),
        ]
        for value, repo, expected_repo, expected_number in cases:
            with self.subTest(value=value):
                ref = tw.parse_ref(value, repo)
                self.assertEqual((ref.repo, ref.number), (expected_repo, expected_number))
        for value, repo in [
            ("owner/repo/pull/1", None),
            ("https://github.com/owner/repo/pull/1", None),
            ("owner/repo#0", None),
            ("42", None),
            ("owner/repo#1", "owner/repo"),
            ("42", "not-a-repo"),
            ("", None),
        ]:
            with self.subTest(value=value, repo=repo):
                with self.assertRaises(tw.TrackWorkError):
                    tw.parse_ref(value, repo)

    def test_discussion_requires_safe_url(self):
        self.assertEqual(tw.validate_discussion("See https://example.com/thread/1"),
                         "See https://example.com/thread/1")
        for text in ("no link", "https://user:pass@example.com/x",
                     "ftp://example.com/x", ""):
            with self.subTest(text=text):
                with self.assertRaises(tw.TrackWorkError):
                    tw.validate_discussion(text)

    def test_plan_validation_rejects_malformed_and_duplicate_input(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            good = {"items": [
                {"issue": "owner/a#1", "status": "Backlog"},
                {"repo": "owner/b", "number": 2, "waiting_on": "Agent"},
            ]}
            good_path = root / "good.json"
            good_path.write_text(json.dumps(good), encoding="utf-8")
            specs = tw.load_plan(str(good_path))
            self.assertEqual([s.issue.key for s in specs], ["owner/a#1", "owner/b#2"])
            bad_cases = [
                "not json",
                {"items": [] , "extra": 1},
                {"items": [{"issue": "owner/a#1", "unknown": 1}]},
                {"items": [{"issue": "owner/a#1"}, {"issue": "owner/a#1"}]},
                {"items": [{"issue": "owner/a#1", "status": ""}]},
                {"items": [{"issue": "owner/a#1", "discussion": "text"}]},
                {"items": [{"issue": 1}]},
                {"items": [{"repo": "owner/a", "number": True}]},
            ]
            for index, data in enumerate(bad_cases):
                with self.subTest(index=index):
                    path = root / f"bad-{index}.json"
                    path.write_text(data if isinstance(data, str) else json.dumps(data),
                                    encoding="utf-8")
                    with self.assertRaises(tw.TrackWorkError) as ctx:
                        tw.load_plan(str(path))
                    self.assertEqual(ctx.exception.exit_code, 2)


class UpdateAndReconcileTests(unittest.TestCase):
    def setUp(self):
        self.status = make_issue("owner/a", 1, state="OPEN")
        self.other = make_issue("owner/b", 2, state="OPEN")
        self.closed = make_issue("owner/a", 3, state="CLOSED",
                                 closed_at="2026-12-01T00:00:00Z")
        self.project = make_project()
        self.client = FakeClient(self.project, [self.status, self.other, self.closed])

    def update(self, ref, dry_run=False, **fields):
        return tw.apply_specs(
            self.client, self.client.get_project(self.project.id),
            [spec(ref, **fields)], dry_run,
        )

    def test_dry_run_plans_without_mutation_then_apply_and_rerun_is_idempotent(self):
        plan = self.update(
            "owner/a#1", dry_run=True, status="In progress", priority="P1",
            waiting_on="Agent", next_action="Finish the implementation",
        )
        self.assertTrue(plan["dry_run"])
        self.assertEqual(plan["results"][0]["action"], "would_add")
        self.assertEqual(plan["results"][0]["changes"]["status"],
                         {"from": None, "to": "In progress"})
        self.assertEqual((self.client.add_calls, self.client.set_calls), (0, []))
        applied = self.update(
            "owner/a#1", status="In progress", priority="P1",
            waiting_on="Agent", next_action="Finish the implementation",
        )
        self.assertEqual(applied["results"][0]["action"], "added")
        self.assertEqual(applied["summary"], {"added": 1, "updated": 0,
                                              "unchanged": 0, "skipped": 0})
        self.assertEqual(self.client.add_calls, 1)
        self.assertEqual(len(self.client.set_calls), 4)
        rerun = self.update(
            "owner/a#1", status="In progress", priority="P1",
            waiting_on="Agent", next_action="Finish the implementation",
        )
        self.assertEqual(rerun["results"][0]["action"], "unchanged")
        self.assertEqual(rerun["summary"]["unchanged"], 1)
        self.assertEqual(self.client.add_calls, 1)
        self.assertEqual(len(self.client.set_calls), 4)

    def test_existing_item_partial_update_preserves_unspecified_fields(self):
        self.project.items.append(make_item("item-1", self.status, {
            "Status": "Review", "Priority": "P2", "Waiting on": "Peter",
            "Next action": "Review PR", "Discussion": "https://example.com/thread/1",
        }))
        result = self.update("owner/a#1", next_action="Address review comments")
        self.assertEqual(result["results"][0]["action"], "updated")
        self.assertEqual(result["results"][0]["changes"],
                         {"next_action": {"from": "Review PR",
                                          "to": "Address review comments"}})
        self.assertEqual(self.client.project.items[0].values["Status"], "Review")
        self.assertEqual(self.client.project.items[0].values["Discussion"],
                         "https://example.com/thread/1")
        self.assertEqual(len(self.client.set_calls), 1)

    def test_validation_and_missing_issue_fail_before_any_mutation(self):
        bad_plans = [
            [spec("owner/a#1", status="In progress"), spec("owner/b#2", priority="PX")],
            [spec("owner/a#1", status="Done")],
            [spec("owner/a#3", status="Review")],
            [spec("owner/a#99", status="Backlog")],
        ]
        for specs in bad_plans:
            with self.subTest(specs=[s.issue.key for s in specs]):
                with self.assertRaises(tw.TrackWorkError):
                    tw.apply_specs(
                        self.client, self.client.get_project(self.project.id),
                        specs, False,
                    )
                self.assertEqual((self.client.add_calls, self.client.set_calls), (0, []))

    def test_closed_issue_done_allowed_and_does_not_close_issues(self):
        result = self.update("owner/a#3", status="Done", waiting_on="Peter")
        self.assertEqual(result["results"][0]["action"], "added")
        self.assertEqual(self.client.project.items[0].values["Status"], "Done")
        self.assertEqual(self.client.issues["owner/a#3"].state, "CLOSED")
        self.assertEqual(self.client.issues["owner/a#1"].state, "OPEN")

    def test_reconcile_multiple_repositories_dedupes_and_handles_archived(self):
        existing = make_item("existing-1", self.status, {
            "Status": "Backlog", "Next action": "Old action",
        })
        self.project.items.append(existing)
        archived_issue = make_issue("owner/c", 4, state="CLOSED",
                                    closed_at="2026-12-01T00:00:00Z")
        self.client.issues[archived_issue.ref] = archived_issue
        self.project.items.append(make_item("old-archived", archived_issue,
                                            {"Status": "Done"}, archived=True))
        specs = [
            spec("owner/a#1", status="Review", next_action="Review PR"),
            spec("owner/b#2", status="In progress", waiting_on="Agent",
                 next_action="Implement change"),
            spec("owner/c#4", status="Done"),
        ]
        dry = tw.apply_specs(self.client, self.client.get_project(self.project.id),
                             specs, True)
        self.assertEqual([r["action"] for r in dry["results"]],
                         ["would_update", "would_add", "skipped"])
        self.assertEqual(self.client.add_calls, 0)
        applied = tw.apply_specs(self.client, self.client.get_project(self.project.id),
                                 specs, False)
        self.assertEqual([r["action"] for r in applied["results"]],
                         ["updated", "added", "skipped"])
        self.assertEqual(self.client.add_calls, 1)
        self.assertEqual(len(self.client.project.items), 3)
        rerun = tw.apply_specs(self.client, self.client.get_project(self.project.id),
                               specs, False)
        self.assertEqual([r["action"] for r in rerun["results"]],
                         ["unchanged", "unchanged", "skipped"])
        self.assertEqual(self.client.add_calls, 1)
        self.assertEqual(len(self.client.project.items), 3)

    def test_missing_write_permission_allows_dry_run_and_blocks_apply(self):
        self.project.viewer_can_update = False
        dry = self.update("owner/a#1", dry_run=True, status="In progress")
        self.assertEqual(dry["results"][0]["action"], "would_add")
        self.assertEqual(self.client.add_calls, 0)
        with self.assertRaises(tw.TrackWorkError) as ctx:
            self.update("owner/a#1", status="In progress")
        self.assertEqual((ctx.exception.kind, ctx.exception.exit_code),
                         ("permission_denied", 3))
        self.assertEqual(self.client.add_calls, 0)

    def test_ambiguous_add_failure_recovers_without_duplicate(self):
        self.client.fail_add_ambiguous_once = True
        result = self.update("owner/a#1", status="In progress", next_action="Start")
        self.assertEqual(result["results"][0]["action"], "added")
        self.assertEqual(result["results"][0]["item_id"], "item-1")
        self.assertEqual(len(self.client.project.items), 1)
        self.assertEqual(self.client.project.items[0].values["Next action"], "Start")

    def test_discover_reports_missing_fields_and_update_fails_safely(self):
        del self.project.fields["Discussion"]
        config_args = {"config": None, "owner": "owner", "project": "Tracker",
                       "project_number": None, "project_url": None}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report = tw.run(["discover", "--owner", "owner", "--project", "Tracker"],
                            client=self.client, cwd=root, env={})
            self.assertFalse(report["project"]["ready"])
            self.assertIn("Discussion", report["project"]["missing_fields"])
            with self.assertRaises(tw.TrackWorkError) as ctx:
                tw.run(["update", "--owner", "owner", "--project", "Tracker",
                        "--issue", "owner/a#1", "--status", "In progress"],
                       client=self.client, cwd=root, env={})
            self.assertEqual(ctx.exception.kind, "field_missing")
            self.assertEqual(self.client.add_calls, 0)


class MaintainTests(unittest.TestCase):
    def setUp(self):
        self.project = make_project()
        self.issues = []
        self.client = FakeClient(self.project, [])

    def add_item(self, number, state, closed_at, values, archived=False):
        issue = make_issue("owner/repo", number, state=state, closed_at=closed_at)
        self.issues.append(issue)
        self.client.issues[issue.ref] = issue
        self.project.items.append(
            make_item(f"item-{number}", issue, values, archived=archived)
        )

    def iso_days_ago(self, days):
        return (NOW - timedelta(days=days)).isoformat().replace("+00:00", "Z")

    def test_maintain_marks_closed_done_and_archives_only_old_closed_done(self):
        self.add_item(1, "CLOSED", self.iso_days_ago(20), {"Status": "Done"})
        self.add_item(2, "CLOSED", self.iso_days_ago(14), {"Status": "Done"})
        self.add_item(3, "CLOSED", self.iso_days_ago(13), {"Status": "Done"})
        self.add_item(4, "CLOSED", self.iso_days_ago(30), {"Status": "Blocked"})
        self.add_item(5, "CLOSED", self.iso_days_ago(5), {"Status": "Backlog"})
        self.add_item(6, "OPEN", None, {"Status": "Done"})
        self.add_item(7, "OPEN", None, {"Status": "In progress"})
        self.add_item(8, "CLOSED", None, {"Status": "Done"})
        # Archived items are ignored.
        self.add_item(9, "CLOSED", self.iso_days_ago(90), {"Status": "Done"},
                      archived=True)
        dry = tw.maintain_project(
            self.client, self.client.get_project(self.project.id),
            True, 14, now=NOW,
        )
        self.assertEqual(dry["summary"], {"marked_done": 2, "archived": 3, "skipped": 1})
        self.assertEqual(dry["warnings"][0]["reason"],
                         "open_item_marked_done_kept_visible")
        self.assertEqual((self.client.set_calls, self.client.archive_calls), ([], []))
        applied = tw.maintain_project(
            self.client, self.client.get_project(self.project.id),
            False, 14, now=NOW,
        )
        self.assertEqual(applied["summary"], {"marked_done": 2, "archived": 3, "skipped": 1})
        archived_ids = sorted(i.id for i in self.project.items if i.archived)
        self.assertEqual(archived_ids, ["item-1", "item-2", "item-4", "item-9"])
        self.assertEqual(self.project.items[3].values["Status"], "Done")
        self.assertEqual(self.project.items[4].values["Status"], "Done")
        self.assertEqual(self.project.items[5].archived, False)
        self.assertEqual(self.project.items[6].archived, False)
        # No issue state was changed by the tracker.
        self.assertEqual(self.client.issues["owner/repo#6"].state, "OPEN")
        rerun = tw.maintain_project(
            self.client, self.client.get_project(self.project.id),
            False, 14, now=NOW,
        )
        self.assertEqual(rerun["summary"], {"marked_done": 0, "archived": 0, "skipped": 1})
        self.assertEqual(rerun["results"][0]["reason"], "missing_closed_at")
        self.assertEqual(rerun["warnings"][0]["reason"],
                         "open_item_marked_done_kept_visible")

    def test_archive_window_is_configurable_and_dry_run_writes_nothing(self):
        self.add_item(1, "CLOSED", self.iso_days_ago(20), {"Status": "Done"})
        dry = tw.maintain_project(
            self.client, self.client.get_project(self.project.id),
            True, 30, now=NOW,
        )
        self.assertEqual(dry["summary"]["archived"], 0)
        self.assertEqual(self.client.archive_calls, [])
        with self.assertRaises(tw.TrackWorkError):
            tw.maintain_project(
                self.client, self.client.get_project(self.project.id),
                True, -1, now=NOW,
            )


class CliAndClientTests(unittest.TestCase):
    def fake_gh(self, temp, responses):
        script = Path(temp) / "gh"
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "payload = sys.stdin.read()\n"
            "if os.environ.get('FAKE_GH_LOG'):\n"
            "    with open(os.environ['FAKE_GH_LOG'], 'a') as fh:\n"
            "        fh.write(payload + '\\n')\n"
            "items = json.loads(os.environ['FAKE_GH_RESPONSES'])\n"
            "counter_path = os.environ['FAKE_GH_COUNTER']\n"
            "index = 0\n"
            "if os.path.exists(counter_path):\n"
            "    with open(counter_path) as fh:\n"
            "        index = json.load(fh)['index']\n"
            "item = items[min(index, len(items) - 1)]\n"
            "with open(counter_path, 'w') as fh:\n"
            "    json.dump({'index': index + 1}, fh)\n"
            "if item.get('stdout') is not None:\n"
            "    sys.stdout.write(item['stdout'])\n"
            "if item.get('stderr') is not None:\n"
            "    sys.stderr.write(item['stderr'])\n"
            "sys.exit(item.get('returncode', 0))\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        log = Path(temp) / "calls.log"
        env = {
            "PATH": f"{temp}{os.pathsep}{os.environ.get('PATH', '')}",
            "FAKE_GH_RESPONSES": json.dumps(responses),
            "FAKE_GH_COUNTER": str(Path(temp) / "counter.json"),
            "FAKE_GH_LOG": str(log),
        }
        return script, env, log

    def next_responses(self, temp, responses):
        """Wrap a new fake gh script for each sequential invocation."""
        return self.fake_gh(temp, responses)

    def test_gh_client_maps_permission_malformed_missing_and_success(self):
        with tempfile.TemporaryDirectory() as temp:
            script, env, log = self.fake_gh(temp, [
                {"returncode": 1, "stdout": json.dumps({
                    "errors": [{"type": "INSUFFICIENT_SCOPES",
                                "message": "token missing read:project"}]
                })},
            ])
            old = dict(os.environ)
            try:
                os.environ.update(env)
                client = tw.GhClient()
                with self.assertRaises(tw.TrackWorkError) as ctx:
                    client.graphql("query Example { viewer { login } }", {"x": 1})
                self.assertEqual((ctx.exception.kind, ctx.exception.exit_code),
                                 ("permission_denied", 3))
                self.assertNotIn("read:project", ctx.exception.message.lower())
                self.assertIn('"x": 1', log.read_text(encoding="utf-8"))
            finally:
                os.environ.clear()
                os.environ.update(old)
        with tempfile.TemporaryDirectory() as temp:
            script, env, _log = self.fake_gh(temp, [
                {"returncode": 0, "stdout": "not json"},
            ])
            old = dict(os.environ)
            try:
                os.environ.update(env)
                with self.assertRaises(tw.TrackWorkError) as ctx:
                    tw.GhClient().graphql("query Example { viewer { login } }", {})
                self.assertEqual((ctx.exception.kind, ctx.exception.exit_code),
                                 ("malformed_response", 4))
            finally:
                os.environ.clear()
                os.environ.update(old)
        with tempfile.TemporaryDirectory() as temp:
            script, env, _log = self.fake_gh(temp, [
                {"returncode": 0, "stdout": json.dumps({"data": {"viewer": {"login": "u"}}})},
            ])
            old = dict(os.environ)
            try:
                os.environ.update(env)
                data = tw.GhClient().graphql("query Example { viewer { login } }", {})
                self.assertEqual(data["viewer"]["login"], "u")
                with self.assertRaises(tw.TrackWorkError) as ctx:
                    tw.GhClient(gh_bin=str(Path(temp) / "missing-gh")).graphql("q", {})
                self.assertEqual(ctx.exception.kind, "gh_unavailable")
            finally:
                os.environ.clear()
                os.environ.update(old)

    def write_responses(self, temp, responses):
        return self.fake_gh(temp, responses)

    def test_gh_client_find_project_pagination_ambiguity_and_org_fallback(self):
        page1 = {"data": {"user": {"projectsV2": {
            "pageInfo": {"hasNextPage": True, "endCursor": "cursor-1"},
            "nodes": [{"id": "P1", "number": 1, "title": "Other",
                       "url": "u1", "public": False, "closed": False}],
        }}}}
        page2 = {"data": {"user": {"projectsV2": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"id": "P2", "number": 2, "title": "Target",
                       "url": "u2", "public": False, "closed": False}],
        }}}}
        with tempfile.TemporaryDirectory() as temp:
            script, env, log = self.write_responses(temp, [
                {"returncode": 0, "stdout": json.dumps(page1)},
                {"returncode": 0, "stdout": json.dumps(page2)},
            ])
            old = dict(os.environ)
            try:
                os.environ.update(env)
                summary = tw.GhClient().find_project("owner", "title", "Target")
                self.assertEqual(summary["id"], "P2")
                self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 2)
            finally:
                os.environ.clear()
                os.environ.update(old)
        ambiguous = {"data": {"user": {"projectsV2": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [
                {"id": "P1", "number": 1, "title": "Same", "url": "u1",
                 "public": False, "closed": False},
                {"id": "P2", "number": 2, "title": "Same", "url": "u2",
                 "public": False, "closed": False},
            ],
        }}}}
        with tempfile.TemporaryDirectory() as temp:
            script, env, _log = self.write_responses(temp, [
                {"returncode": 0, "stdout": json.dumps(ambiguous)},
            ])
            old = dict(os.environ)
            try:
                os.environ.update(env)
                with self.assertRaises(tw.TrackWorkError) as ctx:
                    tw.GhClient().find_project("owner", "title", "Same")
                self.assertEqual(ctx.exception.kind, "project_ambiguous")
            finally:
                os.environ.clear()
                os.environ.update(old)
        org = {"data": {"organization": {"projectsV2": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"id": "P3", "number": 3, "title": "Org Project",
                       "url": "u3", "public": False, "closed": False}],
        }}}}
        with tempfile.TemporaryDirectory() as temp:
            script, env, _log = self.write_responses(temp, [
                {"returncode": 1, "stdout": json.dumps({
                    "errors": [{"type": "NOT_FOUND", "message": "Could not resolve"}]})},
                {"returncode": 0, "stdout": json.dumps(org)},
            ])
            old = dict(os.environ)
            try:
                os.environ.update(env)
                summary = tw.GhClient().find_project("org", "number", 3)
                self.assertEqual(summary["id"], "P3")
            finally:
                os.environ.clear()
                os.environ.update(old)

    def test_cli_reports_structured_errors_without_running_gh_for_bad_inputs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = Path(__file__).resolve().parent / "track_work.py"
            result = subprocess.run(
                [sys.executable, str(script), "discover", "--owner", "bad owner",
                 "--project", "X"],
                cwd=root, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 2)
            error = json.loads(result.stderr)
            self.assertEqual(error["error"]["kind"], "config_invalid")
            result = subprocess.run(
                [sys.executable, str(script), "update", "--owner", "owner",
                 "--project", "X", "--issue", "42"],
                cwd=root, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stderr)["error"]["kind"], "validation_error")

    def test_cli_run_uses_fake_client_for_dry_run_and_apply(self):
        issue = make_issue("owner/repo", 1)
        project = make_project()
        client = FakeClient(project, [issue])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dry = tw.run(
                ["update", "--owner", "owner", "--project", "Tracker",
                 "--issue", "owner/repo#1", "--status", "In progress",
                 "--next-action", "Implement", "--dry-run"],
                client=client, cwd=root, env={},
            )
            self.assertEqual(dry["results"][0]["action"], "would_add")
            self.assertEqual(client.add_calls, 0)
            applied = tw.run(
                ["update", "--owner", "owner", "--project", "Tracker",
                 "--repo", "owner/repo", "--issue", "1",
                 "--status", "In progress", "--next-action", "Implement"],
                client=client, cwd=root, env={},
            )
            self.assertEqual(applied["results"][0]["action"], "added")
            self.assertEqual(applied["project"]["number"], 7)
            # Malformed plan fails before the project is opened.
            bad = root / "bad.json"
            bad.write_text("{", encoding="utf-8")
            with self.assertRaises(tw.TrackWorkError) as ctx:
                tw.run(["reconcile", "--owner", "owner", "--project", "Tracker",
                        "--input", str(bad)], client=client, cwd=root, env={})
            self.assertEqual(ctx.exception.kind, "invalid_plan")


if __name__ == "__main__":
    unittest.main()
