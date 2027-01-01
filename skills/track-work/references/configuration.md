# Configuration and project contract

## Project configuration

Provide the target project through one of these layers (highest precedence
first):

1. CLI flags: `--project-url URL` or `--project TITLE` or `--project-number N`,
   plus `--owner LOGIN` (or `@me`) when required, and optional
   `--tracking-label NAME`.
2. Environment variables: `TRACK_WORK_PROJECT_URL`,
   `TRACK_WORK_PROJECT`, `TRACK_WORK_PROJECT_NUMBER`, `TRACK_WORK_OWNER`,
   `TRACK_WORK_TRACKING_LABEL`.
3. Repository config at `.github/track-work.json` in the current directory or
   an ancestor up to the Git repository root.
4. User config at `$XDG_CONFIG_HOME/track-work/config.json` (falling back to
   `~/.config/track-work/config.json`).

`--config PATH` replaces file discovery with that explicit trusted file.
Environment and CLI values still override it. A selector in a higher layer
replaces lower-layer selectors; conflicting selectors within one layer fail
closed.

Schema (exactly one selector and an owner unless the URL supplies it):

```json
{
  "owner": "OWNER",
  "project": "PROJECT_TITLE",
  "tracking_label": "development-hq"
}
```

Use `project_number` (positive integer) or `project_url`
(`https://github.com/users/OWNER/projects/N` or the `orgs` equivalent) instead
of `project`. Unknown keys, invalid types and malformed URLs fail closed.

Config and plan paths must resolve inside trusted roots: the working
directory, the Git repository root if present, or the user config directory.
Symlinks and paths escaping those roots fail with `path_not_allowed`.

## Required project fields

The project must define these fields before project updates or maintenance:

| Field | Type | Notes |
| --- | --- | --- |
| `Status` | Single select | Must include `Backlog` for reopen restoration and `Done` for maintenance |
| `Priority` | Single select | Options discovered from the project |
| `Next action` | Text | Concise next step |
| `Waiting on` | Single select | Options identify the responsible party |
| `Discussion` | Text | Project-only conversation URL; never published to issues |

The script reads options from the project and validates supplied values
against them; it never creates or renames project fields, options or views.
Tracked issues also receive the configured tracking label and one managed
handover section as described in [issue-handover.md](issue-handover.md).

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
      "status": "In progress",
      "priority": "P1",
      "waiting_on": "Agent",
      "next_action": "Implement and validate the scoped change",
      "related": ["#120", "OWNER/OTHER#456"],
      "blockers": "None recorded"
    }
  ]
}
```

Use `issue` or `repo` + `number`, not both. Optional `related` is a list of
GitHub issue/PR references or URLs; `blockers` is text (empty clears it).
Unknown keys, duplicate issue entries, invalid option names, unsafe discussion
URLs, credential-like values and public-issue private links fail validation
before mutations. Omitted fields and sections are preserved.

State rules:

- Open issues cannot be assigned Done.
- Closed-completed issues require Done when status is resolved or supplied.
- Closed-not-planned issues cannot be assigned Done.
- `--issue-only` on `update`/`reconcile` skips project discovery and updates
  only issue labels/handover metadata when explicitly authorized.

## Field-level reconciliation and conflicts

When a plan omits a shared field (`Status`, `Next action`, `Waiting on`),
reconciliation resolves the project field and issue handover deterministically:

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

`Priority` and `Discussion` remain project-only and are preserved when
unspecified. `Related issues and PRs` and `Outstanding findings or blockers`
remain issue-only. Dry-run and unchanged reconciliation perform no writes.
After a partial project or issue failure, re-running the same command or an
explicit plan recovers the missing side without duplicates or conflict when
the remaining values are unambiguous.

## Output and exit codes

All commands print JSON. Successful output includes `ok: true`, project
identity, configuration sources for discovery, structured per-item results,
summaries and any warnings. Results expose `project` actions, `issue_metadata`
label/handover actions, `sync_status` (`synced`, `unchanged`, `planned`,
`partial`, `failed`), changed fields and sanitized `errors`. Dry-run actions
use `would_*` prefixes. Failures print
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
require repository issue write permission. If project updates are unavailable,
retry with explicit `--issue-only` authorization. The skill uses supported
GitHub CLI/GraphQL APIs and does not require extra workflows, paid services or
repository-specific scripts.
