"""变更集发现器测试：manifest 校验与 V 文件命名。"""

from pathlib import Path

from modou.changeset.discovery import discover_changeset


def make_changeset(tmp_path: Path, files: dict[str, str], manifest: str | None) -> Path:
    """构造变更集目录；manifest 为 None 时不写 manifest.txt。"""
    for name, content in files.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    if manifest is not None:
        (tmp_path / "manifest.txt").write_text(manifest, encoding="utf-8")
    return tmp_path


def test_discover_happy_path_sorted_by_seq(tmp_path: Path) -> None:
    make_changeset(
        tmp_path,
        {"V02__add_index.sql": "ALTER TABLE t ADD INDEX i1(c);", "V01__create_t.sql": "CREATE TABLE t(id INT);"},
        "V01__create_t.sql\nV02__add_index.sql\n",
    )
    result = discover_changeset(tmp_path)
    assert result.errors == []
    assert [item.seq for item in result.items] == [1, 2]
    assert result.items[0].filename == "V01__create_t.sql"
    assert result.items[1].description == "add_index"


def test_manifest_declares_missing_file(tmp_path: Path) -> None:
    make_changeset(tmp_path, {"V01__a.sql": "SELECT 1;"}, "V01__a.sql\nV02__missing.sql\n")
    result = discover_changeset(tmp_path)
    assert any("V02__missing.sql" in err for err in result.errors)


def test_dir_has_undeclared_file(tmp_path: Path) -> None:
    make_changeset(tmp_path, {"V01__a.sql": "SELECT 1;", "V02__extra.sql": "SELECT 2;"}, "V01__a.sql\n")
    result = discover_changeset(tmp_path)
    assert any("V02__extra.sql" in err for err in result.errors)


def test_duplicate_seq_rejected(tmp_path: Path) -> None:
    make_changeset(tmp_path, {"V01__a.sql": "SELECT 1;", "V001__b.sql": "SELECT 2;"}, "V01__a.sql\nV001__b.sql\n")
    result = discover_changeset(tmp_path)
    assert any("1" in err and ("V01__a.sql" in err or "V001__b.sql" in err) for err in result.errors)


def test_single_underscore_name_rejected_strict(tmp_path: Path) -> None:
    make_changeset(tmp_path, {"V01_bad_name.sql": "SELECT 1;"}, "V01_bad_name.sql\n")
    result = discover_changeset(tmp_path)
    assert any("V01_bad_name.sql" in err for err in result.errors)


def test_legacy_name_admitted_with_flag_and_warning(tmp_path: Path) -> None:
    make_changeset(
        tmp_path, {"V01__a.sql": "SELECT 1;", "legacy_patch.sql": "SELECT 2;"}, "V01__a.sql\nlegacy_patch.sql\n"
    )
    result = discover_changeset(tmp_path, allow_legacy_names=True)
    assert result.errors == []
    assert [item.filename for item in result.items] == ["V01__a.sql", "legacy_patch.sql"]
    assert any("legacy_patch.sql" in warn.message and warn.code == "legacy_filename" for warn in result.warnings)


def test_missing_manifest_rejected(tmp_path: Path) -> None:
    make_changeset(tmp_path, {"V01__a.sql": "SELECT 1;"}, None)
    result = discover_changeset(tmp_path)
    assert any("manifest" in err.lower() for err in result.errors)


def test_seq_gap_warns_but_not_blocks(tmp_path: Path) -> None:
    make_changeset(tmp_path, {"V01__a.sql": "SELECT 1;", "V03__c.sql": "SELECT 3;"}, "V01__a.sql\nV03__c.sql\n")
    result = discover_changeset(tmp_path)
    assert result.errors == []
    assert any(warn.code == "sequence_gap" and "2" in warn.message for warn in result.warnings)


def test_timestamp_numbering_skips_pairwise_gap_check(tmp_path: Path) -> None:
    """时间戳/日期形态编号的逐对跳号检查不适用（M-002）：不产出逐对提示，只出一条汇总说明。"""
    files = {f"V202601010000{i:02d}__a{i}.sql": f"SELECT {i};" for i in range(1, 11)}
    make_changeset(tmp_path, files, "\n".join(sorted(files)) + "\n")
    result = discover_changeset(tmp_path)
    assert result.errors == []
    assert not any(warn.code == "sequence_gap" for warn in result.warnings)
    assert any(warn.code == "timestamp_numbering" for warn in result.warnings)


def test_seq_gap_names_adjacent_files(tmp_path: Path) -> None:
    """小序号连续风格保留逐对检查，提示同时指认相邻两文件（M-002）。"""
    make_changeset(tmp_path, {"V01__a.sql": "SELECT 1;", "V03__c.sql": "SELECT 3;"}, "V01__a.sql\nV03__c.sql\n")
    result = discover_changeset(tmp_path)
    gap = next(warn for warn in result.warnings if warn.code == "sequence_gap")
    assert "V01__a.sql" in gap.message and "V03__c.sql" in gap.message


def test_subdirectory_sql_files_warned(tmp_path: Path) -> None:
    """子目录里的 .sql 不属于变更集，产出 code=subdirectory_sql 的警告。"""
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "V01__x.sql").write_text("SELECT 1;", encoding="utf-8")
    make_changeset(tmp_path, {"V01__a.sql": "SELECT 1;"}, "V01__a.sql\n")
    result = discover_changeset(tmp_path)
    assert result.errors == []
    warn = next(warn for warn in result.warnings if warn.code == "subdirectory_sql")
    assert "V01__x.sql" in warn.message


def test_manifest_ignores_comments_and_blank_lines(tmp_path: Path) -> None:
    make_changeset(tmp_path, {"V01__a.sql": "SELECT 1;"}, "# 示例说明\n\nV01__a.sql\n")
    result = discover_changeset(tmp_path)
    assert result.errors == []
    assert len(result.items) == 1


def test_manifest_entry_with_path_separator_rejected(tmp_path: Path) -> None:
    make_changeset(tmp_path, {"V01__a.sql": "SELECT 1;"}, "../V01__a.sql\n")
    result = discover_changeset(tmp_path)
    assert result.errors != []
