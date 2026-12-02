"""Issue reads, comments, users, and guarded Jira mutations."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

from archie_agent.exec.plugin import ToolError, tool

from .adf import adf_to_markdown, markdown_to_adf
from .client import JiraResponseError, JiraTransportError, jira_client
from .formatting import attachment, comment, gmt, issue_fields, link
from .policy import JiraValidationError, policies, project_key, require_read, require_write
from .policy import issue_key as validate_issue_key

_MAX_TEXT = 8000
# Jira Cloud rejects descriptions and comments over 32,767 characters.
_MAX_BODY = 32767


class JiraMutationIndeterminateError(ToolError):
    pass


class JiraInputError(ToolError):
    pass


def _issue_project(key: str) -> str:
    return validate_issue_key(key).rsplit("-", 1)[0]


def _check_description(description: str | None) -> None:
    if description is not None and (
        not isinstance(description, str) or len(description) > _MAX_BODY
    ):
        raise JiraInputError(f"description must be at most {_MAX_BODY} characters")


def _ensure_limit(limit: int, maximum: int = 100) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= maximum:
        raise JiraInputError(f"limit must be 1-{maximum}")


def _detail(
    data: dict, comments: list[dict] | None = None, attachments: list[dict] | None = None
) -> dict:
    result = issue_fields(data)
    reporter = (data.get("fields") or {}).get("reporter") or {}
    result["reported_by"] = reporter.get("displayName")
    description = (data.get("fields") or {}).get("description")
    result["description"] = adf_to_markdown(description) if description else None
    result["comments"] = comments or []
    result["attachments"] = attachments or []
    result["links"] = _links((data.get("fields") or {}).get("issuelinks"))
    return result


_MAX_LINKS = 100


def _links(entries: Any) -> list[dict]:
    """Readable links, without those whose other issue is outside the read scope."""
    if not isinstance(entries, list):
        return []
    scope = policies()[0]["scope"]
    result = []
    for entry in entries:
        item = link(entry)
        if item is None:
            continue
        try:
            project = _issue_project(item["key"])
        except JiraValidationError:
            continue
        if scope is not None and project not in scope:
            continue
        result.append(item)
        if len(result) == _MAX_LINKS:
            break
    return result


@tool(namespace="jira")
async def get_issue(issue_key: str) -> dict:
    """Get bounded issue details without comments."""
    key = validate_issue_key(issue_key)
    require_read(_issue_project(key))
    async with jira_client() as client:
        data = await client.request("GET", f"/issue/{key}?fields=*all")
    if not isinstance(data, dict) or not data.get("key") or not data.get("id"):
        raise JiraResponseError("Jira returned malformed issue details")
    fields = data.get("fields") or {}
    comments = (
        fields.get("comment", {}).get("comments")
        if isinstance(fields.get("comment"), dict)
        else None
    )
    attachments = fields.get("attachment")
    async with jira_client() as client:
        if not isinstance(comments, list):
            comment_data = await client.request(
                "GET", f"/issue/{key}/comment?startAt=0&maxResults=50&orderBy=-created"
            )
            comments = comment_data.get("comments", []) if isinstance(comment_data, dict) else []
        if not isinstance(attachments, list):
            attachment_data = await client.request("GET", f"/issue/{key}?fields=attachment")
            attachments = (
                (attachment_data.get("fields") or {}).get("attachment", [])
                if isinstance(attachment_data, dict)
                else []
            )
    normalized_comments = [item for item in comments if isinstance(item, dict)]
    normalized_comments.sort(key=lambda item: item.get("created") or "", reverse=True)
    return _detail(
        data,
        [comment(item) for item in normalized_comments[:50]],
        [attachment(item) for item in attachments if isinstance(item, dict)],
    )


_PAGE = 50
# Jira Cloud user searches only look at the first 1,000 users.
_USER_WINDOW = 1000
# Atlassian account IDs: 24 hex characters (older accounts) or ``<digits>:<uuid>``.
_ACCOUNT_ID = re.compile(
    r"^(?:[0-9a-f]{24}|[0-9]{1,10}:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$"
)
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _human_users(data: Any, what: str) -> list[dict]:
    if not isinstance(data, list):
        raise JiraResponseError(f"Jira returned malformed {what}")
    return [x for x in data if isinstance(x, dict) and x.get("accountType") != "app"]


@tool(namespace="jira")
async def search_users(query: str, limit: int = 20, project: str | None = None) -> list[dict]:
    """Find bounded active Jira user candidates without choosing one.

    With ``project``, only users who can be assigned issues in that project are returned.
    """
    if not isinstance(query, str) or not 1 <= len(query) <= 200:
        raise JiraInputError("query must be 1-200 characters")
    _ensure_limit(limit, 50)
    key = project_key(project) if project is not None else None
    require_read(key)
    result: list[dict] = []
    start = 0
    async with jira_client() as client:
        while len(result) < limit and start < _USER_WINDOW:
            params: dict[str, Any] = {"query": query, "startAt": start, "maxResults": _PAGE}
            if key:
                # The assignable search pages before filtering, so a short page is not the end;
                # an empty page is the only stop signal it gives.
                params["project"] = key
                path = f"/user/assignable/search?{urlencode(params)}"
            else:
                path = f"/user/search?{urlencode(params)}"
            data = await client.request("GET", path)
            users = _human_users(data, "users")
            result.extend(
                {
                    "account_id": x.get("accountId"),
                    "display_name": str(x.get("displayName", ""))[:200],
                    "email": str(x.get("emailAddress", ""))[:320],
                }
                for x in users
                if x.get("active", True) is not False
            )
            if not data or (not key and len(data) < _PAGE):
                break
            start += _PAGE
    return result[:limit]


async def _resolve_assignee(
    client: Any, value: str | None, project: str, issue_key: str | None = None
) -> dict | None:
    """Resolve ``value`` to exactly one user assignable in ``project`` (or on ``issue_key``)."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise JiraInputError("assignee must be 1-200 characters")
    value = value.strip()
    require_write(project)
    params: dict[str, Any] = {"maxResults": _PAGE}
    params.update({"issueKey": issue_key} if issue_key else {"project": project})
    by_account = bool(_ACCOUNT_ID.fullmatch(value))
    params["accountId" if by_account else "query"] = value
    data = await client.request("GET", f"/user/assignable/search?{urlencode(params)}")
    candidates = [
        item
        for item in _human_users(data, "assignee candidates")
        if item.get("active", True) is not False
    ]
    needle = value.casefold()
    exact = [
        item
        for item in candidates
        if needle
        in {
            str(item.get("accountId", "")).casefold(),
            str(item.get("displayName", "")).casefold(),
            str(item.get("name", "")).casefold(),
            str(item.get("username", "")).casefold(),
            str(item.get("emailAddress", "")).casefold(),
        }
    ]
    if not exact and _EMAIL.fullmatch(value) and len(candidates) == 1:
        # Jira matches the query against email server-side even when profile privacy hides
        # ``emailAddress`` from the response; accept a single such match.
        if not candidates[0].get("emailAddress"):
            exact = candidates
    if len(exact) != 1:
        found = "several users match" if exact else "no assignable user matches"
        raise JiraInputError(
            f"assignee is unavailable or ambiguous ({found}); "
            "use jira.search_users and pass the account_id"
        )
    if not exact[0].get("accountId"):
        raise JiraResponseError("Jira returned malformed assignee candidate")
    return {"accountId": exact[0]["accountId"]}


async def _mutate_issue(issue_key: str, method: str, path: str, **kwargs: Any) -> dict:
    key = validate_issue_key(issue_key)
    require_write(_issue_project(key))
    async with jira_client() as client:
        try:
            await client.request(method, path, **kwargs)
        except JiraTransportError as exc:
            if exc.transmitted:
                raise JiraMutationIndeterminateError(
                    f"Mutation for {key} may have succeeded; verify with jira.get_issue"
                ) from exc
            raise
        try:
            data = await client.request("GET", f"/issue/{key}")
        except Exception as exc:
            raise JiraMutationIndeterminateError(
                f"Mutation for {key} may have succeeded; verify with jira.get_issue"
            ) from exc
    if not isinstance(data, dict):
        raise JiraMutationIndeterminateError(
            f"Mutation for {key} may have succeeded; verify with jira.get_issue"
        )
    return _detail(data)


@tool(namespace="jira")
async def create_issue(
    project: str,
    summary: str,
    type: str = "Task",
    description: str | None = None,
    labels: list[str] | None = None,
    status: str | None = None,
    assignee: str | None = None,
    parent: str | None = None,
    priority: str | None = None,
) -> dict:
    """Create an issue, optionally applying an exact post-create transition."""
    key = project_key(project)
    if not isinstance(summary, str) or not 1 <= len(summary.strip()) <= _MAX_TEXT:
        raise JiraInputError("summary must be 1-8000 characters")
    if not isinstance(type, str) or not type.strip():
        raise JiraInputError("type must not be empty")
    _check_description(description)
    if status is not None and (not isinstance(status, str) or not status.strip()):
        raise JiraInputError("status must not be empty")
    require_write(key)
    payload = {
        "fields": {
            "project": {"key": key},
            "summary": summary,
            "issuetype": {"name": type},
            **(
                {"description": markdown_to_adf(description)}
                if description and description.strip()
                else {}
            ),
            **({"labels": labels} if labels is not None else {}),
            **({"parent": {"key": validate_issue_key(parent)}} if parent else {}),
            **({"priority": {"name": priority}} if priority else {}),
        }
    }
    async with jira_client() as client:
        resolved_assignee = await _resolve_assignee(client, assignee, key)
        if resolved_assignee:
            payload["fields"]["assignee"] = resolved_assignee
        try:
            data = await client.request("POST", "/issue", json=payload)
        except Exception:
            raise
        created = data.get("key") if isinstance(data, dict) else None
        if not created:
            raise JiraResponseError("Jira returned malformed issue creation response")
        if status is None:
            return {"key": created, "id": data.get("id")}
        try:
            available = await client.request("GET", f"/issue/{created}/transitions")
            matches = [
                item
                for item in available.get("transitions", [])
                if item.get("name", "").casefold() == status.casefold()
            ]
            if len(matches) != 1:
                raise JiraInputError("Transition is unavailable or ambiguous")
            await client.request(
                "POST",
                f"/issue/{created}/transitions",
                json={"transition": {"id": matches[0]["id"]}},
            )
            result = await client.request("GET", f"/issue/{created}")
        except JiraInputError:
            raise JiraMutationIndeterminateError(
                f"Issue {created} was created but requested status was not applied; verify with jira.get_issue"
            ) from None
        except Exception as exc:
            raise JiraMutationIndeterminateError(
                f"Issue {created} was created but follow-up status is indeterminate; verify with jira.get_issue"
            ) from exc
    if not isinstance(result, dict):
        raise JiraMutationIndeterminateError(
            f"Issue {created} was created but verification failed; verify with jira.get_issue"
        )
    return _detail(result)


@tool(namespace="jira")
async def update_issue(
    issue_key: str,
    summary: str | None = None,
    description: str | None = None,
    labels: list[str] | None = None,
    status: str | None = None,
    assignee: str | None = None,
    parent: str | None = None,
    priority: str | None = None,
) -> dict:
    """Update explicitly supplied issue fields."""
    if (
        summary is None
        and description is None
        and labels is None
        and status is None
        and assignee is None
        and parent is None
        and priority is None
    ):
        raise JiraInputError("at least one field is required")
    if summary is not None and (
        not isinstance(summary, str) or not summary.strip() or len(summary) > _MAX_TEXT
    ):
        raise JiraInputError("summary must be 1-8000 characters")
    if status is not None and (not isinstance(status, str) or not status.strip()):
        raise JiraInputError("status must not be empty")
    _check_description(description)
    if assignee is not None and not isinstance(assignee, str):
        raise JiraInputError("assignee must be a string")
    if labels is not None and (
        not isinstance(labels, list) or any(not isinstance(x, str) for x in labels)
    ):
        raise JiraInputError("labels must be a list of strings")
    key = validate_issue_key(issue_key)
    fields = {}
    if summary is not None:
        fields["summary"] = summary[:_MAX_TEXT]
    if description is not None:
        fields["description"] = markdown_to_adf(description) if description.strip() else None
    if labels is not None:
        fields["labels"] = labels
    if assignee is not None:
        if assignee:
            async with jira_client() as client:
                fields["assignee"] = await _resolve_assignee(
                    client, assignee, _issue_project(key), issue_key=key
                )
        else:
            fields["assignee"] = None
    if parent is not None:
        fields["parent"] = {"key": validate_issue_key(parent)} if parent else None
    if priority is not None:
        fields["priority"] = {"name": priority} if priority else None
    result = (
        await _mutate_issue(key, "PUT", f"/issue/{key}", json={"fields": fields})
        if fields
        else None
    )
    if status is not None:
        result = await transition_issue(key, status)
    if result is None:
        raise JiraInputError("at least one field is required")
    return result


@tool(namespace="jira")
async def transition_issue(issue_key: str, status: str) -> dict:
    """Transition an issue after exact status discovery."""
    key = validate_issue_key(issue_key)
    require_write(_issue_project(key))
    if not isinstance(status, str) or not status.strip():
        raise JiraInputError("status must not be empty")
    async with jira_client() as client:
        available = await client.request("GET", f"/issue/{key}/transitions")
        if not isinstance(available, dict) or not isinstance(available.get("transitions"), list):
            raise JiraResponseError("Jira returned malformed transitions")
        matches = [
            item
            for item in available["transitions"]
            if item.get("name", "").casefold() == status.casefold()
        ]
        if len(matches) != 1:
            raise JiraInputError("Transition is unavailable or ambiguous")
        try:
            await client.request(
                "POST", f"/issue/{key}/transitions", json={"transition": {"id": matches[0]["id"]}}
            )
            result = await client.request("GET", f"/issue/{key}")
        except Exception as exc:
            raise JiraMutationIndeterminateError(
                f"Transition for {key} may have succeeded; verify with jira.get_issue"
            ) from exc
    if not isinstance(result, dict):
        raise JiraMutationIndeterminateError(
            f"Transition for {key} is indeterminate; verify with jira.get_issue"
        )
    return _detail(result)


@tool(namespace="jira")
async def add_comment(issue_key: str, body: str) -> dict:
    """Add an explicitly requested bounded comment."""
    key = validate_issue_key(issue_key)
    if not isinstance(body, str) or not body.strip() or len(body) > _MAX_BODY:
        raise JiraInputError(f"comment body must be 1-{_MAX_BODY} characters and not blank")
    require_write(_issue_project(key))
    async with jira_client() as client:
        try:
            data = await client.request(
                "POST", f"/issue/{key}/comment", json={"body": markdown_to_adf(body)}
            )
        except JiraTransportError as exc:
            if exc.transmitted:
                raise JiraMutationIndeterminateError(
                    f"Comment on {key} may have succeeded; verify with jira.get_issue"
                ) from exc
            raise
    if not isinstance(data, dict) or not data.get("id"):
        raise JiraMutationIndeterminateError(
            f"Comment on {key} is indeterminate; verify with jira.get_issue"
        )
    return {
        "id": str(data["id"]),
        "author": (data.get("author") or {}).get("displayName"),
        "body": adf_to_markdown(data.get("body")),
        "created": gmt(data.get("created")),
    }
