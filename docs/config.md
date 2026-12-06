# Configuration

Nexus reads configuration from `~/.nexus/config.yaml`. Set `ARCHIE_HOME_DIR` to use a
 different Nexus home directory. An absent config file uses the defaults described by the
 application schema.

## Application settings

```yaml
global:
  backend: native                 # or kiro: the backend of a session started without one
  model: bedrock-openai-gpt-5-6-luna  # the native backend's default model
  region: eu-west-1
  workspace_root: ~/dev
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
orchestrator:
  profiles:
    default:
      host: 127.0.0.1
      port: 7600
  user_session_days: 30
plugins: {}
```

The agent gets the config from the orchestrator (it never reads the file itself) and uses each section as it was when the session started, except `plugins.<id>.policy`, which it takes from its latest copy at each exec call (see below). It syncs that copy every 5 minutes.

The orchestrator re-reads `config.yaml` when it uses it, so most edits apply without
restarting it:

- Starting a session reads the file as it is at that moment: `mounts`,
  `workspace_root` and `scratch_workspace`. Stopping one, and session locations, read
  `workspace_root` and `scratch_workspace` from the last valid config. An invalid file makes `POST /api/sessions` fail with the validation
  error; no session starts with a stale config.
- Plugin `settings` that declare `env` (Scalr's `SCALR_HOSTNAME`) and credential
  environment variables are not part of session start. The agent reads them from the
  current file for each shell command and exec run, and keeps the last good values if
  the file becomes invalid (see
  [Command environment projection](auth-credentials.md#command-environment-projection)).
- Authentication (`archie auth ...`, the auth web page and the background OAuth refresh)
  reads `plugins.<id>.enabled` and the `default` profile's `public_url` on each use. If the file becomes invalid, these keep using the
  last valid config and the orchestrator logs one warning per invalid version.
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
  for Kiro sessions. Each title call reads them; if the file becomes invalid, titles keep
  using the last valid config. A Kiro title runs `kiro-cli` in a one-shot `archie:latest`
  container, so it needs the image (`archie build`) and a Kiro key
  (`archie auth login kiro`, or `KIRO_API_KEY` in the orchestrator's environment). See
  [kiro.md](kiro.md#session-titles).

- `global.backend` (`native` or `kiro`, default `native`) is the backend of a session
  started without one: `archie start` with neither `--native` nor `--kiro`, a
  `POST /api/sessions` without `backend`, and the TUI's New session dialog when no session
  is on screen (it reads `GET /api/sessions/defaults`). A native session starts on
  `global.model`, a Kiro session on `kiro.default_model`. Each start reads it.

The file is parsed again only when its modification time, size or inode changes.

### Orchestrator profiles and the client base URL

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

`global.scratch_workspace` names one workspace (a directory under `workspace_root`) whose
sessions each start in a fresh directory, for general questions that shouldn't see files
from earlier sessions. It defaults to `chat`, which does nothing until
`<workspace_root>/chat/` exists. Set another name to use a different workspace, or `null`
to turn it off.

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
`agent.subagents.native` and `agent.subagents.kiro` map each tier to a model for that
backend. The calling agent picks the tier by the work, so a premium session can hand
simple lookups to a cheap model and a cheap session can still get a strong model for a
review. You can override one tier and keep the defaults for the others:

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

On the native backend each `task` item takes a required `tier`; a missing or unknown tier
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

## Plugins

The `plugins` section configures each plugin under `plugins/<id>/` by its id. Every key is
optional, and an unknown plugin id or field is a load error:

- `enabled` (default `true`): `false` hides the plugin everywhere: its namespaces, skills,
  credential login and refresh, environment variables and startup hook.
- `policy`: overrides the `read` and `write` blocks of the plugin's tool policy. Each block
  takes `enabled` and, where the plugin supports one, a `scope`.
- `settings`: values the plugin's code reads, declared in its `plugin.yaml`.

The manifest keys behind each of these are described in [Plugins](plugins.md).

At each exec call the agent takes `policy` from the config it last synced from the
orchestrator (every 5 minutes), so policy edits apply to running sessions within that time;
if the file was invalid at the last sync, the last valid policy stays in force and the TUI
shows a warning. `enabled` and `settings` are read when a session starts, by both the
orchestrator (container environment) and the agent (tools and skills), so a new session
picks up edits without an orchestrator restart. Setting
`enabled: false` in a running session also turns both policy blocks off from the first exec
call after the next sync; the rest takes effect in the next session.

```yaml
plugins:
  datadog:
    settings:
      site: datadoghq.com      # default app.datadoghq.eu
  github:
    settings:
      work_orgs: [tillo]       # owners whose repos use github.work_token
  slack:
    policy:
      read: {enabled: true, scope: {deny: [C0123456789, "#hr-private"]}}
  jira:
    policy:
      write: {enabled: true, scope: [OPS, PLAT]}
  notion:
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
- `datadog` takes `policy.read.enabled` (default `true`) and `policy.write.enabled`
  (default `false`, needed to create or update monitors tagged `managedby:archie`); a
  `scope` is not supported.
- `google` takes `policy.read.enabled` (default `true`) and `policy.write.enabled`
  (default `false`, needed for mail label/archive changes); a `scope` is not supported.
  `settings.timezone` (default `Europe/London`) sets the day boundaries for
  `calendar.today()` and `calendar.upcoming()`; an unknown zone falls back to the default.
- `cloudflare` has no tool policy. `settings.account_id` (default none) is exported into new
  containers as `CLOUDFLARE_ACCOUNT_ID` for the `cf` CLI.

## Migrating an old config

Older configs used a `tools:` section for tool policy and `auth.providers` for provider
overrides, and some keys are no longer config at all. Nexus doesn't load a file that has
any of them; the error names each key, what replaced it, and `archie config migrate`, which
rewrites the file in place:

```bash
archie config migrate            # <ARCHIE_HOME_DIR>/config.yaml
archie config migrate --path ./config.yaml
```

It moves `tools.<id>` to `plugins.<id>.policy`, `auth.providers.github.work_orgs` to
`plugins.github.settings.work_orgs`, `auth.providers.datadog.site` to
`plugins.datadog.settings.site`, and every other `auth.providers.<id>.<field>` to
`plugins.<id>.auth.<field>`, which the next step removes. `linear` entries are dropped with a note. An existing
`plugins` section is merged; the command exits 1 naming the key if a value conflicts, or if
a key has no new location (for example `auth.providers.bedrock`).

It then removes the keys that are no longer config, printing a note for each:

- `orchestrator.title_model`: titles are always on and use the session backend's light
  tier (`agent.subagents.native.light` or `agent.subagents.kiro.light`).
- `agent.compaction.model`: compaction uses `agent.subagents.native.light`.
- `cli` and `web`: removed; they had no settings.
- `plugins.<id>.auth`: credential settings come from the plugin's manifest. A Google or
  Slack `client_id` is stored in the `archie.db` next to the config file as that
  provider's OAuth client (with no secret) unless one is already there, in which case the stored client is kept. The
  database write happens before the file is replaced; if it fails, nothing is written.

The result is validated before anything is written. The original is copied to
`config.yaml.bak-<UTC timestamp>` and the file is replaced atomically with the same mode.
Comments are not kept; the backup has them. Running it again prints "already migrated" and
changes nothing.

To deploy this change: running containers bind-mount the host `agent/` directory, so stop
all sessions and the orchestrator **before** merging or pulling. Then run
`archie config migrate`, then `archie serve`.

## Kiro backend

The `kiro` section configures Kiro sessions: those started with `archie start --kiro`, or
without a backend when `global.backend` is `kiro` (see
[kiro.md](kiro.md)). These are the defaults:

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
after that. The agent reads this section when a Kiro session starts.

## Host mounts

Use the top-level `mounts` list to add host bind mounts to every agent container. Each
entry is either a source string or a two-item source/destination pair:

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
