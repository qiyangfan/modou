// ── 两态等价（report_kind = compare）────────────────────────────────────────
// 契约见 docs/formats.md「两态等价报告」；取值键为 left/right（ADR-0011）。
import type {
  CompareConclusion,
  CompareData,
  CompareTableFinding,
  ReportPayload,
} from "../types";
import {
  CATEGORY_LABELS,
  card,
  el,
  renderGroupedByDatabase,
  threeColTable,
} from "./shared";

const COVERAGE_COMPARED = "compared";

const SCOPE_LABELS: Record<string, string> = {
  full: "全表逐行",
  sample: "采样行对照",
};

export function renderCompare(root: HTMLElement, payload: ReportPayload): void {
  const data = payload.data as unknown as CompareData;
  renderHeader(root, data);
  renderErrors(root, data);
  renderStructure(root, data.databases ?? {});
  renderData(root, data.data ?? {});
}

export function renderCompareFindings(
  root: HTMLElement,
  databases: Record<string, CompareConclusion[]>,
  dataFindings: Record<string, CompareTableFinding[]>,
): void {
  // merge 验证门槛的 findings 复用同一形状（docs/formats.md）。
  renderStructure(root, databases);
  renderData(root, dataFindings);
}

function renderHeader(root: HTMLElement, data: CompareData): void {
  root.appendChild(
    card(
      el("span", "badge kind", `退出码 ${data.exit_code ?? "-"}`),
      el(
        "span",
        "summary-row",
        `结构差异 ${data.summary?.structure_differences ?? 0} · 数据差异 ${
          data.summary?.data_differences ?? 0
        } · 涉及库 ${data.summary?.databases_with_findings ?? 0}`,
      ),
      el(
        "span",
        "muted",
        `左态 ${data.left?.kind ?? "-"} ${data.left?.source ?? ""} · 右态 ${data.right?.kind ?? "-"} ${
          data.right?.source ?? ""
        }`,
      ),
      el("span", "muted", `数据面：${coverageText(data.data_coverage)}`),
    ),
  );
}

function coverageText(coverage: CompareData["data_coverage"]): string {
  const c = coverage ?? { status: "not_examined", scope: null, note: "" };
  const compared = c.status === COVERAGE_COMPARED;
  const scope = c.scope ? (SCOPE_LABELS[c.scope] ?? c.scope) : "";
  if (compared) {
    return `已对照（${scope}${c.note ? `；${c.note}` : ""}）`;
  }
  return `未对照${c.note ? `（${c.note}）` : ""}`;
}

function renderErrors(root: HTMLElement, data: CompareData): void {
  for (const err of data.env_errors ?? []) {
    root.appendChild(
      card(
        el("span", "badge error", "环境/输入错误"),
        el("span", undefined, err),
      ),
    );
  }
}

function renderStructure(
  root: HTMLElement,
  databases: Record<string, CompareConclusion[]>,
): void {
  renderGroupedByDatabase(root, databases, { renderOne: conclusionCard });
}

function conclusionCard(conclusion: CompareConclusion): HTMLElement {
  const badgeClass =
    conclusion.category === "added"
      ? "added"
      : conclusion.category === "removed"
        ? "removed"
        : "changed";
  const badge = el(
    "span",
    `badge ${badgeClass}`,
    CATEGORY_LABELS[conclusion.category] ?? conclusion.category,
  );
  return card(
    badge,
    el(
      "strong",
      undefined,
      `${conclusion.object_type} ${conclusion.object_name}`,
    ),
    el("div", "muted", `维度：${(conclusion.dimensions ?? []).join("、")}`),
    compareTable(conclusion.details ?? []),
  );
}

function compareTable(
  details: { dimension: string; path: string; left: unknown; right: unknown }[],
): HTMLElement {
  return threeColTable(
    details.map((d) => [
      `${d.dimension} ${d.path}`,
      stringify(d.left),
      stringify(d.right),
    ]),
    ["维度/路径", "左态", "右态"],
  );
}

function renderData(
  root: HTMLElement,
  data: Record<string, CompareTableFinding[]>,
): void {
  renderGroupedByDatabase(root, data, {
    renderOne: dataCard,
    titlePrefix: "数据面 库",
  });
}

function dataCard(finding: CompareTableFinding): HTMLElement {
  const scope = SCOPE_LABELS[finding.scope] ?? finding.scope;
  const cardNode = card(
    el("span", "badge changed", "数据差异"),
    el("strong", undefined, finding.table),
    el(
      "span",
      "summary-row",
      `增 ${finding.added} · 删 ${finding.removed} · 改 ${finding.changed}（行数 ${finding.rows_left} → ${finding.rows_right}；${scope}；锚点 ${finding.anchor}）`,
    ),
  );
  if (finding.note)
    cardNode.appendChild(el("div", "muted", `注：${finding.note}`));
  if (finding.truncated) {
    cardNode.appendChild(
      el(
        "div",
        "muted",
        `明细截断：仅展示前 ${finding.details.length} 条，计数为全量口径`,
      ),
    );
  }
  const table = el("table");
  const head = el("tr");
  ["键", "类别", "左态", "右态"].forEach((t) =>
    head.appendChild(el("th", undefined, t)),
  );
  table.appendChild(head);
  for (const d of finding.details ?? []) {
    const row = el("tr");
    row.appendChild(el("td", undefined, d.key));
    row.appendChild(el("td", undefined, d.kind));
    row.appendChild(el("td", undefined, stringify(d.left)));
    row.appendChild(el("td", undefined, stringify(d.right)));
    table.appendChild(row);
  }
  cardNode.appendChild(table);
  return cardNode;
}

function stringify(value: unknown): string {
  if (value === null || value === undefined) return "<missing>";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}
