# Contributing to archie-nexus

See [README.md](README.md) for setup and the repository map. See [docs/architecture.md](docs/architecture.md) for the system contracts behind the guidance below.

## Development setup

archie-nexus is a `uv` workspace containing `cli`, `agent`, `shared`, and `orchestrator`; integrations under `plugins/` are imported as `archie_plugins.<id>` rather than installed as packages. It requires Python 3.13.

```bash
scripts/dev sync
```

`scripts/dev` wraps `uv` so the same commands work on the host and inside an Archie session container. On Linux ARM64 PyPI has no `tree-sitter-vb-dotnet` wheel, so the script installs the image's prebuilt wheel instead of compiling it. Elsewhere it calls plain `uv sync` and `uv run`.

The CLI package installs the `archie` command. The agent package installs `archie-agent`; the orchestrator is normally started through `archie serve`.

## Checks

These are the authoritative completion checks:

```bash
scripts/dev test
scripts/dev ruff check .
scripts/dev ruff format .
shellcheck <each shell script you changed>
```

Prefer scoping Ruff commands to files you touched to avoid unrelated churn.

CI (`.github/workflows/ci.yml`) runs these checks on every pull request to `main`, as three parallel jobs. The Ruff and Tests jobs first run `scripts/dev sync --locked`, which fails if `uv.lock` is stale.

- **Ruff:** `scripts/dev ruff check --output-format=github .` and `scripts/dev ruff format --check .`, which reports unformatted files instead of rewriting them.
- **ShellCheck:** every tracked file whose first line is an `sh`, `bash` or `dash` shebang.
- **Tests:** `scripts/dev test`.

The suite needs `rg` (ripgrep) on PATH; CI installs it. CI pins uv with `UV_VERSION` in the workflow; bump it by hand. Dependabot (`.github/dependabot.yml`) opens a weekly PR to update the pinned actions.

## Versioning

All four packages take their version from `shared/src/archie_shared/version.py`. Don't bump it in a PR, except for a major version. After each merge to `main`, the release workflow (`.github/workflows/release.yml`) runs `scripts/release.py`. The script reads the commits since `version.py` last changed, bumps the version once, commits `chore(release): vX.Y.Z` to `main` and tags it `vX.Y.Z`:

- a `feat` commit, or a breaking change (`type!:` in the subject or a `BREAKING CHANGE:` footer), bumps the minor version;
- anything else bumps the patch version.

The bump comes from the squash-merge commit, so use a conventional-commit PR title (a single-commit PR uses that commit's subject instead). The script never bumps the major version. To release one, change `version.py` in a PR; when a merge already changed `version.py`, the workflow tags that version without bumping it. The workflow pushes with `GITHUB_TOKEN`, which can't bypass a ruleset, so requiring pull requests on `main` needs a GitHub App for the push first.

The session log viewer's syntax-highlighting stylesheet is generated. After a Pygments upgrade, regenerate it with `uv run python -m archie_orchestrator.transcript --pygments-css > orchestrator/src/archie_orchestrator/static/viewer/pygments.css` (`tests/test_web_session_detail.py` checks that it is current). Ruff is configured in `pyproject.toml` with line length 100 and rules `E W F I B C4 N UP` (`E501` is ignored).

`scripts/dev test` runs the whole suite: about 6,300 tests in about 3.5 minutes serially on a 4-CPU machine. While you work, run only the tests for the area you changed (see [Choosing tests](#choosing-tests)). Run the full suite once before you open a PR.

## Choosing tests

Pass test paths to `scripts/dev test`. Extra arguments go to pytest, so `-k <expr>`, `-x` and `--lf` (rerun the last failures) work as usual.

**Run the full suite** before a PR, and whenever you change any of these:

- `shared/` (cross-package contracts);
- `conftest.py` or `tests/conftest.py`;
- `pyproject.toml`, `uv.lock` or `scripts/dev`;
- anything you can't place in the table below.

**Run nothing** for changes to `docs/`, `plans/` or `README.md` only. Do check that they match the code. The one exception: if you rename or move a file under `docs/`, run `tests/test_plugin_layout.py`, which checks that plugin READMEs link to `docs/plugins.md`.

Otherwise, run the row for each area you touched:

| You changed | Run |
|---|---|
| A persona skill (`persona/skills/`) | `scripts/dev test tests/test_skills.py tests/test_plugin_layout.py tests/test_build_it_worktree.py` |
| Persona prompts or agents (`persona/prompts/`, `persona/agents/`) | `scripts/dev test tests/test_prompt.py tests/test_prompt_structured.py tests/test_prompt_subagent.py tests/test_agents.py tests/test_environment.py tests/test_kiro_agent_files.py` |
| A plugin (`plugins/<id>/`) | `scripts/dev test plugins/<id>/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py` (see the note below) |
| The plugin SDK, loader, runner, tool policy or manifest commands (`agent/src/archie_agent/exec/plugin*.py`, `exec/runner.py`, `tool_policy_live.py`; `commands:` in `plugin.yaml`) | `scripts/dev test tests/test_plugin_*.py tests/test_runner.py tests/test_native.py tests/test_tool_policy_live.py tests/test_tool_policy_live_exec.py tests/test_nexus_config.py` |
| Exec and the core tools (`agent/src/archie_agent/exec/`, `tools.py`) | `scripts/dev test tests/test_exec_tool.py tests/test_exec_tools.py tests/test_code_tool.py tests/test_tool_cache.py tests/test_web_tools.py tests/test_brain.py tests/test_images.py tests/test_oom_tools.py tests/test_tools.py` |
| Container scripts (`container/bin/`) | `scripts/dev test tests/test_gh_wrapper.py plugins/aws/tests` |
| The native agent loop, harness, compaction or LLM clients (`agent/src/archie_agent/loop.py`, `harness.py`, `commands.py`, `compaction*.py`, `session_bus.py`, `llm/`) | `scripts/dev test tests/test_loop.py tests/test_harness.py tests/test_compaction.py tests/test_compaction_harness.py tests/test_session_bus.py tests/test_native_dispatch.py tests/test_plugin_commands.py tests/test_subagent_tool.py tests/test_subagent_interrupt.py tests/test_prompt_caching.py tests/test_bedrock.py tests/test_bedrock_openai.py tests/test_openai_api.py tests/test_ollama.py` |
| The Kiro backend (`agent/src/archie_agent/kiro/`, `question.py`) | `scripts/dev test tests/test_kiro_*.py tests/test_question_tool.py tests/test_host_config.py tests/test_plugin_commands.py` |
| The agent app, host config or local API (`agent/src/archie_agent/app.py`, `host_config.py`, `local_api.py`) | `scripts/dev test tests/test_host_config.py tests/test_local_api.py tests/test_ws_integration.py tests/test_agent_shutdown.py tests/test_host_file_guard.py tests/test_runtime_env_live.py tests/test_question_tool.py` |
| The TUI (`cli/src/archie_cli/tui/`) | `scripts/dev test tests/test_tui_*.py tests/test_markup.py tests/test_cli_attach.py tests/test_model_switch.py tests/test_orchestrator_bounce.py` |
| Other CLI code (`cli/src/archie_cli/`, outside `tui/`) | `scripts/dev test tests/test_cli_*.py tests/test_ws_client.py tests/test_config_import.py tests/test_orchestrator_cli.py tests/test_orchestrator_remote.py` |
| Login, access and the agent gateway (`orchestrator/src/archie_orchestrator/access.py`, `login*.py`, `users.py`, `device.py`, `agent_api.py`, `agent_gateway.py`) | `scripts/dev test tests/test_access.py tests/test_login_web.py tests/test_logout.py tests/test_users.py tests/test_device_flow.py tests/test_agent_sync_api.py tests/test_agent_gateway.py tests/test_cli_login.py` |
| OAuth and credentials (`orchestrator/src/archie_orchestrator/auth.py`, `credential_refresh.py`) | `scripts/dev test tests/test_orchestrator_auth_*.py tests/test_oauth.py tests/test_credential*.py tests/test_orchestrator_credentials.py tests/test_providers.py tests/test_plugin_credentials.py tests/test_cli_auth_*.py` |
| Session start and stop, Docker and workspaces (`lifecycle.py`, `docker.py`, `workspaces.py`) | `scripts/dev test tests/test_orchestrator_lifecycle.py tests/test_orchestrator_docker.py tests/test_orchestrator_mounts.py tests/test_workspaces.py tests/test_orchestrator_app_lifecycle.py tests/test_cli_start_stop.py` |
| Orchestrator pages, API, config and proxy (`api.py`, `pages.py`, `web*.py`, `settings_web.py`, `plugins_web.py`, `oauth_identity.py`, `provider_checks.py`, `proxy.py`, `config_api.py`, `config_store.py`, `config_source.py`, `templates/`, `static/`) | `scripts/dev test tests/test_web_*.py tests/test_oauth_identity.py tests/test_provider_checks.py tests/test_sessions_api.py tests/test_orchestrator_routes.py tests/test_orchestrator_app.py tests/test_orchestrator_proxy.py tests/test_orchestrator_ws_proxy.py tests/test_orchestrator_errors.py tests/test_config_store.py tests/test_config_api.py tests/test_config_import.py` |
| Metrics, insights, titles, the tracker or the store (`metrics.py`, `insights*.py`, `titles.py`, `kiro_titles.py`, `tracker.py`, `store.py`) | `scripts/dev test tests/test_orchestrator_metrics.py tests/test_orchestrator_metrics_api.py tests/test_insights.py tests/test_web_insights.py tests/test_cli_stats.py tests/test_session_titles.py tests/test_kiro_titles.py tests/test_session_title_tracking.py tests/test_session_tracker.py tests/test_sessions_feed.py tests/test_session_store.py` |
| Tasks (`orchestrator/src/archie_orchestrator/tasks.py`, `tasks_api.py`, `tasks_web.py`, the `/tasks` route in `agent_api.py`, `templates/tasks/`, `static/tasks/`) | `scripts/dev test tests/test_task_*.py tests/test_web_design.py` |

Note on plugins: the `tasks` plugin's tests are in `plugins/tasks/tests`; its orchestrator side is the Tasks row, so also run `tests/test_task_*.py` and `tests/test_local_api.py` when you change its tools. `github` and `scalr` have no `tests/` directory, so drop `plugins/<id>/tests` from that command. GitHub's behaviour is tested in `tests/test_gh_wrapper.py`. Kiro and OpenAI are core providers, not plugins (plan 126); their credentials are covered by `tests/test_providers.py`, `tests/test_openai_api.py` and the Kiro row.

The rows name no `shared/` paths, because a `shared/` change needs the full suite. While iterating on one, the row for the area that uses it is a good first check: for example, the OAuth row for `shared/src/archie_shared/credentials/`.

If a change spans rows, run each row. Most rows take under 10 s. The Kiro row takes about 45 s and the TUI row about 100 s. While iterating on those, run the one file for the part you changed (for example `tests/test_tui_window.py` for `transcript_view.py`), then the whole row before you finish. If a test you didn't expect fails, check whether your change caused it before calling it unrelated. To find more tests for a module, search for its imports: `rg -l 'archie_agent.kiro' tests plugins`.

## Writing reliable tests

- **Timeouts.** Every test has a 60 s timeout (pytest-timeout, set in `pyproject.toml`). A hung test fails with a traceback and the run goes on. Raise it for one test with `@pytest.mark.timeout(120)` only when the test really needs longer.
- **No fixed sleeps.** Wait on a condition with a deadline instead of sleeping and hoping. Examples are `_until` in `tests/test_kiro_harness.py`, `_settled` and `_quiet` in `tests/test_tui_window.py`, and `_run_loop(until=...)` in `tests/test_host_config.py`. When a fake must not act until the test is ready, gate it, as `tests/fake_kiro.py` does with `FAKE_KIRO_GATE_DIR`.
- **No machine-wide state.** Don't use `pgrep` or fixed `/tmp` names. Have the process report its pid or path, as the fake Kiro's `tool.pid` does.
- **No environment from the session.** The root `conftest.py` removes every `ARCHIE_*` variable, `KIRO_API_KEY` and `OPENAI_API_KEY` at import, so tests behave the same inside an Archie session and on a host. Set what a test needs with `monkeypatch.setenv`.
- **Cheap fixtures.** Autouse fixtures run for every test. Make per-test directories with `tempfile.mkdtemp(dir=per_test_dirs)`, not `tmp_path_factory.mktemp`, which slows down as the run goes on.

## Change guidance

- Put behavior tests in `tests/` and update tests with behavior changes. A plugin's own tests live in `plugins/<id>/tests/`.
- Put integration code, skills, and credential/policy/settings declarations in its plugin directory, not in `agent/`, `shared/`, or `persona/`; see [docs/plugins.md](docs/plugins.md).
- Treat `shared/` changes as cross-package contract changes. Check both agent and CLI/orchestrator consumers.
- Keep host-only concerns in `cli`/`orchestrator`; keep container-side execution in `agent`.
- Keep reusable schemas, serialization, configuration, and accounting in `shared` rather than duplicating them in a presentation layer.
- Update [docs/architecture.md](docs/architecture.md) when changing component boundaries, Docker mounts, routes, public commands/events, persistence, metrics, or accounting.

## Naming

"Task" is reserved for Archie's own task concept, so don't use it for anything else in code.

- Name an `asyncio.Task` handle for what it runs: `relay`, `syncing`, `self._receiver`,
  `self._title_jobs`. If no role name fits, use `job`/`jobs` for one-off background work and
  `*_loop` for a loop that runs for the app's lifetime. Never use `task`, `tasks`, `*_task(s)` or
  `task_*`; that applies to locals, attributes, parameters and helper names alike.
- Write `asyncio.Task` in annotations, and never `from asyncio import Task`.
- The stdlib names (`create_task`, `current_task`, `TaskGroup`), the `tasks` field of the
  `subagent` tool's input, the legacy `task` tool name that old session logs contain, and
  identifiers for external protocols (Kiro `agentSubtaskId`, Jira `taskItem`) are fine.

`tests/test_naming.py` enforces this. It fails when one of the reserved forms is the target of an
assignment from `create_task(...)`/`ensure_future(...)`, a name annotated `asyncio.Task`, or the
collection in `<collection>.add(...)`/`.append(...)` of such a call, and on any
`from asyncio import Task`. It doesn't follow loop variables, aliases or values read back from a
collection, so keep to the rule there too.

## Session and accounting invariants

The authoritative detailed contract is in [docs/architecture.md](docs/architecture.md), `shared/src/archie_shared/events.py`, `shared/src/archie_shared/commands.py`, and `shared/src/archie_shared/session/accounting.py`.

- The persisted session stream is canonical JSONL in append order. Event machinery normally generates ULID-like IDs; persistence requires non-empty IDs, rejects conflicting duplicate IDs, and treats identical retries as idempotent.
- The session coordinator is the sole public-event sink: persisted events are appended before broadcast, while live-only events are queued without persistence.
- The persisted and live-only public events are one tagged contract. Do not assume every live-only frame is persisted or every persisted event is live-delivered.
- `llm_request` is the source of truth for token and cost totals. Historical requests retain their recorded immutable cost; do not reprice them after a model change.
- A child agent’s `scope` is the launching `subagent` tool call’s `tool_use_id`; root events use `scope=None`.
- Request identity is `(scope, subagent_index, turn, iteration, request_id)`. Keep child direct/inclusive aggregation cycle-safe.
- Legacy `MessageMetadata` exists only for stopped-session migration and must not become an authoritative or recomputed accounting source. Do not add client-side rate calculations or cost-per-token fields to public events.

## Review checklist

Before submitting a change:

- tests cover the changed behavior and relevant failure paths;
- schema/protocol compatibility has been considered;
- docs and examples match the current code;
- secrets and generated artifacts are absent;
- `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`, and `shellcheck` on any shell script you changed, pass (or failures are explained).
