"""Session titles from Kiro, run headless in a one-shot session-image container (plan 099).

``orchestrator.title_model: kiro`` sends title requests here instead of to a catalogue
model. ``kiro-cli`` exists only in the session image, so each call runs
``docker run --rm -i --pull never archie:latest`` with a script that writes a tool-less ``archie-title``
agent (the title system prompt, pinned to the ``light`` subagent tier's Kiro model) and runs
``kiro-cli chat --v3 --no-interactive --output-format stream-json``. The conversation
excerpt goes in on stdin and the Kiro key in the docker CLI's environment, so neither
reaches argv. Nothing is mounted, so the container leaves nothing behind.

The stream is JSON Lines of ``{"type", "data"}`` records (shape captured from kiro-cli
3.1.0 in ``tests/fixtures/kiro/title_*.jsonl``): ``sessionUpdate`` records carry ACP
``session/update`` payloads, a successful run ends with ``runFinished`` and its
``finalText``, and a failed one with ``runError`` and its ``message``.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import subprocess
from dataclasses import dataclass

from archie_orchestrator.docker import IMAGE_TAG

log = logging.getLogger(__name__)

KIRO_TITLE_MODEL = "kiro"
"""The ``orchestrator.title_model`` value that selects Kiro."""
TITLE_AGENT = "archie-title"
KIRO_TIMEOUT = 20
"""Seconds ``kiro-cli`` may run inside the container (``timeout`` exits 124 after).

A title took 6.2-7.3 s on ``gpt-5.6-luna`` and 8.9-10.6 s on ``claude-haiku-5.5`` (about
4.5 s of it Kiro starting up), measured with kiro-cli 3.1.0 outside docker.
"""
HOST_TIMEOUT = 30.0
"""Seconds the docker CLI may run in all: a backstop for a stuck daemon or container start."""
REMOVE_TIMEOUT = 10.0
AGENT_ENV = "ARCHIE_TITLE_AGENT"
KEY_ENV = "KIRO_API_KEY"
CONTAINER_PREFIX = "archie_title_"
"""Not ``archie-``: ``docker.list_sessions`` filters on that and would read the name as a
session (``archie-<workspace>-<10 crockford chars>``)."""
SETTINGS = {
    "telemetry.enabled": False,
    "chat.enableKnowledge": False,
    "chat.enableCodeIntelligence": False,
}
_NO_KEY = "No Kiro API key: run `archie auth login kiro`"
_TIMED_OUT = f"Kiro title call timed out after {KIRO_TIMEOUT} s"
_NO_IMAGE = f"Image '{IMAGE_TAG}' not found locally: run `archie build`"
_REDACTED = "[redacted]"

# Runs as the image's ``archie`` user. Values come only from the environment.
SCRIPT = f"""\
set -e
mkdir -p "$HOME/.kiro/agents" "$HOME/.kiro/settings"
printf '%s' "${AGENT_ENV}" > "$HOME/.kiro/agents/{TITLE_AGENT}.json"
printf '%s\\n' '{json.dumps(SETTINGS)}' > "$HOME/.kiro/settings/cli.json"
exec timeout {KIRO_TIMEOUT} kiro-cli chat --v3 --no-interactive --agent {TITLE_AGENT} \
--trust-tools= --output-format stream-json
"""


class KiroTitleError(RuntimeError):
    """A Kiro title call that failed; ``credits`` holds any credits it still reported."""

    def __init__(self, message: str, credits: float = 0.0) -> None:
        super().__init__(message)
        self.credits = credits


@dataclass(frozen=True)
class KiroCompletion:
    """Kiro's reply text and the credits the call used."""

    text: str
    credits: float = 0.0


@dataclass(frozen=True)
class StreamResult:
    """What a ``stream-json`` run reported.

    Attributes:
        text: ``runFinished.finalText``, else the root reply chunks joined in order.
        credits: Credits summed over the ``turn_completion`` records.
        run_error: ``runError.message`` when the run failed, else None.
    """

    text: str
    credits: float
    run_error: str | None


def title_agent_config(model_id: str, system: str) -> dict:
    """The ``archie-title`` agent: the title prompt, no tools, pinned to ``model_id``."""
    return {
        "name": TITLE_AGENT,
        "description": "Archie session titles",
        "prompt": system,
        "model": model_id,
        "tools": [],
        "resources": [],
        "includeMcpJson": False,
        "includePowers": False,
    }


def docker_command(name: str) -> list[str]:
    """The ``docker run`` argv for one title call; secrets are passed by name only."""
    return [
        "docker",
        "run",
        "--rm",
        "-i",
        "--pull",
        "never",
        "--name",
        name,
        "-e",
        KEY_ENV,
        "-e",
        AGENT_ENV,
        IMAGE_TAG,
        "sh",
        "-c",
        SCRIPT,
    ]


def _turn_credits(kiro: dict) -> float:
    total = 0.0
    for summary in kiro.get("promptTurnSummaries") or ():
        if isinstance(summary, dict) and summary.get("unit") == "credit":
            try:
                total += float(summary.get("usage") or 0)
            except (TypeError, ValueError):
                continue
    return total


def parse_stream(stdout: str) -> StreamResult:
    """Read a ``stream-json`` run; lines that aren't JSON objects are skipped."""
    chunks: list[str] = []
    final: str | None = None
    credits = 0.0
    run_error: str | None = None
    for line in stdout.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or not isinstance(record.get("data"), dict):
            continue
        data = record["data"]
        kind = record.get("type")
        if kind == "runFinished" and isinstance(data.get("finalText"), str):
            final = data["finalText"]
        elif kind == "runError":
            message = data.get("message")
            run_error = message if isinstance(message, str) and message else "Kiro run failed"
        elif kind == "sessionUpdate" and isinstance(data.get("update"), dict):
            update = data["update"]
            meta = (update.get("_meta") or {}).get("kiro") or {}
            if update.get("sessionUpdate") == "agent_message_chunk":
                content = update.get("content") or {}
                if content.get("type") == "text" and isinstance(content.get("text"), str):
                    chunks.append(content["text"])
            elif isinstance(meta, dict) and meta.get("kind") == "turn_completion":
                credits += _turn_credits(meta)
    text = final if final is not None else "".join(chunks)
    return StreamResult(text=text, credits=credits, run_error=run_error)


def _api_key() -> str | None:
    """The stored ``kiro.api_key``, else ``KIRO_API_KEY``; as the agent's ``resolve_api_key``."""
    from archie_shared.credentials import get_credential

    try:
        credential = get_credential("kiro")
    except (KeyError, ValueError) as exc:
        log.warning("Cannot read the kiro credential: %s", exc)
        credential = None
    key = getattr(credential, "api_key", None) if credential is not None else None
    return key or os.environ.get(KEY_ENV) or None


def _run_docker(
    argv: list[str], env: dict[str, str], stdin: str, timeout: float
) -> subprocess.CompletedProcess[str]:
    """Run the title container; the only place it is spawned (tests patch this)."""
    return subprocess.run(
        argv, input=stdin, capture_output=True, text=True, timeout=timeout, env=env, check=False
    )


def _remove(name: str) -> None:
    """Force-remove a title container that outlived the host timeout; errors are ignored."""
    try:
        subprocess.run(
            ["docker", "rm", "-f", name],
            capture_output=True,
            text=True,
            timeout=REMOVE_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("Cannot remove title container %s: %s", name, exc)


def _last_line(text: str) -> str:
    line = next((line.strip() for line in reversed(text.splitlines()) if line.strip()), "")
    return line or "(no stderr)"


def complete(model_id: str, system: str, user: str) -> KiroCompletion:
    """Ask Kiro for one reply on ``model_id``, with ``system`` as the agent prompt.

    The reply, like every error message, has the key replaced by ``[redacted]``.

    Raises:
        KiroTitleError: The call failed: no key, no image, docker or Kiro failed, or it
            timed out. The message never contains the key, and carries any credits used.
    """
    key = _api_key()
    if not key:
        raise KiroTitleError(_NO_KEY)

    def redact(text: str) -> str:
        return text.replace(key, _REDACTED)

    name = f"{CONTAINER_PREFIX}{secrets.token_hex(6)}"
    env = {
        **os.environ,
        KEY_ENV: key,
        AGENT_ENV: json.dumps(title_agent_config(model_id, system)),
    }
    try:
        proc = _run_docker(docker_command(name), env, user, HOST_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        _remove(name)
        partial = (
            exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout
        )
        raise KiroTitleError(_TIMED_OUT, parse_stream(partial or "").credits) from None
    except OSError as exc:
        raise KiroTitleError(redact(f"Cannot run docker: {exc}")) from None

    stream = parse_stream(proc.stdout or "")
    stderr = redact(_last_line(proc.stderr or ""))
    code = proc.returncode
    if stream.run_error is not None:
        raise KiroTitleError(redact(stream.run_error), stream.credits)
    if code == 124:
        raise KiroTitleError(_TIMED_OUT, stream.credits)
    if code == 125 and "No such image" in (proc.stderr or ""):
        raise KiroTitleError(_NO_IMAGE)
    if code in (125, 126, 127) and not (proc.stdout or "").strip():
        raise KiroTitleError(f"docker run failed (exit {code}): {stderr}")
    if code != 0:
        raise KiroTitleError(f"kiro-cli exited {code}: {stderr}", stream.credits)
    return KiroCompletion(text=redact(stream.text), credits=stream.credits)
