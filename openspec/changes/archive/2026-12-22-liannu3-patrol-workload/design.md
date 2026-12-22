# Design

## Context

慢日志聚合输出 `SlowAggregate` 列表（次数/累计耗时/最大耗时/扫描行数/样本语句，
按累计耗时排序），报告退出码 0/2 建议性口径已冻结；三信号独立由 importlinter
independence 契约强制。外部引擎负载面（workload-analysis/1）输入为规范化观测
JSON（观测 kind=aggregate 携带预聚合指标，Decimal 仅整数 coefficient/scale，
无浮点），单批上限 1000 记录 / 16MiB，输出 status/findings/ranking/observed_stats。
共享适配模块与 ADR 修订由 Change A 落位。

## Goals / Non-Goals

**Goals:**

- 聚合→观测的转换保序、整数化、可截断披露；分析结果只进披露节。
- 零采集：只消费已有聚合，不连库不联网。

**Non-Goals:**

- 见 proposal Non-goals（宿主采集、样本审核、跨车道管道、其他信号）。

## Decisions

1. **观测映射：每指纹一条 aggregate 观测。** 指标三组：执行次数（count）、
   duration.execution 以 statistic=sum（累计）与 max（最大）两条、扫描行数
   statistic=sum；单位 ms / rows；数值全部整数化（modou 聚合本就整秒/整行或
   可无损取整，浮点一律向上取整并披露口径）。identity.native_id 取指纹哈希，
   样本语句作为观测 SQL 附带（供引擎指纹校验，不回显）。
2. **分析口径固化默认，不新增参数面。** 阈值：最大耗时 > 1000ms、扫描行数
   > 100000（两口径全部文档化）；排名按累计耗时（与聚合排序一致）。备选：
   > 暴露阈值参数——被拒：巡检是建议性洞察，参数面膨胀收益低；策略文件路线
   > 留给引擎 policy 面。
3. **CLI 子进程传递：临时 JSON 文件 + `workload --file`。** 与 D1（CLI 唯一介质）
   一致；文件用完即删。截断在转换层完成（取排序前 1000），披露保留数量与
   截断口径。
4. **分析结果只进披露节，退出码语义不变。** findings/ranking 逐条转换为人读行
   与 JSON 加法字段（含引擎版本披露）；聚合结论区零改动，维持建议性输出边界。

## Risks / Trade-offs

- [指标口径映射失真（modou 聚合 vs 引擎指标语义）] → 转换层单测逐字段断言，
  披露节附口径注记（与车道既有「数值+口径注记」纪律一致）。
- [单批 1000 上限对大日志聚合的覆盖损失] → 截断按既有排序取最有价值前缀，
  披露口径；引擎上限提升时零改动受益。
- [阈值默认不适配用户场景] → 口径文档化 + 披露节自带阈值数值，用户可自行
  解读；不阻断聚合结论。

## Migration Plan

1. 测试先行：聚合→观测转换（字段映射/整数化/截断披露）失败测试。
2. 分析编排 + 披露节（不可用分类失败测试）。
3. CLI/MCP 参数同步（parity 断言）→ 全门禁 + 手工冒烟（真实慢日志样本）。
   回滚：opt-in 参数，未配置零变化；单 change 原子回退。

## Open Questions

（无。）
