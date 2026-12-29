# 139 — Reasoning block handling

Status: planning
Branch: build-it/139-reasoning-blocks (base: main @ 9e1b503)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/139-reasoning-blocks

## Objective

The native LLM clients drop every reasoning ("thinking") block that providers return, and the
Kiro backend drops Kiro's `agent_thought_chunk` updates. Claude 5.6 always thinks and is bound by
stricter replay rules, OpenAI's Responses API expects reasoning items back with tool outputs, and
long silent thinking on Opus has caused 300 s read timeouts. When done, the native clients capture
reasoning, pass it back to the model where the provider requires or recommends it, and reasoning
is recorded for users on both backends.

## Context

User request: "implement reasoning block handling (including for kiro if possible/appropriate),
also take into account whether or not the reasoning blocks can/should be passed back to the model
in subsequent requests." It is the prerequisite in the brain note
`projects/archie/nexus-roadmap/model-catalog-refresh-2026-12.md` for adding Opus 5.6 / Sonnet 5.6 /
Kimi K3.1.

Codebase facts (main @ 9e1b503):
- `agent/src/archie_agent/llm/` has no reasoning handling at all: `bedrock.py` (Converse),
  `bedrock_openai.py` and `openai_api.py` (Responses, `store=False`), `ollama.py`.
- Provider stream events are `llm/_types.py` (`TextDelta`, `ToolUseStart`, `ToolUseEvent`, `Usage`,
  `Done`). `loop.py` `stream_once` turns them into `loop_events.py` events and, within one turn,
  `run_loop` appends `Turn(assistant, text_blocks + tool_use_blocks)` to its working copy for the
  next iteration. `harness.py` (root) separately rebuilds `session.turns` from loop events
  (`_flush_iteration`, terminal handlers); `agents.py` runs subagents through `run_loop` with a
  fresh one-turn history.
- `stream_once` appends one `TextBlock` per text delta, so the intra-turn replay sends many tiny
  text blocks, while the harness rebuild merges them into one.
- Native session history is in memory only; nothing rebuilds turns from the session log, so opaque
  reasoning data (signatures, encrypted content) never needs persisting.
- Compaction (`harness.py` ~l.553) replaces `session.turns` with one user summary turn, so no
  earlier assistant content survives a compaction.
- Public events live in `shared/src/archie_shared/events.py`; `text_delta` is live-only,
  `assistant_message` persisted. The shared `transcript.py` builder feeds the web viewer; the TUI
  renders from `cli/src/archie_cli/tui/`.
- Kiro: `kiro/translate.py` `TurnTranslator.feed` handles `agent_message_chunk` only. Recorded ACP
  logs (`~/.nexus/logs/kiro/*.acp.jsonl`) show thousands of `agent_thought_chunk` updates per
  session with real summary text (`content.text`), carrying `_meta.kiro` like message chunks. Kiro
  owns its own model context, so there is nothing to pass back there.

Provider rules (from Bedrock/Anthropic/OpenAI docs, gathered 29 Dec 2026; none verified live,
because this session has no Bedrock invoke permission or Archie provider credentials):
- Converse streams reasoning as `contentBlockDelta.delta.reasoningContent` with `text`,
  `signature` or `redactedContent`; it is sent back as
  `{"reasoningContent": {"reasoningText": {"text", "signature"}}}` or `{"redactedContent": bytes}`,
  unmodified and in original order.
- Anthropic: in a tool loop the assistant message's thinking blocks MUST be sent back (dropping
  some is a 400; dropping all is allowed but loses the reasoning). Opus 4.5+ and all 5.x keep
  earlier-turn thinking in context and recommend replaying it. Claude 5.x thinks adaptively by
  default with `display: omitted` (empty text + signature); `display: summarized` via
  `additionalModelRequestFields.thinking` streams summary text. Opus/Sonnet 5.6 and Fable 5.2 run
  a prefix check: replayed thinking after an edited earlier message is a 400 by default. Blocks
  from another model are dropped silently.
- Kimi K3.1 on Converse: reasoning from earlier turns in the input causes InternalServerException
  (Bedrock card). GLM/Qwen: no documented replay rule.
- Responses: reasoning items (`type: reasoning`, `id`, `summary`, `encrypted_content`) arrive in
  `response.output_item.done`; with `store=False` they MUST be passed back with tool-call outputs;
  GPT-5.6+ also uses earlier-turn reasoning by default. Prefix edits make the API drop reasoning
  silently. Summaries need `reasoning.summary` (OpenAI says it "may" require org verification).
  Bedrock's support for encrypted reasoning round-trips is undocumented.

## Baseline

- Check commands: `scripts/dev test` (8431 passed, 1 warning, 305 s), `scripts/dev ruff check .`
  (clean), `scripts/dev ruff format --check .` (clean)
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`,
  `plans/070-build-nexus-plugins.md` (untracked in the user's checkout)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | How far reasoning is surfaced | Persisted `assistant_reasoning` + live `reasoning_delta` events; dim collapsed row in TUI and web viewer; Kiro thought chunks map to the same events | Record only; pass-back only | User wants it visible on both backends | user Q1 |
| D2 | How far back reasoning is replayed | Per-model catalog field `reasoning_replay: "current_turn" \| "all_turns" \| "none"`, default `"none"`; Claude and GPT entries `"current_turn"` | Always current turn; always all turns | Keeps today's context growth while meeting the tool-loop MUST, and lets a model move to all turns without code | user Q2 |
| D3 | Replay for Kimi, GLM, Qwen, Ollama | `"none"` (today's behaviour); their reasoning is still captured and shown | `current_turn` for Kimi | The Kimi card reports InternalServerException with earlier-turn reasoning, and nothing could be verified live; Kimi K3 is being replaced by K3.1 | self |
| D4 | Readable reasoning from Claude 5.x and GPT | Catalog flag `reasoning_summary: bool` (default False). Converse sends `additionalModelRequestFields={"thinking": {"type": "adaptive", "display": "summarized"}}`; Responses sends `reasoning={"summary": "auto"}`. On for Opus 5.5, Sonnet 5.5, Fable 5.1 and every GPT entry | Leave provider defaults (Claude 5 shows nothing: empty text + signature) | Without it there is nothing to show for Claude, and the 15 Oct live test showed summarized display keeps the stream active (fixes the 300 s silent-thinking timeout) at about the same token use | self |
| D5 | Sonnet 4.6, Haiku 4.5 | `reasoning_summary` False, `reasoning_replay` "current_turn" | Turn summaries on | They don't think unless thinking is enabled; enabling it changes cost and behaviour | self |
| D6 | Which blocks a translator replays | Only blocks whose `source` matches the client's wire format and whose `model_id` equals the client's `model_id`; Converse needs non-empty text, signature or redacted data; Responses needs `encrypted_content` | Replay across models | A block is bound to the model that wrote it; Anthropic drops foreign blocks silently, other providers are undocumented | self |
| D7 | Block order in an assistant turn | Preserve stream order: `stream_once` builds one ordered content list (reasoning, text merged per run of deltas, tool uses) and the loop hands it to the harness in a new loop event | Rebuild as reasoning + text + tools in the harness | Anthropic rejects reordered or modified thinking runs; the harness sees tool calls only after the stream ends, so it can't recover the order | self |
| D8 | Assistant message ending in reasoning, or a partial (interrupted) block | Converse: drop all reasoning from a message whose last block would be reasoning. Interrupted/failed requests keep today's text-only history | Send it | "The final block in an assistant message cannot be thinking"; dropping all blocks of a message is allowed; an unfinished block has no signature | self |
| D9 | Provider rejects reasoning features | Retry the request once without them (no replayed reasoning, no summary request); if the retry succeeds, keep them off for that client and log a warning. Converse: `ValidationException` mentioning thinking, reasoning, signature or redacted. Responses: 4xx mentioning reasoning, summary, encrypted or verif | Fail the turn | Same pattern as the existing cachePoint and Responses cache fallbacks; protects GPT-5.6 Luna (the default model) from an unverified Bedrock reasoning round-trip | self |
| D10 | Opaque reasoning data in session logs | Not persisted: the persisted event carries display text only; signatures and encrypted content live on in-memory turns | Persist everything | Native history is never rebuilt from the log, and encrypted data has no reader | self |
| D11 | Reasoning identity in events | Events carry `index: int` (0-based block number within the request), and the transcript builder keys reasoning nodes by request key + index | One reasoning node per request | Claude can emit several thinking blocks per response and Kiro thinks, speaks and thinks again within one iteration | self |
| D12 | Kiro | Translate `agent_thought_chunk` into the same events; nothing is passed back | Ignore | Kiro manages its own model context; the chunks carry real summary text in the recorded ACP logs | self |

## Requirements

- MUST capture Converse reasoning (`delta.reasoningContent` text, signature, redactedContent) as
  ordered `ReasoningBlock`s on the assistant turn, and replay them unmodified per D2/D6/D8.
  - AC: a `BedrockClient` test streams reasoning + text + toolUse; `stream()` yields
    `ReasoningDelta` and one `ReasoningComplete` with text and signature.
  - AC: `_turns_to_bedrock_messages` emits `{"reasoningContent": {"reasoningText": {"text",
    "signature"}}}` (or `redactedContent`) before the text and toolUse of the current-turn assistant
    message; for earlier turns, other models, `"none"`, or a reasoning-final message it emits none.
  - AC: a `run_loop` test with `FakeLLMClient` shows the second request's assistant turn content is
    `[ReasoningBlock, TextBlock(merged), ToolUseBlock]`; a harness test shows `session.turns`
    holds the same blocks after the turn, and the next user turn's request omits them under
    `"current_turn"` but keeps them under `"all_turns"`.
- MUST send `thinking: {type: adaptive, display: summarized}` through
  `additionalModelRequestFields` only for entries with `reasoning_summary`.
  - AC: `converse_stream` kwargs include it for such an entry and omit it otherwise.
- MUST capture Responses reasoning items (`response.output_item.done`, `type == "reasoning"`)
  and summary deltas, and replay items per D2/D6 as `{"type": "reasoning", "id", "summary",
  "encrypted_content"}` before the turn's message and function calls, for both
  `BedrockOpenAIClient` and `OpenAIClient`.
  - AC: with replay on, request kwargs include `include=["reasoning.encrypted_content"]`; with
    `reasoning_summary`, `reasoning={"summary": "auto"}`.
  - AC: a reasoning item without `encrypted_content` is never replayed.
- MUST fall back per D9 for both clients.
  - AC: a stub that raises the matching error once, then succeeds, sees a second call with no
    reasoning content and no summary request, and a third call that still has none.
  - AC: an unrelated error is raised unchanged when the stripped retry also fails.
- MUST add `reasoning_delta` (live-only) and `assistant_reasoning` (persisted) public events with
  `turn, iteration, scope, request_id, index, text|content, subagent_index`, emitted by the root
  harness and by subagents for every reasoning block with non-empty text.
  - AC: encode/decode round trip; `decode_event(..., persisted=True)` rejects `reasoning_delta`.
  - AC: a harness test sees `assistant_reasoning` before `assistant_message` for a request.
  - AC: no event is emitted for a block with empty text (Claude's default `display: omitted`).
- MUST render reasoning as a dim, collapsed "Thinking" row in the TUI (expandable) and as a closed
  `<details>` block in the web session viewer, both fed by the shared `TranscriptBuilder`; a live
  reasoning stream is replaced by its persisted event.
  - AC: builder tests cover delta-then-persisted, persisted-only, two blocks in one request, and
    a child-scope block.
  - AC: a TUI test mounts the row collapsed and toggles it; a viewer test renders `<details`
    with the text.
- MUST translate Kiro `agent_thought_chunk` into `reasoning_delta` + `assistant_reasoning`, root and
  subagent scopes, flushed before the next message chunk, tool call, compaction start or turn end.
  - AC: `test_kiro_translate.py` cases for each flush point and for a subagent thought chunk.
- MUST keep existing behaviour for models whose entries leave the new fields at their defaults.
  - AC: the full suite passes with existing tests unchanged, except tests that pin the catalog
    entries this plan changes.

Out of scope: Ollama `thinking` output; reasoning effort settings; handling Claude `refusal` /
`schema_enforcement_failed` stop reasons; the model catalog refresh itself (Opus 5.6 etc.);
persisting opaque reasoning data; Kiro effort.

## Design

### Overview

Provider clients turn reasoning into two new stream events (`ReasoningDelta` for display,
`ReasoningComplete` carrying a `ReasoningBlock`). `stream_once` keeps the response's blocks in
order, and `run_loop` yields them as an `AssistantContent` loop event, then uses them for the next
iteration; the harness uses the same list to rebuild `session.turns`. Translators replay blocks
according to the model's `reasoning_replay`. Harness, subagents and the Kiro translator emit two
new public events, which the shared transcript builder turns into a reasoning node that the TUI and
web viewer render collapsed.

### Code structure

- `shared/src/archie_shared/types.py`: new `ReasoningBlock`; add to `ContentBlock`.
- `shared/src/archie_shared/models.py`: `ModelEntry.reasoning_replay`,
  `ModelEntry.reasoning_summary`; set on catalog entries per D2-D5.
- `shared/src/archie_shared/events.py`: `ReasoningDelta`, `AssistantReasoning`; add to
  `SessionEvent`.
- `agent/src/archie_agent/llm/_types.py`: `ReasoningDelta`, `ReasoningComplete` stream events.
- `agent/src/archie_agent/llm/_reasoning.py` (new): `replayable(turns, policy, source, model_id)`
  helper deciding which `ReasoningBlock`s each turn may replay (current turn = assistant turns after
  the last user turn that has a `TextBlock`, the same boundary as `compaction._round_starts`).
- `agent/src/archie_agent/llm/bedrock.py`, `bedrock_openai.py`, `openai_api.py`: capture, replay,
  request fields, D9 fallback (follow the existing cachePoint fallback in
  `BedrockClient._call_with_retry` and `_create_with_cache_fallback`).
- `agent/src/archie_agent/llm/__init__.py`: pass the two new fields from `create_llm_client`.
- `agent/src/archie_agent/loop_events.py`: `ReasoningDelta`, `Reasoning`, `AssistantContent`.
- `agent/src/archie_agent/loop.py`: ordered `_RequestResult.content`; yield the new events.
- `agent/src/archie_agent/harness.py`, `agents.py`, `event_factory.py`: emit public events; harness
  rebuild uses `AssistantContent`.
- `agent/src/archie_agent/kiro/translate.py`: thought chunks.
- `shared/src/archie_shared/transcript.py`: `ReasoningNode` (kind `reasoning`).
- `cli/src/archie_cli/tui/conversation.py` + `transcript_view.py`: `ReasoningMessage` widget
  (follow `PromptMessage`/`PromptToggle` for the collapsed preview and toggle).
- `orchestrator/src/archie_orchestrator/templates/viewer/_nodes.html` (+ viewer CSS):
  `reasoning` macro (follow the compaction summary `<details>`).
- Docs: `docs/event-spec.md`, `docs/architecture.md`, `docs/session-protocol-walkthrough.md`,
  `docs/kiro.md`.

### Data model

`ReasoningBlock` (frozen dataclass, all optional except `source`):
- `text: str = ""` — readable reasoning (Converse text, or Responses summary parts joined by a
  blank line).
- `signature: str = ""`, `redacted: bytes = b""` — Converse.
- `item_id: str = ""`, `summary: tuple[str, ...] = ()`, `encrypted: str = ""` — Responses.
- `source: Literal["converse", "responses"]`, `model_id: str = ""`.
Lifecycle: lives on in-memory `Turn.content` until compaction replaces the turns or the session
ends. Never serialized.

`ModelEntry`: `reasoning_replay: Literal["current_turn", "all_turns", "none"] = "none"`,
`reasoning_summary: bool = False`.

Public events: `ReasoningDelta(Event, tag="reasoning_delta")`: `id, turn, iteration, scope,
request_id, index: int, text, subagent_index`. `AssistantReasoning(PersistedEvent,
tag="assistant_reasoning")`: `id, turn, iteration, scope, request_id, index: int, content: str,
interrupted: bool = False, subagent_index`. Unknown tags are rejected, so agent, orchestrator and
CLI must ship together (they do: one repository, one version).

### Error handling

- Provider rejects reasoning features → D9 retry-once-and-disable.
- Interrupted or failed request → no `AssistantContent`; history keeps today's text-only rebuild;
  any reasoning text already streamed is not persisted (as for partial text today, the live
  deltas are dropped by the builder at turn end).
- Compaction → replaces all turns, so no reasoning survives; nothing extra to do.

## Milestones

### [ ] M1 — Converse reasoning captured and replayed in the native loop

- **Approach:** add `ReasoningBlock`, the two `ModelEntry` fields and catalog values,
  `llm/_types.py` events, `llm/_reasoning.py`. In `bedrock.py`: track a reasoning block when a
  `contentBlockDelta` carries `reasoningContent` (there is no `contentBlockStart` for it), yield
  `ReasoningDelta` for non-empty text, accumulate text/signature/redacted, and yield
  `ReasoningComplete` at its `contentBlockStop`; translate replayable blocks per D6/D8; add
  `additionalModelRequestFields` when `reasoning_summary`; D9 fallback in `_call_with_retry`. In
  `loop.py`: `_RequestResult.content` in arrival order (consecutive text merged); yield loop
  `ReasoningDelta`/`Reasoning`; `run_loop` yields `AssistantContent(result.content)` after a
  successful request (before `Usage`/`ToolCall`), and appends
  `Turn("assistant", result.content)`. In `harness.py`: keep the latest `AssistantContent` per
  iteration and use it in `_flush_iteration` and the `TurnComplete` handler (text-only fallback
  stays for interrupts and errors). Wire the fields through `create_llm_client`. ⚠️ Merging text
  changes the intra-turn request shape from one block per delta to one block per run; update tests
  that pinned the old shape. ⚠️ `estimate_tokens` should count reasoning text.
- **Test seam:** `BedrockClient.stream` / `_turns_to_bedrock_messages` with a mocked boto3 client
  (`tests/test_bedrock.py`), `run_loop` and `AgentHarness` with `FakeLLMClient`
  (`tests/test_loop.py`, `tests/test_harness.py`).
- **Edge cases:** redacted block → replayed as `redactedContent`; reasoning-only final message →
  no reasoning sent; model switch → old blocks skipped; interrupt mid-reasoning → no block kept.
- **Deliverable:** a Claude tool loop on the native backend replays its thinking within the turn.
- **Verify:** `scripts/dev test tests/test_bedrock.py tests/test_loop.py tests/test_harness.py
  tests/test_compaction.py tests/test_compaction_harness.py tests/test_models_catalog.py
  tests/test_prompt_caching.py tests/test_subagent_tool.py` passes.
- **Outcome:**

### [ ] M2 — Responses reasoning items captured and replayed

- **Approach:** in `bedrock_openai.py`: handle `ResponseOutputItemDoneEvent` with a reasoning item
  (`ReasoningComplete`; take `encrypted_content` from `.done`, not `.added`),
  `ResponseReasoningSummaryTextDeltaEvent` and `ResponseReasoningTextDeltaEvent`
  (`ReasoningDelta`; a blank line between summary parts); `_turns_to_responses_input` walks
  assistant blocks in order, flushing text into a message item before a non-text block, and emits
  replayable reasoning items; `_request_kwargs` adds `include` and `reasoning`; D9 fallback next to
  `_create_with_cache_fallback`. Reuse the same helpers from `openai_api.py`.
- **Test seam:** `BedrockOpenAIClient` / `OpenAIClient` with a stubbed SDK client
  (`tests/test_bedrock_openai.py`, `tests/test_openai_api.py`).
- **Edge cases:** item without `encrypted_content` → shown, not replayed; summary rejected
  ("organization must be verified") → D9.
- **Deliverable:** GPT tool loops pass reasoning items back within the turn.
- **Verify:** `scripts/dev test tests/test_bedrock_openai.py tests/test_openai_api.py
  tests/test_prompt_caching.py tests/test_loop.py` passes.
- **Outcome:**

### [ ] M3 — Reasoning shown in the TUI and web viewer (native)

- **Approach:** add the two public events and `EventFactory` methods; emit them from
  `harness.py` and `agents.py` on loop `ReasoningDelta` (non-empty) and `Reasoning` (non-empty
  text); `TranscriptBuilder`: `ReasoningNode(id, text, index, done)` keyed by request key + index,
  created on the first delta or on the persisted event, replaced on the persisted event, removed
  if empty at turn end (follow `TextDelta`/`AssistantMessage`/`_close_streams`); child activity
  stays "Thinking...". TUI `ReasoningMessage`: dim, header "∴ Thinking", collapsed to a one-line
  preview with a toggle, appendable while streaming. Viewer: `<details class="reasoning">` with
  Markdown body and an id for live `append_text`. Update the four docs.
- **Test seam:** `TranscriptBuilder.apply` (`tests/test_transcript_model.py`), harness events
  (`tests/test_harness.py`), TUI app tests (`tests/test_tui_canonical.py` pattern), viewer render
  (`tests/test_web_session_detail.py` pattern), event schema (`tests/test_session_events.py`).
- **Deliverable:** reasoning appears collapsed in both UIs for native sessions.
- **Verify:** `scripts/dev test tests/test_session_events.py tests/test_transcript_model.py
  tests/test_harness.py tests/test_subagent_tool.py tests/test_tui_*.py tests/test_web_*.py`
  passes.
- **Outcome:**

### [ ] M4 — Kiro thought chunks

- **Approach:** in `TurnTranslator`, give `_Scope` a reasoning buffer and block counter; on
  `agent_thought_chunk` open the iteration as `_text` does, emit `reasoning_delta`, and flush an
  `assistant_reasoning` before message text, a tool call, a compaction start and at turn end
  (where `_flush` runs today). Replayed history during a restart is already skipped by
  `kiro/harness.py` (`_restoring`).
- **Test seam:** `TurnTranslator.feed` (`tests/test_kiro_translate.py`), plus one
  `tests/test_kiro_harness.py` case with a fake-Kiro thought chunk if the fake supports it.
- **Deliverable:** Kiro sessions show Kiro's thinking.
- **Verify:** `scripts/dev test tests/test_kiro_*.py` passes.
- **Outcome:**

## Deviations

## Risks

- Nothing was verified against live providers: this session has no Bedrock invoke permission and
  no Archie provider credentials. Shapes come from AWS, Anthropic and OpenAI docs. D9 limits the
  damage of a wrong guess to one extra request; a smoke test per model family is needed after
  merge (Opus 5.5 tool loop, GPT-5.6 Luna tool loop, Kimi K3 display).
- Converse may surface summarized Claude thinking only at block end (documented for 5.6), so live
  deltas may be empty and the row appears when the block completes.
- Bedrock's Responses endpoint may not return `encrypted_content`; then GPT replay is a no-op and
  only summaries are shown.

## Review

## Outcome

PR: pending

## Follow-ups

- Verify Kimi K3.1 `current_turn` replay live, then set it in the catalog.
- Ollama reasoning (`thinking` field).
- Claude `refusal` / `schema_enforcement_failed` stop reasons.
- Reasoning effort settings for native models.
