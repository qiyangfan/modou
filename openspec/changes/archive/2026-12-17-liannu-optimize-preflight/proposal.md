# Proposal

## Why

Modou 的 optimize 会把只读 SQL 送入本地影子库分析，但目前没有可选的独立安全预检。Liannu 2.0 已提供 MySQL 判定 CLI；在用户明确启用时先拦截危险只读查询，可以在创建影子容器前给出确定性结果。

## What Changes

- 为 optimize 增加可选 Liannu CLI 预检，只检查 SELECT 候选；UPDATE/DELETE 仍沿用当前优化流程。
- CLI 与 MCP 共用同一内核参数和结果，预检拦截、引擎错误或命令不可用均以确定性输入/环境错误退出。
- 不启用预检时维持现有行为；lint 和含 DDL 的输入不接入此检查。
- 修订 ADR-0006，明确 sqlglot 仍是优化分析解析器，Liannu 仅作为显式启用的安全闸。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `sql-optimize`:增加可选的只读 SQL 安全预检及其退出码、失败语义。

## Impact

- `src/modou/optimize`、CLI 与 MCP optimize 参数、相关测试和用户文档。
- `openspec/specs/sql-optimize/spec.md` delta 与 ADR-0006。
- 本地验证通过 `--liannu-bin` 指向工作区构建的 Liannu CLI；不增加 Python 运行依赖或发布包。

## Non-goals

- 不对 lint 的 DDL 或其他 SQL 执行 Liannu 只读检查。
- 不把 Liannu 作为候选生成、AST 分析、影子库实证或报告判定的替代品。
- 不发布 Liannu、Modou 或任何包。
