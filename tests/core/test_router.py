"""
CommandRouter 单元测试
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from core.runtime.models import PluginManifest
from core.runtime.plugin_execution import PluginExecutionGate
from core.sdk.interfaces import PluginPrincipal
from core.sdk.message import PluginRequest
from core.sdk.router import (
    CommandCatalogNode,
    CommandConflictError,
    CommandInvocation,
    CommandRouter,
    CommandSpec,
    build_command_catalog_node,
    resolve_catalog_invocation,
    resolve_command_text,
)
from tests.helpers.plugin_manager_test_support import load_production_catalog
from tests.helpers.settings_snapshot import plugin_test_context


@pytest.fixture
def router() -> CommandRouter:
    """创建空的路由器"""
    return CommandRouter()


async def dummy_handler(request, context) -> list[dict[str, Any]]:
    """测试用的空处理函数"""
    return [{"type": "text", "data": {"text": f"{request.command}: {request.args}"}}]


def make_spec(
    name: str,
    triggers: list[str],
    plugin: str     = "test",
    priority: int   = 0,
    permission: str = "public",
) -> CommandSpec:
    """创建测试用的 CommandSpec"""
    return CommandSpec.from_manifest(
        plugin,
        {
            "name"      : name,
            "triggers"  : triggers,
            "help"      : f"Help for {name}",
            "priority"  : priority,
            "permission": permission,
        },
        dummy_handler,
        PluginExecutionGate("parallel", plugin_name=plugin),
    )


class TestCommandRouter:
    """CommandRouter 测试类"""

    @pytest.mark.parametrize(
        ("text", "expected_args"),
        [
            pytest.param("echo hello world", "hello world", id="ascii-trigger"),
            pytest.param("回显 测试内容", "测试内容", id="chinese-trigger"),
        ],
    )
    def test_resolve_basic(self, router: CommandRouter, text: str, expected_args: str):
        """已注册命令的任一触发词都能解析出命令和参数"""
        spec = make_spec("echo", ["echo", "回显"])
        router.replace_plugin("test", [spec])

        result = router.resolve(text)
        assert result is not None
        assert result[0].name == "echo"
        assert result[1] == expected_args

    def test_resolve_no_match(self, router: CommandRouter):
        spec = make_spec("echo", ["echo"])
        router.replace_plugin("test", [spec])

        result = router.resolve("unknown command")
        assert result is None

    def test_resolve_empty_args(self, router: CommandRouter):
        spec = make_spec("help", ["help", "帮助"])
        router.replace_plugin("test", [spec])

        result = router.resolve("help")
        assert result is not None
        assert result[0].name == "help"
        assert result[1] == ""

    def test_longer_trigger_priority(self, router: CommandRouter):
        spec1 = make_spec("dict", ["dict", "字典"])
        spec2 = make_spec("dict_add", ["dict_add", "字典添加"])
        router.replace_plugin("test", [spec1, spec2])

        # "dict_add xxx" 应该匹配 dict_add 而不是 dict
        result = router.resolve("dict_add new_word")
        assert result is not None
        assert result[0].name == "dict_add"
        assert result[1] == "new_word"

    def test_clear_plugin(self, router: CommandRouter):
        for name, plugin in (("cmd1", "plugin_a"), ("cmd2", "plugin_b")):
            router.replace_plugin(plugin, [make_spec(name, [name], plugin=plugin)])

        # 清除 plugin_a 的命令
        router.clear_plugin("plugin_a")

        assert router.resolve("cmd1") is None
        assert router.resolve("cmd2") is not None

    def test_replace_plugin_swaps_only_one_complete_generation(self, router: CommandRouter):
        old_first = make_spec("old_first", ["old_first"], plugin="plugin_a")
        old_second = make_spec("old_second", ["old_second"], plugin="plugin_a")
        unrelated = make_spec("other", ["other"], plugin="plugin_b")
        replacement = make_spec("new", ["new"], plugin="plugin_a")
        router.replace_plugin("plugin_a", [old_first, old_second])
        router.replace_plugin("plugin_b", [unrelated])

        router.replace_plugin("plugin_a", [replacement])

        assert router.resolve("old_first") is None
        assert router.resolve("old_second") is None
        assert router.resolve("new") == (replacement, "")
        assert router.resolve("other") == (unrelated, "")

    def test_replace_rejects_conflict_and_preserves_previous_generation(
        self, router: CommandRouter
    ):
        existing = make_spec("existing", ["exec"], plugin="plugin_a", priority=10)
        old = make_spec("old", ["old"], plugin="plugin_b", priority=10)
        conflicting = make_spec("new", ["exec"], plugin="plugin_b", priority=10)
        router.replace_plugin("plugin_a", [existing])
        router.replace_plugin("plugin_b", [old])

        with pytest.raises(CommandConflictError, match="plugin_a.existing"):
            router.replace_plugin("plugin_b", [conflicting])

        assert router.resolve("exec") == (existing, "")
        assert router.resolve("old") == (old, "")

    def test_explicit_distinct_priorities_resolve_duplicate_trigger(self, router: CommandRouter):
        lower = make_spec("lower", ["exec"], plugin="plugin_a", priority=10)
        higher = make_spec("higher", ["exec"], plugin="plugin_b", priority=20)

        router.replace_plugin("plugin_a", [lower])
        router.replace_plugin("plugin_b", [higher])

        assert router.resolve("exec") == (higher, "")

    def test_get_command_catalog_builds_structured_fallback(self, router: CommandRouter):
        spec1 = make_spec("echo", ["echo", "回显"])
        spec2 = make_spec("help", ["help"])
        router.replace_plugin("test", [spec1, spec2])

        catalog = router.get_command_catalog()

        assert tuple(node.code for node in catalog) == ("test.echo", "test.help")
        assert catalog[0].aliases == ("回显",)
        assert catalog[0].usage == "/echo"

    def test_get_command_catalog_preserves_explicit_recursive_catalog(self, router: CommandRouter):
        spec  = make_spec("echo", ["echo"])
        child = CommandCatalogNode(
            code      = "test.echo.raw",
            plugin    = "test",
            path      = ("echo", "raw"),
            name      = "raw",
            aliases   = ("原样",),
            help_text = "原样回显",
            usage     = "/echo raw <text>",
        )
        spec.catalog = CommandCatalogNode(
            code      = "test.echo",
            plugin    = "test",
            path      = ("echo",),
            name      = "echo",
            aliases   = ("回显",),
            help_text = "回显消息",
            usage     = "/echo <text>",
            children  = (child,),
        )
        router.replace_plugin("test", [spec])

        catalog = router.get_command_catalog()

        assert catalog == (spec.catalog,)
        assert tuple(node.code for node in catalog[0].walk()) == ("test.echo", "test.echo.raw")
        assert catalog[0].to_dict()["subcommands"][0]["aliases"] == ["原样"]

    def test_admin_only_command_keeps_bot_admin_permission(self, router: CommandRouter):
        """管理员命令解析出来后，目录节点带着 bot_admin 权限。"""
        spec = make_spec("reload", ["reload"], permission="bot_admin")
        router.replace_plugin("test", [spec])

        result = router.resolve("reload plugins")
        assert result is not None
        assert result[0].catalog.permission == "bot_admin"

    def test_catalog_invocation_uses_longest_recursive_alias_path(self):
        root = build_command_catalog_node(
            "pendo",
            {
                "name"       : "pendo",
                "triggers"   : ["pendo"],
                "help"       : "个人管理",
                "subcommands": [
                    {
                        "name"       : "event",
                        "aliases"    : ["日程"],
                        "help"       : "日程",
                        "subcommands": [
                            {
                                "name"       : "reminders",
                                "aliases"    : ["提醒"],
                                "help"       : "提醒",
                                "subcommands": [
                                    {"name": "confirm", "aliases": ["确认"], "help": "确认提醒"}
                                ],
                            }
                        ],
                    }
                ],
            },
            root=True,
        )

        invocation = resolve_catalog_invocation(root, "日程 提醒 确认 abc123 today")

        assert invocation.node.name == "confirm"
        assert tuple(node.code for node in invocation.chain) == (
            "pendo.pendo",
            "pendo.pendo.event",
            "pendo.pendo.event.reminders",
            "pendo.pendo.event.reminders.confirm",
        )
        assert invocation.arguments == "abc123 today"
        assert invocation.remainder_after(1) == "提醒 确认 abc123 today"

    def test_a_shortcut_word_reaches_the_node_its_full_path_reaches(self, router: CommandRouter):
        """子命令声明的顶层快捷词：路由交给处理器的是规范写法，解析到的节点、权限和性质就是那个子命令的；
        快捷词和别的命令的触发词撞了，注册时就拒绝。"""

        notes = CommandSpec.from_manifest(
            "notes",
            {
                "name"       : "notes",
                "triggers"   : ["notes"],
                "help"       : "记事",
                "effect"     : "read",
                "subcommands": [
                    {
                        "name"       : "todo",
                        "shortcuts"  : ["待办"],
                        "help"       : "待办",
                        "usage"      : "/notes todo <操作>",
                        "contexts"   : ["private"],
                        "subcommands": [
                            {
                                "name"   : "drop",
                                "aliases": ["删"],
                                "help"   : "删一条",
                                "usage"  : "/notes todo drop <编号>",
                                "effect" : "delete",
                            }
                        ],
                    }
                ],
            },
            dummy_handler,
            PluginExecutionGate("parallel", plugin_name="notes"),
        )
        router.replace_plugin("notes", [notes])

        for text, args in (("待办 删 a1 b2", "todo 删 a1 b2"), ("待办", "todo")):
            assert router.resolve(text) == (notes, args)
        short, full = (
            resolve_command_text(router.get_command_catalog(), text)
            for text in ("待办 删 a1 b2", "notes todo 删 a1 b2")
        )
        assert short is not None and short == full
        assert (short.node.code, short.node.effect, short.node.contexts, short.arguments) == (
            "notes.notes.todo.drop",
            "delete",
            ("private",),
            "a1 b2",
        )
        assert resolve_command_text(router.get_command_catalog(), "记事 待办") is None

        with pytest.raises(CommandConflictError, match="待办"):
            router.replace_plugin("other", [make_spec("other", ["待办"], plugin="other")])

    def test_catalog_invocation_stops_before_dynamic_business_arguments(self):
        child = CommandCatalogNode(
            code       = "chat.chat.help",
            plugin     = "chat",
            path       = ("chat", "help"),
            name       = "help",
            aliases    = ("帮助",),
            help_text  = "帮助",
            usage      = "/chat help",
            match_mode = "exact",
        )
        root = CommandCatalogNode(
            code      = "chat.chat",
            plugin    = "chat",
            path      = ("chat",),
            name      = "chat",
            aliases   = (),
            help_text = "聊天",
            usage     = "/chat <内容>",
            children  = (child,),
        )

        invocation = resolve_catalog_invocation(root, "help me write code")

        assert invocation.node is root
        assert invocation.arguments == "help me write code"


@pytest.mark.parametrize(
    ("trigger", "arguments"), [("test!", "args"), ("命令.", "参数"), ("d+", "more")]
)
def test_special_characters_are_literal_triggers(router, trigger, arguments):
    spec = make_spec("special", [trigger])
    router.replace_plugin("test", [spec])
    assert router.resolve(f"{trigger} {arguments}") == (spec, arguments)


def test_empty_trigger_matches_neither_empty_nor_nonempty_text(router):
    router.replace_plugin("test", [make_spec("test", [""])])
    assert router.resolve("") is None
    assert router.resolve("test") is None


def test_shipped_aliases_resolve_to_their_plugin_and_permission():
    router = load_production_catalog().router
    for command, owner in (
        ("exec echo stable", "shell"),
        ("py print(1)", "jupyter"),
        ("shell echo ok", "shell"),
        ("qingpet help", "qingpet"),
        ("宠物 帮助", "qingpet"),
        ("pet help", "qingpet"),
    ):
        resolved = router.resolve(command)
        assert resolved is not None and resolved[0].plugin == owner
    assert router.resolve("exec echo stable")[0].catalog.permission == "bot_admin"


def _resolve_example(router: CommandRouter, example: str) -> tuple[CommandSpec, CommandInvocation]:
    resolved = router.resolve(example.strip().lstrip("/"))
    assert resolved is not None, f"目录样例未命中任何顶层命令: {example}"
    spec, args = resolved
    assert spec.catalog is not None
    return spec, resolve_catalog_invocation(spec.catalog, args)


def test_every_plugin_exposes_a_complete_recursive_command_contract():
    """每个用户命令都必须有稳定码、用法以及正常/错误样例。"""

    fixture = load_production_catalog()
    nodes   = tuple(node for root in fixture.roots for node in root.walk())
    assert nodes
    codes = [node.code for node in nodes]
    assert len(codes) == len(set(codes)), "稳定命令码必须全局唯一"
    assert len(nodes) > len(fixture.roots), "目录不能退化成只有顶层入口"

    for root in fixture.roots:
        assert root.path == (root.name,)
        for node in root.walk():
            assert node.usage.strip(), f"{node.code} 缺少 usage"
            assert node.examples, f"{node.code} 缺少正常样例"
            assert node.invalid_examples, f"{node.code} 缺少错误样例"

            for example in node.examples:
                spec, invocation = _resolve_example(fixture.router, example)
                assert spec.catalog is root, f"{node.code} 的样例路由到了其他根命令"
                assert node.code in {selected.code for selected in invocation.chain}, (
                    f"{node.code} 的正常样例没有经过该目录节点: {example}"
                )

            for example in node.invalid_examples:
                spec, invocation = _resolve_example(fixture.router, example)
                assert spec.catalog is root, f"{node.code} 的错误样例路由到了其他根命令"
                assert invocation.root is root


def test_every_shipped_shortcut_runs_the_same_command_as_its_full_path():
    """发行的每个快捷词（``/日程`` 这类）接上子命令，和写出完整路径解析到同一个节点、同样的参数。"""

    fixture   = load_production_catalog()
    shortcuts = [
        (node, word) for root in fixture.roots for node in root.walk() for word in node.shortcuts
    ]
    assert shortcuts
    for node, word in shortcuts:
        full = "/" + " ".join(node.path)
        for target in node.walk():
            for example in target.examples:
                assert example.startswith(full), example
                spec, short = _resolve_example(fixture.router, f"/{word}{example[len(full) :]}")
                same, canonical = _resolve_example(fixture.router, example)
                assert spec is same and short == canonical, example


def test_sensitive_command_surfaces_declare_their_boundaries():
    """个人数据入口由发布目录声明私聊边界；本机与服务器执行入口群里也能用，但只给 Bot 管理员。"""

    fixture = load_production_catalog()
    for root in fixture.roots:
        if root.plugin == "pendo":
            assert root.contexts == ("private",), root.code
        if root.plugin in {"shell", "jupyter", "qingssh", "codex"}:
            assert root.permission == "bot_admin", root.code
            assert root.contexts == ("private", "group"), root.code

    nodes = {node.code: node for root in fixture.roots for node in root.walk()}
    # Minecraft 群里所有人都能聊天和看在线玩家；连接、断开和原样服务器命令只给 Bot 管理员。
    for code in ("minecraft.mc.say", "minecraft.mc.tell", "minecraft.mc.list", "minecraft.mc"):
        assert nodes[code].permission == "public", code
        assert nodes[code].contexts == ("private", "group"), code
    for code in (
        "minecraft.mc.connect",
        "minecraft.mc.disconnect",
        "minecraft.mc.run",
    ):
        assert nodes[code].permission == "bot_admin", code

    private_paper_prefixes = (
        "ads_paper.paper.note",
        "ads_paper.paper.writing",
        "ads_paper.paper.topics",
        "ads_paper.paper.deadline",
        "ads_paper.paper.daily",
        "ads_paper.paper.ref_add",
        "ads_paper.paper.refs",
    )
    for code, node in nodes.items():
        if code.startswith(private_paper_prefixes):
            assert node.contexts == ("private",), code

    for code in (
        "ads_paper.paper.search",
        "ads_paper.paper.author",
        "ads_paper.paper.abstract",
        "ads_paper.paper.stats",
        "ads_paper.paper.journal",
        "ads_paper.paper.cite",
        "ads_paper.paper.cite-network",
        "ads_paper.paper.related",
        "ads_paper.paper.summarize",
    ):
        assert nodes[code].contexts == ("private", "group"), code

    for code in ("bot_core.set_secret", "bot_core.get_secret"):
        assert nodes[code].contexts == ("private",), code


async def test_help_plugin_and_stable_code_queries_cover_the_same_catalog(tmp_path):
    """公开 JSON 帮助逐页列出可路由节点，稳定码查询返回该命令树。"""

    from plugins.bot_core import main as bot_core

    roots = load_production_catalog().roots
    context = plugin_test_context(tmp_path, "bot_core", get_command_catalog=lambda: roots)

    async def query_codes(query: str) -> list[str]:
        codes = []
        page  = 1
        while True:
            request = PluginRequest(command="help", args=f"json {query} page {page}")
            response = await bot_core.handle(request, context)
            payload  = json.loads(response[0]["data"]["text"])
            assert payload["page"] == page
            codes.extend(node["code"] for node in payload["commands"])
            if page == payload["total_pages"]:
                return codes
            page += 1

    for plugin in dict.fromkeys(root.plugin for root in roots):
        expected = [node for root in roots if root.plugin == plugin for node in root.walk()]
        assert await query_codes(plugin) == [node.code for node in expected]
        for node in expected:
            assert await query_codes(node.code) == [child.code for child in node.walk()]


@pytest.mark.parametrize(
    "query,code",
    [
        ("pendo 记账 add", "pendo.pendo.ledger.add"),
        ("米家 接口", "xiaoai.xiaoai.接口"),
        ("/米家/调用", "xiaoai.xiaoai.调用"),
    ],
)
async def test_help_resolves_aliases_at_every_level(tmp_path, query, code):
    from plugins.bot_core import main as bot_core

    roots = load_production_catalog().roots
    context = plugin_test_context(tmp_path, "bot_core", get_command_catalog=lambda: roots)
    result = await bot_core.handle(PluginRequest(command="help", args=f"json {query}"), context)
    assert json.loads(result[0]["data"]["text"])["commands"][0]["code"] == code


def test_agent_exact_help_preserves_every_published_parameter_and_example():
    from plugins.xiaoqing_agent.tools import catalog_lines

    fixture = load_production_catalog()
    admin = PluginPrincipal(kind="user", user_id=1, is_private=True, is_bot_admin=True)
    context = SimpleNamespace(get_command_catalog=lambda: fixture.roots, principal=admin)
    for root in fixture.roots:
        if not root.list_in_agent:
            continue
        for node in root.walk():
            text = "\n".join(catalog_lines(context, " ".join(node.path)))
            assert node.usage in text and node.help_text in text, node.code
            assert all(example in text for example in node.examples), node.code
    text = "\n".join(catalog_lines(context, "pendo 记账 add"))
    assert all(field in text for field in ("type:expense|income", "cat:", "date:"))
    assert "pendo.pendo.ledger.edit" not in text


async def test_mobile_help_progressively_discloses_real_pendo_catalog(tmp_path):
    import unicodedata

    from plugins.bot_core import main as bot_core

    roots = load_production_catalog().roots
    context = plugin_test_context(tmp_path, "bot_core", get_command_catalog=lambda: roots)

    async def help_text(query):
        result = await bot_core.handle(PluginRequest(command="help", args=query), context)
        return result[0]["data"]["text"]

    overview = await help_text("pendo")
    assert "/pendo event" in overview and "/pendo event add" not in overview
    branch = await help_text("pendo todo")
    assert "/pendo todo add" in branch and "pendo.pendo.todo.add" not in branch
    detail = await help_text("pendo todo add")
    assert "/pendo todo add [内容]" in detail and "pendo.pendo.todo.add" in detail
    # 快捷词打开的是它所在的那个模块，模块的菜单和插件菜单里都看得到这个快捷词。
    shortcut = await help_text("待办")
    assert shortcut == branch and "/待办" in branch and "/待办" in overview
    for root in roots:
        for node in root.walk():
            if not node.children:
                continue
            menu = await help_text(" ".join(node.path))
            for line in menu.splitlines():
                if line.startswith(("▸ ", "• ", "  ")):
                    width = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in line)
                    assert width <= bot_core.HELP_MOBILE_LINE_WIDTH, node.code


def _manifest_with(**node: Any) -> dict[str, Any]:
    return {
        "name"    : "demo",
        "commands": [
            {
                "name"       : "demo",
                "triggers"   : ["demo"],
                "help"       : "示例",
                "subcommands": [
                    {"name": "record", "help": "记一条", "usage": "/demo record", **node}
                ],
            }
        ],
    }


def test_only_leaf_commands_inherit_the_effect_their_parent_declares():
    """叶子命令随父命令；命令组只算自己写的：组的处理器可能按参数自己分发，不能借子命令当成查询。"""

    declared = _manifest_with()
    group    = {"name": "sub", "help": "一组", "usage": "/demo sub", "subcommands": []}
    group["subcommands"].append({"name": "leaf", "help": "叶子", "usage": "/demo sub leaf"})
    declared["commands"][0]["effect"] = "read"
    declared["commands"][0]["subcommands"].append(group)
    root = build_command_catalog_node("demo", declared["commands"][0], root=True)
    record, sub = root.children
    assert (root.effect, record.effect, sub.effect, sub.children[0].effect) == (
        "read",
        "read",
        None,
        None,
    )
    group["effect"] = "write"
    sub = build_command_catalog_node("demo", declared["commands"][0], root=True).children[1]
    assert (sub.effect, sub.children[0].effect) == ("write", "write")


def test_every_shipped_command_declares_its_effect():
    """无人值守时没声明的命令按写处理：发行的每条命令（继承之后）都写明了性质。"""

    for root in load_production_catalog().roots:
        assert all(node.effect is not None for node in root.walk()), root.code


@pytest.mark.parametrize(
    "node",
    [
        {"effect": "remove"},
        # 命令声明里没有定义的字段（例如专用工具的结构化参数）会被拒绝。
        {"structured_input": {"name": "demo_record", "parameters": {"type": "object"}}},
        # 凭据从第几个参数起：从 1 数的整数。
        {"secret_args": True},
        {"secret_args": 0},
        {"shortcuts": ["两个 词"]},
    ],
)
def test_invalid_command_declarations_are_rejected(node):
    with pytest.raises(ValueError):
        PluginManifest.model_validate(_manifest_with(**node))
