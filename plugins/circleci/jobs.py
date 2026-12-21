"""CircleCI job reads: step metadata and bounded, redacted step output."""

from __future__ import annotations

import codecs

from archie_agent.exec.plugin import tool

from . import validation as v
from .client import API_PREFIX, circleci_client
from .formatting import TailBuffer, job, tail_text
from .policy import require_read
from .redaction import Redactor, StreamRedactor


@tool(namespace="circleci")
async def get_job(job_id: str) -> dict:
    """Get one job by UUID: status, timestamps and its steps with their num and executions."""
    key = v.uuid(job_id, "job_id")
    require_read()
    async with circleci_client() as client:
        item = await client.get_one(f"{API_PREFIX}/jobs/{key}")
        return job(item, Redactor(client.secret).redact)


@tool(namespace="circleci")
async def get_job_output(
    job_id: str,
    step_num: int,
    execution: int = 0,
    stream: str = "stdout",
    condensed: bool = True,
    max_lines: int = v.DEFAULT_OUTPUT_LINES,
    max_bytes: int = v.DEFAULT_OUTPUT_BYTES,
) -> dict:
    """Get the redacted tail of one step's output (stdout by default, condensed).

    ``step_num`` is a step's ``num`` from get_job; ``execution`` selects a parallel run.
    ``condensed`` applies to stdout only. At most ``max_lines`` (1-1000, default 200) and
    ``max_bytes`` (1-100000, default 20000) of the end of the output are returned, with
    ``truncated`` and the provider's ``total_bytes``.
    """
    key = v.uuid(job_id, "job_id")
    step = v.step_num(step_num)
    parallel = v.execution(execution)
    name = v.stream(stream)
    want_condensed = v.flag(condensed, "condensed")
    lines, size = v.max_lines(max_lines), v.max_bytes(max_bytes)
    require_read()
    # The condensed endpoint exists for stdout only; stderr is always returned as-is.
    use_condensed = want_condensed and name == "stdout"
    path = f"{API_PREFIX}/jobs/{key}/{name}" + ("/condensed" if use_condensed else "")
    params = {"filter[step_num]": step, "filter[execution]": parallel}
    async with circleci_client() as client:
        redactor = StreamRedactor(client.secret)
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        tail = TailBuffer(lines, size)
        total = 0
        # Chunks are redacted (with a carry-over window) before they enter the bounded tail;
        # the raw log is never accumulated, written to disk or cached.
        async with client.stream_text(path, params) as chunks:
            async for chunk in chunks:
                total += len(chunk)
                tail.add(redactor.feed(decoder.decode(chunk)))
        tail.add(redactor.finish(decoder.decode(b"", final=True)))
        output, trimmed = tail_text(Redactor(client.secret).redact(tail.text), lines, size)
    return {
        "job_id": key,
        "step_num": step,
        "execution": parallel,
        "stream": name,
        "condensed": use_condensed,
        "output": output,
        "truncated": tail.truncated or trimmed,
        "total_bytes": total,
    }
