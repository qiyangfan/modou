# Proposal

## Why

2026-12-17 接入的 Liannu 只读预检只覆盖 optimize 的一条缝：SELECT 过闸。全面核对后发现
优化车道还有三处确定性能力缺口——写路径 UPDATE/DELETE 零结构检查、AI 改写候选不经任何
安全预检直接进影子库 EXPLAIN、EXPLAIN 计划解读极浅（仅顶层代价与表访问行数）。Liannu
3.0.0（contract 2.0.0 不变，判定与墨斗现有校验器全兼容，已实测验证）提供了语句画像、
规范审核、执行计划结构分析三个对应能力面，且已上 PyPI 发布渠道，原「无发布渠道须源码
构建」的边界理由消失。本次把优化车道的外部安全引擎能力一次接全。

## What Changes

- 新增跨车道共享适配模块 `src/modou/liannu.py`：进程调用封装、退出码/超时/编码错误
  分类、check/analyze/profile/explain 四种 JSON 契约的必需字段校验（fail-closed）；
  既有 `optimize/preflight.py` 收拢为薄封装，行为不变。
- 写语句结构预检：UPDATE/DELETE 语句经外部引擎语句画像确认单条语句且写目标可识别；
  多语句、读写混合、写目标不可识别以输入错误退出码 2 拒绝（与 SELECT 只读预检对称）。
- AI 改写候选纳入预检：改写 SQL 生成后先过与用户输入同款的只读/结构预检，被拦截的
  候选丢弃并在报告披露，不影响退出码。
- 规范审核发现并入：配置检查程序时逐语句并入确定性审核发现（级别三档），进报告
  findings 与 AI 证据面；属证据级输出，不改变建议状态判定与退出码。
- 执行计划结构分析：影子库 EXPLAIN FORMAT=JSON 原文交外部引擎做结构分析，PLAN 发现
  （全表扫描、索引选择等）并入报告披露与 AI 证据；分析失败或格式不支持时降级披露，
  不改变「实测提升/未验证」判据。
- 版本口径修正：CLI help 与 quickstart 中写死的「Liannu 2.0」改为契约口径表述；ADR-0006
  追加 2026-12-22 修订记录，正式扩大 2026-12-14 划定的只读预检边界。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `sql-optimize`：只读预检需求扩展到 AI 改写候选；新增写语句结构预检、规范审核发现
  并入、执行计划结构分析三个需求。

## Impact

- 新文件：`src/modou/liannu.py`、`tests/optimize/test_liannu_client.py`
- 修改：`src/modou/optimize/preflight.py`（收拢迁移）、`src/modou/optimize/pipeline.py`
  （写路径闸、advisory/explain 并入）、`src/modou/cli.py`（help 文案）、
  `src/modou/server/__init__.py`（参数同步）、`tests/optimize/test_preflight.py`、
  `tests/optimize/test_pipeline_unit.py`、`tests/mcp/test_parity.py`
  （liannu 参数同传断言）、`docs/quickstart.md`、`docs/adr/ADR-0006`、
  `pyproject.toml`（importlinter 两契约同步）
- 报告契约：语句级 `findings` 数组新增条目（开放 code/message 结构，加法兼容）；
  退出码语义不变（0/2，新增的 2 来源与既有预检同口径）

## Non-goals

- 不接入 lint / changeset / patrol 车道（各自独立 change，遵守一个 change 一个车道）。
- 不引入 Python 进程内依赖：外部引擎保持 CLI 子进程集成，核心依赖树零变化。
- 不接入行级放行（guard）：外部引擎当前不注入行数上限/超时（相关计划字段恒空），
  影子库侧的执行护栏由既有容器会话管理负责。
- 不改变「实测提升/未验证」两级判据：执行计划结构分析只是证据面，实证关仍在影子库实测。
- AI 观点层零变化：外部引擎输出全部属确定性代码产物，不进 AI 观点区。
