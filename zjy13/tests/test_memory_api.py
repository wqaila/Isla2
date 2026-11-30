"""记忆管理 HTTP API 的回归锁。

真实服务端用 ``start_memory_api`` 起在 8766；这里用临时端口（port=0）
起同一个实现，用 ``http.client`` 打真实 HTTP —— 不 mock，避免"路由写对但
query 解析错"这类只有真请求才暴露的问题。
"""

from __future__ import annotations

import http.client
import json
from pathlib import Path

import pytest

from server.dialogue.memory_store import MemoryCandidate, MemoryStore
from server.memory_api import start_memory_api


@pytest.fixture()
def store(tmp_path: Path) -> MemoryStore:
    s = MemoryStore(tmp_path / "m.db")
    s.add("dev", MemoryCandidate("preference", "用户喜欢猫", "preference:猫"))
    s.add("dev", MemoryCandidate("relationship", "用户是程序员", "relationship:identity"))
    s.record_usage(
        device_key="dev", turn_id="t1", model="fake",
        usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    )
    return s


@pytest.fixture()
def api(store: MemoryStore):
    httpd = start_memory_api(store, "127.0.0.1", 0, default_device="dev")
    port = httpd.server_address[1]
    try:
        yield port
    finally:
        httpd.shutdown()
        httpd.server_close()


def _request(port: int, method: str, path: str):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        raw = resp.read()
        headers = dict(resp.getheaders())
        body = json.loads(raw) if raw else {}
        return resp.status, headers, body
    finally:
        conn.close()


def test_health(api: int) -> None:
    status, _, body = _request(api, "GET", "/health")
    assert status == 200 and body["ok"] is True


def test_list_memories(api: int) -> None:
    status, headers, body = _request(api, "GET", "/api/memories")
    assert status == 200
    assert body["device"] == "dev"
    assert body["count"] == 2
    assert headers.get("Access-Control-Allow-Origin") == "*"


def test_filter_by_layer(api: int) -> None:
    status, _, body = _request(api, "GET", "/api/memories?layer=preference")
    assert status == 200 and body["count"] == 1
    assert body["memories"][0]["content"] == "用户喜欢猫"


def test_invalid_layer_returns_400(api: int) -> None:
    status, _, body = _request(api, "GET", "/api/memories?layer=nope")
    assert status == 400 and "layer" in body["error"]


def test_search(api: int) -> None:
    status, _, body = _request(api, "GET", "/api/memories?query=%E7%8C%AB")
    assert status == 200
    assert body["count"] == 1
    assert "猫" in body["memories"][0]["content"]


def test_stats(api: int) -> None:
    status, _, body = _request(api, "GET", "/api/memories/stats")
    assert status == 200
    assert body["active"] == 2
    assert body["by_layer"]["preference"] == 1


def test_usage(api: int) -> None:
    status, _, body = _request(api, "GET", "/api/memories/usage?days=2")
    assert status == 200
    assert body["totals"]["total_tokens"] == 15


def test_export_includes_deleted(api: int) -> None:
    status, _, body = _request(api, "GET", "/api/memories/export")
    assert status == 200
    assert body["count"] == 2
    assert body["memories"][0]["device_key"] == "dev"


def test_delete_soft(api: int, store: MemoryStore) -> None:
    records = store.list("dev")
    target = records[0].id
    status, _, body = _request(api, "DELETE", f"/api/memories/{target}")
    assert status == 200 and body["deleted"] is True
    assert all(r.id != target for r in store.list("dev"))
    # 再删一次 → 404
    status, _, _ = _request(api, "DELETE", f"/api/memories/{target}")
    assert status == 404


def test_delete_bad_id(api: int) -> None:
    status, _, _ = _request(api, "DELETE", "/api/memories/abc")
    assert status == 400


def test_unknown_path_404(api: int) -> None:
    status, _, _ = _request(api, "GET", "/api/whatever")
    assert status == 404


def test_token_guard(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m2.db")
    store.add("dev", MemoryCandidate("preference", "用户喜欢猫", "preference:猫"))
    httpd = start_memory_api(store, "127.0.0.1", 0, token="secret", default_device="dev")
    port = httpd.server_address[1]
    try:
        status, _, _ = _request(port, "GET", "/api/memories")
        assert status == 401
    finally:
        httpd.shutdown()
        httpd.server_close()

    # 带 token 的 query 放行
    httpd = start_memory_api(store, "127.0.0.1", 0, token="secret", default_device="dev")
    port = httpd.server_address[1]
    try:
        status, _, body = _request(port, "GET", "/api/memories?token=secret")
        assert status == 200 and body["count"] == 1
    finally:
        httpd.shutdown()
        httpd.server_close()
