# Repository convention examples

Read the active repository's instructions first. These are examples, never hard-coded global policy.

## MemoryWell

Read AGENTS.md, .agents/workflows/implement.md, .agents/workflows/validate.md, docs/STACKED_PRS.md, docs/REMEDIATION.md, and the agent-ci-validation skill. Respect issue scope, affected Nx validation, prescribed prep scripts, Conventional Commits, three-attempt remediation limit, SonarCloud checks and human-only merges. An independent PR branches from latest origin/main; dependent multi-PR work is orchestrated by **stack-pr** with the repository's documented tooling. **monitor-pr** should use the repository-native ci_pr-watch watcher, not substitute weaker evidence.

## Other repositories

- Inspect required prep-commit and prep-push scripts before invoking them. Never invent script names.
- Apply the PR template, local branch/title rules, issue links and test targets actually documented by the repository.
- Do not assume all repositories use main, Nx, SonarCloud, Conventional Commits, a particular watcher, or a stack tool.
- For dependent multi-PR work, refer to the independently installed **stack-pr** skill; this file intentionally contains no `gh stack` command recipes.
