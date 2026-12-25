# Cupel Tresor

Tresor runs Cupel agents on Linear issues. People keep their assignments, approve plans, and decide what ships.

Try the offline demo with Python 3.11 or newer:

```sh
	python3 linear/demo.py
```

## Run on a trusted local checkout

Use only a trusted repository, local Cupel CLI, and trusted task input. Local workers are not sandboxed. No Linear setup is needed.

```sh
	python3 linear/local.py add 'Add a parser test' --path tests
	python3 linear/local.py preview
	python3 linear/local.py run --trust-local --turn-limit 1
	python3 linear/local.py status
```

Use `--repo DIR` before the command to select another checkout. `watch` takes the same flags as `run` and discovers new tasks. The turn limit is cumulative across restarts. Inspect the worktree shown by `status`, integrate the changes yourself, then run `accept ID`. Use `pause`, `resume`, or `retry ID` to manage the queue. State and worktrees live under `tresor-local` in the Git common directory.

Open the factory floor with `python3 linear/local.py tui`; add `--demo` for a simulation or `--crew` to opt in to Rex crew status.

Tasks default to `builder`. For triage, run `python3 linear/local.py add 'Investigate test failure' --role triage --path tests --log FILE`. The log is imported into private local state.

Print a changelog to stdout with `python3 linear/distribution.py [--since REF]`.

See the [operator guide](linear/README.md) to set up the private bridge and run a factory shift.

The bridge and scheduler have local test coverage; the full workflow still needs a supervised live trial.
