"""AWX CLI client using awxkit."""

import asyncio
import json
from typing import Any, Optional

from awx_mcp_server.clients.base import AWXClient
from awx_mcp_server.clients.rest_client import RestAWXClient
from awx_mcp_server.domain import (
    AWXClientError,
    EnvironmentConfig,
    Inventory,
    Job,
    JobEvent,
    JobResourceType,
    JobTemplate,
    Project,
    WorkflowNode,
    parse_job_status,
)


class AwxkitClient(AWXClient):
    """AWX client using awxkit CLI."""

    def __init__(
        self,
        config: EnvironmentConfig,
        username: Optional[str],
        secret: str,
        is_token: bool = False,
    ):
        """
        Initialize awxkit client.

        Args:
            config: Environment configuration
            username: Username (for password auth)
            secret: Password or token
            is_token: True if secret is a token
        """
        self.config = config
        self.base_url = str(config.base_url).rstrip("/")
        self.username = username
        self.secret = secret
        self.is_token = is_token

    async def _run_cli(
        self, args: list[str], timeout: int = 30
    ) -> dict[str, Any] | list[dict[str, Any]]:
        """
        Run awxkit CLI command.

        Args:
            args: CLI arguments
            timeout: Command timeout in seconds
        
        Returns:
            Parsed JSON response
        
        Raises:
            AWXClientError: If command fails
        """
        # Build environment with credentials
        env = {
            "TOWER_HOST": self.base_url,
            "TOWER_VERIFY_SSL": "true" if self.config.verify_ssl else "false",
        }
        
        if self.is_token:
            env["TOWER_OAUTH_TOKEN"] = self.secret
        else:
            env["TOWER_USERNAME"] = self.username or ""
            env["TOWER_PASSWORD"] = self.secret
        
        # Build command
        cmd = ["awx", "-f", "json"] + args
        
        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            
            try:
                stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                await process.communicate()
                raise
            if process.returncode != 0:
                raise AWXClientError("awxkit failed; verify the operation in AWX before retrying")
            return json.loads(stdout) if stdout.strip() else {}
        except asyncio.TimeoutError:
            raise AWXClientError("awxkit timed out; verify the operation in AWX before retrying") from None
        except ValueError:
            raise AWXClientError("Invalid awxkit response; verify in AWX before retrying") from None
        except OSError:
            raise AWXClientError("Could not start awxkit") from None

    def _rest_client(self) -> RestAWXClient:
        return RestAWXClient(self.config, self.username, self.secret, self.is_token)

    async def test_connection(self) -> bool:
        """Test connection to AWX."""
        try:
            await self._run_cli(["ping"])
            return True
        except Exception:
            return False

    async def list_job_templates(
        self, name_filter: Optional[str] = None, page: int = 1, page_size: int = 25
    ) -> list[JobTemplate]:
        """List job templates."""
        args = ["job_templates", "list", "--page", str(page), "--page-size", str(page_size)]
        
        if name_filter:
            args.extend(["--name", name_filter])
        
        data = await self._run_cli(args)
        results = data.get("results", []) if isinstance(data, dict) else data
        
        return [
            JobTemplate(
                id=item["id"],
                name=item["name"],
                description=item.get("description"),
                job_type=item.get("job_type", "run"),
                inventory=item.get("inventory"),
                project=item["project"],
                playbook=item["playbook"],
                extra_vars=item.get("extra_vars", {}),
            )
            for item in results
        ]

    async def get_job_template(self, template_id: int) -> JobTemplate:
        """Get job template by ID."""
        data = await self._run_cli(["job_templates", "get", str(template_id)])
        
        return JobTemplate(
            id=data["id"],
            name=data["name"],
            description=data.get("description"),
            job_type=data.get("job_type", "run"),
            inventory=data.get("inventory"),
            project=data["project"],
            playbook=data["playbook"],
            extra_vars=data.get("extra_vars", {}),
        )

    async def list_projects(
        self, name_filter: Optional[str] = None, page: int = 1, page_size: int = 25
    ) -> list[Project]:
        """List projects."""
        args = ["projects", "list", "--page", str(page), "--page-size", str(page_size)]
        
        if name_filter:
            args.extend(["--name", name_filter])
        
        data = await self._run_cli(args)
        results = data.get("results", []) if isinstance(data, dict) else data
        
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
            for item in results
        ]

    async def get_project(self, project_id: int) -> Project:
        """Get project by ID."""
        data = await self._run_cli(["projects", "get", str(project_id)])
        
        return Project(
            id=data["id"],
            name=data["name"],
            description=data.get("description"),
            scm_type=data.get("scm_type"),
            scm_url=data.get("scm_url"),
            scm_branch=data.get("scm_branch"),
            status=data.get("status"),
        )

    async def update_project(self, project_id: int, wait: bool = True) -> dict[str, Any]:
        """Submit a project sync once and use the shared polling contract."""
        async with self._rest_client() as client:
            return await client.update_project(project_id, wait)

    async def list_inventories(
        self, name_filter: Optional[str] = None, page: int = 1, page_size: int = 25
    ) -> list[Inventory]:
        """List inventories."""
        args = ["inventory", "list", "--page", str(page), "--page-size", str(page_size)]
        
        if name_filter:
            args.extend(["--name", name_filter])
        
        data = await self._run_cli(args)
        results = data.get("results", []) if isinstance(data, dict) else data
        
        return [
            Inventory(
                id=item["id"],
                name=item["name"],
                description=item.get("description"),
                organization=item.get("organization"),
                total_hosts=item.get("total_hosts", 0),
                hosts_with_active_failures=item.get("hosts_with_active_failures", 0),
            )
            for item in results
        ]

    async def launch_job(
        self,
        template_id: int,
        extra_vars: Optional[dict[str, Any]] = None,
        limit: Optional[str] = None,
        tags: Optional[list[str]] = None,
        skip_tags: Optional[list[str]] = None,
    ) -> Job:
        """Launch job from template."""
        args = ["job_templates", "launch", str(template_id)]
        
        if extra_vars:
            args.extend(["--extra-vars", json.dumps(extra_vars)])
        if limit:
            args.extend(["--limit", limit])
        if tags:
            args.extend(["--job-tags", ",".join(tags)])
        if skip_tags:
            args.extend(["--skip-tags", ",".join(skip_tags)])
        
        data = await self._run_cli(args)
        return self._parse_job(data if isinstance(data, dict) else {})

    async def get_job(
        self, job_id: int, resource_type: Optional[JobResourceType | str] = None
    ) -> Job:
        """Get unified job metadata through the controller API."""
        async with self._rest_client() as client:
            return await client.get_job(job_id, resource_type)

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
        """List unified or playbook jobs with controller-supported filters."""
        async with self._rest_client() as client:
            return await client.list_jobs(status, created_after, job_template_id, page, page_size,
                                          resource_type, all_types)

    async def cancel_job(self, job_id: int) -> dict[str, Any]:
        """Cancel running job."""
        data = await self._run_cli(["jobs", "cancel", str(job_id)])
        return data if isinstance(data, dict) else {}

    async def get_job_stdout(
        self,
        job_id: int,
        format: str = "txt",
        tail_lines: Optional[int] = None,
        resource_type: Optional[JobResourceType | str] = None,
    ) -> str:
        async with self._rest_client() as client:
            return await client.get_job_stdout(job_id, format, tail_lines, resource_type)

    async def get_job_events(
        self,
        job_id: int,
        failed_only: bool = False,
        page: int = 1,
        page_size: int = 100,
        resource_type: Optional[JobResourceType | str] = None,
    ) -> list[JobEvent]:
        async with self._rest_client() as client:
            return await client.get_job_events(job_id, failed_only, page, page_size, resource_type)

    async def get_job_workflow_nodes(self, workflow_job_id: int) -> list[WorkflowNode]:
        async with self._rest_client() as client:
            return await client.get_job_workflow_nodes(workflow_job_id)

    def _parse_job(
        self, data: dict[str, Any], resource_type: Optional[JobResourceType] = None
    ) -> Job:
        """Parse job from CLI output."""
        from datetime import datetime
        
        def _parse_dt(value: Any) -> Any:
            if not value or not isinstance(value, str):
                return None
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            except Exception:
                return None
        
        extra_vars = data.get("extra_vars", {})
        if not isinstance(extra_vars, dict):
            extra_vars = {}
        
        return Job(
            id=data["id"],
            name=data.get("name", ""),
            status=parse_job_status(data.get("status")),
            job_template=data.get("job_template"),
            inventory=data.get("inventory"),
            project=data.get("project"),
            playbook=data.get("playbook", "") or "",
            extra_vars=extra_vars,
            started=_parse_dt(data.get("started")),
            finished=_parse_dt(data.get("finished")),
            elapsed=data.get("elapsed"),
            artifacts=data.get("artifacts", {}) or {},
            resource_type=resource_type or JobResourceType.JOB,
            unified_job_type=data.get("type"),
            description=data.get("description"),
            created=_parse_dt(data.get("created")),
            failed=data.get("failed"),
            job_explanation=data.get("job_explanation"),
        )
