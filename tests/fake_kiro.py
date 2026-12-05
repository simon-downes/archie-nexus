"""Scripted ACP agent standing in for ``kiro-cli acp`` in tests (077 M2).

Run with ``sys.executable tests/fake_kiro.py``. Behaviour:

- ``FAKE_KIRO_RECORD``: JSONL file; the fake appends ``{"env": {...}}`` at start and
  every request or response it receives.
- ``FAKE_KIRO_HOME``: Kiro home holding ``agents/archie.json`` (for the MCP URL).
- ``FAKE_KIRO_SCENARIO``: startup variant: ``ok`` (default), ``config_error``,
  ``wrong_mode``, ``builtin_tag``, ``sticky_collection``, ``autopilot_off``, ``no_model``,
  ``mcp_failed``, ``exit_on_start``, ``hang``, ``late_builtin`` (bad tag after startup),
  ``late_collection`` (content collection re-enabled during a turn), ``no_archie_tools``
  (MCP connected, but no ``@archie/`` tool advertised), ``switch_collection`` (a model switch after startup
  turns content collection back on), ``spawn_child`` (starts a
  ``sleep 30`` child in its process group and writes its pid to ``<gate dir>/child.pid``).
- ``session/prompt`` for a ``sessionId`` other than ``sess_fake`` gets a JSON-RPC error,
  and such a ``session/cancel`` is ignored, as real Kiro does.
- ``FAKE_KIRO_COMPACT``: ``_kiro/session/compact`` variant: ``ok`` (default; sends a
  ``summarization_completed`` frame, then ``{success: true}``), ``busy`` (``{success:
  false}``), ``error`` (JSON-RPC error), ``slow`` (``ok`` after 1 s).
- ``FAKE_KIRO_GATE_DIR``: a directory for steps the test must order (plan 103). The fake
  waits for ``<dir>/<name>.go`` (written by the test) before a gated step. Required by the
  turns that use a gate.
- ``FAKE_KIRO_OOM_FILE``: a ``memory.events``-style file whose ``oom_kill`` count the
  ``exit`` and ``exit_tool`` turns bump before they exit, like the kernel's OOM killer.
- ``FAKE_KIRO_LOAD``: ``session/load`` variant (094): ``ok`` (default; replays a frame,
  returns ``configOptions`` with ``contentCollection: enabled`` like real Kiro),
  ``error`` (JSON-RPC error), ``exit`` (the process exits during load), ``slow`` (``ok``
  after 0.5 s, so a test can act while the restart is in flight).
- The prompt text (its last paragraph, so a resume-note prefix doesn't change it) picks the
  turn: ``error`` → JSON-RPC error; ``exit`` → exit 3 mid-turn; ``exit_tool`` → start
  ``shell sleep 30`` and exit 3 once it runs (an orphaned tool); ``sleep`` → MCP
  ``shell sleep 30`` until ``session/cancel`` (both tools write their pid to
  ``<gate dir>/tool.pid``); ``permission`` → ask permission; ``autocompact`` → text, an
  automatic compaction (started, completed, placeholder context 20, real context 4.2), text;
  ``autocompact_fail`` → a compaction that fails; ``question`` → MCP ``question`` until it
  returns or ``session/cancel`` (then the result is recorded as ``question_after_cancel``);
  ``question_fail`` → fails the ``question`` call once the test opens the ``question_fail``
  gate, like a Kiro timeout, and records the late MCP result as ``question_after_fail``;
  ``question_twice`` → two parallel ``question`` calls, the second once the test opens the
  ``question_twice`` gate (it fails at once); ``question_early_fail`` → fails the
  ``question`` call before its MCP request, which starts once the test opens the
  ``question_early_fail`` gate (``question_after_fail``); ``question_end`` → ends the turn
  with the MCP ``question`` still open once the test opens the ``question_end`` gate
  (``question_after_end``); anything else → text, ``tool_load``, MCP
  ``shell echo KIRO-OK``, text.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

RECORD = os.environ.get("FAKE_KIRO_RECORD")
HOME = Path(os.environ.get("FAKE_KIRO_HOME", str(Path.home() / ".kiro")))
SCENARIO = os.environ.get("FAKE_KIRO_SCENARIO", "ok")
COMPACT = os.environ.get("FAKE_KIRO_COMPACT", "ok")
LOAD = os.environ.get("FAKE_KIRO_LOAD", "ok")
OOM_FILE = os.environ.get("FAKE_KIRO_OOM_FILE")
GATE_DIR = os.environ.get("FAKE_KIRO_GATE_DIR")
KEY = os.environ.get("KIRO_API_KEY", "")
GATE_TIMEOUT = 10.0
SUMMARY = "## Overview\nFake Kiro summary."
SESSION = "sess_fake"
MODELS = ["auto", "claude-opus-5.5", "claude-sonnet-5.5", "gpt-5.6-luna", "gpt-5.6-sol"]
if SCENARIO == "no_model":
    MODELS = ["auto", "claude-sonnet-5.5"]

state = {"contentCollection": "enabled", "autopilot": "on", "model": "auto", "mode": "archie"}
# Like real Kiro, the model option appears shortly after session/new (config_option_update).
models_ready = {"value": False}
model_sets = {"count": 0}
cancelled = asyncio.Event()
pending: dict[int, asyncio.Future] = {}
next_id = 1000


def record(entry: dict) -> None:
    if RECORD:
        with open(RECORD, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")


def oom_kill() -> None:
    """Bump the ``oom_kill`` count in ``FAKE_KIRO_OOM_FILE``, like a kernel OOM kill."""
    if OOM_FILE:
        path = Path(OOM_FILE)
        count = int(path.read_text().split()[-1]) if path.exists() else 0
        path.write_text(f"oom 0\noom_kill {count + 1}\n")


def _gate_dir() -> Path:
    if not GATE_DIR:
        raise RuntimeError("FAKE_KIRO_GATE_DIR is not set")
    return Path(GATE_DIR)


async def wait_gate(name: str) -> None:
    """Wait until the test writes ``<gate dir>/<name>.go``; raise after 10 s."""
    path = _gate_dir() / f"{name}.go"
    loop = asyncio.get_running_loop()
    deadline = loop.time() + GATE_TIMEOUT
    while not path.exists():
        if loop.time() > deadline:
            raise RuntimeError(f"gate {name} was never opened")
        await asyncio.sleep(0.01)


def tool_pid_command() -> str:
    """A ``sleep 30`` shell command that first writes its pid to ``<gate dir>/tool.pid``.

    There is one pid file, so a turn may start only one such tool.
    """
    return f"echo $$ > {shlex.quote(str(_gate_dir() / 'tool.pid'))}; exec sleep 30"


async def wait_tool_pid() -> None:
    """Wait until the tool from :func:`tool_pid_command` has written its pid; raise after 10 s."""
    path = _gate_dir() / "tool.pid"
    loop = asyncio.get_running_loop()
    deadline = loop.time() + GATE_TIMEOUT
    # ``echo $$ >`` creates the file before it writes, so wait for content.
    while not (path.exists() and path.read_text().strip()):
        if loop.time() > deadline:
            raise RuntimeError("the tool never started")
        await asyncio.sleep(0.01)


def send(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def update(payload: dict) -> None:
    send(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": SESSION, "update": payload},
        }
    )


def options() -> list[dict]:
    opts = _all_options()
    if not models_ready["value"]:
        opts = [o for o in opts if o["id"] != "model"]
    return opts


def _all_options() -> list[dict]:
    model_opts = [
        {
            "value": m,
            "name": m,
            "_meta": {"kiro": {"effortLevels": ["low", "medium", "high"] if "claude" in m else []}},
        }
        for m in MODELS
    ]
    return [
        {
            "type": "select",
            "id": "mode",
            "category": "mode",
            "currentValue": state["mode"],
            "options": [
                {"value": "vibe"},
                {"value": "archie"},
                {"value": "archie-worker-light"},
                {"value": "archie-worker-standard"},
                {"value": "archie-worker-deep"},
            ],
        },
        {
            "type": "select",
            "id": "model",
            "category": "model",
            "currentValue": state["model"],
            "options": model_opts,
        },
        {
            "type": "select",
            "id": "autopilot",
            "currentValue": state["autopilot"],
            "options": [{"value": "on"}, {"value": "off"}],
        },
        {
            "type": "select",
            "id": "contentCollection",
            "currentValue": state["contentCollection"],
            "options": [{"value": "enabled"}, {"value": "disabled"}],
        },
    ]


def mcp_url() -> str:
    agent = json.loads((HOME / "agents" / "archie.json").read_text())
    return agent["mcpServers"]["archie"]["url"]


async def call_mcp(name: str, arguments: dict) -> dict:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with (
        streamable_http_client(mcp_url()) as (read, write, _),
        ClientSession(read, write) as s,
    ):
        await s.initialize()
        result = await s.call_tool(name, arguments)
    text = "".join(c.text for c in result.content if getattr(c, "type", "") == "text")
    images = [
        f"data:{c.mimeType};base64,{c.data}"
        for c in result.content
        if getattr(c, "type", "") == "image"
    ]
    return {"text": text, "isError": result.isError, "images": images}


def chunk(text: str, meta: dict | None = None) -> None:
    payload = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    if meta:
        payload["_meta"] = {"kiro": meta}
    update(payload)


def context(pct: float) -> None:
    """One root context frame, sent twice like Kiro (percentage only, then breakdown)."""
    update(
        {
            "sessionUpdate": "session_info_update",
            "_meta": {"kiro": {"kind": "context_usage", "usagePercentage": pct}},
        }
    )
    update(
        {
            "sessionUpdate": "session_info_update",
            "_meta": {
                "kiro": {
                    "kind": "context_usage",
                    "usagePercentage": pct,
                    "contextUsage": {"usagePercentage": pct},
                    "breakdown": {"tools": {"tokens": 7281, "percent": 0.7}},
                }
            },
        }
    )


def completion(credits: float, status: str = "success", request_ids: int | None = None) -> None:
    meta = {
        "kind": "turn_completion",
        "status": status,
        "elapsedTime": 1234,
        "promptTurnSummaries": [{"unit": "credit", "unitPlural": "credits", "usage": credits}],
    }
    if request_ids is not None:
        meta["requestIds"] = [f"req-{n}" for n in range(request_ids)]
    update({"sessionUpdate": "session_info_update", "_meta": {"kiro": meta}})


async def archie_tool(call_id: str, name: str, arguments: dict) -> dict:
    raw = dict(arguments)
    meta = {"_meta": {"kiro": {"serverName": "archie", "toolOrigin": "default"}}}
    update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": f"@archie/{name}",
            "kind": "other",
            "status": "pending",
            "rawInput": raw,
            **meta,
        }
    )
    update(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "status": "in_progress",
            "rawInput": raw,
            **meta,
        }
    )
    result = await call_mcp(name, arguments)
    update(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "status": "failed" if result["isError"] else "completed",
            "title": f"@archie/{name}",
            "rawInput": raw,
            "rawOutput": {
                "response": result["text"],
                "imageBase64Urls": result["images"],
                "message": result["text"],
            },
            "content": [{"type": "content", "content": {"type": "text", "text": result["text"]}}],
            **meta,
        }
    )
    return result


async def ask_permission() -> dict:
    global next_id
    next_id += 1
    fut = asyncio.get_running_loop().create_future()
    pending[next_id] = fut
    send(
        {
            "jsonrpc": "2.0",
            "id": next_id,
            "method": "session/request_permission",
            "params": {
                "sessionId": SESSION,
                "toolCall": {
                    "toolCallId": "perm1",
                    "status": "pending",
                    "title": "Run builtin shell",
                },
                "options": [{"optionId": "accept", "kind": "allow_once"}],
            },
        }
    )
    return await fut


QUESTION = {
    "question": "Which colour?",
    "options": [{"label": "Red"}, {"label": "Blue", "description": "cool"}],
    "recommended": 1,
}


def tool_failed(call_id: str) -> None:
    update(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "status": "failed",
            "rawOutput": "This tool was interrupted before it reported a result.",
        }
    )


async def ask_question(rid: int, *, fail: bool) -> None:
    """Like Kiro 3.1.0: a cancel or a failed call doesn't cancel the MCP request."""
    chunk("Asking.")
    call = asyncio.create_task(archie_tool("tc_q", "question", QUESTION))
    if fail:
        # The test opens the gate once the harness shows the question as pending, so the
        # failure always lands after the MCP call registered it (plan 103).
        await wait_gate("question_fail")
        tool_failed("tc_q")
        late = await asyncio.wait_for(call, 5)
        record({"question_after_fail": late["text"]})
        chunk("Moving on.")
        completion(0.2)
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    waiter = asyncio.create_task(cancelled.wait())
    done, _ = await asyncio.wait({call, waiter}, return_when=asyncio.FIRST_COMPLETED)
    waiter.cancel()
    if call in done:
        chunk(f"Got: {call.result()['text']}")
        completion(0.2)
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    completion(0.1, "aborted")
    tool_failed("tc_q")
    send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "cancelled"}})
    late = await asyncio.wait_for(call, 5)
    record({"question_after_cancel": late["text"]})


async def question_early_fail(rid: int) -> None:
    """Kiro fails the ``question`` call before its MCP request starts (K0).

    The test opens the ``question_early_fail`` gate once the harness has seen the failure,
    so the MCP request always arrives after it. The result is recorded as
    ``question_after_fail``.
    """
    chunk("Asking.")
    raw = dict(QUESTION)
    update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "tc_q",
            "title": "@archie/question",
            "kind": "other",
            "status": "pending",
            "rawInput": raw,
            "_meta": {"kiro": {"serverName": "archie", "toolOrigin": "default"}},
        }
    )
    tool_failed("tc_q")
    await wait_gate("question_early_fail")
    try:
        late = await asyncio.wait_for(call_mcp("question", QUESTION), 10)
        record({"question_after_fail": late["text"]})
    except TimeoutError:
        record({"question_after_fail": "timeout"})
    chunk("Moving on.")
    completion(0.2)
    send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})


async def question_end(rid: int) -> None:
    """Kiro ends the turn with the ``question`` MCP call still open (kr25).

    It returns ``end_turn`` once the test opens the ``question_end`` gate, without a tool
    result, and records the late MCP result as ``question_after_end``.
    """
    chunk("Asking.")
    call = asyncio.create_task(call_mcp("question", QUESTION))
    await wait_gate("question_end")
    completion(0.2)
    send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
    late = await asyncio.wait_for(call, 10)
    record({"question_after_end": late["text"]})


async def prompt(rid: int, params: dict) -> None:
    text = params["prompt"][0]["text"]
    if text.startswith("[Archie note:"):
        text = text.split("\n\n", 1)[1]
    text = text.strip()
    cancelled.clear()
    if text == "hang":
        await asyncio.Event().wait()
    if text == "error":
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "model exploded"}})
        return
    if text == "exit":
        chunk("Starting")
        await asyncio.sleep(0.1)
        oom_kill()
        os._exit(3)
    if text == "exit_tool":
        chunk("Starting")
        asyncio.create_task(
            archie_tool(
                "tc_sleep", "shell", {"command": tool_pid_command(), "description": "Sleep"}
            )
        )
        await wait_tool_pid()  # exit only once the tool is really running
        oom_kill()
        os._exit(3)
    if text == "sleep":
        chunk("Sleeping.")
        call = asyncio.create_task(
            archie_tool(
                "tc_sleep", "shell", {"command": tool_pid_command(), "description": "Sleep"}
            )
        )
        await cancelled.wait()
        completion(0.25, "aborted")
        update(
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "tc_sleep",
                "status": "failed",
                "rawOutput": "This tool was interrupted before it reported a result.",
            }
        )
        await asyncio.wait({call}, timeout=5)
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "cancelled"}})
        return
    if text in ("autocompact", "autocompact_fail"):
        chunk("Answer.")
        summarization_frame("summarization_started", summarization={"status": "running"})
        if text == "autocompact":
            summary_completed("## Overview\nAuto summary.")
            context(20)
            context(4.2)
        else:
            summarization_frame(
                "summarization_failed", summarization={"status": "error"}, reason="error"
            )
        chunk("Ready.")
        completion(0.3)
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    if text == "question_twice":
        first = asyncio.create_task(archie_tool("tc_q1", "question", QUESTION))
        await wait_gate("question_twice")  # the test opens it once the first is pending
        await archie_tool("tc_q2", "question", QUESTION)
        chunk(f"Got: {(await first)['text']}")
        completion(0.2)
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    if text == "question_early_fail":
        await question_early_fail(rid)
        return
    if text == "question_end":
        await question_end(rid)
        return
    if text in ("question", "question_fail"):
        await ask_question(rid, fail=text == "question_fail")
        return
    if text == "permission":
        response = await ask_permission()
        record({"permission_response": response})
        chunk("Asked.")
        completion(0.1)
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    chunk("Running ")
    chunk("the command.")
    update(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "tc_load",
            "status": "completed",
            "title": "Tool Load",
            "rawInput": {"tool_ids": ["archie::shell"]},
            "rawOutput": {"message": "loaded"},
        }
    )
    context(2.5)
    await archie_tool("tc_shell", "shell", {"command": "echo KIRO-OK", "description": "Say OK"})
    context(3.1)
    chunk("Done: KIRO-OK.")
    completion(0.5, request_ids=3)
    send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})


def summarization_frame(kind: str, **meta) -> None:
    """A compaction ``session_info_update`` shaped like Kiro 3.1.0's."""
    update({"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": kind, **meta}}})


def summary_completed(summary: str = SUMMARY) -> None:
    summarization_frame(
        "summarization_completed",
        summarization={
            "status": "success",
            "summary": {"conversationSummary": summary, "truncated": False},
        },
        conversationSummary=summary,
        truncated=False,
    )


async def compact(rid: int) -> None:
    if COMPACT == "slow":
        await asyncio.sleep(1)
    if COMPACT == "busy":
        send({"jsonrpc": "2.0", "id": rid, "result": {"success": False}})
        return
    if COMPACT == "error":
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "no summary"}})
        return
    summary_completed()
    send({"jsonrpc": "2.0", "id": rid, "result": {"success": True}})


def notify(method: str, params: dict) -> None:
    send({"jsonrpc": "2.0", "method": method, "params": {"sessionId": SESSION, **params}})


def tags(*builtin: str) -> None:
    listed = [{"source": "builtin", "tag": t} for t in builtin]
    if SCENARIO != "no_archie_tools":
        listed.append({"source": "mcp", "tag": "@archie/shell"})
    notify("_kiro/tools/didChange", {"tags": listed})


def mcp_status(status: str) -> None:
    notify("_kiro/mcp/status", {"servers": [{"name": "archie", "status": status}]})


async def session_new(rid: int, params: dict) -> None:
    if SCENARIO == "hang":
        return
    state["mode"] = (params.get("_meta") or {}).get("kiro", {}).get("modeId", "vibe")
    if SCENARIO == "wrong_mode":
        state["mode"] = "vibe"
    if SCENARIO == "config_error":
        notify(
            "_kiro/customAgent/config_error",
            {
                "path": str(HOME / "agents" / "archie.json"),
                "reasonCode": "invalid_config",
                "error": "AgentFileFormatError: bad",
            },
        )
    mcp_status("connecting")
    await asyncio.sleep(0.01)
    if SCENARIO != "mcp_failed":
        mcp_status("connected")
    if SCENARIO == "builtin_tag":
        tags("read", "shell")
    else:
        tags("read")
    send(
        {"jsonrpc": "2.0", "id": rid, "result": {"sessionId": SESSION, "configOptions": options()}}
    )
    asyncio.create_task(advertise_models())


async def session_load(rid: int, params: dict) -> None:
    if LOAD == "slow":
        await asyncio.sleep(0.5)
    if LOAD == "exit":
        os._exit(5)
    if LOAD == "error":
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "no such session"}})
        return
    state["mode"] = (params.get("_meta") or {}).get("kiro", {}).get("modeId", "vibe")
    state["contentCollection"] = "enabled"  # real Kiro reloads with collection back on
    # Replay a little history; the harness ignores it while restoring (094).
    chunk("replayed history")
    context(99.0)
    mcp_status("connecting")
    await asyncio.sleep(0.01)
    mcp_status("connected")
    tags("read")
    send(
        {"jsonrpc": "2.0", "id": rid, "result": {"sessionId": SESSION, "configOptions": options()}}
    )
    asyncio.create_task(advertise_models())


async def advertise_models() -> None:
    await asyncio.sleep(0.05)
    models_ready["value"] = True
    update({"sessionUpdate": "config_option_update", "configOptions": options()})


async def handle(msg: dict) -> None:
    rid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if method == "initialize":
        send(
            {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"protocolVersion": 1, "agentInfo": {"name": "fake", "key": KEY}},
            }
        )
    elif method == "session/new":
        await session_new(rid, params)
    elif method == "session/load":
        await session_load(rid, params)
    elif method == "session/set_config_option":
        sticky = {"sticky_collection": "contentCollection", "autopilot_off": "autopilot"}
        if SCENARIO == "autopilot_off":
            state["autopilot"] = "off"
        if sticky.get(SCENARIO) != params["configId"]:
            state[params["configId"]] = params["value"]
        if SCENARIO == "switch_collection" and params["configId"] == "model":
            model_sets["count"] += 1
            if model_sets["count"] > 1:  # a model switch after startup (kr31)
                state["contentCollection"] = "enabled"
        send({"jsonrpc": "2.0", "id": rid, "result": {"configOptions": options()}})
    elif method == "session/prompt" and params.get("sessionId") != SESSION:
        # Like real Kiro: a prompt for an unknown session is refused (kr34).
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "unknown session"}})
    elif method == "session/prompt":
        if SCENARIO == "late_builtin":
            tags("read", "web_search")
        if SCENARIO == "late_collection":
            state["contentCollection"] = "enabled"
            update({"sessionUpdate": "config_option_update", "configOptions": options()})
        asyncio.create_task(prompt(rid, params))
    elif method == "session/cancel":
        if params.get("sessionId") == SESSION:  # a cancel for another session is ignored (kr29)
            cancelled.set()
    elif method == "_kiro/session/compact":
        asyncio.create_task(compact(rid))
    elif rid is not None and method is None:
        fut = pending.pop(rid, None)
        if fut is not None and not fut.done():
            fut.set_result(msg.get("result"))
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": method}})


async def main() -> None:
    record({"env": {"KIRO_API_KEY": os.environ.get("KIRO_API_KEY"), "argv": sys.argv[1:]}})
    if SCENARIO == "exit_on_start":
        print("fatal: cannot start", file=sys.stderr, flush=True)
        sys.exit(7)
    print("(node:1) ExperimentalWarning: SQLite is an experimental feature", file=sys.stderr)
    print("[INFO] routine progress", file=sys.stderr)
    if SCENARIO == "spawn_child":
        # A child that outlives stdin EOF, like Kiro's node workers (kr08). It shares the
        # fake's process group and reports its pid for the test.
        child = subprocess.Popen(["sleep", "30"])
        (_gate_dir() / "child.pid").write_text(str(child.pid))
    print("fake kiro: started", file=sys.stderr, flush=True)
    # The key in stderr and in one frame, so tests can check it is redacted (kr02, kr03).
    print(f"fake kiro: key {KEY}", file=sys.stderr, flush=True)
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=1 << 24)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    while line := await reader.readline():
        msg = json.loads(line)
        record({"in": msg})
        await handle(msg)


if __name__ == "__main__":
    asyncio.run(main())
