# 任务：净效果交付（merge + compare）

> 回放/diff 类任务一律测试先行：先写失败测试再实现。
> 容器集成用例挂 `MOUDO_TEST_SHADOW=1`，默认离线门禁不跑；纯逻辑下沉单测。

## 0. 提案与决策（本批已完成）

- [x] 0.1 proposal / design / spec delta / tasks 全件落盘
- [x] 0.2 ADR-0010（双态回放深度合并）与 ADR-0011（两态等价一等能力）接受并登记索引

## 1. 契约与文档

- [x] 1.1 `docs/formats.md` 增加 compare / merge 报告 JSON 与退出码契约（先写契约样例，再实现）
- [x] 1.2 `docs/quickstart.md` 增加两态等价与净效果生成的最小链路
- [x] 1.3 `docs/changeset-spec.md` 写明 merge 的输入约定（上一状态 = 快照或 SQL 目录）

## 2. 两态等价内核（测试先行）

- [x] 2.1 失败测试：结构五面 + 表选项 + 库字符集的等价/差异维度与 exit 0/1
- [x] 2.2 失败测试：数据面行级对照（增删改、无主键表稳定序、采样缺失显式限定）
- [x] 2.3 实现等价内核（复用 snapshot / threeway / drift 归一），2.1–2.2 转绿
- [x] 2.4 失败测试 + 实现：报告 JSON（按库分组、对象/维度/两侧取值、数据面覆盖标注）

## 3. compare 命令面（测试先行）

- [x] 3.1 失败测试：CLI 参数校验（snapshot / DSN）、exit 0/1/2、人读与机读双出口
- [x] 3.2 实现 `modou compare`，复用 2.x 内核
- [x] 3.3 MCP 工具 1:1 注册 + parity 测试

## 4. 净效果生成（测试先行）

- [x] 4.1 失败测试：新表终态 CREATE（剥 AUTO_INCREMENT）、删表 DROP、五面 ALTER 位置锚定
- [x] 4.2 失败测试：建了又拆零净效果；列改名/改型；索引与 CHECK 增删
- [x] 4.3 失败测试：DML 原序保留、退役表语句过滤、零行 UPDATE 必须保留
- [x] 4.4 实现 DDL/DML 合成与稳定排序（`LC_ALL=C`），两次生成字节一致
- [x] 4.5 失败测试 + 实现：验证门槛（P2 + 增量 ≡ P1 全维度等价；失败不落盘、保留现场）

## 5. merge 命令面

- [x] 5.1 `modou merge` CLI（`--previous` 快照或 SQL 目录，只读既有交付件，拒绝覆盖）
- [x] 5.2 MCP 工具 1:1 注册 + parity 测试；报告渲染
- [x] 5.3 更新 `docs/known-issues.md`：M-006 / M-007 状态推进

## 6. 验收

- [x] 6.1 影子库集成用例全绿（`MOUDO_TEST_SHADOW=1`）
- [x] 6.2 真实变更集手工冒烟：生成 → 等价验证 → 二次生成一致性，证据附 PR 说明
- [x] 6.3 全量门禁：ruff / mypy / pylint / import-linter / deptry / vulture / codespell /
      pytest --cov / `openspec validate --all --strict`
