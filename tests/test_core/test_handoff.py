"""Integration tests for Radio assignments and event-driven observation."""

from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from fractal.core import handoff
from fractal.core.radio import Radio

__all__ = [
    'test_live_assignment',
    'test_stale_assignment',
    'test_assignment_stops',
    'test_ambiguous_run',
]


def _assign(root: Radio, child: Radio) -> str:
    """Create a single parent-to-worker request."""
    return root.send(
        child.node.branch, subject='TASK change', data='private payload', priority=5
    )[0]


@pytest.mark.skipif(sys.platform != 'linux', reason='worker uses inotify')
def test_live_assignment(
    radio_pair: tuple[Radio, Radio], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A quiet close after a Radio reply wakes the observer without consuming mail."""
    root, child = radio_pair
    node = child.node
    assignment = _assign(root, child)
    run = node.record.run_start()
    ready = threading.Event()
    snapshot = handoff._snapshot

    def capture(*args: Any) -> Any:
        """Signal only after the observer read the still-open row."""
        result = snapshot(*args)
        ready.set()
        return result

    monkeypatch.setattr(handoff, '_snapshot', capture)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            handoff.observe, node.worktree, node.branch, assignment, 'claude', 5
        )
        assert ready.wait(3)
        reply = child.reply(assignment, 'private report')[0]
        assert not future.done()
        node.record.run_end(run_id=run, status='completed', exit_code=0)
        assert future.result(timeout=6) == {
            'assignment': assignment,
            'node': node.branch,
            'run': run,
            'agent': 'claude',
            'status': 'completed',
            'exit': 0,
            'reply': reply,
        }
    assert root.messages(read=False)[0]['message_uuid'] == reply


def test_stale_assignment(radio_pair: tuple[Radio, Radio]) -> None:
    """Never reuse old tasks, a different branch, or an agent mismatch."""
    root, child = radio_pair
    node = child.node
    old = _assign(root, child)
    new = _assign(root, child)
    node.record.run_start()
    with pytest.raises(ValueError, match='superseded'):
        handoff.observe(node.worktree, node.branch, old, 'claude', 0)
    with pytest.raises(ValueError, match='branch'):
        handoff.observe(node.worktree, 'other', new, 'claude', 0)
    with pytest.raises(ValueError, match='unexpected worker'):
        handoff.observe(node.worktree, node.branch, new, 'pi', 0)
    with pytest.raises(TimeoutError):
        handoff.observe(node.worktree, node.branch, new, 'claude', 0)


def test_assignment_stops(radio_pair: tuple[Radio, Radio]) -> None:
    """A budget exit wakes the operator with no reply. A pause suppresses it."""
    root, child = radio_pair
    node = child.node
    assignment = _assign(root, child)
    run = node.record.run_start()
    node.record.run_end(run_id=run, status='exited', exit_code=0)
    event = handoff.observe(node.worktree, node.branch, assignment, 'claude', 0)
    assert event['reply'] is None
    assert event['status'] == 'exited'
    node.status_set('paused')
    with pytest.raises(ValueError, match='paused'):
        handoff.observe(node.worktree, node.branch, assignment, 'claude', 0)


def test_ambiguous_run(radio_pair: tuple[Radio, Radio]) -> None:
    """Refuse a second run sharing one task and leave duplicate reports unresolved."""
    root, child = radio_pair
    node = child.node
    assignment = _assign(root, child)
    run = node.record.run_start()
    child.reply(assignment, 'one')
    child.reply(assignment, 'two')
    node.record.run_end(run_id=run, status='completed', exit_code=0)
    assert (
        handoff.observe(node.worktree, node.branch, assignment, 'claude', 0)['reply']
        is None
    )
    node.record.run_start()
    with pytest.raises(ValueError, match='ambiguous'):
        handoff.observe(node.worktree, node.branch, assignment, 'claude', 0)
