# Plugins

A plugin is one integration (Datadog, Slack, Google, AWS, …) kept in one directory under
`plugins/<id>/`. It holds the integration's manifest, Python code, skills and tests. Code
and tests are authoritative when this document and the implementation disagree.

## What is and isn't a plugin

A plugin may provide:

- exec tools under its own namespaces (for example `datadog.search_logs`);
- a credential provider (static or OAuth), named after the plugin id;
- tool policy defaults, settings, a cache limit and a startup hook;
- skills that tell the model how to use its tools.

Core tools are not plugins and stay in `agent/src/archie_agent/exec/tools/`: filesystem
(`read`, `write`, `edit`, `glob`, `grep`), `shell`, web (`web_fetch`, `web_search`),
`code`, `brain_search`, plus the harness tools `exec`, `skill`, `subagent` and `question` (root agent
only). The model providers `bedrock`, `kiro` and `openai` are core too, not plugins. They are
defined in `shared/src/archie_shared/credentials/providers.py` (`CORE_PROVIDERS`) and set on
Settings › Providers.

## Directory layout

```text
plugins/<id>/
  plugin.yaml              # manifest (required)
  README.md                # maintainer doc for this plugin (required; see below)
  __init__.py              # package archie_plugins.<id>; present when the plugin has Python code
  *.py                     # more modules, imported relatively or as archie_plugins.<id>.<mod>
  skills/<name>/SKILL.md   # one or more skills
  tests/                   # no __init__.py
    conftest.py            # imports fixtures from the fakes module
    <id>_fakes.py          # fakes and fixtures, a top-level module
    test_<id>_*.py         # basenames unique across the repo
```

The directory name is the plugin id (`[a-z][a-z0-9_]*`). Python code is imported as
`archie_plugins.<id>`: `archie_plugins` is a synthetic package whose path is the plugins
root, so `plugins/` itself is never on `sys.path`. `plugins_dir()` resolves the root from
`ARCHIE_PLUGINS_DIR`, defaulting to `<repo>/plugins`. In a container the directory is
mounted read-only at `/opt/archie/plugins`.

Plugins without code have no `__init__.py`: `github` and `scalr` have only `plugin.yaml`
and `README.md`; `cloudflare` adds a skill and tests for it.

Each plugin's `README.md` covers what is specific to it: what it does and how it talks to the
service, its namespaces and functions grouped read vs write, its credential and
`archie auth login` behaviour (and any environment variables it projects), a config snippet
(the plugin's `plugin:<id>` document) with every setting and policy default and the scope
semantics, how the code
works (module layout, safety rules, caching, hooks), and how to run its tests. It links back
here instead of repeating the manifest format, SDK or testing conventions. Skills are read
only from `skills/<name>/SKILL.md`, so the README is never loaded as a skill.

## `plugin.yaml` reference

The manifest is parsed by `shared/src/archie_shared/plugins/manifest.py`. Unknown keys are
errors, and every error names the plugin directory.

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `name` | str | required | Plugin id; must equal the directory name |
| `title` | str | the name, spaces for `_`, capitalised | The plugin's name on its Settings card and page |
| `summary` | str | none | One line on what the plugin does, shown under its title on the card and its page |
| `namespaces` | list[str] | `[]` | Exec namespaces the plugin's tools register under. Unique across all plugins; must not equal a core tool name or a runner builtin (`asyncio`, `os`, `json`, `re`, `Path`) |
| `entry` | str | none | Module imported to register tools; must be `archie_plugins.<id>` or start with `archie_plugins.<id>.`. Absent means no tools |
| `hooks.startup` | str | none | `module:function` run once at agent startup; module must be under `archie_plugins.<id>` |
| `credential` | mapping | none | Credential provider; see below |
| `policy` | mapping | see below | Tool policy defaults |
| `settings` | field map | `{}` | Values the plugin's code reads |
| `cache.max_bytes` | int | `262144` | Size limit for the plugin's cache, `1`..`8388608` |
| `context` | list[str] | `[]` | Brain entries the plugin's skills rely on, relative to the brain root, no `..` |
| `commands` | list[str] | `[]` | Slash commands the plugin declares, each named `[a-z][a-z0-9_]*` and unique in the list. Each needs a skill of the same name in the plugin's own `skills/`; see [Slash commands](#slash-commands) |

### `credential`

`kind` is `static` or `oauth`. The provider id is the plugin id.

A provider has no scope: every credential is stored once per provider
and used by every session (see [Who credentials belong to](auth-credentials.md#who-credentials-belong-to)). A `credential.scope`
key is an unknown key and a load error.

Static fields:

| Key | Default | Meaning |
| --- | --- | --- |
| `fields` | required | Credential fields, at least one: a name, or a mapping (see [Credential fields](#credential-fields)) |
| `env` | `{}` | Field → environment variable. `archie auth login` reads these variables; keys must be field names |
| `set_env` | `false` | Export the `env` variables into agent shell commands and exec runs |
| `login` | none | `aws_chain`: `archie auth login` reads the AWS credential chain |

OAuth fields:

| Key | Default | Meaning |
| --- | --- | --- |
| `server_url` | none | Resource server to discover endpoints from (RFC 9470/8414) |
| `authorization_endpoint`, `token_endpoint`, `registration_endpoint` | none | Fixed endpoints |
| `scopes` | none | Requested scopes |
| `token_path` | `access_token` | Path to the access token in the token response |
| `refresh_token_path` | `refresh_token` | Path to the refresh token |
| `expires_in_path` | `expires_in` | Path to the expiry |
| `extra_params` | none | Extra authorization parameters (Slack's `user_scope`, Google's `access_type`) |
| `client_hint` | none | Where to create the admin-managed OAuth client; shown beside its fields on the plugin's page. OAuth only |

A static credential may not set OAuth fields (`client_hint` included), and an OAuth
credential may not set `fields`, `env`, `set_env` or `login`. See
[Authentication and credentials](auth-credentials.md) for
the login flows and the encrypted storage in `archie.db`.

#### Credential fields

Each entry of a static `fields` list is a field name or a mapping `{name, secret: true,
prefix: null, label: null, hint: null}`:

```yaml
credential:
  kind: static
  fields:
    - {name: email, secret: false}
    - {name: token, prefix: ATATT}
    - {name: cloud_id, secret: false}
```

A bare name is a secret with no prefix. The mapping has these keys, and unknown keys are
errors:

- `name` (required): the field name.
- `secret` (default `true`): a secret is prompted with hidden input, written to a password
  input on the plugin's page in Settings, and shown masked. A non-secret value, such as an
  account email, is prompted with visible input, shown in full on the page, and its stored
  hint is the full value.
- `prefix` (default none): a fixed type prefix the value starts with (`github_pat_`). A
  masked hint shows it before the last 4 characters.
- `label` (default none): the field's label on the plugin's page. Without one, the name with
  spaces, capitalised (`cloud_id` → "Cloud id").
- `hint` (default none): a line under the field saying what the value is and where to get it.

The shared helper `is_secret_field(provider, field)` reads this declaration. See
[Field hints](auth-credentials.md#field-hints) for how hints are formed. The manifests
declare `email` and `cloud_id` of `jira` and `access_key_id` of `aws` as non-secret, and a
prefix for `github` (`github_pat_` on both tokens) and `jira` (`ATATT`). The core providers
declare the same in code: `aws_access_key_id` of `bedrock` is non-secret, and the prefixes are
`ksk_` for `kiro` and `sk-` for `openai`.

### `policy`

```yaml
policy:
  read: {enabled: true}      # default when policy is present
  write: {enabled: false}    # absent = the plugin has no write tools
  scope: {type: "list[str]"} # absent = scopes are not supported
```

`scope` is a field spec (below, without `env`) describing the value accepted in
`plugins.<id>.policy.<read|write>.scope`. Each block also takes an optional `hint`
(`policy.read.hint`, `policy.write.hint`): a line saying what that block's tools do, shown
under its toggle on the plugin's page. A plugin with an `entry` but no `policy` key gets
`read: {enabled: true}` and no writes. A plugin without an `entry` and without `policy` has
no tool policy.

### Field specs (`settings`, `policy.scope`)

Each field is `{type, default?, fields?, env?, label?, hint?, min?, max?, choices?}`:

- `type`: `str`, `int`, `float`, `bool`, `list[str]`, `dict[str,str]` or `object`.
- `default`: checked against `type`; absent means `None`.
- `fields`: required for `object`, a nested field map; not allowed for other types.
- `env` (settings only): an environment variable name. Allowed only on a top-level field
  of type `str`, `int`, `float` or `bool` (not inside an `object`). When the resolved value
  is set, the agent exports it into each shell command and exec run (Scalr's `hostname` →
  `SCALR_HOSTNAME`). `archie auth login <id>` prompts for a scalar setting that has no
  default and no configured value, and saves the answer to the plugin's config document
  through the admin API.
- `label` and `hint` (settings and scope fields): the control's label and the line under it
  on the plugin's page. A missing label is the name with spaces, capitalised.
- `min` and `max` (`int` and `float` only): limits on the value. They are compiled into the
  struct, so the host refuses a value outside them, and the page's number input carries
  them as `min` and `max` attributes. `min` may not exceed `max`.
- `choices` (`str` and `int` only): the allowed values, each a value or `{value, label}`.
  The struct accepts only these values, and the page shows a select. Use `choices` or
  `min`/`max`, not both. `object` takes none of these three.

Field names follow `[a-z][a-z0-9_]*` and may not be Python keywords. The field map is
compiled to a msgspec struct with unknown fields forbidden, so the host validates config
without importing plugin code.

### Example

```yaml
name: datadog
title: Datadog
summary: Query metrics, logs, spans and monitors.
namespaces: [datadog]
entry: archie_plugins.datadog
credential:
  kind: static
  fields:
    - {name: api_key, label: API key, hint: From Organization Settings → API Keys.}
    - {name: app_key, label: Application key}
policy:
  read:
    enabled: true
    hint: Metrics, logs, spans, events, monitors, dashboards and the catalog.
  write: {enabled: false, hint: Create and update monitors tagged managedby:archie.}
settings:
  site: {type: str, default: app.datadoghq.eu, label: Site}
```

## Plugin config: `plugins.<id>`

Each plugin's config is stored in its own `plugin:<id>` document in `archie.db`, not in
`config.yaml`. It is set on the plugin's page in Settings (see [Plugin pages](#plugin-pages)),
or through `GET`/`PUT /api/config/plugins/<id>` (see
[Configuration](config.md#changing-the-database-keys-through-the-api)). The keys are:

- `enabled` (optional): `false` removes the plugin's tools and skills and stops its
  credentials and settings being exported into agent commands. With no stored value, a
  plugin is enabled only when its manifest declares no credential, so a newly added plugin
  that needs a credential starts disabled until an admin enables it (see
  [Plugin pages](#plugin-pages)).
  An existing install keeps its state: a database upgrade writes `enabled: true` into every
  plugin document that has none (history user "Upgrade"), and the import of `config.yaml`
  writes every plugin's `enabled` (`true` unless the file said `false`). A fresh install with
  no `config.yaml` stores nothing. The `tasks` plugin is the exception: it is always enabled,
  whatever is stored (see [The `tasks` plugin](#the-tasks-plugin)).
- `policy`: `read` and `write` blocks, each `{enabled, scope}`, validated against the
  manifest's `policy`.
- `settings`: values validated against the manifest's `settings`.

`policy` is taken from the agent's latest copy of the config at each exec call; the agent
syncs that copy from the orchestrator every 5 minutes. `enabled` is read at session start for
which plugins are imported and which skills are listed; a plugin disabled while a session runs
has both policy blocks turned off from the first exec call after the next sync. `settings` is read at
session start; the orchestrator assembles the config on use, so a saved document applies
without an orchestrator restart (see [Configuration](config.md)). A save is refused, with a
field error for each problem, for unknown fields, wrong types, a `write` block for a plugin
without writes and a `scope` for a plugin without one. A plugin id with no manifest has no
document: the API answers 404, and a stored document for a plugin that was removed is
ignored with a warning. See [Configuration](config.md#plugins) for examples.

## Plugin pages

Settings › Plugins (`/settings/plugins`, `orchestrator/src/archie_orchestrator/plugins_web.py`)
lists one card per plugin: its title, a status pill (green Enabled, grey Disabled), its
summary and a Configure button (View for a member). Enabled plugins come first by title, then
disabled ones by title. Each plugin has a page at `/settings/plugins/{id}`, built from its
manifest: the titles, labels, hints, limits and choices come from the metadata described
above, and the controls from each field's type.

The page shows the status first (the pill, the summary, then Enable, or a red Disable…), then
three rows:

- **Credential**: the plugin's credential (see [Authentication and
  credentials](auth-credentials.md#plugin-pages)).
- **Settings** (when the manifest has any): the `settings` values, with the note "Read when a
  session starts."
- **Tool access** (when the manifest has a `policy`): a read toggle and, when the plugin has
  writes, a write toggle, each with its own scope fields under it, with the note "Running
  sessions pick up changes within 5 minutes."

The rows share one form with a save bar and a "Back to plugins" link. It saves by the
[form conventions](web-ui.md#forms-and-saving): a POST to the page's own URL, then a 303 to
`?saved=1` or, with htmx, a 200 page; a 422 with the errors; a 409 when the document changed
since the page loaded. The form names are the document paths: `settings.<field>`,
`policy.<read|write>.enabled`, `policy.<read|write>.scope[.<sub>]`,
`credentials.<id>.<field>`, `oauth_client.client_id` and `oauth_client.client_secret`.

A control follows the field's type: `str` is a text input (a select with `choices`), `int` and
`float` a number input (with the manifest's `min` and `max`), `bool` a toggle, `list[str]` a
textarea with one item per line, `dict[str,str]` a textarea with `name = value` per line, and an
`object` is flattened into its fields. An empty value removes its key, so the manifest default
applies again. A path that wasn't stored and still equals its default isn't written. Saving never
enables the plugin.

Enable is its own POST, `/settings/plugins/{id}/enable`, offered only once the credential the
manifest declares is stored (a static credential with every field, or a connected OAuth
account). Until then the page says "Save the credential to enable it." or "Connect an account to
enable it.", and a POST without the credential is a 409. A plugin that declares no credential can
always be enabled. Disable… opens a confirmation dialog, and `/settings/plugins/{id}/disable`
then deletes the stored credential (OAuth tokens included), keeps the settings and the
admin-managed OAuth client, and sets `enabled: false`. If the credentials store is locked, the
answer is 503 and nothing changes.

Enabling or disabling and `settings` take effect in new sessions. A running session loses a
disabled plugin's access, because its policy is off and its credential is gone, within 5
minutes (the agent's sync interval). Members see the same pages read-only, with no form or
buttons, and every POST needs an admin.

## The plugin SDK

Plugin code imports only from the SDK:

```python
from archie_agent.exec.plugin import ToolError, context, require_read, require_write, tool
```

- `tool(namespace=...)` registers an async function as `<namespace>.<function>`. The
  module must be under `archie_plugins.<id>`; the plugin id comes from the module name. The
  namespace must be declared in that plugin's manifest, otherwise loading fails.
- `ToolError` is the base for the plugin's exceptions. The runner reports a `ToolError` as
  type and message, without a traceback.
- `context()` returns the current `PluginContext`.
- `require_read(error, message, *, scope_supported=False, scope_message=None)` and
  `require_write(...)` return the current policy block or raise `error(message)` when it
  is disabled. Without `scope_supported`, a non-empty scope also raises. A plugin with no
  write block always fails `require_write`.

### `PluginContext`

| Field | Meaning |
| --- | --- |
| `plugin` | Plugin id |
| `settings` | Read-only mapping: manifest defaults merged with `plugins.<id>.settings` |
| `policy` | `PluginPolicy(read, write)`; each a `PolicyBlock(enabled, scope)`, `write` is `None` when the plugin has no writes |
| `credentials` | `CredentialSource`; `get()` returns this plugin's stored credential or `None` |
| `cache` | `ToolCache` rooted at `<ARCHIE_HOME_DIR>/cache/<id>`, limited to `cache.max_bytes` |
| `workspace` | Workspace root, or `None` (startup hooks) |
| `clock` | Callable returning the current UTC `datetime` |

### Rules

- Fail closed: `context()` raises `PluginContextError` (a `ToolError`) when no context is
  installed. A plugin without a tool policy has reads disabled.
- Per-call context: the runner installs the plugin's own context around each tool call,
  so one exec can call several plugins and each sees its own policy and credentials.
- Credentials are read from the store on every `get()`, so tokens the orchestrator
  refreshes during a run are seen. A plugin can read only its own provider's credential.
- Plugin code must not read config, credentials or environment directly
  (`load_nexus_config`, `get_credential`, `os.environ`, …); `tests/test_plugin_layout.py`
  enforces this.

## Startup hooks

`hooks.startup` names a synchronous function with no arguments. The agent runs the hooks
of enabled plugins once at startup, before the harness is built, each inside its own
context with `workspace=None` and an empty policy. A failing hook, a missing function or
an async function stops the agent with a message naming the plugin. AWS uses a hook to
write `~/.aws/config` from `plugins.aws.settings.profiles`; its profiles get base credentials
from `plugins/aws/bin/credential-process`, which asks the agent's local socket on every call.
`~/.aws` must not be mounted
into containers when `plugins.aws.settings.profiles` is set: the hook refuses to overwrite a
mounted `~/.aws` or `~/.aws/config`, or any existing `~/.aws/config` that does not start
with its generated header.

## How plugin tools are exposed

- Exec only: plugin tools are never native tools.
- Namespaced: model code calls `datadog.search_logs(...)`; core tools are flat names.
- Not listed in the exec tool description and never add system-prompt guidelines. The
  model learns them from the plugin's skills, loaded with the `skill` tool.
- Skills are discovered from `plugins/<id>/skills/` for enabled plugins, after
  `~/.agents/skills` and `persona/skills`. When a manifest's `context` entry is missing
  from the brain, loading the skill starts with a warning naming it.
- Disabled plugins (`enabled: false`) are not imported by the runner. The runner imports
  only the plugins listed in `context.json`'s `enabled`; a missing, unreadable or
  old-shape context, or one without an `enabled` list, loads no plugins.

`exec.tools.get_all_tools()` is the core registry only; it feeds native specs, the exec
description and guidelines. The runner adds plugin tools from
`exec.plugin_loader.load_plugins()`.

## Slash commands

`commands` in `plugin.yaml` declares slash commands, such as `/task`. A command runs the skill
of the same name, which must be one of the plugin's own skills (`skills/<name>/SKILL.md`). The
agent builds the table at session start from the enabled plugins (`plugin_commands` in
`agent/src/archie_agent/commands.py`). It skips, with a warning in the agent log, a command
whose skill is missing or belongs to another plugin, a command another plugin already
declared (the first plugin id in sort order wins), and any built-in name. `/compact` is
built in and handled by the agent before a turn starts, so a plugin can't override it.

When a message starts with `/name` for a usable command (leading whitespace is ignored, and
`/name` must end at a space or the end of the message, so `/tasks` isn't `/task`), the agent
sends the model an instruction instead of the text: load the skill and follow it with the rest
of the message, verbatim, as the request. `/name` alone has the model reply "What do you
want to do?" and use the next message as the request. The expansion changes only what the
model receives. The logged `user_message` stays as typed, so the TUI and the web viewer show
the user's own text. Native and Kiro sessions both expand commands.

A command is not needed to use a skill by slash: the skills catalog (and the Kiro prompt) tell
the model that `/name` for a skill's name means "use that skill". A declared command makes the
agent do the expansion itself, so it doesn't depend on the model noticing.

## The `tasks` plugin

`plugins/tasks/` is the model's interface to [autonomous tasks](architecture.md#autonomous-tasks).
It has no credential and no tool policy, and it is always enabled: `plugin_enabled` returns true
for it whatever the stored `plugin:tasks` document says, and `policy_snapshot` leaves it out.
Its functions in the `tasks` namespace send `POST /tasks` to the agent's local API, which
forwards it with the session's agent token to `POST /api/agent/tasks`. The orchestrator, not
the plugin, decides what the calling session may do: an interactive session submits, resumes
and cancels, and a task session writes only its own task. It declares the `/task` command, run
by its `task` skill, which uses the persona `refine` skill to settle the request before it
submits. A task session loads the persona `raise-pr` skill to open pull requests
(`persona/prompts/task-references/code.md`); [System prompt](system-prompt.md#sections-and-order)
covers the rules task sessions follow.

## Testing

Plugin tests live in `plugins/<id>/tests/` and run with the rest of the suite
(`testpaths = ["tests", "plugins"]`). The repo-root `conftest.py` installs
`archie_plugins` and points `ARCHIE_HOME_DIR` at a temp dir for every test.

Build a context with `make_plugin_context` and install it with `install_context`:

```python
import pytest
from archie_agent.exec.plugin import install_context
from archie_agent.exec.plugin_testing import make_plugin_context
from archie_shared.credentials.models import CREDENTIAL_TYPES


@pytest.fixture(autouse=True)
def datadog_context(tmp_path):
    credential = CREDENTIAL_TYPES["datadog"](api_key="k", app_key="a")
    ctx = make_plugin_context(
        "datadog",
        tmp_path=tmp_path,
        policy={"datadog": {"read": {"enabled": True}, "write": {"enabled": False}}},
        credential=credential,
    )
    install_context(ctx)
    yield ctx
    install_context(None)
```

`make_plugin_context` takes manifest defaults for anything not given, keeps the cache
under `tmp_path`, and serves `credential` from memory. `install_context` sets the context
by value because async tests run in a copied context.

Generic contract tests in `tests/test_plugin_layout.py` check every plugin:

- every tool appears as `` `<ns>.<fn>(`` in one of its skills;
- every tool's namespace is declared and every declared namespace has a tool;
- a plugin with code has at least one skill;
- every plugin has a `README.md` that names each of its namespaces, settings keys and
  credential fields and links to this document;
- every manifest has a `title` and a `summary`, and every credential, settings and scope
  field has a `label`;
- every skill has a `SKILL.md` with `name` and `description` frontmatter;
- no skill mentions `ARCHIE_HOME_DIR`, `credentials.yaml` or `archie_agent.`;
- plugin code reads nothing directly.

Per-plugin skill tests cover the rest: error classes, safety rules, absence of raw API
details.

## Adding a plugin

1. Create `plugins/<id>/plugin.yaml` with `name`, a `title`, a `summary`, a `label` on every
   credential, settings and scope field, and whatever else applies.
2. Add `__init__.py` and modules; register tools with `@tool(namespace=...)` and list
   the namespaces and `entry` in the manifest.
3. Gate every call with `require_read`/`require_write`; take credentials, settings and
   cache from `context()`.
4. Write `skills/<name>/SKILL.md` documenting each function as `` `<ns>.<fn>(...)` ``,
   its errors and safety rules.
5. Add `tests/` with `<id>_fakes.py`, `conftest.py` and `test_<id>_*.py`.
6. Write `plugins/<id>/README.md` with the sections described under
   [Directory layout](#directory-layout) (overview, namespaces and functions, credential,
   configuration, how it works, tests), ending with a link to this document; add it to
   `plugins/README.md`.
7. Document the plugin's config in [Configuration](config.md) and, for a credential,
   [Authentication and credentials](auth-credentials.md).
8. Run `uv run pytest`, `uv run ruff check .` and `uv run ruff format --check .`.
