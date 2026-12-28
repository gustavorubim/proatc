"""Global push-to-talk key. Works while X-Plane has focus."""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

from pynput import keyboard

from .config import NO_KEY

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from .hotkeys import Hotkeys

    type Key = keyboard.Key | keyboard.KeyCode

log = logging.getLogger(__name__)


def _parse_key(name: str) -> Key | None:
    """The key of this name; None for no key at all."""
    if name == NO_KEY:
        return None
    if len(name) == 1:
        return keyboard.KeyCode.from_char(name)
    try:
        return getattr(keyboard.Key, name)
    except AttributeError:
        raise ValueError(f"Unknown push-to-talk key '{name}'. Use a pynput key name such as ctrl_r or f13.") from None


def _same_key(one: Any, other: Any) -> bool:
    """Whether two reports are of one key. A letter let go with Shift or Ctrl down is reported as another character
    than when it was pressed ("v", "V", a control character): the microphone stayed on."""
    if one == other:
        return True
    if not isinstance(one, keyboard.KeyCode) or not isinstance(other, keyboard.KeyCode):
        return False
    if one.vk is not None and one.vk == other.vk:
        return True
    return bool(one.char and other.char and one.char.lower() == other.char.lower())


class PushToTalk:
    def __init__(
        self,
        key_name: str,
        on_down: Callable[[], Any] | None = None,
        on_up: Callable[[], Any] | None = None,
        hotkeys: Hotkeys | None = None,
    ) -> None:
        self.key = _parse_key(key_name)
        self.hotkeys = hotkeys  # hears the same keys (hotkeys.py): one listener for both
        self.on_down = on_down  # called once each time transmission starts
        self.on_up = on_up  # called once each time it ends: the key let go, a window gone, or too long
        self.pressed = threading.Event()
        self.released = threading.Event()
        self.released.set()
        # A press, a release, and the microphone opened late for a press, one at a time: a key let go cannot be
        # followed by the microphone opening for it.
        self.lock = threading.RLock()
        self.presses = 0  # which press this is: a job for an earlier one does not open the microphone
        self._held: Key | None = None  # the key as it was reported when it went down
        self._listener = keyboard.Listener(on_press=self._on_press, on_release=self._on_release)

    def set_key(self, key_name: str) -> None:
        key = _parse_key(key_name)
        if self._held is not None:  # changed while it is down: its release will not be recognised
            self._held = None
            self.release()
        self.key = key

    def is_key(self, key: Any) -> bool:
        return self.key is not None and key is not None and _same_key(key, self.key)

    def _on_press(self, key: Any, injected: bool = False) -> None:
        try:
            if self.hotkeys is not None and self.hotkeys.key_down(key):
                return  # a hotkey is being recorded
        except Exception:  # an error here would end the listener, and push-to-talk with it
            log.exception("a key could not be looked up among the hotkeys")
        if self.key is not None and _same_key(key, self.key):  # a key the system cannot name comes as None too
            self._held = key
            self.press()

    def _on_release(self, key: Any, injected: bool = False) -> None:
        try:
            if self.hotkeys is not None:
                self.hotkeys.key_up(key)
        except Exception:
            log.exception("a key let go could not be looked up among the hotkeys")
        if (self.key is not None and _same_key(key, self.key)) or (self._held is not None and _same_key(key, self._held)):
            self._held = None
            self.release()

    def press(self) -> None:
        """Start transmitting. Also called by the desktop app's hold-to-talk button."""
        with self.lock:
            if not self.pressed.is_set():
                self.presses += 1
                self.released.clear()
                self.pressed.set()
                if self.on_down:
                    self.on_down()

    def release(self) -> None:
        with self.lock:
            was_down = self.pressed.is_set()
            self.pressed.clear()
            self.released.set()
            if was_down and self.on_up:
                self.on_up()

    def start(self) -> None:
        self._listener.start()

    def stop(self) -> None:
        self._listener.stop()

    def listening(self) -> bool:
        """Whether the keyboard listener is running. It stops by itself where it cannot work."""
        return self._listener.is_alive()
