# Configuration

Nexus keeps its configuration in two places:

- `~/.nexus/config.yaml` holds the host keys: `global.workspace_root`, `orchestrator.profiles`
  and `mounts`. Set `ARCHIE_HOME_DIR` to use a different Nexus home directory. An absent
  file uses the defaults.
- `archie.db` in the same directory holds everything else, as JSON documents: the `core`
  document and one `plugin:<id>` document per plugin. You set the `core` keys in Settings in
  the web UI (see [Changing the database keys in Settings](#changing-the-database-keys-in-settings)),
  and a `plugin:<id>` document on the plugin's page in Settings › Plugins. The admin API
  reads and writes both (see [the admin API](#changing-the-database-keys-through-the-api)).

The split is deliberate. Host keys decide which host paths a container can mount and where
the orchestrator listens, so they stay in a file that only the host user edits. A web admin
can change everything else. Credentials are separate again: they are set on each plugin's
page in Settings › Plugins (on Settings › Providers for the core providers) and kept in the
encrypted credential store (see [Authentication and
credentials](auth-credentials.md)).

## The config file

`config.yaml` has three keys:

```yaml
global:
  workspace_root: ~/dev        # the directory whose subdirectories are workspaces
orchestrator:
  profiles:
    default:
      host: 127.0.0.1
      port: 7600
mounts: []                     # host bind mounts; see Host mounts
```

`archie start` writes a `config.yaml` with only `global.workspace_root` when none exists.
Any other key in the file is an error (see [Stray keys](#stray-keys)). The CLI reads only
these three keys from the file and ignores the rest.

## Keys in the core and plugin documents

This is the shape of the documents, shown as YAML. They are stored as JSON, and the values
below are the defaults. A stored document holds only the keys that were set, so a default
that changes in a later release still applies to a key nobody set.

The `core` document:

```yaml
global:
  backend: native                 # or kiro: the backend of a session started without one
  model: bedrock-openai-gpt-5-6-luna  # the native backend's default model
  region: eu-west-1
  scratch_workspace: chat
agent:
  subagents:
    max_concurrent: 5             # 1-10
    native:                       # catalogue model key per tier
      light: bedrock-openai-gpt-6-luna
      standard: bedrock-claude-sonnet-5-5
      deep: bedrock-claude-opus-5-5
    kiro:                         # Kiro model id per tier
      light: gpt-5.6-luna
      standard: claude-sonnet-5.5
      deep: claude-opus-5.5
  turn_cost_limit: 50.0
  compaction:                     # runs on agent.subagents.native.light
    percent: 80
    cold_cost_threshold: 0.5
    tokens: null                  # at least 64000; at most the Light model's context
orchestrator:
  user_session_days: 30
kiro: {}                          # see Kiro backend
tasks:
  max_running: 5                  # 0-25: task sessions live at once; 0 starts none
```

`global.workspace_root`, `orchestrator.profiles` and `mounts` are file-only. A `core`
document that contains one is rejected with "This is a host setting: set it in
config.yaml."

A `plugin:<id>` document holds the keys described under [Plugins](#plugins): `enabled`,
`policy` and `settings`.

The settings pages group the keys like this, and the stray-key errors name the same pages:

| Page | Keys |
| --- | --- |
| Settings › Agents | `global.backend`, `global.model`, `agent.*`, `kiro.*`, `tasks.*` |
| Settings › Providers | `global.region` |
| Settings › General | `global.scratch_workspace`, `orchestrator.user_session_days` |
| Settings › Plugins › `<id>` | the `plugin:<id>` document |

## First start after upgrading

The first `archie serve` after upgrading imports an existing `config.yaml` into `archie.db`.
It runs once, while no `core` document exists. In order, it:

1. Reads the file and converts an old format (see below).
2. Validates the result as a whole config. If that fails, `archie serve` stops with the
   validation error and writes nothing.
3. Copies the file to `config.yaml.bak-<UTC timestamp>` in the same directory.
4. Stores the `core` document and one `plugin:<id>` document for each plugin in the file,
   at revision 1, in one transaction. A plugin with a manifest gets a document even when
   the file doesn't name it, and every document gets an explicit `enabled` (`true` unless
   the file said `false`), so a plugin that was enabled by default stays enabled. The
   history records them with no user.
5. Rewrites `config.yaml` atomically with only the host keys.

Comments in `config.yaml` are lost in the rewrite. The backup keeps them. With no file,
the import stores an empty `core` document and makes no backup. A second start changes
nothing.

The import doesn't enforce the checks that need the model catalogue, such as a model key
that isn't in it or `agent.compaction.tokens` above the Light model's context. It logs a
warning for each, so a config that loaded before still upgrades. A save does enforce them.

Running containers bind-mount the host `agent/` directory, so stop all sessions and the
orchestrator before pulling this change, then run `archie serve`.

### Old formats

Older configs used a `tools:` section for tool policy and `auth.providers` for provider
overrides, and some keys are no longer config at all. The import converts them, so there is
no command to run. It moves `tools.<id>` to `plugins.<id>.policy`,
`auth.providers.github.work_orgs` to `plugins.github.settings.work_orgs`,
`auth.providers.datadog.site` to `plugins.datadog.settings.site`, and every other
`auth.providers.<id>.<field>` to `plugins.<id>.auth.<field>`, which the next step removes.
`linear` entries are dropped with a note. An existing `plugins` section is merged. The
import fails naming the key if a value conflicts, or if a key has no new location (for
example `auth.providers.bedrock`).

It then removes the keys that are no longer config, and logs a note for each:

- `orchestrator.title_model`: titles are always on and use the session backend's light
  tier (`agent.subagents.native.light` or `agent.subagents.kiro.light`).
- `agent.compaction.model`: compaction uses `agent.subagents.native.light`.
- `cli` and `web`: removed; they had no settings.
- `plugins.<id>.auth`: credential settings come from the plugin's manifest. A Google or
  Slack `client_id` is stored in `archie.db` as that provider's OAuth client (with no
  secret) unless one is already there, in which case the stored client is kept.

The notes appear in the orchestrator's log (the terminal and `logs/orchestrator.error.log`).

### Stray keys

After the import, a database-owned key in `config.yaml` is a load error. The error names the
key and the Settings page where it lives now, for example `'agent' (Settings › Agents)`.
Remove the key from the file and set it on that page. Any other key that isn't a host key,
such as an old-format `tools` section or a typo, is a validation error.

While the error stands, `archie serve` fails at startup and `POST /api/sessions` fails with
the error. A running orchestrator's other uses keep the last valid config.

## How changes apply

The agent gets the config from the orchestrator (it never reads the file or the database
itself) and uses each section as it was when the session started, except
`plugins.<id>.policy`, which it takes from its latest copy at each exec call (see below).

Running sessions pick up a change within about 10 seconds. The orchestrator checks the config
and the stored credentials for changes every 10 seconds; when either changes (a saved document,
a plugin enabled or disabled, an edit to the file's host keys, a login or a refreshed token),
it sends `POST /sync` to every running session's agent, which then syncs its copy. The nudge
carries no values. An agent that can't be reached, or that has no `/sync` route yet,
catches up at its own sync, every 5 minutes.

The orchestrator assembles the config from the file's host keys and the stored documents when
it uses it, so most changes apply without restarting it. A saved document applies on the
next use, and so does an edit to `config.yaml`. The result is cached until the file's
modification time, size or inode changes, or a document's revision changes.

- Starting a session reads the config as it is at that moment: `mounts`,
  `workspace_root` and `scratch_workspace`. Stopping one, and session locations, read
  `workspace_root` and `scratch_workspace` from the last valid config. An invalid config
  makes `POST /api/sessions` fail with the validation error; no session starts with a stale
  config.
- Plugin `settings` that declare `env` (Scalr's `SCALR_HOSTNAME`) and credential
  environment variables are not part of session start. The agent computes them from the
  config it last synced for each shell command and exec run, and keeps the last good values
  if the config becomes invalid (see
  [Command environment projection](auth-credentials.md#command-environment-projection)).
- Authentication (`archie auth ...`, the plugin pages and the background OAuth refresh)
  reads `plugins.<id>.enabled` and the `default` profile's `public_url` on each use. If the
  config becomes invalid, these keep using the last valid config and the orchestrator logs
  one warning per invalid version.
- `orchestrator.profiles` host and port are read once by `archie serve` when it binds;
  changing them needs an orchestrator restart. The default profile's `public_url` and the
  allowed Host and Origin values built from it are also fixed until a restart (see
  [User login](login.md#host-origin-and-csrf)).
- `orchestrator.user_session_days` (an integer of at least 1, default 30) is how many days a
  login lasts, for browsers and for the CLI and TUI alike. Each login reads it when it
  creates its session, so a change applies to new logins; the expiry of an existing login
  is fixed and doesn't slide. See [User login](login.md#bearer-tokens).
- Session titles are always on (see [Session titles](architecture.md#session-titles)) and
  use the session backend's light tier (see [Subagent tiers](#subagent-tiers)): the
  catalogue model `agent.subagents.native.light` for native sessions, with `global.region`
  for models whose catalogue entry has no region, and Kiro on `agent.subagents.kiro.light`
  for Kiro sessions. Each title call reads them; if the config becomes invalid, titles keep
  using the last valid config. A Kiro title runs `kiro-cli` in a one-shot `archie:latest`
  container, so it needs the image (`archie build`) and a Kiro key
  (`archie auth login kiro`, or `KIRO_API_KEY` in the orchestrator's environment). See
  [kiro.md](kiro.md#session-titles).
- `global.backend` (`native` or `kiro`, default `native`) is the backend of a session
  started without one: `archie start` with neither `--native` nor `--kiro`, a
  `POST /api/sessions` without `backend`, and the TUI's New session dialog when no session
  is on screen (it reads `GET /api/sessions/defaults`). A native session starts on
  `global.model`, a Kiro session on `kiro.default_model`. Each start reads it.

A document for a plugin that no longer exists is ignored with a warning, so removing a
plugin from the repository doesn't make the config unloadable.

A stored document that no longer validates, for example after a plugin renames a setting,
is an error that names the document. `archie serve` still starts, so an admin can save a
fixed value through the API. Until then, `POST /api/sessions` fails with the error, and the
rest of the orchestrator uses the last valid config or, right after a restart, the defaults
for a broken `core` and a broken plugin disabled.

## Changing the database keys in Settings

`/settings` in the web UI is the way to change the `core` keys. It has one tab per area. Any logged-in user can read every tab; only an admin can save (members see the values read-only).

| Tab | What it holds |
| --- | --- |
| General | `global.scratch_workspace`, `orchestrator.user_session_days` |
| Agents | `global.backend`, `global.model`, `kiro.default_model`, the six tier models `agent.subagents.{native,kiro}.{light,standard,deep}`, `kiro.models`, `kiro.effort`, `kiro.credits.*`, `agent.turn_cost_limit`, `agent.subagents.max_concurrent`, `agent.compaction.*`, `tasks.max_running` |
| Providers | `global.region`, and the credentials of Bedrock, Kiro and OpenAI |
| Plugins | one card per plugin, and a page for each with its credential, `settings` and tool policy (`plugin:<id>`) |
| Host | the host keys of `config.yaml`, read-only for everyone |
| History | every saved config change, newest first |

General, Agents and Providers are each one form with one Save. A tab writes only its own
keys, over the stored document, so saving one tab leaves the others alone. A key that is at
its default and wasn't stored before stays unstored, so a later change to that default still
applies. A bad value gives a page with a summary and an error beside each field, and nothing
is saved. If someone else saved `core` since you opened the page, the save fails with "These
settings changed since you opened the page"; reload and make the change again.

Providers sets the Bedrock, Kiro and OpenAI credentials beside `global.region`. A secret
shows only its stored hint, and leaving it empty keeps the stored value. A provider whose
credential you change needs every field. Nothing is written unless the region and every
changed credential are valid. Credentials go to the credential store, not to the `core`
document (see [Authentication and credentials](auth-credentials.md)), and
`archie auth login <provider>` still sets them. When the tab loads, each stored credential is
checked once: Bedrock with an STS `GetCallerIdentity` call, OpenAI with `GET /v1/models`, Kiro
with `kiro-cli chat --list-models` in a one-shot container of the session image. The badge
reads Enabled, Expired (with the reason), Disabled (nothing stored) or Unavailable (the
credentials key isn't set up). Remove deletes a stored credential.

Host shows `config.yaml`'s path, `global.workspace_root`, `mounts` and `orchestrator.profiles`.
They are set in the file on the host, not on the page.

Plugins lists one card per plugin, and each plugin has its own page for its credential,
`settings` and tool policy (see [Plugin pages](plugins.md#plugin-pages)). Unlike the other
tabs, a plugin page saves its own `plugin:<id>` document, and Enable and Disable… are
separate actions from Save.

History lists the latest 200 rows of `config_history`: when, who, which document (Core or a
plugin id) and one line per changed setting, as `path: old → new`. A side that wasn't stored
reads `default`. The import from `config.yaml` reads "Imported from config.yaml".
Credentials aren't recorded.

## Changing the database keys through the API

An admin can also read and change the `core` and `plugin:<id>` documents through the admin
API. Any logged-in user can read; only an admin can write. Requests
need a login like every other `/api` route: a browser session, or the bearer token that
`archie login` stores.

| Request | Answer |
| --- | --- |
| `GET /api/config` | `{"documents": [...]}`: `core`, then one document per plugin with a manifest, saved or not |
| `GET /api/config/core` | the `core` document |
| `PUT /api/config/core` | save the `core` document |
| `GET /api/config/plugins/<id>` | one plugin's document; 404 for an id with no plugin |
| `PUT /api/config/plugins/<id>` | save one plugin's document |

A document object has these fields:

- `document`: `core` or `plugin:<id>`.
- `revision`: 0 for a document that was never saved, otherwise the number of saves that
  changed it, starting at 1.
- `value`: what is stored, only the keys that were set.
- `effective`: the full value with the defaults filled in.
- `updated_at` and `updated_by`: when, and by which user ID; `updated_by` is `null` for the
  import.

A `PUT` body is a JSON object with the `revision` you read and the whole new `value`:

```json
{"revision": 3, "value": {"enabled": true, "settings": {"work_orgs": ["tillo"]}}}
```

The value replaces the whole document, so read it, change it and send it back. A key you
leave out goes back to its default. Possible answers:

- 200: the saved document, with the new revision. A value equal to the stored one saves
  nothing and keeps the revision.
- 400: the body isn't `{revision, value}`.
- 403: the caller isn't an admin.
- 404: no plugin has that id.
- 409: the document changed since you read it. The body is `{error, revision}` with the
  current revision; read it again and retry.
- 422: the value is invalid. The body is `{error, errors}`, where `errors` lists
  `{path, message}` objects. A path is dotted, such as `agent.compaction.percent` or
  `kiro.default_model`, and a message is one plain sentence. Nothing is saved.

A save checks the whole document against the same rules as a load. It also checks that
`global.model` and each `agent.subagents.native` tier are catalogue keys, that
`kiro.default_model` is in `kiro.models`, and that `agent.compaction.tokens` is at most the
context of the native Light tier's model. Every save is recorded in the `config_history`
table with the old and new value and the user.

The `archie auth login` command uses this API for a plugin's `enabled` flag and its
settings (see [Authentication and credentials](auth-credentials.md)).

## Orchestrator profiles and the client base URL

A profile has `host`, `port` and an optional `public_url`. Clients reach an orchestrator at
the profile's `public_url` (a trailing `/` is dropped) when it is set, and at
`http://<host>:<port>` otherwise. That URL also keys the login token `archie login` stores,
so changing it needs a new login. A client profile for a remote orchestrator can be just
`public_url`:

```yaml
orchestrator:
  profiles:
    work:
      public_url: https://archie.example
```

On the server, the default profile's `public_url` is also the origin in setup, device and
OAuth callback URLs. `archie serve` exits with an error, before binding, when the host isn't
loopback (`127.0.0.0/8`, `::1`, `localhost`) and `public_url` isn't an `https://` URL, or when
`public_url` has a path. The orchestrator doesn't terminate TLS; put an HTTPS front end in
front of it. Clients refuse to send a login token to a non-loopback `http://` URL. See
[User login](login.md#https-deployment).

`ARCHIE_CREDENTIALS_KEY` supplies the credentials key to `archie serve` once one has been set
up (on a terminal, `serve` prompts for it instead). `serve` removes it from its environment
before anything else runs, refuses to start with a wrong key, and ignores it with a warning
while no key exists. Keep it out of `config.yaml`: the key is never stored next to
`archie.db`. See [The credentials key](auth-credentials.md#the-credentials-key).

`ARCHIE_HOST` overrides profile selection for CLI commands. It accepts `host`, `host:port`
(port 7600 when omitted) or an `https://` URL, which becomes a profile with that `public_url`.
A non-loopback `host[:port]` can no longer carry a login token; use the `https://` form to
reach a remote orchestrator. Other URL schemes, such as `http://`, are refused.

## Scratch workspace

`global.scratch_workspace` (Settings › General) names one workspace (a directory under
`workspace_root`) whose sessions each start in a fresh directory, for general questions that
shouldn't see files from earlier sessions. It defaults to `chat`, which does nothing until
`<workspace_root>/chat/` exists. Set another name to use a different workspace, or `null`
to turn it off:

```yaml
global:
  scratch_workspace: null
```

A session in that workspace (or in a symlinked alias of it) mounts `<workspace_root>/chat/<session_id>/` at `/workspace`
instead of `<workspace_root>/chat/`. The orchestrator creates the directory before the
container starts and copies `chat/AGENTS.md` into it when that is a regular file (a symlink
is not followed), so the workspace's instructions still reach the agent. The session keeps
the workspace name `chat` everywhere else: the sessions list, search, insights and titles.

When the session is stopped (or its start fails and the container isn't running), the
directory is removed if the session left nothing in it: it is empty, or holds only an
`AGENTS.md`, whatever that file now contains. Otherwise it is kept for you to look at or
delete. A session that ends without being stopped, for example when Docker restarts, keeps
its directory. The setting is read when a session starts and again when it stops, so
changing it while a scratch session runs can leave that session's directory behind.

## Subagent tiers

Each delegated task runs on a tier, `light`, `standard` or `deep`, and
`agent.subagents.native` and `agent.subagents.kiro` (Settings › Agents) map each tier to a
model for that backend. The calling agent picks the tier by the work, so a premium session
can hand simple lookups to a cheap model and a cheap session can still get a strong model
for a review. You can override one tier and keep the defaults for the others, because a
stored document holds only the keys you set:

```yaml
agent:
  subagents:
    native:
      deep: bedrock-claude-fable-5-1
```

Subagents no longer run on the session's model. The native defaults are Bedrock models, so
a setup without Bedrock access (one that runs `openai-*` or `ollama-*` models) must
override all three `native` tiers. On Kiro, an account that doesn't offer one of the
`kiro` defaults must set that tier, or the session won't start.

On the native backend each `subagent` call's `tasks` item takes a required `tier`; a missing or unknown tier
runs on `standard` and the task's result starts with a warning. `native` values are
catalogue keys, and a key that isn't in the catalogue stops a native session at startup.
The `light` tier also compacts native sessions' transcripts and titles native sessions, and
`agent.subagents.kiro.light` titles Kiro sessions.

An agent definition under `persona/agents/` can pin its tier with `tier: deep` in its
frontmatter (`build-it-reviewer` does), and then ignores the caller's tier. A `model:`
catalogue key in the frontmatter wins over both.

On Kiro, `kiro` values are Kiro model ids. Each tier is a worker agent,
`archie-worker-<tier>`, pinned to its model, and Kiro chooses the worker by its
description (see [kiro.md](kiro.md#prompt-tools-skills-and-subagents)). A tier model Kiro
doesn't offer stops a Kiro session at startup. The ids need not be in `kiro.models`,
which only limits model switching.

## Tasks

`tasks.max_running` (Settings › Agents, "Task sessions at once") is an integer from 0 to 25,
default 5. It caps how many sessions started for tasks run at once: the scheduler counts
every task session that hasn't ended, idle ones included, plus those it is starting, and
starts the next approved task only while that count is below the cap. Sessions started any
other way don't count. `0` starts none, so approved tasks wait. Because idle task sessions
count until someone stops them, the default is low. The scheduler also waits while Docker's
free memory is less than the most one running session uses. A change applies on the
scheduler's next pass (within 5 s), with no restart. See [Tasks](architecture.md#tasks).

A task's `tier` picks its session's model with the tier maps above (`agent.subagents.native.<tier>`
for native, `agent.subagents.kiro.<tier>` for Kiro); a task's `model` overrides the tier.

## Plugins

Each plugin under `plugins/<id>/` has a `plugin:<id>` document, set on its page in Settings
(Settings › Plugins › `<id>`). Every key is optional, and an unknown field is a validation
error:

- `enabled` (optional): `false` hides the plugin everywhere: its namespaces, skills,
  environment variables and startup hook. Its credential can still be saved and connected
  while it is disabled. With no stored value, a plugin is enabled only when its manifest
  declares no credential, so a plugin added later that needs one starts disabled. An upgrade
  keeps the current state (see [Plugins](plugins.md#plugin-config-pluginsid)). Saving a
  plugin's page never changes it; Enable and Disable… on the page do, and so does
  `archie auth login`.
- `policy`: overrides the `read` and `write` blocks of the plugin's tool policy. Each block
  takes `enabled` and, where the plugin supports one, a `scope`.
- `settings`: values the plugin's code reads, declared in its `plugin.yaml`.

The manifest keys behind each of these are described in [Plugins](plugins.md).

At each exec call the agent takes `policy` from the config it last synced from the
orchestrator (within about 10 seconds of a change, see [How changes
apply](#how-changes-apply)), so policy changes apply to running sessions from the next exec
call after that; if the config was invalid at the last sync, the last valid policy stays in
force and the TUI shows a warning. `enabled` and `settings` are read when a session starts,
by both the orchestrator (container environment) and the agent (tools and skills), so a new
session picks up changes without an orchestrator restart. Setting `enabled: false` in a
running session also turns both policy blocks off from the first exec call after the next
sync; the rest takes effect in the next session.

These are the values of some plugin documents, as the `value` of a `PUT`:

```yaml
# plugin:datadog
settings:
  site: datadoghq.com      # default app.datadoghq.eu

# plugin:dash0
settings:
  api_url: https://api.eu-west-1.aws.dash0.com   # no default; https on a dash0.com host
policy:
  read: {enabled: true}    # default

# plugin:github
settings:
  work_orgs: [tillo]       # owners whose repos use github.work_token

# plugin:slack
policy:
  read: {enabled: true, scope: {deny: [C0123456789, "#hr-private"]}}

# plugin:jira
policy:
  write: {enabled: true, scope: [OPS, PLAT]}

# plugin:notion
policy:
  write:
    enabled: true
    scope: {pages: [page-id], databases: [database-id]}
```

Per-plugin notes (each plugin's full settings, policy and scope rules are in its
`plugins/<id>/README.md`; see the [index](../plugins/README.md)):

- `jira` takes a list of project keys as its scope.
- `notion` takes `pages` and `databases` lists of root IDs as its scope; a resource is in
  scope when it is, or sits under, one of them.
- `slack` takes a `deny` list of conversation IDs or `#channel` names as its scope.
- `incident_io` accepts only `policy.read.enabled` (default `true`): the incident.io tools
  are read-only and do not support a scope.
- `circleci` accepts only `policy.read.enabled` (default `true`): the CircleCI tools are
  read-only, cover CircleCI Cloud at a fixed host, and do not support a scope or settings.
- `sessions` accepts only `policy.read.enabled` (default `true`): the tools read every session
  log in the home, are read-only, and take no scope or settings. It declares no credential,
  so it is enabled without a stored `enabled`.
- `datadog` takes `policy.read.enabled` (default `true`) and `policy.write.enabled`
  (default `false`, needed to create or update monitors tagged `managedby:archie`); a
  `scope` is not supported.
- `dash0` accepts only `policy.read.enabled` (default `true`): its tools are read-only and
  have no write policy, and a `scope` is not supported. `settings.api_url` (no default) must
  be an `https` URL on a `dash0.com` host with no port or path. There is no dataset setting:
  each tool takes the dataset as an argument, and the token's dataset restriction limits
  which datasets it can read.
- `google` takes `policy.read.enabled` (default `true`) and `policy.write.enabled`
  (default `false`, needed for mail label/archive changes); a `scope` is not supported.
  `settings.timezone` (default `Europe/London`) sets the day boundaries for
  `calendar.today()` and `calendar.upcoming()`; an unknown zone falls back to the default.
- `cloudflare` has no tool policy. `settings.account_id` (default none) is exported into new
  containers as `CLOUDFLARE_ACCOUNT_ID` for the `cf` CLI.
- `tasks` takes `policy.read.enabled` (tasks.list and tasks.get) and `policy.write.enabled`
  (tasks.create), both default `true`; turning write off stops agents queueing tasks. A
  `scope` and `settings` are not supported, and no credential is declared, so it is enabled
  without a stored `enabled`. The policy never lets an agent approve a task. The task
  limit, `tasks.max_running`, is core config (see [Tasks](#tasks)), not this plugin's.

## Kiro backend

The `kiro` section of the `core` document (Settings › Agents) configures Kiro sessions:
those started with `archie start --kiro`, or without a backend when `global.backend` is
`kiro` (see [kiro.md](kiro.md)). These are the defaults:

```yaml
kiro:
  default_model: gpt-5.6-luna
  models: [claude-opus-5.5, claude-sonnet-5.5, claude-haiku-5.5,
           gpt-5.6-sol, gpt-5.6-terra, gpt-5.6-luna]
  effort: null          # none | low | medium | high | xhigh | max; null = model default
  credits:
    included: 2000      # credits in the subscription per period
    resets_on: 1        # day of month the period starts (00:00 UTC; clamped to month length)
    rate_usd: 0.02      # USD per included credit
    overage_rate_usd: 0.04
```

`models` is the allowlist of Kiro model ids the session may switch to; `default_model`
must be one of them. Archie model keys for these are `kiro/<id>`. Each Kiro turn's credits are
priced at `rate_usd` until the period's total reaches `included`, and at `overage_rate_usd`
after that. The agent reads this section when a Kiro session starts. The TUI's model picker
reads `kiro.models` from `GET /api/config/core` each time it opens, and falls back to the
defaults if that fails.

## Host mounts

Use the top-level `mounts` list in `config.yaml` to add host bind mounts to every agent
container. Each entry is either a source string or a two-item source/destination pair:

```yaml
mounts:
  # Source-only entries use the corresponding path under /home/archie.
  - ~/.gitconfig

  # A destination can include :ro or :rw. The default is :rw.
  - [~/.gitconfig.local, ~/.gitconfig.local:ro]

  # Wildcards expand into separate mounts.
  - [~/.ssh/id_ed25519*, ~/.ssh:ro]
```

The source path is resolved on the host running the orchestrator. `~` means that host
user's home directory. Absolute sources outside the home directory keep the same path in
the container; for example, `/etc/hostname` maps to `/etc/hostname`. A source wildcard
must be in the final path component, is expanded non-recursively, and matches are sorted
lexically. Recursive `**` patterns are rejected. For example:

```yaml
mounts:
  - ~/.gitconfig*
  - [~/.ssh/id_ed25519*, ~/.ssh:ro]
```

If the host contains `.gitconfig`, `.gitconfig.local`, and `.gitconfig.work`, the first
entry creates three separate mounts. If the SSH directory contains `id_ed25519` and
`id_ed25519.pub`, the second entry creates:

```text
~/.ssh/id_ed25519     -> /home/archie/.ssh/id_ed25519:ro
~/.ssh/id_ed25519.pub -> /home/archie/.ssh/id_ed25519.pub:ro
```

For a wildcard source with an explicit destination, the destination is treated as a
container directory and the matched filename is appended. A literal source with an
explicit destination uses that destination exactly. Source-only wildcard entries use
the source pattern's parent directory and append each matched filename.

Only `:ro` and `:rw` are supported. Missing literal sources and wildcard patterns with no
matches are skipped, so optional files do not prevent a session from starting. Relative
container destinations, empty destinations, destinations under fixed mounts such as
`/workspace` and `/home/archie/.nexus`, invalid mount entries, and invalid modes are
rejected before Docker starts the session.

### Security warning

Mounts expose host content to the agent container. SSH private keys, Git credentials,
configuration files, and other mounted files may be readable or writable by agent code.
Mount sensitive files with `:ro`, and configure only paths you trust the session to access.
The orchestrator does not copy these files into the image; it passes the configured bind
mounts directly to Docker.
