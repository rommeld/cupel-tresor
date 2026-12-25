# Offline two-worker factory scenario

From the repository root, replay against two fresh SQLite stores:

```sh
(cd linear && python3 -m unittest -v test_linear_agent.FactoryTest)
(cd linear && python3 -m unittest -v test_linear_agent.FactoryTest)
```

CI runs the scenario once on its own and again during Linear bridge test
discovery. The scenario uses signed webhooks on loopback, the real bridge and
SQLite store, a local activity sink, and a gated worker fixture. It needs no
ACP binary, Linear account, model provider, or GitHub credentials.

## Expected factory behavior

The replay does not assert this contract.
The goal is to ship C after independent issues A and B succeed. A and B start
ready. C is blocked by both. X is ready in an unrelated project. The human
stays assigned. `worker-a` and `worker-b` work under the same Cupel app identity.

| Checkpoint | Expected issue states | Expected messages |
| --- | --- | --- |
| Hold A after it starts | A and B both start; C stays blocked and X stays untouched. | Cupel acknowledges A and B once each despite duplicate deliveries and identifies the worker for each. |
| A asks for help | A's request reaches B without transferring either issue or starting C or X. | One visible help handoff and a reply, attributed to the respective workers. |
| Human stops A | A stops without completing; B can complete independently. C stays blocked until A also succeeds; X stays untouched. | One stop confirmation for A, no cancellation for B, and one B completion. |

## Observed serial baseline

- With A gated inside its turn, A's event is `running`. B's event is still
  `queued` even after both acknowledgements arrive and the replayed help and
  stop webhooks have been accepted. The test synchronizes on those receipts,
  not elapsed time. Two deliveries of each event leave four durable events.
- After the gate opens, A sees its durable stop and exits without a completion
  message. B starts only after A's cancelled event is `done` in the bridge queue.
- The sink receives one standard Cupel acknowledgement per session, one
  `Stopped. No further work will run for the cancelled requests.` on A, and the
  canned `Fixture B completed.` and `Fixture B help reply.` on B. The human
  relays the help text directly into B's session; the bridge does not route it
  between workers. The worker IDs are fixture labels, not separate app users.
- The fixture submits no sessions for C or X. This does not prove a dependency
  or project guard. Queue states and activity messages are not Linear issue
  updates: parallel dispatch, dependency/project enforcement, issue or assignee
  updates, and worker-to-worker routing or attribution are not verified here.
