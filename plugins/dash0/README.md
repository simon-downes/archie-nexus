# Dash0 plugin

Gives the agent read-only, bounded access to Dash0 observability data and configuration in every
dataset its token can read: the dataset list, logs, PromQL metrics (instant and range), spans,
single traces, failed checks (alerting issues), and the dashboards, check rules, views, synthetic
checks, SLOs, recording rules and signal-to-metrics rules that are configured. It calls the Dash0
REST API directly with `httpx`; it does not run the `dash0` CLI.

## Namespaces and functions

One namespace, `dash0`. The model learns the functions from `skills/dash0/SKILL.md`.

- Read (`policy.read`), datasets: `dash0.list_datasets`, the organization's datasets as `slug`
  and `name`.
- Read (`policy.read`), telemetry: `dash0.query_logs`, `dash0.query_metrics`,
  `dash0.query_metric_range`, `dash0.query_spans`, `dash0.get_trace`,
  `dash0.query_failed_checks`.
- Read (`policy.read`), configuration: one list and one get function for each of seven asset
  families. `list_*` takes `limit=50` (1-100); `get_*` takes `asset_id`, an ID or origin of 1-256
  path-safe characters.

Every function except `list_datasets` takes a required first argument `dataset`, the dataset
slug.

  | Family | List | Get |
  | --- | --- | --- |
  | Dashboards | `dash0.list_dashboards` | `dash0.get_dashboard` |
  | Check rules | `dash0.list_check_rules` | `dash0.get_check_rule` |
  | Views | `dash0.list_views` | `dash0.get_view` |
  | Synthetic checks | `dash0.list_synthetic_checks` | `dash0.get_synthetic_check` |
  | SLOs | `dash0.list_slos` | `dash0.get_slo` |
  | Recording rules | `dash0.list_recording_rules` | `dash0.get_recording_rule` |
  | Signal-to-metrics rules | `dash0.list_signal_to_metrics` | `dash0.get_signal_to_metrics` |

- Write: none. The plugin has no write tools and no write policy block. Dash0 configuration
  (dashboards, check rules, views) is managed with infrastructure as code.

Not included: organisation-level resources other than the dataset list, single dataset settings,
notification channels, teams, members, auth tokens, telemetry ingestion, OAuth, any write, and
raw or generic API access (there is no kind or path argument).

## Credential

Static, one field `auth_token`: a Dash0 secret auth token. Create a dedicated token with
read-only access (`*:read`). Its dataset restriction is the dataset boundary: the agent can read
every dataset the token can, and a request for any other fails with `Dash0AuthorizationError`.
It is not yet verified that a read-only token may call the dataset list; if it may not,
`list_datasets` fails with `Dash0AuthorizationError` and the other functions still work. `archie auth login dash0`
reads a JSON object from stdin (`{"auth_token": "..."}`) or, without piped input, prompts
for it with hidden input. The token is sent as a Bearer token. Not projected into the
container environment; the plugin reads it through its context on each call.

## Configuration

Set on the plugin's page in Settings; the keys below are the `plugin:dash0` config document
(see [docs/config.md](../../docs/config.md#plugins)).

```yaml
enabled: true
settings:
  api_url: https://api.eu-west-1.aws.dash0.com
policy:
  read: {enabled: true}     # default
```

| Key | Type | Default | Read | Meaning |
| --- | --- | --- | --- | --- |
| `settings.api_url` | str | none | every call | Dash0 API endpoint. `https` on a `*.dash0.com` host, no userinfo, port, path, query or fragment; anything else is `Dash0ConfigurationError` |
| `policy.read.enabled` | bool | `true` | every exec call | All functions |

No write block (a `policy.write` entry is a config load error) and no scope (a non-empty
`policy.read.scope` is a config load error; the gate also fails every call with
`Dash0PolicyError` if one reaches it). `enabled: false` removes the namespace and skill.

## How it works

- `client.py`: `Dash0Client` and `dash0_client()`; takes the token and `api_url` from
  `context()`, applies a 30 s request timeout and a 60 s overall deadline, maps HTTP
  errors to typed `Dash0Error`s and redacts the token from provider error text. No retries.
  Redirects are not followed.
- `policy.py`: `require_read()` around the SDK gate; no write gate.
- `validation.py`: local input checks (dataset slugs, limit 1-100, time windows of at most 24
  hours, filters, PromQL text, trace IDs, asset IDs, step and precision), raising
  `Dash0InputError` before any request.
- `formatting.py`: bounded normalisers. They keep Dash0's OTLP, Prometheus and asset shapes,
  cap records and assets to the requested limit, bound strings, nesting and list length, and
  report `truncated` when records, series or assets are cut; telemetry field clipping remains
  represented by the existing bounded value marker.
- `datasets.py`, `logs.py`, `metrics.py`, `traces.py` (spans and trace), `checks.py`,
  `assets.py` (configuration reads): the tools.

Safety rules enforced in code:

- The client sends only the six `(method, path)` pairs in `client._ALLOWED`, all POST
  queries, `GET` of `client.DATASETS_PATH` with no query parameters, and `GET` of the seven
  fixed asset roots in `client.ASSET_ROOTS`, each optionally
  followed by one validated asset ID (letters, digits and `. _ : ~ @ = -`, at most 256
  characters, no slash, `%`, query or fragment). Any other request raises `Dash0PolicyError`
  before anything is sent, so there is no arbitrary-path read and no write.
- Every request except the dataset list carries the caller's validated `dataset` (in the body
  for queries, as the only query parameter `dataset` for asset reads).
- Asset lists are cut locally to `limit`; no other query parameter is sent. Asset results keep
  Dash0's JSON shape with strings, nesting and list lengths bounded, and report `truncated`.
- The host must end in `.dash0.com`, so the token cannot be sent elsewhere.

No settings beyond `api_url`, no cache and no startup hook.

## Tests

`plugins/dash0/tests/`: `dash0_fakes.py` holds `FakeClient` (canned responses keyed by
`(method, path)`, checked against the real allowlist), sample OTLP and Prometheus builders and
the fixtures `dash0_context_installed` (autouse), `fake` and `policy`; `conftest.py` imports
them. Run `scripts/dev test plugins/dash0`.

See [docs/plugins.md](../../docs/plugins.md) for the manifest format, the plugin SDK and testing conventions.
