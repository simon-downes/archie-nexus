# 139 — Reasoning block handling

Status: done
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
  `response.output_item.done`; with `store=False` OpenAI says they MUST be passed back with
  tool-call outputs, yet today's code never sends them and every request succeeds, so the API
  accepts their absence (quality loss, not an error);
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
| D2 | How far back reasoning is replayed | Per-model catalog field `reasoning_replay: "current_turn" \| "all_turns" \| "none"`, default `"none"`; Claude and GPT entries `"current_turn"` | Always current turn; always all turns | The model keeps its reasoning across tool calls (both vendors recommend it), and a model can move to all turns without code | user Q2 |
| D2a | Cost of current-turn replay | Accepted: thinking from earlier requests of the turn adds to context (mostly cache reads at 0.1x), and the first request of a new user turn strips the previous turn's reasoning, which rewrites that turn's cache if the message arrives within the TTL | `none` until measured; `all_turns` | User re-confirmed after the correction that today nothing is replayed | user Q3 |
| D3 | Replay for Kimi, GLM, Qwen, Ollama | `"none"` (today's behaviour); their reasoning is still captured and shown | `current_turn` for Kimi | The Kimi card reports InternalServerException with earlier-turn reasoning, and nothing could be verified live; Kimi K3 is being replaced by K3.1 | self |
| D4 | Readable reasoning from Claude 5.x and GPT | Catalog flag `reasoning_summary: bool` (default False). Converse sends `additionalModelRequestFields={"thinking": {"type": "adaptive", "display": "summarized"}}`; Responses sends `reasoning={"summary": "auto"}`. On for Opus 5.5, Sonnet 5.5, Fable 5.1 and every GPT entry | Leave provider defaults (Claude 5 shows nothing: empty text + signature) | Without it there is nothing to show for Claude. The 15 Oct live test on Opus 5.5 (brain: `projects/archie/session-efficiency-analysis-01m4xzzebb.md`) showed summarized display streaming continuously at about the same token use, which should also avoid Opus 5.5's 300 s silent-thinking timeout; 5.6 may deliver the summary only at block end (Risks) | self |
| D5 | Sonnet 4.6, Haiku 4.5 | `reasoning_summary` False, `reasoning_replay` "current_turn" | Turn summaries on | They don't think unless thinking is enabled; enabling it changes cost and behaviour | self |
| D6 | Which blocks a translator replays | Only blocks whose `source` matches the client's wire format and whose `model_id` equals the client's `model_id`; Converse needs non-empty text, signature or redacted data; Responses needs `encrypted_content` | Replay across models | A block is bound to the model that wrote it; Anthropic drops foreign blocks silently, other providers are undocumented | self |
| D7 | Block order in an assistant turn | Preserve stream order: `stream_once` builds one ordered content list (reasoning, text merged per run of deltas, tool uses) and the loop hands it to the harness in a new loop event | Rebuild as reasoning + text + tools in the harness | Anthropic rejects reordered or modified thinking runs; the harness sees tool calls only after the stream ends, so it can't recover the order | self |
| D8 | Assistant message ending in reasoning, or a partial (interrupted) block | Converse: drop all reasoning from a message whose last block would be reasoning. Interrupted/failed requests keep today's text-only history | Send it | "The final block in an assistant message cannot be thinking"; dropping all blocks of a message is allowed; an unfinished block has no signature | self |
| D9 | Provider rejects reasoning features | Retry the request once without them (no replayed reasoning, no `include`, no summary request); if the retry succeeds, keep them off for that client and log a warning; if it fails, raise the retry's error. Converse: in the existing `ValidationException` branch, after the cachePoint check and before the credential refresh, a message mentioning thinking, reasoning, signature or redacted. Responses: 4xx mentioning reasoning, summary, encrypted or verif, checked after the cache check | Fail the turn | Same pattern as the existing cachePoint and Responses cache fallbacks. Safe because both APIs accept requests with no reasoning at all (that is what every request sends today, GPT-5.6 Luna included), so falling back only loses quality | self |
| D9a | Reasoning blocks that will never be sent again | The harness prunes them from `session.turns` at the start of each user turn and after a model switch: under `current_turn` and `none`, all `ReasoningBlock`s from earlier turns; after a switch, blocks whose `model_id` differs from the new client's. `estimate_tokens` then counts the remaining blocks as the bytes of text, signature, encrypted content and redacted data | Count everything; count text only | Keeps `_estimate_context` honest after a switch or compaction (no early compaction from unsent GPT `encrypted_content`) and frees memory; the request content is identical either way | self |
| D10 | Opaque reasoning data in session logs | Not persisted: the persisted event carries display text only; signatures and encrypted content live on in-memory turns | Persist everything | Native history is never rebuilt from the log, and encrypted data has no reader | self |
| D11 | Reasoning identity in events | Events carry `index: int`, the 0-based ordinal among the reasoning blocks of one request (native) or one iteration (Kiro), counting only reasoning blocks; the transcript builder keys reasoning nodes by request key + index | One reasoning node per request | Claude can emit several thinking blocks per response | self |
| D12 | Kiro | Translate `agent_thought_chunk` into the same events; nothing is passed back | Ignore | Kiro manages its own model context; the chunks carry real summary text in the recorded ACP logs | self |
| D13 | Partial reasoning (request interrupted or failed mid-reasoning) | Shown and persisted, never replayed: native harness and subagents persist streamed-but-unfinished reasoning text as `assistant_reasoning` with `interrupted=True` (as they do for partial text, `harness.py` l.871-907); the Kiro translator does the same at a cancelled turn end; the builder's `_close_streams` finalizes a non-empty unfinished reasoning stream like a text stream | Drop it | One rule for native, Kiro and reload; mirrors partial assistant text | self |
| D14 | Compaction requests | Unchanged: `Compactor` keeps reading `_RequestResult.text_blocks` (kept alongside the new ordered `content`) and emits no reasoning events; the summary request flag applies to its requests too, which only adds summary text that is ignored | A separate client without reasoning flags | Compaction already uses the session client; Claude thinks on it either way | self |
| D15 | Interrupt during the tool batch after a completed request | `_flush_iteration` uses that iteration's `AssistantContent` (signed reasoning is complete), followed by the cancelled tool results | Text + tool uses only | The blocks are valid, and the next request in that turn would replay them | self |
| D16 | `TurnComplete` and `TurnError` rebuilds | `TurnComplete` uses the iteration's `AssistantContent` minus any `ToolUseBlock`s (a `max_tokens` stop after a truncated tool call reaches `TurnComplete` with no tool result). `TurnError` after a completed request (cost limit) keeps today's text-only rebuild | Reuse the full content | A toolUse without a toolResult fails validation on the next request | self |
| D17 | Kiro thought after message text in one iteration | A thought chunk flushes pending message text first (as a tool call does), so text after the thought opens a new iteration through the existing `flushed` rule; reasoning is also flushed when `_open` opens a new iteration | Keep one growing message | Live and reload then show the same order (the builder keeps one text stream per request key) | self |
| D18 | Responses cache-marker fingerprint | Fingerprint a marker block by its ordinal among user and `function_call_output` items, not by its position in the whole item list | Count only non-reasoning items | Assistant items change shape when reasoning is dropped or text runs merge; user and tool-output items don't | self |

## Requirements

- MUST capture Converse reasoning (`delta.reasoningContent` text, signature, redactedContent) as
  ordered `ReasoningBlock`s on the assistant turn, and replay them unmodified per D2/D6/D8.
  - AC: a `BedrockClient` test streams reasoning + text + toolUse; `stream()` yields
    `ReasoningDelta` and one `ReasoningComplete` with text and signature.
  - AC: `_turns_to_bedrock_messages` emits `{"reasoningContent": {"reasoningText": {"text",
    "signature"}}}` (or `redactedContent`) in stream order with the text and toolUse of the
    current-turn assistant message; for earlier turns, other models, `"none"`, or a
    reasoning-final message it emits none.
  - AC: a `run_loop` test with `FakeLLMClient` shows the second request's assistant turn content is
    `[ReasoningBlock, TextBlock(merged), ToolUseBlock]`; a harness test shows `session.turns`
    holds the same blocks after the turn.
  - AC: `replayable` unit tests, and `_turns_to_bedrock_messages(harness.session.turns, ...)`
    after a two-turn harness run: under `"current_turn"` only the last turn's assistant messages
    carry reasoning, under `"all_turns"` both do, under `"none"` neither.
- MUST send `thinking: {type: adaptive, display: summarized}` through
  `additionalModelRequestFields` only for entries with `reasoning_summary`.
  - AC: `converse_stream` kwargs include it for such an entry and omit it otherwise.
- MUST capture Responses reasoning items (`response.output_item.done`, `type == "reasoning"`)
  and summary deltas, and replay items per D2/D6 as `{"type": "reasoning", "id", "summary",
  "encrypted_content"}` in stream order with the turn's message and function-call items, for both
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
  - AC: a harness test sees `assistant_reasoning` before `assistant_message` for a request, with
    the same `request_id` as that request's `text_delta`s.
  - AC: no event is emitted for a block with empty text (Claude's default `display: omitted`).
  - AC: an interrupt mid-reasoning persists `assistant_reasoning(interrupted=True)` with the
    streamed text, and `session.turns` holds no `ReasoningBlock` for that request (D13).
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
    entries this plan changes and tests that pin one `TextBlock` per text delta in the
    intra-turn history (text is now merged per run of deltas for every model; the request still
    carries the same text).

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
  `BedrockClient._call_with_retry` and `_create_with_cache_fallback`). New Responses helpers live
  in `bedrock_openai.py`; `openai_api.py` imports them, as it already does.
- `agent/src/archie_agent/llm/__init__.py`: pass the two new fields from `create_llm_client`.
- `agent/src/archie_agent/loop_events.py`: `ReasoningDelta(text, index, request_id)`,
  `Reasoning(block, index, request_id)`, `AssistantContent(blocks)`.
- `agent/src/archie_agent/loop.py`: `_RequestResult.content` (ordered) added; `text_blocks` and
  `tool_use_blocks` kept for `compaction.py` and `tests/test_agent_shutdown.py`.
- `agent/src/archie_agent/compaction.py`: `estimate_tokens` counts a `ReasoningBlock` as the
  bytes of its text, signature, encrypted content and redacted data (D9a).
- `agent/src/archie_agent/harness.py`, `agents.py`, `event_factory.py`: emit public events using
  the loop event's own `request_id` (`current_request_id` is only set at `RequestFinished`, after
  the stream); harness rebuild uses `AssistantContent` (D15, D16); harness prunes reasoning per
  D9a via a `prune_reasoning(turns, policy, model_id)` helper in `llm/_reasoning.py`.
- `agent/src/archie_agent/kiro/translate.py`: thought chunks.
- `shared/src/archie_shared/transcript.py`: `ReasoningNode` (kind `reasoning`).
- `cli/src/archie_cli/tui/conversation.py` + `transcript_view.py`: `ReasoningMessage` widget
  (follow `PromptMessage`/`PromptToggle` for the collapsed preview and toggle).
- `cli/src/archie_cli/tui/session.py`: a `reasoning_delta` counts toward `estimated_output`
  like a `text_delta` (l.575-582) but leaves the phase at "Thinking".
- `orchestrator/src/archie_orchestrator/templates/viewer/_nodes.html` (+ viewer CSS):
  `reasoning` macro (follow the compaction summary `<details>`).
- Docs: `docs/event-spec.md`, `docs/architecture.md`, `docs/session-protocol-walkthrough.md`,
  `docs/kiro.md`.

### Data model

`ReasoningBlock` (frozen dataclass; `source` is the first, required field, the rest default):
- `source: Literal["converse", "responses"]`.
- `text: str = ""` — readable reasoning (Converse text, or Responses summary parts joined by a
  blank line).
- `signature: str = ""`, `redacted: bytes = b""` — Converse.
- `item_id: str = ""`, `summary: tuple[str, ...] = ()`, `encrypted: str = ""` — Responses.
- `model_id: str = ""`.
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
- Interrupted or failed request → no `AssistantContent`; history keeps today's text-only rebuild
  and holds no `ReasoningBlock`; streamed-but-unfinished reasoning text is persisted as
  `assistant_reasoning(interrupted=True)` (D13).
- Compaction → replaces all turns, so no reasoning survives; nothing extra to do.
- Responses cache markers: see D18 (fingerprint by ordinal among user and tool-output items).

## Milestones

### [x] M1 — Converse reasoning captured and replayed in the native loop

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
  iteration and use it in `_flush_iteration` (including the interrupt-after-request case, D15) and
  the `TurnComplete` handler minus tool uses (D16); the text-only rebuild stays for requests that
  never completed and for `TurnError`. Prune reasoning per D9a at the start of each user turn and
  in `switch_model`. Wire the fields through `create_llm_client`. ⚠️ Merging text changes the
  intra-turn request shape from one block per delta to one block per run; update tests that
  pinned the old shape. ⚠️ `estimate_tokens` counts reasoning (see Code structure).
- **Test seam:** `BedrockClient.stream` / `_turns_to_bedrock_messages` with a mocked boto3 client
  (`tests/test_bedrock.py`), `run_loop` and `AgentHarness` with `FakeLLMClient`
  (`tests/test_loop.py`, `tests/test_harness.py`).
- **Edge cases:** redacted block → replayed as `redactedContent`; reasoning-only final message →
  no reasoning sent; model switch → old blocks pruned; interrupt mid-reasoning → no block kept;
  `max_tokens` stop after a truncated tool call → `TurnComplete` turn holds reasoning + text, no
  tool use; Ollama after a switch from Claude → its translator ignores `ReasoningBlock`.
- **Deliverable:** a Claude tool loop on the native backend replays its thinking within the turn.
- **Verify:** the native-loop and LLM-client rows of CONTRIBUTING.md "Choosing tests" pass while
  iterating (`tests/test_bedrock.py tests/test_loop.py tests/test_harness.py
  tests/test_compaction.py tests/test_compaction_harness.py tests/test_session_bus.py
  tests/test_native_dispatch.py tests/test_subagent_tool.py tests/test_subagent_interrupt.py
  tests/test_prompt_caching.py tests/test_ollama.py tests/test_models_catalog.py`); then the full
  `scripts/dev test` passes, because M1 changes `shared/`.
- **Outcome:** Built as planned. `ReasoningBlock` + `ModelEntry.reasoning_replay` /
  `reasoning_summary` (catalog per D2-D5); `llm/_reasoning.py` (`replayable`, `prune_reasoning`);
  `BedrockClient` captures reasoning deltas into blocks at `contentBlockStop`, replays per policy
  in stream order, drops reasoning from a reasoning-final message, sends the summary fields, and
  retries once without reasoning on a matching `ValidationException`; `stream_once` keeps ordered
  `content` (text merged per run) and yields `ReasoningDelta`/`Reasoning`; `run_loop` yields
  `AssistantContent`; the harness rebuilds history from it (D15, D16) and prunes (D9a) at each
  user turn and in `switch_model`; `estimate_tokens` counts reasoning bytes. Evidence: the M1
  file set, 277 passed; full `scripts/dev test` 8466 passed (baseline 8431); ruff check and
  format clean. The first two implementation workers failed on provider errors; their edits were
  reviewed and completed in place.

### [x] M2 — Responses reasoning items captured and replayed

- **Approach:** in `bedrock_openai.py`: handle `ResponseOutputItemDoneEvent` with a reasoning item
  (`ReasoningComplete`; take `encrypted_content` from `.done`, not `.added`),
  `ResponseReasoningSummaryTextDeltaEvent` and `ResponseReasoningTextDeltaEvent`
  (`ReasoningDelta`; a blank line between summary parts); `_turns_to_responses_input` walks
  assistant blocks in order, flushing text into a message item before a non-text block, and emits
  replayable reasoning items; `_request_kwargs` adds `include` and `reasoning`; D9 fallback next to
  `_create_with_cache_fallback`; `_iter_eligible_blocks`/`_block_fingerprint` use the ordinal
  among user and `function_call_output` items (D18), with a test that drops a reasoning item and
  merges two text runs between requests and still finds the previous marker. `openai_api.py`
  imports the new helpers from `bedrock_openai.py`.
- **Test seam:** `BedrockOpenAIClient` / `OpenAIClient` with a stubbed SDK client
  (`tests/test_bedrock_openai.py`, `tests/test_openai_api.py`).
- **Edge cases:** item without `encrypted_content` → shown, not replayed; summary rejected
  ("organization must be verified") → D9.
- **Deliverable:** GPT tool loops pass reasoning items back within the turn.
- **Verify:** `scripts/dev test tests/test_bedrock_openai.py tests/test_openai_api.py
  tests/test_prompt_caching.py tests/test_loop.py tests/test_session_titles.py` and the LLM-client
  row of CONTRIBUTING.md pass.
- **Outcome:** Built as planned in `bedrock_openai.py` (shared helpers, `_ReasoningStream`,
  in-order `_assistant_items`, `_add_reasoning_fields`, `_without_reasoning_features`,
  `_is_reasoning_rejection`, D18 ordinal fingerprint) and `openai_api.py`; `create_llm_client`
  passes the flags to both Responses clients. Detail choices: a reasoning item with no summary
  shows its raw `content` text; a non-replayable reasoning block doesn't split assistant text;
  assistant items follow stream order. Evidence: M2 set + `test_images.py`, 232 passed; ruff check
  and format clean.

### [x] M3 — Reasoning shown in the TUI and web viewer (native)

- **Approach:** add the two public events and `EventFactory` methods; emit them from
  `harness.py` and `agents.py` on loop `ReasoningDelta` (non-empty) and `Reasoning` (non-empty
  text), using the event's `request_id`; keep a per-request buffer of streamed reasoning text not
  yet completed and persist it with `interrupted=True` on `TurnInterrupted`/`TurnError` (D13).
  `TranscriptBuilder`: `ReasoningNode(id, text, index, interrupted)` keyed by request key +
  index, created on the first delta or on the persisted event, replaced on the persisted event,
  and in `_close_streams` finalized if non-empty, removed if empty (follow
  `TextDelta`/`AssistantMessage`); child activity stays "Thinking...". TUI `ReasoningMessage`:
  dim, header "∴ Thinking", collapsed to a one-line preview with a toggle, appendable while
  streaming; `session.py` counts reasoning deltas toward `estimated_output` without changing the
  phase. Viewer: `<details class="reasoning">` with Markdown body and an id for live
  `append_text`. Update the four docs.
- **Test seam:** `TranscriptBuilder.apply` (`tests/test_transcript_model.py`), harness events
  (`tests/test_harness.py`), TUI app tests (`tests/test_tui_canonical.py` pattern), viewer render
  (`tests/test_web_session_detail.py` pattern), event schema (`tests/test_session_events.py`).
- **Deliverable:** reasoning appears collapsed in both UIs for native sessions.
- **Verify:** `scripts/dev test tests/test_session_events.py tests/test_transcript_model.py
  tests/test_harness.py tests/test_subagent_tool.py tests/test_tui_canonical.py
  tests/test_tui_streaming.py tests/test_tui_subagents.py tests/test_web_session_detail.py
  tests/test_web_session_live.py` passes, then the full `scripts/dev test` (M3 changes
  `shared/events.py` and `shared/transcript.py`).
- **Outcome:** Built as planned. Public `ReasoningDelta` / `AssistantReasoning`; a shared
  `ReasoningRecorder` in `event_factory.py` (buffer per request and index, interrupted flush)
  used by the harness and subagents; `ReasoningNode` in the transcript builder;
  `ReasoningMessage` in the TUI (collapsed preview, toggle, live append, finalized in place); a
  closed `<details class="reasoning">` in the viewer, styled in `static/logs/logs.css` (the
  viewer's stylesheet). An empty persisted event shows nothing, even when interrupted. Docs
  updated: event-spec, architecture, session-protocol-walkthrough. Evidence: the M3 set, 271
  passed; full `scripts/dev test` 8512 passed; ruff check and format clean.

### [x] M4 — Kiro thought chunks

- **Approach:** in `TurnTranslator`, give `_Scope` a reasoning buffer and a block counter (reset
  when an iteration opens); on `agent_thought_chunk` first flush pending message text (D17), then
  open the iteration as `_text` does but set `boundary` only when `result_written`; emit
  `reasoning_delta`; flush an `assistant_reasoning` before message text, a tool call, a
  compaction start, in `_open` when a new iteration opens, and at turn end (where `_flush` runs
  today, with the same `interrupted` value). A reasoning flush sets neither `flushed` nor
  `had_text`. Replayed history during a restart is already skipped by `kiro/harness.py`
  (`_restoring`).
- **Test seam:** `TurnTranslator.feed` (`tests/test_kiro_translate.py`), including the sequence
  thought, text A, thought, text B (events in order: reasoning 0, message A, reasoning 1, then
  message B in the next iteration). `tests/fake_kiro.py` sends no thought chunks and is not
  extended; the translator tests cover the mapping.
- **Deliverable:** Kiro sessions show Kiro's thinking.
- **Verify:** `scripts/dev test tests/test_kiro_*.py` passes.
- **Outcome:** Built as planned in `kiro/translate.py` (`_Scope.reasoning` and
  `reasoning_index`, `_thought`, `_flush_reasoning` called from `_open`, `_text`, `_start_tool`,
  `_start_compaction` and `_end_scope` with the same `interrupted` value); `docs/kiro.md` mapping
  row added. Evidence: the Kiro row (`tests/test_kiro_*.py tests/test_question_tool.py
  tests/test_host_config.py tests/test_transcript_model.py`), 314 passed; ruff clean.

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
- If a provider rejects the new request fields with an error that matches none of the D9 trigger
  words, every request on that model fails. GPT-5.6 Luna (the default) and Opus 5.5 are both
  affected. The words cover the documented and likely errors (thinking, reasoning, signature,
  redacted; reasoning, summary, encrypted, verif, include, item with id, persisted). Setting the
  entry's `reasoning_replay="none"` and `reasoning_summary=False` restores the old requests.
- Claude 5.6 prefix check under `current_turn`: reasoned to be safe (each block is replayed against
  the same stripped prefix it was generated with), not verified live.
- `reasoning_summary` raises the visible-output stream but the effect on tokens per request is
  measured only for Opus 5.5 (15 Oct test); Kiro sessions now persist thought text, which grows
  session logs.

## Review

- Plan review pass 1 (deep reviewer): 2 ❌, 7 ⚠️, 6 ℹ️, all accepted.
  - ❌ current-turn AC untestable through `FakeLLMClient` → AC now inspects
    `_turns_to_bedrock_messages(harness.session.turns, ...)` plus `replayable` unit tests.
  - ❌ partial-reasoning rule contradicted current code → D13 (persist with `interrupted=True`,
    never replay; builder finalizes non-empty streams).
  - ⚠️ text-merge vs "existing tests unchanged" → AC exception added.
  - ⚠️ fake Kiro has no thought chunks → M4 uses translator tests only.
  - ⚠️ current-turn cache cost → corrected and re-asked as Q3 (user kept current turn, D2a);
    Responses marker fingerprint fix added to M2.
  - ⚠️ D4 timeout claim → qualified with its source; 5.6 caveat in Risks.
  - ⚠️ compaction path → D14; `text_blocks` kept.
  - ⚠️ interrupt after a completed request → D15.
  - ℹ️ D9 check order, request_id on loop events, TUI `session.py`, helper direction, dataclass
    field order, `estimate_tokens` scope, M3 Verify file list → all written into the plan.
- Plan review pass 2: 0 ❌, 8 ⚠️, 5 ℹ️, all accepted. Full suite in M1/M3 Verify and the
  missing row files; "in stream order" in both ACs; D9 Why corrected (absence of reasoning is
  accepted today) and `include` dropped in fallback; D11 index defined; D9a prune + estimate;
  D18 fingerprint by user/tool-output ordinal (replaces the pass-1 fix); D16 TurnComplete without
  tool uses, TurnError text-only; D17 Kiro thought flushes text, `_open` flushes reasoning.
  Stopped after two passes as the skill requires.
- Code review: `general` and `risk` (risk ran because the diff changes the public event schema,
  the shared catalog contract and per-request provider code). One round, no ❌ or ⚠️.
  - general ℹ️ `llm/__init__.py` didn't re-export the new stream events → fixed.
  - general ❓ reasoning cut off by a request that completes (max_tokens) was never persisted →
    fixed: the harness and subagents flush unfinished reasoning on `TurnComplete` too;
    `test_reasoning_cut_off_by_a_completed_request_is_persisted`.
  - general ❓ does pruning earlier turns' thinking trip the Claude 5.6 prefix check under
    `current_turn`? → no change: every request under `current_turn` already omits earlier
    turns' thinking, so a block is generated against the same stripped prefix it is later
    replayed with, and pruned blocks are never replayed. Recorded under Risks because it is
    unverified live.
  - risk ℹ️ event-spec said reasoning always precedes the request's `assistant_message`, which
    Kiro doesn't guarantee → sentence corrected.
  - risk ❓ D9 would miss "Item with id 'rs_…' not found … not persisted" → fixed: Responses
    trigger words include "item with id" and "persisted"; the D9 test is parametrized with it.
    While fixing it, "include" was added for an endpoint that rejects the include parameter.
  - The full-suite rerun after the fixes had one failure, `tests/test_brain.py::
    test_write_timestamps_indexes_and_searches`, a time-dependent flake unrelated to this change
    (it asserts "2000" is absent while the new timestamp's microseconds were "420006"); it
    passes on rerun.
- Merge risk: High: the default model (GPT-5.6 Luna) and Opus 5.5 now send new, live-unverified
  request fields and replayed reasoning on every request; a rejection that misses the D9 trigger
  words would fail every request on that model. Limited by the D9 retry-and-disable fallback, a
  one-line catalog revert per model, and failures being immediately visible.

## Outcome

Delivered M1-M4. Native Converse and Responses clients capture reasoning, replay it per the
model's `reasoning_replay` (Claude and GPT: current turn; others: none), request readable
summaries per `reasoning_summary`, and fall back once without reasoning when a provider rejects
it. Reasoning is shown collapsed in the TUI and web viewer from new `reasoning_delta` /
`assistant_reasoning` events, on native and Kiro sessions. Evidence: full `scripts/dev test` 8522
passed with one unrelated time-dependent flake that passes on rerun (baseline 8431 passed); ruff
check and format clean. Not verified: any live provider call (no Bedrock invoke permission or
provider credentials in this session); TUI and viewer rendering by eye.

PR: https://github.com/simon-downes/archie-nexus/pull/122

## Follow-ups

- Verify Kimi K3.1 `current_turn` replay live, then set it in the catalog.
- Ollama reasoning (`thinking` field).
- Claude `refusal` / `schema_enforcement_failed` stop reasons.
- Reasoning effort settings for native models.
