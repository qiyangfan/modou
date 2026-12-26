// 入口集成测试：fetch 返回 {reports:[...]} 时正确解析并渲染。
import { beforeEach, describe, expect, it, vi } from "vitest";

function stubFetchBodies(bodies: unknown[]): void {
  const queue = [...bodies];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: true,
      status: 200,
      json: async () => queue.shift(),
    })),
  );
}

function requireApp(): HTMLElement {
  const app = document.getElementById("app");
  if (app === null) throw new Error("missing #app");
  return app;
}

/** 缓存命中用例的响应队列：列表 + a + b 三个载荷。 */
const cacheQueue: unknown[] = [
  {
    reports: [
      { id: "a", kind: "lint", version: 1, source: "a.json" },
      { id: "b", kind: "lint", version: 1, source: "b.json" },
    ],
  },
  {
    id: "a",
    kind: "lint",
    version: 1,
    source: "a.json",
    data: { summary: { hits: 0 }, hits: [] },
  },
  {
    id: "b",
    kind: "lint",
    version: 1,
    source: "b.json",
    data: { summary: { hits: 0 }, hits: [] },
  },
];

/** 缓存命中用例的 fetch 打桩：按序弹出 cacheQueue。 */
function stubFetchCacheQueue(): void {
  const respond = async () => ({
    ok: true,
    status: 200,
    json: async () => cacheQueue.shift(),
  });
  vi.stubGlobal("fetch", vi.fn(respond));
}

/** 首个用例的响应队列：对象形态列表 + 首个报告载荷。 */
const firstReportQueue: unknown[] = [
  {
    reports: [
      { id: "/tmp/r.json", kind: "lint", version: 1, source: "r.json" },
    ],
  },
  {
    id: "/tmp/r.json",
    kind: "lint",
    version: 1,
    source: "r.json",
    data: { summary: { hits: 0 }, hits: [] },
  },
];

/** 渲染入口并等一拍微任务，返回 #app。 */
async function renderEntry(): Promise<HTMLElement> {
  await import("../src/index");
  await new Promise((r) => setTimeout(r, 0));
  return requireApp();
}

describe("index entry", () => {
  beforeEach(() => {
    document.body.replaceChildren();
    document.body.innerHTML = '<div id="app"></div>';
    vi.unstubAllGlobals();
    vi.resetModules(); // index.ts 模块级 main() 只在首次求值运行，每个用例重置模块表
  });

  it("renders sidebar items and first report from object-shaped list", async () => {
    stubFetchBodies(firstReportQueue);
    const app = await renderEntry();
    expect(app.querySelectorAll(".report-item").length).toBe(1);
    expect(app.querySelector("main")?.textContent).toContain("命中 0 条");
  });

  it("null body degrades to load-error message, not a crash", async () => {
    stubFetchBodies([null]);
    const app = await renderEntry();
    expect(app.querySelector("main")?.textContent).toContain(
      "无法加载报告数据",
    );
  });

  it("malformed list shape degrades to empty state, not a crash", async () => {
    stubFetchBodies([{ wrong: [] }]);
    const app = await renderEntry();
    expect(app.querySelector("main")?.textContent).toContain("未加载任何报告");
  });

  it("switching back to a loaded report reuses cache without refetch", async () => {
    stubFetchCacheQueue();
    const app = await renderEntry();
    const items = app.querySelectorAll<HTMLElement>(".report-item");
    expect(items.length).toBe(2);
    // 首次点击 a + 默认渲染已消耗列表与 a 的载荷；再点 b、再回点 a
    items[1].click();
    await new Promise((r) => setTimeout(r, 0));
    items[0].click();
    await new Promise((r) => setTimeout(r, 0));
    // fetch 次数 = 列表 + a + b，回到 a 不再请求
    expect(vi.mocked(fetch).mock.calls.length).toBe(3);
  });
});
