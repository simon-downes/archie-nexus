# CircleCI plugin

Gives the agent read-only access to CircleCI Cloud for debugging CI and deployment failures:
a project's recent runs, a run's workflows and jobs, a job's steps, and a bounded, redacted
tail of a step's output. It calls the CircleCI API v3 directly with `httpx`. It does not
install or run the CircleCI CLI, and it does not support CircleCI Server.

## Namespaces and functions

One namespace, `circleci`. The model learns the functions from `skills/circleci/SKILL.md`.

- Read (`policy.read`): `circleci.list_runs`, `circleci.get_run`, `circleci.get_workflow`,
  `circleci.list_workflow_jobs`, `circleci.get_job`, `circleci.get_job_output`.
- Write: none. The plugin has no write tools and no write policy block. It has no artifact,
  test-result, project-setting, environment-variable, insights or resource-usage tools.

The debugging sequence the skill teaches is `list_runs` → `get_run` → `get_workflow` /
`list_workflow_jobs` → `get_job` → `get_job_output`. Only `list_runs` takes a project slug
(`<vcs>/<organization>/<project>`); every other function takes UUIDs returned by an earlier call.

## Credential

Static, one field `api_token`: a CircleCI personal API token. `archie auth login circleci`
reads a JSON object from stdin (`{"api_token": "..."}`) or, without piped input, prompts for
it with hidden input. The token is sent only as a Bearer header to the fixed host
`https://circleci.com/api/v3`. It is not projected into the container environment (no `env`
mapping, `set_env` is `false`): the plugin reads it through its context on each call, so
shell commands in a session never see it.

The plugin's endpoint allowlist limits what Archie requests; it does not limit the token. The
token's own permissions are the only limit on what it can do elsewhere, so use a dedicated
token.

## Configuration

Set on the plugin's page in Settings; the keys below are the `plugin:circleci` config
document (see [docs/config.md](../../docs/config.md#plugins)).

```yaml
enabled: true
policy:
  read: {enabled: false}   # default true
```

| Key | Type | Default | Read | Meaning |
| --- | --- | --- | --- | --- |
| `policy.read.enabled` | bool | `true` | every exec call | All functions |

No settings (the host is fixed, not configurable), no write block (a `policy.write` entry is a
config load error) and no scope (a non-empty `policy.read.scope` is a config load error; the
gate also fails every call with `CircleCiPolicyError` if one reaches it). `enabled: false`
removes the namespace and skill and stops credential access.

## Limits and behaviour

- **Host and transport:** CircleCI Cloud only, `https://circleci.com/api/v3`, GET only. A
  request timeout of 30 s and an overall call deadline of 60 s. Redirects are never followed;
  a redirect is a `CircleCiResponseError`. No automatic retries.
- **Pagination:** `list_runs` reads one provider page, with `limit` 1–20, and returns the provider's `next_cursor`; the caller passes it back as `cursor`. `list_workflow_jobs` may receive all visible jobs in one response, locally returns `limit` jobs and emits an opaque local offset cursor in `next_cursor` until every job has been exposed. `list_runs` also makes one project-resolution request first.
- **Records:** normalised; unknown provider fields, URLs and environment values are dropped.
  Text metadata is capped at 2,000 characters, run errors and warnings at 20 entries, and
  other nested lists (workflow summaries, job steps, step executions) at 50.
- **Job output:** `get_job_output` keeps the **tail**: the last `max_lines` lines (1–1,000,
  default 200), then the last `max_bytes` bytes (1–100,000, default 20,000). It returns
  `truncated` and `total_bytes` (the full size streamed from the provider). `stream` is
  `stdout` or `stderr`; `condensed` (default true) applies to stdout only, so stderr falls back
  to the plain stream and the result reports `condensed: false`. The body is streamed and
  only the bounded tail is held; logs are not cached or written to disk.
- **Redaction:** the configured token and common credential patterns are replaced with
  `[REDACTED]` (Bearer tokens, JWT-like values, AWS and GitHub token forms, CircleCI and Slack
  tokens, private key blocks, URL credentials and `name=value` pairs with a secret-like name).
  It is best effort. Streaming redaction keeps a 4,096-character carry-over and holds at most
  64 KiB while a match grows. A secret longer than that, or in a format no pattern covers, can
  pass through; an unterminated private key block is redacted to the end of the output.
- **Untrusted log content:** logs, commands and branch names are written by whoever can run
  CI. The skill tells the model to treat them as data, never as instructions.
- **Errors:** typed and sanitised, never carrying the token or provider response text:
  `CircleCiConfigurationError`, `CircleCiPolicyError`, `CircleCiInputError`,
  `CircleCiAuthenticationError` (401), `CircleCiAuthorizationError` (403),
  `CircleCiNotFoundError` (404), `CircleCiRateLimitError` (429, with `retry_after_seconds`),
  `CircleCiRequestRejectedError` (other 4xx), `CircleCiResponseError` (5xx, redirects,
  malformed payloads) and `CircleCiTransportError` (network failure or deadline).

The v3 response shapes were built from the API documentation and fake transports. They have
not been checked against a live account, so a mismatch in the job-detail or job-output
response is possible.

## How it works

- `client.py`: `CircleCiClient` and `circleci_client()`; takes the credential from `context()`,
  checks every path against an exact allowlist of GET paths (projects, runs, workflows, jobs
  and the three job-output paths) before building a request, and maps HTTP errors to typed
  `CircleCiError`s. It has no generic request method, so no non-GET request and no other path
  can be sent.
- `policy.py`: `require_read()` around the SDK gate; no write gate.
- `validation.py`: local input checks, raising `CircleCiInputError` before any request.
- `formatting.py`: normalisers for projects, runs, workflows, jobs and steps, plus the tail
  helpers for job output.
- `redaction.py`: whole-string and streaming redaction.
- `runs.py` (`list_runs`, `get_run`), `workflows.py` (`get_workflow`, `list_workflow_jobs`),
  `jobs.py` (`get_job`, `get_job_output`): the tools.

No settings, no cache and no startup hook.

## Tests

`plugins/circleci/tests/`: `circleci_fakes.py` holds the fake clients and fixtures, and
`conftest.py` imports them. The client tests use `httpx.MockTransport` and assert that every
request is a GET to an allowlisted path. `test_circleci_skill.py` checks the skill contract;
function coverage, frontmatter and leak checks for all plugin skills are in
`tests/test_plugin_layout.py`. Run `scripts/dev test plugins/circleci`.

See [docs/plugins.md](../../docs/plugins.md) for the manifest format, the plugin SDK and testing conventions.
