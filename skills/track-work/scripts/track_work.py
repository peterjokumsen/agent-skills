#!/usr/bin/env python3
"""Command-line entry point for the track-work skill."""
import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from track_work_core import (
    CONFIG_VERSION, Config, FIELD_KEYS, FIELD_TYPES, ItemSpec, PROJECT_URL,
    REPO, TrackWorkError, load_plan_document, normalize_related, parse_ref,
    resolve_config, safe_text, trusted_roots, user_config_path,
    validate_config_data, validate_discussion, validate_plan_data,
)
from track_work_coordination import (
    CoordinationSpec, coordinate, coordination_error_outcome,
    parse_coordination_plan,
)
from track_work_github import GhClient
from track_work_service import discover_project, maintain, reconcile


def _parse_cli_fields(args: argparse.Namespace) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    for key, value in (
        ("status", args.status), ("priority", args.priority),
        ("waiting_on", args.waiting_on), ("next_action", args.next_action),
    ):
        if value is not None:
            if not isinstance(value, str) or not value.strip():
                raise TrackWorkError("validation_error", f"{key} must be non-empty", 2)
            fields[key] = value
    if args.discussion is not None:
        fields["discussion"] = validate_discussion(args.discussion)
    return fields


def _cli_related(args: argparse.Namespace) -> Optional[List[str]]:
    if args.related is None:
        return None
    return normalize_related(args.related)


def _cli_blockers(args: argparse.Namespace) -> Optional[str]:
    if args.blockers is None:
        return None
    return args.blockers


def _cli_specs(args: argparse.Namespace) -> List[ItemSpec]:
    if not args.issue:
        raise TrackWorkError("validation_error", "Provide at least one --issue", 2)
    repo = args.repo
    if repo is not None and not REPO.fullmatch(repo):
        raise TrackWorkError("validation_error", "Invalid repository (expected owner/repo)", 2)
    fields = _parse_cli_fields(args)
    related = _cli_related(args)
    blockers = _cli_blockers(args)
    specs = [
        ItemSpec(parse_ref(value, repo), dict(fields), related, blockers)
        for value in args.issue
    ]
    keys = [spec.issue.key for spec in specs]
    if len(set(keys)) != len(keys):
        raise TrackWorkError("validation_error", "Duplicate issue reference supplied", 2)
    return specs


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", help="Path to a trusted track-work JSON config")
    parser.add_argument("--owner", help="GitHub owner login or @me")
    parser.add_argument("--project", help="Project title")
    parser.add_argument("--project-number", type=int, dest="project_number")
    parser.add_argument("--project-url", dest="project_url")
    parser.add_argument("--tracking-label", dest="tracking_label",
                        help="Issue tracking label (default: work-tracked)")
    parser.add_argument("--status-field", dest="status_field")
    parser.add_argument("--priority-field", dest="priority_field")
    parser.add_argument("--next-action-field", dest="next_action_field")
    parser.add_argument("--waiting-on-field", dest="waiting_on_field")
    parser.add_argument("--discussion-field", dest="discussion_field")
    parser.add_argument("--done-status", dest="done_status")
    parser.add_argument("--backlog-status", dest="backlog_status")
    parser.add_argument("--status-option", action="append", dest="status_options")
    parser.add_argument("--priority-option", action="append", dest="priority_options")
    parser.add_argument("--waiting-on-option", action="append", dest="waiting_on_options")
    parser.add_argument("--archive-days", type=int, default=None, dest="archive_days")
    parser.add_argument("--archive", action=argparse.BooleanOptionalAction,
                        default=None, dest="archive_enabled")
    parser.add_argument("--coordination-repository", dest="coordination_repository",
                        help="Optional private coordination repository (owner/repo)")
    parser.add_argument("--coordination-label", dest="coordination_label",
                        help="Optional label for coordination issues")
    parser.add_argument("--non-interactive", action="store_true", dest="non_interactive")


def _add_coordination_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--initiative", dest="initiative",
                        help="Immutable coordination initiative identifier")
    parser.add_argument("--coordination-issue", dest="coordination_issue",
                        help="Existing coordination issue reference to adopt or update")
    parser.add_argument("--coordination-title", dest="coordination_title",
                        help="Title used when creating a coordination issue")
    parser.add_argument("--coordination-status", dest="coordination_status")
    parser.add_argument("--coordination-next-action", dest="coordination_next_action")
    parser.add_argument("--coordination-waiting-on", dest="coordination_waiting_on")
    parser.add_argument("--coordination-source", action="append",
                        dest="coordination_sources",
                        help="Canonical source issue/PR reference (repeatable)")
    parser.add_argument("--coordination-decisions", dest="coordination_decisions")
    parser.add_argument("--coordination-blockers", dest="coordination_blockers")
    parser.add_argument("--coordination-discussion", dest="coordination_discussion")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Track GitHub issues in a configured GitHub Project")
    sub = parser.add_subparsers(dest="command", required=True)
    setup = sub.add_parser(
        "setup", help="Discover projects and fields and optionally save user configuration"
    )
    _add_common(setup)
    setup.add_argument("--save", action="store_true")
    setup.add_argument("--force", action="store_true")
    discover = sub.add_parser("discover", help="Discover and inspect the configured project")
    _add_common(discover)
    update = sub.add_parser("update", help="Register issues and update fields/handover metadata")
    _add_common(update)
    _add_update_options(update)
    _add_coordination_options(update)
    reconcile_cmd = sub.add_parser("reconcile", help="Reconcile a JSON plan of issue updates")
    _add_common(reconcile_cmd)
    reconcile_cmd.add_argument("--input", required=True, help="Plan JSON path or - for stdin")
    reconcile_cmd.add_argument("--dry-run", action="store_true")
    reconcile_cmd.add_argument("--issue-only", action="store_true", dest="issue_only")
    maintain_cmd = sub.add_parser("maintain", help="Maintain project lifecycle and reopened items")
    _add_common(maintain_cmd)
    maintain_cmd.add_argument("--dry-run", action="store_true")
    coordinate_cmd = sub.add_parser(
        "coordinate", help="Create, adopt or update one coordination issue"
    )
    _add_common(coordinate_cmd)
    _add_coordination_options(coordinate_cmd)
    coordinate_cmd.add_argument("--dry-run", action="store_true")
    return parser


def _add_update_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", help="Repository (owner/repo) for numeric issue numbers")
    parser.add_argument("--issue", action="append", help="Issue URL, owner/repo#number or number")
    parser.add_argument("--status")
    parser.add_argument("--priority")
    parser.add_argument("--waiting-on", dest="waiting_on")
    parser.add_argument("--next-action", dest="next_action")
    parser.add_argument("--discussion")
    parser.add_argument("--related", action="append",
                        help="Related issue/PR reference (repeatable)")
    parser.add_argument("--blockers", help="Outstanding findings or blockers text")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--issue-only", action="store_true", dest="issue_only")


def _open_project(client: Any, config: Config) -> Any:
    summary = client.find_project(config.owner, config.selector_type, config.selector)
    project_id = summary.get("id")
    if not project_id:
        raise TrackWorkError("malformed_response", "Project discovery response lacks an ID", 4)
    return client.get_project(str(project_id))


def _prepare_specs(args: argparse.Namespace, cwd: Path,
                   env: Dict[str, str]) -> Tuple[Optional[List[ItemSpec]],
                                                 Optional[CoordinationSpec]]:
    if args.command == "update":
        return _cli_specs(args), _coordination_spec_from_args(args)
    if args.command == "reconcile":
        document = load_plan_document(
            args.input, trusted_roots(cwd, env), cwd
        )
        specs = validate_plan_data(document)
        return specs, parse_coordination_plan(document.get("coordination"))
    if args.command == "coordinate":
        spec = _coordination_spec_from_args(args)
        if spec is None:
            raise TrackWorkError(
                "validation_error",
                "coordinate requires initiative or coordination issue fields",
                2,
            )
        return [], spec
    return None, None


def _coordination_spec_from_args(args: argparse.Namespace) -> Optional[CoordinationSpec]:
    raw: Dict[str, Any] = {}
    if args.initiative is not None:
        raw["initiative"] = args.initiative
    if args.coordination_issue is not None:
        raw["issue"] = args.coordination_issue
    if args.coordination_title is not None:
        raw["title"] = args.coordination_title
    for key, attr in (
        ("status", "coordination_status"),
        ("next_action", "coordination_next_action"),
        ("waiting_on", "coordination_waiting_on"),
        ("decisions", "coordination_decisions"),
        ("blockers", "coordination_blockers"),
        ("discussion", "coordination_discussion"),
    ):
        value = getattr(args, attr, None)
        if value is not None:
            raw[key] = value
    if args.coordination_sources is not None:
        raw["sources"] = args.coordination_sources
    if not raw:
        return None
    return parse_coordination_plan(raw)


def _ask(prompt_text: str, input_fn: Any) -> str:
    try:
        return input_fn(prompt_text)
    except (EOFError, KeyboardInterrupt):
        raise TrackWorkError(
            "interactive_aborted",
            "Interactive setup was cancelled; no changes were made.",
            2,
        ) from None


def _prompt_yes_no(prompt_text: str, input_fn: Any, default: bool = False) -> bool:
    suffix = " [Y/n]: " if default else " [y/N]: "
    while True:
        raw = _ask(prompt_text + suffix, input_fn).strip().lower()
        if not raw:
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        print("Please answer yes or no.", file=sys.stderr)


def _prompt_choice(prompt_text: str, options: List[str], input_fn: Any) -> str:
    for index, option in enumerate(options, 1):
        print(f"{index}. {safe_text(option, 160)}", file=sys.stderr)
    while True:
        raw = _ask(f"{prompt_text} [1-{len(options)}]: ", input_fn).strip()
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1]
        print("Please enter a valid option number.", file=sys.stderr)


def _is_interactive(args: argparse.Namespace, env: Dict[str, str],
                    interactive: Optional[bool]) -> bool:
    if interactive is not None:
        return bool(interactive)
    if getattr(args, "non_interactive", False):
        return False
    raw = env.get("TRACK_WORK_NON_INTERACTIVE", "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return False
    return bool(sys.stdin.isatty())


def _load_setup_base(args: argparse.Namespace, cwd: Path,
                     env: Dict[str, str]) -> Tuple[Config, bool]:
    try:
        configured = resolve_config(vars(args), cwd=cwd, env=env, require_project=True)
        return configured, True
    except TrackWorkError as exc:
        if exc.kind != "configuration_missing":
            raise
    base = resolve_config(vars(args), cwd=cwd, env=env, require_project=False)
    return base, False


def _discover_projects(client: Any, owner: Optional[str]) -> List[Dict[str, Any]]:
    lister = getattr(client, "list_projects", None)
    if lister is None:
        raise TrackWorkError(
            "discovery_unavailable", "GitHub client cannot list accessible projects", 2
        )
    projects = lister(owner)
    return [
        project for project in projects
        if isinstance(project, dict) and project.get("id") and project.get("number")
        and project.get("title") and project.get("url")
    ]


def _missing_config_error(client: Any, owner: Optional[str]) -> TrackWorkError:
    listing = ""
    try:
        projects = _discover_projects(client, owner)
    except TrackWorkError:
        projects = []
    if projects:
        listing = " Available projects: " + "; ".join(
            f"{safe_text(str(project['title']), 100)} "
            f"(#{project['number']}, {safe_text(str(project['url']), 180)})"
            for project in projects
        ) + "."
    return TrackWorkError(
        "configuration_missing",
        "No GitHub Project configuration found." + listing +
        " Run the track-work setup command interactively to discover projects and "
        "fields, or pass --project-url/--project-number/--owner/--project, "
        "environment variables, repository .github/track-work.json, or a user "
        "configuration file. Non-interactive runs require an explicit selector; "
        "no project was selected, created or changed.",
        2,
    )


def _candidate_setup_fields(project: Any, expected: str,
                            used: set) -> List[Any]:
    return [
        item for item in project.fields.values()
        if item.data_type == expected and item.name not in used
    ]


def _infer_setup_fields(project: Any, fields: Dict[str, str],
                        unresolved: List[str], used: set) -> None:
    changed = True
    while changed:
        changed = False
        for key in list(unresolved):
            expected = FIELD_TYPES[key]
            same_type = [item for item in unresolved if FIELD_TYPES[item] == expected]
            if len(same_type) != 1:
                continue
            candidates = _candidate_setup_fields(project, expected, used)
            if len(candidates) != 1:
                continue
            fields[key] = candidates[0].name
            used.add(fields[key])
            unresolved.remove(key)
            changed = True


def _missing_field_mapping_error(project: Any,
                                 unresolved: List[str]) -> TrackWorkError:
    available = ", ".join(
        f"{item.name} ({item.data_type})"
        for item in sorted(project.fields.values(), key=lambda item: item.name)
    )
    return TrackWorkError(
        "field_mapping_required",
        f"Project '{safe_text(str(project.title), 100)}' does not match configured "
        f"field mappings for: {', '.join(unresolved)}. Available fields: "
        f"{available or 'none'}. Configure fields via --status-field/"
        "--priority-field/--next-action-field/--waiting-on-field/--discussion-field "
        "or version 1 config; no fields were created or changed.",
        2,
    )


def _prompt_setup_fields(project: Any, fields: Dict[str, str],
                         unresolved: List[str], used: set,
                         input_fn: Any) -> None:
    for key in list(unresolved):
        expected = FIELD_TYPES[key]
        candidates = _candidate_setup_fields(project, expected, used)
        if not candidates:
            raise TrackWorkError(
                "field_missing",
                f"Project '{safe_text(str(project.title), 100)}' has no available "
                f"{expected} field for required mapping '{key}'. Setup never creates "
                "or changes project fields.",
                2,
            )
        if len(candidates) == 1:
            selected = candidates[0].name
        else:
            selected = _prompt_choice(
                f"Select {expected} field for '{key}'",
                [item.name for item in candidates],
                input_fn,
            )
        fields[key] = selected
        used.add(selected)
        unresolved.remove(key)


def _resolve_setup_fields(project: Any, base_config: Config, interactive: bool,
                          input_fn: Any) -> Dict[str, str]:
    fields = dict(base_config.fields)
    unresolved = [
        key for key in FIELD_KEYS
        if not (
            project.fields.get(fields[key])
            and project.fields[fields[key]].data_type == FIELD_TYPES[key]
        )
    ]
    used = {fields[key] for key in FIELD_KEYS if key not in unresolved}
    _infer_setup_fields(project, fields, unresolved, used)
    if unresolved and not interactive:
        raise _missing_field_mapping_error(project, unresolved)
    if unresolved:
        _prompt_setup_fields(project, fields, unresolved, used, input_fn)
    if len(set(fields.values())) != len(fields):
        raise TrackWorkError("config_invalid", "Field mappings must be unique", 2)
    return fields


def _resolve_setup_lifecycle(project: Any, fields: Dict[str, str],
                             base_config: Config, interactive: bool,
                             input_fn: Any) -> Tuple[str, str]:
    status_field = project.fields[fields["status"]]
    options = [option.name for option in status_field.options]
    if not options:
        raise TrackWorkError(
            "field_invalid",
            f"Status field '{status_field.name}' has no options; setup never "
            "creates or changes project options.",
            2,
        )
    done = base_config.done_status
    backlog = base_config.backlog_status
    if done not in options:
        if not interactive:
            raise TrackWorkError(
                "invalid_option",
                f"Configured done status '{done}' is not in field "
                f"'{status_field.name}' options: {', '.join(options)}. Configure "
                "lifecycle.done_status/backlog_status or run setup interactively.",
                2,
            )
        done = _prompt_choice(
            f"Select completed status from '{status_field.name}'", options, input_fn
        )
    if backlog not in options or backlog == done:
        if not interactive:
            raise TrackWorkError(
                "invalid_option",
                f"Configured backlog status '{backlog}' is not usable in field "
                f"'{status_field.name}' options: {', '.join(options)}. Configure "
                "lifecycle.done_status/backlog_status or run setup interactively.",
                2,
            )
        choices = [option for option in options if option != done]
        if not choices:
            raise TrackWorkError(
                "invalid_option",
                f"Status field '{status_field.name}' needs at least two options for "
                "distinct done and backlog statuses.",
                2,
            )
        backlog = _prompt_choice(
            f"Select restored/backlog status from '{status_field.name}'",
            choices,
            input_fn,
        )
    return done, backlog


def _validate_setup_option_lists(project: Any, fields: Dict[str, str],
                                 config: Config) -> None:
    for key, configured, label in (
        ("status", config.status_options, "status_options"),
        ("priority", config.priority_options, "priority_options"),
        ("waiting_on", config.waiting_on_options, "waiting_on_options"),
    ):
        if not configured:
            continue
        field_obj = project.fields[fields[key]]
        discovered = {option.name for option in field_obj.options}
        invalid = [value for value in configured if value not in discovered]
        if invalid:
            raise TrackWorkError(
                "invalid_option",
                f"Configured {label} contains value(s) not present in project field "
                f"'{field_obj.name}': {', '.join(invalid)}. Discovered options: "
                f"{', '.join(sorted(discovered)) or 'none'}. No project fields or "
                "options were changed.",
                2,
            )


def _config_from_setup(base_config: Config, project: Any, fields: Dict[str, str],
                       done_status: str, backlog_status: str) -> Config:
    match = PROJECT_URL.fullmatch(str(project.url or ""))
    if not match:
        raise TrackWorkError(
            "malformed_response", "Project URL is not a supported GitHub Project URL", 4
        )
    owner = match.group(1)
    return Config(
        owner=owner,
        selector_type="number",
        selector=int(project.number),
        tracking_label=base_config.tracking_label,
        sources=list(base_config.sources) + ["setup"],
        issue_only=False,
        fields=fields,
        done_status=done_status,
        backlog_status=backlog_status,
        status_options=list(base_config.status_options),
        priority_options=list(base_config.priority_options),
        waiting_on_options=list(base_config.waiting_on_options),
        archive_days=base_config.archive_days,
        archive_enabled=base_config.archive_enabled,
        version=CONFIG_VERSION,
        coordination_repository=base_config.coordination_repository,
        coordination_label=base_config.coordination_label,
    )


def _setup_config_file_payload(config: Config, project: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "version": CONFIG_VERSION,
        "project_url": str(project.url),
        "tracking_label": config.tracking_label,
        "fields": dict(config.fields),
        "lifecycle": {
            "done_status": config.done_status,
            "backlog_status": config.backlog_status,
        },
        "archive": {
            "enabled": config.archive_enabled,
            "days": config.archive_days,
        },
    }
    if config.status_options:
        payload["status_options"] = list(config.status_options)
    if config.priority_options:
        payload["priority_options"] = list(config.priority_options)
    if config.waiting_on_options:
        payload["waiting_on_options"] = list(config.waiting_on_options)
    if config.coordination_repository:
        coordination: Dict[str, Any] = {"repository": config.coordination_repository}
        if config.coordination_label:
            coordination["label"] = config.coordination_label
        payload["coordination"] = coordination
    return validate_config_data(payload, "setup")


def _save_user_config(path: Path, payload: Dict[str, Any], cwd: Path,
                      env: Dict[str, str], force: bool, interactive: bool,
                      input_fn: Any) -> bool:
    if path.is_symlink():
        raise TrackWorkError("path_not_allowed", "Symlink config paths are not allowed", 2)
    if path.exists() and not force:
        if not interactive:
            raise TrackWorkError(
                "config_exists",
                f"User config already exists at {path}; pass --force to replace it.",
                2,
            )
        if not _prompt_yes_no(f"Overwrite existing config at {path}?", input_fn):
            return False
    parent = path.parent
    if parent.is_symlink():
        raise TrackWorkError("path_not_allowed", "Symlink config paths are not allowed", 2)
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    resolved_parent = parent.resolve()
    roots = [root.resolve() for root in trusted_roots(cwd, env)]
    if not any(resolved_parent == root or root in resolved_parent.parents for root in roots):
        raise TrackWorkError(
            "path_not_allowed", "Config path must be inside trusted roots", 2
        )
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    temp_path = parent / f".{path.name}.tmp-{os.getpid()}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(temp_path, flags, 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()
    return True


def _setup_flow(args: argparse.Namespace, client: Any, cwd: Path,
                env: Dict[str, str], base_config: Config, selector_present: bool,
                interactive: bool, input_fn: Any, save_requested: bool,
                force: bool) -> Tuple[Config, Dict[str, Any]]:
    available_projects: List[Dict[str, Any]] = []
    if selector_present:
        project = _open_project(client, base_config)
    else:
        projects = _discover_projects(client, getattr(args, "owner", None))
        if not projects:
            raise TrackWorkError(
                "project_not_found",
                "No accessible GitHub Projects were found for the authenticated user. "
                "Setup never creates projects or expands permissions.",
                2,
            )
        available_projects = [{
            "id": project.get("id"), "number": project.get("number"),
            "title": project.get("title"), "url": project.get("url"),
        } for project in projects]
        if len(projects) == 1:
            selected = projects[0]
        elif interactive:
            labels = [
                f"{safe_text(str(item.get('title')), 120)} "
                f"(#{item.get('number')}) {safe_text(str(item.get('url')), 180)}"
                for item in projects
            ]
            choice = _prompt_choice("Select GitHub Project", labels, input_fn)
            selected = projects[labels.index(choice)]
        else:
            listing = "; ".join(
                f"{safe_text(str(item.get('title')), 100)} "
                f"(#{item.get('number')}, {safe_text(str(item.get('url')), 180)})"
                for item in projects
            )
            raise TrackWorkError(
                "configuration_missing",
                f"Missing project selector. Available projects: {listing}. Pass "
                "--project-url/--project-number/--owner/--project or run setup "
                "interactively to select and map fields. No project was selected and "
                "no changes were made.",
                2,
            )
        project_id = selected.get("id")
        if not project_id:
            raise TrackWorkError("malformed_response", "Project summary lacks an ID", 4)
        project = client.get_project(str(project_id))
    fields = _resolve_setup_fields(project, base_config, interactive, input_fn)
    done_status, backlog_status = _resolve_setup_lifecycle(
        project, fields, base_config, interactive, input_fn
    )
    _validate_setup_option_lists(project, fields, base_config)
    config = _config_from_setup(
        base_config, project, fields, done_status, backlog_status
    )
    payload = _setup_config_file_payload(config, project)
    config_path = user_config_path(env)
    saved = False
    if save_requested or (
        interactive and _prompt_yes_no(
            f"Save this configuration globally to {config_path}?", input_fn, default=False
        )
    ):
        saved = _save_user_config(
            config_path, payload, cwd, env, force, interactive, input_fn
        )
    report = discover_project(project, config)
    report["command"] = "setup"
    report["interactive"] = interactive
    report["available_projects"] = available_projects
    report["saved"] = saved
    report["config_path"] = str(config_path)
    if not saved:
        report["save_hint"] = (
            f"Re-run setup with --save to write the version {CONFIG_VERSION} "
            f"configuration to {config_path}."
        )
    return config, report


def _run_setup_command(args: argparse.Namespace, client: Any, cwd: Path,
                       env: Dict[str, str], interactive: bool,
                       prompt_fn: Any) -> Dict[str, Any]:
    base_config, selector_present = _load_setup_base(args, cwd, env)
    _config, report = _setup_flow(
        args, client, cwd, env, base_config, selector_present, interactive,
        prompt_fn, bool(getattr(args, "save", False)),
        bool(getattr(args, "force", False)),
    )
    return report


def _resolve_command_config(args: argparse.Namespace, client: Any, cwd: Path,
                            env: Dict[str, str], interactive: bool,
                            prompt_fn: Any,
                            issue_only: bool) -> Config:
    try:
        return resolve_config(
            vars(args), cwd=cwd, env=env, require_project=not issue_only
        )
    except TrackWorkError as exc:
        if exc.kind != "configuration_missing" or issue_only:
            raise
        if not interactive:
            raise _missing_config_error(client, getattr(args, "owner", None)) from None
        base_config = resolve_config(
            vars(args), cwd=cwd, env=env, require_project=False
        )
        config, _setup_report = _setup_flow(
            args, client, cwd, env, base_config, False, True, prompt_fn,
            bool(getattr(args, "save", False)), bool(getattr(args, "force", False)),
        )
        return config


def run(
    argv: Optional[List[str]] = None,
    client: Any = None,
    cwd: Optional[Path] = None,
    env: Optional[Dict[str, str]] = None,
    now: Optional[datetime] = None,
    interactive: Optional[bool] = None,
    input_fn: Any = None,
) -> Dict[str, Any]:
    parser = build_parser()
    args = parser.parse_args(argv)
    active_env = dict(os.environ if env is None else env)
    active_cwd = Path.cwd() if cwd is None else Path(cwd)
    active_client = client or GhClient()
    prompt_fn = input_fn or input
    interactive_mode = _is_interactive(args, active_env, interactive)
    if args.command == "setup":
        return _run_setup_command(
            args, active_client, active_cwd, active_env, interactive_mode, prompt_fn
        )
    issue_only = bool(getattr(args, "issue_only", False))
    if args.command == "coordinate":
        config = resolve_config(
            vars(args), cwd=active_cwd, env=active_env, require_project=False
        )
        specs, coordination_spec = _prepare_specs(args, active_cwd, active_env)
        return _run_coordinate_command(
            active_client, config, coordination_spec, args.dry_run, now
        )
    config = _resolve_command_config(
        args, active_client, active_cwd, active_env, interactive_mode,
        prompt_fn, issue_only,
    )
    specs, coordination_spec = _prepare_specs(args, active_cwd, active_env)
    project = None if issue_only else _open_project(active_client, config)
    if args.command == "discover":
        return discover_project(project, config)
    if args.command in ("update", "reconcile"):
        report = reconcile(active_client, config, specs or [], project,
                           args.dry_run, now=now)
        if coordination_spec is not None:
            _attach_coordination(
                report, active_client, config, coordination_spec,
                args.dry_run, now,
            )
        return report
    if args.command == "maintain":
        return maintain(
            active_client, project, args.dry_run, now=now, config=config
        )
    raise TrackWorkError("validation_error", "Unknown command", 2)


def _coordinate_report(dry_run: bool, outcome: Dict[str, Any],
                       exit_code: int = 4) -> Dict[str, Any]:
    ok = outcome.get("sync_status") not in ("failed", "partial")
    report: Dict[str, Any] = {
        "ok": ok, "command": "coordinate", "dry_run": dry_run,
        "coordination": outcome, "errors": list(outcome.get("errors") or []),
    }
    if not ok:
        report["exit_code"] = exit_code
    return report


def _run_coordinate_command(
    client: Any, config: Config, spec: Optional[CoordinationSpec],
    dry_run: bool, now: Optional[datetime],
) -> Dict[str, Any]:
    if spec is None:
        raise TrackWorkError(
            "validation_error", "coordinate requires initiative or coordination issue fields", 2
        )
    try:
        outcome = coordinate(client, config, spec, dry_run=dry_run, now=now)
    except TrackWorkError as exc:
        outcome = coordination_error_outcome(
            exc, config.coordination_repository, spec
        )
        return _coordinate_report(dry_run, outcome, exc.exit_code)
    return _coordinate_report(dry_run, outcome)


def _attach_coordination(
    report: Dict[str, Any], client: Any, config: Config,
    spec: CoordinationSpec, dry_run: bool, now: Optional[datetime],
) -> None:
    source_ok = bool(report.get("ok", True))
    try:
        outcome = coordinate(client, config, spec, dry_run=dry_run, now=now)
    except TrackWorkError as exc:
        outcome = coordination_error_outcome(
            exc, config.coordination_repository, spec
        )
        report["coordination"] = outcome
        report["errors"] = list(report.get("errors") or []) + list(outcome["errors"])
        report["ok"] = False
        report["partial"] = True
        if source_ok:
            report["exit_code"] = exc.exit_code
        return
    report["coordination"] = outcome
    if outcome.get("sync_status") in ("failed", "partial") or outcome.get("errors"):
        report["errors"] = list(report.get("errors") or []) + list(outcome.get("errors") or [])
        report["ok"] = False
        report["partial"] = True
        if source_ok:
            report["exit_code"] = 4


def main(argv: Optional[List[str]] = None) -> int:
    try:
        report = run(argv)
    except TrackWorkError as exc:
        print(json.dumps({
            "ok": False,
            "error": {"kind": exc.kind, "message": safe_text(exc.message)},
        }, indent=2, sort_keys=True), file=sys.stderr)
        return exc.exit_code
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report.get("ok", True) else int(report.get("exit_code", 4))


if __name__ == "__main__":
    sys.exit(main())
