# Cupel Tresor

Cupel Tresor coordinates a team of [Cupel](https://github.com/rommeld/cupel) agents through Linear. Give the lead a goal, review the proposed tasks, then watch workers report progress on their issues. People keep their assignments and decide what ships.

## Try a shift in one command

Run this from the repository root with Python 3.11 or newer. No account, model, or Docker installation is needed.

```sh
python3 linear/demo.py
```

The **Night Sky** demo uses the real scheduler with a simulated board and workers. Two workers check a star catalog and map legend in parallel. The map check waits until a simulated human approves both results. Look for `Needs review: SKY-3` at the end.

## How it works

```mermaid
flowchart LR
    Goal[Linear goal] --> Lead[Grandmaster]
    Lead -->|Approved work| A[Worker A]
    Lead -->|Approved work| B[Worker B]
    A --> Review[Independent patch review]
    B --> Review
    Review --> Human[Human decision]
    A --> Reporter[Tresor reporter]
    B --> Reporter
    Reporter -->|Progress and handoffs| Goal
```

The bridge owns credentials and runs `cupel-acp` in isolated workers. A single lead reserves tasks in SQLite. The shared reporter posts to the configured project and retries pending comments after a restart. This is separate from the Linear MCP connection in the Cupel CLI.

**Pilot status:** The scheduler and bridge have local test coverage. The complete live workflow still needs a supervised trial. See the [roadmap and first shift report](PROGRESS.md) or [run a shift on your project](linear/factory.md).

## Use Cupel in Linear

1. Once your workspace admin installs the app, mention `@Cupel` in an issue comment or delegate the issue to Cupel. Delegation leaves the human assignee in place.
2. Ask a question about a repository configured for the pilot. For example: `@Cupel Where is the retry timeout configured?` If Cupel asks you to choose a repository, reply with `/repo team/code`, replacing `team/code` with an allowed repository. You don't need to repeat the question.
3. Keep follow-up questions in the same agent session. Use **Stop** in Linear to cancel active work.

Cupel reads repositories by default. If your operator enables draft PR publishing and authorizes you, delegate the issue to Cupel and send `/implement team/code <task>` in the agent session. Cupel links the draft PR for review. It does not merge or write to the upstream default branch.

## Coordinate a factory shift

Follow the [factory runbook](linear/factory.md) to preview a queue, approve a plan, or start a bounded group of workers. The shared reporter posts claims, progress, blockers, and results on the approved Linear issues. The goal issue shows what is active and what needs review. Workers never receive the app token.

## Set up the private pilot

Follow the [Linear bridge setup guide](linear/README.md) to build the ACP worker image, configure the repository allowlist and inference gateway, register the private Linear app, and configure the public HTTPS webhook.

Once the bridge is configured, run these commands from the Tresor root in separate terminals:

```sh
	python3 linear/linear_agent.py /srv/cupel/bridge.json serve
	python3 linear/linear_agent.py /srv/cupel/bridge.json authorize
```

Open the one-use URL printed by `authorize` as the pilot workspace admin. Keep credentials in private files on the bridge host, not in this repository or in the ACP worker. The setup guide also covers the local smoke test and the live checks to run before enabling draft PRs.
