# Tasks

## 1. Shared report validation

- [x] 1.1 Add regression cases for valid Liannu report contracts 2.x and 3.x plus unsupported major versions,
      missing version-specific fields, and invalid dialect evidence; verify the new cases fail against the current
      adapter.
- [x] 1.2 Update shared SQL report validation to accept contract majors 2 and 3 with version-specific dialect
      field checks; verify `uv run pytest tests/optimize/test_liannu_client.py tests/optimize/test_external_gate.py
tests/changeset/test_pack_advisory.py tests/lint/test_external_advisory.py` passes.
- [x] 1.3 Verify Liannu 4.0.0 `check` and `analyze` output against real Modou pack/lint/optimize CLI runs; confirm
      the SQL report is accepted before optimize's shadow-container step.

## 2. Compatibility documentation

- [x] 2.1 Update the Liannu version references in the quickstart, rules guide, and ADR-0006 to document contract
      2.x/3.x support and the CLI-only integration; verify the documentation no longer claims only contract 2.x is
      supported.
- [x] 2.2 Update `pack`, `lint`, and `optimize` help to say SQL report contract 2.x/3.x and identify patrol by
      `workload-analysis/1`; specify patrol's independent workload contract and verify the corresponding CLI help
      test passes.
