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
