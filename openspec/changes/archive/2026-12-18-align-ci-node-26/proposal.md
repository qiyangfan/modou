# 提案：CI Node 运行时对齐 26 LTS

## Why

- 兑现 `2026-10-18-upgrade-toolchain-latest-stable` 任务 3.1 的既定计划：Node 26 已于
  2026-10-28 进入 LTS（Lithium，2026-12-18 复核最新 v26.15.1），日历条件早已满足。
- 类型面与运行面不一致：ui 的 `@types/node ^26` 按 Node 26 API 声明，CI 仍跑 24。
- CI 是唯一落后点：本地开发机已是 Node 26（v26.15.0），2026-12-17 提交钩子与 UI 门禁
  在 26 上全绿实证；CI 继续跑 24 等于没在验证实际使用的运行时。
- 依赖面兼容：`@commitlint/cli` 21 要求 Node `>=22.12.0`，其余 UI 工具链（vite 8 /
  vitest 5 / eslint 10 / typescript-eslint 8）无更高版本要求。

## What Changes

- `.github/workflows/ci.yml` 三处、`.github/workflows/security.yml` 两处
  `node-version: 24 → 26`（core / workflows / ui / audit / sbom 五个 step）。
- 口径同步：`AGENTS.md`、`docs/architecture.md`；ADR-0002 增修订记录。
- 家族口径：architecture 原文以 Node 24 为家族 web 门禁标准（muniu/kongming 同款）；
  本 change 只对齐本仓，家族一致性由 owner 另行决策，文档措辞改为「家族标准另议」。

## 受影响决策

- **ADR-0002**：「CI 需为 ui 门禁预留 Node 家族标准版本位」的事实更新——本仓 Node 26
  LTS；版本位协调口径不再钉 24，修订记录入档。其余决策不变。

## 不做清单（Non-goals）

- 不动任何 npm/Python 依赖版本（@types/node 等已由 Dependabot 例行跟进）。
- 不改任何运行行为：报告契约、退出码、MCP 表面、CLI 输出、UI 交互零变化；纯 CI 运行时
  对齐，无 spec delta（`skip_specs: true`）。
- 不改 muniu/kongming 等家族仓库；家族 Node 标准是否跟随 26 归 owner 决策。

## 风险与回退

- 暴露面 = CI ui 门禁与 audit/sbom 在 26 上的表现；本地 26 全绿实证 + 推送首跑核对即验收。
- 单一提交可整体 revert，回退后回到 Node 24 已知良好基线。
