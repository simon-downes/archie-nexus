# 134 — CircleCI read-only plugin

Status: done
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
| D4 | Read-only enforcement | A GET-only client with exact allowlisted v3 paths and no generic request method | A method/path client that permits POST search; arbitrary API paths; relying only on CircleCI token permissions | The existing incident.io client shows the GET-only method pattern; the exact path allowlist is new here because the v3 API exposes sensitive read endpoints alongside the required status/log paths | self |
| D5 | Public tool surface | `list_runs`, `get_run`, `get_workflow`, `list_workflow_jobs`, `get_job`, `get_job_output` | A single composite diagnostic tool; mutation tools; artifacts, tests, resource usage and insights in the first release | Primitive calls make pagination, partial failures and output limits explicit. The skill can teach the debugging sequence without introducing an unbounded fan-out tool | user Q1 / self |
| D6 | Project targeting and tool arguments | `list_runs(project_slug, limit=10, cursor=None)` resolves a slug; `get_run(run_id)`, `get_workflow(workflow_id)`, `list_workflow_jobs(workflow_id, limit=20, cursor=None)`, `get_job(job_id)` and `get_job_output(job_id, step_num, execution=0, stream="stdout", condensed=True, max_lines=200, max_bytes=20000)` use UUIDs | A required plugin setting; deriving a project from the local Git remote; accepting arbitrary project IDs wherever a slug is expected | Sessions may inspect more than one project, and the v3 API requires UUIDs for scoped collections; explicit signatures prevent the implementor from inventing filters or targeting modes | self |
| D7 | Output handling | Normalize provider records, cap metadata collections, return the tail of job output capped at 20,000 bytes and 200 lines by default, allow caller bounds up to 100,000 bytes and 1,000 lines, return truncation metadata, default to condensed stdout and redact secrets | Raw provider payloads; unbounded logs; head-only truncation; automatic artifact URL fetching; full log caching | CI failures usually end with the useful error; bounded tail output fits the exec surface and reduces secret exposure | self |
| D8 | API errors and retrying | Typed errors for configuration, policy, authentication, authorization, not-found, rate-limit, rejected request, malformed response and transport failures; no automatic retry | Provider messages/raw response bodies; hidden retries | Existing read-only plugins surface actionable typed failures, and callers can retry idempotent reads deliberately after a rate-limit or transport error | self |

## Requirements

- MUST register a `circleci` plugin with one `api_token` static credential, one `circleci` namespace and a read policy enabled by default.
  - AC: manifest loading exposes `PROVIDERS["circleci"]` as a static provider with only `api_token`; `CREDENTIAL_TYPES["circleci"]` has only `api_token`; the plugin layout and provider registry tests pass.
- MUST keep the CircleCI token inside `context().credentials` and send it only as a Bearer header to the fixed Cloud API host.
  - AC: client transport tests observe `https://circleci.com/api/v3/...` and `Authorization: Bearer ...`; no credential value appears in a result or typed error; missing or unreadable credentials fail before the first request.
- MUST expose exactly the six read tools `circleci.list_runs`, `circleci.get_run`, `circleci.get_workflow`, `circleci.list_workflow_jobs`, `circleci.get_job` and `circleci.get_job_output`.
  - AC: registration tests find exactly those six names under the `circleci` namespace, with no native-tool registration; runner namespace execution resolves at least one tool through the plugin context.
- MUST resolve a validated CircleCI project slug through API v3 before `list_runs`; all other public tools MUST accept UUID identifiers only.
  - AC: a fake project response supplies its UUID to the subsequent `/runs` request; malformed slugs, empty IDs and invalid limits raise a local input error without a request.
- MUST return normalized run, workflow and job records with bounded lists and provider timestamps/statuses preserved as fields.
  - AC: formatting tests omit raw provider payloads and sensitive parameter/environment values, normalize the v3 `data`/`attributes`/`references` shape, and cap nested records at 50.
- MUST allow only these GET v3 paths: `/api/v3/projects` for slug resolution; `/api/v3/runs` and `/api/v3/runs/{uuid}`; `/api/v3/workflows/{uuid}`; `/api/v3/jobs` and `/api/v3/jobs/{uuid}`; and `/api/v3/jobs/{uuid}/stdout`, `/stderr` or `/stdout/condensed` for selected output.
  - AC: client tests reject a non-allowlisted path and every mutating CircleCI path, including trigger, rerun, cancel, approve, project settings, environment variables and artifacts; a transport handler fails if any request is not `GET`.
- MUST return one provider page for `list_runs`, with `limit` capped at 20 and an optional provider cursor; `list_workflow_jobs` MUST make one collection request, cap the local result at `limit`, and expose an opaque cursor for later local slices when the provider returns more jobs.
  - AC: fake run responses preserve the provider cursor for the next call, fake workflow-job responses produce `offset:<n>` cursors for later slices, `limit > 20` is rejected, and neither tool requests a second provider page.
- MUST expose bounded job output with `stream` (`stdout` or `stderr`), `step_num`, `execution`, `condensed`, `max_lines` and `max_bytes` validation. Output MUST retain the tail, default to 200 lines and 20,000 bytes, and reject caller bounds above 1,000 lines or 100,000 bytes.
  - AC: output tests select the expected endpoint/query parameters, reject invalid stream/step/execution/limits, cap output at the chosen tail bounds, return `truncated` metadata, and reject `max_lines=1001` or `max_bytes=100001.
- MUST redact the configured CircleCI token and common credential-bearing patterns from returned job output, and MUST never follow redirects for log or provider requests. Provider errors MUST expose only a fixed category and parsed retry delay, never response details.
  - AC: redaction tests cover Bearer tokens, JWT-like values, AWS/GitHub token forms, PEM blocks and URL credentials; a redirect response becomes a response/transport error without a second request; provider error strings contain neither the token nor response-body text.
- MUST map HTTP failures without exposing response bodies: 401 → `CircleCiAuthenticationError`, 403 → `CircleCiAuthorizationError`, 404 → `CircleCiNotFoundError`, 429 → `CircleCiRateLimitError` with parsed `retry_after_seconds`, 400/other 4xx → `CircleCiRequestRejectedError`, other 5xx or malformed payloads → `CircleCiResponseError`, and network/deadline failures → `CircleCiTransportError`; configuration, policy and local validation use `CircleCiConfigurationError`, `CircleCiPolicyError` and `CircleCiInputError`.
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
- `plugins/circleci/client.py` — credential lookup, exact GET path allowlist, timeouts, API envelope parsing, text/JSON requests and typed errors.
- `plugins/circleci/redaction.py` — configured-token replacement and bounded pattern redaction for returned output.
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
- `tests/test_providers.py`, `tests/test_credentials_models.py`, `tests/test_orchestrator_credentials.py`, `tests/test_tool_policy_live.py`, `tests/test_nexus_config.py` — provider, credential and enabled-plugin expectations.
- `tests/test_plugin_layout.py` — include the new context-based plugin in the direct-read guard and generic contract coverage.
- `docs/config.md`, `docs/auth-credentials.md`, `docs/architecture.md` — user-facing plugin/provider documentation.

### Data model

All public tools return JSON-serializable dictionaries with normalized fields:

- `list_runs` returns `{"project": {"id", "slug", "name"}, "runs": [...], "next_cursor": str | None}`. Each run keeps `id`, `number`, `phase`, `current_outcome`, `created_at`, `errors`, `warnings`, `branch`, `tag`, `revision`, `event_type`, `pipeline_id` and only the bounded `workflows` summary embedded in the collection response.
- `get_run` returns one normalized run from `GET /api/v3/runs/{uuid}` and does not make follow-up workflow requests.
- `get_workflow` returns `id`, `name`, `tag`, `phase`, `outcome`, `current_outcome`, `created_at`, `ended_at`, `run_id` and `project_id`.
- `list_workflow_jobs` returns `{"workflow_id", "jobs": [...], "next_cursor": str | None}`. Each job summary keeps `id`, `number`, `name`, `type`, `phase`, `outcome`, `started_at`, `ended_at`, `run_id` and `project_id`.
- `get_job` returns job metadata plus `steps`, where each step keeps `name`, `type`, `num`, `phase`, `outcome`, `exit_code`, timestamps, `command` and byte counts. It keeps parallel execution indexes and omits provider URLs, environment values and raw payload members.
- `get_job_output` returns `{"job_id", "step_num", "execution", "stream", "condensed", "output", "truncated", "total_bytes"}`. `output` is the redacted tail. `total_bytes` is the complete byte count observed while streaming the provider response, even when the returned tail is smaller; UTF-8 decoding uses replacement for an incomplete boundary byte sequence.

Unknown provider fields are ignored. Text metadata is capped at 2,000 characters, error and warning lists at 20 entries, and other nested lists at 50 entries. Empty collections remain distinct from request failures.

### Data flow

A public tool validates arguments, calls `require_read()`, resolves its own plugin context credential, and uses a short-lived `CircleCiClient`. `list_runs` calls `GET /api/v3/projects?filter[slug]=...`, extracts the single project UUID, then calls `GET /api/v3/runs?filter[project_id]=...&page[limit]=...&page[cursor]=...`. `get_run` calls `GET /api/v3/runs/{id}`. `get_workflow` calls `GET /api/v3/workflows/{id}`. `list_workflow_jobs` calls `GET /api/v3/jobs?filter[workflow_id]={id}&page[limit]=...&page[cursor]=...`. `get_job` calls `GET /api/v3/jobs/{id}`. `get_job_output` calls one of the three fixed job-output paths with `filter[step_num]` and `filter[execution]`. The client builds only these fixed API v3 paths, sends a Bearer header, sets `follow_redirects=False` following `plugins/google/common.py`, maps provider failures to typed errors and returns provider data to a formatter. A slug with no visible project raises not-found; more than one matching project is a malformed-response error. The formatter drops unknown/raw fields, bounds lists and calls `redaction.py`. The output stream is redacted with carry-over before the bounded tail is retained; logs are not cached.

### Error handling

Local configuration, policy and input errors happen before network access. Authentication and authorization errors surface with fixed messages. Missing resources surface as not-found errors. Rate limits expose only a parsed retry delay and do not retry automatically. Malformed responses and transport/deadline failures surface as response or transport errors. Collection calls return one page and an opaque `next_cursor`; they never claim to have read later pages.

### Non-functional

- Fixed host and HTTPS only; no redirects and no arbitrary URL or path input.
- Request timeout: 30 seconds; overall tool deadline: 60 seconds.
- Per-call collection limit: at most 20 provider items; nested formatting cap: 50; one provider page per collection call.
- Job output retains the tail. Defaults are 200 lines and 20,000 bytes; caller bounds are 1–1,000 lines and 1–100,000 bytes.
- Provider error messages and response bodies are never returned verbatim. `plugins/google/common.py` is the redirect-disabled client precedent; `plugins/datadog/client.py` is the configured-secret redaction precedent.

### Config / infra

The manifest adds a static credential provider named `circleci`. It has no `env`, `set_env` or settings block. Enabling the plugin makes its six exec tools and skill available in new sessions; disabling it removes both and stops credential access. No Dockerfile, image, host route or shared contract changes are needed.

## Milestones

### [ ] M1 — CircleCI status tools work against a fake API

- **Approach:** Add the manifest, client, policy, validation and formatting modules, and update the manifest-derived provider, credential-set and enabled-plugin expectations in `tests/test_providers.py`, `tests/test_credentials_models.py`, `tests/test_orchestrator_credentials.py`, `tests/test_tool_policy_live.py` and `tests/test_nexus_config.py` in the same milestone. Implement project resolution plus `list_runs`, `get_run`, `get_workflow` and `list_workflow_jobs` using the API v3 GET endpoints and one-page cursor semantics. Follow `plugins/incident_io/client.py`, `policy.py`, `formatting.py` and its fake fixtures. Register the package through the manifest loader; do not add a core tool import. The runner registration test follows `plugins/incident_io/tests/test_incident_io_reads.py::test_runner_exposes_incident_io_namespace`.
- **Test seam:** Public async tools with fake clients, client requests through `httpx.MockTransport`, runner namespace registration and manifest-derived provider registries.
- **Edge cases:** Missing credential → configuration error before a request; disabled read policy → policy error before credential access; bad slug/UUID/limit → input error; no matching project → not-found; multiple matching projects or malformed envelope → response error; 401/403/404/429/malformed response/transport failure → typed sanitized error.
- **Deliverable:** A session can list recent runs for a Cloud project and drill into a run's workflows and workflow jobs without any mutating API request.
- **Verify:** `scripts/dev test plugins/circleci/tests/test_circleci_client.py plugins/circleci/tests/test_circleci_runs.py plugins/circleci/tests/test_circleci_workflows.py tests/test_plugin_manifest.py tests/test_providers.py tests/test_credentials_models.py tests/test_orchestrator_credentials.py tests/test_tool_policy_live.py tests/test_nexus_config.py` passes; `test_circleci_client.py` asserts every transport request is GET and matches the allowlist. The generic plugin layout contract waits until M3, when all six tools and their documentation exist.
- **Outcome:** Built the manifest, GET-only client, policy, validation, formatting, run/workflow tools and fake tests. Updated all manifest-derived provider, credential and enabled-plugin expectations. The M1 Verify command passed with 313 tests; Ruff check and format check passed. `list_runs` resolves a slug then makes one runs request; `list_workflow_jobs` makes one jobs request and caps the returned list at the caller's limit.

### [ ] M2 — Bounded job inspection and logs work

- **Approach:** Add `redaction.py`, `jobs.py` and the job formatter. Implement `get_job` from `GET /api/v3/jobs/:id`, preserving bounded step metadata and parallel execution indexes. Implement `get_job_output` against stdout, stderr and condensed stdout, with fixed query parameters, `follow_redirects=False`, tail buffering, redaction and byte/line caps. Add tests for output selection, truncation, redaction and redirect refusal.
- **Test seam:** Public `circleci.get_job` and `circleci.get_job_output` calls with fake JSON/text transports.
- **Edge cases:** Invalid step or execution → local input error; empty output → an explicit empty string with `truncated: false`; output over either bound → bounded tail plus `truncated: true`; redirect → no follow-up request; secret-like log text → redacted before return.
- **Deliverable:** The model can identify a failed step and retrieve a bounded, redacted condensed or raw output window for a selected parallel execution.
- **Verify:** `scripts/dev test plugins/circleci/tests/test_circleci_jobs.py plugins/circleci/tests/test_circleci_client.py` passes, including assertions for max 20,000 bytes, max 200 default lines, redaction and no redirects.
- **Outcome:** Added `jobs.py`, `redaction.py`, job formatting, streaming output support and six-tool registration. The client now allowlists job detail and stdout/stderr/condensed endpoints. M2 tests cover metadata, endpoint selection, tail bounds, invalid UTF-8, bounded memory, no cache/file writes, redirects, status errors and credential-pattern redaction. The M2 Verify command passed with 216 tests; M1 focused tests still pass; full Ruff check and format check pass.

### [ ] M3 — Skill, documentation and repository contracts are complete

- **Approach:** Complete the discoverability slice by writing the skill around the sequence `list_runs → get_run → get_workflow/list_workflow_jobs → get_job → get_job_output`, with log content treated as untrusted data and no writes/artifacts. Add `plugins/circleci/README.md` with the `circleci` namespace, `api_token` credential, six functions, configuration and a link to `](../../docs/plugins.md)`. Update the provider/plugin documentation. Add skill contract tests and complete the generic layout expectations. The generic layout test runs here because all six tools and their documentation now exist. Do not add a live smoke test because no CircleCI credential is available in this build environment.
- **Test seam:** Skill text and discovery, manifest/provider registry, plugin layout and the full plugin test directory.
- **Edge cases:** Disabled plugin → no namespace or skill; incomplete credential → the Settings/login path remains clear; a skill function name without a registered tool → layout test failure; documentation must not imply CLI installation or environment-token projection.
- **Deliverable:** The plugin is discoverable, documented, policy-gated and covered by the repository's generic plugin contracts.
- **Verify:** `scripts/dev test plugins/circleci tests/test_plugin_layout.py tests/test_plugin_manifest.py tests/test_providers.py tests/test_credentials_models.py tests/test_orchestrator_credentials.py tests/test_tool_policy_live.py tests/test_nexus_config.py tests/test_skills.py` passes; `scripts/dev ruff check .`; `scripts/dev ruff format --check .`.
- **Outcome:** Added the CircleCI README, skill and skill contract test; documented the plugin in the catalog, configuration, credentials and architecture docs; and added `circleci` to the direct-context plugin layout guard. The M3 Verify command passed with 574 tests; Ruff check passed; format check found 489 files formatted; the full suite passed with 7,610 tests. No live API smoke test was run.

## Deviations

- M1: CircleCI v3 run resources do not provide a `web_url` field in the documented response, so normalized runs and workflows omit that planned convenience field rather than inventing one.
- M1: The v3 jobs endpoint documentation says `filter[workflow_id]` ignores page parameters and returns all workflow jobs. The tool requests the collection once, locally caps the returned jobs at the caller's limit, and emits an opaque `offset:<n>` cursor so later slices remain reachable. Live behavior remains unverified.
- M1: CircleCI v3 errors use one `error` object rather than an `errors` list. The client exposes only fixed typed messages, as planned.
- M2: CircleCI v3 provides condensed output for stdout only. `get_job_output(stream="stderr", condensed=True)` safely falls back to the uncondensed stderr endpoint and returns `condensed: false`.
- M2: The v3 job-detail schema is not verified against a live account. The formatter accepts the documented `attributes.steps` shape and a defensive `{items: [...]}` variant, supports per-step `executions`, and drops unknown members.
- M2: `step_num` is validated to 0–10,000 and `execution` to 0–1,000, extending the plan's input bounds to prevent unreasonable path queries.
- M2: Streaming redaction uses a 4,096-character carry-over and a 64 KiB hold cap. Unterminated PEM blocks redact the remainder of the returned stream; secrets longer than the hold cap are not fully covered.

## Risks

- The API v3 documentation lists the stdout/stderr operations but does not provide a normal response schema in the rendered reference. The implementation must keep the text response parser isolated and record any live-account mismatch if one is discovered.
- No live CircleCI token is available for this build, so live permission, retention and server-response behavior will not be verified.
- CircleCI token permissions can be broader than the plugin's endpoint allowlist. The README and skill must state that the allowlist protects the Archie tool surface, not the underlying token.

## Review

- Plan review: 2 passes. The first pass found milestone timing, pagination, output-tail, path-allowlist, result-shape, test-registry and redaction gaps. The revised plan moved provider expectations into M1, made the client GET-only with explicit paths, fixed one-page cursor behavior and tail bounds, named the output shapes/error classes/redaction order, and deferred the generic layout test to M3. The second pass found only the sequencing and endpoint-detail issues fixed in that revision; no unresolved findings remain.
- Code review: roles `general` and `risk`, one round. Both reviewers found the workflow-job truncation could hide failures after job 20; fixed with local `offset:<n>` cursors and updated the README/skill/tests. Risk found decompressed HTTP chunks could exceed the memory bound; fixed `aiter_bytes(chunk_size=64 KiB)`. General found a tautological final-redaction test and an inaccurate `get_run` workflow-summary description; removed the redundant final pass/test and made the skill state that workflow IDs come from `list_runs` when present. Risk also noted run error/branch text was not redacted; run normalization now applies the same redactor and has a regression test. No findings were rejected. Remaining reviewer questions are documented as intentional limits: raw large logs may time out under the 60-second deadline, and absent workflow summaries cannot be recovered because the unscoped workflow-list endpoint is out of scope.
- Merge risk: High: CI output is sensitive and redaction is best effort, but the token is not exported, requests are fixed GET-only paths, output is bounded and tested, and the plugin never follows redirects or exposes artifact URLs.

## Outcome

Delivered a Cloud-only, read-only CircleCI API v3 plugin under `plugins/circleci/`. It stores a static `api_token` without exporting it to the session environment, exposes six `circleci.*` exec tools for runs, workflows, jobs and bounded step output, and uses a fixed GET-only endpoint allowlist. Job output is streamed, tail-limited, redacted as best effort and never cached; workflow jobs use local offset cursors when CircleCI returns more than the requested slice. The skill and repository docs explain the debugging flow, policy, token warning, limits and untrusted log content.

Evidence: M1 focused verification passed with 313 tests; M2 verification passed with 216 tests; M3 verification passed with 574 tests; the full suite passed with 7,611 tests and one pre-existing Starlette deprecation warning. `scripts/dev ruff check .` and `scripts/dev ruff format --check .` passed. The general and risk code reviews ran once, and all agreed findings were fixed.

Not verified: live CircleCI permission, retention and v3 job-response behavior; no authorized CircleCI token was available. The Docker image was not built because Docker is unavailable in this environment, and the plugin does not change the image.

PR: https://github.com/simon-downes/archie-nexus/pull/118

## Follow-ups

- Add failed-test results and resource usage after the status/log tools have seen real use.
- Add artifact metadata without downloading or following artifact URLs.
- Add a bounded composite failure summary only if the primitive workflow is repeatedly used together.
- Consider CircleCI Server support with an admin-configured HTTPS host and compatibility checks.
