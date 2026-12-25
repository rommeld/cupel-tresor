# Run the private Cupel Linear pilot

Tresor owns the bridge, credentials, and pilot deployment. Cupel supplies only `cupel-acp` over stdio. The existing Linear MCP integration in Cupel is separate.

Use a dedicated Linux service account and Docker daemon, not a personal checkout or credential store. The bridge listens on localhost. Put a TLS proxy in front of it and forward only `/linear/webhook` and `/linear/oauth/callback`. Limit request bodies to 768 KiB and disable URL query logging for the OAuth callback.

## Prepare the worker and repository

1. From the Tresor repository root, build the worker image from the pinned Cupel revision. The named Git context keeps personal checkouts out of the build.

   ```sh
	docker build --build-context "cupel=https://github.com/rommeld/cupel.git#$(cat linear/cupel-revision)" \
		-f linear/Dockerfile -t cupel-linear-worker ./linear
	docker image inspect -f '{{.Id}}' cupel-linear-worker
	docker network create --internal cupel-inference
   ```

2. Attach a dedicated inference gateway to `cupel-inference`. Configure it to forward only inference requests to the approved model endpoint. Keep provider credentials in the gateway. Do not put an outbound proxy, GitHub token, Linear token, Docker socket, or human credential on this network. The worker uses a read-only image, an unprivileged user, and only the mounts created by the bridge.
3. Give the service account an operator-managed bare mirror of each pilot repository. The account must not depend on a human's Git credentials. Keep the mirror's `refs/heads/main` current, or use the repository's actual default branch in the configuration. Only tracked regular files enter the snapshot. Symlinks and submodule contents are not mounted.
4. Create an operator-owned state directory with mode `0700`. Create a separate worker configuration directory with `models.json` and `settings.json`. Describe the dedicated HTTPS gateway as a model in `models.json`. Use `{}` for `settings.json` if the gateway needs no key. Neither file should contain Linear, GitHub, or personal credentials.

## Install Cupel in Linear

1. Create a private OAuth app named **Cupel** and upload [the Cupel icon](https://github.com/rommeld/cupel/blob/main/.github/cupel-logo.png). Register the HTTPS callback URL and public `/linear/webhook` endpoint. Enable **Agent session events**. Save the client secret and webhook signing secret in separate private files.
2. Write a bridge configuration. Replace the example paths and IDs. Keep credential files outside the worker configuration and outside the mirrors.

   ```json
	{
	  "state": "/srv/cupel/state",
	  "workspace": "00000000-0000-0000-0000-000000000001",
	  "team": "00000000-0000-0000-0000-000000000002",
	  "project": "00000000-0000-0000-0000-000000000003",
	  "preflight_repository": "team/code",
	  "client_id": "YOUR_LINEAR_CLIENT_ID",
	  "redirect_uri": "https://cupel.example.com/linear/oauth/callback",
	  "linear_client_secret_file": "/srv/cupel/credentials/linear-client",
	  "linear_webhook_secret_file": "/srv/cupel/credentials/linear-webhook",
	  "worker_image": "sha256:REPLACE_WITH_IMAGE_ID",
	  "worker_network": "cupel-inference",
	  "worker_config": "/srv/cupel/worker-config",
	  "model": "pilot-model",
	  "repositories": {"team/code": {"mirror": "/srv/cupel/mirrors/code.git", "branch": "main"}},
	  "pr_enabled": false
	}
   ```

3. Start the bridge and generate a one-use authorization URL. Open the URL as the pilot workspace admin within ten minutes. The bridge checks that the token belongs to the configured workspace and an app user. It stores and refreshes the installation token in its private SQLite database. Re-run `authorize` when the service reports that the installation was revoked.

   ```sh
	python3 linear/linear_agent.py /srv/cupel/bridge.json serve
	python3 linear/linear_agent.py /srv/cupel/bridge.json authorize
   ```

   Use a new state directory when changing workspaces. The bridge refuses to start or authorize with a database bound to a different workspace.

4. Run the operator preflight before using the app on pilot work. If the read checks pass, run the approved scratch smoke test before rollout. On the pilot host, verify the read-only checkout mount, credential separation, and internal network. The bridge stores prompts and transcripts. Limit pilot membership and apply the workspace's data retention policy to the state directory and backups.

## Check access as the operator

Run the preflight on the bridge host as the service account. Set `team` and `project` to Linear UUIDs and `preflight_repository` to a key in `repositories`. The [factory reporter](factory.md) also uses `team` and `project`. These fields do not limit where the ordinary bridge accepts webhooks.

```sh
	python3 linear/linear_preflight.py /srv/cupel/bridge.json
```

The command checks the local bare mirror and branch without fetching anything. It does not check GitHub access. It opens the existing state database read-only and uses the stored app access token for GraphQL queries. It does not refresh tokens, start a worker, or print credentials or issue content. A working Linear MCP connection in the Cupel CLI is not evidence that the private app is installed.

The command samples the first visible issue in the configured team and project by default. Pass `--sample-issue UUID` to select an issue with a known comment and blocker. The command confirms the issue's team and project before it reads comments or relations.

The report uses four statuses:

- `observed`: The configured target or sampled action passed its check. The result does not cover other records or teams.
- `missing`: The expected installation, identity, target, or access was absent or denied. A not-found response does not distinguish an absent record from a hidden record.
- `unverified`: The check did not run or could not prove access. An empty sample, expired token, or API error without a clear denial can produce this status.
- `unsupported`: The bridge has no path for the action. The preflight does not test whether Linear would grant it.

Exit `0` means all scope and sampled read checks were `observed`. With `--smoke`, the session, acknowledgement author, and assignee checks must also pass. Exit `1` means at least one of those checks did not pass. Invalid arguments or target UUIDs exit `2`.

`Linear.authorize` requests `actor=app` with `read,write,app:mentionable,app:assignable`. The request does not prove which grants are active. No private workspace has been checked for this capability inventory. The table shows what the bridge supports and what the operator must verify.

| Action | Required access or setup | What the preflight can observe |
| --- | --- | --- |
| Read milestones | `read` and visibility into the configured project | A milestone ID from the project. An empty result is unverified. |
| Read issues | `read` and visibility into the configured team and project | One issue ID whose team and project match the target. An empty result is unverified. |
| Read blockers | `read` and issue relation visibility | Both relation connections on the sampled issue, with a `blocks` relation among the first ten in either direction. No blocker in the sample is unverified. |
| Read comments | `read` and issue comment visibility | One comment ID on the sampled issue. No comment in the sample is unverified. |
| Post updates in a session | `write` and access to the agent session | The smoke test confirms an acknowledgement authored by the installed app actor. Unverified by default. |
| Post issue comments | Linear write access for issue comments | Factory reporter only. Grant unverified. Formal project updates remain manual. |
| Change issue state | Linear write access to update the issue | Factory only. Grant unverified. |
| Create issues and link blockers | Linear write access to create issues and relations in the target team | Factory only. Grants unverified. |
| Start sessions by mention or delegation | `app:mentionable` or `app:assignable`, respectively, and agent session webhook delivery | The smoke test confirms a fresh session for the trigger used. Unverified by default. |
| Start sessions directly as the app | A separate session creation path | Unsupported by the bridge. Grant unverified. |

If the installation is missing or denied, have the workspace admin check the private app installation and the bridge's bound workspace. Follow the install steps if the admin confirms authorization is needed. If the token is expired, the preflight does not rotate it. The bridge refreshes its token when it next needs it. For a denied read, check the app's team and project visibility before you consider scope changes. An empty sample is not a reason to grant more access. Arrange a populated sample in the pilot before you count that capability as verified.

## Verify an approved scratch session

Use only a scratch issue approved by the workspace admin in the configured team and project. Set `scratch_issue` to its UUID in `bridge.json`. Keep `pr_enabled` set to `false`, leave a human assigned, and start the bridge. Do not run this test on a work issue.

1. Run the same preflight with `--smoke`:

   ```sh
	python3 linear/linear_preflight.py /srv/cupel/bridge.json --smoke
   ```

2. Wait for the prompt. The command records the human assignee before the trigger. In Linear, mention `@Cupel` with a benign repository question, or delegate the issue to Cupel. Do not reassign the issue or request implementation. Wait for the acknowledgement.
3. In a second operator terminal, list recent acknowledged session IDs. Query only the event columns shown here. Do not dump the database.

   ```sh
	sqlite3 -readonly /srv/cupel/state/bridge.sqlite3 \
		"SELECT session FROM event WHERE action='created' AND acknowledged=1 ORDER BY seq DESC LIMIT 10;"
   ```

4. Enter the new session UUID at the prompt. The preflight rejects sessions recorded before the baseline or linked to a different issue or app. Check that the session, acknowledgement author, and human assignment all report `observed`. Run a separate fresh trial to verify the other trigger.
5. Check the webhook delivery logs for HTTP 200 within five seconds. In Linear, check for a visible acknowledgement within ten seconds. Send a follow-up in the same session. Use **Stop** during an active turn and verify that Cupel confirms the stop.

The preflight never sends mutations. The opt-in procedure causes real Linear activity through the normal bridge path. The admin owns scratch cleanup and any installation, visibility, or scope changes. Keep credentials on the bridge host and out of workers.

## Enable draft PRs after the pilot

Use a private pilot repository and a dedicated fork. Require review and keep CI for bot branches unprivileged. Do not run deployment or secret-bearing workflows on unreviewed changes. Give the upstream credential **Pull requests: write** but no **Contents: write** access. Give a separate credential **Contents: write** on the fork only. Protect the fork's default branch as well.

Set `pr_enabled` to `true`, add `github_upstream_token_file` and `github_fork_token_file`, add `fork` to the authorized repository entry, and set `implementation_users` to the list of authorized Linear user UUIDs. Restart the bridge. Delegate the issue, then send `/implement team/code task` as an authorized user in the agent session. The bridge checks delegation again before the first GitHub write. If Linear cannot confirm delegation, the bridge publishes nothing. A read-only session can select a repository with `/repo team/code` and continue the original question.

The worker supplies edits from a disposable checkout. The bridge validates the patch and opens a draft from a generated fork branch. It does not merge or update the upstream branch. The Linear activity lists changed files and the checks the bridge actually ran. Repository tests do not run in this pilot. If a stop or outage occurs during publication, inspect the fork and draft list before retrying. An already completed GitHub write cannot be undone by cancellation.

## Verify without live accounts

Run the preflight tests with synthetic accounts, a local SQLite database, and a fixture GraphQL transport:

```sh
	python3 -m unittest discover -s linear -p test_linear_agent.py -k PreflightTest -v
```

Build `cupel-acp` from `linear/cupel-revision` in a separate Cupel checkout. Then run the tests from the Tresor root:

```sh
	cargo build --locked -p cupel-acp --manifest-path /path/to/cupel/Cargo.toml
	CUPEL_LINEAR_TEST_ACP=/path/to/cupel/target/debug/cupel-acp \
		python3 -m unittest discover -s linear -v
```

The local test uses the real ACP binary with fixture inference. It does not validate production Docker isolation, install the Linear app, or publish a live GitHub PR. Complete the private workspace smoke test and verify the host's network and filesystem isolation before enabling the pilot.
