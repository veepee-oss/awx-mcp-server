"""Bounded diagnostics for AWX workflow graphs."""

from collections.abc import AsyncIterator

from awx_mcp_server.clients.base import AWXClient
from awx_mcp_server.domain import (
    AWXAuthenticationError,
    AWXClientError,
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
FAILURE_STATUSES = {JobStatus.FAILED, JobStatus.ERROR, JobStatus.CANCELED}


async def collect_workflow_nodes(
    client: AWXClient, workflow_job_id: int, max_nodes: int = DEFAULT_MAX_WORKFLOW_NODES
) -> list[WorkflowNode]:
    """Return a bounded workflow node sample."""
    return (await client.get_job_workflow_nodes(workflow_job_id))[:max_nodes]


async def walk_workflow(
    client: AWXClient,
    workflow_job_id: int,
    warnings: list[str],
    max_nodes: int = DEFAULT_MAX_WORKFLOW_NODES,
    *,
    failed_only: bool = False,
) -> AsyncIterator[tuple[WorkflowNode, Job]]:
    """Yield visible children, enforcing a shared node budget and a depth limit."""
    seen = {workflow_job_id}
    inspected = 0

    async def visit(
        parent_id: int, ancestors: frozenset[int]
    ) -> AsyncIterator[tuple[WorkflowNode, Job]]:
        nonlocal inspected
        try:
            nodes = await client.get_job_workflow_nodes(parent_id)
        except AWXAuthenticationError:
            raise
        except AWXClientError:
            warnings.append(
                f"Workflow {parent_id} nodes unavailable; results are partial."
            )
            return
        warnings.extend(getattr(nodes, "warnings", ()))
        for node in nodes:
            if inspected >= max_nodes:
                warnings.append(
                    f"Workflow traversal bounded at {max_nodes} nodes; results are partial."
                )
                return
            inspected += 1
            child_id = node.job_id
            if child_id is None:
                continue
            if child_id in ancestors:
                warnings.append(
                    f"Workflow cycle at job {child_id}; results are partial."
                )
                continue
            if child_id in seen or (
                failed_only and node.status not in FAILURE_STATUSES | {None}
            ):
                continue
            seen.add(child_id)
            try:
                child = await client.get_job(child_id, resource_type=node.resource_type)
            except AWXAuthenticationError:
                raise
            except AWXClientError:
                warnings.append(
                    f"Child job {child_id} metadata unavailable; results are partial."
                )
                continue
            if (
                failed_only
                and child.status not in FAILURE_STATUSES
                and not child.failed
            ):
                continue
            yield node, child
            if child.resource_type == JobResourceType.WORKFLOW_JOB:
                if len(ancestors) >= 5 or inspected >= max_nodes:
                    warnings.append(
                        "Workflow nesting or node limit reached; results are partial."
                    )
                    continue
                async for entry in visit(child_id, ancestors | {child_id}):
                    yield entry

    async for entry in visit(workflow_job_id, frozenset({workflow_job_id})):
        yield entry


async def diagnose_job(client: AWXClient, job: Job) -> FailureAnalysis:
    """Analyze each available evidence source independently."""
    if job.resource_type == JobResourceType.WORKFLOW_JOB:
        analysis = await diagnose_workflow_job(client, job.id)
        if not analysis.error_message:
            analysis.error_message = job.job_explanation
        return analysis
    warnings: list[str] = []
    try:
        events = await client.get_job_events(
            job.id, failed_only=True, resource_type=job.resource_type
        )
        warnings.extend(getattr(events, "warnings", ()))
    except AWXAuthenticationError:
        raise
    except AWXClientError:
        events = []
        warnings.append("Failed events unavailable; diagnosis is partial.")
    try:
        stdout = await client.get_job_stdout(
            job.id, "txt", 500, resource_type=job.resource_type
        )
    except AWXAuthenticationError:
        raise
    except AWXClientError:
        stdout = ""
        warnings.append("Stdout unavailable; diagnosis is partial.")
    analysis = analyze_job_failure(
        job.id,
        events,
        stdout,
        resource_type=job.resource_type,
        job_explanation=job.job_explanation,
        artifacts=job.artifacts,
    )
    analysis.evidence = warnings + analysis.evidence
    return analysis


async def diagnose_workflow_job(
    client: AWXClient,
    workflow_job_id: int,
    max_nodes: int = DEFAULT_MAX_WORKFLOW_NODES,
    max_failed_children: int = DEFAULT_MAX_FAILED_CHILDREN,
) -> FailureAnalysis:
    """Diagnose failed children and preserve partial results from nested workflows."""
    analysis = FailureAnalysis(
        job_id=workflow_job_id,
        category=FailureCategory.UNKNOWN,
        resource_type=JobResourceType.WORKFLOW_JOB,
    )
    async for node, child in walk_workflow(
        client, workflow_job_id, analysis.evidence, max_nodes, failed_only=True
    ):
        if len(analysis.failed_children) >= max_failed_children:
            analysis.evidence.append(
                f"Failed child traversal bounded at {max_failed_children}; results are partial."
            )
            break
        detail = (
            None
            if child.resource_type == JobResourceType.WORKFLOW_JOB
            else await diagnose_job(client, child)
        )
        if detail:
            analysis.evidence.extend(
                f"Job {child.id}: {item}" for item in detail.evidence
            )
            analysis.failed_events_count += detail.failed_events_count
        analysis.failed_children.append(
            WorkflowChildFailure(
                node_id=node.id,
                job_id=child.id,
                resource_type=child.resource_type,
                name=child.name[:200],
                status=child.status,
                category=detail.category if detail else None,
                job_explanation=(child.job_explanation or "")[:500] or None,
                error_message=(
                    (detail.error_message or "")[:500] or None if detail else None
                ),
            )
        )
    if analysis.failed_children:
        first = next(
            (
                child
                for child in analysis.failed_children
                if child.category not in (None, FailureCategory.UNKNOWN)
            ),
            analysis.failed_children[0],
        )
        analysis.category = first.category or FailureCategory.UNKNOWN
        analysis.task_name = first.name
        analysis.error_message = first.error_message or first.job_explanation
        analysis.suggested_fixes = _workflow_suggestions(
            first, [child for child in analysis.failed_children if child is not first]
        )
    else:
        analysis.suggested_fixes = [
            "No failed child jobs found in the inspected workflow nodes."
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
    if failed_children:
        ids = ", ".join(str(c.job_id) for c in failed_children[:4])
        suggestions.append(f"Other failed children to inspect: {ids}")
    return suggestions
