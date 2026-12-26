# Repository-specific watcher selection

Prefer the commands and semantics explicitly documented in the active checkout. A same-named script alone is not a policy. Check availability and documented flags; do not run arbitrary remote scripts or install missing tooling without authorization.

## MemoryWell example

Authoritative sources in MemoryWell:
- AGENTS.md; .agents/workflows/{README,implement,validate,resolve}.md
- docs/{STACKED_PRS,REMEDIATION}.md
- .opencode/skills/agent-ci-validation/SKILL.md
- tools/shims/{ci,ci_pr-watch,ci_pr-diagnose,ci_attempts}
- tools/ci-cli/memwell_ci/{cli,validation}.py; tools/ci-cli/tests/test_validation.py
- .github/workflows/ci.yml

From its root, use:
```sh
./tools/shims/ci_pr-watch --pr 123 --repo OWNER/REPO --timeout 1800 --json
./tools/shims/ci_pr-diagnose --pr 123 --repo OWNER/REPO
./tools/shims/ci_attempts status --pr 123 --repo OWNER/REPO
```
Required checks are explicitly Required and SonarCloud Code Analysis, even on unprotected stack bases. Require actual SUCCESS. The watcher handles registration, stale head/base, bounded diagnostics, and check links. Exit codes: 0 pass, 1 failed, 2 error, 3 closed, 4 stale head, 5 changed base, 6 not registered, 7 exhausted budget, 124 timeout, 130 cancelled. Confirm current checkout docs before using these flags. Never replace failure with generic success; if tooling is absent or broken, report that limitation and use the generic fallback with both names and --observe-only until repository-specific candidate/run evidence can be verified. A generic snapshot cannot establish MemoryWell's exact base/run policy.

When authorized to fix findings, use .agents/workflows/resolve.md and persist each real attempt before making changes (maximum three per PR, across commits/worktrees/handovers). Do not reset counters. A read-only watch does not consume an attempt. Fix shared findings in the earliest owning layer, restack and revalidate affected descendants. No-cloud local validation by default; keep remote gates unchanged.
