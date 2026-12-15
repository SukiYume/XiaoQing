"""Codex 测试共享夹具。"""

import pytest

from tests.helpers.codex_test_support import FakeCodex, codex_context, reset_manager_singleton


@pytest.fixture(autouse=True)
def reset_codex_manager():
    """隔离测试之间的 manager 单例。"""

    reset_manager_singleton()
    yield
    reset_manager_singleton()


@pytest.fixture
def context(tmp_path):
    return codex_context(tmp_path)


@pytest.fixture
def fake_codex(tmp_path, monkeypatch):
    """控制目录放在插件数据目录之外：忘掉一个范围的测试会逐个文件查数据目录。"""

    return FakeCodex(monkeypatch, tmp_path / "fake-codex")
