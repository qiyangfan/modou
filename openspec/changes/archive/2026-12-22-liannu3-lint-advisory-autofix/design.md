# Design

## Context

lint 引擎 `lint_paths(paths, rules, thresholds, disabled)` 已把规则作为参数
（`lint/engine.py:79`），但调用方全部写死内置 `RULES`；命中结构 `Hit(rule_id, level,
file, line, message, suggestion)` 与退出码映射（0/1/2）已冻结。分层约束：lint 是
低层，不能 import optimize/patrol/snapshot/report；共享适配模块 `modou.liannu` 由
Change A 落位在 lint 之下，lint 可直接消费。快照模型 `TableDef.ddl` 保存归一化
建表原文，是外部引擎目录的现成输入。

外部引擎事实（3.0.0，实测）：`analyze --catalog <file> --format json` 单次接受多语句，
信封含 `advisory`（逐条 rule/level/message/statement/location/params/suggestion/fix）
与 `skipped_rules`（目录依赖缺位披露）；`rules --json` 输出 217 条权威清单（含
default_level 与依赖标记）；`fix --dialect mysql --file ... [--fix|--fix-dry-run]`
仅应用 safe 修正（应用后复检回滚、重叠整组放弃），dry-run 输出统一 diff + 逐文件
统计；`catalog --dialect mysql` 从 CREATE TABLE 语句构建目录 JSON（实测 mysql 下
nullable/primary_key/indexes_complete 齐全）。

## Goals / Non-Goals

**Goals:**

- 内置 26 条规则零变化；外部命中、目录增强、自动修正三个能力全部显式可选。
- 外部命中完全复用既有 Hit 结构与退出码映射，报告契约加法兼容。

**Non-Goals:**

- 见 proposal Non-goals（MIG 包、unsafe 修正、内置规则 schema-aware、命中去重）。

## Decisions

1. **外部审核走 `analyze` 每文件单次批量调用，语句对齐靠 statement index。** lint
   已按文件切语句并保留行号；一次调用摊薄 ~20ms 进程开销。备选：逐语句调用——
   被拒：大变更集下开销线性放大且无收益。
2. **级别映射 error→error / warning→warning / hint→info，规则 ID 原样保留。** 内置
   Hit.level 三值已冻结；外部 `SEM.001` 等 ID 与内置 `ARG.001` 空间不相交，跳过
   体系（`--skip-rule`、`[lint].disable`）按 ID 字符串并集工作，已知规则校验扩为
   「内置清单 ∪ `rules --json` 运行时查询（配置外部程序时）」。
3. **目录构建落 snapshot 层（`snapshot/export_catalog`），lint 只收目录文本。**
   lint 不能 import snapshot（分层）；snapshot 可向下 import `modou.liannu`。导出
   函数逐表取 `TableDef.ddl` 喂 `catalog --dialect mysql`，拼合为单目录 JSON；
   lint 内核把目录写临时文件传 `analyze --catalog`。备选：lint 收快照路径自解析
   JSON——被拒：制造对快照模型的隐式耦合，破坏分层。
4. **自动修正直接调用引擎 `fix` 面，modou 不自行实现补丁应用。** 引擎自带安全
   语义（复检回滚/重叠放弃/幂等）；modou 只做参数编排与报告：干跑默认（`--fix-dry-run`
   输出 diff 不落盘），显式 `--fix` 写回后重跑完整 lint 产出最终命中（含内置规则），
   统计（applied/rolled_back/abandoned/skipped_unsafe）进报告。不暴露 unsafe 通道。
5. **不可用即环境错误（退出码 2），不做部分结论。** 与 optimize 预检同口径：
   配置了就该工作，静默降级会让「已审」与「未审」不可区分；失败边界（缺失/超时/
   畸形输出/退出码错配）由共享适配层统一分类。

## Risks / Trade-offs

- [外部命中数量级增大（217 规则 vs 26），存量流水线退出码可能由 0 变 1] → 外部源
  必须显式配置才启用，属 opt-in 行为变化；quickstart 与 help 注明。
- [advisory 位置精度依赖引擎 location 字段] → 无 location 的命中退回语句起始行，
  不臆造精度。
- [临时目录文件传递目录 JSON] → 进程调用面只收文件路径（引擎 MCP 面才收内联）；
  临时文件用完即删，失败路径同样清理。
- [`rules --json` 每次运行多一次进程调用（~20ms）] → 仅在配置外部程序时执行一次；
  跳过校验错误消息列出最近的合法 ID 示例。

## Migration Plan

1. 测试先行：外部命中映射/不可用分类失败测试 → analyze 适配（复用 Change A 共享层）。
2. 跳过体系扩展 + 目录增强（snapshot 导出函数测试先行）。
3. 自动修正（干跑/写回/统计测试先行）。
4. CLI/MCP 参数同步（parity 断言）→ 全门禁 + 手工冒烟（断网环境验证纯静态约束）。
   回滚：全部能力 opt-in，未配置时零行为变化；单 change 原子回退。

## Open Questions

（无。）
