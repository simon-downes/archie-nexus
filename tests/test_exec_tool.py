"""Tests for exec/tool.py — host-side handler + registered exec tool.

Tests use sys.executable as the Python interpreter and tmp_path as run_root.
"""

import asyncio
import inspect
import signal
import sys

import pytest
from archie_agent.exec.envelope import Envelope, ErrorInfo
from archie_agent.exec.tool import (
    DESCRIPTION_INPUT,
    _build_exec_description,
    create_registry,
    format_result,
    run_exec,
    with_description,
)


@pytest.fixture
def run_root(tmp_path):
    return tmp_path / "runs"


async def test_run_exec_simple(run_root):
    envelope = await run_exec(
        "async def main():\n    return 21 * 2\n",
        run_root=run_root,
        python=sys.executable,
    )
    assert envelope.ok is True
    assert envelope.return_value == 42


async def test_run_exec_with_print(run_root):
    envelope = await run_exec(
        'async def main():\n    print("hello")\n    return "done"\n',
        run_root=run_root,
        python=sys.executable,
    )
    assert envelope.ok is True
    assert "hello" in envelope.stdout
    assert envelope.return_value == "done"


async def test_run_exec_error(run_root):
    envelope = await run_exec(
        'async def main():\n    raise ValueError("oops")\n',
        run_root=run_root,
        python=sys.executable,
    )
    assert envelope.ok is False
    assert envelope.error.type == "ValueError"
    assert "oops" in envelope.error.message


async def test_run_exec_contract_error(run_root):
    envelope = await run_exec(
        "x = 1\n",
        run_root=run_root,
        python=sys.executable,
    )
    assert envelope.ok is False
    assert envelope.error.type == "ContractError"


async def test_run_exec_cwd_is_workspace_when_present(run_root):
    """Model code runs from the workspace root so plain open() matches helpers."""
    from pathlib import Path

    envelope = await run_exec(
        "import os\nasync def main():\n    return os.getcwd()\n",
        run_root=run_root,
        python=sys.executable,
    )
    assert envelope.ok is True
    if Path("/workspace").is_dir():
        assert envelope.return_value == "/workspace"


async def test_run_exec_bad_python(run_root):
    """OSError on bad python path → RunnerCrash envelope."""
    envelope = await run_exec(
        "async def main(): return 1\n",
        run_root=run_root,
        python="/nonexistent/python",
    )
    assert envelope.ok is False
    assert envelope.error.type == "RunnerCrash"
    assert "spawn" in envelope.error.message.lower() or "Failed" in envelope.error.message


async def test_run_exec_on_start_callback(run_root):
    """on_start callback receives the subprocess Process."""
    captured = []

    def on_start(proc):
        captured.append(proc)

    await run_exec(
        "async def main(): return 1\n",
        run_root=run_root,
        python=sys.executable,
        on_start=on_start,
    )
    assert len(captured) == 1
    assert captured[0].returncode == 0


async def test_run_exec_removes_the_run_directory(run_root):
    envelope = await run_exec(
        "async def main():\n    return 1\n", run_root=run_root, python=sys.executable
    )
    assert envelope.ok is True
    assert list(run_root.iterdir()) == []


async def test_cancelled_run_exec_kills_the_runner(run_root):
    """Cancelling exec (an interrupt) SIGKILLs the runner instead of leaving it running."""
    started = asyncio.Event()
    procs = []

    def on_start(proc):
        procs.append(proc)
        started.set()

    running = asyncio.create_task(
        run_exec(
            "async def main():\n    await asyncio.sleep(60)\n",
            run_root=run_root,
            python=sys.executable,
            on_start=on_start,
        )
    )
    try:
        await asyncio.wait_for(started.wait(), 10)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, 10)
        assert procs[0].returncode == -signal.SIGKILL
    finally:
        # Don't leak the runner if the kill under test is missing.
        for proc in procs:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()


# --- format_result ---


def test_format_result_ok():
    env = Envelope(
        ok=True,
        return_value={"answer": 42},
        stdout="some output\n",
    )
    result = format_result(env)
    assert '{"answer": 42}' in result
    assert "some output" in result
    assert "duration:" not in result


def test_format_result_error():
    env = Envelope(
        ok=False,
        error=ErrorInfo(type="ValueError", message="bad", traceback="tb here"),
    )
    result = format_result(env)
    assert "ValueError" in result
    assert "bad" in result
    assert "tb here" in result


def test_format_result_includes_stderr():
    env = Envelope(ok=True, return_value="done", stdout="out\n", stderr="warn\n")
    assert format_result(env) == "done\n\nstdout:\nout\n\n\nstderr:\nwarn\n"


def test_format_result_error_includes_stderr():
    env = Envelope(ok=False, error=ErrorInfo(type="ValueError", message="bad"), stderr="why")
    assert format_result(env) == "error: ValueError: bad\n\nstderr:\nwhy"


def test_format_result_truncation():
    env = Envelope(
        ok=True,
        return_value="x" * 40000,
    )
    result = format_result(env)
    assert result.startswith("x" * 32_000 + "\n[…truncated: showed 32,000 of 40,000 characters.")
    assert "x" * 32_001 not in result


def test_format_result_under_cap_is_untouched():
    env = Envelope(ok=True, return_value="x" * 32_000)
    assert format_result(env) == "x" * 32_000


def test_format_result_string_is_plain_text():
    env = Envelope(ok=True, return_value='line "one"\nline two')
    result = format_result(env)
    assert result == 'line "one"\nline two'
    assert "\\n" not in result


def test_format_result_non_string_stays_json():
    env = Envelope(ok=True, return_value=["a\nb"])
    assert format_result(env) == 'return: ["a\\nb"]'


# --- description auto-gen ---


def test_build_exec_description_contains_tools():
    desc = _build_exec_description()
    assert "read" in desc
    assert "write" in desc
    assert "edit" in desc
    assert "grep" in desc
    assert "glob" in desc
    assert "shell" in desc
    assert "async def main()" in desc


def test_build_exec_description_scopes_exec_to_reduction():
    desc = _build_exec_description()
    assert "Not for single tool calls" in desc
    assert "workspace root" in desc


# --- create_registry ---


def test_create_registry():
    reg = create_registry()
    spec = reg.get("exec")
    assert spec is not None
    assert spec.name == "exec"
    assert "source" in spec.schema["properties"]
    config = reg.to_tool_config()
    # exec + 10 native tools = 11 total
    assert len(config) == 11
    names = {c["name"] for c in config}
    assert "exec" in names
    assert "read" in names
    assert "grep" in names
    assert "glob" in names
    assert "edit" in names
    assert "write" in names
    assert "shell" in names
    assert "web_fetch" in names
    assert "web_search" in names
    assert "code" in names


def test_create_registry_native_schemas_valid():
    """Each native tool has a well-formed JSON schema."""
    reg = create_registry()
    config = reg.to_tool_config()
    for tool_cfg in config:
        schema = tool_cfg["input_schema"]
        assert schema["type"] == "object"
        assert "properties" in schema
        # Required fields are a subset of properties
        if "required" in schema:
            for req in schema["required"]:
                assert req in schema["properties"]


def test_create_registry_no_name_collision():
    """Native tools don't collide with reserved names (exec, skill)."""
    reg = create_registry()
    # skill isn't registered by create_registry (harness does it separately)
    # but exec should exist and not be overwritten
    spec = reg.get("exec")
    assert spec.schema["properties"].get("source") is not None


# --- description input (086) ---


@pytest.mark.parametrize("name", ["shell", "exec"])
def test_shell_and_exec_schemas_require_a_description_first(name):
    schema = create_registry().get(name).schema
    assert next(iter(schema["properties"])) == "description"
    assert schema["properties"]["description"] == DESCRIPTION_INPUT
    assert DESCRIPTION_INPUT["type"] == "string"
    assert "not the command or code itself" in DESCRIPTION_INPUT["description"]
    assert "description" in schema["required"]
    assert {"shell": "command", "exec": "source"}[name] in schema["required"]


def test_other_tools_have_no_description_input():
    for spec in create_registry().to_tool_config():
        if spec["name"] not in ("shell", "exec"):
            assert "description" not in spec["input_schema"]["properties"], spec["name"]


def test_exec_namespace_shell_takes_no_description():
    from archie_agent.exec.tools import get_all_tools

    assert "description" not in inspect.signature(get_all_tools()["shell"]).parameters
    shell_line = next(
        line for line in _build_exec_description().splitlines() if line.startswith("  shell(")
    )
    assert "description" not in shell_line


async def test_native_shell_ignores_the_description():
    handler = create_registry().get("shell").handler
    assert await handler(command="echo hi", description="Say hi") == "[exit: 0]\nhi"


async def test_exec_handler_ignores_the_description(run_root):
    handler = create_registry().get("exec").handler
    result = await handler(
        source="async def main():\n    return 'ok'\n",
        description="Return ok",
        run_root=run_root,
        python=sys.executable,
    )
    assert result == "ok"


def test_with_description_keeps_the_schema_and_does_not_mutate_it():
    schema = {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}
    described = with_description(schema)
    assert list(described["properties"]) == ["description", "q"]
    assert described["required"] == ["description", "q"]
    assert schema == {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}
    assert with_description(described)["required"] == ["description", "q"]


# --- error_envelope ---


def test_error_envelope():
    env = Envelope.error_envelope("RunnerCrash", "something went wrong")
    assert env.ok is False
    assert env.error.type == "RunnerCrash"
    assert "something went wrong" in env.error.message
