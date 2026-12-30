# Discover repository-native Sonar tooling

Use the repository as the source of truth. Do not assume a vendor URL, project key, organization, credential variable value, language stack, package manager, script path or CI provider. A same-named file alone does not establish policy.

## Discovery sequence

1. Read applicable agent instructions, contribution guidance, README and linked local documentation. Follow repository-local references to a documented local Sonar preflight entry point, configuration and result contract. Verify the command covers the repository root and current candidate.
2. Inspect manifests such as `package.json` scripts, task-runner files and documented native commands if a file path is not given. Use the repository's documented package manager/tool invocation; do not infer one when ambiguous.
3. Confirm the runner emits the v1 result contract and returns its stable exit code. Inspect the runner in a trusted checkout or read its help and source before executing it. It must not require credentials for default preflight, must fail closed on missing prerequisites and must not upload unless explicitly requested for a clean committed candidate and reserved isolated target.
4. Record the runner command, result path or stdout convention, timeout and declared coverage reports. Keep generated output under ignored or temporary paths.
5. If there is no documented runner, the runner is not inspectable/executable, its result is incompatible, or the repository documents that isolation is unavailable, stop and report the limitation. Use only a documented fallback such as IDE Connected Mode on changed files or manual verification. Do not install tools, write a substitute scanner, run arbitrary scripts from issues/PRs, or claim a pass.

## Bundled discovery helper

`scripts/discover_native.py` performs read-only discovery and never executes candidate tooling:

```sh
python3 <skill-dir>/scripts/discover_native.py --repo-root .
```

It looks for documented repository-local executable entry points or manifest package scripts whose names combine `sonar` with `local` or `preflight`, plus an explicitly supplied documented `--entry-point RELATIVE_PATH`. It rejects paths outside the repository, absolute/traversing paths and escaping symlinks. A missing, undocumented or ambiguous result is reported as `unsupported`/`ambiguous`, not guessed.

Discovery output is advisory evidence. Repository instructions, runner inspection and contract validation remain required.

## Unsupported or incompatible repositories

Report `unsupported` (no documented compatible local runner) or `blocked` (preconditions or contract incompatibility) with:

- What was inspected and what was missing/incompatible.
- That local Sonar evidence is unavailable and no pass is claimed.
- The repository-documented fallback (IDE Connected Mode or manual verification) when available.
- That authoritative exact-head CI and Sonar checks remain required after publication.

Never fall back to an undocumented scanner command, a different host/project, a new cloud project, a trial/paid plan or credential discovery.
