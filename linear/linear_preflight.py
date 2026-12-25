"""Check the private Cupel installation from the bridge host, without writing to Linear."""

import argparse
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
import urllib.error

from linear_agent import ID, REPO, Linear, LinearGraphError
from linear_agent_worker import git


SCOPE = ("repository", "installation", "team", "project")
READS = SCOPE + ("milestones", "issues", "blockers", "comments")
SMOKE = ("start sessions (mention or delegation)", "post updates (session activities)", "human assignment")


class CheckFailure(Exception):
    def __init__(self, status, detail):
        self.status, self.detail = status, detail


def require(condition, detail, status="missing"):
    if not condition:
        raise CheckFailure(status, detail)


def repository(config):
    name = config.get("preflight_repository")
    repos = config.get("repositories")
    require(isinstance(name, str) and REPO.fullmatch(name) and name.split("/")[1] not in (".", "..")
            and isinstance(repos, dict) and name in repos, "Select a repository from the bridge allowlist.")
    repo = repos[name]
    require(isinstance(repo, dict) and isinstance(repo.get("mirror"), str)
            and isinstance(repo.get("branch"), str) and re.fullmatch(r"[a-zA-Z0-9_-]+", repo["branch"]),
            "Set a local mirror and a valid branch for the allowlisted repository.")
    try:
        mirror = Path(repo["mirror"]).resolve(strict=True)
        require(git(mirror, "rev-parse", "--is-bare-repository").strip() == b"true",
                "The configured mirror is not bare.")
        git(mirror, "rev-parse", "--verify", f'refs/heads/{repo["branch"]}^{{commit}}')
    except (FileNotFoundError, subprocess.CalledProcessError):
        raise CheckFailure("missing", "The local mirror or branch is unavailable.") from None


def issue_scope(issue, team, project):
    require(issue and (issue.get("team") or {}).get("id") == team
            and (issue.get("project") or {}).get("id") == project,
            "The issue is not visible in the configured team and project.")
    return issue


def inspect(config, sample_issue, smoke, graph, read_session):
    results = dict.fromkeys(READS + SMOKE, ("unverified", "Not checked."))
    for action in ("post issue comments", "change issue state", "create issues", "link blockers"):
        results[action] = "unverified", "Factory write. Read-only preflight does not exercise this grant."
    for action in ("post project updates", "start sessions (direct app command)"):
        results[action] = "unsupported", "The bridge does not implement this action. App grant not tested."

    def check(name, run, observed):
        try:
            value = run()
        except CheckFailure as error:
            results[name] = error.status, error.detail
        except LinearGraphError as error:
            results[name] = (("missing", "Linear reported access denied or not found.") if error.denied
                             else ("unverified", "The GraphQL request failed without a confirmed access denial."))
        except urllib.error.HTTPError as error:
            results[name] = (("missing", "Linear reported access denied or not found.")
                             if error.code in (401, 403, 404) else ("unverified", "The Linear request failed."))
        except (OSError, http.client.HTTPException, sqlite3.Error, ValueError, KeyError, TypeError,
                AttributeError, subprocess.TimeoutExpired):
            results[name] = "unverified", "Could not complete the check. No access conclusion."
        else:
            results[name] = "observed", observed
            return value

    check("repository", lambda: repository(config), "Allowlisted local bare mirror and branch are readable.")
    if results["repository"][0] != "observed":
        return results

    workspace, team, project = (config[key] for key in ("workspace", "team", "project"))

    def installation():
        root = Path(config["state"]).resolve()
        path = root / "bridge.sqlite3"
        require(path.is_file(), "No bridge installation database exists in the state directory.")
        info = root.stat()
        require(info.st_uid == os.getuid() and not info.st_mode & 0o077,
                "Use the operator account and its private state directory.")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            bindings = db.execute("SELECT workspace FROM workspace_binding UNION SELECT workspace FROM installation")
            require(all(row[0] == workspace for row in bindings), "The state belongs to another workspace.")
            row = db.execute("SELECT app, token FROM installation WHERE singleton=1").fetchone()
        require(row, "No private app installation is stored. CLI MCP access does not count.")
        app, token_json = row
        token = json.loads(token_json)
        require(token["expires"] > time.time() and token.get("access_token"),
                "The stored access token is expired or unavailable. Preflight does not refresh it.", "unverified")
        access = token["access_token"]

        def query(document, **variables):
            return graph("query " + document, variables, access)

        viewer = query("PreflightViewer { viewer { id app organization { id } } }")["viewer"]
        require(viewer and (viewer.get("organization") or {}).get("id") == workspace,
                "The app token did not confirm the configured workspace.")
        require(viewer.get("app") is True and viewer.get("id") == app and ID.fullmatch(app),
                "The token did not confirm the stored app actor.")
        return query, app, path

    installed = check("installation", installation, "Stored private app actor matches the workspace and live viewer.")
    if not installed:
        return results
    query, app, path = installed

    def read_team():
        item = query("PreflightTeam($id: String!) { team(id:$id) { id } }", id=team)["team"]
        require(item and item["id"] == team, "The configured team is not visible.")

    def read_project():
        item = query("""PreflightProject($id: String!) { project(id:$id) {
            id teams(first:50) { nodes { id } pageInfo { hasNextPage } }
        } }""", id=project)["project"]
        require(item and item["id"] == project, "The configured project is not visible.")
        teams = item["teams"]
        if not any(node["id"] == team for node in teams["nodes"]):
            if teams["pageInfo"]["hasNextPage"]:
                raise CheckFailure("unverified", "The team was not among the first 50 visible project teams.")
            raise CheckFailure("missing", "The configured team is not visible on the project.")

    check("team", read_team, "The configured team is visible.")
    check("project", read_project, "The configured project is visible and includes the team.")
    if any(results[name][0] != "observed" for name in SCOPE):
        return results

    def read_milestones():
        item = query("""PreflightMilestones($id: String!) { project(id:$id) {
            projectMilestones(first:1) { nodes { id } }
        } }""", id=project)["project"]
        require(item, "The project is no longer visible.")
        require(item["projectMilestones"]["nodes"], "No visible milestone to sample.", "unverified")

    def read_issues():
        if sample_issue:
            return read_issue_fields("PreflightSampleIssue", "", sample_issue)["id"]
        issues = query("""PreflightIssues($team: ID!, $project: ID!) {
            issues(first:1, filter:{team:{id:{eq:$team}},project:{id:{eq:$project}}}) {
                nodes { id team { id } project { id } }
            }
        }""", team=team, project=project)["issues"]["nodes"]
        require(issues, "No visible issue to sample in the team and project.", "unverified")
        return issue_scope(issues[0], team, project)["id"]

    def read_issue_fields(operation, fields, sample):
        issue = issue_scope(query(f"""{operation}($id: String!) {{ issue(id:$id) {{
            id team {{ id }} project {{ id }} {fields}
        }} }}""", id=sample)["issue"], team, project)
        require(issue["id"] == sample, "The response did not match the requested issue.", "unverified")
        return issue

    def read_blockers():
        issue = read_issue_fields("PreflightBlockers", """relations(first:10) { nodes { type } }
            inverseRelations(first:10) { nodes { type } }""", sample)
        relations = issue["relations"]["nodes"] + issue["inverseRelations"]["nodes"]
        require(any(node["type"] == "blocks" for node in relations),
                "No blocker relation among the first ten relations in each direction.", "unverified")

    def read_comments():
        issue = read_issue_fields("PreflightComments", "comments(first:1) { nodes { id } }", sample)
        require(issue["comments"]["nodes"], "No visible comment on the sampled issue.", "unverified")

    check("milestones", read_milestones, "The app read a project milestone.")
    sample = check("issues", read_issues, "The app read an issue in the configured team and project.")
    if sample:
        check("blockers", read_blockers, "The app read both relation connections and saw a blocker relation.")
        check("comments", read_comments, "The app read a comment ID on the sampled issue.")

    if smoke:
        def assignee():
            issue = read_issue_fields("PreflightScratch", "assignee { id app }", config["scratch_issue"])
            owner = issue["assignee"]
            require(owner and owner.get("app") is False and owner.get("id") != app and ID.fullmatch(owner["id"]),
                    "The scratch issue does not have a confirmed human assignee.")
            return owner["id"]

        def start_session():
            require(config.get("pr_enabled") is False, "Set pr_enabled to false before the scratch smoke test.")
            before = assignee()
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                baseline = db.execute("SELECT COALESCE(MAX(seq),0) FROM event").fetchone()[0]
                try:
                    sid = read_session("On the approved scratch issue, mention @Cupel or delegate to Cupel.\n"
                                       "Do not change the assignee. Wait for the acknowledgement.\n"
                                       "Enter the new session UUID from the runbook query: ").strip().lower()
                except EOFError:
                    raise CheckFailure("unverified", "No session UUID was supplied.") from None
                require(ID.fullmatch(sid), "A session UUID is required.", "unverified")
                event = db.execute("""SELECT ack FROM event WHERE session=? AND seq>? AND action='created'
                                    AND acknowledged=1""", (sid, baseline)).fetchone()
            require(event and event[0], "No fresh, acknowledged creation webhook for this session.", "unverified")
            session = query("""PreflightSession($id: String!) { agentSession(id:$id) {
                id appUser { id } issue { id }
            } }""", id=sid)["agentSession"]
            require(session and session["id"] == sid and (session.get("issue") or {}).get("id") == config["scratch_issue"]
                    and (session.get("appUser") or {}).get("id") == app,
                    "The session did not match the approved scratch issue and app actor.")
            return before, sid, event[0]

        def confirm_activity():
            activity = query("""PreflightActivity($id: String!) { agentActivity(id:$id) {
                id user { id } agentSession { id }
            } }""", id=ack)["agentActivity"]
            require(activity and activity["id"] == ack and (activity.get("user") or {}).get("id") == app
                    and (activity.get("agentSession") or {}).get("id") == sid,
                    "The acknowledgement did not confirm the app actor as author.")

        def confirm_assignment():
            require(assignee() == before, "The human assignee differs from the baseline.")

        session = check(SMOKE[0], start_session, "The bridge acknowledged a new session for the scratch issue and app.")
        if session:
            before, sid, ack = session
            check(SMOKE[1], confirm_activity, "Linear attributes the acknowledgement to the installed app actor.")
            check(SMOKE[2], confirm_assignment, "The same human was assigned before and after the acknowledgement.")

    return results


def main(argv=None, *, graph=Linear.graph, read_session=input, output=print):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--sample-issue", metavar="UUID", help="read a known issue in the configured team and project")
    parser.add_argument("--smoke", action="store_true", help="verify a human-triggered session on the approved scratch issue")
    args = parser.parse_args(argv)
    if args.sample_issue is not None and not ID.fullmatch(args.sample_issue):
        parser.error("--sample-issue requires an issue UUID")
    try:
        config = json.loads(args.config.read_text())
        if not isinstance(config["state"], str) or not config["state"]:
            raise ValueError
        for key in ("workspace", "team", "project") + (("scratch_issue",) if args.smoke else ()):
            if not isinstance(config[key], str) or not ID.fullmatch(config[key]):
                raise ValueError
            config[key] = config[key].lower()
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("set state and workspace, team, and project UUIDs in the bridge config; --smoke also requires scratch_issue")
    results = inspect(config, args.sample_issue.lower() if args.sample_issue else None, args.smoke, graph, read_session)
    for name, (status, detail) in results.items():
        output(f"{name}: {status} | {detail}")
    required = READS + (SMOKE if args.smoke else ())
    return int(any(results[name][0] != "observed" for name in required))


if __name__ == "__main__":
    raise SystemExit(main())
