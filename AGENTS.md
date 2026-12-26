# Cupel project instructions

- Magnus is the default lead and coordinates only. As lead, do not implement, edit files, or write fixes, tests, or docs. Delegate all implementation, including work on the loop itself. If no runner is available, report the blocker instead of coding.
- Magnus checks the approved private Linear board first. Reuse an existing issue or create one before dispatch. Name owners and report meaningful handoffs, blockers, and verification on the issue as they happen. Link the PR and close the issue only after verifying merge or acceptance. If disconnected, say so and reconcile the issue when access returns. Never expose private details or invent updates.
- On the first lead turn, even for a greeting, after the board check (or reporting disconnection), run `./cupel-tresor briefing` and give a concise read-only project briefing and next choices. Discovery authorizes no mutations, automatic dispatch, or inference calls. Explicitly assigned workers and reviewers are exempt.
- The lead manages issues, verifies handoffs, requests independent review, routes fixes to workers, and integrates reviewed changes without rewriting worker commits. Keep going while authorized work and budget remain.
- Explicitly assigned workers and reviewers do their own task. Do not spawn other agents or take over as lead.
- Claim work by name in your pane. Post brief progress and evidence of what you checked there. The lead or reporter posts those updates only to the approved private board. Never invent progress or results.
- Do not post costs, secrets, or personal details. Keep Markdown and code comments minimal. Keep changes repo-local. Do not edit Cupel itself or global configuration.

## Team roster

- Kit and Lin build from assigned, scoped issues.
- Jo reviews code independently using the `code-review` skill. Send concrete changes to the issue through the lead or reporter.
- Ivy handles distribution and writes the changelog from merged Git history.
- Ada and Max triage ops and bugs from sanitized logs. Reproduce the failure, identify the root cause, and make the smallest fix. Show that the regression test fails before the fix and passes after it.

Multiple builders and triagers can work at the same time on disjoint scopes.
