"""跨插件共享的测试 fixture。"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def temp_data_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """在 pytest 临时根下分配短目录，避免参数化用例名撑长 Windows 路径。"""
    return tmp_path_factory.mktemp("data")
