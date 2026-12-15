"""Project update polling must return the actual final status."""

import httpx
import pytest
from awx_mcp_server.domain import JobResourceType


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
        if request.url.path == "/api/v2/unified_jobs/385685/":
            return json_response(
                {"id": 385685, "type": "project_update", "status": "failed"}
            )
        if request.url.path == "/api/v2/project_updates/385685/":
            return json_response(
                {
                    "id": 385685,
                    "name": "Repo",
                    "type": "project_update",
                    "status": "failed",
                    "failed": True,
                    "job_explanation": "Could not update project",
                }
            )
        return httpx.Response(404, json={"detail": "Not found"})

    client = make_client(handler)
    job = await client.get_job(385685)
    assert job.resource_type == JobResourceType.PROJECT_UPDATE
    assert job.status.value == "failed"
    await client.client.aclose()
