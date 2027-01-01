# Release process

Each skill and the OpenCode command bundle are independently versioned. Git tags and GitHub Releases are the version registry; there are no release PRs, version files or new entries in the historical repository-wide CHANGELOG.

## Versioning

- Tags use `<skill>/vMAJOR.MINOR.PATCH`, e.g. `create-pr/v1.1.2`.
- A skill whose complete directory tree differs from its last version gets a patch bump, regardless of commit message. Multiple unreleased changes are included in one release. Documentation, CI and test changes outside a skill directory do not trigger a version bump; removed skills are not released.
- A new skill starts at `v1.0.0`. Existing shared releases and tags are preserved. Until a skill has its own tag, the migration baseline is the last shared release `v1.1.1` (commit `4e5d24a7a2c887b71528b13bab2474dfac0ca92e`); if its directory changed since then, it receives `v1.1.2`.
- Tags are immutable; do not move or delete existing tags. Releases provide GitHub's source archives at the tagged commit. Install the specific skill, not all skills from another skill's version tag. There is deliberately no single latest release for the entire collection; use the release list and matching skill tag.

## Sonar skill and command bundle

`sonar-scan` and `opencode-commands` remain independent release units. Changes to the skill tree (including its validator, reference documentation, tests and fixtures) release only `sonar-scan`; changes under `commands/opencode/` release only `opencode-commands`; documentation outside those trees (such as README, `docs/` or the global instructions example) triggers no release. Updating the pinned `sonar-local` contract does not couple their versions or introduce a provider dependency.

## OpenCode command bundle

- Tags use `opencode-commands/vMAJOR.MINOR.PATCH`. The initial bundle release is `opencode-commands/v1.0.0`; subsequent changes to the complete `commands/opencode/` tree receive patch bumps.
- The bundle is separate from skills: command changes do not bump skill versions, and skill changes do not bump the bundle. Documentation and tests outside that tree do not trigger a release.
- The bundle includes all command templates and supporting helper scripts under `commands/opencode/` (for example `cleanup_plan.py`); any change in that tree releases only `opencode-commands`, never a skill.
- The same published-tag comparison, exact CI SHA, immutable tag, retry and stale-main safeguards apply. There is no legacy shared-version baseline for commands. An absent bundle is not released.
- Install only the command directory from the tagged source archive; there is no separate uploaded ZIP or global latest release.

## Normal lifecycle

1. Merge an ordinary issue-scoped PR after human review and all required checks. Continue using Conventional Commits for readable history.
2. CI runs once on `main`. CD runs on completion of that CI workflow. Only a successful push or manual CI run from this repository's `main` can execute the privileged release job. Failed, cancelled, fork and PR runs cannot release.
3. CD checks the triggering run's `head_sha` against live main, checks out the trusted default-branch snapshot (workflow_run default checkout, without event-supplied ref or repository overrides) with full history and tags, and verifies its HEAD still equals the validated SHA before executing any repository release code. It then compares skill and command bundle trees. It rechecks main before each publication. If main has advanced, a newer successful CI run must authorize further releases. A release always targets the exact validated commit even if main advances during the API request.
4. For each affected release unit, CD creates the tag and GitHub Release via a single GitHub API request. Unchanged units produce no release. CD does not rerun CI, consume artifacts or open release PRs.

## Owner setup and permissions

Keep main protected with the existing PR and quality gates. The release job uses the built-in token with `contents: write` only; CI remains read-only. No PAT, extra secret or permission to create/approve PRs is needed for this process. No repository setting changes are required by this migration.

## Recovery

Inspect the CI and release logs. Rerun or manually dispatch CI on the latest main after fixing the cause. The workflow compares against the last independently published tags rather than just the latest merge, so successful partial publications are not duplicated and missed changes are picked up. If a release request created a tag but not its release, rerunning on the same validated SHA can complete it without moving the tag.

If a version tag has no published release and belongs to an older commit, or a draft/conflicting release exists, the workflow fails closed: investigate the tag and its validated CI evidence before owner-authorized recovery. Never force-update a tag, bypass CI or publish an unvalidated commit. There is no independent CD dispatch.

The privileged release job only runs from the default branch. Ordinary PRs test the planning logic and trust boundary offline; live publication is verified after a human merges the workflow and CI succeeds.
