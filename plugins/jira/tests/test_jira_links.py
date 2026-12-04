"""Issue link types, link creation with direction checks, and links in detail; no network."""

from unittest.mock import AsyncMock, patch

import pytest
from archie_plugins.jira.client import (
    JiraNotFoundError,
    JiraPolicyError,
    JiraResponseError,
    JiraTransportError,
)
from archie_plugins.jira.issues import (
    JiraInputError,
    JiraMutationIndeterminateError,
    get_issue,
    update_issue,
)
from archie_plugins.jira.links import link_issues, list_link_types, unlink_issues
from archie_plugins.jira.policy import JiraValidationError, JiraWritePolicyError

WRITE = {"jira": {"write": {"enabled": True, "scope": ["PLAT"]}}}
BLOCKS = {"id": "10000", "name": "Blocks", "inward": "is blocked by", "outward": "blocks"}
RELATES = {"id": "10003", "name": "Relates", "inward": "relates to", "outward": "relates to"}
TYPES = {"issueLinkTypes": [BLOCKS, RELATES]}


def _entry(link_id, side, key, link_type=BLOCKS):
    fields = {"summary": f"{key} summary", "status": {"name": "Ready"}}
    return {"id": link_id, "type": link_type, side: {"key": key, "fields": fields}}


def _links(*entries, key="PLAT-1"):
    return {"key": key, "fields": {"issuelinks": list(entries)}}


OTHER = {"key": "PLAT-2", "fields": {"summary": "PLAT-2 summary"}}


def _client(*responses):
    client = AsyncMock()
    client.request.side_effect = list(responses)
    return client


async def _run(client, coro_factory):
    with (
        patch("archie_plugins.jira.links.jira_client") as links_factory,
        patch("archie_plugins.jira.issues.jira_client") as issues_factory,
    ):
        links_factory.return_value.__aenter__.return_value = client
        issues_factory.return_value.__aenter__.return_value = client
        return await coro_factory()


def _calls(client):
    return [(call.args[0], call.args[1]) for call in client.request.call_args_list]


# --- list_link_types --------------------------------------------------------------------------


async def test_list_link_types_maps_types_and_skips_malformed_items():
    client = _client({"issueLinkTypes": [{**BLOCKS, "self": "https://x"}, {"name": "No id"}, 7]})
    assert await _run(client, list_link_types) == [BLOCKS]
    assert _calls(client) == [("GET", "/issueLinkType")]


async def test_list_link_types_rejects_malformed_body():
    with pytest.raises(JiraResponseError):
        await _run(_client({"values": []}), list_link_types)


async def test_list_link_types_needs_reads(policy):
    policy({"jira": {"read": {"enabled": False}}})
    client = _client()
    with pytest.raises(JiraPolicyError):
        await _run(client, list_link_types)
    client.request.assert_not_called()


# --- link_issues: direction -------------------------------------------------------------------


async def test_is_blocked_by_makes_the_other_issue_the_source(policy):
    policy(WRITE)
    client = _client(TYPES, _links(), OTHER, None, _links(_entry("500", "inwardIssue", "PLAT-2")))
    result = await _run(client, lambda: link_issues("plat-1", "Is Blocked By", "PLAT-2"))
    assert _calls(client) == [
        ("GET", "/issueLinkType"),
        ("GET", "/issue/PLAT-1?fields=issuelinks"),
        ("GET", "/issue/PLAT-2?fields=summary"),
        ("POST", "/issueLink"),
        ("GET", "/issue/PLAT-1?fields=issuelinks"),
    ]
    # Jira Cloud reads the outward phrase from inwardIssue (checked live, plan 102).
    assert client.request.call_args_list[3].kwargs["json"] == {
        "type": {"id": "10000"},
        "inwardIssue": {"key": "PLAT-2"},
        "outwardIssue": {"key": "PLAT-1"},
    }
    assert result == {
        "id": "500",
        "type": "Blocks",
        "relation": "is blocked by",
        "key": "PLAT-2",
        "summary": "PLAT-2 summary",
        "status": "Ready",
        "created": True,
    }


@pytest.mark.parametrize("relation", ["blocks", "Blocks", " BLOCKS "])
async def test_type_name_and_outward_phrase_make_this_issue_the_outward_end(policy, relation):
    policy(WRITE)
    client = _client(TYPES, _links(), OTHER, None, _links(_entry("500", "outwardIssue", "PLAT-2")))
    result = await _run(client, lambda: link_issues("PLAT-1", relation, "PLAT-2"))
    payload = client.request.call_args_list[3].kwargs["json"]
    assert payload["inwardIssue"] == {"key": "PLAT-1"}
    assert payload["outwardIssue"] == {"key": "PLAT-2"}
    assert (result["relation"], result["created"]) == ("blocks", True)


async def test_unknown_relation_is_rejected_before_any_write(policy):
    policy(WRITE)
    client = _client(TYPES)
    with pytest.raises(JiraInputError, match="jira.list_link_types"):
        await _run(client, lambda: link_issues("PLAT-1", "block", "PLAT-2"))
    assert _calls(client) == [("GET", "/issueLinkType")]


async def test_relation_matching_two_types_is_ambiguous(policy):
    policy(WRITE)
    gate = {"id": "20", "name": "Gate", "inward": "is gated by", "outward": "blocks"}
    client = _client({"issueLinkTypes": [BLOCKS, gate]})
    with pytest.raises(JiraInputError, match="Blocks, Gate"):
        await _run(client, lambda: link_issues("PLAT-1", "blocks", "PLAT-2"))
    assert _calls(client) == [("GET", "/issueLinkType")]


async def test_type_name_matching_another_types_phrase_is_ambiguous(policy):
    policy(WRITE)
    depends = {"id": "30", "name": "Depends", "inward": "is needed by", "outward": "needs"}
    requires = {"id": "31", "name": "Requires", "inward": "is required by", "outward": "depends"}
    client = _client({"issueLinkTypes": [depends, requires]})
    with pytest.raises(JiraInputError, match="Depends, Requires"):
        await _run(client, lambda: link_issues("PLAT-1", "depends", "PLAT-2"))
    assert _calls(client) == [("GET", "/issueLinkType")]


# --- link_issues: validation and policy -------------------------------------------------------


@pytest.mark.parametrize(
    ("issue", "relation", "other", "error"),
    [
        ("PLAT-1", "blocks", "plat-1", JiraInputError),
        ("PLAT-1/2", "blocks", "PLAT-2", JiraValidationError),
        ("PLAT-1", "blocks", "PLAT", JiraValidationError),
        ("PLAT-1", "  ", "PLAT-2", JiraInputError),
        ("PLAT-1", "x" * 201, "PLAT-2", JiraInputError),
        ("PLAT-1", None, "PLAT-2", JiraInputError),
    ],
)
async def test_invalid_input_makes_no_request(policy, issue, relation, other, error):
    policy(WRITE)
    with patch("archie_plugins.jira.links.jira_client") as factory:
        with pytest.raises(error):
            await link_issues(issue, relation, other)
        factory.assert_not_called()


@pytest.mark.parametrize(
    ("snapshot", "other"),
    [
        ({}, "PLAT-2"),  # writes are disabled by default
        (WRITE, "OPS-2"),  # the other issue's project is outside the write scope
    ],
)
async def test_link_needs_both_projects_in_the_write_scope(policy, snapshot, other):
    policy(snapshot)
    with patch("archie_plugins.jira.links.jira_client") as factory:
        with pytest.raises(JiraWritePolicyError):
            await link_issues("PLAT-1", "blocks", other)
        factory.assert_not_called()


# --- link_issues: existing links --------------------------------------------------------------


async def test_identical_link_is_returned_without_a_post(policy):
    policy(WRITE)
    client = _client(TYPES, _links(_entry("7", "inwardIssue", "PLAT-2")), OTHER)
    result = await _run(client, lambda: link_issues("PLAT-1", "is blocked by", "PLAT-2"))
    assert (result["id"], result["created"]) == ("7", False)
    assert ("POST", "/issueLink") not in _calls(client)


async def test_opposite_link_is_rejected_with_its_id(policy):
    policy(WRITE)
    client = _client(TYPES, _links(_entry("7", "outwardIssue", "PLAT-2")), OTHER)
    with pytest.raises(JiraInputError, match=r"link 7.*jira.unlink_issues"):
        await _run(client, lambda: link_issues("PLAT-1", "is blocked by", "PLAT-2"))
    assert ("POST", "/issueLink") not in _calls(client)


async def test_symmetric_link_matches_either_end(policy):
    policy(WRITE)
    client = _client(TYPES, _links(_entry("8", "inwardIssue", "PLAT-2", RELATES)), OTHER)
    result = await _run(client, lambda: link_issues("PLAT-1", "relates to", "PLAT-2"))
    assert (result["id"], result["created"]) == ("8", False)


async def test_link_to_another_issue_or_type_does_not_count_as_existing(policy):
    policy(WRITE)
    existing = [
        _entry("1", "inwardIssue", "PLAT-3"),
        _entry("2", "inwardIssue", "PLAT-2", RELATES),
    ]
    after = _links(*existing, _entry("3", "inwardIssue", "PLAT-2"))
    client = _client(TYPES, _links(*existing), OTHER, None, after)
    result = await _run(client, lambda: link_issues("PLAT-1", "is blocked by", "PLAT-2"))
    assert (result["id"], result["created"]) == ("3", True)


@pytest.mark.parametrize("moved", ["issue", "other"])
async def test_moved_issue_is_rejected_before_any_write(policy, moved):
    policy(WRITE)
    this = _links(key="OPS-9") if moved == "issue" else _links()
    other = {**OTHER, "key": "OPS-9"} if moved == "other" else OTHER
    client = _client(TYPES, this, other)
    with pytest.raises(JiraInputError, match="is now OPS-9"):
        await _run(client, lambda: link_issues("PLAT-1", "is blocked by", "PLAT-2"))
    assert ("POST", "/issueLink") not in _calls(client)


# --- link_issues: verification ----------------------------------------------------------------


async def test_reversed_link_is_removed_and_reported(policy):
    policy(WRITE)
    client = _client(
        TYPES, _links(), OTHER, None, _links(_entry("501", "outwardIssue", "PLAT-2")), None
    )
    with pytest.raises(JiraResponseError, match="reversed; it was removed"):
        await _run(client, lambda: link_issues("PLAT-1", "is blocked by", "PLAT-2"))
    assert _calls(client)[-1] == ("DELETE", "/issueLink/501")


async def test_reversed_link_that_cannot_be_removed_is_indeterminate(policy):
    policy(WRITE)
    failure = JiraTransportError("x", transmitted=True)
    client = _client(
        TYPES, _links(), OTHER, None, _links(_entry("501", "outwardIssue", "PLAT-2")), failure
    )
    with pytest.raises(JiraMutationIndeterminateError, match="link 501"):
        await _run(client, lambda: link_issues("PLAT-1", "is blocked by", "PLAT-2"))


async def test_reversed_link_with_a_malformed_id_is_not_deleted(policy):
    policy(WRITE)
    client = _client(TYPES, _links(), OTHER, None, _links(_entry("1/x", "outwardIssue", "PLAT-2")))
    with pytest.raises(JiraMutationIndeterminateError):
        await _run(client, lambda: link_issues("PLAT-1", "is blocked by", "PLAT-2"))
    assert all(method != "DELETE" for method, _ in _calls(client))


@pytest.mark.parametrize(
    "read_back",
    [_links(), JiraTransportError("x", transmitted=False), {"fields": {}}],
)
async def test_unverified_link_is_indeterminate(policy, read_back):
    policy(WRITE)
    client = _client(TYPES, _links(), OTHER, None, read_back)
    with pytest.raises(JiraMutationIndeterminateError, match="verify with jira.get_issue"):
        await _run(client, lambda: link_issues("PLAT-1", "is blocked by", "PLAT-2"))


async def test_post_transport_failure_after_sending_is_indeterminate(policy):
    policy(WRITE)
    client = _client(TYPES, _links(), OTHER, JiraTransportError("x", transmitted=True))
    with pytest.raises(JiraMutationIndeterminateError):
        await _run(client, lambda: link_issues("PLAT-1", "is blocked by", "PLAT-2"))


async def test_post_timeout_is_indeterminate(policy):
    policy(WRITE)
    client = _client(TYPES, _links(), OTHER, TimeoutError())
    with pytest.raises(JiraMutationIndeterminateError):
        await _run(client, lambda: link_issues("PLAT-1", "is blocked by", "PLAT-2"))


async def test_post_transport_failure_before_sending_is_a_transport_error(policy):
    policy(WRITE)
    client = _client(TYPES, _links(), OTHER, JiraTransportError("x", transmitted=False))
    with pytest.raises(JiraTransportError):
        await _run(client, lambda: link_issues("PLAT-1", "is blocked by", "PLAT-2"))


# --- links in issue detail --------------------------------------------------------------------


def _issue(issuelinks):
    fields = {"comment": {"comments": []}, "attachment": [], "issuelinks": issuelinks}
    return {"id": "1", "key": "PLAT-1", "fields": fields}


async def test_detail_reads_each_link_from_this_issue_side():
    entries = [
        _entry("1", "outwardIssue", "PLAT-2"),
        _entry("2", "inwardIssue", "OPS-3"),
        {"id": "3", "type": BLOCKS},  # no other end: dropped
        "junk",
    ]
    result = await _run(_client(_issue(entries)), lambda: get_issue("PLAT-1"))
    assert result["links"] == [
        {
            "id": "1",
            "type": "Blocks",
            "relation": "blocks",
            "key": "PLAT-2",
            "summary": "PLAT-2 summary",
            "status": "Ready",
        },
        {
            "id": "2",
            "type": "Blocks",
            "relation": "is blocked by",
            "key": "OPS-3",
            "summary": "OPS-3 summary",
            "status": "Ready",
        },
    ]


async def test_detail_drops_links_outside_the_read_scope_then_caps(policy):
    policy({"jira": {"read": {"enabled": True, "scope": ["PLAT"]}}})
    entries = [_entry("0", "inwardIssue", "OPS-1")]
    entries += [_entry(str(i), "outwardIssue", f"PLAT-{i}") for i in range(2, 110)]
    result = await _run(_client(_issue(entries)), lambda: get_issue("PLAT-1"))
    assert len(result["links"]) == 100
    assert result["links"][0]["key"] == "PLAT-2"
    assert all(item["key"].startswith("PLAT-") for item in result["links"])


async def test_mutation_results_include_links(policy):
    policy(WRITE)
    issue = {
        "id": "1",
        "key": "PLAT-1",
        "fields": {"issuelinks": [_entry("1", "inwardIssue", "PLAT-2")]},
    }
    result = await _run(_client(None, issue), lambda: update_issue("PLAT-1", summary="New"))
    assert [(item["relation"], item["key"]) for item in result["links"]] == [
        ("is blocked by", "PLAT-2")
    ]


@pytest.mark.parametrize("issuelinks", [None, {}, "x"])
async def test_detail_without_readable_links_is_empty(issuelinks):
    result = await _run(_client(_issue(issuelinks)), lambda: get_issue("PLAT-1"))
    assert result["links"] == []


# --- unlink_issues ----------------------------------------------------------------------------


def _link(link_id="58060", inward="PLAT-2110", outward="PLAT-2109"):
    return {
        "id": link_id,
        "type": BLOCKS,
        "inwardIssue": {"key": inward},
        "outwardIssue": {"key": outward},
    }


@pytest.mark.parametrize("link_id", ["58060", 58060])
async def test_unlink_reads_the_link_then_deletes_it(policy, link_id):
    policy(WRITE)
    client = _client(_link(), None)
    result = await _run(client, lambda: unlink_issues(link_id))
    assert _calls(client) == [("GET", "/issueLink/58060"), ("DELETE", "/issueLink/58060")]
    assert result == {"id": "58060", "type": "Blocks", "issues": ["PLAT-2109", "PLAT-2110"]}


@pytest.mark.parametrize("link_id", ["0", "12/3", "abc", "", True, None, "1" * 20])
async def test_unlink_rejects_malformed_ids_without_a_request(policy, link_id):
    policy(WRITE)
    with patch("archie_plugins.jira.links.jira_client") as factory:
        with pytest.raises(JiraInputError):
            await unlink_issues(link_id)
        factory.assert_not_called()


async def test_unlink_needs_writes(policy):
    policy({})
    with patch("archie_plugins.jira.links.jira_client") as factory:
        with pytest.raises(JiraWritePolicyError):
            await unlink_issues("1")
        factory.assert_not_called()


async def test_unlink_needs_both_projects_in_the_write_scope(policy):
    policy(WRITE)
    client = _client(_link(outward="OPS-1"))
    with pytest.raises(JiraWritePolicyError):
        await _run(client, lambda: unlink_issues("58060"))
    assert _calls(client) == [("GET", "/issueLink/58060")]


async def test_unlink_of_a_missing_link_does_not_delete(policy):
    policy(WRITE)
    client = _client(JiraNotFoundError("Jira resource was not found"))
    with pytest.raises(JiraNotFoundError):
        await _run(client, lambda: unlink_issues("58060"))
    assert _calls(client) == [("GET", "/issueLink/58060")]


@pytest.mark.parametrize(
    "body",
    [
        [],
        {"id": "1"},
        {"type": BLOCKS, "inwardIssue": {"key": "PLAT-1"}},
        {"type": BLOCKS, "inwardIssue": "PLAT-1", "outwardIssue": {"key": "PLAT-2"}},
    ],
)
async def test_unlink_of_a_malformed_link_does_not_delete(policy, body):
    policy(WRITE)
    client = _client(body)
    with pytest.raises(JiraResponseError):
        await _run(client, lambda: unlink_issues("58060"))
    assert _calls(client) == [("GET", "/issueLink/58060")]


async def test_unlink_transport_failure_after_sending_is_indeterminate(policy):
    policy(WRITE)
    client = _client(_link(), JiraTransportError("x", transmitted=True))
    with pytest.raises(JiraMutationIndeterminateError, match="link 58060"):
        await _run(client, lambda: unlink_issues("58060"))


async def test_unlink_delete_rejection_passes_through(policy):
    policy(WRITE)
    client = _client(_link(), JiraNotFoundError("Jira resource was not found"))
    with pytest.raises(JiraNotFoundError):
        await _run(client, lambda: unlink_issues("58060"))
