"""AWX REST API client implementation."""

import asyncio
import json
from datetime import datetime
from typing import Any, Optional

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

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
)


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
        self.base_url = str(config.base_url).rstrip("/")
        
        # Setup auth. Token authentication takes precedence when both are set.
        self.auth = None
        self.headers: dict[str, str] = {}
        if is_token:
            self.headers = {"Authorization": f"Bearer {secret}"}
        elif username:
            # Native HTTP Basic authentication (AWX, AAP and Tower all support it)
            self.auth = httpx.BasicAuth(username, secret)
        elif secret:
            # Token provided without an explicit auth flag: use bearer auth
            self.headers = {"Authorization": f"Bearer {secret}"}
        
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            auth=self.auth,
            headers=self.headers,
            verify=config.verify_ssl,
            timeout=30.0,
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

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type((AWXConnectionError, httpx.TransportError)),
        reraise=True,
    )
    async def _request(
        self, method: str, endpoint: str, **kwargs: Any
    ) -> dict[str, Any]:
        """
        Make HTTP request with retry logic.

        Args:
            method: HTTP method
            endpoint: API endpoint
            **kwargs: Additional request arguments
        
        Returns:
            Response JSON
        
        Raises:
            AWXAuthenticationError: Authentication failed
            AWXConnectionError: Connection failed
            AWXClientError: Other client errors
        """
        from awx_mcp_server.utils import get_logger
        logger = get_logger(__name__)
        
        try:
            response = await self.client.request(method, endpoint, **kwargs)
            
            if response.status_code == 401:
                # Never treat an authentication failure as a missing resource.
                raise AWXAuthenticationError("Authentication failed")
            elif response.status_code == 403:
                raise AWXPermissionError("Permission denied")
            elif response.status_code == 404:
                error_detail = response.text
                try:
                    error_json = response.json()
                    error_detail = error_json.get("detail", error_detail)
                except Exception:
                    pass
                logger.error(f"AWX API 404 on {endpoint}: {error_detail}")
                raise JobNotFoundError(f"Resource not found: {endpoint} - {error_detail}")
            elif response.status_code >= 400:
                error_detail = response.text
                try:
                    error_json = response.json()
                    error_detail = error_json.get("detail", error_detail)
                except Exception:
                    pass
                logger.error(f"AWX API error {response.status_code} on {endpoint}: {error_detail}")
                raise AWXClientError(f"API error {response.status_code}: {error_detail}")
            
            return response.json()
        except httpx.ConnectError as e:
            logger.error(f"Connection error to {endpoint}: {e}")
            raise AWXConnectionError(f"Failed to connect to AWX: {e}")
        except httpx.TimeoutException as e:
            logger.error(f"Timeout on {endpoint}: {e}")
            raise AWXConnectionError(f"Request timeout: {e}")
        except (AWXAuthenticationError, AWXConnectionError, AWXClientError):
            raise
        except Exception as e:
            logger.error(f"Unexpected error on {endpoint}: {e}")
            raise AWXClientError(f"Request failed: {e}")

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
        if not wait or "id" not in data:
            return data

        update_id = data["id"]
        status_data: dict[str, Any] = data
        terminal = {"successful", "failed", "error", "canceled"}
        for _ in range(60):
            status_data = await self._request("GET", f"/api/v2/project_updates/{update_id}/")
            status = status_data.get("status")
            if status in terminal:
                break
            await asyncio.sleep(1)

        # Merge so existing callers that rely on launch fields keep working.
        merged = dict(data)
        merged.update(status_data)
        return merged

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

    async def resolve_job(
        self, job_id: int, resource_type: Optional[JobResourceType | str] = None
    ) -> tuple[Job, JobEndpoints]:
        """Resolve and fetch a unified job resource.

        When ``resource_type`` is omitted the unified jobs API is queried first
        to determine the actual type of the resource.  If the unified endpoint
        is unavailable (older AWX/AAP/Tower releases), the configured primary
        resource type (playbook job for backward compatibility) is used.
        """
        requested = self._normalize_resource_type(resource_type)

        resolved: Optional[JobResourceType] = requested
        if resolved is None:
            resolved = await self._resolve_resource_type(job_id)

        endpoints = get_endpoints(resolved, job_id)
        data = await self._request("GET", endpoints.item)
        job = self._parse_job(data, resource_type=resolved)
        return job, endpoints

    async def _resolve_resource_type(self, job_id: int) -> JobResourceType:
        """Resolve the resource type of a unified job ID.

        Only 404 from the unified jobs endpoint falls back to the regular
        jobs endpoint.  Authentication, permission, connection and timeout
        errors are propagated unchanged.
        """
        try:
            data = await self._request("GET", f"/api/v2/unified_jobs/{job_id}/")
        except JobNotFoundError:
            # Unified jobs endpoint did not find the resource: preserve the
            # historical behaviour and consult the regular jobs endpoint.
            data = await self._request("GET", f"/api/v2/jobs/{job_id}/")
            return JobResourceType.JOB

        resolved = resource_type_from_payload(data)
        if resolved is None:
            # A unified job with no type discriminator is a regular job.
            return JobResourceType.JOB
        return resolved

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
        resource_type: Optional[JobResourceType | str | str] = None,
        all_types: bool = False,
    ) -> list[Job]:
        """List jobs.

        Default behaviour (no ``resource_type``, ``all_types=False``) is the
        historical ``/api/v2/jobs/`` listing.  ``resource_type`` narrows the
        listing to a single resource type.  ``all_types=True`` uses the
        unified jobs endpoint.
        """
        resolved_type = self._normalize_resource_type(resource_type)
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
        for item in data.get("results", []):
            if all_types:
                item_type = resource_type_from_payload(item) or JobResourceType.JOB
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
        from awx_mcp_server.utils import get_logger

        logger = get_logger(__name__)
        requested = self._normalize_resource_type(resource_type)
        resolved = requested or await self._resolve_resource_type(job_id)
        endpoints = get_endpoints(resolved, job_id)

        endpoint = endpoints.stdout
        if endpoint is None:
            # Resource type has no stdout endpoint: report unsupported.
            raise AWXClientError(
                f"Stdout is not supported for {resolved.label} resource {job_id}"
            )

        params = {"format": format}
        try:
            response = await self.client.request("GET", endpoint, params=params)
        except httpx.TimeoutException as exc:
            raise AWXConnectionError(f"Request timeout: {exc}") from exc
        except httpx.HTTPError as exc:
            raise AWXConnectionError(f"Network error fetching {resolved.label} {job_id} output: {exc}") from exc

        status_code = response.status_code
        response_text = response.text
        content_type = response.headers.get("content-type", "").lower()

        if status_code == 401:
            raise AWXAuthenticationError("Authentication failed")
        if status_code == 403:
            raise AWXPermissionError(f"Permission denied to access {resolved.label} {job_id} stdout")
        if status_code == 404:
            return await self._stdout_from_events(job_id, resolved, tail_lines)
        if status_code >= 400:
            error_detail = response_text
            try:
                error_json = json.loads(response_text)
                error_detail = error_json.get("detail", response_text)
            except Exception:
                pass
            raise AWXClientError(
                f"Failed to get {resolved.label} {job_id} stdout (HTTP {status_code}): {error_detail}"
            )

        content = response_text
        if "application/json" in content_type:
            try:
                parsed = json.loads(response_text)
                if isinstance(parsed, dict):
                    content = parsed.get("content", "")
                else:
                    content = str(parsed)
            except json.JSONDecodeError:
                content = response_text

        if tail_lines and content:
            lines = content.split("\n")
            content = "\n".join(lines[-tail_lines:])
        return content

    async def _stdout_from_events(
        self, job_id: int, resource_type: JobResourceType, tail_lines: Optional[int]
    ) -> str:
        """Build stdout from the events endpoint when stdout is unavailable."""
        try:
            events = await self.get_job_events(
                job_id, failed_only=False, page=1, page_size=1000, resource_type=resource_type
            )
        except (AWXAuthenticationError, AWXPermissionError):
            raise
        except Exception as exc:
            raise AWXClientError(
                f"{resource_type.label} {job_id} stdout endpoint unavailable (404) and "
                f"events fallback failed: {exc}"
            ) from exc
        lines = [event.stdout for event in events if event.stdout]
        if not lines:
            raise AWXClientError(
                f"{resource_type.label} {job_id} has no output available (no stdout or events)"
            )
        content = "\n".join(lines)
        if tail_lines:
            content = "\n".join(content.split("\n")[-tail_lines:])
        return content

    async def get_job_events(
        self,
        job_id: int,
        failed_only: bool = False,
        page: int = 1,
        page_size: int = 100,
        resource_type: Optional[JobResourceType | str] = None,
    ) -> list[JobEvent]:
        """Get job events for any supported unified job resource type."""
        requested = self._normalize_resource_type(resource_type)
        resolved = requested or await self._resolve_resource_type(job_id)
        endpoints = get_endpoints(resolved, job_id)

        params = {"page": page, "page_size": page_size, "order_by": "counter"}
        if failed_only:
            params["failed"] = "true"

        endpoint = endpoints.events
        if endpoint is not None:
            data = await self._request("GET", endpoint, params=params)
        else:
            # Workflow jobs expose workflow_events; fall back to children
            # events only if the dedicated endpoint is unavailable.
            data = await self._workflow_events_data(job_id, params)

        return [
            JobEvent(
                id=item["id"],
                event=item["event"],
                event_level=item.get("event_level", 0),
                failed=item.get("failed", False),
                changed=item.get("changed", False),
                task=item.get("task"),
                play=item.get("play"),
                role=item.get("role"),
                host=item.get("host_name"),
                stdout=item.get("stdout"),
                stderr=item.get("event_data", {}).get("res", {}).get("stderr"),
                event_data=item.get("event_data", {}),
            )
            for item in data.get("results", [])
        ]

    async def _workflow_events_data(self, job_id: int, params: dict[str, Any]) -> dict[str, Any]:
        """Collect events for a workflow job from its child jobs."""
        nodes = await self.get_workflow_nodes(job_id)
        results: list[dict[str, Any]] = []
        max_children = 10
        for node in nodes[:max_children]:
            if node.job_id is None or node.resource_type is None:
                continue
            child_endpoints = get_endpoints(node.resource_type, node.job_id)
            if not child_endpoints.events:
                continue
            try:
                data = await self._request("GET", child_endpoints.events, params=params)
            except (AWXAuthenticationError, AWXPermissionError):
                raise
            except Exception:
                continue
            results.extend(data.get("results", []))
            if len(results) >= params.get("page_size", 100):
                break
        return {"results": results}

    async def get_workflow_nodes(self, workflow_job_id: int) -> list[WorkflowNode]:
        """List workflow nodes for a workflow job."""
        endpoints = get_endpoints(JobResourceType.WORKFLOW_JOB, workflow_job_id)
        endpoint = endpoints.workflow_nodes
        if endpoint is None:
            return []
        try:
            data = await self._request("GET", endpoint, params={"page_size": 200})
        except (AWXAuthenticationError, AWXPermissionError, JobNotFoundError):
            raise
        except AWXClientError:
            return []

        nodes: list[WorkflowNode] = []
        for item in data.get("results", []):
            summary = item.get("summary_fields") or {}
            child_info = summary.get("job") or {}
            job_id = item.get("job") or child_info.get("id")
            child_type: Optional[JobResourceType] = None
            child_type_raw = child_info.get("type") or item.get("job_type")
            if child_type_raw:
                try:
                    child_type = parse_resource_type(child_type_raw)
                except UnknownJobResourceTypeError:
                    child_type = None
            status = item.get("status") or child_info.get("status")
            nodes.append(
                WorkflowNode(
                    id=item.get("id", 0),
                    unified_job_template=item.get("unified_job_template"),
                    job_id=job_id,
                    resource_type=child_type,
                    status=JobStatus(status) if status in {s.value for s in JobStatus} else None,
                    summary_fields=summary,
                )
            )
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

        status_value = data.get("status", "unknown")
        try:
            status = JobStatus(status_value)
        except ValueError:
            # Preserve compatibility with unknown status values.
            status = JobStatus.ERROR if data.get("failed") else JobStatus.PENDING

        summary_fields = data.get("summary_fields") or {}
        launched_by = None
        launched_by_info = summary_fields.get("launched_by") or {}
        if isinstance(launched_by_info, dict):
            launched_by = launched_by_info.get("name")
        if not launched_by:
            launched_by = data.get("launched_by")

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
            job_explanation=data.get("job_explanation"),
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
