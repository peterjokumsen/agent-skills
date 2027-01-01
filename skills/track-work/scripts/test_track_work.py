"""Offline behavior tests for track-work; no live GitHub access or writes."""
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import track_work as cli  # noqa: E402
from track_work_core import (  # noqa: E402
    HANDOVER_END, HANDOVER_START, Config, IssueInfo, TrackWorkError,
    load_plan_file, normalize_related, parse_ref, render_handover,
    resolve_config, validate_discussion, validate_plan_data,
)
from track_work_github import GhClient, PROJECT_ITEMS_QUERY  # noqa: E402
from track_work_service import discover_project, maintain, reconcile  # noqa: E402

NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)


def make_issue(repo, number, state="OPEN", state_reason=None, closed_at=None,
               body="", labels=None, repo_private=False):
    reason = state_reason
    if state == "CLOSED" and reason is None:
        reason = "COMPLETED"
    return IssueInfo(
        id=f"issue-{repo}-{number}", ref=f"{repo}#{number}", number=number,
        title=f"Issue {number}", url=f"https://github.com/{repo}/issues/{number}",
        state=state, state_reason=reason, closed_at=closed_at, repo=repo,
        repo_id=f"repo-{repo}", repo_private=repo_private, body=body,
        labels=list(labels or []),
    )


def make_project(viewer_can_update=True):
    options = {
        "Status": [("s_backlog", "Backlog"), ("s_progress", "In progress"),
                   ("s_review", "Review"), ("s_action", "Action required"),
                   ("s_blocked", "Blocked"), ("s_done", "Done")],
        "Priority": [("p0", "P0"), ("p1", "P1"), ("p2", "P2"), ("p3", "P3")],
        "Waiting on": [("w_owner", "Owner"), ("w_agent", "Agent"),
                       ("w_ci", "CI"), ("w_dependency", "Dependency")],
    }
    fields = {
        name: ProjectFieldStub(
            id=f"field_{name.lower().replace(' ', '_')}", name=name,
            data_type="SINGLE_SELECT",
            options=[OptionStub(oid, oname) for oid, oname in opts],
        )
        for name, opts in options.items()
    }
    fields["Next action"] = ProjectFieldStub("field_next_action", "Next action", "TEXT")
    fields["Discussion"] = ProjectFieldStub("field_discussion", "Discussion", "TEXT")
    return ProjectStub(
        id="PVT_test", number=7, title="Tracker",
        url="https://github.com/users/owner/projects/7", public=False,
        viewer_can_update=viewer_can_update, fields=fields, items=[],
    )


def make_custom_project(viewer_can_update=True):
    options = {
        "Workflow": [("wf_todo", "Todo"), ("wf_doing", "Doing"),
                     ("wf_done", "Complete")],
        "Impact": [("imp_high", "High"), ("imp_medium", "Medium"),
                   ("imp_low", "Low")],
        "Responsible": [("resp_team", "Team"), ("resp_external", "External")],
    }
    fields = {
        name: ProjectFieldStub(
            id=f"custom_{name.lower()}", name=name,
            data_type="SINGLE_SELECT",
            options=[OptionStub(oid, oname) for oid, oname in opts],
        )
        for name, opts in options.items()
    }
    fields["Next step"] = ProjectFieldStub("custom_next_step", "Next step", "TEXT")
    fields["Notes"] = ProjectFieldStub("custom_notes", "Notes", "TEXT")
    return ProjectStub(
        id="PVT_custom", number=9, title="Custom Tracker",
        url="https://github.com/orgs/acme/projects/9", public=False,
        viewer_can_update=viewer_can_update, fields=fields, items=[],
    )


CUSTOM_FIELDS = {
    "status": "Workflow", "priority": "Impact",
    "next_action": "Next step", "waiting_on": "Responsible",
    "discussion": "Notes",
}


def custom_config(**overrides):
    values = dict(
        owner="acme", selector_type="number", selector=9,
        tracking_label="custom-track", sources=[], issue_only=False,
        fields=dict(CUSTOM_FIELDS), done_status="Complete",
        backlog_status="Todo", status_options=["Todo", "Doing", "Complete"],
        priority_options=["High", "Medium", "Low"],
        waiting_on_options=["Team", "External"],
        archive_days=3, archive_enabled=True,
    )
    values.update(overrides)
    return Config(**values)


class OptionStub:
    def __init__(self, oid, name):
        self.id, self.name = oid, name


class ProjectFieldStub:
    def __init__(self, id, name, data_type, options=None):
        self.id, self.name = id, name
        self.data_type, self.options = data_type, list(options or [])

    def option(self, name):
        for item in self.options:
            if item.name == name:
                return item
        return None


class ProjectStub:
    def __init__(self, **kwargs):
        self.views = []
        self.workflows = []
        self.__dict__.update(kwargs)


class ItemStub:
    def __init__(self, item_id, issue, values=None, archived=False):
        self.id, self.content_type = item_id, "ISSUE"
        self.content_id, self.issue_url = issue.id, issue.url
        self.repo, self.state = issue.repo, issue.state
        self.state_reason, self.closed_at = issue.state_reason, issue.closed_at
        self.archived = archived
        self.values = dict(values or {})


class FakeClient:
    """In-memory GitHub adapter with observable mutations and fault injection."""

    def __init__(self, project, issues, repo_labels=None):
        self.project = project
        self.extra_projects = {}
        self.available_projects = None
        self.list_projects_calls = []
        self.issues = {issue.ref: issue for issue in issues}
        self.repo_labels = {repo: set(names) for repo, names in (repo_labels or {}).items()}
        self.add_calls = 0
        self.set_calls = []
        self.archive_calls = []
        self.unarchive_calls = []
        self.label_add_calls = []
        self.body_calls = []
        self.ensure_label_calls = []
        self.lookup = None
        self.fail_add_ambiguous_once = False
        self.ambiguous_set_fields = set()
        self.fail_set_fields = set()
        self.fail_label_ambiguous_once = False
        self.fail_label_permission = False
        self.fail_body_ambiguous_once = False
        self.fail_body_permission = False
        self.fail_unarchive_ambiguous_once = False
        self.get_issue_hook = None
        self.get_issue_hook_at = None
        self.get_issue_hook_at_hook = None
        self.issue_get_count = 0

    def find_project(self, owner, selector_type, selector):
        self.lookup = (owner, selector_type, selector)
        if selector_type == "number" and selector == self.project.number:
            return {"id": self.project.id, "number": self.project.number,
                    "title": self.project.title, "url": self.project.url}
        if selector_type == "title" and selector == self.project.title:
            return {"id": self.project.id, "number": self.project.number,
                    "title": self.project.title, "url": self.project.url}
        raise TrackWorkError("project_not_found", "Configured GitHub Project was not found", 2)

    def list_projects(self, owner=None):
        self.list_projects_calls.append(owner)
        if self.available_projects is not None:
            return copy.deepcopy(self.available_projects)
        return [{
            "id": self.project.id, "number": self.project.number,
            "title": self.project.title, "url": self.project.url,
        }]

    def get_project(self, project_id):
        if project_id == self.project.id:
            return copy.deepcopy(self.project)
        if project_id in self.extra_projects:
            return copy.deepcopy(self.extra_projects[project_id])
        raise TrackWorkError("project_not_found", "Project not found", 2)

    def resolve_issues(self, refs):
        result = {}
        for ref in refs:
            issue = self.issues.get(ref.key)
            if issue is None:
                raise TrackWorkError("issue_not_found", f"Issue not found: {ref.key}", 2)
            result[ref.key] = copy.deepcopy(issue)
        return result

    def get_issue(self, ref):
        self.issue_get_count += 1
        if self.get_issue_hook is not None:
            hook = self.get_issue_hook
            self.get_issue_hook = None
            hook(self)
        elif self.get_issue_hook_at == self.issue_get_count and self.get_issue_hook_at_hook:
            hook = self.get_issue_hook_at_hook
            self.get_issue_hook_at = None
            self.get_issue_hook_at_hook = None
            hook(self)
        issue = self.issues.get(ref.key)
        if issue is None:
            raise TrackWorkError("issue_not_found", f"Issue not found: {ref.key}", 2)
        return copy.deepcopy(issue)

    def _issue_by_id(self, content_id):
        for issue in self.issues.values():
            if issue.id == content_id:
                return issue
        raise AssertionError("unknown issue id")

    def add_item(self, project_id, content_id):
        self.add_calls += 1
        issue = self._issue_by_id(content_id)
        item = ItemStub(f"item-{len(self.project.items) + 1}", issue)
        if self.fail_add_ambiguous_once:
            self.fail_add_ambiguous_once = False
            self.project.items.append(item)
            raise TrackWorkError("api_error", "ambiguous add response", 4)
        self.project.items.append(item)
        return item.id

    def _resolve_field_value(self, field, value):
        if "singleSelectOptionId" in value:
            option = next(o for o in field.options if o.id == value["singleSelectOptionId"])
            return option.name
        return value["text"]

    def set_field(self, project_id, item_id, field_id, value):
        item = next(i for i in self.project.items if i.id == item_id)
        field = next(f for f in self.project.fields.values() if f.id == field_id)
        display = self._resolve_field_value(field, value)
        if field.name in self.fail_set_fields:
            self.fail_set_fields.remove(field.name)
            raise TrackWorkError("api_error", "simulated project write failure", 4)
        item.values[field.name] = display
        self.set_calls.append((field.name, display, item_id))
        if field.name in self.ambiguous_set_fields:
            self.ambiguous_set_fields.remove(field.name)
            raise TrackWorkError("api_error", "ambiguous project response", 4)

    def archive_item(self, project_id, item_id):
        item = next(i for i in self.project.items if i.id == item_id)
        item.archived = True
        self.archive_calls.append(item_id)

    def unarchive_item(self, project_id, item_id):
        item = next(i for i in self.project.items if i.id == item_id)
        item.archived = False
        self.unarchive_calls.append(item_id)
        if self.fail_unarchive_ambiguous_once:
            self.fail_unarchive_ambiguous_once = False
            raise TrackWorkError("api_error", "ambiguous unarchive response", 4)

    def ensure_label(self, repo, name, create):
        self.ensure_label_calls.append((repo, name, create))
        labels = self.repo_labels.setdefault(repo, set())
        if name not in labels and not create:
            return None
        labels.add(name)
        return f"label:{repo}:{name}"

    def add_issue_labels(self, issue_id, label_ids):
        issue = self._issue_by_id(issue_id)
        names = [str(label_id).split(":", 2)[2] for label_id in label_ids]
        if self.fail_label_permission:
            raise TrackWorkError("permission_denied", "issue label write denied", 3)
        for name in names:
            if name not in issue.labels:
                issue.labels.append(name)
        self.label_add_calls.append((issue_id, names))
        if self.fail_label_ambiguous_once:
            self.fail_label_ambiguous_once = False
            raise TrackWorkError("api_error", "ambiguous label response", 4)

    def update_issue_body(self, issue_id, body):
        issue = self._issue_by_id(issue_id)
        if self.fail_body_permission:
            raise TrackWorkError("permission_denied", "issue body write denied", 3)
        issue.body = body
        self.body_calls.append((issue_id, body))
        if self.fail_body_ambiguous_once:
            self.fail_body_ambiguous_once = False
            raise TrackWorkError("api_error", "ambiguous body response", 4)


def test_env(root):
    return {"HOME": str(root / "home"), "XDG_CONFIG_HOME": str(root / "xdg")}


class SpecStub:
    def __init__(self, issue, fields, related=None, blockers=None):
        self.issue, self.fields = issue, fields
        self.related, self.blockers = related, blockers


def make_spec(ref, related=None, blockers=None, **fields):
    return SpecStub(parse_ref(ref), fields, related, blockers)


def handover_body(status="In progress", next_action="Act", waiting_on="Agent",
                  related="None recorded", blockers="None recorded",
                  last_update="2026-12-20T00:00:00Z"):
    return render_handover(status, next_action, waiting_on, related, blockers,
                           last_update)


class ConfigAndPathTests(unittest.TestCase):
    def write_json(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def test_config_precedence_and_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo_cwd = root / "repo"
            (repo_cwd / ".git").mkdir(parents=True)
            (repo_cwd / "src").mkdir()
            xdg = root / "xdg"
            self.write_json(xdg / "track-work" / "config.json",
                            {"owner": "owner", "project": "Global"})
            self.write_json(repo_cwd / ".github" / "track-work.json",
                            {"project": "Repo Title", "tracking_label": "track-me"})
            env = test_env(root)
            env["XDG_CONFIG_HOME"] = str(xdg)
            args = {"config": None, "owner": None, "project": None,
                    "project_number": None, "project_url": None}
            config = resolve_config(args, cwd=repo_cwd / "src", env=env)
            self.assertEqual((config.selector, config.tracking_label),
                             ("Repo Title", "track-me"))
            env["TRACK_WORK_PROJECT"] = "Env Title"
            config = resolve_config(args, cwd=repo_cwd / "src", env=env)
            self.assertEqual(config.selector, "Env Title")
            self.assertEqual(config.sources[-1], "env:TRACK_WORK_PROJECT")
            args["project_number"] = 9
            config = resolve_config(args, cwd=repo_cwd / "src", env=env)
            self.assertEqual((config.selector_type, config.selector), ("number", 9))
            self.assertEqual(config.sources[-1], "cli:project_number")

    def test_explicit_config_url_and_issue_only_config(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            explicit = root / "config.json"
            self.write_json(explicit, {
                "project_url": "https://github.com/users/owner/projects/12",
                "tracking_label": "custom-track",
            })
            args = {"config": str(explicit), "owner": None, "project": None,
                    "project_number": None, "project_url": None}
            config = resolve_config(args, cwd=root, env=test_env(root))
            self.assertEqual((config.owner, config.selector, config.tracking_label),
                             ("owner", 12, "custom-track"))
            config = resolve_config(args, cwd=root, env=test_env(root), require_project=False)
            self.assertEqual((config.selector, config.issue_only, config.tracking_label),
                             (None, True, "custom-track"))

    def test_config_rejects_invalid_values(self):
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
                {"owner": "owner", "project": "T", "tracking_label": "bad\nlabel"},
            ]
            env = test_env(root)
            for index, data in enumerate(cases):
                path = root / f"{index}.json"
                self.write_json(path, data)
                args = {"config": str(path), "owner": None, "project": None,
                        "project_number": None, "project_url": None}
                with self.assertRaises(TrackWorkError) as ctx:
                    resolve_config(args, cwd=root, env=env)
                self.assertEqual(ctx.exception.exit_code, 2)

    def test_trusted_path_validation_blocks_outside_and_symlinks(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inside = root / "inside"
            inside.mkdir()
            (inside / ".git").mkdir()
            outside = root / "outside.json"
            self.write_json(outside, {"owner": "owner", "project": "Outside"})
            env = test_env(root)
            args = {"config": "../outside.json", "owner": None, "project": None,
                    "project_number": None, "project_url": None}
            with self.assertRaises(TrackWorkError) as ctx:
                resolve_config(args, cwd=inside, env=env)
            self.assertEqual(ctx.exception.kind, "path_not_allowed")
            link = inside / "link.json"
            link.symlink_to(outside)
            args["config"] = "link.json"
            with self.assertRaises(TrackWorkError) as ctx:
                resolve_config(args, cwd=inside, env=env)
            self.assertEqual(ctx.exception.kind, "path_not_allowed")
            valid = inside / "valid.json"
            self.write_json(valid, {"owner": "owner", "project": "Valid"})
            args["config"] = "valid.json"
            config = resolve_config(args, cwd=inside, env=env)
            self.assertEqual(config.selector, "Valid")

    def test_plan_path_validation_and_plan_schema(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inside = root / "inside"
            inside.mkdir()
            outside = root / "plan.json"
            outside.write_text(json.dumps({"items": []}), encoding="utf-8")
            roots = [inside.resolve()]
            with self.assertRaises(TrackWorkError) as ctx:
                load_plan_file("../plan.json", roots, inside)
            self.assertEqual(ctx.exception.kind, "path_not_allowed")
            good = {"items": [{"issue": "owner/a#1", "status": "Backlog",
                               "related": ["#2", "owner/b#3"],
                               "blockers": ""}]}
            specs = validate_plan_data(good)
            self.assertEqual(specs[0].related, ["#2", "owner/b#3"])
            bad_cases = [
                {"items": [], "extra": 1},
                {"items": [{"issue": "owner/a#1", "unknown": 1}]},
                {"items": [{"issue": "owner/a#1"}, {"issue": "owner/a#1"}]},
                {"items": [{"issue": "owner/a#1", "status": ""}]},
                {"items": [{"issue": "owner/a#1", "discussion": "text"}]},
                {"items": [{"issue": 1}]},
                {"items": [{"repo": "owner/a", "number": True}]},
                {"items": [{"issue": "owner/a#1", "related": ["https://chat.example/x"]}]},
            ]
            for index, data in enumerate(bad_cases):
                with self.subTest(index=index):
                    with self.assertRaises(TrackWorkError):
                        validate_plan_data(data)

    def test_refs_discussion_and_related_validation(self):
        self.assertEqual(parse_ref("https://github.com/owner/repo/issues/12").key,
                         "owner/repo#12")
        self.assertEqual(parse_ref("owner/repo#7").number, 7)
        self.assertEqual(parse_ref("42", "owner/repo").number, 42)
        with self.assertRaises(TrackWorkError):
            parse_ref("https://github.com/owner/repo/pull/1")
        self.assertEqual(validate_discussion("See https://example.com/thread/1"),
                         "See https://example.com/thread/1")
        with self.assertRaises(TrackWorkError):
            validate_discussion("https://user:pass@example.com/x")
        self.assertEqual(normalize_related(["#1", "owner/b#2", "#1"]),
                         ["#1", "owner/b#2"])
        with self.assertRaises(TrackWorkError):
            normalize_related(["https://chat.example/x"])

    def test_versioned_config_custom_fields_lifecycle_options_and_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "config.json"
            self.write_json(path, {
                "version": 1,
                "project_url": "https://github.com/orgs/acme/projects/12",
                "fields": {
                    "status": "Workflow",
                    "priority": "Impact",
                    "next_action": "Next step",
                    "waiting_on": "Responsible",
                    "discussion": "Notes",
                },
                "lifecycle": {"done_status": "Complete", "backlog_status": "Todo"},
                "status_options": ["Todo", "Doing", "Complete"],
                "priority_options": ["High", "Low"],
                "waiting_on_options": ["Team", "External"],
                "archive": {"enabled": False, "days": 5},
            })
            args = {"config": str(path), "owner": None, "project": None,
                    "project_number": None, "project_url": None}
            config = resolve_config(args, cwd=root, env=test_env(root))
            self.assertEqual(config.owner, "acme")
            self.assertEqual((config.selector_type, config.selector), ("number", 12))
            self.assertEqual(config.tracking_label, "work-tracked")
            self.assertEqual(config.fields, {
                "status": "Workflow", "priority": "Impact",
                "next_action": "Next step", "waiting_on": "Responsible",
                "discussion": "Notes",
            })
            self.assertEqual((config.done_status, config.backlog_status),
                             ("Complete", "Todo"))
            self.assertEqual(config.status_options, ["Todo", "Doing", "Complete"])
            self.assertEqual(config.priority_options, ["High", "Low"])
            self.assertEqual(config.waiting_on_options, ["Team", "External"])
            self.assertEqual((config.archive_days, config.archive_enabled), (5, False))
            self.assertEqual(config.version, 1)

    def test_versioned_config_precedence_and_nested_layer_merging(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = root / "repo"
            (repo / ".git").mkdir(parents=True)
            xdg = root / "xdg"
            self.write_json(xdg / "track-work" / "config.json", {
                "version": 1, "owner": "owner", "project": "Global",
                "tracking_label": "global-track",
                "fields": {"status": "GlobalStatus", "waiting_on": "GlobalWaiting"},
                "lifecycle": {"done_status": "GlobalDone", "backlog_status": "GlobalBacklog"},
                "priority_options": ["G1", "G2"],
                "waiting_on_options": ["GParty"],
                "archive": {"days": 20, "enabled": False},
            })
            self.write_json(repo / ".github" / "track-work.json", {
                "version": 1,
                "fields": {"waiting_on": "RepoWaiting"},
                "lifecycle": {"backlog_status": "RepoQueued"},
                "priority_options": ["R1"],
                "archive": {"days": 10},
            })
            env = test_env(root)
            env["XDG_CONFIG_HOME"] = str(xdg)
            env["TRACK_WORK_PROJECT"] = "EnvProject"
            env["TRACK_WORK_TRACKING_LABEL"] = "env-track"
            env["TRACK_WORK_STATUS_FIELD"] = "EnvStatus"
            env["TRACK_WORK_DONE_STATUS"] = "EnvDone"
            env["TRACK_WORK_WAITING_ON_OPTIONS"] = "E1,E2"
            env["TRACK_WORK_ARCHIVE_ENABLED"] = "true"
            args = {
                "config": None, "owner": None, "project": "CliProject",
                "project_number": None, "project_url": None,
                "tracking_label": "cli-track",
                "waiting_on_field": "CliWaiting",
                "backlog_status": "CliQueued",
                "priority_options": ["C1", "C2"],
                "waiting_on_options": ["CliParty"],
                "archive_days": 3,
            }
            config = resolve_config(args, cwd=repo, env=env)
            self.assertEqual((config.owner, config.selector), ("owner", "CliProject"))
            self.assertEqual(config.tracking_label, "cli-track")
            self.assertEqual(config.fields["status"], "EnvStatus")
            self.assertEqual(config.fields["waiting_on"], "CliWaiting")
            self.assertEqual(config.fields["next_action"], "Next action")
            self.assertEqual((config.done_status, config.backlog_status),
                             ("EnvDone", "CliQueued"))
            self.assertEqual(config.priority_options, ["C1", "C2"])
            self.assertEqual(config.waiting_on_options, ["CliParty"])
            self.assertEqual((config.archive_days, config.archive_enabled), (3, True))
            self.assertTrue(any(source.startswith("env:") for source in config.sources))
            self.assertIn("cli:project", config.sources)

    def test_legacy_unversioned_config_and_env_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "legacy.json"
            self.write_json(path, {
                "owner": "owner", "project": "Legacy Title",
                "tracking_label": "legacy-track",
            })
            args = {"config": str(path), "owner": None, "project": None,
                    "project_number": None, "project_url": None}
            config = resolve_config(args, cwd=root, env=test_env(root))
            self.assertEqual(config.tracking_label, "legacy-track")
            self.assertEqual(config.fields["status"], "Status")
            self.assertEqual((config.done_status, config.backlog_status),
                             ("Done", "Backlog"))
            self.assertEqual((config.archive_days, config.archive_enabled), (14, True))
            self.assertEqual((config.status_options, config.priority_options,
                              config.waiting_on_options), ([], [], []))
            bad_env = test_env(root)
            bad_env.update({
                "TRACK_WORK_OWNER": "owner", "TRACK_WORK_PROJECT": "T",
                "TRACK_WORK_ARCHIVE_DAYS": "not-a-number",
            })
            args = {"config": None, "owner": None, "project": None,
                    "project_number": None, "project_url": None}
            with self.assertRaises(TrackWorkError) as ctx:
                resolve_config(args, cwd=root, env=bad_env)
            self.assertEqual(ctx.exception.kind, "config_invalid")

    def test_versioned_config_rejects_malformed_or_ambiguous_settings(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bad_cases = [
                {"version": 2, "owner": "owner", "project": "T"},
                {"version": "1", "owner": "owner", "project": "T"},
                {"owner": "owner", "project": "T", "fields": {"status": "State"}},
                {"version": 1, "owner": "owner", "project": "T", "unknown": 1},
                {"version": 1, "owner": "owner", "project": "T",
                 "fields": {"status": "Shared", "priority": "Shared"}},
                {"version": 1, "owner": "owner", "project": "T",
                 "fields": {"unsupported": "State"}},
                {"version": 1, "owner": "owner", "project": "T",
                 "lifecycle": {"done_status": "Same", "backlog_status": "Same"}},
                {"version": 1, "owner": "owner", "project": "T",
                 "status_options": ["Open"], "lifecycle": {"done_status": "Done"}},
                {"version": 1, "owner": "owner", "project": "T",
                 "priority_options": ["High", "High"]},
                {"version": 1, "owner": "owner", "project": "T",
                 "archive": {"days": -1}},
                {"version": 1, "owner": "owner", "project": "T",
                 "archive": {"enabled": "yes"}},
                {"version": 1, "owner": "owner", "project": "T",
                 "archive": {"retention": 1}},
                {"version": 1, "owner": "owner", "project": "T",
                 "lifecycle": {"done_status": "Done", "extra": "X"}},
                {"version": 1, "owner": "owner", "project": "T", "token": "secret"},
            ]
            env = test_env(root)
            for index, data in enumerate(bad_cases):
                with self.subTest(index=index, data=data):
                    path = root / f"bad-{index}.json"
                    self.write_json(path, data)
                    args = {"config": str(path), "owner": None, "project": None,
                            "project_number": None, "project_url": None}
                    with self.assertRaises(TrackWorkError) as ctx:
                        resolve_config(args, cwd=root, env=env)
                    self.assertEqual(ctx.exception.kind, "config_invalid")

    def test_personal_and_organization_project_urls(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = test_env(root)
            for url, expected_owner, expected_number in (
                ("https://github.com/users/alice/projects/12", "alice", 12),
                ("https://github.com/orgs/acme/projects/9", "acme", 9),
            ):
                args = {"config": None, "owner": None, "project": None,
                        "project_number": None, "project_url": url}
                config = resolve_config(args, cwd=root, env=env)
                self.assertEqual((config.owner, config.selector_type, config.selector),
                                 (expected_owner, "number", expected_number))
            args = {"config": None, "owner": "other", "project": None,
                    "project_number": None,
                    "project_url": "https://github.com/orgs/acme/projects/9"}
            with self.assertRaises(TrackWorkError) as ctx:
                resolve_config(args, cwd=root, env=env)
            self.assertEqual(ctx.exception.kind, "config_invalid")


class ReconcileSyncTests(unittest.TestCase):
    def setUp(self):
        self.issue = make_issue("owner/a", 1)
        self.other = make_issue("owner/b", 2)
        self.project = make_project()
        self.issue_map = {self.issue.ref: self.issue, self.other.ref: self.other}
        self.client = FakeClient(self.project, [self.issue, self.other])

    def cfg(self, **kwargs):
        values = dict(owner="owner", selector_type="title", selector="Tracker",
                      tracking_label="work-tracked", sources=[], issue_only=False)
        values.update(kwargs)
        return Config(**values)

    def run_sync(self, specs, dry_run=False, issue_only=False, now=NOW):
        project = None if issue_only else self.client.get_project(self.project.id)
        return reconcile(self.client, self.cfg(issue_only=issue_only), specs, project,
                         dry_run, now=now)

    def test_update_syncs_project_label_and_handover_idempotently(self):
        item = make_spec(
            "owner/a#1", status="In progress", priority="P1", waiting_on="Agent",
            next_action="Implement the change", discussion="https://chat.example/thread/1",
            related=["#2", "owner/b#2"], blockers="Waiting on review",
        )
        dry = self.run_sync([item], dry_run=True)
        self.assertEqual(dry["summary"]["planned"], 1)
        self.assertEqual(self.client.add_calls, 0)
        self.assertEqual(self.client.body_calls, [])
        applied = self.run_sync([item])
        self.assertTrue(applied["ok"])
        self.assertEqual(applied["summary"]["synced"], 1)
        self.assertEqual(self.client.add_calls, 1)
        self.assertEqual(self.client.label_add_calls[0][1], ["work-tracked"])
        body = self.client.issues["owner/a#1"].body
        self.assertEqual(body.count(HANDOVER_START), 1)
        self.assertIn("**Status:** In progress", body)
        self.assertIn("**Next action:** Implement the change", body)
        self.assertIn("**Waiting on:** Agent", body)
        self.assertIn("**Related issues and PRs:** #2, owner/b#2", body)
        self.assertIn("**Outstanding findings or blockers:** Waiting on review", body)
        self.assertNotIn("chat.example", body)
        self.assertEqual(self.project.items[0].values["Discussion"],
                         "https://chat.example/thread/1")
        self.assertEqual(len(self.client.body_calls), 1)
        rerun = self.run_sync([item], now=NOW + timedelta(hours=1))
        self.assertEqual(rerun["summary"]["unchanged"], 1)
        self.assertEqual(self.client.add_calls, 1)
        self.assertEqual(len(self.client.body_calls), 1)
        self.assertEqual(self.client.issues["owner/a#1"].body, body)

    def test_existing_human_content_is_preserved_and_section_updated_in_place(self):
        self.client.issues["owner/a#1"].body = "Human title\n\nHuman text.\n"
        item = make_spec("owner/a#1", status="In progress", waiting_on="Agent",
                         next_action="First action")
        self.run_sync([item])
        first = self.client.issues["owner/a#1"].body
        self.assertTrue(first.startswith("Human title\n\nHuman text.\n"))
        self.client.issues["owner/a#1"].body = first + "Human footer\n"
        self.run_sync([item], now=NOW + timedelta(hours=1))
        self.assertEqual(self.client.issues["owner/a#1"].body, first + "Human footer\n")
        updated = make_spec("owner/a#1", status="Review", waiting_on="Owner",
                            next_action="Review PR", blockers="Awaiting review")
        self.run_sync([updated], now=NOW + timedelta(hours=2))
        body = self.client.issues["owner/a#1"].body
        self.assertTrue(body.startswith("Human title\n\nHuman text.\n"))
        self.assertTrue(body.endswith("Human footer\n"))
        self.assertEqual(body.count(HANDOVER_START), 1)
        self.assertIn("**Status:** Review", body)
        self.assertIn("**Outstanding findings or blockers:** Awaiting review", body)

    def test_malformed_handover_markers_fail_before_mutations(self):
        self.client.issues["owner/a#1"].body = f"{HANDOVER_START}\nbroken\n"
        item = make_spec("owner/a#1", status="In progress", waiting_on="Agent",
                         next_action="Act")
        with self.assertRaises(TrackWorkError) as ctx:
            self.run_sync([item])
        self.assertEqual(ctx.exception.kind, "handover_malformed")
        self.assertEqual((self.client.add_calls, self.client.label_add_calls,
                          self.client.body_calls), (0, [], []))

    def test_custom_tracking_label_and_existing_label(self):
        self.client.repo_labels["owner/a"] = {"custom-track"}
        self.client.issues["owner/a#1"].labels = ["custom-track"]
        config = self.cfg(tracking_label="custom-track")
        project = self.client.get_project(self.project.id)
        report = reconcile(self.client, config, [make_spec(
            "owner/a#1", status="In progress", waiting_on="Agent", next_action="Act"
        )], project, False, now=NOW)
        self.assertTrue(report["ok"])
        self.assertEqual(self.client.label_add_calls, [])
        self.assertEqual(len(self.client.body_calls), 1)

    def test_issue_only_updates_without_project_or_project_writes(self):
        spec_item = make_spec("owner/a#1", status="In progress", waiting_on="Agent",
                              next_action="Act")
        report = self.run_sync([spec_item], issue_only=True)
        self.assertTrue(report["ok"])
        self.assertFalse(report["partial"])
        self.assertIsNone(self.client.lookup)
        self.assertEqual(self.client.add_calls, 0)
        self.assertEqual(report["results"][0]["project"]["action"], "skipped_issue_only")
        self.assertEqual(report["results"][0]["issue_metadata"]["action"], "updated")
        self.assertIn("**Status:** In progress", self.client.issues["owner/a#1"].body)
        self.assertIn("work-tracked", self.client.issues["owner/a#1"].labels)

    def test_project_permission_requires_explicit_issue_only_retry(self):
        self.project.viewer_can_update = False
        item = make_spec("owner/a#1", status="In progress", waiting_on="Agent",
                         next_action="Act")
        with self.assertRaises(TrackWorkError) as ctx:
            self.run_sync([item])
        self.assertEqual(ctx.exception.kind, "permission_denied")
        self.assertEqual((self.client.add_calls, self.client.body_calls), (0, []))
        retry = self.run_sync([item], issue_only=True)
        self.assertTrue(retry["ok"])
        self.assertEqual(len(self.client.body_calls), 1)

    def test_privacy_rejects_public_credentials_and_private_links(self):
        cases = [
            make_spec("owner/a#1", status="In progress", waiting_on="Agent",
                      next_action="See https://chat.example/private-thread"),
            make_spec("owner/a#1", status="In progress", waiting_on="Agent",
                      next_action="Use token ghp_abcdefghijklmnopqrstuvwxyz"),
            make_spec("owner/a#1", status="In progress", waiting_on="Agent",
                      next_action="Act", blockers="Contact owner@example.com"),
        ]
        for item in cases:
            with self.subTest(next_action=item.fields.get("next_action"),
                              blockers=item.blockers):
                with self.assertRaises(TrackWorkError) as ctx:
                    self.run_sync([item])
                self.assertEqual(ctx.exception.kind, "privacy_violation")
                self.assertEqual((self.client.add_calls, self.client.body_calls), (0, []))
        self.client.issues["owner/a#1"].repo_private = True
        private_item = make_spec("owner/a#1", status="In progress", waiting_on="Agent",
                                 next_action="See https://chat.example/thread")
        report = self.run_sync([private_item])
        self.assertTrue(report["ok"])
        self.assertIn("chat.example", self.client.issues["owner/a#1"].body)
        self.client.issues["owner/b#2"].repo_private = True
        private_secret = make_spec("owner/b#2", status="In progress", waiting_on="Agent",
                                   next_action="Use ghp_abcdefghijklmnopqrstuvwxyz")
        with self.assertRaises(TrackWorkError) as ctx:
            self.run_sync([private_secret])
        self.assertEqual(ctx.exception.kind, "privacy_violation")

    def test_related_and_blockers_can_be_cleared(self):
        item = make_spec("owner/a#1", status="In progress", waiting_on="Agent",
                         next_action="Act", related=["#2"], blockers="Blocker")
        self.run_sync([item])
        cleared = make_spec("owner/a#1", status="In progress", waiting_on="Agent",
                            next_action="Act", related=[], blockers="")
        self.run_sync([cleared])
        body = self.client.issues["owner/a#1"].body
        self.assertIn("**Related issues and PRs:** None recorded", body)
        self.assertIn("**Outstanding findings or blockers:** None recorded", body)

    def test_partial_update_preserves_unspecified_project_and_handover_fields(self):
        self.run_sync([make_spec("owner/a#1", status="Review", waiting_on="Owner",
                                 next_action="Review PR", related=["#2"],
                                 blockers="Awaiting review")])
        item_id = self.project.items[0].id
        self.client.issues["owner/a#1"].labels.append("work-tracked")
        before = self.client.issues["owner/a#1"].body
        report = self.run_sync([make_spec("owner/a#1", next_action="Address comments")])
        self.assertTrue(report["ok"])
        values = self.client.project.items[0].values
        self.assertEqual(values["Status"], "Review")
        self.assertEqual(values["Waiting on"], "Owner")
        self.assertEqual(values["Next action"], "Address comments")
        body = self.client.issues["owner/a#1"].body
        self.assertIn("**Status:** Review", body)
        self.assertIn("**Waiting on:** Owner", body)
        self.assertIn("**Next action:** Address comments", body)
        self.assertIn("**Related issues and PRs:** #2", body)
        self.assertNotEqual(body, before)
        self.assertEqual(self.client.project.items[0].id, item_id)

    def test_state_rules_for_reopened_completed_not_planned_and_archived(self):
        closed = make_issue("owner/c", 3, state="CLOSED", state_reason="COMPLETED",
                            closed_at="2026-12-01T00:00:00Z")
        not_planned = make_issue("owner/d", 4, state="CLOSED", state_reason="NOT_PLANNED")
        reopened = make_issue("owner/e", 5, state="OPEN", state_reason="REOPENED")
        for issue in (closed, not_planned, reopened):
            self.client.issues[issue.ref] = issue
        self.project.items.append(ItemStub("archived-1", reopened, {"Status": "Done"},
                                           archived=True))
        open_done = make_spec("owner/a#1", status="Done", waiting_on="Agent",
                              next_action="Act")
        not_planned_done = make_spec("owner/d#4", status="Done", waiting_on="Agent",
                                     next_action="Act")
        completed_review = make_spec("owner/c#3", status="Review", waiting_on="Agent",
                                     next_action="Act")
        with self.assertRaises(TrackWorkError):
            self.run_sync([open_done])
        with self.assertRaises(TrackWorkError):
            self.run_sync([not_planned_done])
        with self.assertRaises(TrackWorkError):
            self.run_sync([completed_review])
        report = self.run_sync([make_spec(
            "owner/e#5", status="In progress", waiting_on="Agent", next_action="Resume"
        )])
        self.assertTrue(report["ok"])
        self.assertEqual(report["results"][0]["project"]["action"], "restored")
        self.assertEqual(self.client.unarchive_calls, ["archived-1"])
        self.assertFalse(self.project.items[-1].archived)
        self.assertEqual(self.project.items[-1].values["Status"], "In progress")
        self.assertEqual(self.client.add_calls, 0)

    def test_ambiguous_and_partial_writes_report_evidence_and_retry_safely(self):
        self.client.fail_add_ambiguous_once = True
        self.client.ambiguous_set_fields.add("Next action")
        self.client.fail_label_ambiguous_once = True
        self.client.fail_body_ambiguous_once = True
        item = make_spec("owner/a#1", status="In progress", waiting_on="Agent",
                         next_action="Act")
        report = self.run_sync([item])
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["project_added"], 1)
        self.assertEqual(report["summary"]["labels_added"], 1)
        self.assertEqual(report["summary"]["handovers_updated"], 1)
        self.assertEqual(self.client.add_calls, 1)
        self.assertIn("**Next action:** Act", self.client.issues["owner/a#1"].body)

    def test_project_write_failure_is_partial_then_retry_converges(self):
        self.client.fail_set_fields.add("Waiting on")
        item = make_spec("owner/a#1", status="In progress", waiting_on="Agent",
                         next_action="Act")
        report = self.run_sync([item])
        self.assertFalse(report["ok"])
        self.assertTrue(report["partial"])
        self.assertEqual(report["results"][0]["sync_status"], "partial")
        self.assertTrue(any(e["stage"] == "project" for e in report["errors"]))
        self.assertIn("**Status:** In progress", self.client.issues["owner/a#1"].body)
        self.assertEqual(self.client.add_calls, 1)
        retry = self.run_sync([item])
        self.assertTrue(retry["ok"])
        self.assertEqual(self.project.items[0].values["Waiting on"], "Agent")
        self.assertEqual(self.client.add_calls, 1)

    def test_issue_permission_failure_is_explicit_partial_with_retry(self):
        self.client.fail_label_permission = True
        item = make_spec("owner/a#1", status="In progress", waiting_on="Agent",
                         next_action="Act")
        report = self.run_sync([item])
        self.assertFalse(report["ok"])
        self.assertTrue(report["partial"])
        stages = [entry["stage"] for entry in report["errors"]]
        self.assertEqual(stages, ["issue_label"])
        self.assertIn("**Status:** In progress", self.client.issues["owner/a#1"].body)
        self.client.fail_label_permission = False
        retry = self.run_sync([item])
        self.assertTrue(retry["ok"])
        self.assertIn("work-tracked", self.client.issues["owner/a#1"].labels)

    def test_ambiguous_unarchive_and_concurrent_human_edit_are_safe(self):
        reopened = make_issue("owner/e", 5, state="OPEN", state_reason="REOPENED",
                              body="Human intro\n")
        self.client.issues[reopened.ref] = reopened
        self.project.items.append(ItemStub("archived-1", reopened, {"Status": "Done"},
                                           archived=True))
        self.client.fail_unarchive_ambiguous_once = True

        def add_human_edit(client):
            issue = client.issues[reopened.ref]
            issue.body = issue.body + "Concurrent human edit\n"

        self.client.get_issue_hook = add_human_edit
        item = make_spec("owner/e#5", status="In progress", waiting_on="Agent",
                         next_action="Resume")
        report = self.run_sync([item])
        self.assertTrue(report["ok"])
        body = self.client.issues[reopened.ref].body
        self.assertIn("Human intro", body)
        self.assertIn("Concurrent human edit", body)
        self.assertEqual(body.count(HANDOVER_START), 1)
        self.assertFalse(self.project.items[-1].archived)

    def test_dry_run_and_missing_issue_do_not_mutate(self):
        dry = self.run_sync([make_spec(
            "owner/a#1", status="In progress", waiting_on="Agent", next_action="Act"
        )], dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertEqual(dry["results"][0]["sync_status"], "planned")
        self.assertEqual(self.client.add_calls, 0)
        missing = make_spec("owner/missing#9", status="Backlog")
        with self.assertRaises(TrackWorkError) as ctx:
            self.run_sync([missing])
        self.assertEqual(ctx.exception.kind, "issue_not_found")
        self.assertEqual(self.client.add_calls, 0)

    def _seed_item_with_handover(self, values, handover):
        issue = self.client.issues["owner/a#1"]
        issue.labels = ["work-tracked"]
        issue.body = f"Human intro\n\n{handover}"
        item = ItemStub("item-a", issue, values)
        self.project.items.append(item)
        return issue, item

    def test_partial_issue_only_sync_conflicts_then_explicit_resolution(self):
        issue, item = self._seed_item_with_handover(
            {"Status": "In progress", "Next action": "Old action", "Waiting on": "Agent"},
            handover_body(status="In progress", next_action="Old action",
                          waiting_on="Agent", last_update="2026-12-20T00:00:00Z"),
        )
        issue_only = self.run_sync([
            make_spec("owner/a#1", status="Review", waiting_on="Owner",
                      next_action="New action")
        ], issue_only=True, now=NOW)
        self.assertTrue(issue_only["ok"])
        self.assertEqual(self.client.set_calls, [])
        self.assertIn("**Status:** Review", issue.body)
        self.client.set_calls.clear()
        self.client.body_calls.clear()
        self.client.label_add_calls.clear()
        conflict_spec = make_spec("owner/a#1")
        conflict_time = NOW + timedelta(hours=1)
        with self.assertRaises(TrackWorkError) as ctx:
            self.run_sync([conflict_spec], now=conflict_time)
        self.assertEqual(ctx.exception.kind, "reconciliation_conflict")
        self.assertIn("No writes were made", ctx.exception.message)
        self.assertEqual((self.client.add_calls, self.client.set_calls,
                          self.client.body_calls, self.client.label_add_calls),
                         (0, [], [], []))
        explicit = make_spec(
            "owner/a#1", status="Review", waiting_on="Owner", next_action="New action"
        )
        report = self.run_sync([explicit], now=NOW + timedelta(hours=2))
        self.assertTrue(report["ok"])
        values = self.project.items[0].values
        self.assertEqual(values["Status"], "Review")
        self.assertEqual(values["Next action"], "New action")
        self.assertEqual(values["Waiting on"], "Owner")
        self.assertEqual({call[0] for call in self.client.set_calls},
                         {"Status", "Next action", "Waiting on"})
        self.assertEqual(self.client.body_calls, [])
        self.assertIn("Human intro", self.client.issues["owner/a#1"].body)
        self.client.set_calls.clear()
        self.client.body_calls.clear()
        rerun = self.run_sync([make_spec("owner/a#1")], now=NOW + timedelta(hours=3))
        self.assertTrue(rerun["ok"])
        self.assertEqual(rerun["summary"]["unchanged"], 1)
        self.assertEqual((self.client.set_calls, self.client.body_calls), ([], []))

    def test_unrelated_handover_update_does_not_override_stale_project_value(self):
        issue, item = self._seed_item_with_handover(
            {"Status": "Review", "Next action": "Act", "Waiting on": "Agent"},
            handover_body(status="In progress", next_action="Act", waiting_on="Agent",
                          related="#99", last_update="2027-01-01T00:00:00Z"),
        )
        conflict_spec = make_spec("owner/a#1")
        with self.assertRaises(TrackWorkError) as ctx:
            self.run_sync([conflict_spec])
        self.assertEqual(ctx.exception.kind, "reconciliation_conflict")
        self.assertIn("Status", ctx.exception.message)
        self.assertNotIn("Next action", ctx.exception.message)
        self.assertNotIn("Waiting on", ctx.exception.message)
        self.assertEqual((self.client.add_calls, self.client.set_calls,
                          self.client.body_calls, self.client.label_add_calls),
                         (0, [], [], []))
        self.assertEqual(item.values["Status"], "Review")
        self.assertIn("**Status:** In progress", self.client.issues["owner/a#1"].body)
        report = self.run_sync([make_spec("owner/a#1", status="Review")])
        self.assertTrue(report["ok"])
        self.assertEqual(self.client.set_calls, [])
        body = self.client.issues["owner/a#1"].body
        self.assertIn("**Status:** Review", body)
        self.assertIn("**Related issues and PRs:** #99", body)
        self.assertEqual(self.client.body_calls[-1][1], body)

    def test_matching_values_and_missing_sides_reconcile_without_timestamps(self):
        issue, item = self._seed_item_with_handover(
            {"Status": "Review", "Waiting on": "Agent"},
            handover_body(status="Review", next_action="From handover",
                          waiting_on="None recorded"),
        )
        report = self.run_sync([make_spec("owner/a#1")])
        self.assertTrue(report["ok"])
        self.assertEqual(item.values["Status"], "Review")
        self.assertEqual(item.values["Next action"], "From handover")
        self.assertEqual(item.values["Waiting on"], "Agent")
        self.assertEqual(self.client.set_calls,
                         [("Next action", "From handover", item.id)])
        body = self.client.issues["owner/a#1"].body
        self.assertIn("**Next action:** From handover", body)
        self.assertIn("**Waiting on:** Agent", body)
        self.client.set_calls.clear()
        self.client.body_calls.clear()
        rerun = self.run_sync([make_spec("owner/a#1")])
        self.assertTrue(rerun["ok"])
        self.assertEqual((self.client.set_calls, self.client.body_calls), ([], []))

    def test_conflict_diagnostics_include_values_and_explicit_options(self):
        issue, item = self._seed_item_with_handover(
            {"Status": "Review", "Next action": "Project action", "Waiting on": "Owner"},
            handover_body(status="In progress", next_action="Handover action",
                          waiting_on="Agent"),
        )
        original_body = issue.body
        conflict_spec = make_spec("owner/a#1")
        with self.assertRaises(TrackWorkError) as ctx:
            self.run_sync([conflict_spec])
        message = ctx.exception.message
        self.assertEqual(ctx.exception.kind, "reconciliation_conflict")
        self.assertEqual(ctx.exception.exit_code, 2)
        for expected in (
            "Status", "Next action", "Waiting on",
            "project='Review'", "handover='In progress'",
            "project='Project action'", "handover='Handover action'",
            "project='Owner'", "handover='Agent'",
            "--status", "--next-action", "--waiting-on",
            "reconcile plan key", "No writes were made",
        ):
            self.assertIn(expected, message)
        self.assertEqual((self.client.add_calls, self.client.set_calls,
                          self.client.body_calls, self.client.label_add_calls),
                         (0, [], [], []))
        self.assertEqual(issue.body, original_body)
        self.assertEqual(item.values["Status"], "Review")

    def test_unchanged_reconciliation_is_write_free(self):
        issue, _item = self._seed_item_with_handover(
            {"Status": "In progress", "Next action": "Act", "Waiting on": "Agent"},
            handover_body(status="In progress", next_action="Act", waiting_on="Agent",
                          last_update="2027-01-01T00:00:00Z"),
        )
        before = issue.body
        report = self.run_sync([make_spec("owner/a#1")], now=NOW + timedelta(hours=1))
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["unchanged"], 1)
        self.assertEqual((self.client.add_calls, self.client.set_calls,
                          self.client.body_calls, self.client.label_add_calls),
                         (0, [], [], []))
        self.assertEqual(issue.body, before)

    def test_partial_handover_write_failure_recovers_on_retry(self):
        item = make_spec("owner/a#1", status="Review", waiting_on="Agent",
                         next_action="Act")
        self.client.fail_body_permission = True
        failed = self.run_sync([item])
        self.assertFalse(failed["ok"])
        self.assertTrue(failed["partial"])
        self.assertEqual(failed["results"][0]["sync_status"], "partial")
        self.assertTrue(any(entry["stage"] == "issue_handover"
                            for entry in failed["errors"]))
        self.assertEqual(self.project.items[0].values["Status"], "Review")
        self.assertEqual(self.client.body_calls, [])
        self.client.fail_body_permission = False
        retry = self.run_sync([item])
        self.assertTrue(retry["ok"])
        self.assertIn("**Status:** Review", self.client.issues["owner/a#1"].body)
        self.assertEqual(self.client.add_calls, 1)

    def test_concurrent_human_edit_between_read_and_write_fails_closed(self):
        issue = self.client.issues["owner/a#1"]
        issue.labels = ["work-tracked"]
        issue.body = "Human intro\n"

        def human_edit(client):
            client.issues["owner/a#1"].body += "Concurrent human edit\n"

        self.client.get_issue_hook_at = 2
        self.client.get_issue_hook_at_hook = human_edit
        item = make_spec("owner/a#1", status="Review", waiting_on="Owner",
                         next_action="Review change")
        report = self.run_sync([item], issue_only=True)
        self.assertFalse(report["ok"])
        self.assertEqual(self.client.body_calls, [])
        errors = report["errors"]
        self.assertTrue(any(entry["kind"] == "concurrent_edit" for entry in errors))
        body = self.client.issues["owner/a#1"].body
        self.assertEqual(body, "Human intro\nConcurrent human edit\n")
        retry = self.run_sync([item], issue_only=True)
        self.assertTrue(retry["ok"])
        body = self.client.issues["owner/a#1"].body
        self.assertIn("Human intro\nConcurrent human edit\n", body)
        self.assertIn("**Status:** Review", body)
        self.assertEqual(body.count(HANDOVER_START), 1)

    def test_concurrent_agent_update_and_malformed_markers_fail_closed(self):
        issue = self.client.issues["owner/a#1"]
        issue.labels = ["work-tracked"]
        original = handover_body(status="In progress", next_action="Act",
                                 waiting_on="Agent")
        issue.body = f"Human intro\n\n{original}\n"

        def other_agent(client):
            current = client.issues["owner/a#1"]
            current.body = current.body.replace(
                "**Status:** In progress", "**Status:** Blocked"
            )

        self.client.get_issue_hook_at = 2
        self.client.get_issue_hook_at_hook = other_agent
        report = self.run_sync([
            make_spec("owner/a#1", status="Review", waiting_on="Owner",
                      next_action="Act")
        ], issue_only=True)
        self.assertFalse(report["ok"])
        self.assertEqual(self.client.body_calls, [])
        self.assertTrue(any(entry["kind"] == "concurrent_edit"
                            for entry in report["errors"]))
        self.assertIn("**Status:** Blocked", self.client.issues["owner/a#1"].body)
        self.assertNotIn("**Status:** Review", self.client.issues["owner/a#1"].body)

        def corrupt_markers(client):
            current = client.issues["owner/a#1"]
            current.body += f"\n{HANDOVER_START}\n"

        self.client.issue_get_count = 0
        self.client.get_issue_hook_at = 2
        self.client.get_issue_hook_at_hook = corrupt_markers
        report = self.run_sync([
            make_spec("owner/a#1", status="Review", waiting_on="Owner",
                      next_action="Act")
        ], issue_only=True)
        self.assertFalse(report["ok"])
        self.assertEqual(self.client.body_calls, [])
        self.assertTrue(any(entry["kind"] == "handover_malformed"
                            for entry in report["errors"]))


class MaintainTests(unittest.TestCase):
    def setUp(self):
        self.project = make_project()
        self.client = FakeClient(self.project, [])
        self.config = Config("owner", "title", "Tracker", "work-tracked", [], False)

    def iso_days_ago(self, days):
        return (NOW - timedelta(days=days)).isoformat().replace("+00:00", "Z")

    def add_item(self, number, state, reason, closed_at, values,
                 archived=False, body=""):
        issue = make_issue("owner/repo", number, state=state, state_reason=reason,
                           closed_at=closed_at, body=body)
        self.client.issues[issue.ref] = issue
        self.project.items.append(ItemStub(f"item-{number}", issue, values, archived))
        return issue

    def run_maintain(self, dry_run=False, archive_days=14, now=NOW):
        return maintain(self.client, self.client.get_project(self.project.id),
                        dry_run, archive_days, now=now)

    def test_completed_items_mark_done_and_archive_only_after_window(self):
        self.add_item(1, "CLOSED", "COMPLETED", self.iso_days_ago(20), {"Status": "Done"})
        self.add_item(2, "CLOSED", "COMPLETED", self.iso_days_ago(14), {"Status": "Done"})
        self.add_item(3, "CLOSED", "COMPLETED", self.iso_days_ago(13), {"Status": "Done"})
        self.add_item(4, "CLOSED", "COMPLETED", self.iso_days_ago(30), {"Status": "Blocked"})
        self.add_item(5, "CLOSED", "COMPLETED", self.iso_days_ago(5), {"Status": "Backlog"})
        self.add_item(6, "CLOSED", "NOT_PLANNED", self.iso_days_ago(30), {"Status": "Backlog"})
        self.add_item(7, "OPEN", None, None, {"Status": "Done"})
        self.add_item(8, "CLOSED", "COMPLETED", None, {"Status": "Done"})
        self.add_item(9, "CLOSED", "COMPLETED", self.iso_days_ago(90),
                      {"Status": "Done"}, archived=True)
        dry = self.run_maintain(dry_run=True)
        self.assertEqual(dry["summary"], {
            "marked_done": 2, "archived": 3, "restored": 1, "skipped": 2,
            "handovers_updated": 9, "project_fields_updated": 0,
            "corrected": 0, "failed": 0,
        })
        self.assertEqual((self.client.set_calls, self.client.archive_calls), ([], []))
        applied = self.run_maintain()
        self.assertEqual(applied["summary"], {
            "marked_done": 2, "archived": 3, "restored": 1, "skipped": 2,
            "handovers_updated": 9, "project_fields_updated": 0,
            "corrected": 0, "failed": 0,
        })
        archived = sorted(i.id for i in self.project.items if i.archived)
        self.assertEqual(archived, ["item-1", "item-2", "item-4", "item-9"])
        self.assertEqual(self.project.items[3].values["Status"], "Done")
        self.assertEqual(self.project.items[4].values["Status"], "Done")
        self.assertEqual(self.project.items[6].values["Status"], "Backlog")
        self.assertFalse(self.project.items[5].archived)
        self.assertEqual(self.client.issues["owner/repo#7"].state, "OPEN")

    def test_reopened_archived_item_restores_project_and_handover(self):
        handover = (
            f"{HANDOVER_START}\n## Agent-managed work handover\n\n"
            "- **Status:** Done\n- **Next action:** Resume work\n"
            "- **Waiting on:** Agent\n- **Related issues and PRs:** None recorded\n"
            "- **Outstanding findings or blockers:** None recorded\n"
            f"- **Last meaningful update:** 2026-12-20T00:00:00Z\n{HANDOVER_END}\n"
        )
        issue = self.add_item(10, "OPEN", "REOPENED", None, {"Status": "Done"},
                              archived=True, body=f"Human intro\n\n{handover}")
        report = self.run_maintain()
        self.assertEqual(report["summary"]["restored"], 1)
        self.assertEqual(self.client.unarchive_calls, ["item-10"])
        self.assertFalse(self.project.items[-1].archived)
        self.assertEqual(self.project.items[-1].values["Status"], "Backlog")
        body = self.client.issues[issue.ref].body
        self.assertIn("Human intro", body)
        self.assertIn("**Status:** Backlog", body)
        self.assertIn("**Next action:** Resume work", body)
        self.assertEqual(body.count(HANDOVER_START), 1)

    def test_idempotent_rerun_and_configurable_window(self):
        self.add_item(1, "CLOSED", "COMPLETED", self.iso_days_ago(20), {"Status": "Done"})
        dry = self.run_maintain(dry_run=True, archive_days=30)
        self.assertEqual(dry["summary"]["archived"], 0)
        first = self.run_maintain(archive_days=30)
        self.assertEqual(first["summary"]["archived"], 0)
        second = self.run_maintain(archive_days=30)
        self.assertEqual(second["summary"]["archived"], 0)
        with self.assertRaises(TrackWorkError):
            maintain(self.client, self.project, True, -1, now=NOW)

    def test_native_done_with_stale_handover_is_corrected_even_when_archived(self):
        issue = self.add_item(
            1, "CLOSED", "COMPLETED", self.iso_days_ago(20),
            {"Status": "Done", "Next action": "Ship it", "Waiting on": "Agent"},
            archived=True,
            body="Human intro\n\n" + handover_body(
                status="In progress", next_action="Ship it", waiting_on="Agent",
                last_update="2026-12-01T00:00:00Z",
            ),
        )
        report = self.run_maintain()
        self.assertTrue(report["ok"])
        body = self.client.issues[issue.ref].body
        self.assertIn("Human intro", body)
        self.assertIn("**Status:** Done", body)
        self.assertIn("**Next action:** Ship it", body)
        self.assertEqual(self.client.set_calls, [])
        self.assertEqual(self.client.archive_calls, [])
        self.assertEqual(report["summary"]["handovers_updated"], 1)
        before = (list(self.client.set_calls), list(self.client.archive_calls),
                  list(self.client.body_calls))
        rerun = self.run_maintain()
        self.assertTrue(rerun["ok"])
        self.assertEqual(before, (self.client.set_calls, self.client.archive_calls,
                                  self.client.body_calls))

    def test_failed_handover_update_remains_discoverable_and_retryable(self):
        issue = self.add_item(
            1, "CLOSED", "COMPLETED", self.iso_days_ago(20),
            {"Status": "In progress"}, body="Human intro\n",
        )
        self.client.fail_body_permission = True
        failed = self.run_maintain()
        self.assertFalse(failed["ok"])
        self.assertEqual(self.project.items[0].values["Status"], "Done")
        self.assertEqual(self.client.archive_calls, [])
        self.assertEqual(self.client.body_calls, [])
        self.assertTrue(any(entry["stage"] == "issue_handover"
                            for entry in failed["errors"]))
        still_failing = self.run_maintain()
        self.assertFalse(still_failing["ok"])
        self.assertTrue(any(entry["stage"] == "issue_handover"
                            for entry in still_failing["errors"]))
        self.assertEqual(self.client.archive_calls, [])
        self.client.fail_body_permission = False
        recovered = self.run_maintain()
        self.assertTrue(recovered["ok"])
        self.assertEqual(self.client.archive_calls, [self.project.items[0].id])
        body = self.client.issues[issue.ref].body
        self.assertIn("Human intro", body)
        self.assertIn("**Status:** Done", body)
        before = (list(self.client.set_calls), list(self.client.archive_calls),
                  list(self.client.body_calls))
        final = self.run_maintain()
        self.assertTrue(final["ok"])
        self.assertEqual(before, (self.client.set_calls, self.client.archive_calls,
                                  self.client.body_calls))

    def test_closed_not_planned_done_is_corrected_and_never_archived(self):
        issue = self.add_item(
            1, "CLOSED", "NOT_PLANNED", self.iso_days_ago(30),
            {"Status": "Done", "Next action": "Drop", "Waiting on": "Agent"},
            body="Human intro\n\n" + handover_body(
                status="Done", next_action="Drop", waiting_on="Agent",
                last_update="2026-12-01T00:00:00Z",
            ),
        )
        report = self.run_maintain()
        self.assertTrue(report["ok"])
        item = self.project.items[0]
        self.assertEqual(item.values["Status"], "Backlog")
        body = self.client.issues[issue.ref].body
        self.assertIn("Human intro", body)
        self.assertIn("**Status:** Backlog", body)
        self.assertNotIn("**Status:** Done", body)
        self.assertEqual(self.client.archive_calls, [])
        self.assertFalse(item.archived)
        self.assertEqual(report["summary"]["corrected"], 1)
        before = (list(self.client.set_calls), list(self.client.archive_calls),
                  list(self.client.body_calls))
        rerun = self.run_maintain()
        self.assertTrue(rerun["ok"])
        self.assertEqual(before, (self.client.set_calls, self.client.archive_calls,
                                  self.client.body_calls))
        self.assertFalse(item.archived)

    def test_reopened_native_status_with_stale_done_handover_is_corrected(self):
        issue = self.add_item(
            1, "OPEN", "REOPENED", None,
            {"Status": "In progress", "Next action": "Resume", "Waiting on": "Agent"},
            body="Human intro\n\n" + handover_body(
                status="Done", next_action="Resume", waiting_on="Agent",
                last_update="2026-12-01T00:00:00Z",
            ),
        )
        report = self.run_maintain()
        self.assertTrue(report["ok"])
        self.assertEqual(self.client.set_calls, [])
        self.assertEqual(self.client.archive_calls, [])
        body = self.client.issues[issue.ref].body
        self.assertIn("**Status:** In progress", body)
        self.assertNotIn("**Status:** Done", body)
        self.assertIn("Human intro", body)
        before = list(self.client.body_calls)
        rerun = self.run_maintain()
        self.assertTrue(rerun["ok"])
        self.assertEqual(self.client.body_calls, before)

    def test_maintenance_concurrent_human_edit_fails_closed_then_retries(self):
        issue = self.add_item(
            1, "OPEN", "REOPENED", None,
            {"Status": "In progress", "Next action": "Resume", "Waiting on": "Agent"},
            body="Human intro\n\n" + handover_body(
                status="Done", next_action="Resume", waiting_on="Agent",
                last_update="2026-12-01T00:00:00Z",
            ),
        )

        def human_edit(client):
            client.issues["owner/repo#1"].body += "Concurrent human edit\n"

        self.client.get_issue_hook = human_edit
        failed = self.run_maintain()
        self.assertFalse(failed["ok"])
        self.assertTrue(any(entry["kind"] == "concurrent_edit"
                            for entry in failed["errors"]))
        self.assertEqual(self.client.body_calls, [])
        body = self.client.issues[issue.ref].body
        self.assertIn("Concurrent human edit", body)
        self.assertIn("**Status:** Done", body)
        retry = self.run_maintain()
        self.assertTrue(retry["ok"])
        body = self.client.issues[issue.ref].body
        self.assertIn("Concurrent human edit", body)
        self.assertIn("**Status:** In progress", body)
        self.assertEqual(body.count(HANDOVER_START), 1)

    def test_maintenance_conflict_fails_closed_and_explicit_reconcile_recovers(self):
        issue = self.add_item(
            1, "OPEN", None, None,
            {"Status": "Review", "Next action": "Act", "Waiting on": "Agent"},
            body="Human intro\n\n" + handover_body(
                status="In progress", next_action="Act", waiting_on="Agent",
                last_update="2027-01-01T00:00:00Z",
            ),
        )
        original_body = self.client.issues[issue.ref].body
        report = self.run_maintain()
        self.assertFalse(report["ok"])
        errors = report["errors"]
        self.assertTrue(any(entry["kind"] == "reconciliation_conflict"
                            for entry in errors))
        message = next(entry["message"] for entry in errors
                       if entry["kind"] == "reconciliation_conflict")
        self.assertIn("Status", message)
        self.assertIn("--status", message)
        self.assertIn("No writes were made", message)
        self.assertEqual((self.client.set_calls, self.client.body_calls,
                          self.client.archive_calls), ([], [], []))
        self.assertEqual(self.client.issues[issue.ref].body, original_body)
        self.assertEqual(self.project.items[0].values["Status"], "Review")
        resolved = reconcile(
            self.client, self.config,
            [make_spec("owner/repo#1", status="Review")],
            self.client.get_project(self.project.id), False, now=NOW,
        )
        self.assertTrue(resolved["ok"])
        self.assertEqual(self.client.set_calls, [])
        self.assertIn("**Status:** Review",
                      self.client.issues[issue.ref].body)
        before = (list(self.client.set_calls), list(self.client.body_calls))
        final = self.run_maintain()
        self.assertTrue(final["ok"])
        self.assertEqual(before, (self.client.set_calls, self.client.body_calls))


class CustomProjectConfigTests(unittest.TestCase):
    def setUp(self):
        self.issue = make_issue("owner/a", 1)
        self.project = make_custom_project()
        self.client = FakeClient(self.project, [self.issue])
        self.config = custom_config()

    def run_sync(self, specs, config=None, dry_run=False):
        active = config or self.config
        project = None if active.issue_only else self.client.get_project(self.project.id)
        return reconcile(self.client, active, specs, project, dry_run, now=NOW)

    def test_custom_field_mappings_options_and_handover_reconcile_idempotently(self):
        spec = make_spec(
            "owner/a#1", status="Doing", priority="High", waiting_on="Team",
            next_action="Ship", discussion="https://example.com/thread/1",
            related=["#2"], blockers="None",
        )
        report = self.run_sync([spec])
        self.assertTrue(report["ok"])
        values = self.project.items[0].values
        self.assertEqual(values["Workflow"], "Doing")
        self.assertEqual(values["Impact"], "High")
        self.assertEqual(values["Responsible"], "Team")
        self.assertEqual(values["Next step"], "Ship")
        self.assertEqual(values["Notes"], "https://example.com/thread/1")
        self.assertEqual({call[0] for call in self.client.set_calls},
                         {"Workflow", "Impact", "Responsible", "Next step", "Notes"})
        body = self.client.issues["owner/a#1"].body
        self.assertIn("**Status:** Doing", body)
        self.assertIn("**Next action:** Ship", body)
        self.assertIn("**Waiting on:** Team", body)
        self.assertNotIn("example.com/thread", body)
        self.assertEqual(self.client.label_add_calls[0][1], ["custom-track"])
        before = (self.client.add_calls, list(self.client.set_calls),
                  list(self.client.body_calls), list(self.client.label_add_calls))
        rerun = self.run_sync([spec])
        self.assertTrue(rerun["ok"])
        self.assertEqual(rerun["summary"]["unchanged"], 1)
        self.assertEqual(before, (self.client.add_calls, self.client.set_calls,
                                  self.client.body_calls, self.client.label_add_calls))

    def test_custom_option_lists_validate_issue_only_and_project_updates(self):
        invalid_cases = [
            (make_spec("owner/a#1", priority="P1"), "Impact"),
            (make_spec("owner/a#1", waiting_on="Owner"), "Responsible"),
            (make_spec("owner/a#1", status="Review"), "Workflow"),
        ]
        issue_only_config = custom_config(issue_only=True)
        for spec, field_name in invalid_cases:
            with self.subTest(fields=spec.fields):
                with self.assertRaises(TrackWorkError) as ctx:
                    self.run_sync([spec], config=issue_only_config)
                self.assertEqual(ctx.exception.kind, "invalid_option")
                self.assertIn(field_name, ctx.exception.message)
                self.assertIn("configured options", ctx.exception.message)
        valid = make_spec("owner/a#1", status="Doing", priority="Medium",
                          waiting_on="External", next_action="Act")
        issue_only = self.run_sync([valid], config=custom_config(issue_only=True))
        self.assertTrue(issue_only["ok"])
        body = self.client.issues["owner/a#1"].body
        self.assertIn("**Status:** Doing", body)
        self.assertIn("**Waiting on:** External", body)
        self.assertEqual(self.client.set_calls, [])

    def test_custom_lifecycle_statuses_drive_state_rules_and_maintenance(self):
        closed = make_issue("owner/c", 3, state="CLOSED", state_reason="COMPLETED",
                            closed_at=(NOW - timedelta(days=4)).isoformat().replace("+00:00", "Z"))
        not_planned = make_issue("owner/d", 4, state="CLOSED", state_reason="NOT_PLANNED",
                                 closed_at=(NOW - timedelta(days=30)).isoformat().replace("+00:00", "Z"))
        reopened = make_issue("owner/e", 5, state="OPEN", state_reason="REOPENED")
        for issue in (closed, not_planned, reopened):
            self.client.issues[issue.ref] = issue
        self.project.items.extend([
            ItemStub("item-closed", closed, {"Workflow": "Doing"}),
            ItemStub("item-not-planned", not_planned, {"Workflow": "Complete"}),
            ItemStub("item-reopened", reopened, {"Workflow": "Complete"},
                     archived=True),
        ])
        self.client.issues[closed.ref].body = handover_body(
            status="Doing", next_action="Ship", waiting_on="Team"
        )
        self.client.issues[not_planned.ref].body = handover_body(
            status="Complete", next_action="Drop", waiting_on="Team"
        )
        self.client.issues[reopened.ref].body = handover_body(
            status="Complete", next_action="Resume", waiting_on="Team"
        )
        for spec in (
            make_spec("owner/c#3", status="Doing"),
            make_spec("owner/a#1", status="Complete"),
            make_spec("owner/d#4", status="Complete"),
        ):
            with self.subTest(fields=spec.fields):
                with self.assertRaises(TrackWorkError) as ctx:
                    self.run_sync([spec])
                self.assertEqual(ctx.exception.kind, "validation_error")
                self.assertIn("Complete", ctx.exception.message)
        report = maintain(
            self.client, self.client.get_project(self.project.id), False,
            archive_days=None, now=NOW, config=self.config,
        )
        self.assertTrue(report["ok"])
        items = {item.id: item for item in self.project.items}
        self.assertEqual(items["item-closed"].values["Workflow"], "Complete")
        self.assertTrue(items["item-closed"].archived)
        self.assertIn("**Status:** Complete",
                      self.client.issues[closed.ref].body)
        self.assertEqual(items["item-not-planned"].values["Workflow"], "Todo")
        self.assertFalse(items["item-not-planned"].archived)
        self.assertIn("**Status:** Todo",
                      self.client.issues[not_planned.ref].body)
        self.assertEqual(items["item-reopened"].values["Workflow"], "Todo")
        self.assertFalse(items["item-reopened"].archived)
        self.assertIn("**Status:** Todo",
                      self.client.issues[reopened.ref].body)
        disabled_issue = make_issue(
            "owner/f", 6, state="CLOSED", state_reason="COMPLETED",
            closed_at=(NOW - timedelta(days=30)).isoformat().replace("+00:00", "Z"),
        )
        self.client.issues[disabled_issue.ref] = disabled_issue
        self.project.items.append(ItemStub("item-disabled", disabled_issue,
                                           {"Workflow": "Doing"}))
        disabled = maintain(
            self.client, self.client.get_project(self.project.id), False,
            archive_days=None, now=NOW,
            config=custom_config(archive_enabled=False, archive_days=0),
        )
        self.assertTrue(disabled["ok"])
        disabled_item = next(item for item in self.project.items
                             if item.id == "item-disabled")
        self.assertEqual(disabled_item.values["Workflow"], "Complete")
        self.assertFalse(disabled_item.archived)


class CliAndGithubTests(unittest.TestCase):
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
        env = {
            "PATH": f"{temp}{os.pathsep}{os.environ.get('PATH', '')}",
            "FAKE_GH_RESPONSES": json.dumps(responses),
            "FAKE_GH_COUNTER": str(Path(temp) / "counter.json"),
            "FAKE_GH_LOG": str(Path(temp) / "calls.log"),
        }
        return env, Path(temp) / "calls.log"

    def with_env(self, env, callback):
        old = dict(os.environ)
        try:
            os.environ.update(env)
            return callback()
        finally:
            os.environ.clear()
            os.environ.update(old)

    def assert_error(self, kind, callback):
        with self.assertRaises(TrackWorkError) as ctx:
            callback()
        self.assertEqual(ctx.exception.kind, kind)
        return ctx.exception

    def test_gh_client_maps_errors_and_success_without_leaking_secrets(self):
        with tempfile.TemporaryDirectory() as temp:
            env, log = self.fake_gh(temp, [
                {"returncode": 1, "stdout": json.dumps({
                    "errors": [{"type": "INSUFFICIENT_SCOPES",
                                "message": "token missing read:project"}]})},
            ])
            error = self.with_env(env, lambda: self.capture_error(
                lambda: GhClient().graphql("query X { viewer { login } }", {"x": 1})
            ))
            self.assertEqual((error.kind, error.exit_code), ("permission_denied", 3))
            self.assertNotIn("read:project", error.message)
            self.assertIn('"x": 1', log.read_text(encoding="utf-8"))
            env, _ = self.fake_gh(temp, [{"returncode": 0, "stdout": "not json"}])
            error = self.with_env(env, lambda: self.capture_error(
                lambda: GhClient().graphql("query X { viewer { login } }", {})
            ))
            self.assertEqual(error.kind, "malformed_response")
            env, _ = self.fake_gh(temp, [{"returncode": 0, "stdout": json.dumps(
                {"data": {"viewer": {"login": "u"}}})}])
            data = self.with_env(env, lambda: GhClient().graphql(
                "query X { viewer { login } }", {}))
            self.assertEqual(data["viewer"]["login"], "u")
            error = self.with_env(env, lambda: self.capture_error(
                lambda: GhClient(gh_bin=str(Path(temp) / "missing")).graphql("q", {})
            ))
            self.assertEqual(error.kind, "gh_unavailable")

    def capture_error(self, callback):
        try:
            callback()
        except TrackWorkError as exc:
            return exc
        self.fail("expected TrackWorkError")

    def test_project_items_query_avoids_aggregate_timestamp_authority(self):
        self.assertNotIn("updatedAt", PROJECT_ITEMS_QUERY)

    def test_gh_client_parses_item_values_without_timestamp_authority(self):
        item = GhClient._parse_item({
            "id": "item-1", "isArchived": False,
            "content": {
                "__typename": "Issue", "id": "issue-1", "number": 1,
                "title": "Issue", "url": "https://github.com/o/r/issues/1",
                "state": "OPEN", "stateReason": None, "closed": False,
                "closedAt": None, "repository": {"nameWithOwner": "o/r"},
            },
            "fieldValues": {"nodes": [
                {"__typename": "ProjectV2ItemFieldSingleSelectValue",
                 "name": "Review", "optionId": "opt",
                 "field": {"name": "Status"}},
                {"__typename": "ProjectV2ItemFieldTextValue",
                 "text": "Check",
                 "field": {"name": "Next action"}},
            ]},
        })
        self.assertEqual(item.values["Status"], "Review")
        self.assertEqual(item.values["Next action"], "Check")
        self.assertFalse(hasattr(item, "updated_at"))
        self.assertFalse(hasattr(item, "field_updated_at"))

    def test_gh_client_pagination_ambiguity_and_org_fallback(self):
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
            env, log = self.fake_gh(temp, [
                {"returncode": 0, "stdout": json.dumps(page1)},
                {"returncode": 0, "stdout": json.dumps(page2)},
            ])
            summary = self.with_env(env, lambda: GhClient().find_project(
                "owner", "title", "Target"))
            self.assertEqual(summary["id"], "P2")
            self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 2)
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
            env, _ = self.fake_gh(temp, [{"returncode": 0, "stdout": json.dumps(ambiguous)}])
            error = self.with_env(env, lambda: self.capture_error(
                lambda: GhClient().find_project("owner", "title", "Same")))
            self.assertEqual(error.kind, "project_ambiguous")
        org = {"data": {"organization": {"projectsV2": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"id": "P3", "number": 3, "title": "Org Project",
                       "url": "u3", "public": False, "closed": False}],
        }}}}
        with tempfile.TemporaryDirectory() as temp:
            env, _ = self.fake_gh(temp, [
                {"returncode": 1, "stdout": json.dumps({
                    "errors": [{"type": "NOT_FOUND", "message": "Could not resolve"}]})},
                {"returncode": 0, "stdout": json.dumps(org)},
            ])
            summary = self.with_env(env, lambda: GhClient().find_project("org", "number", 3))
            self.assertEqual(summary["id"], "P3")

    def test_cli_structured_errors_and_path_safety(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = Path(__file__).resolve().parent / "track_work.py"
            env = test_env(root)
            env["PATH"] = os.environ.get("PATH", "")
            result = subprocess.run(
                [sys.executable, str(script), "discover", "--owner", "bad owner",
                 "--project", "X"],
                cwd=root, env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stderr)["error"]["kind"], "config_invalid")
            inside = root / "inside"
            inside.mkdir()
            (root / "plan.json").write_text('{"items": []}', encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(script), "reconcile", "--issue-only",
                 "--input", "../plan.json"],
                cwd=inside, env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stderr)["error"]["kind"], "path_not_allowed")

    def test_cli_issue_only_update_uses_no_project(self):
        issue = make_issue("owner/repo", 1)
        project = make_project()
        client = FakeClient(project, [issue])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report = cli.run(
                ["update", "--issue-only", "--issue", "owner/repo#1",
                 "--status", "In progress", "--waiting-on", "Agent",
                 "--next-action", "Act"],
                client=client, cwd=root, env=test_env(root), now=NOW,
            )
            self.assertTrue(report["ok"])
            self.assertIsNone(client.lookup)
            self.assertIn("**Status:** In progress", client.issues["owner/repo#1"].body)

    def test_discover_reports_missing_fields(self):
        project = make_project()
        del project.fields["Discussion"]
        client = FakeClient(project, [])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report = cli.run(
                ["discover", "--owner", "owner", "--project", "Tracker"],
                client=client, cwd=root, env=test_env(root), now=NOW,
            )
            self.assertFalse(report["project"]["ready"])
            self.assertIn("discussion (Discussion)", report["project"]["missing_fields"])
            self.assertEqual(report["tracking_label"], "work-tracked")
            self.assertEqual(report["configuration"]["fields"]["discussion"], "Discussion")
            self.assertEqual(report["configuration"]["lifecycle"],
                             {"done_status": "Done", "backlog_status": "Backlog"})
            self.assertEqual(report["configuration"]["archive"],
                             {"enabled": True, "days": 14})

    def test_cli_rejects_duplicate_or_invalid_update_input(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            duplicate_args = cli.build_parser().parse_args([
                "update", "--issue", "owner/repo#1", "--issue", "owner/repo#1",
                "--status", "Backlog",
            ])
            with self.assertRaises(TrackWorkError) as ctx:
                cli._cli_specs(duplicate_args)
            self.assertEqual(ctx.exception.kind, "validation_error")
            bad_related_args = cli.build_parser().parse_args([
                "update", "--issue", "owner/repo#1", "--related",
                "https://chat.example/x",
            ])
            with self.assertRaises(TrackWorkError) as ctx:
                cli._cli_specs(bad_related_args)
            self.assertEqual(ctx.exception.kind, "validation_error")

    def test_missing_config_noninteractive_discovers_projects_and_errors(self):
        project = make_project()
        client = FakeClient(project, [])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = test_env(root)
            with self.assertRaises(TrackWorkError) as ctx:
                cli.run(["discover"], client=client, cwd=root,
                        env=env, interactive=False)
            self.assertEqual(ctx.exception.kind, "configuration_missing")
            message = ctx.exception.message
            self.assertIn("Tracker", message)
            self.assertIn(project.url, message)
            self.assertIn("setup", message)
            self.assertIn("Non-interactive", message)
            self.assertEqual(client.list_projects_calls, [None])
            self.assertEqual((client.add_calls, client.set_calls,
                              client.body_calls), (0, [], []))
            with self.assertRaises(TrackWorkError):
                cli.run(["discover", "--owner", "acme"], client=client, cwd=root,
                        env=env, interactive=False)
            self.assertEqual(client.list_projects_calls[-1], "acme")

    def test_setup_interactive_discovers_selects_and_saves_global_config(self):
        project = make_project()
        other = make_project()
        other.id, other.number = "PVT_other", 9
        other.title = "Other Tracker"
        other.url = "https://github.com/orgs/acme/projects/9"
        client = FakeClient(project, [])
        client.extra_projects[other.id] = other
        client.available_projects = [
            {"id": project.id, "number": project.number,
             "title": project.title, "url": project.url},
            {"id": other.id, "number": other.number,
             "title": other.title, "url": other.url},
        ]
        answers = iter(["2", "y"])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = test_env(root)
            report = cli.run(
                ["setup"], client=client, cwd=root, env=env,
                interactive=True, input_fn=lambda _prompt: next(answers),
            )
            self.assertTrue(report["ok"])
            self.assertEqual(report["command"], "setup")
            self.assertTrue(report["saved"])
            self.assertEqual(report["project"]["number"], 9)
            self.assertEqual(len(report["available_projects"]), 2)
            config_path = Path(env["XDG_CONFIG_HOME"]) / "track-work" / "config.json"
            self.assertEqual(report["config_path"], str(config_path))
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["version"], 1)
            self.assertEqual(saved["project_url"], other.url)
            self.assertEqual(saved["tracking_label"], "work-tracked")
            self.assertEqual(saved["fields"], {
                "status": "Status", "priority": "Priority",
                "next_action": "Next action", "waiting_on": "Waiting on",
                "discussion": "Discussion",
            })
            self.assertEqual(saved["lifecycle"],
                             {"done_status": "Done", "backlog_status": "Backlog"})
            self.assertEqual(saved["archive"], {"enabled": True, "days": 14})
            self.assertEqual((client.add_calls, client.set_calls,
                              client.body_calls), (0, [], []))

    def test_setup_interactive_prompts_missing_fields_and_lifecycle(self):
        project = make_custom_project()
        client = FakeClient(project, [])
        answers = iter(["1", "1", "1", "3", "1", "y"])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = test_env(root)
            report = cli.run(
                ["setup"], client=client, cwd=root, env=env,
                interactive=True, input_fn=lambda _prompt: next(answers),
            )
            self.assertTrue(report["saved"])
            config_path = Path(env["XDG_CONFIG_HOME"]) / "track-work" / "config.json"
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["fields"], CUSTOM_FIELDS)
            self.assertEqual(saved["lifecycle"],
                             {"done_status": "Complete", "backlog_status": "Todo"})
            self.assertEqual(saved["project_url"], project.url)
            self.assertEqual((client.add_calls, client.set_calls,
                              client.body_calls), (0, [], []))

    def test_setup_interactive_declines_save_and_regular_command_can_auto_setup(self):
        project = make_project()
        client = FakeClient(project, [])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = test_env(root)
            report = cli.run(
                ["setup"], client=client, cwd=root, env=env,
                interactive=True, input_fn=lambda _prompt: "n",
            )
            self.assertFalse(report["saved"])
            self.assertIn("save_hint", report)
            config_path = Path(env["XDG_CONFIG_HOME"]) / "track-work" / "config.json"
            self.assertFalse(config_path.exists())
            discovered = cli.run(
                ["discover"], client=client, cwd=root, env=env,
                interactive=True, input_fn=lambda _prompt: "n",
            )
            self.assertEqual(discovered["command"], "discover")
            self.assertTrue(discovered["project"]["ready"])
            self.assertFalse(config_path.exists())

    def test_setup_noninteractive_saves_explicit_selector_and_errors(self):
        project = make_project()
        client = FakeClient(project, [])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = test_env(root)
            config_path = Path(env["XDG_CONFIG_HOME"]) / "track-work" / "config.json"
            report = cli.run(
                ["setup", "--project-url", project.url, "--non-interactive",
                 "--save"],
                client=client, cwd=root, env=env, interactive=False,
            )
            self.assertTrue(report["saved"])
            self.assertTrue(config_path.exists())
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["project_url"], project.url)
            self.assertEqual((client.add_calls, client.set_calls,
                              client.body_calls), (0, [], []))
            config_path.unlink()

            other = make_project()
            other.id, other.number = "PVT_other", 9
            other.title = "Other Tracker"
            other.url = "https://github.com/users/owner/projects/9"
            client.available_projects = [
                {"id": project.id, "number": project.number,
                 "title": project.title, "url": project.url},
                {"id": other.id, "number": other.number,
                 "title": other.title, "url": other.url},
            ]
            client.extra_projects[other.id] = other
            with self.assertRaises(TrackWorkError) as ctx:
                cli.run(["setup", "--non-interactive"], client=client,
                        cwd=root, env=env, interactive=False)
            self.assertEqual(ctx.exception.kind, "configuration_missing")
            self.assertIn("Other Tracker", ctx.exception.message)

    def test_setup_noninteractive_custom_fields_and_lifecycle_validation(self):
        project = make_custom_project()
        client = FakeClient(project, [])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = test_env(root)
            config_path = Path(env["XDG_CONFIG_HOME"]) / "track-work" / "config.json"
            with self.assertRaises(TrackWorkError) as ctx:
                cli.run(
                    ["setup", "--project-url", project.url,
                     "--non-interactive", "--save"],
                    client=client, cwd=root, env=env, interactive=False,
                )
            self.assertEqual(ctx.exception.kind, "field_mapping_required")
            self.assertIn("Workflow", ctx.exception.message)
            self.assertIn("--status-field", ctx.exception.message)
            self.assertFalse(config_path.exists())
            field_flags = [
                "--project-url", project.url, "--non-interactive", "--save",
                "--status-field", "Workflow", "--priority-field", "Impact",
                "--next-action-field", "Next step",
                "--waiting-on-field", "Responsible",
                "--discussion-field", "Notes",
            ]
            with self.assertRaises(TrackWorkError) as ctx:
                cli.run(["setup"] + field_flags, client=client,
                        cwd=root, env=env, interactive=False)
            self.assertEqual(ctx.exception.kind, "invalid_option")
            self.assertIn("Complete", ctx.exception.message)
            self.assertIn("Todo", ctx.exception.message)
            report = cli.run(
                ["setup"] + field_flags + [
                    "--done-status", "Complete", "--backlog-status", "Todo",
                ],
                client=client, cwd=root, env=env, interactive=False,
            )
            self.assertTrue(report["saved"])
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["fields"], CUSTOM_FIELDS)
            self.assertEqual(saved["lifecycle"],
                             {"done_status": "Complete", "backlog_status": "Todo"})
            self.assertEqual((client.add_calls, client.set_calls,
                              client.body_calls), (0, [], []))

    def test_setup_save_refuses_overwrite_without_force_and_rejects_symlink(self):
        project = make_project()
        client = FakeClient(project, [])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = test_env(root)
            config_dir = Path(env["XDG_CONFIG_HOME"]) / "track-work"
            config_dir.mkdir(parents=True)
            config_path = config_dir / "config.json"
            config_path.write_text(json.dumps({
                "version": 1, "project_url": project.url,
                "tracking_label": "old-label",
            }), encoding="utf-8")
            with self.assertRaises(TrackWorkError) as ctx:
                cli.run(
                    ["setup", "--project-url", project.url,
                     "--non-interactive", "--save"],
                    client=client, cwd=root, env=env, interactive=False,
                )
            self.assertEqual(ctx.exception.kind, "config_exists")
            self.assertIn("old-label", config_path.read_text(encoding="utf-8"))
            report = cli.run(
                ["setup", "--project-url", project.url,
                 "--non-interactive", "--save", "--force"],
                client=client, cwd=root, env=env, interactive=False,
            )
            self.assertTrue(report["saved"])
            saved_text = config_path.read_text(encoding="utf-8")
            self.assertIn('"fields"', saved_text)
            self.assertIn('"version": 1', saved_text)
            config_path.unlink()
            outside = root / "outside.json"
            outside.write_text("keep\n", encoding="utf-8")
            config_path.symlink_to(outside)
            with self.assertRaises(TrackWorkError) as ctx:
                cli.run(
                    ["setup", "--project-url", project.url,
                     "--non-interactive", "--save", "--force"],
                    client=client, cwd=root, env=env, interactive=False,
                )
            self.assertEqual(ctx.exception.kind, "path_not_allowed")
            self.assertEqual(outside.read_text(encoding="utf-8"), "keep\n")

    def test_gh_client_lists_personal_and_org_projects(self):
        orgs = {"data": {"viewer": {"organizations": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"login": "acme"}],
        }}}}
        personal = {"data": {"viewer": {"projectsV2": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"id": "P7", "number": 7, "title": "Personal",
                       "url": "https://github.com/users/owner/projects/7",
                       "public": False, "closed": False}],
        }}}}
        user_null = {"data": {"user": None}}
        org_projects = {"data": {"organization": {"projectsV2": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"id": "P9", "number": 9, "title": "Org",
                       "url": "https://github.com/orgs/acme/projects/9",
                       "public": False, "closed": False}],
        }}}}
        with tempfile.TemporaryDirectory() as temp:
            env, _log = self.fake_gh(temp, [
                {"returncode": 0, "stdout": json.dumps(orgs)},
                {"returncode": 0, "stdout": json.dumps(personal)},
                {"returncode": 0, "stdout": json.dumps(user_null)},
                {"returncode": 0, "stdout": json.dumps(org_projects)},
            ])
            projects = self.with_env(env, lambda: GhClient().list_projects())
            self.assertEqual([project["id"] for project in projects], ["P7", "P9"])


if __name__ == "__main__":
    unittest.main()
