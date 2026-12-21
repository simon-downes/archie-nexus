"""Render Slack Block Kit blocks and legacy attachments to plain text.

Most messages carry everything in ``text``; third-party tools often put the content in
blocks or attachments instead and leave ``text`` as a short fallback. ``structured_text``
returns only what those add: ``rich_text`` blocks and link unfurls are rendered only when
``text`` is empty, and segments that repeat ``text`` are dropped.
"""

from __future__ import annotations

from typing import Any

MAX_STRUCTURED_TEXT = 40_000


def _string(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _text_object(value: Any) -> str | None:
    """The text of a ``plain_text``/``mrkdwn`` composition object."""
    return _string(value.get("text")) if isinstance(value, dict) else None


def _inline(elements: Any) -> str:
    if not isinstance(elements, list):
        return ""
    parts: list[str] = []
    for element in elements:
        if not isinstance(element, dict):
            continue
        kind = element.get("type")
        if kind == "text":
            parts.append(element.get("text") if isinstance(element.get("text"), str) else "")
        elif kind == "link" and isinstance(element.get("url"), str):
            label = _string(element.get("text"))
            parts.append(f"<{element['url']}|{label}>" if label else element["url"])
        elif kind == "user" and isinstance(element.get("user_id"), str):
            parts.append(f"<@{element['user_id']}>")
        elif kind == "channel" and isinstance(element.get("channel_id"), str):
            parts.append(f"<#{element['channel_id']}>")
        elif kind == "usergroup" and isinstance(element.get("usergroup_id"), str):
            parts.append(f"<!subteam^{element['usergroup_id']}>")
        elif kind == "emoji" and isinstance(element.get("name"), str):
            parts.append(f":{element['name']}:")
        elif kind == "broadcast" and isinstance(element.get("range"), str):
            parts.append(f"@{element['range']}")
        elif kind == "date" and isinstance(element.get("fallback"), str):
            parts.append(element["fallback"])
    return "".join(parts)


def _rich_text(block: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    elements = block.get("elements")
    for element in elements if isinstance(elements, list) else []:
        if not isinstance(element, dict):
            continue
        kind = element.get("type")
        if kind == "rich_text_section":
            lines.append(_inline(element.get("elements")))
        elif kind == "rich_text_quote":
            quoted = _inline(element.get("elements"))
            lines.append("\n".join(f"> {line}" for line in quoted.split("\n")))
        elif kind == "rich_text_preformatted":
            lines.append(f"```\n{_inline(element.get('elements'))}\n```")
        elif kind == "rich_text_list":
            indent = element.get("indent")
            pad = "  " * indent if isinstance(indent, int) and 0 < indent <= 8 else ""
            ordered = element.get("style") == "ordered"
            items = element.get("elements")
            for number, item in enumerate(items if isinstance(items, list) else [], 1):
                if isinstance(item, dict):
                    marker = f"{number}." if ordered else "-"
                    lines.append(f"{pad}{marker} {_inline(item.get('elements'))}")
    rendered = "\n".join(line for line in lines if line.strip())
    return [rendered] if rendered.strip() else []


def _block(block: Any, *, text_empty: bool) -> list[str]:
    if not isinstance(block, dict):
        return []
    kind = block.get("type")
    if kind == "header":
        return [value for value in [_text_object(block.get("text"))] if value]
    if kind == "section":
        segments = [_text_object(block.get("text"))]
        fields = block.get("fields")
        if isinstance(fields, list):
            segments += [_text_object(field) for field in fields]
        return [value for value in segments if value]
    if kind == "context":
        elements = block.get("elements")
        texts = [_text_object(item) for item in elements] if isinstance(elements, list) else []
        joined = " ".join(value for value in texts if value)
        return [joined] if joined else []
    if kind == "markdown":
        value = _string(block.get("text"))
        return [value] if value else []
    if kind == "divider":
        return ["---"]
    if kind == "image":
        label = _text_object(block.get("title")) or _string(block.get("alt_text"))
        return [f"[image: {label}]"] if label else []
    if kind == "rich_text" and text_empty:
        return _rich_text(block)
    return []


def _blocks(blocks: Any, *, text_empty: bool) -> list[str]:
    if not isinstance(blocks, list):
        return []
    return [segment for block in blocks for segment in _block(block, text_empty=text_empty)]


def _attachment(attachment: Any, *, text_empty: bool) -> list[str]:
    if not isinstance(attachment, dict):
        return []
    # Link previews repeat a URL already in ``text``; render them only when text is empty.
    # Shared (forwarded) messages also carry ``from_url`` but are new content, so keep them.
    shared = attachment.get("is_share") is True or attachment.get("is_msg_unfurl") is True
    is_preview = attachment.get("from_url") or attachment.get("original_url")
    if is_preview and not shared and not text_empty:
        return []
    segments: list[str] = []
    for key in ("pretext", "author_name"):
        if value := _string(attachment.get(key)):
            segments.append(value)
    if title := _string(attachment.get("title")):
        link = _string(attachment.get("title_link"))
        segments.append(f"<{link}|{title}>" if link else title)
    if value := _string(attachment.get("text")):
        segments.append(value)
    fields = attachment.get("fields")
    for field in fields if isinstance(fields, list) else []:
        if not isinstance(field, dict):
            continue
        name, value = _string(field.get("title")), _string(field.get("value"))
        if name and value:
            segments.append(f"{name}: {value}")
        elif name or value:
            segments.append(name or value)
    segments += _blocks(attachment.get("blocks"), text_empty=text_empty)
    # A shared message's own blocks; its rich_text repeats the attachment's text when present.
    message_blocks = attachment.get("message_blocks")
    for item in message_blocks if isinstance(message_blocks, list) else []:
        message = item.get("message") if isinstance(item, dict) else None
        if isinstance(message, dict):
            own_text_empty = _string(attachment.get("text")) is None
            segments += _blocks(message.get("blocks"), text_empty=own_text_empty)
    if value := _string(attachment.get("footer")):
        segments.append(value)
    if not segments and (value := _string(attachment.get("fallback"))):
        segments.append(value)
    return segments


def structured_text(record: dict[str, Any]) -> str | None:
    """Text from a message's blocks and attachments that ``text`` doesn't already carry.

    Returns ``None`` when nothing renders. Unknown or malformed blocks are skipped, and the
    result is capped at ``MAX_STRUCTURED_TEXT`` characters.
    """
    text = record.get("text")
    text = text.strip() if isinstance(text, str) else ""
    text_empty = not text
    segments = _blocks(record.get("blocks"), text_empty=text_empty)
    attachments = record.get("attachments")
    for attachment in attachments if isinstance(attachments, list) else []:
        segments += _attachment(attachment, text_empty=text_empty)
    kept = [segment for segment in segments if segment.strip() and segment.strip() != text]
    if not kept or all(segment == "---" for segment in kept):
        return None
    return "\n".join(kept)[:MAX_STRUCTURED_TEXT]
