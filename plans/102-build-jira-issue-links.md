# 102 — Jira issue links

Status: planning
Branch: build-it/102-jira-issue-links (base: main @ 77c3f66)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/102-jira-issue-links

## Objective

The Jira plugin can read, create, update, transition, comment on and attach to issues, but it
cannot link two issues ("PLAT-1 is blocked by PLAT-2"), and issue details don't show existing
links. When done, the agent can discover the site's link types, create a link with an
unambiguous direction, and see an issue's links in its detail.

## Context

- User request: "The Jira tools can't create issue links - we need to add that capability."
- Plugin: `plugins/jira/` (`issues.py` holds issue reads and mutations, `policy.py` the
  read/write gates, `formatting.py` the provider-to-model shapes, `skills/jira/SKILL.md` the
  model-facing contract, `README.md` the maintainer doc). Tests mock `jira_client()` with an
  `AsyncMock` whose `request.side_effect` lists responses (`tests/test_jira_users.py`).
- Jira Cloud REST v3: `GET /issueLinkType` lists types (`id`, `name`, `inward`, `outward`);
  `POST /issueLink` with `type`, `inwardIssue`, `outwardIssue` returns 201 with no body and
  reports a duplicate as created; `GET /issue/{key}` returns `fields.issuelinks`, each entry
  with `id`, `type` and either `inwardIssue` or `outwardIssue` (the issue at the other end);
  `DELETE /issueLink/{id}` returns 204.
- Read-side direction is documented: on issue X, an entry with `outwardIssue: Y` reads
  "X <type.outward> Y"; with `inwardIssue: Y` it reads "X <type.inward> Y".
- POST-side direction is not settled by the sources: Atlassian's reference calls
  `outwardIssue` the "from" issue (so `outwardIssue` blocks `inwardIssue`), and a third-party
  guide agrees, but JRACLOUD-98338 shows that the same reference is wrong about which issue
  gets the comment, and the python `jira` library calls `inwardIssue` "the issue to link
  from". No live Jira write was possible during planning.
- User constraint: the full test suite is slow and has unrelated failures; verify with tightly
  scoped Jira tests rather than broad suite runs.

## Baseline

- Check commands: `scripts/dev test -q -p no:cacheprovider plugins/jira`,
  `scripts/dev ruff check plugins/jira`, `scripts/dev ruff format --check plugins/jira`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none in the scoped checks (144 Jira tests pass; ruff clean). The
  full suite has an unrelated failure (`tests/test_host_config.py::test_the_agent_syncs_while_it_runs`)
  and is out of the check set per the user.
- Not included: `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md`
  (untracked in the user's checkout)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Scope | `link_issues`, `unlink_issues`, `list_link_types`, `links` in issue detail | create only | The agent can undo a wrong or stale link without the Jira UI | user Q1 |
| D2 | Live direction check | One live link: PLAT-2110 is blocked by PLAT-2109, created with the new tool and left in place | unit tests only | The sources conflict on the POST direction; the user named a real relationship to create | user Q2 |
| D3 | Direction interface | `link_issues(issue_key, relation, other_key)`, where `relation` is a link type name, its outward phrase or its inward phrase, read as "issue_key <relation> other_key" | separate `type` and `direction` args; raw `inward_issue`/`outward_issue` args | Phrases such as "is blocked by" read as a sentence, so the model can't swap the two ends; raw inward/outward is the confusion the sources show | self |
| D4 | A type name used as `relation` | Means the outward phrase ("Blocks" = "blocks") | reject names | Jira's own UI and the API's `type.name` treat the outward side as the default reading | self |
| D5 | POST field mapping | `outwardIssue` = the issue the outward phrase starts from; type sent by `id` | the python-jira reading (`inwardIssue` = from) | Atlassian's reference and a worked third-party example agree; D6 catches it if wrong, and M1's live check settles it | self |
| D6 | Direction safety net | After POST, read `issue_key` back; if the new link reads reversed, delete it and raise | trust the POST | The cost of a silently reversed dependency is high, and the read-side semantics are documented | self |
| D7 | Existing identical link | Return it with `created: false` and send no POST | always POST | Jira reports a duplicate POST as created, so the tool could not otherwise tell the model nothing changed | self |
| D8 | Write scope for links | Both issues' projects must be in the write scope (link and unlink) | only `issue_key`'s project | A link shows on, and adds history to, both issues; this keeps every write gated by the project it touches | self |
| D9 | Links in issue detail | `links` list, links whose other issue is outside the read scope are dropped, at most 100 | show all; omit from detail | `list_projects` already hides out-of-scope projects; the agent needs links visible to verify and to find `unlink_issues` ids | self |
| D10 | Where code lives | New `plugins/jira/links.py` for the three tools; `formatting.link()` for the entry shape | add to `issues.py` | `issues.py` is already 435 lines; attachments set the one-module-per-feature precedent | self |
| D11 | `unlink_issues` result | `{"id", "type", "issues": [key, key]}` | a direction phrase | `GET /issueLink/{id}` direction wording is as unsettled as POST, and removal doesn't need it | self |

## Requirements

- MUST add `jira.list_link_types()` (read-gated, not project-scoped) returning `[{"id", "name", "outward", "inward"}]` from `GET /issueLinkType`.
  - AC: a mocked response maps to that shape; malformed data raises `JiraResponseError`; reads disabled raises `JiraPolicyError` with no request.
- MUST add `jira.link_issues(issue_key, relation, other_key)` that creates the link "issue_key <relation> other_key" and returns the link as seen from `issue_key` plus `created`.
  - AC: `relation="is blocked by"` on Blocks (`inward: is blocked by`, `outward: blocks`) sends `{"type": {"id": ...}, "outwardIssue": {"key": other}, "inwardIssue": {"key": issue}}`; `"blocks"` and `"Blocks"` send the swap.
  - AC: matching is case-insensitive and exact; no match raises `JiraInputError` naming `jira.list_link_types`; a relation matching more than one type raises `JiraInputError` before any POST.
  - AC: the same key on both sides, a malformed key, or a relation that is empty or over 200 characters raises before any request.
- MUST require write policy with both issues' projects in the write scope before any request.
  - AC: write disabled, or either project out of scope, raises `JiraWritePolicyError` with no request.
- MUST return an identical existing link with `created: false` and send no POST.
  - AC: a pre-read showing the link in the requested direction makes no POST call.
- MUST verify the new link by reading `issue_key` back; reversed means delete it and raise; not found or failed read-back means `JiraMutationIndeterminateError`.
  - AC: a read-back with the new link reversed sends `DELETE /issueLink/{id}` and raises `JiraResponseError` saying it was removed; a failing DELETE raises `JiraMutationIndeterminateError` naming the link id; a missing link or a failing read-back raises `JiraMutationIndeterminateError`; a transmitted transport error on POST raises `JiraMutationIndeterminateError`.
- MUST create PLAT-2110 "is blocked by" PLAT-2109 live with the new code, and Jira MUST show it that way.
  - AC: the live run returns `created: true` (or `false` if it already exists) with `relation: "is blocked by"`, `key: "PLAT-2109"`, and the reverse view from PLAT-2109 reads "blocks PLAT-2110".
- MUST add `links` to every issue detail: `[{"id", "type", "relation", "key", "summary", "status"}]`, `relation` read from the detail issue's side, dropping links whose other issue's project is outside the read scope, at most 100.
  - AC: an `outwardIssue` entry reads `type.outward`, an `inwardIssue` entry reads `type.inward`; an out-of-scope other issue is dropped; a missing or malformed `issuelinks` gives `[]`.
- MUST add `jira.unlink_issues(link_id)` that reads the link, requires both issues' projects in the write scope, deletes it and returns `{"id", "type", "issues"}`.
  - AC: a non-numeric id raises `JiraInputError` with no request; an out-of-scope issue raises `JiraWritePolicyError` with no DELETE; a transmitted transport error on DELETE raises `JiraMutationIndeterminateError`.
- MUST document the three tools and the `links` field in `skills/jira/SKILL.md` (and its description) and `README.md`.
  - AC: `tests/test_jira_skill.py` asserts the skill names `jira.link_issues`, `jira.unlink_issues`, `jira.list_link_types` and the `links` field.

Out of scope: remote/web links, linking at `create_issue` time, comments on links, creating link types, epic/parent links (already `parent`).

## Design

### Overview

A new `links.py` resolves the relation against `GET /issueLinkType`, gates both projects with
`require_write`, pre-reads `issue_key`'s links to spot an identical link, POSTs, then reads
back to find the new link id and confirm its direction. Issue detail gains a `links` list
built by `formatting.link()`.

### Code structure

- `plugins/jira/links.py` (new): `list_link_types`, `link_issues`, `unlink_issues`, and
  private helpers `_link_types(client)`, `_resolve(types, relation)` returning `(type, direction)`
  with direction `"outward" | "inward"`, `_issue_links(client, key)` reading
  `GET /issue/{key}?fields=issuelinks`. Follow `issues.py` for validation, error classes
  (`JiraInputError`, `JiraMutationIndeterminateError` imported from `issues.py`) and the
  transmitted-transport pattern in `add_comment`.
- `plugins/jira/formatting.py`: `link(entry) -> dict | None` returning the link as seen from
  the issue it was read on, or `None` when the entry is malformed.
- `plugins/jira/issues.py`: `_detail()` adds `links`, filtered by the read scope from
  `policy.policies()`.
- `plugins/jira/__init__.py`: export the three tools.
- `plugins/jira/tests/test_jira_links.py` (new); `tests/test_jira_skill.py` extended.

### Data flow: `link_issues`

1. Validate keys (distinct), relation (1-200 chars); `require_write` for both projects.
2. `GET /issueLinkType`, resolve relation → `(type, direction)`. Symmetric types
   (`inward` equals `outward`, case-insensitive) always use `outward` and match either end on read.
3. `GET /issue/{issue_key}?fields=issuelinks`; if an entry of that type id reads in the
   requested direction to `other_key`, return it with `created: false`.
4. `POST /issueLink` (`outwardIssue` = the from issue per D5). Transmitted transport error →
   indeterminate.
5. Read back; new entries = that type, other key `other_key`, id not in step 3. One in the
   requested direction → return it with `created: true`. Only reversed → `DELETE` it, raise
   `JiraResponseError("Jira stored the link reversed; it was removed")`. Otherwise → indeterminate.

### Error handling

| Failure | Response |
|---|---|
| POST 400/404 | client's typed error surfaces (no link created) |
| POST transport, transmitted | `JiraMutationIndeterminateError` ("verify with jira.get_issue") |
| Read-back fails or link not found | `JiraMutationIndeterminateError` |
| Reversed and DELETE fails | `JiraMutationIndeterminateError` naming the link id |
| DELETE transport, transmitted (unlink) | `JiraMutationIndeterminateError` |

## Milestones

### [ ] M1 — Create a link with a verified direction

- **Approach:** `formatting.link()`, `links.py` with `list_link_types` and `link_issues`,
  exports, SKILL.md and README entries for both. Tests mock `archie_plugins.jira.links.jira_client`
  with the `_client(*responses)` pattern from `tests/test_jira_users.py`. Then the live run: a
  throwaway script outside the worktree installs the worktree's `plugins/` as
  `archie_plugins`, builds a Jira context with the session's `CredentialSource("jira")` and a
  write policy scoped to `PLAT`, and calls `link_issues("PLAT-2110", "is blocked by", "PLAT-2109")`,
  then reads PLAT-2109's links. ⚠️ If D5 is wrong, the safety net deletes the link; swap the
  mapping, log a deviation and rerun.
- **Test seam:** `link_issues` / `list_link_types` called directly with a mocked client.
- **Edge cases:** symmetric type → either end matches; name equal to another type's phrase →
  ambiguous; malformed type list → `JiraResponseError`.
- **Deliverable:** PLAT-2110 shows "is blocked by PLAT-2109" in Jira.
- **Verify:** `scripts/dev test -q -p no:cacheprovider plugins/jira` passes; the live script
  prints `relation: is blocked by` for PLAT-2110 and `blocks PLAT-2110` from PLAT-2109.
- **Outcome:**

### [ ] M2 — Show links in issue detail

- **Approach:** `_detail()` in `issues.py` adds `links` via `formatting.link()`, filtered by
  `policies()[0]["scope"]` on the other key's project, capped at 100. Update the SKILL.md
  Issue detail schema.
- **Test seam:** `get_issue` with a mocked client.
- **Deliverable:** `jira.get_issue` returns `links`.
- **Verify:** `scripts/dev test -q -p no:cacheprovider plugins/jira` passes.
- **Outcome:**

### [ ] M3 — Remove a link

- **Approach:** `unlink_issues(link_id)` in `links.py`: validate id `^[1-9][0-9]{0,18}$`,
  `require_write()`, `GET /issueLink/{id}`, `require_write` for both issues' projects,
  `DELETE /issueLink/{id}`. SKILL.md and README entries.
- **Test seam:** `unlink_issues` with a mocked client.
- **Deliverable:** `jira.unlink_issues` removes a link.
- **Verify:** `scripts/dev test -q -p no:cacheprovider plugins/jira` passes;
  `scripts/dev ruff check plugins/jira` and `scripts/dev ruff format --check plugins/jira` pass.
- **Outcome:**

## Deviations

## Risks

- D5 may be wrong; M1's live run settles it before M2.
- The live link on PLAT-2110/PLAT-2109 is real and stays; the user named the relationship.

## Review

## Outcome

PR: pending
CI: pending

## Follow-ups
