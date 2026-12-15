"""HTTP endpoint tests for unified job support."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from awx_mcp_server.auth import APIKeyManager
from awx_mcp_server.domain import (
    EnvironmentConfig,
    Job,
    JobResourceType,
    JobStatus,
)
from awx_mcp_server.http_server import API_KEYS, create_app
from fastapi.testclient import TestClient


@pytest.fixture
def app_and_client():
    from mcp.server import Server

    API_KEYS.clear()
    key, info = APIKeyManager().generate_key("test", "t1")
    # Store the response-shaped dict expected by verify_api_key.
    API_KEYS[key] = {
        "api_key": key,
        "name": info.name,
        "tenant_id": info.tenant_id,
        "created_at": info.created_at.isoformat(),
        "expires_at": info.expires_at.isoformat() if info.expires_at else None,
    }

    app = create_app(Server("test"))
    return app, TestClient(app), key


def _fake_storage():
    env = EnvironmentConfig(name="t", base_url="https://awx.example.test")
    config_manager = MagicMock()
    config_manager.get_active.return_value = env
    credential_store = MagicMock()
    credential_store.get_credential.return_value = ("admin", "secret")
    return config_manager, credential_store


def _fake_composite(job):
    client = MagicMock()
    client.get_job = AsyncMock(return_value=job)
    client.list_jobs = AsyncMock(return_value=[job])
    client.get_job_stdout = AsyncMock(return_value="out")
    client.get_job_events = AsyncMock(return_value=[])
    return client


def test_http_get_job_auto_resolved(app_and_client):
    _, client, key = app_and_client
    job = Job(
        id=385683,
        name="Repo",
        status=JobStatus.FAILED,
        resource_type=JobResourceType.PROJECT_UPDATE,
    )
    fake = _fake_composite(job)
    # Patch the local import performed inside http_server.get_client.
    cm, cs = _fake_storage()
    with (
        patch("awx_mcp_server.storage.ConfigManager", return_value=cm),
        patch("awx_mcp_server.storage.CredentialStore", return_value=cs),
        patch("awx_mcp_server.clients.CompositeAWXClient", return_value=fake),
    ):
        resp = client.get("/api/v1/jobs/385683", headers={"X-API-Key": key})
    assert resp.status_code == 200
    assert resp.json()["job"]["resource_type"] == "project_update"


def test_http_list_jobs_all_types(app_and_client):
    _, client, key = app_and_client
    job = Job(
        id=1,
        name="p",
        status=JobStatus.SUCCESSFUL,
        resource_type=JobResourceType.PROJECT_UPDATE,
    )
    fake = _fake_composite(job)
    cm, cs = _fake_storage()
    with (
        patch("awx_mcp_server.storage.ConfigManager", return_value=cm),
        patch("awx_mcp_server.storage.CredentialStore", return_value=cs),
        patch("awx_mcp_server.clients.CompositeAWXClient", return_value=fake),
    ):
        resp = client.get(
            "/api/v1/jobs?all_types=true&resource_type=project_update",
            headers={"X-API-Key": key},
        )
    assert resp.status_code == 200
    kwargs = fake.list_jobs.await_args.kwargs
    assert kwargs["all_types"] is True
    assert kwargs["resource_type"] == "project_update"
