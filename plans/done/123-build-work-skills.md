# 123 — Workflow skills: refine, plan, implement, review, raise-pr

Status: done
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
  frontmatter is written as-is and not indexed. A deleted file drops out of the index on the
  next refresh (`_needs_refresh`).
- The container exposes `ARCHIE_SESSION_ID` (set in `orchestrator/.../lifecycle.py`).
- Other references to the retired names: `persona/skills/council/SKILL.md` (workflow-review,
  review-plan, workflow-plan), `persona/skills/create-skill/SKILL.md` (its example),
  `docs/config.md` (`build-it-reviewer` as the pinned-tier example), `docs/system-prompt.md`
  (the build-it reviewer body as the subagent example), `docs/architecture.md` and
  `orchestrator/src/archie_orchestrator/workspaces.py` docstrings (`.git/build-it-worktrees/`
  as an example path), `CONTRIBUTING.md` (`tests/test_build_it_worktree.py`). Tests that use
  `build-it` or `workflow-review` as a string fixture (metrics, insights, compaction, TUI,
  session location, tool rows and summaries) are data, not references.
- Copies of `workflow-plan` and `workflow-implement` exist in `~/.agents/skills/`, outside the
  repo. Persona skills override them by name, so once the persona copies go, those copies
  become visible.
- Three unfinished build-it branches exist in the user's checkout (`build-it/079-...`,
  `087-...`, `122-...`).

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
| D1 | Where artefacts live before work items | Brain dir `projects/<project>/work/<slug>/`: `item.md` (indexed entry; frontmatter holds title, status, status_reason, source, workspace; body is the request verbatim) plus plain `brief.md`, `plan.md`, `journal.md`, `review.md`, `result.md`. Skills change only `item.md`'s frontmatter lines, with `edit` after re-reading the file (the brain re-serialises frontmatter on every write), never its body | one brain file per piece of work; a plan file in the repo; a separate `request.md` (the notes' first sketch) | maps one-to-one onto the `work_items` columns, keeps plans out of repos, and the brain is mounted in every session; folding the request into `item.md` keeps the status beside the ask in one indexed entry, and `edit` on a frontmatter line can't touch the body | user Q1 |
| D2 | Skill names | plain `refine`, `plan`, `implement`, `review`, `raise-pr` | `work-` prefix | match the `work_items` status values and the item 2 stage prompt ("run plan on W-42"). The collision risk for `plan` and `review` is handled in the descriptions, which name the work-dir triggers and say NOT FOR general planning, roadmaps or quick reads | user Q2 |
| D3 | Retire the old skills in this change | delete `build-it`, `workflow-plan`, `workflow-implement`, `workflow-review`, `review-plan` and the `build-it-reviewer` agent | keep them alongside until a later PR | two sets of skills triggering on "build it" or "review this" would misfire; the notes list them as retired by this item | self |
| D4 | Home for the shared artefact reference and scripts | `persona/skills/work/` with no `SKILL.md`: `references/ARTEFACTS.md`, `scripts/worktree.py`, `scripts/pr.py`. Skills read these with `read` or `shell` at `<skill-dir>/../work/...`; the skill tool's `references` can't load them, because it rejects `..` and lists only the skill's own files | a copy per skill; inside `refine/`; a brain entry | discovery skips a directory without `SKILL.md` (`_scan_directory`), and item 2's `work` skill adds its `SKILL.md` there; copies drift; a brain entry isn't versioned with the skills | self |
| D5 | Plan review | no separate plan-review subagent: plan ends with a self-check against the Plan rules, and review checks the Plan against the Brief | keep build-it's plan reviewer | the notes' stage table has none, and "small changes get the full process" is a listed problem; review already judges the plan because "the plan can be wrong" | self |
| D6 | How review stays independent | the review session always spawns one fresh-context `reviewer` subagent per lens (the `reviewer` agent, pinned deep; else `default` on the deep tier; `archie-worker-deep` on Kiro, as build-it does) and writes the round from their findings. Read-only applies to the subagents; the review session writes `review.md`, `item.md` and, on approval, delivers (D9) | review in-session when the session is already fresh (staged) | one code path for combined and staged runs; the session writing the round never reviews its own work | self |
| D7 | Round verdict | A round is `changes requested` when it raises any ❌, ⚠️ or ℹ️, else `approved`. implement resolves every finding with `Fixed: <sha>`, `Declined: <evidence>` or `Blocked: <reason>`; Fixed and Declined close it, Blocked blocks the item. The next round checks the fix diff and earlier resolutions with the lenses that raised findings, and doesn't re-raise a Declined finding unless its evidence is wrong. The third round (after two fix rounds) approves if no ❌ remains, moving open ⚠️/ℹ️ to Result's follow-ups, and blocks if a ❌ remains. ❓ never decides the verdict; implement answers each with `Answered: <answer>` and fixes the code if the answer shows a problem. A fix round for a CI failure (D14) counts toward the two | approve with open ℹ️ | keeps build-it's "fix every agreed ℹ️" habit while bounding the loop as the notes require | self |
| D8 | Who writes Result | whoever sets `done` or `cancelled`: review on approval for work with no PR or tracker delivery, raise-pr after CI, the decompose delivery in review after the issues exist, refine when cancelling | review always writes it on approval | `work-items.md` sets `result` only on done or cancelled, and a CI failure after approval would otherwise leave a Result on unfinished work | self |
| D9 | How the stage is recorded, and delivery | `status` and `status_reason` in `item.md`, set by each skill at its end. After an approved round the review session delivers: PR work runs raise-pr in the same session; decompose creates the approved issue set in the tracker, re-reading each; other kinds have nothing left to deliver | a `deliver` or `raise-pr` status | the status values stay exactly item 2's CHECK list; `work-items.md` requires decompose's review to check the set before anything is written | self |
| D10 | Combined and staged runs before item 2 | Plan records `Run: combined` or `staged`. Combined continues to the next skill in the session; staged ends and tells the user the next prompt (`run implement on <slug>`). refine always continues into plan in its own session; that is a pre-item-2 shortcut, and item 2's gates and stage rule may end refine at its boundary instead | no staged mode until item 2 | the skills must already behave as item 2 needs; the person stands in for the orchestrator rule | self |
| D11 | Front door, resolve and cancel until item 2 | refine's description takes build-it's phrases ("build it", "work on X", "take this and run with it"), "resolve <slug>" for blocked work and "cancel <slug>". refine also turns away trivial, fully specified requests (just do them, no artefacts) | a stub `work` skill now | the `work` skill belongs to item 2; users keep their habitual phrase; refine is the only interactive stage | self |
| D12 | Ad-hoc reviews ("review this PR") | review covers them: with no work dir, the request or PR description stands in for the Brief, and the round goes to the user instead of `review.md` | drop ad-hoc review with workflow-review | workflow-review's PR mode is in use, and the lens procedure is the same | self |
| D13 | Scripts without a plan file | branch `work/<slug>`, worktree `<git-common-dir>/work-worktrees/<slug>`; `start` records the base as git config `branch.<branch>.workbase = "<base-branch> <sha>"`, which `resume` and `pr.py` read; drop `list`, numbering and `--plans-dir`; `pr.py open` gains `--draft` | pass `--base` on every call; keep parsing a plan | the plan is no longer in the repo; git config survives worktree removal and needs no transcription by the model | self |
| D14 | CI failure caused by the change | raise-pr records a Journal `problem` and sets status `implement` ("CI: <check> failed"), so the fix goes through review; the next review approval runs raise-pr again, which updates the PR. If both fix rounds are spent, raise-pr blocks instead. `ci` returning `timeout` or `none` sets done, with "CI still running" or "CI: none" in Result. After CI, raise-pr removes the worktree with `worktree.py remove`, passing the setup leftovers implement recorded in the Journal; refine's cancel does the same when a worktree exists | raise-pr fixes it itself | keeps one artefact per skill and puts every fix through review | self |
| D15 | How a repo declares PR obligations (EOS) | raise-pr fills the repo's PR template (`.github/pull_request_template.md` or `.github/PULL_REQUEST_TEMPLATE/`) and follows PR conventions in its CONTRIBUTING or AGENTS file, including draft PRs | a per-repo config file | uses what repos already have; no new format | self |
| D16 | Evals | follow-up | in this change | no eval harness exists for persona skills; building one is its own item | self |
| D17 | create-skill's "get approval, then write" | replaced by this build's plan and code review | stop for approval of each skill | the user invoked build-it, which decides outside the interview | self |
| D18 | Session ID in Journal entries | `$ARCHIE_SESSION_ID` | ask the orchestrator | the container sets it | self |
| D19 | `~/.agents/skills` copies of workflow-plan and workflow-implement | leave them; report them to the user | delete them from the build | outside the repo and the branch, so deleting is a hard stop | self |
| D20 | Brain project directory and slug lookup | an existing `projects/<name>/` for the work (e.g. `archie` for archie-nexus), else the repo name, else `general`. Slugs are unique across projects: refine checks `projects/*/work/<slug>/` before creating, and every skill finds work with that glob | always the repo name; slugs unique per project | matches the brain's layout; "run plan on <slug>" then needs no project | self |
| D21 | Small work | Small: a short Brief, a one-step Plan, the `general` lens only, `Run: combined`; the D7 loop is unchanged | "one round" as in the notes | a Small change that a reviewer finds broken still needs its fix reviewed; one lens is what keeps Small cheap | self |
| D22 | Re-running a stage after a crash or interruption | every skill starts by reconciling: plan rewrites `plan.md`; implement checks Journal `done` entries against `git log` and each step's Verify, and keeps uncommitted work after verifying it; review starts a new round only when the last round is complete; raise-pr re-runs `pr.py open`, which updates an existing PR | treat a crash as blocked | the item keeps its stage status, so re-running the stage is the natural resume, and build-it's resume rule already works this way | self |
| D23 | Where roadmap and project planning go | nowhere in these skills: plan's NOT FOR names roadmaps (write a brain note) and refine routes large multi-deliverable requests to the decompose kind | keep a roadmap mode | the notes say roadmaps are brain notes and large projects are decomposed into tracker issues | self |

## Requirements

- MUST add skills `refine`, `plan`, `implement`, `review` and `raise-pr` under
  `persona/skills/`, each with a description that names its triggers and the neighbours it
  must not fire on.
  - AC: `tests/test_skills.py::test_repo_persona_skills_are_discovered` passes, and
    `tests/test_work_skills.py` finds all five.
- MUST define every artefact format, the brain layout, the `item.md` fields and the status
  transitions once, in `persona/skills/work/references/ARTEFACTS.md`, and have each skill point
  to it instead of restating formats.
  - AC: `tests/test_work_skills.py` checks each of the five `SKILL.md` files names
    `../work/references/ARTEFACTS.md` and that every relative path the five skills name
    exists.
- MUST put each rule in the Rule map (Design) in the skill or reference it names.
  - AC: the code review's `general` reviewer checks every Rule map row against the named file
    and reports each missing or contradicted row as a finding.
- MUST rework the scripts per D13.
  - AC: `tests/test_work_scripts.py` covers `start` (branch, worktree, recorded base, slug
    collision), `resume` after the worktree was deleted, `remove` with a leftover, and
    `pr.py open` returning `no remote` and `no change` without GitHub.
- MUST retire the skills and agent in D3, add a `reviewer` agent pinned to `tier: deep`, and
  leave no references to the retired names outside `plans/` and fixture data.
  - AC: `rg -l 'build-it|build_it|workflow-(plan|implement|review)|review-plan' -g '!plans/**'`
    lists only the fixture tests named in Context and `tests/test_work_skills.py` (whose
    search terms they are); `tests/test_agents.py` asserts `reviewer` is pinned to deep.
- SHOULD keep each `SKILL.md` to about 150 lines (the notes' budget); may exceed it when a cut
  would drop a Rule map row.
  - AC: `wc -l persona/skills/{refine,plan,implement,review,raise-pr}/SKILL.md`.

Out of scope: the `work` skill, the `work_items` table and orchestrator rule (item 2),
`gates` and the current `session_id` (item 2 columns with no file equivalent yet), turning off
the question tool for work-item sessions, tracker interfaces beyond calling existing plugins,
evals, deleting `~/.agents/skills` copies, EOS rendering.

## Design

### Overview

Five skills and one support directory. The support directory owns the artefact formats and
the git/GitHub scripts. Each skill: find the work dir, reconcile (D22), read the artefacts it
needs, do its work, write its artefact, set `status`, then continue or stop by the Plan's
`Run`.

### Code structure

```text
persona/skills/
  work/                      # no SKILL.md until item 2
    README.md                # what this directory is, who uses it
    references/ARTEFACTS.md  # layout, item.md, statuses, Brief, Plan, Journal, Review, Result, kinds, shared rules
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
(optional, `/workspace/<repo>`). Body: `# Request` and the ask verbatim, never edited (D1).
Other files are plain markdown without frontmatter, so they aren't indexed. Decompose drafts
its issue set in `issues.md` in the work dir: an output, like code in a worktree. Lifecycle:
created by refine, never deleted.

Status transitions: refine → plan → implement → review → (implement ⇄ review, at most two fix
rounds) → done; any active status → blocked → the stage the resolving refine sets; any →
cancelled (refine). Delivery runs inside the review stage after approval (D9); raise-pr's CI
failure sets implement (D14).

### Rule map

The AC for the third requirement. "ART" is `work/references/ARTEFACTS.md`.

| Rule (source) | Where |
|---|---|
| Skills read artefacts and write one; no dependence on the conversation (Shape) | ART |
| Formats: Brief, Plan, Journal, Review, Result, `item.md` (Artefacts) | ART |
| Decide, don't ask, outside refine and the hard stops (Carried over) | ART shared rules |
| Research only what changes a decision (Carried over) | ART shared rules |
| Done means verified; report the rest as not verified (Carried over) | ART shared rules |
| Hard stops: destructive or irreversible, three failed approaches, invalidating discovery (Carried over) | ART shared rules |
| Blocked: set status and reason, Journal `problem`, tell the user, stop (work-items Blocked) | ART shared rules |
| `TBD` plus an open question rather than an invented fact (EOS) | ART shared rules |
| Re-read after every external write (EOS) | ART shared rules |
| Kinds of work table (Kinds of work) | ART |
| Ask only what changes the outcome, one decision per question, with a recommendation, never a lookup fact, at most 10 (refine) | refine |
| Brief ready when nothing open would change the outcome; link a ticket, record only what refine added (refine, Artefacts) | refine |
| Refuse to write a weak issue (EOS) | refine (intake) and ART kinds (decompose) |
| Resolve and cancel modes; trivial requests turned away (D11) | refine |
| Plan never asks; a question beyond the Brief blocks (plan) | plan |
| Size scaling; Run combined or staged (Size scaling, D10, D21) | plan |
| Outline every step, detail only the next, Verify per step, M1 tracer bullet, test seam (Artefacts, EOS, Carried over) | ART Plan rules |
| Plan self-check (D5) | plan |
| Done only when Verify passed, evidence in Journal; deviation logged; Plan not edited (implement) | implement |
| Bug fix starts with a failing test (Carried over) | implement |
| Finding triage Fix / Decline with evidence / Block; findings are claims (EOS, Carried over) | implement |
| Worktree via `worktree.py`; baseline; commits on the work branch (Carried over) | implement |
| Review against Brief requirements, Journal as claims, never edits, lenses by kind (review) | review, LENSES |
| Verdict and fix-round limit (D7) | ART Review + review |
| Delivery after approval (D9) | review |
| Ad-hoc review (D12) | review |
| PR template and draft convention; conventional title under 100 chars from the final diff; why/what/testing/risk/≤3 rulings; link the source issue, never a plan file; browser evidence with the secrets check (raise-pr, D15) | raise-pr, PR-BODY |
| CI wait and failure handling (D14) | raise-pr |
| Re-run reconciliation (D22) | each skill |

### Error handling

- A stage that can't finish (a question beyond the Brief, fix rounds exhausted, three failed
  approaches, invalid work) sets `blocked` with `status_reason`, appends a Journal `problem`
  when a Journal exists, tells the user to say "resolve <slug>", and stops.
- A crashed or interrupted session leaves the item at its stage; re-running the stage
  reconciles (D22).
- Script failures print `{"error": ...}` and exit 1, as now; the skills act on `error` and
  don't redo the script's work by hand.

## Milestones

### [x] M1 — Artefact reference, refine and plan

- **Approach:** write `work/README.md`, `work/references/ARTEFACTS.md`, `refine/SKILL.md`,
  `plan/SKILL.md`. ARTEFACTS takes the template style of build-it's `PLAN-FORMAT.md` (rules,
  then a template per artefact), the Plan rules, the status transitions with D7's verdict, and
  the shared rules from the Rule map. refine takes build-it stage 1 steps 7 to 9 (decision map,
  interview, self-grill), made generic, plus tracker intake, resolve and cancel. plan takes
  size scaling and ends with the self-check (D5). Follow create-skill's section order. Add
  `tests/test_work_skills.py` with the reference check for the skills that exist.
- **Test seam:** the files on disk, through `discover_skills` and path checks.
- **Deliverable:** a session can turn a request into `item.md`, `brief.md` and `plan.md`.
- **Verify:** `scripts/dev test tests/test_skills.py tests/test_work_skills.py` passes.
- **Outcome:** `work/README.md`, `work/references/ARTEFACTS.md` (321 lines: layout, `item.md`,
  statuses, shared rules, kinds, Brief, Plan, Journal, Review, Result), `refine/SKILL.md`
  (127 lines) and `plan/SKILL.md` (104 lines). `tests/test_work_skills.py` checks the skills
  exist, `work/` has no `SKILL.md`, each skill names ARTEFACTS.md and every path it names
  exists. Before M2 the path check failed on refine's `../work/scripts/worktree.py`, as
  intended; after M2, 60 passed with the skill and script tests.

### [x] M2 — Scripts reworked for work branches

- **Approach:** `git mv` build-it's scripts into `work/scripts/`, then apply D13. Replace
  `tests/test_build_it_worktree.py` with `tests/test_work_scripts.py`, following its subprocess
  pattern; use a local bare repo as `origin` for the `no change` case. Change the skill row in
  `CONTRIBUTING.md` to `scripts/dev test tests/test_skills.py tests/test_plugin_layout.py
  tests/test_work_skills.py tests/test_work_scripts.py`.
- **Test seam:** the scripts' CLI and JSON output.
- **Deliverable:** `start`, `resume`, `remove`, `open`, `push`, `ci` work without a plan file.
- **Verify:** `scripts/dev test tests/test_work_scripts.py` passes; `scripts/dev ruff check`
  and `scripts/dev ruff format --check` on `persona/skills/work tests/test_work_scripts.py`
  pass.
- **Outcome:** `worktree.py` (start, resume, remove) and `pr.py` (open with `--draft`,
  push, ci) moved to `persona/skills/work/scripts/` and read the base from git config
  `branch.work/<slug>.workbase`. `tests/test_work_scripts.py` has 10 tests (start, slug
  collision, resume after deletion, non-work branch, remove with and without leftovers, pr.py
  `no remote`, `no change` against a bare origin, non-work branch, missing base): 60 passed
  with the skill tests; ruff check and format clean. CONTRIBUTING's skill row now names the
  new test files. Committed before M1, because M1's path check needs the moved script.

### [x] M3 — implement

- **Approach:** write `implement/SKILL.md` from build-it stage 3, the worktree setup and
  baseline from stage 1 step 4 to 5, and the resume rule; add the kinds guidance it needs by
  pointing at ART. Extend `tests/test_work_skills.py`.
- **Test seam:** the files on disk, as M1.
- **Deliverable:** a session can take a Plan to Journal entries and committed work.
- **Verify:** `scripts/dev test tests/test_skills.py tests/test_work_skills.py` passes.
- **Outcome:** `implement/SKILL.md` (123 lines): reconcile, worktree setup and baseline,
  build mode (detail the step, tests, Verify, commit, `done` entry; deviations without editing
  the Plan) and fix mode (Fixed / Declined / Answered / Blocked, CI failures). The path check
  now covers it: 52 passed.

### [x] M4 — review and raise-pr

- **Approach:** write `review/SKILL.md`, `review/references/LENSES.md` (from `CODE-REVIEW.md`:
  lenses `general` and `risk`, scope, evidence bar, output, plus kind-specific checks),
  `raise-pr/SKILL.md` and `raise-pr/references/PR-BODY.md` (from build-it's `PR-BODY.md`,
  without the plan link, with the repo-template rule and rulings worth a second look). Add
  `persona/agents/reviewer.md` from `build-it-reviewer.md` and its pin test in
  `tests/test_agents.py`. Extend `tests/test_work_skills.py` to all five skills.
- **Test seam:** the files on disk; `tests/test_agents.py` for the agent.
- **Deliverable:** the full flow, request to PR, is specified.
- **Verify:** `scripts/dev test tests/test_skills.py tests/test_work_skills.py tests/test_agents.py`
  passes. A `standard` worker dry-runs all five skills from the worktree files on a toy repo in
  `/tmp/dryrun` with no remote (so D20 picks `projects/dryrun/`), with refine's answers
  supplied, and reports every place it had to guess. A Kiro worker can't spawn subagents, so
  it runs review's lenses inline; that part of D6 is expected to differ. Pass: no other guess
  that changes the outcome.
  Afterwards `projects/dryrun/` and the toy repo are deleted and `brain_search dryrun` returns
  nothing.
- **Outcome:** `review/SKILL.md` (117 lines), `review/references/LENSES.md`,
  `raise-pr/SKILL.md` (109 lines), `raise-pr/references/PR-BODY.md`, `persona/agents/reviewer.md`
  and its pin test; implement also runs every check on the whole change before handing on.
  The dry run took `greet --shout` from request to `status: done` (Brief, one-step Plan, one
  commit, round 1 approved inline, `no remote`, worktree removed, Result). It reported three
  outcome-changing guesses, all fixed: small size suppressed the `risk` lens even for a CLI
  flag (risk triggers now override size); no rule for a session without subagents (D6
  deviation below); `--leftover __pycache__/` was refused because `remove` matched files only
  (deviation below, new test). Also fixed: leftovers from the checks, `status_reason` in build
  mode, how to append to Journal and Review, quoting YAML values in `item.md`, globbing under
  the brain root, raise-pr skipping the PR body when there is no remote, and not re-reading
  ARTEFACTS within one session. Rejected: "worktrees under `.git/` may break tooling" (build-it
  used the same layout, and `workspaces.locate` handles it). `scripts/dev test
  tests/test_skills.py tests/test_work_skills.py tests/test_work_scripts.py tests/test_agents.py`:
  76 passed; ruff clean. Dry-run files deleted; `brain_search dryrun` returns `[]`.

### [x] M5 — Retire the old skills

- **Approach:** `git rm` the five skill directories and `build-it-reviewer.md`; remove its pin
  test; update `council/SKILL.md`, `create-skill/SKILL.md`, `CONTRIBUTING.md` (skill row),
  `docs/config.md`, `docs/system-prompt.md`, `docs/architecture.md` and the `workspaces.py`
  docstrings. Add the retired-names check over `persona/` and `docs/` to
  `tests/test_work_skills.py`.
- **Test seam:** `tests/test_work_skills.py`, `tests/test_agents.py`.
- **Deliverable:** only the new skills remain; no stale references.
- **Verify:** the skill row from M2 and `tests/test_agents.py` pass; the `rg` AC lists only the
  fixture tests and `tests/test_work_skills.py`.
- **Outcome:** removed the five skill directories and `build-it-reviewer.md` (and its pin
  test); council now points to review, create-skill's example to raise-pr, and the docs and
  `workspaces.py` docstrings use `reviewer` and `.git/work-worktrees/`.
  `test_retired_skills_are_gone_and_unreferenced` checks no retired `SKILL.md` remains and no
  `.md` under `persona/` or `docs/` names one; it first failed on empty directories git left
  behind, so it checks for `SKILL.md`, which is what discovery reads. Skill row plus
  `tests/test_agents.py`: 137 passed. The `rg` AC lists the seven fixture tests and
  `tests/test_work_skills.py`, nothing else.

## Deviations

- After PR review (user): build-it stays, with everything it needs (`build-it/` and its
  scripts, `build-it-reviewer`, `tests/test_build_it_worktree.py`), unchanged until work items
  run. D3 now retires only `workflow-plan`, `workflow-implement`, `workflow-review` and
  `review-plan`. refine drops build-it's trigger phrases ("build it", "build this end to end")
  and points to build-it instead (D11).
- After PR review (user): raise-pr is a generic skill for any change in any session. It creates
  a branch and commits when needed, writes the PR and reports; it doesn't wait for CI, clean up
  worktrees, write Result or set status. Those move into review's "Delivering code" step (D8,
  D9, D14). `pr.py` moved to `raise-pr/scripts/`, works on any non-base branch (base from
  `--base`, the recorded `workbase`, or the remote default), refuses to push main, master or
  the base, and `ci` now waits up to `--settle` seconds (default 90) for checks to register,
  because in this build it reported `none` right after a push.
- After PR review (user): D5 reversed. "Reviews should never self-check and a review of the
  plan is critical." plan now writes a draft and has every Plan, whatever its size, reviewed
  by a fresh-context `reviewer` subagent against `plan/references/PLAN-REVIEW.md` (adapted
  from build-it's PLAN-REVIEW.md and review-plan's criteria to the Brief/Plan format). It fixes
  or rejects each finding, blocks for refine when a finding needs an outcome decision, runs a
  second pass only after fixing a ❌, and records the passes in `plan.md`. A session that
  can't spawn subagents blocks rather than reviewing itself. ARTEFACTS gains the shared rule
  "never review in-session".
- Following that rule, review's inline fallback for sessions without subagents (an M4
  deviation) is gone: plan and review now leave the stage pending and stop, naming the session
  to use. The size table moved to ARTEFACTS so the plan reviewer can read it, and plan gained a
  review-only mode for "review the plan for <slug>" or a plan file.
- After PR review (user): the `work` skill moves forward from item 2 so the new skills can be
  tried before the orchestrator exists. `persona/skills/work/SKILL.md` is the front door
  ("work on ...", "continue <slug>", "what work is in flight"): it starts new work with
  refine, resumes existing work at its status, follows the stages without re-chaining them,
  and reports the Result. In staged runs the user says `continue <slug>` in a new session in
  place of the orchestrator rule. build-it keeps "build it"; refine gives up "work on ..." to
  work. `work/README.md` is folded into the skill.
- After PR review (user): the stage skills are independent. refine, plan, implement, review and
  raise-pr take inputs and write one temp file (`mktemp /tmp/<kind>-XXXXXX.md`, starting with
  an `Outcome:` line, the reply ending `Output: <path>`), and know nothing about the pipeline:
  no `item.md`, statuses, brain paths, next stages or the work directory. Each owns its output
  format (Brief in refine, Plan in `plan/references/PLAN-FORMAT.md`, Journal in implement,
  Review round in review). The work skill now owns the whole pipeline in
  `work/references/ARTEFACTS.md`: storing outputs, statuses, run mode (an item.md `run` field,
  from the Plan's size), fix rounds, worktrees, resolve and cancel, delivery (raise-pr, CI,
  cleanup, decompose issues) and the Result. implement marks steps with a `Step: M<n>` commit
  trailer, so reconciling after a crash needs only git. Plan review and lens reviewers stay
  inside plan and review.
- After comparing mattpocock/skills (b2fb441) with the owner: decomposed issues state their out of
  scope and avoid file paths; work claims the source issue at intake (and releases it on
  cancel); plans may sequence wide mechanical changes expand–contract; the Brief keeps the
  user's reasons; refine checks for existing implementations and earlier decisions. From
  wayfinder: a decomposition may write decision issues for the Brief's Open decisions, linked
  as blockers; a new `decision` kind delivers the recorded answer (the user decides in refine,
  or confirms implement's recommendation at delivery) and closes the decision issue; the epic
  keeps one index comment. Roadmaps live wherever the project keeps them, not only in the
  brain. A `diagnose` skill adapted from `diagnosing-bugs` is a separate issue.

- M4: D6 gains a fallback for sessions that can't spawn subagents (Kiro workers): a review
  session that didn't implement the work reviews each lens inline and marks it
  `(inline)`; one that did implement it blocks. Found by the dry run.
- M4: `worktree.py remove --leftover` also accepts a directory and deletes the untracked
  files inside it, because `git status --short` (what implement records) shows new
  directories, not their files. Found by the dry run.
- Review: posting Result to the source issue is now authorised in ARTEFACTS (only for done
  work, with no brain paths; cancelled work asks first), from `work-items.md` ("Result is the
  closing comment"); before, ARTEFACTS asked for it without a Decision behind it.
- Review: resolve mode writes a Journal `decision` starting `resolved:`, which resets the
  fix-round count, tells implement what to do, and lets plan tell a re-plan from a crash
  re-run. Review rounds carry a time in their heading so review's reconcile step can tell an
  unfinished delivery from a new fix round. A finding's last resolution counts.
- Review: `worktree.py remove` refuses the main checkout before deleting anything, and
  `resume` checks the recorded base before recreating a worktree.

## Risks

- Skills can't be tested by a unit test; M4's dry run is the evidence that they're
  implementable, and it can't exercise refine's interview with a real user.
- After merge, `~/.agents/skills/workflow-plan` and `workflow-implement` become visible (D19).
- The three unfinished build-it branches lose their skill once sessions pick up the new
  persona; they would need finishing by hand or on an older image.
- The resolve and re-run paths (`resolved:` entries, round times, the fix-round count) were
  reworked in the second code-review round and haven't had a third review or a dry run. A
  wrong reading strands work at a status; the fix is a manual `item.md` edit.
- M4's dry run can't exercise review spawning `reviewer` subagents (D6); that path is first
  exercised in real use.
- This build runs on the build-it copy in `/opt/archie`, which the change deletes from the
  repo; the running session is unaffected.

## Review

- Plan review: pass 1 raised 2 ❌, 13 ⚠️ and 9 ℹ️.
  - Fixed: the `rg` AC now covers council, create-skill and `docs/architecture.md` (M5) and
    `build_it`; carried-over and EOS rules are in the Rule map, which is now the AC; Result
    timing (D8); cancel owner (D11); `item.md` body rule (D1); "open" finding (D7); Small (D21);
    refine-into-plan as a pre-item-2 shortcut (D10); D2 collision note; D6 Kiro fallback;
    trivial work (D11); decompose delivery (D9); roadmap planning (D23); cross-project slugs
    (D20); Context completed; build-it branches risk; crash handling (D22); gates and
    session_id out of scope; review read-only scope (D6); dry-run cleanup (M4); M3 split into
    M3 and M4.
  - Rejected: "M1 isn't a tracer bullet". The handoffs between stages (statuses, verdict,
    Result, delivery) are all fixed in ARTEFACTS.md in M1, which is what a tracer bullet would
    prove; thin drafts of later skills would only be rewritten.
- Plan review pass 2: 3 ⚠️ and 6 ℹ️, all fixed: `..` paths read with `read` (D4); CI fix
  rounds count and `timeout`/`none` handling (D7, D14); worktree cleanup owner (D14); re-read
  `item.md` before editing (D1); ❓ resolution (D7); first AC pins the five names; skill row
  changes in M2; the dry run's inline review and project name (M4, Risks).
- Code review: roles `general` and `risk` (risk ran because the diff changes script CLIs, file
  deletion in `remove`, and instructions for external writes). Two rounds.
  - Round 1, general: 1 ❌ (refine lacked the weak-issue rule from the Rule map), 5 ⚠️
    (review's reconcile deadlocked after an interruption; contradictory later-round lens
    rules; ❓ on an approved round dropped; the `review round` entry only mentioned for CI
    fixes; resolve mode vs `Blocked:` and the fix-round budget), 3 ℹ️ (plan crash vs
    re-plan, resume docstring, `pr.py ci` exit 1), 2 ❓ (several PR templates; the blocked
    round's heading). All fixed or answered in c758513.
  - Round 1, risk: 2 ⚠️ (`remove` accepted the main checkout and deleted leftovers there,
    reproduced by the reviewer; Result posted to the source issue without authorisation and
    could leak brain paths), 3 ℹ️ (resume created a worktree before failing; directory
    leftovers could catch later files, now narrowed by implement's rule to name only
    directories setup made whole; ad-hoc review worktree cleanup). All fixed. ❓ on the
    unfinished build-it branches: answered in the PR body and the final report.
  - Round 2, general: 1 ❌ (after a CI fix, review's new reconcile rule re-delivered instead of
    reviewing the fix), 4 ⚠️ (a resolved `Blocked:` re-blocked at hand-on; a resolved blocked
    round re-blocked in review; raise-pr's fix-round count ignored the reset; implement's mode
    check missed re-plans and resolved CI failures), 3 ℹ️ (CI fix mode touching follow-ups;
    stale "written by implement"; a long line), 1 ❓ (old `done` entries after a re-plan). All
    fixed: round times, `resolved:` entries read first, last-resolution rule, one count
    definition, re-plan date filter.
  - Round 3, after the user's feedback, on `a6720e6...HEAD`, `general` and `risk`:
    - risk: 3 ⚠️, all fixed: raise-pr could put a change on a shared branch such as
      `develop` and push it (the skill now always branches unless the branch is the change's
      own); `push` missed a non-main default branch without `origin/HEAD` (it now asks GitHub,
      with a test); `ci`'s settle wait sat outside `--timeout` (now one total budget, with
      timeouts on every gh call). 2 ℹ️ fixed (merge-base error names the base; docstring on when
      `no change` needs gh). ❓ on secrets: guidance only, as build-it had; left as is.
    - general: 3 ⚠️, all fixed: review's re-delivery had no worktree (Delivering code now
      resumes it); no test for `ci` returning `none` and for default-branch refusals (added).
      5 ℹ️ fixed (docstring on base fallback, shell timeout wording, skip CI with no PR,
      "implement's last `done` entry", raise-pr not asking inside the work skills). ❓ on
      cleanup after a CI failure: intended; now explicit.
  - Spec check: every MUST traces to the Rule map, the tests in `tests/test_work_skills.py`
    and `tests/test_work_scripts.py`, or `tests/test_agents.py`; nothing in the diff traces to
    no requirement except the dry-run fixes, logged as deviations.
- Merge risk: medium: every session that would have loaded build-it or a `workflow-*` skill
  now follows the new skills, so an instruction defect misroutes or stalls agent work across
  sessions; it can't lose data (the only deletion, `worktree.py remove`, refuses the main
  checkout and tracked or unnamed files) and a revert restores the old skills.

- Plan review addition: a standard worker followed `PLAN-REVIEW.md` on a toy Plan with planted
  defects (an uncovered requirement, two non-existent files, a generic ruling, "Verify: test
  it", no test seam) and caught all of them; its notes on unclear wording (severity per check,
  where an uncovered requirement goes, the size table living in another file) are fixed. Code
  review (`general`, one round): 4 ⚠️ (the new shared rule contradicted review's inline
  fallback; plan and review each sent plan checks to the other; the size table was out of the
  reviewer's reach; a no-subagent block looped through resolve), 4 ℹ️ (Plan finality wording,
  idempotency check lost from review-plan, Brief decisions not checked, recording and open ❌
  after pass 2), 1 ❓ (explicit "re-plan" request). All fixed; an open ❌ after two passes now
  blocks instead of going to Risks.
- work skill: code review (`general`, one round) raised 1 ⚠️ (work's step 2 missed the
  subagent-pending stop) and 5 ℹ️ (the staged next prompt set in two places, now owned by
  ARTEFACTS, Status; the example reported twice; existing-work routing in two skills; no
  `plan.md` yet; the build-it trigger test was too narrow, now checks every build-it phrase
  across all six skills and fails on a planted trigger), 1 ❓ (refine resuming by slug at
  `status: refine`, now explicit). All fixed.
- Independent stages: a standard worker dry-ran `work` end to end on a toy repo (reviewers as
  marked stand-ins, since a worker can't spawn subagents) and reached `done` with a local
  branch. Code review (`general`, one round) raised 9 ⚠️ and 6 ℹ️, and the dry run 24 notes;
  all agreed ones fixed. The main ones: the fix-round count included the round just stored (one
  fix was all the budget allowed) and nits spent the budget; `status_reason` never reset;
  pending outputs were stored as real ones; raise-pr wasn't told `work/<slug>` is the change's
  branch; a recreated worktree and resumed delivery skipped setup and `resume`; resolve didn't
  pass the finding to implement; raise-pr's Outcome was dropped when stored; Result lost
  follow-ups and Not verified sources; the stages still named the work skill in their
  triggers. CI rounds are now counted from a work-only `ci` Journal tag, and outputs are copied
  with `shell` rather than re-sent through `write`.
- mattpocock-inspired changes: code review (`general`), two rounds. Round 1: 1 ❌ (the
  "investigation, then the user confirms" decision path had no step that could ask the user),
  6 ⚠️, 4 ℹ️, 2 ❓; all fixed. Round 2: 3 ⚠️ (the epic search didn't skip claimed issues;
  decision issues couldn't be blocked; delivery wasn't safe to re-enter), 5 ℹ️, 2 ❓ (GitHub
  epics; decomposing an epic itself); all fixed. Not dry-run.

## Outcome

Five work skills (refine, plan, implement, review, raise-pr), the shared `work/` directory
(ARTEFACTS.md, worktree.py, pr.py) and the `reviewer` agent replace build-it, the three
`workflow-*` skills, review-plan and build-it-reviewer. Evidence: full suite 6933 passed
before code review; the skill row plus `tests/test_agents.py` 139 passed after the last fix;
`ruff check .` and `ruff format --check .` clean; the M4 dry run reached `done` end to end.
Not verified: refine's interview with a real user, review spawning `reviewer` subagents, a
real PR and CI wait through raise-pr, and the round-2 resolve paths in a run.

PR: https://github.com/simon-downes/archie-nexus/pull/103

## Follow-ups

- build-it's When Not to Use still points to `workflow-plan` and `workflow-implement`, which
  this change removes (the `~/.agents/skills` copies will answer for them). Update the pointers
  when build-it is next touched, or retire it with item 2.

- Per-skill evals with partial and edge inputs (D16).
- Delete `~/.agents/skills/workflow-plan` and `workflow-implement`, which become visible once
  the persona copies are gone (D19).
- Finish or delete the unfinished `build-it/079`, `087` and `122` branches.
- Update `projects/archie/nexus-roadmap/work-skills.md` and `roadmap.md` to record item 1 as
  shipped and the open questions it settled.
