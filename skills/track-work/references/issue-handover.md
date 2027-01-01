# Issue handover contract

GitHub Issues are the accessible tracking record for agents and integrations
such as ChatGPT that can read issues but cannot access GitHub Projects. GitHub
Projects remains the visual dashboard; both are reconciled from the same plan
and implementation.

## Tracking label

Each tracked issue receives a configurable label, defaulting to
`development-hq`. Configure it with `tracking_label` in config,
`TRACK_WORK_TRACKING_LABEL`, or `--tracking-label`. The skill validates the
label name, creates it when missing and authorized, and only adds it when
absent. Issue searches such as `label:development-hq` retrieve tracked work
without the Projects API.

## Managed section

Each issue contains at most one agent-managed section delimited by exact HTML
comment markers:

```markdown
<!-- track-work:handover:start -->
## Agent-managed work handover

- **Status:** In progress
- **Next action:** Implement and validate the scoped change
- **Waiting on:** Agent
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
  for every issue. `Discussion` is project-only and never copied here.
- `Related issues and PRs` accepts `#N`, `OWNER/REPO#N`, or GitHub issue/PR
  URLs. No vulnerability or private working data should be included beyond
  the concise handover fields.
- When metadata matches the existing section, the prior `Last meaningful
  update` is retained and no issue write occurs. When metadata changes, only
  the section is replaced and the timestamp updates.

## ChatGPT usage

ChatGPT can retrieve a tracked issue with standard issue reads or searches and
parse the bulleted handover section directly. The section intentionally uses
plain Markdown labels rather than project-only metadata. Agents should keep
Status, Next action, Waiting on, related links and outstanding blockers current
before handing work back, using the same `track-work` reconciliation that
updates project fields.

## Lifecycle states

- Open issues are active tracking; Done is rejected.
- Closed-completed issues must use Done and can be archived after the configured
  window once Done.
- Closed-not-planned issues are distinguished from completed work: they are
  not marked Done by maintenance and are not archived.
- Reopened or open items found archived or marked Done are restored to active
  Backlog tracking; an existing Done handover section is updated in place.
