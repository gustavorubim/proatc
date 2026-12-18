"""The landing clearance behind traffic, and a speed given on its own read back.

In the United States a tower clears an arrival to land behind one still ahead on final, once it sees the runway will
be free when the second crosses the threshold (FAA JO 7110.65, 3-10-6). Elsewhere the clearance waits for the runway.
A speed is read back as a level or a heading is, so the copilot reads it back and a wrong one is corrected."""

from __future__ import annotations

import pytest

from proatc import engine as engine_module
from proatc.engine import ANTICIPATE_GAP_NM, READBACK_WAIT_S, Engine, Phase, anticipates_separation
from proatc.intents import Intent
from tests.test_arrival_pace import slowed
from tests.test_fitting import EAST_27, approaching, arrival, final, on_final_call, real, rolling, sim_final, sim_rolling
from tests.test_ifr import CALLSIGN, ISSUE, world  # noqa: F401 (world is a fixture)
from tests.test_next import with_traffic

FOLLOW = f"{CALLSIGN}, number two, follow the traffic on a three mile final, runway two seven, cleared to land"


@pytest.fixture
def american(monkeypatch):
    monkeypatch.setattr(engine_module, "anticipates_separation", lambda ident: True)


def test_which_towers_clear_behind_traffic():
    assert anticipates_separation("KTPA") and anticipates_separation("PHNL") and anticipates_separation("TJSJ")
    assert not anticipates_separation("CYYZ") and not anticipates_separation("EGLL") and not anticipates_separation("KTP")


def waiting(tmp_path, raw):
    """An arrival told to continue approach, eleven miles out: the landing clearance is still to come."""
    engine, tower, _ = arrival(tmp_path)
    told = on_final_call(engine, tower, raw)
    assert "continue approach" in told and engine.flight.awaiting_landing
    return engine, tower


def test_a_us_tower_clears_number_two_behind_real_traffic_well_out(tmp_path, american):
    engine, tower = waiting(tmp_path, real(approaching(11.0), final(7.0, EAST_27, elev_ft=300.0)))
    ahead = real(approaching(9.0), final(5.5, EAST_27, elev_ft=300.0), rolling(0.5, EAST_27, ident="abc009"))
    reply = engine.tick(tower, ISSUE, ahead)
    assert reply.text.startswith(FOLLOW.replace("three", "six"))
    assert engine.flight.phase == Phase.LANDING_CLEARED and engine.flight.cleared_behind


def test_too_close_behind_the_clearance_still_waits(tmp_path, american):
    engine, tower = waiting(tmp_path, real(approaching(11.0), final(9.0, EAST_27, elev_ft=300.0)))
    gap = ANTICIPATE_GAP_NM - 0.5
    assert engine.tick(tower, ISSUE, real(approaching(9.0), final(9.0 - gap, EAST_27, elev_ft=300.0))) is None
    assert engine.flight.awaiting_landing


def test_outside_the_us_the_clearance_waits_for_the_runway(tmp_path):
    engine, tower = waiting(tmp_path, real(approaching(11.0), final(7.0, EAST_27, elev_ft=300.0)))
    assert engine.tick(tower, ISSUE, real(approaching(9.0), final(5.5, EAST_27, elev_ft=300.0))) is None


def test_a_runway_only_occupied_still_holds_the_clearance_in_the_us(tmp_path, american):
    # Nobody ahead: what is on the runway may be a departure still to roll. The clearance waits.
    engine, tower = waiting(tmp_path, real(approaching(11.0), rolling(0.5, EAST_27)))
    assert engine.tick(tower, ISSUE, real(approaching(9.0), rolling(0.5, EAST_27))) is None


def test_a_pilot_calling_final_is_cleared_number_two(tmp_path, american):
    engine, tower, _ = arrival(tmp_path)
    told = on_final_call(engine, tower, real(approaching(7.0), final(2.9, EAST_27, elev_ft=300.0)))
    assert told.startswith(f"{CALLSIGN}, Eastfield Tower, number two, follow the traffic on a three mile final, runway two seven")
    assert "cleared to land" in told and engine.flight.cleared_behind


def test_cleared_behind_the_sims_traffic_the_go_around_comes_only_close_in(tmp_path, american):
    engine, tower = waiting(tmp_path, with_traffic(approaching(11.0), sim_final(7.0, EAST_27, elev_ft=300.0)))
    reply = engine.tick(tower, ISSUE, with_traffic(approaching(9.0), sim_final(5.5, EAST_27, elev_ft=300.0)))
    assert "cleared to land" in reply.text and engine.flight.cleared_behind
    engine.flight.pending = None
    # The one ahead has landed and is still rolling out as the user passes two miles: a clearance given this way
    # expected that. Not still there a mile out: then it goes around.
    on_it = sim_rolling(0.6, EAST_27, elev_ft=300.0)
    assert engine.tick(tower, ISSUE, with_traffic(approaching(1.8), on_it)) is None
    assert "go around" in engine.tick(tower, ISSUE, with_traffic(approaching(0.9), on_it)).text


def test_a_speed_on_its_own_waits_for_its_readback_and_the_copilot_reads_it_back(world):  # noqa: F811
    engine, approach, raw = slowed(world)
    assert engine.flight.pending.expect == {"speed": 220}
    assert engine.waiting_on(approach, raw)
    read_back = next(item for item in engine.suggestions(approach, ISSUE, raw) if item["label"] == "Read back")
    assert read_back["text"] == f"Reduce speed two two zero knots, {CALLSIGN}"
    assert read_back["intent"] == {"intent": "readback", "speed": 220}
    engine.handle(Intent.from_dict(read_back["intent"]), approach, ISSUE, raw)
    assert engine.flight.pending is None


def test_a_speed_nobody_read_back_is_said_again(world):  # noqa: F811
    engine, approach, raw = slowed(world)
    given = engine.flight.pending_at
    engine.now = lambda: given + READBACK_WAIT_S + 1
    again = engine.tick(approach, ISSUE, raw)
    assert again.text.endswith("I say again, reduce speed two two zero knots") and again.expect == {"speed": 220}


def test_a_wrong_speed_read_back_is_corrected():
    expect = {"speed": 210}
    assert Engine._readback_errors(expect, Intent("readback", speed=250.0)) == ["speed"]
    assert Engine._readback_errors(expect, Intent("readback", speed=210.0)) == []
    assert Engine._readback_heard(expect, Intent("readback", speed=210.0)) == {"speed"}
    assert Engine._readback_heard(expect, Intent("readback")) == set()


def test_eight_takes_an():
    from proatc.traffic import mile_final

    assert mile_final(7.6) == "an eight mile final" and mile_final(2.9) == "a three mile final"


def test_a_speed_nobody_read_back_does_not_hold_the_next_instruction_long(world, monkeypatch):  # noqa: F811
    from proatc import ifr
    from proatc.engine import SPEED_HOLDS_S

    engine, approach, raw = slowed(world)
    looked = []
    monkeypatch.setattr(ifr, "tick", lambda *args, **kwargs: looked.append(1))
    given = engine.flight.pending_at
    engine.now = lambda: given + SPEED_HOLDS_S - 1
    engine.tick(approach, ISSUE, raw)
    assert not looked  # still time for the readback
    engine.now = lambda: given + SPEED_HOLDS_S + 1
    engine.tick(approach, ISSUE, raw)
    assert looked  # the controller carries on: a descent or a turn can be given
