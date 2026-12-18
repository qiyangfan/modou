# 任务：CI Node 运行时对齐 26 LTS

## 1. 变更

- [x] 1.1 `.github/workflows/ci.yml` 三处、`security.yml` 两处 `node-version` 24→26
      （core / workflows / ui / audit / sbom 五个 step）
- [x] 1.2 口径同步：`AGENTS.md` 目录注记、`docs/architecture.md` 门禁节；ADR-0002
      增修订记录（Node 26 LTS，家族标准另议）
- [x] 1.3 本地门禁：yamllint + actionlint + zizmor + openspec validate --strict +
      docs lint/format（Node 版本无 Python/UI 行为面改动，pytest 不受影响）

## 2. 收尾

- [x] 2.1 推送后 Actions 首跑核对 ci / security / codeql 三 workflow 全绿
      【2026-12-18 完成：最终 main `bd4a45c`（含同日合并的 6 个依赖升级）三 workflow
      全绿，ci run 50240465911；`ci / ui` job 实跑 Node 26】
- [x] 2.2 全绿后回勾 2026-10-18-upgrade-toolchain 3.1 并归档本 change
