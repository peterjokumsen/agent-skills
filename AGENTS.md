# Agent Skills repository instructions

- Follow the [Agent Skills format](https://agentskills.io/) and [CONTRIBUTING.md](CONTRIBUTING.md).
- Keep changes issue-scoped; use a focused branch based on current `origin/main`. Ask for the issue or permission to bypass issue scope when one is missing. Do not modify unrelated skills.
- Use conventional commit messages and the PR template. Preserve repository-native hooks and validation if added later.
- Skills must remain portable, self-contained and safe by default. Keep distributed skills repository-agnostic; discover repository-specific conventions from the active repository instead of embedding project-specific examples. Never embed credentials or private data.
- Run the offline validation commands in README and any tests specific to the affected skill. Report exact results and any limitations; no live write tests without explicit approval.
- Do not approve or merge PRs, bypass checks or enable auto-merge. Human review is required.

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
