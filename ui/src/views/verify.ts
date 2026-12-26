// ── 变更验收 ────────────────────────────────────────────────────────────────
import type { ReportPayload, VerifyConclusion } from "../types";
import {
  card,
  detailCard,
  el,
  errorCard,
  renderErrorList,
  renderGroupedByDatabase,
} from "./shared";

interface VerifyData {
  exit_code: number;
  summary: Record<string, number>;
  env_errors: string[];
  input_errors?: string[];
  replay_error: {
    statement_index: number;
    error_code: number;
    error_message: string;
    sql: string;
  } | null;
  pack_warnings: {
    source_file: string;
    statement_index: number;
    kind: string;
    level: string;
    message: string;
  }[];
  databases: Record<string, VerifyConclusion[]>;
}

// 结论 kind 三元组：标签 + 徽章样式，单源供所有渲染点消费。
const CONCLUSION_KINDS: Record<string, { label: string; badgeClass: string }> =
  {
    missing_execution: { label: "漏执行", badgeClass: "removed" },
    wrong_execution: { label: "错执行", badgeClass: "error" },
    historical_drift: { label: "历史漂移", badgeClass: "changed" },
  };

function conclusionBadge(kind: string): HTMLElement {
  const spec = CONCLUSION_KINDS[kind];
  return el(
    "span",
    `badge ${spec?.badgeClass ?? "changed"}`,
    spec?.label ?? kind,
  );
}

export function renderVerify(root: HTMLElement, payload: ReportPayload): void {
  const data = payload.data as unknown as VerifyData;
  const envErrors = data.env_errors ?? [];
  renderVerifyHeader(root, data);
  renderVerifyErrors(root, data, envErrors);
  const databases = data.databases ?? {};
  if (Object.keys(databases).length === 0) {
    renderAllConsistent(root, data, envErrors);
    return;
  }
  renderGroupedByDatabase(root, databases, { renderOne: conclusionCard });
}

function renderVerifyHeader(root: HTMLElement, data: VerifyData): void {
  root.appendChild(
    card(
      el("span", "badge kind", `退出码 ${data.exit_code ?? "-"}`),
      el(
        "span",
        "summary-row",
        `漏执行 ${data.summary?.missing_execution ?? 0} · 错执行 ${
          data.summary?.wrong_execution ?? 0
        } · 历史漂移 ${data.summary?.historical_drift ?? 0}`,
      ),
    ),
  );
}

function renderVerifyErrors(
  root: HTMLElement,
  data: VerifyData,
  envErrors: string[],
): void {
  for (const err of envErrors) {
    root.appendChild(errorCard("环境/输入错误", err));
  }
  renderErrorList(root, data.input_errors, "输入错误");
  if (data.replay_error) {
    const err = data.replay_error;
    root.appendChild(
      card(
        el("span", "badge error", "回放失败"),
        el(
          "span",
          undefined,
          `语句 #${err.statement_index}（error ${err.error_code}）：${err.error_message}`,
        ),
        el("pre", undefined, err.sql),
      ),
    );
  }
  for (const warning of data.pack_warnings ?? []) {
    root.appendChild(
      card(
        el("span", "badge warning", "打包预警"),
        el(
          "span",
          undefined,
          `${warning.source_file} #${warning.statement_index}：${warning.message}`,
        ),
      ),
    );
  }
}

function renderAllConsistent(
  root: HTMLElement,
  data: VerifyData,
  envErrors: string[],
): void {
  // 「全部一致」只在验收真正成立时出现：有环境错误/回放失败的空 databases 不是一致
  if (data.exit_code === 0 && envErrors.length === 0 && !data.replay_error) {
    root.appendChild(
      card(el("span", undefined, "全部一致：期望态与实际态逐对象逐维度相等。")),
    );
  }
}

function conclusionCard(conclusion: VerifyConclusion): HTMLElement {
  return detailCard(conclusionBadge(conclusion.kind), conclusion);
}
