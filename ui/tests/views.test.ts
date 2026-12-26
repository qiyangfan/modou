// 组件级测试：四类视图对样例报告的渲染断言（jsdom）
import { beforeEach, describe, expect, it } from "vitest";
import { renderReport } from "../src/views";
import {
  driftPayload,
  lintPayload,
  mount,
  optimizePayload,
  slowlogPayload,
  unusedPayload,
  verifyPayload,
} from "./fixtures";
import { comparePayload, mergePayload } from "./fixtures.compare-merge";

beforeEach(() => {
  document.body.replaceChildren();
});

describe("core report views", () => {
  it("verify view renders conclusions grouped by db", () => {
    const root = mount();
    renderReport(root, verifyPayload);
    expect(root.textContent).toContain("变更验收");
    expect(root.textContent).toContain("库 shop");
    expect(root.textContent).toContain("漏执行");
    expect(root.textContent).toContain("idx_user_amount");
  });

  it("optimize view renders two-state suggestions only", () => {
    const root = mount();
    renderReport(root, optimizePayload);
    const text = root.textContent ?? "";
    expect(text).toContain("实测提升 87.8%");
    expect(text).toContain("未验证");
    expect(text).toContain("代价未降低");
    expect(text).toContain("采样口径声明");
  });

  it("lint view renders hits table", () => {
    const root = mount();
    renderReport(root, lintPayload);
    expect(root.textContent).toContain("CLA.015");
    expect(root.textContent).toContain("V01.sql:3");
  });

  it("lint view renders empty state without hits", () => {
    const root = mount();
    renderReport(root, {
      ...lintPayload,
      data: {
        summary: { hits: 0, error: 0, warning: 0, info: 0, files: 1 },
        hits: [],
      },
    });
    expect(root.textContent).toContain("命中 0 条");
    expect(root.querySelectorAll("tbody tr, tr")).toHaveLength(1); // 仅表头行
  });
});

describe("patrol report views", () => {
  it("patrol drift view renders categories", () => {
    const root = mount();
    renderReport(root, driftPayload);
    expect(root.textContent).toContain("新增");
    expect(root.textContent).toContain("orders");
  });

  it("patrol unused view renders layered status and drop statement", () => {
    const root = mount();
    renderReport(root, unusedPayload);
    expect(root.textContent).toContain("确认未用");
    expect(root.textContent).toContain("DROP INDEX `idx_dead`");
  });

  it("patrol slowlog view renders fingerprint ranking", () => {
    const root = mount();
    renderReport(root, slowlogPayload);
    expect(root.textContent).toContain("次数 2");
    expect(root.textContent).toContain("user_id = ?");
  });
});

describe("compare and merge report views", () => {
  it("compare view renders structure and data findings", () => {
    const root = mount();
    renderReport(root, comparePayload);
    const text = root.textContent ?? "";
    expect(text).toContain("两态等价");
    expect(text).toContain("结构差异 1");
    expect(text).toContain("左态 snapshot before.json");
    expect(text).toContain("已对照（全表逐行");
    expect(text).toContain("库 shop");
    expect(text).toContain("定义变更");
    expect(text).toContain("数据面 库 shop");
    expect(text).toContain("增 2 · 删 0 · 改 1");
    expect(text).toContain("明细截断");
  });

  it("merge view renders artifact and verification gate", () => {
    const root = mount();
    renderReport(root, mergePayload);
    const text = root.textContent ?? "";
    expect(text).toContain("净效果合并");
    expect(text).toContain("未落盘");
    expect(text).toContain("净效果：DDL 4 条");
    expect(text).toContain("过滤 DML 1 条");
    expect(text).toContain("V03__backfill.sql #31");
    expect(text).toContain("验证不通过");
    expect(text).toContain("库 shop");
  });
});
