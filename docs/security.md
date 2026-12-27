# Security scanning

## Snyk (optional)

This repository includes an optional `snyk` job in `.github/workflows/ci.yml`.
It only runs when the `SNYK_TOKEN` repository secret is configured, so forks and
pull requests without that secret skip it without failing CI.

### Setup

1. Create a Snyk account and obtain an API token.
2. Add it as a repository secret named `SNYK_TOKEN` (Settings → Secrets and variables → Actions).
3. The scan uses `snyk code test --severity-threshold=high` and is currently
   non-blocking (`continue-on-error: true`) while findings are triaged.

### Notes

- Skill-content warnings such as Snyk W011 (third-party content exposure) are
  addressed in the skill text itself via explicit untrusted-content guardrails;
  Snyk Code scans the repository's Python and configuration files.
- To make the scan blocking, remove `continue-on-error` and lower the severity
  threshold after triaging existing findings.
- Do not commit tokens or enable auto-merge based on scan results.
EOF