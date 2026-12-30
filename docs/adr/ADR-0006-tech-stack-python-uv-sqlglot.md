# ADR-0006：技术栈——Python 3.12+ / uv / sqlglot / testcontainers / FastMCP

- 状态：接受
- 日期：2026-10-14
- 依据：生态库强度对比与团队接手性评估

## 决策

- **Python 3.12+**，uv 管理依赖与锁，src 布局，typer CLI；
- **sqlglot** 为唯一 SQL 解析器（方言感知、规则引擎基座）；
- **testcontainers**（本地可 podman）管理影子库生命周期；
- **FastMCP** 做 MCP 表面（与 CLI 子命令 1:1）。

重依赖（容器、AI SDK）一律放 optional-dependencies，核心秒级安装。

## 理由

- sqlglot 是当前方言覆盖与解析质量最强的 Python SQL 库，规则迭代快；
- uv 解决开源分发（`uv tool install modou`）与可复现锁；
- FastMCP 到 typer 的映射成本低，表面层零业务逻辑（ADR-0002）。

## 备选与出口

- **Go + TiDB parser**：单二进制分发最优，但规则迭代与 AI 生态弱于 Python；
  留作重写出口——若单二进制成为刚需，内核按本架构重写，表面契约不变；
- **Java + Druid parser**：仅当接手团队完全无 Python 人力时启用，回放式设计下
  对解析强度要求不高，可行但非默认。

## 修订记录

- **2026-12-30：适配 Liannu 4.0.0 报告契约**。共享 CLI 适配层接受 SQL 报告契约
  2.x 与 3.x：2.x 保留 `dialect_tier=certified` 校验，3.x 按 `dialect_evidence`
  校验且不要求已移除的 `dialect_tier`。Liannu 仍由用户显式指定本地 CLI，不新增
  Python 依赖或网络行为。
- **2026-12-22：Liannu 3.0.0 全面接入优化车道（正式扩大 2026-12-14 边界）**。
  sqlglot 仍是 Modou 内核唯一的 SQL 解析依赖——Liannu 保持外部 CLI 子进程形态
  （十入口对同一输入逐字节一致，CLI 面无信息损失），不进 Python 依赖树。
  optimize 接入面从「SELECT 只读预检」扩为四项：SELECT 只读判定闸（不变）、
  UPDATE/DELETE 结构闸（analyze 信封画像：单条语句 + 写目标可识别）、规范审核
  发现与影子 EXPLAIN 计划结构发现并入（证据级，不改两级状态与退出码）、AI 改写
  候选只读预检（拦截即丢弃披露）。全部 opt-in（--liannu-bin），未配置零行为变化；
  共享适配层落位 `src/modou/liannu.py`（贴底层放置，lint/changeset/patrol 车道
  与 snapshot 层均可向下消费）。lint/changeset/patrol 的接入由各自独立 change
  承载（openspec/changes/2026-12-22-liannu3-*）。
- **2026-12-14：Liannu 只读预检的边界**。sqlglot 仍是 Modou 内核唯一的 SQL
  解析器，负责输入校验、lint、候选分析与优化流程。optimize 可显式调用本机
  Liannu 2.0 CLI，仅在影子库启动前检查 SELECT；不增加 Modou 依赖，不替代
  sqlglot，也不接入 UPDATE/DELETE 或 lint。未配置 CLI 时保持原行为。
  （2026-12-22 修订：写路径结构闸、规范审核与计划分析证据面、改写候选预检
  已进 optimize；lint 等车道由后续 change 接入——见上一条。）
- **2026-10-18：容器编排事实修订（testcontainers 未采纳）**。影子库生命周期
  实际落地为手搓 podman/docker CLI 编排（`replay/container.py`，150 行）：
  零额外依赖（重依赖红线）、podman/docker 命令面同构、本地与 CI 行为一致；
  testcontainers（当时最新 4.15）仍拉 SDK 依赖族，与「核心秒级安装」冲突，
  本 ADR 原文的 testcontainers 决策按此修订为未采纳。技术栈其余决策
  （Python/uv/sqlglot/typer/FastMCP）经 2026-10-18 全栈调研重新确认仍最优，
  无修订。
- **2026-10-18：UI 工具链基线入档**。薄报告层工具链基线：eslint 10、
  vitest 5、TypeScript 6（桥接版，typescript-eslint 兼容）；TypeScript 7
  （Go 原生编译器）暂不升级——7.1 之前无可 import 编程 API 且 typescript-eslint
  不兼容，7.1 稳定后另行评估。手搓实现维持的查证结论（DELIMITER 切分器、
  BYOK stdlib 客户端、CLI→MCP 映射）见
  `openspec/changes/`（upgrade-toolchain-latest-stable 提案）。
