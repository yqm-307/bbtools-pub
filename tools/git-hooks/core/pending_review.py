"""One pending Pi round per private worktree Git directory, never a push verdict."""
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import time

from pushed import changed_paths, ticket_path
from runner import HookError, git

MAX_AGE = 3600


def pending_path(*, create=False):
    # The local Git directory is trusted like the hook itself. Never read a checkout sidecar.
    directory = Path(git('rev-parse', '--absolute-git-dir').stdout.rstrip('\n'))
    if not hasattr(os, 'getuid') or directory.stat().st_uid != os.getuid():
        return None
    private = directory / 'bbt-review'
    if create:
        private.mkdir(mode=0o700, exist_ok=True)
    try:
        meta = private.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
        return None
    return private / 'pending'


def save(identity, tip, lanes, *, created=None):
    path = pending_path(create=True)
    if path is None:
        return
    if created is None:
        created = time.time()
    data = json.dumps({'identity': identity, 'tip': tip, 'created': created,
                       'lanes': {lane['id']: result for lane, result in lanes}},
                      ensure_ascii=False).encode('utf-8')
    with tempfile.TemporaryDirectory(dir=path.parent) as work:
        draft = Path(work) / 'pending'
        with draft.open('xb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(hashlib.sha256(data).hexdigest().encode() + b'\n' + data)
        draft.replace(path)


def take():
    """Claim once, before starting another review. A stale or damaged file is a cache miss."""
    try:
        pending = _read_once()
    except (OSError, HookError, ValueError, RecursionError):
        return None
    if not isinstance(pending, dict) or not isinstance(pending.get('lanes'), dict):
        return None
    if not all(isinstance(pending.get(key), str) for key in ('identity', 'tip')):
        return None
    created = pending.get('created')
    now = time.time()
    if type(created) in (int, float) and now - MAX_AGE <= created <= now:
        return pending
    return None


def _read_once():
    path = pending_path()
    if path is None or not path.exists():
        return None
    with tempfile.TemporaryDirectory(dir=path.parent) as work:
        claimed = Path(work) / 'pending'
        claimed.touch(mode=0o600)
        path.replace(claimed)
        meta = claimed.lstat()
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            return None
        checksum, _, data = claimed.read_bytes().partition(b'\n')
    if hashlib.sha256(data).hexdigest().encode() != checksum:
        return None
    return json.loads(data)


def resume(pending, identity, info, lanes):
    if not pending or pending['identity'] != identity:
        return None
    tip, code = info['tip'], info['code']
    parents = git('--no-replace-objects', 'rev-list', '--parents', '-1', tip).stdout.split()[1:]
    if parents != [pending['tip']]:
        return None
    paths = ticket_path(tip, code)
    if len(paths) != 1 or changed_paths(tip) != paths:
        return None
    results = pending['lanes']
    if set(results) != {lane['id'] for lane in lanes}:
        return None
    return [(lane, results[lane['id']]) for lane in lanes]
