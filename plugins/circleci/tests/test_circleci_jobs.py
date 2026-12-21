"""CircleCI job metadata and job output tool tests (no network)."""

import gzip
import tracemalloc
from dataclasses import replace
from unittest.mock import MagicMock, patch

import httpx
import pytest
from archie_agent.exec.plugin import install_context
from archie_plugins.circleci import client as client_module
from archie_plugins.circleci.client import (
    CircleCiAuthenticationError,
    CircleCiAuthorizationError,
    CircleCiConfigurationError,
    CircleCiInputError,
    CircleCiNotFoundError,
    CircleCiPolicyError,
    CircleCiRateLimitError,
    CircleCiRequestRejectedError,
    CircleCiResponseError,
    CircleCiTransportError,
)
from archie_plugins.circleci.jobs import get_job, get_job_output
from archie_plugins.circleci.redaction import OVERLAP, Redactor, StreamRedactor, redact
from circleci_fakes import (
    API_TOKEN,
    JOB_ID,
    PROJECT_ID,
    RUN_ID,
    WORKFLOW_ID,
    circleci_context,
    job_detail_resource,
    step_resource,
    text_response,
)

JOB = f"/api/v3/jobs/{JOB_ID}"
GITHUB_TOKEN = "ghp_" + "a1B2c3D4e" * 4
AWS_KEY = "AKIAIOSFODNN7EXAMPLE"
JWT = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4ifQ."
    "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
)
PEM = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    "MIIEowIBAAKCAQEAu1SU1LfVLPHCozMxH2Mo4lgOEePzNm0tRgeLezV6ffAt0gun\n"
    "VTLw7onLRnrq0/IzW7yWR7QkrmBL7jTKEn5u+qKhbwKfBstIs+bMY2Zkp18gnTxK\n"
    "-----END RSA PRIVATE KEY-----"
)


def _text(requests_api, body: bytes | list[bytes], **kwargs):
    """Serve ``body`` as one chunk, or a list of chunks, for any request."""
    chunks = [body] if isinstance(body, bytes) else body
    return requests_api(lambda request: text_response(chunks, **kwargs))


# --- get_job -----------------------------------------------------------------------------


async def test_get_job_is_normalised_and_drops_provider_members(api):
    requests = api(lambda request: httpx.Response(200, json={"data": job_detail_resource()}))
    result = await get_job(JOB_ID.upper())
    assert [(r.method, r.url.path, dict(r.url.params)) for r in requests] == [("GET", JOB, {})]
    assert result == {
        "id": JOB_ID,
        "number": 3,
        "name": "test",
        "type": "build",
        "phase": "ended",
        "outcome": "failed",
        "started_at": "2026-10-01T10:00:05Z",
        "ended_at": "2026-10-01T10:04:00Z",
        "run_id": RUN_ID,
        "project_id": PROJECT_ID,
        "workflow_id": WORKFLOW_ID,
        "steps": [
            {
                "name": "Run tests",
                "type": "test",
                "num": 0,
                "phase": "ended",
                "outcome": "failed",
                "exit_code": 1,
                "started_at": "2026-10-01T10:00:10Z",
                "ended_at": "2026-10-01T10:03:00Z",
                "command": "pytest -x",
                "stdout_bytes": 1234,
                "stderr_bytes": 56,
                "executions": [
                    {
                        "index": 0,
                        "phase": "ended",
                        "outcome": "success",
                        "exit_code": 0,
                        "started_at": None,
                        "ended_at": None,
                    },
                    {
                        "index": 1,
                        "phase": "ended",
                        "outcome": "failed",
                        "exit_code": 1,
                        "started_at": None,
                        "ended_at": None,
                    },
                ],
            }
        ],
    }
    assert "hunter2" not in str(result)
    assert "example.invalid" not in str(result)
    assert "log_url" not in str(result)


async def test_get_job_redacts_step_commands_and_names(api):
    steps = [
        step_resource(
            name=f"deploy {API_TOKEN}",
            command=f"curl -H 'Authorization: Bearer {GITHUB_TOKEN}' https://u:pw12345@h.io",
        )
    ]
    api(lambda request: httpx.Response(200, json={"data": job_detail_resource(steps=steps)}))
    result = await get_job(JOB_ID)
    flat = str(result)
    assert API_TOKEN not in flat and GITHUB_TOKEN not in flat and "pw12345" not in flat
    assert result["steps"][0]["name"] == "deploy [REDACTED]"
    assert "Bearer [REDACTED]" in result["steps"][0]["command"]


async def test_get_job_caps_steps_executions_and_text(api):
    execs = [{"index": i} for i in range(80)]
    steps = [step_resource(num=i, executions=execs, command="x" * 5000) for i in range(60)]
    api(lambda request: httpx.Response(200, json={"data": job_detail_resource(steps=steps)}))
    result = await get_job(JOB_ID)
    assert len(result["steps"]) == 50
    assert result["steps_truncated"] is True
    assert len(result["steps"][0]["executions"]) == 50
    assert len(result["steps"][0]["command"]) == 2000


async def test_get_job_without_steps_and_with_items_envelope(api):
    resource = job_detail_resource()
    del resource["attributes"]["steps"]
    api(lambda request: httpx.Response(200, json={"data": resource}))
    result = await get_job(JOB_ID)
    assert result["steps"] == [] and "steps_truncated" not in result
    resource["attributes"]["steps"] = {"items": [step_resource(num=4)]}
    assert (await get_job(JOB_ID))["steps"][0]["num"] == 4


@pytest.mark.parametrize("body", [{}, {"data": []}, {"data": {"attributes": {}}}])
async def test_get_job_malformed_envelope_is_a_response_error(api, body):
    api(lambda request: httpx.Response(200, json=body))
    with pytest.raises(CircleCiResponseError):
        await get_job(JOB_ID)


@pytest.mark.parametrize("job_id", ["", "123", None, 5, f"{JOB_ID}/stdout", "../runs"])
async def test_get_job_rejects_a_non_uuid_without_a_request(api, job_id):
    requests = api(lambda request: httpx.Response(200, json={}))
    with pytest.raises(CircleCiInputError):
        await get_job(job_id)
    assert requests == []


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, CircleCiAuthenticationError),
        (403, CircleCiAuthorizationError),
        (404, CircleCiNotFoundError),
        (500, CircleCiResponseError),
    ],
)
async def test_get_job_maps_status_errors(api, status, error):
    api(lambda request: httpx.Response(status, json={"error": {"detail": API_TOKEN}}))
    with pytest.raises(error) as caught:
        await get_job(JOB_ID)
    assert API_TOKEN not in str(caught.value)


# --- get_job_output: endpoint selection ---------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "suffix", "condensed"),
    [
        ({}, "/stdout/condensed", True),
        ({"stream": "stdout", "condensed": True}, "/stdout/condensed", True),
        ({"stream": "stdout", "condensed": False}, "/stdout", False),
        ({"stream": "stderr", "condensed": False}, "/stderr", False),
        # The condensed endpoint is stdout-only, so the default still works for stderr.
        ({"stream": "stderr"}, "/stderr", False),
    ],
)
async def test_output_selects_the_endpoint_and_query(api, kwargs, suffix, condensed):
    requests = _text(api, b"hello\n")
    result = await get_job_output(JOB_ID, 2, execution=1, **kwargs)
    assert [(r.method, r.url.path, dict(r.url.params)) for r in requests] == [
        ("GET", JOB + suffix, {"filter[step_num]": "2", "filter[execution]": "1"})
    ]
    assert requests[0].headers["Authorization"] == f"Bearer {API_TOKEN}"
    assert result == {
        "job_id": JOB_ID,
        "step_num": 2,
        "execution": 1,
        "stream": kwargs.get("stream", "stdout"),
        "condensed": condensed,
        "output": "hello\n",
        "truncated": False,
        "total_bytes": 6,
    }


async def test_output_defaults_to_condensed_stdout_execution_zero(api):
    requests = _text(api, b"ok")
    result = await get_job_output(JOB_ID.upper(), 0)
    assert requests[0].url.path == f"{JOB}/stdout/condensed"
    assert dict(requests[0].url.params) == {"filter[step_num]": "0", "filter[execution]": "0"}
    assert (result["stream"], result["condensed"], result["execution"]) == ("stdout", True, 0)
    assert result["job_id"] == JOB_ID


# --- get_job_output: bounds and truncation -------------------------------------------------


async def test_empty_output_is_an_explicit_empty_string(api):
    _text(api, [])
    assert await get_job_output(JOB_ID, 1) == {
        "job_id": JOB_ID,
        "step_num": 1,
        "execution": 0,
        "stream": "stdout",
        "condensed": True,
        "output": "",
        "truncated": False,
        "total_bytes": 0,
    }
    _text(api, b"")
    result = await get_job_output(JOB_ID, 1)
    assert (result["output"], result["truncated"], result["total_bytes"]) == ("", False, 0)


async def test_default_line_bound_keeps_the_last_200_lines(api):
    log = "".join(f"line {n}\n" for n in range(500))
    _text(api, log.encode())
    result = await get_job_output(JOB_ID, 1)
    lines = result["output"].splitlines()
    assert len(lines) == 200
    assert lines[0] == "line 300" and lines[-1] == "line 499"
    assert result["truncated"] is True
    assert result["total_bytes"] == len(log.encode())


async def test_output_without_a_trailing_newline_keeps_the_last_lines(api):
    _text(api, b"a\nb\nc")
    result = await get_job_output(JOB_ID, 1, max_lines=2)
    assert (result["output"], result["truncated"]) == ("b\nc", True)
    result = await get_job_output(JOB_ID, 1, max_lines=3)
    assert (result["output"], result["truncated"]) == ("a\nb\nc", False)


async def test_default_byte_bound_keeps_at_most_20000_bytes_of_the_tail(api):
    log = "".join(f"{n:04d} " + "x" * 114 + "\n" for n in range(190))  # 120 bytes a line
    _text(api, log.encode())
    result = await get_job_output(JOB_ID, 1)
    assert len(result["output"].encode()) <= 20_000
    assert result["output"].endswith(log[-120:])
    assert result["output"] == log[-len(result["output"]) :]
    assert result["truncated"] is True
    assert result["total_bytes"] == 22_800


async def test_default_byte_bound_applies_below_the_line_bound(api):
    log = "".join(f"{n:04d} " + "y" * 494 + "\n" for n in range(100))  # 500 bytes, 100 lines
    _text(api, log.encode())
    result = await get_job_output(JOB_ID, 1)
    assert len(result["output"].encode()) == 20_000
    assert result["output"].splitlines()[-1].startswith("0099 ")
    assert result["truncated"] is True


async def test_output_within_both_bounds_is_not_truncated(api):
    log = "".join(f"line {n}\n" for n in range(200))
    _text(api, log.encode())
    result = await get_job_output(JOB_ID, 1)
    assert result["output"] == log and result["truncated"] is False


async def test_caller_bounds_up_to_the_maxima_are_honoured(api):
    log = "".join(f"{n:04d} " + "z" * 94 + "\n" for n in range(2000))  # 200,000 bytes
    _text(api, log.encode())
    result = await get_job_output(JOB_ID, 1, max_lines=1000, max_bytes=100_000)
    assert len(result["output"].splitlines()) == 1000
    assert len(result["output"].encode()) == 100_000
    assert result["truncated"] is True and result["total_bytes"] == 200_000
    small = await get_job_output(JOB_ID, 1, max_lines=3, max_bytes=100_000)
    assert [line[:4] for line in small["output"].splitlines()] == ["1997", "1998", "1999"]
    tiny = await get_job_output(JOB_ID, 1, max_lines=1000, max_bytes=250)
    assert len(tiny["output"].encode()) <= 250 and tiny["output"].endswith("z" * 94 + "\n")


async def test_byte_bound_does_not_return_half_a_character(api):
    _text(api, ("é" * 50).encode())
    result = await get_job_output(JOB_ID, 1, max_bytes=11)
    assert result["output"] == "é" * 5 and result["truncated"] is True
    assert result["total_bytes"] == 100


async def test_multibyte_character_split_across_chunks_is_decoded(api):
    _text(api, [b"caf\xc3", b"\xa9 \xe2\x82", b"\xac\n"])
    assert (await get_job_output(JOB_ID, 1))["output"] == "café €\n"


async def test_invalid_utf8_is_replaced_not_raised(api):
    _text(api, b"ok \xff\xfe end \xe2\x82")
    result = await get_job_output(JOB_ID, 1)
    assert result["output"].startswith("ok \ufffd\ufffd end ")
    assert result["total_bytes"] == 12


async def test_gzip_body_is_decoded_and_total_bytes_counts_decoded_bytes(api):
    data = b"compressed log line\n" * 10
    api(
        lambda request: httpx.Response(
            200, headers={"Content-Encoding": "gzip"}, content=gzip.compress(data)
        )
    )
    result = await get_job_output(JOB_ID, 1)
    assert result["output"] == data.decode() and result["total_bytes"] == len(data)


async def test_large_log_streams_in_bounded_memory(api):
    line = b"building module " + b"m" * 63 + b"\n"  # 80 bytes
    count = 100_000  # 8 MB, delivered in 64 KB chunks

    async def body():
        batch = line * 800
        for _ in range(count // 800):
            yield batch
        yield b"FAILED: the last line\n"

    api(lambda request: httpx.Response(200, content=body()))
    tracemalloc.start()
    try:
        result = await get_job_output(JOB_ID, 1)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result["total_bytes"] == len(line) * count + len(b"FAILED: the last line\n")
    assert result["output"].endswith("FAILED: the last line\n")
    assert result["truncated"] is True
    assert peak < 3_000_000


async def test_output_is_never_cached_or_written(api, tmp_path):
    cache = MagicMock()
    install_context(replace(circleci_context(tmp_path), cache=cache))
    _text(api, b"secret-free log\n" * 50)
    before = sorted(p.name for p in tmp_path.rglob("*"))
    await get_job_output(JOB_ID, 1)
    assert cache.mock_calls == []
    assert sorted(p.name for p in tmp_path.rglob("*")) == before


# --- get_job_output: redaction --------------------------------------------------------------

SECRET_LINES = [
    (f"Authorization: Bearer {GITHUB_TOKEN}", GITHUB_TOKEN, "Authorization: Bearer [REDACTED]"),
    ("curl -H 'authorization: bearer abc123DEF456ghi'", "abc123DEF456ghi", "bearer [REDACTED]"),
    (f"id_token={JWT}", JWT, "id_token=[REDACTED]"),
    (f"jwt {JWT} end", JWT, "jwt [REDACTED] end"),
    (f"found {AWS_KEY} here", AWS_KEY, "found [REDACTED] here"),
    (f"export GH={GITHUB_TOKEN}", GITHUB_TOKEN, "export GH=[REDACTED]"),
    (f"x github_pat_11ABCDEFG0{'q' * 30}_{'Z' * 20} y", "github_pat_", "x [REDACTED] y"),
    ("token CCIPAT_" + "k" * 30 + " z", "CCIPAT_", "token [REDACTED] z"),
    ("slack xoxb-1234567890-abcdefghij ok", "xoxb-1234567890", "slack [REDACTED] ok"),
    (
        "git clone https://deploy:s3cr3tpass@github.com/acme/api.git",
        "s3cr3tpass",
        "git clone https://[REDACTED]@github.com/acme/api.git",
    ),
    (
        "pushing to https://ghs_tokenvalue1234@host.io/r",
        "ghs_tokenvalue1234",
        "https://[REDACTED]@",
    ),
    (
        "AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "wJalrXUtnFEMI",
        "AWS_SECRET_ACCESS_KEY=[REDACTED]",
    ),
    ('{"password": "hunter2hunter2"}', "hunter2hunter2", '{"password": "[REDACTED]"}'),
    ("db_password: correct-horse-battery", "correct-horse", "db_password: [REDACTED]"),
    (f"the token is {API_TOKEN} ok", API_TOKEN, "the token is [REDACTED] ok"),
    (f"plain {API_TOKEN}", API_TOKEN, "plain [REDACTED]"),
]


@pytest.mark.parametrize(("line", "secret", "expected"), SECRET_LINES)
async def test_output_redacts_credentials(api, line, secret, expected):
    _text(api, f"before\n{line}\nafter\n".encode())
    result = await get_job_output(JOB_ID, 1)
    assert secret not in result["output"]
    assert expected in result["output"]
    assert result["output"].startswith("before\n") and result["output"].endswith("\nafter\n")


async def test_output_redacts_a_private_key_block(api):
    _text(api, f"before\n{PEM}\nafter\n".encode())
    result = await get_job_output(JOB_ID, 1)
    assert result["output"] == "before\n[REDACTED PRIVATE KEY]\nafter\n"


async def test_output_redacts_an_unterminated_private_key_block(api):
    _text(api, b"before\n-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkq\nMIIEvQIBADANBgkq\n")
    result = await get_job_output(JOB_ID, 1)
    assert result["output"] == "before\n[REDACTED PRIVATE KEY]"
    assert "MIIEvQ" not in result["output"]


async def test_ordinary_log_text_is_left_alone(api):
    log = (
        "Step 4: npm test\nPASS src/auth.test.ts\nerror: token expired\n"
        "user@example.com pushed abcdef0123456789\nhttps://example.com/a/b?c=d\n"
    )
    _text(api, log.encode())
    assert (await get_job_output(JOB_ID, 1))["output"] == log


_MIXED = (
    f"start\nBearer {GITHUB_TOKEN} and {AWS_KEY}\n{PEM}\nmid {API_TOKEN} jwt={JWT}\n"
    "url https://u:p4ssw0rd@h.io/x\nend\n"
)
_MIXED_EXPECTED = (
    "start\nBearer [REDACTED] and [REDACTED]\n[REDACTED PRIVATE KEY]\n"
    "mid [REDACTED] jwt=[REDACTED]\nurl https://[REDACTED]@h.io/x\nend\n"
)


@pytest.mark.parametrize("size", [1, 2, 7, 64, 1000, 10_000])
async def test_secrets_split_across_http_chunks_are_redacted(api, size):
    data = _MIXED.encode()
    _text(api, [data[i : i + size] for i in range(0, len(data), size)])
    result = await get_job_output(JOB_ID, 1)
    assert result["output"] == _MIXED_EXPECTED
    assert result["total_bytes"] == len(data)


async def test_configured_token_split_across_two_chunks(api):
    _text(api, [b"start fake-circ", b"leci-token end\n"])
    result = await get_job_output(JOB_ID, 1)
    assert result["output"] == "start [REDACTED] end\n"


@pytest.mark.parametrize("chunk", [None, 3000, 4999])
async def test_secret_across_the_internal_window_cut_is_redacted(api, chunk):
    # The stream pass releases everything but the last OVERLAP characters. Place each secret so
    # that cut point falls 1, half way and length-1 characters into it.
    for secret in (GITHUB_TOKEN, API_TOKEN, JWT, PEM, "Bearer " + "b" * 40):
        for inside in (1, len(secret) // 2, len(secret) - 1):
            tail = "v" * (OVERLAP - 1 - len(secret) + inside)
            text = "w " * 2500 + secret + " " + tail
            cut = len(text) - OVERLAP
            assert text.index(secret) < cut < text.index(secret) + len(secret)
            data = text.encode()
            step = chunk or len(data)
            _text(api, [data[i : i + step] for i in range(0, len(data), step)])
            result = await get_job_output(JOB_ID, 1, max_lines=1000, max_bytes=100_000)
            out = result["output"]
            assert result["truncated"] is False
            assert out.count("[REDACTED") == 1, (secret[:12], inside)
            for part in (secret[:20], secret[-20:]):
                assert part not in out
            assert out.startswith("w w ") and out.endswith(" " + tail)


async def test_final_pass_redacts_text_the_stream_pass_could_not_see(api):
    # A secret longer than the carry-over window is cut by the stream pass; the final pass
    # over the retained tail still catches the part that remains whole.
    _text(api, ("ghp_" + "A" * 60 + "\n").encode())
    assert (await get_job_output(JOB_ID, 1))["output"] == "[REDACTED]\n"


# --- get_job_output: redirects, errors, inputs, policy -------------------------------------


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("stream", ["stdout", "stderr"])
async def test_redirects_are_not_followed(api, status, stream):
    requests = api(
        lambda request: httpx.Response(
            status, headers={"Location": "https://evil.example/steal"}, content=b"moved"
        )
    )
    with pytest.raises(CircleCiResponseError) as caught:
        await get_job_output(JOB_ID, 1, stream=stream)
    assert len(requests) == 1
    assert "evil" not in str(caught.value) and "moved" not in str(caught.value)


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, CircleCiRequestRejectedError),
        (401, CircleCiAuthenticationError),
        (403, CircleCiAuthorizationError),
        (404, CircleCiNotFoundError),
        (422, CircleCiRequestRejectedError),
        (500, CircleCiResponseError),
        (502, CircleCiResponseError),
    ],
)
async def test_output_status_errors_are_typed_and_sanitized(api, status, error):
    _text(api, f"private body {API_TOKEN}".encode(), status=status)
    with pytest.raises(error) as caught:
        await get_job_output(JOB_ID, 1)
    assert API_TOKEN not in str(caught.value) and "private" not in str(caught.value)


async def test_output_rate_limit_reports_retry_after(api):
    api(lambda request: httpx.Response(429, headers={"Retry-After": "17"}))
    with pytest.raises(CircleCiRateLimitError) as caught:
        await get_job_output(JOB_ID, 1)
    assert caught.value.retry_after_seconds == 17


async def test_connection_failure_is_a_transport_error(api):
    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    api(handler)
    with pytest.raises(CircleCiTransportError):
        await get_job_output(JOB_ID, 1)


async def test_failure_while_streaming_is_a_transport_error_with_no_partial_result(api):
    async def body():
        yield b"first part\n"
        raise httpx.ReadError("connection reset")

    api(lambda request: httpx.Response(200, content=body()))
    with pytest.raises(CircleCiTransportError) as caught:
        await get_job_output(JOB_ID, 1)
    assert "first part" not in str(caught.value)


_VALID = {"job_id": JOB_ID, "step_num": 1}


@pytest.mark.parametrize(
    "bad",
    [
        {"job_id": ""},
        {"job_id": "not-a-uuid"},
        {"job_id": None},
        {"job_id": f"{JOB_ID}/stderr"},
        {"step_num": -1},
        {"step_num": True},
        {"step_num": "1"},
        {"step_num": 1.5},
        {"step_num": None},
        {"step_num": 10_001},
        {"execution": -1},
        {"execution": True},
        {"execution": "0"},
        {"execution": 0.0},
        {"execution": None},
        {"execution": 1001},
        {"stream": "stdin"},
        {"stream": "STDOUT"},
        {"stream": ""},
        {"stream": None},
        {"stream": ["stdout"]},
        {"stream": "stdout/condensed"},
        {"condensed": "yes"},
        {"condensed": 1},
        {"condensed": None},
        {"max_lines": 0},
        {"max_lines": -5},
        {"max_lines": 1001},
        {"max_lines": True},
        {"max_lines": "200"},
        {"max_lines": 2.5},
        {"max_lines": None},
        {"max_bytes": 0},
        {"max_bytes": 100_001},
        {"max_bytes": True},
        {"max_bytes": "20000"},
        {"max_bytes": None},
    ],
)
async def test_invalid_inputs_are_rejected_without_a_request(api, bad):
    requests = api(lambda request: text_response([b"x"]))
    with pytest.raises(CircleCiInputError):
        await get_job_output(**{**_VALID, **bad})
    assert requests == []


async def test_boundary_inputs_are_accepted(api):
    requests = _text(api, b"x\n")
    result = await get_job_output(
        JOB_ID, 0, execution=0, max_lines=1000, max_bytes=100_000, condensed=False
    )
    assert result["output"] == "x\n"
    await get_job_output(JOB_ID, 10_000, execution=1000, max_lines=1, max_bytes=1)
    assert len(requests) == 2


async def test_disabled_policy_makes_no_request_and_reads_no_credential(policy, api):
    requests = _text(api, b"x")
    policy({"circleci": {"read": {"enabled": False}}})
    with patch.object(client_module, "_credential") as credential:
        with pytest.raises(CircleCiPolicyError):
            await get_job_output(JOB_ID, 1)
        with pytest.raises(CircleCiPolicyError):
            await get_job(JOB_ID)
        credential.assert_not_called()
    assert requests == []


async def test_missing_credential_makes_no_request(tmp_path):
    from archie_agent.exec.plugin import CredentialSource

    install_context(
        replace(
            circleci_context(tmp_path),
            credentials=CredentialSource("circleci", loader=lambda: None),
        )
    )
    with patch("httpx.AsyncClient.stream") as stream, patch("httpx.AsyncClient.get") as get:
        with pytest.raises(CircleCiConfigurationError):
            await get_job_output(JOB_ID, 1)
        with pytest.raises(CircleCiConfigurationError):
            await get_job(JOB_ID)
        stream.assert_not_called()
        get.assert_not_called()


# --- redaction module units -------------------------------------------------------------------


def test_redact_is_idempotent_and_handles_empty_text():
    once = redact(_MIXED, API_TOKEN)
    assert once == _MIXED_EXPECTED
    assert redact(once, API_TOKEN) == once
    assert redact("") == ""
    assert Redactor(None).redact("nothing here") == "nothing here"


def test_redaction_does_not_backtrack_on_long_token_like_runs():
    import time

    started = time.perf_counter()
    for text in ("a" * 200_000, "a." * 100_000, "-" * 200_000, "password" * 20_000):
        redact(text)
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize("size", [1, 3, 17, 100])
def test_stream_redactor_matches_one_shot_redaction_for_any_chunking(size):
    text = _MIXED * 6
    stream = StreamRedactor(API_TOKEN, overlap=300)
    out = [stream.feed(text[i : i + size]) for i in range(0, len(text), size)]
    out.append(stream.finish())
    assert "".join(out) == redact(text, API_TOKEN)


def test_stream_redactor_holds_at_most_the_overlap_when_nothing_matches():
    stream = StreamRedactor(API_TOKEN)
    for _ in range(200):
        stream.feed("ordinary build output line\n" * 400)
        assert stream.pending <= OVERLAP
    assert stream.finish().endswith("line\n")
    assert stream.pending == 0


def test_stream_redactor_never_releases_half_a_secret():
    stream = StreamRedactor(API_TOKEN, overlap=8)  # raised to hold a whole token
    released = stream.feed("x" * 30 + API_TOKEN[:9])
    assert API_TOKEN[:9] not in released
    released += stream.feed(API_TOKEN[9:] + " tail")
    released += stream.finish()
    assert released == "x" * 30 + "[REDACTED] tail"


def test_stream_redactor_bounds_memory_for_an_endless_private_key():
    stream = StreamRedactor(None, overlap=64, max_hold=512)
    out = [stream.feed("-----BEGIN PRIVATE KEY-----\n")]
    for _ in range(200):
        out.append(stream.feed("MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n" * 4))
        assert stream.pending <= 512 + 200
    out.append(stream.feed("-----END PRIVATE KEY-----\nafter secret-free\n"))
    out.append(stream.finish())
    text = "".join(out)
    assert "MIIEvQ" not in text and "BEGIN" not in text
    assert text.endswith("after secret-free\n")
    assert text.count("[REDACTED PRIVATE KEY]") == 1
