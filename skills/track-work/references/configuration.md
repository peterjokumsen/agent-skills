# Configuration and project contract

## Project configuration

Provide the target project through one of these layers (highest precedence
first):

1. CLI flags: `--project-url URL` or `--project TITLE` or `--project-number N`,
   plus `--owner LOGIN` (or `@me`) when required.
2. Environment variables: `TRACK_WORK_PROJECT_URL`,
   `TRACK_WORK_PROJECT`, `TRACK_WORK_PROJECT_NUMBER`,
   `TRACK_WORK_OWNER`.
3. Repository config at `.github/track-work.json` in the current directory or
   an ancestor.
4. User config at `$XDG_CONFIG_HOME/track-work/config.json` (falling back to
   `~/.config/track-work/config.json`).

`--config PATH` replaces file discovery with that explicit file. Environment
and CLI values still override it. A selector in a higher layer replaces the
selector from lower layers; conflicting selectors within one layer fail closed.

Schema (all keys optional except exactly one selector and an owner unless the
URL supplies it):

```json
{
  "owner": "OWNER",
  "project": "PROJECT_TITLE"
}
```

or `project_number` (positive integer) or
`project_url` (`https://github.com/users/OWNER/projects/N` or the `orgs`
equivalent). Unknown keys, invalid types and malformed URLs fail closed.

## Required project fields

The project must define these fields before `update` or `maintain` can apply
changes:

| Field | Type | Notes |
| --- | --- | --- |
| `Status` | Single select | Must include a `Done` option for maintenance |
| `Priority` | Single select | Options discovered from the project |
| `Next action` | Text | Concise next step |
| `Waiting on` | Single select | Options identify the responsible party |
| `Discussion` | Text | Non-empty values must contain a safe http(s) URL |

The script reads options from the project and validates supplied values
against them; it never creates or renames fields, options or views. Use
`discover` to inspect field IDs, options, views, workflows and missing fields.

## Issue references

- `OWNER/REPO#123`
- `https://github.com/OWNER/REPO/issues/123`
- `123` together with `--repo OWNER/REPO` (or `repo` in a plan item)

Pull request references, malformed repo names and zero issue numbers are
rejected.

## Reconciliation plan

`reconcile --input FILE` reads a JSON object with an `items` array. Each item
requires an issue reference and may include only supplied fields:

```json
{
  "items": [
    {
      "issue": "OWNER/REPO#123",
      "status": "In progress",
      "priority": "P1",
      "waiting_on": "Agent",
      "next_action": "Implement and validate the scoped change"
    },
    {
      "repo": "OWNER/OTHER",
      "number": 456,
      "status": "Review",
      "waiting_on": "Owner",
      "discussion": "https://github.com/OWNER/OTHER/issues/456"
    }
  ]
}
```

Use `issue` or `repo` + `number`, not both. Unknown keys, duplicate issue
entries, empty text, invalid option names and discussions without a safe URL
fail the whole plan before mutations. Omitted fields are left untouched.

Closed issues can only be assigned `Done`; open issues cannot be assigned
`Done`. This prevents marking unfinished work complete or contradicting issue
state.

## Output and exit codes

All commands print JSON. Successful output includes `ok: true`, the command,
project identity, configuration sources for discovery, results and summaries.
Dry-run results use `would_add`, `would_update`, `would_mark_done` and
`would_archive`; apply results use `added`, `updated`, `marked_done` and
`archived`. Failures print `{"ok": false, "error": {"kind": "...",
"message": "..."}}` to stderr without raw command output or credentials.

| Code | Meaning |
| --- | --- |
| `0` | Completed, planned (dry-run) or unchanged |
| `2` | Invalid config/plan/input, missing project/field/issue or option |
| `3` | GitHub CLI unavailable/unauthenticated or permission denied |
| `4` | API failure, timeout or malformed response |

Apply operations are idempotent; after a partial failure, inspect current
state and re-run the same command. Ambiguous add-item failures are re-checked
by identity before retrying.

## Permissions and limits

Reading projects requires an authenticated GitHub CLI token with
`read:project`; applying changes requires `project`. If `viewer_can_update` is
false, dry-runs still report the plan and apply fails with a permission error.
The skill uses only supported GitHub CLI/GraphQL APIs and does not require
extra workflows, paid services or repository-specific scripts.
