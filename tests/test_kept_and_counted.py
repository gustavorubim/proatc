"""What the app keeps, throws away and counts: settings, journals, downloads, codes, and the review of a flight.

What is kept comes back as it was; what is deleted is never what the user would miss; what is counted is this flight's and
nothing else; and what is good for one time is good for one time. Everything here is made up and in the test's own folder."""

import hashlib
import itertools
import json
import random
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from proatc import builtin, config, debrief, flightlog, flightreview, health, server, startup
from proatc import config as config_module
from proatc.config import EDITABLE, Config, load_config, save_overrides, validate
from proatc.debrief import EVENTS
from proatc.flightlog import EMPTY_KEPT, JOURNALS_KEPT, FlightLog
from proatc.llm import Controller
from proatc.realtraffic import Budget
from proatc.replay import load as load_log
from proatc.voice_loop import NEW_FLIGHT, Session


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr("proatc.voice_loop.PROJECT_DIR", tmp_path)
    monkeypatch.setattr("proatc.server.PROJECT_DIR", tmp_path)
    return tmp_path


# ---- settings ------------------------------------------------------------------------------------------------------------


def some_value(rng: random.Random, section: str, key: str) -> object:
    """A value the settings screen may give."""
    rule = EDITABLE[section][key]
    if isinstance(rule, tuple) and all(isinstance(option, str) for option in rule):
        return rng.choice(rule)
    special: dict[tuple[str, str], tuple] = {
        ("tts", "speed"): (0.7, 1, 1.35, 1.6), ("tts", "threads"): (0, 3, 64), ("ptt", "key"): ("f13", "v", "none", "ctrl_l"),
        ("llm", "local_url"): ("http://localhost:1234/v1", "https://box.test/v1"),
        ("hotkeys", "keys"): ([], [{"action": "next", "on": "key::f9", "label": "F9"}]),
    }  # fmt: skip
    if (section, key) in special:
        return rng.choice(special[section, key])
    kinds = rule if isinstance(rule, tuple) else (rule,)
    return rng.choice([value for value in (True, False, 0, 3, "Some name é", None) if type(value) in kinds])


def test_what_was_set_is_there_after_a_restart(home, monkeypatch):
    """Any settings, changed in any order, one at a time or together, with the app closed and opened in between."""
    keys = [(section, key) for section, inside in EDITABLE.items() for key in inside]
    for seed in range(40):
        rng, wanted = random.Random(seed), {}
        # A folder for each, nothing deleted: on Windows a virus scanner may have the file open just then.
        (home / str(seed)).mkdir()
        monkeypatch.setattr(config_module, "PROJECT_DIR", home / str(seed))
        for _ in range(rng.randint(1, 8)):
            changes: dict = {}
            for section, key in rng.sample(keys, rng.randint(1, 5)):
                changes.setdefault(section, {})[key] = wanted[section, key] = some_value(rng, section, key)
            assert validate(changes) == changes, "a value the settings screen offers is refused, or changed"
            save_overrides(validate(changes))
            if rng.random() < 0.3:
                config.save_settings({"callsign": "WLD451", "a later version's": [1, 2]})
        now, default = load_config(), Config()
        for section, key in keys:
            value = getattr(getattr(now, section), key)
            want = wanted.get((section, key), getattr(getattr(default, section), key))
            assert value == want and type(value) is type(want), (
                f"{section}.{key} was set to {want!r} and is {value!r} after a restart"
            )


def test_a_setting_of_every_kind_is_used_at_once_as_it_will_be_after_a_restart(home):
    for seed in range(40):
        rng, session = random.Random(seed), Session(load_config(), emit=lambda event: None)
        changes: dict = {}
        for section, inside in EDITABLE.items():
            if section != "llm":  # these start a model
                for key in rng.sample(list(inside), rng.randint(0, len(inside))):
                    changes.setdefault(section, {})[key] = some_value(rng, section, key)
        session.apply_settings(changes)
        assert session.config == load_config(), "the app works with other settings than it will after a restart"


def test_one_setting_that_cannot_be_used_does_not_take_the_others_with_it(home):
    """From another version, or changed by hand: a section, a key, or a value this version does not know."""
    keys = [(section, key) for section, inside in EDITABLE.items() for key in inside]
    for seed in range(150):
        rng, kept = random.Random(seed), {}
        for section, key in rng.sample(keys, 8):
            kept.setdefault(section, {})[key] = some_value(rng, section, key)
        wanted = json.loads(json.dumps(kept))
        for _ in range(rng.randint(1, 3)):
            section, key = rng.choice(keys)
            what = rng.randrange(4)
            if what == 0:
                kept[f"section of version {rng.randrange(9)}"] = rng.choice(({"a": 1}, 7, None, ["x"]))
            elif what == 1:
                kept.setdefault(section, {})["a new one"] = 5
            elif key not in wanted.get(section, {}):
                kept.setdefault(section, {})[key] = {"no": "such value"}
        (home / "settings.json").write_text(json.dumps({"config": kept, "callsign": "WLD451"}), encoding="utf-8")
        now, default = load_config(), Config()
        for section, key in keys:
            want = wanted.get(section, {}).get(key, getattr(getattr(default, section), key))
            got = getattr(getattr(now, section), key)
            assert got == want, f"{section}.{key} is {got!r} and was {want!r}: lost with one that is not known"
        assert config.load_settings()["callsign"] == "WLD451"


def test_a_setting_that_is_refused_changes_nothing(home):
    for section, inside in EDITABLE.items():
        for key in inside:
            before = load_config()
            for wrong in ({"an": "object"}, "", 1e9, float("nan"), ["x"]):
                with pytest.raises(ValueError) as said:
                    validate({"atc": {"traffic": False}, section: {key: wrong}})
                assert f"{section}.{key}" in str(said.value), "which setting was refused is not said"
            assert load_config() == before


# ---- journals -------------------------------------------------------------------------------------------------------------


def a_run(folder: Path, when: datetime, flew: bool, rng: random.Random, size: int = 0) -> Path:
    """A journal as the app writes it: with a flight in it, or opened and closed again."""
    log = FlightLog()
    log.started = when
    path = log.keep_journal(folder)
    assert path is not None
    log.note("session", version="1.0", copilot="off")
    log.note("plan", plan=None)
    if not flew:
        log.record({"type": "info", "text": 'Ready. The pilot may say "type": "pilot"' if size else "Ready."})
    elif rng.random() < 0.3:
        log.note("trace", {"tuned": "118.100"})
    else:
        kind = rng.choice(("pilot", "atc"))
        log.record({"type": kind, "text": "Radio check", "station": "Someplace Tower"})
    if flew and size:
        log.note("trace", {"raw": {"filler": "x" * size}})
    assert log._file is not None
    log._file.close()
    return path


def test_only_what_nobody_misses_is_deleted(home, monkeypatch):
    """The flights last flown are kept, however often the app was opened and closed since; and nothing that is no journal is
    touched."""
    monkeypatch.setattr(flightlog, "JOURNALS_KEPT", 6)
    monkeypatch.setattr(flightlog, "EMPTY_KEPT", 3)
    for seed in range(40):
        rng, folder = random.Random(seed), home / f"journal-{seed}"
        when, flights, empty = datetime(2026, 1, 1), [], []
        others = [folder / "notes.txt", folder / "session.txt", folder / "my flight.jsonl"]
        folder.mkdir()
        for other in others:
            other.write_text("kept by hand", encoding="utf-8")
        chance = rng.choice((0.1, 0.5, 0.9))
        for _ in range(rng.randint(1, 25)):
            when += timedelta(minutes=rng.choice((1, 60, 5000)))
            flew = rng.random() < chance
            before = [path for path in flights if path.exists()]
            newest = a_run(folder, when, flew, rng, rng.choice((0, 0, 70_000)))
            missing = [path.name for path in before[-5:] if not path.exists()]
            assert not missing, f"flights were deleted while fewer than six are kept: {missing}"
            (flights if flew else empty).append(newest)
            assert newest.exists()
            left = set(folder.glob("session-*.jsonl"))
            assert len(left & set(flights)) <= 6 and len(left & set(empty)) <= 4, "journals pile up"
        assert all(other.exists() for other in others)
        shown = [flight["journal"] for flight in flightreview.flights(folder, 100)]
        assert shown == sorted((path.name for path in folder.glob("session-*.jsonl")), reverse=True), "not the newest first"
        assert flightreview.pick(folder, None, None) == folder / shown[0]
        assert flightreview.pick(folder, "../notes.txt", None) is None
    assert JOURNALS_KEPT >= 20 and EMPTY_KEPT >= 1


def test_a_journal_read_again_is_what_was_recorded(home):
    rng, log = random.Random(3), FlightLog()
    log.record({"type": "info", "text": "before there is a file"})
    path = log.keep_journal(home / "journal")
    assert path is not None
    for number in range(200):
        text = "".join(rng.choice('ab "\\\n\r\u2028é{}') for _ in range(rng.randint(0, 40)))
        log.record({"type": rng.choice(("pilot", "atc", "info")), "text": text, "station": "Someplace Tower", "number": number})
    assert load_log(path)["events"] == log.entries(), "a call recorded is lost or changed in the journal"
    lines = log.text().splitlines()
    assert len(lines) == len(log.entries()) + 2, "a record is not one line in the transcript the user saves"


# ---- this flight and no other ---------------------------------------------------------------------------------------------

STATIONS = ("Someplace Ground", "Someplace Tower", "Northfield Approach", "Eastland Center")


def a_flight(rng: random.Random, begins: float) -> list[dict]:
    """The records of a flight, with everything the reviews look for: corrections, dead frequencies, errors, long waits."""
    t, records = begins, []
    airborne = False
    for _ in range(rng.randint(5, 40)):
        t = round(t + rng.choice((2, 8, 20, 70)), 2)
        airborne = airborne if rng.random() < 0.9 else not airborne
        station = rng.choice((*STATIONS, None))
        lat, lon = 51 + rng.random(), rng.random()
        context = {
            "tuned": rng.choice(("118.100", "127.500", "132.055")), "station": station,
            "aircraft": {"height_agl_ft": 9000 * airborne, "on_ground": not airborne},
            "flight": {"phase": "cruise", "flight_rules": "IFR"},
            "raw": {"lat": lat, "lon": lon, "on_ground": int(not airborne), "elevation_m": 3000.0 * airborne},
        }  # fmt: skip
        record: dict = {"t": t, "context": context}
        kind = rng.randrange(8)
        if kind < 2:
            record |= {"type": "pilot", "text": "request descent", "source": rng.choice(("voice", "clicked", "typed", "copilot"))}
        elif kind < 5:
            event = rng.choice((*EVENTS, "", "", ""))
            text = rng.choice(("contact Northfield Approach one two seven decimal five", "negative, I say again, squawk one two three four",
                               "descend flight level one zero zero", "unable, say again your request", "fly heading one eight zero"))  # fmt: skip
            record |= {"type": "atc", "text": f"World four five one, {text}", "station": station or "Tower", "event": event,
                       "unprompted": rng.random() < 0.5}  # fmt: skip
        elif kind == 5:
            record |= {"type": "understood", "intent": rng.choice(("readback", "say_again", "request_descent"))}
        elif kind == 6:
            record |= {
                "type": rng.choice(("info", "error")),
                "text": rng.choice(("nobody answers on 132.055", "the model did not answer")),
            }
        else:
            record |= {"type": "trace"}
        records.append(record)
    return records


def session_with(records: list[dict]) -> tuple[Session, list[dict]]:
    told: list[dict] = []
    session = Session(Config(), emit=told.append)
    session.log.records.extend(records)
    return session, told


def test_a_debrief_counts_this_flight_and_no_other(home):
    """What it says after two flights is what it would say had there been only the second."""
    for seed in range(80):
        rng = random.Random(seed)
        first, second = a_flight(rng, 1.7e9), a_flight(rng, 1.7e9 + 9000)
        between = {"t": 1.7e9 + 8000, "type": "info", "text": NEW_FLIGHT}
        both, alone = session_with([*first, between, *second])[0], session_with(second)[0]
        one, other = both.debrief(), alone.debrief()
        assert one == other, "the flight before is counted in the debrief of this one"
        saved = []
        for session in (both, alone):
            session.log.save = lambda folder, extra, saved=saved: saved.append(extra) or folder  # type: ignore[method-assign]
            session.save_log()
        assert saved[0]["debrief"] == saved[1]["debrief"], "the flight before is counted in the saved log of this one"


def test_the_counts_of_a_debrief_are_those_of_the_records():
    """Counted a second time, in the plainest way there is."""
    for seed in range(150):
        records = a_flight(random.Random(seed), 1.7e9)
        result = debrief.review(records)
        kinds = [record["type"] for record in records]
        assert result["transmissions"] == kinds.count("pilot") == sum(result["by_source"].values())
        assert result["controller_calls"] == kinds.count("atc")
        events = [record["event"] for record in records if record.get("event")]
        assert result["readbacks"]["corrected"] >= events.count("readback_corrected")
        assert result["readbacks"]["missed"] >= events.count("readback_missed")
        intents = [record.get("intent") for record in records]
        assert (result["readbacks"]["given"], result["say_again"]) == (intents.count("readback"), intents.count("say_again"))
        assert set(result["stations"]) == {record["station"] for record in records if record["type"] == "atc"}
        dead = sum(record["type"] == "info" and "nobody answers" in record["text"] for record in records)
        assert sum(found["kind"] == "frequency" for found in result["findings"]) == dead
        for event in EVENTS:
            assert len([one for one in result["findings"] if one["text"] == EVENTS[event][0]]) >= events.count(event), event
        assert (result["score"] is None) == (not result["transmissions"])
        clean = debrief.review([record for record in records if record["type"] == "pilot"])
        assert clean["score"] in (100, None) and not clean["findings"]
        times = [record["t"] for record in records if record["type"] in ("pilot", "atc")]
        assert result["minutes"] == round((max(times, default=0) - min(times, default=0)) / 60)


def test_a_call_is_counted_for_what_it_says_and_not_for_what_it_says_too():
    """In the logs of older versions a call is told by its words alone. "Go around, I say again" is no readback missed."""
    for words, meaning, points, kind in debrief.FINDINGS:
        said = f"World four five one, {words.strip(' ,')}, one two zero decimal five."
        found = debrief.review([{"t": 1.7e9, "type": "atc", "text": said, "station": "Tower"}])
        assert [(one["kind"], one["text"]) for one in found["findings"]] == [(kind, meaning)], f"{said!r}: {found['findings']}"
        event = next((name for name, told in debrief.EVENTS.items() if told[0] == meaning), None)
        if event:
            with_name = debrief.review([{"t": 1.7e9, "type": "atc", "text": said, "station": "Tower", "event": event}])
            assert with_name["findings"] == found["findings"] and debrief.EVENTS[event][1:] == (points, kind)


def test_the_reviews_of_a_flight_say_what_is_in_it():
    """Each finding is of a moment of the flight, is shown whole in the window, and is in the text a user sends."""
    for seed in range(150):
        rng = random.Random(seed)
        records = a_flight(rng, 1.7e9)
        waits = [rng.randint(1, 90) / 10 for _ in range(rng.randint(0, 6))]
        records += [{"t": records[-1]["t"], "type": "response", "seconds": wait, "source": "voice"} for wait in waits]
        for module, findings in ((health, health.check(records)), (flightreview, flightreview.review(records))):
            assert findings == sorted(findings, key=lambda found: found["t"])
            shown, text = module.for_app(findings), module.as_text(findings)
            assert len(shown) == len(findings)
            for found, seen in zip(findings, shown, strict=True):
                assert records[0]["t"] <= found["t"] <= records[-1]["t"]
                assert seen["title"] != found["kind"], f"{found['kind']} has no title of its own"
                assert found["text"] in text and seen["text"] == found["text"] and seen["time"] in text
            errors = [record for record in records if record["type"] == "error"]
            told = [found for found in findings if found["kind"] == "app_error"]
            assert bool(told) == bool(errors) and (not told or told[0]["detail"]["count"] == len(errors))
        about = flightreview.summary(records)
        assert about["calls"] == sum(record["type"] == "pilot" for record in records)
        if waits:
            assert about["response"]["slowest"] == max(waits) and about["response"]["calls"] == len(waits)
            assert min(waits) <= about["response"]["typical"] <= max(waits)
        else:
            assert about["response"] is None


def test_a_new_flight_begins_with_nothing_of_the_last(home):
    session, _ = session_with([])
    session.controller = Controller(Config().llm, "made-up")
    session.controller.histories = session._histories
    session.controller.remember("EGXX tower", "ready for departure", "cleared for takeoff")
    session.emit({"type": "atc", "station": "Someplace Tower", "text": "cleared for takeoff"})
    session.emit({"type": "info", "text": NEW_FLIGHT})
    assert not session._histories.get("EGXX tower"), "the controllers of a new flight remember what was said on the last"
    assert session._last_atc is None, "“Explain the last instruction” explains one of the flight before"


# ---- what is counted as it is spent ---------------------------------------------------------------------------------------


def test_every_question_to_the_model_is_counted_once_and_its_cost_added():
    rng, total = random.Random(5), {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0}
    usage = dict(total)
    controllers = [Controller(Config().llm, "made-up", usage) for _ in range(2)]  # a key changed in the middle of a flight
    for _ in range(200):
        used = {"prompt_tokens": rng.randint(0, 900), "completion_tokens": rng.randint(0, 90), "cost": rng.random() / 100}
        rng.choice(controllers)._count(used)
        total = {"calls": total["calls"] + 1, **{key: total[key] + used[key] for key in used}}
        assert usage == pytest.approx(total), "what the user pays is not what is shown"


def test_the_days_share_of_a_service_is_kept_over_restarts_and_begins_again_the_next_day(tmp_path):
    """A free service allows so many questions a day: the app must not forget how many it has asked."""
    for seed in range(15):
        rng, now, path = random.Random(seed), [1.7e9], tmp_path / f"{seed}.json"
        budget = Budget(path, 20, lambda now=now: now[0])
        begins, asked = now[0], 0
        for _ in range(120):
            now[0] += rng.choice((1, 60, 1500))
            if rng.random() < 0.15:
                budget = Budget(path, 20, lambda now=now: now[0])
                if not asked:
                    begins = now[0]  # nothing was asked, so nothing was written down
            spent = budget.spent()
            if now[0] - begins >= 86400:
                begins, asked = now[0], 0
            assert spent == (asked >= 20) and budget.left == max(20 - asked, 0), f"{asked} were asked, and it says {budget.used}"
            if not spent:
                left = rng.choice((None, None, rng.randint(480, 500)))
                budget.count(left)
                asked = asked + 1 if left is None else 500 - left


# ---- what is good for one time ---------------------------------------------------------------------------------------------


def test_a_pairing_code_lets_one_device_in_and_only_while_it_is_shown(home, monkeypatch):
    """Whatever is tried before, between and after: old codes, codes for others, the same code twice, small letters."""
    for seed in range(120):
        rng, now = random.Random(seed), [1000.0]
        monkeypatch.setattr(server.time, "monotonic", lambda now=now: now[0])
        settings = Config()
        settings.remote.enabled = True
        app = server.AppServer(settings, 0, "app-token")
        used, code, until = [], "", 0.0
        for number in range(25):
            what = rng.random()
            if what < 0.3:
                app.open_pairing()
                if code:
                    used.append(code)
                code, until = app.remote_info()["code"], now[0] + server.PAIRING_WINDOW_S
                assert code and code not in used, "the code shown is one used before"
            elif what < 0.45:
                now[0] += rng.choice((1, 100, server.PAIRING_WINDOW_S))
            elif what < 0.6 and used:
                assert not app._allowed(rng.choice(used), True, f"10.0.0.{number}"), "a code let a second device in"
            elif code:
                shown = now[0] < until
                asked = rng.choice((code, code.lower()))
                assert app.pairing_open() == shown
                assert app._allowed(asked, True, f"10.0.0.{number}") == ("paired" if shown else False), (
                    f"the code was {'on the screen' if shown else 'no longer shown'}"
                )
                used.append(code)
                code = ""
                assert not app.pairing_open() and not app._allowed(asked, True, f"10.0.1.{number}"), "it let two devices in"


# ---- how far it has got -----------------------------------------------------------------------------------------------------


def test_the_loading_bar_only_goes_forward_and_ends_full():
    for seed in range(200):
        rng, sent = random.Random(seed), []
        bar = startup.Startup(sent.append)
        for step in startup.STEPS:
            bar.step(step)
            megabytes = rng.choice((0, 0, 340))
            if megabytes:
                bar.downloading(megabytes)
                assert sent[-1].get("download_mb") == megabytes, "the first start is slow, and why is not said"
            for _ in range(rng.randint(0, 6)):
                bar.part(rng.uniform(-0.2, 1.3))
            if megabytes and step != list(startup.STEPS)[-1]:
                assert sent[-1].get("download_mb") == megabytes
        assert max(event["percent"] for event in sent) < 100, "it is full before the app is ready"
        bar.done()
        shares = [event["percent"] for event in sent]
        assert all(one <= other for one, other in itertools.pairwise(shares)) and shares[-1] == 100, shares
        after = list(startup.STEPS)
        for one, other in itertools.pairwise(after):
            assert startup.STEPS[one] > 0 and startup.STEPS[other] > 0


class Site:
    """A site that breaks off, or gives the whole file where a part was asked for, or another file altogether."""

    def __init__(self, body: bytes, rng: random.Random) -> None:
        self.body, self.rng, self.asked = body, rng, []

    def stream(self, method, url, headers, follow_redirects, timeout):
        self.asked.append(headers.get("Range"))
        site, start = self, int(headers["Range"][6:-1]) if "Range" in headers else 0
        whole = not start or self.rng.random() < 0.3
        body = self.body if whole else self.body[start:]
        cut = self.rng.choice((len(body), len(body), self.rng.randint(0, len(body))))

        class Answer:
            status_code = 200 if whole else 206

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def raise_for_status(self):
                pass

            def iter_bytes(self, size):
                for at in range(0, cut, 1000):
                    yield body[at : min(at + 1000, cut)]
                    if site.rng.random() < 0.02:
                        raise ConnectionError("the network has gone")

        return Answer()


def test_a_download_interrupted_in_any_way_ends_as_the_file_published_or_says_why(tmp_path):
    for seed in range(48):
        rng, body = random.Random(seed), random.Random(seed).randbytes(30_000)
        folder, site = tmp_path / str(seed), Site(body if seed % 6 else body[:-1] + b"?", rng)
        what = builtin.Download("https://site.test/file", "model.bin", len(body), hashlib.sha256(body).hexdigest())
        before = 0
        for _ in range(60):
            arrived: list[int] = []
            stop = (lambda rng=rng: rng.random() < 0.02) if rng.random() < 0.5 else (lambda: False)
            try:
                path = builtin.fetch(what, folder, arrived.append, stop, site)
            except (builtin.BuiltinError, builtin.Cancelled, ConnectionError) as error:
                assert not (folder / what.file).exists(), "a file that is not whole has the name of one that is"
                assert isinstance(error, builtin.Cancelled) or str(error)
                part = folder / (what.file + ".part")
                before = part.stat().st_size if part.exists() else 0
                assert before <= len(body)
                continue
            assert seed % 6, "a file that is not the one published was kept"
            assert path.read_bytes() == body and not (folder / (what.file + ".part")).exists()
            assert all(0 < done <= len(body) for done in arrived)
            break
        else:
            assert not seed % 6, "a download that goes on from where it stopped never ends"


def test_the_status_of_the_built_in_model_names_what_is_happening(tmp_path):
    """Off, coming, broken off or failed: the settings show which, and why."""
    for note in ("", "The download did not finish."):
        made = builtin.Builtin(tmp_path)
        made.note, made.fetching, made.progress = note, builtin.MODELS[0], 0.51239
        shown = made.status()
        assert (shown["fetching"], shown["progress"], shown["note"]) == (builtin.MODELS[0].key, 0.512, note)
        assert {model["key"] for model in shown["models"]} == set(config.BUILTIN_MODELS)
        assert not any(model["installed"] for model in shown["models"])


def test_a_file_written_whole_is_the_old_one_or_the_new_one(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    config.write_whole(path, json.dumps({"n": 0}))
    for number, breaks in enumerate(("fsync", "replace", "")):
        with monkeypatch.context() as patched:
            if breaks:
                patched.setattr(config.os, breaks, lambda *_: (_ for _ in ()).throw(OSError("the disk is full")))
                with pytest.raises(OSError):
                    config.write_whole(path, json.dumps({"n": number + 1}))
            else:
                config.write_whole(path, json.dumps({"n": 9}))
        assert json.loads(path.read_text(encoding="utf-8")) == {"n": 9 if not breaks else 0}
    assert re.fullmatch(r"settings\.json(\.new)?", max(file.name for file in tmp_path.iterdir()))
