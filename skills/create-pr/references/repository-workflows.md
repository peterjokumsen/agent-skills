# Repository convention examples

Read the active repo instructions; this is illustrative, not a registry of hard-coded repo policies.

## MemoryWell

The canonical workflow is .agents/workflows/implement.md with .agents/workflows/validate.md, docs/STACKED_PRS.md, docs/REMEDIATION.md, root AGENTS.md and the agent-ci-validation skill. Read the issue, plan, scope, dependencies and delivery epic; follow the authorized milestone/handover requirements. Independent branch from latest origin/main; feat/<issue>-<slug> or fix/<issue>-<slug>. Conventional Commits, imperative, max 72 chars. For local validation use documented affected Nx targets and NX_NO_CLOUD=true by default. One issue-scoped PR per phase, no unrelated files.

For dependent stacks use gh stack (init/add/submit or push and link) as documented. Do not guess extension flags; check gh stack help, and if unavailable use only a documented allowed fallback or request owner decision. Record dependency, stack position, base/head refs and SHAs and validation evidence. Intermediate Refs #n; Closes #n only when complete work reaches default branch. Use human-only merge. Monitor every current layer with ci_pr-watch after full stack is prepared; Required and SonarCloud Code Analysis both must genuinely succeed. Respect persisted three-attempt remediation cap and earliest owning layer. Observe early layers without blocking implementation if required.

## Other repositories

- A repository may prescribe prep-commit / prep-push commands or package-manager scripts: inspect their definitions and documented invocation, and use them in the required order. Do not guess command names or replace them with unrelated generic tooling.
- Prefer official PR templates and title rules. If several templates apply or issue/stack relationship is unclear, ask. Otherwise use the layout seen in recent comparable PRs; if none, use Summary, Testing, and linked issue where applicable.
- If no explicit stack tool is prescribed, a genuine child can target the parent branch using gh pr create --base PARENT, provided repository policy allows it. Verify that CI triggers on that base. No assumption that all repos use main, Nx, Sonar, conventional commits or a three-attempt cap.

## GitHub stacked PRs (gh stack)

Illustrative generic flow; repository policy and installed tooling take precedence.

- Detect availability with `gh stack --version`. If unavailable or not prescribed, request owner decision before publishing a stack.
- Create/adopt layers bottom-to-top: `gh stack init layer-one layer-two layer-three` (use `--base <trunk>` for non-default trunk). Add a top layer later with `gh stack add <branch>` (optionally `-Am "message"`).
- Publish: `gh stack submit` (interactive) or `gh stack submit --auto` (non-interactive; new PRs draft unless `--open`). Push only with `gh stack push`.
- Link existing branches/PRs without local tracking: `gh stack link <bottom> <next> ...` (bottom to top), with `--base` and `--open` as needed; grow an existing stack by passing its stack number first.
- Inspect with `gh stack view` / `gh stack view --json`. Record stack number, position, dependency, base/head refs and SHAs, and validation evidence.
- Intermediate layers reference with `Refs #n`; use `Closes #n` only when the complete stack reaches the default branch.
- Monitor every open layer in dependency order at convergence; do not treat an intermediate PR as complete merely because it is open.
