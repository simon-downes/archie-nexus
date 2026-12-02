"""Issue links: link types, and creating a link whose direction is verified on read-back.

A link reads "<issue_key> <relation> <other_key>", where the relation is a link type's name
(meaning its outward phrase) or one of its phrases ("blocks", "is blocked by"). The read side
of Jira's API is documented (an ``outwardIssue`` entry reads with ``type.outward``); on the
write side Atlassian's docs contradict what Jira Cloud does, so every new link is read back
and, if Jira stored it the other way round, removed again.
"""

from __future__ import annotations

import re
from typing import Any

from archie_agent.exec.plugin import tool

from .client import JiraResponseError, JiraTransportError, jira_client
from .formatting import link, text
from .issues import JiraInputError, JiraMutationIndeterminateError, _issue_project
from .policy import JiraValidationError, require_read, require_write
from .policy import issue_key as validate_issue_key

_MAX_RELATION = 200
_LINK_ID = re.compile(r"^[1-9][0-9]{0,18}$")


async def _link_types(client: Any) -> list[dict]:
    data = await client.request("GET", "/issueLinkType")
    values = data.get("issueLinkTypes") if isinstance(data, dict) else None
    if not isinstance(values, list):
        raise JiraResponseError("Jira returned malformed link types")
    return [
        {
            "id": str(item["id"]),
            "name": str(item["name"]),
            "outward": str(item.get("outward") or ""),
            "inward": str(item.get("inward") or ""),
        }
        for item in values
        if isinstance(item, dict) and item.get("id") and item.get("name")
    ]


def _symmetric(link_type: dict) -> bool:
    return link_type["outward"].casefold() == link_type["inward"].casefold()


def _resolve(types: list[dict], relation: str) -> tuple[dict, str]:
    """Return the one type ``relation`` names and the end it reads from: outward or inward."""
    needle = relation.strip().casefold()
    matches: dict[str, tuple[dict, str]] = {}
    for item in types:
        if needle in {item["name"].casefold(), item["outward"].casefold()}:
            matches.setdefault(item["id"], (item, "outward"))
        elif needle == item["inward"].casefold():
            matches.setdefault(item["id"], (item, "inward"))
    if not matches:
        raise JiraInputError(
            "relation matches no link type name or phrase; use jira.list_link_types"
        )
    if len(matches) > 1:
        names = ", ".join(sorted(item["name"] for item, _ in matches.values()))
        raise JiraInputError(
            f"relation matches several link types ({names}); pass a type name, which reads as "
            "its outward phrase, swapping the keys if you meant the inward one"
        )
    return next(iter(matches.values()))


def _require_current(data: Any, key: str) -> None:
    """Fail when Jira answered for ``key`` with another key: the issue was moved.

    Jira resolves an old key to the moved issue, whose project the write scope never saw.
    """
    current = str(data.get("key") or "").upper() if isinstance(data, dict) else ""
    if not current:
        raise JiraResponseError("Jira returned malformed issue details")
    if current != key:
        raise JiraInputError(f"{key} is now {current}; use the current key")


async def _issue_links(client: Any, key: str) -> list[dict]:
    data = await client.request("GET", f"/issue/{key}?fields=issuelinks")
    _require_current(data, key)
    fields = data.get("fields")
    entries = fields.get("issuelinks") if isinstance(fields, dict) else None
    if not isinstance(entries, list):
        raise JiraResponseError("Jira returned malformed issue links")
    return [entry for entry in entries if isinstance(entry, dict)]


def _compare(entry: dict, link_type: dict, direction: str, other: str) -> str | None:
    """``"same"`` or ``"opposite"`` when ``entry`` links to ``other`` with ``link_type``."""
    entry_type = entry.get("type")
    if not isinstance(entry_type, dict) or str(entry_type.get("id")) != link_type["id"]:
        return None
    for side, end in (("outwardIssue", "outward"), ("inwardIssue", "inward")):
        issue = entry.get(side)
        if isinstance(issue, dict) and str(issue.get("key", "")).upper() == other:
            return "same" if end == direction or _symmetric(link_type) else "opposite"
    return None


def _result(entry: dict, created: bool) -> dict:
    item = link(entry)
    if item is None:
        raise JiraResponseError("Jira returned a malformed issue link")
    return {**item, "created": created}


@tool(namespace="jira")
async def list_link_types() -> list[dict]:
    """List the site's issue link types with their outward and inward phrases."""
    require_read()
    async with jira_client() as client:
        return await _link_types(client)


@tool(namespace="jira")
async def link_issues(issue_key: str, relation: str, other_key: str) -> dict:
    """Link two issues so that "issue_key <relation> other_key" reads true, then verify it."""
    key, other = validate_issue_key(issue_key), validate_issue_key(other_key)
    if key == other:
        raise JiraInputError("an issue cannot be linked to itself")
    if not isinstance(relation, str) or not relation.strip() or len(relation) > _MAX_RELATION:
        raise JiraInputError(f"relation must be 1-{_MAX_RELATION} characters and not blank")
    require_write(_issue_project(key))
    require_write(_issue_project(other))
    unverified = f"Link between {key} and {other} may have been created; verify with jira.get_issue"
    # Each phase gets its own client and so its own 60 s budget: one budget over every
    # request could expire after the POST and surface as a bare TimeoutError.
    async with jira_client() as client:
        link_type, direction = _resolve(await _link_types(client), relation)
        before = await _issue_links(client, key)
        _require_current(await client.request("GET", f"/issue/{other}?fields=summary"), other)
    for entry in before:
        found = _compare(entry, link_type, direction, other)
        if found == "same":
            return _result(entry, created=False)
        if found == "opposite":
            raise JiraInputError(
                f"{key} already has the opposite {link_type['name']} link with {other} "
                f"(link {entry.get('id')}); remove it with jira.unlink_issues first"
            )
    # Observed on Jira Cloud (plan 102): the outward phrase reads from inwardIssue, the
    # opposite of Atlassian's reference, which calls outwardIssue the "from" issue.
    source, target = (key, other) if direction == "outward" else (other, key)
    payload = {
        "type": {"id": link_type["id"]},
        "inwardIssue": {"key": source},
        "outwardIssue": {"key": target},
    }
    try:
        async with jira_client() as client:
            await client.request("POST", "/issueLink", json=payload)
    except JiraTransportError as exc:
        if exc.transmitted:
            raise JiraMutationIndeterminateError(unverified) from exc
        raise
    except TimeoutError as exc:
        raise JiraMutationIndeterminateError(unverified) from exc
    seen = {str(entry.get("id")) for entry in before}
    try:
        async with jira_client() as client:
            after = await _issue_links(client, key)
    except Exception as exc:
        raise JiraMutationIndeterminateError(unverified) from exc
    reversed_ids = []
    for entry in after:
        if str(entry.get("id")) in seen:
            continue
        found = _compare(entry, link_type, direction, other)
        if found == "same":
            return _result(entry, created=True)
        if found == "opposite":
            reversed_ids.append(str(entry.get("id")))
    if not reversed_ids:
        raise JiraMutationIndeterminateError(unverified)
    link_id = reversed_ids[0]
    try:
        if not _LINK_ID.fullmatch(link_id):
            raise JiraResponseError("Jira returned a malformed link id")
        async with jira_client() as client:
            await client.request("DELETE", f"/issueLink/{link_id}")
    except Exception as exc:
        raise JiraMutationIndeterminateError(
            f"Jira stored the {key}/{other} link reversed (link {link_id}) and removing "
            "it failed; remove it with jira.unlink_issues"
        ) from exc
    raise JiraResponseError("Jira stored the link reversed; it was removed")


@tool(namespace="jira")
async def unlink_issues(link_id: str) -> dict:
    """Remove one issue link by the id shown in an issue's ``links``."""
    if isinstance(link_id, int) and not isinstance(link_id, bool):
        link_id = str(link_id)
    if not isinstance(link_id, str) or not _LINK_ID.fullmatch(link_id):
        raise JiraInputError("link_id must be a numeric Jira issue link id")
    require_write()
    async with jira_client() as client:
        data = await client.request("GET", f"/issueLink/{link_id}")
        if not isinstance(data, dict) or not isinstance(data.get("type"), dict):
            raise JiraResponseError("Jira returned a malformed issue link")
        try:
            keys = sorted(
                validate_issue_key(end.get("key") if isinstance(end, dict) else None)
                for end in (data.get("inwardIssue"), data.get("outwardIssue"))
            )
        except JiraValidationError as exc:
            raise JiraResponseError("Jira returned a malformed issue link") from exc
        for key in keys:
            require_write(_issue_project(key))
        try:
            await client.request("DELETE", f"/issueLink/{link_id}")
        except JiraTransportError as exc:
            if exc.transmitted:
                raise JiraMutationIndeterminateError(
                    f"Removing link {link_id} may have succeeded; verify with jira.get_issue"
                ) from exc
            raise
    return {"id": link_id, "type": text(data["type"].get("name")), "issues": keys}
