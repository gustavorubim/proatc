"""The airlines heard on the frequency are those of the country the flight is in (issue 115)."""

import random

import pytest

from proatc import chatter
from proatc import phraseology as say


def heard(ident, count=400):
    """How many times each airline's radio name is heard at an airport."""
    rng, names = random.Random(1), {}
    for _ in range(count):
        spoken = chatter.flight_callsign(ident, rng)
        name = next(name for name in sorted(say.TELEPHONY.values(), key=len, reverse=True) if spoken.startswith(name + " "))
        names[name] = names.get(name, 0) + 1
    return names


def test_every_airline_that_can_be_heard_has_a_radio_name():
    """A code without one was left out without a word, and "Speedbird one two three" said in its place."""
    lists = [chatter.EUROPE, chatter.AMERICAS, chatter.ELSEWHERE, *chatter.VISITORS.values(), *chatter.AT_HOME.values()]
    assert not {code for codes in lists for code in codes} - set(say.TELEPHONY)
    assert all(codes and len(codes) == len(set(codes)) for codes in lists)


def test_over_iran_most_flights_are_irans_own():
    names = heard("OIII")
    at_home = {"Iranair", "Mahan Air", "Aseman", "Airtour", "Taban Air", "Qeshm Air", "Caspian", "Zagros"}
    assert at_home <= set(names) and 0.6 < sum(names[name] for name in at_home) / 400 < 0.8
    assert not {"Japan Air", "All Nippon", "Qantas"} & set(names)


@pytest.mark.parametrize("prefix", sorted(chatter.AT_HOME))
def test_a_countrys_own_airlines_are_heard_most_there(prefix):
    ident = (prefix + "XXXX")[:4]
    own = {say.TELEPHONY[code] for code in chatter.AT_HOME[prefix]}
    names = heard(ident, 200)
    assert sum(count for name, count in names.items() if name in own) > 100
    assert set(names) - own, "nobody from abroad"


def test_the_united_states_and_places_not_known_are_as_before():
    assert set(heard("KJAX")) <= {say.TELEPHONY[code] for code in chatter.AMERICAS}
    for ident in ("", None, "3W8", "XXXX", "ZKPY"):
        assert heard(ident, 20)
