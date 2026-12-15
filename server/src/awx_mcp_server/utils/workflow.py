"""Bounded workflow job diagnostics.

Collects workflow nodes and failed child jobs of a workflow job using the
explicit endpoints from :mod:`awx_mcp_server.clients.job_resolver`.
Traversal is bounded by a maximum number of nodes and children.
"""

from __future__ import annotations

from typing import Any

from awx_mcp_server.domain import (
    AWXMCPError,
    FailureAnalysis,
    FailureCategory,
    Job,
    JobResourceType,
    JobStatus,
    WorkflowChildFailure,
    WorkflowNode,
)
from awx_mcp_server.utils.parsing import analyze_job_failure

DEFAULT_MAX_WORKFLOW_NODES = 50
DEFAULT_MAX_FAILED_CHILDREN = 20
FAILURE_STATUSES = {
    JobStatus.FAILED,
    JobStatus.ERROR,
    JobStatus.CANCELED,
}


def _node_status(node: WorkflowNode) -> JobStatus | None:
    return node.status


async def collect_workflow_nodes(
    client: Any,
    workflow_job_id: int,
    max_nodes: int = DEFAULT_MAX_WORKFLOW_NODES,
) -> list[WorkflowNode]:
    """Return workflow nodes bounded to ``max_nodes``.

    Falls back to an empty list when the client cannot expose nodes.
    """
    getter = getattr(client, "get_job_workflow_nodes", None)
    if getter is None:
        return []
    nodes = await getter(workflow_job_id)
    return list(nodes or [])[:max_nodes]


def _child_resource_type(node: WorkflowNode) -> JobResourceType | None:
    if node.resource_type is not None:
        return node.resource_type
    summary = node.summary_fields or {}
    job_info = summary.get("job") or {}
    raw = job_info.get("type")
    if isinstance(raw, str):
        try:
            return JobResourceType(raw)
        except ValueError:
            return None
    return None


async def diagnose_workflow_job(
    client: Any,
    workflow_job_id: int,
    max_nodes: int = DEFAULT_MAX_WORKFLOW_NODES,
    max_failed_children: int = DEFAULT_MAX_FAILED_CHILDREN,
) -> FailureAnalysis:
    """Diagnose a workflow job using nodes and failed child jobs.

    The traversal is bounded: at most ``max_nodes`` workflow nodes are
    inspected and at most ``max_failed_children`` failed children are
    detailed.  Diagnostic output is bounded by truncating messages.
    """
    analysis = FailureAnalysis(
        job_id=workflow_job_id,
        category=FailureCategory.UNKNOWN,
        resource_type=JobResourceType.WORKFLOW_JOB,
    )

    try:
        nodes = await collect_workflow_nodes(client, workflow_job_id, max_nodes)
    except AWXMCPError as exc:  # pragma: no cover - defensive
        analysis.evidence.append(f"workflow nodes unavailable: {str(exc)[:200]}")
        return analysis

    failed_children: list[WorkflowChildFailure] = []
    evidence: list[str] = []

    inspected = 0
    for node in nodes:
        if inspected >= max_nodes:
            evidence.append(f"workflow node traversal bounded at {max_nodes} nodes")
            break
        inspected += 1

        child_id = node.job_id
        if child_id is None:
            continue
        child_type = _child_resource_type(node) or JobResourceType.JOB

        status = _node_status(node)
        if status == JobStatus.SUCCESSFUL:
            # Only inspect failed/canceled children in detail.
            continue

        if len(failed_children) >= max_failed_children:
            evidence.append(
                f"failed child traversal bounded at {max_failed_children} children"
            )
            break

        child: Job | None = None
        try:
            child = await client.get_job(child_id, resource_type=child_type)
        except AWXMCPError:
            child = None

        child_status = child.status if child else status
        if child_status not in FAILURE_STATUSES and status not in FAILURE_STATUSES:
            continue

        category: FailureCategory | None = None
        error_message: str | None = None
        child_explanation = child.job_explanation if child else None

        if child_status in FAILURE_STATUSES:
            try:
                events = await client.get_job_events(
                    child_id, failed_only=True, resource_type=child_type
                )
                stdout = ""
                try:
                    stdout = await client.get_job_stdout(
                        child_id, "txt", 200, resource_type=child_type
                    )
                except AWXMCPError:
                    stdout = ""
                child_analysis = analyze_job_failure(
                    child_id,
                    events,
                    stdout,
                    resource_type=child_type,
                    job_explanation=child_explanation,
                    artifacts=child.artifacts if child else None,
                )
                category = child_analysis.category
                error_message = child_analysis.error_message
            except AWXMCPError:
                category = None

        failed_children.append(
            WorkflowChildFailure(
                node_id=node.id,
                job_id=child_id,
                resource_type=child_type,
                name=child.name if child else None,
                status=child_status,
                category=category,
                job_explanation=child_explanation,
                error_message=(error_message or "")[:500] or None,
            )
        )

    analysis.failed_children = failed_children
    if evidence:
        analysis.evidence = evidence

    if failed_children:
        first = failed_children[0]
        analysis.category = first.category or FailureCategory.UNKNOWN
        analysis.task_name = first.name
        analysis.error_message = first.error_message or first.job_explanation
        analysis.suggested_fixes = _workflow_suggestions(first, failed_children)
        analysis.failed_events_count = len(failed_children)
    else:
        analysis.suggested_fixes = [
            "No failed child jobs found. Inspect the workflow job output for details."
        ]

    return analysis


def _workflow_suggestions(
    first: WorkflowChildFailure, failed_children: list[WorkflowChildFailure]
) -> list[str]:
    suggestions = [
        (
            f"Inspect failed child {first.resource_type.label} {first.job_id} "
            f"('{first.name or 'unnamed'}')"
        ),
    ]
    if first.category == FailureCategory.SCM_SYNC_FAILURE:
        suggestions.append(
            "Review the project update SCM configuration for the failed node"
        )
    elif first.category == FailureCategory.INVENTORY_SYNC_FAILURE:
        suggestions.append(
            "Review the inventory source synchronization for the failed node"
        )
    if len(failed_children) > 1:
        ids = ", ".join(str(c.job_id) for c in failed_children[1:5])
        suggestions.append(f"Other failed children to inspect: {ids}")
    return suggestions
