"""Workflow diagnostics with bounded traversal."""

import pytest
from awx_mcp_server.domain import (
    FailureCategory,
    Job,
    JobResourceType,
    JobStatus,
    WorkflowNode,
)
from awx_mcp_server.utils import diagnose_workflow_job


class FakeClient:
    def __init__(self, nodes, jobs, events=None, stdout=""):
        self.nodes = nodes
        self.jobs = jobs
        self.events = events or {}
        self.stdout = stdout
        self.get_job_calls = []

    async def get_job_workflow_nodes(self, workflow_job_id):
        return self.nodes

    async def get_job(self, job_id, resource_type=None):
        self.get_job_calls.append(job_id)
        return self.jobs[job_id]

    async def get_job_events(self, job_id, failed_only=False, resource_type=None):
        return self.events.get(job_id, [])

    async def get_job_stdout(
        self, job_id, format="txt", tail_lines=None, resource_type=None
    ):
        return self.stdout


@pytest.mark.asyncio
async def test_workflow_diagnostic_finds_failed_child():
    nodes = [
        WorkflowNode(
            id=1,
            job_id=10,
            resource_type=JobResourceType.JOB,
            status=JobStatus.SUCCESSFUL,
        ),
        WorkflowNode(
            id=2,
            job_id=11,
            resource_type=JobResourceType.PROJECT_UPDATE,
            status=JobStatus.FAILED,
        ),
    ]
    jobs = {
        10: Job(
            id=10,
            name="setup",
            status=JobStatus.SUCCESSFUL,
            resource_type=JobResourceType.JOB,
        ),
        11: Job(
            id=11,
            name="project update",
            status=JobStatus.FAILED,
            resource_type=JobResourceType.PROJECT_UPDATE,
            job_explanation="SCM update failed",
        ),
    }
    client = FakeClient(nodes, jobs)
    analysis = await diagnose_workflow_job(client, 77)
    assert analysis.resource_type == JobResourceType.WORKFLOW_JOB
    assert len(analysis.failed_children) == 1
    assert analysis.failed_children[0].job_id == 11
    assert analysis.category == FailureCategory.SCM_SYNC_FAILURE
    assert analysis.suggested_fixes


@pytest.mark.asyncio
async def test_workflow_diagnostic_is_bounded():
    nodes = [
        WorkflowNode(
            id=i,
            job_id=100 + i,
            resource_type=JobResourceType.JOB,
            status=JobStatus.FAILED,
        )
        for i in range(1, 60)
    ]
    jobs = {
        100
        + i: Job(
            id=100 + i,
            name=f"job {i}",
            status=JobStatus.FAILED,
            resource_type=JobResourceType.JOB,
        )
        for i in range(1, 60)
    }
    client = FakeClient(nodes, jobs)
    analysis = await diagnose_workflow_job(
        client, 1, max_nodes=5, max_failed_children=2
    )
    assert len(analysis.failed_children) == 2
    assert len(client.get_job_calls) <= 5
    assert any("bounded" in e for e in analysis.evidence)


@pytest.mark.asyncio
async def test_workflow_diagnostic_no_failed_children():
    nodes = [
        WorkflowNode(
            id=1,
            job_id=10,
            resource_type=JobResourceType.JOB,
            status=JobStatus.SUCCESSFUL,
        )
    ]
    jobs = {
        10: Job(
            id=10,
            name="ok",
            status=JobStatus.SUCCESSFUL,
            resource_type=JobResourceType.JOB,
        )
    }
    client = FakeClient(nodes, jobs)
    analysis = await diagnose_workflow_job(client, 77)
    assert analysis.failed_children == []
    assert analysis.category == FailureCategory.UNKNOWN
    assert analysis.suggested_fixes


@pytest.mark.asyncio
async def test_failed_child_keeps_scm_evidence_when_events_are_missing():
    from awx_mcp_server.domain import JobNotFoundError

    class NoEventsClient(FakeClient):
        async def get_job_events(self, *args, **kwargs):
            raise JobNotFoundError("Events unavailable")

    nodes = [WorkflowNode(id=1, job_id=11, status=JobStatus.FAILED)]
    child = Job(
        id=11,
        name="SCM",
        status=JobStatus.FAILED,
        resource_type=JobResourceType.PROJECT_UPDATE,
    )
    client = NoEventsClient(
        nodes, {11: child}, stdout="fatal: could not read from remote repository"
    )
    summary = await diagnose_workflow_job(client, 1)
    assert summary.category == FailureCategory.SCM_SYNC_FAILURE
    assert summary.failed_children[0].resource_type == JobResourceType.PROJECT_UPDATE
    assert any("events unavailable" in evidence for evidence in summary.evidence)
