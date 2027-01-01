# Work tracking automation boundaries

## Native project automations

GitHub Projects provides built-in workflows such as marking items completed
when an issue closes and archiving items matching a filter. Those settings are
managed in the project's workflow UI; the public GraphQL API exposes workflow
enabled state but does not provide mutations to configure built-in workflow
triggers or filters. Do not attempt to simulate unsupported workflow mutations.

Recommended owner-managed configuration where the plan supports it:

- Disable the built-in `Item closed` workflow or otherwise prevent it from
  marking closed-not-planned/abandoned issues with the configured done status,
  since that trigger applies to every closure reason (not only completed
  work). Where the workflow remains enabled, agent-driven maintenance corrects
  any closed-not-planned item found in the done status, but prevention belongs
  in the project workflow UI.
- Disable automatic issue closure and PR-merge-driven status changes that
  would mark or close incomplete issues. A merged PR is not proof that issue
  acceptance criteria are satisfied.
- Configure auto-archive only for closed, completed items older than the
  desired window so incomplete work stays visible.
- Review built-in automation counts before enabling repository auto-add rules.
  Prefer explicit registration and maintenance updates over broad auto-add
  rules that consume limited workflow slots.

Because the public API does not expose built-in workflow trigger/filter
mutations for these settings, report any required change as manual project UI
work rather than attempting unsupported GraphQL mutations.

## Agent-driven maintenance

Run maintenance from the skill when native automation is unavailable,
insufficient or needs reconciliation:

```sh
python3 <skill-dir>/scripts/track_work.py maintain --dry-run
python3 <skill-dir>/scripts/track_work.py maintain
```

Archive behavior comes from the configured archive policy (`archive.enabled`
and `archive.days`, or `--archive-days` / `--archive` / `--no-archive`
overrides). Maintenance behavior uses the configured mapped fields and
lifecycle statuses:

- Closed-completed issues not in the configured done status are moved to it,
  and their marked handover is synchronized to that status including when the
  project field was already updated by native automation.
- Closed-completed issues in the configured done status (including those just
  moved there) are archived only when archive is enabled, their close time is
  at least the configured window old, and their handover synchronized without
  error.
- Closed-not-planned issues are reported as skipped, are not marked done, are
  not archived, and are corrected to a configured non-done status (and matching
  handover) if native automation marked them done.
- Open issues are never archived. Open issues (including reopened items found
  archived or marked done) are restored to the configured backlog/restore
  status; stale handover status is corrected even when the project field was
  already restored, and later maintenance reconciles other shared
  fields/markers.
- Archived completed items are still inspected so stale handovers and failed
  handover updates remain discoverable and retryable on subsequent runs.
- Issues are never closed, reopened, edited outside the managed handover
  section or otherwise mutated. The script changes mapped project fields/archive
  state and the marked issue handover section.
- Maintenance never updates, closes or mirrors optional coordination issues.
  Coordination lifecycle is explicit through `coordinate`; unavailable
  coordination never suppresses or hides source project/issue maintenance
  results.
- Re-running maintenance is idempotent; a second run performs no duplicate
  field updates, archive calls or unnecessary issue writes.

## Operating guidance

- Dry-run first when access, configuration or upcoming changes are uncertain.
- Keep project fields and issue handover metadata consistent through the same
  reconciliation implementation so ChatGPT and GitHub issue searches see the
  same status, next action, waiting party and blockers as the project.
- Do not introduce scheduled workflows or extra runner jobs solely for
  tracker maintenance when agent-driven runs or native project automation can
  cover the need.
- Report partial synchronization failures explicitly, including per-item
  errors. Retry safely; idempotent updates converge without duplicates.
- If GitHub CLI access is missing or write permission is denied, report the
  blocked updates and required authorization. Use explicit `--issue-only`
  authorization when project access is unavailable but issue updates are
  permitted. Reconcile later after access is restored; do not silently mark
  operations successful.
