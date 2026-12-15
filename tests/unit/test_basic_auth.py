"""Native HTTP Basic authentication tests."""

import base64

import httpx
import pytest


@pytest.mark.asyncio
async def test_basic_auth_uses_http_basic_scheme(make_client):
    captured = {}

    def handler(request):
        captured["authorization"] = request.headers.get("authorization")
        return httpx.Response(200, json={"results": []})

    client = make_client(handler, is_token=False, username="admin", secret="s3cret")
    await client.list_jobs()
    expected = "Basic " + base64.b64encode(b"admin:s3cret").decode()
    assert captured["authorization"] == expected
    await client.client.aclose()


@pytest.mark.asyncio
async def test_token_auth_uses_bearer_scheme(make_client):
    captured = {}

    def handler(request):
        captured["authorization"] = request.headers.get("authorization")
        return httpx.Response(200, json={"results": []})

    client = make_client(handler, is_token=True, secret="mytoken")
    await client.list_jobs()
    assert captured["authorization"] == "Bearer mytoken"
    await client.client.aclose()


def test_env_basic_auth_no_secret_logged(caplog, monkeypatch, tmp_path):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from awx_mcp_server import mcp_server
    from mcp.types import CallToolRequest, CallToolRequestParams

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AWX_BASE_URL", "https://awx.example.test")
    monkeypatch.setenv("AWX_USERNAME", "admin")
    monkeypatch.setenv("AWX_PASSWORD", "fixture-secret-password")
    monkeypatch.setenv("AWX_TOKEN", "ignored-token")
    monkeypatch.setenv("AWX_AUTH_TYPE", "basic")
    client = MagicMock()
    client.list_jobs = AsyncMock(return_value=[])
    factory = MagicMock(return_value=client)
    monkeypatch.setattr(mcp_server, "CompositeAWXClient", factory)
    server = mcp_server.create_mcp_server()
    handler = server.request_handlers[CallToolRequest]
    request = CallToolRequest(
        method="tools/call",
        params=CallToolRequestParams(name="awx_jobs_list", arguments={}),
    )
    with caplog.at_level("INFO"):
        asyncio.run(handler(request))
    assert factory.call_args.args[1:] == ("admin", "fixture-secret-password")
    assert factory.call_args.kwargs == {"is_token": False}
    assert "fixture-secret-password" not in caplog.text
