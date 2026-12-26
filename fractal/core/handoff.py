"""Observe one Radio assignment on a Linux worker host."""

from __future__ import annotations

import contextlib
import ctypes
import os
import pathlib
import select
import sys
import time
from typing import Any, Optional

from fractal.core.node import Node

__all__ = ['observe']

# Directory watches survive SQLite closing and recreating its WAL.
_IN_MODIFY = 0x02
_IN_MOVED_TO = 0x80
_IN_CREATE = 0x100


def _subscribe(directory: pathlib.Path) -> int:
    """Subscribe before reading the ledger so a fast completion cannot race us."""
    if sys.platform != 'linux':
        raise RuntimeError('Live observation requires Linux on the worker host')
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0:
        raise OSError(ctypes.get_errno(), 'inotify_init1 failed')
    mask = _IN_MODIFY | _IN_MOVED_TO | _IN_CREATE
    if libc.inotify_add_watch(fd, os.fsencode(directory), mask) < 0:
        error = ctypes.get_errno()
        os.close(fd)
        raise OSError(error, 'cannot watch the Fractal database directory')
    return fd


def _snapshot(
    node: Node,
    assignment: str,
    agent: str,
) -> Optional[dict[str, Any]]:
    """Match one direct Root assignment to exactly one subsequent run."""
    root = node.config.get('root')
    if not root or node.is_user or node.branch.rpartition('.')[0] != root:
        raise ValueError('expected a direct child of the user node')
    if node.pause_latched():
        raise ValueError('assignment paused')
    with contextlib.closing(node.db.connect(read_only=True)) as db:
        db.execute('BEGIN')
        message = db.execute(
            """SELECT message_uuid, created_at FROM messages
               WHERE node=? AND channel='inbox' AND sender=?
               AND parent_message_id IS NULL AND subject GLOB 'TASK *'
               ORDER BY message_id DESC LIMIT 1""",
            (node.branch, root),
        ).fetchone()
        if not message or message['message_uuid'] != assignment:
            raise ValueError('missing or superseded Radio assignment')
        runs = db.execute(
            """SELECT run_id, status, exit_code, agent, started_at, ended_at
               FROM runs WHERE node=? AND started_at>=? LIMIT 2""",
            (node.branch, message['created_at']),
        ).fetchall()
        if not runs:
            return None
        if len(runs) != 1 or runs[0]['agent'] != agent:
            raise ValueError('ambiguous run or unexpected worker')
        run = runs[0]
        if not run['ended_at']:
            return None
        replies = db.execute(
            """SELECT message_uuid FROM messages WHERE parent_message_uuid=?
               AND sender=? AND node=? AND channel='inbox'
               AND created_at BETWEEN ? AND ? LIMIT 2""",
            (assignment, node.branch, root, run['started_at'], run['ended_at']),
        ).fetchall()
    if node.pause_latched():
        raise ValueError('assignment paused')
    return {
        'assignment': assignment,
        'node': node.branch,
        'agent': agent,
        'run': run['run_id'],
        'status': run['status'],
        'exit': run['exit_code'],
        'reply': replies[0]['message_uuid'] if len(replies) == 1 else None,
    }


def observe(
    worktree: pathlib.Path,
    branch: str,
    assignment: str,
    agent: str,
    timeout: int,
) -> dict[str, Any]:
    """Wait for a closed run without polling, consuming messages or starting work."""
    node = Node(worktree)
    if node.branch != branch:
        raise ValueError('worktree branch mismatch')
    deadline = time.monotonic() + timeout
    fd = _subscribe(node.db.path.parent) if timeout else None
    try:
        while True:
            event = _snapshot(node, assignment, agent)
            if event is not None:
                return event
            remaining = deadline - time.monotonic()
            if (
                fd is None
                or remaining <= 0
                or not select.select([fd], [], [], remaining)[0]
            ):
                raise TimeoutError('no terminal run for this assignment')
            os.read(fd, 65536)
    finally:
        if fd is not None:
            os.close(fd)
