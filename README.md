# Agent Skills

[![CI](https://github.com/peterjokumsen/agent-skills/actions/workflows/ci.yml/badge.svg)](https://github.com/peterjokumsen/agent-skills/actions/workflows/ci.yml)

Reusable, repository-aware AI agent skills following the [Agent Skills format](https://agentskills.io/). Designed to respect each repository's own instructions rather than impose one engineering workflow.

## Skills

| Skill | Purpose |
| --- | --- |
| [create-pr](skills/create-pr/SKILL.md) | Prepare, validate and publish a single repository-native PR; delegate dependent stacks. |
| [monitor-pr](skills/monitor-pr/SKILL.md) | Observe PR checks, identify failures and report evidence using repository-native tooling or a bounded GitHub CLI fallback. |
| [stack-pr](skills/stack-pr/SKILL.md) | Plan, publish and monitor a dependent stack of PRs using approved tooling such as `gh stack`. |
| [sonar-scan](skills/sonar-scan/SKILL.md) | Discover a repository-local Sonar preflight runner, validate its versioned advisory result and optionally remediate scoped findings with bounded attempts. |
| [track-work](skills/track-work/SKILL.md) | Discover a configured GitHub Project and reconcile issue work, statuses, blockers and maintenance across repositories. |

## Global engineering instructions

The optional [global AGENTS.md example](docs/global-agents.md) provides a
copy-ready starting point for personal agent instructions. It complements,
rather than replaces, repository instructions and independently installed skills.

## Install

### Global installation

Use the [Skills CLI](https://github.com/vercel-labs/skills) (requires Node.js 22.20 or later):

```sh
npx skills add peterjokumsen/agent-skills -g -a codex
```

Select the relevant skills for PR workflows and optional local Sonar preflight. The `-g` flag installs for your user across projects. For other coding agents, omit `-a codex` and select your agents interactively.

### Manage installed skills

```sh
npx skills list -g
npx skills check -g
npx skills update -g create-pr monitor-pr stack-pr sonar-scan track-work
npx skills remove -g -a codex create-pr monitor-pr stack-pr sonar-scan track-work
```

The last command removes these skills from Codex; omit the agent option to select other agents. Review update and removal prompts before confirming.

### Install a specific version

Each skill has its own [Semantic Versioning](https://semver.org/) tags. Choose the desired skill and its published tag from [GitHub Releases](https://github.com/peterjokumsen/agent-skills/releases). For example, after the new release publishes:

```sh
npx skills add 'https://github.com/peterjokumsen/agent-skills/tree/create-pr%2Fv1.1.2' --skill create-pr -g -a codex
```

Use a URL with the tag's slash encoded as `%2F`; shorthand `owner/repo@...` can interpret a named tag as a skill selector. Install each skill using its own tag (the archive contains a repository snapshot, not independently versioned copies of every skill). Re-run the install with a newer tag to upgrade a pinned installation. Historical shared tags such as `v1.1.1` remain available. You can also pin a full commit SHA for reproducibility. An unversioned install follows the default branch.

### Manual installation

Clone the repository (optionally check out a reviewed tag or commit) and copy the desired complete skill folders into your agent's documented user skill directory. For example, for Codex on Linux/macOS:

```sh
git clone https://github.com/peterjokumsen/agent-skills.git
cd agent-skills
mkdir -p "$HOME/.agents/skills"
cp -a skills/create-pr skills/monitor-pr skills/stack-pr skills/sonar-scan skills/track-work "$HOME/.agents/skills/"
```

If either destination already exists, inspect it before copying to avoid overwriting a local skill. Do not install the same skill from multiple locations. See your agent's installation documentation for other clients.

Requirements for GitHub CLI workflows: Git, authenticated `gh` (with `read:project` for reads or `project` for project updates), and Python 3.9+ for the bundled helper scripts, including the `/cleanup` planner's read-only PR/stack evidence queries. Repository-native tooling may have its own requirements.

## OpenCode commands

Optional [OpenCode custom commands](https://opencode.ai/docs/commands/) provide short entry points into repository-aware workflows. Install the companion skills for PR operations (for OpenCode, use the Skills CLI with `-a opencode`). Commands do not include or replace the skills.

| Command | Purpose |
| --- | --- |
| [/review](commands/opencode/review.md) | Review branch and working-tree changes without edits. |
| [/commit](commands/opencode/commit.md) | Draft a commit message without staging or committing. |
| [/affected](commands/opencode/affected.md) | Run affected checks without source remediation. |
| [/infra-check](commands/opencode/infra-check.md) | Validate infrastructure locally; no cloud writes. |
| [/handoff](commands/opencode/handoff.md) | Produce a fresh-session continuation prompt. |
| [/workflow](commands/opencode/workflow.md) | Audit the effective engineering runbook, sources and approval boundaries without executing it. |
| [/pr](commands/opencode/pr.md) | Publish scoped PRs via the companion skills. |
| [/monitor](commands/opencode/monitor.md) | Observe PR or stack checks without remediation. |
| [/implement](commands/opencode/implement.md) | Implement scoped work and publish PRs without merging. |
| [/cleanup](commands/opencode/cleanup.md) | Preview and confirm separate safe plans for unused worktrees and merged/integrated local branches. |
| [/sonar](commands/opencode/sonar.md) | Run local Sonar preflight advisory validation through a pinned wrapper and canonical v1 contract; `--fix` enables bounded scoped remediation. |

### Install commands

Clone this repository into a separate directory. The installer script is available on the default branch; published bundle tags created before the installer was added, such as `opencode-commands/v1.0.0` and `opencode-commands/v1.0.1`, do not contain it. If you pin a published tag or commit, verify it includes `scripts/install-commands.sh`, or use the manual copy fallback below.

```sh
git clone https://github.com/peterjokumsen/agent-skills.git
cd agent-skills
# Optional: pin a commit or published bundle tag that includes the installer.
# git checkout --detach <tag-or-commit>

# Global: applies across projects.
./scripts/install-commands.sh
```

For project-local installation instead, run the installer from the cloned agent-skills directory, using an absolute path to your target repository:

```sh
./scripts/install-commands.sh --destination /absolute/path/to/project/.opencode/commands
```

The installer copies every command template and supporting helper script (`commands/opencode/*.md` and `commands/opencode/*.py`) into the destination and leaves unrelated files alone. Existing identical files are reported as up to date; differing same-name files are skipped with a nonzero exit unless you pass `--force` to overwrite them. Run `./scripts/install-commands.sh --help` for all options.

<details>
<summary>Manual copy fallback</summary>

```sh
destination="${XDG_CONFIG_HOME:-$HOME/.config}/opencode/commands"
mkdir -p "$destination"
cp -i commands/opencode/*.md commands/opencode/*.py "$destination/"
```

For project-local installation, set `destination` to `/absolute/path/to/project/.opencode/commands` instead.

</details>

With the manual fallback, review any overwrite prompts, including existing same-name commands. To upgrade, fetch and check out the desired tag or commit that includes the installer and repeat the installation; remove only obsolete files you installed. Do not install duplicate commands at multiple scopes unless intentionally overriding them. Restart OpenCode if needed and try `/review`, `/monitor 123` or `/implement 142`. Arguments are optional context passed through the template, not shell commands.

Run `/workflow` before implementing changes, or `/workflow apps/example` to focus the audit on a path. The report identifies applicable sources and precedence, an ordered runbook, evidence versus assumptions, conflicts and approval boundaries. It describes workflow commands without executing them; it cannot verify inaccessible instructions or predict future agent behavior.

Run `/cleanup` to preview unused linked worktrees, mergeable local branches and stale Git metadata/remote-tracking refs as separate plans with clear eligibility/exclusion reasons. The deterministic `cleanup_plan.py` helper verifies repository/remote identity, exact remote refs and commit SHAs, GitHub PR status and stack/session dependencies with fresh timestamped evidence. Clean, unused linked worktrees can be removed when their commits are fully pushed or verified merged/integrated, including squash/rebase PR merges; missing unrelated PR/stack evidence does not block independently verified published worktrees, and open PRs/active stacks retain their branches without retaining unused worktrees. Worktrees are classified as `safe_to_remove`, `requires_review` or `in_use`: local files and staged index blobs are inventoried read-only (without following symlinks or disclosing contents) and compared by content, type and executable mode with the main worktree. Verified identical files and recognized disposable generated artifacts (for example regular Python bytecode caches, or exact optional `generated_artifacts` paths for untracked/ignored files only in the fresh evidence file) may be removed in normal confirmed cleanup, while unique, modified, staged-different, deleted or unknown files require review with per-file copy, merge or backup preservation suggestions and a separate candidate-specific `--confirm-discard` approval. Symlink fingerprints bind a digest of the non-followed target so target changes invalidate approvals. Hidden assume-unchanged/skip-worktree/sparse-index states, unpublished commits, current/main/protected/locked/detached/in-progress/submodule worktrees, active sessions and unverified candidates are retained with reasons and are never discardable. Local branch deletion still uses only non-forced Git deletion, and pushed/closed-only branches are never treated as merged. Explicit `--only-worktree` or `--only-branch` selection is isolated to that mutation type. Confirm the exact plan and unused worktrees before cleanup; evidence freshness is enforced, candidate/file fingerprints and local classifications are revalidated immediately before each mutation, changed candidates and stale approvals are skipped, and explicit `--confirm-force` (bound to the exact worktree and reviewed files) or `--confirm-discard` approval drives one scoped `git worktree remove --force` directly from freshly collected session/policy evidence without first requiring a failed normal removal. Paths and Git arguments are validated, plan output files are never overwritten, and no remote branches are deleted.

Run `/sonar` for a read-only local Sonar preflight when the active repository provides a documented wrapper around the pinned shared `sonar-local` binary and its canonical v1 result contract. Results are advisory and never replace exact-head CI or Sonar checks. `/sonar --fix` explicitly allows bounded remediation of scoped findings; cloud upload requires explicit user authorization, a clean committed candidate, a safe isolated target and a developer-supplied environment token. Unsupported repositories or missing/unpinned/incompatible wrappers report fallback guidance such as IDE Connected Mode or manual verification rather than claiming a pass.

The templates select the built-in plan/build agents and avoid automatic shell expansion of diffs or arbitrary user input. Prompt restrictions are not a permission sandbox: configure OpenCode tool permissions separately. The offline suite validates the templates and skill references; it does not run an LLM or live deployment.

## Local Sonar preflight (optional)

The `sonar-scan` skill and `/sonar` command orchestrate an optional repository-owned local Sonar preflight through a documented wrapper around the pinned shared `sonar-local` binary. They do not bundle a scanner, require a specific provider or paid subscription, hardcode project, organization, host, credential, language or stack details, or implement a duplicate scanner, Sonar API client or tool installation engine. Discover the repository's documented wrapper, pinned exact binary version check and canonical `sonar-local-result` v1 contract before use; an unsupported repository or absent/unpinned/incompatible wrapper is reported with fallback guidance rather than inventing a scan. See [shared binary pinning and discovery](skills/sonar-scan/references/shared-binary.md).

- Verify the exact pinned binary version (`sonar-local --version` matches the pinned release), checksum/install evidence and matching canonical v1 result schema from the same release before relying on output. Do not use floating default branches, `latest`, an older parser or v2/dual-contract compatibility.
- `/sonar` defaults to planning/read-only local preflight. Validate results, exit codes, canonical v1 schema/semantics, Python/Go/JavaScript/TypeScript coverage formats, exact task revision, candidate provenance, safe isolated target and full coverage with `skills/sonar-scan/scripts/sonar_result.py`; distinguish `preflight-ready` readiness from actual submitted scan findings/gate outcomes, blocked policy, unavailable/stale/race/timeout evidence and incomplete coverage. Offline preflight records capability as `not-evaluated` and cannot establish cloud plan/project/visibility/analysis-mode eligibility; the pinned shared CLI verifies capability immediately before any explicit upload, and submitted results must carry coherent CLI-verified capability evidence.
- `/sonar --fix` explicitly authorizes bounded remediation of scoped actionable findings using repository conventions and tests. Preserve repository attempt budgets and limits, do not hide findings, change settings/exclusions/quality gates, weaken tests or edit unrelated code, and never push or create PRs from this command.
- Cloud scan/upload is never implicit. It requires explicit user authorization, a clean committed candidate, an isolated target in the repository's reserved namespace and a developer-supplied environment credential (for example `SONAR_TOKEN` when documented by the repository, never passed as an argument or written to logs/results); the pinned shared CLI verifies capability before uploading and blocks when eligibility is unavailable. Do not create projects, change settings or paid plans, target official main/PR analysis, look up credentials or run arbitrary fallback scans.
- Missing credentials, rejected upload, unsupported repositories, unsafe targets, stale or partial evidence and timeouts are reported as blocked/unsupported/unavailable rather than passed. Use repository-documented fallback such as IDE Connected Mode or manual verification when local isolation is unavailable.
- Local preflight is advisory only and never replaces authoritative exact-head CI/Sonar checks or human merge gates. `create-pr`, `stack-pr`, `/pr`, `/implement` and `/workflow` integrate it optionally without duplicate scans or making it a hard dependency. The `sonar-scan` skill and OpenCode command bundle keep independent release versioning (see [the release process](docs/releases.md)).

## Work tracking (optional)

`track-work` keeps issue work visible in a configured GitHub Project and in GitHub Issues across repositories. Configuration precedence is explicit CLI flags, environment variables, repository `.github/track-work.json`, global user config at `$XDG_CONFIG_HOME/track-work/config.json` (fallback `~/.config/track-work/config.json`), then generic defaults. Versioned configuration supports personal and organization-owned projects, configurable field mappings, lifecycle statuses, option lists and archive policy. `setup` discovers accessible projects and fields, asks only for choices that cannot be inferred safely, offers to save global user configuration and never creates or changes projects, fields or permissions.

```sh
python3 skills/track-work/scripts/track_work.py setup
python3 skills/track-work/scripts/track_work.py discover
python3 skills/track-work/scripts/track_work.py update --dry-run --issue OWNER/REPO#123 --status STATUS_VALUE --next-action "Implement the change"
python3 skills/track-work/scripts/track_work.py reconcile --input plan.json --dry-run
python3 skills/track-work/scripts/track_work.py maintain --dry-run
```

Each tracked issue receives a configurable tracking label (default `work-tracked`) and one clearly marked, agent-managed handover section with Status, Next action, Waiting on, Related issues and PRs, Outstanding findings or blockers, and Last meaningful update. Existing human-authored issue content is preserved and unchanged runs perform no writes. Issue metadata and mapped project fields are reconciled together; `--issue-only` authorizes issue updates when project access is unavailable, and partial failures are reported explicitly with safe retries. Public issues reject credentials, private conversation links and sensitive data in handover fields.

Updates are idempotent, preserve unspecified fields and existing items, support multiple repositories and never close issues. Field-level reconciliation prefers explicit validated values, matches equal values, fills unambiguous missing sides and fails closed with actionable diagnostics on differing values instead of trusting aggregate timestamps; issue-body writes re-read and validate current content immediately before mutation, fail closed on concurrent edits or malformed markers, and document the remaining non-atomic read-before-write window. `maintain` applies the configured lifecycle statuses and archive policy, corrects closed-not-planned items mistakenly marked done, keeps mapped project fields and handovers synchronized (including already archived items and stale handovers after native automation), retries failed handover updates on later runs, and restores reopened/open archived items to active tracking. Built-in project workflow settings are UI-managed where APIs do not support them; disable broad closure-driven completion automation or use agent-driven maintenance when native automation is insufficient. See `skills/track-work/references/configuration.md`, `skills/track-work/references/issue-handover.md`, `skills/track-work/references/automation.md` and `skills/track-work/references/coordination.md`.

### Optional private coordination repository

An explicitly opt-in private coordination repository can track one issue per
cross-repository initiative without mirroring source issues or duplicating the
implementation backlog. Configure it in trusted version 1 user configuration
outside public repositories, or with `--coordination-repository` /
`TRACK_WORK_COORDINATION_REPOSITORY`; existing files and legacy configurations
keep their previous behavior with no coordination API calls.

```json
{
  "version": 1,
  "project_url": "https://github.com/users/OWNER/projects/1",
  "coordination": {
    "repository": "OWNER/PRIVATE-COORDINATION-REPO",
    "label": "coordination"
  }
}
```

```sh
python3 skills/track-work/scripts/track_work.py coordinate --dry-run \
  --initiative initiative-id --coordination-status "In progress" \
  --coordination-next-action "Implement the coordinated slice" \
  --coordination-waiting-on "Agent" \
  --coordination-source OWNER/REPO#123
python3 skills/track-work/scripts/track_work.py coordinate \
  --initiative initiative-id --coordination-status "In progress" \
  --coordination-next-action "Implement the coordinated slice" \
  --coordination-waiting-on "Agent" \
  --coordination-source OWNER/REPO#123
```

`coordinate` creates or updates one managed coordination section in a
verified-private repository, preserves human-authored content, supports
explicit adoption via `--coordination-issue`, and is idempotent with read-back
verification and concurrent-edit protection. `update` and `reconcile` plans can
request coordination explicitly as a separate target, so an unavailable
coordination repository never erases or falsely reports source/project updates.
`create-pr`, `monitor-pr` and `stack-pr` delegate to `track-work` only when
coordination is explicitly requested or an existing association is verified;
preparation-only and read-only boundaries remain intact, and private
coordination identifiers, discussion links and private source details are
never written to public artifacts. See
`skills/track-work/references/coordination.md` for privacy, reconciliation,
concurrency limitations, partial-failure recovery and setup guidance.

## Usage

Ask your agent to:

- Use `create-pr` to publish the current scoped changes as a single PR and report CI results.
- Use `stack-pr` for dependent multi-PR changes; it coordinates `create-pr` and `monitor-pr` and uses the repository-approved stack tool.
- Use `monitor-pr` to monitor PR #123 in the active repository without changing code.
- Use `monitor-pr` to report the status of every layer in an existing PR stack.
- Use `sonar-scan` to discover a repository-local Sonar preflight, validate its advisory result and report findings or fallback limitations.
- Use `track-work` to register issue work in a configured GitHub Project, update statuses and next actions, reconcile existing items or maintain completed work.

For direct read-only monitoring, pass the actual required checks defined by your repository:

```sh
python3 skills/monitor-pr/scripts/watch_pr.py --repo OWNER/REPO --pr 123 --require-check ACTUAL_REQUIRED_CHECK
```

Replace ACTUAL_REQUIRED_CHECK with a check name discovered from your repository. No required check names means observed status only, not verified policy success. The generic watcher cannot establish exact base/run provenance or certify merge readiness. Repository-specific instructions take precedence; human review and merge authority are preserved.

## Releases

A successful CI run on `main` automatically publishes a GitHub Release for each new or changed skill, regardless of the commit type. Existing skills receive a patch bump; new skills start at `v1.0.0`. Releases target the exact validated commit and do not require release PRs. The OpenCode command bundle is versioned separately from skills. See [the release process](docs/releases.md) for versioning, permissions and recovery.

## Development

```sh
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s skills/monitor-pr/scripts -v
python3 -m unittest discover -s skills/sonar-scan/scripts -v
python3 -m unittest discover -s skills/track-work/scripts -v
```

Tests are offline and require only Python's standard library. CI additionally measures `commands/opencode/cleanup_plan.py` with `coverage.py` and enforces at least 80% line coverage while writing `coverage.xml` (configured in `sonar-project.properties`). SonarCloud automatic analysis does not ingest Python coverage reports; if this project switches to CI-based analysis, use that report so new-code coverage reflects real execution rather than the automatic-analysis 0% placeholder. See [CONTRIBUTING.md](CONTRIBUTING.md) for adding skills and commands.

Licensed under the [MIT License](LICENSE).
