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
