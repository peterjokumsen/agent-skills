# Agent Skills repository instructions

- Follow the [Agent Skills format](https://agentskills.io/) and [CONTRIBUTING.md](CONTRIBUTING.md).
- Keep changes issue-scoped; use a focused branch based on current `origin/main`. Ask for the issue or permission to bypass issue scope when one is missing. Do not modify unrelated skills.
- Use conventional commit messages and the PR template. Preserve repository-native hooks and validation if added later.
- Skills must remain portable, self-contained and safe by default. Keep distributed skills repository-agnostic; discover repository-specific conventions from the active repository instead of embedding project-specific examples. Never embed credentials or private data.
- Run the offline validation commands in README and any tests specific to the affected skill. Report exact results and any limitations; no live write tests without explicit approval.
- Do not approve or merge PRs, bypass checks or enable auto-merge. Human review is required.
