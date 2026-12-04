"""How an aircraft's datalink is led to Pro ATC (datalink.py) instead of a network on the internet.

- The Zibo 737, and any aircraft that uses the HoppieBridge datarefs: a script of Pro ATC's own in X-Plane
  (xplane/PI_ProATC_Datalink.py), which takes HoppieBridge's place.
- The ToLiss aircraft have no setting for the server they ask. On Windows, the name of Hoppie's server is led to this
  computer by a line in the hosts file, which Windows lets only an administrator change.

Both are put in place by the person, from the app, and taken out again there. This file is also run by itself with an
administrator's rights (`main`), so it uses nothing but Python's own library.
"""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

# ---- the X-Plane script -------------------------------------------------------------------------------------------

SCRIPT = Path(__file__).parent / "xplane" / "PI_ProATC_Datalink.py"
BRIDGE = "PI_HoppieBridge.py"
SET_ASIDE = "PI_HoppieBridge.py.set-aside-by-proatc"


def _scripts(root: Path | None) -> Path | None:
    return root / "Resources" / "plugins" / "PythonPlugins" if root else None


def script_status(root: Path | None) -> str:
    """'on', 'off', 'old' (another version of it), 'clash' (HoppieBridge is there too), 'no_xppython3', 'no_xplane'."""
    folder = _scripts(root)
    if folder is None:
        return "no_xplane"
    if not (folder.parent / "XPPython3").is_dir():
        return "no_xppython3"
    script = folder / SCRIPT.name
    if not script.is_file():
        return "off"
    if (folder / BRIDGE).exists():
        return "clash"
    return "on" if script.read_bytes() == SCRIPT.read_bytes() else "old"


def install_script(root: Path | None) -> None:
    status = script_status(root)
    if status == "no_xplane":
        raise ValueError("X-Plane's folder was not found.")
    if status == "no_xppython3":
        raise ValueError("The Zibo's datalink needs the free XPPython3 plugin in X-Plane. Install it, then try again.")
    folder = _scripts(root)
    folder.mkdir(exist_ok=True)
    shutil.copyfile(SCRIPT, folder / SCRIPT.name)
    if (folder / BRIDGE).exists():
        os.replace(folder / BRIDGE, folder / SET_ASIDE)


def remove_script(root: Path | None) -> None:
    folder = _scripts(root)
    if folder is None:
        return
    (folder / SCRIPT.name).unlink(missing_ok=True)
    if (folder / SET_ASIDE).exists():
        if (folder / BRIDGE).exists():
            (folder / SET_ASIDE).unlink()  # it was installed again meanwhile: that one stays
        else:
            os.replace(folder / SET_ASIDE, folder / BRIDGE)


# ---- the redirect -------------------------------------------------------------------------------------------------

NAMES = ("www.hoppie.nl", "hoppie.nl")
ADDRESS = "127.0.0.80"  # this computer, and no address another program listens on
PORT, SECURE_PORT = 80, 443
MARK = "# added by Pro ATC (Settings, Datalink)"
LINE = f"{ADDRESS} {' '.join(NAMES)} {MARK}".encode()


def hosts_path() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "drivers" / "etc" / "hosts"


def redirected(hosts: bytes) -> bool:
    return any(line.strip() == LINE for line in hosts.splitlines())


def without_redirect(hosts: bytes) -> bytes:
    return b"".join(line for line in hosts.splitlines(keepends=True) if line.strip() != LINE)


def with_redirect(hosts: bytes) -> bytes:
    if redirected(hosts):
        return hosts
    for line in hosts.splitlines():
        if any(name.encode() in line.split(b"#")[0].lower().split()[1:] for name in NAMES):
            raise ValueError("The hosts file already has an entry for hoppie.nl, made by somebody else. Remove it first.")
    end = b"" if not hosts or hosts.endswith(b"\n") else b"\r\n"
    return hosts + end + LINE + b"\r\n"


def redirect_status() -> str:
    """'on', 'off', or 'unavailable' where Pro ATC cannot do it."""
    if sys.platform != "win32":
        return "unavailable"
    try:
        return "on" if redirected(hosts_path().read_bytes()) else "off"
    except OSError:
        return "unavailable"


def ask_for_redirect(on: bool) -> None:
    """Change the hosts file, through Windows' own question for an administrator's permission."""
    if sys.platform != "win32":
        raise ValueError("The ToLiss datalink can only be led to Pro ATC on Windows.")
    if on:
        with_redirect(hosts_path().read_bytes())  # refused now, with its reason, if it cannot be done
    # `-I -S`: the program started with an administrator's rights reads no code from the current folder, from the
    # environment or from installed packages: this file and Python's own library only.
    words = subprocess.list2cmdline(["-I", "-S", str(Path(__file__).resolve()), "redirect", "on" if on else "off"])
    hidden = 0
    if ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, words, None, hidden) <= 32:
        raise ValueError("Windows was not given permission, so nothing was changed.")


def main(words: list[str]) -> int:
    """Run with an administrator's rights: put the line in the hosts file, or take it out. Nothing else."""
    if len(words) != 2 or words[0] != "redirect" or words[1] not in ("on", "off"):
        return 2
    path = hosts_path()
    before = path.read_bytes() if path.exists() else b""
    after = with_redirect(before) if words[1] == "on" else without_redirect(before)
    if after != before:
        path.write_bytes(after)
    return 0


class SecureWatch:
    """Notices an aircraft that asks over a secure connection, which Pro ATC cannot answer, so that it can be said."""

    def __init__(self, noticed, address: str = ADDRESS, port: int = SECURE_PORT):
        self.noticed = noticed
        self.socket = socket.create_server((address, port))
        self.socket.settimeout(0.5)  # closing it does not wake a waiting thread on every system
        self.halt = threading.Event()
        self.address = self.socket.getsockname()
        self.thread = threading.Thread(target=self._run, name="datalink-secure", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        while not self.halt.is_set():
            try:
                client, _ = self.socket.accept()
            except OSError:
                continue  # nobody asked
            with client:
                client.settimeout(2)
                try:
                    if re.match(rb"\x16\x03", client.recv(5)):  # the start of every secure connection
                        self.noticed()
                except OSError:
                    pass

    def stop(self) -> None:
        self.halt.set()
        self.thread.join(5)
        self.socket.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
