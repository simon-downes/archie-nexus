# 135 — Build Dash0 read-only plugin

Status: done
Branch: build-it/135-dash0-readonly (base: main @ 6c64ec8)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/135-dash0-readonly

## Objective

Add an Archie Nexus Dash0 plugin for read-only observability investigation.
The plugin will call Dash0's REST API directly, keep its static read token implicit in plugin context, and expose bounded tools for logs, metrics, spans, traces, failed checks, and live dataset configuration.

## Context

The user agreed to implement the previously researched scope: direct REST calls rather than invoking the official Dash0 CLI; a dedicated static secret token with read-only permissions and dataset restriction; no writes because Terraform/OpenTofu owns configuration; and an explicit tool set that does not project credentials into the agent environment.

The existing `plugins/incident_io/` implementation is the primary reference for a read-only static-token REST plugin, policy gate, typed errors, and fake-client tests. `plugins/datadog/` is the secondary reference for async `httpx`, method/path allowlisting, input validation, bounded normalized output, plugin context credentials, skills, and plugin contract tests.

The official Dash0 API client confirms these read endpoints: `POST /api/logs`, `POST /api/spans`, `POST /api/trace/details`, `POST /api/prometheus/api/v1/query`, `POST /api/prometheus/api/v1/query_range`, `POST /api/alerting/failed-checks`, and dataset-scoped asset list/get endpoints for dashboards, check rules, views, synthetic checks, SLOs, recording rules, and signal-to-metrics rules.

## Baseline

- Check commands: `scripts/dev sync`; focused plugin tests; focused Ruff check and format check
- Setup: `scripts/dev sync` (no config copied)
- Setup leftovers: none
- Failing before this work: none; focused plugin/layout/skill/manifest checks passed with 513 tests, and focused Ruff checks passed
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`, and `plans/070-build-nexus-plugins.md` from the user's checkout

## Decisions

| # | Decision | Chosen | Rejected | Why | Source |
|---|---|---|---|---|---|
| D1 | Transport for Dash0 calls | Direct async REST client with `httpx` | Shelling out to the official `dash0` CLI | Matches the Datadog plugin, avoids a binary/profile dependency, and keeps the request surface allowlisted | user |
| D2 | Authentication | One static `auth_token` credential, with an `api_url` setting (the fixed `dataset` setting was later removed, see D5) | OAuth and environment-projected CLI profiles | Fits Archie's one-shared-credential model and keeps credentials implicit; Dash0 supports dataset-restricted read tokens | user |
| D3 | Write surface | No write tools or write policy | Asset mutation, token management, telemetry send | IaC owns writes and the first release is investigation-only | user |
| D4 | First tool surface | Logs, instant/range PromQL, spans, trace details, failed checks, and list/get for safe dataset assets | Raw API, org-level resources, notification channels, auth tokens, members, teams, writes | Covers the stated incident workflow while limiting sensitive or mutating surfaces | self |
| D5 | Dataset selection | A required `dataset` argument on every telemetry and asset tool, plus `list_datasets()` (`GET /api/datasets`); the token's dataset restriction is the boundary | One configured dataset with no per-call override (first version of this plan); a policy-scope allowlist; injecting the dataset list into the skill | The organization has several datasets the agent must read; the token already enforces which ones; dynamic skill context needs agent-side support and is deferred until a live token confirms the list endpoint works for read tokens | user |
| D6 | Query result handling | Validate inputs, cap limits/time windows, normalize OTLP and Prometheus responses, and expose truncation metadata | Unbounded raw provider responses | Prevents oversized model context and keeps the tool contract stable | self |
| D7 | Configuration asset API shape | Separate explicit list/get tools per asset family backed by a shared allowlisted client | Generic raw `asset(kind, path)` or raw API passthrough | Keeps tool discovery explicit and prevents the model from selecting arbitrary endpoints | self |
| D8 | API URL validation | HTTPS URL with a `*.dash0.com` hostname, no userinfo, port, path, query, or fragment | Arbitrary HTTPS URL or a hardcoded finite region list | Prevents credential forwarding to an arbitrary host while allowing Dash0 region endpoints without maintaining a region list | self |
| D9 | Read retries | No automatic retries; report whether a transport failure happened before transmission | Retrying POST queries automatically | Matches the existing Datadog client and avoids hiding uncertain provider outcomes behind extra latency | self |

## Requirements

- MUST declare a `dash0` plugin manifest with a static `auth_token` credential, an `api_url` setting, a `dataset` setting defaulting to `default`, read policy enabled by default, and no write policy.
  - AC: manifest, provider metadata, and plugin layout tests load the plugin; a missing URL fails at tool call time with a typed configuration error; manifest fields have labels and hints.
- MUST read the Dash0 token only through `context().credentials` and never export or pass it through agent environment variables, tool arguments, or error text.
  - AC: client tests verify the Authorization header uses the stored token, error tests verify token text is absent, `tests/test_plugin_layout.py` checks the converted plugin has no forbidden config/credential reads, and no plugin manifest `env`/`set_env` fields exist.
- MUST permit only the documented read-only Dash0 method/path pairs; no DELETE, PUT, or arbitrary endpoint may be sent.
  - AC: allowlist tests accept every implemented read endpoint and reject an unlisted path and every mutating method.
- MUST expose these bounded tools: `dash0.query_logs(filters=None, start="now-15m", end="now", limit=50, precision="adaptive")`, `dash0.query_metrics(promql, time=None, limit=50)`, `dash0.query_metric_range(promql, start, end, step="1m", limit=50)`, `dash0.query_spans(filters=None, start="now-15m", end="now", limit=50, precision="adaptive")`, `dash0.get_trace(trace_id, start=None, end=None, include_linked=False)`, and `dash0.query_failed_checks(filters=None, start="now-15m", end="now", active=False, limit=50)`.
  - AC: tool tests verify request bodies, fixed dataset injection, result normalization, limit/time/filter validation, and truncation behavior without network access.
- MUST expose explicit read-only list/get tools for dashboards, check rules, views, synthetic checks, SLOs, recording rules, and signal-to-metrics rules; get tools accept a non-empty path-safe origin or ID up to 256 characters.
  - AC: asset tests verify endpoint mapping, dataset query parameter, identifier validation, bounded list response, and get response for each family.
- MUST gate every tool through the plugin read policy and fail closed when policy or credentials are unavailable.
  - AC: policy tests verify disabled reads make no HTTP calls and missing/incomplete credentials produce typed configuration errors.
- MUST map 401 to authentication, 403 to authorization, 404 to not-found, 429 to rate-limit, exactly 400/422 to rejected-query, other HTTP errors to response, malformed successful bodies to response, and transport failures to typed `Dash0TransportError` subclasses without leaking secrets.
  - AC: client tests cover each response class and assert sanitized messages and `transmitted` status.
- MUST teach the model the tool surface and read-only safety rules through `plugins/dash0/skills/dash0/SKILL.md` and document the plugin in `plugins/dash0/README.md`.
  - AC: skill contract tests find every registered tool and the README names the manifest settings, namespace, tools, exclusions, and links `../../docs/plugins.md`.

Out of scope: Dash0 CLI installation or subprocess execution, OAuth, telemetry ingestion, configuration writes, auth-token management, org-level resources, notification-channel reads, unbounded pagination, live-account tests, and changes to `agent/` or `shared/` implementation code. Required provider/policy snapshots and documentation updates in `plugins/README.md`, `docs/config.md`, and `docs/auth-credentials.md` are in scope.

## Design

### Overview

The plugin follows `plugins/incident_io/` for `policy.py`, static credential handling, and read-only tool gates, and `plugins/datadog/` for `client.py`, `validation.py`, and bounded HTTP testing. `client.py` owns credentials, URL validation, deadlines, allowlisting, HTTP error mapping, and response decoding; `policy.py` owns `require_read()` and rejects any configured scope; feature modules own request validation and normalization; `__init__.py` exports tools; the manifest and skill define the public surface; tests use a fake client and never contact Dash0.

The public tools are `query_logs`, `query_metrics`, `query_metric_range`, `query_spans`, `get_trace`, `query_failed_checks`, and explicit `list_*/get_*` pairs for dashboards, check rules, views, synthetic checks, SLOs, recording rules, and signal-to-metrics rules.

### Stack

Use the existing Python 3.13 runtime, `httpx`, and the plugin SDK. No new dependency is needed. The official Dash0 Go client is used only as an external contract reference during implementation, not added to the Python dependency graph.

### Code structure

New files under `plugins/dash0/`: `plugin.yaml`, `README.md`, `__init__.py`, `client.py`, `policy.py`, `validation.py`, `logs.py`, `metrics.py`, `traces.py`, `checks.py`, `assets.py`, `formatting.py`, `tests/conftest.py`, `tests/dash0_fakes.py`, `tests/test_dash0_client.py`, `tests/test_dash0_reads.py`, and `tests/test_dash0_skill.py`; plus `skills/dash0/SKILL.md`. Update `plugins/README.md`, `docs/config.md`, `docs/auth-credentials.md`, and the exact provider/policy snapshot tests named in the Verify commands.

### Data flow

Each tool obtains the current plugin context, validates its arguments, constructs a request with the configured dataset, and calls an allowlisted path through the client. The client attaches `Authorization: Bearer <token>` and JSON headers, applies a 60-second overall deadline, parses JSON, and returns normalized JSON-serializable values. Provider error details are truncated and scrubbed of the token.

Logs, spans, and trace details retain a compact OTLP-derived shape with resource attributes, scope attributes, and records/spans. Prometheus results retain status, result type, result data, warnings, and a truncation marker. Asset tools return bounded list items or the selected JSON definition.

### Error handling

The client rejects URLs unless they use HTTPS, have a hostname ending in `.dash0.com`, and contain no userinfo, port, path, query, or fragment. It fails before a request for invalid URLs, incomplete credentials, disabled read policy, unallowlisted method/path pairs, invalid inputs, or oversized bounds. HTTP 401 maps to authentication, 403 to authorization, 404 to not-found, 429 to rate-limit, exactly 400/422 to rejected-query, other 4xx/5xx to response, and malformed successful JSON to response. Transport errors are typed with `transmitted=False` for connection failures before a request can be sent and `transmitted=True` for other request errors. The client performs no automatic retries.

### Non-functional

The client uses HTTPS Dash0 endpoints, a 30-second request timeout, a 60-second overall call deadline, a 300-character maximum provider error detail, a maximum tool limit of 100 records/series/assets, and a maximum query window of 24 hours. No cache, retry, or startup hook is added.

## Milestones

### [x] M1 — Read-only telemetry investigation tools

- **Approach:** Add the manifest, static credential/settings, `policy.py`, shared client, validation helpers, logs, metrics, traces, failed-check tools, `README.md`, `skills/dash0/SKILL.md`, fixtures, focused tests, and the repository provider/policy snapshots affected by the new credentialed plugin. Follow `plugins/incident_io/` for policy and read-only structure, `plugins/datadog/client.py` and `plugins/datadog/validation.py` for the HTTP client, and `plugins/datadog/tests/test_datadog_client.py` for fakes; use the verified Dash0 REST paths and OTLP/Prometheus JSON shapes.
- **Test seam:** Public `dash0.*` functions with an installed plugin context and fake HTTP client; manifest, skill, and converted-plugin checks at their existing repository boundaries.
- **Edge cases:** missing credential or URL → typed configuration error; disabled read policy or configured scope → no request and typed policy error; invalid filter/time/limit/query → input error before request; 401 → authentication, 403 → authorization, 404 → not-found, 429 → rate-limit, 400/422 → rejected-query, other HTTP error → response; response beyond the cap → bounded output with `truncated: true`; connection versus other transport error → typed error with `transmitted` status.
- **Deliverable:** The enabled Dash0 namespace exposes bounded logs, metrics, spans, trace, and failed-check reads with a discoverable skill, no writes, and no credential projection.
- **Verify:** `scripts/dev test plugins/dash0/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py tests/test_providers.py tests/test_credentials_models.py tests/test_nexus_config.py tests/test_tool_policy_live.py` passed with 510 tests; `scripts/dev ruff check plugins/dash0 tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py tests/test_providers.py tests/test_credentials_models.py tests/test_nexus_config.py tests/test_tool_policy_live.py` passed; `scripts/dev ruff format --check plugins/dash0` passed with 14 files already formatted.
- **Outcome:** Built the static-token read-only client, policy gate, telemetry tools, skill, README, fixtures, and contract snapshots. The implementation allowlists six read-only POST endpoints, pins every request to the configured dataset, caps inputs and responses, and never projects the token into the environment.

### [x] M2 — Configuration reads and consumer documentation

- **Approach:** Add explicit dataset-scoped asset list/get tools for dashboards, check rules, views, synthetic checks, SLOs, recording rules, and signal-to-metrics rules. Extend the consumer skill and README, update `plugins/README.md`, `docs/config.md`, and `docs/auth-credentials.md`, then run generic plugin contract tests. Keep asset endpoints GET-only and exclude notification channels and organization-level resources.
- **Test seam:** Public asset tools and skill/manifest contract tests with fake HTTP responses.
- **Edge cases:** invalid asset identifier → input error; list/get not-found and malformed responses → typed errors; large definitions → bounded normalized output with truncation where applicable.
- **Deliverable:** The model can inspect live dataset configuration without any Dash0 mutation surface.
- **Verify:** `scripts/dev test plugins/dash0/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py tests/test_providers.py tests/test_credentials_models.py tests/test_nexus_config.py tests/test_tool_policy_live.py` passed with 918 tests; `scripts/dev ruff check plugins/dash0 plugins tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py tests/test_providers.py tests/test_credentials_models.py tests/test_nexus_config.py tests/test_tool_policy_live.py` passed; `scripts/dev ruff format --check plugins/dash0` passed with 16 files already formatted.
- **Outcome:** Added 14 explicit asset list/get tools, fixed GET-only asset allowlisting with dataset-only query parameters, bounded asset formatting, and updated the plugin/index/configuration/credential documentation and skill.

## Deviations

- M1: `tests/test_orchestrator_credentials.py` also needed the new `dash0` provider in its exact provider snapshot. The full-suite contract check identified this additional repository consumer; the change is limited to adding the provider name.
- M2: The asset roots for synthetic checks and signal-to-metrics contain non-asset GET sub-routes (`locations` and `test`). The client and input validation explicitly reject those IDs so the plugin exposes only the documented asset reads. The URL validator also rejects a trailing slash, matching the no-path contract.
- After PR review: D5 changed from one configured dataset to a required `dataset` argument and a `list_datasets()` tool, and `settings.dataset` was removed. Whether a `*:read` token may call `GET /api/datasets`, and whether it sees datasets outside its restriction, is not verified; the skill tells the model to ask the user for the slug if the list is refused.
## Risks

- Dash0’s REST API returns full OTLP JSON for logs, spans, and traces. The normalization contract must preserve useful correlation fields without returning unbounded raw payloads.
- The shared in-process `exec` architecture means the allowlist is not a hard credential-isolation boundary; this implementation preserves the existing Datadog boundary and does not claim process isolation.
- No live Dash0 credentials are available in this build, so endpoint behavior is verified from the official client contract and fake-response tests, not against a real organization.

## Review

- Plan review: 1 pass. Resolved all findings: named repository provider/policy snapshots and documentation updates; moved the skill/README into M1; made verification commands exact; described manifest defaults and runtime URL failure; added `tests/test_plugin_layout.py` converted-plugin coverage; named every public telemetry tool and path-safe asset identifier; chose the Dash0 URL host rule and no-retry behavior; added `policy.py`; clarified exact HTTP error mappings; and removed the contradictory unknown-kind edge case.
- Code review: general and risk roles, 1 round. Fixed all agreed findings: PromQL instant/range requests now fetch one extra series so local truncation is observable; relative and ISO time overflow becomes `Dash0InputError`; reserved asset sub-routes share one source of truth and are rejected; telemetry field clipping is documented separately from record/series truncation; and misleading/incomplete tests were corrected. The active-check filter question was resolved from the official Dash0 CLI contract, which builds `dash0.issue.end_time is_not_set` for `--active`. No findings were rejected.
- Merge risk: medium: read calls can expose telemetry data or send the token to an incorrect provider endpoint, but the change has no write paths and limits the blast radius with a dataset-pinned read token, HTTPS Dash0 host validation, fixed method/path allowlists, bounded inputs/results, and secret redaction.

## Outcome

Delivered the read-only Dash0 plugin with a static secret-token credential, fixed API URL and dataset settings, six telemetry investigation tools, fourteen explicit configuration asset read tools, typed errors, bounded outputs, policy enforcement, a consumer skill, maintainer documentation, and repository provider/configuration documentation. No CLI dependency, OAuth flow, write tool, raw API passthrough, telemetry ingestion, or environment token projection was added.

Verification passed: `scripts/dev test` ran 7,970 tests successfully with one existing Starlette deprecation warning; `scripts/dev ruff check .` passed; `scripts/dev ruff format --check .` passed for 489 files. No live Dash0 account was available, so provider behavior was verified against the official Dash0 API client contract and fake HTTP responses rather than a real organization.

PR: https://github.com/simon-downes/archie-nexus/pull/117

## Follow-ups

- Add OAuth only if Archie needs per-user delegated Dash0 identity.
- Consider metric metadata/series discovery and server-side log/span aggregation after validating the first investigation workflows.
- Consider a separate credential broker if model-versus-secret process isolation becomes a hard requirement.
