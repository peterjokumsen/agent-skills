#!/usr/bin/env python3
"""Shared reconciliation, issue handover and maintenance logic for track-work."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from track_work_core import (
    Config, FIELD_KEYS, FIELD_TYPES, Handover, IssueInfo, IssueRef, ItemSpec,
    Project, ProjectField, ProjectItem, TrackWorkError, error_entry,
    format_related, one_line, parse_handover, parse_ref, render_handover,
    safe_text, upsert_handover_body, validate_issue_publication,
)

NOT_RECORDED = "Not recorded"
NONE_RECORDED = "None recorded"
SHARED_KEYS = ("status", "waiting_on", "next_action")
PROJECT_ONLY_KEYS = ("priority", "discussion")
RECOVERABLE_KINDS = {"api_error", "timeout", "malformed_response"}
PLACEHOLDER_VALUES = {NOT_RECORDED.lower(), NONE_RECORDED.lower(), ""}


def missing_fields(project: Project, config: Config) -> List[str]:
    missing = []
    for key in FIELD_KEYS:
        name = config.fields[key]
        expected = FIELD_TYPES[key]
        field_obj = project.fields.get(name)
        if field_obj is None or field_obj.data_type != expected:
            missing.append(f"{key} ({name})")
    return missing


def require_fields(project: Project, config: Config) -> None:
    missing = missing_fields(project, config)
    if missing:
        raise TrackWorkError(
            "field_missing",
            "Project is missing required fields with expected types: " + ", ".join(missing),
            2,
        )


def _required_field(project: Project, config: Config, key: str) -> ProjectField:
    name = config.fields[key]
    field_obj = project.fields.get(name)
    if field_obj is None:
        raise TrackWorkError("field_missing", f"Project field '{name}' is missing", 2)
    if field_obj.data_type == "SINGLE_SELECT" and not field_obj.options:
        raise TrackWorkError("field_invalid", f"Field '{name}' has no options", 2)
    return field_obj


def project_value(config: Config, project: Project, key: str,
                  value: str) -> Tuple[str, Dict[str, str]]:
    field_name = config.fields[key]
    expected_type = FIELD_TYPES[key]
    field_obj = _required_field(project, config, key)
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


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _clean_value(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    text = one_line(value)
    if text.lower() in PLACEHOLDER_VALUES:
        return None
    return text


def _handover_value(existing: Optional[Handover], key: str) -> Optional[str]:
    if existing is None:
        return None
    values = {
        "status": existing.status,
        "waiting_on": existing.waiting_on,
        "next_action": existing.next_action,
    }
    return values.get(key)


CLI_FLAGS = {
    "status": "--status",
    "waiting_on": "--waiting-on",
    "next_action": "--next-action",
}


def _authoritative_value(
    key: str, field_name: str, explicit: Optional[str],
    project_value_raw: Optional[str], handover_value_raw: Optional[str],
) -> Tuple[Optional[str], str, Optional[Dict[str, str]]]:
    if explicit is not None:
        return one_line(explicit), "plan", None
    project_val = _clean_value(project_value_raw)
    handover_val = _clean_value(handover_value_raw)
    if project_val == handover_val:
        return project_val, ("both" if project_val is not None else "missing"), None
    if project_val is None:
        return handover_val, "handover", None
    if handover_val is None:
        return project_val, "project", None
    return None, "conflict", {
        "key": key, "field": field_name,
        "project": project_val, "handover": handover_val,
    }


def _conflict_error(context: str, conflicts: List[Dict[str, str]]) -> TrackWorkError:
    details = []
    resolutions = []
    for conflict in conflicts:
        details.append(
            f"{conflict['field']} (project={safe_text(str(conflict['project']), 120)!r}, "
            f"handover={safe_text(str(conflict['handover']), 120)!r})"
        )
        key = conflict["key"]
        flag = CLI_FLAGS.get(key, f"--{key.replace('_', '-')}")
        resolutions.append(
            f"{key} (CLI {flag} or reconcile plan key {key})"
        )
    return TrackWorkError(
        "reconciliation_conflict",
        f"Conflicting project and issue handover values for {context}: "
        f"{'; '.join(details)}. No writes were made. Resolve by supplying explicit "
        f"value(s) for {', '.join(resolutions)} to update both stores, or make both "
        "records agree, then rerun.",
        2,
    )


def _resolve_shared_fields(
    config: Config, spec: Optional[ItemSpec], existing: Optional[Handover],
    item: Optional[ProjectItem], context: str,
    overrides: Optional[Dict[str, Optional[str]]] = None,
) -> Tuple[Dict[str, Optional[str]], Dict[str, str]]:
    resolved: Dict[str, Optional[str]] = {}
    sources: Dict[str, str] = {}
    conflicts: List[Dict[str, str]] = []
    overrides = overrides or {}
    for key in SHARED_KEYS:
        if key in overrides:
            resolved[key] = overrides[key]
            sources[key] = "lifecycle"
            continue
        field_name = config.fields[key]
        explicit = spec.fields.get(key) if spec is not None else None
        item_value = item.values.get(field_name) if item is not None else None
        handover_value = _handover_value(existing, key)
        value, source, conflict = _authoritative_value(
            key, field_name, explicit, item_value, handover_value
        )
        if conflict is not None:
            conflicts.append(conflict)
            continue
        resolved[key] = value
        sources[key] = source
    if conflicts:
        raise _conflict_error(context, conflicts)
    return resolved, sources


def _desired_project_fields(spec: ItemSpec,
                            shared: Dict[str, Optional[str]]) -> Dict[str, str]:
    desired: Dict[str, str] = {}
    for key in PROJECT_ONLY_KEYS:
        if key in spec.fields:
            desired[key] = spec.fields[key]
    for key in SHARED_KEYS:
        value = shared.get(key)
        if value is not None:
            desired[key] = value
        elif key in spec.fields:
            desired[key] = spec.fields[key]
    return desired


def _desired_project_fields_from_shared(
    shared: Dict[str, Optional[str]],
) -> Dict[str, str]:
    return {key: value for key, value in shared.items() if value is not None}


def _validate_configured_options(config: Config, fields: Dict[str, str]) -> None:
    option_lists = {
        "status": config.status_options,
        "priority": config.priority_options,
        "waiting_on": config.waiting_on_options,
    }
    for key, allowed in option_lists.items():
        if key not in fields or not allowed:
            continue
        value = fields[key]
        if value not in allowed:
            field_name = config.fields[key]
            raise TrackWorkError(
                "invalid_option",
                f"Field '{field_name}' value '{value}' is not in configured options: "
                + ", ".join(allowed),
                2,
            )


def _validate_project_fields(config: Config, project: Optional[Project],
                             fields: Dict[str, str]) -> None:
    _validate_configured_options(config, fields)
    if project is not None:
        for key, value in fields.items():
            project_value(config, project, key, value)


def _validate_resolved_status(config: Config, issue: IssueInfo,
                              status: Optional[str]) -> None:
    if status is None:
        return
    done = config.done_status
    if not issue.closed:
        if status == done:
            raise TrackWorkError(
                "validation_error",
                f"Open issue {issue.ref} cannot be marked {done}",
                2,
            )
        return
    if issue.not_planned:
        if status == done:
            raise TrackWorkError(
                "validation_error",
                f"Closed not-planned issue {issue.ref} cannot be marked {done}",
                2,
            )
        return
    if status != done:
        raise TrackWorkError(
            "validation_error",
            f"Completed closed issue {issue.ref} must use status '{done}'",
            2,
        )


def _find_items(project: Project, issue: IssueInfo) -> List[ProjectItem]:
    return [
        item for item in project.items
        if item.content_type == "ISSUE"
        and (item.content_id == issue.id
             or (item.issue_url and item.issue_url == issue.url))
    ]


def _choose_item(items: List[ProjectItem]) -> Tuple[Optional[ProjectItem], Optional[ProjectItem]]:
    active = [item for item in items if not item.archived]
    archived = [item for item in items if item.archived]
    return (active[0] if active else None), (archived[0] if archived else None)


def _project_changes(config: Config, project: Project, item: Optional[ProjectItem],
                     desired_fields: Dict[str, str]) -> List[Dict[str, Any]]:
    changes = []
    for key, desired in desired_fields.items():
        field_name = config.fields[key]
        current = None if item is None else item.values.get(field_name)
        if current == desired:
            continue
        _name, mutation = project_value(config, project, key, desired)
        changes.append({
            "key": key, "field": field_name, "desired": desired,
            "mutation": mutation, "from": current,
        })
    return changes


@dataclass
class ProjectOutcome:
    action: str
    item_id: Optional[str]
    changes: Dict[str, Dict[str, Any]]
    errors: List[Dict[str, str]]
    skipped_reason: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        data = {
            "action": self.action, "item_id": self.item_id,
            "changes": self.changes, "errors": self.errors,
        }
        if self.skipped_reason:
            data["reason"] = self.skipped_reason
        return data


def _recover_project_item(client: Any, project_id: str, issue: IssueInfo,
                          item_id: Optional[str] = None) -> Optional[ProjectItem]:
    try:
        current = client.get_project(project_id)
    except TrackWorkError:
        return None
    matches = _find_items(current, issue)
    if item_id is not None:
        matches = [item for item in matches if item.id == item_id]
    return matches[0] if len(matches) == 1 else None


def _add_project_item(client: Any, project_id: str, issue: IssueInfo) -> str:
    try:
        return client.add_item(project_id, issue.id)
    except TrackWorkError as exc:
        if exc.kind not in RECOVERABLE_KINDS:
            raise
        existing = _recover_project_item(client, project_id, issue)
        if existing is None:
            raise
        return existing.id


def _unarchive_project_item(client: Any, project_id: str, item_id: str,
                            issue: IssueInfo) -> None:
    try:
        client.unarchive_item(project_id, item_id)
    except TrackWorkError as exc:
        if exc.kind not in RECOVERABLE_KINDS:
            raise
        existing = _recover_project_item(client, project_id, issue, item_id)
        if existing is None or existing.archived:
            raise


def _set_project_field(client: Any, project: Project, issue: IssueInfo,
                       item_id: str, change: Dict[str, Any]) -> None:
    try:
        client.set_field(project.id, item_id, project.fields[change["field"]].id,
                         change["mutation"])
    except TrackWorkError as exc:
        if exc.kind not in RECOVERABLE_KINDS:
            raise
        existing = _recover_project_item(client, project.id, issue, item_id)
        if existing is None or existing.values.get(change["field"]) != change["desired"]:
            raise


def _apply_project(
    client: Any, project: Project, issue: IssueInfo, item: Optional[ProjectItem],
    changes: List[Dict[str, Any]], unarchive: bool, needs_add: bool,
) -> str:
    item_id = item.id if item is not None else None
    if needs_add:
        item_id = _add_project_item(client, project.id, issue)
    elif unarchive and item_id is not None:
        _unarchive_project_item(client, project.id, item_id, issue)
    if item_id is None:
        raise TrackWorkError("malformed_response", "Project item identity is missing", 4)
    for change in changes:
        _set_project_field(client, project, issue, item_id, change)
    return item_id


def _project_outcome(
    client: Any, config: Config, project: Project, issue: IssueInfo,
    existing_items: List[ProjectItem], desired_fields: Dict[str, str],
    dry_run: bool,
) -> ProjectOutcome:
    active, archived = _choose_item(existing_items)
    selected = active or archived
    if active is None and archived is not None and issue.closed:
        return ProjectOutcome("skipped", archived.id, {}, [], "archived_item")
    changes = _project_changes(config, project, selected, desired_fields)
    change_map = {
        change["key"]: {"from": change["from"], "to": change["desired"]}
        for change in changes
    }
    needs_restore = selected is not None and selected.archived and not issue.closed
    if dry_run:
        return _dry_project_outcome(selected, changes, change_map, needs_restore)
    try:
        item_id = _apply_project(
            client, project, issue, selected, changes, needs_restore, selected is None
        )
    except TrackWorkError as exc:
        entry = error_entry(issue.ref, "project", exc)
        action = "failed"
        return ProjectOutcome(action, selected.id if selected else None, change_map,
                              [entry])
    action = _project_action(selected, changes, needs_restore)
    return ProjectOutcome(action, item_id, change_map, [])


def _dry_project_outcome(selected: Optional[ProjectItem], changes: List[Dict[str, Any]],
                         change_map: Dict[str, Dict[str, Any]],
                         needs_restore: bool) -> ProjectOutcome:
    if selected is None:
        action = "would_add"
    elif needs_restore:
        action = "would_restore"
    elif changes:
        action = "would_update"
    else:
        action = "unchanged"
    return ProjectOutcome(action, selected.id if selected else None,
                          change_map, [])


def _project_action(selected: Optional[ProjectItem], changes: List[Dict[str, Any]],
                    needs_restore: bool) -> str:
    if selected is None:
        return "added"
    if needs_restore:
        return "restored"
    if changes:
        return "updated"
    return "unchanged"


def _format_time(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def _handover_metadata(spec: ItemSpec, existing: Optional[Handover],
                       shared: Dict[str, Optional[str]]) -> Dict[str, str]:
    status = shared.get("status") or (existing.status if existing else None) or NOT_RECORDED
    next_action = (
        shared.get("next_action") or (existing.next_action if existing else None)
        or NOT_RECORDED
    )
    waiting = (
        shared.get("waiting_on") or (existing.waiting_on if existing else None)
        or NOT_RECORDED
    )
    if spec.related is not None:
        related = format_related(spec.related)
    elif existing and existing.related:
        related = existing.related
    else:
        related = NONE_RECORDED
    if spec.blockers is not None:
        blockers = one_line(spec.blockers) or NONE_RECORDED
    elif existing and existing.blockers:
        blockers = existing.blockers
    else:
        blockers = NONE_RECORDED
    return {
        "status": one_line(status), "waiting_on": one_line(waiting),
        "next_action": one_line(next_action), "related": one_line(related),
        "blockers": one_line(blockers),
    }


def _maintenance_metadata(existing: Optional[Handover],
                          shared: Dict[str, Optional[str]]) -> Dict[str, str]:
    return {
        "status": one_line(shared.get("status") or NOT_RECORDED),
        "next_action": one_line(shared.get("next_action") or NOT_RECORDED),
        "waiting_on": one_line(shared.get("waiting_on") or NOT_RECORDED),
        "related": one_line(
            existing.related if existing and existing.related else NONE_RECORDED
        ),
        "blockers": one_line(
            existing.blockers if existing and existing.blockers else NONE_RECORDED
        ),
    }


def _coordination_forbidden_tokens(config: Optional[Config]) -> List[str]:
    tokens = ["<!-- track-work:coordination"]
    if config is not None and config.coordination_repository:
        tokens.append(config.coordination_repository)
    return tokens


def _validate_publication(issue: IssueInfo, metadata: Dict[str, str],
                          config: Optional[Config] = None) -> None:
    fields = [
        ("Status", metadata["status"]), ("Next action", metadata["next_action"]),
        ("Waiting on", metadata["waiting_on"]),
        ("Related issues and PRs", metadata["related"]),
        ("Outstanding findings or blockers", metadata["blockers"]),
    ]
    validate_issue_publication(
        not issue.repo_private, fields, _coordination_forbidden_tokens(config)
    )


def _same_handover(existing: Handover, metadata: Dict[str, str]) -> bool:
    pairs = (
        (existing.status, metadata["status"]),
        (existing.next_action, metadata["next_action"]),
        (existing.waiting_on, metadata["waiting_on"]),
        (existing.related, metadata["related"]),
        (existing.blockers, metadata["blockers"]),
    )
    return all(one_line(left or "") == one_line(right or "") for left, right in pairs)


def _build_handover_block(existing: Optional[Handover], metadata: Dict[str, str],
                          now: datetime) -> Tuple[str, str, bool]:
    if existing is not None and existing.last_update and _same_handover(existing, metadata):
        return existing.raw_block, existing.last_update, False
    timestamp = _format_time(now)
    block = render_handover(
        metadata["status"], metadata["next_action"], metadata["waiting_on"],
        metadata["related"], metadata["blockers"], timestamp,
    )
    return block, timestamp, True


def _plan_issue_sync(issue: IssueInfo, existing: Optional[Handover], spec: ItemSpec,
                     shared: Dict[str, Optional[str]], config: Config,
                     now: datetime) -> Dict[str, Any]:
    metadata = _handover_metadata(spec, existing, shared)
    _validate_publication(issue, metadata, config)
    block, timestamp, changed_section = _build_handover_block(existing, metadata, now)
    body = issue.body
    if changed_section:
        body = upsert_handover_body(issue.body, block, existing)
    metadata = dict(metadata)
    metadata["last_update"] = timestamp
    label_needed = config.tracking_label not in issue.labels
    return {
        "existing": existing, "metadata": metadata, "new_body": body,
        "body_changed": body != issue.body, "label_needed": label_needed,
        "changed_section": changed_section,
    }


def _label_action(plan: Dict[str, Any], dry_run: bool) -> str:
    if not plan["label_needed"]:
        return "unchanged"
    return "would_add" if dry_run else "added"


def _body_action(plan: Dict[str, Any], dry_run: bool) -> str:
    if not plan["body_changed"]:
        return "unchanged"
    return "would_update" if dry_run else "updated"


def _record_label_error(client: Any, issue: IssueInfo, config: Config,
                        label_action: str, errors: List[Dict[str, str]]) -> str:
    try:
        label_id = client.ensure_label(issue.repo, config.tracking_label, True)
        if label_id is None:
            raise TrackWorkError("label_missing", "Tracking label could not be resolved", 4)
        client.add_issue_labels(issue.id, [label_id])
        return label_action
    except TrackWorkError as exc:
        if exc.kind in RECOVERABLE_KINDS:
            refreshed = _refresh_issue_safely(client, issue.ref)
            if refreshed and config.tracking_label in refreshed.labels:
                return label_action
        errors.append(error_entry(issue.ref, "issue_label", exc))
        return "failed"


def _refresh_issue_safely(client: Any, ref: str) -> Optional[IssueInfo]:
    try:
        return client.get_issue(parse_ref(ref))
    except TrackWorkError:
        return None


def _validate_read_before_write(latest: IssueInfo, expected: IssueInfo) -> None:
    parse_handover(latest.body)
    if (latest.id != expected.id or latest.state != expected.state
            or latest.state_reason != expected.state_reason):
        raise TrackWorkError(
            "concurrent_edit",
            "Issue state changed after it was read; rerun to reconcile safely",
            4,
        )
    if latest.body != expected.body:
        raise TrackWorkError(
            "concurrent_edit",
            "Issue body changed after it was read; rerun to preserve concurrent edits",
            4,
        )


def _update_issue_body_safely(client: Any, issue: IssueInfo, new_body: str) -> None:
    latest = client.get_issue(parse_ref(issue.ref))
    _validate_read_before_write(latest, issue)
    try:
        client.update_issue_body(latest.id, new_body)
    except TrackWorkError as exc:
        if exc.kind not in RECOVERABLE_KINDS:
            raise
        refreshed = _refresh_issue_safely(client, issue.ref)
        if refreshed is not None and refreshed.body == new_body:
            return
        if refreshed is not None and refreshed.body != issue.body:
            raise TrackWorkError(
                "concurrent_edit",
                "Issue body changed while confirming an ambiguous update; rerun to "
                "preserve concurrent edits",
                4,
            ) from None
        raise


def _record_body_update(client: Any, issue: IssueInfo, new_body: str,
                        action: str, errors: List[Dict[str, str]]) -> str:
    try:
        _update_issue_body_safely(client, issue, new_body)
        return action
    except TrackWorkError as exc:
        errors.append(error_entry(issue.ref, "issue_handover", exc))
        return "failed"


def _apply_issue_plan(client: Any, config: Config, plan: Dict[str, Any],
                      issue: IssueInfo) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    errors: List[Dict[str, str]] = []
    label_action = _label_action(plan, False)
    if plan["label_needed"]:
        label_action = _record_label_error(client, issue, config, label_action, errors)
    body_action = _body_action(plan, False)
    if plan["body_changed"]:
        body_action = _record_body_update(client, issue, plan["new_body"], body_action, errors)
    outcome = {
        "action": _issue_outcome_action(label_action, body_action, errors),
        "label": label_action, "handover": body_action,
        "metadata": plan["metadata"], "errors": errors,
    }
    return outcome, errors


def _issue_outcome_action(label_action: str, body_action: str,
                          errors: List[Dict[str, str]]) -> str:
    if errors:
        return "partial" if (label_action != "failed" or body_action != "failed") else "failed"
    if "added" in (label_action, body_action) or "updated" in (label_action, body_action):
        return "updated"
    return "unchanged"


def _dry_issue_outcome(plan: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "action": "would_update" if (plan["label_needed"] or plan["body_changed"]) else "unchanged",
        "label": _label_action(plan, True), "handover": _body_action(plan, True),
        "metadata": plan["metadata"], "errors": [],
    }


def _preflight(project: Optional[Project], config: Config,
               specs: List[ItemSpec], issues: Dict[str, IssueInfo],
               now: datetime) -> None:
    for spec in specs:
        issue = issues[spec.issue.key]
        selected = None
        if project is not None:
            active, archived = _choose_item(_find_items(project, issue))
            selected = active or archived
        existing = parse_handover(issue.body)
        shared, _sources = _resolve_shared_fields(
            config, spec, existing, selected, issue.ref
        )
        _validate_resolved_status(config, issue, shared.get("status"))
        desired = _desired_project_fields(spec, shared)
        _validate_project_fields(config, project, desired)
        _plan_issue_sync(issue, existing, spec, shared, config, now)
    if not config.issue_only and project is not None:
        if not project.viewer_can_update:
            raise TrackWorkError(
                "permission_denied",
                "Authenticated user cannot update the project; retry with --issue-only to authorize issue updates",
                3,
            )


def _combine_status(project_outcome: Optional[Dict[str, Any]],
                    issue_outcome: Dict[str, Any],
                    errors: List[Dict[str, str]], dry_run: bool) -> str:
    if errors:
        successful = _has_successful_sync(project_outcome, issue_outcome)
        return "partial" if successful else "failed"
    actions = {issue_outcome.get("action")}
    if project_outcome is not None:
        actions.add(project_outcome.get("action"))
    if dry_run:
        planned = any(action.startswith("would_") for action in actions)
        return "planned" if planned else "unchanged"
    if any(action in ("added", "restored", "updated") for action in actions):
        return "synced"
    if all(action in ("skipped", "skipped_issue_only", "unchanged") for action in actions):
        return "unchanged"
    return "synced"


def _has_successful_sync(project_outcome: Optional[Dict[str, Any]],
                         issue_outcome: Dict[str, Any]) -> bool:
    label = issue_outcome.get("label")
    handover = issue_outcome.get("handover")
    if label in ("added", "unchanged") or handover in ("updated", "unchanged"):
        return True
    if project_outcome is None:
        return False
    return project_outcome.get("action") in ("added", "restored", "updated", "unchanged")


def _failed_item_result(issue: IssueInfo, project: Optional[Project],
                        stage: str, exc: TrackWorkError) -> Dict[str, Any]:
    entry = error_entry(issue.ref, stage, exc)
    issue_failed = {
        "action": "failed", "label": "skipped", "handover": "skipped",
        "metadata": {}, "errors": [entry],
    }
    if project is None:
        project_failed = {
            "action": "skipped_issue_only", "item_id": None,
            "changes": {}, "errors": [],
        }
    else:
        project_failed = {
            "action": "failed", "item_id": None, "changes": {}, "errors": [entry],
        }
    return {
        "issue": issue.ref, "issue_url": issue.url,
        "project": project_failed, "issue_metadata": issue_failed,
        "errors": [entry], "sync_status": "failed",
    }


def _reconcile_item(client: Any, project: Optional[Project], config: Config,
                    spec: ItemSpec, issue: IssueInfo, dry_run: bool,
                    now: datetime) -> Dict[str, Any]:
    errors: List[Dict[str, str]] = []
    if not dry_run:
        try:
            issue = client.get_issue(spec.issue)
        except TrackWorkError as exc:
            return _failed_item_result(issue, project, "issue_metadata", exc)
    selected_items = _find_items(project, issue) if project is not None else []
    active, archived = _choose_item(selected_items) if project is not None else (None, None)
    selected = active or archived
    try:
        existing = parse_handover(issue.body)
        shared, sources = _resolve_shared_fields(
            config, spec, existing, selected, issue.ref
        )
        _validate_resolved_status(config, issue, shared.get("status"))
        desired = _desired_project_fields(spec, shared)
        _validate_project_fields(config, project, desired)
        plan = _plan_issue_sync(issue, existing, spec, shared, config, now)
    except TrackWorkError as exc:
        return _failed_item_result(issue, project, "reconcile", exc)
    if project is None:
        project_outcome = {
            "action": "skipped_issue_only", "item_id": None,
            "changes": {}, "errors": [],
        }
    else:
        try:
            outcome = _project_outcome(
                client, config, project, issue, selected_items, desired, dry_run
            )
            project_outcome = outcome.as_dict()
        except TrackWorkError as exc:
            entry = error_entry(issue.ref, "project", exc)
            project_outcome = {
                "action": "failed", "item_id": None,
                "changes": {}, "errors": [entry],
            }
    issue_errors: List[Dict[str, str]] = []
    try:
        if dry_run:
            issue_outcome = _dry_issue_outcome(plan)
        else:
            issue_outcome, issue_errors = _apply_issue_plan(client, config, plan, issue)
    except TrackWorkError as exc:
        entry = error_entry(issue.ref, "issue_metadata", exc)
        issue_errors = [entry]
        issue_outcome = {
            "action": "failed", "label": "skipped", "handover": "skipped",
            "metadata": {}, "errors": issue_errors,
        }
    errors.extend(project_outcome.get("errors") or [])
    errors.extend(issue_errors)
    sync_status = _combine_status(project_outcome, issue_outcome, errors, dry_run)
    return {
        "issue": issue.ref, "issue_url": issue.url,
        "project": project_outcome, "issue_metadata": issue_outcome,
        "errors": errors, "sync_status": sync_status,
        "reconciliation": sources,
    }


def _summarize_results(results: List[Dict[str, Any]]) -> Dict[str, int]:
    summary = {
        "items": len(results), "synced": 0, "unchanged": 0,
        "planned": 0, "partial": 0, "failed": 0,
        "project_added": 0, "project_restored": 0, "project_updated": 0,
        "labels_added": 0, "handovers_updated": 0,
    }
    for result in results:
        status = result["sync_status"]
        if status in summary:
            summary[status] += 1
        project_action = (result.get("project") or {}).get("action")
        if project_action == "added":
            summary["project_added"] += 1
        elif project_action == "restored":
            summary["project_restored"] += 1
        elif project_action == "updated":
            summary["project_updated"] += 1
        issue_meta = result.get("issue_metadata") or {}
        if issue_meta.get("label") == "added":
            summary["labels_added"] += 1
        if issue_meta.get("handover") == "updated":
            summary["handovers_updated"] += 1
    return summary


def _project_summary(project: Project) -> Dict[str, Any]:
    return {
        "id": project.id, "number": project.number,
        "title": project.title, "url": project.url,
    }


def reconcile(client: Any, config: Config, specs: List[ItemSpec], project: Optional[Project],
              dry_run: bool, now: Optional[datetime] = None) -> Dict[str, Any]:
    if project is not None:
        require_fields(project, config)
    issues = client.resolve_issues([spec.issue for spec in specs])
    moment = now or datetime.now(timezone.utc)
    _preflight(project, config, specs, issues, moment)
    results = [
        _reconcile_item(client, project, config, spec, issues[spec.issue.key],
                        dry_run, moment)
        for spec in specs
    ]
    errors = [entry for result in results for entry in result["errors"]]
    return {
        "ok": not errors,
        "partial": bool(errors),
        "command": "reconcile" if len(specs) != 1 else "update",
        "dry_run": dry_run,
        "issue_only": config.issue_only,
        "project": _project_summary(project) if project else None,
        "results": results,
        "summary": _summarize_results(results),
        "errors": errors,
    }


def discover_project(project: Project, config: Config) -> Dict[str, Any]:
    missing = missing_fields(project, config)
    fields = [
        {
            "id": item.id, "name": item.name, "data_type": item.data_type,
            "options": [{"id": opt.id, "name": opt.name} for opt in item.options],
        }
        for item in sorted(project.fields.values(), key=lambda value: value.name)
    ]
    return {
        "ok": True, "command": "discover", "config_sources": config.sources,
        "tracking_label": config.tracking_label,
        "configuration": {
            "version": config.version,
            "tracking_label": config.tracking_label,
            "fields": dict(config.fields),
            "lifecycle": {
                "done_status": config.done_status,
                "backlog_status": config.backlog_status,
            },
            "status_options": list(config.status_options),
            "priority_options": list(config.priority_options),
            "waiting_on_options": list(config.waiting_on_options),
            "archive": {
                "enabled": config.archive_enabled,
                "days": config.archive_days,
            },
            "coordination": {
                "repository": config.coordination_repository,
                "label": config.coordination_label,
            },
        },
        "project": {
            **_project_summary(project), "public": project.public,
            "viewer_can_update": project.viewer_can_update,
            "fields": fields, "views": project.views, "workflows": project.workflows,
            "ready": not missing, "missing_fields": missing,
        },
    }


def _parse_closed_at(value: Optional[str]) -> Optional[datetime]:
    return _parse_time(value)


def _validate_maintenance_setup(project: Project, config: Config,
                                days: int, dry_run: bool) -> None:
    if days < 0:
        raise TrackWorkError("validation_error", "archive-days must be non-negative", 2)
    require_fields(project, config)
    status_field = _required_field(project, config, "status")
    for status_value in (config.done_status, config.backlog_status):
        if status_field.option(status_value) is None:
            raise TrackWorkError(
                "invalid_option",
                f"Status field '{status_field.name}' has no '{status_value}' option",
                2,
            )
    if not dry_run and not project.viewer_can_update:
        raise TrackWorkError(
            "permission_denied",
            "Authenticated user cannot update the configured GitHub Project",
            3,
        )


def _resolve_maintenance_issues(client: Any,
                                issue_items: List[ProjectItem]) -> Dict[str, IssueInfo]:
    refs: List[IssueRef] = []
    for item in issue_items:
        try:
            refs.append(parse_ref(item.issue_url))
        except TrackWorkError:
            pass
    if not refs:
        return {}
    try:
        return client.resolve_issues(refs)
    except TrackWorkError:
        return {}


def _maintain_project_item(
    client: Any, config: Config, project: Project, item: ProjectItem,
    issues: Dict[str, IssueInfo], dry_run: bool, cutoff: datetime,
    moment: datetime,
) -> List[Dict[str, Any]]:
    try:
        ref = parse_ref(item.issue_url)
        issue = issues.get(ref.key) or client.get_issue(ref)
    except TrackWorkError as exc:
        return [{
            "issue": item.issue_url, "item_id": item.id, "action": "failed",
            "errors": [error_entry(item.issue_url, "maintain", exc)],
        }]
    try:
        return _maintain_item(
            client, config, project, item, issue, dry_run, cutoff, moment
        ) or []
    except TrackWorkError as exc:
        return [{
            "issue": item.issue_url, "item_id": item.id,
            "action": "failed",
            "errors": [error_entry(item.issue_url, "maintain", exc)],
        }]


def maintain(client: Any, project: Project, dry_run: bool,
             archive_days: Optional[int] = None,
             now: Optional[datetime] = None,
             config: Optional[Config] = None) -> Dict[str, Any]:
    if config is None:
        config = Config(None, None, None, "work-tracked")
    days = config.archive_days if archive_days is None else archive_days
    _validate_maintenance_setup(project, config, days, dry_run)
    moment = now or datetime.now(timezone.utc)
    cutoff = moment.astimezone(timezone.utc) - timedelta(days=days)
    issue_items = [
        item for item in project.items
        if item.content_type == "ISSUE" and item.issue_url
    ]
    issues = _resolve_maintenance_issues(client, issue_items)
    results: List[Dict[str, Any]] = []
    for item in issue_items:
        results.extend(_maintain_project_item(
            client, config, project, item, issues, dry_run, cutoff, moment
        ))
    errors = [entry for result in results for entry in result.get("errors", [])]
    return {
        "ok": not errors,
        "command": "maintain", "dry_run": dry_run,
        "project": _project_summary(project), "results": results,
        "summary": _maintain_summary(results), "errors": errors,
    }


def _maintain_summary(results: List[Dict[str, Any]]) -> Dict[str, int]:
    summary = {
        "marked_done": 0, "archived": 0, "restored": 0, "skipped": 0,
        "handovers_updated": 0, "project_fields_updated": 0,
        "corrected": 0, "failed": 0,
    }
    for result in results:
        action = result["action"]
        if action in ("marked_done", "would_mark_done"):
            summary["marked_done"] += 1
        elif action in ("archived", "would_archive"):
            summary["archived"] += 1
        elif action in ("restored", "would_restore"):
            summary["restored"] += 1
        elif action == "skipped":
            summary["skipped"] += 1
        elif action in ("handover_updated", "would_update_handover"):
            summary["handovers_updated"] += 1
        elif action in ("project_updated", "would_update_project"):
            summary["project_fields_updated"] += 1
        elif action in ("corrected", "would_correct"):
            summary["corrected"] += 1
        elif action == "failed":
            summary["failed"] += 1
    return summary


def _maintain_result(item: ProjectItem, action: str, reason: str = "",
                     **extra: Any) -> Dict[str, Any]:
    result = {"issue": item.issue_url, "item_id": item.id, "action": action}
    if reason:
        result["reason"] = reason
    result.update(extra)
    return result


def _maintain_item(client: Any, config: Config, project: Project, item: ProjectItem,
                   issue: IssueInfo, dry_run: bool, cutoff: datetime,
                   now: datetime) -> Optional[List[Dict[str, Any]]]:
    state = (issue.state or item.state or "").upper()
    reason = (issue.state_reason if issue.state_reason is not None
              else item.state_reason or "").upper()
    if state == "OPEN":
        return _maintain_open_item(client, config, project, item, issue, dry_run, now)
    if state != "CLOSED":
        return []
    if reason == "NOT_PLANNED":
        return _maintain_not_planned_item(
            client, config, project, item, issue, dry_run, now
        )
    if reason != "COMPLETED":
        return [{
            "issue": item.issue_url, "item_id": item.id,
            "action": "skipped", "reason": "unknown_close_reason",
        }]
    return _maintain_closed_completed(
        client, config, project, item, issue, dry_run, cutoff, now
    )


def _maintenance_handover_plan(
    issue: IssueInfo, existing: Optional[Handover],
    shared: Dict[str, Optional[str]], now: datetime,
    config: Optional[Config] = None,
) -> Tuple[Optional[str], bool]:
    metadata = _maintenance_metadata(existing, shared)
    _validate_publication(issue, metadata, config)
    block, _timestamp, changed_section = _build_handover_block(existing, metadata, now)
    if not changed_section:
        return None, False
    body = upsert_handover_body(issue.body, block, existing)
    return (body if body != issue.body else None), body != issue.body


def _apply_maintenance_mutations(
    client: Any, project: Project, item: ProjectItem, issue: IssueInfo,
    changes: List[Dict[str, Any]], needs_unarchive: bool,
    new_body: Optional[str], dry_run: bool,
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]], List[str], bool]:
    project_errors: List[Dict[str, str]] = []
    issue_errors: List[Dict[str, str]] = []
    applied_fields = [change["field"] for change in changes]
    handover_updated = new_body is not None
    if dry_run:
        return project_errors, issue_errors, applied_fields, handover_updated
    if needs_unarchive:
        try:
            _unarchive_safely(client, project, item)
        except TrackWorkError as exc:
            project_errors.append(error_entry(issue.ref, "project", exc))
    applied_fields = []
    for change in changes:
        try:
            _set_maintenance_field(client, project, item, change)
            applied_fields.append(change["field"])
        except TrackWorkError as exc:
            project_errors.append(error_entry(issue.ref, "project", exc))
    handover_updated = False
    if new_body is not None:
        try:
            _update_issue_body_safely(client, issue, new_body)
            handover_updated = True
        except TrackWorkError as exc:
            issue_errors.append(error_entry(issue.ref, "issue_handover", exc))
    return project_errors, issue_errors, applied_fields, handover_updated


def _handover_issue_results(
    item: ProjectItem, issue_errors: List[Dict[str, str]],
    handover_updated: bool, dry_run: bool, reason: str,
) -> List[Dict[str, Any]]:
    if issue_errors:
        return [_maintain_result(
            item, "failed", "handover_error", errors=issue_errors
        )]
    if handover_updated:
        return [_maintain_result(
            item, "would_update_handover" if dry_run else "handover_updated",
            reason,
        )]
    return []


def _open_status_override(project_status: Optional[str], existing: Optional[Handover],
                          item: ProjectItem, config: Config) -> Optional[str]:
    if item.archived or project_status in (None, config.done_status):
        return config.backlog_status
    handover_status = _clean_value(_handover_value(existing, "status"))
    if handover_status == config.done_status:
        return project_status
    return None


def _plan_open_item(config: Config, project: Project, item: ProjectItem,
                    issue: IssueInfo, existing: Optional[Handover],
                    now: datetime) -> Dict[str, Any]:
    status_field = config.fields["status"]
    project_status = _clean_value(item.values.get(status_field))
    needs_status_reset = project_status in (None, config.done_status)
    status_override = _open_status_override(project_status, existing, item, config)
    overrides = {"status": status_override} if status_override is not None else None
    shared, _sources = _resolve_shared_fields(
        config, None, existing, item, issue.ref, overrides=overrides
    )
    desired = _desired_project_fields_from_shared(shared)
    _validate_project_fields(config, project, desired)
    new_body, handover_changed = _maintenance_handover_plan(
        issue, existing, shared, now, config
    )
    return {
        "needs_unarchive": item.archived,
        "needs_status_reset": needs_status_reset,
        "changes": _project_changes(config, project, item, desired),
        "new_body": new_body,
        "handover_changed": handover_changed,
    }


def _open_restore_result(
    item: ProjectItem, project_errors: List[Dict[str, str]],
    actions: List[str], dry_run: bool,
) -> Dict[str, Any]:
    if project_errors:
        return _maintain_result(
            item, "failed", "restore_error", errors=project_errors
        )
    return _maintain_result(
        item, "would_restore" if dry_run else "restored",
        "reopened_or_open_item", sub_actions=actions,
    )


def _open_item_results(
    item: ProjectItem, project_errors: List[Dict[str, str]],
    issue_errors: List[Dict[str, str]], applied_fields: List[str],
    handover_updated: bool, dry_run: bool, plan: Dict[str, Any],
) -> List[Dict[str, Any]]:
    needs_unarchive = plan["needs_unarchive"]
    needs_status_reset = plan["needs_status_reset"]
    results: List[Dict[str, Any]] = []
    if needs_unarchive or needs_status_reset:
        actions = []
        if needs_unarchive:
            actions.append("unarchive")
        if needs_status_reset:
            actions.append("status_restore")
        results.append(_open_restore_result(
            item, project_errors, actions, dry_run
        ))
    elif project_errors:
        results.append(_maintain_result(
            item, "failed", "project_error", errors=project_errors
        ))
    elif applied_fields:
        action = "would_update_project" if dry_run else "project_updated"
        results.append(_maintain_result(
            item, action, "reconciled_project_fields", fields=applied_fields
        ))
    results.extend(_handover_issue_results(
        item, issue_errors, handover_updated, dry_run, "reconciled_handover"
    ))
    return results


def _maintain_open_item(client: Any, config: Config, project: Project,
                        item: ProjectItem, issue: IssueInfo, dry_run: bool,
                        now: datetime) -> Optional[List[Dict[str, Any]]]:
    existing = parse_handover(issue.body)
    plan = _plan_open_item(config, project, item, issue, existing, now)
    changes = plan["changes"]
    if not (
        plan["needs_unarchive"] or plan["needs_status_reset"]
        or changes or plan["handover_changed"]
    ):
        return None
    project_errors, issue_errors, applied_fields, handover_updated = (
        _apply_maintenance_mutations(
            client, project, item, issue, changes, plan["needs_unarchive"],
            plan["new_body"], dry_run,
        )
    )
    return _open_item_results(
        item, project_errors, issue_errors, applied_fields, handover_updated,
        dry_run, plan,
    )


def _not_planned_target_status(
    project_status: Optional[str], existing: Optional[Handover],
    config: Config, context: str,
) -> Optional[str]:
    pv = _clean_value(project_status)
    hv = _clean_value(_handover_value(existing, "status"))
    done = config.done_status
    if pv == done and hv and hv != done:
        return hv
    if hv == done and pv and pv != done:
        return pv
    if pv == done or hv == done:
        return config.backlog_status
    if pv == hv:
        return pv
    if pv is None:
        return hv
    if hv is None:
        return pv
    _value, _source, conflict = _authoritative_value(
        "status", config.fields["status"], None, pv, hv
    )
    if conflict is not None:
        raise _conflict_error(context, [conflict])
    return _value


def _not_planned_project_results(
    item: ProjectItem, status_field: str,
    project_errors: List[Dict[str, str]], applied_fields: List[str],
    dry_run: bool,
) -> List[Dict[str, Any]]:
    if project_errors:
        return [_maintain_result(
            item, "failed", "project_error", errors=project_errors
        )]
    if not applied_fields:
        return []
    if status_field in applied_fields:
        action = "would_correct" if dry_run else "corrected"
        return [_maintain_result(
            item, action, "closed_not_planned_not_done", fields=applied_fields
        )]
    action = "would_update_project" if dry_run else "project_updated"
    return [_maintain_result(
        item, action, "reconciled_project_fields", fields=applied_fields
    )]


def _maintain_not_planned_item(
    client: Any, config: Config, project: Project, item: ProjectItem,
    issue: IssueInfo, dry_run: bool, now: datetime,
) -> List[Dict[str, Any]]:
    existing = parse_handover(issue.body)
    status_field = config.fields["status"]
    project_status = _clean_value(item.values.get(status_field))
    target = _not_planned_target_status(
        project_status, existing, config, issue.ref
    )
    shared, _sources = _resolve_shared_fields(
        config, None, existing, item, issue.ref, overrides={"status": target}
    )
    desired_existing = {key: value for key, value in shared.items() if value is not None}
    changes = _project_changes(config, project, item, desired_existing)
    _validate_project_fields(config, project, desired_existing)
    new_body, handover_changed = _maintenance_handover_plan(
        issue, existing, shared, now, config
    )
    if not changes and not handover_changed:
        return [_maintain_result(item, "skipped", "closed_not_planned")]
    project_errors, issue_errors, applied_fields, handover_updated = (
        _apply_maintenance_mutations(
            client, project, item, issue, changes, False, new_body, dry_run
        )
    )
    results = _not_planned_project_results(
        item, status_field, project_errors, applied_fields, dry_run
    )
    results.extend(_handover_issue_results(
        item, issue_errors, handover_updated, dry_run, "reconciled_handover"
    ))
    results.append(_maintain_result(item, "skipped", "closed_not_planned"))
    return results


def _closed_completed_project_results(
    item: ProjectItem, status_field: str, config: Config, status_was_done: bool,
    project_errors: List[Dict[str, str]], applied_fields: List[str],
    dry_run: bool,
) -> List[Dict[str, Any]]:
    if project_errors:
        return [_maintain_result(
            item, "failed", "project_error", errors=project_errors
        )]
    if not applied_fields:
        return []
    if not status_was_done and status_field in applied_fields:
        return [_maintain_result(
            item, "would_mark_done" if dry_run else "marked_done",
            "completed_issue", field=status_field, to=config.done_status,
        )]
    return [_maintain_result(
        item, "would_update_project" if dry_run else "project_updated",
        "reconciled_project_fields", fields=applied_fields,
    )]


def _closed_completed_archive_results(
    client: Any, config: Config, project: Project, item: ProjectItem,
    issue: IssueInfo, cutoff: datetime, dry_run: bool,
    project_errors: List[Dict[str, str]],
    issue_errors: List[Dict[str, str]],
) -> List[Dict[str, Any]]:
    closed_at = _parse_closed_at(issue.closed_at or item.closed_at)
    if closed_at is None:
        return [_maintain_result(
            item, "skipped", "missing_or_invalid_closed_at"
        )]
    if not config.archive_enabled or closed_at > cutoff or item.archived:
        return []
    if project_errors or issue_errors:
        return []
    action = "would_archive" if dry_run else "archived"
    result = _maintain_result(
        item, action, "closed_completed_done_old_enough",
        closed_at=issue.closed_at or item.closed_at,
    )
    if dry_run:
        return [result]
    try:
        _archive_safely(client, project, item)
    except TrackWorkError as exc:
        return [_maintain_result(
            item, "failed", "archive_error",
            errors=[error_entry(issue.ref, "project", exc)],
        )]
    return [result]


def _maintain_closed_completed(
    client: Any, config: Config, project: Project, item: ProjectItem,
    issue: IssueInfo, dry_run: bool, cutoff: datetime,
    now: datetime,
) -> List[Dict[str, Any]]:
    existing = parse_handover(issue.body)
    status_field = config.fields["status"]
    shared, _sources = _resolve_shared_fields(
        config, None, existing, item, issue.ref,
        overrides={"status": config.done_status},
    )
    desired = _desired_project_fields_from_shared(shared)
    _validate_project_fields(config, project, desired)
    new_body, handover_changed = _maintenance_handover_plan(
        issue, existing, shared, now, config
    )
    changes = _project_changes(config, project, item, desired)
    if not changes and not handover_changed:
        project_errors: List[Dict[str, str]] = []
        issue_errors: List[Dict[str, str]] = []
        applied_fields: List[str] = []
        handover_updated = False
    else:
        project_errors, issue_errors, applied_fields, handover_updated = (
            _apply_maintenance_mutations(
                client, project, item, issue, changes, False, new_body, dry_run
            )
        )
    status_was_done = _clean_value(item.values.get(status_field)) == config.done_status
    results = _closed_completed_project_results(
        item, status_field, config, status_was_done, project_errors,
        applied_fields, dry_run,
    )
    results.extend(_handover_issue_results(
        item, issue_errors, handover_updated, dry_run, "completed_issue_handover"
    ))
    results.extend(_closed_completed_archive_results(
        client, config, project, item, issue, cutoff, dry_run,
        project_errors, issue_errors,
    ))
    return results


def _set_maintenance_field(client: Any, project: Project, item: ProjectItem,
                           change: Dict[str, Any]) -> None:
    try:
        client.set_field(project.id, item.id, project.fields[change["field"]].id,
                         change["mutation"])
    except TrackWorkError as exc:
        if exc.kind not in RECOVERABLE_KINDS:
            raise
        current = _recover_item_by_id(client, project.id, item.id)
        if current is None or current.values.get(change["field"]) != change["desired"]:
            raise


def _recover_item_by_id(client: Any, project_id: str,
                        item_id: str) -> Optional[ProjectItem]:
    try:
        current = client.get_project(project_id)
    except TrackWorkError:
        return None
    matches = [item for item in current.items if item.id == item_id]
    return matches[0] if len(matches) == 1 else None


def _archive_safely(client: Any, project: Project, item: ProjectItem) -> None:
    try:
        client.archive_item(project.id, item.id)
    except TrackWorkError as exc:
        if exc.kind not in RECOVERABLE_KINDS:
            raise
        current = _recover_item_by_id(client, project.id, item.id)
        if current is None or not current.archived:
            raise


def _unarchive_safely(client: Any, project: Project, item: ProjectItem) -> None:
    try:
        client.unarchive_item(project.id, item.id)
    except TrackWorkError as exc:
        if exc.kind not in RECOVERABLE_KINDS:
            raise
        current = _recover_item_by_id(client, project.id, item.id)
        if current is None or current.archived:
            raise
