# 验证 SIMBAD 查询的网络预算与异常响应处理。
from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
import requests

from core.shared import bounded_http
from core.shared.bounded_http import (
    ResponseFormatError,
    ResponseLimitError,
    ResponseTransportError,
)
from plugins.astro_tools import main, obj
from tests.helpers.app_test_support import app_with_plugin_commands
from tests.helpers.assertions import logged_events, public_error_reply, text_segments_text

_COLUMN_NAMES = ("ra", "dec", "otype", "V", "sp_type")
_VALID_ROW    = (10.6847083, 41.26875, "Galaxy", 3.44, "SA(s)b")


class _RawBody:
    def __init__(self, chunks: tuple[bytes, ...]) -> None:
        self.chunks       = chunks
        self.stream_calls = 0

    def stream(self, _chunk_size: int, *, decode_content: bool) -> Iterator[bytes]:
        self.stream_calls += 1
        assert decode_content is False
        yield from self.chunks


class _ClockedRawBody(_RawBody):
    def __init__(self, chunks: tuple[bytes, ...], clock: list[float]) -> None:
        super().__init__(chunks)
        self.clock = clock

    def stream(self, _chunk_size: int, *, decode_content: bool) -> Iterator[bytes]:
        self.stream_calls += 1
        assert decode_content is False
        for chunk in self.chunks:
            self.clock[0] += 7.25
            yield chunk


class _Response:
    def __init__(
        self,
        body: bytes,
        *,
        content_type: str          = "application/json; charset=utf-8",
        content_length: int | None = None,
    ) -> None:
        self.status_code = 200
        self.url         = obj.SIMBAD_TAP_SYNC_URL
        self.headers     = {"Content-Type": content_type}
        if content_length is not None:
            self.headers["Content-Length"] = str(content_length)
        self.raw    = _RawBody((body,))
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _table_payload(
    *, names: tuple[str, ...] = _COLUMN_NAMES, rows: tuple[tuple[object, ...], ...] = (_VALID_ROW,)
) -> dict[str, object]:
    return {"metadata": [{"name": name} for name in names], "data": [list(row) for row in rows]}


def _encoded_payload(**kwargs: Any) -> bytes:
    return json.dumps(_table_payload(**kwargs), separators=(",", ":")).encode()


async def test_simbad_tap_post_is_streamed_bounded_and_explicit(monkeypatch):
    response                 = _Response(_encoded_payload())
    captured: dict[str, Any] = {}

    def request(method: str, url: str, **kwargs: Any) -> _Response:
        captured.update({"method": method, "url": url, **kwargs})
        return response

    monkeypatch.setattr(requests, "request", request)

    result = await obj.handle_obj("O'Brien's Star")
    for value in ("10.684708", "41.268750", "Galaxy", "3.44", "SA(s)b"):
        assert value in result
    assert captured["method"] == "POST"
    assert captured["url"] == obj.SIMBAD_TAP_SYNC_URL
    assert captured["stream"] is True
    assert captured["allow_redirects"] is False
    assert captured["timeout"].total == pytest.approx(
        obj.SIMBAD_TRANSPORT_TOTAL_TIMEOUT_SECONDS, abs=0.01
    )
    assert captured["timeout"].total < obj.SIMBAD_TOTAL_TIMEOUT_SECONDS
    assert captured["timeout"].connect_timeout == obj.SIMBAD_CONNECT_TIMEOUT_SECONDS
    assert captured["timeout"].read_timeout == obj.SIMBAD_REQUEST_TIMEOUT_SECONDS
    query = captured["data"].pop("QUERY")
    assert "SELECT TOP 1" in query.upper()
    assert "O''Brien''s Star" in query
    assert captured["data"] == {
        "REQUEST": "doQuery",
        "LANG"   : "ADQL",
        "FORMAT" : "json",
        "MAXREC" : "1",
    }
    assert captured["headers"]["Accept"] == "application/json"
    assert captured["headers"]["Accept-Encoding"] == "gzip, deflate"
    assert response.raw.stream_calls == 1
    assert response.closed is True


async def test_simbad_uses_the_mirror_while_the_main_site_is_down(monkeypatch):
    urls: list[str] = []

    def request(_method: str, url: str, **_kwargs: Any) -> _Response:
        urls.append(url)
        response = _Response(_encoded_payload())
        if len(urls) == 1:
            response.status_code = 404
        return response

    monkeypatch.setattr(requests, "request", request)
    assert "10.684708" in await obj.handle_obj("M31")
    assert urls == [obj.SIMBAD_TAP_SYNC_URL, obj.SIMBAD_MIRROR_TAP_SYNC_URL]


async def test_simbad_slow_drip_hits_transport_total_deadline(monkeypatch):
    clock        = [0.0]
    response     = _Response(b"")
    response.raw = _ClockedRawBody((b"{", b"}"), clock)
    monkeypatch.setattr(requests, "request", lambda *_args, **_kwargs: response)
    monkeypatch.setattr(bounded_http, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    with pytest.raises(ResponseTransportError, match="total timeout"):
        await obj.handle_obj("M31")

    assert clock[0] == 14.5
    assert response.closed is True


@pytest.mark.parametrize("case", ["wire-overflow", "mime", "depth"])
async def test_simbad_bounds_untrusted_responses(monkeypatch, case):
    if case == "wire-overflow":
        response = _Response(b"{" + b"x" * (128 * 1024), content_length=2)
    elif case == "mime":
        response = _Response(b"SIMBAD_MIME_BODY_CANARY", content_type="text/html")
    else:
        response = _Response(b"[" * 9 + b"0" + b"]" * 9)
    monkeypatch.setattr(requests, "request", lambda *_args, **_kwargs: response)
    with pytest.raises(ResponseFormatError if case == "mime" else ResponseLimitError):
        await obj.handle_obj("M31")
    assert response.raw.stream_calls == (0 if case == "mime" else 1)
    assert response.closed


@pytest.mark.parametrize(
    "payload",
    [
        {},
        _table_payload(names=("ra", "dec", "otype", "V")),
        _table_payload(names=("ra", "RA", "otype", "V", "sp_type")),
        _table_payload(rows=((10.0, 20.0, "Star", 1.0),)),
        _table_payload(rows=(_VALID_ROW, _VALID_ROW)),
        _table_payload(names=("ra", "dec", "bad-name", "V", "sp_type")),
        *[
            _table_payload(rows=(row,))
            for row in (
                (360.0, 20.0, "Star", 1.0, "G2V"),
                (10.0, -91.0, "Star", 1.0, "G2V"),
                (True, 20.0, "Star", 1.0, "G2V"),
                (10.0, 20.0, "Star", "bright", "G2V"),
                (10.0, 20.0, "x" * 129, 1.0, "G2V"),
                (10.0, 20.0, "Star", 1.0, "x" * 129),
            )
        ],
    ],
)
async def test_simbad_rejects_invalid_tables_and_values(monkeypatch, payload):
    response = _Response(json.dumps(payload).encode())
    monkeypatch.setattr(requests, "request", lambda *_args, **_kwargs: response)
    with pytest.raises(ResponseFormatError):
        await obj.handle_obj("M31")
    assert response.closed


async def test_simbad_invalid_names_skip_transport(monkeypatch):
    monkeypatch.setattr(
        requests, "request", lambda *args, **kwargs: pytest.fail("unexpected HTTP request")
    )
    assert "天体名称" in await obj.handle_obj(" ")
    with pytest.raises(ValueError):
        await obj.handle_obj("M31\nDROP TABLE basic")


async def test_simbad_transport_error_is_public_and_does_not_log_raw_details(
    temp_app_root, monkeypatch, caplog
):
    raw_endpoint = "https://private.example.invalid/secret-path"
    raw_secret   = "SIMBAD_RAW_ERROR_SECRET"

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise requests.ConnectTimeout(f"request to {raw_endpoint} api_key={raw_secret}")

    secrets_path = temp_app_root / "config" / "secrets.json"
    secrets_path.write_text(
        json.dumps({"plugins": {"astro_tools": {"api_key": raw_secret}}}), encoding="utf-8"
    )
    app = app_with_plugin_commands(temp_app_root, "astro_tools", main.handle)
    try:
        monkeypatch.setattr(requests, "request", fail)
        with caplog.at_level(logging.DEBUG):
            segments = await app.dispatcher.run_command_text(
                "/astro obj M31", user_id=42, group_id=None, request_id="simbad-request"
            )
        result = text_segments_text(segments)
    finally:
        await app.scheduler.shutdown_async()

    # 连接超时：回复说是超时，类型是 requests 的 ConnectTimeout。
    assert public_error_reply(result)["type_name"] == "ConnectTimeout"
    assert raw_endpoint not in result
    assert raw_secret not in result
    assert [event.fields["category"] for event in logged_events(caplog, "public_error")] == [
        "timeout"
    ]
    log_text = "\n".join(record.getMessage() for record in caplog.records)
    assert raw_endpoint not in log_text
    assert raw_secret not in log_text


async def test_simbad_total_deadline_returns_before_worker_finishes(monkeypatch):
    # 先载入坐标库，单独测量后台查询超时。
    from astropy import units as _units  # noqa: F401
    from astropy.coordinates import SkyCoord as _SkyCoord  # noqa: F401

    release_query  = threading.Event()
    query_finished = threading.Event()

    def slow_request(*_args, **_kwargs):
        release_query.wait(timeout=10)
        query_finished.set()
        raise RuntimeError("SIMBAD request abandoned")

    monkeypatch.setattr(obj, "requests_request_bounded", slow_request)
    monkeypatch.setattr(obj, "SIMBAD_TOTAL_TIMEOUT_SECONDS", 0.3)
    try:
        result = await obj.handle_obj("M31")
        assert "超时" in result
        assert not query_finished.is_set()
    finally:
        release_query.set()

    assert query_finished.wait(timeout=10)
