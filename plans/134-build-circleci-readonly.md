# 134 — CircleCI read-only plugin

Status: planning
Branch: build-it/134-circleci-readonly (base: main @ 6c64ec8)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/134-circleci-readonly

## Objective

Give agent sessions a Cloud-first, read-only CircleCI integration for investigating pipeline and deployment-related CI failures. The plugin will use CircleCI API v3 directly, expose bounded status and step-output tools under the `circleci` namespace, and keep the API token inside the plugin credential context. It will not install or invoke the official CircleCI CLI.

## Context

The user wants to inspect pipeline status and retrieve logs while debugging CI and deployment issues. CircleCI has an official CLI, but the agreed approach is a typed Python API client: the existing `plugins/incident_io` and `plugins/datadog` clients provide the repository pattern for credentials, policies, HTTP errors, normalization and tests, while `plugins/cloudflare` is intentionally CLI-only because it relies on a provider-scoped read-only token.

CircleCI API v3 is the current API for new integrations. It uses UUID resources, cursor pagination, Bearer authentication and explicit run, workflow, job, stdout, stderr and condensed-stdout endpoints. The v3 project and run APIs allow project-slug resolution and recent-run lookup; the v3 job output endpoints are plain output operations whose exact response behavior will be covered by a client test seam and verified against a real account only if credentials are available.

Repository facts found during discovery:

- Plugins live under `plugins/<id>/` with a manifest, Python package, skill, tests and README; the contract is in `docs/plugins.md`.
- `plugins/incident_io/` is the closest read-only HTTP implementation. It uses `httpx`, `context()`, `require_read()`, typed sanitized errors, bounded pagination and fake clients.
- Plugin credentials are manifest-derived. A static token that is not exported to the environment is appropriate for this integration.
- Plugin tools are exec-only and namespaced. The generic layout tests require every function to appear in the plugin skill.
- The baseline worktree has no setup leftovers and has no changes from this build.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none; 7,325 tests passed, Ruff check passed, and 473 files were already formatted
- Not included: the user's uncommitted `mock-shots/`, `plans/060-spec-container-aws-profiles.md` and `plans/070-build-nexus-plugins.md` from the main checkout

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Integration transport | Direct `httpx` client against CircleCI API v3 | Official CLI only; CLI plus API; API v2 as the primary API | The plugin needs structured, bounded output and a tool-level endpoint allowlist; adding a CLI would add an image dependency and expose a broader subprocess surface | user Q1 |
| D2 | Hosting scope | CircleCI Cloud only at fixed `https://circleci.com/api/v3` | CircleCI Server; a model-selected host; an admin-configured host in this build | A fixed host removes SSRF and Server-version compatibility decisions from the first release | user Q1 / self |
| D3 | Credential shape | Static `api_token` credential, read from `context()` and never projected into the session environment | CLI-style `CIRCLE_TOKEN` environment projection; OAuth; a user-supplied token argument | Direct API calls need one secret, and keeping it out of the environment avoids making it available to arbitrary shell commands | self |
| D4 | Read-only enforcement | Allowlist exact API method/path pairs: GET reads plus the v3 read-search endpoint only; no generic request method | A bare GET-only client; arbitrary API paths; relying only on CircleCI token permissions | API v3 uses `POST /api/v3/runs/search` for a read operation, so semantic read-only requires a narrow method/path allowlist rather than a method-only rule | self |
| D5 | Public tool surface | `list_runs`, `get_run`, `get_workflow`, `list_workflow_jobs`, `get_job`, `get_job_output` | A single composite diagnostic tool; mutation tools; artifacts, tests, resource usage and insights in the first release | Primitive calls make pagination, partial failures and output limits explicit. The skill can teach the debugging sequence without introducing an unbounded fan-out tool | user Q1 / self |
| D6 | Project targeting | Each project-list/run lookup accepts a CircleCI project slug and resolves it to a UUID internally; resource-detail tools accept UUIDs | A required plugin setting; deriving a project from the local Git remote; accepting arbitrary project IDs wherever a slug is expected | Sessions may inspect more than one project, and the v3 API requires UUIDs for scoped collections | self |
| D7 | Output handling | Normalize provider records, cap metadata collections, cap log output at 20,000 bytes and 200 lines, return truncation metadata, default to condensed stdout and redact secrets | Raw provider payloads; unbounded logs; automatic artifact URL fetching; full log caching | CI logs are sensitive and untrusted model input; bounded normalized results fit the exec surface and reduce secret exposure | self |
| D8 | API errors and retrying | Typed errors for configuration, policy, authentication, authorization, not-found, rate-limit, rejected request, malformed response and transport failures; no automatic retry | Provider messages/raw response bodies; hidden retries | Existing read-only plugins surface actionable typed failures, and callers can retry idempotent reads deliberately after a rate-limit or transport error | self |

## Requirements

- MUST register a `circleci` plugin with one `api_token` static credential, one `circleci` namespace and a read policy enabled by default.
  - AC: manifest loading exposes `PROVIDERS["circleci"]` as a static provider with only `api_token`; `CREDENTIAL_TYPES["circleci"]` has only `api_token`; the plugin layout and provider registry tests pass.
- MUST keep the CircleCI token inside `context().credentials` and send it only as a Bearer header to the fixed Cloud API host.
  - AC: client transport tests observe `https://circleci.com/api/v3/...` and `Authorization: Bearer ...`; no credential value appears in a result or typed error; missing or unreadable credentials fail before the first request.
- MUST expose exactly the six read tools `circleci.list_runs`, `circleci.get_run`, `circleci.get_workflow`, `circleci.list_workflow_jobs`, `circleci.get_job` and `circleci.get_job_output`.
  - AC: registration tests find exactly those six names under the `circleci` namespace, with no native-tool registration; runner namespace execution resolves at least one tool through the plugin context.
- MUST resolve a validated CircleCI project slug through API v3 before project-scoped run or job-list calls.
  - AC: a fake project response supplies its UUID to the subsequent `/runs` or `/jobs` request; malformed slugs, empty IDs and invalid limits raise a local input error without a request.
- MUST return normalized run, workflow and job records with bounded lists and provider timestamps/statuses preserved as fields.
  - AC: formatting tests omit raw provider payloads and sensitive parameter/environment values, normalize the v3 `data`/`attributes`/`references` shape, and cap nested records at 50.
- MUST support run pagination and workflow-job pagination with caller limits capped at the provider maximum of 20 and a returned `next_cursor` when more data remains.
  - AC: two-page fake responses produce the requested bounded result and the next cursor; a cursor loop or page cap returns a truncated result instead of looping forever.
- MUST allow only the approved v3 read endpoint pairs: project lookup, runs, run detail, workflows, workflow detail, jobs, job detail and job stdout/stderr/condensed stdout.
  - AC: client tests reject a non-allowlisted path and every mutating CircleCI path, including trigger, rerun, cancel, approve, project settings, environment variables and artifacts; the run-search POST is accepted only for its exact read path if implementation uses it.
- MUST expose bounded job output with `stream` (`stdout` or `stderr`), `step_num`, `execution`, `condensed`, `max_lines` and `max_bytes` validation.
  - AC: output tests select the expected endpoint/query parameters, reject invalid stream/step/execution/limits, cap output at 20,000 bytes and 200 lines by default, and return `truncated` metadata.
- MUST redact the configured CircleCI token and common credential-bearing patterns from returned output and provider error details, and MUST never follow redirects for log or provider requests.
  - AC: redaction tests cover Bearer tokens, JWT-like values, AWS/GitHub token forms, PEM blocks and URL credentials; a redirect response becomes a transport/response error without a second request.
- MUST map HTTP failures without exposing response bodies: 401, 403, 404, 429 with parsed `Retry-After`, 400, other 4xx/5xx, malformed payloads and network/deadline failures each map to the documented typed error family.
  - AC: client tests cover each status, malformed JSON, missing required fields, transport errors, deadline errors and `Retry-After` parsing.
- MUST provide a `plugins/circleci/skills/circleci/SKILL.md` that documents every public function, the debugging sequence, Cloud-only access, read-only limits, log sensitivity and all error classes.
  - AC: skill tests assert every registered function is documented, the skill is discoverable as `circleci`, and it contains no raw token, API URL, environment-token instruction or internal `archie_agent` reference.
- MUST document the plugin in `plugins/circleci/README.md`, `plugins/README.md`, `docs/config.md`, `docs/auth-credentials.md` and `docs/architecture.md` where the provider/plugin lists are maintained.
  - AC: the plugin layout test passes and each named document contains the CircleCI plugin/provider entry with the actual credential and policy behavior.

Out of scope: the official CircleCI CLI and Dockerfile changes; CircleCI Server; configurable hosts; writes or approval/rerun/cancel/trigger operations; artifact URLs and downloads; project/context environment variables; tests; resource usage; insights; long-running watch/poll tools; a composite failure-diagnosis tool; live API verification without an authorized test credential.

## Design

### Overview

`plugins/circleci/` will contain a manifest, package modules, a skill and fake-transport tests. The client will normalize CircleCI API v3 envelopes into small model-facing dictionaries. Project slugs will resolve through `GET /api/v3/projects?filter[slug]=...`; run and workflow collections will use cursor pagination with a maximum of 20 items per request; job output will use the explicit v3 stdout, stderr and condensed stdout endpoints.

### Stack

- Reuse the existing `httpx` dependency and async client pattern from `plugins/incident_io/client.py`; no CircleCI SDK and no CLI binary.
- Use the existing plugin SDK (`tool`, `context`, `require_read`, `ToolError`) and `make_plugin_context` testing helpers.

### Code structure

New files:

- `plugins/circleci/plugin.yaml` — static token credential, namespace and read policy.
- `plugins/circleci/__init__.py` — six public tool exports.
- `plugins/circleci/client.py` — credential lookup, exact request allowlist, timeouts, API envelope parsing, text/JSON requests and typed errors.
- `plugins/circleci/policy.py` — `require_read()` using the CircleCI policy error.
- `plugins/circleci/validation.py` — project slug, UUID, cursor, limit, step, execution, stream and output-bound checks.
- `plugins/circleci/formatting.py` — bounded normalization of projects, runs, workflows, jobs, steps and output.
- `plugins/circleci/runs.py` — `list_runs` and `get_run`.
- `plugins/circleci/workflows.py` — `get_workflow` and `list_workflow_jobs`.
- `plugins/circleci/jobs.py` — `get_job` and `get_job_output`.
- `plugins/circleci/skills/circleci/SKILL.md` — model-facing procedure.
- `plugins/circleci/tests/circleci_fakes.py`, `conftest.py` and focused test modules.
- `plugins/circleci/README.md` — maintainer documentation.

Edited files:

- `plugins/README.md` — plugin catalog row.
- `tests/test_providers.py` — provider registry expectations and secret-field assertion.
- `docs/config.md`, `docs/auth-credentials.md`, `docs/architecture.md` — user-facing plugin/provider documentation.

### Data flow

A public tool validates arguments, calls `require_read()`, resolves its own plugin context credential, and uses a short-lived `CircleCiClient`. The client builds only fixed API v3 paths, sends a Bearer header, refuses redirects, maps provider failures to typed errors and returns provider data to a formatter. The formatter drops unknown/raw fields, bounds lists and redacts text. `get_job_output` fetches one selected stream and never stores it in the plugin cache.

### Error handling

Local configuration, policy and input errors happen before network access. Authentication and authorization errors surface with fixed messages. Missing resources surface as not-found errors. Rate limits expose only a parsed retry delay and do not retry automatically. Malformed responses and transport/deadline failures surface as response or transport errors. Partial multi-page results carry `truncated` and `next_cursor` rather than being presented as complete.

### Non-functional

- Fixed host and HTTPS only; no redirects and no arbitrary URL or path input.
- Request timeout: 30 seconds; overall tool deadline: 60 seconds.
- Per-call collection limit: at most 20 provider items; nested formatting cap: 50.
- Job output defaults: condensed stdout, 200 lines and 20,000 bytes; raw output is still capped and marked as truncated.
- Provider error messages and response bodies are never returned verbatim.

### Config / infra

The manifest adds a static credential provider named `circleci`. It has no `env`, `set_env` or settings block. Enabling the plugin makes its six exec tools and skill available in new sessions; disabling it removes both and stops credential access. No Dockerfile, image, host route or shared contract changes are needed.

## Milestones

### [ ] M1 — CircleCI status tools work against a fake API

- **Approach:** Add the manifest, client, policy, validation and formatting modules. Implement project resolution plus `list_runs`, `get_run`, `get_workflow` and `list_workflow_jobs` using API v3 envelopes and cursor pagination. Follow `plugins/incident_io/client.py`, `policy.py`, `formatting.py` and its fake fixtures. Register the package through the manifest loader; do not add a core tool import.
- **Test seam:** Public async tools with fake clients, client requests through `httpx.MockTransport`, and runner namespace registration.
- **Edge cases:** Missing credential → configuration error before a request; disabled read policy → policy error before credential access; bad slug/UUID/limit → input error; missing page cursor → stop and mark the result complete; cursor loop/page cap → truncated result; 401/403/404/429/malformed response/transport failure → typed sanitized error.
- **Deliverable:** A session can list recent runs for a Cloud project and drill into a run's workflows and workflow jobs without any mutating API request.
- **Verify:** `scripts/dev test plugins/circleci/tests/test_circleci_client.py plugins/circleci/tests/test_circleci_runs.py plugins/circleci/tests/test_circleci_workflows.py tests/test_plugin_layout.py tests/test_plugin_manifest.py` passes; the test transport records only approved status endpoints.
- **Outcome:** Pending.

### [ ] M2 — Bounded job inspection and logs work

- **Approach:** Add `jobs.py` and the job formatter. Implement `get_job` from `GET /api/v3/jobs/:id`, preserving bounded step metadata and parallel execution indexes. Implement `get_job_output` against stdout, stderr and condensed stdout, with fixed query parameters, no redirects, redaction and byte/line caps. Add tests for output selection, truncation, redaction and redirect refusal.
- **Test seam:** Public `circleci.get_job` and `circleci.get_job_output` calls with fake JSON/text transports.
- **Edge cases:** Invalid step or execution → local input error; empty output → an explicit empty string with `truncated: false`; output over either bound → bounded text plus `truncated: true`; running job → return `complete: false` when provider metadata indicates it; redirect → no follow-up request; secret-like log text → redacted before return.
- **Deliverable:** The model can identify a failed step and retrieve a bounded, redacted condensed or raw output window for a selected parallel execution.
- **Verify:** `scripts/dev test plugins/circleci/tests/test_circleci_jobs.py plugins/circleci/tests/test_circleci_client.py` passes, including assertions for max 20,000 bytes, max 200 default lines, redaction and no redirects.
- **Outcome:** Pending.

### [ ] M3 — Skill, documentation and repository contracts are complete

- **Approach:** Write the skill around the sequence `list_runs → get_run → get_workflow/list_workflow_jobs → get_job → get_job_output`, with log content treated as untrusted data and no writes/artifacts. Add the README and update the provider/plugin documentation. Add skill contract tests and update provider expectations. Do not add a live smoke test because no CircleCI credential is available in this build environment.
- **Test seam:** Skill text and discovery, manifest/provider registry, plugin layout and the full plugin test directory.
- **Edge cases:** Disabled plugin → no namespace or skill; incomplete credential → the Settings/login path remains clear; a skill function name without a registered tool → layout test failure; documentation must not imply CLI installation or environment-token projection.
- **Deliverable:** The plugin is discoverable, documented, policy-gated and covered by the repository's generic plugin contracts.
- **Verify:** `scripts/dev test plugins/circleci tests/test_plugin_layout.py tests/test_plugin_manifest.py tests/test_providers.py tests/test_skills.py` passes; `scripts/dev ruff check .`; `scripts/dev ruff format --check .`.
- **Outcome:** Pending.

## Deviations

- None yet.

## Risks

- The API v3 documentation lists the stdout/stderr operations but does not provide a normal response schema in the rendered reference. The implementation must keep the text response parser isolated and record any live-account mismatch if one is discovered.
- No live CircleCI token is available for this build, so live permission, retention and server-response behavior will not be verified.
- CircleCI token permissions can be broader than the plugin's endpoint allowlist. The README and skill must state that the allowlist protects the Archie tool surface, not the underlying token.

## Review

- Plan review: pending.
- Code review: pending.
- Merge risk: pending.

## Outcome

Pending.

PR: pending

## Follow-ups

- Add failed-test results and resource usage after the status/log tools have seen real use.
- Add artifact metadata without downloading or following artifact URLs.
- Add a bounded composite failure summary only if the primitive workflow is repeatedly used together.
- Consider CircleCI Server support with an admin-configured HTTPS host and compatibility checks.
