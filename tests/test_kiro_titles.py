"""Tests for Kiro session titles: ``title_model: kiro`` in a one-shot container (plan 099).

The container is never started: ``kiro_titles._run_docker`` is replaced by a fake that
records its arguments and replays streams captured from kiro-cli 3.1.0.
"""

import asyncio
import json
import logging
import re
import subprocess
from pathlib import Path

import pytest
from archie_orchestrator import kiro_titles, titles
from archie_orchestrator.credential_store import CredentialsLocked
from archie_orchestrator.crypto import DecryptError
from archie_orchestrator.kiro_titles import (
    HOST_TIMEOUT,
    SCRIPT,
    parse_stream,
    title_agent_config,
)
from archie_orchestrator.titles import SYSTEM_PROMPT, TitleInput, Titler, render_input
from archie_shared.schemas import (
    AgentConfig,
    KiroConfig,
    KiroCreditsConfig,
    KiroSubagentTiers,
    NexusConfig,
    OrchestratorConfig,
    SubagentsConfig,
)

from tests.credential_fakes import credential_store, seed_credential

FIXTURES = Path(__file__).parent / "fixtures" / "kiro"
OK_STREAM = (FIXTURES / "title_ok.jsonl").read_text()
ERROR_STREAM = (FIXTURES / "title_run_error.jsonl").read_text()
SID = "proj-01kx77jkz8"
KEY = "kiro-title-secret-0123456789"
REQUEST = "add a secret workspaces endpoint"
UNTITLED = TitleInput("proj", None, REQUEST)
TITLED = TitleInput("proj", "Workspaces API", REQUEST)
OK_CREDITS = 0.02679405711442786  # the turn_completion usage in title_ok.jsonl


def _config(
    light: str = "gpt-5.6-luna", model: str | None = "kiro", rate: float = 0.02
) -> NexusConfig:
    return NexusConfig(
        agent=AgentConfig(subagents=SubagentsConfig(kiro=KiroSubagentTiers(light=light))),
        orchestrator=OrchestratorConfig(title_model=model),
        kiro=KiroConfig(credits=KiroCreditsConfig(rate_usd=rate)),
    )


def _record(kind: str, data: dict) -> str:
    return json.dumps({"type": kind, "data": data})


def _update(update: dict) -> str:
    return _record("sessionUpdate", {"sessionId": "sess_fixture", "update": update})


def _chunk(text: str) -> str:
    return _update(
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    )


def _completion(usage: float) -> str:
    summary = {"unit": "credit", "unitPlural": "credits", "usage": usage}
    meta = {"kind": "turn_completion", "status": "success", "promptTurnSummaries": [summary]}
    return _update({"sessionUpdate": "session_info_update", "_meta": {"kiro": meta}})


def _stream(reply: str, usage: float = 0.0123) -> str:
    """A stream shaped like ``title_ok.jsonl`` with ``reply`` and ``usage``."""
    finished = {"sessionId": "sess_fixture", "status": "success", "finalText": reply}
    lines = [_record("runStarted", {"payloadSchema": "acp"}), _chunk(reply)]
    lines += [_completion(usage), _record("runFinished", finished)]
    return "\n".join(lines) + "\n"


class FakeDocker:
    """Stands in for ``kiro_titles._run_docker``; records each call."""

    def __init__(self, stdout: str = OK_STREAM, stderr: str = "", code: int = 0, exc=None):
        self.stdout, self.stderr, self.code, self.exc = stdout, stderr, code, exc
        self.calls: list[dict] = []

    def __call__(self, argv, env, stdin, timeout):
        self.calls.append({"argv": argv, "env": env, "stdin": stdin, "timeout": timeout})
        if self.exc is not None:
            raise self.exc
        return subprocess.CompletedProcess(argv, self.code, self.stdout, self.stderr)


@pytest.fixture(autouse=True)
def _migrated_home():
    """Migrate ``archie.db`` first, as ``archie serve`` does, so the ``kiro`` row lookup
    (plan 104 D12) logs no migrations into a test's captured records."""
    credential_store().get("kiro")


@pytest.fixture
def docker(monkeypatch):
    fake = FakeDocker()
    monkeypatch.setattr(kiro_titles, "_run_docker", fake)
    monkeypatch.setenv("KIRO_API_KEY", KEY)
    return fake


@pytest.fixture
def removed(monkeypatch):
    names: list[str] = []
    monkeypatch.setattr(kiro_titles, "_remove", names.append)
    return names


# ---------------------------------------------------------------------------
# parse_stream on captured streams
# ---------------------------------------------------------------------------


def test_parse_the_captured_success_stream():
    result = parse_stream(OK_STREAM)
    assert result.text == "Kiro session title generation"
    assert result.credits == pytest.approx(OK_CREDITS)  # session_usage is not added again
    assert result.run_error is None


def test_parse_the_captured_run_error_stream():
    result = parse_stream(ERROR_STREAM)
    assert result.run_error.startswith(
        "Agent 'archie-title' is configured to use model 'no-such-model', which is not available"
    )
    assert (result.text, result.credits) == ("", 0.0)


def test_parse_sums_credits_over_turn_completions():
    stream = "\n".join([_chunk("Title"), _completion(0.1), _completion(0.2)])
    assert parse_stream(stream).credits == pytest.approx(0.3)


def test_parse_prefers_the_final_text_over_chunks():
    finished = {"sessionId": "sess_fixture", "status": "success", "finalText": "Final"}
    stream = "\n".join([_chunk("draft"), _record("runFinished", finished)])
    assert parse_stream(stream).text == "Final"


def test_parse_joins_chunks_without_a_final_text_and_skips_junk():
    stream = "\n".join(["not json", "[1, 2]", _chunk("Work"), _chunk("spaces API")])
    assert parse_stream(stream).text == "Workspaces API"


# ---------------------------------------------------------------------------
# Titler.generate with title_model: kiro
# ---------------------------------------------------------------------------


@pytest.mark.title_calls
def test_kiro_titles_on_the_light_tier_model(docker, caplog):
    """R1, R7: the light tier's model, credits priced at kiro.credits rates."""
    docker.stdout = _stream("“Kiro light titles”", usage=0.0123)
    caplog.set_level(logging.INFO, logger="archie_orchestrator.titles")

    result = Titler(lambda: _config(light="claude-haiku-5.5")).generate(SID, UNTITLED)

    assert (result.title, result.error) == ("Kiro light titles", None)
    assert result.model_key == "kiro/claude-haiku-5.5"
    assert result.credits == pytest.approx(0.0123)
    assert result.cost == pytest.approx(0.000246)
    [call] = docker.calls
    assert json.loads(call["env"]["ARCHIE_TITLE_AGENT"])["model"] == "claude-haiku-5.5"
    [entry] = caplog.records
    assert entry.levelno == logging.INFO
    assert entry.getMessage() == (
        f"Session title {SID}: model=kiro/claude-haiku-5.5 tokens_in=0 tokens_out=0 "
        "cost_usd=0.000246 credits=0.0123 result=ok"
    )


@pytest.mark.title_calls
def test_the_captured_stream_titles_the_session(docker):
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert (result.title, result.model_key) == (
        "Kiro session title generation",
        "kiro/gpt-5.6-luna",
    )
    assert result.credits == pytest.approx(OK_CREDITS)


@pytest.mark.title_calls
def test_each_call_reads_the_current_light_tier(docker):
    configs = iter([_config(light="gpt-5.6-luna"), _config(light="claude-haiku-5.5")])
    titler = Titler(lambda: next(configs))
    titler.generate(SID, UNTITLED)
    titler.generate(SID, UNTITLED)
    models = [json.loads(c["env"]["ARCHIE_TITLE_AGENT"])["model"] for c in docker.calls]
    assert models == ["gpt-5.6-luna", "claude-haiku-5.5"]


@pytest.mark.title_calls
def test_the_container_is_one_shot_with_no_mounts(docker):
    """R2: --rm, -i, --pull never, an archie_title_ name, no mounts, the session image."""
    Titler(lambda: _config()).generate(SID, UNTITLED)
    [call] = docker.calls
    argv = call["argv"]
    assert argv[:2] == ["docker", "run"]
    assert "--rm" in argv and "-i" in argv
    assert argv[argv.index("--pull") + 1] == "never"
    assert re.fullmatch(r"archie_title_[0-9a-f]{12}", argv[argv.index("--name") + 1])
    assert not {"-v", "--volume", "--mount"} & set(argv)
    assert argv[-4:] == ["archie:latest", "sh", "-c", SCRIPT]
    assert call["timeout"] == HOST_TIMEOUT


@pytest.mark.title_calls
def test_the_agent_is_tool_less_and_the_conversation_goes_on_stdin(docker):
    """R4: the D3 agent with the title prompt; render_input on stdin."""
    Titler(lambda: _config()).generate(SID, UNTITLED)
    [call] = docker.calls
    agent = json.loads(call["env"]["ARCHIE_TITLE_AGENT"])
    assert agent == {
        "name": "archie-title",
        "description": "Archie session titles",
        "prompt": SYSTEM_PROMPT,
        "model": "gpt-5.6-luna",
        "tools": [],
        "resources": [],
        "includeMcpJson": False,
        "includePowers": False,
    }
    assert agent == title_agent_config("gpt-5.6-luna", SYSTEM_PROMPT)
    assert call["stdin"] == render_input(UNTITLED)


def test_the_script_writes_the_agent_and_runs_kiro_headless():
    assert '"$ARCHIE_TITLE_AGENT" > "$HOME/.kiro/agents/archie-title.json"' in SCRIPT
    assert '"telemetry.enabled": false' in SCRIPT
    assert (
        "exec timeout 20 kiro-cli chat --v3 --no-interactive --agent archie-title "
        "--trust-tools= --output-format stream-json"
    ) in SCRIPT


@pytest.mark.title_calls
def test_the_key_and_conversation_stay_out_of_argv_logs_and_errors(docker, caplog):
    """R3: even when Kiro echoes the key in stderr and in a runError message."""
    error = _record("runError", {"stage": "prompt", "message": f"bad key {KEY}"})
    docker.stdout, docker.stderr, docker.code = error + "\n", f"auth {KEY} failed\n", 1
    caplog.set_level(logging.DEBUG)

    result = Titler(lambda: _config()).generate(SID, UNTITLED)

    [call] = docker.calls
    assert call["env"]["KIRO_API_KEY"] == KEY  # only in the docker CLI's environment
    argv = " ".join(call["argv"])
    assert KEY not in argv and REQUEST not in argv
    assert KEY not in result.error and "[redacted]" in result.error
    assert KEY not in caplog.text and REQUEST not in caplog.text


@pytest.mark.title_calls
def test_a_non_zero_exit_redacts_stderr(docker):
    docker.stdout, docker.stderr, docker.code = "", f"line one\nkey {KEY} rejected\n", 2
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert result.error == "KiroTitleError: kiro-cli exited 2: key [redacted] rejected"


@pytest.mark.title_calls
def test_keep_keeps_a_current_title(docker):
    """R5: the shared reply handling."""
    docker.stdout = _stream("KEEP")
    result = Titler(lambda: _config()).generate(SID, TITLED)
    assert (result.title, result.keep, result.error) == (None, True, None)


@pytest.mark.title_calls
@pytest.mark.parametrize(
    ("reply", "title_input"),
    [("KEEP", UNTITLED), ("I'm sorry, I can't do that", UNTITLED), ("", TITLED)],
)
def test_bad_replies_are_rejected_and_still_cost(docker, caplog, reply, title_input):
    docker.stdout = _stream(reply, usage=0.01)
    result = Titler(lambda: _config()).generate(SID, title_input)
    assert (result.title, result.keep, result.error) == (None, False, "rejected reply")
    assert result.credits == pytest.approx(0.01)
    [entry] = caplog.records
    assert entry.levelno == logging.WARNING
    assert "credits=0.0100 result=error=rejected reply" in entry.getMessage()


# ---------------------------------------------------------------------------
# Failures (R6, R7)
# ---------------------------------------------------------------------------


@pytest.mark.title_calls
def test_no_key_fails_before_docker_runs(docker, monkeypatch, caplog):
    monkeypatch.delenv("KIRO_API_KEY")
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert result.error == "KiroTitleError: No Kiro API key: run `archie auth login kiro`"
    assert result.model_key == "kiro/gpt-5.6-luna" and result.credits == 0.0
    assert docker.calls == []
    [entry] = caplog.records
    assert entry.levelno == logging.WARNING
    assert entry.getMessage().endswith(
        "cost_usd=0.000000 credits=0.0000 result=error=KiroTitleError: No Kiro API key: "
        "run `archie auth login kiro`"
    )


@pytest.mark.title_calls
def test_the_homes_stored_key_wins_over_the_environment(docker):
    """Plan 104 D12: the home's ``kiro`` key."""
    seed_credential("kiro", {"api_key": "home-key"})
    Titler(lambda: _config()).generate(SID, UNTITLED)
    assert [call["env"]["KIRO_API_KEY"] for call in docker.calls] == ["home-key"]


@pytest.mark.title_calls
@pytest.mark.parametrize("owner_id", ["root", "alice", None], ids=["admin", "member", "unowned"])
async def test_every_session_is_titled_with_the_homes_kiro_key(docker, session_logs, owner_id):
    """Plan 104 D12, D18: an admin's, a member's and an unowned session all use the
    stored ``kiro`` key, through the tracker as in ``archie serve``."""
    from tests.session_fakes import make_tracker, record, user_frame

    seed_credential("kiro", {"api_key": "home-key"})
    session_logs.write(
        SID, [session_logs.user(REQUEST, turn=1), session_logs.assistant("Done.", turn=1)]
    )
    tracker = make_tracker(records=[record(SID)], titler=Titler(lambda: _config()))
    with tracker.store._conn() as conn:
        conn.execute("UPDATE sessions SET owner_id = ?", (owner_id,))

    await tracker._on_frame(SID, user_frame(turn=1))
    while tracker._title_tasks:
        await asyncio.sleep(0.01)

    assert [call["env"]["KIRO_API_KEY"] for call in docker.calls] == ["home-key"]
    assert tracker.live(SID).name == "Kiro session title generation"
    await tracker.close()


@pytest.mark.title_calls
def test_an_unreadable_stored_key_falls_back_to_the_environment(docker, caplog):
    seed_credential("kiro", {"api_key": "k", "stale_field": "x"})
    caplog.set_level(logging.WARNING, logger="archie_orchestrator.titles")
    Titler(lambda: _config()).generate(SID, UNTITLED)
    assert docker.calls[0]["env"]["KIRO_API_KEY"] == KEY
    assert "Cannot read the kiro credential" in caplog.text


class _FailingCredentials:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def typed(self, provider):
        raise self.exc


@pytest.mark.title_calls
@pytest.mark.parametrize(
    "exc", [CredentialsLocked(), DecryptError("bad tag")], ids=["locked", "undecryptable"]
)
def test_a_locked_or_undecryptable_key_falls_back_to_the_environment(docker, caplog, exc):
    caplog.set_level(logging.WARNING, logger="archie_orchestrator.titles")
    titler = Titler(lambda: _config(), credentials=_FailingCredentials(exc))
    result = titler.generate(SID, UNTITLED)
    assert result.error is None
    assert docker.calls[0]["env"]["KIRO_API_KEY"] == KEY
    assert "Cannot read the kiro credential" in caplog.text


@pytest.mark.title_calls
def test_a_missing_image(docker):
    docker.stdout, docker.code = "", 125
    docker.stderr = "docker: Error response from daemon: No such image: archie:latest\n"
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert "Image 'archie:latest' not found locally: run `archie build`" in result.error


@pytest.mark.title_calls
def test_docker_cannot_be_run(docker):
    docker.exc = FileNotFoundError(2, "No such file or directory", "docker")
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert result.error.startswith("KiroTitleError: Cannot run docker: ")


@pytest.mark.title_calls
@pytest.mark.parametrize("code", [125, 126, 127])
def test_docker_failures_are_not_blamed_on_kiro(docker, code):
    docker.stdout, docker.code = "", code
    docker.stderr = "docker: Cannot connect to the Docker daemon. Is it running?\n"
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert result.error == (
        f"KiroTitleError: docker run failed (exit {code}): "
        "docker: Cannot connect to the Docker daemon. Is it running?"
    )


@pytest.mark.title_calls
def test_a_run_error_fails_with_its_message(docker):
    docker.stdout, docker.code = ERROR_STREAM, 1
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert result.error.startswith(
        "KiroTitleError: Agent 'archie-title' is configured to use model 'no-such-model'"
    )
    assert len(result.error) <= titles.ERROR_MAX_CHARS


@pytest.mark.title_calls
def test_a_run_error_after_usage_still_logs_its_credits(docker, caplog):
    """R7: a synthetic stream (title_ok records, then a runError) keeps its credits."""
    error = _record("runError", {"stage": "prompt", "message": "model exploded"})
    docker.stdout, docker.code = OK_STREAM + error + "\n", 1
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert result.error == "KiroTitleError: model exploded"
    assert result.credits == pytest.approx(OK_CREDITS)
    [entry] = caplog.records
    assert entry.levelno == logging.WARNING
    assert "credits=0.0268 result=error=KiroTitleError: model exploded" in entry.getMessage()


@pytest.mark.title_calls
def test_kiro_timing_out_inside_the_container(docker, removed):
    docker.stdout, docker.code = "", 124
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert result.error == "KiroTitleError: Kiro title call timed out after 20 s"
    assert removed == []  # the container ended itself


@pytest.mark.title_calls
def test_the_host_backstop_removes_the_container(docker, removed):
    docker.exc = subprocess.TimeoutExpired("docker", HOST_TIMEOUT)
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert result.error == "KiroTitleError: Kiro title call timed out after 20 s"
    assert result.credits == 0.0
    name = docker.calls[0]["argv"][docker.calls[0]["argv"].index("--name") + 1]
    assert removed == [name]


@pytest.mark.title_calls
def test_the_host_backstop_keeps_credits_already_streamed(docker, removed):
    docker.exc = subprocess.TimeoutExpired("docker", HOST_TIMEOUT, output=OK_STREAM.encode())
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert result.error == "KiroTitleError: Kiro title call timed out after 20 s"
    assert result.credits == pytest.approx(OK_CREDITS)


def test_remove_force_removes_and_ignores_errors(monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs["timeout"]))
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(kiro_titles.subprocess, "run", run)
    kiro_titles._remove("archie_title_0123456789ab")  # no exception
    assert calls == [(["docker", "rm", "-f", "archie_title_0123456789ab"], 10.0)]


@pytest.mark.title_calls
def test_a_kiro_exit_after_streaming_is_not_a_docker_failure(docker):
    """126/127 from ``timeout`` after Kiro streamed output keeps its credits."""
    docker.stdout, docker.stderr, docker.code = _stream("Partial", usage=0.02), "", 127
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert result.error == "KiroTitleError: kiro-cli exited 127: (no stderr)"
    assert result.credits == pytest.approx(0.02)


@pytest.mark.title_calls
def test_a_reply_echoing_the_key_is_redacted(docker):
    docker.stdout = _stream(f"Key {KEY}")
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert result.title is not None and KEY not in result.title
    assert result.title.startswith("Key [redacted]")


@pytest.mark.title_calls
def test_an_empty_reply_is_rejected(docker):
    docker.stdout = _record("runFinished", {"status": "success", "finalText": ""}) + "\n"
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert result.error == "rejected reply"


# ---------------------------------------------------------------------------
# Catalogue models and the test guard (R8, R9)
# ---------------------------------------------------------------------------


def test_catalogue_log_lines_have_no_credits(monkeypatch, caplog):
    monkeypatch.setattr(titles, "_complete", lambda *a: titles.Completion(text="Workspaces API"))
    caplog.set_level(logging.INFO, logger="archie_orchestrator.titles")
    result = Titler(lambda: _config(model="bedrock-openai-gpt-5-6-luna")).generate(SID, UNTITLED)
    assert result.credits is None
    assert "credits=" not in caplog.records[0].getMessage()


def test_unmarked_tests_cannot_start_a_title_container(monkeypatch):
    monkeypatch.setenv("KIRO_API_KEY", KEY)
    result = Titler(lambda: _config()).generate(SID, UNTITLED)
    assert "title model calls are disabled in tests" in result.error


def test_kiro_enables_titles():
    assert Titler(lambda: _config()).enabled() is True
