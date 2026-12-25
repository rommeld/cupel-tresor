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

Use a private project and an open goal. Workers can read the whole snapshot. Factory updates show status only. Find details in `state/RUN_UUID.txt`. Old queued comments stay local. Review plan text before `apply`: it becomes issue content. Ordinary agent sessions still send answers to Linear.

Set `goal_identifier` locally. Review and install the generated `factory` section before previewing.

```sh
	config=/srv/cupel/bridge.json
	python3 linear/linear_agent.py "$config" factory setup "$goal_identifier"
	python3 linear/linear_agent.py "$config" factory preview
	python3 linear/linear_agent.py "$config" factory run
```

Keep only approved `tasks` and replace `.` scopes with specific files or directories before allowing edits. Keep `mode` at `read` initially. Set `workers` and a nonzero `turn_limit`. The turn limit counts cumulative project reservations across restarts, including failed attempts. Restart `serve` after changing the goal or allowlist. Use the Backlog, Todo, In Progress, In Review, and Done states. Only move approved work to Todo. Dispatch skips delegated cards, unfinished prerequisites, and scopes that overlap active work or pending review.

For new work, add acceptance criteria to the goal and configure at least one milestone. Run `factory plan` instead of `factory run`. Review the proposal under `state`; after human approval, run `factory apply "$proposal_filename"` with the printed basename. Review the returned `tasks` mapping before adding it to the config. After interruption, inspect human changes before retrying the same file. A card moved back to unchanged Backlog can look like an interrupted apply.

For approved edits, set `factory.mode` to `patch`. Set `factory.verify` to an object with a pinned `image` digest, `timeout` in seconds and `commands` such as `[["python3","-m","unittest"]]`. Checks run without a network against a read-only checkout. Use `/tmp` for build output. `repairs` allows up to three additional attempts after failed verification, default zero. Each attempt reserves two turns.

## Leave a shift running

Set `factory.watch` to `true` and restart `serve`, or run `factory watch` separately. Use one watcher. It checks every `watch_seconds` (default 120) without idle model requests. `auto_backlog: true` admits untried, explicitly listed Backlog tasks. Optional `child_paths` preauthorizes **all** direct Todo children under the goal within those paths. Enable it only on a trusted board.

For phone alerts, subscribe to a separate private issue in the same project, enable Linear mobile notifications for comments, and set `factory.alert_issue` to its UUID. Alerts contain fixed status only. An optional `alert_url_file` points to an operator-owned file with mode `0600` containing an HTTPS webhook for outages. Verify delivery on a scratch task before relying on alerts.

On Linux, adapt [the service](cupel-tresor.service) to the dedicated account, Python 3.11+ and state directory. Install it under `/etc/systemd/system/` and run `systemctl daemon-reload` then `systemctl enable --now cupel-tresor`. Do not run a second bridge.

Run the following actions with `python3 linear/linear_agent.py "$config" factory`:

- `pause` stops dispatch and signals workers. Check `preview` before `resume`. A watcher resumes on its next scan.
- `flush` retries pending comments without rerunning work. If an issue moved, inspect the queue privately instead of widening access. Flush before changing projects. Use a separate config per project and rerun preflight and setup.
- After a crash, inspect `preview`, the board, and private artifacts. Run `reconcile "$run_uuid"` after the claim expires. Interrupted In Progress cards return to Backlog; requeue manually after inspection.

Remove `factory` and restart `serve` to disable the reporter. Revoke the private app installation to remove access.

## Enable draft PRs separately

Use a private repository and dedicated private fork with protected default branches. Give `github_upstream_token_file` pull-request write access without contents write access. Give `github_fork_token_file` contents write access only on the fork. Set `fork` in the allowlist entry, set `implementation_users` to authorized user UUIDs, and enable `pr_enabled`. Restart the bridge.

For `/implement OWNER/REPO task`, set `verify` on that repository's allowlist entry. Use the same `image`, `timeout`, and `commands` structure as `factory.verify`. Delegate the issue to Cupel and send the command as an authorized user. Every draft requires a separate read-only review session and passing isolated checks on the exact changes. `review_enabled: false` cannot disable draft review. Missing, stale, failed, unavailable, or skipped checks block publication.

For a verified factory run, delegate the In Review issue and send `/promote RUN_UUID` as an authorized user. Linear records the base revision, exact draft head, and verification status. Changed filenames and review details stay private. Require human review and unprivileged CI. Never deploy or expose secrets to unreviewed code. After an interrupted write, inspect the fork and drafts before retrying. Cupel never approves, merges, or marks work Done.
