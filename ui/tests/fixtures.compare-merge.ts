// compare/merge 样例报告载荷（契约见 docs/formats.md）；与 fixtures.ts 共用挂载约定。
import type { ReportPayload } from "../src/types";

export const comparePayload: ReportPayload = {
  id: "r8",
  kind: "compare",
  version: 1,
  source: "compare.json",
  data: {
    report_version: 1,
    report_kind: "compare",
    exit_code: 1,
    env_errors: [],
    left: { kind: "snapshot", source: "before.json" },
    right: { kind: "live", source: "mysql://u***@host:3306" },
    data_coverage: { status: "compared", scope: "full", note: "" },
    summary: {
      structure_differences: 1,
      data_differences: 1,
      databases_with_findings: 1,
    },
    databases: {
      shop: [
        {
          object_type: "table",
          object_name: "orders",
          category: "changed",
          dimensions: ["columns"],
          details: [
            {
              dimension: "columns",
              path: "status",
              left: "<missing>",
              right: "varchar(16)",
            },
          ],
        },
      ],
    },
    data: {
      shop: [
        {
          table: "orders",
          scope: "full",
          anchor: "primary_key",
          rows_left: 100,
          rows_right: 102,
          added: 2,
          removed: 0,
          changed: 1,
          truncated: true,
          details: [
            { key: "id=42", kind: "added", left: null, right: { id: 42 } },
          ],
          note: "",
        },
      ],
    },
  },
};

export const mergePayload: ReportPayload = {
  id: "r9",
  kind: "merge",
  version: 1,
  source: "merge.json",
  data: {
    report_version: 1,
    report_kind: "merge",
    exit_code: 1,
    env_errors: [],
    output: { path: "out.sql", written: false },
    changeset: { dir: "my-changeset", files: 3, statements: 12 },
    previous: {
      kind: "snapshot",
      source: "prev.json",
      fingerprint: "9f86d081884c7d65",
    },
    artifact: {
      ddl_statements: 4,
      dml_statements: 3,
      databases: ["shop"],
      tables_created: 1,
      tables_altered: 1,
      tables_dropped: 0,
      objects_changed: 0,
    },
    filtered_dml: [
      {
        source_file: "V03__backfill.sql",
        statement_index: 31,
        sql: "UPDATE orders SET status = 'x'",
        reason: "retired_table",
      },
    ],
    verification: {
      passed: false,
      structure_differences: 1,
      data_differences: 0,
      data_scope: "full",
      note: "",
      findings: {
        databases: {
          shop: [
            {
              object_type: "table",
              object_name: "orders",
              category: "changed",
              dimensions: ["columns"],
              details: [
                {
                  dimension: "columns",
                  path: "status",
                  left: "<missing>",
                  right: "varchar(16)",
                },
              ],
            },
          ],
        },
        data: {},
      },
    },
  },
};
