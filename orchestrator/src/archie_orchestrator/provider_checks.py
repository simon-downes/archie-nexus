"""Credential checks for the core model providers, run when Settings › Providers loads.

Each check makes one cheap authenticated call with the stored credential (plan 126 D13):

- ``bedrock``: STS ``GetCallerIdentity`` (boto3), in the configured ``global.region``;
- ``openai``: ``GET https://api.openai.com/v1/models``;
- ``kiro``: ``kiro-cli chat --list-models`` in a one-shot session-image container, as
  Kiro titles run (``kiro_titles.py``): ``kiro-cli`` exists only in the image, and listing
  models spends no credits.

Checks never run in the background: the page asks for each when it loads (D12). They
are single-flight per provider and credential: a request while one runs gets the same
result, so reloading the page can't start a second Kiro container for the same key. A failure reason is one plain
sentence built from status codes and exception types, never from a response body, so
it can't echo the credential.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import secrets
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final

import httpx
import msgspec
from archie_shared.schemas import NexusConfig

from archie_orchestrator.docker import IMAGE_TAG

log = logging.getLogger(__name__)

TIMEOUT: Final = 10.0
"""Seconds an STS or OpenAI call may take."""
KIRO_TIMEOUT: Final = 30.0
"""Seconds the Kiro check's container may run, start-up included (about 4.5 s)."""
REMOVE_TIMEOUT: Final = 10.0
OPENAI_MODELS_URL: Final = "https://api.openai.com/v1/models"
KIRO_KEY_ENV: Final = "KIRO_API_KEY"
CONTAINER_PREFIX: Final = "archie_check_"
"""Not ``archie-``: ``docker.list_sessions`` would read that as a session."""

HTTP_TRANSPORT: httpx.AsyncBaseTransport | None = None
"""The OpenAI check's transport; None for the network (tests set a mock)."""


@dataclass(frozen=True)
class CheckResult:
    """A check's outcome.

    Attributes:
        ok: Whether the provider accepted the credential.
        reason: Why it failed, as one sentence; None when ``ok``.
    """

    ok: bool
    reason: str | None = None


PASSED: Final = CheckResult(True)


# --- Bedrock ----------------------------------------------------------------


def _sts_client(credential: Any, region: str) -> Any:
    """An STS client using only ``credential`` (tests patch this)."""
    import boto3
    from botocore.config import Config

    return boto3.client(
        "sts",
        region_name=region,
        aws_access_key_id=credential.aws_access_key_id,
        aws_secret_access_key=credential.aws_secret_access_key,
        aws_session_token=credential.aws_session_token or None,
        config=Config(
            connect_timeout=TIMEOUT, read_timeout=TIMEOUT, retries={"total_max_attempts": 1}
        ),
    )


def _bedrock(credential: Any, region: str) -> CheckResult:
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        _sts_client(credential, region).get_caller_identity()
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code") or "an error"
        return CheckResult(False, f"AWS refused the credential ({code}).")
    except BotoCoreError as exc:
        return CheckResult(False, f"Couldn't reach AWS STS ({type(exc).__name__}).")
    return PASSED


async def check_bedrock(credential: Any, config: NexusConfig) -> CheckResult:
    """STS ``GetCallerIdentity`` with the stored AWS keys."""
    return await asyncio.to_thread(_bedrock, credential, config.global_.region)


# --- OpenAI -------------------------------------------------------------------


async def check_openai(credential: Any, config: NexusConfig) -> CheckResult:
    """List the models the stored OpenAI key can use."""
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, transport=HTTP_TRANSPORT) as client:
            response = await client.get(
                OPENAI_MODELS_URL, headers={"Authorization": f"Bearer {credential.api_key}"}
            )
    except httpx.TimeoutException:
        return CheckResult(False, f"OpenAI didn't answer within {TIMEOUT:.0f} s.")
    except httpx.HTTPError as exc:
        return CheckResult(False, f"Couldn't reach OpenAI ({type(exc).__name__}).")
    if response.status_code == 200:
        return PASSED
    if response.status_code in (401, 403):
        return CheckResult(False, f"OpenAI refused the API key (HTTP {response.status_code}).")
    return CheckResult(False, f"OpenAI answered HTTP {response.status_code}.")


# --- Kiro ---------------------------------------------------------------------


def kiro_command(name: str) -> list[str]:
    """The ``docker run`` argv for the Kiro check; the key is passed by name only."""
    return [
        "docker",
        "run",
        "--rm",
        "--pull",
        "never",
        "--name",
        name,
        "-e",
        KIRO_KEY_ENV,
        IMAGE_TAG,
        "kiro-cli",
        "chat",
        "--list-models",
        "--format",
        "json",
    ]


def _run_docker(argv: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the check container; the only place it is spawned (tests patch this)."""
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=KIRO_TIMEOUT, env=env, check=False
    )


def _remove(name: str) -> None:
    """Force-remove a check container that outlived the timeout; errors are ignored."""
    try:
        subprocess.run(
            ["docker", "rm", "-f", name],
            capture_output=True,
            text=True,
            timeout=REMOVE_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("Cannot remove check container %s: %s", name, exc)


def _kiro(api_key: str) -> CheckResult:
    name = f"{CONTAINER_PREFIX}{secrets.token_hex(6)}"
    try:
        proc = _run_docker(kiro_command(name), {**os.environ, KIRO_KEY_ENV: api_key})
    except subprocess.TimeoutExpired:
        _remove(name)
        return CheckResult(False, f"Kiro didn't answer within {KIRO_TIMEOUT:.0f} s.")
    except OSError:
        return CheckResult(False, "Docker can't be run on the host, so Kiro can't be checked.")
    if proc.returncode == 0:
        return PASSED
    if proc.returncode == 125 and "No such image" in (proc.stderr or ""):
        return CheckResult(
            False, f"The image {IMAGE_TAG} isn't built, so Kiro can't be checked: run archie build."
        )
    if proc.returncode in (125, 126, 127):
        return CheckResult(False, f"docker run failed (exit {proc.returncode}).")
    return CheckResult(False, "Kiro refused the API key, or couldn't be reached.")


async def check_kiro(credential: Any, config: NexusConfig) -> CheckResult:
    """List Kiro's models with the stored key, in the session image."""
    return await asyncio.to_thread(_kiro, credential.api_key)


# --- running a check ------------------------------------------------------------

CHECKS: dict[str, Callable[[Any, NexusConfig], Awaitable[CheckResult]]] = {
    "bedrock": check_bedrock,
    "kiro": check_kiro,
    "openai": check_openai,
}
"""The check for each core provider (tests replace entries)."""

_running: dict[tuple[str, str], asyncio.Future[CheckResult]] = {}
"""Checks in progress, by provider and a digest of the credential they check."""


def _job_key(name: str, credential: Any) -> tuple[str, str]:
    """A check's identity: a request joins a running check only for the same credential."""
    digest = hashlib.sha256(msgspec.json.encode(credential)).hexdigest()
    return name, digest


async def _guarded(name: str, credential: Any, config: NexusConfig) -> CheckResult:
    try:
        return await CHECKS[name](credential, config)
    except Exception:
        log.exception("The %s credential check failed", name)
        return CheckResult(False, "The check failed unexpectedly.")


async def run_check(name: str, credential: Any, config: NexusConfig) -> CheckResult:
    """Check ``name``'s credential, joining a check of the same credential already running.

    A newly saved credential starts its own check rather than joining one of the old one.
    A caller that goes away (the browser left) doesn't cancel the check for the others.
    """
    key = _job_key(name, credential)
    job = _running.get(key)
    if job is None:
        job = asyncio.ensure_future(_guarded(name, credential, config))
        _running[key] = job

        def done(finished: asyncio.Future[CheckResult], key: tuple[str, str] = key) -> None:
            if _running.get(key) is finished:
                del _running[key]

        job.add_done_callback(done)
    return await asyncio.shield(job)
