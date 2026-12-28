# 变更集规范

墨斗的变更集(change set)是一个目录:按序执行的 SQL 文件 + 一份 manifest。
`pack` 把它合并为可交付脚本并做破坏性预警,`verify` 用它作为回放输入推导期望态。
本规范是 `pack` / `verify` 共同遵守的契约。

参考实例:[examples/changeset-demo](../examples/changeset-demo/)。

## 目录结构

```text
my-changeset/
├── manifest.txt
├── V01__create_orders.sql
├── V02__alter_orders_add_remark.sql
├── V03__add_index_user_amount.sql
└── V04__create_procedure_order_count.sql
```

- **V 命名**:`V<序号>__<描述>.sql`,按序号数值排序执行(非字典序拼名);
- 一个文件可以包含多条语句;序号间留空隙是允许的(迭代历史使然),`pack` 按数值序合并。

## manifest.txt

manifest 是文件清单声明(迭代说明 + 文件序),`pack` 校验目录内容与清单一致,
防漏文件与防多交付:

```text
# 迭代 32:订单域 — 示例变更集(modou pack/verify 演示与冒烟用)
V01__create_orders.sql
V02__alter_orders_add_remark.sql
V03__add_index_user_amount.sql
V04__create_procedure_order_count.sql
```

- `#` 开头的注释行与空行忽略(惯例:首行注记迭代说明),其余每行一个文件名;
- 目录里存在 manifest 未声明的 SQL 文件,或 manifest 声明了不存在的文件 → `pack`
  拒绝交付(退出码 1),指认差异。

## 语句边界与 DELIMITER

- 默认分隔符 `;`;存储过程/触发器/事件体内需要 `DELIMITER <token>` 切换;
- **每个文件结束时必须把分隔符复位为 `;`**——`pack` 有独立守卫强制这一点:
  DELIMITER 块留到 EOF 时,合并产物对 DELIMITER 感知的客户端会跨文件粘连语句,
  且逐文件预警序号错位,`pack` 在打包阶段即报错并指认根因文件;
- 某文件最后一条语句缺分隔符(或 DELIMITER 未复位导致语句粘连)同理在 `pack`
  阶段拒绝——这是「合并后语句边界漂移」守卫,防止预警序号与回放序号错位。

## 多库变更

- 跨库语句用 `USE db;` 切换或显式限定名(`db.table`);
- 无 USE 且未给 `--default-database` 时,首个未限定语句由 MySQL 报 1046、
  `verify` 退出码 2 并给提示;
- 多库变更集的验收报告按库分组,退出码取最严重档。

## 破坏性预警(pack)

`pack` 在合并时做静态预警(不阻断交付,出现在 stderr 与报告里):

- `DROP TABLE` / `DROP COLUMN` / 范围收窄等不可逆 DDL;
- 锁风险:ALGORITHM 瞬时性判定(INSTANT/INPLACE/COPY 口径);
- 无法解析的语句(PARSE.001,warning 级):解析器不支持的形态逐条披露、整轮不中断
  ——结论级输出不依赖解析。版本条件包装语句(`/*!NNNNNN stmt */`)解包后照常
  分析与预警,版本门槛作为事实写入预警文本,产物保留原注释形态。

产物首部固定携带会话字符集前导 `SET NAMES utf8mb4;`:非 ASCII 注释/字面量不依赖
执行端客户端默认字符集。前导不计入语句序号——打包预警序号、verify 回放序号与
变更集语句序号三者保持一致。

跳号提示只服务连续小序号命名(真正防漏,提示指认相邻两文件);时间戳/日期形态
命名(序号本身稀疏是常态)只出一条风格汇总提示,不做逐对检查。目录级提示一律
不归属单一文件(`source_file="-"`)。

**stdout 只承载 SQL 产物**:`pack` 的预警/诊断一律走 stderr,`--output` 缺省即
stdout,重定向交付不会混入非 SQL 文本。

## 交付与验收流程

```text
开发侧                                运维侧
──────                                ──────
my-changeset/ 目录
  │ modou pack ──→ packed.sql ──────→ 交付运维
  │                                     │ 执行
                                      执行前:modou snapshot capture(before)
                                      执行 packed.sql
                                      执行后:modou snapshot capture(after)
  └────────────── modou verify ──────→ 三方 diff:漏执行 / 错执行 / 历史漂移
```

- `verify` 的期望态由影子库(同版本本地容器)回放变更集推导,不靠 DDL 解析拼终态;
- 数据面证据的成立条件:验收默认只覆盖结构面。`verify` 不比较快照样本行,变更集含 DML
  时总会提示「数据面未被验收」(notice 级,不阻塞,退出码不变);样本行可供 `compare`
  做数据对照,但不会改变 `verify` 的结论;
- 交付物**只增不改**:已交付的变更集目录事后不要修改(历史漂移的归因依赖
  「本次变更集内容」与「库里既有状态」的可信边界);同日重复迭代请用新序号新文件。
- 采集/验收的版本地板是 MySQL 8.0(内省依赖 8.0 专有元数据),更老版本入口处
  显式拒绝(退出码 2)。

## 净效果合并的输入约定(merge)

`modou merge <changeset-dir> --previous <上一状态> -o net-effect.sql` 把
「上一状态 → 当前变更集终态」压成净效果增量(ADR-0010)。`--previous` 只接受
两种通用形态,不绑定任何项目目录结构或命名:

- **结构快照 JSON**(`modou snapshot capture` 产物):在影子库按快照灌入得到
  上一状态 P0;快照带采样行时样本随行灌入,结构级快照(无采样)种出的 P0 表为空——
  数据面验证的覆盖范围以 P0 实际内容为准,报告写明种子形态与指纹;
- **SQL 目录**:目录下全部 `.sql` 按文件名字节序(`LC_ALL=C`)逐文件回放进空
  影子库得到 P0。SQL 目录不要求 V 命名与 manifest(它不是变更集,只是可回放的
  状态载体);目录内有子目录时不递归;语句未带库名限定时由 `--default-database`
  提供宿主库(与变更集回放同口径)。

输入约定与边界:

- 既有交付文件**只读**:`--previous` 指向的快照/SQL 目录与变更集目录都不被
  写入或清理;`-o` 目标文件已存在时拒绝覆盖(退出码 2),产物永远落新文件;
- 变更集侧与 `pack`/`verify` 同规范(V 命名 + manifest);变更集回放失败
  (语句在 P0 上报错)属输入错误,退出码 2;
- 净效果产物 = 净效果 DDL(新对象取终态定义、变更对象按五面差异、消失对象删除)
  - 原变更的 DML(按原顺序,仅过滤作用于终态不存在表的语句;零行 UPDATE 原样
    保留,不做行级净效果反推);
- 生成物必须先通过「种子 + 产物 ≡ 种子 + 变更集」的结构 + 数据全维度等价验证
  才落盘;验证不通过不落盘,报告携带差异明细。

## 退出码

| 命令      | 0              | 1                                | 2              |
| --------- | -------------- | -------------------------------- | -------------- |
| `pack`    | 打包成功       | 拒绝交付(manifest 不符/边界漂移) | 环境或输入错误 |
| `verify`  | 全部一致       | 存在差异结论                     | 环境或输入错误 |
| `compare` | 两态等价       | 存在差异（结构或数据）           | 环境或输入错误 |
| `merge`   | 验证通过已落盘 | 等价验证不通过（未落盘）         | 环境或输入错误 |

完整语义见 [formats.md](formats.md)「各命令退出码语义」。
