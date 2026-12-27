"""The engine and the window speak of the same things: the messages' names on both sides, and the check itself."""

from __future__ import annotations

import ast
import random
import re
from pathlib import Path

import pytest

import proatc
from proatc import server

from . import contract

SOURCE = Path(proatc.__file__).parent
REPOSITORY = SOURCE.parent.parent
KEPT_IN_THE_JOURNAL = {"unsaid"}  # events of the engine's own, which no window is sent


def emitted() -> dict[str, str]:
    """The kinds of message written out in the engine's code, and where: {"type": "atc", ...} given to `emit` or `_to`."""
    found = {}
    for path in SOURCE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and node.args):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            message = node.args[-1]
            if name not in ("emit", "_to", "console") or not isinstance(message, ast.Dict):
                continue
            for key, value in zip(message.keys, message.values):
                if isinstance(key, ast.Constant) and key.value == "type" and isinstance(value, ast.Constant):
                    found[str(value.value)] = f"{path.name}:{node.lineno}"
    return found


def test_every_message_the_engine_writes_is_one_the_window_knows():
    kinds = emitted()
    assert len(kinds) > 20, "the messages were not found in the code: has `emit` another name?"
    unknown = {kind: at for kind, at in kinds.items() if kind not in contract.PROTOCOL["messages"]}
    assert not {kind: at for kind, at in unknown.items() if kind not in KEPT_IN_THE_JOURNAL}


def test_every_command_of_the_window_is_one_the_engine_answers_and_the_other_way_round():
    code = (SOURCE / "server.py").read_text(encoding="utf-8")
    body = code[code.index("    def _command(") : code.index("    # ---- the view for other devices")]
    compared = set(re.findall(r'"([a-z_]+)"', "".join(re.findall(r"name (?:==|in) (?:\([^)]*\)|\"[a-z_]+\")", body))))
    answered = compared | set(server.CHART_COMMANDS)
    commands = set(contract.PROTOCOL["commands"])
    assert commands - answered == set(), "sent by the window, and nothing happens"
    assert answered - commands == set(), "answered by the engine, and not in protocol.ts"
    listed = server.REMOTE_COMMANDS | server.PAID_COMMANDS | server.REMOTE_BUSY_COMMANDS | server.SLOW_COMMANDS
    assert listed - commands == set(), "a list of server.py names a command there is not"


@pytest.mark.parametrize(
    "message",
    [
        {"type": "atcc", "station": "a", "text": "b", "unprompted": False},  # another name
        {"type": "atc", "station": "a", "unprompted": False},  # a field left out
        {"type": "atc", "station": None, "text": "b", "unprompted": False},  # null where a text is shown
        {"type": "atc", "station": "a", "text": "b", "unprompted": 1},  # another kind
        {"type": "atc", "station": "a", "text": "b", "unprompted": False, "mhz": "118.1"},  # one the window does not have
        {"type": "pilot", "text": "b", "source": "spoken"},  # not one of those it may be
        {"type": "calling", "labels": "Ready"},  # one, not a list
    ],
)
def test_a_message_that_is_not_as_the_window_expects_is_found(message):
    assert contract.message_faults(message)


def test_messages_as_the_types_say_pass():
    rng = random.Random(1)
    for shape in contract.PROTOCOL["messages"].values():
        for _ in range(20):
            assert contract.message_faults(contract.example(shape, rng)) == []
