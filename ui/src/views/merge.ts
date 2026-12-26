// ── 净效果合并（report_kind = merge）────────────────────────────────────────
// 契约见 docs/formats.md「净效果合并报告」；验证门槛 findings 复用 compare 同构。
import type { MergeData, ReportPayload } from "../types";
import { card, el } from "./shared";
import { renderCompareFindings } from "./compare";

export function renderMerge(root: HTMLElement, payload: ReportPayload): void {
  const data = payload.data as unknown as MergeData;
  const written = data.output?.written ?? false;
  root.appendChild(
    card(
      el("span", "badge kind", `退出码 ${data.exit_code ?? "-"}`),
      el(
        "span",
        "summary-row",
        `产物：${data.output?.path ?? "-"}（${written ? "已落盘" : "未落盘"}）`,
      ),
      el(
        "span",
        "muted",
        `变更集 ${data.changeset?.dir ?? "-"}（${data.changeset?.files ?? 0} 文件，${data.changeset?.statements ?? 0} 语句）`,
      ),
      el(
        "span",
        "muted",
        `上一状态：${data.previous?.kind ?? "-"} ${data.previous?.source ?? ""}（指纹 ${data.previous?.fingerprint ?? "-"}）`,
      ),
    ),
  );
  renderErrors(root, data);
  renderArtifact(root, data);
  renderVerification(root, data);
}

function renderErrors(root: HTMLElement, data: MergeData): void {
  for (const err of data.env_errors ?? []) {
    root.appendChild(
      card(
        el("span", "badge error", "环境/输入错误"),
        el("span", undefined, err),
      ),
    );
  }
}

function renderArtifact(root: HTMLElement, data: MergeData): void {
  const artifact = data.artifact;
  if (!artifact) return;
  const databases = (artifact.databases ?? []).join("、") || "-";
  root.appendChild(
    card(
      el(
        "span",
        "summary-row",
        `净效果：DDL ${artifact.ddl_statements} 条 · 保留 DML ${artifact.dml_statements} 条`,
      ),
      el(
        "span",
        "muted",
        `建表 ${artifact.tables_created} · 改表 ${artifact.tables_altered} · 删表 ${artifact.tables_dropped} · 其他对象 ${artifact.objects_changed} · 涉及库 ${databases}`,
      ),
    ),
  );
  const filtered = data.filtered_dml ?? [];
  if (filtered.length === 0) return;
  const box = card(
    el(
      "span",
      "summary-row",
      `过滤 DML ${filtered.length} 条（作用于终态已不存在的表）`,
    ),
  );
  const table = el("table");
  const head = el("tr");
  ["位置", "原因", "SQL"].forEach((t) =>
    head.appendChild(el("th", undefined, t)),
  );
  table.appendChild(head);
  for (const item of filtered) {
    const row = el("tr");
    row.appendChild(
      el("td", undefined, `${item.source_file} #${item.statement_index}`),
    );
    row.appendChild(el("td", undefined, item.reason));
    row.appendChild(el("td", undefined, item.sql));
    table.appendChild(row);
  }
  box.appendChild(table);
  root.appendChild(box);
}

function renderVerification(root: HTMLElement, data: MergeData): void {
  const verification = data.verification;
  if (!verification) return;
  const badgeClass = verification.passed ? "added" : "error";
  const label = verification.passed ? "验证通过" : "验证不通过";
  const box = card(
    el("span", `badge ${badgeClass}`, label),
    el(
      "span",
      "summary-row",
      `种子 + 产物 ≡ 种子 + 变更集：结构差异 ${verification.structure_differences} · 数据差异 ${verification.data_differences}（数据面：${verification.data_scope ?? "-"}）`,
    ),
  );
  if (verification.note)
    box.appendChild(el("div", "muted", `注：${verification.note}`));
  root.appendChild(box);
  const findings = verification.findings;
  if (!findings) return;
  renderCompareFindings(root, findings.databases ?? {}, findings.data ?? {});
}
