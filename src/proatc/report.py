"""A problem report: one zip a tester can attach to an issue, instead of finding the journal by hand.

It holds the newest journal (and the one before, when the newest is only a minute old: the app was
probably restarted to report), the versions, the settings without secrets, the last sound check and
the checks of this computer. It never holds the OpenRouter key, the SimBrief ID or the pairing code:
the settings are copied from a list of what is safe, and every file is scrubbed of those values on its
way into the zip, wherever they might have been written (an error message that quoted an address, say).

With "hide my callsign and positions", the copy in the zip has the aircraft's callsign masked, also where only
part of it was said, and every latitude and longitude rounded to one decimal (about 10 km). The journal on disk
is not touched.
"""

from __future__ import annotations

import json
import platform
import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from . import phraseology as say
from .callsigns import Partial
from .config import editable_values, load_settings, openrouter_key, private, private_folder, safe_url, url_secrets
from .flightlog import has_flight
from .outside import read_json
from .soundcheck import last

if TYPE_CHECKING:
    from typing import Any

    from .config import Config

ISSUE_URL = "https://github.com/gustavorubim/proatc/issues/new"
RECENT_S = 60  # a journal younger than this is from a restart: the one before it is the flight
REMOVED = "[removed]"
MASK = "[callsign]"
CALLSIGN_KEYS = ("tail_number", "callsign", "callsign_spoken")
OTHERS = ("real_traffic", "traffic", "station")  # whose callsigns are not the pilot's
POSITION_KEYS = ("lat", "lon", "tcas_lat", "tcas_lon")
# A number this fine may be a position whatever it is called: a path written down as plain lists of numbers kept
# its exact ones. Everything else in a journal is as good with one decimal.
FINE = 2
# Two numbers in a text. One of them may be round by chance: "51.2 -1.97117" was sent as it was.
PLACE = re.compile(r"-?\d{1,3}\.\d+(\s*[,/ ]\s*)-?\d{1,3}\.\d+")
OWN_WORDS = ("pilot", "understood", "heard", "coach", "info")  # events that may quote what the pilot said

README = """Pro ATC problem report
======================

Made by "Report a problem" in Pro ATC on {when}. Attach this file to an issue at
{issue}

What is inside
--------------
about.json         Pro ATC's version, the operating system and Python versions, the settings
                   (without secrets), and the checks of this computer from the settings window.
journal/           The record of the newest run of the app{previous}: every radio call, what was
                   understood, every reply, and every twenty seconds the aircraft's position and the
                   tuned frequency.
sound-check.json   The last sound check, if one was run: the answers given and what was measured.

What it holds about you
-----------------------
The journal holds the flight's callsign, the aircraft's positions, and what was said on the radio
(as text: there is no audio). {hidden}

It never holds your OpenRouter key, your SimBrief ID or the pairing code for other devices.
"""
HIDDEN = (
    "For this file the callsign was replaced by [callsign] and every position rounded to one decimal "
    "(about 10 km). Airports and routes are still there."
)
SHOWN = 'To leave out the callsign and exact positions, make the report again with "Hide my callsign and positions".'


# ---- secrets ---------------------------------------------------------------------


def secrets(config: Config | None = None) -> list[str]:
    """The values that must never leave the computer: the key, the SimBrief ID, the pairing code, a password or
    token in the local model's address, and the user's home folder (which holds their name), as errors write it.
    The local model's address as it is in use (`config`, which includes config.toml) and as the app saved it."""
    settings = load_settings()  # includes SIMBRIEF_USER from .env when no other account was used
    found = {str(value).strip() for value in (openrouter_key(), settings.get("simbrief_user"), settings.get("remote_code"))
             if value and str(value).strip()}  # fmt: skip
    addresses = {str((settings.get("config") or {}).get("llm", {}).get("local_url") or "")}
    if config is not None:
        addresses.add(str(config.llm.local_url or ""))
    for local in addresses:
        found |= url_secrets(local)
    home = str(Path.home())
    if len(home) > 3:  # not a bare drive or "/"
        found |= {home, home.replace("\\", "/")}
    found |= {json.dumps(value)[1:-1] for value in found}  # as it is written inside the journal's JSON
    return sorted(found, key=len, reverse=True)


def scrub(text: str, hidden: list[str]) -> str:
    """Remove every secret from a text, wherever it appears, even inside a longer word or number: a
    mangled timestamp costs less than a leaked ID. Only a value under four characters, which would
    match all over the journal and identify nobody, is removed as a whole word alone."""
    for value in hidden:
        pattern = re.escape(value) if len(value) >= 4 else rf"(?<![A-Za-z0-9]){re.escape(value)}(?![A-Za-z0-9])"
        text = re.sub(pattern, REMOVED, text, flags=re.IGNORECASE)
    return text


def safe_settings(config: Config) -> dict:
    """The settings the settings window shows, which hold no secret; the local model's address cleaned."""
    values = editable_values(config)
    values["llm"]["local_url"] = safe_url(values["llm"]["local_url"])
    return values


# ---- which journals ---------------------------------------------------------------


def started(path: Path) -> datetime:
    try:
        return datetime.strptime(path.stem, "session-%Y%m%d-%H%M%S")
    except ValueError:
        return datetime.fromtimestamp(path.stat().st_mtime)


def journals(folder: Path, now: datetime | None = None) -> list[Path]:
    """The newest journal; and the one before it when the newest began under a minute ago, or has no flight in it."""
    found = sorted(folder.glob("session-*.jsonl")) if folder.exists() else []
    if not found:
        return []
    now = now or datetime.now()
    newest, earlier = found[-1], [journal for journal in found[:-1] if has_flight(journal)]
    if earlier and ((now - started(newest)).total_seconds() < RECENT_S or not has_flight(newest)):
        return [earlier[-1], newest]
    return [newest]


# ---- hiding the callsign and positions ---------------------------------------------


def callsigns(entries: list) -> list[str]:
    """Every way the aircraft's callsign is written in the journal: as filed, and as spoken. The real aircraft
    around have callsigns too, which are not the pilot's: they are left as they are."""
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                if key in OTHERS:
                    continue
                if key in CALLSIGN_KEYS and isinstance(inner, str) and len(inner.strip()) >= 2:
                    found.add(inner.strip())
                walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    walk(entries)
    spoken = {said for name in found for said in say.callsign_forms(name)}
    return sorted({name for name in found | spoken if len(name) >= 2}, key=len, reverse=True)


def any_of(names: list[str]) -> re.Pattern | None:
    """A pattern for any of these callsigns, as a whole word; the longest first."""
    longest = sorted(names, key=len, reverse=True)
    joined = "|".join(map(re.escape, longest))
    return re.compile(rf"(?<![A-Za-z0-9])(?:{joined})(?![A-Za-z0-9])", re.IGNORECASE) if joined else None


def mask(value: Any, names: re.Pattern | None, partial: Partial | None = None) -> Any:
    """A journal entry with the callsign masked and positions rounded to one decimal. `partial` finds the callsign
    where only part of it was said: in the pilot's own words, not in a controller's, who says it whole."""
    if isinstance(value, dict):
        partial = partial if value.get("type") in (None, *OWN_WORDS) else None
        return {
            key: rounded(inner) if key in POSITION_KEYS else inner if key == "t" else mask(inner, names, partial)
            for key, inner in value.items()
        }
    if isinstance(value, list):
        return [mask(inner, names, partial) for inner in value]
    if isinstance(value, str):
        value = names.sub(MASK, value) if names else value
        value = partial.sub(MASK, value) if partial else value
        return PLACE.sub(lambda found: _coarse(found.group()), value)
    if isinstance(value, float) and abs(value) <= 360 and round(value, FINE - 1) != value:
        return round(value, 1)
    return value


def _coarse(text: str) -> str:
    return re.sub(r"-?\d+\.\d+", lambda number: f"{float(number.group()):.1f}", text)


def rounded(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return round(value, 1)
    if isinstance(value, list):
        return [rounded(inner) for inner in value]
    return value


def journal_copy(path: Path, hide: bool, hidden: list[str]) -> str:
    """The journal as it goes into the zip: masked if asked, and always without secrets."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if hide:
        entries = []
        for line in lines:
            try:
                entries.append(read_json(line))
            except ValueError:
                entries.append(line)
        names = callsigns([entry for entry in entries if not isinstance(entry, str)])
        whole, partial = any_of(names), Partial(names)
        lines = [
            mask(entry, whole, partial) if isinstance(entry, str) else json.dumps(mask(entry, whole, partial))
            for entry in entries
        ]
    return scrub("\n".join(lines) + "\n", hidden)


# ---- the zip ----------------------------------------------------------------------


def version() -> str:
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as installed

    try:
        return installed("proatc")
    except PackageNotFoundError:
        return "source"


def write(home: Path, config: Config, hide: bool, computer: list[dict], now: datetime | None = None) -> Path:
    """Write the report to `logs/reports/` in the data folder `home`. Returns the zip's path."""
    now = now or datetime.now()
    logs = home / "logs"
    hidden = secrets(config)
    chosen = journals(logs / "journal", now)
    about = {
        "pro_atc": version(),
        "system": platform.platform(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
        "made": now.isoformat(timespec="seconds"),
        "callsign_and_positions_hidden": hide,
        "settings": safe_settings(config),
        "this_computer": computer,
        "journals": [path.name for path in chosen],
    }
    readme = README.format(
        when=f"{now:%Y-%m-%d %H:%M}",
        issue=ISSUE_URL,
        previous=" (and the run before it, which had just ended)" if len(chosen) > 1 else "",
        hidden=HIDDEN if hide else SHOWN,
    )
    folder = private_folder(logs / "reports")
    path = folder / f"proatc-report-{now:%Y%m%d-%H%M%S}.zip"
    path.touch()
    private(path)  # before anything is written into it
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("README.txt", readme)
        archive.writestr("about.json", scrub(json.dumps(about, indent=1, default=str), hidden))
        for journal in chosen:
            archive.writestr(f"journal/{journal.name}", journal_copy(journal, hide, hidden))
        checked = last(logs)
        if checked is not None:
            archive.writestr("sound-check.json", scrub(json.dumps(checked, indent=1, default=str), hidden))
    return path
