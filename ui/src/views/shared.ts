// 渲染共用的小构件与标签表。
export function el(
  tag: string,
  className?: string,
  text?: string,
): HTMLElement {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

export function card(...children: HTMLElement[]): HTMLElement {
  const box = el("div", "card");
  children.forEach((c) => box.appendChild(c));
  return box;
}

// 错误卡循环构件：徽章文案随错误类别给定（环境/输入/回放等），消息一行一条。
export function errorCard(badge: string, message: string): HTMLElement {
  return card(el("span", "badge error", badge), el("span", undefined, message));
}

export function renderErrorList(
  root: HTMLElement,
  errors: string[] | undefined,
  badge: string,
): void {
  for (const err of errors ?? []) root.appendChild(errorCard(badge, err));
}

// 三列表格构件：列头与取值由调用方给定（verify 用 expected/actual，compare 用 left/right）。
export function threeColTable(
  rows: [string, string, string][],
  headers: [string, string, string],
): HTMLElement {
  const table = el("table");
  const head = el("tr");
  headers.forEach((t) => head.appendChild(el("th", undefined, t)));
  table.appendChild(head);
  for (const [first, second, third] of rows) {
    const row = el("tr");
    row.appendChild(el("td", undefined, first));
    row.appendChild(el("td", undefined, second));
    row.appendChild(el("td", undefined, third));
    table.appendChild(row);
  }
  return table;
}

function detailTable(
  details: { path: string; expected: string; actual: string }[],
): HTMLElement {
  return threeColTable(
    details.map((d) => [d.path, d.expected, d.actual]),
    ["对象/路径", "期望", "实际"],
  );
}

interface DetailCardSubject {
  object_type: string;
  object_name: string;
  dimensions?: string[];
  details?: { path: string; expected: string; actual: string }[];
}

export function detailCard(
  badge: HTMLElement,
  subject: DetailCardSubject,
): HTMLElement {
  return card(
    badge,
    el("strong", undefined, `${subject.object_type} ${subject.object_name}`),
    el("div", "muted", `维度：${(subject.dimensions ?? []).join("、")}`),
    detailTable(subject.details ?? []),
  );
}

export function rowsLine(
  label: string,
  accesses: { table: string; rows: number }[] | undefined,
): string {
  const items = (accesses ?? []).map((a) => `${a.table}=${a.rows}`);
  return items.length > 0 ? `${label} ${items.join(" · ")}` : `${label} —`;
}

/** 按库分组渲染的选项：renderOne 逐条造卡；select 解出条目列表；titlePrefix 是标题前缀（默认「库」）。 */
interface GroupedDatabaseOptions<T, I> {
  renderOne: (item: I) => HTMLElement;
  select?: (value: T) => I[] | undefined;
  titlePrefix?: string;
}

/** 按库分组渲染：逐库打「<titlePrefix> <name>」标题后逐条交给 options.renderOne。 */
export function renderGroupedByDatabase<T, I = T>(
  root: HTMLElement,
  databases: Record<string, T> | undefined,
  options: GroupedDatabaseOptions<T, I>,
): void {
  for (const [db, value] of Object.entries(databases ?? {})) {
    root.appendChild(
      el("h2", undefined, `${options.titlePrefix ?? "库"} ${db}`),
    );
    const items = options.select
      ? options.select(value)
      : (value as unknown as I[]);
    for (const item of items ?? []) {
      root.appendChild(options.renderOne(item));
    }
  }
}

export const CATEGORY_LABELS: Record<string, string> = {
  added: "新增",
  removed: "缺失",
  changed: "定义变更",
};

export const STATUS_LABELS: Record<string, string> = {
  confirmed_unused: "确认未用",
  low_use: "疑似低用",
  insufficient_data: "数据不足",
  excluded_unique: "排除（唯一性）",
  excluded_fk: "排除（外键）",
};

export const CASE_LABELS: Record<string, string> = {
  duplicate: "列集合完全相同",
  prefix_non_unique: "非唯一前缀覆盖",
  unique_prefix: "唯一前缀使更长索引冗余",
};
