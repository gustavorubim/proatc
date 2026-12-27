"""Command line entry point."""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING

from .config import BUILTIN_MODELS

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from typing import Any

    from .config import Config
    from .navdata import AirportDB
    from .simstate import SimState


def cmd_check(config: Config) -> int:
    from .xpbridge import SimUnavailable, XPBridge, describe

    bridge = XPBridge(config.sim.host, config.sim.port)
    try:
        caps = bridge.capabilities()
        print(f"X-Plane {caps['x-plane']['version']}, Web API {', '.join(caps['api']['versions'])}")
        bridge.resolve()
        if bridge.missing:
            print("Datarefs not found:", *bridge.missing, sep="\n  ")
        print("REST read:  ", json.dumps(describe(bridge.read_once())))
        bridge.start()
        ok = bridge.wait_for_data(5)
        time.sleep(0.5)
        raw = bridge.snapshot()
        print("Live stream:", json.dumps(describe(raw)) if ok else "NO DATA within 5 s")
        bridge.stop()
        if ok:
            from .navdata import AirportDB
            from .radio import current_station
            from .weather import from_snapshot

            db = AirportDB.open(config.sim.xplane_path)
            khz, station = current_station(db, raw)
            tuned = f"{khz / 1000:.3f}" if khz else "none"
            answers = "no station in range"
            if station:
                place = f" ({station.airport.ident}, {station.distance_nm:.0f} NM)" if station.airport else ""
                answers = f"{station.callsign}{place}"
            print(f"Tuned {tuned}:", answers)
            for dist, airport in db.nearest(raw["lat"], raw["lon"], 40, 3):
                print(f"  nearby: {airport.ident} {airport.name}, {dist:.0f} NM")
            print("Weather:", from_snapshot(raw, describe(raw).get("altitude_ft", 0) - describe(raw).get("height_agl_ft", 0)))
        return 0 if ok else 1
    except SimUnavailable as error:
        print(error)
        return 1


def cmd_devices(config: Config) -> int:
    from .audio_io import list_devices

    print(list_devices())
    return 0


def cmd_setup_models(config: Config) -> int:
    from .tts import download_models

    download_models()
    return 0


def cmd_say(config: Config, text: str) -> int:
    from .audio_io import play
    from .radio_fx import radio_effect
    from .tts import TextToSpeech

    samples, rate = TextToSpeech(config.tts).speak(text)
    if config.radio.enabled:
        samples = radio_effect(samples, rate, config.radio.noise)
    play(samples, rate, config.audio.output_device)
    return 0


def _live_state(config: Config) -> SimState:
    """Raw sim values, or {} when the sim is not running."""
    from .xpbridge import SimUnavailable, XPBridge

    try:
        return XPBridge(config.sim.host, config.sim.port).read_once()
    except SimUnavailable:
        return {}


def cmd_airport(config: Config, ident: str) -> int:
    from .navdata import AirportDB

    airport = AirportDB.open(config.sim.xplane_path).airport(ident)
    if not airport:
        print(f"No airport '{ident}' in X-Plane's data.")
        return 1
    print(f"{airport.ident}  {airport.name}  ({airport.lat:.4f}, {airport.lon:.4f})  elevation {airport.elev_ft:.0f} ft")
    for runway in airport.runways:
        (a, heading_a), (b, heading_b) = runway.ends()
        print(f"  runway {a}/{b}  {runway.length_m:.0f} m  true headings {heading_a:03.0f}/{heading_b:03.0f}")
    for freq in sorted(airport.freqs, key=lambda f: (f.kind, f.khz)):
        print(f"  {freq.khz / 1000:.3f}  {freq.kind:<10} {freq.label}")
    return 0


def cmd_atis(config: Config, ident: str, speak: bool) -> int:
    from .atis import AtisBook
    from .navdata import AirportDB
    from .weather import SAMPLE, from_snapshot
    from .xpbridge import magnetic_variation

    airport = AirportDB.open(config.sim.xplane_path).airport(ident)
    if not airport:
        print(f"No airport '{ident}' in X-Plane's data.")
        return 1
    state = _live_state(config)
    weather = from_snapshot(state, airport.elev_ft) if state else None
    if weather is None:
        print("(sim not running: using sample weather)")
        weather = SAMPLE
    else:
        print("(weather read from the sim at the aircraft's position)")
    zulu = state.get("zulu_seconds")
    from .navdata import Station

    atis_freq = next((f for f in airport.freqs if f.kind == "atis"), None)
    name = Station(airport, "atis", atis_freq.khz, atis_freq.label, 0).place if atis_freq else None
    _, text = AtisBook().text(airport, weather, 12 * 3600 if zulu is None else zulu, magnetic_variation(state), name)
    print(text)
    if speak:
        from .audio_io import play
        from .radio_fx import radio_effect
        from .tts import TextToSpeech

        samples, rate = TextToSpeech(config.tts).speak(text, voice=config.tts.atis_voice, speed=config.tts.atis_speed)
        play(
            radio_effect(samples, rate, config.radio.noise) if config.radio.enabled else samples, rate, config.audio.output_device
        )
    return 0


def cmd_keytest(config: Config) -> int:
    from pynput import keyboard

    print(f"Press any key to see its name (configured push-to-talk key: {config.ptt.key}). Esc to quit.")

    def on_press(key: Any) -> Any:
        name = key.char if isinstance(key, keyboard.KeyCode) else key.name
        print(f"  key name: {name}")
        return key != keyboard.Key.esc

    with keyboard.Listener(on_press=on_press) as listener:
        listener.join()
    return 0


def cmd_sound_check(config: Config) -> int:
    from .soundcheck import run_in_terminal

    return run_in_terminal(config, _live_state(config))


def cmd_report(config: Config, hide: bool) -> int:
    from .config import PROJECT_DIR
    from .report import ISSUE_URL, write
    from .system_check import this_computer

    computer = this_computer()
    for check in computer:
        mark = {True: "ok ", False: "NO ", None: "?  "}[check["ok"]]
        print(f"  {mark} {check['label']}: {check['text']} {check['fix']}".rstrip())
    path = write(PROJECT_DIR, config, hide, computer)
    print(f"\nProblem report saved to {path}\nAttach it to an issue: {ISSUE_URL}")
    return 0


def cmd_run(config: Config) -> int:
    from .voice_loop import run

    run(config)
    return 0


def _real_engine(
    config: Config, db: AirportDB, seed: Any = None, settings: dict | None = None, reported_weather: bool = True
) -> Any:
    """An engine on this machine's X-Plane data, as the app builds it. `settings` overrides the holding and
    traffic settings of the config. Without `reported_weather` every airport has the sim's weather at the
    aircraft: the METAR file in X-Plane's folder changes from day to day, and a kept flight must not."""
    from .airspace import open_airspace
    from .airways import open_airways
    from .centers import CenterIndex
    from .engine import Engine
    from .metar import MetarStore
    from .navfix import open_navfix
    from .procedures import NavaidNames

    root, settings = db.xplane_root, settings or {}
    db.centers, db.metars = CenterIndex.open(root), MetarStore(root) if reported_weather else None
    return Engine(
        db, seed=seed, centers=db.centers, navaids=NavaidNames(root), navfix=open_navfix(root), metars=db.metars,
        holding=settings.get("holding", config.atc.holding), traffic=settings.get("traffic", config.atc.traffic),
        airspace=open_airspace(root), airways=open_airways(root),
    )  # fmt: skip


def cmd_replay(config: Config, path: str) -> int:
    from .navdata import AirportDB
    from .replay import load, replay

    payload = load(path)
    db = AirportDB.open(config.sim.xplane_path)
    result = replay(payload, db, lambda seed: _real_engine(config, db, seed))
    print(result.summary())
    return 1 if result.differences else 0


def _journal_runner(config: Config) -> Any:
    """Replays a kept journal on this machine's X-Plane data, with the settings it was kept with."""
    from .navdata import AirportDB
    from .replay import replay

    db = AirportDB.open(config.sim.xplane_path)

    def run(payload: dict, settings: dict) -> Any:
        return replay(payload, db, lambda seed: _real_engine(config, db, seed, settings, reported_weather=False))

    return run


def _settings(config: Config) -> dict:
    return {"holding": config.atc.holding, "traffic": config.atc.traffic}


def cmd_journals(config: Config, args: Any) -> int:
    """Keep real flights and check them before a release: see journals.py and docs/testing.md."""
    from pathlib import Path

    from . import journals

    folder = Path(args.folder) if args.folder else journals.default_folder()
    if args.action == "list":
        lines = journals.listing(folder)
        print("\n".join(lines) if lines else f"No kept flights in {folder}")
        return 0
    if args.action == "keep":
        source = Path(args.journal) if args.journal else journals.newest_journal(journals.journal_folder())
        if source is None or not source.is_file():
            print(f"No journal to keep: {source or journals.journal_folder()}")
            return 1
        target = journals.keep(source, folder, _journal_runner(config), _settings(config))
        accepted = journals.read_accepted(target)
        assert accepted is not None, "written by `keep`, just now"
        counts = accepted["counts"]
        print(f"Kept {source.name} as {target.stem} in {folder}")
        print("Accepted as it replays now:", ", ".join(f"{value} {key.replace('_', ' ')}" for key, value in counts.items()))
        return 0
    if args.action == "accept":
        return _accept(config, journals, folder, args)
    found = journals.check(folder, _journal_runner(config), _settings(config))
    if not found:
        print(f"No kept flights in {folder}. Keep one after a flight: proatc journals keep")
        return 0
    for one in found:
        print(journals.report(one, anonymous=args.anonymous))
    changed = [one.name for one in found if one.changed]
    print(f"\n{len(found)} flights checked, {len(changed)} changed" + (": " + ", ".join(changed) if changed else ""))
    return 1 if changed else 0


def _accept(config: Config, journals: Any, folder: Path, args: Any) -> int:
    if args.all == bool(args.name):
        print("Name one kept flight, or --all")
        return 1
    chosen = journals.kept(folder) if args.all else [journals.find(folder, args.name)]
    if None in chosen:
        print(f"No kept flight called {args.name} in {folder}")
        return 1
    runner = _journal_runner(config)
    for journal in chosen:
        journals.accept_one(journal, runner, _settings(config))
        print(f"Accepted {journal.stem}")
    return 0


def _journal_folders() -> list:
    """Where journals are written: this checkout (or PROATC_HOME), then the installed app's data folder."""
    import os
    from pathlib import Path

    from .config import PROJECT_DIR

    if sys.platform == "win32":
        app = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        app = Path.home() / "Library" / "Application Support"
    else:
        app = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return [PROJECT_DIR / "logs" / "journal", app / "Pro ATC" / "engine" / "logs" / "journal"]


def cmd_airac(config: Config) -> int:
    from . import airac
    from .navdata import find_apt_dat

    try:
        root = find_apt_dat(config.sim.xplane_path).parents[3]
    except FileNotFoundError as error:
        print(error)
        return 1
    check = airac.computer_check(airac.installed(root))
    if check is None:
        print(f"No navigation data found in {root}.")
        return 1
    print(check["text"])
    if check["fix"]:
        print(check["fix"])
    return 0


def cmd_health(config: Config, path: str | None) -> int:
    from pathlib import Path

    from .health import as_text, check
    from .replay import load

    if path is None:
        found = [journal for folder in _journal_folders() for journal in folder.glob("session-*.jsonl")]
        if not found:
            print("No journal found in:", *_journal_folders(), sep="\n  ")
            return 2
        target = max(found, key=lambda journal: journal.stat().st_mtime)
    else:
        target = Path(path)
    print(f"Journal: {target}\n")
    findings = check(load(target)["events"], _airport_locator(config))
    print(as_text(findings), end="")
    return 1 if findings else 0


def cmd_review(config: Config, path: str | None, share: bool) -> int:
    """Review a flight's journal (default: the newest); with --share, write its anonymous copy too."""
    from pathlib import Path

    from . import flightreview
    from .replay import load

    if path is None:
        found = [journal for folder in _journal_folders() for journal in folder.glob("session-*.jsonl")]
        if not found:
            print("No journal found in:", *_journal_folders(), sep="\n  ")
            return 2
        target = max(found, key=lambda journal: journal.stat().st_mtime)
    else:
        target = Path(path)
    print(f"Journal: {target}\n")
    locate = _airport_locator(config)
    events = load(target)["events"]
    findings = flightreview.review(events, locate)
    print(flightreview.as_text(findings, flightreview.summary(events)), end="")
    if share:
        from . import report
        from .config import PROJECT_DIR

        shared = flightreview.share(target, PROJECT_DIR / "logs" / "shared", report.secrets(config), locate)
        print(f"\nAnonymous copy: {shared}")
    return 1 if findings else 0


def _airport_locator(config: Config) -> Any:
    """An airport's position from this machine's X-Plane data; None without X-Plane, and then the
    distance to the destination is judged from where the aircraft landed."""
    from .navdata import AirportDB

    try:
        db = AirportDB.open(config.sim.xplane_path)
    except Exception:
        print("(X-Plane's airport data was not found: distances are judged from the landing, if any.)\n")
        return None

    def locate(ident: str) -> Any:
        airport = db.airport(ident)
        return (airport.lat, airport.lon) if airport else None

    return locate


def _say_now(line: str) -> None:
    """Progress: written at once, also into a file, where it would otherwise only show at the end."""
    print(line, flush=True)


def _any_letters() -> None:
    """Station names come in any language, to a console that may not have their letters."""
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")


def cmd_bench_real(
    config: Config,
    path: str,
    show: str | None = None,
    dump: str | None = None,
    descent: float | None = None,
    workers: int | None = None,
) -> int:
    """The engine's flights of given city pairs beside real ones (`realcheck.py`). `show`: one pair's radio work.
    `descent`: the model pilot's rate down below 10,000 ft, in place of a jet's. `workers`: flights flown at once."""
    from . import flown, realcheck
    from .flights import default_workers, shared_data
    from .navdata import AirportDB

    _any_letters()
    db = AirportDB.open(config.sim.xplane_path)
    source, cases = realcheck.load_cases(path)
    if show:
        wanted = [case for case in cases if show.lower() in (case.get("label") or f"{case['origin']}-{case['dest']}").lower()]
        if not wanted:
            print(f"no case named like '{show}' in {path}")
            return 1
        shared = shared_data(db)
        for case in wanted:
            for seed in case.get("seeds", (1, 2, 3)):
                record, said = realcheck.fly_case(db, shared, case, seed, descent)
                print(f"--- {record['label']}, seed {seed}")
                print("\n".join(line for line in said if not line.startswith(("clearance", "push", "taxi"))))
                print(flown.measures_summary([record]))
        return 0
    workers = default_workers() if workers is None else workers
    records = realcheck.fly_cases(db, cases, progress=_say_now, low_fpm=descent, workers=workers)
    print(realcheck.summary(source, cases, records))
    if dump:
        flown.dump(records, dump)
        print(f"one line a flight written to {dump}")
    return 0


def cmd_verify_data(config: Config, count: int) -> int:
    from .navdata import AirportDB
    from .verify import pick_airports, sweep

    db = AirportDB.open(config.sim.xplane_path)
    report = sweep(db, pick_airports(db, count), progress=_say_now)
    print(report.summary())
    return 1 if report.failures else 0


def cmd_verify_battery(config: Config, out: str, against: str | None, workers: int | None, only: str | None) -> int:
    """Every flight check in one go, into a folder, and beside an earlier one (`battery.py`)."""
    from . import battery
    from .flights import default_workers
    from .navdata import AirportDB

    _any_letters()
    db = AirportDB.open(config.sim.xplane_path)
    return battery.run(db, out, against, default_workers() if workers is None else workers, only, say=_say_now)


def _flight_count(text: str) -> int | None:
    """`--flights`: a number, or "all" for one flight from every airport the sweep can start from."""
    return None if text.strip().lower() == "all" else int(text)


def cmd_verify_flights(
    config: Config,
    count: int | None,
    show: str | None,
    full: bool = False,
    mistakes: int | None = None,
    unusual: int | None = None,
    alone: int | None = None,
    seed: int = 1,
    asks: bool = False,
    stream: int = 0,
    stars: bool = False,
    aircraft: str = "A20N",
    dump: str | None = None,
    against: str | None = None,
    workers: int | None = None,
) -> int:
    from .flights import default_workers, fly, pick_flights, shared_data, sweep_flights
    from .navdata import AirportDB

    db = AirportDB.open(config.sim.xplane_path)
    workers = default_workers() if workers is None else workers
    if full or mistakes is not None or unusual is not None or alone is not None:
        return _verify_full(
            db, count, show, mistakes, unusual, alone, seed, asks, stream, stars, aircraft, dump, against, workers
        )
    if show:
        problems, said = fly(db, shared_data(db), *show.upper().split("-")[:2])
        print("\n".join(said))
        print("problems:", problems or "none")
        return 1 if problems else 0
    report = sweep_flights(db, pick_flights(db, count), progress=_say_now, workers=workers)
    print(report.summary().replace(" airports,", " flights,", 1))
    return 1 if report.failures else 0


def _verify_full(
    db: AirportDB, count: int | None, show: str | None, mistakes: int | None = None, unusual: int | None = None, alone: int | None = None, seed: int = 1, asks: bool = False, stream: int = 0,
    stars: bool = False, aircraft: str = "A20N", dump: str | None = None, against: str | None = None, workers: int = 1,
) -> int:  # fmt: skip
    """Gate to gate: clearance, taxi, takeoff, the climb, the cruise, the approach, landing and taxi to a stand.
    `mistakes`: by a pilot who makes one or two mistakes a flight, chosen from this seed. `unusual`: by a pilot who goes
    around, diverts or declares an emergency, the same way. `alone`: between airports with no controller. `seed`: the engine's, which
    decides what differs between two flights of the same pair (where the arrival is slowed, how long its final is). `asks`: by a pilot who also asks for a short approach
    and for normal speed, once each. `stream`: with this many other aircraft kept on final for the landing runway. `stars`: filing an
    arrival (STAR) where the destination has one from the flight's side, and flying it as published. `aircraft`: the
    type the flights say they are ("mixed": one of several for each). `dump`: a file to write one line a flight to.
    `against`: such a file from an earlier sweep of the same flights, to compare with flight by flight. `workers`: how
    many flights are flown at once, each in a process of its own."""
    from functools import partial

    from . import flown
    from .alone import fly_alone
    from .alone import pick_flights as pick_alone
    from .flights import fly_recorded, full_summary, pick_flights, shared_data, sweep_full
    from .mistakes import fly_mistaken, mistakes_summary
    from .unusual import fly_unusual, unusual_summary

    _any_letters()
    if alone is not None:
        fly = partial(fly_alone, seed=alone)
    elif mistakes is not None:
        fly = partial(fly_mistaken, seed=mistakes)
    elif unusual is not None:
        fly = partial(fly_unusual, seed=unusual)
    else:
        fly = partial(fly_recorded, seed=seed, asks=asks, stream=stream, stars=stars, aircraft=aircraft)
    if show:
        problems, said, *record = fly(db, shared_data(db), *show.upper().split("-")[:2])
        print("\n".join(said))
        print("problems:" if problems else "problems: none")
        for kind, detail in problems:
            print(f"  {kind}: {detail}")
        if record and record[0].get("landed"):
            print(flown.measures_summary(record))
            for level in record[0].get("levels", ()):
                print(f"  level at {level[0]:,.0f} ft for {level[3]} s, from {level[1]:.0f} to {level[2]:.0f} miles to fly")
        return 1 if problems else 0
    # Both ends need a tower: the flight starts and ends on the ground, with someone to talk to there.
    records: list[dict] = []
    if alone is not None:
        shared_data(db)  # the centres: which airports lie under one
    pairs = pick_flights(db, count, towered=True) if alone is None else pick_alone(db, count)
    results, seconds = sweep_full(db, pairs, progress=_say_now, fly=fly, records=records,
                                  workers=workers)  # fmt: skip
    print(full_summary(results, seconds))
    if mistakes is not None:
        print(mistakes_summary(results))
    elif unusual is not None:
        print(unusual_summary(results))
    else:
        print(flown.measures_summary(records))
    if dump:
        flown.dump(records, dump)
        print(f"one line a flight written to {dump}")
    if against:
        print(flown.against(records, flown.load(against)))
    return 1 if any(problems for _, problems, _ in results) else 0


def cmd_traffic(config: Config, args: Any) -> int:
    """Real-world traffic without the app: save a few minutes of it, or see what the controllers make of a saved feed."""
    from . import fitting, realtraffic, traffic
    from .config import env_value
    from .navdata import AirportDB

    db = AirportDB.open(config.sim.xplane_path)
    if args.action == "record":
        airport = db.airport(args.airport.upper())
        if not airport:
            print(f"No airport '{args.airport}' in X-Plane's data.")
            return 1
        print(
            f"Asking {realtraffic.SERVICE} for the aircraft within {args.radius} miles of {airport.ident} every {args.every:.0f} s"
        )
        print(f"for {args.minutes:g} minutes. Only that position, rounded, is sent. Data: {realtraffic.ATTRIBUTION}.")
        saved = realtraffic.record(args.out, airport.lat, airport.lon, args.radius, args.minutes, args.every,
                                   env_value(realtraffic.KEY_NAME))  # fmt: skip
        print(f"Saved {saved} answers to {args.out}" if saved else "Nothing was saved.")
        return 0 if saved else 1

    # show: play the file through the same code the app uses, on a clock of its own.
    now = [0.0]
    recording = realtraffic.Recording(args.file, clock=lambda: now[0])
    centre = recording.centre
    airport = db.airport(args.airport.upper()) if args.airport else None
    if airport is None and centre:
        near = [found for _, found in db.nearest(*centre, 15, 40) if found.runways]
        airport = max(near, key=lambda found: (len(found.runways), max(r.length_m for r in found.runways)), default=None)
    if airport is None:
        print("Name the airport to look at: proatc traffic show <file> --airport KLAX")
        return 1
    feed = realtraffic.RealTraffic(radius_nm=recording.header.get("radius_nm", realtraffic.RADIUS_NM), clock=lambda: now[0],
                                   recording=recording)  # fmt: skip
    fit = fitting.Fit(lambda: now[0])
    own: SimState = {"lat": airport.lat, "lon": airport.lon, "on_ground": True, "elevation_m": airport.elev_ft * 0.3048}
    ends = [end for runway in airport.runways for end, _ in runway.ends()]
    busiest: dict[str, int] = dict.fromkeys(ends, 0)
    steps = int(recording.length_s / recording.interval_s)
    print(
        f"{recording.path.name}: {len(recording.frames)} answers over {recording.length_s / 60:.1f} minutes, at {airport.ident}"
    )
    for _ in range(steps):
        feed.observe(own)
        feed.poll()
        raw = feed.observe(own)
        real = traffic.real_targets(raw)
        left_out = sum(1 for entry in raw["real_traffic"] if entry["ignored"])
        parts = []
        for end in ends:
            found = traffic.final_target(raw, airport, end, 12, real=True)
            on_it = traffic.runway_target(raw, airport, end, real=True)
            if found:
                busiest[end] += 1
                parts.append(f"{end}: {found[1].callsign or found[1].ident} on a {found[0]:.1f} mile final")
            if on_it:
                parts.append(f"{end}: {on_it.callsign or on_it.ident} on the runway")
        airborne = sum(1 for target in real if not target.on_ground)
        print(
            f"{now[0]:5.0f} s  {airborne:3d} in the air, {len(real) - airborne:3d} on the ground, {left_out} left out   "
            + "; ".join(parts)
        )
        now[0] += recording.interval_s
    runway = max(busiest, key=lambda end: busiest[end]) if any(busiest.values()) else None
    if runway:
        # A departure of the user's holding short of the busiest runway from the start: when would it go?
        now[0] = 0.0
        feed = realtraffic.RealTraffic(clock=lambda: now[0], recording=realtraffic.Recording(args.file, clock=lambda: now[0]))
        held = False
        for _ in range(steps):
            feed.observe(own)
            feed.poll()
            raw = feed.observe(own)
            blocked = fit.final(raw, airport, runway, traffic.FINAL_BLOCKS_NM, fitting.DEPARTURE) is not None or fit.occupied(
                raw, airport, runway, fitting.DEPARTURE
            )
            if not blocked:
                why = (
                    "after the wait ran out"
                    if fit.waiting() == {} and held and now[0] >= fitting.WAIT_S["departure"]
                    else "in a gap"
                )
                print(f"A departure holding short of runway {runway} from the start is cleared for takeoff at {now[0]:.0f} s"
                      + (f", {why}." if held else ": nothing was in the way."))  # fmt: skip
                break
            held = True
            now[0] += recording.interval_s
        else:
            print(f"A departure holding short of runway {runway} is still held when the recording ends.")
    return 0


@contextmanager
def language_model(config: Config, builtin: str = "") -> Iterator:
    """The language model of the settings, or a built-in one by its name, for a benchmark; None when there is none."""
    from .builtin import Builtin
    from .config import openrouter_key
    from .llm import Controller

    key, server = openrouter_key(), None
    if builtin or config.llm.provider == "builtin":
        server = Builtin()
        server.use(builtin or config.llm.builtin_model, config.llm.builtin_graphics)
        while server.state == "starting":
            time.sleep(0.1)
    try:
        if server:
            address = server.address()
            model = Controller(config.llm, None, None, address) if address else None
        else:
            model = Controller(config.llm, key) if key or config.llm.provider == "local" else None
        if model is None:
            print(server.note or "This model has not been downloaded." if server else "No language model: nothing to measure.")
        yield model
    finally:
        if server:
            server.close()


def main() -> int:
    from .config import load_config
    from .tts import ModelsMissing

    parser = argparse.ArgumentParser(prog="proatc", description="Voice ATC for X-Plane 12")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="test the connection to X-Plane and print aircraft state")
    sub.add_parser("devices", help="list audio devices")
    sub.add_parser("airac", help="show which AIRAC cycle the sim's navigation data is from and whether it is in force")
    sub.add_parser("setup-models", help="download the local voice model files")
    say = sub.add_parser("say", help="speak a sentence through the radio effect")
    say.add_argument("text")
    airport = sub.add_parser("airport", help="show runways and frequencies of an airport, e.g. EGGW")
    airport.add_argument("ident")
    atis = sub.add_parser("atis", help="print (and with --say, speak) the ATIS for an airport")
    atis.add_argument("ident")
    atis.add_argument("--say", action="store_true")
    sub.add_parser("keytest", help="show the name of each key you press, to pick a push-to-talk key")
    sub.add_parser("run", help="start the push-to-talk voice loop")
    sub.add_parser("sound-check", help="play each sound in turn and ask whether you heard it; records the result")
    report = sub.add_parser("report", help="write a zip to attach to a bug report (no key, no SimBrief ID)")
    report.add_argument("--hide", action="store_true", help="mask the callsign and round positions in the copy")
    replay = sub.add_parser("replay", help="run a saved flight log (.json) through the engine again and show what differs")
    replay.add_argument("log")
    kept = sub.add_parser("journals", help="keep real flights' journals as regression tests and check them (private)")
    kept_sub = kept.add_subparsers(dest="action", required=True)
    for action, text in (
        ("keep", "copy a journal (default: the newest) into the kept flights and accept its answers"),
        ("check", "replay every kept flight and show the answers that changed since they were accepted"),
        ("accept", "accept the answers a kept flight gets now, once a person has read the changes"),
        ("list", "list the kept flights"),
    ):
        one = kept_sub.add_parser(action, help=text)
        one.add_argument("--folder", help="the kept flights' folder (default: logs/regression in the data folder)")
        if action == "keep":
            one.add_argument("journal", nargs="?")
        if action == "check":
            one.add_argument("--anonymous", action="store_true", help="mask the callsign and round positions")
        if action == "accept":
            one.add_argument("name", nargs="?")
            one.add_argument("--all", action="store_true")
    health = sub.add_parser("health", help="report what went wrong on the radio in a flight's journal (default: the newest)")
    health.add_argument("journal", nargs="?")
    review = sub.add_parser("review", help="read a flight's journal as a person would and list what is odd (default: the newest)")
    review.add_argument("journal", nargs="?")
    review.add_argument("--share", action="store_true", help="also write an anonymous copy of the flight to attach to an issue")
    speech = sub.add_parser("bench-speech", help="measure speech recognition on spoken radio calls (needs the speech models)")
    speech.add_argument("--quick", action="store_true")
    speech.add_argument("--engine", choices=("kokoro", "phonon"), help="the voice engine to measure (default: the one in use)")
    sub.add_parser(
        "bench-off-script", help="measure how off-script calls are understood, with the second reading (uses the model)"
    )
    intents = sub.add_parser(
        "bench-intents", help="measure how well the language model understands fixed sets of calls (uses the model)"
    )
    intents.add_argument("--set", choices=("ordinary", "own-words", "held-out"), help="only this set of calls")
    intents.add_argument("--builtin", metavar="MODEL", choices=BUILTIN_MODELS, help="a built-in model, downloaded in the app")
    real_check = sub.add_parser(
        "bench-real", help="fly given city pairs and set the engine's flights beside real ones (needs a file of your own)"
    )
    real_check.add_argument("file", help="the city pairs and what real flights of each did (JSON: see realcheck.py)")
    real_check.add_argument("--show", metavar="LABEL", help="print the radio work of the pairs whose label contains this")
    real_check.add_argument("--dump", metavar="FILE", help="write one line a flight (measures, findings)")
    real_check.add_argument(
        "--descent",
        type=float,
        metavar="FPM",
        help="the model pilot's rate down below 10,000 ft (default: a real jet's, by height; the sweeps' pilot: 2500)",
    )
    real_check.add_argument("--workers", type=int, metavar="N", help="flights flown at once (default: one a core, less two)")
    verify = sub.add_parser("verify-data", help="run the engine over many real airports of this X-Plane and report problems")
    verify.add_argument("--airports", type=int, default=300)
    flights = sub.add_parser("verify-flights", help="fly whole flights between real airports worldwide and report what broke")
    flights.add_argument(
        "--flights", type=_flight_count, default=300, metavar="N",
        help="how many flights (default 300), or 'all': one from every airport with a controller (a tower, with --full)",
    )  # fmt: skip
    flights.add_argument("--show", help="print one flight's radio work, e.g. KBOS-KIAD")
    flights.add_argument(
        "--full", action="store_true", help="fly gate to gate: from a stand at the origin to a stand at the destination"
    )
    flights.add_argument(
        "--mistakes", type=int, nargs="?", const=1, metavar="SEED",
        help="gate to gate, by a pilot who makes one or two mistakes a flight, the same ones for the same seed",
    )  # fmt: skip
    flights.add_argument(
        "--unusual", type=int, nargs="?", const=1, metavar="SEED",
        help="gate to gate, with go-arounds, diversions, emergencies and changes of runway, the same ones for the same seed",
    )  # fmt: skip
    flights.add_argument(
        "--alone", type=int, nargs="?", const=1, metavar="SEED",
        help="between airports with no controller: released by the centre, landed at the pilot's discretion, I F R cancelled",
    )  # fmt: skip
    flights.add_argument(
        "--seed", type=int, default=1,
        help="with --full: the engine's seed, for the same flights with another final, another pace on the way in",
    )  # fmt: skip
    flights.add_argument(
        "--asks", action="store_true",
        help="with --full: the pilot also asks for a short approach and for normal speed, once each, where offered",
    )  # fmt: skip
    flights.add_argument(
        "--stream", type=int, default=0, metavar="N",
        help="with --full: N other aircraft are kept on final for the landing runway while the flight is vectored in",
    )  # fmt: skip
    flights.add_argument(
        "--stars",
        action="store_true",
        help="with --full: the flights file an arrival (STAR) where the destination has one, and fly it as published",
    )
    flights.add_argument(
        "--aircraft",
        default="A20N",
        metavar="TYPE",
        help="with --full: the ICAO type the flights say they are (default A20N), or 'mixed' for one of several each",
    )
    flights.add_argument("--dump", metavar="FILE", help="with --full: write one line a flight (problems, measures, findings)")
    flights.add_argument(
        "--against", metavar="FILE", help="with --full: compare flight by flight with the --dump of an earlier sweep",
    )  # fmt: skip
    flights.add_argument(
        "--workers", type=int, metavar="N",
        help="flights flown at once, each in a process of its own (default: one a core, less two); 1 flies them one by one",
    )  # fmt: skip
    battery = sub.add_parser(
        "verify-battery", help="every verify-flights sweep in one go, into a folder; compared with an earlier one"
    )
    battery.add_argument("--out", required=True, metavar="FOLDER", help="where each sweep's report and flights are written")
    battery.add_argument("--against", metavar="FOLDER", help="an earlier battery's folder, to compare with flight by flight")
    battery.add_argument("--only", metavar="NAMES", help="only these sweeps, by the start of their names: 'stars,mistakes'")
    battery.add_argument("--workers", type=int, metavar="N", help="flights flown at once (default: one a core, less two)")
    real = sub.add_parser("traffic", help="real-world traffic: save a few minutes of it, or look at a saved feed")
    real_sub = real.add_subparsers(dest="action", required=True)
    record = real_sub.add_parser("record", help="save the real aircraft around an airport to a file (asks adsb.lol)")
    record.add_argument("airport", help="the airport's code, e.g. KLAX")
    record.add_argument("out", help="the file to write, outside the repository")
    record.add_argument("--minutes", type=float, default=5.0)
    record.add_argument("--radius", type=int, default=40)
    record.add_argument("--every", type=float, default=15.0, help="seconds between two questions (each is one of 500 a day)")
    show = real_sub.add_parser("show", help="what the controllers make of a saved feed at its airport, answer by answer")
    show.add_argument("file")
    show.add_argument("--airport", help="the airport to look at (default: the largest near the middle of the feed)")
    server = sub.add_parser("serve", help="run the engine for the desktop app (started by the app itself)")
    server.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    config = load_config()
    try:
        if args.command == "say":
            return cmd_say(config, args.text)
        if args.command == "serve":
            from .server import serve_app

            serve_app(config, args.port)
            return 0
        if args.command == "report":
            return cmd_report(config, args.hide)
        if args.command == "replay":
            return cmd_replay(config, args.log)
        if args.command == "journals":
            return cmd_journals(config, args)
        if args.command == "health":
            return cmd_health(config, args.journal)
        if args.command == "review":
            return cmd_review(config, args.journal, args.share)
        if args.command == "traffic":
            return cmd_traffic(config, args)
        if args.command == "bench-speech":
            from .bench import bench_speech
            from .stt import SpeechToText
            from .tts import TextToSpeech

            if args.engine:
                config.tts.engine = args.engine
            bench_speech(TextToSpeech(config.tts), SpeechToText(config.stt), args.quick)
            return 0
        if args.command == "bench-off-script":
            from .bench import bench_off_script

            with language_model(config) as model:
                return 1 if model is None or bench_off_script(model)["wrong_act"] else 0
        if args.command == "bench-intents":
            from .bench import SETS, bench_intents

            with language_model(config, args.builtin) as model:
                if model is None:
                    return 1
                found = [bench_intents(model, rows=rows, name=name) for name, rows in SETS.items() if name in (args.set or name)]
                return 0 if all(right >= total * 0.9 for right, total, _ in found) else 1
        if args.command == "verify-flights":
            return cmd_verify_flights(
                config, args.flights, args.show, args.full, args.mistakes, args.unusual, args.alone, args.seed, args.asks, args.stream, args.stars,
                args.aircraft, args.dump, args.against, args.workers,
            )  # fmt: skip
        if args.command == "bench-real":
            return cmd_bench_real(config, args.file, args.show, args.dump, args.descent, args.workers)
        if args.command == "verify-battery":
            return cmd_verify_battery(config, args.out, args.against, args.workers, args.only)
        if args.command == "verify-data":
            return cmd_verify_data(config, args.airports)
        if args.command == "airport":
            return cmd_airport(config, args.ident)
        if args.command == "atis":
            return cmd_atis(config, args.ident, args.say)
        return {
            "check": cmd_check,
            "devices": cmd_devices,
            "airac": cmd_airac,
            "setup-models": cmd_setup_models,
            "keytest": cmd_keytest,
            "run": cmd_run,
            "sound-check": cmd_sound_check,
        }[args.command](config)
    except ModelsMissing as error:
        print(error)
        return 1


if __name__ == "__main__":
    sys.exit(main())
