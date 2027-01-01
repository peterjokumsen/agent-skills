#!/usr/bin/env python3
"""Command-line entry point for the track-work skill."""
import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from track_work_core import (
    Config, DEFAULT_ARCHIVE_DAYS, ItemSpec, REPO, TrackWorkError, load_plan_file,
    normalize_related, parse_ref, resolve_config, safe_text, trusted_roots,
    validate_discussion,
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
                        help="Issue tracking label (default: development-hq)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Track GitHub issues in a configured GitHub Project")
    sub = parser.add_subparsers(dest="command", required=True)
    discover = sub.add_parser("discover", help="Discover and inspect the configured project")
    _add_common(discover)
    update = sub.add_parser("update", help="Register issues and update fields/handover metadata")
    _add_common(update)
    _add_update_options(update)
    reconcile_cmd = sub.add_parser("reconcile", help="Reconcile a JSON plan of issue updates")
    _add_common(reconcile_cmd)
    reconcile_cmd.add_argument("--input", required=True, help="Plan JSON path or - for stdin")
    reconcile_cmd.add_argument("--dry-run", action="store_true")
    reconcile_cmd.add_argument("--issue-only", action="store_true", dest="issue_only")
    maintain_cmd = sub.add_parser("maintain", help="Maintain project lifecycle and reopened items")
    _add_common(maintain_cmd)
    maintain_cmd.add_argument("--archive-days", type=int, default=DEFAULT_ARCHIVE_DAYS,
                              dest="archive_days")
    maintain_cmd.add_argument("--dry-run", action="store_true")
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
                   env: Dict[str, str]) -> Optional[List[ItemSpec]]:
    if args.command == "update":
        return _cli_specs(args)
    if args.command == "reconcile":
        return load_plan_file(args.input, trusted_roots(cwd, env), cwd)
    return None


def run(
    argv: Optional[List[str]] = None,
    client: Any = None,
    cwd: Optional[Path] = None,
    env: Optional[Dict[str, str]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "maintain" and args.archive_days < 0:
        raise TrackWorkError("validation_error", "archive-days must be non-negative", 2)
    active_env = dict(os.environ if env is None else env)
    active_cwd = Path.cwd() if cwd is None else Path(cwd)
    issue_only = bool(getattr(args, "issue_only", False))
    config = resolve_config(
        vars(args), cwd=active_cwd, env=active_env, require_project=not issue_only,
    )
    specs = _prepare_specs(args, active_cwd, active_env)
    active_client = client or GhClient()
    project = None if issue_only else _open_project(active_client, config)
    if args.command == "discover":
        return discover_project(project, config)
    if args.command in ("update", "reconcile"):
        return reconcile(active_client, config, specs or [], project,
                         args.dry_run, now=now)
    if args.command == "maintain":
        return maintain(active_client, config, project, args.dry_run,
                        args.archive_days, now=now)
    raise TrackWorkError("validation_error", "Unknown command", 2)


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
    return 0 if report.get("ok", True) else 4


if __name__ == "__main__":
    sys.exit(main())
