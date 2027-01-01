# Issue handover contract

GitHub Issues are the accessible tracking record for agents and integrations
such as ChatGPT that can read issues but cannot access GitHub Projects. GitHub
Projects remains the visual dashboard; both are reconciled from the same plan
and implementation.

## Tracking label

Each tracked issue receives a configurable label, defaulting to
`work-tracked`. Configure it with `tracking_label` in config,
`TRACK_WORK_TRACKING_LABEL`, or `--tracking-label`. The skill validates the
label name, creates it when missing and authorized, and only adds it when
absent. Issue searches such as `label:work-tracked` retrieve tracked work
without the Projects API; configured labels work the same way.

## Managed section

Each issue contains at most one agent-managed section delimited by exact HTML
comment markers:

```markdown
<!-- track-work:handover:start -->
## Agent-managed work handover

- **Status:** STATUS_VALUE
- **Next action:** Implement and validate the scoped change
- **Waiting on:** RESPONSIBLE_PARTY
- **Related issues and PRs:** #120, OWNER/REPO#456
- **Outstanding findings or blockers:** None recorded
- **Last meaningful update:** 2027-01-01T12:00:00Z
<!-- track-work:handover:end -->
```

Rules:

- Existing issue content outside the markers is preserved byte-for-byte,
  including human edits before and after the section.
- If no section exists, one is appended; no duplicate section is created on
  re-run.
- Malformed, duplicated or reversed markers fail closed before writes rather
  than overwriting human content.
- Metadata values are single-line and contain no credentials, email addresses
  or unsupported links. Public issues reject non-GitHub URLs in handover
  fields so private conversation links cannot leak; credentials are rejected
  for every issue. The configured discussion field is project-only and never
  copied here.
- `Related issues and PRs` accepts `#N`, `OWNER/REPO#N`, or GitHub issue/PR
  URLs. No vulnerability or private working data should be included beyond
  the concise handover fields.
- When metadata matches the existing section, the prior `Last meaningful
  update` is retained and no issue write occurs. When metadata changes, only
  the section is replaced and the timestamp updates.
- Maintenance also corrects stale lifecycle handovers (for example a
  configured done status left after a reopen, or a completed item still
  showing an active status) even when the mapped project status was already
  changed by native automation. Failed handover updates stay in errors and are
  retried on later runs.

## Concurrent issue edits

GitHub's supported issue update mutation (`updateIssue`) and REST issue update
endpoint do not provide an atomic conditional precondition on the previous
body or version. To avoid stale replacements:

- Re-read the issue immediately before every body mutation.
- Validate that its state, body and handover markers still match the planned
  snapshot; malformed or conflicting content fails closed without writing.
- Treat a changed body as a `concurrent_edit` conflict rather than merging
  blindly; rerun so the next plan incorporates the human or agent edit.
- Verify ambiguous write responses by read-back before reporting success.

The read-before-write check narrows but cannot eliminate the residual race
between the final read and the GitHub mutation. A dedicated agent-managed
comment was considered as an alternative, but rejected because the handover
contract requires searchable, inline GitHub Issue context for integrations
without Projects access and duplicate comments would complicate idempotency;
the marked body section plus explicit conflict errors keeps that contract
while failing closed when concurrent edits are observed.

## ChatGPT usage

ChatGPT can retrieve a tracked issue with standard issue reads or searches and
parse the bulleted handover section directly. The section intentionally uses
plain Markdown labels rather than project-only metadata. Agents should keep
Status, Next action, Waiting on, related links and outstanding blockers current
before handing work back, using the same `track-work` reconciliation that
updates project fields.

## Reconciliation authority

Mapped project fields (`status`, `next_action`, `waiting_on`) and the matching
issue handover fields (`Status`, `Next action`, `Waiting on`) are reconciled
field-by-field:

- Explicit validated plan values are authoritative for both stores.
- Matching values need no write. A value present on only one side populates the
  missing side without clearing any unrelated value.
- Aggregate handover `Last meaningful update` or project-item timestamps are not
  proof of an individual field's freshness and are never used to resolve
  differing values. Updating an unrelated handover field cannot make other
  stale fields override the project or vice versa.
- When both sides contain different values, fail closed with
  `reconciliation_conflict` before any mutation for the item. Diagnostics
  include the field, both values and explicit resolution options (`--status`,
  `--waiting-on`, `--next-action` or reconcile plan keys) so supplying an
  explicit value updates both stores, or making the records agree resolves it.
- Configured priority and discussion fields are project-only; `Related issues
  and PRs` and `Outstanding findings or blockers` are issue-only. Unspecified
  values are preserved.
- Dry-runs and unchanged reconciliation perform no writes.

## Coordination boundary

Optional private coordination issues use separate markers
(`track-work:coordination:start`/`end`) and the contract in
[coordination.md](coordination.md). Do not copy coordination identifiers,
private coordination issue links, discussion links or private source details
into the public issue handover section. Public source handovers fail closed on
the configured coordination repository reference and coordination markers;
private source handovers still preserve the same concise handover fields
without mirroring coordination content. Coordination updates never replace or
erase source project/issue reconciliation outcomes.

## Lifecycle states

- Open issues are active tracking; the configured done status is rejected.
- Closed-completed issues must use the configured done status and can be
  archived after the configured archive policy/window allows it.
- Closed-not-planned issues are distinguished from completed work: they are
  not marked done by maintenance, are not archived, and any native-automation
  done status is corrected to a configured non-done status.
- Reopened or open items found archived or marked done are restored to the
  configured backlog/restore status; stale handovers are corrected even when
  the project field was already updated by native automation.
- Archived completed items are still inspected by maintenance so stale or
  previously failed handover updates remain discoverable and retryable.
