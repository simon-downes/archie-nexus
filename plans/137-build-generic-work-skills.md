# 137 — Generic refine, build and raise-pr persona skills

Status: planning
Branch: build-it/137-generic-work-skills (base: main @ 9e1b503)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/137-generic-work-skills

## Objective

Add three persona skills that know nothing about tasks and work in any session or agent:
`refine` (a request becomes a Brief), `build` (any input becomes reviewed code on a branch,
through its own plan, implement and review cycle) and `raise-pr` (a change becomes a PR). Each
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
| D1 | Where build keeps its plan | `/tmp/build-plans/<repo>-<slug>.md`, returned by build's `worktree.py`; a summary goes in the PR body | beside the worktree in `.git`; committed then deleted | the user chose /tmp; a fixed path lets the plan be found again after a compaction in the same session | user Q1 |
| D2 | How build opens its PR | build loads `raise-pr` and gives it the why, risk, worth-a-second-look items and a plan summary, saying the commits are final; pr.py exists only in raise-pr | a PR step and pr.py copy inside build | one PR implementation; the design makes raise-pr the generic PR skill | self |
| D3 | build's git helper | `build/scripts/worktree.py` ported from the rework branch's work/worktree.py: branch `build/<slug>`, worktrees under `<git-common-dir>/build-worktrees/`, base in `branch.<b>.workbase`, plus `list` and a `plan_path` field | reuse build-it's worktree.py | build-it's script ties the branch, numbering and base to a committed plan file, which D1 removes; workbase is what raise-pr's pr.py already reads | self |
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
  - AC: a test finds none of `tasks.`, `T-<n>`, `task record`, `work skill`, `mktemp /tmp/`, `Output: <path>` in their files.
- MUST give each skill the output rule: persist as instructed, else give it to the user.
  - AC: a test finds the rule in each SKILL.md.
- MUST leave build-it and its triggers unchanged.
  - AC: `git diff main -- persona/skills/build-it` is empty; a test checks no new skill's Use-when quotes a build-it phrase.
- MUST keep build's plan outside the repo, at the path its worktree script returns, and put a plan summary in the PR body.
  - AC: `worktree.py start` returns `plan_path` under `/tmp/build-plans/`; build's SKILL.md names that path and raise-pr's PR-BODY has a Plan section.
- MUST have build review its plan and its code with fresh-context subagents.
  - AC: a test finds `references/PLAN-REVIEW.md` and `references/CODE-REVIEW.md` named in build's SKILL.md with "Spawn" instructions.
- MUST ship raise-pr's `pr.py` with the rework branch's behaviour: refuses to propose or push a protected or default branch, reads `branch.<b>.workbase`, reports `no remote`.
  - AC: the ported tests pass.
- MUST give build's `worktree.py` `start`, `resume`, `list` and `remove`.
  - AC: tests cover start recording the base and plan path, resume recreating a deleted worktree, list reporting the plan's existence, and remove refusing uncommitted files.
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
- `persona/skills/build/SKILL.md` (new): build-it's stages, rewritten per D1-D6. Stage 4's PR step becomes "load raise-pr"; CI waiting uses raise-pr's `pr.py ci`; cleanup uses build's `worktree.py remove`.
- `persona/skills/build/references/PLAN-FORMAT.md`, `PLAN-REVIEW.md`, `CODE-REVIEW.md` (new): adapted from build-it's; the header drops `PR:` parsing rules tied to build-it's scripts and names the base and branch.
- `persona/skills/build/scripts/worktree.py` (new): from the rework branch's `work/scripts/worktree.py`, per D3.
- Tests per D9. `CONTRIBUTING.md`: add the new tests to the persona-skill row.

### Error handling

- raise-pr unavailable when build reaches delivery: build pushes nothing, reports the branch and worktree, and says the PR wasn't opened.
- Plan file missing on resume (a new container): build rebuilds the plan from the branch's commits and the input, and records that under Deviations.

## Milestones

### [ ] M1 — raise-pr opens a PR for any branch

- **Approach:** copy `persona/skills/raise-pr/` from `origin/work-skills-rework`. Replace the temp result file with the result block in the reply; drop "work skill" wording in pr.py's docstring; add the Plan section to PR-BODY. Port the pr.py tests from `tests/test_work_scripts.py` (lines 200-370 on that branch) into `tests/test_raise_pr_script.py`, building the branch by hand instead of with work's worktree.py.
- **Test seam:** `pr.py` run as a subprocess against a temp repo and a fake `gh`.
- **Deliverable:** raise-pr in the skill catalog with a tested script.
- **Verify:** `scripts/dev test tests/test_raise_pr_script.py tests/test_skills.py tests/test_plugin_layout.py` passes.
- **Outcome:**

### [ ] M2 — build runs plan, implement and review from any input

- **Approach:** write `build/scripts/worktree.py` per D3 and `tests/test_build_worktree.py` (follow `tests/test_build_it_worktree.py`). Write `build/SKILL.md` from build-it's SKILL.md per D1-D6 and the references per D7.
- **Test seam:** `worktree.py` as a subprocess against a temp repo; the skill text through the static tests in M3.
- **Deliverable:** build in the catalog with a tested worktree script.
- **Verify:** `scripts/dev test tests/test_build_worktree.py tests/test_skills.py tests/test_plugin_layout.py` passes.
- **Outcome:**

### [ ] M3 — refine writes a Brief, and static checks hold the contract

- **Approach:** adapt refine from the rework branch per D8. Write `tests/test_process_skills.py` (follow the rework branch's `tests/test_work_skills.py`) for the AC checks above. Update the CONTRIBUTING persona-skill row.
- **Test seam:** the SKILL.md files read from disk.
- **Deliverable:** all three skills checked by tests.
- **Verify:** `scripts/dev test tests/test_process_skills.py tests/test_skills.py tests/test_plugin_layout.py tests/test_build_it_worktree.py` passes.
- **Outcome:**

## Deviations

## Risks

- Untested in real use: the first real `/build` run may show where the skill text needs work. build-it stays available.

## Review

## Outcome

PR: pending

## Follow-ups
