# cupel tresor

Tresor runs the private **Cupel** app for Linear. The bridge receives mentions and delegations from Linear and starts `cupel-acp` in an isolated worker. This is separate from the Linear MCP connection in the Cupel CLI.

## Use Cupel in Linear

1. Once your workspace admin installs the app, mention `@Cupel` in an issue comment or delegate the issue to Cupel. Delegation leaves the human assignee in place.
2. Ask a question about a repository configured for the pilot. For example: `@Cupel Where is the retry timeout configured?` If Cupel asks you to choose a repository, reply with `/repo team/code`, replacing `team/code` with an allowed repository. You don't need to repeat the question.
3. Keep follow-up questions in the same agent session. Use **Stop** in Linear to cancel active work.

Cupel reads repositories by default. If your operator enables draft PR publishing and authorizes you, delegate the issue to Cupel and send `/implement team/code <task>` in the agent session. Cupel links the draft PR for review. It does not merge or write to the upstream default branch.

## Set up the private pilot

Follow the [Linear bridge setup guide](linear/README.md) to build the ACP worker image, configure the repository allowlist and inference gateway, register the private Linear app, and configure the public HTTPS webhook.

Once the bridge is configured, run these commands from the Tresor root in separate terminals:

```sh
	python3 linear/linear_agent.py /srv/cupel/bridge.json serve
	python3 linear/linear_agent.py /srv/cupel/bridge.json authorize
```

Open the one-use URL printed by `authorize` as the pilot workspace admin. Keep credentials in private files on the bridge host, not in this repository or in the ACP worker. The setup guide also covers the local smoke test and the live checks to run before enabling draft PRs.
