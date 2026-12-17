# Spec Delta

## ADDED Requirements

### Requirement: optimize 可选只读安全预检

用户显式配置安全检查程序时，optimize SHALL 在启动影子库前预检每条 SELECT；拦截、分析错误或检查程序不可用 SHALL 以输入或环境错误退出码 2 结束。未配置时行为 SHALL 保持不变。

#### Scenario: SELECT 被安全策略拦截

- **GIVEN** 用户为 optimize 配置了安全检查程序，输入含一条被策略拦截的 SELECT
- **WHEN** optimize 开始分析
- **THEN** 在启动影子库前以退出码 2 拒绝该语句，并显示语句序号与拦截码

#### Scenario: 安全检查无法完成

- **GIVEN** 用户已配置安全检查程序，但程序缺失、超时、返回错误结论或输出无法解析
- **WHEN** optimize 开始分析
- **THEN** 在启动影子库前以退出码 2 结束，并说明安全检查失败

#### Scenario: 未启用预检

- **GIVEN** 用户未配置安全检查程序
- **WHEN** optimize 分析 SELECT、UPDATE 或 DELETE
- **THEN** 按既有流程处理，不执行外部安全预检

#### Scenario: lint 的 DDL 不经过只读预检

- **GIVEN** 用户通过 lint 审核含 DDL 的迁移文件
- **WHEN** lint 扫描语句
- **THEN** 只运行既有静态规则，不调用安全检查程序
