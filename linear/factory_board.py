"""Synchronous Linear board scoped to one workspace, project and team."""

from datetime import datetime
from functools import wraps
from math import isfinite
import re
from uuid import NAMESPACE_URL, UUID, uuid5

from linear_agent_worker import WorkerError


SCOPE = "id team { id } project { id }"
ISSUE = SCOPE + """ identifier title description priority state { id name }
    projectMilestone { id } parent { id } assignee { id } delegate { id } """
PAGE = "pageInfo { hasNextPage endCursor }"
COMMENT = 'id body createdAt'
RELATION = 'id type issue { id }'
ISSUE_PAGE = ISSUE + f'''url comments(first:5) {{ nodes {{ {COMMENT} }} {PAGE} }}
    inverseRelations(first:5) {{ nodes {{ {RELATION} }} {PAGE} }}'''


def require(condition, message="Linear returned invalid board data."):
    if not condition:
        raise WorkerError(message)


def uid(value):
    canonical = str(UUID(value)) if isinstance(value, str) else None
    require(canonical is not None and value.lower() == canonical, "Expected a Linear UUID.")
    return canonical


def ref(node):
    return None if node is None else uid(node["id"])


def text(value):
    require(isinstance(value, str))
    return value


def priority_value(value):
    require(type(value) is int and 0 <= value <= 4, "Invalid Linear priority.")
    return value


def issue_link(identifier, url):
    if not re.fullmatch(r'[A-Z][A-Z0-9]{0,31}-[1-9][0-9]{0,11}', identifier) or not isinstance(url, str):
        return None
    match = re.fullmatch(rf'(https://linear\.app/[a-zA-Z0-9_-]+/issue/{identifier})(?:/[^/?#]+)?', url)
    return match[1] if match else None


def checked(method):
    @wraps(method)
    def call(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except WorkerError:
            raise
        except Exception as error:
            raise WorkerError(f"Linear board operation failed ({method.__name__}).") from error
    return call


def pages(fetch):
    cursor, cursors, ids = None, set(), set()
    while True:
        page = fetch(cursor)
        nodes, info = page["nodes"], page["pageInfo"]
        more = info["hasNextPage"]
        require(isinstance(nodes, list) and type(more) is bool)
        for node in nodes:
            identifier = ref(node)
            require(identifier is not None and identifier not in ids, "Invalid Linear page nodes.")
            ids.add(identifier)
            yield node
        if not more:
            return
        cursor = text(info["endCursor"])
        require(cursor and cursor not in cursors, "Invalid Linear pagination cursor.")
        cursors.add(cursor)


class Board:
    @checked
    def __init__(self, linear):
        self.linear = linear
        self.workspace, self.team, self.project = (uid(linear.config[k]) for k in ("workspace", "team", "project"))
        self.milestones = []
        self.issue_links = {}

    def _graph(self, token, query, **variables):
        data = self.linear.graph(query, variables, token)
        require(isinstance(data, dict) and not data.get("errors"), "Linear rejected the board request.")
        return data

    def _token(self):
        # Pin the verified token for this operation, including every page and write.
        token = self.linear.token()
        installation = self.linear.store.one("SELECT workspace, app FROM installation WHERE singleton=1")
        require(installation and uid(installation["workspace"]) == self.workspace,
                "Linear board installation is not in the configured workspace.")
        viewer = self._graph(token, "query BoardViewer { viewer { id app organization { id } } }")["viewer"]
        require(viewer["app"] is True and ref(viewer) == uid(installation["app"])
                and ref(viewer["organization"]) == self.workspace, "Linear board viewer does not match the installation.")
        return token

    def _scope(self, issue, identifier=None):
        actual = ref(issue)
        require(actual is not None and (identifier is None or actual == identifier)
                and ref(issue["team"]) == self.team and ref(issue["project"]) == self.project,
                "Linear issue is outside the configured board.")
        return issue

    def _issue(self, token, identifier, *, optional=False):
        # Use a filtered connection for existence checks: GraphQL errors never mean absent.
        data = self._graph(token, f"""query BoardIssue($id: ID!) {{
            issues(first:2, filter:{{id:{{eq:$id}}}}) {{ nodes {{ {SCOPE} parent {{ id }} state {{ id name }} }} {PAGE} }}
        }}""", id=identifier)["issues"]
        nodes = data["nodes"]
        require(isinstance(nodes, list) and len(nodes) <= 1 and data["pageInfo"]["hasNextPage"] is False)
        return self._scope(nodes[0], identifier) if nodes or not optional else None

    def _project_nodes(self, token, field, selection, *, issues=False):
        team_arg = ", $team: ID!" if issues else ""
        issue_filter = ", filter:{team:{id:{eq:$team}}}" if issues else ""
        size = 25 if issues else 100
        variables = {"id": self.project, **({"team": self.team} if issues else {})}

        def fetch(cursor):
            project = self._graph(token, f"""query BoardProject($id: String!, $after: String{team_arg}) {{
                project(id:$id) {{ id {field}(first:{size}, after:$after{issue_filter}) {{ nodes {{ {selection} }} {PAGE} }} }}
            }}""", after=cursor, **variables)["project"]
            require(ref(project) == self.project, "Linear did not confirm the configured project.")
            return project[field]

        return pages(fetch)

    def _issue_nodes(self, token, identifier, field, selection, first=None):
        def fetch(cursor):
            if cursor is None and first is not None:
                return first
            issue = self._graph(token, f"""query BoardIssuePage($id: String!, $after: String) {{
                issue(id:$id) {{ {SCOPE} {field}(first:100, after:$after) {{ nodes {{ {selection} }} {PAGE} }} }}
            }}""", id=identifier, after=cursor)["issue"]
            return self._scope(issue, identifier)[field]

        return pages(fetch)

    def _state(self, token, name):
        def fetch(cursor):
            team = self._graph(token, f"""query BoardStates($id: String!, $after: String) {{
                team(id:$id) {{ id states(first:100, after:$after) {{ nodes {{ id name }} {PAGE} }} }}
            }}""", id=self.team, after=cursor)["team"]
            require(ref(team) == self.team, "Linear did not confirm the configured team.")
            return team["states"]

        matches = [ref(state) for state in pages(fetch) if text(state["name"]) == name]
        require(len(matches) == 1, "Linear workflow state is missing or ambiguous.")
        return matches[0]

    def _blockers(self, token, identifier, first=None):
        result = []
        for row in self._issue_nodes(token, identifier, "inverseRelations", RELATION, first):
            if text(row["type"]) == "blocks":
                blocker = ref(row["issue"])
                require(blocker is not None)
                result.append(blocker)
        return list(dict.fromkeys(result))

    @checked
    def read(self):
        token = self._token()
        milestones = []
        for node in self._project_nodes(token, "projectMilestones", "id sortOrder"):
            order = node["sortOrder"]
            require(type(order) in (int, float) and isfinite(order))
            milestones.append((order, ref(node)))
        result, links = {}, {}
        for issue in self._project_nodes(token, "issues", ISSUE_PAGE, issues=True):
            self._scope(issue)
            identifier = ref(issue)
            comments = []
            for row in self._issue_nodes(token, identifier, "comments", COMMENT, issue['comments']):
                date = datetime.fromisoformat(text(row["createdAt"]).replace("Z", "+00:00"))
                require(date.tzinfo is not None)
                comments.append((date, ref(row), text(row["body"])))
            description = issue["description"]
            result[identifier] = dict(
                id=identifier, identifier=text(issue["identifier"]), title=text(issue["title"]),
                description=None if description is None else text(description), state=text(issue["state"]["name"]),
                priority=priority_value(issue["priority"]), milestone=ref(issue["projectMilestone"]),
                parent=ref(issue["parent"]), blockers=self._blockers(token, identifier, issue['inverseRelations']),
                comments=[body for _, _, body in sorted(comments)],
                assignee=ref(issue["assignee"]), delegate=ref(issue["delegate"]),
            )
            if link := issue_link(result[identifier]['identifier'], issue.get('url')):
                links[identifier] = link
        self.milestones = [identifier for _, identifier in sorted(milestones)]
        self.issue_links = links
        return result

    def _mutate(self, token, query, field, variables, confirmed):
        try:
            require(self._graph(token, query, **variables)[field]["success"] is True,
                    "Linear did not confirm the board write.")
        except Exception as error:
            # Never send a second mutation here. The first can have committed.
            if not confirmed():
                raise WorkerError("Linear did not confirm the board write.") from error

    @checked
    def project_update(self, body, key, *, health):
        config = self.linear.config
        require(config.get('factory', {}).get('project_updates') is True
                and uid(config['project']) == self.project and uid(config['team']) == self.team,
                'Project updates are not enabled for this board.')
        require(health in ('onTrack', 'atRisk'), 'Invalid project update health.')
        body = text(body)
        update_id = str(uuid5(NAMESPACE_URL, f'cupel:project-update:{self.project}:' + text(key)))
        token = self._token()
        teams = list(self._project_nodes(token, 'teams', 'id private'))
        require(len(teams) == 1 and ref(teams[0]) == self.team and teams[0]['private'] is True,
                'Project updates require the configured private team only.')

        def confirmed():
            for update in self._project_nodes(token, 'projectUpdates', 'id body'):
                if ref(update) == update_id:
                    require(update['body'] == body, 'Project update key already has a different body.')
                    return True
            return False

        if not confirmed():
            self._mutate(token, '''mutation BoardProjectUpdate($input: ProjectUpdateCreateInput!) {
                projectUpdateCreate(input:$input) { success }
            }''', 'projectUpdateCreate', {'input': {'id': update_id, 'projectId': self.project,
                                                   'body': body, 'health': health}}, confirmed)

    @checked
    def comment(self, issue_id, body, key):
        identifier, body = uid(issue_id), text(body)
        comment_id = str(uuid5(NAMESPACE_URL, "cupel:factory-board:comment:" + text(key)))
        token = self._token()

        def confirmed():
            for row in self._issue_nodes(token, identifier, "comments", "id body"):
                if ref(row) == comment_id:
                    require(text(row["body"]) == body, "Linear comment key already has a different body.")
                    return True
            return False

        if not confirmed():
            self._mutate(token, """mutation BoardComment($input: CommentCreateInput!) {
                commentCreate(input:$input) { success }
            }""", "commentCreate", {"input": {"id": comment_id, "issueId": identifier, "body": body}}, confirmed)

    @checked
    def transition(self, issue_id, expected_state, new_state):
        identifier, expected_state, new_state = uid(issue_id), text(expected_state), text(new_state)
        token = self._token()
        target = self._state(token, new_state)
        # Linear's update has no expected-state parameter. Check immediately before
        # writing only stateId; neither this nor recovery overwrites other fields.
        current = self._issue(token, identifier)["state"]
        if ref(current) == target:
            return
        require(text(current["name"]) == expected_state and ref(current) is not None,
                "Linear issue state changed since it was read.")
        self._mutate(token, """mutation BoardTransition($id: String!, $input: IssueUpdateInput!) {
            issueUpdate(id:$id, input:$input) { success }
        }""", "issueUpdate", {"id": identifier, "input": {"stateId": target}},
            lambda: ref(self._issue(token, identifier)["state"]) == target)

    @checked
    def create(self, issue_id, title, description, parent, milestone, priority):
        identifier, parent = uid(issue_id), uid(parent)
        require(identifier != parent, "A Linear issue cannot be its own parent.")
        milestone = None if milestone is None else uid(milestone)
        inputs = dict(id=identifier, title=text(title), description=None if description is None else text(description),
                      parentId=parent, projectId=self.project, teamId=self.team, priority=priority_value(priority))
        token = self._token()

        def confirmed():
            issue = self._issue(token, identifier, optional=True)
            self._issue(token, parent)
            if issue is None:
                return False
            require(ref(issue["parent"]) == parent, "Linear child UUID is already in use.")
            return True

        if confirmed():
            return
        if milestone is not None:
            require(milestone in {ref(n) for n in self._project_nodes(token, "projectMilestones", "id")},
                    "Linear milestone is outside the configured project.")
            inputs["projectMilestoneId"] = milestone
        inputs["stateId"] = self._state(token, "Backlog")
        if not confirmed():
            self._mutate(token, """mutation BoardCreate($input: IssueCreateInput!) {
                issueCreate(input:$input) { success }
            }""", "issueCreate", {"input": inputs}, confirmed)

    @checked
    def block(self, issue_id, blocker_id):
        identifier, blocker = uid(issue_id), uid(blocker_id)
        require(identifier != blocker, "A Linear issue cannot block itself.")
        token = self._token()

        def confirmed():
            blockers = self._blockers(token, identifier)
            self._issue(token, blocker)
            return blocker in blockers

        if not confirmed():
            self._mutate(token, """mutation BoardBlock($input: IssueRelationCreateInput!) {
                issueRelationCreate(input:$input) { success }
            }""", "issueRelationCreate", {"input": {"issueId": blocker, "relatedIssueId": identifier,
                                                       "type": "blocks"}}, confirmed)
