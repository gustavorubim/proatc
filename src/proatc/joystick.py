"""Push-to-talk, and hotkeys, on joystick or yoke buttons.

Buttons are read with pygame (SDL) on a background thread. X-Plane keeps reading the same
device: both programs can listen to a joystick at once.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

log = logging.getLogger(__name__)

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")  # no window: only the joystick subsystem is used
os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")  # the sim has the focus, not us
# SDL takes the signals that end a program for itself, as an event that nobody here reads: on Linux and macOS the engine
# told to stop went on running after the window had closed.
os.environ.setdefault("SDL_NO_SIGNAL_HANDLERS", "1")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")


class JoystickButtons(threading.Thread):
    """Calls `on_change(pressed)` for one bound button, and can report the next button pressed."""

    def __init__(self, on_change: Callable, device: str | None = None, button: int | None = None) -> None:
        super().__init__(name="joystick", daemon=True)
        self.on_change = on_change
        self.device, self.button = device, button
        self._halt = threading.Event()
        self._capture: Callable[[str, int], None] | None = None  # callback(device name, button) for the next press
        self._lock = threading.Lock()
        self._looked = False
        self.names: list[str] = []
        self.error = ""  # why no joystick can be read, or why the last reading failed
        self.on_state = lambda: None  # joysticks were looked for: `names` or `error` are new
        self._buttons = lambda: ()  # the other buttons to watch, as (device, number)
        self._on_button = lambda device, number: None

    def bind(self, device: str | None, button: int | None) -> None:
        with self._lock:
            self.device, self.button = device, button

    def watch(self, buttons: Callable, on_button: Callable) -> None:
        """Call `on_button(device, number)` when one of `buttons()` is pressed, beside the bound one."""
        self._on_button, self._buttons = on_button, buttons

    def capture(self, callback: Callable[[str, int], None]) -> None:
        """Report the next button pressed on any joystick, once."""
        with self._lock:
            self._capture = callback

    def cancel_capture(self) -> None:
        with self._lock:
            self._capture = None

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        try:
            import pygame

            pygame.display.init()
            pygame.joystick.init()
        except Exception as error:  # no joystick support on this machine: keyboard push-to-talk still works
            log.warning("joysticks cannot be read: %s: %s", type(error).__name__, error)
            self._found([], f"{type(error).__name__}: {error}")
            return
        sticks: dict[str, Any] = {}
        was_down = False
        previous: dict[tuple[str, int], bool] = {}
        last_scan = 0.0
        while not self._halt.wait(0.02):
            try:
                pygame.event.pump()
                if time.monotonic() - last_scan > 3:  # devices plugged in later are picked up
                    last_scan = time.monotonic()
                    sticks = {}
                    for index in range(pygame.joystick.get_count()):
                        stick = pygame.joystick.Joystick(index)
                        sticks.setdefault(stick.get_name(), stick)
                    self._found(list(sticks), "")
                with self._lock:
                    device, button, capture = self.device, self.button, self._capture
                watched = {(name, number) for name, stick in sticks.items() for number in range(stick.get_numbuttons())}
                if not capture:
                    watched &= set(self._buttons())
                # Only a button that goes down while it is watched counts. A switch that is on all the time (the magnetos
                # or the gear lever of a yoke or throttle) was taken for the button pressed as soon as one was asked for.
                for name, number in list(previous):
                    if (name, number) not in watched:
                        del previous[(name, number)]
                for name, number in sorted(watched):
                    down = bool(sticks[name].get_button(number))
                    pressed = down and previous.get((name, number)) is False
                    previous[(name, number)] = down
                    if pressed and capture:
                        self.cancel_capture()
                        capture(name, number)
                        capture = None
                        break
                    if pressed:
                        self._on_button(name, number)
                stick = sticks.get(device) if device else None
                down = bool(stick and button is not None and button < stick.get_numbuttons() and stick.get_button(button))
                if down != was_down:
                    was_down = down
                    self.on_change(down)
            except Exception as error:
                self._found(self.names, f"{type(error).__name__}: {error}")
                time.sleep(1)  # a device unplugged mid-read: try again on the next scan
                last_scan = 0.0

    def _found(self, names: list[str], error: str) -> None:
        if (names, error) != (self.names, self.error) or not self._looked:
            self.names, self.error, self._looked = names, error, True
            self.on_state()
