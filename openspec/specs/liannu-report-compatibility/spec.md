# liannu-report-compatibility Specification

## Purpose

This capability lets Modou safely consume supported SQL reports from the optional Liannu command-line engine as
its report contract evolves. It preserves evidence checks and rejects unsupported or malformed reports.

## Requirements

### Requirement: Supported SQL report contract versions

When a user configures the external SQL engine, Modou SHALL accept SQL reports with contract major version 2 or
3, and SHALL validate the dialect evidence fields required by that version. Reports with another major version
or invalid evidence SHALL be treated as an unavailable or incompatible engine result.

#### Scenario: Contract version 2 report

- **GIVEN** the external engine returns a structurally valid SQL report with contract version 2.x,
  `dialect_tier` set to `certified`, and `dialect_evidence` set to `A` or `B`
- **WHEN** Modou validates the report
- **THEN** it accepts the report and continues the configured integration flow

#### Scenario: Contract version 3 report

- **GIVEN** the external engine returns a structurally valid SQL report with contract version 3.x, a supported
  dialect, and `dialect_evidence` set to `A` or `B`, with no `dialect_tier` field
- **WHEN** Modou validates the report
- **THEN** it accepts the report and continues the configured integration flow

#### Scenario: Unsupported version or invalid evidence

- **GIVEN** the external engine returns an unsupported contract major version, missing required report structure,
  or evidence fields that do not meet that version's requirements
- **WHEN** Modou validates the report
- **THEN** it rejects the report as an unavailable or incompatible engine result and does not treat it as a successful check

### Requirement: Existing SQL report integration behavior

Supporting additional SQL report contract versions SHALL preserve Modou's existing behavior when the external
engine is configured, including verdict, statement count, report envelope, exit-code handling, and all SQL-report
lanes that share the report validation. When the engine is not configured, behavior SHALL remain unchanged.

#### Scenario: Valid report used across integration lanes

- **GIVEN** a supported report passes version-specific validation
- **WHEN** a configured lint, changeset, or optimize integration consumes it
- **THEN** the lane applies its existing behavior and exit-code rules without changing report meaning

#### Scenario: Patrol uses its independent workload contract

- **GIVEN** a user configures Liannu for patrol slowlog analysis
- **WHEN** Modou runs the patrol integration
- **THEN** it continues to use `workload-analysis/1` without applying SQL report contract validation

#### Scenario: Engine not configured

- **GIVEN** the user does not configure the external engine
- **WHEN** the user runs a Modou command
- **THEN** the command follows its existing behavior without invoking the engine
