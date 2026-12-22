# Tasks

## 1. 打包外部规范预警（测试先行）

- [x] 1.1 写失败测试 `tests/changeset/test_pack_advisory.py`：外部命中并入预警区
      （新 kind、级别三档映射、语句定位）、打包成败与退出码不受预警影响、
      程序缺失/超时/畸形输出 → 退出码 2 且不产产物、未配置零变化（预警仅既有
      类别）、DELIMITER 块不送审；先运行确认失败
- [x] 1.2 实现：`pack_changeset` 增可选外部审核参数（复用 `modou.liannu` analyze
      适配），逐文件批量送审、DELIMITER 块剥离、statement index 对齐并入
- [x] 1.3 报告披露：打包 JSON 增可选字段（引擎版本、送审语句数、命中数、跳过
      块数）；人读文本预警行带规则编号

## 2. 表面层同步与门禁

- [x] 2.1 CLI `pack --liannu-bin`（help 文案去版本锁定表述）；server 参数同步；
      `tests/mcp/test_parity.py` 同传断言扩展到 pack
- [x] 2.2 `ui/src/types.ts` 预警 kind 联合类型扩新值（未知 kind 兜底渲染断言）；
      ui 门禁（typecheck/lint/test）绿
- [x] 2.3 `docs/quickstart.md` 打包一节更新（opt-in 说明、级别映射、退出码语义）
- [x] 2.4 全门禁绿 + 手工冒烟：真实变更集目录跑通外部预警并入与不可用路径，
      行为变化附实证记录

## Workflow follow-up

- 归档前核对 spec delta 场景与实现一一对应（MODIFIED 6 场景）
- 归档时同步主规格 Purpose（打包预警来源扩外部规范审核一句）
