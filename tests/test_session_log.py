"""Tests for session log persistence and session accounting (``session/log.py``)."""

import archie_shared.session.log as archie_log
import msgspec
import pytest
from archie_shared.events import SessionStarted, TextDelta, UserMessage, decode_event, encode_event
from archie_shared.session.log import (
    CursorNotFound,
    EventIdConflict,
    LogAppendError,
    SessionLog,
    session_accounting,
)
from archie_shared.session.migrate import MessageEntry, MessageMetadata


def test_legacy_message_entry_round_trips():
    """Pre-canonical ``MessageEntry`` lines still decode for migration."""
    entry = MessageEntry(
        id="01J3RT",
        when="2026-07-07T12:00:00+00:00",
        role="assistant",
        content="",
        metadata=MessageMetadata(model="test-model", backend="bedrock", interrupted=True),
    )
    assert msgspec.json.decode(msgspec.json.encode(entry), type=MessageEntry) == entry


def _session_started(event_id: str = "01J00000000000000000000001") -> SessionStarted:
    return SessionStarted(id=event_id, schema_version=2, sent_at="now", model_key="m")


def test_session_log_scans_canonical_events_and_skips_invalid_lines(tmp_path, caplog):
    path = tmp_path / "session.jsonl"
    event = _session_started()
    canonical = encode_event(event)
    path.write_text(
        "not json\n"
        + encode_event(
            TextDelta(
                id="01J00000000000000000000002",
                turn=1,
                iteration=0,
                scope=None,
                request_id="r",
                text="live",
            )
        )
        + "\n"
        + canonical.replace(',"model_key"', ', "model_key"')
        + "\n"
    )

    session_log = SessionLog(path)

    assert session_log.read() == [event]
    assert session_log.append(event) is False
    assert "line 1" in caplog.text
    assert "line 2" in caplog.text


def test_session_log_rejects_conflicting_duplicate_ids(tmp_path):
    path = tmp_path / "session.jsonl"
    event = _session_started()
    conflict = _session_started()
    conflict = SessionStarted(id=event.id, schema_version=2, sent_at="later", model_key="m")
    path.write_text(encode_event(event) + "\n" + encode_event(conflict) + "\n")

    with pytest.raises(EventIdConflict):
        SessionLog(path)


def test_session_log_append_is_idempotent_and_cursor_keyed(tmp_path):
    session_log = SessionLog(tmp_path / "session.jsonl")
    first = _session_started()
    second = UserMessage(id="01J00000000000000000000002", turn=1, scope=None, content="hello")

    assert session_log.append(first) is True
    assert session_log.append(first) is False
    assert session_log.append(second) is True
    assert session_log.read(after_id=first.id) == [second]
    with pytest.raises(CursorNotFound):
        session_log.read(after_id="01J00000000000000000000099")


def test_session_log_rejects_live_events_and_distinguishes_append_failures(tmp_path, monkeypatch):
    session_log = SessionLog(tmp_path / "session.jsonl")
    live = TextDelta(
        id="01J00000000000000000000001", turn=1, iteration=0, scope=None, request_id="r", text="x"
    )
    with pytest.raises(TypeError):
        session_log.append(live)
    with pytest.raises(ValueError, match="live-only"):
        decode_event(encode_event(live), persisted=True)

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("archie_shared.session.log._append_serialized_event", fail)
    with pytest.raises(LogAppendError, match="disk full"):
        session_log.append(_session_started())


def test_failed_append_is_not_indexed_and_a_retry_succeeds(tmp_path, monkeypatch):
    path = tmp_path / "session.jsonl"
    session_log = SessionLog(path)
    event = _session_started()
    real = archie_log._append_serialized_event

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(archie_log, "_append_serialized_event", fail)
    with pytest.raises(LogAppendError, match="disk full"):
        session_log.append(event)
    assert session_log.read() == []

    monkeypatch.setattr(archie_log, "_append_serialized_event", real)
    assert session_log.append(event) is True
    assert session_log.read() == [event]
    assert path.read_text().splitlines() == [encode_event(event)]


def test_scan_skips_lines_with_an_empty_id(tmp_path, caplog):
    path = tmp_path / "session.jsonl"
    path.write_text(encode_event(_session_started("")) + "\n")

    assert SessionLog(path).read() == []
    assert "non-empty id" in caplog.text


def test_session_accounting_rounds_cost_to_six_places(session_logs):
    w = session_logs
    summed = w.write("sum-01kx77jkz8", [w.llm(cost_usd=0.1), w.llm(cost_usd=0.2)])
    fine = w.write("fine-01kx77jkz8", [w.llm(cost_usd=0.1234567)])

    assert session_accounting(summed)["total_cost"] == 0.3
    assert session_accounting(fine)["total_cost"] == 0.123457
