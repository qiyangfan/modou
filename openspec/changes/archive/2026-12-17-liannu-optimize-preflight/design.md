# Design

## Context

See `proposal.md` for motivation and `specs/sql-optimize/spec.md` for observable behavior.
`run_optimize` is the shared kernel entry for CLI and MCP. Input validation and candidate analysis happen
before shadow MySQL starts; `sqlglot` remains the optimizer's parser.

## Goals / Non-Goals

**Goals:**

- Run an explicitly configured Liannu executable on each validated SELECT before any shadow environment starts.
- Keep the same result and deterministic failure behavior through CLI and MCP.
- Avoid adding a Python package dependency or invoking the preflight from lint.

**Non-Goals:**

- Preflight UPDATE/DELETE, DDL, lint inputs, or SQL that optimize rejects before analysis.
- Use Liannu findings to generate candidates, judge optimization results, or change AI opinions.
- Make preflight mandatory when the executable is not configured.

## Decisions

1. **Optional executable path on the shared kernel call.** `run_optimize` receives `liannu_bin: str | None`;
   CLI exposes `--liannu-bin` and MCP exposes the matching argument. A path enables the feature, while `None`
   preserves current behavior. The kernel owns the subprocess adapter so both surfaces remain thin and in parity.
2. **Use the public JSON CLI contract.** Invoke `check --dialect mysql --format json` with SQL on stdin,
   no shell, bounded timeout, and captured output. This works with the local Liannu build and does not require
   a PyPI release or a second Python dependency.
3. **Preflight after deterministic input validation, before shadow startup.** Existing SQLGlot parsing still
   rejects unsupported roots and verifies snapshot coverage. Liannu runs only for analyses marked SELECT.
   Its `BLOCKED` verdict becomes an optimize input error; `ERROR`, malformed JSON, command failure, or timeout
   becomes an environment error. All terminate with exit code 2.
4. **Keep the trust boundary narrow.** Liannu adds a security gate only. The parser and optimizer output still
   come from sqlglot and the candidate/evidence pipeline. ADR-0006 will explicitly record this scoped second parser.

## Risks / Trade-offs

- [Executable and kernel versions can differ] → Parse stable report fields and reject unknown verdicts or
  mismatched exit status.
- [A slow or stuck executable could delay optimize] → Apply a short fixed timeout and return a deterministic
  environment error.
- [The optional command may not exist on PATH] → Only invoke an explicitly supplied path; report missing
  executables only when the user enabled the feature.

## Migration Plan

1. Add failure-first unit coverage for PASS, BLOCKED, ERROR, malformed output, timeout, and the no-call path.
2. Wire the kernel option through CLI and MCP, keeping existing defaults unchanged.
3. Run tests and local CLI smoke checks with Liannu 2.0; do not publish either package.
