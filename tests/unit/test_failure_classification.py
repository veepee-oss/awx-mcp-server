"""Evidence-based failure classification tests."""

from awx_mcp_server.domain import FailureCategory, JobEvent, JobResourceType
from awx_mcp_server.utils import analyze_job_failure


def test_project_update_scm_failure_from_explanation():
    analysis = analyze_job_failure(
        385683,
        [],
        "",
        resource_type=JobResourceType.PROJECT_UPDATE,
        job_explanation="Could not update project due to SCM error",
    )
    assert analysis.category == FailureCategory.SCM_SYNC_FAILURE
    assert analysis.resource_type == JobResourceType.PROJECT_UPDATE
    assert analysis.suggested_fixes


def test_project_update_scm_failure_from_stdout_evidence():
    analysis = analyze_job_failure(
        1,
        [],
        "fatal: unable to access 'https://git.example/repo.git': Authentication failed",
        resource_type=JobResourceType.PROJECT_UPDATE,
    )
    assert analysis.category == FailureCategory.SCM_SYNC_FAILURE
    assert analysis.evidence


def test_inventory_update_sync_failure():
    analysis = analyze_job_failure(
        2,
        [],
        "Failed to update inventory source: could not fetch inventory",
        resource_type=JobResourceType.INVENTORY_UPDATE,
    )
    assert analysis.category == FailureCategory.INVENTORY_SYNC_FAILURE


def test_regular_job_without_sync_evidence_is_unknown():
    analysis = analyze_job_failure(3, [], "", resource_type=JobResourceType.JOB)
    assert analysis.category == FailureCategory.UNKNOWN
    assert analysis.resource_type == JobResourceType.JOB


def test_existing_auth_failure_still_classified():
    event = JobEvent(
        id=1,
        event="runner_on_failed",
        event_level=3,
        failed=True,
        changed=False,
        task="Gather Facts",
        host="web01",
        stderr="Permission denied (publickey)",
        event_data={"res": {"stderr": "Permission denied (publickey)"}},
    )
    analysis = analyze_job_failure(4, [event], "")
    assert analysis.category == FailureCategory.AUTH_FAILURE


def test_evidence_is_bounded():
    long_text = "x" * 5000
    analysis = analyze_job_failure(
        5, [], long_text, resource_type=JobResourceType.PROJECT_UPDATE
    )
    assert all(len(e) <= 250 for e in analysis.evidence)
