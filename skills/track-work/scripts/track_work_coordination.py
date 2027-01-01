#!/usr/bin/env python3
"""Optional private coordination-repository operations for track-work."""
import inspect
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from track_work_core import (
    COORDINATION_END, COORDINATION_HEADING, COORDINATION_ID, COORDINATION_START,
    CONTROL, Config, IssueInfo, IssueRef, MAX_ISSUE_BODY, RepositoryGuard,
    TrackWorkError, normalize_source_refs, one_line, parse_ref, safe_text,
    validate_coordination_id, validate_discussion, validate_issue_publication,
)

COORDINATION_PLAN_KEYS = {
    "initiative", "issue", "title", "status", "next_action", "waiting_on",
    "sources", "decisions", "blockers", "discussion",
}
COORDINATION_FIELDS = (
    "status", "next_action", "waiting_on", "sources", "decisions",
    "blockers", "discussion",
)
COORDINATION_LINE = re.compile(r"^- \*\*([^*]+):\*\* ?(.*)$")
RECOVERABLE_KINDS = {"api_error", "timeout", "malformed_response"}
PRIVATE_REPO_ERROR = "Coordination issue repository must be verified private"


@dataclass
class CoordinationSpec:
    initiative: Optional[str]
    issue: Optional[IssueRef] = None
    title: Optional[str] = None
    fields: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CoordinationSection:
    initiative: str
    status: Optional[str]
    next_action: Optional[str]
    waiting_on: Optional[str]
    sources: List[str]
    decisions: Optional[str]
    blockers: Optional[str]
    discussion: Optional[str]
    last_update: Optional[str]
    raw_block: str


def _single_line_text(raw: Any, label: str, allow_empty: bool = False) -> Optional[str]:
    if not isinstance(raw, str):
        raise TrackWorkError("validation_error", f"coordination {label} must be a string", 2)
    if CONTROL.search(raw):
        raise TrackWorkError(
            "validation_error",
            f"coordination {label} must be single-line text without control characters",
            2,
        )
    value = one_line(raw)
    if not value and not allow_empty:
        raise TrackWorkError(
            "validation_error", f"coordination {label} must be non-empty", 2
        )
    return value or None


def _plan_additional_fields(raw: Dict[str, Any], fields: Dict[str, Any]) -> None:
    sources = None
    if "sources" in raw:
        sources = normalize_source_refs(raw["sources"])
        if not sources:
            raise TrackWorkError(
                "validation_error",
                "coordination sources must include at least one issue or PR reference",
                2,
            )
        fields["sources"] = sources
    for key in ("decisions", "blockers"):
        if key in raw:
            fields[key] = _single_line_text(raw[key], key, allow_empty=True)
    if "discussion" in raw:
        discussion = raw["discussion"]
        if discussion in (None, ""):
            fields["discussion"] = None
        else:
            fields["discussion"] = one_line(
                validate_discussion(_single_line_text(discussion, "discussion"))
            )


def _validate_title(title: str) -> None:
    validate_issue_publication(False, [("Coordination title", title)])


def parse_coordination_plan(raw: Any) -> Optional[CoordinationSpec]:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise TrackWorkError("invalid_plan", "coordination plan entry must be an object", 2)
    unknown = sorted(set(raw) - COORDINATION_PLAN_KEYS)
    if unknown:
        raise TrackWorkError(
            "invalid_plan",
            f"Unknown coordination plan key(s): {', '.join(unknown)}",
            2,
        )
    initiative = (
        validate_coordination_id(raw["initiative"]) if "initiative" in raw else None
    )
    issue = parse_ref(raw["issue"]) if "issue" in raw else None
    if initiative is None and issue is None:
        raise TrackWorkError(
            "invalid_plan",
            "coordination requires an initiative identifier or coordination issue reference",
            2,
        )
    title = _single_line_text(raw["title"], "title") if "title" in raw else None
    if title is not None:
        _validate_title(title)
    fields: Dict[str, Any] = {
        key: _single_line_text(raw[key], key)
        for key in ("status", "next_action", "waiting_on") if key in raw
    }
    _plan_additional_fields(raw, fields)
    return CoordinationSpec(initiative, issue, title, fields)


def _parse_fields(inner: str) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    for line in inner.splitlines():
        match = COORDINATION_LINE.match(line.strip())
        if match:
            fields[match.group(1)] = match.group(2).strip()
    return fields


def _optional_value(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = one_line(value)
    if cleaned.lower() in ("", "not recorded", "none recorded"):
        return None
    return cleaned


def parse_coordination(body: str) -> Optional[CoordinationSection]:
    start_count = body.count(COORDINATION_START)
    end_count = body.count(COORDINATION_END)
    if start_count == 0 and end_count == 0:
        return None
    if start_count != 1 or end_count != 1:
        raise TrackWorkError(
            "coordination_malformed", "Coordination markers are malformed", 2
        )
    start = body.find(COORDINATION_START)
    end = body.find(COORDINATION_END)
    if end < start:
        raise TrackWorkError(
            "coordination_malformed", "Coordination marker order is invalid", 2
        )
    end_index = end + len(COORDINATION_END)
    inner = body[start + len(COORDINATION_START):end]
    raw_fields = _parse_fields(inner)
    initiative = raw_fields.get("Initiative ID", "")
    if not initiative or not COORDINATION_ID.fullmatch(initiative):
        raise TrackWorkError(
            "coordination_malformed", "Coordination section lacks a valid initiative identifier", 2
        )
    sources_text = raw_fields.get("Source issues and PRs", "")
    sources: List[str] = []
    if _optional_value(sources_text) is not None:
        sources = [item.strip() for item in sources_text.split(",") if item.strip()]
        try:
            sources = normalize_source_refs(sources)
        except TrackWorkError:
            raise TrackWorkError(
                "coordination_malformed",
                "Coordination source references are malformed", 2,
            ) from None
    return CoordinationSection(
        initiative=initiative,
        status=_optional_value(raw_fields.get("Status")),
        next_action=_optional_value(raw_fields.get("Next action")),
        waiting_on=_optional_value(raw_fields.get("Waiting on")),
        sources=sources,
        decisions=_optional_value(raw_fields.get("Decisions")),
        blockers=_optional_value(raw_fields.get("Blockers")),
        discussion=_optional_value(raw_fields.get("Discussion")),
        last_update=_optional_value(raw_fields.get("Last meaningful update")),
        raw_block=body[start:end_index],
    )


def _format_time(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def render_coordination(initiative: str, values: Dict[str, Any],
                        last_update: str) -> str:
    sources = values.get("sources") or []
    lines = [
        COORDINATION_START,
        COORDINATION_HEADING,
        "",
        f"- **Initiative ID:** {initiative}",
        f"- **Status:** {one_line(values.get('status') or '') or 'Not recorded'}",
        f"- **Next action:** {one_line(values.get('next_action') or '') or 'Not recorded'}",
        f"- **Waiting on:** {one_line(values.get('waiting_on') or '') or 'Not recorded'}",
        f"- **Source issues and PRs:** {one_line(', '.join(sources)) or 'None recorded'}",
        f"- **Decisions:** {one_line(values.get('decisions') or '') or 'None recorded'}",
        f"- **Blockers:** {one_line(values.get('blockers') or '') or 'None recorded'}",
        f"- **Discussion:** {one_line(values.get('discussion') or '') or 'Not recorded'}",
        f"- **Last meaningful update:** {one_line(last_update)}",
        COORDINATION_END,
    ]
    return "\n".join(lines)


def _append_body(body: str, block: str) -> str:
    if not body:
        new_body = block + "\n"
    else:
        if body.endswith("\n\n"):
            separator = ""
        elif body.endswith("\n"):
            separator = "\n"
        else:
            separator = "\n\n"
        new_body = body + separator + block + "\n"
    if len(new_body.encode("utf-8")) > MAX_ISSUE_BODY:
        raise TrackWorkError(
            "issue_body_too_large", "Coordination issue body exceeds GitHub size limit", 2
        )
    return new_body


def _upsert_body(body: str, block: str, existing: Optional[CoordinationSection]) -> str:
    if existing is None:
        return _append_body(body, block)
    start = body.find(COORDINATION_START)
    end = body.find(COORDINATION_END) + len(COORDINATION_END)
    new_body = body[:start] + block + body[end:]
    if len(new_body.encode("utf-8")) > MAX_ISSUE_BODY:
        raise TrackWorkError(
            "issue_body_too_large", "Coordination issue body exceeds GitHub size limit", 2
        )
    return new_body


def _existing_values(section: Optional[CoordinationSection]) -> Dict[str, Any]:
    if section is None:
        values = dict.fromkeys(COORDINATION_FIELDS)
        values["sources"] = []
        return values
    return {
        "status": section.status,
        "next_action": section.next_action,
        "waiting_on": section.waiting_on,
        "sources": list(section.sources),
        "decisions": section.decisions,
        "blockers": section.blockers,
        "discussion": section.discussion,
    }


def _same_value(key: str, left: Any, right: Any) -> bool:
    if key == "sources":
        return list(left or []) == list(right or [])
    return one_line(left or "") == one_line(right or "")


def _desired_values(existing: Optional[CoordinationSection],
                    spec: CoordinationSpec, creating: bool) -> Tuple[Dict[str, Any], List[str]]:
    current = _existing_values(existing)
    desired = dict(current)
    for key, value in spec.fields.items():
        desired[key] = value
    for key in ("status", "next_action", "waiting_on"):
        if not desired.get(key):
            raise TrackWorkError(
                "validation_error",
                f"coordination {key} is required when creating or adopting an issue",
                2,
            )
    if not desired.get("sources"):
        raise TrackWorkError(
            "validation_error",
            "coordination sources are required when creating or adopting an issue",
            2,
        )
    if existing is None and not creating and not spec.fields:
        raise TrackWorkError(
            "validation_error", "Provide coordination fields to update the adoption target", 2
        )
    changed = [
        key for key in COORDINATION_FIELDS
        if not _same_value(key, current.get(key), desired.get(key))
    ]
    if existing is None:
        changed = list(COORDINATION_FIELDS)
    return desired, changed


def _validate_privacy(initiative: str, values: Dict[str, Any]) -> None:
    fields = [
        ("Initiative ID", initiative),
        ("Status", str(values.get("status") or "")),
        ("Next action", str(values.get("next_action") or "")),
        ("Waiting on", str(values.get("waiting_on") or "")),
        ("Source issues and PRs", ", ".join(values.get("sources") or [])),
        ("Decisions", str(values.get("decisions") or "")),
        ("Blockers", str(values.get("blockers") or "")),
        ("Discussion", str(values.get("discussion") or "")),
    ]
    validate_issue_publication(False, fields)


def _repository_private(info: Dict[str, Any]) -> bool:
    if "isPrivate" in info:
        return info.get("isPrivate") is True
    if "private" in info:
        return info.get("private") is True
    return False


def _repository_can_write(info: Dict[str, Any]) -> bool:
    if "viewerCanUpdate" in info:
        return info.get("viewerCanUpdate") is True
    if "viewer_can_update" in info:
        return info.get("viewer_can_update") is True
    permission = str(info.get("viewerPermission") or "").upper()
    return permission in ("ADMIN", "MAINTAIN", "WRITE")


def _repository_id(info: Any) -> str:
    if not isinstance(info, dict):
        raise TrackWorkError("malformed_response", "Repository response is malformed", 4)
    repo_id = info.get("id")
    if not isinstance(repo_id, str) or not repo_id.strip():
        raise TrackWorkError(
            "validation_error",
            "Coordination repository identity is missing",
            2,
        )
    return repo_id


def _validate_repository_info(info: Any, repository: str,
                              require_write: bool,
                              expected_id: Optional[str] = None) -> Dict[str, Any]:
    repo_id = _repository_id(info)
    if info.get("nameWithOwner") != repository:
        raise TrackWorkError(
            "validation_error",
            "Coordination repository identity could not be verified",
            2,
        )
    if expected_id is not None and repo_id != expected_id:
        raise TrackWorkError(
            "validation_error",
            "Coordination repository identity changed",
            2,
        )
    if not _repository_private(info):
        raise TrackWorkError(
            "privacy_violation",
            "Coordination repository must be verified private before any operation",
            2,
        )
    if require_write and not _repository_can_write(info):
        raise TrackWorkError(
            "permission_denied",
            "Authenticated user cannot write to the configured coordination repository",
            3,
        )
    return info


def _repository_context(client: Any, repository: str, dry_run: bool,
                        expected_id: Optional[str] = None) -> Dict[str, Any]:
    if not hasattr(client, "get_repository"):
        raise TrackWorkError(
            "coordination_unavailable",
            "GitHub client does not support coordination repository access", 4,
        )
    info = client.get_repository(repository)
    return _validate_repository_info(
        info, repository, not dry_run, expected_id=expected_id
    )


def _revalidate_for_mutation(client: Any, repository: str,
                             repository_id: str) -> RepositoryGuard:
    _repository_context(
        client, repository, dry_run=False, expected_id=repository_id
    )
    return RepositoryGuard(repository, repository_id)


def _supports_keyword(function: Any, name: str) -> bool:
    try:
        return name in inspect.signature(function).parameters
    except (TypeError, ValueError):
        return False


def _call_guarded(function: Any, args: Tuple[Any, ...],
                  guard: RepositoryGuard, **kwargs: Any) -> Any:
    if _supports_keyword(function, "repository_guard"):
        kwargs["repository_guard"] = guard
    return function(*args, **kwargs)


def _validate_issue_repository(issue: IssueInfo, repository: str,
                               repository_id: str) -> None:
    if not issue.repo_private:
        raise TrackWorkError(
            "privacy_violation",
            PRIVATE_REPO_ERROR,
            2,
        )
    if (issue.repo != repository or not issue.repo_id
            or issue.repo_id != repository_id):
        raise TrackWorkError(
            "validation_error",
            "Coordination issue repository identity is missing or inconsistent",
            2,
        )


def _list_issues(client: Any, repository: str,
                 repository_id: str) -> List[IssueInfo]:
    lister = getattr(client, "list_repo_issues", None)
    if lister is None:
        raise TrackWorkError(
            "coordination_unavailable",
            "GitHub client cannot list coordination repository issues", 4,
        )
    kwargs: Dict[str, Any] = {}
    if _supports_keyword(lister, "expected_repository_id"):
        kwargs["expected_repository_id"] = repository_id
    issues = lister(repository, **kwargs)
    if not isinstance(issues, list):
        raise TrackWorkError("malformed_response", "Invalid coordination issue list", 4)
    for issue in issues:
        _validate_issue_repository(issue, repository, repository_id)
    return issues


def _find_duplicate(issues: List[IssueInfo], initiative: str,
                    exclude_ref: Optional[str] = None) -> List[IssueRef]:
    duplicates: List[IssueRef] = []
    for issue in issues:
        if issue.ref == exclude_ref:
            continue
        if COORDINATION_START not in issue.body and COORDINATION_END not in issue.body:
            continue
        section = parse_coordination(issue.body)
        if section is not None and section.initiative == initiative:
            duplicates.append(IssueRef(issue.repo, issue.number))
    return duplicates


def _raise_duplicates(refs: List[str], context: str,
                      exit_code: int = 2) -> None:
    unique = sorted(set(refs))
    raise TrackWorkError(
        "duplicate_coordination",
        f"{context}: {', '.join(unique)}. No coordination issue was selected, "
        "modified, closed or deleted; resolve the duplicate manually before retrying.",
        exit_code,
    )


def _explicit_initiative(spec: CoordinationSpec,
                         section: Optional[CoordinationSection]) -> str:
    if section is not None:
        if spec.initiative is not None and spec.initiative != section.initiative:
            raise TrackWorkError(
                "coordination_conflict",
                "Explicit coordination issue already belongs to a different initiative",
                2,
            )
        return section.initiative
    if spec.initiative is None:
        raise TrackWorkError(
            "validation_error",
            "Provide an initiative identifier when adopting an unmarked issue",
            2,
        )
    return spec.initiative


def _coordination_matches(
    issues: List[IssueInfo], initiative: str,
) -> List[Tuple[IssueInfo, CoordinationSection]]:
    matches: List[Tuple[IssueInfo, CoordinationSection]] = []
    for issue in issues:
        if COORDINATION_START not in issue.body and COORDINATION_END not in issue.body:
            continue
        section = parse_coordination(issue.body)
        if section is not None and section.initiative == initiative:
            matches.append((issue, section))
    return matches


def _validate_target_identity(issue: IssueInfo, ref: IssueRef,
                              repository: str, repository_id: str) -> None:
    _validate_issue_repository(issue, repository, repository_id)
    if (issue.ref != ref.key or issue.repo != repository
            or issue.number != ref.number or not issue.id):
        raise TrackWorkError(
            "coordination_conflict",
            "Coordination issue identity is missing or does not match the target",
            4,
        )


def _explicit_target(
    client: Any, spec: CoordinationSpec, repository: str,
    repository_id: str,
) -> Tuple[IssueInfo, Optional[CoordinationSection], str]:
    if spec.issue.repo != repository:
        raise TrackWorkError(
            "validation_error",
            "Coordination issue must belong to the configured coordination repository",
            2,
        )
    target = client.get_issue(spec.issue)
    _validate_target_identity(target, spec.issue, repository, repository_id)
    section = parse_coordination(target.body)
    initiative = _explicit_initiative(spec, section)
    duplicates = _find_duplicate(
        _list_issues(client, repository, repository_id), initiative,
        exclude_ref=target.ref,
    )
    if duplicates:
        refs = [target.ref] + [duplicate.key for duplicate in duplicates]
        _raise_duplicates(
            refs, "Multiple coordination issues claim the same initiative identifier"
        )
    return target, section, initiative


def _resolve_target(client: Any, spec: CoordinationSpec,
                    repository: str, repository_id: str,
                    ) -> Tuple[Optional[IssueInfo],
                               Optional[CoordinationSection], str]:
    if spec.issue is not None:
        return _explicit_target(client, spec, repository, repository_id)
    if spec.initiative is None:
        raise TrackWorkError(
            "validation_error", "Provide an initiative identifier for coordination updates", 2
        )
    matches = _coordination_matches(
        _list_issues(client, repository, repository_id), spec.initiative
    )
    if len(matches) > 1:
        _raise_duplicates(
            [issue.ref for issue, _ in matches],
            "Multiple coordination issues claim the same initiative identifier",
        )
    if matches:
        issue, section = matches[0]
        return issue, section, spec.initiative
    return None, None, spec.initiative


def _validate_snapshot(latest: IssueInfo, expected: IssueInfo,
                       repository: str, repository_id: str) -> None:
    _validate_issue_repository(latest, repository, repository_id)
    if (latest.ref != expected.ref or latest.repo != repository
            or latest.number != expected.number
            or latest.id != expected.id):
        raise TrackWorkError(
            "concurrent_edit",
            "Coordination issue identity changed after it was read; rerun safely",
            4,
        )
    parse_coordination(latest.body)
    if (latest.state != expected.state
            or latest.state_reason != expected.state_reason):
        raise TrackWorkError(
            "concurrent_edit",
            "Coordination issue state changed after it was read; rerun safely",
            4,
        )
    if latest.body != expected.body:
        raise TrackWorkError(
            "concurrent_edit",
            "Coordination issue body changed after it was read; rerun to preserve edits",
            4,
        )


def _refresh(client: Any, ref: IssueRef) -> Optional[IssueInfo]:
    try:
        return client.get_issue(ref)
    except TrackWorkError:
        return None


def _validate_refreshed_identity(issue: IssueInfo, expected: IssueInfo,
                                 repository: str, repository_id: str) -> None:
    _validate_issue_repository(issue, repository, repository_id)
    if (issue.ref != expected.ref or issue.repo != repository
            or issue.number != expected.number
            or (expected.id and issue.id != expected.id)):
        raise TrackWorkError(
            "read_back_mismatch",
            "Coordination issue identity read-back did not match the expected target",
            4,
        )


def _read_back_updated(client: Any, repository: str, repository_id: str,
                       target: IssueInfo, new_body: str) -> IssueInfo:
    refreshed = _refresh(client, IssueRef(target.repo, target.number))
    if refreshed is None:
        raise TrackWorkError(
            "read_back_failed",
            "Unable to read back the coordination issue after update",
            4,
        )
    _validate_refreshed_identity(refreshed, target, repository, repository_id)
    if refreshed.body != new_body:
        raise TrackWorkError(
            "read_back_mismatch",
            "Coordination issue read-back did not match the updated section",
            4,
        )
    return refreshed


def _recover_ambiguous_update(
    client: Any, repository: str, repository_id: str, target: IssueInfo,
    new_body: str, failure: TrackWorkError,
) -> IssueInfo:
    refreshed = _refresh(client, IssueRef(target.repo, target.number))
    if refreshed is None:
        raise failure
    _validate_refreshed_identity(refreshed, target, repository, repository_id)
    if refreshed.body == new_body:
        return refreshed
    if refreshed.body != target.body:
        raise TrackWorkError(
            "concurrent_edit",
            "Coordination issue body changed while confirming an ambiguous update",
            4,
        ) from None
    raise failure


def _update_existing_body(client: Any, repository: str, repository_id: str,
                          target: IssueInfo, new_body: str) -> IssueInfo:
    latest = client.get_issue(IssueRef(target.repo, target.number))
    _validate_snapshot(latest, target, repository, repository_id)
    guard = _revalidate_for_mutation(client, repository, repository_id)
    try:
        _call_guarded(client.update_issue_body, (latest.id, new_body), guard)
    except TrackWorkError as exc:
        if exc.kind not in RECOVERABLE_KINDS:
            raise
        return _recover_ambiguous_update(
            client, repository, repository_id, target, new_body, exc
        )
    return _read_back_updated(
        client, repository, repository_id, target, new_body
    )


def _recover_ambiguous_create(
    client: Any, repository: str, repository_id: str, initiative: str,
    body: str, failure: TrackWorkError,
) -> IssueInfo:
    matches = _coordination_matches(
        _list_issues(client, repository, repository_id), initiative
    )
    if len(matches) > 1:
        _raise_duplicates(
            [issue.ref for issue, _ in matches],
            "Ambiguous coordination issue creation produced duplicate issues",
            4,
        )
    if not matches:
        raise failure
    candidate = matches[0][0]
    if candidate.body != body:
        raise TrackWorkError(
            "coordination_conflict",
            "Ambiguous coordination issue creation found an existing issue with the "
            "same initiative but different content; no issue was selected, modified, "
            "closed or deleted",
            4,
        )
    return candidate


def _verify_created(client: Any, repository: str, repository_id: str,
                    created: IssueInfo, body: str) -> IssueInfo:
    _validate_issue_repository(created, repository, repository_id)
    if not created.id:
        raise TrackWorkError(
            "read_back_mismatch", "Created coordination issue identity is invalid", 4
        )
    ref = IssueRef(repository, created.number)
    verified = _refresh(client, ref)
    if verified is None:
        raise TrackWorkError(
            "read_back_failed", "Unable to read back the created coordination issue", 4
        )
    _validate_refreshed_identity(verified, created, repository, repository_id)
    if verified.body != body:
        raise TrackWorkError(
            "read_back_mismatch",
            "Created coordination issue read-back did not match the planned section",
            4,
        )
    return verified


def _assert_unique_before_create(client: Any, repository: str,
                                 repository_id: str, initiative: str) -> None:
    matches = _coordination_matches(
        _list_issues(client, repository, repository_id), initiative
    )
    if matches:
        _raise_duplicates(
            [issue.ref for issue, _ in matches],
            "Coordination initiative already has an issue before creation",
        )


def _verify_creation_uniqueness(client: Any, repository: str,
                                repository_id: str, initiative: str,
                                verified: IssueInfo) -> None:
    matches = _coordination_matches(
        _list_issues(client, repository, repository_id), initiative
    )
    if not matches:
        raise TrackWorkError(
            "read_back_failed",
            "Created coordination issue was not visible during uniqueness verification",
            4,
        )
    if len(matches) != 1 or matches[0][0].ref != verified.ref:
        _raise_duplicates(
            [verified.ref] + [issue.ref for issue, _ in matches],
            "Coordination creation did not produce a unique initiative issue",
            4,
        )
    if matches[0][0].body != verified.body:
        raise TrackWorkError(
            "read_back_mismatch",
            "Coordination issue changed during post-creation uniqueness verification",
            4,
        )


def _create_body(client: Any, repository: str, repository_id: str,
                 initiative: str, title: str, body: str) -> IssueInfo:
    create = getattr(client, "create_issue", None)
    if create is None:
        raise TrackWorkError(
            "coordination_unavailable",
            "GitHub client cannot create coordination issues", 4,
        )
    _assert_unique_before_create(client, repository, repository_id, initiative)
    guard = _revalidate_for_mutation(client, repository, repository_id)
    try:
        created = _call_guarded(create, (repository, title, body), guard)
    except TrackWorkError as exc:
        if exc.kind not in RECOVERABLE_KINDS:
            raise
        created = _recover_ambiguous_create(
            client, repository, repository_id, initiative, body, exc
        )
    verified = _verify_created(
        client, repository, repository_id, created, body
    )
    _verify_creation_uniqueness(
        client, repository, repository_id, initiative, verified
    )
    return verified


def _ensure_coordination_label(client: Any, repository: str,
                               repository_id: str, label: str) -> str:
    ensure = getattr(client, "ensure_label", None)
    if ensure is None:
        raise TrackWorkError(
            "coordination_unavailable",
            "GitHub client cannot manage coordination labels", 4,
        )
    guard = _revalidate_for_mutation(client, repository, repository_id)
    label_id = _call_guarded(ensure, (repository, label, True), guard)
    if label_id is None:
        raise TrackWorkError(
            "label_missing", "Coordination label could not be resolved", 4
        )
    return str(label_id)


def _validate_label_refresh(refreshed: Optional[IssueInfo], issue: IssueInfo,
                            repository: str, repository_id: str,
                            label: str) -> bool:
    if refreshed is None:
        return False
    _validate_issue_repository(refreshed, repository, repository_id)
    if (refreshed.ref != issue.ref or refreshed.repo != repository
            or refreshed.number != issue.number or not refreshed.id):
        raise TrackWorkError(
            "read_back_mismatch", "Coordination issue identity changed during label update", 4
        )
    return label in refreshed.labels


def _apply_label(client: Any, repository: str, repository_id: str,
                 issue: IssueInfo, label: str,
                 label_id: Optional[str]) -> str:
    if label in issue.labels:
        return "unchanged"
    label_id = label_id or _ensure_coordination_label(
        client, repository, repository_id, label
    )
    latest = client.get_issue(IssueRef(issue.repo, issue.number))
    _validate_snapshot(latest, issue, repository, repository_id)
    guard = _revalidate_for_mutation(client, repository, repository_id)
    try:
        _call_guarded(
            client.add_issue_labels, (latest.id, [label_id]), guard
        )
    except TrackWorkError as exc:
        if exc.kind in RECOVERABLE_KINDS:
            refreshed = _refresh(client, IssueRef(issue.repo, issue.number))
            if _validate_label_refresh(
                refreshed, issue, repository, repository_id, label
            ):
                return "added"
        raise
    refreshed = _refresh(client, IssueRef(issue.repo, issue.number))
    if not _validate_label_refresh(
        refreshed, issue, repository, repository_id, label
    ):
        raise TrackWorkError(
            "read_back_mismatch", "Coordination label read-back failed", 4
        )
    return "added"


def _outcome(repository: str, initiative: Optional[str], issue: Optional[IssueInfo],
             action: str, changed: List[str], label_action: str,
             errors: List[Dict[str, str]], dry_run: bool) -> Dict[str, Any]:
    if errors:
        sync_status = "partial" if action in ("created", "updated", "adopted") else "failed"
    elif dry_run:
        sync_status = "planned" if action.startswith("would_") else "unchanged"
    elif action in ("created", "updated", "adopted"):
        sync_status = "synced"
    else:
        sync_status = "unchanged"
    result: Dict[str, Any] = {
        "enabled": True,
        "action": action,
        "sync_status": sync_status,
        "initiative": initiative,
        "repository": repository,
        "issue": issue.ref if issue is not None else None,
        "url": issue.url if issue is not None else None,
        "changed_fields": list(changed),
        "label": label_action,
        "errors": errors,
    }
    return result


def coordination_error_outcome(exc: TrackWorkError, repository: Optional[str],
                               spec: Optional[CoordinationSpec] = None,
                               issue: Optional[IssueRef] = None) -> Dict[str, Any]:
    return {
        "enabled": True,
        "action": "failed",
        "sync_status": "failed",
        "initiative": spec.initiative if spec else None,
        "repository": repository,
        "issue": issue.key if issue else None,
        "url": None,
        "changed_fields": [],
        "label": "skipped",
        "errors": [{
            "stage": "coordination", "kind": exc.kind,
            "message": safe_text(exc.message),
        }],
    }


def _plan_coordination_body(
    target: Optional[IssueInfo], section: Optional[CoordinationSection],
    desired: Dict[str, Any], initiative: str, changed: List[str],
    moment: datetime,
) -> str:
    if section is not None and not changed:
        return target.body
    timestamp = (
        section.last_update if section is not None and section.last_update
        else _format_time(moment)
    )
    if section is not None and section.last_update and changed:
        timestamp = _format_time(moment)
    block = render_coordination(initiative, desired, timestamp)
    body = target.body if target is not None else ""
    return _upsert_body(body, block, section)


def _planned_action(target: Optional[IssueInfo],
                    section: Optional[CoordinationSection],
                    changed: List[str], label_needed: bool) -> str:
    if target is None:
        return "would_create"
    if section is None:
        return "would_adopt"
    if changed or label_needed:
        return "would_update"
    return "unchanged"


def _apply_coordination_label(
    client: Any, repository: str, repository_id: str, issue: IssueInfo,
    label: Optional[str], label_id: Optional[str],
    errors: List[Dict[str, str]],
) -> str:
    if not label:
        return "unchanged"
    try:
        return _apply_label(
            client, repository, repository_id, issue, label, label_id
        )
    except TrackWorkError as exc:
        errors.append({
            "stage": "coordination_label", "kind": exc.kind,
            "message": safe_text(exc.message),
        })
        return "failed"


def _apply_new_coordination(
    client: Any, repository: str, repository_id: str,
    spec: CoordinationSpec, initiative: str, label: Optional[str],
    label_id: Optional[str], new_body: str, changed: List[str],
) -> Dict[str, Any]:
    title = spec.title or f"Coordination: {initiative}"
    _validate_title(title)
    created = _create_body(
        client, repository, repository_id, initiative, title, new_body
    )
    errors: List[Dict[str, str]] = []
    label_action = _apply_coordination_label(
        client, repository, repository_id, created, label, label_id, errors
    )
    return _outcome(
        repository, initiative, created, "created", changed, label_action,
        errors, False,
    )


def _apply_existing_coordination(
    client: Any, repository: str, repository_id: str, target: IssueInfo,
    initiative: str, section: Optional[CoordinationSection],
    label: Optional[str], label_id: Optional[str], new_body: str,
    changed: List[str],
) -> Dict[str, Any]:
    errors: List[Dict[str, str]] = []
    updated = target
    action = "unchanged"
    if section is None or changed:
        updated = _update_existing_body(
            client, repository, repository_id, target, new_body
        )
        action = "adopted" if section is None else "updated"
    label_action = "unchanged"
    if label and label not in updated.labels:
        label_action = _apply_coordination_label(
            client, repository, repository_id, updated, label, label_id, errors
        )
        if label_action == "added" and action == "unchanged":
            action = "updated"
    if errors and action == "unchanged":
        action = "failed"
    return _outcome(
        repository, initiative, updated, action, changed, label_action,
        errors, False,
    )


def coordinate(client: Any, config: Config, spec: CoordinationSpec,
               dry_run: bool = False, now: Optional[datetime] = None) -> Dict[str, Any]:
    repository = config.coordination_repository
    if not repository:
        raise TrackWorkError(
            "coordination_not_configured",
            "No coordination repository is configured; configure coordination.repository "
            "in a trusted user or repository config file or pass --coordination-repository",
            2,
        )
    moment = now or datetime.now(timezone.utc)
    info = _repository_context(client, repository, dry_run)
    repository_id = _repository_id(info)
    target, section, initiative = _resolve_target(
        client, spec, repository, repository_id
    )
    if target is not None and target.closed:
        raise TrackWorkError(
            "coordination_issue_closed",
            "Target coordination issue is closed; reopen or select another issue",
            2,
        )
    title = spec.title or f"Coordination: {initiative}"
    _validate_title(title)
    desired, changed = _desired_values(section, spec, target is None)
    _validate_privacy(initiative, desired)
    new_body = _plan_coordination_body(
        target, section, desired, initiative, changed, moment
    )
    label = config.coordination_label
    label_needed = bool(label and (target is None or label not in target.labels))
    if dry_run:
        action = _planned_action(target, section, changed, label_needed)
        label_action = "would_add" if label_needed else "unchanged"
        return _outcome(repository, initiative, target, action, changed,
                        label_action, [], True)
    label_id = (
        _ensure_coordination_label(
            client, repository, repository_id, label
        )
        if label_needed else None
    )
    if target is None:
        return _apply_new_coordination(
            client, repository, repository_id, spec, initiative, label,
            label_id, new_body, changed,
        )
    return _apply_existing_coordination(
        client, repository, repository_id, target, initiative, section,
        label, label_id, new_body, changed,
    )
