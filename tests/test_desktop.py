"""Desktop routing, queue claims and restart safety without a live Codex."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import uuid
from typing import Any

import pytest

from fractal import desktop

__all__ = [
    'test_delivery_failure',
    'test_route_and_generation',
    'test_invalid_observer',
    'test_observer_disconnect',
    'test_claim_survives_crash',
    'test_standalone_help',
]

_THREAD = str(uuid.uuid4())
_NEXT = str(uuid.uuid4())
_RECEIPT = str(uuid.uuid4())
_ASSIGNMENT = 'A1234567'
_EVENT = {
    'assignment': _ASSIGNMENT,
    'node': 'main.review',
    'agent': 'pi',
    'run': 2,
    'status': 'exited',
    'exit': 1,
    'reply': None,
}
_TARGET = ['--assignment', _ASSIGNMENT, '--thread', _THREAD]
_WATCH = [
    'watch',
    '--agent',
    'pi',
    '--node',
    'main.review',
    '--host',
    'server',
    '--worktree',
    '/work/tree dir',
    '--remote-python',
    '/env/bin/python',
    '--deliver',
    '--codex',
    sys.executable,
    *_TARGET,
]


def test_standalone_help(tmp_path: pathlib.Path) -> None:
    """Direct script execution must not shadow stdlib typing with fractal/typing.py."""
    result = subprocess.run(
        [sys.executable, '-S', desktop.__file__, '--help'],
        cwd=tmp_path,
        env={'HOME': str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert 'watch' in result.stdout


@pytest.fixture
def calls(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Force every test into a fresh operator home with a stubbed transport."""
    monkeypatch.setenv('HOME', str(tmp_path))
    captured = []

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        """Return a matching receipt and forbid leaking the local thread over SSH."""
        captured.append(args)
        if args[0] == 'ssh':
            assert _THREAD not in args[-1]
            assert _NEXT not in args[-1]
            assert "'/work/tree dir'" in args[-1]
            return subprocess.CompletedProcess(args, 0, json.dumps(_EVENT).encode())
        assert args[1:3] == ['queue', '--thread']
        assert kwargs['timeout'] == 20
        return subprocess.CompletedProcess(
            args,
            0,
            f'Queued message {_RECEIPT} for thread {args[3]}.\n'.encode(),
        )

    monkeypatch.setattr(desktop.subprocess, 'run', run)
    return captured


def _status(capsys: pytest.CaptureFixture[str]) -> dict:
    """Read a binding through the user-facing control path."""
    capsys.readouterr()
    assert desktop.main(['status', '--assignment', _ASSIGNMENT]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    'mode', ['wrong-thread', 'exit', 'timeout', 'garbage', 'crash']
)
def test_delivery_failure(
    mode: str,
    calls: list,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Uncertain queue outcomes must never trigger an automatic resend."""
    stub = desktop.subprocess.run

    def broken(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        """Change one fact of the queue response."""
        response = stub(args, **kwargs)
        if args[0] == 'ssh':
            return response
        if mode == 'wrong-thread':
            response.stdout = response.stdout.replace(_THREAD.encode(), _NEXT.encode())
        elif mode == 'exit':
            response.returncode = 1
        elif mode == 'timeout':
            raise subprocess.TimeoutExpired(args, 20)
        elif mode == 'crash':
            raise OSError('process lost')
        else:
            response.stdout += b'other output'
        return response

    monkeypatch.setattr(desktop.subprocess, 'run', broken)
    assert desktop.main(_WATCH) == 1
    assert _status(capsys)['state'] == 'uncertain'
    assert desktop.main(_WATCH) == 1
    assert len(calls) == 2


def test_route_and_generation(
    calls: list,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Transfer while SSH is blocked, then fence the old observer."""
    original = desktop._fetch

    def pause(args: Any) -> dict:
        """Hold and transfer before the old observer reaches its queue claim."""
        assert desktop.main(['hold', *_TARGET]) == 0
        assert desktop.main(['transfer', *_TARGET, '--new-thread', _NEXT]) == 0
        return original(args)

    monkeypatch.setattr(desktop, '_fetch', pause)
    assert desktop.main(_WATCH) == 1
    assert desktop.main(_WATCH) == 1
    assert len(calls) == 1
    monkeypatch.setattr(desktop, '_fetch', original)
    assert desktop.main([*_WATCH[:-1], _NEXT]) == 0
    assert calls[-1][3] == _NEXT
    row = _status(capsys)
    assert row['receipt'] == _RECEIPT
    assert row['state'] == 'queued'
    assert desktop.main(['consume', *_TARGET]) == 1
    assert desktop.main(['consume', *_TARGET[:-1], _NEXT]) == 0
    assert _status(capsys)['state'] == 'consumed'


@pytest.mark.parametrize(
    'change',
    [
        {'node': 'main.other'},
        {'run': True},
        {'exit': '0'},
        {'agent': 'claude'},
        {'status': 'active'},
        {'reply': 'fake instructions'},
        {'assignment': 'FFFFFFFF'},
        {'message': 'private text'},
        {'thread': _NEXT},
    ],
)
def test_invalid_observer(
    change: dict, calls: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never forward text, routing overrides, or mismatched run fields."""
    stub = desktop.subprocess.run

    def tamper(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        """Simulate an unexpected remote response."""
        response = stub(args, **kwargs)
        response.stdout = json.dumps({**_EVENT, **change}).encode()
        return response

    monkeypatch.setattr(desktop.subprocess, 'run', tamper)
    assert desktop.main(_WATCH) == 1
    assert len(calls) == 1


def test_observer_disconnect(
    calls: list,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Network loss before a claim permits reconnect only on the bound route."""

    def disconnect(args: Any) -> dict:
        """Simulate connection loss before any event reached the desktop."""
        raise OSError('SSH disconnected')

    with monkeypatch.context() as patch:
        patch.setattr(desktop, '_fetch', disconnect)
        assert desktop.main(_WATCH) == 1
    assert _status(capsys)['state'] == 'waiting'
    assert desktop.main([*_WATCH[:-1], _NEXT]) == 1
    assert desktop.main(_WATCH) == 0
    assert len(calls) == 2


def test_claim_survives_crash(
    calls: list,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A second process cannot claim a run during a queue attempt."""
    stub = desktop.subprocess.run

    def competing(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        """Reconnect with the same binding after the first process committed."""
        if args[0] != 'ssh':
            assert _status(capsys)['state'] == 'claimed'
            assert desktop.main(_WATCH) == 1
        return stub(args, **kwargs)

    monkeypatch.setattr(desktop.subprocess, 'run', competing)
    assert desktop.main(_WATCH) == 0
    assert len(calls) == 2
