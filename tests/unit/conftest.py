"""Fixtures for unit tests (mocked API, no live AWS/AWX)."""

import sys
from pathlib import Path

import httpx
import pytest

# Ensure the server package is importable from the repository checkout.
ROOT = Path(__file__).resolve().parents[2]
SERVER_SRC = ROOT / "server" / "src"
if str(SERVER_SRC) not in sys.path:
    sys.path.insert(0, str(SERVER_SRC))


@pytest.fixture
def env_config():
    from awx_mcp_server.domain import EnvironmentConfig

    return EnvironmentConfig(
        name="test-awx",
        base_url="https://awx.example.test",
        verify_ssl=True,
    )


@pytest.fixture
def mock_transport(monkeypatch):
    """Attach a mocked httpx transport to a REST client."""

    def _attach(client, handler):
        transport = httpx.MockTransport(handler)
        client.client = httpx.AsyncClient(
            base_url=client.base_url,
            auth=client.auth,
            headers=client.headers,
            verify=client.config.verify_ssl,
            timeout=30.0,
            transport=transport,
        )
        return client

    return _attach


@pytest.fixture
def make_client(env_config, mock_transport):
    from awx_mcp_server.clients.rest_client import RestAWXClient

    def _make(handler, is_token=True, secret="token", username=None):
        client = RestAWXClient(env_config, username, secret, is_token=is_token)
        return mock_transport(client, handler)

    return _make


@pytest.fixture
def json_response():
    def _response(payload, status=200, headers=None):
        return httpx.Response(status, json=payload, headers=headers or {})

    return _response
