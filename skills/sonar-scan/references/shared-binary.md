# Pin, verify and discover the shared local runner

This skill orchestrates a repository-native wrapper around a shared `sonar-local`
binary pinned to one exact release. It does not embed a scanner, Sonar API
client, coverage parser or tool installation engine, and it must not copy
scanner logic into the consumer repository.

## Safe pinning, installation and version verification

Repository documentation owns installation and the wrapper. When verifying or
documenting a pin, follow the repository's exact instructions and fail closed if
any step cannot be verified:

1. Choose one published, non-draft, non-prerelease tag or version from the exact
   release being adopted. Do not use a floating default branch, `latest`, a
   mutable asset, a range, or an older contract parser. Record the selected
   version in the repository documentation or wrapper.
2. Download the platform archive and its matching checksum file from the same
   release. Verify the checksum before extracting; reject missing, mismatched or
   ambiguous checksums.
3. Inspect the archive listing before extraction: reject absolute paths, parent
   traversal, unexpected entries and links. Extract only the expected binary in
   an isolated location and do not overwrite unrelated files.
4. Run the extracted binary's version check and require an exact match with the
   pinned version (`sonar-local --version` normally prints
   `sonar-local <pinned-version>`). Also check its documented help if the
   wrapper depends on specific flags. Treat a missing, stale or mismatched
   version as unavailable/blocked.
5. Read the documentation and canonical `contracts/sonar-local/v1/result.schema.json`
   at that exact tag, including any published digest manifest, before adopting
   the result contract. Do not use the schema from another branch or version.

The canonical contract is `sonar-local-result` schema version 1 only. There is
no v2, dual-contract or legacy-version selection in this skill. Do not add
compatibility fallbacks that accept the earlier pre-release shape.

## Discover the repository-native wrapper

1. Read repository instructions, contribution guidance, README and linked local
   documentation to find the documented wrapper entry point, configuration and
   result path or stdout convention. Do not assume repository names, project or
   organization keys, host URLs, credential variable values, language stacks,
   package managers or CI providers.
2. Confirm the wrapper invokes the pinned shared binary (or a documented pinned
   source install of the same version) and owns scanner/tool download, cache,
   Sonar API calls, capability checks, target safety, polling, attribution and
   result writing. The skill must not duplicate any of those engines. Offline
   preflight records capability as `not-evaluated`; the pinned shared binary
   verifies plan/project/visibility/analysis-mode capability immediately before
   any explicit upload and blocks when eligibility cannot be established.
3. Inspect the wrapper in a trusted checkout or read its documented help before
   executing it. Default preflight must not require credentials, download tools
   or upload data; cloud submission must stay explicitly opt-in and fail closed
   on missing prerequisites or unsafe isolated targets.
4. Verify the wrapper's documented exact binary version check before relying on
   its output. If no documented wrapper, pinned version, checksum verification,
   exact version check or canonical v1 contract is available, report
   `unsupported` or `blocked` and use only a repository-documented fallback such
   as IDE Connected Mode or manual verification. Never claim a pass, invent a
   scanner command or install tooling from this skill.

## Packaging and release boundary

- Keep repository instructions authoritative for install location, wrapper name,
  configuration path, native coverage commands and local validation commands.
- Keep the wrapper repository-owned and portable; do not hardcode personal
  repository paths, keys, hosts or credentials in the skill or wrapper.
- Consumer repositories provide only normal coverage preparation, local wrapper
  configuration and project configuration; the shared binary owns scanner
  pinning, checksum verification, Sonar API behavior and isolated snapshot
  handling.
