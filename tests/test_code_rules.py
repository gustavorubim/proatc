"""Rules of the engine's code, each for a kind of fault it has had, that no linter has a rule for.

Each has the code it is there to catch (`bad`) and the way to write it (`good`): both are tried, so a rule that stopped
working would be seen. Where a rule has to be broken, the line says why:

    folder.write_text(text)  # allowed(write): read by nobody but a developer

To add one: a function that yields the lines at fault, and an entry in RULES.
"""

from __future__ import annotations

import ast
import random
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

import proatc

SOURCE = Path(proatc.__file__).parent
TESTS = Path(__file__).parent
MODULES = sorted(path for path in SOURCE.glob("*.py"))


@dataclass(frozen=True)
class Rule:
    why: str
    find: Callable[[ast.AST], Iterator[int]]
    bad: str
    good: str
    only: tuple[str, ...] = ()  # the modules it is for; empty: all
    home: tuple[str, ...] = ()  # the modules where this is done, for the others to use
    tests: bool = False  # for the tests' own code, not the engine's
    a_word_will_do: bool = False  # any comment on the line allows it


def called(node: ast.AST) -> str:
    return ast.unparse(node.func) if isinstance(node, ast.Call) else ""


def calls(*names: str) -> Callable[[ast.AST], Iterator[int]]:
    def find(tree: ast.AST) -> Iterator[int]:
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and (called(node) in names or f".{called(node).rsplit('.', 1)[-1]}" in names):
                yield node.lineno

    return find


def last_name(node: ast.AST) -> str:
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        return str(node.slice.value)
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


LONGITUDE = re.compile(r"(\w+_)?lon\d?|longitude")
TURNS = ("wrap_lon", "wrapped", "sin", "cos", "radians")  # what makes a difference of longitudes, or an angle, right


def second_of(side: ast.AST) -> str:
    """'here' for `here[1]`: the longitude, where `here` is a place written (latitude, longitude)."""
    if isinstance(side, ast.Subscript) and isinstance(side.slice, ast.Constant) and side.slice.value == 1:
        return ast.unparse(side.value)
    return ""


def is_longitude(side: ast.AST) -> bool:
    return bool(LONGITUDE.fullmatch(last_name(side)))


def statement_of(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.AST:
    while not isinstance(node, ast.stmt):
        node = parents[node]
    return node


def flat_longitudes(tree: ast.AST) -> Iterator[int]:
    """`a.lon - b.lon`, `b[1] - a[1]` of two places, and `lon + x`, not turned into -180 to 180."""
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub))):
            continue
        if any(isinstance(side, ast.Constant) for side in (node.left, node.right)):
            continue  # half a degree further on, or a whole turn
        sides = [is_longitude(side) for side in (node.left, node.right)]
        places = [second_of(side) for side in (node.left, node.right)]
        if isinstance(node.op, ast.Sub) and any(places):
            # `b[1] - a[1]` where `b[0] - a[0]` is taken too, and `lon - a[1]`.
            stands_by = ast.unparse(statement_of(node, parents))
            if not (all(places) and f"{places[0]}[0] - {places[1]}[0]" in stands_by) and not any(sides):
                continue
        elif not (all(sides) or (isinstance(node.op, ast.Add) and any(sides))):
            continue
        around: ast.AST | None = node
        while around is not None and not isinstance(around, ast.stmt):
            if called(around).rsplit(".", 1)[-1] in TURNS:
                break
            around = parents.get(around)
        else:
            yield node.lineno


NOT_YET = re.compile(r"(fresh|partial|new)\b")  # named so: what is written there takes the file's place when it is whole


def writes(tree: ast.AST) -> Iterator[int]:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = called(node)
        if NOT_YET.match(name) or (node.args and NOT_YET.match(ast.unparse(node.args[0]))):
            continue
        mode = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "mode"), None)
        if name.endswith((".write_text", ".write_bytes")):
            yield node.lineno
        elif name == "open" and isinstance(mode, ast.Constant) and set(str(mode.value)) & set("wx"):
            yield node.lineno


def lost_zeros(tree: ast.AST) -> Iterator[int]:
    """`(offset() or 1.0) < LIMIT`: nothing measured and a measure of 0 are taken for the same."""
    for node in ast.walk(tree):
        for side in (node.left, *node.comparators) if isinstance(node, ast.Compare) else ():
            if isinstance(side, ast.BoolOp) and isinstance(side.op, ast.Or) and isinstance(side.values[-1], ast.Constant):
                if isinstance(side.values[-1].value, (int, float)) and side.values[-1].value:
                    yield node.lineno


def runways_as_written(tree: ast.AST) -> Iterator[int]:
    """`name.lstrip("0")` once more, or one name looked for among the ends of `name.split("/")` as it is written."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and last_name(node.func) == "lstrip":
            if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "0":
                yield node.lineno
        if isinstance(node, ast.Compare) and isinstance(node.ops[0], (ast.In, ast.NotIn)):
            among = [part.value if isinstance(part, ast.Starred) else part for part in getattr(node.comparators[0], "elts", ())]
            for part in (*node.comparators, *among):
                if isinstance(part, ast.Call) and last_name(part.func) == "split" and part.args:
                    if isinstance(part.args[0], ast.Constant) and part.args[0].value == "/":
                        yield node.lineno


def quiet_threads(tree: ast.AST) -> Iterator[int]:
    for node in ast.walk(tree):
        if called(node).endswith("Thread") and isinstance(node, ast.Call):
            given = {keyword.arg: keyword.value for keyword in node.keywords}
            daemon = given.get("daemon")
            if "name" not in given or not (isinstance(daemon, ast.Constant) and daemon.value is True):
                yield node.lineno


def whole_answers(tree: ast.AST) -> Iterator[int]:
    """`.read()` with no size, and an answer taken whole from an address that is not this computer's."""
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and called(node).endswith((".rfile.read", "response.read", "answer.read"))
            and not node.args
        ):
            yield node.lineno
        if called(node) in ("httpx.get", "httpx.post", "client.get", "client.post"):
            yield node.lineno


def without_time_limit(tree: ast.AST) -> Iterator[int]:
    for node in ast.walk(tree):
        wants = called(node).startswith("httpx.") and called(node).rsplit(".", 1)[-1] in ("get", "post", "stream", "Client")
        wants = wants or called(node) in ("urlopen", "urllib.request.urlopen", "socket.create_connection")
        wants = wants or called(node) in ("subprocess.run", "subprocess.check_output")
        if wants and isinstance(node, ast.Call) and not any(keyword.arg == "timeout" for keyword in node.keywords):
            yield node.lineno


def swallowed(tree: ast.AST) -> Iterator[int]:
    """`except Exception:` and nothing done about it: the line has to have a word on why."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and (
            node.type is None or ast.unparse(node.type) in ("Exception", "BaseException")
        ):
            if len(node.body) == 1 and isinstance(node.body[0], (ast.Pass, ast.Continue)):
                yield node.body[0].lineno


def own_attributes_asked_for(tree: ast.AST) -> Iterator[int]:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and called(node) == "getattr"
            and ast.unparse(node.args[0]) == "self"
            and len(node.args) == 3
        ):
            yield node.lineno


def shutdowns(tree: ast.AST) -> Iterator[int]:
    """One side of a connection closed, with nothing there to catch that the other side has gone already."""
    caught = {
        inside
        for node in ast.walk(tree)
        if isinstance(node, ast.Try) or (isinstance(node, ast.With) and "suppress(" in ast.unparse(node.items[0]))
        for inside in ast.walk(node)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and called(node).endswith(".shutdown") and node.args and node not in caught:
            yield node.lineno


def ports_chosen_beforehand(tree: ast.AST) -> Iterator[int]:
    """A socket of the test's own opened on port 0: its number is for something that opens it later."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and called(node).endswith((".bind", "create_server")) and node.args:
            address = node.args[0]
            if isinstance(address, ast.Tuple) and ast.unparse(address.elts[-1]) == "0":
                yield node.lineno


CONTROLLERS = tuple(
    f"{name}.py"
    for name in "engine ifr vfr notower circuits answers questions emergency holding restrictions arrivalplan vectors fitting "
    "reroute taxi traffic centers".split()
)

RULES = {
    "longitude": Rule(
        "Across the date line 179.9 and -179.9 are twelve miles apart: centres, stations and airports there were not found.",
        flat_longitudes,
        bad="def f(a, b):\n    return abs(a.lon - b.lon) < 1",
        good="def f(a, b):\n    return abs(wrap_lon(a.lon - b.lon)) < 1",
    ),
    "zero": Rule(
        "An aircraft exactly on the centreline was 1.0 mile from it, so `0.0 or 1.0` told it to hold short of the runway it "
        "was on: ask whether it is None.",
        lost_zeros,
        bad="def f():\n    return (offset() or 1.0) < 0.05",
        good="def f(off):\n    return (off is not None and off < 0.05) or (off or 0.0) > 3",
    ),
    "runway name": Rule(
        "The airport's 4R is 04R to the taxi network, the procedures and many plans: compared as text, no taxi route, no "
        "approach and no SID was found for the runways 1 to 9. Compare them by navdata.end_key.",
        runways_as_written,
        bad="def f(runway, names):\n    return [n for n in names if runway in n.split('/')]",
        good="def f(runway, names):\n    return [n for n in names if end_key(runway) in map(end_key, n.split('/'))]",
        home=("navdata.py",),
    ),
    "write": Rule(
        "Settings were lost when the app was closed while it wrote them: a file somebody reads again is written with "
        "config.write_whole, which leaves the old one or the new one.",
        writes,
        bad="def f(p):\n    p.write_text('x')",
        good="def f(p):\n    write_whole(p, 'x')",
        home=("config.py", "battery.py"),  # and a developer's sweeps
    ),
    "clock": Rule(
        "A controller's time is the sim's, which stops when it is paused: engine.clock, not the computer's clock.",
        calls("time.time", "time.monotonic", "time.perf_counter", "time.sleep", "datetime.now", "datetime.datetime.now"),
        bad="def f():\n    return time.monotonic()",
        good="def f(engine):\n    return engine.clock()",
        only=CONTROLLERS,
    ),
    "database": Rule(
        "One SQLite connection used by several threads gave one the row another had asked for: AirportDB opens one for each.",
        calls("sqlite3.connect"),
        bad="def f(p):\n    return sqlite3.connect(p)",
        good="def f(p):\n    return AirportDB(p)",
        home=("navdata.py",),
    ),
    "thread": Rule(
        "A thread that is no daemon keeps the engine running after the window is closed, and one with no name cannot be "
        "found in a report.",
        quiet_threads,
        bad="def f():\n    threading.Thread(target=f).start()",
        good="def f():\n    threading.Thread(target=f, name='f', daemon=True).start()",
    ),
    "whole answer": Rule(
        "An answer from the network was read whole, however large: read it by pieces, up to a limit.",
        whole_answers,
        bad="def f():\n    return httpx.get(URL, timeout=5).json()",
        good="def f():\n    with httpx.stream('GET', URL, timeout=5) as answer:\n        return limited(answer)",
        home=("xpbridge.py",),  # the sim, on this computer
    ),
    "time limit": Rule(
        "A call to a service or a program that never answers held the radio: every one has a time limit.",
        without_time_limit,
        bad="def f():\n    return subprocess.run(['x'])",
        good="def f():\n    return subprocess.run(['x'], timeout=5)",
    ),
    "swallowed": Rule(
        "An error nobody hears of is a fault nobody finds: say on that line what is lost by going on.",
        swallowed,
        bad="def f():\n    try:\n        g()\n    except Exception:\n        pass",
        good="def f():\n    try:\n        g()\n    except OSError:\n        pass",
        a_word_will_do=True,
    ),
    "own attribute": Rule(
        "The second radio asked itself for an engine nobody had given it, got None, and never used the real runways: "
        "written plainly, the type checker finds what is not there.",
        own_attributes_asked_for,
        bad="def f(self):\n    return getattr(self, 'engine', None)",
        good="def f(self, one):\n    return self.engine or getattr(one, 'engine', None)",
    ),
    "port": Rule(
        "CI failed when another program took the port a test had looked for: open port 0 and ask what it became.",
        ports_chosen_beforehand,
        bad="def free_port():\n    with socket.socket() as s:\n        s.bind(('127.0.0.1', 0))\n        return s.getsockname()[1]",
        good="def f():\n    server = serve(handle, '127.0.0.1', 0)\n    return server.socket.getsockname()[1]",
        tests=True,
    ),
    "shutdown": Rule(
        "macOS refuses to shut down a connection the other side has closed: a test failed there and nowhere else.",
        shutdowns,
        bad="def f(client):\n    client.shutdown(socket.SHUT_WR)",
        good="def f(client):\n    try:\n        client.shutdown(socket.SHUT_WR)\n    except OSError:\n        pass",
        tests=True,
    ),
}
ALLOWED = re.compile(r"# allowed\(([a-z ]+)\): \S")


@pytest.mark.parametrize("name", RULES)
def test_the_engine_keeps_the_rule(name):
    rule, faults = RULES[name], []
    for path in sorted(TESTS.glob("*.py")) if rule.tests else MODULES:
        if path.name in rule.home or (rule.only and path.name not in rule.only):
            continue
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        for number in sorted(set(rule.find(ast.parse(text)))):
            near = lines[max(number - 2, 0) : number]  # on the line, or the one above it
            if rule.a_word_will_do and re.search(r"#\s*\w+ \w+", near[-1]):
                continue
            if not any((found := ALLOWED.search(line)) and found[1] == name for line in near):
                faults.append(f"{path.name}:{number}: {lines[number - 1].strip()[:100]}")
    assert not faults, f"{rule.why}\nIf it is right here, say why: # allowed({name}): ...\n" + "\n".join(faults)


@pytest.mark.parametrize("name", RULES)
def test_the_rule_finds_what_it_is_there_for(name):
    assert list(RULES[name].find(ast.parse(RULES[name].bad)))
    assert not list(RULES[name].find(ast.parse(RULES[name].good)))


def test_the_rules_name_modules_there_are():
    there = {path.name for path in MODULES}
    for rule in RULES.values():
        assert set(rule.only + rule.home) <= there


# ---- patterns that try every way to match ------------------------------------------------------------------------------

LONG = 1000
HOSTILE = [
    text * (LONG // len(text)) for text in ("1", "1 ", "12 ", "A", "a ", " ", "RY 1", "0.", "KJFK ", "/", "-1", "ab,", "\n")
]
PATTERN_LIMIT_S = 0.5
# A little longer each time, and no longer once it is slow. From one length to the next the time grows a few times at most,
# so that a pattern that would take years is stopped after seconds, on a quick computer as on a slow one.
SIZES = (*range(16, 60, 2), *range(60, 200, 10), *range(200, LONG + 1, 40))
sre_parser: Any = re._parser  # type: ignore[attr-defined]  # a pattern taken apart, as Python itself does


def patterns() -> Iterator[tuple[str, re.Pattern]]:
    for path in MODULES:
        if path.stem in ("__main__",):
            continue
        found = import_module(f"proatc.{path.stem}")
        for name, value in vars(found).items():
            for each in value.values() if isinstance(value, dict) else value if isinstance(value, (list, tuple)) else (value,):
                for one in each if isinstance(each, (list, tuple)) else (each,):
                    if isinstance(one, re.Pattern):
                        yield f"{path.stem}.{name}", one


def fitting(parsed: Any, rng: random.Random, many: int) -> str:
    """A text the pattern fits, with `many` of whatever it may have any number of."""
    said = ""
    for operation, about in parsed:
        name = str(operation)
        if name == "LITERAL":
            said += chr(about)
        elif name == "IN":
            what, value = rng.choice(about)
            if str(what) == "LITERAL":
                said += chr(value)
            elif str(what) == "RANGE":
                said += chr(rng.randint(*value))
            else:
                said += {"CATEGORY_DIGIT": "1", "CATEGORY_SPACE": " ", "CATEGORY_WORD": "A"}.get(str(value), "x")
        elif name in ("ANY", "NOT_LITERAL"):
            said += "x"
        elif name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
            least, most, inner = about
            times = max(least, many) if most > 60 else rng.choice((least, most))
            said += "".join(fitting(inner, rng, many if times < 4 else 1) for _ in range(times))
        elif name == "SUBPATTERN":
            said += fitting(about[3], rng, many)
        elif name == "ATOMIC_GROUP":
            said += fitting(about, rng, many)
        elif name == "BRANCH":
            said += fitting(rng.choice(about[1]), rng, many)
    return said


def made_for(pattern: re.Pattern, size: int) -> Iterator[str]:
    """Texts the pattern fits up to somewhere near their end: it has to try every other way before it gives up."""
    source = pattern.pattern.decode("latin-1") if isinstance(pattern.pattern, bytes) else pattern.pattern
    rng, parsed = random.Random(source), sre_parser.parse(source, pattern.flags & ~re.UNICODE)
    for _ in range(4):
        text = fitting(parsed, rng, size)[: 4 * LONG]
        yield text[: rng.randint(len(text) // 2, len(text))]


def slow(pattern: re.Pattern) -> float:
    """The longest it takes on a text made to be slow, in seconds of the processor: others at work do not count."""
    worst = 0.0
    empty = b"" if isinstance(pattern.pattern, bytes) else ""
    texts = [*HOSTILE, *made_for(pattern, 12), *made_for(pattern, 20), *made_for(pattern, 28), *made_for(pattern, 200)]
    for text in texts:
        for size in SIZES:
            hostile = text[:size] + "!"
            began = time.process_time()
            pattern.search(hostile.encode("utf-8", "replace") if isinstance(empty, bytes) else hostile)
            worst = max(worst, time.process_time() - began)
            if worst > PATTERN_LIMIT_S:
                return worst
            if size > len(text):
                break
    return worst


def test_no_pattern_freezes_on_a_text_made_for_it():
    """A crafted ATIS froze the engine for a minute. Every pattern of every module is tried on what makes them slow."""
    every = list(patterns())
    assert len(every) > 100
    assert not {name: f"{took:.1f} s" for name, pattern in every if (took := slow(pattern)) > PATTERN_LIMIT_S}


def test_a_pattern_that_freezes_is_found():
    assert slow(re.compile(r"(?:\d+\s*)+X")) > PATTERN_LIMIT_S
    assert slow(re.compile(r"PAGE (?:[A-F]{1,2}(?:, )?)*X")) > PATTERN_LIMIT_S  # only after a word of its own


# ---- the judges -----------------------------------------------------------------------------------------------------

# A judge that turns away ("if it is on the ground: return") judges nothing, and passes. A fault that reached a pilot, a
# runway never cleared for crossing, was under one of these: "not the runway it leaves from". How many there are in each
# with no word of why (a comment on the line, or above it). It may only become less: a new one says why.
LOOKS_AWAY = {
    "anypilot.py": 33,
    "charted_pilot.py": 5,
    "invariants.py": 6,
    "test_charted_flights.py": 23,
}


def looks_away(source: str) -> list[int]:
    """The lines where a judge ends, or goes on to the next, on a condition and without a reason."""
    lines, found = source.split("\n"), []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.If) or len(node.body) != 1:
            continue
        last = node.body[0]
        if isinstance(last, ast.Continue) or (isinstance(last, ast.Return) and last.value is None):
            near = lines[max(0, node.lineno - 2) : last.lineno]
            if not any("#" in line for line in near):
                found.append(last.lineno)
    return sorted(found)


@pytest.mark.parametrize("name", LOOKS_AWAY)
def test_a_judge_that_looks_away_says_why(name):
    found = looks_away((Path(__file__).parent / name).read_text(encoding="utf-8"))
    assert len(found) <= LOOKS_AWAY[name], f"one of these is new and does not say why: {name}, lines {found}"
    assert len(found) == LOOKS_AWAY[name], f"fewer than before: write {len(found)} in LOOKS_AWAY"


def test_a_judge_that_looks_away_is_found():
    assert looks_away("def f(x):\n    if x:\n        return\n    g()") == [3]
    assert looks_away("for x in y:\n    if x:\n        continue  # it is on the ground\n") == []
    assert looks_away("def f(x):\n    if x:\n        return 3\n") == []
