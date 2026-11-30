# 098 — Google attachment downloads

Status: planning
Branch: build-it/098-google-attachments (base: main @ 2e8b9cf)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/098-google-attachments

## Objective

Add a bounded Google plugin capability for downloading Gmail attachments into the active
workspace. The tool will expose enough attachment metadata through `mail.read` to select an
attachment, then write verified bytes beneath the workspace without exposing raw provider
responses or credentials.

## Context

The user reported that the Google plugin currently cannot download attachments and asked for
this capability to be implemented end to end. The plugin currently reads Gmail messages with
`format=full`, but `_message` drops MIME attachment metadata and `gmail_request` has no
attachment operation. The Google skill explicitly says attachment-byte access is unsupported.
The Jira plugin provides an existing workspace-confined file boundary in
`plugins/jira/attachments.py`, while the Google plugin uses the shared plugin SDK context,
policy gates, and HTTP helpers in `plugins/google/common.py`.

## Baseline

- Check commands: `scripts/dev test plugins/google`; `scripts/dev ruff check .`; full checks at delivery per `CONTRIBUTING.md`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none; Google tests 49 passed and Ruff passed
- Not included: `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (uncommitted in the user's checkout)

## Decisions

_To be completed after the interview and self-grill._

## Requirements

_To be completed after the interview and self-grill._

## Design

_To be completed after the interview and self-grill._

## Milestones

_To be completed after the interview and plan review._

## Deviations

_None._

## Risks

_None recorded yet._

## Review

- Plan review: pending
- Code review: pending
- Merge risk: pending

## Outcome

_To be completed._

PR: pending
CI: pending

## Follow-ups

_None._
