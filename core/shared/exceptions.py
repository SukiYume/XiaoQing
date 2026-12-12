"""插件加载与配置读取失败时抛出的异常。"""

from pathlib import Path


class PluginLoadError(Exception):
    """插件加载失败，消息前缀是插件名。"""

    def __init__(self, plugin_name: str, message: str) -> None:
        super().__init__(f"[{plugin_name}] {message}")


class ConfigLoadError(Exception):
    """配置读取失败。传入 ``original`` 时第一个参数是文件路径。"""

    def __init__(self, message_or_path: str | Path, original: Exception | None = None) -> None:
        self.original = original
        if original is None:
            message = str(message_or_path)
        else:
            message = f"Failed to load config from {Path(message_or_path)}: {original}"
        super().__init__(message)


__all__ = ["ConfigLoadError", "PluginLoadError"]
