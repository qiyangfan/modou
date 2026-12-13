# 设计：净效果交付（merge + compare）

## 1. 命令面

- `modou compare`：`--left` / `--right` 各自接受快照 JSON 或实时 DSN（多库重复指定）；
  `--with-data` 显式开启数据面行对照。缺省结构面，报告注明数据面覆盖。
- `modou merge <changeset-dir> --previous <snapshot|state-dir> -o out.sql`：
  `--previous` 接受结构快照或 SQL 目录（按文件名序回放成上一状态）；对既有交付文件只读。
- MCP 工具与 CLI 子命令 1:1；报告 JSON 契约与退出码语义入 `docs/formats.md`。

## 2. 两态等价内核（compare）

- **结构面**：复用 snapshot / threeway / drift 的对象分类与归一（空白归一、AUTO_INCREMENT 剥离）；
  维度覆盖对象存在性、表选项、库字符集、列、索引、外键、CHECK。
- **数据面**：仅当两侧都具备数据证据（快照采样行或实时连库 + `--with-data`）才比对；
  按主键/唯一键稳定序分页读取，无锚点表按全列排序摘要并标注"无稳定锚点"；覆盖全表、不截断。
- **结论分级**：结构等价（数据未验证） / 全维度等价 / 存在差异（按库、对象、维度定位）。
- **退出码**：0=等价，1=存在差异，2=环境或输入错误；与 verify 并列，措辞不得越权。

## 3. 净效果生成（merge）

- **双态构造**：P0 = `--previous` 种子库；在 P0 上应用变更集得到 P1（目标态）；
  两侧均来自真实回放/灌入，全程不依赖 DDL 解析拼终态（ADR-0004 / ADR-0010）。
- **DDL 合成**：新表取 P1 `SHOW CREATE TABLE` 原文（剥离 AUTO_INCREMENT 计数器）；
  变更表按五面 diff 输出 ADD / MODIFY / DROP 并携带列位置锚定；删表 DROP；
  表选项与库字符集差异按同口径输出。
- **DML 保留**：变更集内的 INSERT / UPDATE / DELETE 按原顺序保留，仅过滤作用于终态不存在表的语句；
  不做行级净效果反推（零行 UPDATE 与回填语句必须原样可见）。
- **验证门槛**：P2 用与 P0 相同的种子重建，执行生成物后与 P1 做全维度等价判定；
  任何差异非空即失败，不写产物并保留现场。
- **确定性**：文件遍历与输出排序固定 `LC_ALL=C`；同一输入两次生成的 DDL 部分字节一致
  （出处头时间戳除外）；目标文件已存在时拒绝覆盖。

## 4. 报告与格式

- compare / merge 报告沿用现有 JSON 报告习惯：版本、生成时间、按库分组的结论列表
  （对象类型 / 名称 / 维度 / 两侧取值 / 数据面覆盖标注）；人读渲染与 JSON 双出口。
- merge 额外输出：生成物路径、应用前置（上一状态指纹）、验证结论摘要、被过滤的 DML 列表。

## 5. 复用与模块边界

- 等价内核放 `modou.diff` 之下的独立模块（或新 `modou.equivalence`），复用 snapshot 模型与
  threeway 归一；merge 车道复用 replay/container 的双库编排与 changeset 发现。
- CLI 与 MCP 只做参数解析与展示（ADR-0002）；内核不依赖表面层（import-linter 守门）。

## 6. 兼容与迁移

- 纯增量：新增子命令与 MCP 工具，既有命令行为与退出码不变。
- 文档同步：quickstart、changeset-spec、formats、ADRs 索引；known-issues M-006 / M-007 状态更新。

## 7. 测试策略（测试先行）

- **结构面**：逐维度差异用例（列/索引/FK/CHECK/表选项/库字符集），等价与差异各一组。
- **数据面**：行增删改、无主键表、采样缺失（必须显式限定）、`--with-data` 未开启。
- **merge**：建了又拆零净效果、列改名/改型、索引与 CHECK 增删、零行 UPDATE 保留、
  退役表 DML 过滤、验证失败不落盘、两次生成字节一致。
- 影子库 fixture（`MOUDO_TEST_SHADOW=1`）跑集成，纯逻辑用单测；容器集成不进默认离线门禁。
