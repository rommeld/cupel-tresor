# Draft 0.2.0 preview release notes

This is a release preparation draft, not a published release. No version bump, tag, or package publication is included. The [changelog](CHANGELOG.md) records merged changes through `ddd2bb0`, including PR #12.

## Install and run the merged source

Use Python 3.11 or newer and Git in a trusted source checkout. No Python dependencies or global installation are needed for the launcher.

```sh
	./cupel-tresor --repo /path/to/project briefing
	./cupel-tresor demo
	./cupel-tresor --repo /path/to/project
```

The briefing is read-only. The last command offers choices in an interactive terminal. Use the executable's absolute path when you are outside its source checkout. Local queue state lives in `tresor-local/local.sqlite3` under the selected checkout's Git common directory. Local coordination needs no account or Linear connection.

Install and configure Cupel separately before starting model sessions or workers. Cupel can execute unsandboxed commands and use configured model services. Trust the checkout, its instructions, task input, and model configuration first. Do not include credentials or secrets in goals or task input.

## Proposed interactive planner, not yet merged

The following is the intended 0.2.0 preview contract. The launcher at `ddd2bb0` does not accept `plan` or offer `[p]`. Do not treat this section as available functionality.

1. Start `./cupel-tresor [--repo DIR] plan`, or select `[p]` in the interactive launcher. Replace the optional argument with your checkout path.
2. Review the displayed checkout and execution warning. Type `TRUST` to authorize the planner session.
3. Enter a printable goal without terminal controls or secrets. An explicitly assigned local planner returns one response. The planner is not Magnus and does not become the lead or dispatch agents.
4. Review the exact proposed plan, including each builder's path scopes, dependencies, and acceptance criteria.
5. Before approval, check for existing watchers. They may dispatch tasks immediately after enqueueing. Queue preview does not stop watchers. Stop watchers first if you need to inspect the queue before execution.
6. To approve, type the exact approval phrase displayed with that plan. Approval must enqueue the displayed builder tasks atomically. Do not substitute `TRUST` or assume that a planning response authorizes enqueueing.
7. If no watcher is running, inspect the queue preview. Start execution only with an explicit command such as `./cupel-tresor --repo /path/to/project run --trust-local --turn-limit N`. Replace `N` with your chosen cumulative repository cap. Earlier tasks may have consumed part or all of that cap.
8. Inspect task status and worker worktrees. Review and integrate the changes before running `accept ID`.

Discovery must not call a model or dispatch workers. The planner requires separate authorization. Local-first coordination preserves human approvals, trust checks, safety checks, and execution limits.

## Preview limitations

- The interactive planner command, menu choice, exact approval phrase, and atomic enqueue behavior remain unverified because they are absent from this merged checkout.
- Local workers are not sandboxed. Worker check reports are claims, not independent verification. The full workflow still needs a supervised live trial.
- The private Linear workflow is experimental and optional. Use it only for explicitly approved Linear work. Default discovery does not contact Linear.
- Snapshot quality checks require separately provisioned Ruff 0.12.3. Comment checks, secret detection, installed hooks, and factory integration are not implemented.
- These notes do not authorize execution, publication, pushes, or changes outside the selected repository.
