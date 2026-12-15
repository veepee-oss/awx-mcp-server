"""Mocked REST API tests for unified job support."""

import httpx
import pytest
from awx_mcp_server.domain import (
    AWXAuthenticationError,
    AWXClientError,
    AWXConnectionError,
    AWXPermissionError,
    JobNotFoundError,
    JobResourceType,
    JobStatus,
)


def _project_update_payload(update_id=385683, status="successful"):
    return {
        "id": update_id,
        "name": "My Project",
        "status": status,
        "type": "project_update",
        "project": 12,
        "playbook": None,
        "failed": status != "successful",
        "job_explanation": "",
        "elapsed": 3.2,
    }


def _workflow_job_payload(job_id=77, status="failed"):
    return {
        "id": job_id,
        "name": "Deploy workflow",
        "status": status,
        "type": "workflow_job",
        "failed": True,
        "job_explanation": "One or more nodes failed",
        "elapsed": 12.0,
    }


def _ad_hoc_payload(command_id=500):
    return {
        "id": command_id,
        "name": "ping",
        "status": "successful",
        "type": "ad_hoc_command",
        "module_name": "ping",
        "module_args": "data=42",
    }


def _job_payload(job_id=100):
    return {
        "id": job_id,
        "name": "Deploy #100",
        "status": "successful",
        "type": "job",
        "job_template": 1,
        "inventory": 5,
        "project": 3,
        "playbook": "deploy.yml",
        "failed": False,
    }


@pytest.mark.asyncio
async def test_auto_resolve_project_update(make_client, json_response):
    requested = []

    def handler(request):
        requested.append(str(request.url))
        if request.url.path == "/api/v2/unified_jobs/385683/":
            return json_response(_project_update_payload())
        if request.url.path == "/api/v2/project_updates/385683/":
            return json_response(_project_update_payload())
        return httpx.Response(404, json={"detail": "Not found"})

    client = make_client(handler)
    job = await client.get_job(385683)
    assert job.id == 385683
    assert job.resource_type == JobResourceType.PROJECT_UPDATE
    assert job.status == JobStatus.SUCCESSFUL
    # Unified resolver called first, then the explicit endpoint.
    assert any("/api/v2/unified_jobs/385683/" in url for url in requested)
    assert any("/api/v2/project_updates/385683/" in url for url in requested)
    assert not any("/api/v2/jobs/385683/" in url for url in requested)
    await client.client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "resource_type,payload,expected_type",
    [
        (JobResourceType.JOB, _job_payload(), JobResourceType.JOB),
        (
            JobResourceType.PROJECT_UPDATE,
            _project_update_payload(),
            JobResourceType.PROJECT_UPDATE,
        ),
        (
            JobResourceType.WORKFLOW_JOB,
            _workflow_job_payload(),
            JobResourceType.WORKFLOW_JOB,
        ),
        (
            JobResourceType.AD_HOC_COMMAND,
            _ad_hoc_payload(),
            JobResourceType.AD_HOC_COMMAND,
        ),
        (
            JobResourceType.INVENTORY_UPDATE,
            {
                "id": 7,
                "name": "My Inventory",
                "status": "successful",
                "type": "inventory_update",
                "inventory_source": 4,
            },
            JobResourceType.INVENTORY_UPDATE,
        ),
        (
            JobResourceType.SYSTEM_JOB,
            {
                "id": 9,
                "name": "System job",
                "status": "failed",
                "type": "system_job",
                "system_job_template": 2,
                "failed": True,
            },
            JobResourceType.SYSTEM_JOB,
        ),
    ],
)
async def test_get_job_by_explicit_resource_type(
    make_client, json_response, resource_type, payload, expected_type
):
    def handler(request):
        if request.url.path == f"/api/v2/unified_jobs/{payload['id']}/":
            return json_response({**payload, "type": resource_type.value})
        if request.url.path.endswith(f"/{payload['id']}/"):
            return json_response({**payload, "type": resource_type.value})
        return httpx.Response(404, json={"detail": "Not found"})

    client = make_client(handler)
    job = await client.get_job(payload["id"], resource_type=resource_type)
    assert job.resource_type == expected_type
    assert job.id == payload["id"]
    await client.client.aclose()


@pytest.mark.asyncio
async def test_auto_resolve_falls_back_to_regular_jobs_on_unified_404(
    make_client, json_response
):
    def handler(request):
        if request.url.path == "/api/v2/unified_jobs/100/":
            return httpx.Response(404, json={"detail": "Not found"})
        if request.url.path == "/api/v2/jobs/100/":
            return json_response(_job_payload())
        return httpx.Response(404, json={"detail": "Not found"})

    client = make_client(handler)
    job = await client.get_job(100)
    assert job.resource_type == JobResourceType.JOB
    await client.client.aclose()


@pytest.mark.asyncio
async def test_auto_resolve_permission_denied_is_not_missing_resource(make_client):
    def handler(request):
        if request.url.path == "/api/v2/unified_jobs/100/":
            return httpx.Response(403, json={"detail": "Permission denied"})
        return httpx.Response(404, json={"detail": "Not found"})

    client = make_client(handler)
    with pytest.raises(AWXPermissionError):
        await client.get_job(100)
    await client.client.aclose()


@pytest.mark.asyncio
async def test_auto_resolve_authentication_failure_is_not_missing_resource(make_client):
    def handler(request):
        if request.url.path == "/api/v2/unified_jobs/100/":
            return httpx.Response(401, json={"detail": "Authentication failed"})
        return httpx.Response(404, json={"detail": "Not found"})

    client = make_client(handler)
    with pytest.raises(AWXAuthenticationError):
        await client.get_job(100)
    await client.client.aclose()


@pytest.mark.asyncio
async def test_missing_job_raises_not_found(make_client):
    def handler(request):
        return httpx.Response(404, json={"detail": "Not found"})

    client = make_client(handler)
    with pytest.raises(JobNotFoundError):
        await client.get_job(999)
    await client.client.aclose()


@pytest.mark.asyncio
async def test_list_jobs_default_uses_regular_endpoint_and_query(
    make_client, json_response
):
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        return json_response({"results": [_job_payload(1), _job_payload(2)]})

    client = make_client(handler)
    jobs = await client.list_jobs(status="failed", page=2, page_size=5)
    assert len(jobs) == 2
    assert seen["path"] == "/api/v2/jobs/"
    assert seen["params"]["status"] == "failed"
    assert seen["params"]["page"] == "2"
    assert seen["params"]["page_size"] == "5"
    assert jobs[0].resource_type == JobResourceType.JOB
    await client.client.aclose()


@pytest.mark.asyncio
async def test_list_jobs_filtered_by_resource_type(make_client, json_response):
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        return json_response({"results": [_project_update_payload(10)]})

    client = make_client(handler)
    jobs = await client.list_jobs(resource_type="project_update")
    assert seen["path"] == "/api/v2/project_updates/"
    assert len(jobs) == 1
    assert jobs[0].resource_type == JobResourceType.PROJECT_UPDATE
    await client.client.aclose()


@pytest.mark.asyncio
async def test_list_jobs_all_types_uses_unified_jobs_endpoint(
    make_client, json_response
):
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        return json_response(
            {
                "results": [
                    _job_payload(1),
                    _project_update_payload(2),
                    {
                        "id": 3,
                        "name": "inv",
                        "status": "successful",
                        "type": "inventory_update",
                    },
                ]
            }
        )

    client = make_client(handler)
    jobs = await client.list_jobs(all_types=True)
    assert seen["path"] == "/api/v2/unified_jobs/"
    assert [j.resource_type for j in jobs] == [
        JobResourceType.JOB,
        JobResourceType.PROJECT_UPDATE,
        JobResourceType.INVENTORY_UPDATE,
    ]
    await client.client.aclose()


@pytest.mark.asyncio
async def test_list_jobs_all_types_with_type_filter(make_client, json_response):
    seen = {}

    def handler(request):
        seen["params"] = dict(request.url.params)
        return json_response({"results": []})

    client = make_client(handler)
    await client.list_jobs(all_types=True, resource_type="workflow_job")
    assert seen["params"]["type"] == "workflow_job"
    await client.client.aclose()


@pytest.mark.asyncio
async def test_list_jobs_unknown_resource_type(make_client):
    def handler(request):
        return httpx.Response(200, json={"results": []})

    client = make_client(handler)
    with pytest.raises(AWXClientError):
        await client.list_jobs(resource_type="bogus_type")
    await client.client.aclose()


@pytest.mark.asyncio
async def test_missing_fields_do_not_crash(make_client, json_response):
    def handler(request):
        # Minimal payload: no name, extra_vars, artifacts, started.
        return json_response(
            {"results": [{"id": 1, "status": "successful", "type": "project_update"}]}
        )

    client = make_client(handler)
    jobs = await client.list_jobs(resource_type="project_update")
    assert jobs[0].name == ""
    assert jobs[0].extra_vars == {}
    assert jobs[0].artifacts == {}
    await client.client.aclose()


@pytest.mark.asyncio
async def test_timeout_raises_connection_error(make_client):
    def handler(request):
        raise httpx.ReadTimeout("timed out")

    client = make_client(handler)
    with pytest.raises(AWXConnectionError):
        await client.get_job(1, resource_type="job")
    await client.client.aclose()


@pytest.mark.asyncio
async def test_stdout_project_update_uses_explicit_endpoint(make_client):
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        return httpx.Response(
            200, text="hello stdout", headers={"content-type": "text/plain"}
        )

    client = make_client(handler)
    content = await client.get_job_stdout(385683, resource_type="project_update")
    assert content == "hello stdout"
    assert seen["path"] == "/api/v2/project_updates/385683/stdout/"
    await client.client.aclose()


@pytest.mark.asyncio
async def test_stdout_workflow_job_unsupported(make_client):
    def handler(request):
        return httpx.Response(200, json={})

    client = make_client(handler)
    with pytest.raises(AWXClientError):
        await client.get_job_stdout(77, resource_type="workflow_job")
    await client.client.aclose()


@pytest.mark.asyncio
async def test_stdout_404_falls_back_to_events(make_client, json_response):
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path.endswith("/stdout/"):
            return httpx.Response(404, json={"detail": "Not found"})
        if request.url.path.endswith("/events/"):
            return json_response(
                {"results": [{"id": 1, "event": "runner_on_ok", "stdout": "line"}]}
            )
        return httpx.Response(404, json={"detail": "Not found"})

    client = make_client(handler)
    content = await client.get_job_stdout(5, resource_type="project_update")
    assert content == "line"
    assert any(path.endswith("/events/") for path in seen)
    await client.client.aclose()


@pytest.mark.asyncio
async def test_stdout_403_raises_permission_error(make_client):
    def handler(request):
        return httpx.Response(403, json={"detail": "Permission denied"})

    client = make_client(handler)
    with pytest.raises(AWXPermissionError):
        await client.get_job_stdout(5, resource_type="project_update")
    await client.client.aclose()


@pytest.mark.asyncio
async def test_events_inventory_update_uses_events_endpoint(make_client, json_response):
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        return json_response(
            {"results": [{"id": 1, "event": "runner_on_ok", "stdout": "ok"}]}
        )

    client = make_client(handler)
    events = await client.get_job_events(8, resource_type="inventory_update")
    assert seen["path"] == "/api/v2/inventory_updates/8/events/"
    assert len(events) == 1
    await client.client.aclose()


@pytest.mark.asyncio
async def test_events_workflow_job_uses_workflow_nodes(make_client, json_response):
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/api/v2/workflow_jobs/77/workflow_nodes/":
            return json_response(
                {
                    "results": [
                        {
                            "id": 1,
                            "job": 100,
                            "status": "successful",
                            "summary_fields": {
                                "job": {
                                    "id": 100,
                                    "status": "successful",
                                    "type": "job",
                                }
                            },
                        }
                    ]
                }
            )
        if request.url.path == "/api/v2/workflow_jobs/77/workflow_events/":
            return json_response(
                {"results": [{"id": 9, "event": "workflow_node_success"}]}
            )
        return httpx.Response(404, json={"detail": "Not found"})

    client = make_client(handler)
    events = await client.get_job_events(77, resource_type="workflow_job")
    assert any(path.endswith("/workflow_events/") for path in seen)
    assert events and events[0].event == "workflow_node_success"
    await client.client.aclose()


@pytest.mark.asyncio
async def test_native_basic_auth_header(make_client):
    captured = {}

    def handler(request):
        captured["authorization"] = request.headers.get("authorization")
        return httpx.Response(200, json={"results": []})

    client = make_client(handler, is_token=False, username="admin", secret="secret")
    await client.list_jobs()
    assert captured["authorization"].startswith("Basic ")
    await client.client.aclose()
