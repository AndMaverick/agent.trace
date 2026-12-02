"""Deterministic replay of a recorded multi-agent execution.

A call span records ``replay.input`` and ``replay.output`` (or an error) as JSON-serialisable attributes. ``Recording``
turns a trace into per-agent call scripts. ``Recording.stub(agent)`` is an executor for the agent under test: it answers each
call with the recorded result, in recorded order, and raises ``Divergence`` the moment the code asks for something the
recording does not hold. ``Recording.finish`` reports recorded calls the code never made. ``check`` replays a recorded run
through a pure function and returns every divergence instead of stopping at the first.
"""
from __future__ import annotations

import json
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .assemble import Assembly

IN, OUT = "replay.input", "replay.output"


class Divergence(Exception):
    """The replayed code did something the recording does not contain."""


class RecordedError(Exception):
    """A recorded call that failed; replay raises it so retry logic runs the same way."""


def canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class Call:
    agent: str
    name: str
    input: str
    output: Any
    error: str | None
    span: int


class Recording:
    def __init__(self, asm: Assembly) -> None:
        calls = [s for s in asm.spans if IN in s.attrs]
        calls.sort(key=lambda s: (s.start, s.id))
        self.calls: dict[str, list[Call]] = defaultdict(list)
        for s in calls:
            agent = asm.services[s.id]
            self.calls[agent].append(Call(agent, s.name, canon(s.attrs[IN]), s.attrs.get(OUT), s.error, s.id))
        self._queues: dict[str, deque[Call]] = {}

    def agents(self) -> list[str]:
        return sorted(self.calls)

    def stub(self, agent: str) -> Callable[[str, Any], Any]:
        """Executor for one agent. Calls must come in the recorded order, with the recorded inputs."""
        queue = self._queues[agent] = deque(self.calls.get(agent, []))

        def call(name: str, arg: Any) -> Any:
            if not queue:
                raise Divergence(f"{agent}: unrecorded extra call {name}({canon(arg)})")
            expected = queue.popleft()
            if (expected.name, expected.input) != (name, canon(arg)):
                raise Divergence(f"{agent}: expected {expected.name}({expected.input}), got {name}({canon(arg)})")
            if expected.error:
                raise RecordedError(expected.error)
            return expected.output

        return call

    def finish(self) -> list[str]:
        """Recorded calls that the replayed code never made, per agent that was replayed."""
        return [f"{a}: recorded call never replayed {c.name}({c.input})" for a, q in sorted(self._queues.items()) for c in q]


def check(recording: Recording, agent: str, run: Callable[[Callable[[str, Any], Any]], Any]) -> list[str]:
    """Replay one agent through ``run(call)`` and return all divergences (empty means the run is faithful)."""
    problems: list[str] = []
    stub = recording.stub(agent)
    try:
        run(stub)
    except Divergence as exc:
        problems.append(str(exc))
    except RecordedError:
        pass  # a recorded failure the code let escape is part of the recorded behaviour
    problems.extend(recording.finish())
    return problems
