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


def test_env_basic_auth_no_secret_logged(caplog, monkeypatch):
    from awx_mcp_server.mcp_server import create_mcp_server

    monkeypatch.setenv("AWX_BASE_URL", "https://awx.example.test")
    monkeypatch.setenv("AWX_USERNAME", "admin")
    monkeypatch.setenv("AWX_PASSWORD", "super-secret-password")
    monkeypatch.delenv("AWX_TOKEN", raising=False)
    monkeypatch.setenv("AWX_AUTH_TYPE", "basic")

    server = create_mcp_server()
    with caplog.at_level("INFO"):
        handler = server.request_handlers[
            __import__("mcp.types", fromlist=["CallToolRequest"]).CallToolRequest
        ]
        import asyncio

        from mcp.types import CallToolRequest, CallToolRequestParams

        asyncio.run(
            handler(
                CallToolRequest(
                    method="tools/call",
                    params=CallToolRequestParams(name="awx_jobs_list", arguments={}),
                )
            )
        )
    assert "super-secret-password" not in caplog.text
