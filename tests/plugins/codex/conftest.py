"""Codex 测试共享夹具。"""

import asyncio

import pytest

from plugins.codex import manager as codex_manager_module
from tests.helpers.codex_test_support import codex_context


def _reset_manager_state() -> None:
    """隔离测试之间的模块级单例和事件循环锁。"""

    codex_manager_module._MANAGER      = None
    codex_manager_module._MANAGER_LOCK = asyncio.Lock()


@pytest.fixture(autouse=True)
def reset_codex_manager():
    _reset_manager_state()
    yield
    _reset_manager_state()


@pytest.fixture
def context(tmp_path):
    return codex_context(tmp_path)
