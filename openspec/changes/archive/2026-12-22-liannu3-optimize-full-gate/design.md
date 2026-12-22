# Design

## Context

现状（见 proposal.md Why）：只读预检仅覆盖 SELECT；`optimize/preflight.py` 硬编码
`check --dialect mysql --format json` 与按「单条只读 SELECT」写死的报告校验；pipeline
对 `not analysis.is_select` 直接跳过预检（pipeline.py:221-222）；AI 改写候选
（`_evidence_rewrite_candidate`）不经预检直接 EXPLAIN；EXPLAIN 解析仅顶层代价与表
访问（`optimize/explain.py`）。

外部引擎事实（liannu 3.0.0，contract 2.0.0，2026-12-22 全部实测验证）：

- 17 个 CLI 子命令，退出码全局 0/1/2（PASS·execute / BLOCKED / ERROR·用法·输入错误）。
- `analyze` 单次调用接受多语句，输出五键信封 `{report, semantic[], advisory, lineage,
profile}`；advisory 条目含 `rule/level(error|warning|hint)/message/statement/location/
params/suggestion/fix`；依赖缺位的规则进 `skipped_rules`（不静默跳过）。
- `profile`（信封内或独立 interpret 面）给出 `write_tables[]`、`read_tables[]`、
  `metrics`（18 个整数字段）与语句指纹；判定报告 `statements[].readonly` 可区分读写。
- `explain --plan-format mysql-json-v1|v2 --source-kind estimated` 接受 EXPLAIN FORMAT=JSON
  原文 payload，输出 PLAN.001–.005 结构发现与节点事实（access/selected_index 等），
  对象名与谓词不回显。
- 十入口对同一输入逐字节一致 → CLI 面无信息损失；单次 check 纯计算 ~17–33μs，
  子进程总开销 ~20ms/次。
- 本机已装二进制为 3.0.0（12-17 构建）；`contract_version` 主版本 2 与 mysql
  certified/A 未变，墨斗现有校验器兼容（实测三态 + 多语句均符合预期）。

约束：宪法红线 1（确定性代码当裁判——外部引擎判定属确定性产物，可进退出码）；
sqlglot 是唯一 SQL 解析依赖（外部引擎为外部进程，不进依赖树，与影子库容器同地位）；
重依赖入 extras（本设计零新依赖）；分层契约（importlinter）lint 为低层，共享模块
必须低于全部消费方。

## Goals / Non-Goals

**Goals:**

- 优化车道外部引擎能力一次接全：写路径结构闸、改写候选预检、审核发现并入、计划
  结构分析。
- 适配逻辑单点收拢：四个能力的进程调用、契约校验、错误分类共享一份实现。
- 未配置外部引擎时全部行为逐字节不变。

**Non-Goals:**

- lint / changeset / patrol 车道接入（后续 change）。
- 行级放行与限额注入（引擎当前不产出，见 proposal Non-goals）。
- 格式化展示能力（format 面）接入。
- 改变两级状态判据或 AI 观点层。

## Decisions

1. **CLI 子进程是唯一集成介质，不引入 Python 依赖。** 十入口字节一致保证 CLI 面零
   信息损失；`analyze` 单次多语句把 N 语句摊成 1 次进程开销（~20ms），对本车道
   语句量级足够。备选：PyPI 包进程内绑定（Engine 微秒级）——被拒：违反「核心秒级
   安装」，且本车道调用频度下收益不可测。
2. **共享适配模块落位 `src/modou/liannu.py`，插层在 snapshot 之下、params 之上。**
   预案是插在 lint 与 changeset 之间，实现期发现 Change B 的目录导出函数须落在
   snapshot 层（lint 不能 import snapshot，见调研报告），故把适配层放到更低的
   snapshot 之下——lint/optimize/changeset/patrol/snapshot 全部可向下消费，且
   模块自身零内部依赖。importlinter 契约 1 的 source_modules 增补、契约 2 的
   layers 相应插入。参照 `index_analysis` 下沉先例。备选：各车道自带薄适配
   （现状模式）——被拒：四车道×四契约校验必然漂移，单点收拢是下沉的直接动机。
3. **写路径闸用语句画像而非安全判定。** 判定（check）是只读闸，写语句一律 BLOCKED
   （实测 UPDATE/DELETE/混合多语句均 BLOCKED_ROOT）；画像给出 `statement_count`、
   每语句读写分类与 `write_tables`，构成「单条语句 + 确为写语句 + 触表可识别」的
   结构闸。引擎画像事实（冒烟实测）：UPDATE 的目标在 `write_tables`，**DELETE 的
   目标归入 `read_tables`**（读出再删）——闸判据以 `statements[].readonly` 为写
   信号、`write_tables ∪ read_tables` 为触表证据。
   as-built 调用拓扑：SELECT 每语句两次调用（check 判定闸——退出码契约经实战验证
   保持不动；analyze 取审核证据）；写语句每语句一次 analyze（结构闸 + 审核证据
   一次拿全）。备选：SELECT 也从 analyze 信封取判定——被拒：会废弃经实战验证的
   check 退出码闸与既有 9 个兼容测试，收益仅省一次 ~20ms 调用。
4. **审核发现与计划结构发现一律证据级。** 不改建议状态、不改退出码；报告 findings
   加来源标注（`source: "advisory"` / `source: "plan"`）与既有 sqlglot 规则发现区分。
   裁判级仅保留两处：SELECT 三态判定（BLOCKED→输入错误、ERROR→环境错误）与写路径
   结构闸（同口径），全部 fail-closed。
5. **契约校验宽进严出。** 校验 `contract_version` 主版本与各契约必需字段子集（check
   报告沿用现有 11 字段集；analyze 信封五键；profile 的 write_tables/metrics；
   plan 报告的 status/findings/nodes），不认识的字段忽略、缺失的必需字段视为
   「检查无法完成」fail-closed（退出码 2）。引擎小版本不锁定。
6. **计划分析格式按服务版本探测。** 影子库 8.0/8.4 的 EXPLAIN FORMAT=JSON 对应
   `mysql-json-v1`/`v2`，探测一次（`SELECT VERSION()` 已有会话）选定；探测失败
   或分析报「格式不支持」→ 降级披露，不重试。

## Risks / Trade-offs

- [已装二进制为 12-17 构建，format JOIN 等 HEAD 修复未含] → 本 change 不消费 format
  面；契约校验按主版本宽松锁定，正式 3.0.0 发布后零改动受益。
- [大输入文件语句数高，逐语句进程开销放大] → SELECT/写路径预检与审核合并为每语句
  一次 `analyze` 调用（多语句单次批量不可用——闸需逐语句失败定位，实测 ~20ms/语句
  在慢 SQL 优化场景可接受；后续可按语句数上限披露）。
- [审核发现与 sqlglot 发现语义重叠（如函数于列上）] → findings 保留双方条目并以
  source 区分，不做去重合并（去重属语义判断，留给 AI 观点层）。
- [计划分析发现误导用户质疑实测结论] → 报告模板把结构发现放在证据区，状态行保持
  两级口径不变。

## Migration Plan

1. 测试先行：适配模块契约校验/错误分类失败测试 → 实现 → 既有 preflight 测试全绿
   （行为不变回归线）。
2. 写路径闸 + 改写候选预检（各带失败测试）。
3. 审核发现与计划结构分析并入（各带失败测试，退出码不变断言）。
4. importlinter 契约同步、help/quickstart 措辞、ADR-0006 修订记录、全门禁 + 手工冒烟。
   回滚：单 change 原子合入；未配置外部引擎时零行为变化，回滚即删除新参数路径。

## Open Questions

（无——关键不确定点已在调研阶段实测收口。）
