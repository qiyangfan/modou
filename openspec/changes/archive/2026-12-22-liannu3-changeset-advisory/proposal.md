# Proposal

## Why

变更车道全链路（pack、verify）没有任何外部 SQL 安全判定环节：打包预警仅靠内置
sqlglot 结构判断（破坏性/锁风险两类）。外部安全引擎 3.0.0 的规范审核面含 50 条
DDL 建表规则与语义/性能/风格包，可在交付前把「建表不规范、隐式风险」一并预警，
且同为本地确定性进程、不连库不联网。变更集天然全是写语句，只读判定闸不适用
（实测 DDL/DML 一律拦截），规范审核是唯一正确的接入面。

## What Changes

- `modou pack` 新增可选 `--liannu-bin`：逐语句运行外部规范审核（跳过 DELIMITER
  块），审核命中以新预警类别并入打包产物（kind 加法扩展，既有四类 kind 拼写与
  语义零变化），级别三档映射到既有预警级别。
- 外部审核不影响打包成败与退出码（预警属交付建议，验收结论仍由回放推导）；
  外部审核程序缺失、超时或输出无法解析时以环境错误退出码 2 结束（配置了就该
  工作，不做静默降级）。
- 打包报告披露：外部审核开启时附引擎版本与逐语句命中计数；未配置时零行为变化。
- verify 不接入：回放仍是验收唯一裁判（ADR-0004），外部审核结论不进验收退出码。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `changeset-verify`：打包零遗漏需求扩展——预警来源增加可选的外部规范审核。

## Impact

- 修改：`src/modou/changeset/pack.py`（逐语句预警漏斗增外部审核类别）、
  `src/modou/cli.py`（pack 新参数）、`src/modou/server/__init__.py`（参数同步）、
  `src/modou/report/`（pack 报告披露字段）、`tests/changeset/`、
  `tests/mcp/test_parity.py`
- 报告契约：`StatementWarning.kind` 新增值（加法）；JSON 加法兼容；UI 类型面
  需同步新 kind（ui/src/types.ts 开放结构）
- 依赖：复用 Change A 落位的共享适配模块与 ADR-0006 修订

## Non-goals

- verify 不接外部审核：回放是验收唯一裁判，外部审核结论永不进验收退出码。
- 不接入只读判定闸（check）：变更集全是写语句，判定面必然拦截，属误用。
- 不做审核命中与内置破坏性预警的去重合并。
- 不接 lint / patrol / optimize 车道（各自独立 change）。
