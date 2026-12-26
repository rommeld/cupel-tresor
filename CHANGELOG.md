# Changelog

## 0.2.0 source-checkout developer preview

Changes merged through `4defa49`, including PR #14. These entries describe merged code, not a tagged or published package. See the [0.2.0 preview notes](RELEASE-NOTES-0.2.0-preview.md) for usage and limitations.

### Local-first planning and offline quickstart

- PR #13 adds `plan` and the `[p]` launcher choice. Planning requires an interactive terminal and explicit trust for one unsandboxed Cupel response. A separate, fresh approval admits the scoped plan atomically into the local queue without contacting Linear or starting workers. Existing watchers can dispatch approved tasks immediately.
- PR #13 adds an offline rehearsal with a fake Cupel boundary. It checks plan approval, dependent tasks, human review and integration before acceptance, cumulative turn limits, and duplicate prevention without live model or board access.
- PR #14 adds the night-shift README banner and an offline quickstart that distinguishes scripted demos from trusted model execution.

## Source launcher and discovery

- Start with `./cupel-tresor` for a read-only offline briefing. Interactive terminals offer checkout-specific Cupel sessions, an offline demo, a local task floor, and confirmed task creation. Use `--repo DIR` to select a checkout. Noninteractive discovery prints and exits without starting workers.
- Inspect local queue state during discovery without opening SQLite for writes. Invalid Git layouts fail closed. Guided actions show the checkout before confirmation and warn that existing watchers can dispatch new tasks immediately.
- PR #12 adds opt-in board reconstruction from an injected scoped reader and read-only startup limit observations. Neither helper starts a service or authorizes execution. Board reconstruction is not wired into default offline startup.

## Snapshot quality checks

- PR #12 adds read-only checks for staged blobs, exact revision differences, and explicitly scoped candidate files. The checker uses Python 3.11 or newer, Git 2.31 or newer for Git modes, and pinned Ruff 0.12.3.
- Git reads deny network transports and lazy fetching. Index checks reject alternate indexes. Missing tools, unsafe paths, and incomplete inputs fail closed.
- CI checks the quality foundation and source launcher. The source launcher also has a Cargo development forwarder. These changes do not install hooks or package a release.

## Specialist workers and distribution

- Assign local builder or triage roles. Triage requires sanitized logs and explicit implementation and regression test scopes. Validation rejects cosmetic-only fixes and requires paired failing and passing check reports.
- Generate changelog drafts from merged Git history with `python3 linear/distribution.py`. Worker reports remain claims until independently verified.

## Local factory

- Open the interactive factory floor with `python3 linear/local.py tui`. Browse and filter tasks, inspect dependencies, and see confirmed worker activity. Pause and resume require confirmation. Use `--demo` to explore without changing the local queue.
- The factory floor now shows an overhead ASCII scene with raised workstations and animated conveyors. Use `--crew` to opt in to read-only status from local Rex, displayed separately from the local queue. Without available Rex status, the floor shows confirmed local claims instead. Demo crew activity is labeled as simulated.
- Later floor updates add walking crew routes, procedural crew sprites, raised isometric decks, and compact labels that preserve worker numbers.
- Run a factory in a trusted Git checkout without a Linear connection. The local queue persists across restarts. Inspect tasks and detached worktrees with `inspect`, or monitor the queue with `status --watch`.

## Linear factory

- Plan and run shifts for an approved goal, or leave the watcher running. The scheduler respects prerequisites, task scopes, and worker limits. Optional private alerts notify operators when a decision is needed.
- Goal summaries show confirmed work, review needs, and blockers. Milestone outcomes and unresolved decisions can post as project updates when explicitly enabled for a private team. Otherwise the goal summary includes text for a manual update.
- Review verified patches before opening a draft pull request. Publication requires authorization and separate repository checks. The factory never merges changes.

## Reliability fixes

- Preserve completed results through a board outage and resume delivery after restart without rerunning the work.
- Keep peer requests private. Automatically retry a blocked task only after the helper received the specific request and completed it with valid evidence.
- Reject stale or out-of-scope work before dispatch. Retry goal summaries after a failed owner lookup without treating an unconfirmed post as delivered.
