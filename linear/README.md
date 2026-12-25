# Operate the private Cupel pilot

## Set up the bridge

Use a dedicated Linux account and Docker daemon. Run commands from the repository root. Proxy only `/linear/webhook` and `/linear/oauth/callback` over HTTPS to `127.0.0.1:8795`. Limit bodies to 768 KiB and disable callback query logging.

```sh
	docker build --build-context "cupel=https://github.com/rommeld/cupel.git#$(cat linear/cupel-revision)" \
		-f linear/Dockerfile -t cupel-linear-worker ./linear
	docker image inspect -f '{{.Id}}' cupel-linear-worker
	docker network create --internal cupel-inference
```

Attach only a dedicated HTTPS inference gateway to the worker network besides the workers. Set request and token limits there. Keep provider credentials in the gateway. Never give workers an outbound proxy, app or repository tokens, personal credentials, or the Docker socket. Keep each allowlisted branch current in an operator-managed bare mirror. Only tracked regular files enter the snapshot. Put `models.json` and `settings.json` in a separate worker config directory. Point the model at the gateway and use `{}` for settings if none are needed.

Register a private Linear OAuth app with the public HTTPS callback and webhook URLs. Enable agent session events. Keep `bridge.json`, secret files, and operator-owned state outside the repository. State must have mode `0700`. Keep proposals, patches, transcripts, reports, and backups private and apply your retention policy.

Save this configuration with local values in place of placeholders:

```json
	{
	  "state": "/srv/cupel/state",
	  "workspace": "WORKSPACE_UUID",
	  "team": "TEAM_UUID",
	  "project": "PROJECT_UUID",
	  "preflight_repository": "example/code",
	  "client_id": "APP_CLIENT_ID",
	  "redirect_uri": "https://cupel.example.com/linear/oauth/callback",
	  "linear_client_secret_file": "/srv/cupel/credentials/linear-client",
	  "linear_webhook_secret_file": "/srv/cupel/credentials/linear-webhook",
	  "worker_image": "sha256:WORKER_IMAGE_ID",
	  "worker_network": "cupel-inference",
	  "worker_config": "/srv/cupel/worker-config",
	  "model": "pilot-model",
	  "repositories": {"example/code": {"mirror": "/srv/cupel/mirrors/code.git", "branch": "main"}},
	  "pr_enabled": false
	}
```

Start `serve` in one terminal. Run `authorize` in another and open the one-use URL as the workspace admin within ten minutes. Do not share the URL. Use a separate installation and state directory for a different workspace.

```sh
	python3 linear/linear_agent.py /srv/cupel/bridge.json serve
	python3 linear/linear_agent.py /srv/cupel/bridge.json authorize
	python3 linear/linear_preflight.py /srv/cupel/bridge.json
```

Preflight checks the stored app's read access, not factory write permissions. Use `--sample-issue "$sample_uuid"` for a known issue with a comment and blocker. For denied reads, check app visibility before changing grants. The bridge refreshes expired tokens; rerun `authorize` if the installation was revoked and the admin approves. Team and project settings scope factory operations, not ordinary bridge webhooks.

Before rollout, verify host isolation. Set `scratch_issue` to an approved scratch issue in the target project, keep the human assigned, and leave PRs off. Run `python3 linear/linear_preflight.py /srv/cupel/bridge.json --smoke`. At the prompt, mention `@Cupel` or delegate on that issue. Find the fresh acknowledged session locally and enter its UUID at the prompt:

```sh
	sqlite3 -readonly /srv/cupel/state/bridge.sqlite3 \
		"SELECT session FROM event WHERE action='created' AND acknowledged=1 ORDER BY seq DESC LIMIT 10;"
```

Require `observed` for the session, app acknowledgement, and unchanged assignee. Use a separate trial for each trigger. Verify a follow-up and **Stop** in the same session. Use `/repo example/code` to select an allowlisted repository if asked.

## Run a factory shift

Use a private project and an open goal. Workers can read the entire snapshot. Task paths restrict patch output, not reads. Factory reports are moving to status only, with details saved privately under `state`. Before running on live data, verify that your build has this behavior and that pending comments contain only status. Do not share private output or identifiers.

Set `goal_identifier` locally, then generate a starter `factory` section:

```sh
	config=/srv/cupel/bridge.json
	python3 linear/linear_agent.py "$config" factory setup "$goal_identifier"
	# After reviewing and installing the generated factory section:
	python3 linear/linear_agent.py "$config" factory preview
	python3 linear/linear_agent.py "$config" factory run
```

Keep only approved `tasks` and replace `.` scopes with specific files or directories before allowing edits. Keep `mode` at `read` initially. Set `workers` and a nonzero `turn_limit`. The turn limit counts cumulative project reservations across restarts, including failed attempts. Restart `serve` after changing the goal or allowlist. Use the Backlog, Todo, In Progress, In Review, and Done states. Only move approved work to Todo. Dispatch skips delegated cards, unfinished prerequisites, and scopes that overlap active work or pending review.

For new work, add acceptance criteria to the goal and configure at least one milestone. Run `factory plan` instead of `factory run`. Review the proposal under `state`; after human approval, run `factory apply "$proposal_filename"` with the printed basename. Review the returned `tasks` mapping before adding it to the config. After interruption, inspect human changes before retrying the same file. A card moved back to unchanged Backlog can look like an interrupted apply.

Set `factory.mode` to `patch` only for approved edits. Inspect the privately saved patch and base revision after independent review. In a clean checkout at that revision run `git apply --check -p2 "$patch_file"` and test in unprivileged CI before accepting. The factory does not publish, merge, or mark issues Done.

Run the following actions with `python3 linear/linear_agent.py "$config" factory`:

- `pause` stops dispatch and signals workers. Let the shift exit before `resume`, then preview again.
- `flush` retries pending comments without rerunning work. If an issue moved, inspect the queue privately instead of widening access. Flush before changing projects. Use a separate config per project and rerun preflight and setup.
- After a crash, inspect `preview`, the board, and private artifacts. Run `reconcile "$run_uuid"` after the claim expires. Interrupted In Progress cards return to Backlog; requeue manually after inspection.

Remove `factory` and restart `serve` to disable the reporter. Revoke the private app installation to remove access.

## Enable draft PRs separately

After the pilot, use a private repository and dedicated fork with protected default branches. Give `github_upstream_token_file` pull-request write access without contents write access. Give `github_fork_token_file` contents write access only on the fork. Set `fork` in the allowlist entry, set `implementation_users` to authorized user UUIDs, and enable `pr_enabled` and `review_enabled`. Restart the bridge. The authorized user delegates the issue and sends `/implement example/code task` in the session. The bridge rechecks delegation before publishing. Require human review and unprivileged CI. Do not run deployment or secret-bearing workflows on unreviewed changes. After an interruption inspect the fork and draft list before retrying; Stop cannot undo a write.
