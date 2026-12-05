# fmt: off

# Cubism Editor 原生 MCP 客户端：通过 cubism53-native-mcp 服务向运行中的 Cubism Editor 5.3 发送工具调用。
#   1. cubism() 建立一次 MCP 会话并校验桥接连接，若编辑器刚重启则自动重新 connect。
#   2. 命令行直接调用时，不带参数列出全部工具，带工具名与可选 JSON 参数时执行一次并打印结果。
# 使用：rig/rig.py 导入 cubism；或用服务端自带的 .venv Python 直接命令行运行。

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

VENDOR  = os.environ.get('CUBISM53_MCP_DIR', str(Path(__file__).resolve().parents[1] / 'vendor' / 'cubism53-native-mcp'))  # MCP 服务目录
PROFILE = os.path.expandvars('%LOCALAPPDATA%/Cubism53MCP/profiles/xiaoqing/settings.json')                                         # 编辑器与工作区配置
JDK     = os.environ.get('CUBISM53_JDK_HOME') or os.environ.get('JAVA_HOME', '')                                                   # 桥接附着使用的 JDK 17

SERVER = StdioServerParameters(
    command = f'{VENDOR}/.venv/Scripts/python.exe',
    args    = ['-B', f'{VENDOR}/launcher.py', 'serve', '--profile-file', PROFILE],
    env     = {**os.environ, **({'CUBISM53_JDK_HOME': JDK} if JDK else {})},
)


# 通过现有 MCP 会话调用单个 cubism_native_* 工具并返回解析后的 JSON 数据
async def invoke_tool(session, tool, **arguments):

    result = await session.call_tool('cubism_native_' + tool, arguments)
    text   = '\n'.join(item.text for item in result.content if hasattr(item, 'text'))
    if result.isError:
        raise RuntimeError(f'{tool}: {text}')

    return json.loads(text)


# 打开一次 MCP 会话并返回绑定好的调用器 call(tool, **arguments)；桥接断开时自动重连
@asynccontextmanager
async def cubism():

    async with stdio_client(SERVER) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        def call(tool, **arguments):
            return invoke_tool(session, tool, **arguments)
        try:
            await call('status', lightweight=True)
        except RuntimeError:
            try:
                await call('connect')
            except RuntimeError as error:
                raise RuntimeError(f'Cubism Editor 5.3 未运行或桥接无法附着，请先启动编辑器再重试（{error}）') from None

        yield call


# 列出全部可用工具及其参数（可选参数以 ? 结尾）
async def list_tools():

    async with stdio_client(SERVER) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        for tool in (await session.list_tools()).tools:
            required = set(tool.inputSchema.get('required', []))
            names    = [name if name in required else name + '?' for name in tool.inputSchema.get('properties', {})]
            print(f'{tool.name.removeprefix("cubism_native_")}({", ".join(names)})\n    {tool.description}')


# 命令行单次调用一个工具并按缩进 JSON 打印输出
async def call_once(tool, arguments):

    async with cubism() as call:
        print(json.dumps(await call(tool, **arguments), ensure_ascii=False, indent=1))


if __name__ == '__main__':
    if len(sys.argv) == 1:
        asyncio.run(list_tools())
    else:
        asyncio.run(call_once(sys.argv[1], json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}))


# fmt: on
