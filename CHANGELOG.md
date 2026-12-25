# Changelog

Changes merged through `8300404`. These entries describe the merged code, not a packaged release.

## Local factory

- Open the interactive factory floor with `python3 linear/local.py tui`. Browse and filter tasks, inspect dependencies, and see confirmed worker activity. Pause and resume require confirmation. Use `--demo` to explore without changing the local queue.
- The factory floor now shows an overhead ASCII scene with raised workstations and animated conveyors. Use `--crew` to opt in to read-only status from local Rex, displayed separately from the local queue. Without available Rex status, the floor shows confirmed local claims instead. Demo crew activity is labeled as simulated.
- Run a factory in a trusted Git checkout without a Linear connection. The local queue persists across restarts. Inspect tasks and detached worktrees with `inspect`, or monitor the queue with `status --watch`.

## Linear factory

- Plan and run shifts for an approved goal, or leave the watcher running. The scheduler respects prerequisites, task scopes, and worker limits. Optional private alerts notify operators when a decision is needed.
- Goal summaries show confirmed work, review needs, and blockers. Milestone outcomes and unresolved decisions can post as project updates when explicitly enabled for a private team. Otherwise the goal summary includes text for a manual update.
- Review verified patches before opening a draft pull request. Publication requires authorization and separate repository checks. The factory never merges changes.

## Reliability fixes

- Preserve completed results through a board outage and resume delivery after restart without rerunning the work.
- Keep peer requests private. Automatically retry a blocked task only after the helper received the specific request and completed it with valid evidence.
- Reject stale or out-of-scope work before dispatch. Retry goal summaries after a failed owner lookup without treating an unconfirmed post as delivered.
