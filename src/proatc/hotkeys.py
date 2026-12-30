"""Radio calls on a key, a key combination or a joystick button, recorded by pressing it.

Nothing is mapped until the pilot records something in the settings. A key is only listened to: X-Plane, and any other
program, still gets it. What a mapping does is chosen from ACTIONS: a call by its name, the call at a place on the screen,
the highlighted one, or something else the radio can do. A call goes out only when it is one of those on offer, exactly as
if its button had been clicked.

A mapping is kept as {"action": …, "on": …, "label": …}. "on" is "key:<modifiers>:<key>" or "button:<number>:<device>";
"label" is how the pilot's keyboard names it, as it was when it was recorded.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from typing import Any, TypeGuard

log = logging.getLogger(__name__)

RECORD_S = 15.0  # how long a recording waits for the press
REPEAT_S = 1.5  # a key held down is reported again within this; later, its release was missed (the screen was locked)
CHANGED_S = 0.8  # the calls on the screen changed so little ago that the pilot may have pressed for the ones before
MAX_HOTKEYS = 100
PLACES = 9

# Every call that has one fixed name, by when it is made. A name may stand for the labels one call has in different
# countries or phases, tried in this order; one that ends in " *" is any that begins so ("Divert to KDEN"). tests/test_hotkeys.py holds the list to the calls there are.
CALLS: dict[str, tuple[tuple[str, Sequence[str]], ...]] = {
    "Answers": tuple(
        (name, (name,))
        for name in (
            "Read back", "Say again", "Affirm", "Negative", "Unable", "Able now", "Stand by",
            "Correcting", "Confirm level", "Verify altitude", "Set in error",
        )
    ),
    "On the ground": tuple(
        (name, labels or (name,))
        for name, *labels in (
            ("Request IFR clearance", "Request IFR clearance", "Request IFR clearance…"), ("Request VFR departure",),
            ("Request push and start",), ("Request taxi",), ("Taxiing",), ("Progressive taxi",), ("Holding short",),
            ("Ready for departure",), ("Lined up",), ("Departing",), ("Runway vacated", "Runway vacated", "Clear of runway"),
            ("Taxi back",), ("Return to the gate or stand", "Return to gate", "Return to stand"), ("Ready to proceed",),
            ("Wait for weather",), ("Continue as filed",), ("New route", "New route…"),
        )
    ),
    "In the air": tuple(
        (name, labels or (name,))
        for name, *labels in (
            ("Check in",), ("Climbing",), ("Passing by",), ("Reaching",), ("Request climb",), ("Request descent",),
            ("Descend via arrival",), ("Request direct", "Request direct *", "Direct to…"), ("Deviate left",), ("Deviate right",),
            ("Clear of weather",), ("Back on frequency",), ("Position report",), ("Request hold",), ("Expected approach",),
            ("Request vectors",), ("Ready for approach",), ("Request visual approach",), ("Request short approach",),
            ("Request normal speed",), ("Established",), ("Field in sight",), ("Going around",), ("Destination weather",),
            ("Wind check",), ("Wind and pressure",), ("Cancel IFR",),
        )
    ),
    "Visual flying": tuple(
        (name, labels or (name,))
        for name, *labels in (
            ("Inbound for landing", "Inbound for landing", "Inbound", "Join the circuit"), ("Request flight following",),
            ("Request traffic service",), ("Request basic service",), ("Request flight information",),
            ("Cancel radar service",), ("Own navigation",), ("Request zone transit",), ("Leaving the zone",),
            ("Leaving the area",), ("Remain outside",), ("Request special VFR",), ("Request circuits",),
            ("Taxi for circuits",), ("Departing, staying in the pattern",), ("Airport advisory",), ("Overhead",), ("Downwind",), ("Base",),
            ("Final",), ("Extend downwind",), ("Short approach",), ("Orbit",), ("Touch and go",), ("Low approach",),
            ("Full stop",),
        )
    ),
    "Trouble": tuple(
        (name, labels or (name,))
        for name, *labels in (
            ("Declare an emergency",), ("Pan-pan",), ("Minimum fuel",), ("Fuel remaining",), ("Cancel emergency",),
            ("Divert", "Divert to *", "Divert to…"), ("Radio check",),
        )
    ),
}  # fmt: skip
LABELS = {f"call:{name}": labels for calls in CALLS.values() for name, labels in calls}
ACTIONS: list[dict] = [
    {"id": "next", "name": "The highlighted call", "group": "Calls on the screen"},
    *({"id": f"place:{n}", "name": f"Call {n} on the screen", "group": "Calls on the screen"} for n in range(1, PLACES + 1)),
    {"id": "tune", "name": "Tune the frequency given", "group": "Radio"},
    {"id": "what_next", "name": "What do I say?", "group": "Radio"},
    {"id": "explain", "name": "Explain the last instruction", "group": "Radio"},
    {"id": "copilot", "name": "Copilot on or off", "group": "Radio"},
    *({"id": f"call:{name}", "name": name, "group": group} for group, calls in CALLS.items() for name, _ in calls),
]
NAMES = {action["id"]: action["name"] for action in ACTIONS}

MODIFIERS = ("ctrl", "alt", "shift", "cmd")
RESERVED = {"key:ctrl,shift:vk66": "switches between the window and the radio bar",
            "key:ctrl,shift:=b": "switches between the window and the radio bar",
            "key:shift,cmd:vk11": "switches between the window and the radio bar"}  # fmt: skip
KEY_LABELS = {"space": "Space", "enter": "Enter", "tab": "Tab", "backspace": "Backspace", "page_up": "Page Up",
              "page_down": "Page Down", "caps_lock": "Caps Lock", "num_lock": "Num Lock", "scroll_lock": "Scroll Lock",
              "print_screen": "Print Screen"}  # fmt: skip
NUMPAD = {**{0x60 + n: f"Num {n}" for n in range(10)},
          0x6A: "Num *", 0x6B: "Num +", 0x6D: "Num -", 0x6E: "Num .", 0x6F: "Num /"}  # fmt: skip
MAC_DIGITS = {18: "1", 19: "2", 20: "3", 21: "4", 23: "5", 22: "6", 26: "7", 28: "8", 25: "9", 29: "0"}


def modifier(key: Any) -> str | None:
    """ "ctrl", "alt", "shift" or "cmd" for one of those keys, left or right; None for any other."""
    name = getattr(key, "name", None) or ""
    family = name.split("_")[0]
    return family if family in MODIFIERS else None


def modifier_label(family: str, system: str) -> str:
    if family == "cmd":
        return {"darwin": "Cmd", "win32": "Win"}.get(system, "Super")
    return "Option" if family == "alt" and system == "darwin" else family.capitalize()


def key_name(key: Any, system: str | None = None) -> tuple[str, str] | None:
    """One key, not a modifier: how it is kept, and what it is called. None for one the system cannot tell apart.

    Windows and macOS give each key a number of its own, whatever is held with it. X11 gives the character the key makes
    with what is held; a mapping holds that too, so the same press is always the same."""
    system = system or sys.platform
    name = getattr(key, "name", None)
    if name:
        return name, KEY_LABELS.get(name, name.replace("_", " ").title())
    vk, char = getattr(key, "vk", None), getattr(key, "char", None)
    shown = char.upper() if char and char.isprintable() and not char.isspace() else None
    if system.startswith("linux") and char and shown:
        return f"={char.lower()}", shown
    if vk is not None:
        if system == "win32":
            shown = NUMPAD.get(vk) or (chr(vk) if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A else None) or shown
        elif system == "darwin":
            shown = MAC_DIGITS.get(vk) or shown
        return f"vk{vk}", shown or f"Key {vk}"
    return (f"={char.lower()}", shown) if char and shown else None


def is_function_key(name: str) -> bool:
    return name[:1] == "f" and name[1:].isdigit()


def types(on: str) -> bool:
    """Whether pressing it also writes something, or moves about, in a text field: a key without Ctrl, Alt or Cmd that is
    not a function key."""
    if not on.startswith("key:"):
        return False
    _, held, name = on.split(":", 2)
    return not set(held.split(",")) & {"ctrl", "alt", "cmd"} and not is_function_key(name)


def button_on(device: str, number: int) -> str:
    return f"button:{number}:{device}"


def button_of(on: str) -> tuple[str, int] | None:
    if not on.startswith("button:"):
        return None
    _, number, device = on.split(":", 2)
    return device, int(number)


def _good(on: object) -> TypeGuard[str]:
    if not isinstance(on, str) or len(on) > 200 or on.count(":") < 2:
        return False
    kind, middle, last = on.split(":", 2)
    if kind == "button":
        return middle.isascii() and middle.isdigit() and len(middle) <= 4 and bool(last.strip())
    held = middle.split(",") if middle else []
    return kind == "key" and held == [name for name in MODIFIERS if name in held] and bool(last)


def readable(entries: list | str) -> list[dict]:
    """The mappings that can be used, as they are kept. One that cannot be read (another version's action, a file changed by
    hand) is left out by itself; so is a second one on the same key."""
    kept: dict[str, dict] = {}
    for entry in entries if isinstance(entries, list) else ():
        if not isinstance(entry, dict):
            continue
        action, on, label = entry.get("action"), entry.get("on"), entry.get("label")
        if isinstance(action, str) and action in NAMES and _good(on) and isinstance(label, str) and 0 < len(label) <= 120:
            kept.setdefault(on, {"action": action, "on": on, "label": label})
    return list(kept.values())[:MAX_HOTKEYS]


def valid(entries: list) -> bool:
    return isinstance(entries, list) and readable(entries) == entries


def _still_down(key: Any) -> bool:
    """Windows: whether a modifier reported as pressed is down now. Its release goes unseen when it comes on the lock
    screen or in a program run as administrator, and every later press would be taken for a combination."""
    system: str = sys.platform
    if system != "win32":
        return True
    vk = getattr(getattr(key, "value", None), "vk", None)
    if vk is None:
        return True
    import ctypes

    return bool(ctypes.windll.user32.GetAsyncKeyState(int(vk)) & 0x8000)  # type: ignore[attr-defined]  # Windows only


class Hotkeys:
    """Turns presses into what was mapped to them, and records new ones.

    Keys come in on the keyboard listener's thread, which Windows takes away from a program that is slow in it, and buttons
    on the joystick's: both only put the press in a queue. The rest is done on a thread of its own."""

    def __init__(self, act: Callable, save: Callable, tell: Callable, talk_key: Callable=lambda key: False, talk_button: Callable=lambda: None, talking: Callable=lambda: False,
                 still_down: Callable=_still_down, clock: Callable=time.monotonic, system: str | None = None) -> None:  # fmt: skip
        self.act = act  # (action, call): do it; `call` is the suggested call for one that is a call
        self.save = save  # (entries): keep them, and use them from now on
        self.tell = tell  # (text): a line in the window
        self.talk_key, self.talk_button, self.talking = talk_key, talk_button, talking
        self.still_down, self.clock, self.system = still_down, clock, system or sys.platform
        self.entries: list[dict] = []
        self.recording: str | None = None  # the action being recorded
        self.note = ""  # what came of the last recording, for the settings
        self.typing = False  # a text field of the app's own window has the keyboard
        self.on_change = lambda: None  # recording began or ended
        self._replaces: str | None = None
        self._until = 0.0
        self._held: dict = {}  # modifiers down, by their own key
        self._down: dict[str, float] = {}  # other keys down, and when each was last reported
        self._calls: list[dict] = []
        self._before: list[dict] = []
        self._changed_at = float("-inf")
        self._frequency: str | None = None
        self._lock = threading.RLock()
        self._queue: queue.Queue = queue.Queue(maxsize=64)
        self._thread: threading.Thread | None = None

    # ---- its thread -----------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="hotkeys", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._put(None)

    def _put(self, item: tuple | None) -> None:
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            pass  # sixty-four presses behind: these are not calls any more

    def _run(self) -> None:
        while True:
            try:
                item = self._queue.get(timeout=0.5 if self.recording else None)
            except queue.Empty:
                self.time_out()
                continue
            if item is None:
                return
            self.do(item)

    def do(self, item: tuple) -> None:
        kind, *rest = item
        try:
            if kind == "press":
                self._pressed(*rest)
            elif kind == "record":
                self._recorded(*rest)
        except Exception as error:
            log.exception("a hotkey failed")
            self.tell(str(error) or type(error).__name__)

    def drain(self) -> None:
        """Do all that waits, on this thread (for tests)."""
        while not self._queue.empty():
            item = self._queue.get_nowait()
            if item is not None and item != ("wake",):
                self.do(item)

    # ---- what is pressed --------------------------------------------------------

    def key_down(self, key: Any) -> bool:
        """A key went down, or is held and reported again. True when it was taken for a recording: it is not to talk."""
        if key is None:
            return self.recording is not None
        with self._lock:
            now = self.clock()
            if modifier(key):
                self._held[key] = now
                return self.recording is not None
            named = key_name(key, self.system)
            if named is None:
                return self.recording is not None
            name, label = named
            repeated = now - self._down.get(name, float("-inf")) < REPEAT_S
            self._down[name] = now
            if repeated:
                return self.recording is not None
            self._held = {held: when for held, when in self._held.items() if self.still_down(held)}
            families = [family for family in MODIFIERS if family in {modifier(held) for held in self._held}]
            on = f"key:{','.join(families)}:{name}"
            if self.recording:
                talk = self.talk_key(key) or any(self.talk_key(held) for held in self._held)
                shown = "+".join([*(modifier_label(family, self.system) for family in families), label])
                self._put(("record", self.recording, "" if name == "esc" else on, shown, talk))
                return True
            if self.talk_key(key) or (self.typing and not is_function_key(name)):
                return False
        self._fire(on)
        return False

    def key_up(self, key: Any) -> None:
        with self._lock:
            if modifier(key):
                self._held.pop(key, None)
                return
            named = key_name(key, self.system)
            if named:
                self._down.pop(named[0], None)

    def button_down(self, device: str, number: int) -> None:
        self._fire(button_on(device, number))

    def button_recorded(self, device: str, number: int) -> None:
        talk = self.talk_button() == (device, number)
        if self.recording:
            self._put(("record", self.recording, button_on(device, number), f"{device}, button {number + 1}", talk))

    def buttons(self) -> set[tuple[str, int]]:
        """The joystick buttons to watch."""
        return {button for button in (button_of(entry["on"]) for entry in self.entries) if button}

    def _fire(self, on: str) -> None:
        action = next((entry["action"] for entry in self.entries if entry["on"] == on), None)
        if action and not self.recording and not self.talking():  # the microphone is open: a call now would talk over it
            self._put(("press", action, self.clock()))

    # ---- recording ----------------------------------------------------------------

    def record(self, action: str, replaces: str | None = None) -> None:
        """Map the next press to this action, in place of the mapping `replaces` when it is one."""
        if action not in NAMES:
            raise ValueError("That cannot be put on a key.")
        with self._lock:
            self.recording, self._replaces, self.note = action, replaces, ""
            self._until = self.clock() + RECORD_S
        self._put(("wake",))  # its thread now counts the time
        self.on_change()

    def cancel(self, note: str = "") -> None:
        with self._lock:
            was, self.recording, self.note = self.recording, None, note
        if was:
            self.on_change()

    def time_out(self) -> None:
        if self.recording and self.clock() >= self._until:
            self.cancel("Nothing was pressed.")

    def _recorded(self, action: str, on: str, label: str, talk: bool) -> None:
        with self._lock:
            if self.recording != action:
                return  # over already: the second of two keys pressed together
            replaces = self._replaces
        if not on:
            return self.cancel()
        if talk:
            return self.cancel(f"{label} is or holds the push-to-talk key. Nothing was changed.")
        if on in RESERVED:
            return self.cancel(f"{label} {RESERVED[on]}. Nothing was changed.")
        had = next((entry for entry in self.entries if entry["on"] == on and on != replaces), None)
        new = {"action": action, "on": on, "label": label[:120]}
        entries = [entry for entry in self.entries if entry is not had]
        at = next((i for i, entry in enumerate(entries) if entry["on"] == replaces), None)
        if at is None:
            entries.append(new)
        else:
            entries[at] = new
        if len(entries) > MAX_HOTKEYS:
            return self.cancel(f"{MAX_HOTKEYS} hotkeys are the most there can be.")
        moved = had is not None and had["action"] != action
        note = f"{label} was “{NAMES[had['action']]}” and is now “{NAMES[action]}”." if had is not None and moved else ""
        try:
            self.save(entries)
        except Exception as error:
            return self.cancel(f"{label} could not be saved: {error}")
        self.cancel(note)

    def remove(self, on: str) -> None:
        self.note = ""
        self.save([entry for entry in self.entries if entry["on"] != on])

    def use(self, entries: list[dict]) -> None:
        self.entries = readable(entries)

    def uses_key(self, key: Any) -> str | None:
        """The name of what this key is mapped to, alone or in a combination: it cannot be the push-to-talk key too."""
        named = None if modifier(key) else key_name(key, self.system)
        return self._name_where(lambda on: on.startswith("key:") and on.split(":", 2)[2] == named[0]) if named else None

    def uses_button(self, device: str, number: int) -> str | None:
        return self._name_where(lambda on: on == button_on(device, number))

    def _name_where(self, fits: Callable) -> str | None:
        return next((NAMES[entry["action"]] for entry in self.entries if fits(entry["on"])), None)

    # ---- the calls on the screen ------------------------------------------------------

    def shown(self, calls: list[dict], frequency: str | None) -> None:
        """What the window shows from now: a place on the screen means the call the pilot sees there."""
        with self._lock:
            if [call["label"] for call in calls] != [call["label"] for call in self._calls]:
                self._before, self._changed_at = self._calls, self.clock()
            self._calls, self._frequency = calls, frequency

    def _at(self, action: str, calls: list[dict]) -> dict | None:
        """The call on offer that an action sends."""
        if action == "next":
            return next((call for call in calls if call.get("primary")), None)
        if action.startswith("place:"):
            place = int(action.split(":")[1]) - 1
            return calls[place] if place < len(calls) else None
        for label in LABELS.get(action, ()):
            for call in calls:
                if call["label"] == label or (label.endswith(" *") and call["label"].startswith(label[:-1])):
                    return call
        return None

    def _pressed(self, action: str, at: float) -> None:
        if action in ("what_next", "explain", "copilot"):
            return self.act(action, None)
        with self._lock:
            calls, before, frequency = self._calls, self._before, self._frequency
            just_changed = at - self._changed_at < CHANGED_S  # or pressed before it did, and only read now
        if action == "tune":
            return self.act(action, frequency) if frequency else self.tell("No new frequency has been given to tune.")
        call = self._at(action, calls)
        if call is None:
            if not calls:
                return self.tell("There is no call to make now: tune a controller's frequency.")
            return self.tell(f"“{NAMES[action]}” is not a call to make now.")
        if just_changed and action.startswith(("place:", "next")):
            seen = self._at(action, before)
            if seen is not None and seen["label"] != call["label"]:
                return self.tell(f"The calls had just changed, so nothing was sent. Press again for “{call['label']}”.")
        if call.get("needs"):
            return self.tell(f"“{call['label']}” needs a place: choose it in the window.")
        self.act(action, call)

    def marked(self, calls: list[dict]) -> list[dict]:
        """The calls with the key of each, for the window to show on its button."""
        if not self.entries:
            return calls
        keys: dict[int, list[str]] = {}
        for entry in self.entries:
            call = self._at(entry["action"], calls)
            if call is not None:
                keys.setdefault(id(call), []).append(entry["label"])
        return [{**call, "hotkey": " or ".join(keys[id(call)])} if id(call) in keys else call for call in calls]

    def view(self) -> dict:
        """For the settings screen."""
        return {
            "keys": [{**entry, "name": NAMES[entry["action"]], "types": types(entry["on"])} for entry in self.entries],
            "recording": self.recording, "replaces": self._replaces if self.recording else None, "note": self.note,
        }  # fmt: skip
