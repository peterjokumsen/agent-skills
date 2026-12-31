# Local Sonar result contract v1

This skill consumes the canonical `sonar-local-result` contract with `schemaVersion: 1`, as published with an exact shared-binary release. It is a developer-tooling result format, not a consumer API. The repository-native wrapper around the pinned shared binary must emit one JSON object for the declared result path and/or stdout, and return the matching stable exit status.

There is no v2 contract, dual-version selection or legacy pre-release compatibility requirement. Reject unknown contract names or versions rather than selecting a parser or rewriting fields.

## Stable statuses and runner exit codes

| Exit | Status | Meaning |
| --- | --- | --- |
| `0` | `passed` | Preflight ready, or explicitly submitted isolated analysis passed its quality gate with no actionable findings. |
| `1` | `invalid` | Invalid wrapper arguments, configuration or contract construction. |
| `2` | `blocked` | Policy/precondition refusal such as dirty candidate, missing/rejected auth, invalid/colliding target, wrong host/project, or isolation unavailable. |
| `3` | `unavailable` | Missing/invalid/partial/stale coverage, unavailable scanner/tool/API/timeout, failed/unknown task, stale or racing analysis attribution, incomplete findings pages or unknown gate/findings evidence. |
| `4` | `gate-failed` | The exact submitted analysis has a failed or warning quality gate; findings may also be present. |
| `5` | `findings` | The quality gate passed but actionable analyzer findings were returned for the isolated target. |

When several failures apply, the runner uses deterministic precedence: `invalid` > `blocked` > `unavailable` > `gate-failed` > `findings` > `passed`.

## Required result shape

The top-level JSON object has no extra properties and requires:

- `schemaVersion: 1`, `contract: "sonar-local-result"`, `mode: "preflight" | "submit"`, `status`, matching `exitCode`, `advisory: true` and an RFC 3339 `generatedAt`.
- `candidate`: `commitSha`, `branch`, `clean`, and `baseline` with `branch` and `commitSha`.
- `project`: `key`, `organization`, `hostUrl`, `targetBranch`, `namespacePrefix`.
- `submission`: `requested`, `uploadAttempted`, `authConfigured`.
- `scope`: `coverage: "full" | "partial" | "unavailable"` and `reports` with `language`, `format`, repository-relative `path`, `status: "available" | "missing" | "invalid" | "stale"`, `bytes` and `sha256`.
- Coverage language/format matrix: `go` + `go-coverprofile`; `javascript` or `typescript` + `lcov`; `python` + `cobertura`. Relabeling or unknown languages/formats is rejected. A repository declares only its applicable reports; multiple reports may share a language when their paths are distinct, and duplicate report paths are rejected. Full coverage requires every declared report to be available, not every language.
- `capability`: `plan`, `projectVisibility`, `analysisMode` and `branchAnalysis` with the canonical evidence enums. Offline preflight cannot establish cloud capability and records all capability fields as `not-evaluated`; do not require capability evidence to plan or run preflight. The pinned shared CLI verifies capability immediately before uploading, and submitted analysis results must carry coherent `ci-based`/eligible capability for an eligible plan (for an `OSS` plan, a verified public project); otherwise the CLI blocks upload or the evaluator rejects the claim.
- `task`: `null` or `id`, `status`, `analysisId` and optional `revision`. When present, `task.revision` must be a lowercase 40-character commit SHA equal to `candidate.commitSha`. Evaluated gate/findings evidence requires a nonempty `analysisId` and verified `task.revision` matching the exact candidate; task evidence is required before gate/findings evidence.
- `gate`: `status: "not-evaluated" | "passed" | "failed" | "warning" | "unknown"`, `rawStatus` and `conditions` with `metricKey`, `status`, `actualValue`, `errorThreshold`, `comparator`.
- `findingsStatus: "not-evaluated" | "available" | "unavailable"`, `findingsTotal` equal to the `findings` array length, and findings with `key`, `rule`, `type`, `severity`, optional `impacts`, safe repository-relative `file`, `line` (`null` or positive integer), `message` and `link`.
- `diagnostics` with nonempty `code`, `message` and `severity: "info" | "warning" | "error"`; and nonempty `limitations`.

Credentials must never appear in arguments, results, diagnostics, logs or retained files. Keep diagnostics bounded and redacted.

## Validator and evaluator behavior

`scripts/sonar_result.py` validates the full canonical v1 shape and semantic invariants without third-party dependencies. It fails closed on missing/bad/trailing JSON, unknown contract/version, wrong types or extra fields, status/exit mismatch, findingsTotal mismatch, unsafe paths or links, invalid coverage state/format/digest, incoherent capability evidence, task revision/attribution mismatch and missing diagnostic fields. The result path must stay within `--repo-root` (default current directory) or be supplied on stdin with `-`; absolute/relative escapes and parent traversal are rejected.

It also checks:

- Expected provenance supplied with `--expected-*` flags: candidate commit/branch, baseline, project, organization, host and target.
- Reserved isolated target shape: a nonempty dash-suffixed namespace prefix followed by `<candidate-sha12>-<12-32 lowercase alphanumeric unique id>`; `main`, `master`, pull-request targets, wrong candidate prefixes and placeholder ids are rejected.
- `scope.coverage` matches the declared reports (`full` only when all declared reports are available; `partial` or `unavailable` otherwise). Full coverage still requires every report path, byte count and digest to be valid; partial, missing, invalid, stale or duplicate-path coverage cannot produce a pass, while distinct paths for multiple reports of the same language are supported.
- Preflight `passed` only means `preflight-ready` for a clean candidate with full coverage and no analysis, upload, gate, findings or cloud capability claimed. Preflight results must not carry task/gate/findings evidence.
- Submit `passed` requires a successful exact task/analysis with verified revision matching the candidate, passing gate, available findings with zero total, clean candidate, complete coverage, explicit submission/auth state and the eligible capability evidence produced by the shared CLI's pre-upload verification.
- Submit `findings` and `gate-failed` require complete coverage, successful task/analysis attribution with verified revision, matching gate/findings evidence, explicit submission/auth state and the shared CLI's verified eligible capability evidence. Blocked/unavailable evidence never becomes a pass.
- Runner process exit code must match the contract `exitCode` when supplied.

## Evaluator output and exit codes

The evaluator prints one JSON object with `classification`, `status`, `exitCode`, candidate/project/target, capability, coverage summary, gate, task evidence, concise findings, diagnostics, limitations and `advisory: true` / `authoritative: false`.

| Exit | Classification examples | Meaning |
| --- | --- | --- |
| `0` | `preflight-ready`, `analysis-passed` | Valid advisory result only; never authoritative PR evidence. |
| `1` | contract/JSON/schema/exit mismatch | Invalid or incompatible result; discard evidence. |
| `2` | `blocked`, `unsafe-target` | Precondition or safety refusal, including ineligible plan/visibility/analysis mode. |
| `3` | `unavailable`, `incomplete-coverage`, `stale-candidate`, `provenance-mismatch` | Unknown, stale, race/timeout, capability-ineligible or incomplete evidence. |
| `4` | `gate-failed` | Advisory quality gate failed or warning. |
| `5` | `findings` | Advisory analyzer findings require scoped action. |
| `6` | remediation exhausted | Findings remain after the supplied fix-attempt budget. |

Local preflight never establishes pull-request parity: branch analysis, new-code calculations, coverage upload and gate behavior can differ from exact-head PR checks. Always verify authoritative exact-head CI and Sonar results after publication.
