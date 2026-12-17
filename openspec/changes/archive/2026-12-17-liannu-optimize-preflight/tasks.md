# Tasks

## 1. 预检测试

- [x] 1.1 为预检适配增加 PASS、BLOCKED、ERROR、畸形 JSON、超时和命令缺失测试，并先运行确认失败
- [x] 1.2 为 optimize 增加阻断 SELECT 不启动影子库、未配置时不调用程序、UPDATE/DELETE 不预检的测试，并先运行确认失败

## 2. 内核与表面接线

- [x] 2.1 实现无 shell、stdin JSON 调用和确定性错误映射，并接入 `run_optimize`；运行预检与 optimize 单元测试
- [x] 2.2 将 `--liannu-bin` 参数接入 CLI 和 MCP，并验证两种表面在相同输入下返回相同报告/退出码

## 3. 文档与本地联调

- [x] 3.1 更新 optimize 使用文档与 ADR-0006，并确认只读预检范围及 sqlglot 的职责写清楚
- [x] 3.2 使用本地 Liannu 2.0 CLI 验证 MySQL SELECT 的 PASS/BLOCKED/ERROR 与 DDL lint 隔离，并运行 optimize 测试和 OpenSpec 严格校验

## Workflow follow-up

- 评审通过后归档此变更。
