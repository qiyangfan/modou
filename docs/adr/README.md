# ADR 索引

架构决策记录（Architecture Decision Records）。新决策追加编号，不改写已接受决议；
推翻旧决议时新建 ADR 并在被取代者头部标注。格式：状态/日期/依据 → 决策 → 理由 → 后果。

| 编号                                                     | 决策                                  | 状态                                   |
| -------------------------------------------------------- | ------------------------------------- | -------------------------------------- |
| [ADR-0001](ADR-0001-positioning-and-non-goals.md)        | 定位、生态位与 Non-goals              | 接受                                   |
| [ADR-0002](ADR-0002-form-trinity-and-license.md)         | 形态三位一体与开源许可证              | 接受                                   |
| [ADR-0003](ADR-0003-deterministic-referee-ai-advisor.md) | 确定性代码当裁判，AI 只当顾问         | 接受                                   |
| [ADR-0004](ADR-0004-replay-over-parsing.md)              | 回放推导期望态，不用解析器拼终态      | 接受                                   |
| [ADR-0005](ADR-0005-mysql-first-postgres-next.md)        | MySQL 先行，PostgreSQL 次之           | 接受                                   |
| [ADR-0006](ADR-0006-tech-stack-python-uv-sqlglot.md)     | 技术栈：Python 3.12+ / uv / sqlglot   | 接受                                   |
| [ADR-0007](ADR-0007-changeset-convention-flyway.md)      | 变更集规范向 Flyway 靠拢              | 接受                                   |
| [ADR-0008](ADR-0008-multi-instance-by-default.md)        | 默认多实例多库                        | 接受                                   |
| [ADR-0009](ADR-0009-ai-analyst-hybrid-architecture.md)   | AI 当分析师——确定性工程 × AI 混合架构 | 接受（部分取代 ADR-0003 的 AI 职责面） |
| [ADR-0010](ADR-0010-deep-merge-via-dual-replay.md)       | 深度合并由双态回放与内省对照推导      | 接受（应用并细化 ADR-0004，未取代）    |
| [ADR-0011](ADR-0011-two-state-equivalence.md)            | 两态等价校验是一等能力                | 接受（与 verify 并列，不互相替代）     |
