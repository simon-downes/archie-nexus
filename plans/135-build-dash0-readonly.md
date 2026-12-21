# 135 — Build Dash0 read-only plugin

Status: planning
Branch: build-it/135-dash0-readonly (base: main @ 6c64ec8)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/135-dash0-readonly

## Objective

Add an Archie Nexus Dash0 plugin for read-only observability investigation.
The plugin will call Dash0's REST API directly, keep its static read token implicit in plugin context, and expose bounded tools for logs, metrics, spans, traces, failed checks, and live dataset configuration.

## Context

The user agreed to implement the previously researched scope: direct REST calls rather than invoking the official Dash0 CLI; a dedicated static secret token with read-only permissions and dataset restriction; no writes because Terraform/OpenTofu owns configuration; and an explicit tool set that does not project credentials into the agent environment.

The existing `plugins/datadog/` implementation is the reference for an async `httpx` client, method/path allowlisting, typed errors, input validation, bounded normalized output, plugin context credentials, policy gates, skills, and fake-client tests.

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
| D2 | Authentication | One static `auth_token` credential, with `api_url` and fixed `dataset` settings | OAuth and environment-projected CLI profiles | Fits Archie's one-shared-credential model and keeps credentials implicit; Dash0 supports dataset-restricted read tokens | user |
| D3 | Write surface | No write tools or write policy | Asset mutation, token management, telemetry send | IaC owns writes and the first release is investigation-only | user |
| D4 | First tool surface | Logs, instant/range PromQL, spans, trace details, failed checks, and list/get for safe dataset assets | Raw API, org-level resources, notification channels, auth tokens, members, teams, writes | Covers the stated incident workflow while limiting sensitive or mutating surfaces | self |
| D5 | Dataset selection | Read one configured dataset; do not expose a per-call dataset override | Model-selected cross-dataset queries | Aligns the plugin setting with the token's dataset restriction and reduces accidental probing | self |
| D6 | Query result handling | Validate inputs, cap limits/time windows, normalize OTLP and Prometheus responses, and expose truncation metadata | Unbounded raw provider responses | Prevents oversized model context and keeps the tool contract stable | self |
| D7 | Configuration asset API shape | Separate explicit list/get tools per asset family backed by a shared allowlisted client | Generic raw `asset(kind, path)` or raw API passthrough | Keeps tool discovery explicit and prevents the model from selecting arbitrary endpoints | self |

## Requirements

- MUST declare a `dash0` plugin manifest with a static `auth_token` credential, required `api_url` setting, `dataset` setting defaulting to `default`, read policy enabled by default, and no write policy.
  - AC: manifest, provider metadata, and plugin layout tests load the plugin and reject missing or unknown credential/settings fields.
- MUST read the Dash0 token only through `context().credentials` and never export or pass it through agent environment variables, tool arguments, or error text.
  - AC: client tests verify the Authorization header uses the stored token, error tests verify token text is absent, and no plugin manifest `env`/`set_env` fields exist.
- MUST permit only the documented read-only Dash0 HTTP method/path pairs; no DELETE, PUT, or arbitrary endpoint may be sent.
  - AC: allowlist tests accept every implemented read endpoint and reject an unlisted path and every mutating method.
- MUST expose bounded tools for log queries, PromQL instant and range queries, span queries, trace details, and failed-check queries.
  - AC: tool tests verify request bodies, fixed dataset injection, result normalization, limit/time validation, and truncation behavior without network access.
- MUST expose read-only list/get tools for dashboards, check rules, views, synthetic checks, SLOs, recording rules, and signal-to-metrics rules.
  - AC: asset tests verify the endpoint mapping, dataset query parameter, bounded list response, and get response for each family.
- MUST gate every tool through the plugin read policy and fail closed when policy or credentials are unavailable.
  - AC: policy tests verify disabled reads make no HTTP calls and missing/incomplete credentials produce typed configuration errors.
- MUST map authentication, authorization, not-found, rate-limit, rejected-query, malformed-response, and transport failures to typed `Dash0Error` subclasses without leaking secrets.
  - AC: client tests cover each response class and assert sanitized messages.
- MUST teach the model the tool surface and read-only safety rules through `plugins/dash0/skills/dash0/SKILL.md` and document the plugin in `plugins/dash0/README.md`.
  - AC: skill contract tests find every registered tool and the README names the manifest settings, namespace, tools, and exclusions.

Out of scope: Dash0 CLI installation or subprocess execution, OAuth, telemetry ingestion, configuration writes, auth-token management, org-level resources, notification-channel reads, unbounded pagination, live-account tests, and changes outside `plugins/dash0/` plus the generic plugin contract files only if tests require them.

## Design

### Overview

The plugin follows `plugins/datadog/`: `client.py` owns credentials, endpoint validation, deadlines, allowlisting, HTTP error mapping, and response decoding; feature modules own request validation and normalization; `__init__.py` exports tools; the manifest and skill define the public surface; tests use a fake client and never contact Dash0.

### Stack

Use the existing Python 3.13 runtime, `httpx`, and the plugin SDK. No new dependency is needed. The official Dash0 Go client is used only as an external contract reference during implementation, not added to the Python dependency graph.

### Code structure

New files under `plugins/dash0/`: `plugin.yaml`, `README.md`, `__init__.py`, `client.py`, `validation.py`, `logs.py`, `metrics.py`, `traces.py`, `checks.py`, `assets.py`, `formatting.py`, `tests/conftest.py`, `tests/dash0_fakes.py`, `tests/test_dash0_client.py`, `tests/test_dash0_reads.py`, and `tests/test_dash0_skill.py`; plus `skills/dash0/SKILL.md`.

### Data flow

Each tool obtains the current plugin context, validates its arguments, constructs a request with the configured dataset, and calls an allowlisted path through the client. The client attaches `Authorization: Bearer <token>` and JSON headers, applies a 60-second overall deadline, parses JSON, and returns normalized JSON-serializable values. Provider error details are truncated and scrubbed of the token.

Logs, spans, and trace details retain a compact OTLP-derived shape with resource attributes, scope attributes, and records/spans. Prometheus results retain status, result type, result data, warnings, and a truncation marker. Asset tools return bounded list items or the selected JSON definition.

### Error handling

The client fails before a request for invalid base URLs, incomplete credentials, disabled read policy, unallowlisted method/path pairs, invalid inputs, or oversized bounds. HTTP 401/403/404/429/400-422 and other 4xx/5xx statuses map to typed errors. Read-only POST requests may be retried once only when the transport failure is explicitly before transmission; otherwise the outcome is surfaced as uncertain. Malformed successful responses are typed response errors.

### Non-functional

The client uses HTTPS URLs only, a 30-second request timeout, a 60-second overall call deadline, a 300-character maximum provider error detail, a maximum tool limit of 100 records/series/assets, and a maximum query window of 24 hours unless the API requires a narrower bound. No cache or startup hook is added.

## Milestones

### [ ] M1 — Read-only telemetry investigation tools

- **Approach:** Add the manifest, static credential/settings, shared client, validation helpers, logs, metrics, traces, failed-check tools, fixtures, and focused tests. Follow `plugins/datadog/client.py`, `plugins/datadog/validation.py`, and `plugins/datadog/tests/test_datadog_client.py`; use the verified Dash0 REST paths and OTLP/Prometheus JSON shapes.
- **Test seam:** Public `dash0.*` functions with an installed plugin context and fake HTTP client.
- **Edge cases:** missing credential or URL → typed configuration error; disabled read policy → no request; invalid filter/time/limit/query → input error before request; 401/403/404/429/4xx/5xx → typed sanitized error; response beyond the cap → bounded output with `truncated: true`; transport uncertainty → typed transport error.
- **Deliverable:** An enabled Dash0 namespace exposes bounded logs, metrics, spans, trace, and failed-check reads without writes or credential projection.
- **Verify:** `scripts/dev test plugins/dash0/tests/test_dash0_client.py plugins/dash0/tests/test_dash0_reads.py` and `scripts/dev ruff check plugins/dash0` pass.
- **Outcome:** pending

### [ ] M2 — Configuration reads and consumer documentation

- **Approach:** Add explicit dataset-scoped asset list/get tools for dashboards, check rules, views, synthetic checks, SLOs, recording rules, and signal-to-metrics rules. Add the consumer skill and README, then run generic plugin contract tests. Keep asset endpoints GET-only and exclude notification channels and organization-level resources.
- **Test seam:** Public asset tools and skill/manifest contract tests with fake HTTP responses.
- **Edge cases:** unknown asset kind → input error; invalid asset identifier → input error; list/get not-found and malformed responses → typed errors; large definitions → bounded normalized output with truncation where applicable.
- **Deliverable:** The model can inspect live dataset configuration without any Dash0 mutation surface.
- **Verify:** `scripts/dev test plugins/dash0/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py` and focused Ruff format/check pass.
- **Outcome:** pending

## Deviations

- none

## Risks

- Dash0’s REST API returns full OTLP JSON for logs, spans, and traces. The normalization contract must preserve useful correlation fields without returning unbounded raw payloads.
- The shared in-process `exec` architecture means the allowlist is not a hard credential-isolation boundary; this implementation preserves the existing Datadog boundary and does not claim process isolation.
- No live Dash0 credentials are available in this build, so endpoint behavior is verified from the official client contract and fake-response tests, not against a real organization.

## Review

- Plan review: pending
- Code review: pending
- Merge risk: pending

## Outcome

Pending implementation and verification.

PR: pending

## Follow-ups

- Add OAuth only if Archie needs per-user delegated Dash0 identity.
- Consider metric metadata/series discovery and server-side log/span aggregation after validating the first investigation workflows.
- Consider a separate credential broker if model-versus-secret process isolation becomes a hard requirement.
