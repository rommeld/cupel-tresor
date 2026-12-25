# Run a Cupel factory shift

Use the [private bridge setup](README.md) and its dedicated service account. Run the preflight as the **app**, not through a personal Linear MCP session. Do not copy tokens or MCP approval files to workers. The bridge stores and refreshes the installation until an admin revokes it.

## Configure one project

For an existing goal, use its Linear identifier to generate a starter configuration. Run this after the preflight with the same operator configuration:

```sh
	python3 linear/linear_agent.py /srv/cupel/bridge.json factory setup LAB-1
```

`setup` prints JSON. It does not write to Linear, change the configuration, or start a worker. It selects only direct children in **Backlog** or **Todo** from the configured team and project. Remove tasks you do not approve. Replace each `.` with a file or directory before enabling edits. A dot covers the whole repository and prevents parallel work. The initial turn limit is zero.

To switch projects, keep one configuration file per project outside the repository. Set the project, team, and `preflight_repository` for the new target. Repeat preflight and setup instead of copying task IDs. Use one state directory for the same installation. A different workspace needs a separate installation and state directory. The background reporter serves only the configuration loaded by `serve`. Flush pending comments before switching.

Add a `factory` section to the bridge JSON. Keep the existing top-level `workspace`, `team`, `project`, and `repositories`. Replace the example UUIDs with one goal and the issues you approve for this repository. Use a private project: workers can read the entire snapshot and report findings in issue comments. The paths limit patch output, not read access.

```json
{
  "factory": {
    "repository": "team/code",
    "goal": "00000000-0000-4000-8000-000000000001",
    "tasks": {
      "00000000-0000-4000-8000-000000000002": ["src/parser"],
      "00000000-0000-4000-8000-000000000003": ["docs"]
    },
    "mode": "read",
    "workers": 2,
    "turn_limit": 2,
    "timeout": 300
  }
}
```

Use a team with **Backlog**, **Todo**, **In Progress**, **In Review**, and **Done** states. Set approved tasks to **Todo**. Keep the goal open. The lead skips delegated issues, missing prerequisites, and paths that overlap active work or pending reviews. The worker count defaults to one and cannot exceed ten.

`turn_limit` defaults to zero. It caps cumulative reservations per project in the state database, across restarts. A plan or investigation reserves one ACP turn. A patch reserves two, including independent review. Failed attempts also count. One turn can invoke the model several times. **Set a money or token limit at the inference gateway.** Ordinary mentions and `/implement` sessions have a separate worker pool and do not use this counter.

## Preview and run

Run these commands from the repository root. Start the bridge with the updated configuration to enable background comment delivery. Restart it after changing the goal or task allowlist.

```sh
	config=/srv/cupel/bridge.json
	python3 linear/linear_agent.py "$config" factory preview
```

Preview reads Linear without posting or starting a model. Check the selected issues, remaining reservations, and reasons for skipped work. To start the approved tasks, run:

```sh
	python3 linear/linear_agent.py "$config" factory run
```

The Grandmaster checks the board after each batch and exits when no eligible work remains. It does not keep spending while idle. The goal thread lists **Now**, **Next**, **Blocked**, and **Needs review**. Individual issues show worker IDs, run IDs, progress, evidence, and handoffs. Read-only workers can ask a peer for help. Resolve the linked blocker and move the paused issue back to **Todo** when ready. Run another shift after accepting work or changing priorities.

To propose a plan instead, give the goal a description with acceptance criteria and add at least one milestone. Run `factory plan` in place of `factory preview`. This spends a turn and posts a proposal on the goal. Inspect the JSON in the private state directory. Use `factory apply UUID.json` with the printed filename only after approval. This creates child issues and dependencies. Review the printed `tasks` mapping and add it to the configuration before dispatch. Retry interrupted application with the same file. Check human changes first: an unchanged child moved back to Backlog can look like an interrupted creation.

## Review a change

Set `factory.mode` to `patch` only for approved edits. The worker edits a disposable snapshot. A separate read-only session checks the exact changes before the host saves a local patch. Inspect the base revision and patch filename in the issue. In a clean checkout at that revision, use `git apply --check -p2 FILE.patch` before applying. Run repository tests in unprivileged CI. The factory does not publish, merge, or mark issues Done.

The ordinary [authorized draft PR path](README.md#enable-draft-prs-after-the-pilot) runs a separate implementation. Set top-level `review_enabled` to `true` to require independent review there as well. Never assume a new draft matches a local patch. Verify the draft revision, CI and human approval before merging.

## Stop and recover

- Run `factory pause` to stop dispatch and signal active factory workers. Let the shift exit before `factory resume`. Resume clears the pause without starting work. Linear **Stop** applies to ordinary agent sessions.
- The host retries pending comments while `serve` is running. It checks the local queue every 30 seconds and backs off on errors. No model is involved. Run `factory flush` to retry immediately. The reporter checks the installation and project again. If an issue moved, inspect the pending report rather than expanding access. Delivery retries do not replay state changes or start workers.
- After a crash, check `factory preview`, Linear, and the private state directory. Inspect any patch and draft before retrying. Once the claim expires, use `factory reconcile RUN_UUID` to release it. Interrupted In Progress issues return to Backlog. Requeue manually only after inspection.
- Remove `factory` and restart the bridge to disable the reporter. To revoke access entirely, revoke the private app installation in Linear.
