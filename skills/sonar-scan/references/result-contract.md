# Local Sonar result contract v1

This skill consumes the versioned `sonar-local-result` contract with `schemaVersion: 1`. The contract is a developer-tooling result format, not a consumer API. A repository-local runner must emit one JSON object for the declared result path and/or stdout, and return the matching stable exit status.

## Stable statuses and runner exit codes

| Exit | Status | Meaning |
| --- | --- | --- |
| `0` | `passed` | Preflight ready, or explicitly submitted isolated analysis passed its quality gate with no actionable findings. |
| `1` | `invalid` | Invalid runner arguments, configuration or contract construction. |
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
- `scope`: `coverage: "full" | "partial" | "unavailable"` and `reports` with `language`, repository-relative `path`, `status: "available" | "missing" | "invalid" | "stale"`, `bytes` and `sha256`.
- `task`: `null` or `id`, `status`, `analysisId`.
- `gate`: `status: "not-evaluated" | "passed" | "failed" | "warning" | "unknown"`, `rawStatus` and `conditions` with `metricKey`, `status`, `actualValue`, `errorThreshold`, `comparator`.
- `findingsStatus: "not-evaluated" | "available" | "unavailable"`, `findingsTotal` equal to the `findings` array length, and findings with `key`, `rule`, `type`, `severity`, optional `impacts`, `file`, `line` (`null` or positive integer), `message` and `link`.
- `diagnostics` with `code`, `severity: "info" | "warning" | "error"`, `message`; and nonempty `limitations`.

Credentials must never appear in arguments, results, diagnostics, logs or retained files. Keep diagnostics bounded and redacted.

## Validator and evaluator behavior

`scripts/sonar_result.py` validates the full schema and semantic invariants without third-party dependencies. It fails closed on missing/bad JSON, unknown contract/version, wrong types or fields, inconsistent status/exit code, mismatched `findingsTotal`, and unsafe fields. The result path must stay within `--repo-root` (default current directory) or be supplied on stdin with `-`; absolute/relative escapes and parent traversal are rejected.

It also checks:

- Expected provenance supplied with `--expected-*` flags: candidate commit/branch, baseline, project, organization, host and target.
- Reserved isolated target shape: a nonempty dash-suffixed namespace prefix followed by `<candidate-sha12>-<12-32 lowercase alphanumeric unique id>`; `main`, `master`, pull-request targets, wrong candidate prefixes and placeholder ids are rejected.
- Full coverage only when every declared report is fresh, available, nonempty, validly digested, repository-relative and complete. Partial, missing, invalid, stale or incomplete reports cannot produce a pass.
- Preflight `passed` only means `preflight-ready` for a clean candidate with full coverage and no analysis claimed. Submit `passed` requires a successful exact task/analysis, passing gate, available findings with zero total, clean candidate and complete coverage.
- Submit `findings` and `gate-failed` require complete coverage, successful task/analysis attribution, matching gate/findings evidence and explicit submission/auth state.
- Runner process exit code must match the contract `exitCode` when supplied.

## Evaluator output and exit codes

The evaluator prints one JSON object with `classification`, `status`, `exitCode`, candidate/project/target, coverage summary, gate, concise findings, diagnostics, limitations and `advisory: true` / `authoritative: false`.

| Exit | Classification examples | Meaning |
| --- | --- | --- |
| `0` | `preflight-ready`, `analysis-passed` | Valid advisory result only; never authoritative PR evidence. |
| `1` | contract/JSON/schema/exit mismatch | Invalid or incompatible result; discard evidence. |
| `2` | `blocked`, `unsafe-target` | Precondition or safety refusal. |
| `3` | `unavailable`, `incomplete-coverage`, `stale-candidate`, `provenance-mismatch` | Unknown, stale, race/timeout or incomplete evidence. |
| `4` | `gate-failed` | Advisory quality gate failed or warning. |
| `5` | `findings` | Advisory analyzer findings require scoped action. |
| `6` | remediation exhausted | Findings remain after the supplied fix-attempt budget. |

Local preflight never establishes pull-request parity: branch analysis, new-code calculations, coverage upload and gate behavior can differ from exact-head PR checks. Always verify authoritative exact-head CI and Sonar results after publication.
