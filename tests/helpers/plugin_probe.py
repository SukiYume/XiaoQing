"""真实加载的临时插件和测试共享的调用记录、顺序返回值与钩子。"""

from collections import defaultdict
from collections.abc import Iterator
from typing import Any


class PluginProbe:
    """按钩子名收录调用、预设返回值，以及需要在测试与插件之间共享的对象。"""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._logs: defaultdict[str, list[Any]]  = defaultdict(list)
        self._scripted: dict[str, Iterator[Any]] = {}
        self.slots: dict[str, Any]               = {}

    def log(self, hook: str) -> list[Any]:
        """``hook`` 的记录列表（实时的同一个列表）：插件往里追加，测试读取。"""

        return self._logs[hook]

    def script(self, hook: str, *results: Any) -> None:
        """预设 ``hook`` 依次返回的结果；用完后 ``next_result`` 返回 ``None``。"""

        self._scripted[hook] = iter(results)

    def next_result(self, hook: str) -> Any:
        return next(self._scripted.get(hook, iter(())), None)


PROBE = PluginProbe()
