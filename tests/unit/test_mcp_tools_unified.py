"""MCP tool layer tests for unified job support."""

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from awx_mcp_server.domain import Job, JobResourceType, JobStatus
from mcp.types import CallToolRequest, CallToolRequestParams, ListToolsRequest


@pytest.fixture
def server():
    from awx_mcp_server.mcp_server import create_mcp_server

    return create_mcp_server()


def _call(server, tool_name, arguments):
    handler = server.request_handlers[CallToolRequest]
    request = CallToolRequest(
        method="tools/call",
        params=CallToolRequestParams(name=tool_name, arguments=arguments),
    )
    result = asyncio.run(handler(request))
    root = result.root
    return "\n".join(getattr(c, "text", "") for c in root.content)


@pytest.fixture
def fake_client():
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    return client


def test_job_get_auto_resolved_project_update(server, fake_client):
    fake_client.get_job = AsyncMock(
        return_value=Job(
            id=385683,
            name="Repo",
            status=JobStatus.FAILED,
            resource_type=JobResourceType.PROJECT_UPDATE,
            job_explanation="Could not update project",
        )
    )
    with patch(
        "awx_mcp_server.mcp_server.CompositeAWXClient", return_value=fake_client
    ):
        os.environ["AWX_BASE_URL"] = "https://awx.example.test"
        os.environ["AWX_TOKEN"] = "token"
        output = _call(server, "awx_job_get", {"job_id": 385683})
    assert "Project Update 385683" in output
    assert "project_update" in output
    fake_client.get_job.assert_awaited_once()
    assert fake_client.get_job.await_args.kwargs.get("resource_type") is None


def test_jobs_list_all_types_and_resource_type(server, fake_client):
    fake_client.list_jobs = AsyncMock(
        return_value=[
            Job(
                id=1,
                name="job",
                status=JobStatus.SUCCESSFUL,
                resource_type=JobResourceType.JOB,
            ),
            Job(
                id=2,
                name="update",
                status=JobStatus.SUCCESSFUL,
                resource_type=JobResourceType.PROJECT_UPDATE,
            ),
        ]
    )
    os.environ["AWX_BASE_URL"] = "https://awx.example.test"
    os.environ["AWX_TOKEN"] = "token"
    with patch(
        "awx_mcp_server.mcp_server.CompositeAWXClient", return_value=fake_client
    ):
        output = _call(
            server,
            "awx_jobs_list",
            {"all_types": True, "resource_type": "project_update"},
        )
    assert "Unified Jobs (2)" in output
    assert "project_update" in output
    kwargs = fake_client.list_jobs.await_args.kwargs
    assert kwargs["all_types"] is True
    assert kwargs["resource_type"] == "project_update"


def test_job_stdout_passes_resource_type(server, fake_client):
    fake_client.get_job_stdout = AsyncMock(return_value="hello")
    os.environ["AWX_BASE_URL"] = "https://awx.example.test"
    os.environ["AWX_TOKEN"] = "token"
    with patch(
        "awx_mcp_server.mcp_server.CompositeAWXClient", return_value=fake_client
    ):
        output = _call(
            server, "awx_job_stdout", {"job_id": 5, "resource_type": "project_update"}
        )
    assert "hello" in output
    assert (
        fake_client.get_job_stdout.await_args.kwargs["resource_type"]
        == "project_update"
    )


def test_job_events_passes_resource_type(server, fake_client):
    fake_client.get_job_events = AsyncMock(return_value=[])
    os.environ["AWX_BASE_URL"] = "https://awx.example.test"
    os.environ["AWX_TOKEN"] = "token"
    with patch(
        "awx_mcp_server.mcp_server.CompositeAWXClient", return_value=fake_client
    ):
        _call(
            server, "awx_job_events", {"job_id": 5, "resource_type": "inventory_update"}
        )
    assert (
        fake_client.get_job_events.await_args.kwargs["resource_type"]
        == "inventory_update"
    )


def test_failure_summary_workflow_uses_diagnostics(server, fake_client):
    fake_client.get_job = AsyncMock(
        return_value=Job(
            id=77,
            name="workflow",
            status=JobStatus.FAILED,
            resource_type=JobResourceType.WORKFLOW_JOB,
        )
    )
    fake_client.get_job_workflow_nodes = AsyncMock(return_value=[])
    os.environ["AWX_BASE_URL"] = "https://awx.example.test"
    os.environ["AWX_TOKEN"] = "token"
    with patch(
        "awx_mcp_server.mcp_server.CompositeAWXClient", return_value=fake_client
    ):
        output = _call(server, "awx_job_failure_summary", {"job_id": 77})
    assert "Workflow Job 77 Failure Analysis" in output
    fake_client.get_job_workflow_nodes.assert_awaited_once_with(77)


def test_list_tools_include_new_optional_parameters(server):
    handler = server.request_handlers[ListToolsRequest]
    request = ListToolsRequest(method="tools/list")
    result = asyncio.run(handler(request))
    tools = {t.name: t for t in result.root.tools}
    for name in (
        "awx_job_get",
        "awx_jobs_list",
        "awx_job_stdout",
        "awx_job_events",
        "awx_job_failure_summary",
    ):
        props = tools[name].inputSchema["properties"]
        assert "resource_type" in props, name
    assert "all_types" in tools["awx_jobs_list"].inputSchema["properties"]
