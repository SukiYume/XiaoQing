import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Sequence
from pathlib import Path

logger = logging.getLogger(__name__)


def _plugins_dir() -> Path:
    """插件代码所在的目录：源码目录下的 plugins/，或安装环境里的 plugins 包。"""

    import plugins

    return Path(plugins.__file__).resolve().parent


async def main(root: Path | None = None) -> None:
    # 在其他数值库前加载 torch，让 Windows 插件沿用相同的 DLL 加载顺序
    try:
        import torch  # noqa: F401
    except ImportError:
        pass
    from core.app import XiaoQingApp
    from core.shared.config import default_root

    app = XiaoQingApp((root or default_root()).resolve(), plugins_dir=_plugins_dir())
    stop_event = asyncio.Event()

    def request_stop() -> None:
        if stop_event.is_set():
            return
        print("\n收到退出信号，正在优雅关闭...")
        stop_event.set()

    # Windows 的事件循环装不了信号处理器：在主线程收到信号后交回事件循环
    loop = asyncio.get_running_loop()
    if sys.platform == "win32":
        for sig in (signal.SIGINT, signal.SIGBREAK):
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(request_stop))
    else:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, request_stop)

    try:
        await app.start()
        await stop_event.wait()
    finally:
        await app.stop()
        if app.shutdown_errors:
            raise RuntimeError("XiaoQing shutdown incomplete; see runtime log")


def cli(argv: Sequence[str] | None = None) -> None:
    """进程入口：读配置之前先装好只写控制台的日志，启动或运行失败时记一条事件、以退出码 1 结束。

    失败只按日志规则记异常类型、位置和安全回溯，不把异常消息（可能带配置里的地址、凭据）
    印到标准输出或标准错误。
    """

    parser = argparse.ArgumentParser(
        prog        = "xiaoqing",
        description = "XiaoQing multi-channel bot framework",
    )
    parser.add_argument(
        "--root",
        type = Path,
        help = (
            "运行目录：配置读 ROOT/config/，日志写到 ROOT/logs/，数据默认写到 ROOT/data/；"
            "配置项 data_root 写相对路径时从 ROOT 算起，写绝对路径时就用那个目录。"
            "默认在源码目录里运行时是源码目录，装成包以后是当前目录。"
        ),
    )
    args = parser.parse_args(argv)
    from core.shared.log import LogEvent, bootstrap_logging

    bootstrap_logging()
    try:
        asyncio.run(main(args.root))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        logger.critical(LogEvent("process.failed", error=exc), exc_info=exc)
        raise SystemExit(1) from None


if __name__ == "__main__":
    cli()
