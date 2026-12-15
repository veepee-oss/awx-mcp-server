"""Core domain models for AWX MCP Server."""

from datetime import datetime
from enum import Enum
from typing import Any, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, HttpUrl, field_validator

from awx_mcp_server.domain.exceptions import AWXClientError


class PlatformType(str, Enum):
    """Automation platform type."""

    AWX = "awx"  # Open source AWX
    AAP = "aap"  # Ansible Automation Platform (Red Hat)
    TOWER = "tower"  # Legacy Ansible Tower (now AAP)


class JobStatus(str, Enum):
    """AWX job status."""

    NEW = "new"
    PENDING = "pending"
    WAITING = "waiting"
    RUNNING = "running"
    SUCCESSFUL = "successful"
    FAILED = "failed"
    ERROR = "error"
    CANCELED = "canceled"


def parse_job_status(value: object) -> JobStatus:
    """Reject missing or unknown controller statuses explicitly."""
    try:
        return JobStatus(value)
    except ValueError:
        raise AWXClientError("Unknown or missing AWX job status") from None


class FailureCategory(str, Enum):
    """Classification of job failure root causes."""

    INVENTORY_ISSUE = "inventory_issue"
    AUTH_FAILURE = "auth_failure"
    MISSING_VARIABLE = "missing_variable"
    SYNTAX_ERROR = "syntax_error"
    MODULE_FAILURE = "module_failure"
    CONNECTION_TIMEOUT = "connection_timeout"
    PERMISSION_DENIED = "permission_denied"
    SCM_SYNC_FAILURE = "scm_sync_failure"
    INVENTORY_SYNC_FAILURE = "inventory_sync_failure"
    UNKNOWN = "unknown"


class JobResourceType(str, Enum):
    """AWX unified job resource type."""

    JOB = "job"
    PROJECT_UPDATE = "project_update"
    INVENTORY_UPDATE = "inventory_update"
    WORKFLOW_JOB = "workflow_job"
    SYSTEM_JOB = "system_job"
    AD_HOC_COMMAND = "ad_hoc_command"

    @property
    def label(self) -> str:
        """Human readable label."""
        return {
            JobResourceType.JOB: "Job",
            JobResourceType.PROJECT_UPDATE: "Project Update",
            JobResourceType.INVENTORY_UPDATE: "Inventory Update",
            JobResourceType.WORKFLOW_JOB: "Workflow Job",
            JobResourceType.SYSTEM_JOB: "System Job",
            JobResourceType.AD_HOC_COMMAND: "Ad Hoc Command",
        }[self]


class EnvironmentConfig(BaseModel):
    """Environment configuration for AWX/AAP/Tower (no secrets)."""

    env_id: UUID = Field(default_factory=uuid4)
    name: str = Field(..., min_length=1, max_length=100)
    base_url: HttpUrl
    platform_type: PlatformType = PlatformType.AWX  # Default to AWX for backward compatibility
    verify_ssl: bool = True
    is_default: bool = False
    
    # Optional defaults
    default_organization: Optional[str] = None
    default_project: Optional[str] = None
    default_inventory: Optional[str] = None
    
    # Allowlists
    allowed_job_templates: list[str] = Field(default_factory=list)
    allowed_inventories: list[str] = Field(default_factory=list)
    
    # Metadata
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        """Validate environment name."""
        if not v.replace("-", "").replace("_", "").isalnum():
            raise ValueError("Name must be alphanumeric with hyphens/underscores only")
        return v

    class Config:
        """Pydantic config."""
        
        json_encoders = {
            datetime: lambda v: v.isoformat(),
            UUID: lambda v: str(v),
        }


class CredentialType(str, Enum):
    """Type of credential."""

    PASSWORD = "password"
    TOKEN = "token"


class JobTemplate(BaseModel):
    """AWX job template."""

    id: int
    name: str
    description: Optional[str] = None
    job_type: str
    inventory: Optional[int] = None
    project: int
    playbook: str
    extra_vars: dict[str, Any] = Field(default_factory=dict)


class Project(BaseModel):
    """AWX project."""

    id: int
    name: str
    description: Optional[str] = None
    scm_type: Optional[str] = None
    scm_url: Optional[str] = None
    scm_branch: Optional[str] = None
    status: Optional[str] = None


class Inventory(BaseModel):
    """AWX inventory."""

    id: int
    name: str
    description: Optional[str] = None
    organization: Optional[int] = None
    total_hosts: int = 0
    hosts_with_active_failures: int = 0


class Job(BaseModel):
    """AWX unified job (playbook job, project/inventory update, workflow, system job, ad hoc command)."""

    id: int
    name: str
    status: JobStatus
    job_template: Optional[int] = None
    inventory: Optional[int] = None
    project: Optional[int] = None
    playbook: str = ""
    extra_vars: dict[str, Any] = Field(default_factory=dict)
    started: Optional[datetime] = None
    finished: Optional[datetime] = None
    elapsed: Optional[float] = None
    artifacts: dict[str, Any] = Field(default_factory=dict)

    # Unified job extensions (backward compatible defaults)
    resource_type: JobResourceType = JobResourceType.JOB
    unified_job_type: Optional[str] = None
    description: Optional[str] = None
    created: Optional[datetime] = None
    launched_by: Optional[str] = None
    failed: Optional[bool] = None
    job_explanation: Optional[str] = None
    launch_type: Optional[str] = None
    limit: Optional[str] = None
    verbosity: Optional[int] = None

    # Type specific identifiers
    project_update: Optional[int] = None
    inventory_update: Optional[int] = None
    workflow_job: Optional[int] = None
    system_job_template: Optional[int] = None
    ad_hoc_command: Optional[int] = None
    inventory_source: Optional[int] = None
    workflow_job_template: Optional[int] = None
    module_name: Optional[str] = None
    module_args: Optional[str] = None

    @property
    def type_label(self) -> str:
        """Human readable resource type label."""
        return self.resource_type.label


class JobEvent(BaseModel):
    """AWX job event."""

    id: int
    event: str
    event_level: int
    failed: bool
    changed: bool
    task: Optional[str] = None
    play: Optional[str] = None
    role: Optional[str] = None
    host: Optional[str] = None
    stdout: Optional[str] = None
    stderr: Optional[str] = None
    event_data: dict[str, Any] = Field(default_factory=dict)
    job_id: int | None = None


class FailureAnalysis(BaseModel):
    """Analysis of job failure."""

    job_id: int
    category: FailureCategory
    task_name: Optional[str] = None
    play_name: Optional[str] = None
    role_name: Optional[str] = None
    file_path: Optional[str] = None
    host: Optional[str] = None
    error_message: Optional[str] = None
    stderr: Optional[str] = None
    suggested_fixes: list[str] = Field(default_factory=list)
    failed_events_count: int = 0
    resource_type: JobResourceType = JobResourceType.JOB
    evidence: list[str] = Field(default_factory=list)
    failed_children: list["WorkflowChildFailure"] = Field(default_factory=list)


class WorkflowChildFailure(BaseModel):
    """Failed child job of a workflow job node."""

    node_id: Optional[int] = None
    job_id: int
    resource_type: JobResourceType
    name: Optional[str] = None
    status: Optional[JobStatus] = None
    category: Optional[FailureCategory] = None
    job_explanation: Optional[str] = None
    error_message: Optional[str] = None


class WorkflowNode(BaseModel):
    """Node of a workflow job."""

    id: int
    unified_job_template: Optional[int] = None
    job_id: Optional[int] = None
    resource_type: Optional[JobResourceType] = None
    status: Optional[JobStatus] = None
    summary_fields: dict[str, Any] = Field(default_factory=dict)


class AuditLog(BaseModel):
    """Audit log entry."""

    timestamp: datetime = Field(default_factory=datetime.utcnow)
    environment: str
    user: str
    action: str
    job_template: Optional[str] = None
    job_id: Optional[int] = None
    success: bool
    error: Optional[str] = None
