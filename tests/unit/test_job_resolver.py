"""Tests for the centralized unified job resolver."""

import pytest
from awx_mcp_server.clients.job_resolver import (
    UnknownJobResourceTypeError,
    collection_endpoint,
    get_endpoints,
    parse_resource_type,
    resource_type_from_payload,
    unified_jobs_endpoint,
    unified_jobs_filter_for,
)
from awx_mcp_server.domain import JobResourceType


@pytest.mark.parametrize(
    "resource_type,collection,item,events,stdout",
    [
        (
            JobResourceType.JOB,
            "/api/v2/jobs/",
            "/api/v2/jobs/42/",
            "/api/v2/jobs/42/job_events/",
            "/api/v2/jobs/42/stdout/",
        ),
        (
            JobResourceType.PROJECT_UPDATE,
            "/api/v2/project_updates/",
            "/api/v2/project_updates/42/",
            "/api/v2/project_updates/42/events/",
            "/api/v2/project_updates/42/stdout/",
        ),
        (
            JobResourceType.INVENTORY_UPDATE,
            "/api/v2/inventory_updates/",
            "/api/v2/inventory_updates/42/",
            "/api/v2/inventory_updates/42/events/",
            "/api/v2/inventory_updates/42/stdout/",
        ),
        (
            JobResourceType.WORKFLOW_JOB,
            "/api/v2/workflow_jobs/",
            "/api/v2/workflow_jobs/42/",
            "/api/v2/workflow_jobs/42/workflow_events/",
            None,
        ),
        (
            JobResourceType.SYSTEM_JOB,
            "/api/v2/system_jobs/",
            "/api/v2/system_jobs/42/",
            "/api/v2/system_jobs/42/events/",
            "/api/v2/system_jobs/42/stdout/",
        ),
        (
            JobResourceType.AD_HOC_COMMAND,
            "/api/v2/ad_hoc_commands/",
            "/api/v2/ad_hoc_commands/42/",
            "/api/v2/ad_hoc_commands/42/events/",
            "/api/v2/ad_hoc_commands/42/stdout/",
        ),
    ],
)
def test_explicit_endpoint_mapping(resource_type, collection, item, events, stdout):
    endpoints = get_endpoints(resource_type, 42)
    assert endpoints.collection == collection
    assert endpoints.item == item
    assert endpoints.events == events
    assert endpoints.stdout == stdout
    assert collection_endpoint(resource_type) == collection


def test_unified_jobs_endpoint():
    assert unified_jobs_endpoint() == "/api/v2/unified_jobs/"
    assert unified_jobs_filter_for(JobResourceType.PROJECT_UPDATE) == {
        "type": "project_update"
    }


def test_parse_resource_type_valid_and_alias():
    assert parse_resource_type("job") == JobResourceType.JOB
    assert parse_resource_type("project_updates") == JobResourceType.PROJECT_UPDATE
    assert parse_resource_type("project-update") == JobResourceType.PROJECT_UPDATE
    assert (
        parse_resource_type(JobResourceType.WORKFLOW_JOB)
        == JobResourceType.WORKFLOW_JOB
    )


def test_parse_resource_type_unknown_raises():
    with pytest.raises(UnknownJobResourceTypeError):
        parse_resource_type("not-a-job-type")


def test_resource_type_from_payload():
    assert resource_type_from_payload({"type": "job"}) == JobResourceType.JOB
    assert (
        resource_type_from_payload({"type": "project_update"})
        == JobResourceType.PROJECT_UPDATE
    )
    assert (
        resource_type_from_payload({"type": "inventory_update"})
        == JobResourceType.INVENTORY_UPDATE
    )
    assert (
        resource_type_from_payload({"type": "workflow_job"})
        == JobResourceType.WORKFLOW_JOB
    )
    assert (
        resource_type_from_payload({"type": "system_job"}) == JobResourceType.SYSTEM_JOB
    )
    assert (
        resource_type_from_payload({"type": "ad_hoc_command"})
        == JobResourceType.AD_HOC_COMMAND
    )
    assert resource_type_from_payload({}) is None


def test_workflow_nodes_supported_only_for_workflow_jobs():
    assert (
        get_endpoints(JobResourceType.WORKFLOW_JOB, 1).workflow_nodes
        == "/api/v2/workflow_jobs/1/workflow_nodes/"
    )
    assert get_endpoints(JobResourceType.JOB, 1).workflow_nodes is None
