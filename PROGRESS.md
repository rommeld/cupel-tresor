# Factory progress

## First shift: parallel work with a human review gate

Six Cupel sessions worked on the bridge, permissions, board access, claims, planning, and independent review. The lead coordinated those sessions manually in separate Git worktrees. They built the scheduler. They did not run under it.

The first [offline replay](linear/factory-scenario.md) exposed a bottleneck. Linear could acknowledge two requests while the second worker still waited for the first to finish. With two slots, a different session can now finish while the first is held. Follow-ups within a session stay in order.

We also learned that work in a terminal can be invisible on a shared board. Tresor now records pending issue comments before delivery and checks for the same comment on retry. The tests simulate a lost response after a successful write.

## Roadmap

| Stage | What you can verify |
| --- | --- |
| Local replay | Run `python3 linear/demo.py` to see parallel checks and a dependent handoff. |
| Project setup | Use [the runbook](linear/factory.md) to generate a read-only configuration for a Linear goal. |
| Private pilot | Next: confirm app permissions, worker isolation, cancellation, and recovery on an approved scratch project. |
| Reviewed delivery | Next: compare a proposed patch with the draft revision, run unprivileged CI, and record a human decision. |

## Help test the factory

Try the demo or [run the bridge tests](linear/README.md#verify-without-live-accounts). If you find a problem, share a minimal example with invented task names, the expected state, and what happened. Keep private board content, terminal captures, credentials, and session logs out of public issues.
