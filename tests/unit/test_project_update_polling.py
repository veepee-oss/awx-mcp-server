"""Project update polling must return the actual final status."""

import httpx
import pytest
from awx_mcp_server.domain import AWXConnectionError, JobResourceType


@pytest.mark.asyncio
async def test_update_project_wait_returns_final_status(
    make_client, json_response, monkeypatch
):
    calls = []

    async def fake_sleep(_):
        return None

    def handler(request):
        calls.append(request.url.path)
        if request.method == "POST":
            return json_response({"id": 55, "status": "pending", "project": 5})
        if request.url.path == "/api/v2/project_updates/55/":
            if calls.count("/api/v2/project_updates/55/") == 1:
                return json_response({"id": 55, "status": "running", "project": 5})
            return json_response(
                {
                    "id": 55,
                    "status": "failed",
                    "failed": True,
                    "job_explanation": "SCM error",
                }
            )
        return httpx.Response(404, json={"detail": "Not found"})

    monkeypatch.setattr("awx_mcp_server.clients.rest_client.asyncio.sleep", fake_sleep)
    client = make_client(handler)
    result = await client.update_project(5, wait=True)
    assert result["status"] == "failed"
    assert result["id"] == 55
    assert result["failed"] is True
    # Only one POST launch request must be performed.
    assert calls.count("/api/v2/projects/5/update/") == 1
    await client.client.aclose()


@pytest.mark.asyncio
async def test_update_project_no_wait_returns_launch_response(
    make_client, json_response
):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return json_response({"id": 56, "status": "pending"})

    client = make_client(handler)
    result = await client.update_project(5, wait=False)
    assert result["status"] == "pending"
    assert calls == ["/api/v2/projects/5/update/"]
    await client.client.aclose()


@pytest.mark.asyncio
async def test_project_update_auto_resolved_type(make_client, json_response):
    def handler(request):
        assert request.url.path == "/api/v2/unified_jobs/"
        assert request.url.params["id"] == "385685"
        return json_response(
            {
                "count": 1,
                "next": None,
                "previous": None,
                "results": [
                    {
                        "id": 385685,
                        "name": "Example SCM",
                        "type": "project_update",
                        "status": "failed",
                        "url": "/api/v2/project_updates/385685/",
                        "project": 12,
                        "failed": True,
                    },
                ],
            }
        )

    client = make_client(handler)
    job = await client.get_job(385685)
    assert job.resource_type == JobResourceType.PROJECT_UPDATE
    assert job.status.value == "failed"
    await client.client.aclose()


@pytest.mark.asyncio
async def test_poll_timeout_reports_existing_update_id_without_reposting(
    make_client, monkeypatch
):
    calls = []

    def handler(request):
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(202, json={"id": 55, "status": "pending"})
        return httpx.Response(200, json={"id": 55, "status": "running"})

    async def no_sleep(_):
        return None

    monkeypatch.setattr("awx_mcp_server.clients.rest_client.asyncio.sleep", no_sleep)
    async with make_client(handler) as client:
        with pytest.raises(
            AWXConnectionError, match="Polling project update 55 timed out"
        ):
            await client.update_project(5)
    assert calls.count("POST") == 1
    assert calls.count("GET") == 60


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["launch_job", "update_project"])
async def test_rest_write_timeout_is_never_retried(make_client, operation):
    requests = []

    def handler(request):
        requests.append((request.method, request.url.path))
        raise httpx.ReadTimeout("response lost after submission")

    async with make_client(handler) as client:
        with pytest.raises(AWXConnectionError, match="outcome may be unknown"):
            await getattr(client, operation)(5)
    assert len(requests) == 1
    assert requests[0][0] == "POST"


@pytest.mark.asyncio
async def test_ambiguous_cli_launch_does_not_fall_back_to_rest(env_config):
    from unittest.mock import AsyncMock

    from awx_mcp_server.clients import CompositeAWXClient
    from awx_mcp_server.domain import AWXClientError

    async with CompositeAWXClient(
        env_config, None, "fixture-token", is_token=True
    ) as client:
        client.prefer_cli = True
        client.cli_client.launch_job = AsyncMock(
            side_effect=AWXClientError("CLI timed out")
        )
        client.rest_client.launch_job = AsyncMock()
        with pytest.raises(AWXClientError, match="timed out"):
            await client.launch_job(5)
        client.cli_client.launch_job.assert_awaited_once()
        client.rest_client.launch_job.assert_not_awaited()


@pytest.mark.asyncio
async def test_project_sync_selects_rest_once_even_if_cli_is_preferred(env_config):
    from unittest.mock import AsyncMock

    from awx_mcp_server.clients import CompositeAWXClient

    async with CompositeAWXClient(
        env_config, None, "fixture-token", is_token=True
    ) as client:
        client.prefer_cli = True
        client.cli_client.update_project = AsyncMock()
        client.rest_client.update_project = AsyncMock(
            side_effect=AWXConnectionError("timeout")
        )
        with pytest.raises(AWXConnectionError, match="timeout"):
            await client.update_project(5)
        client.rest_client.update_project.assert_awaited_once_with(5, True)
        client.cli_client.update_project.assert_not_awaited()
