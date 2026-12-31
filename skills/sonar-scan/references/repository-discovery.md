# Discover repository-native Sonar tooling

Use the repository as the source of truth. Do not assume a vendor URL, project key, organization, credential variable value, language stack, package manager, script path or CI provider. A same-named file alone does not establish policy.

## Discovery sequence

1. Read applicable agent instructions, contribution guidance, README and linked local documentation. Follow repository-local references to a documented wrapper around the pinned shared `sonar-local` binary, its configuration and canonical v1 result contract. Verify the wrapper covers the repository root and current candidate.
2. Inspect manifests such as `package.json` scripts, task-runner files and documented native commands if a file path is not given. Use the repository's documented package manager/tool invocation; do not infer one when ambiguous.
3. Verify the repository documents the exact pinned binary version and how the wrapper enforces it. Before trusting the wrapper, confirm its documented checksum/install/version-check evidence (`sonar-local --version` must match the pinned version) and read [shared-binary.md](shared-binary.md). A wrapper around an unpinned or unavailable binary is unsupported; never substitute floating references or an older contract parser.
4. Confirm the wrapper emits the canonical `sonar-local-result` v1 contract and returns its stable exit code. Inspect the wrapper in a trusted checkout or read its help and source before executing it. It must not require credentials for default preflight, must fail closed on missing prerequisites and must not upload unless explicitly requested for a clean committed candidate and reserved isolated target. The wrapper and pinned binary own scanner/tool installation, API behavior and attribution; do not add a duplicate scanner, API client or tool installation engine to the skill or repository.
5. Record the wrapper command, result path or stdout convention, timeout and declared coverage reports. Keep generated output under ignored or temporary paths.
6. If there is no documented wrapper, the wrapper or binary version is unavailable/mismatched, its result is incompatible, or the repository documents that isolation is unavailable, stop and report the limitation. Use only a documented fallback such as IDE Connected Mode on changed files or manual verification. Do not install tools, write a substitute scanner, run arbitrary scripts from issues/PRs, or claim a pass.

## Bundled discovery helper

`scripts/discover_native.py` performs read-only discovery and never executes candidate tooling:

```sh
python3 <skill-dir>/scripts/discover_native.py --repo-root .
```

It looks for documented repository-native executable wrappers or manifest package scripts whose names combine `sonar` with `local` or `preflight`, plus an explicitly supplied documented `--entry-point RELATIVE_PATH`. It rejects paths outside the repository, absolute/traversing paths and escaping symlinks. A missing, undocumented or ambiguous result is reported as `unsupported`/`ambiguous`, not guessed. The helper does not install, execute or verify the binary; exact version checks and canonical v1 validation remain required.

Discovery output is advisory evidence. Repository instructions, wrapper inspection, exact binary version verification and contract validation remain required.

## Unsupported or incompatible repositories

Report `unsupported` (no documented compatible wrapper) or `blocked` (preconditions, binary pin/version or contract incompatibility) with:

- What was inspected and what was missing/incompatible, including any unavailable pinned binary version check.
- That local Sonar evidence is unavailable and no pass is claimed.
- The repository-documented fallback (IDE Connected Mode or manual verification) when available.
- That authoritative exact-head CI and Sonar checks remain required after publication.

Never fall back to an undocumented scanner command, a different host/project, a new cloud project, a trial/paid plan or credential discovery.
