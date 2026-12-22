# Design

## Context

打包预警的单一漏斗是 `pack_changeset` 的逐语句分析（`changeset/pack.py` 的语句
分析函数），现有四类 `StatementWarning.kind`（destructive/lock_risk/unparseable/
notice）为报告契约值（加法可扩）；合并产物与预警同报告输出，退出码不受预警影响。
外部引擎 `analyze --dialect mysql --format json` 单次多语句，advisory 逐条含
rule/level/message/statement/location。共享适配模块 `modou.liannu` 与 ADR-0006
修订由 Change A 落位。关键事实：变更集全是写语句，外部引擎只读判定闸必然拦截
（实测 UPDATE/CREATE 均 BLOCKED），规范审核（advisory）是唯一适用面。

## Goals / Non-Goals

**Goals:**

- 打包产物预警区扩一类「外部规范审核」，既有四类零变化。
- 存储过程块（DELIMITER）不送审，边界与既有切分器保持一致。

**Non-Goals:**

- verify 接入、只读判定闸、命中去重（见 proposal）。

## Decisions

1. **只接 advisory，不接 check 判定。** 变更集语义即写，判定面 BLOCKED 是常态
   而非信号；advisory 的 DDL 50 条 + SEM/STY/ANA/PERF 包恰好是「交付前规范预警」
   的正确粒度。
2. **新预警 kind 加法扩展，级别映射 warning→medium / hint→low / error→high。**
   既有 level 体系（high/medium/low）已冻结；外部 error 级命中（如建表缺主键类）
   映射 high 与破坏性预警同级展示。不去重：外部规则编号与内置预警 kind 语义不同，
   双条目保留。
3. **审核批量策略：按变更集文件逐文件单次调用。** 语句到源文件的映射是打包
   产物「出处头」的既有信息，逐文件对齐最直接；单文件多语句一次调用摊薄进程
   开销。DELIMITER 块在送审前剥离（复用既有切分边界），不产生外部命中。
4. **程序不可用 = 退出码 2，不降级。** 打包是交付动作，配置了外部审核却静默
   跳过会让「已审」与「未审」的产物不可区分，违反 fail-closed 纪律；与
   optimize/lint 车道同口径。
5. **报告披露引擎版本与命中计数。** 打包报告 JSON 增可选披露字段（引擎版本、
   送审语句数、命中数、跳过块数），加法兼容；人读文本预警行带外部规则编号。

## Risks / Trade-offs

- [DDL 规则对存量习惯建表（如缺注释、字符集显式声明）可能大量命中] → opt-in
  且不改退出码，团队可按规则编号跳过（本 change 不做 pack 侧跳过参数，规则
  级降噪留引擎策略文件路线）。
- [预警类别新增对 UI 类型面是加法] → ui/src/types.ts 联合类型扩一项，未知 kind
  前端按 notice 兜底渲染。
- [逐文件调用在文件数极多时的进程开销] → 变更集文件数通常为个位到十位，
  ~20ms/文件可接受；后续可合并为单次多文件送审（引擎按语句序号对齐）。

## Migration Plan

1. 测试先行：预警类别并入/不可用分类/未配置零变化/DELIMITER 剥离失败测试。
2. 打包漏斗接入 + 报告披露字段。
3. CLI/MCP 参数同步（parity 断言）→ 全门禁 + 手工冒烟（真实变更集目录）。
   回滚：opt-in 参数，未配置零变化；单 change 原子回退。

## Open Questions

（无。）
