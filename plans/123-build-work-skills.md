# 123 — Workflow skills: refine, plan, implement, review, raise-pr

Status: planning
Branch: build-it/123-work-skills (base: main @ 1e604e0)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/123-work-skills

## Objective

Replace build-it, the `workflow-*` skills and review-plan with five process skills (refine,
plan, implement, review, raise-pr). Each reads artefacts and writes one: Brief, Plan, Journal
entries, a Review round, or the PR, with a Result at the end. The artefact formats are the
future `work_items` columns, so roadmap item 2 can store them unchanged.

## Context

Roadmap v2 item 1 (brain: `projects/archie/nexus-roadmap/roadmap.md`, notes in
`work-skills.md`, consumer in `work-items.md`). The user asked to implement it with the
build-it and create-skill skills. Problems with today's skills, from the notes: plan location
is inconsistent and plans live in repos, PR bodies carry detail a reviewer doesn't need, small
changes get the full process, and the skills assume coding.

Codebase facts:

- Persona skills live in `persona/skills/<name>/SKILL.md`; `tests/test_skills.py`
  (`test_repo_persona_skills_are_discovered`) checks every one parses and its name matches its
  directory. A directory without `SKILL.md` is skipped by discovery (`_scan_directory`).
- Agent definitions live in `persona/agents/<name>.md`; `build-it-reviewer` is pinned to
  `tier: deep` and `tests/test_agents.py` asserts it.
- build-it's `scripts/worktree.py` and `scripts/pr.py` find the base branch and sha by parsing
  the committed plan file (`<NNN>-build-<slug>.md`). `tests/test_build_it_worktree.py` tests
  `worktree.py list`.
- Brain writes (`shared/src/archie_shared/brain.py`): a file with valid frontmatter (`name`,
  `summary`, `tags`) is indexed and gets `updated` set; extra keys are kept. A file without
  frontmatter is written as-is and not indexed.
- The container exposes `ARCHIE_SESSION_ID`.
- Other references to the retired names: `docs/config.md` and `docs/system-prompt.md` use
  `build-it-reviewer` as an example; `CONTRIBUTING.md` names `tests/test_build_it_worktree.py`;
  `orchestrator/src/archie_orchestrator/workspaces.py` docstrings use
  `.git/build-it-worktrees/` as an example path. Tests that use `build-it` as a string fixture
  (metrics, insights, compaction, TUI) are data, not references.
- Copies of `workflow-plan` and `workflow-implement` exist in `~/.agents/skills/`, outside the
  repo. Persona skills override them by name, so once the persona copies go, those copies
  become visible.

## Baseline

- Check commands: `scripts/dev test` (full suite before the PR); skill row
  `scripts/dev test tests/test_skills.py tests/test_plugin_layout.py tests/test_build_it_worktree.py`;
  `scripts/dev ruff check .`; `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none (skill row plus `tests/test_agents.py`: 119 passed)
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`,
  `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Where artefacts live before work items | Brain dir `projects/<project>/work/<slug>/`: `item.md` (indexed entry; frontmatter holds title, status, status_reason, source, workspace; body is the request verbatim) plus plain `brief.md`, `plan.md`, `journal.md`, `review.md`, `result.md` | one brain file per piece of work; a plan file in the repo | maps one-to-one onto the `work_items` columns, keeps plans out of repos, and the brain is mounted in every session, so staged runs share it | user Q1 |
| D2 | Skill names | plain `refine`, `plan`, `implement`, `review`, `raise-pr` | `work-` prefix | match the `work_items` status values and the item 2 stage prompt ("run plan on W-42") | user Q2 |
| D3 | Retire the old skills in this change | delete `build-it`, `workflow-plan`, `workflow-implement`, `workflow-review`, `review-plan` and the `build-it-reviewer` agent | keep them alongside until a later PR | two sets of skills triggering on "build it" or "review this" would misfire; the notes list them as retired by this item | self |
| D4 | Home for the shared artefact reference and scripts | `persona/skills/work/` with no `SKILL.md`: `references/ARTEFACTS.md`, `scripts/worktree.py`, `scripts/pr.py`. Skills point to `<skill-dir>/../work/...` | a copy per skill; inside `refine/`; a brain entry | discovery skips a directory without `SKILL.md` (`_scan_directory`), and item 2's `work` skill (the front door) adds its `SKILL.md` there; copies drift; a brain entry isn't versioned with the skills | self |
| D5 | Plan review | no separate plan-review subagent: plan ends with a self-check against the Plan rules, and review checks the Plan against the Brief | keep build-it's plan reviewer | the notes' stage table has none, and "small changes get the full process" is a listed problem; review already judges the plan because "the plan can be wrong" | self |
| D6 | How review stays independent | review always spawns one fresh-context `reviewer` subagent (deep tier) per lens and writes the round from their findings | review in-session when the session is already fresh (staged) | one code path for combined and staged runs; the session writing the round never reviews its own work | self |
| D7 | Round verdict | `changes requested` while any ❌, ⚠️ or ℹ️ finding is open; after two fix rounds, `approved` if only ⚠️/ℹ️ remain (they go to Result as follow-ups) and blocked if a ❌ remains; ❓ never decides the verdict | approve with open ℹ️ | keeps build-it's "fix every agreed ℹ️" habit while bounding the loop as the notes require | self |
| D8 | Who writes Result | review on approval; raise-pr adds the PR link and CI result | raise-pr writes it | the notes' leaning; review has the fresh full picture and non-PR work has no raise-pr | self |
| D9 | How the stage is recorded before item 2 | `status` and `status_reason` in `item.md` frontmatter, set by each skill at its end; review on approval runs raise-pr in the same session for PR work so no `raise-pr` status is needed | a separate status file; a `deliver` status | the status values stay exactly item 2's CHECK list | self |
| D10 | Combined and staged runs before item 2 | Plan records `Run: combined` or `staged`. Combined continues to the next skill in the session; staged ends and tells the user the next prompt (`run implement on <slug>`). refine always continues into plan | no staged mode until item 2 | the skills must already behave as item 2 needs; the person stands in for the orchestrator rule | self |
| D11 | Front door until item 2 | refine's description takes build-it's phrases ("build it", "work on X", "take this and run with it") and "resolve <slug>" for blocked work | a stub `work` skill now | the `work` skill belongs to item 2; users keep their habitual phrase | self |
| D12 | Ad-hoc reviews ("review this PR") | review covers them: with no work dir, the request or PR description stands in for the Brief, and the round goes to the user instead of `review.md` | drop ad-hoc review with workflow-review | workflow-review's PR mode is in use, and the lens procedure is the same | self |
| D13 | Scripts without a plan file | branch `work/<slug>`, worktree `<git-common-dir>/work-worktrees/<slug>`; `start` records the base as git config `branch.<branch>.workbase = "<base-branch> <sha>"`, which `resume` and `pr.py` read; drop `list`, numbering and `--plans-dir`; `pr.py open` gains `--draft` | pass `--base` on every call; keep parsing a plan | the plan is no longer in the repo; git config survives worktree removal and needs no transcription by the model | self |
| D14 | CI failure caused by the change | raise-pr records a Journal `problem` and sets status `implement` ("CI: <check> failed"), so the fix goes through review | raise-pr fixes it itself | keeps one artefact per skill and puts every fix through review | self |
| D15 | How a repo declares PR obligations (EOS) | raise-pr fills the repo's PR template (`.github/pull_request_template.md` or `.github/PULL_REQUEST_TEMPLATE/`) and follows PR conventions in its CONTRIBUTING or AGENTS file, including draft PRs | a per-repo config file | uses what repos already have; no new format | self |
| D16 | Evals | follow-up | in this change | no eval harness exists for persona skills; building one is its own item | self |
| D17 | create-skill's "get approval, then write" | replaced by this build's plan and code review | stop for approval of each skill | the user invoked build-it, which decides outside the interview | self |
| D18 | Session ID in Journal entries | `$ARCHIE_SESSION_ID` | ask the orchestrator | the container sets it (`agent/src/archie_agent/app.py`) | self |
| D19 | `~/.agents/skills` copies of workflow-plan and workflow-implement | leave them; report them to the user | delete them from the build | outside the repo and the branch, so deleting is a hard stop | self |
| D20 | Brain project directory | an existing `projects/<name>/` for the work (e.g. `archie` for archie-nexus), else the repo name, else `general` | always the repo name | matches the brain's existing layout | self |

## Requirements

- MUST add skills `refine`, `plan`, `implement`, `review` and `raise-pr` under
  `persona/skills/`, each with a description that names its triggers and the neighbours it
  must not fire on.
  - AC: `tests/test_skills.py::test_repo_persona_skills_are_discovered` passes with them.
- MUST define every artefact format, the brain layout, the `item.md` fields and the status
  transitions once, in `persona/skills/work/references/ARTEFACTS.md`, and have each skill point
  to it instead of restating formats.
  - AC: a test checks each of the five `SKILL.md` files names `../work/references/ARTEFACTS.md`
    and that every relative path the five skills name exists.
- MUST give each skill the reads, writes and stage rules in `work-skills.md` ("Shape" and
  "Stage rules"), D5 to D15, size scaling and the kinds of work.
  - AC: the code review's `general` reviewer traces each rule to text in the skills.
- MUST rework the scripts per D13.
  - AC: `tests/test_work_scripts.py` covers `start` (branch, worktree, recorded base, slug
    collision), `resume` after the worktree was deleted, `remove` with a leftover, and
    `pr.py open` returning `no remote` and `no change` without GitHub.
- MUST retire the skills and agent in D3 and add a `reviewer` agent pinned to `tier: deep`.
  - AC: `rg -l 'build-it|workflow-(plan|implement|review)|review-plan'` over the repo, excluding
    `plans/`, lists only test files that use the names as fixture data; `tests/test_agents.py`
    asserts `reviewer` is pinned to deep.
- MUST update `CONTRIBUTING.md`, `docs/config.md`, `docs/system-prompt.md` and the
  `workspaces.py` docstrings for the new names.
  - AC: covered by the `rg` check above.
- SHOULD keep each `SKILL.md` body to about 150 lines (the notes' budget); may exceed it when
  a cut would drop a stage rule.
  - AC: `wc -l persona/skills/{refine,plan,implement,review,raise-pr}/SKILL.md`.

Out of scope: the `work` skill, the `work_items` table and orchestrator rule (item 2), turning
off the question tool for work-item sessions, tracker interfaces beyond calling existing
plugins, evals, deleting `~/.agents/skills` copies, EOS rendering.

## Design

### Overview

Five skills and one support directory. The support directory owns the artefact formats and
the git/GitHub scripts. Each skill: read `item.md` and the artefacts it needs, do its work,
write its artefact, set `status`, then continue or stop by the Plan's `Run`.

### Code structure

```text
persona/skills/
  work/                      # no SKILL.md until item 2
    README.md                # what this directory is, who uses it
    references/ARTEFACTS.md  # layout, item.md, statuses, Brief, Plan, Journal, Review, Result, kinds
    scripts/worktree.py      # from build-it, reworked (D13)
    scripts/pr.py            # from build-it, reworked (D13)
  refine/SKILL.md
  plan/SKILL.md
  implement/SKILL.md
  review/SKILL.md
  review/references/LENSES.md     # from build-it CODE-REVIEW.md, generalised to any kind
  raise-pr/SKILL.md
  raise-pr/references/PR-BODY.md  # from build-it PR-BODY.md: title, body, repo template, browser evidence
persona/agents/reviewer.md        # replaces build-it-reviewer.md
tests/test_work_scripts.py        # replaces tests/test_build_it_worktree.py
tests/test_work_skills.py         # new: references resolve, retired names gone
```

### Data model

`item.md` frontmatter: `name` (title, required), `summary` (one line, required), `tags`
(list, required, includes `work`), `updated` (set by the brain), `status` (required, one of
`refine plan implement review blocked done cancelled`), `status_reason` (optional),
`source` (optional, `jira:FOO-1`, `github:org/repo#1`, `brain:<path>`), `workspace`
(optional, `/workspace/<repo>`). Body: `# Request` and the ask verbatim. Other files are plain
markdown without frontmatter, so they aren't indexed. Lifecycle: created by refine, never
deleted.

Status transitions: refine → plan → implement → review → (implement ⇄ review, at most two fix
rounds) → done; any active status → blocked → the stage the resolving refine sets; any →
cancelled. raise-pr runs inside the review stage after approval (D9) and on CI failure sets
implement (D14).

### Error handling

- A stage that can't finish (a question beyond the Brief, fix rounds exhausted, three failed
  approaches, invalid work) sets `blocked` with `status_reason`, appends a Journal `problem`
  when a Journal exists, tells the user to run "resolve <slug>", and stops.
- Script failures print `{"error": ...}` and exit 1, as now; the skills act on `error` and
  don't redo the script's work by hand.

## Milestones

### [ ] M1 — Artefact reference, refine and plan

- **Approach:** write `work/README.md`, `work/references/ARTEFACTS.md`, `refine/SKILL.md`,
  `plan/SKILL.md`. ARTEFACTS takes the template style of build-it's `PLAN-FORMAT.md` (rules,
  then a template per artefact) and the Plan rules (MUST/AC wording, vertical slices, tracer
  bullet, test seam, exact Verify, rulings `what — why — cost if wrong`, outline all steps,
  detail the next). refine takes build-it stage 1 steps 7 to 9 (decision map, interview,
  self-grill), made generic, plus intake from a tracker issue and the resolve mode. plan
  takes size scaling and ends with the self-check (D5). Follow create-skill's section order.
  Add `tests/test_work_skills.py` with the reference check.
- **Test seam:** the files on disk, through `discover_skills` and path checks.
- **Deliverable:** a session can turn a request into `item.md`, `brief.md` and `plan.md`.
- **Verify:** `scripts/dev test tests/test_skills.py tests/test_work_skills.py` passes.
- **Outcome:**

### [ ] M2 — Scripts reworked for work branches

- **Approach:** `git mv` build-it's scripts into `work/scripts/`, then apply D13. Replace
  `tests/test_build_it_worktree.py` with `tests/test_work_scripts.py`, following its subprocess
  pattern; use a local bare repo as `origin` for the `no change` case.
- **Test seam:** the scripts' CLI and JSON output.
- **Deliverable:** `start`, `resume`, `remove`, `open`, `push`, `ci` work without a plan file.
- **Verify:** `scripts/dev test tests/test_work_scripts.py` passes; `scripts/dev ruff check
  persona/skills/work tests/test_work_scripts.py` and `ruff format --check` on the same paths
  pass.
- **Outcome:**

### [ ] M3 — implement, review and raise-pr

- **Approach:** write the three skills, `review/references/LENSES.md` (from `CODE-REVIEW.md`:
  lenses `general` and `risk`, scope, evidence bar, output; plus kind-specific checks) and
  `raise-pr/references/PR-BODY.md` (from build-it's `PR-BODY.md`, without the plan link,
  with the repo-template rule and rulings worth a second look). implement takes build-it
  stage 3 and the worktree setup and baseline from stage 1; raise-pr takes stage 4 steps 6 to
  10. Add `persona/agents/reviewer.md` from `build-it-reviewer.md`. Extend
  `tests/test_work_skills.py` to all five skills.
- **Test seam:** the files on disk, as M1; `tests/test_agents.py` for the agent.
- **Deliverable:** the full flow, request to PR, is specified.
- **Verify:** the M1 tests and `tests/test_agents.py` pass; a `standard` worker dry-runs the
  five skills from the worktree files on a toy repo in `/tmp` with no remote and a brain dir
  under `projects/dryrun/work/`, and reports each place it had to guess. Pass: no guess that
  changes the outcome. The dry-run files are deleted afterwards.
- **Outcome:**

### [ ] M4 — Retire the old skills

- **Approach:** `git rm` the five skill directories and `build-it-reviewer.md`; update
  `tests/test_agents.py`, `CONTRIBUTING.md` (skill row), `docs/config.md`,
  `docs/system-prompt.md` and the `workspaces.py` docstrings. Add the retired-names check to
  `tests/test_work_skills.py` over `persona/`.
- **Test seam:** `tests/test_work_skills.py`, `tests/test_agents.py`.
- **Deliverable:** only the new skills remain; no stale references.
- **Verify:** the skill row and `tests/test_agents.py` pass; the `rg` AC lists only fixture
  tests.
- **Outcome:**

## Deviations

## Risks

- Skills can't be tested by a unit test; M3's dry run is the evidence that they're
  implementable, and it can't exercise refine's interview with a real user.
- After merge, `~/.agents/skills/workflow-plan` and `workflow-implement` become visible (D19).
- This build runs on the build-it copy in `/opt/archie`, which the change deletes from the
  repo; the running session is unaffected.

## Review

## Outcome

PR: pending

## Follow-ups

- Per-skill evals with partial and edge inputs (D16).
