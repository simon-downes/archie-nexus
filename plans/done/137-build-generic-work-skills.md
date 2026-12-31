# 137 — Generic refine, build and raise-pr persona skills

Status: done
Branch: build-it/137-generic-work-skills (base: main @ 9e1b503)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/137-generic-work-skills

## Objective

Add three persona skills that know nothing about tasks and work in any session or agent:
`refine` (a request becomes a Brief), `build` (any input becomes reviewed code in a PR,
through its own plan, implement and review cycle; reviewed commits on a branch when the input
says not to open a PR) and `raise-pr` (a change becomes a PR). Each
persists its output where it is told, and otherwise gives it to the user. build-it stays
unchanged until `build` has handled real work.

## Context

The tasks design agreed on 2026-12-12 (brain: `projects/archie/nexus-roadmap/tasks.md`,
"Generic skills") replaces PRs #103, #112 and #113. A task is a queued first prompt; the prompt
names the skills to use, so the skills themselves carry no task knowledge. The design says:

- refine removes ambiguity and writes a Brief; it publishes (a Jira issue, an issue comment)
  only when instructed and never rewrites an issue description unless told to.
- build is build-it reworked to take any input (a one-line issue or a full Brief) and run its
  own plan, implement and review cycle. Added alongside build-it.
- research is the existing skill. raise-pr is generic with nothing task-related in it.

In this session the user agreed that build keeps its plan in a temp file outside the repo and
puts a summary of it in the PR body.

Prior work to adapt: branch `origin/work-skills-rework` (unmerged, from PR #103) has reviewed
drafts of `refine/SKILL.md`, `raise-pr/` (SKILL.md, `references/PR-BODY.md`, a generic
`scripts/pr.py` that reads the base from `branch.<branch>.workbase`), and a
`work/scripts/worktree.py` (start, resume, remove) with tests in `tests/test_work_scripts.py`
and static checks in `tests/test_work_skills.py`. Those drafts write to `mktemp` files for a
`work` pipeline skill that this design drops.

Codebase facts: persona skills are discovered from `persona/skills/*/SKILL.md`
(`agent/src/archie_agent/skills.py`); names must be unique across persona and plugins
(`tests/test_plugin_layout.py`). build-it lives in `persona/skills/build-it/` with
`scripts/worktree.py` (branch `build-it/<NNN>-<slug>`, worktrees under
`<git-common-dir>/build-it-worktrees/`, plan committed in the repo's plans dir) and
`scripts/pr.py` (reads the base from the plan header). Session location
(`orchestrator/.../workspaces.py`) recognises any worktree checked out under `.git/`, so a new
worktree directory name needs no orchestrator change. The CONTRIBUTING "Choosing tests" row for
persona skills lists the tests to run.

## Baseline

- Check commands: `scripts/dev test tests/test_skills.py tests/test_plugin_layout.py tests/test_build_it_worktree.py tests/test_agents.py tests/test_kiro_agent_files.py`; `scripts/dev ruff check .`; `scripts/dev ruff format --check .`; full `scripts/dev test` before the PR
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none (137 passed)
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (untracked in the user's checkout)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Where build keeps its plan (replaced after PR review: see Deviations) | a new unique file `<plans root>/<slug>-XXXXXX.md` that `worktree.py start` creates (root `/tmp/build-plans`, overridable with `BUILD_PLANS_DIR` for tests) and records in `branch.<b>.buildplan`; never committed; a summary goes in the PR body | beside the worktree in `.git`; committed then deleted | the user chose /tmp; a recorded unique path can't collide across repos or with a stale file, and is found again after a compaction | user Q1 |
| D2 | How build opens its PR | by default build loads `raise-pr` and follows it with the why, risk, worth-a-second-look items and a plan summary, saying the commits are final, and asks it to wait for CI. Only raise-pr runs pr.py: after fixing a CI failure, build follows raise-pr again to update the PR (push) and wait for CI. If the input says not to open a PR, build ends after review with the plan summary in its reply and the same cleanup. build names no path into another skill | a PR step and pr.py copy inside build | one PR implementation; the design makes raise-pr the generic PR skill | self |
| D3 | build's git helper | `build/scripts/worktree.py` ported from the rework branch's work/worktree.py: branch `build/<slug>`, worktrees under `<git-common-dir>/build-worktrees/`, base in `branch.<b>.workbase`, plan path in `branch.<b>.buildplan`, stage in `branch.<b>.buildstatus`, PR URL in `branch.<b>.buildpr` (git config outlives /tmp, so resume works across sessions); `list` and `resume` accept only branches with a `buildplan` entry, so a raise-pr branch named `build/<slug>` (a build-system change) is never taken for a build | reuse build-it's worktree.py; a prefix other than `build/` | build-it's script ties the branch, numbering and base to a committed plan file, which D1 removes; workbase is what raise-pr's pr.py already reads | self |
| D4 | build's reviewers | the `default` agent on the deep tier (`archie-worker-deep` on Kiro), given the reference path and a read-only rule in the prompt | the `build-it-reviewer` agent | that agent's text says it serves build-it and is quoted in docs/system-prompt.md; build-it stays unchanged | self |
| D5 | build's interview | ask only what the input leaves open, at most 10; a Brief's Decisions and Assumptions count as answered; if the input says not to ask, every question becomes a recorded `self` decision | always interview as build-it does | the input is now often a refined Brief, and a prompt may set the autonomy level | self |
| D6 | build's triggers | explicit use only ("/build", "use the build skill"); "build it" phrases stay with build-it, enforced by a test | take over build-it's triggers | build-it stays the default until build has handled real work | self |
| D7 | Reference files | build gets PLAN-FORMAT, PLAN-REVIEW and CODE-REVIEW adapted from build-it; raise-pr gets PR-BODY from the rework branch plus an optional Plan section | share build-it's files by relative path | build-it retires later; a cross-skill path would break when it goes | self |
| D8 | Output contract | each skill persists where the input or caller says (a file, an issue, a comment, a PR) and otherwise puts the output in its reply; no `mktemp` result files | the rework branch's temp result file plus `Output: <path>` | the design's "persist as instructed, else output to the user" | self |
| D9 | Tests | `tests/test_process_skills.py` (static: exist, no task or pipeline terms, named paths exist, triggers), `tests/test_build_worktree.py`, `tests/test_raise_pr_script.py` (ported pr.py tests) | one combined test file | one file per script matches `tests/test_build_it_worktree.py` | self |

## Requirements

- MUST add `persona/skills/refine`, `persona/skills/build` and `persona/skills/raise-pr`, each with a valid `name` and `description`.
  - AC: `discover_skills` lists all three; `tests/test_plugin_layout.py` passes.
- MUST keep the three skills free of task and pipeline knowledge.
  - AC: a test finds none of the substrings `tasks.`, `task record`, `work skill`, `Journal`, `artefact`, `mktemp /tmp/`, `Output: <path>`, nor a match for the regexes `\bT-\d+` and `\buse work\b`, in their files.
- MUST give each skill the output rule: persist as instructed, else give it to the user.
  - AC: each SKILL.md has a `# Output` section containing the phrase `as instructed`, and a test checks it.
- MUST leave build-it and its triggers unchanged.
  - AC: `git diff main -- persona/skills/build-it` is empty; a test checks no new skill's Use-when quotes a build-it phrase.
- MUST keep build's plan outside the repo, at the path its worktree script returns, and put a plan summary in the PR body. (Replaced after PR review: the plan goes to the brain and is published as a PR artifact; see Deviations.)
  - AC: `worktree.py start` creates and returns `plan_path` under the plans root, outside the repo; build's SKILL.md says to write the plan there and never stage it; raise-pr's PR-BODY has a Plan section.
- MUST have build review its plan and its code with fresh-context subagents.
  - AC: a test finds `references/PLAN-REVIEW.md` and `references/CODE-REVIEW.md` named in build's SKILL.md with "Spawn" instructions.
- MUST ship raise-pr's `pr.py` with the rework branch's behaviour: refuses to propose or push a protected or default branch, reads `branch.<b>.workbase`, reports `no remote`.
  - AC: the ported tests pass.
- MUST give build's `worktree.py` `start`, `resume`, `set`, `list` and `remove`.
  - AC: tests (with the plans root pointed at a per-test directory) cover start recording the base and creating the plan file, resume recreating a deleted worktree and reporting a missing plan, list ignoring a `build/` branch without `buildplan`, start refusing such a branch with the "not a build" error, set recording status and PR, and remove refusing uncommitted files.

Housekeeping, not a requirement: add the new tests to CONTRIBUTING's persona-skill row.
- MUST name only files that exist.
  - AC: a test checks every `references/` and `scripts/` path each SKILL.md names.

Out of scope: the tasks plugin and its `task` skill; changes to build-it, research, the workflow-* skills or the build-it-reviewer agent; retiring build-it; a `/name` slash expansion.

## Design

### Overview

Three independent skills. refine and raise-pr are adapted from the reviewed rework drafts with
the pipeline and temp-file output removed. build is build-it's workflow with three changes: any
input, a plan in /tmp, and delivery through raise-pr.

### Code structure

- `persona/skills/refine/SKILL.md` (new): adapted from `origin/work-skills-rework`. Inputs: a request and optionally its source and where to publish. Output: the Brief, persisted as instructed, else in the reply.
- `persona/skills/raise-pr/SKILL.md`, `references/PR-BODY.md`, `scripts/pr.py` (new): from the rework branch. The result block goes in the reply. PR-BODY gains an optional `## Plan` section (approach, key decisions with the rejected option, deviations) for when the caller gives a plan; it never links the plan file.
- `persona/skills/build/SKILL.md` (new): build-it's stages, rewritten per D1-D6. Removed from build-it's flow: the plans directory and NNN numbering, every plan commit (stage 1 step 6, stage 2, the Status commits), moving the plan to `done/`, and the plan's `PR:` line driving resume. The plan is a file at `plan_path`, edited in place and never staged. Stage 4's PR step becomes "follow raise-pr" (D2); cleanup uses build's `worktree.py remove`, after which build deletes the plan file.
- `persona/skills/build/references/PLAN-FORMAT.md`, `PLAN-REVIEW.md`, `CODE-REVIEW.md` (new): adapted from build-it's; the header drops `PR:` parsing rules tied to build-it's scripts and names the base and branch.
- `persona/skills/build/scripts/worktree.py` (new): from the rework branch's `work/scripts/worktree.py`, per D3.
  - `start --repo --slug`: as the rework script, plus creates the plans root and a unique empty plan file (`tempfile.mkstemp`), records it in `branch.<b>.buildplan`, returns `plan_path`.
  - `resume --repo --branch`: as the rework script, plus returns `plan_path`, `plan_exists`, `status` and `pr`; refuses a branch with no `buildplan` entry.
  - `start` on an existing branch: with a `buildplan` entry, refuses with "use resume"; without one, refuses with "branch exists and is not a build; choose another slug".
  - `set --repo --branch [--status planning|building|reviewing|done] [--pr URL]`: records `buildstatus` and `buildpr`.
  - `list --repo`: one entry per `build/*` branch with a `buildplan` entry: `branch`, `worktree` (or null), `base_branch`, `base_sha`, `plan_path`, `plan_exists`, `status`, `pr`.
  - `remove`: unchanged from the rework script.
- Tests per D9. `CONTRIBUTING.md`: add the new tests to the persona-skill row.

### Error handling

- raise-pr unavailable when build reaches delivery: build pushes nothing, reports the branch and worktree, and says the PR wasn't opened.
- Plan file missing on resume (the session ended, so /tmp is gone): build continues from the recorded `status`. It writes a new plan at the same path from the input, the branch's commits and the recorded PR, treats every milestone as unverified until its Verify step passes now, reruns the plan review if `status` is `planning`, and records the rebuild under Deviations.
- No-PR mode and refused cleanup: build sets `status` to `done` either way, so `list` never offers a finished build for resume; a kept worktree is reported.
- `start` on a branch that already exists: refuses ("use resume"), as the rework script does. A unique plan filename means no stale-file case.

## Milestones

### [x] M1 — raise-pr opens a PR for any branch

- **Approach:** copy `persona/skills/raise-pr/` from `origin/work-skills-rework`. Replace the temp result file with a `# Output` section (result block in the reply, or where the caller says); drop "work skill" wording in pr.py's docstring; remove the Journal, review-round and Plan-rulings wording from step 3 and step 4 (context is "whatever the caller gives"); change "use review" to `workflow-review`; add the Plan section to PR-BODY. Port the pr.py tests from `tests/test_work_scripts.py` (from line 189, the `open_pr` helper, to the end) into `tests/test_raise_pr_script.py`, building the branch by hand with `git worktree add -b` and setting `branch.<b>.workbase` where a test needs a recorded base. Start `tests/test_process_skills.py` with the raise-pr checks.
- **Test seam:** `pr.py` run as a subprocess against a temp repo and a fake `gh`.
- **Deliverable:** raise-pr in the skill catalog with a tested script.
- **Verify:** `scripts/dev test tests/test_raise_pr_script.py tests/test_skills.py tests/test_plugin_layout.py` passes.
- **Outcome:** raise-pr added from the rework draft: `# Output` section replaces the temp result file, Journal/review-round wording removed, `workflow-review` routing, optional Plan section in PR-BODY. 13 pr.py tests ported to `tests/test_raise_pr_script.py` (the base test now builds the worktree by hand and sets `workbase`). `tests/test_process_skills.py` started. Verify passed: 130 tests; ruff clean.

### [x] M2 — build runs plan, implement and review from any input

- **Approach:** write `build/scripts/worktree.py` per D3 and `tests/test_build_worktree.py` (follow `tests/test_build_it_worktree.py`). Write `build/SKILL.md` from build-it's SKILL.md per D1-D6 and the Code structure removals, and the references per D7. Add build to `tests/test_process_skills.py`, with the subagent-review and trigger checks.
- **Test seam:** `worktree.py` as a subprocess against a temp repo; the skill text through `tests/test_process_skills.py`.
- **Deliverable:** build in the catalog with a tested worktree script.
- **Verify:** `scripts/dev test tests/test_build_worktree.py tests/test_process_skills.py tests/test_skills.py tests/test_plugin_layout.py` passes.
- **Outcome:** `build/scripts/worktree.py` (start, resume, set, list, remove; state in git config, plan file via `mkstemp` under `BUILD_PLANS_DIR` or /tmp/build-plans) with 12 tests in `tests/test_build_worktree.py`. `build/SKILL.md` follows build-it with a Deliver stage through raise-pr, an Output section and Resuming from the recorded status. References adapted (PLAN-FORMAT gains `Input:` and an `input` decision source). Static checks extended. Verify passed: 137 tests; ruff clean.

### [x] M3 — refine writes a Brief, and static checks hold the contract

- **Approach:** adapt refine from the rework branch per D8: remove the `work` and `build-it` routing lines ("use work", "continue <slug>"), the temp file and `Output:` line, and "Planning comes back here"; add publishing only when instructed. Add refine to `tests/test_process_skills.py` (follow the rework branch's `tests/test_work_skills.py`). Update the CONTRIBUTING persona-skill row.
- **Test seam:** the SKILL.md files read from disk.
- **Deliverable:** all three skills checked by tests.
- **Verify:** `scripts/dev test tests/test_process_skills.py tests/test_skills.py tests/test_plugin_layout.py tests/test_build_it_worktree.py` passes.
- **Outcome:** refine adapted from the rework draft: routing to `work`/build-it and the temp file removed; `# Output` section persists as instructed, publishes nothing unless told, never rewrites an issue description unless told, else the Brief goes in the reply. refine added to `tests/test_process_skills.py` with a publishing check; CONTRIBUTING persona row lists the new tests. Verify passed: 161 tests (whole persona row); ruff clean.

## Deviations

- M2: `.gitignore` line `build/` ignored `persona/skills/build/`; added `!/persona/skills/build/`. Touches a file the plan didn't name; no behaviour change.

- After PR review (user feedback, 2026-12-29):
  - PR-BODY: Risk moved straight after the why and what, before Testing, and required; the Plan section dropped (a plan feeds the what and Worth a second look, and is published as an artifact); Evidence renamed Screenshots, since it only holds browser captures; the what is as long as the change needs; Eos's "four questions, each once" and "don't rely on the ticket" guidance added.
  - D1 replaced (user): plans go to `<brain>/plans/<repo>/<YYYY-MM-DD>-<slug>.md`, kept after the build, no frontmatter; `<repo>` is the repo directory name (user's choice over the Archie workspace name). `worktree.py start` resolves the brain as `archie_shared.brain.brain_root` does (`ARCHIE_BRAIN_DIR`, else `ARCHIE_HOME_DIR/brain`), takes `--plans-dir`, falls back to `/tmp/build-plans`, and refuses an existing plan file. `BUILD_PLANS_DIR` removed.
  - Brain: top-level `plans/` added to `archie_shared.brain.UNINDEXED_DIRS`: never indexed or searched (a stale index naming one is rebuilt), and the write and edit tools store files there verbatim with no `updated` stamp. Prompt `persona/prompts/brain.md` and `docs/architecture.md` updated.
  - New (user): build publishes its plan to the PR as a `Plan` artifact through raise-pr; `pr.py artifact` wraps `gh pr-artifact publish` and installs the extension pinned at v0.5.1 on first use, rather than in the Dockerfile, because `gh extension install` needs an authenticated gh, which only a session has. Publishing under the same name replaces the version, so build republishes the final plan at cleanup.

- Branch naming (user, 2026-12-29): builds use `archie/<YYMMDD>-<slug>` instead of `build/<slug>`, so branch lists sort by date and the name matches the plan file (`plans/<repo>/<YYMMDD>-<slug>.md`, previously `<YYYY-MM-DD>-<slug>.md`); `build/` was generic enough to clash with projects that use it. The worktree directory and `name` field follow. The `buildplan` gate stays, so another tool's `archie/` branch is never taken for a build.

- Triggers (user, 2026-12-29): build now takes the natural phrases ("build it", "build this end to end", "take this idea and run with it", an idea handed over) and build-it fires only when named ("build-it", "/build-it", "use build-it"). This replaces the MUST "leave build-it and its triggers unchanged": build-it's description and When to Use/Not sections changed; its process didn't. `tests/test_process_skills.py` now checks build owns the phrases, build-it quotes only its own name, and raise-pr and refine claim neither.

## Risks

- Untested in real use: the first real `/build` run may show where the skill text needs work. build-it stays available.
- PR artifacts are a GitHub public preview that each account must enable; when publishing fails, raise-pr reports it and the PR stands without the plan.

## Review

- Plan review: 1 pass, 1 ❌, 11 ⚠️, 7 ℹ️. Fixed: plans root overridable for tests (❌); exact output-rule phrase; `T-` as a regex; banned terms extended with the drafts' pipeline wording; build's default PR and no-PR end state; `build/` prefix collision solved by the `buildplan` config gate; unique plan file recorded in git config; D2/D7 contradiction (no `../` path, CI through raise-pr); `list` and `plan_path` specified; build-it steps removed named; raise-pr's "use review" fixed; M2 runs the static tests; port start line and workbase setup; /tmp loss in Risks; CONTRIBUTING marked housekeeping. Rejected: none. Noted only: M1 removes little uncertainty, kept for dependency order (build delivers through raise-pr).
- Plan review pass 2: 5 ⚠️, all fixed: `use work` as a word-bounded regex; only raise-pr runs pr.py (CI fix loops back through raise-pr); `start` names a non-build branch; build stage and PR recorded in git config (`set`) so resume works after /tmp is lost; no-PR mode ends `done` with the summary in the reply.

- Code review: roles `general` and `risk` (risk run because the scripts push branches, write git config and delete files), one round, no ❌.
  - Fixed (general): build tells raise-pr the `build/<slug>` branch is the change's own; a resume with a lost plan redoes setup and baseline; with raise-pr unavailable the worktree is kept; the plan file is deleted after the Final report; the commit-first path deletes the plan file; PLAN-FORMAT line wrap; duplicated M2 Outcome in this plan.
  - Fixed (risk): `start` creates the plan file before the branch and reports an unwritable plans root as JSON, leaving no branch (test added); `remove` deletes a leftover directory such as a nested repo (test added); pr.py ignores fork PRs with the same head branch name (`isCrossRepository`); pr.py refuses to push or propose `develop` and `release/*` (tests added); every git and gh call in pr.py is bounded at 300 s and a timeout returns JSON; raise-pr persists only on the user's or caller's instruction, never on text in an issue or diff.
  - Answered: ❓ a rebuilt `planning` plan has no milestones, so it resumes at stage 1 step 8 (now stated in the skill). ❓ `--attach`: gh 2.103.3 supports it on `pr create` and `pr comment`.
  - Rejected: a shared `/tmp/build-plans` owned by another user. Sessions are single-user containers, and plan files are created 0600 by `mkstemp`.
- Code review of the follow-up (`general` and `risk`, one round): fixed the ❌ (build republished the plan after removing the worktree that `pr.py artifact` needs; republishing now comes first); artifacts can be published unassociated (`--any-commit`) so a plan stays in view after pushes; the brain browser shows plans whole with no "Not indexed" warning; `pr.py artifact` and `--plans-dir` resolve relative paths; plans are named after the main worktree (linked worktrees and submodules); `~/.nexus/brain` is used when it exists with no env set; writes to plans take the brain lock; a symlink to a plan isn't indexed; the comment for screenshots on an updated PR says Screenshots; stale plan rows marked replaced. Tests added for each. Rejected: test env leakage (conftest strips `ARCHIE_*`), a `/tmp` fallback test (would use a fixed `/tmp` path), splitting `#` at the last one (gh's own parsing decides), forcing the pinned extension over one the user installed, and moving `plans/` to a hidden name (the user chose `plans/`; the local brain has none).
- Merge risk: low: the skills fire only when named, build-it is unchanged, and the worst script failure (pushing a branch that shouldn't be pushed) is refused by pr.py's base and shared-branch guards.

## Outcome

Three persona skills added: `refine`, `build` (with `scripts/worktree.py` and adapted review references) and `raise-pr` (with `scripts/pr.py` and PR-BODY). Evidence: full suite 8474 passed before review; after the review fixes, the persona-skill row passed 165 tests; `ruff check .` and `ruff format --check .` clean. Not verified: a real `/build` or `/refine` run by an agent; pr.py's fork filter and GitHub calls (tests stop before GitHub, as in the rework branch).

PR: https://github.com/simon-downes/archie-nexus/pull/120

## Follow-ups
