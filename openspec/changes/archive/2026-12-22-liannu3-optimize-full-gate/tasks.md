# Tasks

## 1. 共享适配模块（测试先行）

- [x] 1.1 写失败测试 `tests/optimize/test_liannu_client.py`：check/analyze/profile/plan
      四契约的必需字段校验（缺失必需字段拒绝、`contract_version` 非主版本 2 拒绝、
      新增未知字段放行）、退出码错配拒绝、畸形 JSON/非 UTF-8/超时/可执行缺失的
      错误分类；先运行确认失败
- [x] 1.2 实现 `src/modou/liannu.py`：进程调用封装（列表参数、stdin、无 shell、
      有界超时）、可执行探测、四契约校验函数、错误分类（拦截/环境/输入）
- [x] 1.3 `optimize/preflight.py` 迁移为薄封装（校验与调用委托 `modou.liannu`），
      既有 `test_preflight.py` 9 个测试不改一行全绿（行为不变回归线）
- [x] 1.4 importlinter 同步：契约 1 source_modules 增 `modou.liannu`，契约 2 layers
      在 `lint` 与 `changeset` 之间插入；`uv run lint-imports` 绿

## 2. 写路径结构闸（测试先行）

- [x] 2.1 写失败测试：单条 UPDATE/DELETE 通过结构闸进入既有流程；多语句写、
      读写混合、写目标不可识别以退出码 2 拒绝并指认语句序号；结构预检缺失/超时/
      畸形输出以退出码 2 结束；未配置时零变化；先运行确认失败
- [x] 2.2 实现 pipeline 写路径分支：配置检查程序时对写语句走画像结构闸
      （单条 + 写目标可识别），SELECT 分支改走 analyze 信封（report 判定 + 单次调用）

## 3. AI 改写候选预检（测试先行）

- [x] 3.1 写失败测试：改写候选被拦截 → 候选丢弃、报告披露淘汰原因与拦截码、
      退出码不变、其余候选照常；检查程序不可用 → 候选标「未验证（环境原因）」
      而非中断；未配置时零变化；先运行确认失败
- [x] 3.2 实现：改写候选进入实证前过同款只读预检，淘汰进报告

## 4. 规范审核发现并入（测试先行）

- [x] 4.1 写失败测试：审核命中并入语句 findings（含级别/建议/source 标注）、
      退出码与建议状态不受影响、skipped_rules 进报告披露、未配置零变化；
      先运行确认失败
- [x] 4.2 实现：与预检共用同一次 analyze 调用的 advisory 结果，逐语句对齐
      （statement index）并入

## 5. 执行计划结构分析（测试先行）

- [x] 5.1 写失败测试：基线计划原文送结构分析、PLAN 发现并入报告（source 标注）、
      格式不支持/分析器不可用/畸形输出 → 降级披露且实测流程与退出码不变；
      结构发现不改「实测提升/未验证」状态；先运行确认失败
- [x] 5.2 实现：影子会话版本探测选定计划格式，EXPLAIN FORMAT=JSON 原文复用既有
      采集路径，分析结果并入 AI 证据与报告

## 6. 表面层与文档

- [x] 6.1 MCP parity：`optimize` 工具与 CLI 的检查程序参数同传断言扩展到新行为
      （tests/mcp/test_parity.py 模式）；CLI help 去掉写死的「Liannu 2.0」版本表述
- [x] 6.2 `docs/quickstart.md`：版本口径修正 + 四个新能力说明（含获取渠道注记：
      cargo / PyPI wheel / GitHub release 均提供同一 CLI 入口）
- [x] 6.3 `docs/adr/ADR-0006` 修订记录：2026-12-22「外部引擎全面接入优化车道」，
      正式扩大 2026-12-14 只读预检边界（写路径结构闸/审核/计划分析进 optimize，
      仍不替代 sqlglot、不加 Python 依赖）
- [x] 6.4 全门禁绿 + 手工冒烟：本机 liannu 3.0.0 跑通 SELECT 拦截、写路径闸、
      审核并入、计划分析四条路径，行为变化附实证记录

## Workflow follow-up

- 归档前核对 spec delta 场景与实现一一对应（MODIFIED 的 5 个场景 + ADDED 的 9 个）
- 归档时同步主规格 `openspec/specs/sql-optimize/spec.md` 的 Purpose 追加一句
  （外部安全引擎证据面）
