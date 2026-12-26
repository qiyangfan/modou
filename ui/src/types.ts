// 报告载荷类型与 docs/formats.md 对应；前端只读渲染。

export type ReportKind =
  | "verify"
  | "optimize"
  | "lint"
  | "patrol_drift"
  | "patrol_unused_indexes"
  | "patrol_slowlog"
  | "patrol_summary"
  | "compare"
  | "merge";

export interface ReportMeta {
  id: string;
  kind: ReportKind;
  version: number;
  source: string;
}

export interface ReportPayload extends ReportMeta {
  data: Record<string, unknown>;
}

export const KIND_LABELS: Record<ReportKind, string> = {
  verify: "变更验收",
  optimize: "SQL 优化",
  lint: "规则审核",
  patrol_drift: "漂移巡检",
  patrol_unused_indexes: "索引巡检",
  patrol_slowlog: "慢日志聚合",
  patrol_summary: "综合巡检",
  compare: "两态等价",
  merge: "净效果合并",
};

// AI 观点载荷；前端只读呈现。
export interface AiOpinion {
  lane: string;
  subject: string;
  opinion: string;
  source: string;
  model: string;
  status: string;
  degraded_reason: string | null;
}

export interface PatrolSummaryObject {
  database: string;
  object_type: string;
  object_name: string;
  category: string;
}

export interface PatrolSummaryItem {
  database: string;
  table: string;
  index: string;
  status: string;
}

export interface PatrolSummaryTop {
  fingerprint: string;
  count: number;
  query_time_total: number;
  rows_examined_total: number;
}

export interface PatrolSummarySignals {
  drift?: {
    exit_code: number;
    added: number;
    removed: number;
    changed: number;
    objects: PatrolSummaryObject[];
  };
  unused?: {
    exit_code: number;
    uptime_seconds: number | null;
    observe_days: number;
    confirmed_unused: number;
    low_use: number;
    insufficient_data: number;
    redundant: number;
    items: PatrolSummaryItem[];
  };
  slowlog?: {
    exit_code: number;
    entries_parsed: number;
    fingerprints: number;
    top: PatrolSummaryTop[];
  };
}

export interface VerifyDetail {
  dimension: string;
  path: string;
  expected: string;
  actual: string;
}

export interface VerifyConclusion {
  object_type: string;
  object_name: string;
  kind: string;
  dimensions: string[];
  details: VerifyDetail[];
}

export interface OptimizeSuggestion {
  source: string;
  kind: string;
  content: string;
  status: "measured" | "unverified";
  cost_before: number | null;
  cost_after: number | null;
  improvement_pct: number | null;
  rows_before: { table: string; rows: number; access_type: string }[];
  rows_after: { table: string; rows: number; access_type: string }[];
  actual_time_before_ms: number | null;
  actual_time_after_ms: number | null;
  reason: string | null;
  side_effects: { kind: string; message: string }[];
}

export interface OptimizeStatement {
  index: number;
  database: string | null;
  sql: string;
  baseline: {
    cost: number | null;
    tables: { table: string; rows: number; access_type: string }[];
    actual_time_ms: number | null;
  };
  findings: { code: string; message: string }[];
  suggestions: OptimizeSuggestion[];
}

export interface LintHit {
  rule_id: string;
  level: string;
  file: string;
  line: number;
  message: string;
  suggestion: string;
}

export interface PatrolDriftConclusion {
  object_type: string;
  object_name: string;
  category: string;
  dimensions: string[];
  details: VerifyDetail[];
}

export interface PatrolUsage {
  database: string;
  table: string;
  index_name: string;
  columns: string[];
  status: string;
  count_star: number;
  daily_average: number | null;
  table_share_pct: number | null;
  drop_statement: string | null;
  note: string;
}

export interface PatrolSlowlogTop {
  fingerprint: string;
  count: number;
  query_time_total: number;
  query_time_max: number;
  rows_examined_total: number;
  sample: string;
}

// 两态等价（report_kind = compare，契约见 docs/formats.md）：取值键为 left/right，
// 不得复用 verify 的 expected/actual 措辞（ADR-0011）。
export interface CompareDetail {
  dimension: string;
  path: string;
  left: unknown;
  right: unknown;
}

export interface CompareConclusion {
  object_type: string;
  object_name: string;
  category: string;
  dimensions: string[];
  details: CompareDetail[];
}

export interface CompareDataDetail {
  key: string;
  kind: string;
  left: unknown;
  right: unknown;
}

export interface CompareTableFinding {
  table: string;
  scope: string;
  anchor: string;
  rows_left: number;
  rows_right: number;
  added: number;
  removed: number;
  changed: number;
  truncated: boolean;
  details: CompareDataDetail[];
  note: string;
}

export interface CompareData {
  exit_code: number;
  env_errors: string[];
  left: { kind: string; source: string };
  right: { kind: string; source: string };
  data_coverage: { status: string; scope: string | null; note: string };
  summary: {
    structure_differences: number;
    data_differences: number;
    databases_with_findings: number;
  };
  databases: Record<string, CompareConclusion[]>;
  data: Record<string, CompareTableFinding[]>;
}

// 净效果合并（report_kind = merge，契约见 docs/formats.md）。
export interface MergeFilteredDml {
  source_file: string;
  statement_index: number;
  sql: string;
  reason: string;
}

export interface MergeData {
  exit_code: number;
  env_errors: string[];
  output: { path: string; written: boolean };
  changeset: { dir: string; files: number; statements: number };
  previous: { kind: string; source: string; fingerprint: string };
  artifact: {
    ddl_statements: number;
    dml_statements: number;
    databases: string[];
    tables_created: number;
    tables_altered: number;
    tables_dropped: number;
    objects_changed: number;
  };
  filtered_dml: MergeFilteredDml[];
  verification: {
    passed: boolean;
    structure_differences: number;
    data_differences: number;
    data_scope: string;
    note: string;
    findings: {
      databases?: Record<string, CompareConclusion[]>;
      data?: Record<string, CompareTableFinding[]>;
    } | null;
  };
}
