"""Pi one-shot protocol, continuation and error accounting."""

from __future__ import annotations

import json
import uuid

import pytest

from fractal.core.agent import resolve
from fractal.core.node import Node
from fractal.exceptions import AgentStreamError
from fractal.impl.pi import PiAgent, PiParser

__all__ = [
    'test_pi_invocation',
    'test_pi_retry',
    'test_pi_failure',
    'test_pi_missing_header',
]

_ID = str(uuid.uuid4())
_HEADER = json.dumps({'type': 'session', 'id': _ID})
_END = '{"type":"agent_end","willRetry":false}'
_SETTLED = '{"type":"agent_settled"}'


def _turn(reason: str) -> str:
    """A priced assistant turn."""
    return json.dumps(
        {
            'type': 'turn_end',
            'message': {
                'role': 'assistant',
                'model': 'review',
                'stopReason': reason,
                'usage': {'cost': {'total': 0.01}},
            },
        }
    )


def test_pi_invocation(node_with_db: Node) -> None:
    """A resume or fork requires the exact session, never a prefix match."""
    assert resolve('pi') is PiAgent
    backend = PiAgent(node_with_db, 'pi')
    prompt = '--continue\n@do-not-expand'
    call = backend.invocation(prompt, model='local/review', effort='high')
    assert call.argv[:4] == ('pi', '-p', '--mode', 'json')
    assert '--no-mcp' in call.argv
    assert '--no-extensions' in call.argv
    assert '--no-approve' in call.argv
    assert '--yolo' not in call.argv
    assert call.argv[-4:] == ('--model', 'local/review', '--thinking', 'high')
    assert call.stdin == prompt
    assert prompt not in call.argv
    assert call.env['PI_CODING_AGENT_DIR'] == str(backend.config_dir)
    directory = backend.config_dir / 'sessions'
    directory.mkdir(parents=True, exist_ok=True)
    for sid in [_ID, '*', _ID[:6], '../escape']:
        with pytest.raises(ValueError, match='transcript'):
            backend.invocation('review', session=sid)
    path = directory / f'time_{_ID}.jsonl'
    path.write_text(_HEADER + '\n', encoding='utf-8')
    for fork, flag in [(True, '--fork'), (False, '--session')]:
        call = backend.invocation('review', session=_ID, fork=fork)
        assert call.argv[-2:] == (flag, str(path))
    second = directory / f'later_{_ID}.jsonl'
    second.write_text(_HEADER, encoding='utf-8')
    with pytest.raises(ValueError, match='transcript'):
        backend.invocation('review', session=_ID)
    second.unlink()
    path.write_text('{}', encoding='utf-8')
    with pytest.raises(ValueError, match='transcript'):
        backend.invocation('review', session=_ID)


def test_pi_retry(node_with_db: Node) -> None:
    """Keep failed-turn cost, stream text and tools, settle after recovery."""
    node = node_with_db
    run = node.record.run_start()
    iteration = node.record.iter_start(run_id=run, iter=1)
    step = node.record.step_start(
        iter_id=iteration, run_id=run, step=1, step_name='REVIEW'
    )
    events = []
    result = PiAgent(node, 'pi').stream(
        [
            _HEADER,
            _turn('error'),
            '{"type":"agent_end","willRetry":true}',
            '{"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"ok"}}',
            '{"type":"tool_execution_start","toolName":"read"}',
            _turn('toolUse'),
            _turn('stop'),
            _END,
            _SETTLED,
        ],
        step_id=step,
        render=events.append,
    )
    assert result.final
    assert result.session == _ID
    assert result.models == ('review',)
    assert result.cost == pytest.approx(0.03)
    assert [e.text for e in events if e.kind == 'text'] == ['ok']
    assert [e.tool for e in events if e.kind == 'tool'] == ['read']
    assert [e.kind for e in events].count('result') == 1
    row = node.db.read('steps', where={'step_id': step})[0]
    assert row['agent'] == 'pi'
    assert row['cost'] == pytest.approx(0.03)
    assert node.sessions.get('pi') == _ID


@pytest.mark.parametrize(
    'tail',
    [
        [_turn('error'), _END, _SETTLED],
        [_turn('aborted'), _END, _SETTLED],
        [_turn('length'), _END, _SETTLED],
        [_turn('stop'), _END],
        [_turn('stop'), '{"type":"agent_end","willRetry":true}', _SETTLED],
        [_turn('stop'), _END, _SETTLED, '{'],
        [_END, _SETTLED],
    ],
)
def test_pi_failure(node_with_db: Node, tail: list[str]) -> None:
    """An exit-zero JSON stream can still represent a failed step."""
    with pytest.raises(AgentStreamError):
        PiAgent(node_with_db, 'pi').stream([_HEADER, *tail])


def test_pi_missing_header() -> None:
    """Invalid headers must never stamp the ledger."""
    parser = PiParser()
    for line in ['{"type":"session","id":"*"}', _turn('stop'), _END, _SETTLED]:
        parser.feed(line)
    parser.finish()
    assert parser.errors
    assert parser.session is None
