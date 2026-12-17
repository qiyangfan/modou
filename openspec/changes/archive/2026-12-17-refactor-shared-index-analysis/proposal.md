# 提案：索引关系判定下沉到共享内核

## Why

未用索引巡检依赖 `optimize.sideeffects` 中的索引视图、外键依赖和冗余关系算法；这些算法同时服务优化与巡检，却归在优化专属模块下。当前导入分层门禁允许这条依赖，后续优化改动可能无意影响巡检，且模块所有权不符合职责边界。

## What Changes

- 将只依赖快照元数据的索引视图、外键依赖与冗余关系判定迁入中立的内核模块，供 `patrol` 和 `optimize` 共用。
- 将候选索引告警、索引数量上限与写放大说明留在优化域；未用统计、巡检状态和报告转换留在巡检域。
- 加强导入边界，使巡检和优化都依赖共享索引分析能力，而不是巡检反向依赖优化实现。
- 保持现有冗余判定与报告行为不变；该变更不引入用户可见行为或契约变化，因此使用 `skip_specs`。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

无。此次仅调整内部模块所有权与依赖方向，不改变现有规格描述的行为。

## Impact

- 代码：`src/modou/optimize/sideeffects.py`、`src/modou/patrol/unused_indexes.py`，新增共享索引分析模块。
- 架构门禁：`pyproject.toml` 的导入层与相关依赖契约。
- 测试：`tests/optimize/test_sideeffects.py`、`tests/patrol/test_unused_indexes.py`，以及必要的导入边界覆盖。
- 不增加运行时依赖，不改变 CLI/MCP 参数、报告 JSON、退出码、数据库访问或多库处理。

## 受影响 ADR

- **ADR-0002**：把内核内的能力依赖保持为清晰、单向的模块边界。
- **ADR-0008**：共享判定保持纯函数式输入，不引入连接单例或单库假设。

## 不做清单（Non-goals）

- 不改变索引冗余、唯一性、前缀索引、表达式索引或外键依赖的判定语义。
- 不改变未用索引观察窗、性能统计采集、索引数量阈值、建议文案或报告格式。
- 不重构 diff、优化候选类型、CLI/MCP 用例编排、AI 观点解析或其他重复工具函数；这些作为后续独立评审项记录。
- 不为使用设计模式而引入 Strategy、Factory、注册表或插件框架。
- 不修改或归档工作区中已有的 `liannu-optimize-preflight` 变更。
