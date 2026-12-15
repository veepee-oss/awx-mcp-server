"""Native Basic auth gate for the /mcp endpoint (replaces nginx sidecar)."""

import base64
from unittest.mock import patch

import pytest
from awx_mcp_server.http_server import create_app
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    from mcp.server import Server

    monkeypatch.setenv("MCP_BASIC_USERNAME", "mcpuser")
    monkeypatch.setenv("MCP_BASIC_PASSWORD", "mcppass")
    monkeypatch.delenv("MCP_BASIC_AUTH", raising=False)
    app = create_app(Server("test"))
    return TestClient(app)


def _auth(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def test_mcp_requires_basic_auth_when_configured(client):
    with patch(
        "awx_mcp_server.http_server.process_mcp_message", return_value={"ok": True}
    ):
        resp = client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}
        )
    assert resp.status_code == 401


def test_mcp_rejects_wrong_password(client):
    with patch(
        "awx_mcp_server.http_server.process_mcp_message", return_value={"ok": True}
    ):
        resp = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            headers={"Authorization": _auth("mcpuser", "wrong")},
        )
    assert resp.status_code == 401


def test_mcp_accepts_valid_basic_auth(client):
    with patch(
        "awx_mcp_server.http_server.process_mcp_message", return_value={"ok": True}
    ):
        resp = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            headers={"Authorization": _auth("mcpuser", "mcppass")},
        )
    assert resp.status_code == 200


def test_mcp_basic_auth_disabled_when_not_configured(monkeypatch):
    from mcp.server import Server

    monkeypatch.delenv("MCP_BASIC_USERNAME", raising=False)
    monkeypatch.delenv("MCP_BASIC_PASSWORD", raising=False)
    monkeypatch.delenv("MCP_BASIC_AUTH", raising=False)
    app = create_app(Server("test"))
    with patch(
        "awx_mcp_server.http_server.process_mcp_message", return_value={"ok": True}
    ):
        resp = TestClient(app).post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}
        )
    assert resp.status_code == 200


@pytest.mark.parametrize(
    "config", ["missing-password", "blank-password", "invalid-json", "invalid-user-map"]
)
def test_misconfigured_basic_auth_never_allows_anonymous_access(monkeypatch, config):
    from mcp.server import Server

    for name in ("MCP_BASIC_USERNAME", "MCP_BASIC_PASSWORD", "MCP_BASIC_AUTH"):
        monkeypatch.delenv(name, raising=False)
    if config in {"missing-password", "blank-password"}:
        monkeypatch.setenv("MCP_BASIC_USERNAME", "user")
        if config == "blank-password":
            monkeypatch.setenv("MCP_BASIC_PASSWORD", " ")
    else:
        monkeypatch.setenv(
            "MCP_BASIC_AUTH", "{" if config == "invalid-json" else '{"user": 123}'
        )
    client = TestClient(create_app(Server("test")))
    response = client.post("/mcp", json={"method": "initialize"})
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"].startswith("Basic ")
    assert client.get("/health").status_code == 200


def test_sse_requires_same_basic_auth(client):
    assert client.get("/mcp/sse").status_code == 401


def test_unicode_basic_auth_and_strict_base64(client, monkeypatch):
    monkeypatch.setenv("MCP_BASIC_PASSWORD", "sésame")
    with patch(
        "awx_mcp_server.http_server.process_mcp_message", return_value={"ok": True}
    ):
        good = _auth("mcpuser", "sésame")
        assert (
            client.post("/mcp", json={}, headers={"Authorization": good}).status_code
            == 200
        )
        assert (
            client.post(
                "/mcp", json={}, headers={"Authorization": good + "!"}
            ).status_code
            == 401
        )


@pytest.mark.asyncio
async def test_concurrent_http_requests_do_not_replace_process_credentials(monkeypatch):
    import asyncio
    import os

    import httpx
    from awx_mcp_server.auth import request_awx_context
    from mcp.server import Server

    for name in ("MCP_BASIC_USERNAME", "MCP_BASIC_PASSWORD", "MCP_BASIC_AUTH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWX_TOKEN", "server-only")
    entered = asyncio.Event()
    release = asyncio.Event()

    async def process(server, message, tenant):
        if message["id"] == 1:
            entered.set()
            await release.wait()
        else:
            await entered.wait()
            release.set()
        context = request_awx_context.get()
        assert context is not None
        assert os.environ["AWX_TOKEN"] == "server-only"
        return {"isolated": context[1]["AWX_TOKEN"] == f"fixture-{message['id']}"}

    app = create_app(Server("test"))
    with patch("awx_mcp_server.http_server.process_mcp_message", side_effect=process):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            responses = await asyncio.wait_for(
                asyncio.gather(
                    *(
                        client.post(
                            "/mcp",
                            json={"id": i},
                            headers={"X-AWX-Token": f"fixture-{i}"},
                        )
                        for i in (1, 2)
                    )
                ),
                timeout=5,
            )
    assert all(response.json() == {"isolated": True} for response in responses)
    assert request_awx_context.get() is None
