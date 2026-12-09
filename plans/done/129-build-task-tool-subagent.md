# 129 — Rename task tool to subagent

Status: done
Branch: build-it/129-task-tool-subagent (base: main @ 91608ba)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/129-task-tool-subagent

## Objective

Rename Archie's native delegation tool from `task` to `subagent` so `task` is available for
Archie's future work-item concept. New native and Kiro-produced canonical events will use
`subagent`; existing session logs containing `task` will continue to render and contribute to
subagent accounting. The tool's `tasks` array input remains unchanged to avoid an unnecessary
payload migration.

## Context

PR #75 (merged as `a72636d`) deliberately renamed asyncio handle identifiers but left the task
tool as a follow-up. The current native tool is created in `agent/src/archie_agent/agents.py`,
registered by `AgentHarness`, and specially dispatched by `agent/src/archie_agent/harness.py`.
Kiro maps ACP `agent-subtask` updates to canonical `task` events in
`agent/src/archie_agent/kiro/translate.py`; Kiro's MCP server excludes that name because Kiro
provides its own subagent capability.

The tool name is also embedded in shared summaries and rows, metrics indexing, persona prompt and
skill guidance, architecture/Kiro documentation, and tests. Canonical event `ToolCall.name` is a
string, so the rename does not require a wire-schema or database migration. Old `task` events must
be treated as aliases by readers. The build worktree started from clean `main`; the base checkout's
unrelated untracked files are excluded.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none; 7,250 tests passed, Ruff check passed, and 472 files were formatted
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md`

## Decisions

| # | Decision | Chosen | Rejected | Why | Source |
|---|---|---|---|---|---|
| D1 | Canonical delegation tool name | `subagent` for new native and translated Kiro events | Keep emitting `task` | The model-facing Kiro tool is named `subagent`, and this frees `task` for the domain concept | self |
| D2 | Delegation payload shape | Keep the required `tasks` array and its `agent`, `prompt`, and `tier` fields | Rename it to `subagents` | The request is a tool-name rename; changing the model-facing payload would add an unrelated compatibility break | self |
| D3 | Existing log compatibility | Readers recognise both `subagent` and legacy `task`; new producers emit only `subagent` | Rewrite old logs or support only the new name | Session logs are append-only and historical logs must remain viewable without migration | self |
| D4 | Metrics storage | Preserve the event name in `metrics_tool_calls`; recognise both names when creating `metrics_subagents` rows | Rewrite historical metrics or collapse names during ingestion | The metrics tables are rebuildable, while preserving the source name keeps historical event data inspectable | self |
| D5 | Internal symbols and tests | Rename `create_task_tool`, `_task_description`, `_make_task_placeholder`, `_task` formatting, `_task_agents`, task-tool-specific locals, and `tests/test_task_tool.py` to `subagent`; retain `tasks` for the payload field | Leave task-tool helper names | Internal names should describe the renamed tool, while the payload contract remains explicit | self |
| D6 | User-visible delegation label | Show `Subagent · N agents` for both new `subagent` and legacy `task` events | Keep `Task · N agents`, or show different labels by event name | `task` is being reserved for a future domain concept, and old logs should look consistent with new logs | self |

## Requirements

- MUST register the native delegation tool as `subagent`, and route native `subagent` calls through
  the existing child-launch path.
  - AC: native registry tests find `subagent`, native dispatch tests execute it, and no new native
    tool configuration contains `task`.
- MUST emit canonical Kiro delegation events with name `subagent` and exclude the same capability
  from the Kiro MCP tool list.
  - AC: Kiro translation tests expect `subagent`; Kiro MCP tests confirm `subagent` is excluded.
- MUST keep the `tasks` payload schema and child behaviour unchanged, including parallel launches,
  tier selection, child scopes, terminal events, interruption, and error handling.
  - AC: the renamed task-tool test module and harness tests pass, including success, invalid input,
    interruption, tier, and child-terminal cases.
- MUST render both new `subagent` events and legacy `task` events with the same delegation rows,
  summaries, detail views, and child placement, using the visible label `Subagent`.
  - AC: shared summary/row and transcript/web/TUI tests cover both names; legacy `task` fixtures
    remain readable and both names produce `Subagent · N agents` or the equivalent row label.
- MUST index both names as subagent launches for child accounting while preserving each source event
  name in tool-call metrics.
  - AC: metrics tests cover one `subagent` event and one legacy `task` event and populate
    `metrics_subagents` for both without changing the stored `name`.
- MUST update current persona prompt and skill guidance plus architecture/Kiro/session-protocol
  documentation to describe `subagent` as the delegation tool, without changing unrelated English
  uses of `task` or external protocol names.
  - AC: repository searches show no current delegation guidance that instructs the model to call
    `task`; prompt and documentation-related tests pass.
- MUST not change the canonical event schema, payload fields, persisted log format, or add dependencies.
  - AC: the full test suite, Ruff check, and format check pass; `uv.lock` and event model definitions
    are unchanged.

Out of scope: introducing the future Archie `Task` work-item model, renaming the `tasks` payload
property, changing Kiro's external `subagent` capability, migrating existing JSONL logs or metrics,
renaming unrelated English/protocol uses of `task`, and changing the login `user_session` concept.

## Design

### Overview

The agent package will produce `subagent` as the only new delegation tool name. Shared presentation
and orchestrator accounting code will use a two-name compatibility branch (`subagent` and legacy
`task`) so historical logs retain their existing data while behaving like current delegation calls.
The Kiro translator will map its existing `agent-subtask` frames to `subagent`, aligning native and
Kiro canonical events. All delegation rows use the new `Subagent` display label for both names.

### Code structure

- `agent/src/archie_agent/agents.py`: rename the tool factory and description helpers; keep the
  handler's `tasks` argument and schema.
- `agent/src/archie_agent/harness.py`: register and dispatch `subagent`, including the placeholder
  helper and root launch-context injection.
- `agent/src/archie_agent/kiro/translate.py` and `mcp_server.py`: emit and exclude `subagent`.
- `shared/src/archie_shared/tool_summaries.py` and `tool_rows.py`: accept both names through the
  existing per-tool formatting rules and use the `Subagent` label.
- `orchestrator/src/archie_orchestrator/metrics.py`: accept both launch names for child rows.
- `persona/prompts/delegation.md` and delegation references in `persona/skills/`: update current
  instructions to call `subagent`.
- `docs/system-prompt.md`, `docs/architecture.md`, `docs/kiro.md`,
  `docs/session-protocol-walkthrough.md`, and `CONTRIBUTING.md`: update current tool terminology and
  check-command references.
- `tests/`: rename `test_task_tool.py`, update `tests/conftest.py` launch fixtures and native
  expectations, and add explicit legacy-name compatibility coverage. Transcript child placement is
  keyed by scope and `tool_use_id`, not by tool name, so it needs no implementation change.

### Data flow

A native model call named `subagent` is found in the root registry, receives the existing launch
scope and parent turn, and emits child events under the tool-use ID. A Kiro `agent-subtask` frame is
translated to the same canonical name and scope. Readers branch on either name, so old `task` calls
follow the same child rendering and accounting paths. The transcript model, web templates, and TUI
consume the shared tool name/row model and do not need separate name checks for child placement.

### Error handling

Unknown tool names continue to produce the existing tool error. Invalid `tasks` input, missing
launch context, child failures, interruption, and storage failures retain their existing responses;
only the user-visible tool name changes for new calls.

## Milestones

### [x] M1 — Native subagent tool and compatibility readers

- **Approach:** Rename the native factory, description, registry entry, placeholder, root dispatch,
  task-tool-specific tests and fixtures to `subagent`, while preserving the `tasks` schema and child
  implementation. Update shared summaries/rows and metrics to treat `task` as a legacy alias and
  display `Subagent`. Add focused tests for new `subagent` events and old `task` events. Include
  `tests/test_tool_policy_live_exec.py`, `tests/test_compaction_harness.py`, `tests/conftest.py`,
  and accounting fixtures because they reach the native registry or launch-event factory.
- **Test seam:** `AgentHarness`/`create_subagent_tool`, shared `format_tool_*` and `tool_row_parts`,
  and `MetricsIndex` event ingestion.
- **Edge cases:** a legacy `task` event → same summary/row/child accounting; a new `subagent` event
  → new canonical name and same child scope; malformed child input → existing error result.
- **Deliverable:** native sessions emit and execute `subagent`, while old logs remain readable.
- **Verify:** `scripts/dev test tests/test_subagent_tool.py tests/test_harness.py tests/test_compaction_harness.py tests/test_tool_policy_live_exec.py tests/test_tool_rows.py tests/test_tool_summaries.py tests/test_orchestrator_metrics.py tests/test_insights.py tests/test_transcript_model.py tests/test_session_events.py tests/test_subagent_accounting.py` passes.
- **Outcome:** `create_subagent_tool`/`_subagent_description` in `agents.py` register `subagent` with the unchanged `tasks` schema; the harness dispatches `block.name == "subagent"` and its placeholder is `_make_subagent_placeholder`. Error strings now say "subagent requires…". `tool_rows.py` maps both names to `_subagent` and the `Subagent` label; `tool_summaries.py` matches `"subagent" | "task"` and prints `Subagent · N agents`; `metrics.py` (`_subagent_agents`) indexes children for both names and keeps the stored name. `tests/test_task_tool.py` became `tests/test_subagent_tool.py`. Legacy coverage: parametrised rows (`test_tool_rows.py`), summaries (`test_tool_summaries.py`), web detail nesting (`test_web_session_detail.py`) and `test_legacy_task_calls_still_index_subagents`. Evidence: combined M1+M2 run, 671 passed in 76 s; ruff check clean.

### [x] M2 — Kiro mapping, persona, and contract documentation

- **Approach:** Change the Kiro translator's canonical dispatch name and kind checks to `subagent`,
  exclude `subagent` from the MCP bridge, update Kiro tests, and revise delegation guidance in
  `persona/prompts/delegation.md` and all delegation skills plus current architecture/Kiro/
  session-protocol/system-prompt/CONTRIBUTING documentation. Leave Kiro's external capability name
  and `agentSubtaskId` protocol fields unchanged.
- **Test seam:** Kiro translator, MCP server, Kiro harness/agent-file, and prompt tests.
- **Deliverable:** native and Kiro sessions expose one canonical delegation name, `subagent`.
- **Verify:** `scripts/dev test tests/test_kiro_*.py tests/test_prompt.py tests/test_prompt_structured.py tests/test_prompt_subagent.py tests/test_agents.py tests/test_kiro_agent_files.py` passes; `rg -n 'task tool|with task|`task` call|call task' persona docs CONTRIBUTING.md` reports only legacy-compatibility or unrelated domain/protocol text.
- **Outcome:** `kiro/translate.py` maps `agent-subtask` dispatches to `tool_call subagent` with kind `subagent`; `kiro/mcp_server.py` excludes `{"skill", "subagent"}`. Persona: `delegation.md` (heading "Delegating with subagent") and the build-it, council, research and workflow-review skills now name `subagent`. Docs: architecture (child scopes, with a legacy-name note; `metrics_subagents`), kiro, session-protocol walkthrough, system-prompt, plugins, config, and CONTRIBUTING (test row, scope invariant, Naming exemptions). Docstrings in `prompt.py`, `tiers.py`, `transcript.py` and `transcript_view.py` updated. Evidence: the combined M1+M2 run (671 passed) and `rg -n 'task tool|with task|`task` call|call task|`task` description|`task`' persona docs plugins CONTRIBUTING.md README.md agent/src shared/src orchestrator/src cli/src` returns only the legacy-name notes and the CONTRIBUTING naming rule.

### [x] M3 — Repository sweep and full validation

- **Approach:** Update remaining current test fixtures, docs, and test names that describe the
  delegation tool; retain only intentional legacy compatibility cases and unrelated task concepts.
  Run the full project checks and inspect the diff for accidental payload, event-schema, or lockfile
  changes.
- **Test seam:** repository-wide tests and targeted `rg` audits for registration, canonical mapping,
  prompt guidance, and compatibility aliases.
- **Deliverable:** the rename is complete and reviewable across agent, shared, orchestrator, CLI,
  persona, docs, and tests.
- **Verify:** `scripts/dev test`, `scripts/dev ruff check .`, and `scripts/dev ruff format --check .` pass;
  `git diff --check` passes; `git status --short` contains only intended files.
- **Outcome:** Renamed five test functions whose names described the tool (`test_kiro_mcp`, `test_kiro_translate`, `test_web_session_detail`, `test_tool_policy_live_exec`, `test_transcript_model`); names that refer to `tasks` payload items or the naming guard stay. `git diff --stat main -- uv.lock shared/src/archie_shared/events.py shared/src/archie_shared/commands.py` is empty. Evidence: `scripts/dev test` 7256 passed in 273 s (7250 baseline + 6 legacy-name cases); `ruff check .` clean; `ruff format --check .` 472 files formatted; `git diff --check main` clean.

## Deviations

- M2: the doc sweep also covered `docs/plugins.md`, `docs/config.md` and docstrings in
  `transcript.py`/`transcript_view.py`, which the plan's file list missed. Same scope, more files.

## Risks

- Metrics tool-usage views may show historical `task` and new `subagent` rows separately because the
  rebuildable tool-call table preserves source names. This is intentional unless review finds that
  the product requires historical aggregation under one display name.
- Any external consumer that matches canonical tool names literally may need to accept `subagent`;
  the repository has no such consumer beyond the updated readers and tests.
- Live native sessions during an upgrade: `persona/` is bind-mounted and the prompt is reread every
  turn, but the tool registry is built when the agent starts. A native session that is running when
  the host checkout is upgraded sees guidance for `subagent` while its registry still offers `task`.
  A call to `subagent` there gets `Unknown tool: subagent` and costs one iteration. Restarting
  native sessions after the upgrade clears it; the PR says so. Resumed sessions are not affected:
  the native harness keeps turns in memory and doesn't rebuild provider history from the log.

## Review

- Plan review: 1 pass. Fixed the missing display-label decision and requirement, expanded the persona/docs scope, listed native registry test seams, clarified that transcript child placement is name-independent, corrected the Kiro rationale, and removed redundant web-test verification.
- Code review: `general` and `risk` (risk ran because the change renames a model-facing tool and a persisted `ToolCall.name` value with consumers in shared, orchestrator and cli), one round, no ❌.
  - general ⚠️ no test went through the harness's `block.name == "subagent"` dispatch branch: fixed with `test_model_subagent_call_launches_child_under_its_tool_use_id` (a model-issued call through `handle_message`; it failed with the branch broken on purpose and passed when restored), plus `test_legacy_task_tool_name_is_not_registered`.
  - general ℹ️ stale `task` wording in the `tests/conftest.py` fixture docstring, the `task` local in `test_compaction_harness.py` and the `TASK` constant in `test_tui_detail.py`: all renamed.
  - general ❓ label coverage for both names in the web view: added a `row-label` `Subagent` assertion to the parametrised `test_detail_subagents_nest_under_launch`. The TUI renders the same `tool_row`, which `test_tool_rows.py` covers for both names.
  - risk ⚠️ prompt/registry skew in live sessions during an upgrade: agreed; recorded under Risks and in the PR. Rejected the alternative of naming both tools in the delegation guidance, because it would keep `task` in the prompt indefinitely.
  - risk ℹ️ stale conftest docstring: same fix as above.
  - risk ❓ resumed sessions replaying `task` tool_use history: no such replay. `session.turns` lives in memory and is only replaced by compaction (`harness.py:553`); nothing in `agent/src` rebuilds turns from the log. Kiro replays its own history, which uses Kiro's tool names.
- Merge risk: Medium: a native session running during the upgrade can waste an iteration on `Unknown tool: subagent` until it restarts; old logs keep rendering and indexing through the tested `task` aliases, and the rename reverts cleanly.

## Outcome

The native delegation tool is now `subagent`, and Kiro dispatches are logged as `subagent` too. The `tasks` input is unchanged. Shared tool rows and summaries show `Subagent · N agents` for both `subagent` and legacy `task` events. The metrics index creates subagent rows for both names and stores each event's own name. Persona guidance, skills, docs and CONTRIBUTING name the new tool.

Evidence: `scripts/dev test` 7258 passed (7250 baseline + 8 new); `ruff check .` clean; `ruff format --check .` 472 files formatted; `git diff --check` clean. A deliberately broken dispatch branch made `test_model_subagent_call_launches_child_under_its_tool_use_id` fail. Not verified: the rendered page in a real browser (pages need first-run setup with a TOTP login; `test_detail_subagents_nest_under_launch` checks the rendered HTML instead), and a live model choosing the renamed tool.

PR: https://github.com/simon-downes/archie-nexus/pull/111

## Follow-ups

- Introduce the future Archie `Task` work-item concept and its lifecycle separately from this tool rename.
