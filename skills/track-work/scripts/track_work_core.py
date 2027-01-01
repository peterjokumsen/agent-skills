#!/usr/bin/env python3
"""Validation, configuration and issue-handover helpers for track-work."""
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

CONFIG_VERSION = 1
DEFAULT_ARCHIVE_DAYS = 14
DEFAULT_TRACKING_LABEL = "work-tracked"
DEFAULT_DONE_STATUS = "Done"
DEFAULT_BACKLOG_STATUS = "Backlog"
COORDINATION_START = "<!-- track-work:coordination:start -->"
COORDINATION_END = "<!-- track-work:coordination:end -->"
COORDINATION_HEADING = "## Agent-managed coordination"
COORDINATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SOURCE_REF_SHORT = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+#[1-9]\d*$")
FIELD_KEYS = ("status", "priority", "next_action", "waiting_on", "discussion")
DEFAULT_FIELDS = {
    "status": "Status",
    "priority": "Priority",
    "next_action": "Next action",
    "waiting_on": "Waiting on",
    "discussion": "Discussion",
}
FIELD_TYPES = {
    "status": "SINGLE_SELECT",
    "priority": "SINGLE_SELECT",
    "next_action": "TEXT",
    "waiting_on": "SINGLE_SELECT",
    "discussion": "TEXT",
}
MAX_CONFIG_BYTES = 1024 * 1024
MAX_PLAN_BYTES = 5 * 1024 * 1024
MAX_ISSUE_BODY = 65536
HANDOVER_START = "<!-- track-work:handover:start -->"
HANDOVER_END = "<!-- track-work:handover:end -->"
HANDOVER_HEADING = "## Agent-managed work handover"
FULL_REF_REPO_ERROR = "Do not combine repo with a full issue reference"
SELECTOR_KEYS = ("project", "project_url", "project_number")
ISSUE_URL = re.compile(
    r"^https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)/issues/([1-9]\d*)/?$"
)
SHORT_REF = re.compile(r"^([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)#([1-9]\d*)$")
PROJECT_URL = re.compile(
    r"^https://github\.com/(?:users|orgs)/([A-Za-z0-9-]+)/projects/([1-9]\d*)/?$"
)
OWNER = re.compile(r"^@me$|^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
REPO = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$")
LABEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,49}$")
RELATED_SHORT = re.compile(r"^(?:#|[A-Za-z0-9-]+/[A-Za-z0-9_.-]+#)[1-9]\d*$")
RELATED_URL = re.compile(
    r"^https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/(?:issues|pull)/[1-9]\d*$"
)
URL_IN_TEXT = re.compile(r"https?://[^\s<>\"']+")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
HANDOVER_LINE = re.compile(r"^- \*\*([^*]+):\*\* ?(.*)$")
SENSITIVE_PATTERNS = (
    re.compile(r"(?i)\bgh[pousr]_\w{10,}"),
    re.compile(r"(?i)\bgithub_pat_\w{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token)\s*[:=]\s*\S+"),
    re.compile(r"(?i)\bauthorization:\s*bearer\s+\S+"),
    re.compile(r"https?://[^/\s:@]+:[^/\s@]+@"),
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
)
ALLOWED_PLAN_KEYS = {
    "issue", "repo", "number", "status", "priority", "waiting_on",
    "next_action", "discussion", "related", "blockers",
}


class TrackWorkError(Exception):
    """Structured, credential-safe failure with a stable exit code."""

    def __init__(self, kind: str, message: str, exit_code: int = 2):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.exit_code = exit_code


@dataclass
class Config:
    owner: Optional[str]
    selector_type: Optional[str]
    selector: Any
    tracking_label: str
    sources: List[str] = field(default_factory=list)
    issue_only: bool = False
    fields: Dict[str, str] = field(default_factory=lambda: dict(DEFAULT_FIELDS))
    done_status: str = DEFAULT_DONE_STATUS
    backlog_status: str = DEFAULT_BACKLOG_STATUS
    status_options: List[str] = field(default_factory=list)
    priority_options: List[str] = field(default_factory=list)
    waiting_on_options: List[str] = field(default_factory=list)
    archive_days: int = DEFAULT_ARCHIVE_DAYS
    archive_enabled: bool = True
    version: int = CONFIG_VERSION
    coordination_repository: Optional[str] = None
    coordination_label: Optional[str] = None


@dataclass(frozen=True)
class RepositoryGuard:
    repository: str
    repository_id: str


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
    state_reason: Optional[str]
    closed_at: Optional[str]
    repo: str
    repo_id: str
    repo_private: bool
    body: str
    labels: List[str]

    @property
    def closed(self) -> bool:
        return self.state.upper() == "CLOSED"

    @property
    def not_planned(self) -> bool:
        reason = (self.state_reason or "").upper()
        return self.closed and reason == "NOT_PLANNED"


@dataclass
class ProjectItem:
    id: str
    content_type: str
    content_id: Optional[str]
    issue_url: Optional[str]
    repo: Optional[str]
    state: Optional[str]
    state_reason: Optional[str]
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
    related: Optional[List[str]] = None
    blockers: Optional[str] = None


@dataclass
class Handover:
    status: Optional[str]
    next_action: Optional[str]
    waiting_on: Optional[str]
    related: Optional[str]
    blockers: Optional[str]
    last_update: Optional[str]
    raw_block: str


def safe_text(text: str, limit: int = 300) -> str:
    clean = CONTROL.sub(" ", str(text or "")).strip()
    clean = re.sub(r"\s+", " ", clean)
    return clean[:limit]


def one_line(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def error_entry(issue: str, stage: str, exc: TrackWorkError) -> Dict[str, str]:
    return {
        "issue": issue, "stage": stage, "kind": exc.kind,
        "message": safe_text(exc.message),
    }


def _git_root(cwd: Path) -> Optional[Path]:
    for directory in [cwd, *cwd.parents]:
        if (directory / ".git").exists():
            return directory.resolve()
    return None


def trusted_roots(cwd: Path, env: Dict[str, str]) -> List[Path]:
    home = Path(env.get("HOME") or str(Path.home()))
    config_dir = Path(env.get("XDG_CONFIG_HOME") or home / ".config") / "track-work"
    roots = [cwd.resolve(), config_dir.resolve()]
    git_root = _git_root(cwd)
    if git_root is not None:
        roots.append(git_root)
    return roots


def _within(path: Path, roots: List[Path]) -> bool:
    return any(path == root or root in path.parents for root in roots)


def _check_file(raw: str, roots: List[Path], max_bytes: int, cwd: Optional[Path] = None) -> Path:
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise TrackWorkError("config_invalid", "File path must be a non-empty trusted path", 2)
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute() and cwd is not None:
        candidate = cwd / candidate
    if candidate.is_symlink():
        raise TrackWorkError("path_not_allowed", "Symlink paths are not allowed", 2)
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        raise TrackWorkError("config_invalid", f"Unable to read file: {candidate}", 2) from None
    if not _within(resolved, roots):
        raise TrackWorkError(
            "path_not_allowed", "Path must be inside the working tree or config directory", 2
        )
    if not resolved.is_file():
        raise TrackWorkError("config_invalid", f"File is not a regular file: {resolved}", 2)
    if resolved.stat().st_size > max_bytes:
        raise TrackWorkError("config_invalid", "File exceeds size limit", 2)
    return resolved


def read_json_file(raw: str, roots: List[Path], max_bytes: int, kind: str,
                   cwd: Optional[Path] = None) -> Any:
    path = _check_file(raw, roots, max_bytes, cwd)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        raise TrackWorkError(kind, "Unable to read JSON file", 2) from None
    try:
        return json.loads(text)
    except ValueError:
        raise TrackWorkError(kind, "Malformed JSON input", 2) from None


def _validate_label_name(name: Any) -> str:
    if not isinstance(name, str) or not LABEL_NAME.fullmatch(name):
        raise TrackWorkError("config_invalid", "Invalid tracking label name", 2)
    return name


LEGACY_CONFIG_KEYS = {
    "owner", "project", "project_number", "project_url", "tracking_label",
}
V1_CONFIG_KEYS = {
    "version", "owner", "project", "project_number", "project_url",
    "tracking_label", "fields", "lifecycle", "status_options",
    "priority_options", "waiting_on_options", "archive", "coordination",
}


def user_config_path(env: Optional[Dict[str, str]] = None) -> Path:
    active_env = dict(os.environ if env is None else env)
    home = Path(active_env.get("HOME") or str(Path.home()))
    base = Path(active_env.get("XDG_CONFIG_HOME") or home / ".config")
    return base / "track-work" / "config.json"


def _validate_nonempty_text(value: Any, label: str) -> str:
    if (not isinstance(value, str) or not value.strip()
            or CONTROL.search(value.strip())):
        raise TrackWorkError(
            "config_invalid", f"{label} must be a non-empty single-line string", 2
        )
    return value.strip()


def _validate_string_list(value: Any, label: str) -> List[str]:
    if not isinstance(value, list):
        raise TrackWorkError("config_invalid", f"{label} must be a list of strings", 2)
    result: List[str] = []
    for item in value:
        text = _validate_nonempty_text(item, label)
        if text in result:
            raise TrackWorkError("config_invalid", f"{label} contains duplicate value: {text}", 2)
        result.append(text)
    return result


def _validate_fields_map(value: Any) -> Dict[str, str]:
    if not isinstance(value, dict):
        raise TrackWorkError("config_invalid", "fields must be an object", 2)
    unknown = sorted(key for key in value if key not in FIELD_KEYS)
    if unknown:
        raise TrackWorkError(
            "config_invalid", f"Unknown fields config key(s): {', '.join(unknown)}", 2
        )
    return {
        key: _validate_nonempty_text(item, f"fields.{key}")
        for key, item in value.items()
    }


def _validate_lifecycle(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise TrackWorkError("config_invalid", "lifecycle must be an object", 2)
    allowed = {"done_status", "backlog_status"}
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise TrackWorkError(
            "config_invalid", f"Unknown lifecycle config key(s): {', '.join(unknown)}", 2
        )
    return {
        key: _validate_nonempty_text(item, f"lifecycle.{key}")
        for key, item in value.items()
    }


def _validate_archive(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise TrackWorkError("config_invalid", "archive must be an object", 2)
    allowed = {"enabled", "days"}
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise TrackWorkError(
            "config_invalid", f"Unknown archive config key(s): {', '.join(unknown)}", 2
        )
    result: Dict[str, Any] = {}
    if "enabled" in value:
        if not isinstance(value["enabled"], bool):
            raise TrackWorkError("config_invalid", "archive.enabled must be a boolean", 2)
        result["enabled"] = value["enabled"]
    if "days" in value:
        days = value["days"]
        if isinstance(days, bool) or not isinstance(days, int) or days < 0:
            raise TrackWorkError(
                "config_invalid", "archive.days must be a non-negative integer", 2
            )
        result["days"] = days
    return result


def _validate_coordination(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise TrackWorkError("config_invalid", "coordination must be an object", 2)
    allowed = {"repository", "label"}
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise TrackWorkError(
            "config_invalid", f"Unknown coordination config key(s): {', '.join(unknown)}", 2
        )
    result: Dict[str, Any] = {}
    if "repository" in value:
        repository = _validate_nonempty_text(
            value["repository"], "coordination.repository"
        )
        if not REPO.fullmatch(repository):
            raise TrackWorkError(
                "config_invalid",
                "coordination.repository must be OWNER/REPO", 2,
            )
        result["repository"] = repository
    if "label" in value:
        result["label"] = _validate_label_name(value["label"])
    return result


def _validate_schema_keys(data: Dict[str, Any]) -> None:
    if "version" not in data:
        unknown = sorted(set(data) - LEGACY_CONFIG_KEYS)
        if unknown:
            raise TrackWorkError(
                "config_invalid",
                "Legacy config keys are limited to owner/project/project_number/"
                f"project_url/tracking_label; unknown key(s): {', '.join(unknown)}. "
                "Use version: 1 for the extended schema",
                2,
            )
        return
    version = data.get("version")
    if isinstance(version, bool) or version != CONFIG_VERSION:
        raise TrackWorkError(
            "config_invalid", f"Unsupported config version: expected {CONFIG_VERSION}", 2
        )
    unknown = sorted(set(data) - V1_CONFIG_KEYS)
    if unknown:
        raise TrackWorkError(
            "config_invalid", f"Unknown config key(s): {', '.join(unknown)}", 2
        )


def _validate_layer_entry(key: str, value: Any) -> Any:
    if key == "project_number":
        return _validate_project_number(value)
    if key == "tracking_label":
        return _validate_label_name(value)
    if key in ("owner", "project", "project_url"):
        return _validate_nonempty_text(value, key)
    if key == "fields":
        return _validate_fields_map(value)
    if key == "lifecycle":
        return _validate_lifecycle(value)
    if key in ("status_options", "priority_options", "waiting_on_options"):
        return _validate_string_list(value, key)
    if key == "archive":
        return _validate_archive(value)
    if key == "coordination":
        return _validate_coordination(value)
    raise TrackWorkError("config_invalid", f"Unknown config key: {key}", 2)


def _validate_layer(data: Any, source: str) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise TrackWorkError("config_invalid", f"Config must be a JSON object: {source}", 2)
    _validate_schema_keys(data)
    selectors = [key for key in SELECTOR_KEYS if key in data]
    if len(selectors) > 1:
        raise TrackWorkError("config_invalid", "Config must define at most one project selector", 2)
    validated: Dict[str, Any] = {"version": CONFIG_VERSION}
    for key, value in data.items():
        if key != "version":
            validated[key] = _validate_layer_entry(key, value)
    return validated


def validate_config_data(data: Any, source: str = "config") -> Dict[str, Any]:
    return _validate_layer(data, source)


def _validate_project_number(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise TrackWorkError("config_invalid", "project_number must be a positive integer", 2)
    return value


def _merge_layer(merged: Dict[str, Any], data: Dict[str, Any], source: str,
                 sources: List[str]) -> None:
    if any(key in data for key in SELECTOR_KEYS):
        for key in SELECTOR_KEYS:
            merged.pop(key, None)
    for key, value in data.items():
        if key in ("fields", "lifecycle", "archive", "coordination") and isinstance(value, dict):
            target = merged.get(key)
            target = dict(target) if isinstance(target, dict) else {}
            target.update(value)
            merged[key] = target
        else:
            merged[key] = value
    sources.append(source)


def _repo_config_path(cwd: Path, roots: List[Path]) -> Optional[str]:
    git_root = _git_root(cwd)
    endpoint = git_root if git_root is not None else cwd.resolve()
    current = cwd.resolve()
    while True:
        candidate = current / ".github" / "track-work.json"
        if candidate.exists():
            resolved = _check_file(str(candidate), roots, MAX_CONFIG_BYTES)
            return str(resolved)
        if current == endpoint or current.parent == current:
            return None
        current = current.parent


def _load_files(args: Dict[str, Any], cwd: Path, env: Dict[str, str],
                roots: List[Path]) -> Tuple[Dict[str, Any], List[str]]:
    merged: Dict[str, Any] = {}
    sources: List[str] = []
    explicit = args.get("config")
    if explicit:
        data = read_json_file(explicit, roots, MAX_CONFIG_BYTES, "config_invalid", cwd)
        _merge_layer(merged, _validate_layer(data, str(explicit)), str(explicit), sources)
        return merged, sources
    global_path = user_config_path(env)
    if global_path.exists():
        resolved = _check_file(str(global_path), roots, MAX_CONFIG_BYTES, cwd)
        data = read_json_file(str(resolved), roots, MAX_CONFIG_BYTES, "config_invalid", cwd)
        _merge_layer(merged, _validate_layer(data, str(resolved)), str(resolved), sources)
    repo_path = _repo_config_path(cwd, roots)
    if repo_path is not None:
        data = read_json_file(repo_path, roots, MAX_CONFIG_BYTES, "config_invalid", cwd)
        _merge_layer(merged, _validate_layer(data, repo_path), repo_path, sources)
    return merged, sources


def _parse_bool_env(raw: str, name: str) -> bool:
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise TrackWorkError("config_invalid", f"{name} must be true or false", 2)


def _parse_int_env(env: Dict[str, str], name: str) -> int:
    try:
        return int(env[name])
    except ValueError:
        raise TrackWorkError("config_invalid", f"{name} must be an integer", 2) from None


def _env_fields_layer(env: Dict[str, str]) -> Dict[str, Any]:
    field_env = {
        "status": "TRACK_WORK_STATUS_FIELD",
        "priority": "TRACK_WORK_PRIORITY_FIELD",
        "next_action": "TRACK_WORK_NEXT_ACTION_FIELD",
        "waiting_on": "TRACK_WORK_WAITING_ON_FIELD",
        "discussion": "TRACK_WORK_DISCUSSION_FIELD",
    }
    fields = {key: env[name] for key, name in field_env.items() if name in env}
    return {"fields": _validate_fields_map(fields)} if fields else {}


def _env_lifecycle_layer(env: Dict[str, str]) -> Dict[str, Any]:
    lifecycle = {}
    if "TRACK_WORK_DONE_STATUS" in env:
        lifecycle["done_status"] = env["TRACK_WORK_DONE_STATUS"]
    if "TRACK_WORK_BACKLOG_STATUS" in env:
        lifecycle["backlog_status"] = env["TRACK_WORK_BACKLOG_STATUS"]
    return {"lifecycle": _validate_lifecycle(lifecycle)} if lifecycle else {}


def _env_option_layers(env: Dict[str, str]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, name in (
        ("status_options", "TRACK_WORK_STATUS_OPTIONS"),
        ("priority_options", "TRACK_WORK_PRIORITY_OPTIONS"),
        ("waiting_on_options", "TRACK_WORK_WAITING_ON_OPTIONS"),
    ):
        if name in env:
            result[key] = _validate_string_list(
                [item.strip() for item in env[name].split(",")], name
            )
    return result


def _env_archive_layer(env: Dict[str, str]) -> Dict[str, Any]:
    archive: Dict[str, Any] = {}
    if "TRACK_WORK_ARCHIVE_DAYS" in env:
        archive["days"] = _parse_int_env(env, "TRACK_WORK_ARCHIVE_DAYS")
    if "TRACK_WORK_ARCHIVE_ENABLED" in env:
        archive["enabled"] = _parse_bool_env(
            env["TRACK_WORK_ARCHIVE_ENABLED"], "TRACK_WORK_ARCHIVE_ENABLED"
        )
    return {"archive": _validate_archive(archive)} if archive else {}


def _env_coordination_layer(env: Dict[str, str]) -> Dict[str, Any]:
    coordination: Dict[str, Any] = {}
    if "TRACK_WORK_COORDINATION_REPOSITORY" in env:
        coordination["repository"] = env["TRACK_WORK_COORDINATION_REPOSITORY"]
    if "TRACK_WORK_COORDINATION_LABEL" in env:
        coordination["label"] = env["TRACK_WORK_COORDINATION_LABEL"]
    return {"coordination": _validate_coordination(coordination)} if coordination else {}


def _env_layer(env: Dict[str, str]) -> Dict[str, Any]:
    layer: Dict[str, Any] = {}
    names = {
        "owner": "TRACK_WORK_OWNER", "project": "TRACK_WORK_PROJECT",
        "project_url": "TRACK_WORK_PROJECT_URL",
        "tracking_label": "TRACK_WORK_TRACKING_LABEL",
    }
    for key, name in names.items():
        if name in env:
            layer[key] = env[name]
    if "TRACK_WORK_PROJECT_NUMBER" in env:
        layer["project_number"] = _validate_project_number(
            _parse_int_env(env, "TRACK_WORK_PROJECT_NUMBER")
        )
    for extra in (
        _env_fields_layer(env), _env_lifecycle_layer(env),
        _env_option_layers(env), _env_archive_layer(env),
        _env_coordination_layer(env),
    ):
        layer.update(extra)
    return layer


def _cli_selector_layer(args: Dict[str, Any]) -> Dict[str, Any]:
    return {
        key: args[key]
        for key in ("owner", "project", "project_number", "project_url", "tracking_label")
        if args.get(key) is not None
    }


def _cli_fields_layer(args: Dict[str, Any]) -> Dict[str, Any]:
    field_flags = {
        "status": "status_field", "priority": "priority_field",
        "next_action": "next_action_field", "waiting_on": "waiting_on_field",
        "discussion": "discussion_field",
    }
    fields = {key: args.get(flag) for key, flag in field_flags.items()
              if args.get(flag) is not None}
    return {"fields": _validate_fields_map(fields)} if fields else {}


def _cli_lifecycle_layer(args: Dict[str, Any]) -> Dict[str, Any]:
    lifecycle = {}
    if args.get("done_status") is not None:
        lifecycle["done_status"] = args.get("done_status")
    if args.get("backlog_status") is not None:
        lifecycle["backlog_status"] = args.get("backlog_status")
    return {"lifecycle": _validate_lifecycle(lifecycle)} if lifecycle else {}


def _cli_options_layer(args: Dict[str, Any]) -> Dict[str, Any]:
    layer: Dict[str, Any] = {}
    for key in ("status_options", "priority_options", "waiting_on_options"):
        value = args.get(key)
        if value is not None:
            layer[key] = _validate_string_list(value, key)
    return layer


def _cli_archive_layer(args: Dict[str, Any]) -> Dict[str, Any]:
    archive: Dict[str, Any] = {}
    if args.get("archive_days") is not None:
        archive["days"] = args.get("archive_days")
    if args.get("archive_enabled") is not None:
        archive["enabled"] = args.get("archive_enabled")
    return {"archive": _validate_archive(archive)} if archive else {}


def _cli_coordination_layer(args: Dict[str, Any]) -> Dict[str, Any]:
    coordination: Dict[str, Any] = {}
    if args.get("coordination_repository") is not None:
        coordination["repository"] = args.get("coordination_repository")
    if args.get("coordination_label") is not None:
        coordination["label"] = args.get("coordination_label")
    return {"coordination": _validate_coordination(coordination)} if coordination else {}


def _cli_layer(args: Dict[str, Any]) -> Dict[str, Any]:
    layer = _cli_selector_layer(args)
    for extra in (
        _cli_fields_layer(args), _cli_lifecycle_layer(args),
        _cli_options_layer(args), _cli_archive_layer(args),
        _cli_coordination_layer(args),
    ):
        layer.update(extra)
    return layer


def _resolve_selector(merged: Dict[str, Any]) -> Tuple[Optional[str], Optional[str], Any]:
    selectors = [key for key in SELECTOR_KEYS if key in merged]
    if len(selectors) != 1:
        raise TrackWorkError(
            "config_invalid", "Configure exactly one of project, project_number or project_url", 2
        )
    selector_key = selectors[0]
    owner = merged.get("owner")
    if owner is not None and (not isinstance(owner, str) or not OWNER.fullmatch(owner)):
        raise TrackWorkError("config_invalid", "Invalid owner login", 2)
    if selector_key == "project_url":
        return _resolve_project_url(merged["project_url"], owner)
    if not owner:
        raise TrackWorkError("owner_required", "Configure an owner for the project", 2)
    if selector_key == "project_number":
        return owner, "number", _validate_project_number(merged["project_number"])
    title = merged["project"]
    if not isinstance(title, str) or not title.strip():
        raise TrackWorkError("config_invalid", "project must be a non-empty string", 2)
    return owner, "title", title


def _resolve_project_url(url: Any, owner: Optional[str]) -> Tuple[str, str, int]:
    match = PROJECT_URL.fullmatch(url) if isinstance(url, str) else None
    if not match:
        raise TrackWorkError(
            "config_invalid",
            "project_url must be https://github.com/users/<owner>/projects/<number> "
            "or https://github.com/orgs/<owner>/projects/<number>",
            2,
        )
    parsed_owner, number = match.group(1), int(match.group(2))
    if owner not in (None, "@me") and owner != parsed_owner:
        raise TrackWorkError("config_invalid", "owner conflicts with project_url owner", 2)
    return parsed_owner, "number", number


ENV_SOURCE_NAMES = {
    "owner": "TRACK_WORK_OWNER", "project": "TRACK_WORK_PROJECT",
    "project_url": "TRACK_WORK_PROJECT_URL",
    "tracking_label": "TRACK_WORK_TRACKING_LABEL",
    "project_number": "TRACK_WORK_PROJECT_NUMBER",
    "fields": "TRACK_WORK_FIELDS", "lifecycle": "TRACK_WORK_LIFECYCLE",
    "status_options": "TRACK_WORK_STATUS_OPTIONS",
    "priority_options": "TRACK_WORK_PRIORITY_OPTIONS",
    "waiting_on_options": "TRACK_WORK_WAITING_ON_OPTIONS",
    "archive": "TRACK_WORK_ARCHIVE",
    "coordination": "TRACK_WORK_COORDINATION",
}


def _merge_runtime_layers(args: Dict[str, Any], env: Dict[str, str],
                          merged: Dict[str, Any], sources: List[str]) -> None:
    for key, value in _env_layer(env).items():
        _merge_layer(
            merged, {key: value}, f"env:{ENV_SOURCE_NAMES[key]}", sources
        )
    for key, value in _cli_layer(args).items():
        _merge_layer(merged, {key: value}, f"cli:{key}", sources)


def _resolve_fields_setting(merged: Dict[str, Any]) -> Dict[str, str]:
    fields = dict(DEFAULT_FIELDS)
    fields.update(merged.get("fields") or {})
    if len(set(fields.values())) != len(fields):
        raise TrackWorkError(
            "config_invalid", "Configured project field mappings must be unique", 2
        )
    return fields


def _resolve_lifecycle_setting(merged: Dict[str, Any]) -> Tuple[str, str]:
    lifecycle = merged.get("lifecycle") or {}
    done_status = _validate_nonempty_text(
        lifecycle.get("done_status", DEFAULT_DONE_STATUS), "lifecycle.done_status"
    )
    backlog_status = _validate_nonempty_text(
        lifecycle.get("backlog_status", DEFAULT_BACKLOG_STATUS),
        "lifecycle.backlog_status",
    )
    if done_status == backlog_status:
        raise TrackWorkError(
            "config_invalid", "lifecycle.done_status and backlog_status must differ", 2
        )
    return done_status, backlog_status


def _resolve_archive_setting(merged: Dict[str, Any]) -> Tuple[int, bool]:
    archive = merged.get("archive") or {}
    archive_days = archive.get("days", DEFAULT_ARCHIVE_DAYS)
    if isinstance(archive_days, bool) or not isinstance(archive_days, int) or archive_days < 0:
        raise TrackWorkError(
            "config_invalid", "archive.days must be a non-negative integer", 2
        )
    archive_enabled = archive.get("enabled", True)
    if not isinstance(archive_enabled, bool):
        raise TrackWorkError("config_invalid", "archive.enabled must be a boolean", 2)
    return archive_days, archive_enabled


def _resolve_coordination_setting(merged: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    coordination = merged.get("coordination") or {}
    if not isinstance(coordination, dict):
        raise TrackWorkError("config_invalid", "coordination must be an object", 2)
    repository = coordination.get("repository")
    label = coordination.get("label")
    if repository is not None:
        if not isinstance(repository, str) or not REPO.fullmatch(repository):
            raise TrackWorkError(
                "config_invalid",
                "coordination.repository must be OWNER/REPO", 2,
            )
    if label is not None and repository is None:
        raise TrackWorkError(
            "config_invalid",
            "coordination.label requires coordination.repository", 2,
        )
    return repository, label


def _resolved_settings(merged: Dict[str, Any]) -> Dict[str, Any]:
    label = _validate_label_name(merged.get("tracking_label", DEFAULT_TRACKING_LABEL))
    fields = _resolve_fields_setting(merged)
    done_status, backlog_status = _resolve_lifecycle_setting(merged)
    status_options = _validate_string_list(
        merged.get("status_options", []), "status_options"
    )
    if status_options:
        missing = [
            status for status in (done_status, backlog_status)
            if status not in status_options
        ]
        if missing:
            raise TrackWorkError(
                "config_invalid",
                f"status_options must include configured lifecycle status '{missing[0]}'",
                2,
            )
    priority_options = _validate_string_list(
        merged.get("priority_options", []), "priority_options"
    )
    waiting_on_options = _validate_string_list(
        merged.get("waiting_on_options", []), "waiting_on_options"
    )
    archive_days, archive_enabled = _resolve_archive_setting(merged)
    coordination_repository, coordination_label = _resolve_coordination_setting(merged)
    return {
        "label": label, "options": {
            "fields": fields, "done_status": done_status,
            "backlog_status": backlog_status,
            "status_options": status_options,
            "priority_options": priority_options,
            "waiting_on_options": waiting_on_options,
            "archive_days": archive_days, "archive_enabled": archive_enabled,
            "version": CONFIG_VERSION,
            "coordination_repository": coordination_repository,
            "coordination_label": coordination_label,
        },
    }


def resolve_config(args: Dict[str, Any], cwd: Optional[Path] = None,
                   env: Optional[Dict[str, str]] = None,
                   require_project: bool = True) -> Config:
    env = dict(os.environ if env is None else env)
    cwd = Path.cwd() if cwd is None else Path(cwd)
    roots = trusted_roots(cwd, env)
    merged, sources = _load_files(args, cwd, env, roots)
    _merge_runtime_layers(args, env, merged, sources)
    settings = _resolved_settings(merged)
    if not require_project:
        return Config(
            None, None, None, settings["label"], sources, True,
            **settings["options"],
        )
    selectors = [key for key in SELECTOR_KEYS if key in merged]
    if not selectors:
        raise TrackWorkError(
            "configuration_missing",
            "No GitHub Project configuration found. Run the track-work setup command "
            "interactively to discover accessible projects and fields, or pass "
            "--project-url/--project-number/--owner/--project, environment variables, "
            "repository .github/track-work.json, or user configuration at "
            f"{user_config_path(env)}. Non-interactive runs require an explicit selector.",
            2,
        )
    owner, selector_type, selector = _resolve_selector(merged)
    return Config(
        owner, selector_type, selector, settings["label"], sources, False,
        **settings["options"],
    )


def parse_ref(value: Any, repo: Optional[str] = None) -> IssueRef:
    if not isinstance(value, str) or not value.strip():
        raise TrackWorkError("validation_error", "Issue reference must be a non-empty string", 2)
    value = value.strip()
    if value.isdigit():
        return _parse_numeric_ref(value, repo)
    if "#" in value:
        return _parse_short_ref(value, repo)
    return _parse_url_ref(value, repo)


def _parse_numeric_ref(value: str, repo: Optional[str]) -> IssueRef:
    if repo is None:
        raise TrackWorkError("validation_error", "Numeric issue reference requires a repo", 2)
    if not REPO.fullmatch(repo):
        raise TrackWorkError("validation_error", "Invalid repository (expected owner/repo)", 2)
    number = int(value)
    if number < 1:
        raise TrackWorkError("validation_error", "Issue number must be positive", 2)
    return IssueRef(repo, number)


def _ensure_no_repo_override(repo: Optional[str]) -> None:
    if repo is not None:
        raise TrackWorkError("validation_error", FULL_REF_REPO_ERROR, 2)


def _parse_short_ref(value: str, repo: Optional[str]) -> IssueRef:
    match = SHORT_REF.fullmatch(value)
    if not match:
        raise TrackWorkError("validation_error", "Invalid issue reference", 2)
    _ensure_no_repo_override(repo)
    return IssueRef(f"{match.group(1)}/{match.group(2)}", int(match.group(3)))


def _parse_url_ref(value: str, repo: Optional[str]) -> IssueRef:
    match = ISSUE_URL.fullmatch(value)
    if not match:
        raise TrackWorkError(
            "validation_error", "Issue reference must be owner/repo#number or an issue URL", 2
        )
    _ensure_no_repo_override(repo)
    return IssueRef(f"{match.group(1)}/{match.group(2)}", int(match.group(3)))


def validate_discussion(text: Any) -> str:
    if not isinstance(text, str) or not text.strip():
        raise TrackWorkError("validation_error", "Discussion must be non-empty text with a URL", 2)
    urls = URL_IN_TEXT.findall(text)
    if not urls:
        raise TrackWorkError("validation_error", "Discussion must contain an http(s) URL", 2)
    safe = False
    for url in urls:
        if _safe_discussion_url(url.rstrip(".,;:!?)]}")):
            safe = True
    if not safe:
        raise TrackWorkError("validation_error", "Discussion must contain a valid http(s) URL", 2)
    return text


def _safe_discussion_url(candidate: str) -> bool:
    try:
        parts = urlsplit(candidate)
        host = parts.hostname
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host:
        return False
    if parts.username or parts.password:
        raise TrackWorkError(
            "validation_error", "Discussion URL must not contain credentials", 2
        )
    return True


def normalize_related(values: Any) -> List[str]:
    if not isinstance(values, list):
        raise TrackWorkError("validation_error", "related must be a list of issue/PR references", 2)
    result: List[str] = []
    for raw in values:
        if not isinstance(raw, str) or not raw.strip():
            raise TrackWorkError("validation_error", "Related reference must be a non-empty string", 2)
        ref = raw.strip()
        if not (RELATED_SHORT.fullmatch(ref) or RELATED_URL.fullmatch(ref)):
            raise TrackWorkError(
                "validation_error",
                "Related items must be #N, owner/repo#N or GitHub issue/PR URLs",
                2,
            )
        if ref not in result:
            result.append(ref)
    return result


def normalize_source_refs(values: Any) -> List[str]:
    if not isinstance(values, list):
        raise TrackWorkError(
            "validation_error", "coordination sources must be a list", 2
        )
    result: List[str] = []
    for raw in values:
        if not isinstance(raw, str) or not raw.strip():
            raise TrackWorkError(
                "validation_error", "Coordination source reference must be non-empty", 2
            )
        ref = raw.strip()
        if not (SOURCE_REF_SHORT.fullmatch(ref) or RELATED_URL.fullmatch(ref)):
            raise TrackWorkError(
                "validation_error",
                "Coordination sources must be owner/repo#N or GitHub issue/PR URLs",
                2,
            )
        if ref not in result:
            result.append(ref)
    return result


def validate_coordination_id(value: Any) -> str:
    if not isinstance(value, str) or not COORDINATION_ID.fullmatch(value.strip()):
        raise TrackWorkError(
            "validation_error",
            "Coordination initiative ID must use letters, digits, '.', '_' or '-' "
            "and start with a letter or digit (maximum 64 characters)",
            2,
        )
    return value.strip()


def validate_issue_publication(
    public: bool, fields: List[Tuple[str, str]],
    forbidden_tokens: Optional[List[str]] = None,
) -> None:
    tokens = [
        token.lower() for token in (forbidden_tokens or [])
        if isinstance(token, str) and token.strip()
    ]
    for name, raw in fields:
        text = one_line(raw)
        _check_credentials(name, text)
        _check_links(name, text, public)
        if public:
            lowered = text.lower()
            for token in tokens:
                if token in lowered:
                    raise TrackWorkError(
                        "privacy_violation",
                        f"{name} contains a private coordination reference that "
                        "cannot be published to a public issue",
                        2,
                    )


def _check_credentials(name: str, text: str) -> None:
    if any(pattern.search(text) for pattern in SENSITIVE_PATTERNS):
        raise TrackWorkError(
            "privacy_violation",
            f"{name} appears to contain credentials or sensitive information",
            2,
        )


def _check_links(name: str, text: str, public: bool) -> None:
    for raw in URL_IN_TEXT.findall(text):
        candidate = raw.rstrip(".,;:!?)]}")
        if not _safe_discussion_url(candidate):
            raise TrackWorkError("privacy_violation", f"{name} contains an invalid URL", 2)
        if public and not RELATED_URL.fullmatch(candidate):
            raise TrackWorkError(
                "privacy_violation",
                f"{name} contains a non-issue link that cannot be published to a public issue",
                2,
            )


def _parse_plan_issue(raw: Dict[str, Any]) -> IssueRef:
    if "issue" in raw:
        return _parse_plan_issue_field(raw)
    if "number" in raw and "repo" in raw:
        return _parse_plan_repo_number(raw)
    raise TrackWorkError("invalid_plan", "Plan item requires an issue reference", 2)


def _parse_plan_issue_field(raw: Dict[str, Any]) -> IssueRef:
    if "number" in raw:
        raise TrackWorkError("invalid_plan", "Use issue or repo+number, not both", 2)
    issue = raw["issue"]
    repo = raw.get("repo")
    if isinstance(issue, bool) or not isinstance(issue, (str, int)):
        raise TrackWorkError("invalid_plan", "issue must be a reference string or number", 2)
    if isinstance(issue, int):
        if not isinstance(repo, str):
            raise TrackWorkError("invalid_plan", "Integer issue requires repo", 2)
        return parse_ref(str(issue), repo)
    return parse_ref(issue, repo)


def _parse_plan_repo_number(raw: Dict[str, Any]) -> IssueRef:
    repo = raw["repo"]
    number = raw["number"]
    if not isinstance(repo, str) or isinstance(number, bool) or not isinstance(number, int):
        raise TrackWorkError("invalid_plan", "repo+number must be a string and integer", 2)
    return parse_ref(str(number), repo)


def _validate_optional_text(raw: Any, key: str, allow_empty: bool = False) -> str:
    if not isinstance(raw, str) or (not allow_empty and not raw.strip()):
        raise TrackWorkError("invalid_plan", f"{key} must be a non-empty string", 2)
    return raw


def _parse_plan_fields(raw: Dict[str, Any]) -> Tuple[Dict[str, str], Optional[List[str]], Optional[str]]:
    fields: Dict[str, str] = {}
    for key in ("status", "priority", "waiting_on"):
        if key in raw:
            fields[key] = _validate_optional_text(raw[key], key)
    if "next_action" in raw:
        fields["next_action"] = _validate_optional_text(raw["next_action"], "next_action")
    if "discussion" in raw:
        fields["discussion"] = validate_discussion(_validate_optional_text(raw["discussion"], "discussion"))
    related = None
    if "related" in raw:
        related = normalize_related(raw["related"])
    blockers = None
    if "blockers" in raw:
        blockers = _validate_optional_text(raw["blockers"], "blockers", allow_empty=True)
    return fields, related, blockers


def _parse_plan_item(raw: Any) -> ItemSpec:
    if not isinstance(raw, dict):
        raise TrackWorkError("invalid_plan", "Each plan item must be an object", 2)
    unknown = sorted(set(raw) - ALLOWED_PLAN_KEYS)
    if unknown:
        raise TrackWorkError("invalid_plan", f"Unknown plan item key(s): {', '.join(unknown)}", 2)
    ref = _parse_plan_issue(raw)
    fields, related, blockers = _parse_plan_fields(raw)
    return ItemSpec(ref, fields, related, blockers)


def validate_plan_data(data: Any) -> List[ItemSpec]:
    if (not isinstance(data, dict) or set(data) - {"items", "coordination"}
            or not isinstance(data.get("items"), list)):
        raise TrackWorkError("invalid_plan", "Plan must be an object with an items array", 2)
    specs = [_parse_plan_item(item) for item in data["items"]]
    seen = set()
    for spec in specs:
        if spec.issue.key in seen:
            raise TrackWorkError("invalid_plan", f"Duplicate issue in plan: {spec.issue.key}", 2)
        seen.add(spec.issue.key)
    return specs


def load_plan_document(path: str, roots: List[Path],
                       cwd: Optional[Path] = None) -> Any:
    if path == "-":
        return _load_plan_stdin_document(sys.stdin.read())
    return read_json_file(path, roots, MAX_PLAN_BYTES, "invalid_plan", cwd)


def load_plan_file(path: str, roots: List[Path], cwd: Optional[Path] = None) -> List[ItemSpec]:
    return validate_plan_data(load_plan_document(path, roots, cwd))


def _load_plan_stdin_document(raw: str) -> Any:
    if len(raw.encode("utf-8")) > MAX_PLAN_BYTES:
        raise TrackWorkError("invalid_plan", "Plan input exceeds size limit", 2)
    try:
        return json.loads(raw)
    except ValueError:
        raise TrackWorkError("invalid_plan", "Malformed JSON plan", 2) from None


def _load_plan_stdin(raw: str) -> List[ItemSpec]:
    return validate_plan_data(_load_plan_stdin_document(raw))


def parse_handover(body: str) -> Optional[Handover]:
    start_count = body.count(HANDOVER_START)
    end_count = body.count(HANDOVER_END)
    if start_count == 0 and end_count == 0:
        return None
    if start_count != 1 or end_count != 1:
        raise TrackWorkError("handover_malformed", "Issue handover markers are malformed", 2)
    start = body.find(HANDOVER_START)
    end = body.find(HANDOVER_END)
    if end < start:
        raise TrackWorkError("handover_malformed", "Issue handover marker order is invalid", 2)
    end_index = end + len(HANDOVER_END)
    inner = body[start + len(HANDOVER_START):end]
    fields = _handover_fields(inner)
    return Handover(
        status=fields.get("Status"),
        next_action=fields.get("Next action"),
        waiting_on=fields.get("Waiting on"),
        related=fields.get("Related issues and PRs"),
        blockers=fields.get("Outstanding findings or blockers"),
        last_update=fields.get("Last meaningful update"),
        raw_block=body[start:end_index],
    )


def _handover_fields(inner: str) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    for line in inner.splitlines():
        match = HANDOVER_LINE.match(line.strip())
        if match:
            fields[match.group(1)] = match.group(2).strip()
    return fields


def render_handover(status: str, next_action: str, waiting_on: str,
                    related: str, blockers: str, last_update: str) -> str:
    lines = [
        HANDOVER_START,
        HANDOVER_HEADING,
        "",
        f"- **Status:** {one_line(status) or 'Not recorded'}",
        f"- **Next action:** {one_line(next_action) or 'Not recorded'}",
        f"- **Waiting on:** {one_line(waiting_on) or 'Not recorded'}",
        f"- **Related issues and PRs:** {one_line(related) or 'None recorded'}",
        f"- **Outstanding findings or blockers:** {one_line(blockers) or 'None recorded'}",
        f"- **Last meaningful update:** {one_line(last_update)}",
        HANDOVER_END,
    ]
    return "\n".join(lines)


def upsert_handover_body(body: str, block: str, existing: Optional[Handover]) -> str:
    if existing is not None:
        start = body.find(HANDOVER_START)
        end = body.find(HANDOVER_END) + len(HANDOVER_END)
        new_body = body[:start] + block + body[end:]
    elif not body:
        new_body = block + "\n"
    else:
        separator = _append_separator(body)
        new_body = body + separator + block + "\n"
    if len(new_body.encode("utf-8")) > MAX_ISSUE_BODY:
        raise TrackWorkError("issue_body_too_large", "Issue body exceeds GitHub size limit", 2)
    return new_body


def _append_separator(body: str) -> str:
    if body.endswith("\n\n"):
        return ""
    if body.endswith("\n"):
        return "\n"
    return "\n\n"


def format_related(values: List[str]) -> str:
    return ", ".join(values) if values else "None recorded"
