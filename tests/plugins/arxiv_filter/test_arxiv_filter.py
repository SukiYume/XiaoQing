"""
arxiv_filter 插件单元测试

测试 arXiv 论文筛选插件的功能，包括：
- 命令处理（help、默认查询）
- 定时任务（scheduled_check、scheduled_final_check）
- 状态管理（加载/保存更新状态）
- arXiv 更新检查
- 模型推理（模拟）
- 错误处理
"""

import asyncio
import importlib
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn
from unittest.mock import AsyncMock, Mock, patch

import pytest

import tests.helpers.app_test_support as _fixture_support
from core.clock import now_in_configured_timezone
from core.delivery import ScheduledBroadcastError
from core.interfaces import DeliveryTarget, PluginCapabilities, PluginPrincipal
from core.message import PluginRequest
from tests.helpers.app_test_support import LoggedLines, app_with_plugin_commands, event_fields
from tests.helpers.arxiv_filter_test_support import (
    ArxivWorld,
    install_fake_encoder,
    use_plugin_config,
    write_knn_model,
)
from tests.helpers.assertions import public_error_reply, text_segments_text
from tests.helpers.companion_test_support import CompanionHarness, absent_companion
from tests.helpers.settings_snapshot import with_settings_reader

_RUNNER = "plugins.arxiv_filter.inference.runner"

arxiv_filter        = importlib.import_module("plugins.arxiv_filter.main")
arxiv_codex_summary = importlib.import_module("plugins.arxiv_filter.codex_summary")
arxiv_filter_utils  = importlib.import_module("plugins.arxiv_filter.utils")


@pytest.fixture
def temp_plugin_dir(tmp_path):
    """创建临时插件目录（包含模型目录）"""
    plugin_dir = tmp_path
    model_dir  = plugin_dir / "best_model"
    model_dir.mkdir(parents=True, exist_ok=True)
    config_file = plugin_dir / "config.json"
    config_data = {
        "model": {"path": "best_model", "threshold": 0.5, "batch_size": 32, "max_len": 64},
        "arxiv": {"url": "https://arxiv.org/list/astro-ph/new", "proxy": None},
    }
    config_file.write_text(json.dumps(config_data), encoding="utf-8")
    return plugin_dir


@pytest.fixture
def mock_context(temp_plugin_dir):
    """模拟插件上下文"""

    class MockContext:
        request_texts = ()

        def __init__(self, plugin_dir):
            self.plugin_dir = plugin_dir
            self.data_dir   = plugin_dir / "data"
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self.config    = {}
            self.principal = PluginPrincipal(
                kind              = "scheduled_system",
                schedule_delivery = "broadcast",
                delivery_targets  = (DeliveryTarget("group", 101),),
            )
            self.capabilities = PluginCapabilities()
            self.state: dict  = {}
            # 已加载的插件：账本插件在，没装的测试自己换掉
            self.list_plugins = lambda: ["arxiv_filter", "xiaoqing_companion"]

    return with_settings_reader(MockContext(temp_plugin_dir))


@pytest.fixture
def mock_event():
    """模拟事件"""
    return {"user_id": 12345, "group_id": 123456789, "message_type": "group"}


def _today(context) -> str:
    return now_in_configured_timezone(context).date().isoformat()


async def _drain_codex_sidecar(context) -> None:
    """等待筛选结果派生出的 Codex 摘要后台任务结束。"""

    await asyncio.gather(*list(context.state.get("arxiv_background_tasks", ())))


class TestConfigLoading:
    """测试配置加载功能"""

    def test_load_config_from_file(self, temp_plugin_dir):
        """测试从文件加载配置（utils.load_plugin_config）"""
        # 创建配置文件
        config_file = temp_plugin_dir / "config.json"
        config_data = {
            "model": {"path": "custom_model"},
            "arxiv": {"url": "https://arxiv.org/list/astro-ph/new"},
        }
        config_file.write_text(json.dumps(config_data), encoding="utf-8")

        with patch.object(arxiv_filter_utils, "__file__", str(temp_plugin_dir / "utils.py")):
            config = arxiv_filter_utils.load_plugin_config()
        assert config["model"]["path"] == "custom_model"
        assert config["arxiv"]["url"] == "https://arxiv.org/list/astro-ph/new"

    @pytest.mark.parametrize(
        ("explicit", "environment", "configured", "expected"),
        [
            ("explicit", "from-env", "from-config", "explicit"),
            (None, "from-env", "from-config", "from-env"),
            (None, None, "missing-config", "missing-config"),
            (None, None, None, "best_model"),
        ],
    )
    def test_model_path_precedence(
        self, tmp_path, monkeypatch, explicit, environment, configured, expected
    ):
        from plugins.arxiv_filter.inference import shared

        use_plugin_config(
            monkeypatch, tmp_path, {"model": {"path": configured} if configured else {}}
        )
        if environment:
            monkeypatch.setenv("ARXIV_MODEL_PATH", str(tmp_path / environment))
        else:
            monkeypatch.delenv("ARXIV_MODEL_PATH", raising=False)
        base = tmp_path if expected == environment else Path(shared.__file__).resolve().parents[1]
        assert Path(shared.resolve_model_path(explicit)) == base / expected

    def test_load_config_missing_file(self, temp_data_dir):
        """测试配置文件不存在时返回空配置（utils.load_plugin_config）"""
        with patch.object(arxiv_filter_utils, "__file__", str(temp_data_dir / "utils.py")):
            config = arxiv_filter_utils.load_plugin_config()
        assert config == {}

    def test_load_config_invalid_json(self, temp_plugin_dir):
        """测试配置文件 JSON 格式错误时抛出异常"""
        config_file = temp_plugin_dir / "config.json"
        config_file.write_text("{ invalid json }", encoding="utf-8")

        with patch.object(arxiv_filter_utils, "__file__", str(temp_plugin_dir / "utils.py")):
            with pytest.raises(json.JSONDecodeError):
                arxiv_filter_utils.load_plugin_config()


class TestStatusManagement:
    """测试状态管理功能"""

    def test_load_status_creates_default(self, temp_data_dir):
        """测试加载状态时创建默认状态"""
        status = arxiv_filter._load_update_status(temp_data_dir)
        assert status == {}

    def test_save_and_load_status(self, temp_data_dir):
        """测试保存和加载状态"""
        test_status = {"last_sent_date": "2026-02-04", "last_sent_time": "2026-02-04T10:00:00"}
        arxiv_filter._save_update_status(temp_data_dir, test_status)

        loaded = arxiv_filter._load_update_status(temp_data_dir)
        assert loaded["last_sent_date"] == "2026-02-04"
        assert loaded["last_sent_time"] == "2026-02-04T10:00:00"

    @pytest.mark.parametrize(
        "payload",
        [
            "{broken",
            "[]",
            '{"last_sent_date": 123}',
            '{"last_sent_date": "not-a-date"}',
            '{"offers_pending_date": "not-a-date"}',
        ],
    )
    def test_corrupt_status_fails_closed(self, temp_data_dir, payload):
        """损坏状态不能退化为“今天尚未发送”，否则定时任务可能重复群发。"""

        status_path = arxiv_filter._get_status_file_path(temp_data_dir)
        status_path.write_text(payload, encoding="utf-8")
        business_date = "2026-08-06"

        with pytest.raises(arxiv_filter._StatusFileError):
            arxiv_filter._load_update_status(temp_data_dir)
        with pytest.raises(arxiv_filter._StatusFileError):
            arxiv_filter._claim_send_today(temp_data_dir, business_date)
        assert not arxiv_filter._claim_path(temp_data_dir, business_date).exists()

    def test_should_send_today_new_day(self, temp_data_dir):
        """测试检查是否应该发送（新的一天）"""
        status = {"last_sent_date": "2026-01-01"}
        arxiv_filter._save_update_status(temp_data_dir, status)

        # 应该返回 True（因为日期不同）
        result = arxiv_filter._should_send_today(
            temp_data_dir,
            now_in_configured_timezone(None).date().isoformat(),
        )
        assert result is True

    def test_should_send_today_already_sent(self, temp_data_dir):
        """测试今天已经发送过"""
        today  = now_in_configured_timezone(None).date().isoformat()
        status = {"last_sent_date": today}
        arxiv_filter._save_update_status(temp_data_dir, status)

        result = arxiv_filter._should_send_today(
            temp_data_dir,
            now_in_configured_timezone(None).date().isoformat(),
        )
        assert result is False

    def test_mark_sent_today(self, temp_data_dir):
        """测试标记今天已发送"""
        arxiv_filter._mark_sent_today(
            temp_data_dir,
            now_in_configured_timezone(None).date().isoformat(),
            True,
        )

        today  = now_in_configured_timezone(None).date().isoformat()
        status = arxiv_filter._load_update_status(temp_data_dir)
        assert status["last_sent_date"] == today
        assert "last_sent_time" in status


class TestHandle:
    """测试命令处理"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("args", ["help", "帮助"], ids=["english", "chinese"])
    async def test_handle_help(self, mock_context, mock_event, args):
        """help 与 帮助 两种写法都返回帮助信息"""
        result = await arxiv_filter.handle(
            PluginRequest(command="arxiv", args=args, event=mock_event), mock_context
        )
        assert result is not None
        result_text = str(result)
        assert "arXiv" in result_text or "论文" in result_text

    @pytest.mark.asyncio
    async def test_handle_unknown_command_echo_is_bounded(self, mock_context, mock_event):
        unknown = "x" * 200

        result = await arxiv_filter.handle(
            PluginRequest(command="arxiv", args=unknown, event=mock_event), mock_context
        )

        result_text = str(result)
        assert len(result_text) < 200
        assert "未知命令" in result_text

    @pytest.mark.asyncio
    async def test_handle_default_returns_papers_for_the_listing_date(
        self, mock_context, mock_event, tmp_path, monkeypatch
    ):
        """默认命令按 arXiv 页面上的列表日期筛选并回复论文"""
        ArxivWorld(monkeypatch, tmp_path, list_date="2026-08-06", titles=["Pulsar timing"])

        result = await arxiv_filter.handle(
            PluginRequest(command="arxiv", args="", event=mock_event), mock_context
        )

        assert result is not None
        result_text = str(result)
        assert "Pulsar timing" in result_text
        assert "2026-08-06" in result_text

    @pytest.mark.asyncio
    async def test_handle_enables_codex_sidecar_only_when_core_grants_it(
        self,
        mock_context,
        mock_event,
        tmp_path,
        monkeypatch,
    ):
        # 能不能附带 Codex 摘要由 Core 按 /codex 的声明决定，插件只看能力是否发出。
        ArxivWorld(monkeypatch, tmp_path, list_date="2026-08-06", titles=["Pulsar timing"])
        service = Mock()
        service.enqueue_or_replay = AsyncMock(return_value="queued")
        mock_context.principal = PluginPrincipal(kind="user", user_id=12345, group_id=123456789)
        mock_context.capabilities = PluginCapabilities(
            is_bot_admin        = True,
            codex_arxiv_summary = service,
        )

        await arxiv_filter.handle(
            PluginRequest(command="arxiv", args="", event=mock_event), mock_context
        )
        await _drain_codex_sidecar(mock_context)

        service.enqueue_or_replay.assert_awaited_once_with(
            date  = "2026-08-06",
            links = ["https://arxiv.org/abs/2607.00001"],
        )

        mock_context.state = {}
        mock_context.capabilities = PluginCapabilities(is_bot_admin=True)
        await arxiv_filter.handle(
            PluginRequest(command="arxiv", args="", event=mock_event), mock_context
        )

        assert not mock_context.state.get("arxiv_background_tasks")
        service.enqueue_or_replay.assert_awaited_once()


class TestRunFilter:
    """测试论文筛选功能"""

    @pytest.mark.asyncio
    async def test_run_filter_model_not_loaded(
        self, mock_context, mock_event, tmp_path, monkeypatch
    ):
        """推理模块的可选依赖缺失时提示无法加载模型"""
        ArxivWorld(monkeypatch, tmp_path, list_date="2026-08-06")
        monkeypatch.setitem(sys.modules, "pandas", None)
        monkeypatch.delitem(sys.modules, _RUNNER, raising=False)

        result = await arxiv_filter._run_filter(mock_context)

        assert result is not None
        result_text = str(result)
        assert "无法加载AI模型" in result_text or "模型" in result_text

    @pytest.mark.asyncio
    async def test_run_filter_rejects_unknown_inference_result(self, mock_context, mock_event):
        """未知推理文本不能被当成可提交的成功结果。"""
        with patch.object(arxiv_filter, "_load_inference", return_value=lambda **kwargs: "result"):
            with pytest.raises(RuntimeError, match="usable paper list"):
                await arxiv_filter._run_filter(mock_context)

    @pytest.mark.asyncio
    async def test_run_filter_no_papers(self, mock_context, mock_event, tmp_path, monkeypatch):
        """测试没有符合条件的论文"""
        ArxivWorld(monkeypatch, tmp_path, list_date="2026-08-06")

        result = await arxiv_filter._run_filter(mock_context)

        assert result is not None
        result_text = str(result)
        assert "暂时没有发现感兴趣的论文" in result_text or "没有" in result_text

    @pytest.mark.parametrize(
        ("text", "kind", "successful"),
        [
            ("\n----- Positive #1 -----\nTitle      : x", "papers", True),
            ("No positive predictions found.", "no_positive_predictions", True),
            ("No papers found.", "no_papers", False),
            ("Error: Network error", "unknown", False),
        ],
    )
    def test_inference_text_classification(self, text, kind, successful):
        assert arxiv_filter._classify_inference_text(text) == kind
        assert arxiv_filter._is_successful_inference(text) is successful

    @pytest.mark.asyncio
    async def test_run_filter_without_paper_list_is_a_failure(
        self, mock_context, mock_event, tmp_path, monkeypatch
    ):
        """源列表抓不到论文时不是成功结果，不能提交当日投递。"""
        ArxivWorld(monkeypatch, tmp_path, list_date="2026-08-06", titles=())

        with pytest.raises(RuntimeError, match="usable paper list"):
            await arxiv_filter._run_filter(mock_context)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("scenario", "error_type"),
        [
            ("file-not-found", FileNotFoundError),
            ("import-error", ImportError),
            ("runtime-error", RuntimeError),
        ],
    )
    async def test_run_filter_backend_exception_returns_unexpected_error(
        self, mock_context, mock_event, tmp_path, monkeypatch, scenario, error_type
    ):
        """模型文件缺失、依赖缺失和其他运行异常都返回统一的意外错误提示"""
        world = ArxivWorld(monkeypatch, tmp_path, list_date="2026-08-06")
        if scenario == "file-not-found":
            (world.model_dir / "meta.json").unlink()
        elif scenario == "import-error":
            monkeypatch.setitem(sys.modules, "sentence_transformers", None)
        else:
            world.encoder.encode_error = RuntimeError("Unexpected error")

        with pytest.raises(error_type):
            await arxiv_filter._run_filter(mock_context)


class TestInferenceLoading:
    """测试推理模块加载"""

    def test_load_inference_caches_result(self, monkeypatch):
        """测试推理函数缓存：第二次加载不再重新导入推理模块"""
        monkeypatch.setattr(arxiv_filter, "_inference_func", None)

        func1 = arxiv_filter._load_inference()
        # 缓存失效时会重新执行推理模块，得到另一个函数对象。
        monkeypatch.delitem(sys.modules, _RUNNER)
        func2 = arxiv_filter._load_inference()

        assert func1 is func2

    @pytest.mark.asyncio
    async def test_plugin_init_clears_inference_cache(self, monkeypatch):
        """插件代加载清除函数缓存，由 core 负责模块代际重载。"""
        monkeypatch.setattr(arxiv_filter, "_inference_func", None)

        func1 = arxiv_filter._load_inference()
        # 模拟模块内容变更，然后由插件 init 清除函数缓存。
        monkeypatch.delitem(sys.modules, _RUNNER)
        await arxiv_filter.init(None)
        func2 = arxiv_filter._load_inference()

        assert func2 is not func1
        assert func2 is sys.modules[_RUNNER].get_positive_arxiv_today_as_string


class TestCheckArxivUpdate:
    """测试 arXiv 更新检查"""

    @pytest.mark.asyncio
    async def test_check_arxiv_update_already_sent(self, mock_context):
        """测试今天已经发送过"""
        # 标记今天已发送
        arxiv_filter._mark_sent_today(
            mock_context.data_dir,
            now_in_configured_timezone(mock_context).date().isoformat(),
            True,
        )

        result = await arxiv_filter.scheduled_check(mock_context)
        assert result == []

    @pytest.mark.asyncio
    async def test_check_arxiv_update_updated_today(self, mock_context, tmp_path, monkeypatch):
        """测试 arXiv 已更新到今天"""
        # 确保今天未发送
        today = _today(mock_context)
        ArxivWorld(monkeypatch, tmp_path, list_date=today, titles=["Pulsar timing"])

        result = await arxiv_filter.scheduled_check(mock_context)

        assert result is not None
        assert "Pulsar timing" in str(result)
        assert (
            arxiv_filter._should_send_today(
                mock_context.data_dir,
                today,
            )
            is True
        )
        await result[0].receipt.record(True)
        assert (
            arxiv_filter._should_send_today(
                mock_context.data_dir,
                today,
            )
            is False
        )

    @pytest.mark.asyncio
    async def test_check_arxiv_update_failure_does_not_mark_sent(
        self, mock_context, tmp_path, monkeypatch
    ):
        today = _today(mock_context)
        ArxivWorld(monkeypatch, tmp_path, list_date=today, titles=())

        with pytest.raises(ScheduledBroadcastError) as error:
            await arxiv_filter.scheduled_check(mock_context)
        assert isinstance(error.value.__cause__, RuntimeError)
        assert "usable paper list" in str(error.value.__cause__)
        assert (
            arxiv_filter._should_send_today(
                mock_context.data_dir,
                today,
            )
            is True
        )

    @pytest.mark.asyncio
    async def test_check_arxiv_update_error(self, mock_context, tmp_path, monkeypatch):
        """测试检查更新时出错"""
        world = ArxivWorld(monkeypatch, tmp_path, list_date="2026-01-01")
        world.request_error = RuntimeError("Network error")

        result = await arxiv_filter.scheduled_check(mock_context)

        assert result == []


class TestScheduledTasks:
    """测试定时任务"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("entry", "sends_stop_notice"),
        [("scheduled_check", False), ("scheduled_final_check", True)],
    )
    async def test_scheduled_entries_run_update_check(
        self, mock_context, tmp_path, monkeypatch, entry, sends_stop_notice
    ):
        """页面仍是旧日期：定时检查继续等待，仅最后一次检查发停更通知"""
        ArxivWorld(monkeypatch, tmp_path, list_date="2026-01-01")

        result = await getattr(arxiv_filter, entry)(mock_context)

        if sends_stop_notice:
            assert "暂未更新" in str(result)
        else:
            assert result == []


class TestMultiplePapers:
    """测试多论文场景"""

    @pytest.mark.asyncio
    async def test_multiple_papers_output(self, mock_context, mock_event, tmp_path, monkeypatch):
        """测试多论文输出格式"""
        ArxivWorld(
            monkeypatch,
            tmp_path,
            list_date = "2026-08-06",
            titles    = ["First Pulsar Paper Title", "Second Pulsar Paper Title"],
        )

        result = await arxiv_filter._run_filter(mock_context)

        assert result is not None
        result_text = str(result)
        assert "First Pulsar Paper Title" in result_text
        assert "Second Pulsar Paper Title" in result_text

    def test_extract_arxiv_links_normalizes_and_dedupes(self):
        text = """
Link       : https://arxiv.org/abs/2605.16917v1
PDF        : https://arxiv.org/pdf/2605.16917
Link       : https://arxiv.org/abs/2605.18050
"""
        assert arxiv_codex_summary.extract_arxiv_links(text) == [
            "https://arxiv.org/abs/2605.16917",
            "https://arxiv.org/abs/2605.18050",
        ]

    @pytest.mark.asyncio
    async def test_run_filter_schedules_codex_summary_with_positive_links(
        self, mock_context, tmp_path, monkeypatch
    ):
        ArxivWorld(
            monkeypatch,
            tmp_path,
            list_date = "2026-05-19",
            titles    = ["First Pulsar Paper Title", "Second Pulsar Paper Title"],
        )
        service = Mock()
        service.enqueue_or_replay = AsyncMock(return_value="queued")
        mock_context.capabilities = PluginCapabilities(codex_arxiv_summary=service)

        result = await arxiv_filter._run_filter(
            mock_context,
            allow_codex_sidecar = True,
            source_date         = "2026-05-19",
        )
        await _drain_codex_sidecar(mock_context)

        assert "First Pulsar Paper Title" in str(result)
        service.enqueue_or_replay.assert_awaited_once_with(
            date  = "2026-05-19",
            links = ["https://arxiv.org/abs/2607.00001", "https://arxiv.org/abs/2607.00002"],
        )

    @pytest.mark.asyncio
    async def test_run_filter_keeps_paper_list_when_codex_schedule_fails(
        self, mock_context, tmp_path, monkeypatch
    ):
        ArxivWorld(
            monkeypatch, tmp_path, list_date="2026-05-19", titles=["First Pulsar Paper Title"]
        )
        service = Mock()
        service.enqueue_or_replay = AsyncMock(side_effect=RuntimeError("queue unavailable"))
        mock_context.capabilities = PluginCapabilities(codex_arxiv_summary=service)

        result = await arxiv_filter._run_filter(
            mock_context,
            allow_codex_sidecar = True,
            source_date         = "2026-05-19",
        )
        await _drain_codex_sidecar(mock_context)

        assert "First Pulsar Paper Title" in str(result)
        service.enqueue_or_replay.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_filter_does_not_guess_codex_date_when_source_date_is_unknown(
        self,
        mock_context,
        tmp_path,
        monkeypatch,
    ):
        ArxivWorld(
            monkeypatch, tmp_path, list_date="2026-05-19", titles=["First Pulsar Paper Title"]
        )
        service = Mock()
        service.enqueue_or_replay = AsyncMock(return_value="queued")
        mock_context.capabilities = PluginCapabilities(codex_arxiv_summary=service)

        result = await arxiv_filter._run_filter(
            mock_context,
            allow_codex_sidecar = True,
            source_date         = None,
        )
        await _drain_codex_sidecar(mock_context)

        assert "日期未能确认" in str(result)
        service.enqueue_or_replay.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_codex_summary_missing_codex_does_not_raise(self, mock_context):
        service = Mock()
        service.enqueue_or_replay = AsyncMock(side_effect=RuntimeError("codex unavailable"))
        mock_context.capabilities = PluginCapabilities(codex_arxiv_summary=service)
        task = arxiv_codex_summary.schedule_codex_summary(
            mock_context,
            date  = "2026-05-19",
            links = ["https://arxiv.org/abs/2605.16917"],
        )

        assert task is not None
        await task
        service.enqueue_or_replay.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("principal", "is_system"),
        [
            pytest.param(
                PluginPrincipal(
                    kind             = "user",
                    user_id          = 123,
                    is_bot_admin     = True,
                    is_private       = True,
                    delivery_targets = (DeliveryTarget("private", 123),),
                ),
                False,
                id="private-chat",
            ),
            pytest.param(
                PluginPrincipal(
                    kind             = "user",
                    user_id          = 123,
                    group_id         = 456,
                    is_bot_admin     = True,
                    delivery_targets = (DeliveryTarget("group", 456),),
                ),
                False,
                id="group-chat",
            ),
            pytest.param(
                PluginPrincipal(
                    kind             = "scheduled_system",
                    delivery_targets = (DeliveryTarget("group", 789),),
                ),
                True,
                id="scheduler-signed-group",
            ),
        ],
    )
    async def test_codex_summary_uses_only_core_signed_delivery_targets(
        self,
        mock_context,
        principal,
        is_system,
    ):
        service = Mock()
        service.enqueue_or_replay = AsyncMock(return_value="queued")
        mock_context.principal    = principal
        mock_context.capabilities = PluginCapabilities(
            is_system           = is_system,
            codex_arxiv_summary = service,
        )
        task = arxiv_codex_summary.schedule_codex_summary(
            mock_context,
            date  = "2026-07-10",
            links = ["https://arxiv.org/abs/2607.00001"],
        )
        assert task is not None
        await task

        service.enqueue_or_replay.assert_awaited_once_with(
            date  = "2026-07-10",
            links = ["https://arxiv.org/abs/2607.00001"],
        )

    @pytest.mark.asyncio
    async def test_scheduled_zero_targets_skip_before_claim_or_inference(
        self,
        mock_context,
        tmp_path,
        monkeypatch,
    ):
        world = ArxivWorld(monkeypatch, tmp_path, list_date=_today(mock_context))
        mock_context.principal = PluginPrincipal(kind="scheduled_system", delivery_targets=())
        mock_context.capabilities = PluginCapabilities(is_system=True)

        assert await arxiv_filter.scheduled_check(mock_context) == []
        assert await arxiv_filter.scheduled_final_check(mock_context) == []

        assert world.requests == []
        assert list(mock_context.data_dir.glob("claim-*")) == []

    @pytest.mark.asyncio
    async def test_filter_inference_is_singleflight_and_cached_per_source_date(
        self, mock_context, tmp_path, monkeypatch
    ):
        world = ArxivWorld(monkeypatch, tmp_path, list_date="2026-08-06")
        gate = threading.Event()
        # 推理在抓取 arXiv 页面时被挡住，期间并发的两次筛选必须共用同一次推理。
        world.request_barrier = lambda: gate.wait(1)

        first = asyncio.create_task(
            arxiv_filter._run_filter(mock_context, source_date="2026-08-06")
        )
        second = asyncio.create_task(
            arxiv_filter._run_filter(mock_context, source_date="2026-08-06")
        )
        await asyncio.sleep(0.05)
        gate.set()
        await asyncio.gather(first, second)
        await arxiv_filter._run_filter(mock_context, source_date="2026-08-06")

        assert len(world.requests) == 1


def test_arxiv_daily_claim_is_atomic_and_releasable(temp_data_dir):
    business_date = "2030-01-02"

    assert arxiv_filter._claim_send_today(temp_data_dir, business_date) is True
    assert arxiv_filter._claim_send_today(temp_data_dir, business_date) is False
    arxiv_filter._release_claim(temp_data_dir, business_date)
    assert arxiv_filter._claim_send_today(temp_data_dir, business_date) is True


def test_arxiv_training_cache_publishes_only_completed_results(monkeypatch, tmp_path):
    with patch.dict(sys.modules, {"feedparser": SimpleNamespace()}):
        module = importlib.import_module(
            "plugins.arxiv_filter.train_model.data_prep.step2_fetch_all_astro_ph"
        )
    monkeypatch.setattr(module, "MONTHLY_DIR", tmp_path)
    result = module.FetchResult(
        papers        = [{"arxiv_id": "2607.00001", "title": "t", "abstract": "a"}],
        completed     = False,
        next_offset   = 2000,
        total_results = 4000,
    )

    module.save_checkpoint(2607, result)

    assert module.load_cached_month(module.MONTHLY_DIR / "2607.json", "", "") is None
    checkpoint = module.load_checkpoint(2607)
    assert checkpoint.completed is False
    assert checkpoint.next_offset == 2000
    assert checkpoint.total_results == 4000


def test_arxiv_run_all_uses_script_directory_and_current_python(monkeypatch):
    module   = importlib.import_module("plugins.arxiv_filter.train_model.data_prep.run_all")
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured.update(kwargs)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module.time, "perf_counter", Mock(side_effect=[0.0, 1.0]))

    assert module.run_step("step1_extract_positive_ids.py", "step") is True
    assert captured["args"][0] == sys.executable
    assert Path(captured["args"][1]).is_absolute()
    assert captured["cwd"] == str(module.SCRIPT_DIR)


class TestInferenceBackendCaching:
    def test_transformers_backend_caches_model_objects(self, monkeypatch, tmp_path):
        pytest.importorskip("torch")
        pytest.importorskip("transformers")
        backend = importlib.import_module("plugins.arxiv_filter.inference.transformers_backend")
        backend._MODEL_CACHE.clear()
        artifact = tmp_path / "artifact.json"
        artifact.write_text('{"version": 1}', encoding="utf-8")

        class DummyModel:
            def to(self, _device):
                return self

            def eval(self):
                return self

        model_loader = Mock(return_value=DummyModel())
        tokenizer_loader = Mock(return_value=object())
        monkeypatch.setattr(
            backend,
            "AutoModelForSequenceClassification",
            SimpleNamespace(from_pretrained=model_loader),
        )
        monkeypatch.setattr(
            backend,
            "AutoTokenizer",
            SimpleNamespace(from_pretrained=tokenizer_loader),
        )

        device = backend.torch.device("cpu")
        first  = backend.load_model_and_tokenizer(str(tmp_path), device)
        second = backend.load_model_and_tokenizer(str(tmp_path), device)
        artifact.write_text('{"version": 2}', encoding="utf-8")
        third = backend.load_model_and_tokenizer(str(tmp_path), device)

        assert first == second
        assert third == first
        assert model_loader.call_count == 2
        assert tokenizer_loader.call_count == 2

    def test_knn_backend_caches_runtime_model(self, monkeypatch, tmp_path):
        pytest.importorskip("torch")
        pd      = pytest.importorskip("pandas")
        backend = importlib.import_module("plugins.arxiv_filter.inference.knn_backend")
        shared  = importlib.import_module("plugins.arxiv_filter.inference.shared")
        backend._MODEL_CACHE.clear()
        write_knn_model(tmp_path)
        artifact = tmp_path / "artifact.json"
        artifact.write_text('{"version": 1}', encoding="utf-8")
        encoder = install_fake_encoder(monkeypatch)

        params = shared.InferenceParams(
            model_path = str(tmp_path),
            threshold  = 0.5,
            batch_size = 32,
            max_len    = 64,
            input_mode = "title_only",
            model_type = "knn",
        )
        data = pd.DataFrame([{"Title": "Paper"}])

        backend.run_knn_inference(params, data)
        backend.run_knn_inference(params, data)
        artifact.write_text('{"version": 2}', encoding="utf-8")
        backend.run_knn_inference(params, data)

        # 每构造一次模型就加载一次编码器：模型文件变化后才重新构造。
        assert len(encoder.loads) == 2

    def test_multi_interest_backend_caches_runtime_model(self, monkeypatch, tmp_path):
        pytest.importorskip("torch")
        pd       = pytest.importorskip("pandas")
        np       = pytest.importorskip("numpy")
        joblib   = pytest.importorskip("joblib")
        backend  = importlib.import_module("plugins.arxiv_filter.inference.multi_interest_backend")
        shared   = importlib.import_module("plugins.arxiv_filter.inference.shared")
        numerics = importlib.import_module("plugins.arxiv_filter.numerics")
        backend._MODEL_CACHE.clear()

        # 一个只有一个兴趣中心的真实多兴趣模型：分类器在两条样本上拟合。
        centers = np.array([[1.0, 0.0]], dtype=np.float32)
        centroid = np.array([1.0, 0.0], dtype=np.float32)
        features, _, _ = numerics.build_interest_features(
            np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32), centers, centroid, None
        )
        joblib.dump(
            {
                "encoder_name"    : "fake-encoder",
                "n_interests"     : 1,
                "embedding_dim"   : 2,
                "interest_centers": centers,
                "pos_centroid"    : centroid,
                "neg_centroid"    : None,
                "classifier"      : backend.LogisticRegression().fit(features, [1, 0]),
                "threshold"       : 0.5,
                "threshold_beta"  : 1.0,
                "cluster_keywords": ["pulsar"],
                "cluster_sizes"   : [1],
                "cluster_examples": [["Pulsar"]],
                "feature_names"   : numerics.interest_feature_names(1),
                "columns"         : {},
            },
            tmp_path / "artifacts.joblib",
        )
        artifact = tmp_path / "artifact.json"
        artifact.write_text('{"version": 1}', encoding="utf-8")
        encoder = install_fake_encoder(monkeypatch)

        params = shared.InferenceParams(
            model_path = str(tmp_path),
            threshold  = 0.5,
            batch_size = 32,
            max_len    = 64,
            input_mode = "title_only",
            model_type = "multi_interest",
        )
        data = pd.DataFrame([{"Title": "Paper"}])

        backend.run_multi_interest_inference(params, data)
        backend.run_multi_interest_inference(params, data)
        artifact.write_text('{"version": 2}', encoding="utf-8")
        backend.run_multi_interest_inference(params, data)

        # 每构造一次模型就加载一次编码器：模型文件变化后才重新构造。
        assert len(encoder.loads) == 2


# ============================================================
# Test Companion Offers
# ============================================================

ME    = 10001  # 给过论文反馈的人
OWNER = 10002  # 部署配置 offer_scopes 里写的人
GROUP = 20001  # 定时推送的目标群
# 当天的列表：第 1、2、3 篇的向量分别是 (0.8, 0.6)、(0.6, 0.8)、(1, 0)，兴趣库只有 (1, 0)，
# 三篇都是正例，原分数从高到低是第 3、1、2 篇。
TITLES  = ("Accretion burst", "Magnetar flare", "Pulsar timing")
VECTORS = {"pulsar": (1.0, 0.0), "accretion": (0.8, 0.6), "magnetar": (0.6, 0.8)}


def _papers_world(monkeypatch, tmp_path, context) -> ArxivWorld:
    """今天的列表是 ``TITLES``；k-NN 模型同时给重排当编码器。"""

    world = ArxivWorld(monkeypatch, tmp_path, list_date=_today(context), titles=TITLES)
    install_fake_encoder(monkeypatch, VECTORS)
    use_plugin_config(monkeypatch, tmp_path, {"model": {"knn_path": str(world.model_dir)}})
    return world


def _schedule(context, companion) -> None:
    """定时任务的身份：推送到 ``GROUP``，部署配置让 ``OWNER`` 的账本也收论文。"""

    context.principal = PluginPrincipal(
        kind="scheduled_system", delivery_targets=(DeliveryTarget("group", GROUP),)
    )
    context.capabilities = PluginCapabilities(is_system=True, companion=companion)
    context.config = {"plugins": {"arxiv_filter": {"offer_scopes": (f"u{OWNER}",)}}}


def _titles(harness: CompanionHarness, scope: str) -> list[str]:
    return [offer["title"] for offer in harness.inbox(scope)]


def _flaky_ledger(harness: CompanionHarness, failing: set[str]) -> SimpleNamespace:
    """真的账本，只是递进 ``failing`` 里那几本时不答复（和账本超时、出错时一样，``offer_material`` 得到 None）。"""

    ledger = harness.service("arxiv_filter")

    async def offer(payload):
        if payload["scope"] in failing:
            raise TimeoutError
        return await ledger.offer(payload)

    return SimpleNamespace(offer=offer)


class TestCompanionOffers:
    """定时推送之后递论文：每本账按自己的反馈重排，递前两篇；没装或关着账本时一切照旧。"""

    @pytest.mark.asyncio
    async def test_scheduled_push_offers_top_papers_once_per_paper(
        self, mock_context, tmp_path, monkeypatch
    ):
        _papers_world(monkeypatch, tmp_path, mock_context)
        harness = CompanionHarness(tmp_path, f"g{GROUP}", f"u{OWNER}")
        _schedule(mock_context, harness.service("arxiv_filter"))

        first = await arxiv_filter.scheduled_check(mock_context)

        assert "Magnetar flare" in str(first), "推送的列表照旧有全部论文"
        for scope in (f"g{GROUP}", f"u{OWNER}"):
            offers = harness.inbox(scope)
            assert [offer["title"] for offer in offers] == ["Pulsar timing", "Accretion burst"]
            assert [offer["tags"] for offer in offers] == [["astro-ph", "pulsar"], ["astro-ph"]]
            paper = offers[0]
            assert (paper["source"], paper["kind"], paper["dedupe_key"]) == (
                "arxiv_filter",
                "paper",
                "2607.00003",
            )
            assert paper["source_ref"] == "https://arxiv.org/abs/2607.00003"
            assert "Pulsar timing" in paper["detail"] and paper["source_ref"] in paper["detail"]
            assert paper["due_at"] is None
            fresh = paper["expires_at"] - paper["offered_at"]
            assert fresh == pytest.approx(arxiv_filter.PAPER_FRESH_SECONDS, abs=1)

        # 推送没送达、下一轮定时检查重跑：同一篇论文不会再进一次账本
        await first[0].receipt.record(False)
        await arxiv_filter.scheduled_check(mock_context)
        assert _titles(harness, f"g{GROUP}") == ["Pulsar timing", "Accretion burst"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ledger", ["offer_scopes", "feedback"])
    async def test_without_push_groups_the_ledgers_still_get_papers_once_a_day(
        self, mock_context, tmp_path, monkeypatch, ledger
    ):
        world   = _papers_world(monkeypatch, tmp_path, mock_context)
        harness = CompanionHarness(tmp_path, f"u{OWNER}")
        if ledger == "offer_scopes":
            mock_context.config = {"plugins": {"arxiv_filter": {"offer_scopes": (f"u{OWNER}",)}}}
        else:
            # 他在私聊里看过今天的列表，记了一条反馈
            event = {"user_id": OWNER, "message_type": "private"}
            mock_context.principal = PluginPrincipal(kind="user", user_id=OWNER, is_private=True)
            await arxiv_filter.handle(
                PluginRequest(command="arxiv", args="", event=event), mock_context
            )
            await arxiv_filter.handle(
                PluginRequest(command="arxiv", args="feedback 2 相关", event=event), mock_context
            )

        # 纯私聊部署：定时任务没有广播群
        codex = Mock()
        codex.enqueue_or_replay = AsyncMock(return_value="queued")
        mock_context.principal = PluginPrincipal(kind="scheduled_system", delivery_targets=())
        mock_context.capabilities = PluginCapabilities(
            is_system           = True,
            companion           = harness.service("arxiv_filter"),
            codex_arxiv_summary = codex,
        )

        assert await arxiv_filter.scheduled_check(mock_context) == [], "没有群就没有群消息"
        await _drain_codex_sidecar(mock_context)

        assert [offer["kind"] for offer in harness.inbox(f"u{OWNER}")] == ["paper", "paper"]
        codex.enqueue_or_replay.assert_not_awaited()
        assert arxiv_filter._should_send_today(mock_context.data_dir, _today(mock_context)) is False
        assert list(mock_context.data_dir.glob("claim-*")) == []

        # 今天已经递过：之后的定时检查不再抓取、不再筛选
        fetched = len(world.requests)
        assert await arxiv_filter.scheduled_check(mock_context) == []
        assert len(world.requests) == fetched

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("keywords", "tags"),
        [
            (None, ["astro-ph", "pulsar", "magnetar", "neutron star", "white dwarf"]),
            (("Timing", "PULSAR", "x" * 25, "disk"), ["astro-ph", "timing", "pulsar"]),
        ],
        ids=["default_keywords", "configured_keywords"],
    )
    async def test_paper_tags_are_the_field_and_the_keywords_in_its_title(
        self, mock_context, tmp_path, monkeypatch, keywords, tags
    ):
        title = "Pulsar timing of a magnetar flare near black holes, neutron stars and white dwarfs"
        ArxivWorld(monkeypatch, tmp_path, list_date=_today(mock_context), titles=(title,))
        harness = CompanionHarness(tmp_path, f"u{OWNER}")
        options = {"offer_scopes": (f"u{OWNER}",)}
        if keywords is not None:
            options["offer_keywords"] = keywords
        mock_context.config = {"plugins": {"arxiv_filter": options}}
        mock_context.principal = PluginPrincipal(kind="scheduled_system", delivery_targets=())
        mock_context.capabilities = PluginCapabilities(
            is_system=True, companion=harness.service("arxiv_filter")
        )

        await arxiv_filter.scheduled_check(mock_context)

        # 至多 5 个标签；整词匹配、词尾多一个 s 也算；超过 24 字的关键词不用
        (paper,) = harness.inbox(f"u{OWNER}")
        assert paper["tags"] == tags

    @pytest.mark.asyncio
    @pytest.mark.parametrize("down", ["all", "partial"])
    async def test_ledgers_that_did_not_answer_get_the_papers_on_a_later_check(
        self, mock_context, tmp_path, monkeypatch, down
    ):
        world               = _papers_world(monkeypatch, tmp_path, mock_context)
        harness             = CompanionHarness(tmp_path, f"u{OWNER}", f"u{ME}")
        failing             = {f"u{OWNER}", f"u{ME}"} if down == "all" else {f"u{ME}"}
        scopes              = (f"u{OWNER}", f"u{ME}")
        mock_context.config = {"plugins": {"arxiv_filter": {"offer_scopes": scopes}}}
        mock_context.principal = PluginPrincipal(kind="scheduled_system", delivery_targets=())
        mock_context.capabilities = PluginCapabilities(
            is_system=True, companion=_flaky_ledger(harness, failing)
        )

        assert await arxiv_filter.scheduled_check(mock_context) == []
        top = ["Pulsar timing", "Accretion burst"]
        assert [_titles(harness, scope) for scope in scopes] == [
            [] if down == "all" else top,
            [],
        ]
        assert arxiv_filter._should_send_today(mock_context.data_dir, _today(mock_context)) is True
        assert list(mock_context.data_dir.glob("claim-*")) == []

        # 账本恢复、进程也重启过：下一次定时检查只用当天落盘的候选补递，不再抓取和筛选
        failing.clear()
        await arxiv_filter.init(None)
        fetched = len(world.requests)
        assert await arxiv_filter.scheduled_check(mock_context) == []
        assert len(world.requests) == fetched
        assert [_titles(harness, scope) for scope in scopes] == [top, top], "收下过的不重复"
        assert arxiv_filter._should_send_today(mock_context.data_dir, _today(mock_context)) is False

    @pytest.mark.asyncio
    async def test_a_delivered_push_leaves_only_the_missing_offers_to_later_checks(
        self, mock_context, tmp_path, monkeypatch
    ):
        world   = _papers_world(monkeypatch, tmp_path, mock_context)
        harness = CompanionHarness(tmp_path, f"g{GROUP}", f"u{OWNER}")
        failing = {f"u{OWNER}"}
        _schedule(mock_context, _flaky_ledger(harness, failing))

        pushed = await arxiv_filter.scheduled_check(mock_context)
        await pushed[0].receipt.record(True)
        top = ["Pulsar timing", "Accretion burst"]
        assert (_titles(harness, f"g{GROUP}"), _titles(harness, f"u{OWNER}")) == (top, [])

        # 列表已经送达：之后的定时检查不再推送，只补递没答复的那本账
        failing.clear()
        fetched = len(world.requests)
        assert await arxiv_filter.scheduled_check(mock_context) == []
        assert len(world.requests) == fetched
        assert (_titles(harness, f"g{GROUP}"), _titles(harness, f"u{OWNER}")) == (top, top)
        assert arxiv_filter._should_send_today(mock_context.data_dir, _today(mock_context)) is False

    @pytest.mark.asyncio
    async def test_pending_offers_wait_while_the_ledger_plugin_is_away(
        self, mock_context, tmp_path, monkeypatch
    ):
        world   = _papers_world(monkeypatch, tmp_path, mock_context)
        harness = CompanionHarness(tmp_path, f"g{GROUP}", f"u{OWNER}")
        failing = {f"u{OWNER}"}
        _schedule(mock_context, _flaky_ledger(harness, failing))
        pushed = await arxiv_filter.scheduled_check(mock_context)
        await pushed[0].receipt.record(True)
        fetched = len(world.requests)

        # 账本插件暂时不在（热重载中、临时停用）：这一轮什么也不做，当天仍然待补
        mock_context.list_plugins = lambda: ["arxiv_filter"]
        assert await arxiv_filter.scheduled_check(mock_context) == []
        assert _titles(harness, f"u{OWNER}") == []
        assert arxiv_filter._should_send_today(mock_context.data_dir, _today(mock_context)) is True
        assert list(mock_context.data_dir.glob("claim-*")) == []

        # 账本插件回来：补递没答复的那本账，列表不再推送
        mock_context.list_plugins = lambda: ["arxiv_filter", "xiaoqing_companion"]
        failing.clear()
        assert await arxiv_filter.scheduled_check(mock_context) == []
        top = ["Pulsar timing", "Accretion burst"]
        assert (_titles(harness, f"g{GROUP}"), _titles(harness, f"u{OWNER}")) == (top, top)
        assert len(world.requests) == fetched
        assert arxiv_filter._should_send_today(mock_context.data_dir, _today(mock_context)) is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("damage", ["removed", "unreadable"])
    async def test_pending_offers_use_the_delivery_snapshot(
        self, mock_context, tmp_path, monkeypatch, damage
    ):
        world   = _papers_world(monkeypatch, tmp_path, mock_context)
        harness = CompanionHarness(tmp_path, f"g{GROUP}", f"u{OWNER}")
        failing = {f"u{OWNER}"}
        _schedule(mock_context, _flaky_ledger(harness, failing))
        pushed = await arxiv_filter.scheduled_check(mock_context)
        await pushed[0].receipt.record(True)
        fetched = len(world.requests)

        # 删除或破坏反馈页面的候选缓存，未收到的用户仍从投递快照补齐。
        failing.clear()
        candidates = mock_context.data_dir / "candidates" / f"{_today(mock_context)}.json"
        if damage == "removed":
            candidates.unlink()
        else:
            candidates.write_text("{broken", encoding="utf-8")
        assert await arxiv_filter.scheduled_check(mock_context) == []
        assert _titles(harness, f"u{OWNER}") == _titles(harness, f"g{GROUP}")
        assert len(_titles(harness, f"u{OWNER}")) == 2
        assert len(world.requests) == fetched
        assert arxiv_filter._should_send_today(mock_context.data_dir, _today(mock_context)) is False

    @pytest.mark.asyncio
    async def test_feedback_reranks_only_its_own_ledger(self, mock_context, tmp_path, monkeypatch):
        _papers_world(monkeypatch, tmp_path, mock_context)
        harness = CompanionHarness(tmp_path, f"g{GROUP}", f"u{ME}")
        event   = {"user_id": ME, "message_type": "private"}

        # 私聊里看过今天的列表，标第 2 篇相关、第 3 篇不相关；agent 代办时原话由 Core 交来
        mock_context.principal = PluginPrincipal(kind="user", user_id=ME, is_private=True)
        await arxiv_filter.handle(
            PluginRequest(command="arxiv", args="", event=event), mock_context
        )
        liked = await arxiv_filter.handle(
            PluginRequest(command="arxiv", args="feedback 2 相关", event=event), mock_context
        )
        mock_context.request_texts = ("第一篇和我做的没关系",)
        await arxiv_filter.handle(
            PluginRequest(command="arxiv", args="反馈 2607.00003v2 不相关", event=event),
            mock_context,
        )
        assert "Magnetar flare" in str(liked) and "相关" in str(liked)

        lines    = (mock_context.data_dir / "feedback" / f"u{ME}.jsonl").read_text("utf-8")
        recorded = [json.loads(line) for line in lines.splitlines()]
        assert [(entry["arxiv_id"], entry["verdict"]) for entry in recorded] == [
            ("2607.00002", "relevant"),
            ("2607.00003", "irrelevant"),
        ]
        assert recorded[0]["words"] == "2 相关"
        assert recorded[1]["words"] == "第一篇和我做的没关系"
        assert recorded[1]["title"] == "Pulsar timing"

        _schedule(mock_context, harness.service("arxiv_filter"))
        await arxiv_filter.scheduled_check(mock_context)

        assert _titles(harness, f"u{ME}") == ["Magnetar flare", "Accretion burst"]
        assert _titles(harness, f"g{GROUP}") == ["Pulsar timing", "Accretion burst"], (
            "私聊里的反馈不改变群里的排序"
        )

    @pytest.mark.asyncio
    async def test_group_feedback_stays_in_the_group_and_bad_input_is_refused(
        self, mock_context, mock_event, tmp_path, monkeypatch
    ):
        _papers_world(monkeypatch, tmp_path, mock_context)
        mock_context.principal = PluginPrincipal(kind="user", user_id=ME, group_id=GROUP)
        assert "没找到" in str(
            await arxiv_filter.handle(
                PluginRequest(command="arxiv", args="feedback 1 相关", event=mock_event),
                mock_context,
            )
        )

        await arxiv_filter.handle(
            PluginRequest(command="arxiv", args="", event=mock_event), mock_context
        )
        for wrong in ("feedback 1", "feedback 1 还行", "feedback"):
            assert "用法" in str(
                await arxiv_filter.handle(
                    PluginRequest(command="arxiv", args=wrong, event=mock_event), mock_context
                )
            )
        assert "没找到" in str(
            await arxiv_filter.handle(
                PluginRequest(command="arxiv", args="feedback 9 相关", event=mock_event),
                mock_context,
            )
        )
        await arxiv_filter.handle(
            PluginRequest(command="arxiv", args="feedback 2 不相关", event=mock_event), mock_context
        )

        assert [path.name for path in (mock_context.data_dir / "feedback").iterdir()] == [
            f"g{GROUP}.jsonl"
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("setup", ["not_declared", "plugin_absent", "ledgers_off"])
    async def test_without_an_open_ledger_the_push_is_unchanged(
        self, mock_context, tmp_path, monkeypatch, setup
    ):
        world     = _papers_world(monkeypatch, tmp_path, mock_context)
        harness   = CompanionHarness(tmp_path)
        companion = {
            "not_declared" : None,
            "plugin_absent": absent_companion("arxiv_filter"),
            "ledgers_off"  : harness.service("arxiv_filter"),
        }[setup]
        _schedule(mock_context, companion)
        if setup == "plugin_absent":
            mock_context.list_plugins = lambda: ["arxiv_filter"]

        result = await arxiv_filter.scheduled_check(mock_context)
        await result[0].receipt.record(True)

        text = str(result)
        assert f"今天是 {_today(mock_context)}，以下是你可能感兴趣的论文" in text
        assert all(title in text for title in TITLES)
        assert not (harness.context.data_dir / "ledgers").exists(), "关着的账本不收也不建文件"

        # 没有账本可递和账本关着都是答复：列表送达后当天处理完，之后的定时检查不再补递、不再抓取
        assert arxiv_filter._should_send_today(mock_context.data_dir, _today(mock_context)) is False
        fetched = len(world.requests)
        assert await arxiv_filter.scheduled_check(mock_context) == []
        assert len(world.requests) == fetched


temp_app_root = _fixture_support.temp_app_root


restore_logging = _fixture_support.restore_logging


logged_lines = _fixture_support.logged_lines


CANARY = "SECRET_CANARY"


SENSITIVE_ERROR = (
    f"用户原话 {CANARY} "
    f"Authorization: Bearer {CANARY} token={CANARY} Cookie: session={CANARY} "
    f'{{"api_key": "{CANARY}"}} '
    f"https://user:password@example.test/api?token={CANARY} "
    rf"C:\Users\user\{CANARY}.txt /home/user/{CANARY}"
)


_FORBIDDEN = (CANARY, "Authorization", "Cookie", "user:password", "C:\\Users\\user", "/home/user")


def _leaking_sync(*_args: object, **_kwargs: object) -> NoReturn:
    raise RuntimeError(SENSITIVE_ERROR)


@pytest.mark.asyncio
async def test_arxiv_public_unexpected_error_never_echoes_internal_details(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    logged_lines: LoggedLines,
    temp_app_root: Path,
) -> None:
    # 数据源日期与模型推理各抛一次带探针的异常，核对回复和两条日志的关联。
    monkeypatch.setattr(arxiv_filter, "_check_arxiv_update_date", _leaking_sync)
    monkeypatch.setattr(
        arxiv_filter, "_cached_model_artifact_fingerprint", AsyncMock(return_value="fixture")
    )
    monkeypatch.setattr(arxiv_filter, "_inference_func", _leaking_sync)
    monkeypatch.setenv("ARXIV_MODEL_PATH", str(tmp_path))
    monkeypatch.setattr(arxiv_filter, "load_plugin_config", lambda: {})
    app = app_with_plugin_commands(temp_app_root, "arxiv_filter", arxiv_filter.handle)
    try:
        response = await app.dispatcher.run_command_text(
            "/arxiv", user_id=1, group_id=None, request_id="arxiv", operation_id="canary"
        )
    finally:
        await app.scheduler.shutdown_async()

    text  = text_segments_text(response)
    reply = public_error_reply(text)
    assert reply["type_name"] == "RuntimeError"
    assert reply["request_id"] == "arxiv.command.canary"
    assert logged_lines.request_ids_of("public_error") == ["arxiv.command.canary"] * 2
    log_text = "\n".join(logged_lines.lines())
    for component in ("arxiv_filter.source_date", "dispatcher.command.arxiv_filter.arxiv"):
        message = logged_lines.line_with(f"component={component}")["message"]
        name, fields = event_fields(message)
        assert name == "public_error"
        assert fields["category"] == "internal"
        assert fields["error"] == "RuntimeError"
        if component == "dispatcher.command.arxiv_filter.arxiv":
            assert fields["error.at"] == reply["location"]
    for forbidden in _FORBIDDEN:
        assert forbidden not in text and forbidden not in log_text
