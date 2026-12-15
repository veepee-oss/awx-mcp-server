"""AWX REST API client implementation."""

import asyncio
import json
import re
import time
from datetime import datetime
from typing import Any, Optional

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from awx_mcp_server.clients.base import AWXClient
from awx_mcp_server.clients.job_resolver import (
    JobEndpoints,
    UnknownJobResourceTypeError,
    collection_endpoint,
    get_endpoints,
    parse_resource_type,
    resource_type_from_payload,
    unified_jobs_endpoint,
    unified_jobs_filter_for,
)
from awx_mcp_server.domain import (
    AWXAuthenticationError,
    AWXClientError,
    AWXConnectionError,
    AWXPermissionError,
    EnvironmentConfig,
    Inventory,
    Job,
    JobEvent,
    JobNotFoundError,
    JobResourceType,
    JobStatus,
    JobTemplate,
    Project,
    WorkflowNode,
    parse_job_status,
)


class EventPage(list[JobEvent]):
    """List-compatible event page with completeness information."""

    def __init__(self, warnings: list[str] | None = None) -> None:
        super().__init__()
        self.warnings = warnings if warnings is not None else []


class NodePage(list[WorkflowNode]):
    """List-compatible workflow node result with completeness information."""

    def __init__(self) -> None:
        super().__init__()
        self.warnings: list[str] = []


class RestAWXClient(AWXClient):
    """AWX REST API client."""

    def __init__(
        self,
        config: EnvironmentConfig,
        username: Optional[str],
        secret: str,
        is_token: bool = False,
    ):
        """
        Initialize REST client.

        Args:
            config: Environment configuration
            username: Username (for password auth)
            secret: Password or token
            is_token: True if secret is a token
        """
        self.config = config
        self._secret = secret
        self.base_url = str(config.base_url).rstrip("/")
        
        # Setup auth. Token authentication takes precedence when both are set.
        self.auth = None
        self.headers: dict[str, str] = {}
        if is_token:
            self.headers = {"Authorization": f"Bearer {secret}"}
        elif username:
            # Native HTTP Basic authentication (AWX, AAP and Tower all support it)
            self.auth = httpx.BasicAuth(username, secret)
        else:
            raise AWXAuthenticationError("AWX Basic authentication requires a username")
        
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            auth=self.auth,
            headers=self.headers,
            verify=config.verify_ssl,
            timeout=30.0,
            follow_redirects=False,
        )

    async def __aenter__(self) -> "RestAWXClient":
        """Async context manager entry."""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        """Async context manager exit."""
        await self.client.aclose()

    def _parse_extra_vars(self, extra_vars: Any) -> dict[str, Any]:
        """
        Parse extra_vars field from AWX API.
        
        Args:
            extra_vars: Extra vars value (can be dict, string, or empty)
        
        Returns:
            Parsed dictionary
        """
        if isinstance(extra_vars, dict):
            return extra_vars
        if isinstance(extra_vars, str):
            if extra_vars.strip():
                try:
                    return json.loads(extra_vars)
                except json.JSONDecodeError:
                    return {}
        return {}

    async def _request(self, method: str, endpoint: str, **kwargs: Any) -> dict[str, Any]:
        if method == "GET":
            return await self._read_json(endpoint, **kwargs)
        return await self._request_json(method, endpoint, **kwargs)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(AWXConnectionError),
        reraise=True,
    )
    async def _read_json(self, endpoint: str, **kwargs: Any) -> dict[str, Any]:
        return await self._request_json("GET", endpoint, **kwargs)

    @staticmethod
    def _check_status(response: httpx.Response) -> None:
        code = response.status_code
        if code == 401:
            raise AWXAuthenticationError("AWX authentication failed")
        if code == 403:
            raise AWXPermissionError("AWX permission denied")
        if code == 404:
            raise JobNotFoundError("AWX resource not found")
        if not response.is_success:
            raise AWXClientError(f"AWX returned HTTP {code}")

    async def _request_json(self, method: str, endpoint: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = await self.client.request(method, endpoint, **kwargs)
        except httpx.TransportError as exc:
            message = "AWX request timed out" if isinstance(exc, httpx.TimeoutException) else "AWX connection failed"
            if method != "GET":
                message += "; operation outcome may be unknown; verify in AWX before retrying"
            raise AWXConnectionError(message) from None
        self._check_status(response)
        try:
            data = response.json()
        except ValueError:
            raise AWXClientError("AWX returned invalid JSON") from None
        if not isinstance(data, dict):
            raise AWXClientError("AWX returned an unexpected response shape")
        return data

    async def test_connection(self) -> bool:
        """Test connection to AWX."""
        try:
            await self._request("GET", "/api/v2/ping/")
            return True
        except Exception:
            return False
    
    # Authentication & General Info
    
    async def get_me(self) -> dict[str, Any]:
        """Get current user information."""
        return await self._request("GET", "/api/v2/me/")
    
    async def get_config(self) -> dict[str, Any]:
        """Get AWX system configuration."""
        return await self._request("GET", "/api/v2/config/")
    
    async def get_dashboard(self) -> dict[str, Any]:
        """Get AWX dashboard data."""
        return await self._request("GET", "/api/v2/dashboard/")
    
    async def get_settings(self) -> dict[str, Any]:
        """Get AWX settings."""
        return await self._request("GET", "/api/v2/settings/")
    
    async def request_auth_token(self) -> dict[str, Any]:
        """Request authentication token."""
        return await self._request("POST", "/api/v2/authtoken/")
    
    # Organizations
    
    async def list_organizations(
        self, name_filter: Optional[str] = None, page: int = 1, page_size: int = 25
    ) -> list[dict[str, Any]]:
        """List organizations."""
        params = {"page": page, "page_size": page_size}
        if name_filter:
            params["name__icontains"] = name_filter
        
        data = await self._request("GET", "/api/v2/organizations/", params=params)
        return data.get("results", [])
    
    async def get_organization(self, org_id: int) -> dict[str, Any]:
        """Get organization by ID."""
        return await self._request("GET", f"/api/v2/organizations/{org_id}/")
    
    # Credentials
    
    async def list_credential_types(
        self, page: int = 1, page_size: int = 25
    ) -> list[dict[str, Any]]:
        """List credential types."""
        params = {"page": page, "page_size": page_size}
        data = await self._request("GET", "/api/v2/credential_types/", params=params)
        return data.get("results", [])
    
    async def get_credential_type(self, cred_type_id: int) -> dict[str, Any]:
        """Get credential type by ID."""
        return await self._request("GET", f"/api/v2/credential_types/{cred_type_id}/")
    
    async def list_credentials(
        self, name_filter: Optional[str] = None, page: int = 1, page_size: int = 25
    ) -> list[dict[str, Any]]:
        """List credentials."""
        params = {"page": page, "page_size": page_size}
        if name_filter:
            params["name__icontains"] = name_filter
        
        data = await self._request("GET", "/api/v2/credentials/", params=params)
        return data.get("results", [])
    
    async def get_credential(self, cred_id: int) -> dict[str, Any]:
        """Get credential by ID."""
        return await self._request("GET", f"/api/v2/credentials/{cred_id}/")
    
    async def create_credential(
        self,
        name: str,
        credential_type: int,
        organization: int,
        inputs: dict[str, Any],
        description: str = "",
    ) -> dict[str, Any]:
        """Create credential."""
        payload = {
            "name": name,
            "credential_type": credential_type,
            "organization": organization,
            "inputs": inputs,
            "description": description,
        }
        return await self._request("POST", "/api/v2/credentials/", json=payload)
    
    async def delete_credential(self, cred_id: int) -> None:
        """Delete credential."""
        await self.client.request("DELETE", f"/api/v2/credentials/{cred_id}/")

    async def list_job_templates(
        self, name_filter: Optional[str] = None, page: int = 1, page_size: int = 25
    ) -> list[JobTemplate]:
        """List job templates."""
        params = {"page": page, "page_size": page_size}
        if name_filter:
            params["name__icontains"] = name_filter
        
        data = await self._request("GET", "/api/v2/job_templates/", params=params)
        
        templates = []
        for item in data.get("results", []):
            templates.append(JobTemplate(
                id=item["id"],
                name=item["name"],
                description=item.get("description"),
                job_type=item.get("job_type", "run"),
                inventory=item.get("inventory"),
                project=item["project"],
                playbook=item["playbook"],
                extra_vars=self._parse_extra_vars(item.get("extra_vars", {})),
            ))
        
        return templates

    async def get_job_template(self, template_id: int) -> JobTemplate:
        """Get job template by ID."""
        data = await self._request("GET", f"/api/v2/job_templates/{template_id}/")
        
        return JobTemplate(
            id=data["id"],
            name=data["name"],
            description=data.get("description"),
            job_type=data.get("job_type", "run"),
            inventory=data.get("inventory"),
            project=data["project"],
            playbook=data["playbook"],
            extra_vars=self._parse_extra_vars(data.get("extra_vars", {})),
        )
    
    async def create_job_template(
        self,
        name: str,
        inventory: int,
        project: int,
        playbook: str,
        job_type: str = "run",
        description: str = "",
        extra_vars: Optional[dict] = None,
        limit: Optional[str] = None,
    ) -> JobTemplate:
        """Create job template."""
        payload = {
            "name": name,
            "inventory": inventory,
            "project": project,
            "playbook": playbook,
            "job_type": job_type,
            "description": description,
        }
        if extra_vars:
            payload["extra_vars"] = json.dumps(extra_vars)
        if limit:
            payload["limit"] = limit
        
        data = await self._request("POST", "/api/v2/job_templates/", json=payload)
        return JobTemplate(
            id=data["id"],
            name=data["name"],
            description=data.get("description"),
            job_type=data.get("job_type", "run"),
            inventory=data.get("inventory"),
            project=data["project"],
            playbook=data["playbook"],
            extra_vars=self._parse_extra_vars(data.get("extra_vars", {})),
        )
    
    async def delete_job_template(self, template_id: int) -> None:
        """Delete job template."""
        await self.client.request("DELETE", f"/api/v2/job_templates/{template_id}/")
    
    async def add_credential_to_template(self, template_id: int, credential_id: int) -> dict[str, Any]:
        """Add credential to job template."""
        payload = {"id": credential_id}
        return await self._request(
            "POST", f"/api/v2/job_templates/{template_id}/credentials/", json=payload
        )
    
    async def get_job_template_launch_info(self, template_id: int) -> dict[str, Any]:
        """Get job template launch details."""
        return await self._request("GET", f"/api/v2/job_templates/{template_id}/launch/")

    async def list_projects(
        self, name_filter: Optional[str] = None, page: int = 1, page_size: int = 25
    ) -> list[Project]:
        """List projects."""
        params = {"page": page, "page_size": page_size}
        if name_filter:
            params["name__icontains"] = name_filter
        
        data = await self._request("GET", "/api/v2/projects/", params=params)
        
        return [
            Project(
                id=item["id"],
                name=item["name"],
                description=item.get("description"),
                scm_type=item.get("scm_type"),
                scm_url=item.get("scm_url"),
                scm_branch=item.get("scm_branch"),
                status=item.get("status"),
            )
            for item in data.get("results", [])
        ]

    async def get_project(self, project_id: int) -> Project:
        """Get project by ID."""
        data = await self._request("GET", f"/api/v2/projects/{project_id}/")
        
        return Project(
            id=data["id"],
            name=data["name"],
            description=data.get("description"),
            scm_type=data.get("scm_type"),
            scm_url=data.get("scm_url"),
            scm_branch=data.get("scm_branch"),
            status=data.get("status"),
        )
    
    async def create_project(
        self,
        name: str,
        organization: int,
        scm_type: str = "git",
        scm_url: Optional[str] = None,
        scm_branch: str = "main",
        description: str = "",
    ) -> Project:
        """Create project."""
        payload = {
            "name": name,
            "organization": organization,
            "scm_type": scm_type,
            "description": description,
        }
        if scm_url:
            payload["scm_url"] = scm_url
            payload["scm_branch"] = scm_branch
        
        data = await self._request("POST", "/api/v2/projects/", json=payload)
        return Project(
            id=data["id"],
            name=data["name"],
            description=data.get("description"),
            scm_type=data.get("scm_type"),
            scm_url=data.get("scm_url"),
            scm_branch=data.get("scm_branch"),
            status=data.get("status"),
        )
    
    async def delete_project(self, project_id: int) -> None:
        """Delete project."""
        await self.client.request("DELETE", f"/api/v2/projects/{project_id}/")

    async def update_project(self, project_id: int, wait: bool = True) -> dict[str, Any]:
        """Update project from SCM.

        When ``wait`` is True the project update resource is polled until it
        reaches a terminal status and the final update payload is returned,
        so callers see the actual final status instead of the initial
        "pending"/"waiting" response.  The final payload keeps ``id`` and all
        fields of the launch response (backward compatible).
        """
        data = await self._request("POST", f"/api/v2/projects/{project_id}/update/")
        if not wait:
            return data
        update_id = data.get("id") or data.get("project_update")
        if not isinstance(update_id, int) or isinstance(update_id, bool) or update_id <= 0:
            raise AWXClientError("AWX did not return a project update ID; verify in AWX before retrying")
        terminal = {"successful", "failed", "error", "canceled"}
        if data.get("status") in terminal:
            return data
        deadline = time.monotonic() + 60
        for _ in range(60):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                status_data = await asyncio.wait_for(
                    self._request("GET", get_endpoints(JobResourceType.PROJECT_UPDATE, update_id).item),
                    timeout=remaining,
                )
            except (asyncio.TimeoutError, AWXConnectionError):
                break
            if status_data.get("status") in terminal:
                return {**data, **status_data}
            await asyncio.sleep(min(1, max(0, deadline - time.monotonic())))
        raise AWXConnectionError(f"Polling project update {update_id} timed out; check its status before retrying")

    async def list_inventories(
        self, name_filter: Optional[str] = None, page: int = 1, page_size: int = 25
    ) -> list[Inventory]:
        """List inventories."""
        params = {"page": page, "page_size": page_size}
        if name_filter:
            params["name__icontains"] = name_filter
        
        data = await self._request("GET", "/api/v2/inventories/", params=params)
        
        return [
            Inventory(
                id=item["id"],
                name=item["name"],
                description=item.get("description"),
                organization=item.get("organization"),
                total_hosts=item.get("total_hosts", 0),
                hosts_with_active_failures=item.get("hosts_with_active_failures", 0),
            )
            for item in data.get("results", [])
        ]
    
    async def get_inventory(self, inventory_id: int) -> Inventory:
        """Get inventory by ID."""
        data = await self._request("GET", f"/api/v2/inventories/{inventory_id}/")
        return Inventory(
            id=data["id"],
            name=data["name"],
            description=data.get("description"),
            organization=data.get("organization"),
            total_hosts=data.get("total_hosts", 0),
            hosts_with_active_failures=data.get("hosts_with_active_failures", 0),
        )
    
    async def create_inventory(
        self, name: str, organization: int, description: str = "", variables: Optional[dict] = None
    ) -> Inventory:
        """Create inventory."""
        payload = {
            "name": name,
            "organization": organization,
            "description": description,
        }
        if variables:
            payload["variables"] = json.dumps(variables)
        
        data = await self._request("POST", "/api/v2/inventories/", json=payload)
        return Inventory(
            id=data["id"],
            name=data["name"],
            description=data.get("description"),
            organization=data.get("organization"),
            total_hosts=data.get("total_hosts", 0),
            hosts_with_active_failures=data.get("hosts_with_active_failures", 0),
        )
    
    async def delete_inventory(self, inventory_id: int) -> None:
        """Delete inventory."""
        await self.client.request("DELETE", f"/api/v2/inventories/{inventory_id}/")
    
    async def list_inventory_groups(
        self, inventory_id: int, page: int = 1, page_size: int = 25
    ) -> list[dict[str, Any]]:
        """List groups in inventory."""
        params = {"page": page, "page_size": page_size}
        data = await self._request("GET", f"/api/v2/inventories/{inventory_id}/groups/", params=params)
        return data.get("results", [])
    
    async def create_inventory_group(
        self, inventory_id: int, name: str, description: str = "", variables: Optional[dict] = None
    ) -> dict[str, Any]:
        """Create group in inventory."""
        payload = {"name": name, "description": description}
        if variables:
            payload["variables"] = json.dumps(variables)
        
        return await self._request("POST", f"/api/v2/inventories/{inventory_id}/groups/", json=payload)
    
    async def delete_inventory_group(self, group_id: int) -> None:
        """Delete inventory group."""
        await self.client.request("DELETE", f"/api/v2/groups/{group_id}/")
    
    async def list_inventory_hosts(
        self, inventory_id: int, page: int = 1, page_size: int = 25
    ) -> list[dict[str, Any]]:
        """List hosts in inventory."""
        params = {"page": page, "page_size": page_size}
        data = await self._request("GET", f"/api/v2/inventories/{inventory_id}/hosts/", params=params)
        return data.get("results", [])
    
    async def create_inventory_host(
        self, inventory_id: int, name: str, description: str = "", variables: Optional[dict] = None
    ) -> dict[str, Any]:
        """Create host in inventory."""
        payload = {"name": name, "description": description}
        if variables:
            payload["variables"] = json.dumps(variables)
        
        return await self._request("POST", f"/api/v2/inventories/{inventory_id}/hosts/", json=payload)
    
    async def delete_inventory_host(self, host_id: int) -> None:
        """Delete inventory host."""
        await self.client.request("DELETE", f"/api/v2/hosts/{host_id}/")

    async def launch_job(
        self,
        template_id: int,
        extra_vars: Optional[dict[str, Any]] = None,
        limit: Optional[str] = None,
        tags: Optional[list[str]] = None,
        skip_tags: Optional[list[str]] = None,
    ) -> Job:
        """Launch job from template."""
        payload: dict[str, Any] = {}
        
        if extra_vars:
            payload["extra_vars"] = extra_vars
        if limit:
            payload["limit"] = limit
        if tags:
            payload["job_tags"] = ",".join(tags)
        if skip_tags:
            payload["skip_tags"] = ",".join(skip_tags)
        
        data = await self._request(
            "POST", f"/api/v2/job_templates/{template_id}/launch/", json=payload
        )
        
        return self._parse_job(data)

    # ------------------------------------------------------------------
    # Unified jobs
    # ------------------------------------------------------------------

    def _normalize_resource_type(
        self, resource_type: Optional[JobResourceType | str]
    ) -> Optional[JobResourceType]:
        """Validate an optional resource type argument."""
        if resource_type is None:
            return None
        try:
            return parse_resource_type(resource_type)
        except UnknownJobResourceTypeError as exc:
            raise AWXClientError(str(exc)) from exc

    async def _discover_job(self, job_id: int) -> dict[str, Any] | None:
        """Return the exact unified list row, or None if the route does not exist."""
        if int(job_id) != job_id or job_id < 1:
            raise AWXClientError("Job ID must be a positive integer")
        job_id = int(job_id)
        try:
            data = await self._request("GET", unified_jobs_endpoint(), params={"id": job_id, "page_size": 2})
        except JobNotFoundError:
            return None
        rows = data.get("results")
        if not isinstance(rows, list):
            raise AWXClientError("AWX unified jobs response is not paginated")
        if not rows and data.get("count") == 0 and not data.get("next"):
            raise JobNotFoundError(f"AWX unified job {job_id} not found")
        if (
            len(rows) != 1 or data.get("count") != 1 or data.get("next")
            or not isinstance(rows[0], dict) or rows[0].get("id") != job_id
        ):
            raise AWXClientError(f"AWX did not return exactly one match for job {job_id}")
        return rows[0]

    async def resolve_job(
        self, job_id: int, resource_type: Optional[JobResourceType | str] = None
    ) -> tuple[Job, JobEndpoints]:
        """Resolve job metadata without fetching its detail twice."""
        requested = self._normalize_resource_type(resource_type)
        if requested is None:
            row = await self._discover_job(job_id)
            if row is not None:
                resolved = resource_type_from_payload(row, required=True)
                return self._parse_job(row, resolved), get_endpoints(resolved, job_id)
        endpoints = get_endpoints(requested or JobResourceType.JOB, job_id)
        data = await self._request("GET", endpoints.item)
        return self._parse_job(data, endpoints.resource_type), endpoints

    async def _resolve_resource_type(self, job_id: int) -> JobResourceType:
        row = await self._discover_job(job_id)
        return JobResourceType.JOB if row is None else resource_type_from_payload(row, required=True)

    async def get_job(
        self, job_id: int, resource_type: Optional[JobResourceType | str] = None
    ) -> Job:
        """Get a job by ID using the unified job resolver."""
        job, _ = await self.resolve_job(job_id, resource_type)
        return job

    async def list_jobs(
        self,
        status: Optional[str] = None,
        created_after: Optional[str] = None,
        job_template_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 25,
        resource_type: Optional[JobResourceType | str] = None,
        all_types: bool = False,
    ) -> list[Job]:
        """List jobs.

        Default behaviour (no ``resource_type``, ``all_types=False``) is the
        historical ``/api/v2/jobs/`` listing.  ``resource_type`` narrows the
        listing to a single resource type.  ``all_types=True`` uses the
        unified jobs endpoint.
        """
        page, page_size = self._pagination(page, page_size)
        resolved_type = self._normalize_resource_type(resource_type)
        if job_template_id is not None and (all_types or resolved_type not in (None, JobResourceType.JOB)):
            raise AWXClientError("job_template_id requires a playbook job listing")
        params: dict[str, Any] = {"page": page, "page_size": page_size, "order_by": "-id"}
        if status:
            params["status"] = status
        if created_after:
            params["created__gt"] = created_after

        if all_types:
            endpoint = unified_jobs_endpoint()
            if resolved_type is not None:
                params.update(unified_jobs_filter_for(resolved_type))
        elif resolved_type is not None:
            endpoint = collection_endpoint(resolved_type)
            if resolved_type == JobResourceType.JOB and job_template_id:
                params["job_template"] = job_template_id
        else:
            endpoint = collection_endpoint(JobResourceType.JOB)
            if job_template_id:
                params["job_template"] = job_template_id

        data = await self._request("GET", endpoint, params=params)
        jobs: list[Job] = []
        for item in data.get("results", [])[:page_size]:
            if all_types:
                item_type = resource_type_from_payload(item, required=True)
            else:
                item_type = resolved_type or JobResourceType.JOB
            jobs.append(self._parse_job(item, resource_type=item_type))
        return jobs

    async def cancel_job(self, job_id: int) -> dict[str, Any]:
        """Cancel running playbook job (unchanged capability scope)."""
        return await self._request("POST", f"/api/v2/jobs/{job_id}/cancel/")
    
    async def delete_job(self, job_id: int) -> None:
        """Delete playbook job (unchanged capability scope)."""
        await self.client.request("DELETE", f"/api/v2/jobs/{job_id}/")

    async def get_job_stdout(
        self,
        job_id: int,
        format: str = "txt",
        tail_lines: Optional[int] = None,
        resource_type: Optional[JobResourceType | str] = None,
    ) -> str:
        """Get job stdout for any supported unified job resource.

        Endpoint resolution is restricted to the explicit mapping in
        ``job_resolver``; no URL is taken from API responses.  Falls back to
        the resource events endpoint when a stdout endpoint returns 404.
        """
        if tail_lines is not None and (int(tail_lines) != tail_lines or tail_lines < 1):
            raise AWXClientError("tail_lines must be a positive integer")
        if tail_lines is not None:
            tail_lines = int(tail_lines)
        requested = self._normalize_resource_type(resource_type)
        resolved = requested or await self._resolve_resource_type(job_id)
        endpoints = get_endpoints(resolved, job_id)
        if resolved == JobResourceType.SYSTEM_JOB:
            detail = await self._request("GET", endpoints.item)
            stdout = detail.get("result_stdout")
            if not isinstance(stdout, str) or not stdout or stdout.startswith("Standard Output too large to display"):
                return await self._stdout_from_events(job_id, resolved, tail_lines)
            return self._bounded_stdout(stdout, tail_lines)
        if endpoints.stdout is None:
            raise AWXClientError(f"Stdout is not supported for {resolved.label} resource {job_id}")
        try:
            response = await self.client.get(endpoints.stdout, params={"format": format})
        except httpx.TransportError:
            raise AWXConnectionError("AWX stdout request failed") from None
        try:
            self._check_status(response)
        except JobNotFoundError:
            return await self._stdout_from_events(job_id, resolved, tail_lines)
        content = response.text
        if "application/json" in response.headers.get("content-type", "").lower():
            try:
                parsed = response.json()
                if isinstance(parsed, dict) and isinstance(parsed.get("content"), str):
                    content = parsed["content"]
            except ValueError:
                pass
        return self._bounded_stdout(content, tail_lines)

    def _redact(self, text: str) -> str:
        if self._secret:
            text = text.replace(self._secret, "[REDACTED]")
        text = re.sub(r"(?i)(https?://)[^\s/@]+@", r"\1[REDACTED]@", text)
        return re.sub(r"(?i)(authorization\s*[:=]\s*(?:basic|bearer)\s+)[^\s]+", r"\1[REDACTED]", text)

    def _bounded_stdout(self, content: str, tail_lines: int | None) -> str:
        content = self._redact(content)
        if tail_lines:
            content = "\n".join(content.splitlines()[-tail_lines:])
        limit = 64_000
        if len(content) > limit:
            if tail_lines:
                return "[AWX output truncated]\n" + content[-limit:]
            return content[:limit] + "\n[AWX output truncated]"
        return content

    async def _stdout_from_events(
        self, job_id: int, resource_type: JobResourceType, tail_lines: Optional[int]
    ) -> str:
        """Build stdout from the events endpoint when stdout is unavailable."""
        if tail_lines:
            events = await self._event_page(job_id, resource_type, False, 1, 100, descending=True)
            ordered = reversed(events)
        else:
            events = await self._event_page(job_id, resource_type, False, 1, 100)
            ordered = iter(events)
        lines = [event.stdout for event in ordered if event.stdout]
        if not lines:
            raise AWXClientError(f"{resource_type.label} {job_id} has no output available")
        content = self._bounded_stdout("\n".join(lines), tail_lines)
        if events.warnings:
            content += "\n[AWX output reconstructed from at most 100 events; additional events exist]"
        return content

    async def get_job_events(
        self,
        job_id: int,
        failed_only: bool = False,
        page: int = 1,
        page_size: int = 100,
        resource_type: Optional[JobResourceType | str] = None,
    ) -> list[JobEvent]:
        """Get one event page; workflow pages are over a bounded child-event stream."""
        page, page_size = self._pagination(page, page_size)
        resolved = self._normalize_resource_type(resource_type) or await self._resolve_resource_type(job_id)
        if resolved != JobResourceType.WORKFLOW_JOB:
            return await self._event_page(job_id, resolved, failed_only, page, page_size)
        from awx_mcp_server.utils.workflow import walk_workflow

        warnings: list[str] = []
        result = EventPage(warnings=warnings)
        start = (page - 1) * page_size
        position = 0
        requests = 0
        async for _, child in walk_workflow(self, job_id, warnings):
            if child.resource_type == JobResourceType.WORKFLOW_JOB:
                continue
            for child_page in range(1, 6):
                if requests >= 25:
                    warnings.append("Workflow event request limit reached; results are partial.")
                    return result
                requests += 1
                try:
                    batch = await self._event_page(child.id, child.resource_type, failed_only, child_page, 100)
                except AWXAuthenticationError:
                    raise
                except AWXClientError:
                    warnings.append(f"Events unavailable for child job {child.id}; results are partial.")
                    break
                for event in batch:
                    if position >= start:
                        if len(result) == page_size:
                            warnings.append("More workflow events are available on the next page.")
                            return result
                        result.append(event)
                    position += 1
                if not batch.warnings:
                    break
            else:
                warnings.append(f"Event page limit reached for child job {child.id}; results are partial.")
        return result

    @staticmethod
    def _pagination(page: int, page_size: int) -> tuple[int, int]:
        if int(page) != page or page < 1 or int(page_size) != page_size or page_size < 1:
            raise AWXClientError("page and page_size must be positive integers")
        return int(page), min(int(page_size), 200)

    async def _event_page(
        self, job_id: int, resource_type: JobResourceType, failed_only: bool,
        page: int, page_size: int, *, descending: bool = False,
    ) -> "EventPage":
        endpoint = get_endpoints(resource_type, job_id).events
        if endpoint is None:
            raise AWXClientError("AWX resource has no event endpoint")
        params = {"page": page, "page_size": page_size, "order_by": "-counter" if descending else "counter"}
        if failed_only:
            params["failed"] = "true"
        data = await self._request("GET", endpoint, params=params)
        events = EventPage()
        rows = data.get("results", [])
        if data.get("next") or len(rows) > page_size:
            events.warnings.append("More AWX events exist; this page is partial.")
        for item in rows[:page_size]:
            event_data = item.get("event_data") or {}
            res = event_data.get("res") if isinstance(event_data, dict) else None
            safe_res = {
                name: self._redact(res[name])[:2000]
                for name in ("msg", "stderr")
                if isinstance(res, dict) and isinstance(res.get(name), str)
            }
            stdout = self._redact(item.get("stdout") or "")
            if len(stdout) > 8000:
                stdout = ("[AWX event output truncated] " + stdout[-8000:] if descending
                          else stdout[:8000] + " [AWX event output truncated]")
            events.append(JobEvent(
                id=item["id"], job_id=job_id, event=item.get("event") or "unknown",
                event_level=item.get("event_level") or 0,
                failed=bool(item.get("failed")), changed=bool(item.get("changed")),
                task=item.get("task"), play=item.get("play"), role=item.get("role"),
                host=item.get("host_name"), stdout=stdout or None,
                stderr=safe_res.get("stderr"), event_data={"res": safe_res} if safe_res else {},
            ))
        return events

    async def get_job_workflow_nodes(self, workflow_job_id: int) -> list[WorkflowNode]:
        return await self.get_workflow_nodes(workflow_job_id)

    async def get_workflow_nodes(self, workflow_job_id: int) -> list[WorkflowNode]:
        """Read bounded node pages from the configured controller, never pagination URLs."""
        endpoint = get_endpoints(JobResourceType.WORKFLOW_JOB, workflow_job_id).workflow_nodes
        assert endpoint is not None
        nodes = NodePage()
        for page in range(1, 6):
            try:
                data = await self._request("GET", endpoint, params={"page": page, "page_size": 25, "order_by": "id"})
            except AWXAuthenticationError:
                raise
            except AWXClientError:
                if page == 1:
                    raise
                nodes.warnings.append(f"Workflow {workflow_job_id} node pagination failed; results are partial.")
                return nodes
            for item in data.get("results", []):
                summary = item.get("summary_fields") or {}
                child = summary.get("job") or {}
                status = child.get("status") or item.get("status")
                try:
                    child_type = resource_type_from_payload(child)
                except UnknownJobResourceTypeError:
                    child_type = None  # Verify the discriminator through unified lookup.
                if len(nodes) >= 50:
                    nodes.warnings.append(f"Workflow {workflow_job_id} node limit reached; results are partial.")
                    return nodes
                nodes.append(WorkflowNode(
                    id=item["id"], unified_job_template=item.get("unified_job_template"),
                    job_id=item.get("job") or child.get("id"), resource_type=child_type,
                    status=JobStatus(status) if isinstance(status, str) and status in JobStatus._value2member_map_ else None,
                ))
            if not data.get("next"):
                return nodes
        nodes.warnings.append(f"Workflow {workflow_job_id} node page limit reached; results are partial.")
        return nodes

    def _parse_job(
        self, data: dict[str, Any], resource_type: Optional[JobResourceType] = None
    ) -> Job:
        """Parse a unified job from an API response.

        Missing fields are tolerated: AWX resource types expose different
        subsets of fields and older versions omit newer ones.
        """
        def _parse_dt(value: Any) -> Optional[datetime]:
            if not value or not isinstance(value, str):
                return None
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            except Exception:
                return None

        resolved_type = resource_type or resource_type_from_payload(data) or JobResourceType.JOB

        # Parse extra_vars - handle both dict and string formats
        extra_vars = data.get("extra_vars", {})
        if isinstance(extra_vars, str):
            try:
                extra_vars = json.loads(extra_vars) if extra_vars else {}
            except (json.JSONDecodeError, ValueError):
                extra_vars = {}
        if not isinstance(extra_vars, dict):
            extra_vars = {}

        status = parse_job_status(data.get("status"))

        summary_fields = data.get("summary_fields") or {}
        launched_by = None
        launched_by_info = summary_fields.get("launched_by") or {}
        if isinstance(launched_by_info, dict):
            launched_by = launched_by_info.get("name")
        if not launched_by:
            launched_by = data.get("launched_by")
        if not isinstance(launched_by, str):
            launched_by = None

        name = data.get("name")
        if name is None:
            # Workflow jobs and ad hoc commands name may be missing.
            adhoc = summary_fields.get("inventory") or {}
            name = (
                data.get("module_name")
                or (f"Workflow job #{data.get('id')}" if resolved_type == JobResourceType.WORKFLOW_JOB else "")
                or adhoc.get("name", "")
                or ""
            )

        artifacts = data.get("artifacts") or {}
        if not isinstance(artifacts, dict):
            artifacts = {}

        return Job(
            id=data["id"],
            name=name,
            status=status,
            job_template=data.get("job_template"),
            inventory=data.get("inventory"),
            project=data.get("project"),
            playbook=data.get("playbook", "") or "",
            extra_vars=extra_vars,
            started=_parse_dt(data.get("started")),
            finished=_parse_dt(data.get("finished")),
            elapsed=data.get("elapsed"),
            artifacts=artifacts,
            resource_type=resolved_type,
            unified_job_type=data.get("type"),
            description=data.get("description"),
            created=_parse_dt(data.get("created")),
            launched_by=launched_by,
            failed=data.get("failed"),
            job_explanation=self._redact(data["job_explanation"])[:2000] if data.get("job_explanation") else None,
            launch_type=data.get("launch_type"),
            limit=data.get("limit"),
            verbosity=data.get("verbosity"),
            project_update=data.get("project_update"),
            inventory_update=data.get("inventory_update"),
            workflow_job=data.get("workflow_job"),
            system_job_template=data.get("system_job_template"),
            ad_hoc_command=data.get("ad_hoc_command"),
            inventory_source=data.get("inventory_source"),
            workflow_job_template=data.get("workflow_job_template"),
            module_name=data.get("module_name"),
            module_args=data.get("module_args"),
        )
