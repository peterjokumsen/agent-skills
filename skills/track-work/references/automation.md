# Work tracking automation boundaries

## Native project automations

GitHub Projects provides built-in workflows such as marking items Done when an
issue closes and archiving items matching a filter. Those settings are managed
in the project's workflow UI; the public GraphQL API exposes workflow enabled
state but does not provide mutations to configure built-in workflow triggers or
filters. Do not attempt to simulate unsupported workflow mutations.

Recommended owner-managed configuration where the plan supports it:

- Keep `Item closed` enabled so closed issues become Done.
- Disable automatic issue closure and PR-merge-driven status changes that
  would mark or close incomplete issues. A merged PR is not proof that issue
  acceptance criteria are satisfied.
- Configure auto-archive only for closed, completed items older than the
  desired window so incomplete work stays visible.
- Review plan limits for built-in automation counts before enabling
  repository auto-add workflows. Prefer explicit registration and maintenance
  updates over broad auto-add rules that consume limited workflow slots.

## Agent-driven maintenance

Run maintenance from the skill when native automation is unavailable,
insufficient or needs reconciliation:

```sh
python3 <skill-dir>/scripts/track_work.py maintain --dry-run
python3 <skill-dir>/scripts/track_work.py maintain --archive-days 14
```

Maintenance behavior:

- Closed issues whose Status is not Done are marked Done.
- Closed issues marked Done (including those just marked Done) are archived
  only when their close time is at least the archive window old.
- Open issues are never archived. An open issue marked Done is reported as a
  warning and remains visible for correction.
- Issues are never closed, reopened, edited or otherwise mutated. The script
  only changes project fields and archives project items.
- Re-running maintenance is idempotent; a second run performs no duplicate
  field updates or archive calls.

## Operating guidance

- Dry-run first when access, configuration or upcoming changes are uncertain.
- Do not introduce scheduled workflows or extra runner jobs solely for
  tracker maintenance when agent-driven runs or native project automation can
  cover the need.
- Native automation and this skill should agree on the same invariant:
  completed means the issue is closed and Done; incomplete work remains
  visible.
- If GitHub CLI access is missing or write permission is denied, report the
  blocked updates and required authorization. Reconcile later after access is
  restored; do not silently mark operations successful.
