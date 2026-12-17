# Tasks

## 1. 锁定当前语义与依赖边界

- [x] 1.1 为重复索引、非唯一前缀、唯一前缀、前缀长度、表达式索引和外键依赖补充优化/巡检回归用例；
      运行 `uv run pytest tests/optimize/test_sideeffects.py tests/patrol/test_unused_indexes.py` 并记录现有结果。
- [x] 1.2 将 `patrol` 与 `optimize` 设为同一导入层，运行 `uv run lint-imports` 并确认当前巡检到优化的导入触发契约失败。

## 2. 提取共享索引判定

- [x] 2.1 新建 `modou.index_analysis`，迁移纯元数据视图、外键依赖及冗余配对算法；运行第 1 组焦点测试并保持所有边界结果不变。
- [x] 2.2 让巡检和优化分别从共享模块使用算法，将共享模块置于两业务域下层；运行 `uv run lint-imports` 并确认全部架构契约通过。

## 3. 验收兼容性

- [x] 3.1 运行优化与巡检测试及全项目门禁；核对巡检冗余结果、优化副作用说明、报告 JSON 字段/顺序和 CLI/MCP 报告保持不变。
