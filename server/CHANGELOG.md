# Changelog

All notable changes to the AWX MCP Server will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased] - Unified AWX job support

### Added
- **Unified AWX job support**: automatic resolution of unified job resource
  types via `/api/v2/unified_jobs/` for regular jobs, project updates,
  inventory updates, workflow jobs, system jobs and ad hoc commands.
- `JobResourceType` enum and backward-compatible `Job` / `FailureAnalysis`
  domain model extensions (resource type, description, launch info, type
  identifiers, evidence, failed workflow children).
- Centralized unified job resolver with explicit, fixed endpoint mappings
  (`clients/job_resolver.py`).
- Optional `resource_type` filter on `awx_job_get`, `awx_jobs_list`,
  `awx_job_stdout`, `awx_job_events`, `awx_job_failure_summary` and HTTP
  endpoints; existing names, required parameters and default listing behavior
  are preserved.
- Explicit all-types listing mode (`all_types=true`) through the unified jobs
  endpoint.
- Resource-specific stdout and events endpoints (workflow jobs have no
  stdout endpoint and use nodes and child events; system jobs expose inline stdout).
- Workflow diagnostics through workflow nodes and failed child jobs with
  bounded traversal.
- Evidence-based failure classification for SCM synchronization
  (`scm_sync_failure`) and inventory synchronization
  (`inventory_sync_failure`) failures.
- Native HTTP Basic authentication support via `AWX_USERNAME`/`AWX_PASSWORD`,
  `AWX_AUTH_TYPE=basic` and the `X-AWX-Auth-Type` header (token auth remains
  the default when a token is provided).
- Optional native HTTP Basic authentication gate on the `/mcp` endpoint via
  `MCP_BASIC_USERNAME`/`MCP_BASIC_PASSWORD` (or `MCP_BASIC_AUTH` JSON).
- Unit test suite using mocked API responses (`tests/unit/`).

### Fixed
- Unified discovery uses the filtered collection, validates the exact match,
  and reports missing jobs and unsupported resource types without guessing.
- Never replay a write after an ambiguous failure. Project sync polling timeout
  reports the update ID so its status can be checked separately.
- Workflow diagnostics retain available evidence and report partial results.
- Inbound Basic authentication fails closed when configured incorrectly; HTTP
  requests no longer modify process-wide AWX credentials.
- Project update polling with `wait=True` now returns the actual final status
  (merged with the launch response for backward compatibility).
- Permanent HTTP errors (401/403/404) are no longer retried; authentication
  and permission errors are no longer reported as missing resources.
- Environment variable logging no longer exposes credential values.

### Security
- Unified job capabilities are read-only; cancellation, deletion and launch
  endpoints remain limited to regular playbook jobs.
- Endpoint resolution is restricted to explicit known resource paths on the
  configured AWX instance; no URLs from API responses are followed.
- TLS verification and environment isolation are preserved.

## [1.2.0] - 2026-02-22

### Added
- **Production Readiness**: Comprehensive production deployment documentation
  - Production readiness checklist and feature assessment
  - Performance characteristics and benchmarks
  - High availability setup with Kubernetes examples
  - Security guidelines by environment type
  
- **Multi-Environment Support**: Complete guide for managing multiple AWX/AAP environments
  - Configuration examples for Local, Dev, Staging, and Production environments
  - Environment switching via Copilot Chat dropdown
  - Environment-specific security best practices
  - Transaction logging with environment context
  
- **Comprehensive Documentation Structure**:
  - New `/docs` folder with organized documentation
  - `MULTI_ENVIRONMENT_SETUP.md` - Multi-environment configuration guide
  - `PRODUCTION_READINESS.md` - Production deployment checklist
  - `LOGGING.md` - Logging and monitoring architecture
  - `ENDPOINT_CLEANUP.md` - API cleanup strategy and rationale
  - `docs/README.md` - Documentation index and navigation
  - `PRODUCTION_READY_SUMMARY.md` - Quick reference summary
  
- **Logging & Monitoring Enhancements**:
  - Documented structured JSON logging with all transaction details
  - Prometheus metrics integration guide
  - ELK Stack and Splunk integration examples
  - Alerting rules for production monitoring
  - Log retention policies
  
- **API Cleanup Documentation**:
  - Clear separation between production and legacy endpoints
  - Migration guide from REST API to MCP protocol
  - Rationale for endpoint consolidation (60% code reduction)

### Changed
- Enhanced README with proper documentation organization
- Improved HTTP server with cleaner endpoint structure
- Better authentication handling for multi-environment scenarios

### Documentation
- Complete restructure of documentation for production use
- Added 2500+ lines of comprehensive guides
- Professional documentation index with use-case navigation
- Quick reference guides for common scenarios

### Security
- Documented security best practices per environment type
- Token-based authentication recommendations for production
- SSL/TLS configuration guidelines
- Credential management improvements

## [1.1.6] - Previous Release

### Features
- HTTP server mode for remote MCP access
- MCP-over-HTTP with SSE support
- 49 AWX automation tools
- API key management
- Health and metrics endpoints
- Structured logging with structlog
- Prometheus metrics integration

---

For more details, see the [GitHub repository](https://github.com/SurgeX-Labs/awx-mcp-server).
