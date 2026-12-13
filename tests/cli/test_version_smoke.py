"""CLI 冒烟测试：确保入口可加载、版本命令可用，版本单源一致。"""

from importlib import metadata

import pytest
from typer.testing import CliRunner

from modou import __version__
from modou.cli import app


def test_version_command() -> None:
    result = CliRunner().invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_declared_metadata_version_matches_package() -> None:
    """M-003：hatchling 动态版本以包内 __version__ 为单一事实源，元数据与包内一致。"""
    try:
        declared = metadata.version("modou")
    except metadata.PackageNotFoundError:
        pytest.skip("modou 未安装到当前环境（源码树直跑时跳过）")
    assert declared == __version__
