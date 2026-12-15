"""Utility functions for parsing and analysis."""

import re
from typing import Optional

from typing import Any

from awx_mcp_server.domain import (
    FailureAnalysis,
    FailureCategory,
    JobEvent,
    JobResourceType,
)


def analyze_job_failure(
    job_id: int,
    events: list[JobEvent],
    stdout: str,
    resource_type: JobResourceType = JobResourceType.JOB,
    job_explanation: Optional[str] = None,
    artifacts: Optional[dict[str, Any]] = None,
) -> FailureAnalysis:
    """
    Analyze job failure and provide actionable suggestions.

    Args:
        job_id: Job ID
        events: List of job events
        stdout: Job stdout
        resource_type: Unified job resource type
        job_explanation: Optional AWX job_explanation value
        artifacts: Optional AWX artifacts payload
    
    Returns:
        Failure analysis with categorization and suggestions
    """
    failed_events = [e for e in events if e.failed]
    explanation = job_explanation or ""
    artifacts = artifacts or {}

    # SCM / inventory synchronization failures are classified from concrete
    # evidence in the job explanation, artifacts and stdout before falling
    # back to generic event classification.
    sync_category, sync_evidence = _classify_sync_failure(
        resource_type, explanation, artifacts, stdout
    )
    if sync_category is not None:
        return FailureAnalysis(
            job_id=job_id,
            category=sync_category,
            error_message=explanation or (sync_evidence[0] if sync_evidence else None),
            suggested_fixes=_generate_suggestions(sync_category, explanation, "", None),
            failed_events_count=len(failed_events),
            resource_type=resource_type,
            evidence=sync_evidence,
        )

    if not failed_events:
        return FailureAnalysis(
            job_id=job_id,
            category=FailureCategory.UNKNOWN,
            error_message=explanation or None,
            suggested_fixes=["No failed events found. Check job status for details."],
            resource_type=resource_type,
        )
    
    # Analyze the first failed event
    event = failed_events[0]
    
    # Extract error details
    error_message = event.stdout or ""
    stderr = event.stderr or ""
    event_data = event.event_data
    
    # Try to get more detailed error info
    if "res" in event_data:
        res = event_data["res"]
        if "msg" in res:
            error_message = res["msg"]
        if "stderr" in res:
            stderr = res["stderr"]
    
    # Classify failure category
    category = _classify_failure(error_message, stderr, event)
    
    # Generate suggestions
    suggestions = _generate_suggestions(category, error_message, stderr, event)
    
    return FailureAnalysis(
        job_id=job_id,
        category=category,
        task_name=event.task,
        play_name=event.play,
        role_name=event.role,
        file_path=None,  # Would need to parse from stdout
        host=event.host,
        error_message=error_message,
        stderr=stderr,
        suggested_fixes=suggestions,
        failed_events_count=len(failed_events),
        resource_type=resource_type,
        evidence=_collect_evidence(error_message, stderr, explanation),
    )


def _classify_sync_failure(
    resource_type: JobResourceType,
    job_explanation: str,
    artifacts: dict[str, Any],
    stdout: str,
) -> tuple[Optional[FailureCategory], list[str]]:
    """Classify SCM and inventory synchronization failures from evidence.

    Evidence is collected from the job explanation, artifacts and stdout.
    Nothing is inferred unless a concrete marker is present.
    """
    explanation = (job_explanation or "").lower()
    stdout_lower = (stdout or "").lower()

    scm_markers = [
        "could not update project",
        "failed to update project",
        "scm update",
        "unable to clone",
        "git clone",
        "fatal: unable to access",
        "fatal: could not read from remote",
        "authentication failed for",
        "repository not found",
        "remote: repository not found",
        "project update",
        "scm_url",
        "no such remote",
    ]
    inventory_markers = [
        "inventory source",
        "failed to update inventory",
        "inventory update",
        "inventory script",
        "sourced from",
        "source_vars",
        "could not fetch inventory",
        "no inventory",
        "inventory_sources",
    ]

    evidence: list[str] = []
    is_scm_type = resource_type == JobResourceType.PROJECT_UPDATE
    is_inv_type = resource_type == JobResourceType.INVENTORY_UPDATE

    def _scan(text: str, markers: list[str], label: str) -> None:
        for marker in markers:
            if marker in text:
                evidence.append(f"{label}: {marker}")

    if is_scm_type:
        _scan(explanation, scm_markers, "job_explanation")
        _scan(stdout_lower, scm_markers, "stdout")
        # Artifacts of project updates often contain the SCM error.
        artifact_text = str(artifacts).lower()
        _scan(artifact_text, scm_markers + ["error", "failed"], "artifacts")
        if evidence or explanation:
            return FailureCategory.SCM_SYNC_FAILURE, evidence

    if is_inv_type:
        _scan(explanation, inventory_markers, "job_explanation")
        _scan(stdout_lower, inventory_markers, "stdout")
        artifact_text = str(artifacts).lower()
        _scan(artifact_text, inventory_markers + ["error", "failed"], "artifacts")
        if evidence or explanation:
            return FailureCategory.INVENTORY_SYNC_FAILURE, evidence

    # Non-sync resource types can still expose an SCM/inventory sync failure
    # in their explanation/artifacts (e.g. failed source update child job).
    if explanation:
        _scan(explanation, scm_markers, "job_explanation")
        _scan(explanation, inventory_markers, "job_explanation")

    scm_evidence = [e for e in evidence if any(m in e for m in scm_markers)]
    inv_evidence = [e for e in evidence if any(m in e for m in inventory_markers)]
    if scm_evidence and not inv_evidence:
        return FailureCategory.SCM_SYNC_FAILURE, evidence
    if inv_evidence and not scm_evidence:
        return FailureCategory.INVENTORY_SYNC_FAILURE, evidence
    return None, evidence


def _collect_evidence(error_msg: str, stderr: str, explanation: str) -> list[str]:
    """Collect concise evidence snippets for diagnostic output."""
    evidence: list[str] = []
    for label, text in (
        ("job_explanation", explanation),
        ("error_message", error_msg),
        ("stderr", stderr),
    ):
        if text:
            snippet = " ".join(str(text).split())[:200]
            evidence.append(f"{label}: {snippet}")
    return evidence


def _classify_failure(error_msg: str, stderr: str, event: JobEvent) -> FailureCategory:
    """Classify failure category based on error patterns."""
    combined = f"{error_msg} {stderr}".lower()
    
    # Check for common patterns
    if any(
        pattern in combined
        for pattern in ["unreachable", "could not resolve hostname", "connection refused"]
    ):
        return FailureCategory.INVENTORY_ISSUE
    
    if any(
        pattern in combined
        for pattern in [
            "permission denied",
            "authentication failed",
            "invalid credentials",
            "unauthorized",
        ]
    ):
        return FailureCategory.AUTH_FAILURE
    
    if any(pattern in combined for pattern in ["undefined variable", "variable is not defined"]):
        return FailureCategory.MISSING_VARIABLE
    
    if any(
        pattern in combined
        for pattern in ["syntax error", "yaml syntax", "unexpected token", "invalid syntax"]
    ):
        return FailureCategory.SYNTAX_ERROR
    
    if "timeout" in combined or "timed out" in combined:
        return FailureCategory.CONNECTION_TIMEOUT
    
    if "permission" in combined and "denied" in combined:
        return FailureCategory.PERMISSION_DENIED
    
    # Check for module-specific failures
    if event.task and any(mod in event.task.lower() for mod in ["yum", "apt", "dnf", "package"]):
        if "no package" in combined or "not found" in combined:
            return FailureCategory.MODULE_FAILURE
    
    return FailureCategory.UNKNOWN


def _generate_suggestions(
    category: FailureCategory, error_msg: str, stderr: str, event: JobEvent
) -> list[str]:
    """Generate actionable suggestions based on failure category."""
    suggestions = []
    
    if category == FailureCategory.INVENTORY_ISSUE:
        suggestions.extend(
            [
                "Verify the host exists in the inventory",
                "Check network connectivity to the target host",
                "Ensure the hostname resolves correctly (check DNS or /etc/hosts)",
                "Verify firewall rules allow SSH connections",
            ]
        )
    
    elif category == FailureCategory.AUTH_FAILURE:
        suggestions.extend(
            [
                "Verify SSH credentials or keys are correct",
                "Check that the user has access to the target host",
                "Ensure SSH key is in the authorized_keys file",
                "Verify sudo/become password if required",
            ]
        )
    
    elif category == FailureCategory.MISSING_VARIABLE:
        # Try to extract variable name
        var_match = re.search(r"['\"]([\w_]+)['\"].*undefined", error_msg + stderr)
        if var_match:
            var_name = var_match.group(1)
            suggestions.append(f"Define the variable '{var_name}' in extra_vars or playbook")
        suggestions.extend(
            [
                "Check the playbook for required variables",
                "Add missing variables to extra_vars in the job template",
                "Verify variable names are spelled correctly",
            ]
        )
    
    elif category == FailureCategory.SYNTAX_ERROR:
        suggestions.extend(
            [
                "Check YAML syntax in the playbook",
                "Verify proper indentation (use spaces, not tabs)",
                "Run ansible-playbook --syntax-check locally",
                "Check for missing quotes or special characters",
            ]
        )
    
    elif category == FailureCategory.CONNECTION_TIMEOUT:
        suggestions.extend(
            [
                "Increase timeout values in ansible.cfg",
                "Check network latency to target hosts",
                "Verify no firewall is blocking connections",
                "Check if target host is overloaded",
            ]
        )
    
    elif category == FailureCategory.PERMISSION_DENIED:
        suggestions.extend(
            [
                "Check file/directory permissions on target host",
                "Verify the user has necessary privileges",
                "Use 'become: yes' if elevated privileges are needed",
                "Check SELinux/AppArmor policies if applicable",
            ]
        )
    
    elif category == FailureCategory.SCM_SYNC_FAILURE:
        suggestions.extend(
            [
                "Verify the project SCM URL is reachable from the AWX controller",
                "Check the SCM credential or SSH key associated with the project",
                "Confirm the branch/tag exists in the repository",
                "Review the project update output for the exact git error",
            ]
        )

    elif category == FailureCategory.INVENTORY_SYNC_FAILURE:
        suggestions.extend(
            [
                "Verify the inventory source configuration (file, script, SCM or cloud)",
                "Check the credential used by the inventory source",
                "Review the inventory update output for the exact source error",
                "Confirm the inventory source is reachable from the AWX controller",
            ]
        )

    elif category == FailureCategory.MODULE_FAILURE:
        suggestions.extend(
            [
                f"Check module '{event.task}' documentation for required parameters",
                "Verify the module is available on the target system",
                "Check module prerequisites are installed",
                "Review module error message for specific issues",
            ]
        )
    
    else:
        suggestions.extend(
            [
                "Review the full job output for more context",
                "Check Ansible module documentation",
                "Verify all task parameters are correct",
                "Try running the task manually on the target host",
            ]
        )
    
    return suggestions


def sanitize_secret(text: str, secrets: list[str]) -> str:
    """
    Sanitize secrets from text.

    Args:
        text: Text that may contain secrets
        secrets: List of secret strings to redact
    
    Returns:
        Text with secrets replaced by [REDACTED]
    """
    result = text
    for secret in secrets:
        if secret and len(secret) > 0:
            result = result.replace(secret, "[REDACTED]")
    return result
