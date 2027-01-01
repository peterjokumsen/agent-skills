#!/usr/bin/env python3
"""Offline-testable GitHub Project work tracking backed by the GitHub CLI.

The script separates configuration/validation/decisions from the GitHub CLI
adapter. It never closes issues, never invents discussion links, and supports
dry-run plus idempotent reconciliation and maintenance.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit


DEFAULT_ARCHIVE_DAYS = 14
MAX_CONFIG_BYTES = 1024 * 1024
MAX_PLAN_BYTES = 5 * 1024 * 1024
REQUIRED_FIELDS = {
    "Status": "SINGLE_SELECT",
    "Priority": "SINGLE_SELECT",
    "Next action": "TEXT",
    "Waiting on": "SINGLE_SELECT",
    "Discussion": "TEXT",
}
ISSUE_URL = re.compile(
    r"^https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)/issues/([1-9][0-9]*)/?$"
)
SHORT_REF = re.compile(
    r"^([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)#([1-9][0-9]*)$"
)
PROJECT_URL = re.compile(
    r"^https://github\.com/(?:users|orgs)/([A-Za-z0-9-]+)/projects/([1-9][0-9]*)/?$"
)
OWNER = re.compile(r"^(?:@me|[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))$")
REPO = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$")
URL_IN_TEXT = re.compile(r"https?://[^\s<>\"']+")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class TrackWorkError(Exception):
    """Structured, credential-safe failure with a stable exit code."""

    def __init__(self, kind: str, message: str, exit_code: int = 2):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.exit_code = exit_code


@dataclass
class Config:
    owner: str
    selector_type: str
    selector: Any
    sources: List[str] = field(default_factory=list)


@dataclass
class IssueRef:
    repo: str
    number: int

    @property
    def key(self) -> str:
        return f"{self.repo}#{self.number}"


@dataclass
class FieldOption:
    id: str
    name: str


@dataclass
class ProjectField:
    id: str
    name: str
    data_type: str
    options: List[FieldOption] = field(default_factory=list)

    def option(self, name: str) -> Optional[FieldOption]:
        return next((item for item in self.options if item.name == name), None)


@dataclass
class IssueInfo:
    id: str
    ref: str
    number: int
    title: str
    url: str
    state: str
    closed_at: Optional[str]
    repo: str

    @property
    def closed(self) -> bool:
        return self.state.upper() == "CLOSED"


@dataclass
class ProjectItem:
    id: str
    content_type: str
    content_id: Optional[str]
    issue_url: Optional[str]
    repo: Optional[str]
    state: Optional[str]
    closed_at: Optional[str]
    archived: bool
    values: Dict[str, Optional[str]] = field(default_factory=dict)


@dataclass
class Project:
    id: str
    number: int
    title: str
    url: str
    public: bool
    viewer_can_update: bool
    fields: Dict[str, ProjectField]
    items: List[ProjectItem]
    views: List[Dict[str, Any]] = field(default_factory=list)
    workflows: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class ItemSpec:
    issue: IssueRef
    fields: Dict[str, str]


def _safe(text: str, limit: int = 300) -> str:
    clean = CONTROL.sub(" ", str(text or "")).strip()
    clean = re.sub(r"\s+", " ", clean)
    return clean[:limit]


def _read_json_file(path: Path, limit: int, kind: str) -> Any:
    try:
        if path.is_symlink() or not path.is_file():
            raise TrackWorkError(kind, f"File is not a regular file: {path}", 2)
        if path.stat().st_size > limit:
            raise TrackWorkError(kind, f"File exceeds size limit: {path}", 2)
        raw = path.read_text(encoding="utf-8")
    except OSError:
        raise TrackWorkError(kind, f"Unable to read file: {path}", 2) from None
    try:
        return json.loads(raw)
    except ValueError:
        raise TrackWorkError(kind, f"Malformed JSON in {path}", 2) from None


def _load_config_layer(path: Path, source: str) -> Tuple[Dict[str, Any], str]:
    data = _read_json_file(path, MAX_CONFIG_BYTES, "config_invalid")
    if not isinstance(data, dict):
        raise TrackWorkError("config_invalid", f"Config must be a JSON object: {path}", 2)
    allowed = {"owner", "project", "project_number", "project_url"}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise TrackWorkError(
            "config_invalid", f"Unknown config key(s): {', '.join(unknown)}", 2
        )
    for key, value in data.items():
        if key == "project_number":
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise TrackWorkError(
                    "config_invalid", f"{key} must be a positive integer", 2
                )
        elif not isinstance(value, str) or not value.strip():
            raise TrackWorkError("config_invalid", f"{key} must be a non-empty string", 2)
    return data, source


def _find_repo_config(cwd: Path) -> Optional[Path]:
    for directory in [cwd, *cwd.parents]:
        candidate = directory / ".github" / "track-work.json"
        if candidate.is_file():
            return candidate
    return None


def _int_env(env: Dict[str, str], key: str, value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise TrackWorkError("config_invalid", f"{key} must be an integer", 2) from None
    if parsed < 1:
        raise TrackWorkError("config_invalid", f"{key} must be positive", 2)
    return parsed


def resolve_config(
    args: Dict[str, Any],
    cwd: Optional[Path] = None,
    env: Optional[Dict[str, str]] = None,
) -> Config:
    env = dict(os.environ if env is None else env)
    cwd = Path.cwd() if cwd is None else Path(cwd)
    merged: Dict[str, Any] = {}
    sources: List[str] = []
    selectors = ("project", "project_url", "project_number")

    def merge_layer(data: Dict[str, Any], source: str) -> None:
        if any(key in data for key in selectors):
            for key in selectors:
                merged.pop(key, None)
        merged.update(data)
        sources.append(source)

    explicit = args.get("config")
    if explicit:
        path = Path(explicit).expanduser()
        data, source = _load_config_layer(path, str(path))
        merge_layer(data, source)
    else:
        home = Path(env.get("HOME") or str(Path.home()))
        xdg = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
        global_path = xdg / "track-work" / "config.json"
        if global_path.is_file():
            data, source = _load_config_layer(global_path, str(global_path))
            merge_layer(data, source)
        repo_path = _find_repo_config(cwd)
        if repo_path is not None:
            data, source = _load_config_layer(repo_path, str(repo_path))
            merge_layer(data, source)

    env_layer: Dict[str, Any] = {}
    env_names = {
        "owner": "TRACK_WORK_OWNER", "project": "TRACK_WORK_PROJECT",
        "project_url": "TRACK_WORK_PROJECT_URL",
    }
    for key, name in env_names.items():
        if name in env:
            env_layer[key] = env[name]
    if "TRACK_WORK_PROJECT_NUMBER" in env:
        env_layer["project_number"] = _int_env(
            env, "TRACK_WORK_PROJECT_NUMBER", env["TRACK_WORK_PROJECT_NUMBER"]
        )
    for key, value in env_layer.items():
        source = env_names.get(key, "TRACK_WORK_PROJECT_NUMBER")
        merge_layer({key: value}, f"env:{source}")

    cli_map = {
        "owner": "owner",
        "project": "project",
        "project_number": "project_number",
        "project_url": "project_url",
    }
    cli_layer: Dict[str, Any] = {}
    for arg_key, config_key in cli_map.items():
        if args.get(arg_key) is not None:
            cli_layer[config_key] = args[arg_key]
    for key, value in cli_layer.items():
        merge_layer({key: value}, f"cli:{key}")

    if merged.get("owner") is not None:
        owner = merged["owner"]
        if not isinstance(owner, str) or not OWNER.fullmatch(owner):
            raise TrackWorkError("config_invalid", "Invalid owner login", 2)
        merged["owner"] = owner
    selectors = [key for key in ("project", "project_url", "project_number") if key in merged]
    if len(selectors) != 1:
        raise TrackWorkError(
            "config_invalid",
            "Configure exactly one of project, project_number or project_url",
            2,
        )
    selector = selectors[0]
    owner = merged.get("owner")
    if selector == "project_url":
        url = merged["project_url"]
        match = PROJECT_URL.fullmatch(url) if isinstance(url, str) else None
        if not match:
            raise TrackWorkError(
                "config_invalid",
                "project_url must be https://github.com/users/<owner>/projects/<number>",
                2,
            )
        parsed_owner, number = match.group(1), int(match.group(2))
        if owner is not None and owner != "@me" and owner != parsed_owner:
            raise TrackWorkError(
                "config_invalid", "owner conflicts with project_url owner", 2
            )
        owner = parsed_owner if owner in (None, "@me") else owner
        return Config(owner, "number", number, sources)
    if not owner:
        raise TrackWorkError("owner_required", "Configure an owner for the project", 2)
    if selector == "project_number":
        number = merged["project_number"]
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise TrackWorkError(
                "config_invalid", "project_number must be a positive integer", 2
            )
        return Config(owner, "number", number, sources)
    title = merged["project"]
    if not isinstance(title, str) or not title.strip():
        raise TrackWorkError("config_invalid", "project must be a non-empty string", 2)
    return Config(owner, "title", title, sources)


def parse_ref(value: str, repo: Optional[str] = None) -> IssueRef:
    if not isinstance(value, str) or not value.strip():
        raise TrackWorkError("validation_error", "Issue reference must be a non-empty string", 2)
    value = value.strip()
    if value.isdigit():
        if repo is None:
            raise TrackWorkError(
                "validation_error",
                "Numeric issue reference requires a repo (owner/repo)",
                2,
            )
        if not REPO.fullmatch(repo):
            raise TrackWorkError("validation_error", "Invalid repository (expected owner/repo)", 2)
        number = int(value)
        if number < 1:
            raise TrackWorkError("validation_error", "Issue number must be positive", 2)
        return IssueRef(repo, number)
    if "#" in value:
        match = SHORT_REF.fullmatch(value)
        if not match:
            raise TrackWorkError(
                "validation_error", "Issue reference must be owner/repo#number or an issue URL", 2
            )
        if repo is not None:
            raise TrackWorkError(
                "validation_error", "Do not combine repo with a full issue reference", 2
            )
        return IssueRef(f"{match.group(1)}/{match.group(2)}", int(match.group(3)))
    match = ISSUE_URL.fullmatch(value)
    if not match:
        raise TrackWorkError(
            "validation_error",
            "Issue reference must be owner/repo#number or a GitHub issue URL",
            2,
        )
    if repo is not None:
        raise TrackWorkError(
            "validation_error", "Do not combine repo with a full issue reference", 2
        )
    return IssueRef(f"{match.group(1)}/{match.group(2)}", int(match.group(3)))


def validate_discussion(text: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise TrackWorkError("validation_error", "Discussion must be non-empty text with a URL", 2)
    matches = URL_IN_TEXT.findall(text)
    if not matches:
        raise TrackWorkError(
            "validation_error", "Discussion must contain an http(s) conversation URL", 2
        )
    safe = False
    for raw in matches:
        candidate = raw.rstrip(".,;:!?)]}")
        try:
            parts = urlsplit(candidate)
            host = parts.hostname
        except ValueError:
            continue
        if parts.scheme not in ("http", "https") or not host:
            continue
        if parts.username or parts.password:
            raise TrackWorkError(
                "validation_error", "Discussion URL must not contain credentials", 2
            )
        safe = True
    if not safe:
        raise TrackWorkError(
            "validation_error", "Discussion must contain a valid http(s) URL", 2
        )
    return text


def _parse_plan_item(raw: Any) -> ItemSpec:
    if not isinstance(raw, dict):
        raise TrackWorkError("invalid_plan", "Each plan item must be an object", 2)
    allowed = {
        "issue", "repo", "number", "status", "priority",
        "waiting_on", "next_action", "discussion",
    }
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise TrackWorkError(
            "invalid_plan", f"Unknown plan item key(s): {', '.join(unknown)}", 2
        )
    ref: IssueRef
    if "issue" in raw:
        issue = raw["issue"]
        repo = raw.get("repo")
        if "number" in raw:
            raise TrackWorkError("invalid_plan", "Use issue or repo+number, not both", 2)
        if isinstance(issue, bool) or not isinstance(issue, (str, int)):
            raise TrackWorkError("invalid_plan", "issue must be a reference string or number", 2)
        if isinstance(issue, int):
            if not isinstance(repo, str):
                raise TrackWorkError("invalid_plan", "Integer issue requires repo", 2)
            ref = parse_ref(str(issue), repo)
        else:
            if repo is not None and not isinstance(repo, str):
                raise TrackWorkError("invalid_plan", "repo must be a string", 2)
            if repo and issue.strip().isdigit():
                ref = parse_ref(issue.strip(), repo)
            elif repo:
                raise TrackWorkError(
                    "invalid_plan", "Do not combine repo with a full issue reference", 2
                )
            else:
                ref = parse_ref(issue)
    elif "number" in raw and "repo" in raw:
        repo = raw["repo"]
        number = raw["number"]
        if not isinstance(repo, str) or isinstance(number, bool) or not isinstance(number, int):
            raise TrackWorkError("invalid_plan", "repo+number must be a string and integer", 2)
        ref = parse_ref(str(number), repo)
    else:
        raise TrackWorkError("invalid_plan", "Plan item requires an issue reference", 2)

    fields: Dict[str, str] = {}
    for key in ("status", "priority", "waiting_on"):
        if key in raw:
            value = raw[key]
            if not isinstance(value, str) or not value.strip():
                raise TrackWorkError("invalid_plan", f"{key} must be a non-empty string", 2)
            fields[key] = value
    for key in ("next_action", "discussion"):
        if key in raw:
            value = raw[key]
            if not isinstance(value, str) or not value.strip():
                raise TrackWorkError("invalid_plan", f"{key} must be a non-empty string", 2)
            fields[key] = validate_discussion(value) if key == "discussion" else value
    return ItemSpec(ref, fields)


def load_plan(path: str) -> List[ItemSpec]:
    if path == "-":
        raw = sys.stdin.read()
        if len(raw.encode("utf-8")) > MAX_PLAN_BYTES:
            raise TrackWorkError("invalid_plan", "Plan input exceeds size limit", 2)
        try:
            data = json.loads(raw)
        except ValueError:
            raise TrackWorkError("invalid_plan", "Malformed JSON plan", 2) from None
    else:
        data = _read_json_file(Path(path), MAX_PLAN_BYTES, "invalid_plan")
    if not isinstance(data, dict) or set(data) - {"items"} or not isinstance(data.get("items"), list):
        raise TrackWorkError(
            "invalid_plan", "Plan must be an object with an items array", 2
        )
    specs = [_parse_plan_item(item) for item in data["items"]]
    seen = set()
    for spec in specs:
        if spec.issue.key in seen:
            raise TrackWorkError(
                "invalid_plan", f"Duplicate issue in plan: {spec.issue.key}", 2
            )
        seen.add(spec.issue.key)
    return specs


def _extract_error(payload: Any) -> Tuple[str, str]:
    errors = payload.get("errors") if isinstance(payload, dict) else None
    if not isinstance(errors, list) or not errors:
        return "api_error", "GitHub API returned an error"
    first = errors[0] if isinstance(errors[0], dict) else {}
    kind = str(first.get("type") or first.get("extensions", {}).get("code") or "")
    message = _safe(first.get("message") or "GitHub API returned an error")
    lower = message.lower() + " " + kind.lower()
    if "insufficient_scopes" in lower or "scope" in lower and "token" in lower:
        return "permission_denied", "GitHub token is missing required project permissions"
    if "forbidden" in lower or "not authorized" in lower or "resource not accessible" in lower:
        return "permission_denied", "GitHub denied access to the requested project or issue"
    if "not_found" in lower or "could not resolve" in lower or "does not exist" in lower:
        return "not_found", message
    return "api_error", message


class GhClient:
    """GitHub CLI adapter using supported GraphQL APIs."""

    def __init__(self, gh_bin: str = "gh", timeout: int = 60):
        self.gh_bin = gh_bin
        self.timeout = timeout

    def graphql(self, query: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        payload = json.dumps({"query": query, "variables": variables})
        try:
            result = subprocess.run(
                [self.gh_bin, "api", "graphql", "--input", "-"],
                input=payload,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except FileNotFoundError:
            raise TrackWorkError(
                "gh_unavailable", "GitHub CLI (gh) is not available", 3
            ) from None
        except subprocess.TimeoutExpired:
            raise TrackWorkError("timeout", "GitHub CLI request timed out", 4) from None
        except OSError:
            raise TrackWorkError("gh_unavailable", "GitHub CLI could not be started", 3) from None
        parsed = self._parse_stdout(result.stdout)
        if result.returncode != 0:
            if parsed is not None and parsed.get("errors"):
                kind, message = _extract_error(parsed)
                code = 3 if kind in ("permission_denied", "authentication_required") else 4
                if kind == "not_found":
                    code = 2
                raise TrackWorkError(kind, message, code)
            stderr = (result.stderr or "").lower()
            if any(token in stderr for token in (
                "insufficient_scopes", "missing required scopes", "required scopes",
                "insufficient scope", "forbidden", "not authorized",
            )):
                raise TrackWorkError(
                    "permission_denied",
                    "GitHub token is missing required project permissions",
                    3,
                ) from None
            if any(token in stderr for token in (
                "auth login", "not logged into", "authentication",
            )):
                raise TrackWorkError(
                    "authentication_required", "GitHub CLI is not authenticated", 3
                ) from None
            raise TrackWorkError(
                "api_error", f"GitHub CLI failed (exit {result.returncode})", 4
            ) from None
        if parsed is None:
            raise TrackWorkError("malformed_response", "GitHub CLI returned malformed JSON", 4)
        if parsed.get("errors"):
            kind, message = _extract_error(parsed)
            code = 3 if kind == "permission_denied" else (2 if kind == "not_found" else 4)
            raise TrackWorkError(kind, message, code)
        data = parsed.get("data")
        if not isinstance(data, dict):
            raise TrackWorkError("malformed_response", "GitHub response lacks data", 4)
        return data

    @staticmethod
    def _parse_stdout(stdout: str) -> Optional[Dict[str, Any]]:
        try:
            value = json.loads(stdout)
        except (TypeError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def _list_projects(self, owner: str) -> List[Dict[str, Any]]:
        projects: List[Dict[str, Any]] = []
        after = None
        while True:
            if owner == "@me":
                query = (
                    "query($after:String){viewer{projectsV2(first:100,after:$after){"
                    "pageInfo{hasNextPage endCursor}nodes{id number title url public closed}}}}"
                )
                variables = {"after": after}
                data = self.graphql(query, variables)
                connection = data.get("viewer", {}).get("projectsV2")
            else:
                query = (
                    "query($login:String!,$after:String){user(login:$login){projectsV2("
                    "first:100,after:$after){pageInfo{hasNextPage endCursor}"
                    "nodes{id number title url public closed}}}}"
                )
                variables = {"login": owner, "after": after}
                try:
                    data = self.graphql(query, variables)
                    connection = data.get("user", {}).get("projectsV2")
                except TrackWorkError as exc:
                    if exc.kind != "not_found":
                        raise
                    query = (
                        "query($login:String!,$after:String){organization(login:$login){"
                        "projectsV2(first:100,after:$after){pageInfo{hasNextPage endCursor}"
                        "nodes{id number title url public closed}}}}"
                    )
                    data = self.graphql(query, variables)
                    connection = data.get("organization", {}).get("projectsV2")
            if connection is None:
                raise TrackWorkError("not_found", "Project owner was not found", 2)
            nodes = connection.get("nodes")
            if not isinstance(nodes, list):
                raise TrackWorkError("malformed_response", "Invalid project list response", 4)
            projects.extend(item for item in nodes if isinstance(item, dict))
            page = connection.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                return projects
            after = page.get("endCursor")
            if not after:
                raise TrackWorkError("malformed_response", "Missing project pagination cursor", 4)

    def find_project(self, owner: str, selector_type: str, selector: Any) -> Dict[str, Any]:
        projects = self._list_projects(owner)
        if selector_type == "number":
            matches = [item for item in projects if item.get("number") == selector]
        else:
            matches = [item for item in projects if item.get("title") == selector]
        if not matches:
            raise TrackWorkError("project_not_found", "Configured GitHub Project was not found", 2)
        if len(matches) > 1:
            raise TrackWorkError(
                "project_ambiguous", "Configured GitHub Project title matched multiple projects", 2
            )
        return matches[0]

    def get_project(self, project_id: str) -> Project:
        query = (
            "query($id:ID!,$after:String){node(id:$id){... on ProjectV2{"
            "id number title url public viewerCanUpdate closed "
            "fields(first:100){nodes{__typename "
            "... on ProjectV2FieldCommon{id name dataType} "
            "... on ProjectV2SingleSelectField{options{id name}}}} "
            "views(first:50){nodes{id number name layout filter "
            "groupByFields(first:20){nodes{__typename ... on ProjectV2FieldCommon{id name dataType}}}}} "
            "workflows(first:50){nodes{id number name enabled}} "
            "items(first:100,after:$after,archivedStates:[ARCHIVED,NOT_ARCHIVED]){"
            "pageInfo{hasNextPage endCursor}nodes{id type isArchived content{__typename "
            "... on Issue{id number title url state closed closedAt repository{nameWithOwner}}} "
            "fieldValues(first:50){nodes{__typename "
            "... on ProjectV2ItemFieldSingleSelectValue{name optionId field{... on ProjectV2FieldCommon{id name}}} "
            "... on ProjectV2ItemFieldTextValue{text field{... on ProjectV2FieldCommon{id name}}}}}}}}}}"
        )
        and_after = None
        fields: Dict[str, ProjectField] = {}
        items: List[ProjectItem] = []
        meta: Dict[str, Any] = {}
        views: List[Dict[str, Any]] = []
        workflows: List[Dict[str, Any]] = []
        while True:
            data = self.graphql(query, {"id": project_id, "after": and_after})
            node = data.get("node")
            if not isinstance(node, dict):
                raise TrackWorkError("project_not_found", "Configured GitHub Project was not found", 2)
            if not meta:
                meta = {
                    "id": node.get("id"), "number": node.get("number"),
                    "title": node.get("title"), "url": node.get("url"),
                    "public": bool(node.get("public")),
                    "viewer_can_update": bool(node.get("viewerCanUpdate")),
                }
                fields = self._parse_fields(node.get("fields"))
                views = self._parse_views(node.get("views"))
                workflows = [
                    {
                        "id": wf.get("id"), "number": wf.get("number"),
                        "name": wf.get("name"), "enabled": bool(wf.get("enabled")),
                    }
                    for wf in ((node.get("workflows") or {}).get("nodes") or [])
                    if isinstance(wf, dict)
                ]
            connection = node.get("items") or {}
            for raw in connection.get("nodes") or []:
                item = self._parse_item(raw)
                if item is not None:
                    items.append(item)
            page = connection.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                break
            and_after = page.get("endCursor")
            if not and_after:
                raise TrackWorkError("malformed_response", "Missing item pagination cursor", 4)
        if not meta:
            raise TrackWorkError("malformed_response", "Empty project response", 4)
        return Project(fields=fields, items=items, views=views, workflows=workflows, **meta)

    @staticmethod
    def _parse_fields(raw: Any) -> Dict[str, ProjectField]:
        result: Dict[str, ProjectField] = {}
        nodes = (raw or {}).get("nodes") if isinstance(raw, dict) else None
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            name = node.get("name")
            if not name:
                continue
            options = [
                FieldOption(str(opt.get("id")), str(opt.get("name")))
                for opt in (node.get("options") or [])
                if isinstance(opt, dict) and opt.get("id") is not None and opt.get("name") is not None
            ]
            result[str(name)] = ProjectField(
                str(node.get("id")), str(name), str(node.get("dataType") or ""), options
            )
        return result

    @staticmethod
    def _parse_views(raw: Any) -> List[Dict[str, Any]]:
        views = []
        nodes = (raw or {}).get("nodes") if isinstance(raw, dict) else None
        for view in nodes or []:
            if not isinstance(view, dict):
                continue
            groups = [
                node.get("name")
                for node in (((view.get("groupByFields") or {}).get("nodes")) or [])
                if isinstance(node, dict)
            ]
            views.append({
                "id": view.get("id"), "number": view.get("number"),
                "name": view.get("name"), "layout": view.get("layout"),
                "filter": view.get("filter"), "group_by": groups,
            })
        return views

    @staticmethod
    def _parse_item(raw: Any) -> Optional[ProjectItem]:
        if not isinstance(raw, dict):
            return None
        content = raw.get("content") if isinstance(raw.get("content"), dict) else {}
        content_type = str(content.get("__typename") or raw.get("type") or "")
        values: Dict[str, Optional[str]] = {}
        for value_node in (((raw.get("fieldValues") or {}).get("nodes")) or []):
            if not isinstance(value_node, dict):
                continue
            field_node = value_node.get("field") if isinstance(value_node.get("field"), dict) else {}
            field_name = field_node.get("name")
            if not field_name:
                continue
            typename = value_node.get("__typename")
            if typename == "ProjectV2ItemFieldSingleSelectValue":
                values[str(field_name)] = value_node.get("name")
            elif typename == "ProjectV2ItemFieldTextValue":
                values[str(field_name)] = value_node.get("text")
        if content_type != "Issue" or not content.get("id"):
            return ProjectItem(
                id=str(raw.get("id")), content_type=content_type, content_id=None,
                issue_url=None, repo=None, state=None, closed_at=None,
                archived=bool(raw.get("isArchived")), values=values,
            )
        repo = (content.get("repository") or {}).get("nameWithOwner")
        return ProjectItem(
            id=str(raw.get("id")), content_type="ISSUE", content_id=str(content.get("id")),
            issue_url=content.get("url"), repo=repo,
            state=content.get("state"), closed_at=content.get("closedAt"),
            archived=bool(raw.get("isArchived")), values=values,
        )

    def resolve_issues(self, refs: List[IssueRef]) -> Dict[str, IssueInfo]:
        unique = {ref.key: ref for ref in refs}
        resolved: Dict[str, IssueInfo] = {}
        items = list(unique.values())
        for offset in range(0, len(items), 20):
            chunk = items[offset:offset + 20]
            variables: Dict[str, Any] = {}
            parts = []
            for index, ref in enumerate(chunk):
                owner, name = ref.repo.split("/", 1)
                variables[f"o{index}"] = owner
                variables[f"r{index}"] = name
                variables[f"n{index}"] = ref.number
                parts.append(
                    f"i{index}:repository(owner:$o{index},name:$r{index}){{"
                    f"issue(number:$n{index}){{id number title url state closed closedAt "
                    "repository{nameWithOwner}}}}"
                )
            query = (
                "query("
                + ",".join(
                    f"${key}:{'Int!' if key.startswith('n') else 'String!'}"
                    for key in variables
                )
                + "){"
                + " ".join(parts)
                + "}"
            )
            data = self.graphql(query, variables)
            for index, ref in enumerate(chunk):
                repo_node = data.get(f"i{index}") or {}
                issue = repo_node.get("issue")
                if not isinstance(issue, dict):
                    raise TrackWorkError("issue_not_found", f"Issue not found: {ref.key}", 2)
                repo = (issue.get("repository") or {}).get("nameWithOwner")
                if repo != ref.repo:
                    raise TrackWorkError("malformed_response", "Issue repository mismatch", 4)
                resolved[ref.key] = IssueInfo(
                    id=str(issue.get("id")), ref=ref.key, number=ref.number,
                    title=str(issue.get("title") or ""), url=str(issue.get("url") or ""),
                    state=str(issue.get("state") or ""), closed_at=issue.get("closedAt"),
                    repo=ref.repo,
                )
        return resolved

    def add_item(self, project_id: str, content_id: str) -> str:
        query = (
            "mutation($projectId:ID!,$contentId:ID!){addProjectV2ItemById(input:{"
            "projectId:$projectId,contentId:$contentId}){item{id}}}"
        )
        data = self.graphql(query, {"projectId": project_id, "contentId": content_id})
        item_id = (((data.get("addProjectV2ItemById") or {}).get("item") or {}).get("id"))
        if not item_id:
            raise TrackWorkError("malformed_response", "Add item response lacks item ID", 4)
        return str(item_id)

    def set_field(self, project_id: str, item_id: str, field_id: str, value: Dict[str, str]) -> None:
        query = (
            "mutation($projectId:ID!,$itemId:ID!,$fieldId:ID!,$value:ProjectV2FieldValue!)"
            "{updateProjectV2ItemFieldValue(input:{projectId:$projectId,itemId:$itemId,"
            "fieldId:$fieldId,value:$value}){projectV2Item{id}}}"
        )
        data = self.graphql(query, {
            "projectId": project_id, "itemId": item_id, "fieldId": field_id, "value": value,
        })
        if not data.get("updateProjectV2ItemFieldValue"):
            raise TrackWorkError("malformed_response", "Update item response is incomplete", 4)

    def archive_item(self, project_id: str, item_id: str) -> None:
        query = (
            "mutation($projectId:ID!,$itemId:ID!){archiveProjectV2Item(input:{"
            "projectId:$projectId,itemId:$itemId}){item{id isArchived}}}"
        )
        data = self.graphql(query, {"projectId": project_id, "itemId": item_id})
        if not data.get("archiveProjectV2Item"):
            raise TrackWorkError("malformed_response", "Archive item response is incomplete", 4)


def _project_summary(project: Project) -> Dict[str, Any]:
    return {
        "id": project.id, "number": project.number, "title": project.title,
        "url": project.url,
    }


def _missing_fields(project: Project) -> List[str]:
    missing = []
    for name, expected in REQUIRED_FIELDS.items():
        field_obj = project.fields.get(name)
        if field_obj is None or field_obj.data_type != expected:
            missing.append(name)
    return missing


def _require_fields(project: Project) -> None:
    missing = _missing_fields(project)
    if missing:
        raise TrackWorkError(
            "field_missing",
            "Project is missing required fields with expected types: " + ", ".join(missing),
            2,
        )


def _required_field(project: Project, name: str) -> ProjectField:
    field_obj = project.fields[name]
    if not field_obj.options and field_obj.data_type == "SINGLE_SELECT":
        raise TrackWorkError("field_invalid", f"Field '{name}' has no options", 2)
    return field_obj


def _desired_value(project: Project, key: str, value: str) -> Tuple[str, Dict[str, str]]:
    mapping = {
        "status": ("Status", "SINGLE_SELECT"),
        "priority": ("Priority", "SINGLE_SELECT"),
        "waiting_on": ("Waiting on", "SINGLE_SELECT"),
        "next_action": ("Next action", "TEXT"),
        "discussion": ("Discussion", "TEXT"),
    }
    field_name, expected_type = mapping[key]
    field_obj = _required_field(project, field_name)
    if field_obj.data_type != expected_type:
        raise TrackWorkError("field_invalid", f"Field '{field_name}' has wrong type", 2)
    if expected_type == "TEXT":
        return field_name, {"text": value}
    option = field_obj.option(value)
    if option is None:
        raise TrackWorkError(
            "invalid_option", f"Field '{field_name}' has no option '{value}'", 2
        )
    return field_name, {"singleSelectOptionId": option.id}


def _validate_issue_status(issue: IssueInfo, fields: Dict[str, str]) -> None:
    status = fields.get("status")
    if status is None:
        return
    if issue.closed and status != "Done":
        raise TrackWorkError(
            "validation_error", f"Closed issue {issue.ref} must use Done status", 2
        )
    if not issue.closed and status == "Done":
        raise TrackWorkError(
            "validation_error", f"Open issue {issue.ref} cannot be marked Done", 2
        )


def _find_item(project: Project, issue: IssueInfo) -> List[ProjectItem]:
    return [
        item for item in project.items
        if item.content_type == "ISSUE"
        and (item.content_id == issue.id or (item.issue_url and item.issue_url == issue.url))
    ]


def _field_change(item: Optional[ProjectItem], field_name: str, desired: str) -> Optional[Dict[str, Any]]:
    current = None if item is None else item.values.get(field_name)
    if current == desired:
        return None
    return {"from": current, "to": desired}


def _apply_error_recovery(client: Any, project_id: str, issue: IssueInfo) -> Optional[str]:
    try:
        current = client.get_project(project_id)
    except TrackWorkError:
        return None
    matches = _find_item(current, issue)
    if len(matches) == 1:
        return matches[0].id
    return None


def _apply_spec(
    client: Any,
    project: Project,
    spec: ItemSpec,
    issue: IssueInfo,
    existing: List[ProjectItem],
    dry_run: bool,
) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "issue": issue.ref, "issue_url": issue.url, "item_id": None,
        "action": "unchanged", "changes": {},
    }
    active = [item for item in existing if not item.archived]
    if existing and not active:
        result["action"] = "skipped"
        result["reason"] = "archived_item"
        return result
    item = active[0] if active else None
    if item is not None:
        result["item_id"] = item.id
    planned_fields: List[Tuple[str, str, Dict[str, str], Dict[str, Any]]] = []
    for key, value in spec.fields.items():
        field_name, mutation_value = _desired_value(project, key, value)
        change = _field_change(item, field_name, value)
        if change is not None:
            planned_fields.append((key, field_name, mutation_value, change))
            result["changes"][key] = change
    if item is None:
        result["action"] = "would_add" if dry_run else "added"
    elif planned_fields:
        result["action"] = "would_update" if dry_run else "updated"
    if dry_run:
        return result
    if item is None:
        try:
            item_id = client.add_item(project.id, issue.id)
        except TrackWorkError as exc:
            if exc.kind != "api_error":
                raise
            recovered = _apply_error_recovery(client, project.id, issue)
            if recovered is None:
                raise
            item_id = recovered
        result["item_id"] = item_id
        # Newly added items must receive all supplied values regardless of defaults.
        planned_fields = []
        for key, value in spec.fields.items():
            field_name, mutation_value = _desired_value(project, key, value)
            planned_fields.append((
                key, field_name, mutation_value,
                {"from": None, "to": value},
            ))
            result["changes"][key] = {"from": None, "to": value}
    elif not planned_fields:
        return result
    item_id = result["item_id"]
    for _key, field_name, mutation_value, _change in planned_fields:
        field_obj = _required_field(project, field_name)
        client.set_field(project.id, item_id, field_obj.id, mutation_value)
    return result


def apply_specs(
    client: Any,
    project: Project,
    specs: List[ItemSpec],
    dry_run: bool,
) -> Dict[str, Any]:
    _require_fields(project)
    issues = client.resolve_issues([spec.issue for spec in specs])
    for spec in specs:
        issue = issues[spec.issue.key]
        _validate_issue_status(issue, spec.fields)
        for key, value in spec.fields.items():
            _desired_value(project, key, value)
    if not dry_run and not project.viewer_can_update:
        raise TrackWorkError(
            "permission_denied",
            "Authenticated user cannot update the configured GitHub Project",
            3,
        )
    results = []
    for spec in specs:
        issue = issues[spec.issue.key]
        existing = _find_item(project, issue)
        results.append(_apply_spec(client, project, spec, issue, existing, dry_run))
    summary = {"added": 0, "updated": 0, "unchanged": 0, "skipped": 0}
    for result in results:
        action = result["action"]
        if action in ("added", "would_add"):
            summary["added"] += 1
        elif action in ("updated", "would_update"):
            summary["updated"] += 1
        elif action == "skipped":
            summary["skipped"] += 1
        else:
            summary["unchanged"] += 1
    return {
        "ok": True, "command": "reconcile" if len(specs) != 1 else "update",
        "dry_run": dry_run, "project": _project_summary(project),
        "results": results, "summary": summary,
    }


def maintain_project(
    client: Any,
    project: Project,
    dry_run: bool,
    archive_days: int,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    if archive_days < 0:
        raise TrackWorkError("validation_error", "archive-days must be non-negative", 2)
    _require_fields(project)
    status_field = _required_field(project, "Status")
    done_option = status_field.option("Done")
    if done_option is None:
        raise TrackWorkError("invalid_option", "Status field has no 'Done' option", 2)
    if not dry_run and not project.viewer_can_update:
        raise TrackWorkError(
            "permission_denied",
            "Authenticated user cannot update the configured GitHub Project",
            3,
        )
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    cutoff = current.astimezone(timezone.utc) - timedelta(days=archive_days)
    results = []
    warnings = []
    for item in project.items:
        if item.archived or item.content_type != "ISSUE" or not item.issue_url:
            continue
        state = (item.state or "").upper()
        current_status = item.values.get("Status")
        if state != "CLOSED":
            if current_status == "Done":
                warnings.append({
                    "issue": item.issue_url, "item_id": item.id,
                    "reason": "open_item_marked_done_kept_visible",
                })
            continue
        status_done = current_status == "Done"
        if not status_done:
            action = "would_mark_done" if dry_run else "marked_done"
            results.append({
                "issue": item.issue_url, "item_id": item.id, "action": action,
                "field": "Status", "from": current_status, "to": "Done",
            })
            if not dry_run:
                client.set_field(
                    project.id, item.id, status_field.id,
                    {"singleSelectOptionId": done_option.id},
                )
            status_done = True
        if not status_done:
            continue
        if not item.closed_at:
            results.append({
                "issue": item.issue_url, "item_id": item.id, "action": "skipped",
                "reason": "missing_closed_at",
            })
            continue
        try:
            closed_at = datetime.fromisoformat(item.closed_at.replace("Z", "+00:00"))
        except ValueError:
            results.append({
                "issue": item.issue_url, "item_id": item.id, "action": "skipped",
                "reason": "invalid_closed_at",
            })
            continue
        if closed_at.tzinfo is None:
            closed_at = closed_at.replace(tzinfo=timezone.utc)
        if closed_at <= cutoff:
            action = "would_archive" if dry_run else "archived"
            results.append({
                "issue": item.issue_url, "item_id": item.id, "action": action,
                "reason": "closed_done_older_than_archive_window",
                "closed_at": item.closed_at, "archive_days": archive_days,
            })
            if not dry_run:
                client.archive_item(project.id, item.id)
    summary = {"marked_done": 0, "archived": 0, "skipped": 0}
    for result in results:
        if result["action"] in ("marked_done", "would_mark_done"):
            summary["marked_done"] += 1
        elif result["action"] in ("archived", "would_archive"):
            summary["archived"] += 1
        elif result["action"] == "skipped":
            summary["skipped"] += 1
    return {
        "ok": True, "command": "maintain", "dry_run": dry_run,
        "project": _project_summary(project), "results": results,
        "warnings": warnings, "summary": summary,
    }


def discover_project(project: Project, config: Config) -> Dict[str, Any]:
    missing = _missing_fields(project)
    fields = [
        {
            "id": item.id, "name": item.name, "data_type": item.data_type,
            "options": [{"id": opt.id, "name": opt.name} for opt in item.options],
        }
        for item in sorted(project.fields.values(), key=lambda value: value.name)
    ]
    return {
        "ok": True, "command": "discover", "config_sources": config.sources,
        "project": {
            **_project_summary(project), "public": project.public,
            "viewer_can_update": project.viewer_can_update,
            "fields": fields, "views": project.views, "workflows": project.workflows,
            "ready": not missing, "missing_fields": missing,
        },
    }


def open_project(client: Any, config: Config) -> Project:
    summary = client.find_project(config.owner, config.selector_type, config.selector)
    project_id = summary.get("id")
    if not project_id:
        raise TrackWorkError("malformed_response", "Project discovery response lacks an ID", 4)
    return client.get_project(str(project_id))


def _parse_cli_fields(args: argparse.Namespace) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    if args.status is not None:
        fields["status"] = args.status
    if args.priority is not None:
        fields["priority"] = args.priority
    if args.waiting_on is not None:
        fields["waiting_on"] = args.waiting_on
    if args.next_action is not None:
        fields["next_action"] = args.next_action
    if args.discussion is not None:
        fields["discussion"] = validate_discussion(args.discussion)
    for key, value in fields.items():
        if not isinstance(value, str) or not value.strip():
            raise TrackWorkError("validation_error", f"{key} must be non-empty", 2)
    return fields


def _cli_specs(args: argparse.Namespace) -> List[ItemSpec]:
    if not args.issue:
        raise TrackWorkError("validation_error", "Provide at least one --issue", 2)
    repo = args.repo
    if repo is not None and not REPO.fullmatch(repo):
        raise TrackWorkError("validation_error", "Invalid repository (expected owner/repo)", 2)
    fields = _parse_cli_fields(args)
    specs = [ItemSpec(parse_ref(value, repo), fields) for value in args.issue]
    keys = [spec.issue.key for spec in specs]
    if len(set(keys)) != len(keys):
        raise TrackWorkError("validation_error", "Duplicate issue reference supplied", 2)
    return specs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Track GitHub issues in a configured GitHub Project")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_project_options(command: argparse.ArgumentParser) -> None:
        command.add_argument("--config", help="Path to a track-work JSON config")
        command.add_argument("--owner", help="GitHub owner login or @me")
        command.add_argument("--project", help="Project title")
        command.add_argument("--project-number", type=int, dest="project_number")
        command.add_argument("--project-url", dest="project_url")

    discover = sub.add_parser("discover", help="Discover and inspect the configured project")
    add_project_options(discover)

    update = sub.add_parser("update", help="Add issues and update supplied fields")
    add_project_options(update)
    update.add_argument("--repo", help="Repository (owner/repo) for numeric issue numbers")
    update.add_argument("--issue", action="append", help="Issue URL, owner/repo#number or number")
    update.add_argument("--status")
    update.add_argument("--priority")
    update.add_argument("--waiting-on", dest="waiting_on")
    update.add_argument("--next-action", dest="next_action")
    update.add_argument("--discussion")
    update.add_argument("--dry-run", action="store_true")

    reconcile = sub.add_parser("reconcile", help="Reconcile a JSON plan of issue updates")
    add_project_options(reconcile)
    reconcile.add_argument("--input", required=True, help="Plan JSON path or - for stdin")
    reconcile.add_argument("--dry-run", action="store_true")

    maintain = sub.add_parser("maintain", help="Mark closed issues Done and archive completed items")
    add_project_options(maintain)
    maintain.add_argument("--archive-days", type=int, default=DEFAULT_ARCHIVE_DAYS,
                          dest="archive_days")
    maintain.add_argument("--dry-run", action="store_true")
    return parser


def run(
    argv: Optional[List[str]] = None,
    client: Any = None,
    cwd: Optional[Path] = None,
    env: Optional[Dict[str, str]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = resolve_config(vars(args), cwd=cwd, env=env)
    specs: Optional[List[ItemSpec]] = None
    if args.command == "update":
        specs = _cli_specs(args)
    elif args.command == "reconcile":
        specs = load_plan(args.input)
    elif args.command == "maintain" and args.archive_days < 0:
        raise TrackWorkError("validation_error", "archive-days must be non-negative", 2)
    active_client = client or GhClient()
    project = open_project(active_client, config)
    if args.command == "discover":
        return discover_project(project, config)
    if args.command in ("update", "reconcile"):
        return apply_specs(active_client, project, specs or [], args.dry_run)
    if args.command == "maintain":
        return maintain_project(
            active_client, project, args.dry_run, args.archive_days, now=now
        )
    raise TrackWorkError("validation_error", "Unknown command", 2)


def main(argv: Optional[List[str]] = None) -> int:
    try:
        report = run(argv)
    except TrackWorkError as exc:
        print(json.dumps({
            "ok": False,
            "error": {"kind": exc.kind, "message": _safe(exc.message)},
        }, indent=2, sort_keys=True), file=sys.stderr)
        return exc.exit_code
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
