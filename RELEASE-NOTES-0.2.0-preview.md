# 0.2.0 source-checkout developer preview

The Cargo package version is `0.2.0`. This is a source-checkout developer preview, not a tagged or published package. The [changelog](CHANGELOG.md) records merged changes through `4defa49`, including PR #14.

## Run this source checkout

Use Python 3.11 or newer and Git in a trusted source checkout. No Python dependencies or global installation are needed for the launcher.

```sh
	./cupel-tresor --repo /path/to/project briefing
	./cupel-tresor demo
	./cupel-tresor --repo /path/to/project
```

The briefing is read-only. The last command offers choices in an interactive terminal. Use the executable's absolute path outside its source checkout. Keep the complete checkout, including `linear/`; the executable alone is not enough.

Local queue state lives in `tresor-local/local.sqlite3` under the selected checkout's Git common directory, shared by linked worktrees. Local coordination needs no account or Linear connection. Local-only storage does not mean model execution is offline.

Install and configure Cupel separately before starting model sessions or workers. Cupel can execute unsandboxed commands and use configured model services. Trust the checkout, its instructions, task input, and model configuration first. Do not include credentials or secrets in goals or task input.

## Local planner in this checkout

PR #13 merged `plan` and the `[p]` launcher choice, with an offline rehearsal of approval, worker execution, review, integration, and acceptance through a fake Cupel boundary. The rehearsal is not a live model trial.

```sh
	./cupel-tresor --repo /path/to/project plan
```

1. Use an interactive terminal for both input and output. Verify the displayed checkout and Git common destination. Type `TRUST` to allow one unsandboxed Cupel planning response.
2. Enter a single-line goal of at most 4,000 printable characters without secrets. The assigned planner is not Magnus and is instructed not to edit or delegate.
3. Review the complete proposal, including each builder's paths, dependencies, and acceptance criteria.
4. Stop existing watchers before approval if you need to inspect the queue before execution. They can dispatch tasks immediately after enqueueing. Queue preview does not stop watchers.
5. Type the displayed `APPROVE <code>` exactly to enqueue that plan atomically, or press Enter to cancel. The code is fresh for each proposal. `TRUST` does not approve enqueueing.
6. If no watcher is running, inspect `preview`. Start workers separately with `./cupel-tresor --repo /path/to/project run --trust-local --turn-limit N`. Replace `N` with your cumulative repository cap across restarts. Earlier tasks may have consumed part or all of that cap.
7. Inspect task status and worker worktrees. Review and integrate the changes before running `accept ID`.

Discovery calls no model and dispatches no workers. Planning requires separate authorization and can send repository content to configured model services. `plan` never starts workers itself.

## Preview limitations

- Local workers are not sandboxed. Worker check reports are claims, not independent verification. The full workflow still needs a supervised live trial.
- The private Linear workflow is experimental and optional. Use it only for explicitly approved Linear work. Default discovery does not contact Linear.
- Snapshot quality checks require separately provisioned Ruff 0.12.3. Comment checks, secret detection, installed hooks, and factory integration are not implemented.
- These notes do not authorize execution, publication, pushes, or changes outside the selected repository.
