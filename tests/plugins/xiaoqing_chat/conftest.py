"""聊天测试共享夹具，场景相关的时钟和错误检查由各模块按需启用。"""

import pytest

from tests.helpers.xiaoqing_chat_test_support import clock as clock
from tests.helpers.xiaoqing_chat_test_support import media_context as media_context
from tests.helpers.xiaoqing_chat_test_support import mock_context as mock_context
from tests.helpers.xiaoqing_chat_test_support import no_swallowed_errors as no_swallowed_errors
from tests.helpers.xiaoqing_chat_test_support import reset_chat_state
from tests.helpers.xiaoqing_chat_test_support import sample_group_event as sample_group_event


@pytest.fixture(autouse=True)
def reset_chat_runtime_state():
    """在聊天测试前后清理进程内共享状态。"""

    reset_chat_state()
    try:
        yield
    finally:
        reset_chat_state()
