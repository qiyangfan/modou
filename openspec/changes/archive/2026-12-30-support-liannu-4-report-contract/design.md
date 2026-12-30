# Design

## Context

The shared adapter validates Liannu SQL reports before they reach opt-in integrations. It currently assumes report
contract 2.x and includes `dialect_tier` in the common required-field set. Liannu 4.0.0 emits contract 3.x and
removed that deprecated field while retaining `dialect_evidence` (ADR-0006 keeps Liannu as an external CLI).

## Goals / Non-Goals

**Goals:**

- Validate contract 2.x and 3.x reports according to their version-specific dialect fields.
- Preserve the existing subprocess boundary, envelope validation, and fail-closed handling for malformed reports.
- Make the supported CLI contract range clear in user documentation.
- Make each CLI help description name the contract its lane actually consumes.

**Non-Goals:**

- Add a package dependency, change invocation commands, or add network access.
- Change the meaning of Liannu verdicts or Modou lane exit codes.

## Decisions

- Parse and accept only supported major versions 2 and 3. Keep `dialect_tier=certified` mandatory for 2.x; do not
  require it for 3.x. This retains existing 2.x behavior while recognizing the 4.0.0 report shape. Reject other
  majors instead of guessing compatibility from field overlap.
- Require `dialect_evidence` to be one of the documented values `A` or `B` for both versions. The field is already
  required by the current adapter; validating its value makes the existing evidence boundary explicit. The
  alternative—accepting any present value—would allow an invalid evidence claim through.
- Keep validation in the shared CLI adapter so all consumers get the same compatibility behavior. Do not add an
  engine-version check: the report's own contract major is the compatibility boundary, and `engine_version` can
  evolve independently.
- Cover each supported generation and rejection cases in shared adapter tests; update CLI help, the quickstart,
  and rules documentation. Identify patrol by its independent `workload-analysis/1` contract. Do not pin an
  executable version because users select the local CLI path themselves.

## Risks / Trade-offs

- [Risk] A future Liannu contract may remain field-compatible but use an unknown major → Reject it until
  Modou explicitly reviews and supports that contract.
- [Risk] Some old 2.x report might contain a nonstandard evidence string → It will now be rejected as malformed;
  valid documented 2.x reports remain supported.

## Migration Plan

No data migration is required. Users with Liannu 4.0.0 can continue using the same `--liannu-bin` configuration
after upgrading Modou. Rollback is a Modou code rollback; users needing the old Modou version can continue using
Liannu versions that emit its accepted 2.x report shape.
