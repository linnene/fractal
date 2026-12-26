"""Original Pi coding agent in one-shot JSON mode."""

from __future__ import annotations

import json
import math
import pathlib
import subprocess
import time
import uuid
from typing import Any, Optional

from fractal.core.agent import Agent, Invocation, StreamEvent, StreamParser

__all__ = ['PiAgent', 'PiParser']


def _session_id(value: object) -> bool:
    """Accept only the canonical UUIDs Pi uses in transcript filenames."""
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _object(value: object) -> dict[str, Any]:
    """Return an empty mapping for malformed nested fields."""
    return value if isinstance(value, dict) else {}


class PiParser(StreamParser):
    """Accumulate per-turn usage through Pi retries until agent_settled."""

    def __init__(self: PiParser, *, model: Optional[str] = None) -> None:
        """Track the last assistant turn separately from permanent wire errors."""
        super().__init__(model=model)
        self._started = time.monotonic()
        self._expected: Optional[str] = None
        self._failure: Optional[str] = 'missing assistant turn'
        self._ended = False
        self._settled = False

    def bind(self: PiParser, process: subprocess.Popen) -> None:
        """Refuse a silent switch to a fresh session while resuming."""
        args = process.args
        if isinstance(args, (list, tuple)) and '--session' in args:
            path = pathlib.Path(args[args.index('--session') + 1])
            self._expected = path.stem.rsplit('_', 1)[-1]

    def feed(self: PiParser, line: str) -> list[StreamEvent]:
        """Normalize a single JSON event."""
        try:
            frame = _object(json.loads(line))
        except json.JSONDecodeError:
            if line.strip():
                self.errors.append('invalid Pi JSON')
            return []
        kind = frame.get('type')
        if kind == 'session':
            sid = frame.get('id')
            if (
                not _session_id(sid)
                or self.session
                or (self._expected and sid != self._expected)
            ):
                self.errors.append('invalid or unexpected Pi session')
                return []
            self.session = sid
            return [StreamEvent(kind='session', session=sid, model=self.model)]
        if kind == 'message_update':
            update = _object(frame.get('assistantMessageEvent'))
            delta = update.get('delta')
            if update.get('type') == 'text_delta' and isinstance(delta, str):
                return [StreamEvent(kind='text', text=delta)]
        elif kind == 'tool_execution_start':
            return [StreamEvent(kind='tool', tool=str(frame.get('toolName', '?')))]
        elif kind == 'turn_end':
            self._ended = self._settled = False
            return self._turn(_object(frame.get('message')))
        elif kind == 'agent_end':
            self._ended = frame.get('willRetry') is False
        elif kind == 'agent_settled':
            self._settled = self._ended
        elif kind == 'error':
            self.errors.append(str(frame.get('message') or 'Pi error'))
        return []

    def _turn(self: PiParser, message: dict[str, Any]) -> list[StreamEvent]:
        """Book usage immediately, keeping failed attempts in the total."""
        events: list[StreamEvent] = []
        reason = message.get('stopReason')
        self._failure = None
        if message.get('role') != 'assistant' or reason != 'stop':
            self._failure = str(
                message.get('errorMessage') or f'Pi stopped with {reason!r}'
            )
        model = message.get('model')
        if isinstance(model, str) and model:
            if model not in self.models:
                self.models.append(model)
            if self.model != model and self.session:
                self.model = model
                events.append(
                    StreamEvent(kind='session', session=self.session, model=model)
                )
        usage = _object(message.get('usage'))
        cost = _object(usage.get('cost')).get('total')
        if type(cost) in (int, float) and 0 <= cost < math.inf:
            self.cost = (self.cost or 0.0) + cost
            events.append(StreamEvent(kind='cost', cost=self.cost))
        return events

    def finish(self: PiParser) -> list[StreamEvent]:
        """Fail closed on truncated streams, exhausted retries and aborts."""
        if not self.session:
            self.errors.append('missing Pi session header')
        if not self._settled:
            self.errors.append('Pi did not settle')
        if self._failure:
            self.errors.append(self._failure)
        if self.errors:
            return [
                StreamEvent(kind='error', message=message) for message in self.errors
            ]
        self.final = True
        return [
            StreamEvent(
                kind='result',
                cost=self.cost,
                final=True,
                duration=time.monotonic() - self._started,
            )
        ]


class PiAgent(Agent):
    """Pi 1.0.4 with a node-local agent directory and exact transcript lookup."""

    name = 'pi'
    config_file = 'settings.json'
    can_fork = True
    mints_session = True
    needs_pricing = False
    cost_scope = 'call'
    enforces_budget = False
    providers = ()
    __parser__ = PiParser

    def _invocation(
        self: PiAgent,
        prompt: str,
        *,
        mode: str,
        session: Optional[str],
        model: Optional[str],
        effort: Optional[str],
        budget: Optional[float],
    ) -> Invocation:
        """Send the prompt over stdin, excluding project extensions and MCP."""
        argv = [
            *self.parts,
            '-p',
            '--mode',
            'json',
            '--no-approve',
            '--no-extensions',
            '--no-mcp',
            '--session-dir',
            str(self.config_dir / 'sessions'),
        ]
        if model:
            argv.extend(['--model', model])
        if effort:
            argv.extend(['--thinking', effort])
        if session is not None:
            path = self._transcript(session)
            if path is None:
                raise ValueError('Missing or ambiguous Pi transcript for this node')
            argv.extend(['--fork' if mode == 'fork' else '--session', str(path)])
        return Invocation(
            agent=self.name,
            argv=tuple(argv),
            cwd=self.node.worktree,
            env={'PI_CODING_AGENT_DIR': str(self.config_dir)},
            stdin=prompt,
        )

    def _transcript(self: PiAgent, session: str) -> Optional[pathlib.Path]:
        """Require one local file with a matching header before resuming."""
        if not _session_id(session):
            return None
        directory = self.config_dir / 'sessions'
        matches = list(directory.glob(f'*_{session}.jsonl'))
        if len(matches) != 1 or directory.is_symlink():
            return None
        path = matches[0]
        if path.is_symlink() or not path.is_file():
            return None
        try:
            with path.open(encoding='utf-8') as stream:
                header = _object(json.loads(stream.readline(65536)))
        except (OSError, ValueError):
            return None
        if header.get('type') == 'session' and header.get('id') == session:
            return path
        return None
