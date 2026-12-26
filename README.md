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

## Snapshot quality checks

Hook, factory, and CI callers can share this read-only entry point from a **trusted
checkout** (no hook or CI wiring is installed here):

```sh
python3 -I /trusted/tresor/quality/check.py --repo /path/to/repo index
python3 -I /trusted/tresor/quality/check.py --repo /path/to/repo revisions --base BASE --head HEAD
python3 -I /trusted/tresor/quality/check.py candidate --tree /isolated/tree --path 'changed file.py' --path other.pyi
```

Provision tools separately: Python >= 3.11, Git >= 2.31 for Git modes, and **Ruff
0.12.3** on PATH (pinned in `quality/requirements.txt`). The command checks these
requirements and fails closed, even for empty scope. It never installs tools,
uses the network, fixes files, writes the index, or creates repository caches.
All Git reads disable lazy fetching and deny every transport (also on Git 2.31);
missing promisor objects produce exit 2 rather than fetching or writing packs.
Use a trusted PATH and interpreter; `-I` isolates Python imports. Run the checker
and its adjacent `quality/ruff.toml` from trusted code, never from a candidate.

`index` reads staged blobs, not unstaged edits, against HEAD (also before the first
commit); intent-to-add files are not staged. `revisions` resolves both commit
names once and checks their exact tree difference, not a merge-base range. Git
modes check added/modified/renamed destinations, skip deletions, and reject
unmerged entries and changed Python symlinks. Linked worktrees are supported.
`index` rejects any supplied `GIT_INDEX_FILE` with exit 2, including the temporary
index supplied by `git commit --only` / `git commit PATH...`. It never silently
checks the default index instead. Such callers need a separate exact snapshot
check; do not unset the variable to make a path-limited commit pass.
`candidate` requires a caller-supplied changed-file scope of existing regular
files relative to the tree; repeat `--path`. Omit deleted files. It does not infer
changes or prove scope completeness. The caller must keep the candidate tree
quiescent while it is read; symlink traversal and escaping paths are rejected.

All modes feed selected `.py`/`.pyi` bytes through the same Ruff lint and format
checks with the adjacent explicit config, targeting Python 3.11. Candidate/repo
Ruff settings, ignore files, and `RUFF_*`/`GIT_*` environment overrides are not
used (except the explicit `GIT_INDEX_FILE` rejection above). This is a changed-file
gate, not a whole-repo cleanup or a Python 3.11 runtime compatibility proof.
Existing lint directives in source still apply.
Comments and secret detection are **not implemented**; those rules, installation,
hook/CI wiring, and factory integration are follow-up work.

Exit statuses: **0** pass (including an explicitly reported zero-file scope),
**1** rule violations, **2** incomplete check/tool/input error. Diagnostics show
escaped paths, locations and rule codes without source excerpts, identifier
values, raw tool errors or diffs. For detailed diagnostics or fixes, run the
pinned Ruff locally on trusted files with `--config quality/ruff.toml`.

Offline tests (real Ruff integration tests explicitly skip if the pin is absent):

```sh
python3 -I -B -m unittest discover -s quality -p 'test_*.py' -v
```
