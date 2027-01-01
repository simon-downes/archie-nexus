# Authentication and credentials

This document describes how Archie Nexus authenticates providers, stores credentials, exposes auth APIs, and makes credentials available to agent containers. It is about plugin and provider credentials. Logging a person in to the orchestrator (the setup flow, passwords and TOTP, `archie login`) is a separate system described in [User login](login.md); the `/api/auth/*` routes below need that login like every other orchestrator route.

## Overview

Nexus has four cooperating parts:

- **CLI** — starts authentication, gathers static credentials, opens the OAuth browser flow, and displays redacted status.
- **Web client** — each plugin's page in Settings › Plugins, where every user sees the credential status and admins also change credentials, connect OAuth accounts and manage OAuth clients (see [Plugin pages](#plugin-pages)).
- **Orchestrator** — owns the client-facing `/api/auth/*` HTTP API, OAuth state, discovery, token exchange, refresh, validation, and credential persistence in `archie.db`.
- **Shared credential package** — defines provider schemas, typed credential records, provider metadata and API DTOs, plus the reader of the legacy `credentials.yaml` used only to import it.

Credentials are stored encrypted in the orchestrator's database, `<ARCHIE_HOME_DIR>/archie.db` (by default `~/.nexus/archie.db`), with a key that is supplied when the orchestrator starts and never stored (see [Credential storage](#credential-storage)). Agent containers never read them: they get them from the orchestrator (see [Agent container access](#agent-container-access)).

## Supported providers

| Provider | Auth type | Credential fields | Login input |
| --- | --- | --- | --- |
| `notion` | OAuth | access/refresh token and OAuth metadata | Browser OAuth flow |
| `slack` | OAuth | access/refresh token and OAuth metadata | Browser OAuth flow |
| `google` | OAuth | access/refresh token and OAuth metadata | Browser OAuth flow |
| `github` | Static | `personal_token`, `work_token` | Prompt or JSON stdin |
| `aws` | Static | `access_key_id`, `secret_access_key`, `session_token` | AWS credential chain plus STS validation |
| `scalr` | Static | `token` | `SCALR_TOKEN`; hostname/account are settings (`plugins.scalr.settings`) |
| `cloudflare` | Static | `api_token` | `CLOUDFLARE_API_TOKEN`; account id is a setting (`plugins.cloudflare.settings.account_id`) |
| `jira` | Static | `email`, `token`, `cloud_id` | Prompt or JSON stdin |
| `bedrock` | Static | `aws_access_key_id`, `aws_secret_access_key`, `aws_session_token` | AWS credential chain plus STS validation |
| `datadog` | Static | `api_key`, `app_key` | Prompt or JSON stdin; site defaults to `app.datadoghq.eu` |
| `incident_io` | Static | `api_key` | Prompt or JSON stdin; API host is `https://api.incident.io/` |
| `circleci` | Static | `api_token` | Prompt or JSON stdin; API host is `https://circleci.com/api/v3` (Cloud only) |
| `dash0` | Static | `auth_token` | Prompt or JSON stdin; the API URL is a setting (`plugins.dash0.settings`) and the token's dataset restriction limits which datasets tools can read; no env projection |
| `kiro` | Static | `api_key` | `KIRO_API_KEY`; runs Kiro sessions (`archie start --kiro`) and their titles |
| `openai` | Static | `api_key` | `OPENAI_API_KEY`; used by the `openai-*` models |

`bedrock`, `kiro` and `openai` are the core model providers (`CORE_PROVIDERS`). They have no plugin, so no `plugin:<id>` document and no enable switch. An admin sets and removes their credentials on Settings › Providers, or with `archie auth login <provider>`. Settings › Providers also checks each stored credential when the tab loads (see [Web UI](web-ui.md#settings-pages)).

`bedrock` and `aws` are separate provider identities and separate store entries. Their fields are intentionally distinct even though both represent AWS access keys.

### Who credentials belong to

An orchestrator acts on behalf of one principal: a person, a team, or an Archie identity backed by machine accounts. It knows nothing of other installs. Operators each log in individually and share the principal's authority, so a session acts with that authority, never as the operator who started it. There is one stored credential per provider, with no scope and no owner.

- Every session gets the stored credentials when it syncs, whether or not it has an owner.
- Only an `ADMIN` writes credentials: static set and remove, OAuth login, manual refresh and removal, and OAuth clients. A `MEMBER` sees status only. The API answers a member's write with 403 `{"error": "admin required"}` and the plugin pages' POST routes with a 403 page.
- A plugin manifest has no `credential.scope` (see [Plugins](plugins.md)); the key is rejected like any other unknown key, and `CredentialStatus` has no `scope`.

To give people separate authority, run separate orchestrators.

## Credential storage

Credentials live in two tables of `archie.db` (migration 6, plus the `hints` column from migration 7 and `oauth_clients.secret_hint` from migration 9), which `migrate` keeps at mode `0600`:

- `credentials`: one row per provider (`provider` is the primary key). The provider's fields are one JSON object encrypted into the `secret` column. `kind` (`static` or `oauth`), `expires_at`, `has_refresh`, `updated_at` and `hints` are kept in plain text so status, the refresh loop and pages don't decrypt (see [Field hints](#field-hints)).
- `oauth_clients`: the admin-managed OAuth app registration of a provider: `client_id` in plain text, the encrypted `client_secret` (NULL for a public client) and `secret_hint`, the secret's masked hint (NULL for a public client; see [Field hints](#field-hints)). See [OAuth clients](#oauth-clients).

Each value is encrypted with AES-256-GCM, a random 96-bit nonce and associated data naming its place (`credential|<provider>`, `oauth_client|<provider>`), and stored as `v1.<key_id>.<base64url>`. A value copied to another provider's row fails to decrypt, and is reported as `needs_reauthentication`. Users' TOTP secrets are encrypted the same way (see [User login](login.md)).

A static credential write replaces the provider's whole row; omitted optional fields are removed. Every read-modify-write (OAuth completion, refresh, discovery metadata) re-reads and writes its row in one transaction. Known provider entries are validated against concrete `msgspec.Struct` types; unknown fields are rejected, and invalid stored data is reported as status/error information rather than returned as a credential object.

Credential values are never returned by status or provider-description APIs or the plugin pages. They should not be logged or included in command arguments.

### Field hints

A plugin manifest (for a core provider, its definition in `credentials/providers.py`) declares whether each static credential field is a secret, and a masked hint is stored for each field when the credential is saved, so a page can show which value is set without decrypting. The hints are the `hints` JSON column of `credentials` (`{field: hint}`):

- A secret field's hint is `…` and the last 4 characters of the value. When the value starts with the field's declared `prefix`, the prefix is shown first (`github_pat_…abcd`). When fewer than 8 characters follow the prefix, no characters are shown, only `…` (after the prefix, if any).
- A non-secret field's hint is the full value, such as a Jira email.
- An OAuth row has no fields to hint; its hints are `{}`.

Every credential write computes the hints. A row written before migration 7 has NULL hints; the orchestrator fills them in at startup, once a key is loaded. A row that can't be decrypted keeps NULL hints and the provider is logged. Settings › Providers shows them for the core providers and each plugin's page for its credential. An OAuth client's secret has a hint too: it is written when the client is saved, and the startup backfill fills in a client row that has a secret but no hint (every row from before migration 9). The fields are declared in the manifest's `credential.fields` (see [Declaring fields](plugins.md#credential-fields)); the core `bedrock` provider declares `aws_access_key_id` as non-secret, and `kiro` and `openai` declare the prefixes `ksk_` and `sk-`.

### The credentials key

The key is 32 random bytes, shown once as 43 base64url characters. Keep it in a password manager: it is never stored, and the database holds only a check value (`meta` rows `credentials_key_id` and `credentials_key_check`) that lets a wrong key fail start-up.

- **Creating it.** On a fresh install the first-run setup shows a generated key before the admin step and asks for it to be pasted back (see [User login](login.md#setup)). An existing install without a key gets it from the admin-only page `/admin/key` (generate, show once, paste back). While no key exists, an admin's page requests are redirected to `/admin/key`, credential API routes answer 503 `{"error": "credentials key not set up"}`, and agent syncs report each credential as an error.
- **Supplying it.** Once a key exists, `archie serve` needs it at every start: from `ARCHIE_CREDENTIALS_KEY` (removed from the process environment straight away, so no child process inherits it), else a hidden prompt on a terminal. With neither it exits with `ARCHIE_CREDENTIALS_KEY is not set and there is no terminal to prompt on`; a malformed or wrong key exits with `the credentials key does not match this database`. Before a key exists the variable is ignored with a warning.
- **Losing it.** `archie serve --reset-key` asks you to type `RESET` (terminal only), then deletes every credential and OAuth client, clears every user's TOTP secret (users enrol an authenticator again at their next login) and forgets the key, and starts with no key. Set up a new key at `/admin/key` and enter the credentials again.

### Importing `credentials.yaml`

Older installs kept credentials in plaintext in `<ARCHIE_HOME_DIR>/credentials.yaml`. Creating the key (setup or `/admin/key`) imports that file in the same transaction and then deletes it and its `.lock` file: every provider becomes its `credentials` row; for `google` and `slack` the `client_id` (the config value if set, else the stored one) and `client_secret` go to `oauth_clients` and only the tokens stay in the provider's row; unknown providers are kept as rows with their raw fields. An import error rolls everything back and keeps the file. Once a key exists the file is never read again; if one is left behind, the orchestrator logs a warning at start-up naming it, and you should delete it.

## Provider metadata and configuration

Provider behavior is defined by the `credential` block of each plugin's `plugins/<id>/plugin.yaml`; the core providers `bedrock`, `kiro` and `openai` are defined in code. A provider descriptor identifies its auth type and required fields. OAuth descriptors additionally define:

- authorization and token endpoints, when fixed;
- a discovery `server_url`, when endpoints must be discovered;
- dynamic registration support;
- requested scopes;
- nested access-token and refresh-token paths;
- the `expires_in` path;
- extra authorization parameters.

For example:

- Notion discovers from `https://mcp.notion.com` and uses the RFC 9470/RFC 8414 metadata flow.
- Slack uses nested token paths such as `authed_user.access_token` and requests `user_scope`
  covering every `slack.*` tool: conversation read/history for all four conversation types,
  `users:read` + `users:read.email`, the granular `search:read.*` scopes, `reactions:read`,
  `reactions:write`, `chat:write`, and `files:read`. Slack grants are additive — re-running
  `archie auth login slack` adds newly requested scopes to the existing token.
- Google requests offline access with consent.

Endpoints, scopes, token paths and `env`/`set_env` come from each plugin's manifest only; they are not configuration. Google and Slack use fixed endpoints and don't support dynamic client registration, so they need an admin-managed OAuth client (see [OAuth clients](#oauth-clients)); without one, login fails with "an admin must configure the OAuth client for <provider>". The client ID is part of that client, not of the config: the first `archie serve` after upgrading moves an old `plugins.<id>.auth.client_id` from `config.yaml` into the client (see [Old formats](config.md#old-formats)).

To pin the callback origin explicitly, add:

```yaml
orchestrator:
  profiles:
    default:
      host: 127.0.0.1
      port: 7600
      public_url: http://127.0.0.1:7600
```

The exact Google redirect URI is then:

```text
http://127.0.0.1:7600/auth/callback/google
```

Effective OAuth values are resolved in this order:

1. The provider's manifest (or, for Bedrock, code) defaults.
2. Persisted OAuth metadata, such as discovered endpoints and dynamically registered client IDs, where the manifest has no value. For Notion (which has a `server_url`) these live in the `notion` row; for Google and Slack the client comes from `oauth_clients` only.

### OAuth clients

An OAuth provider without a `server_url` (Google, Slack) shares one app registration for the deployment, since every login uses the same redirect URI. An admin sets it once, on the plugin's page in Settings (the OAuth client block of Settings › Plugins › Google or Slack) or with `PUT /api/auth/clients/{provider}`; it holds `client_id` and an optional `client_secret`. The Google or Slack credential then holds only `access_token`, `refresh_token` and `expires_at`, and login and refresh send the admin-managed client. Notion registers dynamically, so its client and discovered endpoints stay in the `notion` row; a later login reuses them and registers again only when the row has no `client_id`. The registration names the redirect URI of the login that made it, which is on the `public_url` origin when one is set, else the browser's origin. Without a `public_url`, log in to Notion from the same origin each time; to register again, remove the `notion` credential and connect.

### Plugin pages

An admin manages a plugin's credential on its page in Settings, `/settings/plugins/{id}` (see [Plugin pages](plugins.md#plugin-pages) for the rest of the page). Every logged-in user sees the same row read-only, with no inputs or buttons. The page works while the plugin is disabled, so a credential can be saved or connected before the plugin is enabled.

- **Static credential**: one input per manifest field, with the field's label and hint. A secret field is a password input that shows only its masked hint, and an empty input keeps the stored value. A non-secret field shows in full. A new credential needs every field. Saving a credential never enables the plugin. The row also says "Or run `archie auth login <id>` on the host." and names the environment variables the plugin exports, when its manifest sets any.
- **OAuth credential**: a Connect button. `static/settings/plugin.js` posts `/api/auth/login/{id}`, opens the provider's authorization page in a new tab, and polls `GET /api/auth/flow/{flow_id}` every 2 seconds for up to 10 minutes. It then refreshes the status line and the credential row. Completing any OAuth login enables the plugin: the callback does it, so a login from the page and `archie auth login` behave the same.
- **Connected account**: the row says who is connected, through `GET /settings/plugins/{id}/account`, an htmx fragment loaded with the page (`orchestrator/src/archie_orchestrator/oauth_identity.py`). Google shows the email from the userinfo endpoint, and Slack shows `@user in team`. Notion has no lookup and shows "Connected". An expired token is refreshed first. If the provider refuses the token, the row says "Reconnect to restore access."
- **OAuth client** (Google and Slack): the client ID in full, the secret as its masked hint, and the Redirect URI to register with the provider. They save with the page's form; an empty secret keeps the stored one, and a secret without a client ID is a field error. Notion registers its client dynamically, so its page has no client fields.
- **Enable and Disable**: Enable needs the credential first (see [Plugin pages](plugins.md#plugin-pages)). Disable… deletes the stored credential, OAuth tokens included. It keeps the plugin's settings and the admin-managed OAuth client.

The page's routes are `GET /settings/plugins`, `GET` and `POST /settings/plugins/{id}`, `POST /settings/plugins/{id}/enable`, `POST /settings/plugins/{id}/disable` and `GET /settings/plugins/{id}/account`. Every POST needs an admin (else a 403 page). The old `/auth` page and its form routes are gone: `GET /auth` answers 303 to `/settings/plugins`. The JSON API below and `GET /auth/callback/{provider}` are unchanged.

The running local CLI targets the configured default orchestrator profile. The current auth CLI does not expose remote profile selection.

## CLI commands

### `archie auth login <provider>`

This is the credential setup command for both OAuth and static providers.

#### OAuth providers

For `notion`, `slack`, and `google`:

1. The CLI calls `POST /api/auth/login/{provider}` on the local orchestrator.
2. The orchestrator resolves effective configuration and, if necessary, discovers OAuth endpoints.
3. If required, the orchestrator dynamically registers an OAuth client.
4. The orchestrator creates short-lived PKCE and state data in memory.
5. The CLI opens the returned authorization URL.
6. The provider redirects the browser to the orchestrator callback.
7. The orchestrator validates the flow, exchanges the authorization code, normalizes token fields, and stores the credential in the provider's row (the callback itself needs no login; the flow stays bound to the admin who started it).
8. The CLI polls `GET /api/auth/flow/{flow_id}` until the flow succeeds or fails.

The browser callback is orchestrator-owned. The authorization code and PKCE verifier remain inside the orchestrator flow; they are not returned to the CLI.

Completed flows retain only redacted outcome information for a short retention period. Flow status does not expose the OAuth CSRF state or credential values.

#### Static providers

For `aws` and `bedrock`, the CLI uses boto3’s standard AWS credential chain. This supports environment credentials, AWS config files, profiles, SSO, and role-based resolution supported by boto3. The CLI validates the resolved credentials with STS before sending them to the orchestrator.

The field mapping differs by provider:

```text
bedrock → aws_access_key_id, aws_secret_access_key, aws_session_token
aws     → access_key_id, secret_access_key, session_token
```

For Scalr, the CLI reads `SCALR_TOKEN` into `token`, or prompts for it when the variable is unset. The non-secret hostname and account are plugin settings, set in Settings › Plugins › scalr (the `settings` of the `plugin:scalr` document) and projected into agent commands as `SCALR_HOSTNAME` and `SCALR_ACCOUNT`; login prompts for them when they are missing:

```yaml
# plugin:scalr
settings:
  hostname: scalr.example.com
  account: account-name
```

A stored `scalr` entry that still has `hostname`/`account` fields (pre-settings shape) fails validation as unknown fields; set the values as `settings.hostname` and `settings.account` of the scalr plugin and re-run `archie auth login scalr`.

For Cloudflare, the CLI reads `CLOUDFLARE_API_TOKEN` into `api_token`. Login stores the token it is given (from the variable or the prompt) without checking its permissions, so use a dedicated read-only token (`CLOUDFLARE_API_TOKEN=... archie auth login cloudflare`); its permissions are the only limit on what the agent's `cf` CLI can do (see `plugins/cloudflare/README.md`). The non-secret account id is a plugin setting, projected into agent commands as `CLOUDFLARE_ACCOUNT_ID`; login prompts for it if it is unset:

```yaml
# plugin:cloudflare
settings:
  account_id: 0123456789abcdef0123456789abcdef
```

For other static providers, the CLI first uses each mapped environment variable that is set, such as `SCALR_TOKEN`. If fields are still missing, it reads a JSON object from stdin when stdin is a non-empty pipe; that object supplies all fields. Otherwise it prompts on the terminal for each missing field. Fields the manifest declares as secret (the default) are hidden while prompting; a non-secret field, such as an account email, is shown. See [Declaring fields](plugins.md#credential-fields). With no terminal, no stdin and missing fields, login fails and names the missing variables.

After the credential is saved, for both static and OAuth providers, the CLI checks the plugin's settings. It asks the orchestrator for the plugin's config document (`GET /api/config/plugins/<id>`). For each scalar setting (`str`, `int`, `float`, `bool`) with no manifest default and no configured value, it prompts on the terminal; an empty answer skips the setting. The answers are merged into the stored `settings` and saved with `PUT /api/config/plugins/<id>` at the revision the CLI read, as the logged-in admin, so the change is in the config history. If the document changed in between (409), the CLI stops and asks you to run `archie auth login <provider>` again; if a value is invalid (422), it prints the field errors and saves nothing. The CLI never edits `config.yaml`. Without a terminal, the CLI lists the missing setting keys and names the plugin's page in Settings instead. List and dict settings, such as `plugins.github.settings.work_orgs`, are never prompted for. A provider with no plugin manifest (`bedrock`, `kiro`, `openai`) has no settings and counts as enabled. Login also works for a disabled plugin: once the credential is saved, the CLI enables the plugin (`PUT /api/config/plugins/<id>` with `enabled: true`) and prints `✓ Enabled <id>.`. An OAuth login is already enabled by its callback, so the CLI changes nothing then.

Datadog uses `api_key` and `app_key` as secrets. Its non-secret site is the plugin setting `settings.site` of the datadog plugin (Settings › Plugins › datadog), default `app.datadoghq.eu`; Datadog API clients derive the API host (`https://api.datadoghq.eu` by default) from that site:

```yaml
# plugin:datadog
settings:
  site: datadoghq.com
```

Kiro uses one `api_key` secret, read from `KIRO_API_KEY` on the host. It runs Kiro sessions (`archie start --kiro`, see [Kiro backend](kiro.md)) and Kiro-written session titles. The orchestrator hands the stored key to the Kiro harness, which falls back to a `KIRO_API_KEY` already in the agent's environment and passes the key only to the `kiro-cli` process. `set_env` is `false`, so it is never exported into shells or tool commands:

```bash
KIRO_API_KEY=... archie auth login kiro
```

OpenAI uses one `api_key` secret, read from `OPENAI_API_KEY` on the host. It authenticates the direct OpenAI Responses backend for the `openai-*` catalog models; the agent reads the stored key and falls back to an `OPENAI_API_KEY` already in its environment. Unlike the `bedrock-*` models, these requests go to `https://api.openai.com/v1` and leave AWS, so prompts, tool results and images are subject to OpenAI's data handling rather than Bedrock's. `gpt-5.6-cyber` also needs Daybreak approval on the key's OpenAI organisation:

```bash
OPENAI_API_KEY=sk-... archie auth login openai
```

A request with no key fails with an error naming `archie auth login openai`, and the next request looks for the key again, so a new login applies without restarting the session. The client is `agent/src/archie_agent/llm/openai_api.py`; its tests are `tests/test_openai_api.py` and `tests/test_models_catalog.py`.

CircleCI uses one `api_token` secret, a personal API token. The plugin calls CircleCI Cloud at the fixed host `https://circleci.com/api/v3` and sends the token as a Bearer header; CircleCI Server and other hosts are not supported, and no account identifier is required. The manifest has no `env` mapping and `set_env` is `false`, so the token is never exported into shells or exec runs: the plugin reads it from its context on each call. The plugin only requests read endpoints, but the token's own permissions are the only limit on what it can do elsewhere, so use a dedicated token (`archie auth login circleci`).

incident.io uses one `api_key` secret. The API uses the fixed host `https://api.incident.io/` and sends the key as a Bearer token. API keys can have account-level and team-scoped permissions; no additional authentication secret or account identifier is required.

Example using JSON stdin:

```bash
printf '{"email":"user@example.com","token":"...","cloud_id":"..."}' \
  | archie auth login jira
```

Example using interactive prompts:

```bash
archie auth login jira
```

The CLI sends static credentials to `PUT /api/auth/credential/{provider}`. The orchestrator performs strict structural decoding, validates required fields, replaces the provider's row, and returns only redacted status.

### `archie auth refresh <provider>`

Refresh is for OAuth providers with stored refresh state:

```text
POST /api/auth/refresh/{provider}
```

The orchestrator loads the typed OAuth credential, calls the effective token endpoint, preserves a previous refresh token when the provider does not rotate it, stores a rotated token when one is returned, and calculates the new ISO-UTC expiry. Failed refreshes do not replace the previous credential.

Static providers and OAuth providers without refresh state return an actionable reauthentication error.

### `archie auth status`

Status calls:

```text
GET /api/auth/status
```

The response contains one redacted status per provider. Status includes:

- provider name;
- auth type;
- whether a usable credential is present;
- state such as `missing`, `configured`, `valid`, `expired`, or `needs_reauthentication`;
- expiry time where applicable;
- a non-secret validation error where needed.

No access tokens, refresh tokens, API keys, secret keys, or client secrets are displayed.

## Orchestrator HTTP API

Every route acts on the stored credentials, one per provider. Status is open to every logged-in user; writing (PUT, DELETE, login, refresh and the OAuth client routes) needs an `ADMIN` (403 `{"error": "admin required"}` otherwise). `archie auth` uses these routes, so a member's `archie auth login` or `archie auth refresh` fails with that 403 error and only `archie auth status` works. While no credentials key is loaded, the routes answer 503 `{"error": "credentials key not set up"}`.

### `GET /api/auth/providers`

Returns effective, secret-free provider descriptors. Static entries expose required fields. OAuth entries expose endpoint metadata, scopes, token paths, extra authorization parameters, effective non-secret client ID, and the selected callback URI where applicable.

### `GET /api/auth/status`

Returns redacted status for every enabled provider. A disabled plugin's provider is left out of the status and provider lists, but its credential can still be saved, connected, shown and deleted (`POST /api/auth/login/{provider}`, `PUT` and `DELETE /api/auth/credential/{provider}`), so a plugin can be set up before it is enabled.

### `PUT /api/auth/credential/{provider}`

Admin only. Replaces one stored static credential. The request body is JSON matching that provider's concrete credential struct. Unknown fields, malformed JSON, OAuth-provider submissions, missing required fields, and unknown providers are rejected without changing the existing entry.

### `DELETE /api/auth/credential/{provider}`

Admin only. Deletes the provider's stored credential. Deleting a missing entry is idempotent. The response is redacted status.

### `GET /api/auth/clients`, `PUT` and `DELETE /api/auth/clients/{provider}`

Admin only. `GET` lists the stored OAuth clients as `{provider, client_id, has_secret}`; `PUT` takes `{"client_id": "...", "client_secret": "..."}` (the secret is optional); `DELETE` answers `{provider, deleted}`. No response contains a client secret. An unknown provider is 404; a static provider, or one that registers dynamically (Notion), is 400.

### `POST /api/auth/login/{provider}`

Admin only. Starts an OAuth flow and returns:

```json
{
  "flow_id": "...",
  "authorization_url": "https://...",
  "redirect_uri": "http://127.0.0.1:7600/auth/callback/google"
}
```

### `GET /auth/callback/{provider}`

Consumes the browser callback. It validates provider, state, flow expiry, one-time-use status, and callback URI before exchanging the code. The browser receives a non-secret success or failure page.

### `GET /api/auth/flow/{flow_id}`

Returns redacted flow state and outcome while the flow is retained; another user's flow is 404. It does not expose authorization codes, PKCE verifiers, CSRF state, tokens, or provider error payloads.

### `POST /api/auth/refresh/{provider}`

Admin only. Performs non-interactive OAuth refresh and returns redacted credential status.

## Agent container access

The agent never reads the credential store. It asks the orchestrator with `POST /api/agent/sync`, authenticated by the session's `ARCHIE_AGENT_TOKEN`, and gets the stored credentials that it requests; every session gets the same ones, whether or not a user owns it. It keeps each credential it has been asked for in memory: the first read fetches it, later reads use the held value, and an absent credential is held as absent. See [Agent config and credentials](architecture.md#agent-config-and-credentials) for the protocol. Bedrock integrations read the typed `bedrock` entry this way and fall back to the normal AWS chain when appropriate.

A new login reaches every running session within about 10 seconds: the orchestrator notices the changed row (it checks every 10 seconds) and sends `POST /sync` to each running agent, which then syncs (see [Agent config and credentials](architecture.md#agent-config-and-credentials)). The same happens when a credential is deleted or refreshed. An agent that misses the nudge catches up at its own sync, every 5 minutes. A held OAuth credential within 3 minutes of its `expires_at` is synced when it is read (at most once per 30 seconds), and the orchestrator refreshes OAuth tokens 4–5 minutes before they expire, so an hourly token is replaced before the held one runs out. Bedrock syncs immediately after an expired-token error. The projected environment (see [Command environment projection](#command-environment-projection)) is rebuilt after a sync changes anything. The `gh` wrapper (see [GitHub CLI token selection](#github-cli-token-selection)), the AWS `credential_process` helper (see [AWS credential refresh](#aws-credential-refresh)) and plugin code in exec runs ask the agent over its local socket (`ARCHIE_AGENT_SOCKET`) on every call. A process that is already running, such as a long-lived server started from a shell, keeps the values it loaded.

In an agent container (`ARCHIE_AGENT_CONTAINER=1`) the shared legacy-file reader (`store_path`, `load_store`) raises `HostFileAccessError`, so code that tries to read a mounted `credentials.yaml` fails instead.

### Command environment projection

Static provider descriptors may define an `env` mapping from credential fields to process environment variables and a `set_env` flag. The mapping is used in both directions:

- `archie auth login` reads configured environment variables into credential fields for providers that define them;
- the agent reads stored credential fields when it starts each shell command or exec run, and exports them only when `set_env: true`.

Current mappings are:

| Provider | Mapping | `set_env` |
| --- | --- | --- |
| `bedrock` | `aws_access_key_id` → `AWS_ACCESS_KEY_ID`, `aws_secret_access_key` → `AWS_SECRET_ACCESS_KEY`, `aws_session_token` → `AWS_SESSION_TOKEN` | `false` |
| `aws` | `access_key_id` → `AWS_ACCESS_KEY_ID`, `secret_access_key` → `AWS_SECRET_ACCESS_KEY`, `session_token` → `AWS_SESSION_TOKEN` | `false` |
| `scalr` | `token` → `SCALR_TOKEN` | `true` |
| `cloudflare` | `api_token` → `CLOUDFLARE_API_TOKEN` | `true` |
| `kiro` | `api_key` → `KIRO_API_KEY` | `false` |
| `openai` | `api_key` → `OPENAI_API_KEY` | `false` |

The `aws` mapping is unused: its manifest sets `set_env: false`, and containers get AWS access through the generated profiles, which ask the agent for the base credentials on every call (see [AWS credential refresh](#aws-credential-refresh)).

Plugin settings fields that declare `env` in their manifest are projected too, when the resolved value is set: `plugins.scalr.settings.hostname` → `SCALR_HOSTNAME`, `plugins.scalr.settings.account` → `SCALR_ACCOUNT`, `plugins.cloudflare.settings.account_id` → `CLOUDFLARE_ACCOUNT_ID`. Non-scalar settings cannot be projected: a manifest that puts `env` on a non-scalar or nested field is rejected at load. A plugin with `enabled: false` projects neither credentials nor settings.

Only enabled providers are projected. Missing providers are skipped. Environment values are never logged.

The agent computes the variables from the config and credentials it holds (see [Agent container access](#agent-container-access)) and caches them until a sync changes either. `grep`, `glob` and `code` subprocesses don't get them. If the variables can't be computed, for example because the host config fails validation when the session starts, a store entry is invalid, the orchestrator can't send a credential, or a mapping names an unknown credential field, an invalid environment name or a variable that two owners claim, the agent keeps using the last variables it computed successfully, as the live tool policy keeps its last valid snapshot. If it has none yet, the command runs without them and its stderr starts with an `[archie warning: …]` line. For errors other than config and orchestrator errors the warning gives only the exception type, so it never quotes a credential. Shells started inside an exec run reuse the variables the agent gave the runner.

The orchestrator no longer passes these variables to `docker run`. Environment variables are inherited by processes inside the container and may be visible to processes with access to the container, so mappings should remain limited to tools that need them.

### GitHub CLI token selection

GitHub credentials are not projected into the container environment. The image installs the real GitHub CLI as `gh-base` and puts a wrapper at `/usr/local/bin/gh` (source: `container/bin/gh`). On each call the wrapper:

1. Finds the target owner, in this order: a `gh api` endpoint (path or full URL) starting `repos/`, `orgs/` or `users/<owner>`, the repository argument of `gh repo <subcommand>`, or the owner argument of `gh repo list`; then `--owner`; then `-R`/`--repo`; then `GH_REPO`; then the GitHub remote gh treats as the base repository (the one `gh repo set-default` marked, then `upstream`, `github`, `origin`, then the first). Remotes on other hosts are ignored.
2. Asks the agent's local socket for the github plugin's settings (`GET /plugins/github/settings`) and reads `work_orgs` with `jq`. If the owner matches an entry exactly, ignoring case, it uses `github.work_token`. Otherwise it uses `github.personal_token`.
3. Asks the socket for the `github` credential (`GET /credentials/github`), takes that one token and runs `gh-base` with all arguments unchanged and `GH_TOKEN` set only in that process.

```yaml
# plugin:github
settings:
  work_orgs: [tillo]
```

The wrapper asks on every call, so changes apply to running sessions after the agent's next sync. If the caller already set `GH_TOKEN` or `GITHUB_TOKEN`, the wrapper leaves the environment alone. If the settings can't be fetched, it uses the personal token. If the selected token is missing or not a string, or the agent can't answer, the wrapper prints a warning to stderr and runs `gh-base` without a token; gh then falls back to its own stored login, if one exists in the container.

Owner detection uses argument patterns rather than gh's flag definitions. A `gh repo` argument that directly follows another flag is skipped, because it may be that flag's value (`gh repo view -b feature/x`). The cost is that `gh repo view --web o/r` uses the remote's token. A command that names its repository only through a URL argument (for example `gh pr view https://github.com/o/r/pull/1`) also uses the token for the current directory's remote. Pass `-R owner/repo` in those cases.

`work_orgs` is accepted only under `settings` of the github plugin's config (`plugins.github.settings`).

Upgrading from the single `github.token` field: the old entry fails validation and `archie auth status` reports it as needing reauthentication. Rerun `archie auth login github`. An old `plugins.github.auth.env` override no longer loads; the import of `config.yaml` on the first `archie serve` removes it (see [Old formats](config.md#old-formats)).

### AWS credential refresh

The `aws` credential is not projected into the container environment. When `plugins.aws.settings.profiles` is set, the AWS plugin's startup hook writes `~/.aws/config` with a base profile, `archie-base`, and one role profile per entry:

```ini
[profile archie-base]
region = eu-west-1
credential_process = /opt/archie/plugins/aws/bin/credential-process

[profile staging]
region = eu-west-1
role_arn = arn:aws:iam::111111111111:role/agent-access
source_profile = archie-base
```

`credential-process` asks the agent's local socket for the `aws` entry (`GET /credentials/aws`) each time it runs and prints it as `credential_process` JSON. It writes nothing and keeps nothing in the environment. To renew expired credentials, run `aws-vault exec <profile> -- archie auth login aws` (or another login that refreshes the AWS chain) on the host; running sessions pick up the new values within about 10 seconds, when the orchestrator tells their agents to sync, without a restart:

- Role credentials are reused until about 15 minutes before they expire. The AWS CLI caches them under `~/.aws/cli/cache` across calls; an SDK session keeps them in memory. When they are due for renewal, the client gets base credentials from the helper, which asks the agent, and assumes the role again. A new login therefore takes effect at the next role renewal (within an hour with the default role session length), and immediately for a profile with no cached role credentials.
- The helper reports an `Expiration` 20 minutes ahead, because the store does not record the real one. Clients treat credentials within 15 minutes of `Expiration` as due for refresh, so a long-running SDK session never holds base credentials for more than about 5 minutes before it runs the helper again. Without an `Expiration`, SDK sessions would keep the first base credentials forever.

If no usable `aws` entry is stored, the helper exits 1 with a message naming `archie auth login aws`; if the agent can't answer, it exits 1 saying so. The AWS CLI reports either error.

## Security model

Credential routes sit behind the orchestrator's user login ([User login](login.md)):

- Every orchestrator route, including `/api/auth/*` and the plugin pages under `/settings/plugins`, needs a logged-in user (cookie or bearer token), except the public paths listed in [User login](login.md#trust-model). `archie auth ...` sends the token stored by `archie login`, and `archie auth login` checks that login before it prompts for secrets. `/auth/callback/{provider}` is public so the provider's redirect survives an expired login; its one-time `state` protects it, and the flow records which user started it and only that user can poll it. The callback writes the provider's row. `/api/agent/*` needs a live session's agent token instead (it identifies the session only and carries none of the user's authority).
- Host and Origin checks refuse requests that don't name this orchestrator; cookie-authenticated form posts need a matching `Origin`. A non-loopback bind is served only behind HTTPS (see [HTTPS deployment](login.md#https-deployment)).
- Credential values are accepted over the orchestrator's HTTP API and the plugin pages and stored encrypted. Clients refuse to send them, or a login token, to a non-loopback `http://` URL.
- Every logged-in user can read credential status; only an admin writes credentials or OAuth clients. Sessions share one set of credentials, so every credential reaches every session that requests it.
- No plaintext secret is stored in `archie.db`, and the key is never stored beside it. Compromise of the running orchestrator (its memory or environment) exposes the key and every credential: accepted.
- Accepted risk: `~/.nexus`, which holds `archie.db`, is still mounted read-write into agent containers. A container can't decrypt credentials without the key, but it can write a `user_sessions` row and so act as a logged-in user until the mount is removed (see [Known limits](login.md#known-limits)).
- Accepted risk: every credential reaches every session that requests it, because every session acts with the same authority and the agent uses those credentials itself.
- Static credential responses, OAuth flow responses and the plugin pages are redacted.
- OAuth state is unpredictable, short-lived, one-use, and kept in orchestrator memory.
- Callback access-log records are suppressed so authorization query parameters are not written by the normal Uvicorn access logger.
- Unexpected application errors return a generic 500 response and are logged without exception message text.
- Docker command arguments are not logged because they may contain mounted paths or future secret-bearing environment values.

## Common workflows

### Configure GitHub

```bash
archie auth login github   # prompts for personal_token and work_token (input hidden)
archie auth status
```

### Configure AWS tools

```bash
aws sso login
archie auth login aws
archie auth status
```

Run the same login again when the credentials expire; running sessions pick up the new values (see [AWS credential refresh](#aws-credential-refresh)).

### Configure Bedrock

```bash
aws sso login
archie auth login bedrock
```

Every credential write needs an admin, Bedrock's included. Bedrock and general AWS credentials are persisted under different provider names and are not conflated.

### Authenticate with Google

```bash
archie auth login google
archie auth status
```

An admin must have set up the Google OAuth client first, and only an admin can log in. The browser flow is handled by the orchestrator and the resulting tokens are stored as the `google` credential. The Connect button on the Google plugin's page does the same.

### Configure Jira from a pipe

```bash
printf '%s' '{"email":"user@example.com","token":"...","cloud_id":"..."}' \
  | archie auth login jira
```
