# Release process

The repository is one semantic-versioned package, so both companion skills are released together. Release Please uses the root manifest and `version.txt`; individual skill folders need no duplicate version fields. Before the first release, an empty manifest and `0.0.0` mark the unpublished state. The initial version is configured as 1.0.0.

## One-time owner setup

1. Under **Settings → Actions → General → Workflow permissions**, enable **Allow GitHub Actions to create and approve pull requests**. The release workflow creates/updates PRs but never approves or merges them. No PAT or extra secret is needed; the job requests narrowly scoped permissions on the built-in token.
2. Protect `main` using a ruleset/branch protection requiring pull requests, the `Validate skills` check and an up-to-date base before merging. Do not permit automation to bypass these requirements. This is important because Release Please queries the live target branch; the workflow checks that main still matches the validated SHA immediately before invoking it, but branch changes during the action are not atomic with that check.
3. Enable GitHub Actions as needed. Review any pending workflow approvals on automated release PRs: GitHub may require a maintainer to select **Approve workflows to run** for PRs created by the built-in token. Do not merge before CI succeeds. See [GitHub's workflow trigger guidance](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow).

## Normal lifecycle

- Merge ordinary issue-scoped PRs using Conventional Commits: `fix:` for patches, `feat:` for minor releases, and `!` or a `BREAKING CHANGE:` footer for major releases. Preserve those messages when squash merging.
- CI runs once for each push to `main` (or a manual CI dispatch on `main`). Its completion triggers the separate release workflow using `workflow_run`. Only a successful push or manual CI run from this repository's `main` can execute the privileged release job; failed, cancelled, fork and PR runs cannot release. The job compares the triggering run's `head_sha` to the live main head, not the release workflow's own SHA. If main has advanced, the stale run skips publication. No CI tests are repeated in CD and no untrusted code, caches or artifacts are consumed.
- Release Please opens/updates a dedicated release PR with the proposed version and changelog. Review the changes, ensure the release PR has passed CI, then merge it manually.
- The next successful main CI run triggers the release workflow, which creates the tag and GitHub Release for the merged release PR (e.g. `v1.0.0`). GitHub hosts source archives; no separate registry or paid deployment service is needed.
- Users can install an explicit tag as documented in README. A full commit SHA provides immutable pinning.

## Recovery

If the workflow fails, inspect the validation and release logs, check whether a release PR/tag already exists, and correct the underlying issue through a PR or authorized settings change. For recovery, rerun or manually dispatch CI on the latest `main`; successful completion triggers CD again. There is no independent CD dispatch that bypasses CI. Do not force-update tags, bypass validation, approve your own automation or manually publish a release just to clear a failed run.

A release PR, release tag, and actual publication are separate states. The release workflow file must be present on the default branch before GitHub can trigger it; ordinary feature PRs validate the configuration and cannot execute the privileged release job. First-release verification must occur on main after the owner enables the settings and merges the reviewed release PR.
