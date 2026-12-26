"""Opt-in Pi CLI test with an isolated home and a loopback-only fake model."""

from __future__ import annotations

import http.server
import json
import os
import pathlib
import subprocess
import threading

import pytest

from fractal.core.node import Node
from fractal.impl.pi import PiAgent

__all__ = ['test_pi_cli']

_PI = os.environ.get('FRACTAL_TEST_PI')


@pytest.mark.skipif(not _PI, reason='set FRACTAL_TEST_PI to the Pi 1.0.4 executable')
def test_pi_cli(node_with_db: Node, tmp_path: pathlib.Path) -> None:
    """Exercise fresh, resume and fork against Pi's own on-disk format."""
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
            for delta, finish in [
                ({'role': 'assistant', 'content': 'ok'}, None),
                ({}, 'stop'),
            ]:
                frame = {
                    'id': 'test',
                    'object': 'chat.completion.chunk',
                    'model': 'review',
                    'created': 1,
                    'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}],
                }
                self.wfile.write(f'data: {json.dumps(frame)}\n\n'.encode())
            self.wfile.write(b'data: [DONE]\n\n')

    backend = PiAgent(node_with_db, 'pi')
    backend.config_dir.mkdir(parents=True, exist_ok=True)
    with http.server.HTTPServer(('127.0.0.1', 0), Handler) as server:
        provider = {
            'baseUrl': f'http://127.0.0.1:{server.server_port}/v1',
            'api': 'openai-completions',
            'apiKey': 'fixture',
            'models': [{'id': 'review'}],
        }
        (backend.config_dir / 'models.json').write_text(
            json.dumps({'providers': {'fixture': provider}}), encoding='utf-8'
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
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
        finally:
            server.shutdown()
            thread.join()
    assert len(prompts) == 3
    assert 'first-task' in prompts[1]
    assert 'second-task' in prompts[2]
    assert 'fork-task' in prompts[2]
