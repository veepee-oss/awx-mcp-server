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
