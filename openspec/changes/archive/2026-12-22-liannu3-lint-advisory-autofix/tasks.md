# Tasks

## 1. 外部规范审核源（测试先行）

- [x] 1.1 写失败测试 `tests/lint/test_external_advisory.py`：外部命中并入
      （ID 原样/级别三档映射/行号定位含语句行偏移）、计入汇总与退出码 1、
      程序缺失/超时/畸形输出/退出码错配 → 退出码 2、未配置零变化、
      `--skip-rule` 与配置文件均可关闭外部规则；先运行确认失败
- [x] 1.2 实现：`lint_paths` 增可选外部审核参数（复用 `modou.liannu` analyze 适配），
      每文件单次批量调用、statement index 对齐并入 Hit
- [x] 1.3 已知规则集扩展：配置外部程序时运行时查询外部规则清单并入校验集合，
      未知规则错误消息含合法 ID 示例

## 2. schema 目录增强（测试先行）

- [x] 2.1 写失败测试 `tests/snapshot/test_export_catalog.py`：由含多库多表的快照
      构建目录 JSON（表/列/主键齐备）、空快照/损坏快照报错、产物可被外部引擎
      接受；先运行确认失败
- [x] 2.2 实现 `snapshot/export_catalog`（逐表 DDL 喂引擎 catalog 面，拼合单目录）
- [x] 2.3 写失败测试：`--catalog-snapshot` 时目录依赖规则生效（正例命中）、
      未提供快照时 skipped_rules 披露进报告、目录构建失败退出码 2；
      实现目录透传与临时文件传递

## 3. 自动修正（测试先行）

- [x] 3.1 写失败测试：干跑输出 diff 与统计且文件不变；写回仅应用安全级修正、
      统计（应用/回滚/放弃/跳过）进报告；修正后重跑审核的最终命中一致；
      未配置外部程序时请求修正退出码 2；先运行确认失败
- [x] 3.2 实现 `--fix-dry-run` / `--fix`（编排引擎 fix 面，写回后重跑完整 lint）

## 4. 表面层同步与门禁

- [x] 4.1 CLI 三个新参数（help 文案即 MCP 工具描述）；server 参数同步；
      `tests/mcp/test_parity.py` 同传断言扩展
- [x] 4.2 `docs/rules.md` 增补外部规则源一节（217 条清单指向引擎权威表、MIG 包
      不可用说明、目录依赖规则清单）
- [x] 4.3 `docs/quickstart.md` lint 一节更新（opt-in 说明、退出码语义注记）
- [x] 4.4 全门禁绿 + 手工冒烟：断网环境跑通外部命中/跳过/目录增强/干跑修正，
      确认零网络请求；行为变化附实证记录

## Workflow follow-up

- 归档前核对 spec delta 场景与实现一一对应（MODIFIED 4 场景 + ADDED 11 场景）
- 归档时同步主规格 Purpose（外部规则源与自动修正定位）
