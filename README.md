# Cupel Tresor

![A pixel-art factory on the night shift: amber workshop windows, teal status lights, packages on a conveyor, and a small Magnus control tower under the moon.](docs/night-shift.svg)

A local-first software factory. Tresor coordinates Cupel workers through a local SQLite task queue. You approve the work, review the changes, and decide what ships. Local coordination needs no account or Linear connection.

Version `0.2.0` is a source-checkout developer preview, not a tagged or published package.

## Try it offline

Start in your complete Tresor source checkout with Python 3.11 or newer and Git. The launcher needs no third-party Python packages. Keep the adjacent `linear/` directory; copying the executable alone is not enough.

Read the project briefing, then run the offline demo. Neither command starts a model or changes your local queue.

```sh
	./cupel-tresor briefing
	./cupel-tresor demo
```

The demo runs two independent sky-map checks with scripted workers. After simulated human acceptance, the combined check can start. It uses temporary fixture state, not your local queue.

For an interactive view of the simulated factory floor, run this in a terminal:

```sh
	./cupel-tresor tui --demo
```

## Choose your next step

Run `./cupel-tresor` without arguments for a read-only briefing. In an interactive terminal, it also offers a local planner, a Cupel session, the offline demo, the local task floor, or a guided first task. Non-TTY use prints and exits. The Cupel session starts Magnus in Tresor or generic Cupel elsewhere.

Outside Git, the launcher offers the demo. Use `--repo DIR` to select a checkout. An invalid checkout never falls back to the current directory for the guided floor.

The guide shows the checkout before `TRUST` or `CREATE`. Verify the checkout before confirming. Task creation shows the command first. **An existing watcher may dispatch newly created tasks immediately. Queue preview is not a dry run for running watchers; stop them first if needed.**

Use the executable's absolute path from anywhere, or create a symlink in a
directory already on your PATH; no installation or global edits are required.
The launcher inspects your current directory. Use
`cupel-tresor --repo DIR briefing` to select another checkout. `cargo run -- ARGS`
is a development forwarder to the same entry point, preserving arguments/status.

For this shell session only (replace the path with your Tresor checkout):

```sh
	export PATH="/absolute/path/to/cupel-tresor:$PATH"
	cupel-tresor --repo /path/to/project briefing
```

Queue storage, briefing, and the offline demo do not require a model account.
Local-only storage does not mean model execution is offline.
For model sessions and workers, install and configure the Cupel CLI separately.
Trust the selected checkout, its instructions, the CLI, and your configured model
and services. Cupel executes unsandboxed commands. Model use can send task input
and repository content to configured services. Do not supply credentials or secrets.

Read the [merged changelog](CHANGELOG.md) for changes through `4defa49`, including PR #14. The [0.2.0 preview notes](RELEASE-NOTES-0.2.0-preview.md) describe the merged local planner and preview limitations.

## Plan a local goal

In an interactive terminal, select `[p]` in the launcher or run:

```sh
	./cupel-tresor --repo /path/to/project plan
```

1. Verify the displayed checkout and Git common destination. Type `TRUST` to allow one unsandboxed Cupel planning response.
2. Enter a single-line goal of at most 4,000 printable characters. The assigned planner is not Magnus and is instructed not to edit or delegate.
3. Review the complete proposal, including paths, dependencies, and acceptance criteria. **Stop existing watchers before approval if you do not want immediate dispatch.**
4. Type the displayed `APPROVE <code>` exactly to enqueue that plan atomically, or press Enter to cancel. `TRUST` does not approve enqueueing.

`plan` never starts workers itself. Existing watchers can dispatch approved tasks immediately; queue preview does not stop them.
Without a watcher, inspect `preview`, then use an explicit `run` command as shown below.
Discovery starts no model or workers. Planning requires both input and output to be terminals.

## Start an interactive Cupel session

The Magnus option starts a real interactive Cupel session here under AGENTS.md.
Magnus coordinates only and defaults to local discovery, not a Linear board check.
Other checkouts start generic Cupel, not Magnus;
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

Use `--repo DIR` before the command to select another checkout. `watch` takes the same flags as `run` and discovers new tasks. The turn limit is a cumulative repository cap across restarts, not a fresh allowance for this command. Earlier tasks may have consumed it. Inspect the worktree shown by `status`, review and integrate the changes yourself, then run `accept ID`. Use `pause`, `resume`, or `retry ID` to manage the queue. State and worktrees live under `tresor-local` in the Git common directory. The queue database is `tresor-local/local.sqlite3`, shared by linked worktrees.

Open the factory floor with `python3 linear/local.py tui`; add `--demo` for a simulation or `--crew` to opt in to Rex crew status.

Tasks default to `builder`. For triage, name the implementation and regression test files:

```sh
	python3 linear/local.py add 'Investigate test failure' --role triage \
		--path linear/local_board.py --path linear/test_local_board.py --log FILE
```

Use only logs you have sanitized and approved for the configured model. Imported logs stay in private local state until dispatch. Workers report red/green checks as claims, not independently verified results.

Print a changelog to stdout with `python3 linear/distribution.py [--since REF]`.

## Optional private Linear workflow

The private Linear bridge is experimental and requires explicit approval for Linear work. It is not part of local discovery or a prerequisite for the local queue. See the [operator guide](linear/README.md) for private bridge setup and factory shifts. Do not put credentials or private board content in release notes, commits, or public reports.

The bridge and scheduler have local test coverage; the full workflow still needs a supervised live trial.

## Snapshot quality checks

Run this read-only entry point from a trusted checkout. CI checks the quality
implementation and tests; no hooks or factory integration are installed.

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
Comment checks and secret detection are not implemented.

Exit statuses: **0** pass (including an explicitly reported zero-file scope),
**1** rule violations, **2** incomplete check/tool/input error. Diagnostics show
escaped paths, locations and rule codes without source excerpts, identifier
values, raw tool errors or diffs. For detailed diagnostics or fixes, run the
pinned Ruff locally on trusted files with `--config quality/ruff.toml`.

Offline tests (real Ruff integration tests explicitly skip if the pin is absent):

```sh
python3 -I -B -m unittest discover -s quality -p 'test_*.py' -v
```
