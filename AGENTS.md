# Agent Skills repository instructions

- Follow the [Agent Skills format](https://agentskills.io/) and [CONTRIBUTING.md](CONTRIBUTING.md).
- Keep changes issue-scoped; use a focused branch based on current `origin/main`. Use an existing issue for significant work; an explicitly requested small documentation-only change need not generate a separate issue. Do not modify unrelated skills.
- Use conventional commit messages and the PR template. Preserve repository-native hooks and validation if added later.
- Skills must remain portable, self-contained and safe by default. Keep distributed skills repository-agnostic; discover repository-specific conventions from the active repository instead of embedding project-specific examples. Never embed credentials or private data.
- Run the offline validation commands in README and any tests specific to the affected skill. Report exact results and any limitations; no live write tests without explicit approval.
- Do not approve or merge PRs, bypass checks or enable auto-merge. Human review is required.


## Simplification-first delivery

- Deliver the smallest practical change with demonstrable user, operational,
  security or maintenance value. State the outcome before implementing.
- Prefer deleting obsolete code, configuration, dependencies and duplicate
  tooling over adding replacements. Reuse native capabilities and existing
  code; justify each new dependency or abstraction against a current need.
- All actionable work issues use [the work issue template](.github/ISSUE_TEMPLATE/work.md):
  What's changing?, Why?, Acceptance Criteria, and optional Out of Scope.
  Keep each issue small to medium, independently deliverable, and normally
  under 150 words with 1–4 short, testable outcomes (excluding essential
  references and handover). Split larger work before implementation.
  Brainstorming, coordination, and intake may use other formats; convert
  actionable ideas into scoped work issues before implementation. Consolidate
  overlaps and explicitly cancel obsolete work rather than treating it as completed.
- Keep PRs focused, independently deliverable and easy to review. Stack only
  genuine dependencies. Avoid unrelated refactors and metric-only changes.
- Test observable behavior and material regressions, not implementation
  details; remove redundant tests deliberately, never to evade a gate.
  Run affected checks first and avoid duplicate CI work. Preserve required
  checks, security, privacy, correctness and approval boundaries.
- Block review on evidenced material defects or unmet acceptance criteria.
  Defer worthwhile out-of-scope improvements; dismiss speculative or
  stylistic objections. Do not expand a PR simply to satisfy review churn.
- Prefer concise evidence links and one actionable handover over repeated
  plans, checklists and status reports. Measure meaningful outcomes,
  turnaround time, CI cost and complexity, not volume of code or tests.

- Keep skills and command adapters short, portable and outcome-driven; avoid new orchestration layers or duplicated policy.

## Engineering and pre-review guidance

- Distributed skills should express outcome-based guidance rather than enforce
  one architecture. Load applicable repository instructions and existing skills
  first; prefer a small, independently testable implementation.
- Keep decision logic deterministic where practical. Separate adapters for
  shell, GitHub, filesystem and other external I/O from validation and
  decisions. Preserve explicit status, exit codes and candidate provenance.
- Test real behavior, malformed input, unavailable evidence, retries and
  authorization boundaries using offline fixtures. Avoid tests that merely
  assert mock calls or documentation wording when behavior is testable.
- Before publishing, inspect the full diff, permission boundaries, portability,
  failure handling, compatibility, documentation and test coverage; fix
  actionable findings without weakening gates.
- The optional [global instructions example](docs/global-agents.md) is a
  user-level starting point, not a dependency or requirement for distributed
  skills. Repository instructions and contributor rules govern this project.
