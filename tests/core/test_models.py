"""
Pydantic Models 单元测试
"""

import pytest
from pydantic import ValidationError

from core.models import (
    OneBotEvent,
    PluginManifest,
    PluginScheduleManifest,
    PluginServiceManifest,
)


class TestOneBotEvent:
    """OneBotEvent 模型测试"""

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ("你好", [{"type": "text", "data": {"text": "你好"}}]),
            ('[{"type":"text","data":{"text":"hi"}}]', [{"type": "text", "data": {"text": "hi"}}]),
            (
                [{"type": "image", "data": {"file": "test.png"}}],
                [{"type": "image", "data": {"file": "test.png"}}],
            ),
            ("[1, 2]", [{"type": "text", "data": {"text": "[1, 2]"}}]),
            ("", ""),
        ],
    )
    def test_messages_normalize_text_and_preserve_segments(self, payload, expected):
        assert OneBotEvent(message=payload).message == expected

    def test_raw_message_fills_missing_or_empty_message(self):
        """raw_message-only events use the standard text-segment contract."""
        for message in (None, "", []):
            event = OneBotEvent(message=message, raw_message="/help")
            assert event.message == [{"type": "text", "data": {"text": "/help"}}]

    def test_raw_message_does_not_replace_nonempty_segment_payload(self):
        message = [{"type": "image", "data": {"file": "image.png"}}]
        event = OneBotEvent(message=message, raw_message="[CQ:image,file=image.png]")
        assert event.message == message

    @pytest.mark.parametrize(
        "message",
        [
            [{"type": "text", "data": "truthy"}],
            [{"type": "text", "data": None}],
            [{"type": "", "data": {}}],
            [{"data": {"text": "missing type"}}],
            ["not a segment"],
            123,
        ],
    )
    def test_rejects_malformed_structured_message(self, message):
        with pytest.raises(ValidationError):
            OneBotEvent(message=message)

    def test_rejects_malformed_json_segment_array(self):
        with pytest.raises(ValidationError):
            OneBotEvent(message='[{"type":"text","data":"truthy"}]')


class TestPluginScheduleManifest:
    """PluginScheduleManifest 测试"""

    def test_schedule_delivery_modes_and_which_of_them_take_group_ids(self):
        for delivery in ("broadcast", "targeted", "reply", "silent"):
            manifest = PluginScheduleManifest(
                handler  = "job",
                cron     = {"hour": "*"},
                delivery = delivery,
            )
            assert manifest.delivery == delivery

        with pytest.raises(ValidationError, match="delivery"):
            PluginScheduleManifest(
                handler  = "job",
                cron     = {"hour": "*"},
                delivery = "plugin",
            )
        for delivery in ("silent", "reply"):
            with pytest.raises(ValidationError, match=f"{delivery} schedules"):
                PluginScheduleManifest(
                    handler   = "job",
                    cron      = {"hour": "*"},
                    delivery  = delivery,
                    group_ids = [],
                )

    def test_schedule_rejects_unknown_fields(self):
        with pytest.raises(ValidationError):
            PluginScheduleManifest(
                handler                        = "job",
                cron                           = {"hour": "*"},
                dangerous_unimplemented_option = True,
            )

    def test_schedule_preserves_explicit_empty_groups_and_rejects_invalid_ids(self):
        assert (
            PluginScheduleManifest(
                handler   = "job",
                cron      = {"hour": "*"},
                group_ids = [],
            ).group_ids
            == []
        )
        for group_ids in ([0], [-1], [True], [123, 123]):
            with pytest.raises(ValidationError):
                PluginScheduleManifest(
                    handler   = "job",
                    cron      = {"hour": "*"},
                    group_ids = group_ids,
                )


class TestPluginManifest:
    """PluginManifest 测试"""

    def test_manifest_rejects_unknown_runtime_fields(self):
        with pytest.raises(ValidationError):
            PluginManifest(name="test", pretend_concurrency_limit=1)

    def test_manifest_entry_uses_the_shared_strict_path_contract(self):
        assert PluginManifest(name="test", entry="nested/entry.py").entry == "nested/entry.py"
        for invalid in (
            "../main.py",
            "/main.py",
            "C:/main.py",
            "nested\\main.py",
            "nested//main.py",
            "sub.main.py",
            "__init__.py",
        ):
            with pytest.raises(ValidationError):
                PluginManifest(name="test", entry=invalid)

    def test_command_catalog_rejects_duplicate_root_codes(self):
        command = {"name": "same", "triggers": ["one"], "help": "same"}
        with pytest.raises(ValidationError, match="duplicate stable names"):
            PluginManifest.model_validate(
                {
                    "name"    : "test",
                    "commands": [command, {**command, "triggers": ["two"]}],
                }
            )

    def test_command_catalog_rejects_excessive_depth(self):
        child = {"name": "level9", "help": "level 9", "usage": "/deep"}
        for depth in range(8, 1, -1):
            child = {
                "name"       : f"level{depth}",
                "help"       : f"level {depth}",
                "usage"      : "/deep",
                "subcommands": [child],
            }
        with pytest.raises(ValidationError, match="8 levels"):
            PluginManifest.model_validate(
                {
                    "name"    : "test",
                    "commands": [
                        {
                            "name"       : "deep",
                            "triggers"   : ["deep"],
                            "help"       : "deep",
                            "subcommands": [child],
                        }
                    ],
                }
            )

    def test_command_catalog_rejects_more_than_512_nodes(self):
        commands = []
        for root_index in range(5):
            commands.append(
                {
                    "name"       : f"root{root_index}",
                    "triggers"   : [f"root{root_index}"],
                    "help"       : "root",
                    "subcommands": [
                        {
                            "name" : f"child{child_index}",
                            "help" : "child",
                            "usage": "/root child",
                        }
                        for child_index in range(128)
                    ],
                }
            )
        with pytest.raises(ValidationError, match="512 nodes"):
            PluginManifest.model_validate({"name": "test", "commands": commands})

    def test_service_contracts_are_closed_and_provider_scoped(self):
        service = PluginServiceManifest(
            name     = "voice.synthesize_text",
            callback = "convert_text_to_voice",
            callers  = ["smalltalk"],
        )
        manifest = PluginManifest(name="voice", services=[service])
        assert manifest.services == [service]

        invalid_services = [
            {
                "name"    : "voice.synthesize_text",
                "callback": "_private",
                "callers" : ["smalltalk"],
            },
            {
                "name"    : "voice.synthesize_text",
                "callback": "convert_text_to_voice",
                "callers" : ["shell"],
            },
            {
                "name"    : "shell.handle",
                "callback": "handle",
                "callers" : ["smalltalk"],
            },
        ]
        for raw_service in invalid_services:
            with pytest.raises(ValidationError):
                PluginManifest(name="voice", services=[raw_service])

        with pytest.raises(ValidationError):
            PluginManifest(
                name     = "voice",
                services = [service.model_dump(), service.model_dump()],
            )

        with pytest.raises(ValidationError):
            PluginManifest(name="chat", services=[service])

    def test_codex_service_requires_exact_capability_and_caller(self):
        valid = {
            "name"               : "codex.enqueue_arxiv_summary",
            "callback"           : "enqueue_arxiv_summary_service",
            "callers"            : ["arxiv_filter"],
            "required_capability": "codex_arxiv_summary",
        }
        assert PluginManifest(name="codex", services=[valid]).services
        for changed in (
            {**valid, "required_capability": None},
            {**valid, "callers": ["smalltalk"]},
        ):
            with pytest.raises(ValidationError):
                PluginManifest(name="codex", services=[changed])

    def test_capabilities_are_manifest_declared_but_core_owner_scoped(self):
        assert PluginManifest(
            name         = "bot_core",
            capabilities = ["secret_admin"],
        ).capabilities == ["secret_admin"]
        assert PluginManifest(
            name         = "codex",
            capabilities = ["execution_timeout_exempt"],
        ).capabilities == ["execution_timeout_exempt"]
        with pytest.raises(ValidationError):
            PluginManifest(name="codex", capabilities=["undeclared_capability"])

        for payload in (
            {"name": "other", "capabilities": ["secret_admin"]},
            {"name": "qingssh", "capabilities": ["secret_admin"]},
            {
                "name"        : "bot_core",
                "capabilities": ["secret_admin", "secret_admin"],
            },
        ):
            with pytest.raises(ValidationError):
                PluginManifest.model_validate(payload)

    def test_service_consumers_and_core_observer_are_closed_contracts(self):
        smalltalk = PluginManifest(
            name          = "smalltalk",
            uses_services = ["chat.reply", "voice.synthesize_text"],
        )
        assert smalltalk.uses_services == ["chat.reply", "voice.synthesize_text"]
        observer = {
            "name"    : "core.observe_outgoing_action",
            "callback": "observe_outgoing_action",
            "callers" : ["core"],
        }
        assert PluginManifest(name="xiaoqing_chat", services=[observer]).services

        for payload in (
            {"name": "shell", "uses_services": ["chat.reply"]},
            {
                "name"         : "smalltalk",
                "uses_services": ["chat.reply", "chat.reply"],
            },
            {"name": "other", "services": [observer]},
        ):
            with pytest.raises(ValidationError):
                PluginManifest.model_validate(payload)
