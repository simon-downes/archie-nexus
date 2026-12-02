# 102 — Jira issue links

Status: done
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
  `AsyncMock` whose `request.side_effect` lists responses (`plugins/jira/tests/test_jira_users.py`).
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
| D5 | POST field mapping | `inwardIssue` = the issue the outward phrase reads from; type sent by `id` | Atlassian's reference (`outwardIssue` = from) | Planned as the reference reading; M1's live run showed Jira Cloud stores it the other way (see Deviations) | self |
| D6 | Direction safety net | After POST, read `issue_key` back; if the new link reads reversed, delete it and raise | trust the POST | The cost of a silently reversed dependency is high, and the read-side semantics are documented | self |
| D7 | Existing identical link | Return it with `created: false` and send no POST | always POST | Jira reports a duplicate POST as created, so the tool could not otherwise tell the model nothing changed | self |
| D8 | Write scope for links | Both issues' projects must be in the write scope (link and unlink) | only `issue_key`'s project | A link shows on, and adds history to, both issues; this keeps every write gated by the project it touches | self |
| D9 | Links in issue detail | `links` list, links whose other issue is outside the read scope are dropped, at most 100 | show all; omit from detail | `list_projects` already hides out-of-scope projects; the agent needs links visible to verify and to find `unlink_issues` ids | self |
| D10 | Where code lives | New `plugins/jira/links.py` for the three tools; `formatting.link()` for the entry shape | add to `issues.py` | `issues.py` is already 435 lines; attachments set the one-module-per-feature precedent | self |
| D11 | `unlink_issues` result | `{"id", "type": <type name>, "issues": [the two keys, sorted]}` | a direction phrase | `GET /issueLink/{id}` direction wording is as unsettled as POST, and removal doesn't need it | self |
| D12 | The opposite link already exists on a non-symmetric type (asked "A is blocked by B", Jira has "A blocks B") | Raise `JiraInputError` naming the existing link id and `jira.unlink_issues`; no POST | create the contradictory link | Two-way blocking is almost always a mistake, and the model gets the id to remove the old link if it really is reversed | self |
| D13 | When `links` lands in issue detail | In M1, with link creation | a later milestone | The indeterminate errors say "verify with jira.get_issue", which only works once detail shows links | self |

## Requirements

- MUST add `jira.list_link_types()` (read-gated, not project-scoped) returning `[{"id", "name", "outward", "inward"}]` from `GET /issueLinkType`.
  - AC: a mocked response maps to that shape; malformed data raises `JiraResponseError`; reads disabled raises `JiraPolicyError` with no request.
- MUST add `jira.link_issues(issue_key, relation, other_key)` that creates the link "issue_key <relation> other_key" and returns the `formatting.link()` shape (`id`, `type`, `relation`, `key`, `summary`, `status`) as seen from `issue_key`, plus `created`.
  - AC: `relation="is blocked by"` on Blocks (`inward: is blocked by`, `outward: blocks`) sends `{"type": {"id": ...}, "outwardIssue": {"key": other}, "inwardIssue": {"key": issue}}`; `"blocks"` and `"Blocks"` send the swap.
  - AC: matching is case-insensitive and exact; no match raises `JiraInputError` naming `jira.list_link_types`; a relation matching more than one type raises `JiraInputError` before any POST.
  - AC: the same key on both sides, a malformed key, or a relation that is empty or over 200 characters raises before any request.
- MUST require write policy with both issues' projects in the write scope before any request.
  - AC: write disabled, or either project out of scope, raises `JiraWritePolicyError` with no request.
- MUST return an identical existing link with `created: false` and send no POST.
  - AC: a pre-read showing the link in the requested direction makes no POST call.
- MUST reject a request whose opposite link already exists on a non-symmetric type (D12).
  - AC: a pre-read showing "issue_key blocks other_key" for a requested "is blocked by" raises `JiraInputError` naming the link id, with no POST.
- MUST verify the new link by reading `issue_key` back; reversed means delete it and raise; not found or failed read-back means `JiraMutationIndeterminateError`.
  - AC: a read-back with the new link reversed sends `DELETE /issueLink/{id}` and raises `JiraResponseError` saying it was removed; a failing DELETE raises `JiraMutationIndeterminateError` naming the link id; a missing link or a failing read-back raises `JiraMutationIndeterminateError`; a transmitted transport error on POST raises `JiraMutationIndeterminateError`.
- MUST create PLAT-2110 "is blocked by" PLAT-2109 live with the new code, and Jira MUST show it that way.
  - AC: the live run returns `created: true` (or `false` if it already exists) with `relation: "is blocked by"`, `key: "PLAT-2109"`, and PLAT-2109's detail lists `relation: "blocks"`, `key: "PLAT-2110"`.
- MUST add `links` to every issue detail: `[{"id", "type", "relation", "key", "summary", "status"}]`, `relation` read from the detail issue's side, dropping links whose other issue's project is outside the read scope, then keeping the first 100 in Jira's order.
  - AC: an `outwardIssue` entry reads `type.outward`, an `inwardIssue` entry reads `type.inward`; an out-of-scope other issue is dropped; a missing or malformed `issuelinks` gives `[]`.
- MUST add `jira.unlink_issues(link_id)` that reads the link, requires both issues' projects in the write scope, deletes it and returns `{"id", "type", "issues"}`.
  - AC: success sends `GET /issueLink/{id}` then `DELETE /issueLink/{id}` and returns `{"id": id, "type": "Blocks", "issues": [sorted keys]}`; a GET 404 surfaces `JiraNotFoundError` with no DELETE; a non-numeric id raises `JiraInputError` with no request; an out-of-scope issue raises `JiraWritePolicyError` with no DELETE; a transmitted transport error on DELETE raises `JiraMutationIndeterminateError`.
- MUST document the three tools and the `links` field in `skills/jira/SKILL.md` (and its description) and `README.md`.
  - AC: `plugins/jira/tests/test_jira_skill.py` asserts the skill names `jira.link_issues`, `jira.unlink_issues`, `jira.list_link_types` and the `links` field.

Out of scope: remote/web links, linking at `create_issue` time, comments on links, creating link types, epic/parent links (already `parent`).

## Design

### Overview

A new `links.py` resolves the relation against `GET /issueLinkType`, gates both projects with
`require_write`, pre-reads `issue_key`'s links to spot an identical or opposite link, POSTs,
then reads back to find the new link id and confirm its direction. Issue detail gains a
`links` list built by `formatting.link()`.

### Code structure

- `plugins/jira/links.py` (new): `list_link_types`, `link_issues`, `unlink_issues`, and
  private helpers for the type list, relation resolution (returning the type and a direction,
  `"outward"` or `"inward"`) and reading one issue's raw `issuelinks`
  (`GET /issue/{key}?fields=issuelinks`). Follow `issues.py` for validation, error classes
  (`JiraInputError`, `JiraMutationIndeterminateError` imported from `issues.py`) and the
  transmitted-transport pattern in `add_comment`.
- `plugins/jira/formatting.py`: `link(entry) -> dict | None` returning the link as seen from
  the issue it was read on, or `None` when the entry is malformed.
- `plugins/jira/issues.py`: `_detail()` adds `links`, filtered by the read scope from
  `policy.policies()`.
- `plugins/jira/__init__.py`: export the three tools.
- `plugins/jira/tests/test_jira_links.py` (new); `plugins/jira/tests/test_jira_skill.py` extended.
- `plugins/jira/README.md`: function lists (read: `list_link_types`; write: `link_issues`,
  `unlink_issues`), and "Safety rules enforced in code": `list_link_types` read-gated, not
  project-scoped; link and unlink need both projects in the write scope; detail drops links
  to issues outside the read scope; the reversed-link safety net.
- `plugins/jira/skills/jira/SKILL.md`: description, Issue detail schema, the three
  functions, and in "Errors and retry policy" that a reversed link is removed and raises
  `JiraResponseError`, which must not be retried automatically.

### Data flow: `link_issues`

1. Validate keys (distinct) and relation (1-200 chars); `require_write` for both projects.
2. `GET /issueLinkType`, resolve relation to (type, direction). Symmetric types (`inward`
   equals `outward`, case-insensitive) always use `outward` and match either end on read, so
   the reversed branch in step 5 never fires for them.
3. `GET /issue/{issue_key}?fields=issuelinks`. An entry of that type id reading in the
   requested direction to `other_key` is returned with `created: false`. One reading the
   opposite way (non-symmetric type) raises `JiraInputError` (D12). `GET
   /issue/{other_key}?fields=summary`; either read answering with a different key (a moved
   issue) raises `JiraInputError`.
4. `POST /issueLink` (`inwardIssue` = the from issue per D5), in its own client so the 60 s
   budget restarts. Transmitted transport error or timeout means indeterminate.
5. Read back; new entries are that type, other key `other_key`, id not seen in step 3. One in
   the requested direction is returned with `created: true`. Only reversed: `DELETE` it and
   raise `JiraResponseError("Jira stored the link reversed; it was removed")`. Otherwise
   indeterminate.

### Error handling

| Failure | Response |
|---|---|
| `GET /issueLinkType` or the step-3 pre-read fails or is malformed | the client's typed error or `JiraResponseError` surfaces; nothing was sent |
| POST 400/404 | the client's typed error surfaces (no link created) |
| POST transport, transmitted | `JiraMutationIndeterminateError` ("verify with jira.get_issue") |
| Read-back fails or link not found | `JiraMutationIndeterminateError` |
| Reversed and DELETE fails | `JiraMutationIndeterminateError` naming the link id |
| unlink: `GET /issueLink/{id}` fails | typed error surfaces (404 is `JiraNotFoundError`); no DELETE |
| unlink: DELETE 4xx | typed error surfaces |
| unlink: DELETE transport, transmitted | `JiraMutationIndeterminateError` |

## Milestones

### [x] M1 — Create a link with a verified direction, and show links in detail

- **Approach:** `formatting.link()`; `_detail()` in `issues.py` adds `links`, filtered by
  `policies()[0]["scope"]` on the other key's project, then the first 100; `links.py` with
  `list_link_types` and `link_issues`; exports; SKILL.md and README per Code structure. Tests
  mock `archie_plugins.jira.links.jira_client` with the `_client(*responses)` pattern from
  `plugins/jira/tests/test_jira_users.py`.
  Live run: a throwaway script in `/tmp`, run with the worktree's environment
  (`scripts/dev run python /tmp/<script>.py`). It calls
  `archie_agent.exec.plugin_loader.install_package(<worktree>/plugins)` (as the repo-root
  `conftest.py` does), builds a context with `archie_agent.exec.plugin.build_context(...)`
  using `CredentialSource("jira")` (the session's agent socket) and a policy snapshot with
  write enabled and scoped to `PLAT`, installs it with `install_context`, calls
  `link_issues("PLAT-2110", "is blocked by", "PLAT-2109")`, then `get_issue("PLAT-2109")`.
  ⚠️ If D5 is wrong, the safety net deletes the link; swap the mapping, log a deviation
  and rerun. If the socket credential source can't be used from a script, record the live
  check as not verified rather than reading credentials another way.
- **Test seam:** `link_issues`, `list_link_types` and `get_issue` called directly with a
  mocked client.
- **Edge cases:** symmetric type: either end matches; name equal to another type's phrase:
  ambiguous; malformed type list: `JiraResponseError`; opposite link exists: D12.
- **Deliverable:** PLAT-2110 shows "is blocked by PLAT-2109" in Jira, and `get_issue` shows it.
- **Verify:** `scripts/dev test -q -p no:cacheprovider plugins/jira`,
  `scripts/dev ruff check plugins/jira` and `scripts/dev ruff format --check plugins/jira`
  pass; the live script shows PLAT-2110 `relation: is blocked by`, `key: PLAT-2109`, and
  PLAT-2109's links include `relation: blocks`, `key: PLAT-2110`.
- **Outcome:** `formatting.link()`, `links` in `_detail()`, `links.py` (`list_link_types`,
  `link_issues`), exports, SKILL.md, README and 23 new tests in
  `plugins/jira/tests/test_jira_links.py` plus a skill-doc test. `scripts/dev test -q -p
  no:cacheprovider plugins/jira`: 179 passed; ruff check and format clean. Live: the first run
  with the reference mapping raised "Jira stored the link reversed; it was removed"; after the
  swap the run returned link 58060, `relation: is blocked by`, `key: PLAT-2109`,
  `created: true`, and PLAT-2109's only link reads `blocks PLAT-2110` (so the reversed link
  was gone). Deviation: D5 reversed.

### [x] M2 — Remove a link

- **Approach:** `unlink_issues(link_id)` in `links.py`: validate id `^[1-9][0-9]{0,18}$`,
  `require_write()`, `GET /issueLink/{id}`, `require_write` for both issues' projects,
  `DELETE /issueLink/{id}`. SKILL.md and README entries.
- **Test seam:** `unlink_issues` with a mocked client.
- **Deliverable:** `jira.unlink_issues` removes a link.
- **Verify:** `scripts/dev test -q -p no:cacheprovider plugins/jira`,
  `scripts/dev ruff check plugins/jira` and `scripts/dev ruff format --check plugins/jira` pass.
- **Outcome:** `unlink_issues` in `links.py` (accepts a numeric string or int id), export,
  SKILL.md and README entries, 16 new tests. `scripts/dev test -q -p no:cacheprovider
  plugins/jira`: 195 passed; ruff check and format clean. Not run live (Risks).

## Deviations

- Code review: `link_issues` also reads `other_key` before the POST and rejects either key
  when Jira answers with a different (moved) key, so the write scope check covers the issue
  actually linked. One more request per link; callers passing a moved key now get
  `JiraInputError`. The pre-read, POST, read-back and DELETE each use their own
  `jira_client()`, so a slow Jira can't expire one 60 s budget after the POST.
- M1: D5 reversed. Live on Jira Cloud, `POST /issueLink` with `outwardIssue: PLAT-2109, inwardIssue: PLAT-2110` stored "PLAT-2110 blocks PLAT-2109"; the read-back safety net deleted it. `link_issues` now sends the from issue as `inwardIssue`. The safety net stays, in case Jira changes to match its docs. Behaviour for callers is unchanged.

## Risks

- The POST mapping rests on one live run on one site; the read-back check covers a change.
- After delivery the user asked for a live unlink test of link 58060; they will re-add the
  link separately.

## Review

- Code review: 1 round, `general` and `risk` (the change takes external input and adds
  public tool interfaces and policy gates). No ❌.
  - Fixed (risk ⚠️): one 60 s `asyncio.timeout` spanned up to six requests; a timeout
    after the POST, or during the reversed-link DELETE, escaped as a bare `TimeoutError`.
    Each phase now has its own client; POST timeout maps to indeterminate; test added.
  - Fixed (risk ℹ️): the ambiguity error now says a type name reads as the outward
    phrase and to swap keys; SKILL.md says the same.
  - Fixed (risk ❓): moved-key guard (see Deviations); tests for both keys.
  - Fixed (risk ℹ️): test that mutation results (`update_issue`) carry `links`.
  - Fixed (general ℹ️): project-from-key copies now use `issues._issue_project`;
    non-dict link end in `unlink_issues` raises `JiraResponseError`; tests for name-vs-phrase
    ambiguity and a DELETE 4xx passing through; SKILL.md shows `list_link_types` as a list.
  - Answered (general ❓): the live run's record is this plan's M1 Outcome; link 58060
    exists on PLAT-2110/PLAT-2109, and a re-run after the fixes returned it with
    `created: false` and both sides reading correctly.
- Merge risk: Medium: if Jira's POST direction differs on some site, `link_issues` creates a
  link, deletes it and raises, leaving add/remove entries in both issues' history; writes
  are off by default, and the read-back check stops a reversed link from staying.
- Plan review: 1 pass, no ❌. Fixed: ruff added to every Verify; unlink success, 404 and
  DELETE-error ACs; `link_issues` return shape named; D11 type and order fixed; D12 (opposite
  link) added; links cap order defined; test paths corrected; live-run mechanism named;
  pre-write failures named in Error handling; symmetric-type note; links in detail moved into
  M1 (D13) so "verify with jira.get_issue" works; README and SKILL sections named.

## Outcome

The Jira plugin gains `jira.list_link_types`, `jira.link_issues` and `jira.unlink_issues`,
and every issue detail carries `links`. Evidence: `scripts/dev test -q -p no:cacheprovider
plugins/jira` 202 passed (144 at baseline); `scripts/dev test -q -p no:cacheprovider
tests/test_plugin_layout.py` 61 passed; `scripts/dev ruff check plugins/jira` and
`ruff format --check plugins/jira` clean. Live on Jira Cloud: PLAT-2110 "is blocked by"
PLAT-2109 (link 58060) created, read correctly from both issues, and returned with
`created: false` on a re-run. After delivery, at the user's request, `unlink_issues("58060")`
ran live: it returned `{"id": "58060", "type": "Blocks", "issues": ["PLAT-2109",
"PLAT-2110"]}`, and both issues' `links` were then empty. Not verified: the full test suite
(out of the check set at the user's request).

PR: https://github.com/simon-downes/archie-nexus/pull/52
CI: none (no checks configured on the repository)

## Follow-ups

- Remote (web) links, and links at `create_issue` time.
