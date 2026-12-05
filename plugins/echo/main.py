from core.interfaces import PluginContextProtocol
from core.message import PluginRequest
from core.plugin_base import Segments, segments

HELP_TEXT = """📢 Echo 插件

用法
/echo <文本>  原样回显去除首尾空白后的文本
/hello  使用当前 QQ 号打招呼

回显文本最多 3000 个字符；允许换行和制表符，不接受其他控制字符。
"""


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    if request.command == "hello":
        return segments(
            "用法：/hello" if request.args else f"你好，{request.user_id or '未知用户'}！👋"
        )
    return segments(request.args.strip() or HELP_TEXT)
