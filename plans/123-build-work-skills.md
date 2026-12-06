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
