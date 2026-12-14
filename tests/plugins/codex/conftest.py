"""Codex 测试共享夹具。"""

import pytest

from tests.helpers.codex_test_support import codex_context, set_manager_singleton


@pytest.fixture(autouse=True)
def reset_codex_manager():
    """隔离测试之间的 manager 单例。"""

    set_manager_singleton(None)
    yield
    set_manager_singleton(None)


@pytest.fixture
def context(tmp_path):
    return codex_context(tmp_path)
