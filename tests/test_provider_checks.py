"""The core providers' credential checks (provider_checks.py, plan 126), with clients stubbed."""

from __future__ import annotations

import asyncio
import subprocess

import httpx
import pytest
from archie_orchestrator import provider_checks
from archie_shared.credentials.models import BedrockCredential, KiroCredential, OpenaiCredential
from archie_shared.schemas import NexusConfig
from botocore.exceptions import ClientError, EndpointConnectionError

KEY = "sk-" + "secret" * 5
KIRO_KEY = "ksk_" + "secret" * 5
AWS = BedrockCredential("AKIAEXAMPLE", "s" * 30, "t" * 30)


def _config(region: str = "eu-west-2") -> NexusConfig:
    config = NexusConfig()
    config.global_.region = region
    return config


# --- OpenAI -------------------------------------------------------------------


def _openai(monkeypatch, handler) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(provider_checks, "HTTP_TRANSPORT", httpx.MockTransport(record))
    return seen


@pytest.mark.asyncio
async def test_openai_passes_when_the_models_list_answers(monkeypatch):
    seen = _openai(monkeypatch, lambda request: httpx.Response(200, json={"data": []}))
    result = await provider_checks.check_openai(OpenaiCredential(KEY), _config())
    assert result == provider_checks.CheckResult(True)
    assert str(seen[0].url) == "https://api.openai.com/v1/models"
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (401, "OpenAI refused the API key (HTTP 401)."),
        (500, "OpenAI answered HTTP 500."),
    ],
)
async def test_openai_fails_on_a_refusal_or_an_error(monkeypatch, status, reason):
    _openai(monkeypatch, lambda request: httpx.Response(status, text=f"bad key {KEY}"))
    result = await provider_checks.check_openai(OpenaiCredential(KEY), _config())
    assert result == provider_checks.CheckResult(False, reason)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (httpx.ReadTimeout("slow"), "OpenAI didn't answer within 10 s."),
        (httpx.ConnectError("down"), "Couldn't reach OpenAI (ConnectError)."),
    ],
)
async def test_openai_fails_when_it_cant_be_reached(monkeypatch, error, reason):
    def fail(request):
        raise error

    _openai(monkeypatch, fail)
    result = await provider_checks.check_openai(OpenaiCredential(KEY), _config())
    assert result == provider_checks.CheckResult(False, reason)
    assert KEY not in result.reason


# --- Bedrock ------------------------------------------------------------------


class _Sts:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    def get_caller_identity(self):
        if self.error is not None:
            raise self.error
        return {"Account": "123"}


@pytest.mark.asyncio
async def test_bedrock_calls_sts_in_the_configured_region(monkeypatch):
    seen = []

    def client(credential, region):
        seen.append((credential, region))
        return _Sts()

    monkeypatch.setattr(provider_checks, "_sts_client", client)
    result = await provider_checks.check_bedrock(AWS, _config("us-west-2"))
    assert result.ok and seen == [(AWS, "us-west-2")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (
            ClientError({"Error": {"Code": "ExpiredToken"}}, "GetCallerIdentity"),
            "AWS refused the credential (ExpiredToken).",
        ),
        (
            EndpointConnectionError(endpoint_url="https://sts"),
            "Couldn't reach AWS STS (EndpointConnectionError).",
        ),
    ],
)
async def test_bedrock_fails_on_a_refusal_or_no_network(monkeypatch, error, reason):
    monkeypatch.setattr(provider_checks, "_sts_client", lambda credential, region: _Sts(error))
    result = await provider_checks.check_bedrock(AWS, _config())
    assert result == provider_checks.CheckResult(False, reason)


def test_the_sts_client_uses_only_the_stored_keys():
    client = provider_checks._sts_client(AWS, "eu-west-2")
    credentials = client._request_signer._credentials
    assert (credentials.access_key, credentials.secret_key, credentials.token) == (
        AWS.aws_access_key_id,
        AWS.aws_secret_access_key,
        AWS.aws_session_token,
    )
    assert client.meta.region_name == "eu-west-2"


# --- Kiro -----------------------------------------------------------------------


def _kiro(monkeypatch, outcome) -> list[tuple[list[str], dict[str, str]]]:
    calls: list[tuple[list[str], dict[str, str]]] = []

    def run(argv, env):
        calls.append((argv, env))
        if isinstance(outcome, BaseException):
            raise outcome
        return subprocess.CompletedProcess(argv, outcome[0], stdout="", stderr=outcome[1])

    monkeypatch.setattr(provider_checks, "_run_docker", run)
    return calls


@pytest.mark.asyncio
async def test_kiro_lists_models_in_the_session_image_with_the_key_in_the_environment(
    monkeypatch,
):
    calls = _kiro(monkeypatch, (0, ""))
    result = await provider_checks.check_kiro(KiroCredential(KIRO_KEY), _config())
    assert result.ok
    argv, env = calls[0]
    assert argv[:4] == ["docker", "run", "--rm", "--pull"]
    assert argv[argv.index("--name") + 1].startswith("archie_check_")
    assert argv[-5:] == ["kiro-cli", "chat", "--list-models", "--format", "json"]
    assert "KIRO_API_KEY" in argv and KIRO_KEY not in " ".join(argv)
    assert env["KIRO_API_KEY"] == KIRO_KEY


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        ((1, "error: service error"), "Kiro refused the API key, or couldn't be reached."),
        (
            (125, "Unable to find image: No such image: archie:latest"),
            "The image archie:latest isn't built, so Kiro can't be checked: run archie build.",
        ),
        (FileNotFoundError("docker"), "Docker can't be run on the host, so Kiro can't be checked."),
    ],
)
async def test_kiro_fails_with_a_reason(monkeypatch, outcome, reason):
    _kiro(monkeypatch, outcome)
    result = await provider_checks.check_kiro(KiroCredential(KIRO_KEY), _config())
    assert result == provider_checks.CheckResult(False, reason)


@pytest.mark.asyncio
async def test_a_kiro_timeout_removes_the_container(monkeypatch):
    calls = _kiro(monkeypatch, subprocess.TimeoutExpired("docker", 30))
    removed = []
    monkeypatch.setattr(provider_checks, "_remove", removed.append)
    result = await provider_checks.check_kiro(KiroCredential(KIRO_KEY), _config())
    assert result == provider_checks.CheckResult(False, "Kiro didn't answer within 30 s.")
    argv = calls[0][0]
    assert removed == [argv[argv.index("--name") + 1]]


# --- run_check ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_checks_of_one_provider_share_one_run(monkeypatch):
    started = 0
    release = asyncio.Event()

    async def slow(credential, config):
        nonlocal started
        started += 1
        await release.wait()
        return provider_checks.CheckResult(True)

    monkeypatch.setitem(provider_checks.CHECKS, "kiro", slow)
    waiting = [
        asyncio.ensure_future(provider_checks.run_check("kiro", None, _config())) for _ in range(3)
    ]
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(*waiting)
    assert started == 1 and all(result.ok for result in results)
    # Once it finished, the next request runs a new check.
    await provider_checks.run_check("kiro", None, _config())
    assert started == 2


@pytest.mark.asyncio
async def test_a_new_credential_doesnt_join_a_check_of_the_old_one(monkeypatch):
    release = asyncio.Event()
    checked: list[str] = []

    async def slow(credential, config):
        checked.append(credential.api_key)
        await release.wait()
        return provider_checks.CheckResult(credential.api_key == "new")

    monkeypatch.setitem(provider_checks.CHECKS, "kiro", slow)
    old = asyncio.ensure_future(provider_checks.run_check("kiro", KiroCredential("old"), _config()))
    new = asyncio.ensure_future(provider_checks.run_check("kiro", KiroCredential("new"), _config()))
    await asyncio.sleep(0)
    release.set()
    assert [(await old).ok, (await new).ok] == [False, True]
    assert checked == ["old", "new"]


@pytest.mark.asyncio
async def test_an_unexpected_error_is_a_failed_check(monkeypatch):
    async def broken(credential, config):
        raise RuntimeError(KEY)

    monkeypatch.setitem(provider_checks.CHECKS, "openai", broken)
    result = await provider_checks.run_check("openai", None, _config())
    assert result == provider_checks.CheckResult(False, "The check failed unexpectedly.")
