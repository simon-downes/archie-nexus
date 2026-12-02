import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from archie_agent.exec.plugin import context, install_context, plugin_tools
from archie_plugins.google import mail
from archie_plugins.google.common import (
    GoogleAttachmentError,
    GoogleAuthorizationError,
    GoogleNotFoundError,
    GoogleTransportError,
    GoogleValidationError,
)
from google_fakes import google_context


def _warm_labels(labels):
    """Store ``labels`` in the installed context's cache under the mail key."""
    context().cache.set("google.labels", {"labels": labels}, 60)


def test_message_body_is_returned_whole_after_metadata():
    import base64

    body = "b" * 100_000
    data = base64.urlsafe_b64encode(body.encode()).decode()
    raw = {"id": "m1", "payload": {"mimeType": "text/plain", "body": {"data": data}}}
    result = mail._message(raw)
    assert result["body"] == body
    assert result["attachments"] == []


async def test_mail_surface_uses_bulk_mutation_names():
    tools = plugin_tools()
    expected = {
        "mail.search",
        "mail.read",
        "mail.download_attachment",
        "mail.list_labels",
        "mail.label",
        "mail.archive",
        "mail.unarchive",
        "mail.mark_read",
        "mail.mark_unread",
        "mail.star",
        "mail.unstar",
    }
    assert expected <= tools.keys()
    assert "mail.modify_labels" not in tools


def _attachment_message(*, attachment_id="a1", filename="report.txt", size=5, part_id="0.0"):
    return {
        "id": "m1",
        "payload": {
            "partId": "",
            "parts": [
                {
                    "partId": "0",
                    "mimeType": "multipart/mixed",
                    "parts": [
                        {
                            "partId": part_id,
                            "filename": filename,
                            "mimeType": "text/plain",
                            "body": {"attachmentId": attachment_id, "size": size},
                        }
                    ],
                }
            ],
        },
    }


async def test_message_normalizes_nested_attachment_metadata():
    result = mail._message(_attachment_message())
    assert result["attachments"] == [
        {
            "attachment_id": "0.0",
            "filename": "report.txt",
            "mime_type": "text/plain",
            "size": 5,
        }
    ]


async def test_message_lists_attachments_with_long_provider_ids():
    # Real Gmail attachment IDs are 400+ characters; they must not be dropped.
    result = mail._message(_attachment_message(attachment_id="A" * 426))
    assert [item["attachment_id"] for item in result["attachments"]] == ["0.0"]


async def test_download_attachment_uses_provider_id_from_fresh_read(
    monkeypatch, google_context_installed
):
    import base64

    # Gmail returns a different attachmentId on every read; the part ID is stable.
    (google_context_installed / "downloads").mkdir()
    first = _attachment_message(attachment_id="X" * 404)
    second = _attachment_message(attachment_id="Y" * 404)
    monkeypatch.setattr(mail, "gmail_request", AsyncMock(return_value=first))
    listed = (await mail.read("m1"))["attachments"][0]["attachment_id"]
    calls = AsyncMock(side_effect=[second, {"data": base64.urlsafe_b64encode(b"hello").decode()}])
    monkeypatch.setattr(mail, "gmail_request", calls)
    result = await mail.download_attachment("m1", listed, "downloads")
    assert result["attachment_id"] == "0.0"
    assert calls.await_args_list[1].args[:2] == (
        "attachment",
        {"message_id": "m1", "attachment_id": "Y" * 404},
    )


async def test_message_bounds_deep_mime_traversal():
    payload = {}
    current = payload
    for _ in range(40):
        current["parts"] = [{}]
        current = current["parts"][0]
    result = mail._message({"id": "m1", "payload": payload})
    assert result["body"] is None
    assert result["attachments"] == []


async def test_download_attachment_writes_exact_bytes(monkeypatch, google_context_installed):
    import base64

    directory = google_context_installed / "downloads"
    directory.mkdir()
    content = b"hello"
    calls = AsyncMock(
        side_effect=[
            _attachment_message(),
            {"data": base64.urlsafe_b64encode(content).decode()},
        ]
    )
    monkeypatch.setattr(mail, "gmail_request", calls)
    result = await mail.download_attachment("m1", "0.0", "downloads")
    assert result == {
        "message_id": "m1",
        "attachment_id": "0.0",
        "path": "downloads/report.txt",
        "filename": "report.txt",
        "mime_type": "text/plain",
        "size": 5,
        "provenance": "google.gmail",
    }
    assert (directory / "report.txt").read_bytes() == content
    assert calls.await_args_list[1].args[:2] == (
        "attachment",
        {"message_id": "m1", "attachment_id": "a1"},
    )


async def test_download_attachment_accepts_explicit_filename_for_unsafe_provider_name(
    monkeypatch, google_context_installed
):
    import base64

    directory = google_context_installed / "downloads"
    directory.mkdir()
    calls = AsyncMock(
        side_effect=[
            _attachment_message(filename="../report.txt"),
            {"data": base64.urlsafe_b64encode(b"hello").decode()},
        ]
    )
    monkeypatch.setattr(mail, "gmail_request", calls)
    result = await mail.download_attachment("m1", "0.0", "downloads", "saved.txt")
    assert result["filename"] == "saved.txt"
    assert (directory / "saved.txt").read_bytes() == b"hello"


async def test_download_attachment_validates_filename_before_provider(
    monkeypatch, google_context_installed
):
    calls = AsyncMock()
    monkeypatch.setattr(mail, "gmail_request", calls)
    with pytest.raises(GoogleValidationError):
        await mail.download_attachment("m1", "0.0", str(google_context_installed), "bad/name")
    assert calls.await_count == 0


async def test_download_attachment_requires_read_policy(
    monkeypatch, policy, google_context_installed
):
    (google_context_installed / "downloads").mkdir()
    calls = AsyncMock()
    monkeypatch.setattr(mail, "gmail_request", calls)
    policy({"google": {"read": {"enabled": False}}})
    with pytest.raises(GoogleAuthorizationError):
        await mail.download_attachment("m1", "0.0", "downloads")
    assert calls.await_count == 0


async def test_download_attachment_requires_workspace(monkeypatch, google_context_installed):
    install_context(google_context(google_context_installed, workspace=None))
    calls = AsyncMock()
    monkeypatch.setattr(mail, "gmail_request", calls)
    with pytest.raises(GoogleAttachmentError):
        await mail.download_attachment("m1", "0.0", ".")
    assert calls.await_count == 0


async def test_download_attachment_rejects_unknown_id_before_attachment_request(
    monkeypatch, google_context_installed
):
    (google_context_installed / "downloads").mkdir()
    calls = AsyncMock(return_value=_attachment_message())
    monkeypatch.setattr(mail, "gmail_request", calls)
    with pytest.raises(GoogleNotFoundError):
        await mail.download_attachment("m1", "missing", "downloads")
    assert calls.await_count == 1


async def test_download_attachment_rejects_declared_oversize_before_attachment_request(
    monkeypatch, google_context_installed
):
    (google_context_installed / "downloads").mkdir()
    calls = AsyncMock(return_value=_attachment_message(size=10 * 1024 * 1024 + 1))
    monkeypatch.setattr(mail, "gmail_request", calls)
    with pytest.raises(GoogleAttachmentError, match="10 MiB"):
        await mail.download_attachment("m1", "0.0", "downloads")
    assert calls.await_count == 1


async def test_download_attachment_rejects_oversized_attachment_response(
    monkeypatch, google_context_installed
):
    import base64

    (google_context_installed / "downloads").mkdir()
    calls = AsyncMock(
        side_effect=[
            _attachment_message(),
            {"size": 10 * 1024 * 1024 + 1, "data": base64.urlsafe_b64encode(b"hello").decode()},
        ]
    )
    monkeypatch.setattr(mail, "gmail_request", calls)
    with pytest.raises(GoogleAttachmentError, match="10 MiB"):
        await mail.download_attachment("m1", "0.0", "downloads")
    assert not (google_context_installed / "downloads" / "report.txt").exists()


async def test_download_attachment_rejects_invalid_data_without_file(
    monkeypatch, google_context_installed
):
    (google_context_installed / "downloads").mkdir()
    calls = AsyncMock(side_effect=[_attachment_message(size=2), {"data": "%%%"}])
    monkeypatch.setattr(mail, "gmail_request", calls)
    with pytest.raises(GoogleTransportError):
        await mail.download_attachment("m1", "0.0", "downloads")
    assert not (google_context_installed / "downloads" / "report.txt").exists()


async def test_download_attachment_rejects_malformed_attachment_envelopes(
    monkeypatch, google_context_installed
):
    import base64

    responses = [
        {},
        {"data": base64.urlsafe_b64encode(b"hello").decode(), "size": "5"},
        {"data": base64.urlsafe_b64encode(b"hello").decode(), "size": 4},
        {"data": base64.urlsafe_b64encode(b"four").decode()},
    ]
    for index, response in enumerate(responses):
        directory = google_context_installed / f"downloads-{index}"
        directory.mkdir()
        calls = AsyncMock(side_effect=[_attachment_message(), response])
        monkeypatch.setattr(mail, "gmail_request", calls)
        with pytest.raises(GoogleTransportError):
            await mail.download_attachment("m1", "0.0", str(directory))
        assert not (directory / "report.txt").exists()


async def test_download_attachment_refuses_existing_destination(
    monkeypatch, google_context_installed
):
    import base64

    directory = google_context_installed / "downloads"
    directory.mkdir()
    destination = directory / "report.txt"
    destination.write_bytes(b"original")
    calls = AsyncMock(
        side_effect=[
            _attachment_message(),
            {"data": base64.urlsafe_b64encode(b"new!!").decode()},
        ]
    )
    monkeypatch.setattr(mail, "gmail_request", calls)
    with pytest.raises(GoogleAttachmentError, match="already exists"):
        await mail.download_attachment("m1", "0.0", "downloads")
    assert destination.read_bytes() == b"original"


async def test_download_attachment_rejects_outside_or_symlinked_directory(
    monkeypatch, google_context_installed
):
    calls = AsyncMock()
    monkeypatch.setattr(mail, "gmail_request", calls)
    outside = google_context_installed.parent
    with pytest.raises(GoogleAttachmentError):
        await mail.download_attachment("m1", "0.0", str(outside))
    target = google_context_installed / "downloads"
    target.mkdir()
    (google_context_installed / "link").symlink_to(target, target_is_directory=True)
    with pytest.raises(GoogleAttachmentError):
        await mail.download_attachment("m1", "0.0", "link")
    assert calls.await_count == 0


async def test_download_attachment_removes_partial_file_on_write_failure(
    monkeypatch, google_context_installed
):
    import base64

    directory = google_context_installed / "downloads"
    directory.mkdir()
    calls = AsyncMock(
        side_effect=[
            _attachment_message(),
            {"data": base64.urlsafe_b64encode(b"hello").decode()},
        ]
    )
    monkeypatch.setattr(mail, "gmail_request", calls)

    real_fdopen = mail.os.fdopen

    class FailingHandle:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.handle.__exit__(*args)

        def write(self, data):
            self.handle.write(data[:1])
            self.handle.flush()
            raise OSError("injected write failure")

    def fail_write(fd, *args, **kwargs):
        return FailingHandle(real_fdopen(fd, *args, **kwargs))

    monkeypatch.setattr(mail.os, "fdopen", fail_write)
    with pytest.raises(GoogleAttachmentError, match="could not be written"):
        await mail.download_attachment("m1", "0.0", "downloads")
    assert not (directory / "report.txt").exists()


async def test_mail_read_write_gates(monkeypatch, policy):
    calls = AsyncMock(return_value=[{"id": "m1", "subject": "Hi", "labelIds": ["INBOX"]}])
    monkeypatch.setattr(mail, "gmail_request", calls)
    assert (await mail.search("hi"))[0]["id"] == "m1"
    policy({"google": {"read": {"enabled": False}}})
    with pytest.raises(GoogleAuthorizationError):
        await mail.search("hi")


async def test_archive_uses_one_batch_request(monkeypatch, policy):
    calls = AsyncMock(return_value=None)
    monkeypatch.setattr(mail, "gmail_request", calls)
    policy({"google": {"write": {"enabled": True}}})
    result = await mail.archive(["m1", "m2"])
    assert result == {"count": 2, "complete": True}
    assert calls.await_args.args == (
        "batch_modify",
        {"ids": ["m1", "m2"], "addLabelIds": [], "removeLabelIds": ["INBOX"]},
        "t",
    )


async def test_system_operations_use_fixed_batch_labels(monkeypatch, policy):
    calls = AsyncMock(return_value=None)
    monkeypatch.setattr(mail, "gmail_request", calls)
    policy({"google": {"write": {"enabled": True}}})
    await mail.unarchive(["m1"])
    await mail.mark_read(["m1"])
    await mail.mark_unread(["m1"])
    await mail.star(["m1"])
    await mail.unstar(["m1"])
    payloads = [call.args[1] for call in calls.await_args_list]
    assert payloads == [
        {"ids": ["m1"], "addLabelIds": ["INBOX"], "removeLabelIds": []},
        {"ids": ["m1"], "addLabelIds": [], "removeLabelIds": ["UNREAD"]},
        {"ids": ["m1"], "addLabelIds": ["UNREAD"], "removeLabelIds": []},
        {"ids": ["m1"], "addLabelIds": ["STARRED"], "removeLabelIds": []},
        {"ids": ["m1"], "addLabelIds": [], "removeLabelIds": ["STARRED"]},
    ]


async def test_mutation_ids_validate_before_policy_or_provider(monkeypatch):
    calls = AsyncMock(return_value=None)
    monkeypatch.setattr(mail, "gmail_request", calls)
    monkeypatch.setattr(mail, "require_write", lambda: (_ for _ in ()).throw(AssertionError()))
    with pytest.raises(GoogleValidationError):
        await mail.archive(["m1"] * 501)
    assert calls.await_count == 0


async def test_label_resolves_user_names_and_uses_one_batch(monkeypatch, policy):
    calls = AsyncMock(
        side_effect=[
            [{"id": "Label_1", "name": "Projects", "type": "USER"}],
            None,
        ]
    )
    monkeypatch.setattr(mail, "gmail_request", calls)
    policy({"google": {"read": {"enabled": True}, "write": {"enabled": True}}})
    result = await mail.label(["m1", "m2"], add=["Projects"])
    assert result == {"count": 2, "complete": True}
    assert calls.await_args_list[1].args[1] == {
        "ids": ["m1", "m2"],
        "addLabelIds": ["Label_1"],
        "removeLabelIds": [],
    }


async def test_label_rejects_system_labels_and_unknown_names(monkeypatch, policy):
    calls = AsyncMock(return_value=None)
    monkeypatch.setattr(mail, "gmail_request", calls)
    _warm_labels([{"id": "INBOX", "name": "INBOX", "type": "SYSTEM"}])
    policy({"google": {"read": {"enabled": True}, "write": {"enabled": True}}})
    with pytest.raises(GoogleValidationError):
        await mail.label(["m1"], add=["INBOX"])
    with pytest.raises(GoogleValidationError):
        await mail.label(["m1"], add=["Missing"])
    assert calls.await_count == 0


async def test_label_lookup_is_cached_in_the_plugin_cache(monkeypatch, google_context_installed):
    calls = AsyncMock(return_value=[{"id": "Label_1", "name": "Projects", "type": "USER"}])
    monkeypatch.setattr(mail, "gmail_request", calls)
    assert await mail.list_labels() == [{"name": "Projects", "type": "USER"}]
    assert await mail.list_labels() == [{"name": "Projects", "type": "USER"}]
    assert calls.await_count == 1
    cache = context().cache
    assert cache.root == google_context_installed / "cache" / "google"
    assert (cache.root / "google.labels.json").is_file()
    assert cache.get("google.labels") == {
        "labels": [{"id": "Label_1", "name": "Projects", "type": "USER"}]
    }
    ttl = datetime.fromisoformat(
        json.loads((cache.root / "google.labels.json").read_text())["expires"]
    ) - datetime.now(UTC)
    assert timedelta(hours=23) < ttl <= timedelta(hours=24)


async def test_label_rejects_empty_or_duplicate_inputs(monkeypatch):
    with pytest.raises(GoogleValidationError):
        await mail.label(["m1"])
    with pytest.raises(GoogleValidationError):
        await mail.label(["m1", "m1"], add=["Projects"])


async def test_warm_label_cache_works_without_read_policy(monkeypatch, policy):
    calls = AsyncMock(return_value=None)
    monkeypatch.setattr(mail, "gmail_request", calls)
    _warm_labels([{"id": "Label_1", "name": "Projects", "type": "USER"}])
    policy({"google": {"read": {"enabled": False}, "write": {"enabled": True}}})
    result = await mail.label(["m1"], add=["Projects"])
    assert result == {"count": 1, "complete": True}
    assert calls.await_args.args[0] == "batch_modify"


async def test_malformed_label_cache_refreshes_before_resolution(monkeypatch, policy):
    calls = AsyncMock(
        side_effect=[
            [{"id": "Label_1", "name": "Projects", "type": "USER"}],
            None,
        ]
    )
    monkeypatch.setattr(mail, "gmail_request", calls)
    _warm_labels([{"id": "", "name": "Projects", "type": "USER"}])
    policy({"google": {"read": {"enabled": True}, "write": {"enabled": True}}})
    await mail.label(["m1"], add=["Projects"])
    assert [call.args[0] for call in calls.await_args_list] == ["labels", "batch_modify"]


async def test_oversized_batch_rejects_before_write_policy(monkeypatch):
    calls = AsyncMock(return_value=None)
    monkeypatch.setattr(mail, "gmail_request", calls)
    monkeypatch.setattr(mail, "require_write", lambda: (_ for _ in ()).throw(AssertionError()))
    with pytest.raises(GoogleValidationError):
        await mail.archive(["x" * 256] * 500)
    assert calls.await_count == 0


async def test_exact_500_ids_are_accepted(monkeypatch, policy):
    calls = AsyncMock(return_value=None)
    monkeypatch.setattr(mail, "gmail_request", calls)
    policy({"google": {"write": {"enabled": True}}})
    result = await mail.archive([f"m{i}" for i in range(500)])
    assert result == {"count": 500, "complete": True}
    assert calls.await_count == 1


async def test_batch_response_rejects_unexpected_payload(monkeypatch):
    async def fake_json(*args, **kwargs):
        return {"unexpected": True}

    monkeypatch.setattr(mail, "google_json", fake_json)
    with pytest.raises(GoogleTransportError):
        await mail.gmail_request(
            "batch_modify", {"ids": ["m1"], "addLabelIds": [], "removeLabelIds": []}, "t"
        )
