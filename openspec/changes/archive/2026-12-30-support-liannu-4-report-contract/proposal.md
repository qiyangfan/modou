# Proposal

## Why

Liannu 4.0.0 publishes SQL reports as contract 3.0.0 and removes the deprecated `dialect_tier` field. Modou's
shared adapter currently accepts only contract 2.x and requires that field, so Liannu 4.0 reports fail closed
across every optional integration lane.

## What Changes

- Accept supported Liannu SQL report contracts 2.x and 3.x while continuing to reject unknown major versions
  and malformed evidence.
- Keep the `dialect_tier=certified` check for 2.x reports; validate 3.x reports through `dialect_evidence`
  without requiring the removed field.
- Update the CLI help and user-facing compatibility documentation, and add regression coverage for both contract generations.
- Keep Liannu as an opt-in local CLI integration; do not add a Python dependency or network behavior.

### Non-goals

- No changes to Liannu's published report contract or CLI.
- No changes to report interpretation, exit codes, or the behavior when Liannu is not configured.
- No changes to patrol slowlog's independent `workload-analysis/1` contract.

## Capabilities

### New Capabilities

- `liannu-report-compatibility`: Validate supported Liannu SQL report contract generations while preserving
  fail-closed checks for report evidence and structure.

### Modified Capabilities

None.

## Impact

- Affected code: `src/modou/liannu.py`, `src/modou/cli.py`, and their shared adapter and CLI help tests.
- Affected documentation: Liannu CLI setup and compatibility references in `docs/quickstart.md` and `docs/rules.md`.
- Affected decision record: `docs/adr/ADR-0006-tech-stack-python-uv-sqlglot.md` will record the 4.0.0 CLI
  contract update; Liannu remains outside Modou's Python dependency tree (ADR-0006).
- No package dependency or lockfile changes are needed because Liannu is invoked as a user-selected executable.
