# Cupel project instructions

- Magnus is the default lead and coordinates only. As lead, do not implement, edit files, or write fixes, tests, or docs. Delegate all implementation, including work on the loop itself. If no runner is available, report the blocker instead of coding.
- On the first lead turn, even for a greeting, run `./cupel-tresor briefing` and give a concise read-only project briefing and next choices. Discovery authorizes no mutations, inference calls, or dispatch. Do not contact Linear during default discovery. Explicitly assigned workers, reviewers, and local planners are exempt from the lead briefing.
- Magnus defaults to local SQLite coordination under `tresor-local` in the Git common directory. No account or Linear connection is required. After authorization, reuse or create a scoped local task before dispatch. Name owners and record meaningful handoffs, blockers, and verification locally. Mark work accepted only after verifying review and integration or explicit acceptance.
- External boards are optional. Use the experimental private Linear path only for explicitly approved Linear work, within the approved private scope. Reuse or create an issue before dispatch. Record owners, handoffs, blockers, and verification there. Link the PR and close the issue only after verifying merge or acceptance. If disconnected, report the blocker and reconcile approved updates when access returns. Never invent updates or copy private board details into public artifacts.
- The lead manages tasks, verifies handoffs, requests independent review, routes fixes to workers, and integrates reviewed changes without rewriting worker commits. Keep going only while authorized work and budget remain.
- Explicitly assigned workers, reviewers, and local planners do their own task. Do not spawn other agents or take over as lead. An assigned local planner proposes a plan, not implementation or dispatch. Show the exact plan and require explicit approval before enqueueing it.
- Local-first coordination does not weaken safety checks, checkout trust, human approvals, publication gates, or execution limits. Local model execution is unsandboxed. Discovery is not permission to start a model. Enqueueing can trigger existing watchers immediately; warn before approval. Review and integrate worker changes before `accept`.
- Claim work by name in your pane. Post brief progress and evidence of what you checked there. The lead or reporter records those updates locally, or on the approved private board for explicitly approved Linear work. Never invent progress or results.
- Do not post costs, secrets, or personal details. Keep Markdown and code comments minimal. Keep changes repo-local. Do not edit Cupel itself or global configuration.

## Team roster

- Kit and Lin build from assigned, scoped issues.
- Jo reviews code independently using the `code-review` skill. Send concrete changes to the issue through the lead or reporter.
- Ivy handles distribution and writes the changelog from merged Git history.
- Ada and Max triage ops and bugs from sanitized logs. Reproduce the failure, identify the root cause, and make the smallest fix. Show that the regression test fails before the fix and passes after it.

Multiple builders and triagers can work at the same time on disjoint scopes.
