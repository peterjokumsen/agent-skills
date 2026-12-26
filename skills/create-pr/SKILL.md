---
name: create-pr
description: Prepare, validate, push and create or reuse a GitHub pull request for existing scoped work, matching the active repository's PR template, title, branch, commit, issue and stack conventions. Invoke when asked to open, publish or update a PR, then automatically run monitor-pr and report CI status without merging.
---

# Create PR

## Discover

- Confirm user requested publishing. Identify repository/remote, active branch/worktree, issue scope, existing PRs, default branch and any stack dependency. Inspect current status, staged/unstaged diff, commits and ancestry. Preserve unrelated edits; never stage indiscriminately, reset user work or overwrite a divergent branch.
- Read applicable AGENTS.md, CONTRIBUTING.md, PR templates (including .github/PULL_REQUEST_TEMPLATE/), linked workflow/skill docs, package scripts, commit/branch rules, and recent comparable PRs. Explicit policy wins over observed style; ask if material choices are ambiguous. Read [repository-workflows.md](references/repository-workflows.md) for practical examples.
- Identify required preparation/commit/push scripts and validation commands; use them rather than reimplementing. Confirm documented issue and approval requirements, draft vs ready conventions, labels, reviewers and title/body style. Never invent test results, issue numbers or mandatory fields. Do not change workflow files or repo configuration merely to publish a PR.

## Prepare

- Fetch the correct remote and verify the intended base and branch ancestry against its latest tip. For independent work use the default base; for a genuine dependent layer use the parent branch and documented stack tooling. If stale or diverged, follow repository's safe sync/rebase workflow; stop on conflicts/unrelated changes. Never commit to a protected/default branch or use plain force push.
- Review exact issue-scoped changes and check for secrets, generated files and unrelated artifacts. Run repo-native validation (e.g. prep scripts, affected lint/build/test, typecheck). Fix only authorized scoped failures; if validation is blocked or fails, report rather than claiming green. Use draft only when approved by policy/user. Commit scoped paths according to repo conventions if requested or needed for publishing. Recheck diff after hooks.
- Compose title/body in repo's style. Fill template truthfully, including issue, scope, commands/results, risks and stack metadata. Use non-closing references for intermediate PRs; only use closing keywords when merge into default branch completes the issue.

## Publish

- Check for a matching open PR by exact head repository/branch and base. Reuse it; never create duplicates, silently retarget or overwrite unrelated metadata. If a push/create fails ambiguously, requery remote state before retrying. If existing PR has a different intended base or ownership, stop unless the user/repo authorizes retargeting.
- Use repository-native push/PR/stack command where prescribed. Otherwise with authenticated GitHub CLI push the intended branch to the verified remote, then `gh pr create --repo OWNER/REPO --head HEAD --base BASE --title TITLE --body-file BODYFILE` (add --draft only as appropriate). Verify returned PR number/URL, target and remote head SHA match intended commit. Use a secure temporary body file outside repo; clean it up. If publishing cannot be verified, report unknown rather than duplicating it.
- For multiple genuine layers use the documented stack mechanism or explicit parent-targeted PRs if permitted. Validate each layer locally, preserve dependency order and reference metadata, and do not make unrelated PRs dependent. When the repo requires all planned layers published before blocking remote CI, invoke immediate monitoring on new layers, then blocking monitoring on every open layer at convergence.

## Monitor and report

- Invoke the installed monitor-pr skill (resolve its SKILL.md by name in available skills; do not assume a fixed path). Follow its watcher selection, bounded monitoring and reporting rules on the explicit PR/repo. Do not stop at PR creation merely because CI is still registering.
- If monitor-pr is not available, follow the repository's native watcher. Otherwise use `gh pr checks PR --watch --fail-fast --repo OWNER/REPO` with a bounded process timeout and inspect the current head/base and check names before and after; report remote readiness unverified if registration, required check completeness or provenance cannot be established. Do not substitute a weaker check for stricter repo gates.
- Report PR link, issue, base/head, stack position, local validations, remote check outcomes and links, failed/missing checks and next action. For stacks report per-layer outcomes. Follow authorized tracker/handover rules. Remediation is separate unless explicitly authorized or required by the applicable implementation contract; never bypass attempt limits or weaken gates. Never merge, approve, enable auto-merge, change protection, or perform unrequested deployment.
