"""The messages between the engine and the window, held to the types the window is compiled with.

`protocol.json` is written from src/shared/protocol.ts by scripts/protocol-schema.mjs, and CI fails when it is out of
date. `conftest.py` holds every message the engine makes, in any test, to it: a field renamed, left out, null where the
window does not expect it, or of another kind, fails the test it happened in.
"""

from __future__ import annotations

import json
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

PROTOCOL: dict[str, dict[str, Any]] = json.loads((Path(__file__).parent / "protocol.json").read_text(encoding="utf-8"))
PLAIN = {"string": str, "number": (int, float), "null": type(None)}


def wrong(value: Any, shape: Any, at: str = "") -> Iterator[str]:
    """What in `value` is not as `shape` says, and where."""
    if shape == "anything":
        return
    if isinstance(shape, str):
        if not isinstance(value, PLAIN[shape]) or (shape == "number" and isinstance(value, bool)):
            yield f"{at}: {value!r:.60} is no {shape}"
    elif "is" in shape:
        if value != shape["is"] or isinstance(value, bool) != isinstance(shape["is"], bool):
            yield f"{at}: {value!r:.60}, not {shape['is']!r}"
    elif "any" in shape:
        found = [list(wrong(value, one, at)) for one in shape["any"]]
        if all(found):
            closest = max(found, key=lambda problems: min(len(problem.split(":")[0]) for problem in problems))
            yield from closest if len(shape["any"]) <= 2 else [f"{at}: {value!r:.60} is none of what it may be"]
    elif "list" in shape or "tuple" in shape:
        if not isinstance(value, (list, tuple)):
            yield f"{at}: {value!r:.60} is no list"
        elif "tuple" in shape and not shape.get("least", len(shape["tuple"])) <= len(value) <= len(shape["tuple"]):
            yield f"{at}: {len(value)} values, not {len(shape['tuple'])}"
        else:
            for index, each in enumerate(value):
                yield from wrong(each, shape["list"] if "list" in shape else shape["tuple"][index], f"{at}[{index}]")
    elif not isinstance(value, dict):
        yield f"{at}: {value!r:.60} is no object"
    elif "record" in shape:
        for key, each in value.items():
            yield from wrong(each, shape["record"], f"{at}.{key}")
    else:
        fields = shape["fields"]
        for name, of in fields.items():
            if name.rstrip("?") in value:
                yield from wrong(value[name.rstrip("?")], of, f"{at}.{name.rstrip('?')}")
            elif not name.endswith("?"):
                yield f"{at}.{name}: left out"
        for name in value:
            if name not in fields and f"{name}?" not in fields:
                yield f"{at}.{name}: not in protocol.ts"


def message_faults(message: dict[str, Any]) -> list[str]:
    """What is wrong with a message to the window."""
    kind = message.get("type")
    if kind not in PROTOCOL["messages"]:
        return [f"{kind!r}: no message protocol.ts knows"]
    return list(wrong(message, PROTOCOL["messages"][kind], str(kind)))


def example(shape: Any, rng: random.Random) -> Any:
    """Something `shape` allows."""
    if isinstance(shape, str):
        plain = {"string": rng.choice(("", "EGXX", "121.700", "zz\u00e9")), "number": rng.choice((0, 1, -5, 47.5, 36000))}
        return plain.get(shape)
    if "is" in shape:
        return shape["is"]
    if "any" in shape:
        return example(rng.choice(shape["any"]), rng)
    if "list" in shape:
        return [example(shape["list"], rng) for _ in range(rng.randrange(3))]
    if "tuple" in shape:
        whole = len(shape["tuple"])
        return [example(each, rng) for each in shape["tuple"][: rng.randint(shape.get("least", whole), whole)]]
    if "record" in shape:
        return {}
    return {
        name.rstrip("?"): example(of, rng) for name, of in shape["fields"].items() if not name.endswith("?") or rng.random() < 0.5
    }
