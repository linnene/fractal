"""Opt-in Pi CLI test with an isolated home and a loopback-only fake model."""

from __future__ import annotations

import contextlib
import http.server
import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from typing import Optional

import pytest

from fractal.core.handoff import observe
from fractal.core.node import Node
from fractal.impl.pi import PiAgent
from tests._helpers import _git

__all__ = ['test_pi_cli', 'test_headless_pi']

_PI = os.environ.get('FRACTAL_TEST_PI')
pytestmark = pytest.mark.skipif(
    not _PI, reason='set FRACTAL_TEST_PI to the Pi 1.0.4 executable'
)


@contextlib.contextmanager
def _model(
    directory: pathlib.Path, command: Optional[str] = None
) -> Iterator[list[str]]:
    """Respond locally with an optional single scripted tool call."""
    prompts = []

    class Handler(http.server.BaseHTTPRequestHandler):
        """Emit a deterministic streaming chat completion."""

        def do_POST(self: Handler) -> None:
            """Record the conversation and stream a short assistant message."""
            data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            prompts.append(json.dumps(data['messages']))
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            response = {'role': 'assistant', 'content': 'ok'}
            reason = 'stop'
            if command and len(prompts) == 1:
                tool = {
                    'index': 0,
                    'id': 'call_fixture',
                    'type': 'function',
                    'function': {
                        'name': 'bash',
                        'arguments': json.dumps({'command': command}),
                    },
                }
                response = {'role': 'assistant', 'tool_calls': [tool]}
                reason = 'tool_calls'
            for delta, finish in [(response, None), ({}, reason)]:
                frame = {
                    'id': 'test',
                    'object': 'chat.completion.chunk',
                    'model': 'review',
                    'created': 1,
                    'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}],
                }
                self.wfile.write(f'data: {json.dumps(frame)}\n\n'.encode())
            self.wfile.write(b'data: [DONE]\n\n')

    directory.mkdir(parents=True, exist_ok=True)
    with http.server.HTTPServer(('127.0.0.1', 0), Handler) as server:
        provider = {
            'baseUrl': f'http://127.0.0.1:{server.server_port}/v1',
            'api': 'openai-completions',
            'apiKey': 'fixture',
            'models': [{'id': 'review'}],
        }
        (directory / 'models.json').write_text(
            json.dumps({'providers': {'fixture': provider}}), encoding='utf-8'
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield prompts
        finally:
            server.shutdown()
            thread.join()


def test_pi_cli(node_with_db: Node, tmp_path: pathlib.Path) -> None:
    """Exercise fresh, resume and fork against Pi's own on-disk format."""
    backend = PiAgent(node_with_db, 'pi')
    with _model(backend.config_dir) as prompts:
        session = None
        for prompt, fork in [
            ('first-task', False),
            ('second-task', False),
            ('fork-task', True),
        ]:
            call = backend.invocation(
                prompt, session=session, fork=fork, model='fixture/review'
            )
            proc = subprocess.run(
                [_PI, *call.argv[1:]],
                cwd=call.cwd,
                input=call.stdin,
                env={
                    'PI_OFFLINE': '1',
                    'PI_TELEMETRY': '0',
                    'HOME': str(tmp_path),
                    'TMPDIR': str(tmp_path),
                    'PATH': os.environ['PATH'],
                    'PI_CODING_AGENT_DIR': call.env['PI_CODING_AGENT_DIR'],
                },
                capture_output=True,
                timeout=40,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, proc.stderr
            result = backend.stream(proc.stdout.splitlines())
            assert result.final
            assert result.session
            if session:
                assert (result.session != session) == fork
            session = result.session
    assert len(prompts) == 3
    assert 'first-task' in prompts[1]
    assert 'second-task' in prompts[2]
    assert 'fork-task' in prompts[2]


@pytest.mark.skipif(sys.platform != 'linux', reason='live observer uses inotify')
def test_headless_pi(tmp_path: pathlib.Path) -> None:
    """Launch a headless reviewer, read an exact Git revision and reply via Radio."""
    root = tmp_path / 'project'
    root.mkdir()
    _git(root, 'init', '-b', 'main')
    _git(root, 'config', 'user.name', 'operator')
    _git(root, 'config', 'user.email', 'operator@example.invalid')
    source = pathlib.Path(__file__).resolve().parents[2]
    shutil.copytree(
        source / 'examples' / 'desktop-agentloop' / 'reviewer', root / 'reviewer'
    )
    (root / 'wiki').mkdir()
    (root / 'wiki' / '_index.md').write_text('---\nname: wiki\n---\n# wiki\n\n***\n')
    (root / 'value.txt').write_text('resolved-at-pin')
    _git(root, 'add', '.')
    _git(root, 'commit', '-m', 'seed')
    pin = _git(root, 'rev-parse', 'HEAD').stdout.strip()
    (tmp_path / 'pi').symlink_to(pathlib.Path(_PI).absolute())
    env = {
        'HOME': str(tmp_path),
        'TMPDIR': str(tmp_path),
        'PI_OFFLINE': '1',
        'PI_TELEMETRY': '0',
        'OFFLINE_MODE': 'true',
        'PYTHONPATH': str(source),
        'PATH': os.pathsep.join(
            [
                str(tmp_path),
                str(pathlib.Path(sys.executable).parent),
                os.environ['PATH'],
            ]
        ),
    }

    def cli(*args: str, cwd: pathlib.Path = root) -> str:
        """Run Fractal without any ambient provider settings or credentials."""
        result = subprocess.run(
            ['fractal', *args],
            cwd=cwd,
            env=env,
            text=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=40,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    cli('init', '.')
    cli(
        'node',
        'init',
        'audit',
        '--local',
        '--template',
        'reviewer',
        '--pin',
        pin,
        '--set',
        'task="audit"',
        '--timeout',
        '2m',
        '--model',
        'fixture/review',
    )
    worker = root / '.worktrees' / 'main.audit'
    cli('commit', 'configure reviewer', '--init', cwd=worker)
    assignment, branch = cli(
        'radio',
        'send',
        'Read the pinned file',
        '--node',
        'main.audit',
        '--subject',
        'TASK audit',
        '--priority',
        '5',
    ).split()
    command = (
        f'fractal radio read {assignment} && git show {pin}:value.txt && '
        f'fractal radio reply {assignment} "fixture evidence {pin}"'
    )
    with _model(worker / '.fractal' / branch / '.pi', command) as prompts:
        cli('node', 'start', branch, '--headless')
        event = observe(worker, branch, assignment, 'pi', 145)
    assert event['status'] == 'completed'
    assert event['reply']
    assert len(prompts) == 2
    assert 'TASK audit' in prompts[0]
    assert 'resolved-at-pin' in prompts[1]
    db = Node(root).db
    reply = db.read('messages', where={'message_uuid': event['reply']})[0]
    assert reply['data'] == f'fixture evidence {pin}'
    step = db.read('steps', where={'run_id': event['run']})[0]
    assert step['agent'] == 'pi'
    assert step['status'] == 'completed'
    assert step['session']
