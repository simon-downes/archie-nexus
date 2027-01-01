# Sessions plugin

Gives the agent read-only access to the session logs in this Nexus home
(`<ARCHIE_HOME_DIR>/sessions/*.jsonl`): find a session, search every log, read a session as
condensed turns, and fetch raw events. Agents are often asked to pick up decisions or
context from another session. Without this plugin they have to find the logs and work out
the JSONL format themselves.

Every session in the home is visible, whatever its workspace. The web session log viewer
shows the same sessions to every logged-in user.

## Namespaces and functions

One namespace, `sessions`. The model learns the functions from `skills/sessions/SKILL.md`.

- Read (`policy.read`): `sessions.find`, `sessions.search`.
- Write: none. The plugin has no write tools and no write policy block.

## Credential

None. Because the manifest declares no credential, the plugin is enabled without a stored
`enabled` value.

## Configuration

Set on the plugin's page in Settings; the keys below are the `plugin:sessions` config
document (see [docs/config.md](../../docs/config.md#plugins)).

```yaml
enabled: true
policy:
  read: {enabled: false}   # default true
```

| Key | Type | Default | Read | Meaning |
| --- | --- | --- | --- | --- |
| `policy.read.enabled` | bool | `true` | every exec call | All functions |

No settings, no write block and no scope (a non-empty `policy.read.scope` makes every call
fail with `SessionsPolicyError`). `enabled: false` removes the namespace and skill.

## How it works

- `data.py`: `require()` (the read gate), `resolve()` (from `"current"`, a full ID or a
  unique prefix to a log path, comparing filenames only), and `load()`. `load()` parses a log
  with `SessionLog` once per exec call. It caches the events in the module-level `_LOADED`,
  keyed by path and checked against the file's mtime and size. Each exec call is a fresh
  subprocess, so the cache lasts one call. Later analysis functions (`metrics`, `compare`)
  are meant to build on `load()`.
- `lookup.py`: `find` summarises one log with `archie_shared.session.index.summarize_events`.
  `search` runs `SessionIndex().summaries()` over the directory and filters with
  `archie_shared.session.search`. The web session log viewer uses the same two modules, so
  the query syntax is the same. There is no persistent index: each search reads every log
  (about 4 s for 550 logs, 500 MB).
- `errors.py`: `SessionsError` (a `ToolError`) and its `SessionsInputError`,
  `SessionsNotFoundError` and `SessionsPolicyError` subclasses.

The current session comes from `PluginContext.session_id`, which `build_context` fills
from `ARCHIE_SESSION_ID`. The sessions directory comes from
`archie_shared.session.index.sessions_dir()`. Nothing is written: no log, no `archie.db`
row and no cache entry.

No settings, no cache and no startup hook.

## Tests

```bash
scripts/dev test plugins/sessions/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py
```

`tests/sessions_fakes.py` writes canonical logs into a temporary home and installs a
context whose current session is `proj-01kx77jkz8`.

See [docs/plugins.md](../../docs/plugins.md) for the manifest format, the SDK and testing
conventions.
