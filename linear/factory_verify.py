"""Host-side verification and storage of factory patches."""

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import stat
import subprocess
import tempfile
import time
import uuid

from linear_agent_worker import ReviewResult, WorkerError, files_at, git, snapshot


DOCKER = 'docker'
MODES = {'100644', '100755'}
PROTECTED = {'.git', '.github', '.cupel', '.gitmodules', '.gitattributes'}
LIMIT = 8 * 1024 * 1024


def require(condition):
    if not condition:
        raise WorkerError('Invalid patch verification input or artifact.')


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def policy(settings):
    require(isinstance(settings, dict) and {'image', 'commands', 'timeout'} <= settings.keys())
    image, commands, timeout = (settings[k] for k in ('image', 'commands', 'timeout'))
    require(re.fullmatch(r'(?:[\w][\w./:@-]*@)?sha256:[0-9a-f]{64}', image, re.ASCII))
    require(type(timeout) in (int, float) and 0 < timeout <= 600)
    require(isinstance(commands, list) and 0 < len(commands) <= 20)
    for argv in commands:
        require(isinstance(argv, list) and 0 < len(argv) <= 64 and argv[0])
        require(all(isinstance(arg, str) and len(arg) <= 4096 and '\0' not in arg for arg in argv))
    return {'image': image, 'commands': [argv[:] for argv in commands], 'timeout': timeout}


def entries(changes):
    require(isinstance(changes, list) and 0 < len(changes) <= 50)
    seen, result, size = set(), [], 0
    for name, mode, content in changes:
        require(isinstance(name, str) and 0 < len(name) <= 4096 and
                all(32 <= ord(char) <= 126 for char in name))
        path = PurePosixPath(name)
        require(path.parts and not path.is_absolute() and path.as_posix() == name and
                not any(part.casefold() in PROTECTED | {'..'} for part in path.parts))
        require(name not in seen and mode in MODES and (content is None or type(content) is bytes))
        size += len(content) if content is not None else 0
        require(size <= 2 * 1024 * 1024)
        seen.add(name)
        result.append((name, mode, content))
    return result


def materialize(mirror, revision, checkout, changes):
    require(re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', revision) and
            git(mirror, 'rev-parse', '--verify', f'{revision}^{{commit}}').strip() == revision.encode())
    snapshot(mirror, revision, checkout)
    base = files_at(checkout)
    tracked = git(mirror, 'ls-tree', '-r', '-z', revision).split(b'\0')[:-1]
    require(len(base) == len(tracked))
    for entry in tracked:
        header, name = entry.split(b'\t', 1)
        mode, kind, oid = header.split()
        path, actual_mode = base[os.fsdecode(name)]
        require(kind == b'blob' and mode == actual_mode.encode())
        content = path.read_bytes()
        digest = hashlib.new('sha1' if len(oid) == 40 else 'sha256', f'blob {len(content)}\0'.encode())
        digest.update(content)
        require(digest.hexdigest().encode() == oid)
    for name, mode, content in changes:
        if content is None:
            path, old_mode = base[name]
            require(old_mode == mode)
            path.unlink()
            for parent in path.parents:
                if parent == checkout or any(parent.iterdir()):
                    break
                parent.rmdir()
    for name, mode, content in changes:
        if content is not None:
            path = checkout / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            path.chmod(int(mode, 8) & 0o777)
    checkout.chmod(0o755)
    for path in checkout.rglob('*'):
        if path.is_dir():
            path.chmod(0o755)
        else:
            path.chmod(0o755 if path.stat().st_mode & 0o111 else 0o644)


def active(cancelled):
    if cancelled():
        raise WorkerError('Patch verification was cancelled.')


def check(checkout, settings, argv, cancelled):
    active(cancelled)
    container = f'cupel-verify-{uuid.uuid4().hex}'
    env = {'PATH': os.defpath, 'HOME': str(checkout.parent),
           'DOCKER_CONFIG': str(checkout.parent / 'docker-config')}
    io = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    cmd = [DOCKER, 'run', '--pull=never', '--rm', '--name', container, '--network=none',
           '--user=65534:65534', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
           '--pids-limit=64', '--memory=768m', '--memory-swap=768m', '--cpus=1', '--log-driver=none',
           '--tmpfs', '/tmp:rw,nosuid,nodev,size=128m', '--env', 'HOME=/tmp', '--workdir', '/repo',
           '--mount', f'type=bind,src={checkout},dst=/repo,readonly', '--entrypoint', argv[0],
           settings['image'], *argv[1:]]
    with subprocess.Popen(cmd, **io) as proc:
        finished = False
        try:
            deadline = time.monotonic() + settings['timeout']
            while True:
                active(cancelled)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise WorkerError('Patch verification did not pass: timeout.')
                try:
                    status = proc.wait(timeout=min(0.1, remaining))
                except subprocess.TimeoutExpired:
                    continue
                if status != 0:
                    raise WorkerError(f'Patch verification did not pass: exit {status}.')
                finished = True
                return {'argv': argv, 'exit': status, 'timed_out': False}
        finally:
            if not finished:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                subprocess.run([DOCKER, 'rm', '-f', container], timeout=5, **io)


def private_read(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as file:
        info = os.fstat(file.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
                not info.st_mode & 0o277 and info.st_size <= limit)
        data = file.read(limit + 1)
        require(len(data) <= limit)
        return data


def seal(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent) as file:
        file.write(content)
        file.flush()
        os.fchmod(file.fileno(), 0o400)
        os.fsync(file.fileno())
        os.link(file.name, path)


def location(root, identity, create=False):
    require(all(isinstance(value, str) and 0 < len(value) <= 512 for value in identity))
    directory = Path(root) / 'verified'
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077)
    key_path = directory / '.key'
    try:
        key = private_read(key_path, 32)
    except FileNotFoundError:
        if not create:
            raise
        try:
            seal(key_path, secrets.token_bytes(32))
        except FileExistsError:
            pass
        key = private_read(key_path, 32)
    require(len(key) == 32)
    return directory / hashlib.sha256(encode(identity[0])).hexdigest(), key


def verify(root, run, project, issue, repo_name, repo, revision, changes, review, settings, cancelled):
    try:
        active(cancelled)
        identity = [run, project, issue, repo_name]
        settings, changes = policy(settings), entries(changes)
        require(isinstance(review, ReviewResult) and 0 < len(review.evidence) <= 16000 and
                review.evidence.startswith('VERDICT: PASS\nEvidence:') and
                review.evidence.split('Evidence:', 1)[1].strip() and
                not re.search(r'(?im)^\s*VERDICT\s*:', review.evidence.partition('\n')[2]))
        path, key = location(root, identity, create=True)
        require(not os.path.lexists(path))
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            checkout = Path(tmp).resolve() / 'checkout'
            require(',' not in str(checkout))
            checkout.mkdir(mode=0o755)
            materialize(repo['mirror'], revision, checkout, changes)
            checks = []
            for index, argv in enumerate(settings['commands']):
                try:
                    checks.append(check(checkout, settings, argv, cancelled))
                except WorkerError as error:
                    skipped = settings['commands'][index + 1:]
                    raise WorkerError(f'{error} Passed: {checks}. Failed: {argv}. Skipped: {skipped}.') from None
        payload = encode({'version': 1, 'identity': identity, 'revision': revision, 'settings': settings,
                          'review': review.evidence, 'checks': checks, 'entries': [
                              (name, mode, None if data is None else base64.b64encode(data).decode())
                              for name, mode, data in changes]})
        tag = hmac.digest(key, payload, 'sha256').hex()
        require(len(payload) + 65 <= LIMIT)
        active(cancelled)
        seal(path, tag.encode() + b'\n' + payload)
        return tag
    except WorkerError:
        raise
    except Exception:
        raise WorkerError('Patch verification could not complete.') from None


def load(root, run, project, issue, repo_name, settings):
    try:
        identity = [run, project, issue, repo_name]
        path, key = location(root, identity)
        tag, payload = private_read(path, LIMIT).split(b'\n', 1)
        require(hmac.compare_digest(tag, hmac.digest(key, payload, 'sha256').hex().encode()))
        manifest = json.loads(payload)
        require(manifest['version'] == 1 and manifest['identity'] == identity and
                manifest['settings'] == policy(settings))
        changes = entries([(name, mode, None if data is None else base64.b64decode(data, validate=True))
                           for name, mode, data in manifest['entries']])
        return manifest['revision'], changes, tag.decode()
    except Exception:
        raise WorkerError('No matching intact verified patch.') from None
