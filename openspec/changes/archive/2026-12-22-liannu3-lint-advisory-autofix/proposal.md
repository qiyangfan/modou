# Proposal

## Why

lint 车道现有 26 条内置规则（小米 SOAR 子集），`docs/rules.md` 自我记录了三条外部
引擎可补的缺口；外部安全引擎 3.0.0 提供 217 条规范审核规则（SEM/DDL/MIG/PERF/STY/
ANA/CNT 七包，三档级别，safe 修正可自动应用）与 schema 目录增强面，同为本地确定性
进程、不连库不启容器不联网，与 lint 的纯静态约束天然兼容。一次接入可把规则覆盖
扩大约 8 倍并获得自动修正能力。

## What Changes

- `modou lint` 新增可选 `--liannu-bin`：配置后对每条语句运行外部规范审核，命中并入
  报告（规则 ID 原样保留如 `SEM.001`，级别三档映射到既有 error/warning/info），计入
  既有命中汇总与退出码；既有 26 条内置规则行为零变化。
- 外部规则 ID 纳入既有跳过体系：`--skip-rule` 与配置文件 `[lint].disable` 均可关闭
  外部规则；已知规则校验扩展到外部规则清单（运行时向引擎查询一次）。
- 新增可选 `--catalog-snapshot <基线快照>`：由快照内建表 DDL 构建引擎目录，解锁
  依赖 schema 的外部规则（无目录时这些规则按跳过披露，不静默）；目录构建函数落在
  snapshot 层（lint 层级低于 snapshot，不反向依赖）。
- 新增自动修正：`modou lint --fix-dry-run`（默认干跑，输出统一 diff）与 `--fix`
  （写回），仅应用安全级修正，修正后重新审核产出最终命中报告；依赖 `--liannu-bin`，
  未配置时以退出码 2 拒绝。
- 外部审核程序不可用（缺失/超时/畸形输出）时以环境错误退出码 2 结束；未配置时
  全部行为逐字节不变。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `sql-lint`：纯静态判定需求补「可选外部规则源仍须本地运行」边界；新增外部规范
  审核源、schema 目录增强、自动修正三个需求。

## Impact

- 修改：`src/modou/lint/engine.py`（rules 参数化消费、外部命中并入、catalog 透传）、
  `src/modou/lint/rules.py`（已知规则集推导）、`src/modou/lint/config.py`（disable
  并集）、`src/modou/cli.py`（三个新参数）、`src/modou/server/__init__.py`（参数同步）、
  `src/modou/snapshot/`（新增目录导出函数）、`tests/lint/`、`tests/snapshot/`、
  `tests/mcp/test_parity.py`
- 报告契约：hits 条目结构不变（规则 ID 空间扩大）；summary 计数含外部命中；JSON
  加法兼容
- ADR：ADR-0006 修订记录由 Change A（liannu3-optimize-full-gate）统一落笔，本 change
  引用之；lint 层级约束（importlinter）零改动（共享适配模块已在 Change A 落位）

## Non-goals

- 不启用 MIG 迁移规则包（外部引擎 CLI 暂无启用开关，属引擎侧能力）。
- 不暴露非安全级（unsafe）自动修正；不实现内置规则的 autofix。
- 不让内置规则变 schema-aware（ARG.003 类缺口仍留内置规则库自身路线图）。
- 不做命中去重合并（内置与外部规则 ID 空间不同，各自保留条目）。
- 不接入 patrol / changeset 车道（各自独立 change）。
