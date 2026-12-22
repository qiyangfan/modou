# Tasks

## 1. 聚合到负载观测转换（测试先行）

- [x] 1.1 写失败测试 `tests/patrol/test_workload_observation.py`：SlowAggregate →
      标准化观测的逐字段映射（执行次数/累计与最大耗时 ms/扫描行数，整数化断言）、
      排序保序、超 1000 条按累计耗时截断并附披露口径、样本语句附带；
      先运行确认失败
- [x] 1.2 实现 `patrol/slowlog.py` 观测转换函数（纯函数，不触网不连库）

## 2. 负载分析编排与披露（测试先行）

- [x] 2.1 写失败测试：配置检查程序时分析结果进披露节（阈值发现逐条含指标/
      观测值/阈值口径、排名、引擎版本披露）、聚合结论与退出码不变（0/2）、
      程序缺失/超时/畸形输出 → 退出码 2、未配置零变化（无披露节）；
      先运行确认失败
- [x] 2.2 实现：`workload --file` 编排（复用 `modou.liannu` 适配 + workload 契约
      校验）、披露节渲染（人读 + JSON 加法字段）

## 3. 表面层同步与门禁

- [x] 3.1 CLI `patrol slowlog --liannu-bin`（help 文案即 MCP 描述）；server 参数
      同步；`tests/mcp/test_parity.py` 同传断言扩展
- [x] 3.2 `docs/quickstart.md` 巡检一节更新（分析口径默认值、截断与退出码注记）
- [x] 3.3 全门禁绿（含三信号 independence 契约）+ 手工冒烟：真实慢日志跑通
      负载分析披露与不可用路径，行为变化附实证记录

## Workflow follow-up

- 归档前核对 spec delta 场景与实现一一对应（ADDED 4 场景）
- 归档时同步主规格 Purpose（负载分析披露节一句）
