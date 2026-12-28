# Contributing

Open an issue describing the skill's target use case or proposed change. Keep pull requests focused and document the validation performed.

- Place each skill in `skills/<name>/`, with a matching lowercase hyphenated name and descriptive YAML frontmatter in `SKILL.md`.
- Keep core instructions concise; put supplementary material in `references/`, executable helpers in `scripts/`, and assets in `assets/`. Client-specific metadata is optional.
- Keep the skill independently installable. Document dependencies, permission boundaries, failure handling, and fallbacks.
- Prefer native repository workflows to hard-coded assumptions. Discover conventions from the active repository; keep project-specific examples, script paths and quality gates out of distributed skills; do not include credentials or private repository data.
- Add offline tests for scripts, especially malformed output, missing evidence, timeouts and non-success paths. Never rely on live writes, tokens or paid services in CI.
- Update the README catalog when appropriate. Use Conventional Commits; Successful main CI publishes affected skills under independent version tags; commit type does not control release eligibility. Run the test commands in README and add a CI test step for any new script test suite.

OpenCode-specific commands belong in `commands/opencode/<name>.md` with a description, explicit plan/build agent and optional `$ARGUMENTS` in the prompt. Keep them thin and repository-agnostic; delegate PR operations to the matching skill instead of duplicating workflows. Avoid pre-prompt shell execution and update the command catalog and offline tests together.

PRs are reviewed and merged by humans. CI success is evidence, not merge permission.

See [the release process](docs/releases.md) for versioning and release requirements.
