# Cupel Tresor

Tresor runs Cupel agents on Linear issues. People keep their assignments, approve plans, and decide what ships.

Start with Python 3.11 or newer (no Python dependencies):

```sh
	./cupel-tresor
	./cupel-tresor briefing
	./cupel-tresor demo
	./cupel-tresor tui --demo
```

No arguments prints a read-only project briefing. In an interactive terminal it
offers actions for the selected checkout: Magnus in Tresor, generic Cupel planning
elsewhere, an offline demo, the local task floor, or a guided first task. Outside
Git it offers the demo; use `--repo DIR` to select a checkout. An invalid checkout
never falls back to the current directory for the guided floor. Non-TTY use only
prints and exits. The guide shows the checkout before `TRUST` or `CREATE`; verify
it before confirming. Task creation shows the command first. **An existing watcher
may dispatch newly created tasks immediately. Queue preview is not a dry run for
running watchers; stop them first if needed.** The demo uses temporary fixture
state, not your local queue.

Use the executable's absolute path from anywhere, or create a symlink in a
directory already on your PATH; no installation or global edits are required.
It resolves its own files while inspecting your current directory. Use
`cupel-tresor --repo DIR briefing` to select another checkout. `cargo run -- ARGS`
is a development forwarder to the same entry point, preserving arguments/status.

For this shell session only (replace the path with your Tresor checkout):

```sh
export PATH="/absolute/path/to/cupel-tresor:$PATH"
cupel-tresor --repo /path/to/project briefing
```

For Magnus, install/configure the Cupel CLI separately and trust this Tresor
checkout and your configured model/services. It starts a real interactive Cupel
session here under AGENTS.md. Other checkouts start generic Cupel, not Magnus;
the guide prints a scoped read-only planning prompt to paste as the first message.
EOF cancels; Ctrl-C stops. Review any session state before retrying.

## Run on a trusted local checkout

Use only a trusted repository, local Cupel CLI, and trusted task input. Local workers are not sandboxed. No Linear setup is needed.

```sh
	./cupel-tresor add 'Add a parser test' --path linear/test_factory_outcome.py
	./cupel-tresor preview
	./cupel-tresor run --trust-local --turn-limit 1
	./cupel-tresor status
```

Use `--repo DIR` before the command to select another checkout. `watch` takes the same flags as `run` and discovers new tasks. The turn limit is cumulative across restarts. Inspect the worktree shown by `status`, integrate the changes yourself, then run `accept ID`. Use `pause`, `resume`, or `retry ID` to manage the queue. State and worktrees live under `tresor-local` in the Git common directory.

Open the factory floor with `python3 linear/local.py tui`; add `--demo` for a simulation or `--crew` to opt in to Rex crew status.

Tasks default to `builder`. For triage, name the implementation and regression test files:

```sh
	python3 linear/local.py add 'Investigate test failure' --role triage \
		--path linear/local_board.py --path linear/test_local_board.py --log FILE
```

Use only logs you have sanitized and approved for the configured model. Imported logs stay in private local state until dispatch. Workers report red/green checks as claims, not independently verified results.

Print a changelog to stdout with `python3 linear/distribution.py [--since REF]`.

See the [operator guide](linear/README.md) to set up the private bridge and run a factory shift.

The bridge and scheduler have local test coverage; the full workflow still needs a supervised live trial.
