#!/usr/bin/env python3
"""Shared reconciliation, issue handover and maintenance logic for track-work."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from track_work_core import (
    Config, Handover, IssueInfo, IssueRef, ItemSpec, Project, ProjectField,
    ProjectItem, REQUIRED_FIELDS, TrackWorkError, error_entry, format_related,
    one_line, parse_handover, parse_ref, render_handover, safe_text,
    upsert_handover_body, validate_issue_publication,
)

STATUS_FIELD = "Status"
PRIORITY_FIELD = "Priority"
WAITING_FIELD = "Waiting on"
NEXT_ACTION_FIELD = "Next action"
NOT_RECORDED = "Not recorded"
NONE_RECORDED = "None recorded"
FIELD_KEYS = {
    "status": (STATUS_FIELD, "SINGLE_SELECT"),
    "priority": (PRIORITY_FIELD, "SINGLE_SELECT"),
    "waiting_on": (WAITING_FIELD, "SINGLE_SELECT"),
    "next_action": (NEXT_ACTION_FIELD, "TEXT"),
    "discussion": ("Discussion", "TEXT"),
}
PROJECT_VALUE_KEYS = {
    "status": STATUS_FIELD, "priority": PRIORITY_FIELD,
    "waiting_on": WAITING_FIELD, "next_action": NEXT_ACTION_FIELD,
    "discussion": "Discussion",
}
RECOVERABLE_KINDS = {"api_error", "timeout", "malformed_response"}


def missing_fields(project: Project) -> List[str]:
    missing = []
    for name, expected in REQUIRED_FIELDS.items():
        field_obj = project.fields.get(name)
        if field_obj is None or field_obj.data_type != expected:
            missing.append(name)
    return missing


def require_fields(project: Project) -> None:
    missing = missing_fields(project)
    if missing:
        raise TrackWorkError(
            "field_missing",
            "Project is missing required fields with expected types: " + ", ".join(missing),
            2,
        )


def _required_field(project: Project, name: str) -> ProjectField:
    field_obj = project.fields[name]
    if field_obj.data_type == "SINGLE_SELECT" and not field_obj.options:
        raise TrackWorkError("field_invalid", f"Field '{name}' has no options", 2)
    return field_obj


def project_value(project: Project, key: str, value: str) -> Tuple[str, Dict[str, str]]:
    field_name, expected_type = FIELD_KEYS[key]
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


def _validate_issue_state(issue: IssueInfo, spec: ItemSpec) -> None:
    status = spec.fields.get("status")
    if status is None:
        return
    if not issue.closed:
        if status == "Done":
            raise TrackWorkError(
                "validation_error", f"Open issue {issue.ref} cannot be marked Done", 2
            )
        return
    if issue.not_planned:
        if status == "Done":
            raise TrackWorkError(
                "validation_error",
                f"Closed not-planned issue {issue.ref} cannot be marked Done",
                2,
            )
        return
    if status != "Done":
        raise TrackWorkError(
            "validation_error", f"Completed closed issue {issue.ref} must use Done status", 2
        )


def _validate_spec_fields(project: Optional[Project], spec: ItemSpec) -> None:
    for key, value in spec.fields.items():
        if project is not None:
            project_value(project, key, value)
        elif key == "priority" and value not in {"P0", "P1", "P2", "P3"}:
            raise TrackWorkError("invalid_option", f"Priority must be P0-P3: {value}", 2)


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


def _effective_project_values(spec: ItemSpec, item: Optional[ProjectItem]) -> Dict[str, Optional[str]]:
    values = dict(item.values) if item is not None else {}
    for key, field_name in PROJECT_VALUE_KEYS.items():
        if key in spec.fields:
            values[field_name] = spec.fields[key]
    return values


def _project_changes(project: Project, item: Optional[ProjectItem],
                     spec: ItemSpec) -> List[Dict[str, Any]]:
    changes = []
    for key, desired in spec.fields.items():
        field_name = FIELD_KEYS[key][0]
        current = None if item is None else item.values.get(field_name)
        if current == desired:
            continue
        _name, mutation = project_value(project, key, desired)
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
    effective_values: Dict[str, Optional[str]]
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
    client: Any, project: Project, spec: ItemSpec, issue: IssueInfo,
    existing_items: List[ProjectItem], dry_run: bool,
) -> ProjectOutcome:
    active, archived = _choose_item(existing_items)
    selected = active or archived
    effective = _effective_project_values(spec, selected)
    if active is None and archived is not None and issue.closed:
        return ProjectOutcome("skipped", archived.id, {}, effective, [], "archived_item")
    changes = _project_changes(project, selected, spec)
    change_map = {
        change["key"]: {"from": change["from"], "to": change["desired"]}
        for change in changes
    }
    needs_restore = selected is not None and selected.archived and not issue.closed
    if dry_run:
        return _dry_project_outcome(selected, changes, change_map, effective, needs_restore)
    try:
        item_id = _apply_project(
            client, project, issue, selected, changes, needs_restore, selected is None
        )
    except TrackWorkError as exc:
        entry = error_entry(issue.ref, "project", exc)
        action = "failed"
        return ProjectOutcome(action, selected.id if selected else None, change_map,
                              effective, [entry])
    action = _project_action(selected, changes, needs_restore)
    return ProjectOutcome(action, item_id, change_map, effective, [])


def _dry_project_outcome(selected: Optional[ProjectItem], changes: List[Dict[str, Any]],
                         change_map: Dict[str, Dict[str, Any]],
                         effective: Dict[str, Optional[str]],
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
                          change_map, effective, [])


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
                       project_values: Dict[str, Optional[str]]) -> Dict[str, str]:
    status = (spec.fields.get("status") or project_values.get(STATUS_FIELD)
              or (existing.status if existing else None) or NOT_RECORDED)
    next_action = (spec.fields.get("next_action") or project_values.get(NEXT_ACTION_FIELD)
                   or (existing.next_action if existing else None) or NOT_RECORDED)
    waiting = (spec.fields.get("waiting_on") or project_values.get(WAITING_FIELD)
               or (existing.waiting_on if existing else None) or NOT_RECORDED)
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


def _validate_publication(issue: IssueInfo, metadata: Dict[str, str]) -> None:
    fields = [
        ("Status", metadata["status"]), ("Next action", metadata["next_action"]),
        ("Waiting on", metadata["waiting_on"]),
        ("Related issues and PRs", metadata["related"]),
        ("Outstanding findings or blockers", metadata["blockers"]),
    ]
    validate_issue_publication(not issue.repo_private, fields)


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


def _plan_issue_sync(issue: IssueInfo, spec: ItemSpec,
                     project_values: Dict[str, Optional[str]], config: Config,
                     now: datetime) -> Dict[str, Any]:
    existing = parse_handover(issue.body)
    metadata = _handover_metadata(spec, existing, project_values)
    _validate_publication(issue, metadata)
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


def _record_body_error(client: Any, issue: IssueInfo, new_body: str,
                       action: str, errors: List[Dict[str, str]]) -> str:
    try:
        client.update_issue_body(issue.id, new_body)
        return action
    except TrackWorkError as exc:
        if exc.kind in RECOVERABLE_KINDS:
            refreshed = _refresh_issue_safely(client, issue.ref)
            if refreshed and refreshed.body == new_body:
                return action
        errors.append(error_entry(issue.ref, "issue_handover", exc))
        return "failed"


def _refresh_issue_safely(client: Any, ref: str) -> Optional[IssueInfo]:
    try:
        return client.get_issue(parse_ref(ref))
    except TrackWorkError:
        return None


def _apply_issue_sync(client: Any, config: Config, spec: ItemSpec,
                      project_values: Dict[str, Optional[str]],
                      now: datetime) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    current = client.get_issue(spec.issue)
    _validate_issue_state(current, spec)
    plan = _plan_issue_sync(current, spec, project_values, config, now)
    errors: List[Dict[str, str]] = []
    label_action = _label_action(plan, False)
    if plan["label_needed"]:
        label_action = _record_label_error(client, current, config, label_action, errors)
    body_action = _body_action(plan, False)
    if plan["body_changed"]:
        body_action = _record_body_error(client, current, plan["new_body"], body_action, errors)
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
    errors: List[Dict[str, str]] = []
    return {
        "action": "would_update" if (plan["label_needed"] or plan["body_changed"]) else "unchanged",
        "label": _label_action(plan, True), "handover": _body_action(plan, True),
        "metadata": plan["metadata"], "errors": errors,
    }


def _issue_sync(client: Any, config: Config, spec: ItemSpec, issue: IssueInfo,
                project_values: Dict[str, Optional[str]], dry_run: bool,
                now: datetime) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    if dry_run:
        plan = _plan_issue_sync(issue, spec, project_values, config, now)
        return _dry_issue_outcome(plan), []
    return _apply_issue_sync(client, config, spec, project_values, now)


def _preflight(project: Optional[Project], config: Config,
               specs: List[ItemSpec], issues: Dict[str, IssueInfo],
               now: datetime) -> None:
    for spec in specs:
        issue = issues[spec.issue.key]
        _validate_issue_state(issue, spec)
        _validate_spec_fields(project, spec)
        item = _choose_item(_find_items(project, issue))[0] if project else None
        values = _effective_project_values(spec, item)
        _plan_issue_sync(issue, spec, values, config, now)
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


def _reconcile_item(client: Any, project: Optional[Project], config: Config,
                    spec: ItemSpec, issue: IssueInfo, dry_run: bool,
                    now: datetime) -> Dict[str, Any]:
    errors: List[Dict[str, str]] = []
    if project is None:
        project_outcome = {"action": "skipped_issue_only", "item_id": None,
                           "changes": {}, "errors": []}
        effective = _effective_project_values(spec, None)
    else:
        try:
            outcome = _project_outcome(client, project, spec, issue,
                                       _find_items(project, issue), dry_run)
            project_outcome = outcome.as_dict()
            effective = outcome.effective_values
        except TrackWorkError as exc:
            entry = error_entry(issue.ref, "project", exc)
            errors.append(entry)
            project_outcome = {"action": "failed", "item_id": None,
                               "changes": {}, "errors": [entry]}
            effective = _effective_project_values(spec, None)
    issue_errors: List[Dict[str, str]] = []
    try:
        issue_outcome, issue_errors = _issue_sync(
            client, config, spec, issue, effective, dry_run, now
        )
    except TrackWorkError as exc:
        entry = error_entry(issue.ref, "issue_metadata", exc)
        issue_errors = [entry]
        issue_outcome = {"action": "failed", "label": "skipped",
                         "handover": "skipped", "metadata": {}, "errors": issue_errors}
    errors.extend(issue_errors)
    if project is not None:
        errors.extend(project_outcome.get("errors") or [])
    sync_status = _combine_status(project_outcome, issue_outcome, errors, dry_run)
    return {
        "issue": issue.ref, "issue_url": issue.url,
        "project": project_outcome, "issue_metadata": issue_outcome,
        "errors": errors, "sync_status": sync_status,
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
        require_fields(project)
    issues = client.resolve_issues([spec.issue for spec in specs])
    moment = now or datetime.now(timezone.utc)
    _preflight(project, config, specs, issues, moment)
    results = [
        _reconcile_item(client, project, config, spec, issues[spec.issue.key],
                        dry_run, moment)
        for spec in specs
    ]
    errors = [entry for result in results for entry in result["errors"]]
    report = {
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
    return report


def discover_project(project: Project, config: Config) -> Dict[str, Any]:
    missing = missing_fields(project)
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
        "project": {
            **_project_summary(project), "public": project.public,
            "viewer_can_update": project.viewer_can_update,
            "fields": fields, "views": project.views, "workflows": project.workflows,
            "ready": not missing, "missing_fields": missing,
        },
    }


def _parse_closed_at(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def maintain(client: Any, config: Config, project: Project, dry_run: bool,
             archive_days: int, now: Optional[datetime] = None) -> Dict[str, Any]:
    if archive_days < 0:
        raise TrackWorkError("validation_error", "archive-days must be non-negative", 2)
    require_fields(project)
    done_option = _required_field(project, "Status").option("Done")
    if done_option is None:
        raise TrackWorkError("invalid_option", "Status field has no 'Done' option", 2)
    if not dry_run and not project.viewer_can_update:
        raise TrackWorkError(
            "permission_denied",
            "Authenticated user cannot update the configured GitHub Project",
            3,
        )
    moment = now or datetime.now(timezone.utc)
    cutoff = moment.astimezone(timezone.utc) - timedelta(days=archive_days)
    results: List[Dict[str, Any]] = []
    for item in project.items:
        if item.content_type != "ISSUE" or not item.issue_url:
            continue
        try:
            item_results = _maintain_item(client, config, project, item, dry_run, cutoff, moment)
        except TrackWorkError as exc:
            item_results = [{
                "issue": item.issue_url, "item_id": item.id,
                "action": "failed", "errors": [error_entry(item.issue_url, "maintain", exc)],
            }]
        if item_results:
            results.extend(item_results)
    return {
        "ok": not any(entry.get("kind") for item in results for entry in item.get("errors", [])),
        "command": "maintain", "dry_run": dry_run,
        "project": _project_summary(project), "results": results,
        "summary": _maintain_summary(results),
    }


def _maintain_summary(results: List[Dict[str, Any]]) -> Dict[str, int]:
    summary = {"marked_done": 0, "archived": 0, "restored": 0, "skipped": 0}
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
    return summary


def _maintain_item(client: Any, config: Config, project: Project, item: ProjectItem,
                   dry_run: bool, cutoff: datetime,
                   now: datetime) -> Optional[List[Dict[str, Any]]]:
    state = (item.state or "").upper()
    if state == "OPEN":
        return _maintain_open_item(client, project, item, dry_run, now)
    if state != "CLOSED" or item.archived:
        return []
    reason = (item.state_reason or "").upper()
    if reason == "NOT_PLANNED":
        return [{"issue": item.issue_url, "item_id": item.id,
                 "action": "skipped", "reason": "closed_not_planned"}]
    if reason != "COMPLETED":
        return [{"issue": item.issue_url, "item_id": item.id,
                 "action": "skipped", "reason": "unknown_close_reason"}]
    return _maintain_closed_completed(client, project, item, dry_run, cutoff)


def _maintain_result(item: ProjectItem, action: str, reason: str = "",
                     **extra: Any) -> Dict[str, Any]:
    result = {"issue": item.issue_url, "item_id": item.id, "action": action}
    if reason:
        result["reason"] = reason
    result.update(extra)
    return result


def _maintain_closed_completed(client: Any, project: Project, item: ProjectItem,
                               dry_run: bool, cutoff: datetime) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    status = item.values.get("Status")
    status_field = _required_field(project, "Status")
    done = status_field.option("Done")
    if status != "Done":
        action = "would_mark_done" if dry_run else "marked_done"
        results.append(_maintain_result(item, action, "completed_issue", field="Status",
                                        to="Done"))
        if not dry_run:
            _set_status_safely(client, project, item, status_field, done.id, "Done")
    closed_at = _parse_closed_at(item.closed_at)
    if closed_at is None:
        results.append(_maintain_result(item, "skipped", "missing_or_invalid_closed_at"))
        return results
    if closed_at <= cutoff:
        action = "would_archive" if dry_run else "archived"
        results.append(_maintain_result(
            item, action, "closed_completed_done_old_enough",
            closed_at=item.closed_at,
        ))
        if not dry_run:
            _archive_safely(client, project, item)
    return results


def _set_status_safely(client: Any, project: Project, item: ProjectItem,
                       field: ProjectField, option_id: str, desired: str) -> None:
    try:
        client.set_field(project.id, item.id, field.id,
                         {"singleSelectOptionId": option_id})
    except TrackWorkError as exc:
        if exc.kind not in RECOVERABLE_KINDS:
            raise
        current = _recover_item_by_id(client, project.id, item.id)
        if current is None or current.values.get("Status") != desired:
            raise


def _recover_item_by_id(client: Any, project_id: str, item_id: str) -> Optional[ProjectItem]:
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


def _maintain_open_item(client: Any, project: Project,
                        item: ProjectItem, dry_run: bool,
                        now: datetime) -> Optional[List[Dict[str, Any]]]:
    status = item.values.get("Status")
    needs_unarchive = item.archived
    needs_status = status in (None, "Done")
    if not needs_unarchive and not needs_status:
        return None
    results: List[Dict[str, Any]] = []
    actions: List[str] = []
    if needs_unarchive:
        actions.append("unarchive")
    if needs_status:
        actions.append("status_backlog")
    results.append(_maintain_result(
        item, "would_restore" if dry_run else "restored",
        "reopened_or_open_item", sub_actions=actions,
    ))
    if dry_run:
        return results
    try:
        if needs_unarchive:
            _unarchive_safely(client, project, item)
        if needs_status:
            status_field = _required_field(project, "Status")
            backlog = status_field.option("Backlog")
            if backlog is None:
                raise TrackWorkError("invalid_option", "Status field has no 'Backlog' option", 2)
            _set_status_safely(client, project, item, status_field, backlog.id, "Backlog")
        results.extend(_restore_issue_handover(client, item, now))
    except TrackWorkError as exc:
        results.append(_maintain_result(item, "failed", "restore_error",
                                        errors=[error_entry(item.issue_url or "", "maintain", exc)]))
    return results


def _restore_issue_handover(client: Any, item: ProjectItem,
                            now: datetime) -> List[Dict[str, Any]]:
    if not item.issue_url:
        return []
    ref = parse_ref(item.issue_url)
    try:
        issue = client.get_issue(ref)
        existing = parse_handover(issue.body)
    except TrackWorkError:
        return []
    if existing is None or existing.status != "Done":
        return []
    metadata = {
        "status": "Backlog",
        "next_action": existing.next_action or NOT_RECORDED,
        "waiting_on": existing.waiting_on or NOT_RECORDED,
        "related": existing.related or NONE_RECORDED,
        "blockers": existing.blockers or NONE_RECORDED,
    }
    try:
        _validate_publication(issue, metadata)
        block = render_handover(
            metadata["status"], metadata["next_action"], metadata["waiting_on"],
            metadata["related"], metadata["blockers"], _format_time(now),
        )
        body = upsert_handover_body(issue.body, block, existing)
        client.update_issue_body(issue.id, body)
    except TrackWorkError as exc:
        return [{
            "issue": item.issue_url, "item_id": item.id, "action": "failed",
            "reason": "issue_restore_error",
            "errors": [error_entry(item.issue_url or "", "maintain", exc)],
        }]
    return [{
        "issue": item.issue_url, "item_id": item.id,
        "action": "restored_handover", "reason": "reopened_or_open_item",
    }]
