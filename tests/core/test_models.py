"""plugin.json 各部分的校验规则。"""

import pytest
from pydantic import ValidationError

from core.runtime.models import PluginManifest, PluginScheduleManifest, PluginServiceManifest


class TestPluginScheduleManifest:
    """PluginScheduleManifest 测试"""

    def test_schedule_delivery_modes_and_which_of_them_take_group_ids(self):
        for delivery in ("broadcast", "targeted", "reply", "silent"):
            manifest = PluginScheduleManifest(handler="job", cron={"hour": "*"}, delivery=delivery)
            assert manifest.delivery == delivery

        with pytest.raises(ValidationError, match="delivery"):
            PluginScheduleManifest(handler="job", cron={"hour": "*"}, delivery="plugin")
        for delivery in ("silent", "reply"):
            with pytest.raises(ValidationError, match=f"{delivery} schedules"):
                PluginScheduleManifest(
                    handler="job", cron={"hour": "*"}, delivery=delivery, group_ids=[]
                )

    def test_schedule_rejects_unknown_fields(self):
        with pytest.raises(ValidationError):
            PluginScheduleManifest(
                handler="job", cron={"hour": "*"}, dangerous_unimplemented_option=True
            )

    def test_schedule_preserves_explicit_empty_groups_and_rejects_invalid_ids(self):
        assert (
            PluginScheduleManifest(handler="job", cron={"hour": "*"}, group_ids=[]).group_ids == []
        )
        for group_ids in ([0], [True], ["123"], ["qq:123", "qq:123"]):
            with pytest.raises(ValidationError):
                PluginScheduleManifest(handler="job", cron={"hour": "*"}, group_ids=group_ids)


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
                {"name": "test", "commands": [command, {**command, "triggers": ["two"]}]}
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
                        {"name": f"child{child_index}", "help": "child", "usage": "/root child"}
                        for child_index in range(128)
                    ],
                }
            )
        with pytest.raises(ValidationError, match="512 nodes"):
            PluginManifest.model_validate({"name": "test", "commands": commands})

    def test_service_declaration_rejects_private_names_unknown_rules_and_duplicates(self):
        service = {
            "name"    : "demo.read",
            "callback": "read",
            "callers" : ["smalltalk"],
            "subject" : "present",
            "command" : "demo.demo",
        }
        manifest = PluginManifest(name="other", services=[service])
        assert manifest.services == [PluginServiceManifest(**service)]
        for changed in (
            {"name": "read"},
            {"name": "demo._read"},
            {"name": "demo.read.more"},
            {"callback": "_read"},
            {"callers": []},
            {"callers": ["_demo"]},
            {"subject": "admin"},
            {"required_capability": None},
        ):
            with pytest.raises(ValidationError):
                PluginManifest(name="demo", services=[{**service, **changed}])
        with pytest.raises(ValidationError, match="duplicate"):
            PluginManifest(name="demo", services=[service, service])

    def test_capabilities_are_manifest_declared_but_core_owner_scoped(self):
        assert PluginManifest(name="bot_core", capabilities=["secret_admin"]).capabilities == [
            "secret_admin"
        ]
        assert PluginManifest(
            name="codex", capabilities=["execution_timeout_exempt"]
        ).capabilities == ["execution_timeout_exempt"]
        with pytest.raises(ValidationError):
            PluginManifest(name="codex", capabilities=["undeclared_capability"])

        for payload in (
            {"name": "other", "capabilities": ["secret_admin"]},
            {"name": "qingssh", "capabilities": ["secret_admin"]},
        ):
            with pytest.raises(ValidationError):
                PluginManifest.model_validate(payload)
