# Configuration and project contract

## Project configuration

Provide the target project through these layers, highest precedence first:

1. Explicit CLI flags (for example `--project-url URL`, `--project TITLE`,
   `--project-number N`, `--owner LOGIN`, field-mapping flags, lifecycle flags,
   option flags and archive flags; see below).
2. Environment variables (`TRACK_WORK_*`; see below).
3. Repository config at `.github/track-work.json` in the current directory or
   an ancestor up to the Git repository root.
4. Global user config at `$XDG_CONFIG_HOME/track-work/config.json`, falling
   back to `~/.config/track-work/config.json`.
5. Generic defaults documented in this reference.

`--config PATH` replaces file discovery with that explicit trusted file;
environment and CLI values still override it. A selector in a higher layer
replaces lower-layer selectors, while `fields`, `lifecycle` and `archive`
objects merge per key across layers. Conflicting selectors within one layer
fail closed.

### Versioned schema

Configuration files use `version: 1` and strict validation:

```json
{
  "version": 1,
  "project_url": "https://github.com/orgs/ORG/projects/N",
  "tracking_label": "work-tracked",
  "fields": {
    "status": "Status",
    "priority": "Priority",
    "next_action": "Next action",
    "waiting_on": "Waiting on",
    "discussion": "Discussion"
  },
  "lifecycle": {
    "done_status": "Done",
    "backlog_status": "Backlog"
  },
  "status_options": [],
  "priority_options": [],
  "waiting_on_options": [],
  "archive": {
    "enabled": true,
    "days": 14
  },
  "coordination": {
    "repository": "OWNER/PRIVATE-COORDINATION-REPO",
    "label": "coordination"
  }
}
```

- Provide exactly one selector: `project_url`
  (`https://github.com/users/OWNER/projects/N` or the `orgs` equivalent),
  `project_number` with `owner`, or `project` title with `owner`. Both
  personal user projects and organization-owned projects are supported.
- `tracking_label` defaults to `work-tracked`. It is created only when missing
  and authorized, and only applied when absent from the issue.
- `fields` maps logical keys (`status`, `priority`, `next_action`,
  `waiting_on`, `discussion`) to project field names. Defaults are the names in
  the example; custom names such as `Workflow`, `Impact`, `Next step`,
  `Responsible` or `Notes` are supported. Mappings must be unique.
- `lifecycle.done_status` and `lifecycle.backlog_status` name the project
  single-select options used for completion and reopen/restore handling.
  They default to `Done` and `Backlog` and must be distinct.
- `status_options`, `priority_options` and `waiting_on_options` optionally
  restrict accepted values in addition to project-discovered options. Empty
  lists mean discover from the configured project (or accept any non-empty
  value in issue-only mode). When `status_options` is set it must include the
  configured lifecycle statuses.
- `archive.enabled` and `archive.days` configure maintenance archiving. Defaults
  are enabled with a 14-day completed-item window.
- `coordination` is optional and disabled when omitted. `coordination.repository`
  accepts a personal or organization `OWNER/REPO` and must be verified private
  at runtime before any coordination operation. `coordination.label` is an
  optional valid label name applied to coordination issues; it is not used as
  the identity mechanism. Never put private repository identifiers,
  discussion links or personal coordination configuration in a public
  repository. Coordination does not require any project field mapping, label
  vocabulary or workflow assumption.
- Unknown keys, invalid types, duplicate mappings/options, credential-like
  configuration keys, and malformed URLs fail closed.

Legacy unversioned files containing only `owner`, `project`,
`project_number`, `project_url` and/or `tracking_label` remain accepted for
backward compatibility and are normalized to the version 1 defaults. Existing
version 1 files without `coordination` keep their previous behavior and make
no coordination API calls. Legacy files do not accept the new coordination
key; add `version: 1` when opting in.

### Environment and CLI overrides

Environment variables:

- Selectors and label: `TRACK_WORK_OWNER`, `TRACK_WORK_PROJECT`,
  `TRACK_WORK_PROJECT_NUMBER`, `TRACK_WORK_PROJECT_URL`,
  `TRACK_WORK_TRACKING_LABEL`.
- Field mappings: `TRACK_WORK_STATUS_FIELD`, `TRACK_WORK_PRIORITY_FIELD`,
  `TRACK_WORK_NEXT_ACTION_FIELD`, `TRACK_WORK_WAITING_ON_FIELD`,
  `TRACK_WORK_DISCUSSION_FIELD`.
- Lifecycle: `TRACK_WORK_DONE_STATUS`, `TRACK_WORK_BACKLOG_STATUS`.
- Option lists (comma-separated): `TRACK_WORK_STATUS_OPTIONS`,
  `TRACK_WORK_PRIORITY_OPTIONS`, `TRACK_WORK_WAITING_ON_OPTIONS`.
- Archive: `TRACK_WORK_ARCHIVE_DAYS`, `TRACK_WORK_ARCHIVE_ENABLED`.
- Optional coordination: `TRACK_WORK_COORDINATION_REPOSITORY`,
  `TRACK_WORK_COORDINATION_LABEL`.
- Non-interactive mode: `TRACK_WORK_NON_INTERACTIVE`.

Corresponding CLI flags are available on commands (`--status-field`,
`--priority-field`, `--next-action-field`, `--waiting-on-field`,
`--discussion-field`, `--done-status`, `--backlog-status`, repeatable
`--status-option`/`--priority-option`/`--waiting-on-option`, `--archive-days`,
`--archive`/`--no-archive`, `--coordination-repository`,
`--coordination-label`, `--non-interactive`). The `coordination` object merges
per key across layers like `fields`, `lifecycle` and `archive`, so a global
user config can hold the private repository while a repository or environment
layer overrides only the optional label or individually opts in with explicit
flags. Ordinary `update`, `reconcile`, `maintain` and `discover` runs never
call coordination APIs unless coordination is explicitly requested or included
in the reconcile plan.

Config and plan paths must resolve inside trusted roots: the working
directory, the Git repository root if present, or the user config directory.
Symlinks and paths escaping those roots fail with `path_not_allowed`.

## First-use setup

When project configuration is missing, use the setup flow:

```sh
python3 <skill-dir>/scripts/track_work.py setup
```

Setup uses authenticated GitHub access to discover accessible personal and
organization projects and their fields. It asks only for choices that cannot
be inferred safely (project selection, missing/ambiguous field mappings or
lifecycle options), offers to save the selected version 1 configuration to the
global user config path, and never creates projects, changes fields/options,
or expands permissions. Optional coordination is never required or guessed:
setup preserves an explicitly provided or already configured coordination
setting in the saved configuration, and existing files without it remain
unchanged in behavior. Configure the private coordination repository through
global user config, environment variables or explicit flags when needed; never
ask for or persist private references in a public repository config.

Non-interactive setup requires explicit configuration and never guesses:

```sh
python3 <skill-dir>/scripts/track_work.py setup --project-url ... --non-interactive --save
python3 <skill-dir>/scripts/track_work.py setup --non-interactive  # actionable error listing accessible projects
```

`--force` allows replacing an existing user config non-interactively; symlink
targets are rejected. Regular commands fail with `configuration_missing` and
list accessible projects instead of silently selecting or mutating anything.
All companion skills delegate configuration discovery and validation here.

### Reproducing personal configuration on other machines

Personal or private project and coordination preferences belong in the user
config outside the repository, for example
`$XDG_CONFIG_HOME/track-work/config.json`. Run setup interactively on each
machine (optionally choosing save), or place a version 1 file there
out-of-band with restrictive permissions. Never commit credentials, private
project mappings, personal names, private coordination repository identifiers,
discussion links or user configuration to a public repository; only
non-sensitive defaults and placeholder examples belong in version-controlled
files. See [coordination.md](coordination.md) for the coordination contract,
privacy boundaries, reconciliation and failure recovery.

## Required project fields

The project must define the fields mapped by `fields` with these logical types:

| Logical key | Type | Notes |
| --- | --- | --- |
| `status` | Single select | Must include the configured done and backlog lifecycle options |
| `priority` | Single select | Options discovered from the project or configured |
| `next_action` | Text | Concise next step |
| `waiting_on` | Single select | Options identify the responsible party and are discovered/configured |
| `discussion` | Text | Project-only conversation URL; never published to issues |

The script reads options from the project and validates supplied values against
discovered and configured options; it never creates or renames project fields,
options or views. Tracked issues also receive the configured tracking label and
one managed handover section as described in
[issue-handover.md](issue-handover.md).

## Issue references and plan format

Issue references accept `OWNER/REPO#123`,
`https://github.com/OWNER/REPO/issues/123`, or `123` with `--repo OWNER/REPO`.
Pull requests, malformed repos and zero issue numbers are rejected.

`reconcile --input FILE` accepts a JSON object with an `items` array. Each item
requires an issue reference and may include only supplied fields:

```json
{
  "items": [
    {
      "issue": "OWNER/REPO#123",
      "status": "STATUS_VALUE",
      "priority": "PRIORITY_VALUE",
      "waiting_on": "RESPONSIBLE_PARTY",
      "next_action": "Implement and validate the scoped change",
      "related": ["#120", "OWNER/OTHER#456"],
      "blockers": "None recorded"
    }
  ]
}
```

Use values discovered from the configured project or listed in
`status_options`/`priority_options`/`waiting_on_options`. Use `issue` or
`repo` + `number`, not both. Optional `related` is a list of GitHub issue/PR
references or URLs; `blockers` is text (empty clears it). Unknown keys,
duplicate issue entries, invalid option names, unsafe discussion URLs,
credential-like values and public-issue private links fail validation before
mutations. Omitted fields and sections are preserved.

State rules use the configured lifecycle statuses:

- Open issues cannot be assigned the configured done status.
- Closed-completed issues require the configured done status.
- Closed-not-planned issues cannot be assigned the configured done status.
- `--issue-only` on `update`/`reconcile` skips project discovery and updates
  only issue labels/handover metadata when explicitly authorized.

## Field-level reconciliation and conflicts

When a plan omits a shared field (`status`, `next_action`, `waiting_on`),
reconciliation resolves the mapped project field and issue handover
deterministically:

1. An explicit validated plan value wins for both stores.
2. Matching project and handover values require no write.
3. If only one store has a value, that value is promoted to the other where
   ownership is unambiguous; nothing is cleared.
4. If both stores contain different values, fail closed before writes with
   `reconciliation_conflict`. Aggregate handover `Last meaningful update` or
   project-item timestamps are not authoritative field-level evidence. The
   error reports the conflicting values and explicit resolution options (CLI
   `--status`/`--waiting-on`/`--next-action` or corresponding reconcile plan
   keys); rerun with explicit value(s) to update both stores, or make the
   records agree first.

`priority` and `discussion` remain project-only and are preserved when
unspecified. `Related issues and PRs` and `Outstanding findings or blockers`
remain issue-only. Dry-run and unchanged reconciliation perform no writes.
After a partial project or issue failure, re-running the same command or an
explicit plan recovers the missing side without duplicates or conflict when
the remaining values are unambiguous.

## Output and exit codes

All commands print JSON. Successful output includes `ok: true`, project
identity, configuration sources for discovery, active field mappings,
lifecycle statuses, option configuration, archive policy, structured per-item
results, summaries and any warnings. Results expose `project` actions,
`issue_metadata` label/handover actions, `sync_status` (`synced`, `unchanged`,
`planned`, `partial`, `failed`), changed fields and sanitized `errors`.
Dry-run actions use `would_*` prefixes. Failures print
`{"ok": false, "error": {"kind": "...", "message": "..."}}` to stderr without
raw command output or credentials.

| Code | Meaning |
| --- | --- |
| `0` | Completed, planned (dry-run) or unchanged |
| `2` | Invalid config/plan/input, missing project/field/issue, unsafe path or privacy violation |
| `3` | GitHub CLI unavailable/unauthenticated or permission denied |
| `4` | API failure, timeout, malformed response or partial synchronization errors |

Apply operations are idempotent. Per-item project and issue stages attempt
independently; ambiguous write failures are checked by read-back before
failing. After partial errors inspect structured results and re-run the same
command; retries safely complete remaining work without duplicates.

## Permissions and limits

Reading projects requires an authenticated GitHub CLI token with
`read:project`; project updates require `project`; issue label/body updates
require repository issue write permission. Setup only reads project metadata
and writes a local user config when authorized; it never creates or modifies
projects, fields, options or permissions. If project updates are unavailable,
retry with explicit `--issue-only` authorization. The skill uses supported
GitHub CLI/GraphQL APIs and does not require extra workflows, paid services or
repository-specific scripts.
