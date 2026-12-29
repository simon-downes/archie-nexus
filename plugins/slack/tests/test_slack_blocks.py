"""Structured text and file lists in Slack history and thread projections."""

from unittest.mock import AsyncMock, patch

import pytest
from archie_plugins.slack.blocks import MAX_STRUCTURED_TEXT, structured_text
from archie_plugins.slack.errors import SlackResponseError
from archie_plugins.slack.messages import messages
from archie_plugins.slack.thread import thread


def _mrkdwn(text):
    return {"type": "mrkdwn", "text": text}


def _plain(text):
    return {"type": "plain_text", "text": text}


def _rich(*elements):
    return {
        "type": "rich_text",
        "elements": [{"type": "rich_text_section", "elements": list(elements)}],
    }


async def _history(*records):
    payload = {"ok": True, "messages": list(records)}
    with patch("archie_plugins.slack.messages.api_call", new=AsyncMock(return_value=payload)):
        return await messages("C1")


async def test_history_renders_bot_blocks_in_order():
    record = {
        "ts": "1.000000",
        "text": "Monitor alert",
        "blocks": [
            {"type": "header", "text": _plain("CPU high on web-1")},
            {
                "type": "section",
                "text": _mrkdwn("*Status:* Triggered"),
                "fields": [_mrkdwn("*Host:* web-1"), _mrkdwn("*Value:* 97%")],
            },
            {"type": "divider"},
            {"type": "context", "elements": [_mrkdwn("Datadog"), {"type": "image"}, _plain("now")]},
            {"type": "actions", "elements": [{"type": "button", "text": _plain("Ack")}]},
        ],
    }
    [item] = await _history(record)
    assert item["text"] == "Monitor alert"
    assert item["structured_text"] == (
        "CPU high on web-1\n*Status:* Triggered\n*Host:* web-1\n*Value:* 97%\n---\nDatadog now"
    )
    assert item["files"] == []


async def test_ordinary_user_message_has_no_structured_text():
    record = {
        "ts": "1.000000",
        "text": "hi there",
        "blocks": [_rich({"type": "text", "text": "hi there"})],
    }
    [item] = await _history(record)
    assert item["structured_text"] is None


async def test_rich_text_renders_when_text_is_missing():
    block = {
        "type": "rich_text",
        "elements": [
            {
                "type": "rich_text_section",
                "elements": [
                    {"type": "text", "text": "Hi "},
                    {"type": "user", "user_id": "U1"},
                    {"type": "text", "text": " see "},
                    {"type": "link", "url": "https://x.example", "text": "docs"},
                    {"type": "text", "text": " in "},
                    {"type": "channel", "channel_id": "C9"},
                    {"type": "text", "text": " "},
                    {"type": "emoji", "name": "tada"},
                    {"type": "text", "text": " "},
                    {"type": "broadcast", "range": "here"},
                    {"type": "text", "text": " "},
                    {"type": "usergroup", "usergroup_id": "S1"},
                ],
            },
            {
                "type": "rich_text_list",
                "style": "ordered",
                "elements": [
                    {"type": "rich_text_section", "elements": [{"type": "text", "text": "one"}]},
                    {"type": "rich_text_section", "elements": [{"type": "text", "text": "two"}]},
                ],
            },
            {
                "type": "rich_text_list",
                "style": "bullet",
                "indent": 1,
                "elements": [
                    {"type": "rich_text_section", "elements": [{"type": "text", "text": "sub"}]}
                ],
            },
            {"type": "rich_text_quote", "elements": [{"type": "text", "text": "a\nb"}]},
            {"type": "rich_text_preformatted", "elements": [{"type": "text", "text": "x = 1"}]},
        ],
    }
    [item] = await _history({"ts": "1.000000", "blocks": [block]})
    assert item["text"] == ""
    assert item["structured_text"] == (
        "Hi <@U1> see <https://x.example|docs> in <#C9> :tada: @here <!subteam^S1>\n"
        "1. one\n2. two\n  - sub\n> a\n> b\n```\nx = 1\n```"
    )


async def test_null_text_is_empty_and_other_non_strings_still_fail():
    [item] = await _history(
        {"ts": "1.000000", "text": None, "blocks": [{"type": "markdown", "text": "**hi**"}]}
    )
    assert item["text"] == ""
    assert item["structured_text"] == "**hi**"
    with pytest.raises(SlackResponseError):
        await _history({"ts": "1.000000", "text": 5})


async def test_attachments_render_like_alert_bots_post_them():
    record = {
        "ts": "1.000000",
        "text": "",
        "attachments": [
            {
                "pretext": "New alert",
                "author_name": "PagerDuty",
                "title": "INC-42 Database down",
                "title_link": "https://pd.example/INC-42",
                "text": "Primary is unreachable",
                "fields": [
                    {"title": "Severity", "value": "P1"},
                    {"title": "Service"},
                    "bad",
                ],
                "blocks": [{"type": "section", "text": _mrkdwn("Runbook: see wiki")}],
                "footer": "PagerDuty bot",
                "fallback": "ignored when other fields render",
            },
            {"fallback": "Only a fallback"},
        ],
    }
    [item] = await _history(record)
    assert item["structured_text"] == (
        "New alert\nPagerDuty\n<https://pd.example/INC-42|INC-42 Database down>\n"
        "Primary is unreachable\nSeverity: P1\nService\nRunbook: see wiki\nPagerDuty bot\n"
        "Only a fallback"
    )


async def test_link_unfurls_render_only_without_text():
    unfurl = {"from_url": "https://x.example", "original_url": "https://x.example", "title": "X"}
    [with_text] = await _history(
        {"ts": "1.000000", "text": "see https://x.example", "attachments": [unfurl]}
    )
    [without_text] = await _history({"ts": "1.000000", "text": "", "attachments": [unfurl]})
    assert with_text["structured_text"] is None
    assert without_text["structured_text"] == "X"


async def test_shared_messages_render_even_with_a_comment():
    shared = {
        "is_share": True,
        "from_url": "https://acme.slack.com/archives/C2/p1712345678000001",
        "author_name": "Datadog",
        "text": "",
        "message_blocks": [
            {
                "message": {
                    "blocks": [
                        {"type": "header", "text": _plain("CPU high on web-1")},
                        _rich({"type": "text", "text": "body from rich text"}),
                    ]
                }
            },
            "bad",
        ],
    }
    [item] = await _history({"ts": "1.000000", "text": "FYI", "attachments": [shared]})
    assert item["structured_text"] == "Datadog\nCPU high on web-1\nbody from rich text"


def test_segments_repeating_text_are_dropped():
    record = {
        "text": "Deploy finished",
        "blocks": [
            {"type": "section", "text": _mrkdwn("Deploy finished")},
            {"type": "divider"},
        ],
    }
    assert structured_text(record) is None
    record["blocks"].append({"type": "context", "elements": [_mrkdwn("by CI")]})
    assert structured_text(record) == "---\nby CI"


@pytest.mark.parametrize(
    "blocks",
    [
        ["not a block", None, 5],
        [{"type": "unknown_future_block", "text": _mrkdwn("x")}],
        [{"type": "header", "text": "not an object"}],
        [{"type": "section", "text": None, "fields": "not a list"}],
        [{"type": "context", "elements": None}],
        [{"type": "rich_text", "elements": ["bad", {"type": "rich_text_section", "elements": 3}]}],
        [{"type": "image"}],
        "not a list",
    ],
)
def test_malformed_blocks_are_skipped(blocks):
    assert structured_text({"text": "", "blocks": blocks, "attachments": [None, 3]}) is None


def test_image_block_uses_title_then_alt_text():
    record = {
        "text": "",
        "blocks": [
            {"type": "image", "title": _plain("Graph"), "alt_text": "cpu graph"},
            {"type": "image", "alt_text": "cpu graph"},
        ],
    }
    assert structured_text(record) == "[image: Graph]\n[image: cpu graph]"


def test_structured_text_is_capped():
    record = {"text": "", "blocks": [{"type": "markdown", "text": "m" * 50_000}]}
    assert len(structured_text(record)) == MAX_STRUCTURED_TEXT == 40_000


async def test_history_lists_attached_files_without_download_urls():
    file = {
        "id": "F0123ABCDE",
        "name": "report.pdf",
        "title": "Report",
        "mimetype": "application/pdf",
        "filetype": "pdf",
        "size": 10,
        "mode": "hosted",
        "url_private": "https://files.slack.com/files-pri/T1-F0123ABCDE/report.pdf",
        "url_private_download": "https://files.slack.com/files-pri/T1-F0123ABCDE/download/report.pdf",
        "permalink": "https://acme.slack.com/files/U1/F0123ABCDE/report.pdf",
    }
    record = {
        "ts": "1.000000",
        "text": "here",
        "files": [file, {"no": "id"}] + [dict(file, id=f"F{i:09d}") for i in range(24)],
    }
    [item] = await _history(record)
    assert len(item["files"]) == 20
    assert item["files"][0] == {
        "id": "F0123ABCDE",
        "name": "report.pdf",
        "title": "Report",
        "mimetype": "application/pdf",
        "filetype": "pdf",
        "size": 10,
        "mode": "hosted",
        "permalink": "https://acme.slack.com/files/U1/F0123ABCDE/report.pdf",
    }
    assert "url_private" not in str(item["files"])


async def test_thread_items_carry_structured_text_and_files():
    payload = {
        "ok": True,
        "messages": [
            {
                "ts": "1.000000",
                "text": "",
                "blocks": [{"type": "header", "text": _plain("Build failed")}],
            },
            {
                "ts": "2.000000",
                "text": "log attached",
                "files": [{"id": "F0123ABCDE", "name": "log.txt"}],
            },
        ],
    }
    with patch("archie_plugins.slack.thread.api_call", new=AsyncMock(return_value=payload)):
        parent, reply = await thread("C1", "1.000000")
    assert parent["structured_text"] == "Build failed"
    assert parent["files"] == []
    assert reply["structured_text"] is None
    assert [f["id"] for f in reply["files"]] == ["F0123ABCDE"]
