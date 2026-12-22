# Proposal

## Why

patrol 的慢日志聚合止步于指纹排序（次数/耗时/扫描行数），聚合结果与优化、审核
车道之间没有管道；外部安全引擎 3.0.0 的负载分析面可在标准化负载观测上做确定性
阈值发现与排名（纯计算、无采集、宿主数据不出本地），恰好补上「聚合之后缺分析」
的缝。快照冻结的事实：`SlowAggregate` 已带次数/累计与最大耗时/扫描行数/样本语句，
是负载观测的现成输入。

## What Changes

- `modou patrol slowlog` 新增可选 `--liannu-bin`：把聚合结果转换为标准化负载观测
  （整数化指标：执行次数、累计/最大耗时 ms、扫描行数），交外部引擎负载分析，
  阈值发现与排名并入慢日志报告新「负载分析」披露节（人读 + JSON 加法字段）。
- 固化默认分析口径并文档化：最大耗时与扫描行数阈值、按累计耗时排名；指纹数超
  引擎单批上限时按既有累计耗时排序取前 N 并披露截断。
- 负载分析为建议性输出：不改变慢日志聚合既有退出码语义（0=报告产出，2=环境或
  输入错误）；分析程序缺失、超时或输出无法解析时以退出码 2 结束；未配置时零
  行为变化。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `db-patrol`：新增「可选外部负载分析」需求（聚合行为本身不变）。

## Impact

- 修改：`src/modou/patrol/slowlog.py`（聚合结果到负载观测的转换）、
  `src/modou/patrol/report.py`（披露节）、`src/modou/cli.py`（参数）、
  `src/modou/server/__init__.py`（参数同步）、`tests/patrol/`、
  `tests/mcp/test_parity.py`
- 依赖：复用 Change A 落位的共享适配模块；引用 ADR-0006 修订、ADR-0003
  （确定性裁判）、ADR-0002（一次性命令不变）

## Non-goals

- 不内置宿主采集（引擎采集开关默认关闭且无适配器，与零平台化一致）。
- 不做样本语句的规范审核（lint 车道已覆盖，避免车道重复）。
- 不建立「慢日志 → optimize」自动管道（跨车道编排留独立提案）。
- 不接 drift / unused-indexes 信号（三信号独立契约不动）。
