# Agent Skills

[![CI](https://github.com/peterjokumsen/agent-skills/actions/workflows/ci.yml/badge.svg)](https://github.com/peterjokumsen/agent-skills/actions/workflows/ci.yml)

Reusable, repository-aware AI agent skills following the [Agent Skills format](https://agentskills.io/). Designed to respect each repository's own instructions rather than impose one engineering workflow.

## Skills

| Skill | Purpose |
| --- | --- |
| [create-pr](skills/create-pr/SKILL.md) | Prepare, validate, publish or reuse a GitHub PR using repository conventions; then monitor its checks. Supports stacked PRs. |
| [monitor-pr](skills/monitor-pr/SKILL.md) | Observe PR checks, identify failures and report evidence using repository-native tooling or a bounded GitHub CLI fallback. |

## Install

Clone this repository and copy each desired folder from `skills/` into your agent's supported skill directory, keeping the directory name and all bundled files intact. Consult your agent's installation documentation for the directory or import mechanism specific to that client. Install both skills for the complete create-and-monitor workflow. Pin a reviewed commit or release for reproducible installations.

```sh
git clone https://github.com/peterjokumsen/agent-skills.git
cd agent-skills
```

Requirements for GitHub CLI fallback: Git, authenticated `gh`, and Python 3.9+ for the monitor script. Repository-native tooling may have its own requirements.

## Usage

Ask your agent to:

- Use `create-pr` to publish the current issue-scoped changes and report CI results.
- Use `monitor-pr` to monitor PR #123 in the active repository without changing code.
- Use `monitor-pr` to report the status of every layer in an existing PR stack.

For direct read-only monitoring, pass the actual required checks defined by your repository:

```sh
python3 skills/monitor-pr/scripts/watch_pr.py --repo OWNER/REPO --pr 123 --require-check CI
```

No required check names means observed status only, not verified policy success. The generic watcher cannot establish exact base/run provenance or certify merge readiness. Repository-specific instructions take precedence; human review and merge authority are preserved.

## Development

```sh
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s skills/monitor-pr/scripts -v
```

Tests are offline and require only Python's standard library. See [CONTRIBUTING.md](CONTRIBUTING.md) for adding skills.

Licensed under the [MIT License](LICENSE).
