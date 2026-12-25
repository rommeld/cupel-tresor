import base64
from contextlib import contextmanager, suppress
import fcntl
import hashlib
from pathlib import Path
import re

from linear_agent_worker import Stopped, WorkerError


INSPECTION = 'Publication needs inspection. Check the recorded fork ref and draft before any further promotion.'


def require(condition, message):
    if not condition:
        raise WorkerError(message)


def object_id(value):
    require(isinstance(value, str) and re.fullmatch(r'[0-9a-f]{40}', value), 'GitHub returned an invalid object ID.')
    return value


@contextmanager
def publication_lock(store):
    with Path(str(store.path) + '.promotion.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def schema(store):
    with store.db() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS factory_promotion (
            project TEXT NOT NULL, issue TEXT NOT NULL, run TEXT PRIMARY KEY NOT NULL,
            artifact_id TEXT NOT NULL UNIQUE, upstream TEXT NOT NULL, fork TEXT NOT NULL,
            branch TEXT NOT NULL, revision TEXT NOT NULL, ref TEXT NOT NULL,
            head TEXT, tree TEXT, url TEXT, complete INTEGER NOT NULL DEFAULT 0,
            notified INTEGER NOT NULL DEFAULT 0)''')
        if 'notified' not in {row['name'] for row in db.execute('PRAGMA table_info(factory_promotion)')}:
            db.execute('ALTER TABLE factory_promotion ADD COLUMN notified INTEGER NOT NULL DEFAULT 0')


def uncertain(store, project):
    with store.db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='factory_promotion'").fetchone():
            return set()
        return {row['issue'] for row in db.execute(
            'SELECT issue FROM factory_promotion WHERE project=? AND complete=0', (project,))}


def deliver_notices(store, board, project, issue=None):
    with store.db() as db:
        rows = db.execute('''SELECT issue, run FROM factory_promotion WHERE project=?
                             AND complete=0 AND notified=0 AND (? IS NULL OR issue=?)''',
                          (project, issue, issue)).fetchall()
    for row in rows:
        target, run = row['issue'], row['run']
        with suppress(Exception):
            board.comment(target, INSPECTION, f'status:{project}:{target}:{run}:inspection')
            store.save('UPDATE factory_promotion SET notified=1 WHERE project=? AND run=?', project, run)


def recover_notices(store, board, project):
    require(board.project == project, 'The promotion project does not match the board.')
    if not uncertain(store, project):
        return
    with publication_lock(store) as locked:
        if locked:
            schema(store)
            deliver_notices(store, board, project)


def verified_status(revision, head):
    return f'Base revision: `{revision}`\nExact head: `{head}`\nVerification: review and required checks passed.'


def publish_implementation(store, publisher, root, repo_name, repo, workspace, issue, run, expected, settings,
                           cancelled, authorize):
    from factory_verify import load

    with publication_lock(store) as locked:
        require(locked, 'Another promotion is in progress. Inspect its result before proceeding.')
        schema(store)
        verified = load(root, run, workspace, issue, repo_name, settings)
        require(verified == expected, 'The verified artifact does not match the reviewed change.')
        revision, changes, artifact = verified
        url, head = _promote(store, None, publisher, repo, workspace, issue, run, revision, changes, artifact,
                             cancelled, authorize)
        return (f'Draft PR: {url}\n{verified_status(revision, head)}\n'
                f'Isolated checks passed: {len(settings["commands"])}. CI: unknown.', url)


def promote(store, board, publisher, repo, project, issue, run, revision, changes, artifact_id, cancelled, authorize):
    require(board.project == project, 'The promotion project does not match the board.')
    with publication_lock(store) as locked:
        require(locked, 'Another promotion is in progress. Inspect its result before proceeding.')
        schema(store)
        try:
            url, _ = _promote(store, board, publisher, repo, project, issue, run, revision, changes, artifact_id,
                              cancelled, authorize)
            return url
        finally:
            with suppress(Exception):
                deliver_notices(store, board, project, issue)


def _promote(store, board, publisher, repo, project, issue, run, revision, changes, artifact_id, cancelled, authorize):
    upstream, fork, branch = (repo[key] for key in ('github', 'fork', 'branch'))
    binding = (project, issue, run, artifact_id, upstream, fork, branch, revision)
    ref = 'cupel-factory/' + hashlib.sha256(run.encode()).hexdigest()
    attempted = False

    def stop():
        if cancelled():
            raise Stopped

    def review():
        stop()
        if board is not None:
            card = board.read().get(issue)
            require(card and card['state'] == 'In Review', 'Promotion requires an issue In Review.')

    def api(target, path, body=None):
        nonlocal attempted
        stop()
        if body is not None:
            attempted = True
        token = publisher.upstream_token if target == upstream else publisher.fork_token
        try:
            return publisher.api(target, path, token, body)
        except Exception:
            raise WorkerError('GitHub did not confirm the promotion request.') from None

    def base():
        require(api(upstream, f'/git/ref/heads/{branch}')['object']['sha'] == revision,
                'The default branch no longer matches the artifact base.')

    def gate():
        review()
        base()
        try:
            require(authorize() is True, 'Promotion authorization was denied.')
        except Stopped:
            raise
        except Exception:
            raise WorkerError('Promotion authorization could not be confirmed.') from None
        base()

    def confirm_commit(head, tree):
        commit = api(fork, f'/git/commits/{head}')
        require(commit['sha'] == head and commit['tree']['sha'] == tree and
                [parent['sha'] for parent in commit['parents']] == [revision], 'GitHub commit differs from the artifact.')

    def confirm_draft(url, head, *, record=False):
        match = re.fullmatch(rf'https://github\.com/{re.escape(upstream)}/pull/([1-9][0-9]*)', url, re.I)
        require(match, 'GitHub did not return the expected draft URL.')
        if record:
            store.save('UPDATE factory_promotion SET url=? WHERE run=?', url, run)
        pr = api(upstream, f'/pulls/{match[1]}')
        require(pr['html_url'] == url and pr['draft'] is True and pr['state'] == 'open' and
                pr['head']['sha'] == head and pr['head']['ref'] == ref and
                pr['head']['repo']['full_name'].casefold() == fork.casefold() and
                pr['base']['sha'] == revision and pr['base']['ref'] == branch and
                pr['base']['repo']['full_name'].casefold() == upstream.casefold(),
                'The draft does not match the artifact head and base.')

    def tree_entries(target, sha):
        data = api(target, f'/git/trees/{sha}?recursive=1')
        require(data['sha'] == sha and data['truncated'] is False, 'GitHub did not return a complete tree.')
        rows = data['tree']
        files = {row['path']: (row['mode'], row['type'], row['sha']) for row in rows if row['type'] != 'tree'}
        dirs = {row['path'] for row in rows if row['type'] == 'tree' and row['mode'] == '040000'}
        require(len(files) + len(dirs) == len(rows) and dirs == directories(files),
                'GitHub returned a tree with unexpected directories.')
        return files

    def directories(files):
        result = set()
        for path in files:
            while '/' in path:
                path = path.rsplit('/', 1)[0]
                result.add(path)
        return result

    stop()
    require(re.fullmatch(r'[A-Za-z0-9._:-]{1,128}', artifact_id), 'Expected an opaque artifact identifier.')
    require(upstream.casefold() != fork.casefold(), 'Promotion requires a separate private fork.')
    require(not store.one('SELECT 1 FROM factory_promotion WHERE issue=? AND complete=0', issue),
            'Unresolved promotion. Inspect the stored fork ref and draft before proceeding.')
    prior = store.one('SELECT * FROM factory_promotion WHERE run=? OR artifact_id=?', run, artifact_id)
    if prior:
        require(tuple(prior[key] for key in ('project', 'issue', 'run', 'artifact_id', 'upstream', 'fork', 'branch',
                                            'revision')) == binding, 'The run or artifact is already bound to another promotion.')
        gate()
        confirm_commit(prior['head'], prior['tree'])
        confirm_draft(prior['url'], prior['head'])
        gate()
        return prior['url'], prior['head']

    info = api(fork, '')
    require(info['fork'] is True and info['private'] is True and
            info['parent']['full_name'].casefold() == upstream.casefold(), 'Promotion requires the private fork of the target.')
    info = api(upstream, '')
    require(info['private'] is True and info['default_branch'] == branch, 'Promotion requires the private default branch.')
    commit = api(upstream, f'/git/commits/{revision}')
    require(commit['sha'] == revision, 'GitHub did not confirm the artifact base commit.')
    original = object_id(commit['tree']['sha'])
    expected = tree_entries(upstream, original)
    changes = tuple(changes)
    require(changes, 'The artifact contains no changes.')
    require(store.save('''INSERT INTO factory_promotion(project,issue,run,artifact_id,upstream,fork,branch,revision,ref)
                          VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING''', *binding, ref) == 1,
            'The run or artifact already has a promotion. Inspect it before proceeding.')
    try:
        gate()
        entries = []
        for path, mode, content in changes:
            sha = None
            if content is None:
                del expected[path]
            else:
                sha = hashlib.sha1(f'blob {len(content)}\0'.encode() + content, usedforsecurity=False).hexdigest()
                expected[path] = (mode, 'blob', sha)
                blob = api(fork, '/git/blobs', {'content': base64.b64encode(content).decode(), 'encoding': 'base64'})
                require(blob['sha'] == sha, 'GitHub returned a different blob.')
            entries.append(dict(path=path, mode=mode, type='blob', sha=sha))
        tree = object_id(api(fork, '/git/trees', {'base_tree': original, 'tree': entries})['sha'])
        require(tree_entries(fork, tree) == expected, 'GitHub tree differs from the exact artifact.')
        head = object_id(api(fork, '/git/commits', {'message': 'Promote reviewed Cupel artifact', 'parents': [revision],
                                                   'tree': tree})['sha'])
        confirm_commit(head, tree)
        store.save('UPDATE factory_promotion SET head=?, tree=? WHERE run=?', head, tree, run)
        gate()
        api(fork, '/git/refs', {'ref': f'refs/heads/{ref}', 'sha': head})
        gate()
        require(api(fork, f'/git/ref/heads/{ref}')['object']['sha'] == head, 'The new fork ref does not match the artifact.')
        base()
        pr = api(upstream, '/pulls', {'title': 'Cupel: promote reviewed artifact', 'draft': True, 'base': branch,
                                     'head': f'{fork.split("/")[0]}:{ref}', 'head_repo': fork.split('/')[1],
                                     'maintainer_can_modify': False})
        url = pr['html_url']
        confirm_draft(url, head, record=True)
        gate()
        stop()
        if board is not None:
            try:
                board.comment(issue, f'Draft PR: {url}\n{verified_status(revision, head)}',
                              f'status:{project}:{issue}:{run}:promotion')
            except Exception:
                raise WorkerError('Linear did not confirm the promotion comment.') from None
        store.save('UPDATE factory_promotion SET complete=1 WHERE run=?', run)
        return url, head
    except Stopped:
        raise
    except WorkerError:
        raise
    except Exception:
        raise WorkerError('Promotion did not complete. Inspect the recorded state before proceeding.') from None
    finally:
        if not attempted:
            store.save('DELETE FROM factory_promotion WHERE run=?', run)
