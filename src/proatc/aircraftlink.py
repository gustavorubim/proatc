"""How an aircraft's datalink is led to Pro ATC (datalink.py) instead of a network on the internet.

- The Zibo 737, and any aircraft that uses the HoppieBridge datarefs: a script of Pro ATC's own in X-Plane
  (xplane/PI_ProATC_Datalink.py), which takes HoppieBridge's place.
- The ToLiss aircraft have no setting for the server they ask, and ask it over https. On Windows, the name of Hoppie's
  server is led to this computer by a line in the hosts file, and a certificate made on this computer for that name
  (certificate.py) is trusted. Windows lets only an administrator change either.

Both are put in place by the person, from the app, and taken out again there. This file is also run by itself with an
administrator's rights (`main`), so it uses nothing but Python's own library.
"""

from __future__ import annotations

import base64
import ctypes
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any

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
    assert folder is not None, "X-Plane was found (above)"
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
    system: str = sys.platform
    if system != "win32":
        return "unavailable"
    try:
        return "on" if redirected(hosts_path().read_bytes()) else "off"
    except OSError:
        return "unavailable"


# ---- the certificate Windows trusts (certificate.py makes it) -------------------------------------------------------

AUTHORITY = "Pro ATC datalink, this computer only"  # the authority's name; certificate.py gives it this name
LOCAL_MACHINE, CURRENT_USER = 0x20000, 0x10000  # where a certificate store is: for everyone, or for this user
_SYSTEM_STORE, _READ_ONLY, _OPEN_EXISTING = 10, 0x8000, 0x4000
_ENCODING, _REPLACE, _SIMPLE_NAME, _ISSUER = 0x10001, 3, 4, 1


class _Certificate(ctypes.Structure):
    _fields_ = [
        ("encoding", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_ubyte)), ("size", ctypes.c_uint32),
        ("info", ctypes.c_void_p), ("store", ctypes.c_void_p),
    ]  # fmt: skip


def _library(name: str) -> Any:
    return ctypes.WinDLL(name, use_last_error=True)  # type: ignore[attr-defined]  # Windows only


def _last_error() -> int:
    return ctypes.get_last_error()  # type: ignore[attr-defined]  # Windows only


def _crypt32() -> Any:
    lib = _library("crypt32")
    found = ctypes.POINTER(_Certificate)
    lib.CertOpenStore.restype = ctypes.c_void_p
    lib.CertOpenStore.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p]
    lib.CertCloseStore.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.CertEnumCertificatesInStore.restype = found
    lib.CertEnumCertificatesInStore.argtypes = [ctypes.c_void_p, found]
    lib.CertDuplicateCertificateContext.restype = found
    lib.CertDuplicateCertificateContext.argtypes = [found]
    lib.CertDeleteCertificateFromStore.argtypes = [found]
    lib.CertGetNameStringW.restype = ctypes.c_uint32
    lib.CertGetNameStringW.argtypes = [found, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_wchar_p,
                                       ctypes.c_uint32]  # fmt: skip
    lib.CertAddEncodedCertificateToStore.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32,
                                                     ctypes.c_uint32, ctypes.c_void_p]  # fmt: skip
    return lib


class _Store:
    """One of Windows' certificate stores, open for as long as `with` lasts."""

    def __init__(self, name: str, location: int, write: bool) -> None:
        self.lib = _crypt32()
        flags = location | (0 if write else _READ_ONLY | _OPEN_EXISTING)
        self.handle = self.lib.CertOpenStore(_SYSTEM_STORE, 0, None, flags, name)
        if not self.handle:
            raise OSError(_last_error(), f"The certificate store {name} could not be opened.")

    def __enter__(self) -> _Store:
        return self

    def __exit__(self, *_: Any) -> None:
        self.lib.CertCloseStore(self.handle, 0)

    def each(self) -> Iterator:
        """(DER, the subject's name, the issuer's name, the certificate) for each certificate in the store."""
        found, buffer = None, ctypes.create_unicode_buffer(512)
        while found := self.lib.CertEnumCertificatesInStore(self.handle, found):
            names = []
            for kind in (0, _ISSUER):
                self.lib.CertGetNameStringW(found, _SIMPLE_NAME, kind, None, buffer, len(buffer))
                names.append(buffer.value)
            yield ctypes.string_at(found.contents.data, found.contents.size), names[0], names[1], found


def trusted(authority: bytes, store: str = "ROOT", location: int = LOCAL_MACHINE) -> bool:
    """Is this authority among those Windows trusts? Needs no administrator."""
    try:
        with _Store(store, location, write=False) as opened:
            return authority in [der for der, *_ in opened.each()]  # the whole list: each is let go on the way
    except OSError:
        return False


def distrust(store: str = "ROOT", location: int = LOCAL_MACHINE) -> int:
    """Take every authority Pro ATC made out of the store; how many there were."""
    with _Store(store, location, write=True) as opened:
        mine = [opened.lib.CertDuplicateCertificateContext(found)
                for _, subject, issuer, found in opened.each() if subject == issuer == AUTHORITY]  # fmt: skip
        for found in mine:
            if not opened.lib.CertDeleteCertificateFromStore(found):  # this also lets go of `found`
                raise OSError(_last_error(), "A certificate could not be taken out of the store.")
        return len(mine)


def trust(authority: bytes, store: str = "ROOT", location: int = LOCAL_MACHINE) -> None:
    """Make this authority the only one of Pro ATC's that Windows trusts."""
    distrust(store, location)
    with _Store(store, location, write=True) as opened:
        if not opened.lib.CertAddEncodedCertificateToStore(opened.handle, _ENCODING, authority, len(authority),
                                                           _REPLACE, None):  # fmt: skip
            raise OSError(_last_error(), "The certificate could not be added to the store.")


# ---- an administrator's rights ------------------------------------------------------------------------------------

_REFUSED = {
    2: "Pro ATC asked for something it does not know.",
    3: "The hosts file already has an entry for hoppie.nl, made by somebody else. Remove it first.",
    4: "Windows did not let the certificate be trusted. A security program may protect the list of certificates.",
    5: "The hosts file could not be changed. A security program may protect it.",
}


class _Execute(ctypes.Structure):
    _fields_ = [
        ("size", ctypes.c_uint32), ("mask", ctypes.c_uint32), ("window", ctypes.c_void_p), ("verb", ctypes.c_wchar_p),
        ("file", ctypes.c_wchar_p), ("words", ctypes.c_wchar_p), ("folder", ctypes.c_wchar_p), ("show", ctypes.c_int),
        ("instance", ctypes.c_void_p), ("id_list", ctypes.c_void_p), ("klass", ctypes.c_wchar_p),
        ("class_key", ctypes.c_void_p), ("hot_key", ctypes.c_uint32), ("icon", ctypes.c_void_p),
        ("process", ctypes.c_void_p),
    ]  # fmt: skip


def ask_for_redirect(on: bool, authority: bytes = b"") -> None:
    """Change the hosts file, and the certificate Windows trusts, through Windows' own question for an administrator's
    permission. Waits for the answer; raises ValueError with the reason if nothing was changed."""
    system: str = sys.platform
    if system != "win32":
        raise ValueError("The ToLiss datalink can only be led to Pro ATC on Windows.")
    if on:
        with_redirect(hosts_path().read_bytes())  # refused now, with its reason, if it cannot be done
    # `-I -S`: the program started with an administrator's rights reads no code from the current folder, from the
    # environment or from installed packages: this file and Python's own library only.
    words = ["-I", "-S", str(Path(__file__).resolve()), "redirect"]
    words += ["on", base64.b64encode(authority).decode()] if on else ["off"]
    ask = _Execute(verb="runas", file=sys.executable, words=subprocess.list2cmdline(words), show=0)
    ask.size, ask.mask = ctypes.sizeof(ask), 0x40 | 0x100  # keep the process, so that its answer can be read
    shell, kernel = _library("shell32"), _library("kernel32")
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    if not shell.ShellExecuteExW(ctypes.byref(ask)) or not ask.process:
        raise ValueError("Windows was not given permission, so nothing was changed.")
    try:
        kernel.WaitForSingleObject(ask.process, 60_000)
        code = ctypes.c_uint32(1)
        kernel.GetExitCodeProcess(ask.process, ctypes.byref(code))
    finally:
        kernel.CloseHandle(ask.process)
    if code.value:
        raise ValueError(_REFUSED.get(code.value, f"The change was not made (code {code.value})."))


def _authority(word: str) -> bytes | None:
    """The certificate the app asks to trust, if it looks like one."""
    try:
        der = base64.b64decode(word, validate=True)
    except ValueError:
        return None
    return der if 100 < len(der) < 8192 and der[0] == 0x30 else None


def main(words: list[str]) -> int:
    """Run with an administrator's rights: put the line in the hosts file and trust Pro ATC's certificate, or take
    both out. Nothing else."""
    if words == ["redirect", "off"]:
        authority, after = None, without_redirect
    elif len(words) == 3 and words[:2] == ["redirect", "on"] and (authority := _authority(words[2])):
        after = with_redirect
    else:
        return 2
    path = hosts_path()
    before = path.read_bytes() if path.exists() else b""
    try:
        changed = after(before)
    except ValueError:
        return 3
    try:
        trust(authority) if authority else distrust()
    except OSError:
        return 4
    try:
        if changed != before:
            path.write_bytes(changed)  # allowed(write): the system's own file keeps its owner and its rights
    except OSError:
        return 5
    return 0


class SecureWatch:
    """Notices an aircraft that asks over a secure connection, which Pro ATC cannot answer, so that it can be said."""

    def __init__(self, noticed: Callable, address: str = ADDRESS, port: int = SECURE_PORT) -> None:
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
