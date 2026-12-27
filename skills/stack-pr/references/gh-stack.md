# GitHub CLI stacks: `gh stack`

These commands are **examples** of the GitHub CLI stack extension workflow; the installed command's `--help`, repository policy and user authorization always take precedence. Do not guess extension flags, silently install an extension or treat any failed publish as safe to repeat.

## Preconditions

- From the intended repository/worktree, inspect `gh stack --version`, `gh stack --help` and the specific `gh stack <subcommand> --help`. Verify the GitHub host, authenticated account, trunk and local/remote branch state.
- Read repository-native stack documentation first. Do not override prescribed tools, local preparation scripts or merge constraints.
- Confirm layers are actual dependent changes. Validate each diff against its parent and retain authorized scoped commits.

## Typical flows (verify syntax before use)

| Action | Command | Notes |
| --- | --- | --- |
| Initialize/adopt | `gh stack init layer-one layer-two` | Pass existing layers bottom-to-top; confirm `--base` syntax if trunk is not default. |
| Add top layer | `gh stack add <branch>` | Check how local tracking is recorded. |
| Submit tracked stack | `gh stack submit --auto` | Noninteractive; new PRs may be drafts unless `--open` is supported and explicitly intended. Use interactive submit only with a human available. |
| Link existing PRs/branches | `gh stack link <bottom> <next>` | Used for externally managed branches or PRs; check syntax for extending an existing stack and alternative trunk. |
| Push tracked stack | `gh stack push` | Use when only existing stack branches need publishing. |
| Inspect | `gh stack view` | Check support for JSON output via help before relying on it. |

Do not assume `submit` and `link` have identical tracking behavior. Do not assume pushes are atomic: inspect whether supported, and any override such as `--no-atomic`, on the installed version. Never force-push without approved safety/lease policy.

## Verification and failure recovery

1. Inspect tool output plus GitHub's live PR and branch state. Ensure intended head/base refs and SHAs, PR draft flags, stack positions and direct dependencies are accurate.
2. In an ambiguous or partial result, **do not immediately resubmit**. Query existing PRs by exact head repository/branch, list remote branches and inspect stack view/tracking. Reconcile existing artifacts before deciding whether a retry is safe.
3. If parent changed, identify descendants, follow repository-approved restack/rebase procedure, revalidate affected layers and monitor new heads. Do not silently retarget or overwrite changes.
4. Record incomplete checks and publication uncertainty explicitly. Notify owner when safe recovery is not established.
5. Use **monitor-pr** on every current layer at convergence. If policy requires exact base/run provenance, use the authoritative repository watcher; a generic snapshot alone is not enough.

Discover stack conventions from applicable repository instructions and linked local workflow documentation. Follow the discovered branch, issue, validation, monitoring and review requirements; do not assume a particular trunk, provider or remediation procedure.
