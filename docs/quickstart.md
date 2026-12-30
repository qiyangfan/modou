# 快速上手

五分钟走通四车道最小链路。前置:Python 3.12+、`uv tool install modou`(或源码
`uv sync`)、一个可连接的 MySQL 8.0+ 与本地 podman 或 docker(verify/optimize
的影子库用,lint 不需要)。

约定:下文 `--dsn mysql://user:pass@host:3306` 处替换为你的连接串;`库名` 替换为
目标库。账号需全量元数据可见(information_schema 按权限静默过滤,工具无法自检
「少看了对象」)。

## 1. 变更验收(pack + verify)——交棒防漏

```bash
# 运维执行前:只读快照(期望态基线)
modou snapshot capture --dsn mysql://user:pass@host:3306 -d 库名 -o before.json

# 开发侧:变更集打包(合并脚本 + 清单校验 + 破坏性预警)
modou pack my-changeset/ -o packed.sql

# ……运维执行 packed.sql……

# 运维执行后:只读快照(实际态)
modou snapshot capture --dsn mysql://user:pass@host:3306 -d 库名 -o after.json

# 三方 diff 验收:漏执行 / 错执行 / 历史漂移,一次说清
modou verify my-changeset/ --baseline before.json --after after.json \
    --default-database 库名 --report-json report.json
```

退出码契约(可作 CI 卡点):**0** = 全部一致;**1** = 存在差异结论(报告指认对象与
维度);**2** = 环境或输入错误。多库聚合取最严重档。

可选外部规范审核(opt-in,本地进程,零网络):打包时加 `--liannu-bin` 可对每条语句
追加外部规范审核预警(新 `advisory` 类别,级别三档映射,不改变打包成败与退出码;
存储过程块不送审)。程序不可用时以退出码 2 结束,未配置时行为不变。

数据面证据的成立条件:验收默认只覆盖**结构面**。`verify` 不比较快照样本行,变更集含
UPDATE/INSERT/DELETE/REPLACE/MERGE 或过程调用时,会提示「数据面未被验收」(不阻塞,退出码不变);
样本行可供 `compare` 做数据对照,但不会改变 `verify` 的结论。

```bash
# 本机浏览器看报告(仅 localhost,只读,无登录)
modou ui --report report.json
```

变更集怎么写(目录结构、manifest、DELIMITER、多库约定)见
[changeset-spec.md](changeset-spec.md);端到端案例(含真实输出)见
[examples/changeset-demo](../examples/changeset-demo/)。

## 2. SQL 优化(optimize)——建议必须过实证关

```bash
# 采样快照(带确定性样本数据,供影子库实证)
modou snapshot capture --dsn mysql://user:pass@host:3306 -d 库名 \
    --sample-rows 500 -o baseline.json

# 慢语句文件:一条或数条 SELECT/UPDATE/DELETE
modou optimize slow-sql.sql --baseline baseline.json --default-database 库名
```

可选地，在启动影子库前用本机 Liannu CLI（SQL 报告契约 2.x/3.x）做安全预检与证据增强：

```bash
modou optimize slow-sql.sql --baseline baseline.json --default-database 库名 \
    --liannu-bin /path/to/liannu
```

该选项全部 opt-in，未提供时保持既有流程。配置后的行为：

- SELECT 先过只读判定闸，再取规范审核证据；被拦截、检查报错或程序不可用都以
  退出码 2 结束；
- UPDATE/DELETE 走结构闸（单条语句且写目标可识别），不经过只读判定；
- AI 改写候选同样过只读预检，被拦截的候选丢弃并在报告披露；
- 逐语句并入规范审核发现与影子 EXPLAIN 的计划结构发现（证据级，不改变两级状态
  与退出码；依赖缺位被跳过的审核规则在报告中披露）。

获取渠道：`cargo install liannu-cli`、GitHub Release tarball，或
`uv pip install liannu`（PyPI wheel 同样提供 `liannu` 命令入口）。`lint` 车道的
外部规则源与自动修正见第 3 节及 [rules.md](rules.md) 外部规则源一节。

每条候选带两级状态:**实测提升 X%**(影子库建索引前后 EXPLAIN 代价对比,统计
显式拉平)或 **未验证**(实证关未过,如代价未降低/冗余索引/影子阶段失败)。
配置 BYOK 三元组后另有 AI 诊断(可选,观点不影响结论分级)。
端到端案例见 [examples/optimize-demo](../examples/optimize-demo/)。

## 3. 规则审核(lint)——零数据库,可进 pre-commit

```bash
modou lint path/to/sql/            # 目录或文件,静态规则,零网络
modou lint my.sql --report-json lint-report.json
```

26 条 SOAR 子集规则,清单与阈值见 [rules.md](rules.md);`modou.toml` 可禁用规则
或调阈值,`--skip-rule` 单次跳过。任意已启用规则命中 → 退出码 1。

可选外部规则源(opt-in,本地进程,零网络):`--liannu-bin` 追加 217 条规范审核规则
(级别三档映射,外部规则 ID 走同一跳过体系);`--catalog-snapshot baseline.json` 由
快照构建 schema 目录解锁 23 条 schema-aware 规则;`--fix-dry-run` / `--fix` 仅应用
安全级自动修正。详见 [rules.md](rules.md) 外部规则源一节;程序不可用时以退出码 2
结束,未配置时行为不变。

## 4. 漂移洞察(patrol)

```bash
# 两轮快照的结构漂移
modou patrol drift --baseline before.json --after after.json --report-json drift.json

# 未用索引分层判定(观察窗内低用 → 确认未用,附 DROP 语句)
modou patrol unused-indexes --dsn mysql://user:pass@host:3306 -d 库名 \
    --observe-days 7 --report-json unused.json

# 慢日志指纹聚合(pt-query-digest 口径)
modou patrol slowlog mysql-slow.log --report-json slowlog.json

# 可选:聚合结果交外部引擎做确定性负载分析(阈值口径:最大耗时 >1000ms
# 或扫描 >100000 行;指纹超 1000 条按累计耗时截断并披露)
modou patrol slowlog mysql-slow.log --liannu-bin /path/to/liannu

# 跨信号综合摘要(可选 AI 叙事,未配置零网络)
modou patrol summarize --drift drift.json --unused unused.json \
    --report-json summary.json
```

## 5. 两态等价与净效果(compare + merge)——状态证明与深度合并

verify 证「执行忠实度」,compare 证「两个状态是否等价」——回滚验收、灾备恢复、
交付件审计都用它;merge 把「上一状态 → 当前终态」压成净效果增量(建了又拆的
中间对象不进产物),深度合并见 [ADR-0010](adr/ADR-0010-deep-merge-via-dual-replay.md)。

```bash
# 两态等价:快照对快照(缺省只比结构面,报告显式标注数据面覆盖)
modou compare --left before.json --right after.json --report-json cmp.json

# 实时库对快照 + 数据面逐行对照(--with-data;实时侧必须 -d 指定库)
modou compare --left mysql://user:pass@host:3306 -d 库名 \
    --right after.json --with-data
```

退出码契约(可作 CI 卡点):**0** = 等价(数据面未对照时报告写明
「结构等价、数据未验证」,措辞不越权);**1** = 存在差异(结构或数据);
**2** = 环境或输入错误。

```bash
# 净效果生成:上一状态(快照或 SQL 目录)+ 当前变更集 → 净效果增量脚本
# 生成物必须先通过「种子 + 产物 ≡ 种子 + 变更集」的全维度等价验证才落盘
modou merge my-changeset/ --previous prev.json -o net-effect.sql \
    --report-json merge.json
```

merge 的产物只含净效果 DDL(新表取终态定义、变更表按五面差异发 ALTER、
消失对象删除)与原变更的数据语句(按原顺序,零行 UPDATE 原样保留,仅过滤
作用于终态不存在表的语句);验证不通过不落盘并保留差异明细;同一输入重复
生成的 DDL 部分字节一致。既有交付文件只读,目标文件已存在时拒绝覆盖。

## 下一步

- 变更集规范:[changeset-spec.md](changeset-spec.md)
- MCP 接入(宿主 Agent 委托):[demo-agent.md](demo-agent.md)
- 退出码与数据格式契约:[formats.md](formats.md)
