"""agent 测试共享夹具。"""

import pytest


@pytest.fixture(autouse=True)
def isolated_home(user_home):
    """Bot 管理员的任务会扫描主目录下共用的技能目录，每个用例都用临时主目录。"""
