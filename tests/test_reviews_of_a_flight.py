"""The health report and "Review my flight" on whole flights, flown well and flown with one thing wrong.

The journal of a flight is made up from beginning to end: any names, any delays a pilot may take, a controller or a radio
operator at the destination, a pause in the middle, the app closed for an hour. A flight on which nothing went wrong must be
given back without a word: a report that cries wolf is not read any more. Then each fault there is a title for is put into it,
and that fault, and no other, must be found.
"""

import random

import pytest

from proatc import flightreview, health
from proatc.flightreview import TITLES

WORDS = dict(zip("0123456789.", "zero one two three four five six seven eight nine decimal".split(), strict=True))
ORIGIN, DESTINATION = (51.0, -1.0), (51.0, 4.0)  # about 190 nautical miles
NO_ONE_CONTROLS = ("Traffic", "Radio", "Information", "Unicom")


def said(figures: str) -> str:
    return " ".join(WORDS[one] for one in figures)


class Flight:
    """Writes the journal of one flight as the app would. `fault`: what goes wrong on it."""

    def __init__(self, seed: int, fault: str = "") -> None:
        self.rng, self.fault = random.Random(seed), fault
        self.records: list[dict] = []
        self.t, self.miles, self.feet, self.ground = 1.7e9, 0.0, 300, True
        self.tuned, self.station, self.phase, self.paused = "121.700", "", "taxi", 0
        self.traffic = self.rng.random() < 0.5 or fault == "feed_stopped"
        self.copilot = "full" if fault == "no_readback" else self.rng.choice(("off", "readbacks", "full"))
        self.controlled = bool(fault) or self.rng.random() < 0.6

    # ---- what is written ----

    def note(self, kind: str, **more) -> dict:
        lat, lon = ORIGIN[0], ORIGIN[1] + (DESTINATION[1] - ORIGIN[1]) * self.miles / 190
        context: dict = {
            "tuned": self.tuned, "station": self.station or None,
            "aircraft": {"height_agl_ft": 0 if self.ground else self.feet - 300, "on_ground": self.ground},
            "flight": {"phase": self.phase, "flight_rules": "IFR"},
            "raw": {"lat": lat, "lon": lon, "elevation_m": self.feet * 0.3048, "on_ground": int(self.ground), "paused": self.paused},
        }  # fmt: skip
        if kind == "trace" and self.traffic:
            stopped = self.fault == "feed_stopped" and 60 < self.miles < 120
            context["traffic"] = {"error": "no answer"} if stopped else {"age_s": self.rng.randint(1, 90), "error": ""}
        record = {"t": round(self.t, 2), "type": kind, **({} if kind in ("info", "unsaid") else {"context": context}), **more}
        self.records.append(record)
        return record

    def goes(self, seconds: float, feet: int | None = None, miles: float | None = None) -> None:
        """Time passes, with a trace every twenty seconds, on the way to this height and place."""
        steps = max(int(seconds // 20), 1)
        climb = ((self.feet if feet is None else feet) - self.feet) / steps
        far = ((self.miles if miles is None else miles) - self.miles) / steps
        for _ in range(steps):
            self.t += seconds / steps
            self.feet, self.miles = self.feet + climb, self.miles + far
            self.note("trace")

    def passes(self, seconds: float) -> None:
        self.t += seconds
        if self.t - max(record["t"] for record in self.records if record["type"] != "info") > 10:
            self.note("trace")

    def pilot(self, text: str, intent: str = "readback") -> None:
        self.passes(self.rng.uniform(1, 9))
        self.note("pilot", text=text, source=self.rng.choice(("voice", "typed", "clicked", "copilot")))
        self.note("understood", intent=intent)

    def atc(self, text: str, answer: bool = True, **more) -> None:
        self.passes(self.rng.uniform(1, 6))
        self.note("atc", text=f"World four five one, {text}", unprompted=answer and self.rng.random() < 0.5, **more)
        if answer:
            self.pilot(f"{text}, World four five one")

    def hand_over(self, name: str, mhz: str, tunes: bool = True) -> None:
        self.atc(f"contact {name} {said(mhz)}")
        if tunes:
            self.goes(self.rng.uniform(3, 100))
            self.tune(name, mhz)

    def tune(self, name: str, mhz: str) -> None:
        self.t += 1
        self.tuned = mhz
        self.records.append({"t": round(self.t, 2), "type": "info", "text": f"COM1 tuned to {mhz}"})
        if self.rng.random() < 0.5 and not self.ground:
            self.station = ""
            self.goes(self.rng.uniform(1, 25))  # out of range for a moment
        self.station = name
        self.note("trace")
        self.pilot("with you", "check_in")
        self.atc("radar contact" if not self.ground else "roger", False)

    # ---- the flight ----

    def happens(self) -> None:
        """Things that are no fault, at any place of the flight."""
        what = self.rng.randrange(7)
        if what == 0:
            self.paused = 1
            self.goes(self.rng.choice((40, 1200)))
            self.paused = 0
        elif what == 1:
            self.t += 3600  # the app was closed
            self.note("trace")
        elif what == 2 and not self.asked_again:
            self.asked_again = True
            self.pilot("say again", "say_again")
            self.atc("roger", False)
        elif what == 3 and self.fault != "readback_trouble" and not self.corrected:
            self.corrected = True
            self.atc("negative, climb flight level two zero zero", event="readback_corrected")
        elif what == 4:
            for _ in range(4):
                self.atc("traffic, two o'clock, five miles, a Boeing", False)

    def fly(self) -> list[dict]:
        rng, fault, self.corrected = self.rng, self.fault, False
        self.asked_again = False
        self.records.append({"t": self.t, "type": "session", "copilot": self.copilot})
        self.note("plan", plan={"origin": "EGXX", "destination": "LFXX"})
        places = rng.sample(["Westfield", "Saint Mary", "Port Royal", "O'Brien", "Kings Lynn"], 4)
        if fault == "odd_name":
            places[3] += rng.choice((" Regl", " Intl", " County Muni"))
        self.goes(rng.choice((40, 600)))  # parked, on a frequency nobody is on
        self.station = f"{places[0]} Ground"
        self.pilot("request taxi", "request_taxi")
        self.atc("taxi to holding point runway two seven")
        self.goes(200)
        self.tune(f"{places[0]} Tower", "118.100")
        if fault != "no_takeoff_clearance":
            self.atc("runway two seven, cleared for takeoff")
        self.phase, self.ground = "climb", False
        self.goes(80, 1500, 3)
        self.hand_over(f"{places[0]} Departure", "125.500")
        self.atc("climb flight level two four zero")
        self.happens()
        self.goes(300, 24000, 45)
        self.hand_over(f"{places[1]} Center", "127.500")
        if fault == "handoffs_close":
            self.atc(f"contact {places[2]} Center {said('132.100')}")
            self.atc(f"contact {places[1]} Center {said('133.250')}")
            self.tune(f"{places[2]} Center", "132.100")
        self.goes(300, 24000, 75)
        self.happens()
        self.mid_flight()
        if fault != "no_arrival_contact":
            self.goes(rng.choice((300, 900)), 24000, 125)  # nothing said for a quarter of an hour: an ordinary cruise
            self.atc("descend flight level one zero zero")
            self.goes(300, 10000, 150)
        self.arrival(places[3])
        return self.records

    def mid_flight(self) -> None:
        fault = self.fault
        if fault == "silent_frequency":
            here, self.station = self.station, ""
            self.goes(200)
            self.station = here
        elif fault == "dead_end":
            self.pilot("what about the thing", "other")
            self.atc("unable, say again your request", False, fallback=True)
        elif fault == "station_changed":
            self.pilot("request higher", "request_climb")
            self.station = "Somewhere Center"
            self.goes(40)
        elif fault == "handoff_missed":
            self.hand_over("Far Away Center", "134.700", tunes=False)
            self.goes(200)
        elif fault == "readback_trouble":
            for level in ("two four zero", "two five zero", "two six zero"):
                self.atc(f"negative, climb flight level {level}", event="readback_corrected")
        elif fault == "app_error":
            self.note("error", text="The model did not answer.")
        elif fault == "repeated_call":
            for _ in range(3):
                self.atc("report your level")
                self.records[-3]["unprompted"] = True
                self.goes(60)
        elif fault == "odd_level":
            self.atc("climb flight level three eight one")
        elif fault == "never_heard":
            self.note("unsaid", text="climb", station=self.station, why="dropped: another call took its place")
        elif fault == "no_readback":
            self.atc("descend flight level two two zero", False)
            self.goes(80)

    def arrival(self, place: str) -> None:
        rng, fault = self.rng, self.fault
        if fault == "no_arrival_contact":
            self.goes(900, 400, 189)
        else:
            if fault == "late_approach":
                self.goes(300, 6000, 182)
            else:
                self.goes(60, 9000, 155)
            self.hand_over(f"{place} Approach", "124.300")
            self.atc("descend altitude four thousand feet")
            if fault == "quiet_approach":
                self.goes(500)
                self.atc("turn left heading two zero zero")
            if fault == "far_tower":
                self.feet = 17000
                self.atc(f"contact {place} Tower {said('119.100')}")
                self.feet = 9000
                self.goes(5)
                self.tune(f"{place} Tower", "119.100")
            self.happens()
            self.goes(240, 3000, 184)
            self.atc("cleared I L S approach runway two seven")
            if self.controlled:
                if fault != "far_tower":
                    self.hand_over(f"{place} Tower", "119.100")
                if fault == "late_landing_clearance":
                    self.goes(60, 600, 189)
                if fault != "no_landing_clearance":
                    self.atc("runway two seven, cleared to land")
            else:
                self.atc("radar service terminated, frequency change approved")
                self.tuned, self.station = "122.800", f"{place} {rng.choice(NO_ONE_CONTROLS)}"
                self.goes(rng.choice((60, 500)), 2000, 186)
                self.pilot("final runway two seven", "report_final")
            self.goes(100, 400, 189.5)
        self.ground, self.feet, self.phase = True, 300, "landed"
        self.goes(120, 300, 190)
        self.goes(rng.choice((30, 700)))


def found_in(records: list[dict]) -> list[str]:
    places = {"EGXX": ORIGIN, "LFXX": DESTINATION}
    return [finding["kind"] for finding in flightreview.review(records, places.get)]


def test_a_flight_on_which_nothing_went_wrong_is_given_back_without_a_word():
    for seed in range(150):
        records = Flight(seed).fly()
        findings = flightreview.review(records, {"EGXX": ORIGIN, "LFXX": DESTINATION}.get)
        assert not findings, f"flight {seed}: {[(found['kind'], found['time'], found['text']) for found in findings]}"


# What cannot go wrong alone.
GOES_WITH_IT = {
    "handoffs_close": {"handoff_missed"},  # one of the two is not followed
    "no_arrival_contact": set(),
    "far_tower": {"handoffs_close"},  # the centre had only just sent it to approach
}


@pytest.mark.parametrize("fault", sorted(TITLES))
def test_each_fault_is_found_and_no_other(fault):
    for seed in range(12):
        found = found_in(Flight(seed, fault).fly())
        assert fault in found, f"flight {seed}: {TITLES[fault]!r} went unnoticed; found {found}"
        assert set(found) <= {fault} | GOES_WITH_IT.get(fault, set()), f"flight {seed}: {found} for {TITLES[fault]!r} alone"
        most = 2 if fault == "handoffs_close" else 1  # both hand-offs beside the one that came too soon may be too close
        assert found.count(fault) <= most, f"flight {seed}: it is told {found.count(fault)} times"


def test_every_fault_the_reports_know_has_a_title():
    kinds = set(health.TITLES) | set(TITLES)
    assert all(TITLES.get(kind) for kind in kinds)
