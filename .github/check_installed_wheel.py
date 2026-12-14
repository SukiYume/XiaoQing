"""Check installed modules and bundled resources from an isolated wheel environment."""

from __future__ import annotations

import importlib
import json
import sys
from importlib import resources
from pathlib import Path


def main() -> None:
    prefix = Path(sys.prefix).resolve()
    for name in (
        "core",
        "core.shared.config",
        "core.sdk.address",
        "core.sdk.types",
        "core.sdk.execution",
        "core.runtime.identity",
        "core.app.config",
        "core.runtime.plugin_execution",
        "core.app",
        "core.channels.onebot.adapter",
        "core.channels.telegram.adapter",
        "core.channels.generic.adapter",
        "plugins.xiaoqing_chat",
        "plugins.xiaoqing_chat.main",
        "plugins.xiaoqing_chat.life",
        "plugins.xiaoqing_chat.life.proactive",
        "plugins.xiaoqing_chat.life.daily_life",
    ):
        module = importlib.import_module(name)
        if module.__file__ is None:
            raise RuntimeError(f"Installed module has no origin: {name}")
        origin = Path(module.__file__).resolve()
        if not origin.is_relative_to(prefix):
            raise RuntimeError(f"Import escaped installation environment: {name}: {origin}")

    # 装好的入口：插件从安装环境加载，配置、数据和日志在当前目录，不往安装目录里写。
    import main as entrypoint
    from core.shared.config import default_root

    if not entrypoint._plugins_dir().is_relative_to(prefix):
        raise RuntimeError(f"Installed plugins escaped installation: {entrypoint._plugins_dir()}")
    if default_root() != Path.cwd():
        raise RuntimeError(
            f"Installed entry does not run in the working directory: {default_root()}"
        )

    assets = {
        "plugins.xiaoqing_chat"       : ("plugin.json",),
        "core"                        : ("persona.md",),
        "core.sdk"                    : ("web_assets/theme.css", "web_assets/fusion-pixel.woff2"),
        "plugins.xiaoqing_agent"      : ("agent.md",),
        "plugins.xiaoqing_companion"  : ("site/index.html", "site/app.js", "site/style.css"),
        "plugins.xiaoqing_chat.config": ("xiaoqing_config.json",),
        "core.channels.onebot"        : ("stickers.json",),
        "plugins.dict"                : (
            "assets/SOURCE.txt",
            "assets/astrodict_ce.txt",
            "assets/astrodict_ec.txt",
        ),
        "plugins.pendo.web": (
            "static/index.html",
            "static/favicon.svg",
            "static/css/app.css",
            "static/css/icons.css",
        ),
        "plugins.pendo.web.services": ("assets/demo_bundle.pendo.zip",),
        "plugins.xiaoqing_life"     : (
            "site/index.html",
            "site/assets/station.js",
            "site/assets/live/desk-room.webp",
            "site/assets/travel/2026-11-17/entry.json",
        ),
    }
    checked = 0
    for package, names in assets.items():
        for name in names:
            content = resources.files(package).joinpath(name).read_bytes()
            if not content:
                raise RuntimeError(f"Empty packaged resource: {package}/{name}")
            if name.endswith(".json"):
                json.loads(content)
            checked += 1
    print(f"Installed wheel imports and {checked} bundled resources passed")


if __name__ == "__main__":
    main()
