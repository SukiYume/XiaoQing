"""
astro_tools 插件单元测试
"""

import threading
from types import SimpleNamespace

import pytest

from core.message import PluginRequest
from core.public_errors import PUBLIC_ERROR_PREFIX
from plugins.astro_tools import const as astro_const
from plugins.astro_tools import convert as astro_convert
from plugins.astro_tools import coord as astro_coord
from plugins.astro_tools import formula, redshift
from plugins.astro_tools import formula as astro_formula
from plugins.astro_tools import main as astro_tools
from plugins.astro_tools import obj as astro_obj
from plugins.astro_tools import redshift as astro_redshift
from plugins.astro_tools import time as astro_time
from tests.helpers.http import bounded_json_response


@pytest.fixture
def simbad_requests(monkeypatch):
    """替换 SIMBAD 的同步 HTTP 出口：记录请求并返回“无匹配天体”的空表，同时记录发起线程。"""

    requests: list[dict] = []

    def fake_request(method, url, **kwargs):
        requests.append({"method": method, "url": url, "thread": threading.get_ident(), **kwargs})
        return bounded_json_response(
            {
                "metadata": [{"name": name} for name in ("ra", "dec", "otype", "V", "sp_type")],
                "data"    : [],
            },
            url=url,
        )

    monkeypatch.setattr(astro_obj, "requests_request_bounded", fake_request)
    return requests


@pytest.fixture
def mock_context():
    """模拟插件上下文"""

    return SimpleNamespace()


class TestAstroToolsHelp:
    """测试帮助功能"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("args", ["", "help", "帮助"])
    async def test_help_command(self, mock_context, args):
        result = await astro_tools.handle(
            PluginRequest(command="astro", args=args, event={}), mock_context
        )
        assert "/astro time" in result[0]["data"]["text"]
        assert "/astro convert" in result[0]["data"]["text"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("topic", "keyword"),
        [
            ("time", "时间"),
            ("coord", "坐标"),
            ("convert", "转换"),
            ("redshift", "红移"),
            ("formula", "公式"),
        ],
    )
    async def test_topic_help(self, mock_context, topic, keyword):
        """每个子命令的 help 都返回该主题的帮助"""
        result = await astro_tools.handle(
            PluginRequest(command="astro", args=f"{topic} help", event={}), mock_context
        )
        assert result is not None
        result_str = str(result)
        assert topic in result_str.lower() or keyword in result_str

    @pytest.mark.asyncio
    @pytest.mark.parametrize("alias", ["help", "HELP", "帮助"])
    async def test_help_with_extra_text_is_not_an_exact_help_request(self, mock_context, alias):
        result = await astro_tools.handle(
            PluginRequest(command="astro", args=f"{alias} extra", event={}), mock_context
        )

        assert f"未知命令: {alias.casefold()}" in str(result)


class TestAstroToolsTime:
    """测试时间转换功能"""

    @pytest.mark.asyncio
    async def test_time_now(self, mock_context):
        """测试获取当前时间"""
        result = await astro_tools.handle(
            PluginRequest(command="astro", args="time now", event={}), mock_context
        )
        assert "当前天文时间" in result[0]["data"]["text"]

    def test_time_numeric_unix_timestamp(self):
        result = astro_time.handle_time("1706616000")
        assert "Unix 1706616000.0" in result or "Unix 1706616000" in result
        assert "UTC" in result

    def test_time_explicit_unix_supports_early_timestamp(self):
        result = astro_time.handle_time("unix 0")

        assert "Unix 0.0" in result
        assert "1970-01-01" in result

    @pytest.mark.parametrize("subcommand", ["jd nan", "mjd inf", "unix -inf"])
    def test_time_rejects_non_finite_explicit_values(self, subcommand):
        result = astro_time.handle_time(subcommand)

        assert result.startswith("无效")


class TestAstroToolsCoord:
    """测试坐标转换功能"""

    @pytest.mark.asyncio
    async def test_negative_sexagesimal_declination_reaches_coord_handler(
        self,
        mock_context,
    ):
        result = await astro_tools.handle(
            PluginRequest(command="astro", args="coord 12:34:56 -12:34:56", event={}), mock_context
        )

        text = str(result)
        assert "输入: 12:34:56 -12:34:56" in text
        assert "Dec: -12:34:56.0 (-12.582222°)" in text

    @pytest.mark.parametrize(
        "args",
        ["galactic nan 0", "ecliptic 0 inf", "12 nan", "galactic 1 2 extra"],
    )
    def test_coord_rejects_non_finite_or_extra_values(self, args):
        result = astro_coord.handle_coord(args)

        assert "无效" in result or "格式" in result or "请提供" in result


class TestAstroToolsConvert:
    """测试单位转换功能"""

    @pytest.mark.parametrize(
        "args",
        [
            "1 Jy mJy",
            "1 Jy uJy",
            "1 Jy μJy",
            "1 Jy µJy",
            "1 pc ly",
            "1 cm km",
            "1 Hz THz",
            "1 K mK",
            "1 eV J",
            "1 erg J",
            "1 Msun kg",
            "1 km/s m/s",
            "1 erg/s J/s",
        ],
    )
    def test_convert_executes_real_supported_units(self, args):
        result = astro_convert.handle_convert(args)

        assert result.startswith("📐 单位转换")
        assert PUBLIC_ERROR_PREFIX not in result

    @pytest.mark.parametrize("value", ["nan", "inf", "-inf", "1e9999"])
    def test_convert_rejects_non_finite_values(self, value):
        result = astro_convert.handle_convert(f"{value} pc ly")

        assert result == "❌ 数值必须是有限数字"

    def test_convert_rejects_ignored_trailing_arguments(self):
        result = astro_convert.handle_convert("1 pc ly ignored")

        assert result.startswith("❌ 格式:")


class TestAstroToolsRedshift:
    """测试红移计算功能"""

    def test_nearby_distance_remains_readable_in_mpc(self):
        result = astro_redshift.handle_redshift("0.001")

        assert "光度距离:" in result
        assert "Mpc" in result
        assert "Gpc" not in result


class TestAstroToolsFormula:
    """测试公式计算功能"""

    def test_formula_list_alias_returns_real_catalog(self):
        result = astro_formula.handle_formula("list")

        assert "schwarzschild" in result
        assert "未找到公式" not in result

    def test_formula_rejects_non_finite_derived_result(self):
        result = astro_formula.handle_formula("calc schwarzschild 1e308")

        assert result == "质量超出可计算范围"


class TestAstroToolsConst:
    def test_lightyear_constant_carries_its_astronomical_unit(self):
        result = astro_const.handle_const("ly")
        assert "1.000000e+00" in result and "lyr" in result

    def test_constant_alias_resolves_to_single_canonical_value(self):
        canonical = astro_const.handle_const("c")
        alias     = astro_const.handle_const("speed")

        assert alias == canonical

    def test_help_lists_every_alias_and_each_unknown_name_lists_the_same_names(self):
        help_text = astro_const.handle_const("")
        unknown   = astro_const.handle_const("no-such-constant")

        help_names = {
            name
            for line in help_text.splitlines()
            if " - " in line
            for name in line.split(" - ", 1)[0].split(", ")
        }
        listed_names = set(unknown.split("可用常数: ", 1)[1].split(", "))
        assert help_names == listed_names


class TestAstroToolsErrorHandling:
    """测试错误处理"""

    @pytest.mark.asyncio
    async def test_convert_without_units_shows_usage(self, mock_context):
        """测试异常处理"""
        # 尝试使用格式错误的参数
        result = await astro_tools.handle(
            PluginRequest(command="astro", args="convert", event={}), mock_context
        )
        assert "/astro convert" in result[0]["data"]["text"]

    @pytest.mark.asyncio
    async def test_obj_query_blocking_request_runs_off_the_event_loop(self, simbad_requests):
        result = await astro_obj.handle_obj("Crab Pulsar")

        assert len(simbad_requests) == 1
        assert simbad_requests[0]["thread"] != threading.get_ident()
        assert "未找到天体" in result or "查询失败" not in result

    @pytest.mark.asyncio
    async def test_obj_rejects_oversized_name_before_network(self, simbad_requests):
        result = await astro_obj.handle_obj("x" * (astro_obj.SIMBAD_MAX_OBJECT_NAME_CHARS + 1))

        assert "天体名称过长" in result
        assert simbad_requests == []

    @pytest.mark.asyncio
    async def test_builtin_sun_needs_neither_astropy_nor_network(
        self,
        simbad_requests,
    ):
        result = await astro_obj.handle_obj("sun")

        assert result.startswith("☀️ 太阳")
        assert "1.988e+30 kg" in result
        assert simbad_requests == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "name",
        [
            "sun",
            "moon",
            "earth",
            "mercury",
            "venus",
            "mars",
            "jupiter",
            "saturn",
            "uranus",
            "neptune",
            "help",
        ],
    )
    async def test_obj_exact_subcommands_reject_extra_args_before_network(
        self, name, simbad_requests
    ):
        result = await astro_obj.handle_obj(f"{name} extra")

        assert "不接受额外参数" in result
        assert f"/astro obj {name}" in result
        assert simbad_requests == []

    def test_simbad_text_fields_are_whitespace_normalized(self):
        payload = {
            "metadata": [
                {"name": "ra"},
                {"name": "dec"},
                {"name": "otype"},
                {"name": "V"},
                {"name": "sp_type"},
            ],
            "data": [[10.0, 20.0, "  Galaxy\n type ", 1.0, "  G2V\t"]],
        }

        row = astro_obj._validate_simbad_payload(payload)

        assert row is not None
        assert row.otype == "Galaxy type"
        assert row.sp_type == "G2V"

    def test_simbad_v_magnitude_is_optional(self):
        payload = {
            "metadata": [
                {"name": "ra"},
                {"name": "dec"},
                {"name": "otype"},
                {"name": "V"},
                {"name": "sp_type"},
            ],
            "data": [[10.0, 20.0, "Galaxy", None, None]],
        }

        row = astro_obj._validate_simbad_payload(payload)

        assert row is not None
        assert row.v_magnitude is None
        assert "V星等" not in astro_obj._render_simbad_result("M31", row)


@pytest.mark.parametrize(
    "source,target,expected",
    [
        ("MJy", "Jy", "1e+06"),
        ("MK", "K", "1e+06"),
        ("mpc", "pc", "0.001"),
        ("Jy", "MJy", "1.000000e-06"),
    ],
)
def test_astro_units_preserve_case(source, target, expected):
    from plugins.astro_tools.convert import handle_convert

    output = handle_convert(f"1 {source} {target}")
    assert f"= {expected} {target}" in output


def test_luminosity_uses_complete_empirical_coefficients():

    assert "5.000e+04" in astro_formula.handle_formula("calc luminosity 20")
    assert "5.357e+04" in astro_formula.handle_formula("calc luminosity 19.99")


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "-inf", "1e9999"])
@pytest.mark.parametrize("calculation", ["schwarzschild", "luminosity", "lifetime"])
def test_mass_calculations_reject_non_positive_or_non_finite_values(
    calculation: str,
    value: str,
):
    result = formula.handle_formula(f"calc {calculation} {value}")

    assert result == "质量必须是有限的正数"


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "1e9999"])
def test_redshift_rejects_every_non_finite_value(value: str):
    result = redshift.handle_redshift(value)

    assert result == "红移值必须是有限数字"
