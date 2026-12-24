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

4. Keep `pr_enabled` set to `false` for the live smoke test. Verify that `@Cupel` and delegation start a session, Cupel posts under its own identity, and the human remains assigned. Check for HTTP 200 within five seconds and a visible acknowledgement within ten seconds. Ask a repository question, send a follow-up in the same session, and use **Stop** during an active turn. Verify that Cupel confirms the stop. On the pilot host, verify the read-only checkout mount, credential separation, and internal network before rollout. The bridge stores prompts and transcripts. Limit pilot membership and apply the workspace's data retention policy to the state directory and backups.

## Enable draft PRs after the pilot

Use a private pilot repository and a dedicated fork. Require review and keep CI for bot branches unprivileged. Do not run deployment or secret-bearing workflows on unreviewed changes. Give the upstream credential **Pull requests: write** but no **Contents: write** access. Give a separate credential **Contents: write** on the fork only. Protect the fork's default branch as well.

Set `pr_enabled` to `true`, add `github_upstream_token_file` and `github_fork_token_file`, add `fork` to the authorized repository entry, and set `implementation_users` to the list of authorized Linear user UUIDs. Restart the bridge. Delegate the issue, then send `/implement team/code task` as an authorized user in the agent session. The bridge checks delegation again before the first GitHub write. If Linear cannot confirm delegation, the bridge publishes nothing. A read-only session can select a repository with `/repo team/code` and continue the original question.

The worker supplies edits from a disposable checkout. The bridge validates the patch and opens a draft from a generated fork branch. It does not merge or update the upstream branch. The Linear activity lists changed files and the checks the bridge actually ran. Repository tests do not run in this pilot. If a stop or outage occurs during publication, inspect the fork and draft list before retrying. An already completed GitHub write cannot be undone by cancellation.

## Verify without live accounts

Build `cupel-acp` from `linear/cupel-revision` in a separate Cupel checkout. Then run the tests from the Tresor root:

```sh
	cargo build --locked -p cupel-acp --manifest-path /path/to/cupel/Cargo.toml
	CUPEL_LINEAR_TEST_ACP=/path/to/cupel/target/debug/cupel-acp \
		python3 -m unittest discover -s linear -p test_linear_agent.py -v
```

The local test uses the real ACP binary with fixture inference. It does not validate production Docker isolation, install the Linear app, or publish a live GitHub PR. Complete the private workspace smoke test and verify the host's network and filesystem isolation before enabling the pilot.
