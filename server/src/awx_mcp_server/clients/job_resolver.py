"""Centralized unified job endpoint resolution.

AWX exposes every job-like resource through the unified jobs API
(``/api/v2/unified_jobs/``) but each type also has its own REST endpoint
(``/api/v2/jobs/``, ``/api/v2/project_updates/``, ...).  This module maps the
known resource types to their explicit, fixed API paths so that no URL is
ever derived from an API response or from user input.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, overload

from awx_mcp_server.domain import AWXClientError, JobResourceType

API_PREFIX = "/api/v2"

UNIFIED_JOBS_ENDPOINT = f"{API_PREFIX}/unified_jobs/"

# Explicit endpoint mapping: resource type -> collection path segment.
_COLLECTION_PATHS: dict[JobResourceType, str] = {
    JobResourceType.JOB: "jobs",
    JobResourceType.PROJECT_UPDATE: "project_updates",
    JobResourceType.INVENTORY_UPDATE: "inventory_updates",
    JobResourceType.WORKFLOW_JOB: "workflow_jobs",
    JobResourceType.SYSTEM_JOB: "system_jobs",
    JobResourceType.AD_HOC_COMMAND: "ad_hoc_commands",
}

# Direct job events endpoint segment for each resource type.  ``None`` means
# the resource does not expose a dedicated events endpoint.
_EVENTS_PATHS: dict[JobResourceType, str | None] = {
    JobResourceType.JOB: "job_events",
    JobResourceType.PROJECT_UPDATE: "events",
    JobResourceType.INVENTORY_UPDATE: "events",
    JobResourceType.WORKFLOW_JOB: None,
    JobResourceType.SYSTEM_JOB: "events",
    JobResourceType.AD_HOC_COMMAND: "events",
}

# Resource types that expose a stdout endpoint (``{collection}/{id}/stdout/``).
_STDOUT_SUPPORTED: frozenset[JobResourceType] = frozenset(
    {
        JobResourceType.JOB,
        JobResourceType.PROJECT_UPDATE,
        JobResourceType.INVENTORY_UPDATE,
        JobResourceType.AD_HOC_COMMAND,
    }
)

# Resource types that expose a ``workflow_nodes`` endpoint.
_WORKFLOW_NODE_PARENTS: frozenset[JobResourceType] = frozenset(
    {JobResourceType.WORKFLOW_JOB}
)

# ``unified_jobs`` type discriminator -> resource type.  AWX returns one of
# these values in the ``type`` field of unified job payloads.
_UNIFIED_TYPE_FIELDS: dict[str, JobResourceType] = {
    "job": JobResourceType.JOB,
    "project_update": JobResourceType.PROJECT_UPDATE,
    "inventory_update": JobResourceType.INVENTORY_UPDATE,
    "workflow_job": JobResourceType.WORKFLOW_JOB,
    "system_job": JobResourceType.SYSTEM_JOB,
    "ad_hoc_command": JobResourceType.AD_HOC_COMMAND,
}

# Alternate field names used by some AWX/AAP versions.
_ALT_TYPE_FIELDS = ("type", "unified_job_type")


class UnknownJobResourceTypeError(AWXClientError):
    """Raised when a resource type cannot be resolved."""

    def __init__(self, value: str):
        self.value = value
        super().__init__("Unknown or missing AWX job resource type")


@dataclass(frozen=True)
class JobEndpoints:
    """Resolved REST endpoints for a single unified job resource."""

    resource_type: JobResourceType
    collection: str
    item: str

    @property
    def events(self) -> str | None:
        """Direct events endpoint if the resource exposes one relative path."""
        segment = _EVENTS_PATHS.get(self.resource_type)
        if not segment:
            return None
        return f"{self.item}{segment}/"

    @property
    def stdout(self) -> str | None:
        """Stdout endpoint if supported by the resource type."""
        if self.resource_type not in _STDOUT_SUPPORTED:
            return None
        return f"{self.item}stdout/"

    @property
    def workflow_nodes(self) -> str | None:
        """Workflow nodes endpoint if supported by the resource type."""
        if self.resource_type not in _WORKFLOW_NODE_PARENTS:
            return None
        return f"{self.item}workflow_nodes/"


def parse_resource_type(value: object) -> JobResourceType:
    """Parse a resource type from a user supplied or API supplied value."""
    if isinstance(value, JobResourceType):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        # Accept common aliases (plural collection names, hyphenated values).
        aliases = {
            "jobs": JobResourceType.JOB,
            "playbook_job": JobResourceType.JOB,
            "project_updates": JobResourceType.PROJECT_UPDATE,
            "project-update": JobResourceType.PROJECT_UPDATE,
            "inventory_updates": JobResourceType.INVENTORY_UPDATE,
            "inventory-update": JobResourceType.INVENTORY_UPDATE,
            "workflow_jobs": JobResourceType.WORKFLOW_JOB,
            "workflow-job": JobResourceType.WORKFLOW_JOB,
            "system_jobs": JobResourceType.SYSTEM_JOB,
            "system-job": JobResourceType.SYSTEM_JOB,
            "ad_hoc_commands": JobResourceType.AD_HOC_COMMAND,
            "adhoc_command": JobResourceType.AD_HOC_COMMAND,
            "ad-hoc-command": JobResourceType.AD_HOC_COMMAND,
        }
        if normalized in aliases:
            return aliases[normalized]
        try:
            return JobResourceType(normalized)
        except ValueError as exc:
            raise UnknownJobResourceTypeError(str(value)) from exc
    raise UnknownJobResourceTypeError(str(value))


@overload
def resource_type_from_payload(
    payload: dict, *, required: Literal[True]
) -> JobResourceType: ...


@overload
def resource_type_from_payload(
    payload: dict, *, required: Literal[False] = False
) -> JobResourceType | None: ...


def resource_type_from_payload(
    payload: dict, *, required: bool = False
) -> JobResourceType | None:
    """Read the AWX discriminator; never infer a type from unrelated fields."""
    for field in _ALT_TYPE_FIELDS:
        if payload.get(field) is not None:
            value = payload[field]
            if isinstance(value, str) and value in _UNIFIED_TYPE_FIELDS:
                return _UNIFIED_TYPE_FIELDS[value]
            raise UnknownJobResourceTypeError(str(value))
    if required:
        raise UnknownJobResourceTypeError("missing")
    return None


def get_endpoints(resource_type: JobResourceType, resource_id: int) -> JobEndpoints:
    """Return the explicit endpoints for a resource type and id."""
    if not isinstance(resource_type, JobResourceType):
        resource_type = parse_resource_type(resource_type)
    try:
        collection_segment = _COLLECTION_PATHS[resource_type]
    except KeyError as exc:
        raise UnknownJobResourceTypeError(str(resource_type)) from exc
    collection = f"{API_PREFIX}/{collection_segment}/"
    item = f"{collection}{int(resource_id)}/"
    return JobEndpoints(resource_type=resource_type, collection=collection, item=item)


def collection_endpoint(resource_type: JobResourceType) -> str:
    """Return the list endpoint for a resource type."""
    if not isinstance(resource_type, JobResourceType):
        resource_type = parse_resource_type(resource_type)
    return f"{API_PREFIX}/{_COLLECTION_PATHS[resource_type]}/"


def unified_jobs_endpoint() -> str:
    """Return the unified jobs collection endpoint."""
    return UNIFIED_JOBS_ENDPOINT


def unified_jobs_filter_for(resource_type: JobResourceType) -> dict[str, str]:
    """Return the query parameters used to filter unified jobs by type."""
    if not isinstance(resource_type, JobResourceType):
        resource_type = parse_resource_type(resource_type)
    return {"type": resource_type.value}
