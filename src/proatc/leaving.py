"""How the engine ends: when the app tells it to, and by itself when the app is gone.

The app stops the engine as its window closes. Up to 0.55.0 nothing else did: on Linux the signal was taken by the
joystick library and the engine ran on, and after a crash of the app nobody was there to send one. Its processes then
had to be found and ended by hand, and the controllers of a flight long over could still be heard.

- `on_stop`: a request to end (SIGTERM) closes the radio and ends the process, at once and whatever else is running.
- Windows has no such signal, only an end without warning. There the app asks for the page /leave (server.py) first.
- The same happens when the app's own process (PROATC_PARENT) is no longer there.
"""

from __future__ import annotations

import logging
import os
import signal
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any

log = logging.getLogger(__name__)

PARENT = "PROATC_PARENT"  # the app's process number, given by the app
LOOK_EVERY_S = 1.0
CLOSE_WITHIN_S = 2.0  # the app waits three seconds before it ends the engine by force

_leaving = threading.Lock()


def running(pid: int) -> bool:
    """Whether a process of this number is there (not on Windows, where `_wait_for` waits on the process itself)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_for(pid: int) -> bool:
    """Come back when that process has ended. False when it cannot be watched."""
    if os.name != "nt":
        while running(pid):
            time.sleep(LOOK_EVERY_S)
        return True
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]  # Windows only
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    kernel.WaitForSingleObject.restype = ctypes.c_uint32
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE: to wait on it, nothing more
    if not handle:
        return ctypes.get_last_error() == 87  # type: ignore[attr-defined]  # ERROR_INVALID_PARAMETER: no such process, it has ended already
    return kernel.WaitForSingleObject(handle, 0xFFFFFFFF) == 0


def leave(close: Callable[[], None]) -> None:
    """Close what is open and end the process. It ends even if closing hangs or fails."""
    if not _leaving.acquire(blocking=False):
        return  # on its way out already
    limit = threading.Timer(CLOSE_WITHIN_S, os._exit, args=(0,))
    limit.daemon = True
    limit.start()
    try:
        close()
    except Exception:
        log.exception("the engine could not close everything")
    finally:
        os._exit(0)


def on_stop(close: Callable[[], None]) -> None:
    """End on SIGTERM, and when the app that started the engine is gone. Called from the main thread."""

    def told(*_: Any) -> None:  # in a thread: the signal can come in the middle of anything, a held lock included
        threading.Thread(target=leave, args=(close,), name="leaving", daemon=True).start()

    signal.signal(signal.SIGTERM, told)
    try:
        parent = int(os.environ.get(PARENT, ""))
    except ValueError:
        return  # started by hand: nobody to watch

    def watch() -> None:
        if _wait_for(parent):
            leave(close)

    threading.Thread(target=watch, name="app-watch", daemon=True).start()
