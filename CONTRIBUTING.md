# Contributing

Open an issue describing the skill's target use case or proposed change. Keep pull requests focused and document the validation performed.

- Place each skill in `skills/<name>/`, with a matching lowercase hyphenated name and descriptive YAML frontmatter in `SKILL.md`.
- Keep core instructions concise; put supplementary material in `references/`, executable helpers in `scripts/`, and assets in `assets/`. Client-specific metadata is optional.
- Keep the skill independently installable. Document dependencies, permission boundaries, failure handling, and fallbacks.
- Prefer native repository workflows to hard-coded assumptions. Discover conventions from the active repository; keep project-specific examples, script paths and quality gates out of distributed skills; do not include credentials or private repository data.
- Add offline tests for scripts, especially malformed output, missing evidence, timeouts and non-success paths. Never rely on live writes, tokens or paid services in CI.
- Update the README catalog when appropriate. Use Conventional Commits; Successful main CI publishes affected skills under independent version tags; commit type does not control release eligibility. Run the test commands in README and add a CI test step for any new script test suite.

OpenCode-specific commands belong in `commands/opencode/<name>.md` with a description, explicit plan/build agent and optional `$ARGUMENTS` in the prompt. Keep them thin and repository-agnostic; delegate PR operations to the matching skill instead of duplicating workflows. Supporting helper scripts may live beside commands under `commands/opencode/` (for example `cleanup_plan.py`); they are installed and released with the OpenCode command bundle. Avoid pre-prompt shell execution and update the command catalog, installer and offline tests together.

PRs are reviewed and merged by humans. CI success is evidence, not merge permission.

See [the release process](docs/releases.md) for versioning and release requirements.

## VS Code

Open the repository root with `code .`. Install recommended extensions
and select Python 3.9 or newer. No extra Python dependencies are needed.

- **Validate: Test** runs both offline unittest suites in CI order.
  Individual tasks and Run and Debug entries are also available.
- Test Explorer discovers the root tests; use the dedicated task/debug
  configuration for the separate monitor-pr suite.
- The editor does not run live PR operations, release scripts or automatic
  formatters. Formatting preferences are language-specific; Python uses
  four spaces. All tasks are relative to the current worktree.
