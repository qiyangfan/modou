"""pack 打包：合并顺序、DELIMITER 边界保持、破坏性预警与大表锁风险标注。"""

from pathlib import Path

import pytest

from modou.changeset.pack import ChangesetValidationError, pack_changeset, split_packed


def write_changeset(tmp_path: Path, files: dict[str, str], manifest_entries: list[str]) -> Path:
    for name, content in files.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    (tmp_path / "manifest.txt").write_text("\n".join(manifest_entries) + "\n", encoding="utf-8")
    return tmp_path


def test_pack_merges_in_seq_order(tmp_path: Path) -> None:
    write_changeset(
        tmp_path,
        {
            "V01__create.sql": "CREATE TABLE a(id INT);",
            "V02__alter.sql": "ALTER TABLE a ADD COLUMN c INT;",
        },
        ["V01__create.sql", "V02__alter.sql"],
    )
    result = pack_changeset(tmp_path)
    assert result.packed_sql.index("V01__create.sql") < result.packed_sql.index("CREATE TABLE a")
    assert result.packed_sql.index("CREATE TABLE a") < result.packed_sql.index("ALTER TABLE a")
    # 合并没有破坏性预警；ADD COLUMN 只标锁风险
    assert all(w.kind != "destructive" for w in result.warnings)


def test_pack_preserves_delimiter_block(tmp_path: Path) -> None:
    proc = "DELIMITER $$\nCREATE PROCEDURE p() BEGIN SELECT 1; SELECT 2; END$$\nDELIMITER ;\n"
    write_changeset(tmp_path, {"V01__proc.sql": proc}, ["V01__proc.sql"])
    result = pack_changeset(tmp_path)
    # 产物原文保留 DELIMITER 指令（mysql 客户端执行依赖）
    assert "DELIMITER $$" in result.packed_sql
    # 切分后存储过程体仍是一条语句，不被内部的分号拆散
    statements = split_packed(result.packed_sql)
    assert len(statements) == 1
    assert statements[0].startswith("CREATE PROCEDURE")


def test_pack_flags_drop_and_truncate(tmp_path: Path) -> None:
    write_changeset(
        tmp_path,
        {"V01__drop.sql": "DROP TABLE old_t;\nTRUNCATE TABLE log_t;"},
        ["V01__drop.sql"],
    )
    result = pack_changeset(tmp_path)
    kinds = {w.kind for w in result.warnings}
    assert kinds == {"destructive"}
    assert all(w.level == "high" for w in result.warnings)


def test_pack_flags_dml_without_where(tmp_path: Path) -> None:
    write_changeset(
        tmp_path,
        {"V01__dml.sql": "UPDATE t SET a = 1;\nDELETE FROM t;"},
        ["V01__dml.sql"],
    )
    result = pack_changeset(tmp_path)
    assert {w.kind for w in result.warnings} == {"destructive"}
    assert len(result.warnings) == 2


def test_pack_dml_with_where_not_flagged(tmp_path: Path) -> None:
    write_changeset(
        tmp_path,
        {"V01__dml.sql": "UPDATE t SET a = 1 WHERE id = 2;\nDELETE FROM t WHERE id = 3;"},
        ["V01__dml.sql"],
    )
    result = pack_changeset(tmp_path)
    assert result.warnings == []


def test_pack_alter_annotations_by_version(tmp_path: Path) -> None:
    write_changeset(
        tmp_path,
        {
            "V01__alter.sql": (
                "ALTER TABLE t ADD COLUMN c1 INT;\n"
                "ALTER TABLE t MODIFY COLUMN c1 VARCHAR(20);\n"
                "ALTER TABLE t ENGINE = InnoDB;\n"
            )
        },
        ["V01__alter.sql"],
    )
    result_80 = pack_changeset(tmp_path)
    msgs_80 = [w.message for w in result_80.warnings]
    # 8.0：ADD COLUMN 走 INSTANT；MODIFY/ENGINE 标注重风险
    assert any("INSTANT" in m for m in msgs_80)
    assert any("pt-osc/gh-ost" in m for m in msgs_80)

    result_57 = pack_changeset(tmp_path, target_major="5.7")
    msgs_57 = [w.message for w in result_57.warnings]
    assert any("INPLACE" in m for m in msgs_57)


def test_pack_unparsable_statement_warns_but_succeeds(tmp_path: Path) -> None:
    write_changeset(tmp_path, {"V01__weird.sql": "CREATE TABLE ("}, ["V01__weird.sql"])
    result = pack_changeset(tmp_path)
    assert any(w.kind == "unparseable" for w in result.warnings)


def test_pack_embeds_provenance_header(tmp_path: Path) -> None:
    """产物头部记录来源、文件/语句计数与预警摘要，并提示勿手改。"""
    write_changeset(
        tmp_path,
        {
            "V01__drop.sql": "DROP TABLE old_t;",
            "V02__alter.sql": "ALTER TABLE t ADD COLUMN c1 INT;",
        },
        ["V01__drop.sql", "V02__alter.sql"],
    )
    result = pack_changeset(tmp_path)
    assert "请勿手改" in result.packed_sql
    assert "2 个文件，2 条语句" in result.packed_sql
    assert "破坏性语句 1 条" in result.packed_sql
    assert "锁风险标注 1 条" in result.packed_sql
    # 纯注释头不改变切分：首语句仍是 V01 的 DROP，尾部携带原文
    statements = split_packed(result.packed_sql)
    assert len(statements) == 2
    assert statements[0].endswith("DROP TABLE old_t;"[:-1])  # 切分语义：不含结尾分隔符
    assert statements[0].startswith("-- =")


def test_pack_warning_carries_source_and_index(tmp_path: Path) -> None:
    write_changeset(
        tmp_path,
        {
            "V01__ok.sql": "CREATE TABLE a(id INT);\nCREATE TABLE b(id INT);",
            "V02__bad.sql": "DROP TABLE a;",
        },
        ["V01__ok.sql", "V02__bad.sql"],
    )
    result = pack_changeset(tmp_path)
    assert len(result.warnings) == 1
    warning = result.warnings[0]
    assert warning.source_file == "V02__bad.sql"
    assert warning.statement_index == 3  # 跨文件连续计数


def test_pack_rejects_on_discovery_errors(tmp_path: Path) -> None:
    write_changeset(tmp_path, {"V01__a.sql": "SELECT 1;"}, [])
    with pytest.raises(ChangesetValidationError):
        pack_changeset(tmp_path)


def test_discovery_skip_number_produces_warning_only(tmp_path: Path) -> None:
    write_changeset(tmp_path, {"V01__a.sql": "SELECT 1;", "V03__c.sql": "SELECT 3;"}, ["V01__a.sql", "V03__c.sql"])
    result = pack_changeset(tmp_path)
    assert any("gap" in w.message or "跳号" in w.message for w in result.warnings)


def test_split_packed_matches_discovery_order(tmp_path: Path) -> None:
    write_changeset(
        tmp_path,
        {"V01__a.sql": "CREATE TABLE a(id INT);", "V02__b.sql": "CREATE TABLE b(id INT);"},
        ["V01__a.sql", "V02__b.sql"],
    )
    result = pack_changeset(tmp_path)
    statements = split_packed(result.packed_sql)
    # 语句文本不含结尾分隔符（与 mysql 客户端语义一致）；首条语句含文件边界注释前缀
    assert len(statements) == 2
    assert statements[0].endswith("CREATE TABLE a(id INT)")
    assert statements[1].endswith("CREATE TABLE b(id INT)")


# ── 文件边界与目录警告 ──────────────────────────────────────────────────────


def test_pack_culprit_attribution_skips_empty_files(tmp_path: Path) -> None:
    (tmp_path / "V01__a.sql").write_text("CREATE TABLE a(id INT)", encoding="utf-8")  # 缺分隔符
    (tmp_path / "V02__empty.sql").write_text("", encoding="utf-8")
    (tmp_path / "V03__c.sql").write_text("CREATE TABLE c(id INT);", encoding="utf-8")
    (tmp_path / "manifest.txt").write_text("V01__a.sql\nV02__empty.sql\nV03__c.sql\n", encoding="utf-8")
    with pytest.raises(ChangesetValidationError) as exc_info:
        pack_changeset(tmp_path)
    # 粘连在拼 V03 时暴露，根因是产出过语句的 V01，而非空文件 V02
    assert "V01__a.sql" in exc_info.value.errors[0]


def test_pack_notice_prefix_separates_gap_from_directory_hints(tmp_path: Path) -> None:
    write_changeset(tmp_path, {"V01__a.sql": "SELECT 1;", "V03__c.sql": "SELECT 3;"}, ["V01__a.sql", "V03__c.sql"])
    (tmp_path / "backup").mkdir()
    (tmp_path / "backup" / "old.sql").write_text("SELECT 2;", encoding="utf-8")
    result = pack_changeset(tmp_path)
    notices = [w.message for w in result.warnings if w.kind == "notice"]
    assert any(text.startswith("变更集序号跳号：") for text in notices)
    assert any(text.startswith("变更集目录提示：") and "backup/old.sql" in text for text in notices)


# ── M-002：跳号提示噪音与归属 ───────────────────────────────────────────────


def test_pack_timestamp_numbering_has_no_per_pair_gap_notices(tmp_path: Path) -> None:
    """时间戳命名的迁移链不产生逐对跳号提示（M-002），至多一条风格汇总提示。"""
    files = {f"V202601010000{i:02d}__a{i}.sql": f"SELECT {i};" for i in range(1, 11)}
    write_changeset(tmp_path, files, sorted(files))
    result = pack_changeset(tmp_path)
    assert not any(w.message.startswith("变更集序号跳号：") for w in result.warnings)
    style = [w for w in result.warnings if w.kind == "notice" and "timestamp" in w.message]
    assert len(style) == 1


def test_pack_small_ordinal_gap_points_to_adjacent_files(tmp_path: Path) -> None:
    """小序号连续风格的跳号提示指认相邻两文件，且不再归属单一文件（M-002）。"""
    write_changeset(tmp_path, {"V01__a.sql": "SELECT 1;", "V03__c.sql": "SELECT 3;"}, ["V01__a.sql", "V03__c.sql"])
    result = pack_changeset(tmp_path)
    gaps = [w for w in result.warnings if w.message.startswith("变更集序号跳号：")]
    assert len(gaps) == 1
    assert "V01__a.sql" in gaps[0].message and "V03__c.sql" in gaps[0].message
    assert gaps[0].source_file == "-"


def test_pack_directory_notices_not_attributed_to_first_file(tmp_path: Path) -> None:
    """目录级提示一律无文件级归属（M-002：原先统一归到首个文件）。"""
    write_changeset(tmp_path, {"V01__a.sql": "SELECT 1;"}, ["V01__a.sql"])
    (tmp_path / "backup").mkdir()
    (tmp_path / "backup" / "old.sql").write_text("SELECT 2;", encoding="utf-8")
    result = pack_changeset(tmp_path)
    notices = [w for w in result.warnings if w.kind == "notice"]
    assert notices
    assert all(w.source_file == "-" for w in notices)


# ── M-005：产物会话字符集前导 ───────────────────────────────────────────────


def test_pack_emits_charset_preamble_before_first_file(tmp_path: Path) -> None:
    """产物首部携带 SET NAMES utf8mb4 前导，且不计入变更集语句序号。"""
    write_changeset(tmp_path, {"V01__a.sql": "CREATE TABLE a(id INT);"}, ["V01__a.sql"])
    result = pack_changeset(tmp_path)
    head, _, _ = result.packed_sql.partition("-- ===== V01__a.sql =====")
    assert "SET NAMES utf8mb4;" in head
    statements = split_packed(result.packed_sql)
    assert len(statements) == 1
    assert statements[0].endswith("CREATE TABLE a(id INT)")


def test_pack_preamble_keeps_warning_indices_aligned(tmp_path: Path) -> None:
    """前导不占语句号：预警序号与产物切分序号继续与变更集语句序号一致。"""
    write_changeset(
        tmp_path,
        {"V01__a.sql": "CREATE TABLE a(id INT);", "V02__b.sql": "DROP TABLE a;"},
        ["V01__a.sql", "V02__b.sql"],
    )
    result = pack_changeset(tmp_path)
    statements = split_packed(result.packed_sql)
    assert len(statements) == 2
    drop = [w for w in result.warnings if w.kind == "destructive"]
    assert drop[0].statement_index == 2
    assert statements[1].endswith("DROP TABLE a")


# ── M-008：版本条件语句解包 ─────────────────────────────────────────────────


def test_pack_unlocks_version_conditional_statement(tmp_path: Path) -> None:
    """/*!50700 … */ 解包后正常分析：锁风险预警 + 版本门槛事实保留 + 产物保留原形态。"""
    write_changeset(
        tmp_path,
        {"V01__gate.sql": "/*!50700 ALTER TABLE t MODIFY COLUMN c VARCHAR(64) NOT NULL */;"},
        ["V01__gate.sql"],
    )
    result = pack_changeset(tmp_path)
    kinds = {w.kind for w in result.warnings}
    assert "unparseable" not in kinds
    assert "lock_risk" in kinds
    assert any("5.7" in w.message for w in result.warnings)
    assert "/*!50700" in result.packed_sql  # 交付字节不变


def test_pack_version_gate_note_covers_dml(tmp_path: Path) -> None:
    """版本条件包装的 DML 同样保留门槛事实（评审修复：DML 分支此前提前返回漏了注记）。"""
    write_changeset(
        tmp_path,
        {"V01__gate.sql": "/*!50700 UPDATE t SET a = 1 */;"},
        ["V01__gate.sql"],
    )
    result = pack_changeset(tmp_path)
    destructive = [w for w in result.warnings if w.kind == "destructive"]
    assert destructive, "包装的全表 UPDATE 仍须产出破坏性预警"
    assert any("5.7" in w.message for w in destructive)
    assert result.contains_dml


@pytest.mark.parametrize(
    "statement",
    ["CALL update_orders();", "/* maintenance */ CALL update_orders();", "-- maintenance\nCALL update_orders();"],
)
def test_pack_marks_call_as_possible_data_change(tmp_path: Path, statement: str) -> None:
    """过程调用可能写数据，验收不能静默当作纯结构变更。"""
    write_changeset(tmp_path, {"V01__call.sql": statement}, ["V01__call.sql"])
    result = pack_changeset(tmp_path)
    assert result.contains_dml


def test_pack_rejects_non_utf8_file_as_validation_error(tmp_path: Path) -> None:
    (tmp_path / "V01__a.sql").write_bytes("CREATE TABLE 中文 (id INT);".encode("gbk"))
    (tmp_path / "manifest.txt").write_text("V01__a.sql\n", encoding="utf-8")
    with pytest.raises(ChangesetValidationError) as exc_info:
        pack_changeset(tmp_path)
    assert "cannot read" in exc_info.value.errors[0]


def test_pack_rejects_unbalanced_delimiter_at_file_end(tmp_path: Path) -> None:
    """前文件未复位 DELIMITER 时，即使合并后语句数未变也必须拒绝。"""
    (tmp_path / "V01__proc.sql").write_text(
        "DELIMITER $$\nCREATE PROCEDURE p() BEGIN SELECT 1; END$$\n", encoding="utf-8"
    )
    (tmp_path / "V02__after.sql").write_text("CREATE TABLE t (id INT);", encoding="utf-8")
    (tmp_path / "manifest.txt").write_text("V01__proc.sql\nV02__after.sql\n", encoding="utf-8")
    with pytest.raises(ChangesetValidationError) as exc_info:
        pack_changeset(tmp_path)
    assert "V01__proc.sql" in exc_info.value.errors[0]
    assert "DELIMITER" in exc_info.value.errors[0]


def test_pack_accepts_delimiter_block_with_reset(tmp_path: Path) -> None:
    """正常 DELIMITER 块（结束时复位为 ;）不受守卫影响。"""
    write_changeset(
        tmp_path,
        {
            "V01__proc.sql": "DELIMITER $$\nCREATE PROCEDURE p() BEGIN SELECT 1; END$$\nDELIMITER ;\n",
            "V02__after.sql": "CREATE TABLE t (id INT);",
        },
        ["V01__proc.sql", "V02__after.sql"],
    )
    result = pack_changeset(tmp_path)
    assert len(split_packed(result.packed_sql)) == 2


def test_pack_source_statements_align_with_packed_split(tmp_path: Path) -> None:
    """来源语句与产物切分同源：跨文件全局序号连续，语句与 split_packed 一致。"""
    write_changeset(
        tmp_path,
        {
            "V01__a.sql": "CREATE TABLE a(id INT);",
            "V02__b.sql": "CREATE TABLE b(id INT);\nALTER TABLE b ADD COLUMN c INT;",
            "V03__empty.sql": "",
        },
        ["V01__a.sql", "V02__b.sql", "V03__empty.sql"],
    )
    result = pack_changeset(tmp_path)
    refs = [(s.source_file, s.statement_index, s.sql) for s in result.source_statements]
    assert refs == [
        ("V01__a.sql", 1, "CREATE TABLE a(id INT)"),
        ("V02__b.sql", 2, "CREATE TABLE b(id INT)"),
        ("V02__b.sql", 3, "ALTER TABLE b ADD COLUMN c INT"),
    ]
    # 与产物切分同长且逐条后缀对应（产物侧每文件首语句携带来源横幅注释）：
    # 预警序号、回放序号与来源语句共用同一口径
    packed_split = split_packed(result.packed_sql)
    assert len(packed_split) == len(refs)
    assert [index for _, index, _ in refs] == list(range(1, len(refs) + 1))
    assert all(p.endswith(sql) for p, (_, _, sql) in zip(packed_split, refs, strict=True))


def test_pack_source_statements_keeps_routine_block_whole(tmp_path: Path) -> None:
    """DELIMITER 块在来源语句中仍是一条语句，序号与产物切分对齐。"""
    write_changeset(
        tmp_path,
        {"V01__proc.sql": "DELIMITER $$\nCREATE PROCEDURE p() BEGIN SELECT 1; END$$\nDELIMITER ;\n"},
        ["V01__proc.sql"],
    )
    result = pack_changeset(tmp_path)
    assert len(result.source_statements) == 1
    assert result.source_statements[0].statement_index == 1
    assert result.source_statements[0].sql == split_packed(result.packed_sql)[0]
