# Verifying Pro ATC

How to know a change is right. Written for whoever works on this next, person or agent.

## The short version

Before opening a pull request, run all of this. It takes about five minutes on a fast computer, most of it the engine's tests (some 3,800), which use every core.

```bash
uvx ruff@0.17.5 format --check . && uvx ruff@0.17.5 check . && uvx mypy@1.18.2
```

```bash
uv run pytest -q -n auto
```

```bash
npm run check
```

On Windows, pytest that stops at once with "Access is denied: …pytest-of-<name>" cannot read its shared temporary folder: give it one of its own (`--basetemp <an empty folder>`). So do two runs at the same time.

If you changed anything in the window, look at it, in every window there is and every way the app is used (half a minute):

```bash
npm run build && npm run look
```

If you changed how the app is packaged, started or updated, also:

```bash
npm run pack:dir && npm run smoke
```

If you changed anything a controller says or decides, and X-Plane is installed on the machine, also:

```bash
uv run proatc verify-data --airports 300
```

```bash
uv run proatc verify-flights --flights 300
```

```bash
uv run proatc verify-flights --full --flights 300
```

```bash
uv run proatc verify-flights --mistakes --flights 300
```

```bash
uv run proatc verify-flights --unusual --flights 300
```

```bash
uv run proatc verify-flights --alone --flights 300
```

The flight sweeps and `bench-real` fly several flights at once, one for each core less two, each in a process of its own; `--workers 1` flies them one by one in this process. A flight flies the same in any process and in any order (`tests/test_sweep_speed.py`), so the report and a `--dump` are the same either way. The airport index keeps the rows it has read (an airport, the stations on a frequency around a position), as it does in the app.

`--flights all` flies one flight from every airport that has a controller (with `--full`, a tower): about 7,000 for the climb and 4,700 gate to gate. A smaller count gives the first flights of that list, so a sweep of 1,000 is the start of the sweep of every airport.

The standard check of a change to the engine is the battery: every sweep, one after another, each from every airport (the pilot who makes mistakes and the one to whom unusual things happen on 1,000 flights), into a folder, and compared flight by flight with the battery of the release the change starts from:

```bash
uv run proatc verify-battery --out logs/sweeps/0.47.2                                    # once for the release
uv run proatc verify-battery --out logs/sweeps/my-change --against logs/sweeps/0.47.2    # on the branch
```

| Sweep | What it flies |
|---|---|
| `climb` | `verify-flights`: from the climb to the destination's controller |
| `full-1`, `full-2`, `full-3` | `--full`, with engine seeds 1 to 3 (another final, another pace on the way in) |
| `stars-1`, `stars-2`, `stars-3` | `--full --stars`, seeds 1 to 3 |
| `asks` | `--full --asks` |
| `stream` | `--full --stream 3` |
| `mixed` | `--full --aircraft mixed` |
| `mistakes-1`, `mistakes-2` | `--mistakes` 1 and 2, 1,000 flights each |
| `unusual-1`, `unusual-2` | `--unusual` 1 and 2, 1,000 flights each |
| `alone` | `--alone`: between airports with no controller |

Each sweep leaves its report (`<sweep>.txt`) and one line a flight (`<sweep>.jsonl`); `battery.txt` is the table of them all, and with `--against` it counts, sweep by sweep, the flights that have a problem now and had none, those put right, and those with another problem (the flights are named in `<sweep>.against.txt`). The command ends with 1 when any flight has a problem now and had none. `--only stars,mistakes` runs the sweeps whose names start so. The two batteries must be of the same X-Plane data. `logs/` is not part of the repository.

CI runs the first three on Windows, macOS and Linux, and the packaged-app self-test on all three.

GitHub at times has no macOS runner to give. The job then waits 15 minutes and is cancelled without running a step, with the note "The job was not acquired by Runner of type hosted", and CI fails though nothing is wrong with the change. While that lasts, leave macOS out:

```bash
gh variable set SKIP_MACOS_CHECKS --body true   # leave macOS out of CI and the release checks
gh variable delete SKIP_MACOS_CHECKS            # have it back
```

The "CI passed" job prints whether macOS was checked. Have it back as soon as the runners are, and re-run CI on `main` then: until that passes, nothing merged meanwhile has been tested on macOS.

## Guardrails: the kind of fault, not the one fault

A regression test finds one fault again. A guardrail finds the next one of its kind, in code nobody has written yet. When something has broken, write the regression test, then ask which of these should have found it, and go up the list only as far as needed:

| What finds it | Where | What it is for |
|---|---|---|
| Types | `uvx mypy@1.18.2` (settings in `pyproject.toml`), `npm run typecheck` | Something missing taken for something there; a station with no airport; a word that is not one of those allowed; a value that a branch forgets. Every function of the engine says what it takes and gives |
| Lint | ruff in `pyproject.toml`, `eslint.config.mjs` | What is wrong wherever it is written: "undefined" shown to the pilot, a field too short for its text, a program run and its failure not looked at |
| Code rules | `tests/test_code_rules.py` | What is wrong in this program only: longitudes subtracted without the date line, a measured 0 taken for nothing measured, a file written in place, a clock or a database shared between threads, a pattern that a long text freezes. Each rule says why, with an example of what is wrong and what is right |
| The contract between the window and the engine | `src/shared/protocol.ts`, `tests/protocol.json`, `tests/contract.py` | Every message made in any test of the engine is one the window's types allow. After a change to `protocol.ts`: `node scripts/protocol-schema.mjs` |
| What holds for every reply | `tests/invariants.py` | Everything a controller says, in every test there is: no climb to a level below, no frequency a radio does not have, no runway there is not, no clearance that does not fit where the aircraft is, no silence without its reason |
| Any pilot, at any moment | `tests/anyworld.py`, `tests/anypilot.py`; `tests/test_any_pilot.py`, `test_any_situation.py`, `test_any_flight.py` | A made-up world written with the oddities of real data. At every new moment of a flight every question is asked and put aside again, and the world, not the engine, says whether the answer was right. No runway is excused: the one the flight leaves from can lie across its own way to the holding point, and was the one nobody looked at until 0.69 |
| Any arrival and departure | `tests/charted.py`, `tests/charted_pilot.py`; `tests/test_charted_flights.py`, `test_charted_departures.py` | Hundreds of short flights into and out of airports with charts put together from lists of what real ones have. A pilot with the chart in hand judges them: height over the ground, altitudes at waypoints, how final is joined, who is spoken to and when |
| The radio, in any order | `tests/storm.py`; `tests/test_radio_in_any_order.py`, `test_second_radio_in_any_order.py`, `test_keys_and_sound.py` | Keys, clicks, hand-offs, slow voices, lost devices and pauses at any moment. The radio is always free again, one voice at a time, and what was said was said to somebody |
| Whatever comes from outside | `tests/hostile.py`; `tests/test_outside.py`, `test_let_in_and_out.py` | Every file, service, model and message, each spoiled in hundreds of ways. A new way in fails until it has an example |
| What must stay on the computer | `tests/whole_app.py`; `tests/test_private.py` | Secrets put everywhere and looked for everywhere, a list of what a phone may ask and be sent, and a limit on everything the network can do. A new command or value fails until it is decided |
| Said, shown, kept and counted | `tests/said.py`; `tests/test_what_was_said.py`, `test_what_is_shown.py`, `test_kept_and_counted.py`, `test_reviews_of_a_flight.py` | A number is read whole or not at all; the window agrees with the sim; what is kept comes back as it was; a flight on which nothing went wrong is given back without a word |
| The window, with anything the engine may send | `src/renderer/src/App.test.tsx`, `src/testing/engine.ts` | Whatever the types allow is shown without failing, each call on offer can be reached, and each thing the engine tells is on a screen or in a list that says why not; the real ATIS opens over the page, not inside a card where the map covers it (`styles.test.ts` keeps every window in front of the rest) |
| The real page, looked at | `npm run look` (`scripts/look.mjs`, `tests/scenes.py`) | The built page in a real browser, on the real engine: eleven ways the app is used (each kind of plan, none, the copilot on and off, no sim, the cruise, the way down), each in seven windows, the radio bar and a phone among them. Every control can be reached, no text is cut off, every button is pressed and what opens is in front and can be closed. Each time it first looks at five pages spoiled on purpose, and fails if it does not see what is wrong with them |
| Nothing said is passed over | `tests/test_nothing_passed_over.py` | Every detail a call can come with is asked with two values at every moment of a flight, and has to make a difference somewhere, or be in a list that says why not |
| The app around the window | `src/main/index.test.ts` | Permissions, links, messages from the page, and the end of the program |
| Workflows and packages | `tests/test_build.py`, zizmor, actionlint, `scripts/audit.mjs` | What may change a release runs nobody's packages; a check that nothing waits for; a version with a known hole; the page's policy |
| How the tests are run | `tests/conftest.py`, `ci.yml` | Nothing is written among the program's own files; each system runs the tests at another time of day; on GitHub a test that is skipped has to be one that may be, and fewer tests than there were is a failure |
| The judges themselves | `LOOKS_AWAY` in `tests/test_code_rules.py` | How often the judges of the made-up flights look away ("on the ground: return") with no word of why. It may only become less |
| Another hand every night | `hunt.yml`, `tests/luck.py` | See [The nightly hunt](#the-nightly-hunt) |
| Real airports before a release | `scripts/verify_release.py`, `release.yml` | See [Releasing](#releasing) |
| What people download | `published.yml`, `scripts/check-release.mjs` | See [Releasing](#releasing) |

To run the ones that are not in `pytest` and `npm run check`:

```bash
uvx mypy@1.18.2
```

```bash
uvx --from actionlint-py==1.7.12.24 actionlint && uvx zizmor@1.33.1 --offline .github/workflows
```

A line that breaks a rule and is right says so where it is, with the reason: `# allowed(longitude): both are on this side of the line`. A test that breaks a rule for replies on purpose names it: `@pytest.mark.breaks("...")`. A rule that has to be excused often is a bad rule: change it.

To cover something new, add a line to the lists these are made of (an airport, a thing a pilot does, a way in, a rule) rather than a test beside them: every flight there is then meets it. An engine fault they have found and that is not mended yet is in the `KNOWN` list of `test_charted_flights.py` with what is wrong; mend it, and take the line out.

What they are worth was measured by putting past faults back, one at a time, with their own tests left out: see [the result](#what-the-guardrails-find).

A new rule is shown at work: a wrong example it finds and a right one it does not (`test_code_rules.py`, `test_invariants.py`). A check that finds nothing any more goes on passing, and nobody notices.

### The nightly hunt

A pull request is tried with the same made-up flights every time: one that fails does so for what it changed, and not for its luck. What those flights do not meet, nothing meets. So every night `hunt.yml` runs all the tests with three other hands (`PROATC_TEST_LUCK`): other airports, charts, weather, calls and moments. It also looks whether the last checks of `main` passed. What it finds is written into one open issue with the label `hunt`, with the number that finds it again:

```bash
PROATC_TEST_LUCK=1234 uv run pytest tests/test_charted_flights.py -q -n auto
```

To read it: the same test passes without the number, so either the engine is wrong in a place nobody had been (mend it, and add what was met to the lists the guardrails are made of), or the test asks for more than is true (say so in the test, with the reason). A test about one flight of the usual hand carries `@luck.usual_hand`. When the first hands were tried, on 0.69.0, both kinds turned up: an aircraft that missed its turn onto final was told nothing and flew on for three hundred miles.

### What the guardrails find

In December 2026 every fault fixed since version 0.1 that can be put back was put back into the code, one at a time: 422 of them. A fault counts as found when a type, a lint rule, a code rule or a general test fails for that fault's own reason; its own regression test does not count.

| Area | Found | Of |
|---|---|---|
| The app and its window | 31 | 31 |
| Voice, radio, devices, network and files | 150 | 163 |
| Ground, tower and visual flight | 113 | 122 |
| Departures, arrivals and approaches | 95 | 106 |
| All | 389 | 422 (92%) |

Before, it was about 15%.

Read the figure with care. The guardrails were made better by looking at what they missed, so they fit these faults. Some of the faults were kept aside and tried only once a guardrail was finished: **about one in three of those was found at first sight**, and that is the better guess for a fault nobody has made yet. The regression test for each fault stays, and so do the golden flights, the sweeps and the kept flights.

## What each layer is for

| Layer | Where | What it proves | What it cannot |
|---|---|---|---|
| Unit tests | `tests/test_*.py` | One rule gives one answer, on small invented airports | That the rules fit together over a flight |
| Golden flights | `tests/test_golden.py`, `tests/golden/*.txt` | Whole flights go the same way, word for word, as the saved transcript | That the transcript was right when it was saved: read it |
| Regressions from review | `tests/test_review.py` | Defects an outside review found stay fixed | |
| Fuzz and stress | `tests/test_robust.py` | Random calls in random states never raise, never produce a sentence with a hole in it; garbage in data files is skipped; six threads do not deadlock; a tick stays under 5 ms | That any answer is correct |
| Flights across a made-up world | `tests/test_world.py` | Whole flights are handed all the way to their destination, through zigzag boundaries, shared frequencies, cities with several airports, airports without approach, a coverage hole and an ocean | That the sim's real data has no surprise of another kind |
| Real flights worldwide | `proatc verify-flights` | The same, between hundreds of real airport pairs on this machine's X-Plane data | Needs X-Plane; not in CI |
| Gate to gate | `tests/test_world_full.py`, `proatc verify-flights --full` | Whole flights from stand to stand: clearance, taxi and crossings, takeoff, vectors to final, landing, the taxi in, every call from the suggested ones | That a person flies like the model pilot does |
| What a flight looked like | `tests/test_flown.py`, `proatc verify-flights --full` (`--dump`, `--against`), `proatc bench-real` | Each flight that landed is measured on its way down (descent clearances, level-offs, heights by the miles to fly, where final was joined); two sweeps are compared flight by flight; the engine's flights are set beside real ones of the same city pairs | A finding is a flight to read, not a fault; the model pilot comes down faster than an airliner |
| A pilot who makes mistakes | `tests/test_mistakes.py`, `proatc verify-flights --mistakes` | A wrong frequency, a missed hand-off, a faulty readback or a call out of order is put right by what the controller says, and the flight still reaches its stand | Two people's mistakes are not alike: it makes eleven kinds |
| What is out of the ordinary | `tests/test_unusual.py`, `proatc verify-flights --unusual` | Go-arounds and the approach after one, a runway occupied twice, a wind that turns, diversions by code and by name, an emergency that ends, a call made before a hand-off is heard; every field of a flight is either forgotten or kept in a diversion | Radio failure and minimum fuel: not flown by it yet |
| Airports with no controller | `tests/test_notower.py`, `proatc verify-flights --alone` | The clearance, the release and a release that runs out, the approach worked by the centre, the change to the advisory frequency, I F R cancelled and picked up in the air; circuits with a tower: joining, extending, orbits, the short approach, the last landing, the taxi back | The sweep flies no circuits |
| Visual flights and radar | `tests/test_visual_arrivals.py`, `src/renderer/src/RulesChoice.test.tsx` | However the flight came to be visual (cleared, said, chosen in the window, no flight plan, I F R cancelled), approach gives it no heading and no level and hands it to the tower on its way in; vectors for the asking, and their end; an instrument flight and an emergency are still brought in; a replay is given the choice made in the window | A real pilot's visual arrival |
| Hotkeys and joystick buttons | `tests/test_hotkeys.py`, `src/renderer/src/HotkeySettings.test.tsx` | A press sends the same call as its button, once, with exactly the keys held that were recorded; never while the microphone is open, for a call that is not on offer, or for one that took another's place a moment before; recording, changing, moving and removing; 60,000 presses at random on three systems; every call with a fixed name can be mapped; a switch that is always on is not a press; joysticks that cannot be read say why | A real joystick's button; the keys on macOS and Linux |
| Speech read by its words, and by a small model | `tests/test_speech_understood.py` | Every digit of nine readbacks said wrong is noticed, and so is a digit added or lost in 3,000 garbled ones; a value not said is never made up; over 225 calls the rules never say another call than was meant; a request is never read as a radio check; a model that is not sure makes the controller ask again; the built-in model says nothing of its own | How well a real model reads: `bench-intents` |
| The built-in model's download and server | `tests/test_builtin.py`, `src/renderer/src/LanguageModel.test.tsx` | Nothing runs until it is asked for; a download is checked, goes on from where it stopped, and changes nothing when it fails; the server is started again when it stops, not for ever, and ends with an engine that crashes | The real server and models: a stand-in is used |
| Faults reported of 0.55.0 | `tests/test_reports_0_55.py`, `src/main/engine.test.ts`, `src/renderer/src/RadioBar.test.tsx` | Every call there is, made to every question a centre can have asked at an airport with no controller, raises nothing; I F R can be cancelled at any time in the air and the route stays; a button clicked twice makes one call; speech uses four cores; no push-to-talk key means none; small airports in the United States are spoken to as the FAA does; the engine ends when it is told to, when it hangs, and when the app is gone (run as a real process on each system) | A real joystick on Linux |
| Datalink | `tests/test_datalink.py`, `tests/test_datalink_aircraft.py`, `tests/test_certificate.py` | What an aircraft may ask, the written answers, wilco and unable, a hand-off written and followed in the timed radio; the server answers only the aircraft; the X-Plane script against stand-in datarefs; the hosts file keeps everything else in it; the ToLiss's https answered with a certificate for Hoppie's names only, an untrusting aircraft noticed; on Windows, the authority trusted and taken out again in a store of the test's own, another program's left alone | That the Zibo and the ToLiss accept the wording, and that the ToLiss (WinHTTP) accepts the certificate: only a flight with each shows it. The administrator's step itself (hosts file and Windows' trusted authorities) runs only when a person presses Connect |
| Datalink, hardened | `tests/test_datalink_protocol.py`, `tests/test_datalink_requests.py`, `tests/test_datalink_flights.py`, `tests/test_datalink_server.py` | Thousands of random requests, sensible and not, are each answered with messages the Zibo's script can read, numbered after the last; a station name, a message number or a weather request cannot break a message; the standard CPDLC downlink messages are each read as the request they are, or as none, and answered once; every golden line is written in figures; whole flights across the made-up world are worked by text, logged on to every centre, every written level and hand-off wilco'd with nothing left waiting; every airport gives its clearance by CPDLC and by telex, or says plainly it cannot; many aircraft at once lose no message, an idle or half-sent connection holds up nobody, nonsense on the secure port is not taken for a refused certificate, TLS older than 1.2 is refused | The same as above: the aircraft's own acceptance of each wording is shown only in a flight |
| Real-world traffic | `tests/test_real_traffic.py`, `tests/test_fitting.py`, `tests/test_traffic_view.py`, `proatc traffic show` | The feed is read, aged and rationed as written; each rule that fits the flight in among real aircraft; with it off, every answer is as before | A live feed over a whole flight; a plugin drawing the same aircraft in the sim |
| The altitude that comes with a heading | `tests/test_descents_ahead.py`, `tests/test_ifr.py` | On a downwind or base leg with many miles still to fly the altitude is the one real arrivals have with those miles, not the leg's own; the pattern most aircraft fly is given as it was; far out the descent goes by the miles to fly, not the distance; a descent on the leg being flown does not repeat the heading |
| Speed on the way in, and what a pilot may ask | `tests/test_arrival_pace.py` | No speed below two five zero high above the airport; 220 or 210, then 180, by the miles still to fly; the speed that comes with the approach clearance; the same seed slows a flight at the same mile, another seed at another, always inside the measured range; normal speed asked, given or refused with the reason; "unable" to a speed; normal speed refused on the base leg and to an aircraft high for its miles, while "unable" is still honoured; a short approach given, limited by height, refused once cleared, with a real aircraft on final or over high ground, and no clearance on a short final from far above the joining altitude; the centre's shortcut given once, on the route, and not to an aircraft off it | Whether the pace feels right in the sim: the figures come from real arrivals, the flying was not done by a person |
| The arrival is flown, the length of final follows the traffic, an early descent is the pilot's to start | `tests/test_arrival_star.py`, `tests/test_star_flown.py`, `tests/test_fitting.py` | An aircraft on its arrival (STAR), or on its way to it, is given no heading before the arrival's own downwind leg comes to the base turn, or its last waypoint, and comes down by the miles of track it still has to fly; where each arrival is published for one runway (`tests/test_star_flown.py`), every arrival filed is flown to its end whichever runway is in use, on the arrival for that runway; off the arrival, after asking for vectors or flying away along it, it is vectored; the arrival's track is laid to the runway approach gives, not the one filed, and laid again when the runway in use changes under the flight or the pilot is given another (through 0.47.1 the old runway's part was kept, and the aircraft was turned off its arrival at once); an arrival handed over below the line approach brings arrivals down along is given its descent, a large one, as the line comes down to its level, not once it is 2,000 ft below (9,000 ft held for 15 miles through 0.47.1); finals are longer the more aircraft are on final, grow and shrink with them until the base turn, and are never inside the glide path; the descent into the contiguous United States begins earlier the higher the cruise, and one given before it is needed is "at pilot's discretion"; a STAR restriction below the terrain where the aircraft is waits for lower ground (`tests/test_flow.py`) | Whether it feels right from the seat: the lengths and distances are measured on real arrivals, and the flying was done by the model pilot |
| Cleared for the approach down the arrival | `tests/test_cleared_down_the_arrival.py` | On an arrival that publishes an altitude at every waypoint to the approach's first fix, "descend via the arrival, cleared I L S approach" to that fix's own altitude, with the level said outside the FAA; an R NAV approach reached that way is not cleared direct; with an altitude missing on the way, the aircraft already below one, too steep a way down or the long way round (a trombone, a point merge), the terrain's floor holds; taken off the arrival (vectors) the aircraft is told a level again; the altitudes are those of the runway approach gives, not of the first part in the data; on an approach's curved legs "well above the glide path" goes by the miles along them | A real flight down such an arrival; whether the altitudes on the way are met (approach does not watch them, the centre does) |
| "Descend via" the arrival, asked for | `tests/test_descend_via.py` | "Request descent via the arrival" is cleared down to the lowest altitude the arrival publishes ahead, with no level said under the FAA and the level said elsewhere; the restrictions are then the pilot's, none is issued again and one crossed high is said; refused where the arrival publishes no altitude ahead or its lowest is below the terrain's floor where the aircraft is; a descent given at the pilot's discretion stays so when asked for again; the call is offered to click only where it can be given; "one mile", not "one miles" | Whether the language model sets the flag from every way of asking (it is one line of its instructions; two cases are in `bench-intents`), and the approach controller's part: approach gives its own levels as before |
| Arrivals as real ones fly them | `tests/test_real_arrivals.py` | From a cruise below FL240 the first descent is not given early, and later still on an arrival that adds miles; from a high cruise it is given where it was; the level handed to approach goes up a thousand feet at a time with the miles the arrival adds, by 3,000 ft at most, and not without an arrival or where a tower takes the flight; in the United States the level the centre clears an arrival down to is 11,000 ft, or 8,000 ft above a high field, whatever the arrival adds, raised by terrain, and reached from flight level 240 in one clearance; far out, approach's descents follow 225 ft a mile to where final is joined; a waypoint named like a final approach course fix is not one; final is joined at the altitude published for where it is joined, and at the highest one where a fix cannot be placed or lies beside the course | That the rules fit a day other than the one they were measured on, or arrivals outside the United States; none of it flown in the sim |
| Runways from real traffic | `tests/test_real_runways.py` | An aircraft is read as landing or leaving a runway only on its centreline, low and going the right way; two decide the runway against the wind, one only with it; the real ATIS comes first; the destination is asked about from far out and counted against the day's requests | Live aircraft over a whole flight. Compared once with the real ATIS at ten large US airports (70 aircraft, no runway misread) |
| Real aircraft on the frequency | `tests/test_party_line.py` | Each call a station makes to a real aircraft, once, when it is seen to act; nothing on a frequency just tuned; the user's own flight never spoken to; a quiet sky is quiet; hand-offs to the centre, to the next centre and to approach, once, and silence after them; every way of saying a thing keeps its numbers | How it sounds over a whole flight; whether selected headings are a vector as often as assumed |
| Descent before an approach flown from a fix | `tests/test_descent_to_the_approach.py`, and "sent down long before the approach begins" in every sweep | From every distance and height, a descent is an instruction only near the fix; the altitude is read back, and asking for lower is answered | A pilot who starts down late: that is the pilot's to judge |
| Radio power | `tests/test_radio_power.py` | A radio is silent without power or switched off, only in an aircraft that has shown it as on for a minute, never while it moves or an engine runs with no radio left, and at once again with power; twenty thousand steps of values at random, missing and malformed ones too | What each add-on aircraft reports: only the sim can tell |
| X-Plane's own ATIS | `tests/test_sim_atis.py`, `tests/xplane.py`, `src/main/engine.test.ts` | Against a stand-in for X-Plane's Web API: it is off while Pro ATC runs and on again after, whether the app was closed, the engine crashed, or the sim was started again; one that was off already is left off; on Windows the engine is asked to end before it is made to | What the real sim plays with the switch off |
| Flight review | `tests/test_flight_review.py`, `proatc review` | Each finding on a made-up flight that has the fault, and not on the ordinary flights that look like it; the anonymous copy holds no callsign and no secret | That nothing else is odd in a flight: it finds what it was taught to find |
| Real-data sweep | `proatc verify-data` | The engine's main paths at hundreds of real airports raise nothing and read right | Needs X-Plane; not in CI |
| Timing tests | `tests/test_session_timing.py`, `tests/sim.py` | The session's job loop, the ATIS broadcaster and the second radio, run together: hand-offs, readbacks and tuning end right when they overlap | Real audio devices, a real sim's tuning delays |
| Log replay | `proatc replay flight-….json` | A saved flight gives the same answers again, or shows exactly which changed | Timing closer than the twenty-second trace |
| Kept flights | `proatc journals check` | Real flights kept on this machine still go the way a person last accepted | Needs X-Plane and kept journals; not in CI |
| Benchmarks | `proatc bench-speech`, `proatc bench-intents`, `proatc bench-real` | Numbers for hearing and understanding, and for how a flight comes down beside real ones, to compare before and after a change | How well it hears a real person; `bench-real` needs X-Plane and a file of real figures of your own |
| App tests | `npm run test` | The window's state for each engine message; launcher and updater decisions | The window itself |
| The plan to read | `tests/test_briefing.py`, `src/renderer/src/PlanDialog.test.tsx` | Every field of a briefing in turn, and thousands at random, holds something it never should: the plan still loads and the rest is shown; the account it came from is not in it; the controllers, the journal and the language model never get it; it goes only to the window that asks; nothing missing is shown as a number | A real briefing of every kind of aircraft: the test's has the shape of real ones, with invented airports |
| A plan typed in | `tests/test_typed_plan.py`, `src/renderer/src/App.test.tsx` | With no call made, the plan card, the map and the charts name the same departure airport, parked, taxiing and in the air; whole flights hear the same words with a plan typed in as with one that names its departure (`tests/test_any_pilot.py`); VFR chosen, the plan set and a controller called give the same flight in any order; the IFR or VFR buttons do not send the plan, and Set comes last | |
| A plan from a file | `tests/test_plan_files.py`, `tests/test_any_pilot.py`, `src/renderer/src/App.test.tsx`, `planFiles.test.ts` | Whole flights hear the same words with a plan from a file as with the same one loaded from SimBrief or typed in; 300 made-up routes come back from a file as they were filed; 1,600 spoiled files are read or refused with a reason; several plans, one, none and no folder; the cruise level asked for and remembered; a phone gets the list and no other folder; nothing is written in the sim's folder, and no message names the file; the list with the keyboard alone | A file exported by each planner: the tests write their own, since a planner's data is not ours to publish |
| The page of a paired phone or tablet | `tests/test_private.py`, `src/renderer/src/App.test.tsx` | It is shown whatever the engine sends, without the parts of the state a device is not sent; those parts are optional in `protocol.ts`, so that the window does not compile where it takes them for granted | A real phone's browser |
| The FAA's charts | `tests/test_faacharts.py`, `src/renderer/src/PlanCharts.test.tsx` | The chart of the approach, arrival and departure given is the one picked, a renumbered one says so, and no helicopter or military one is; a list that arrives cut short, or not at all, leaves the last one in use; only a file the list names is ever fetched; a refusal reaches the window that waits; a tablet has its budget | The FAA's server and a real chart being drawn: the list is an invented one in its form |
| Start-up bar | `tests/test_startup.py`, `src/renderer/src/loading.test.ts`, `StartupProgress.test.tsx` | The percentage follows the real steps of start-up and the bytes of each download within them (the first run's libraries, the airport index, both speech models), never goes back, and says nothing of what is loading; those lines go to the engine's log and the journal; a failed start is said in plain words | How smoothly a real first run moves on a slow line: the speech-to-text download was checked once against the hub with a small model |
| What is remembered is not lost | `tests/test_settings.py` | A settings file that is damaged, held by another program, or being written when the app is closed loses nothing; a value one version does not know is left out by itself | |
| Nothing private in a copy to send | `tests/test_report.py`, `tests/test_flight_review.py` | No number in a hidden copy tells where the aircraft was, whatever it is called; the callsign is hidden when only part of it was said | A callsign misheard as other words altogether |
| The callsign typed in the app | `tests/test_callsign.py`, `src/renderer/src/CallsignForm.test.tsx` | Used with no plan, ahead of the aircraft's; the last one given counts; kept between runs; hidden in a copy to share; a name and a number ("Cirrus 4GR") however it is typed, said as a name, taken out of what the pilot says and hidden too | |
| The callsign of each aircraft | `tests/test_airframes.py` | Each aircraft and livery comes back with its own, after a restart too; one from an older version goes to the first aircraft; a plan's own hides it and does not lose it; the livery's folder is asked for once a change |
| The departure and arrival filed | `tests/test_filed_departure.py` | A route with points, spaces or an older revision; the runway the departure leaves from, in the ATIS before any controller is tuned; why another was given; the words not found; what is published at each waypoint |
| The copilot switched on and off | `src/renderer/src/CopilotSwitch.test.tsx`, `tests/test_next.py` | From both windows and by hotkey; back to as much help as before |
| The radio bar | `src/main/placement.test.ts`, `src/renderer/src/RadioBar.test.tsx` | What the bar says (the last thing said to the pilot, and first of all what stops the radio), the buttons it has, where it opens, how it grows, and how far a side can be pulled | The two windows themselves (the key, changing with the talk button held, staying above the sim): tried by hand in the built app |
| Window layouts | `src/renderer/src/layout.test.ts`, `FlightStrip.test.tsx`, `Settings.test.tsx`, `store.test.ts`, `status.test.ts` | The controllers of the flight are listed in order (left, tuned, told to call next) and start again with a new flight; the flight strip shows what the plan and the clearances have given, and what must not be missed at its head; the layout chosen in the settings is kept | How either layout looks: that is checked by eye, on pictures of the built window |
| Airport index read by several threads | `tests/test_navdata_threads.py` | Each thread reads the index on its own connection, and three threads asking at once are each answered with the airport they asked for | The real index under a whole flight: a twenty-second run on it by hand gave no wrong answer in 103,074 |
| Packaged self-test | `npm run smoke` | The built app sets up its engine, loads every library and connects its window; once it has closed, nothing it started is still running | A microphone, a joystick, a running sim |

A test that needs something to listen opens it on port 0 and asks which port it was given. A port chosen beforehand can be taken by another program before it is opened, and the test then fails now and again.

Nothing here flies the sim. A change to behaviour in flight is not verified until someone has flown it; say so in the pull request.

## What only a person can check

Some things no test can hear: two radios sounding at once on a given sound card, a voice engine keeping up on a slow processor, a microphone that is really heard, the Mac and Linux builds in use. The **sound check** (Settings, or `proatc sound-check`) plays each in turn and asks the person a yes/no question after each:

| Step | What it plays | What it asks |
|---|---|---|
| 1 | A controller's sentence on the first radio | Did you hear it? |
| 2 | A weather recording on the second radio (`SecondRadio.broadcast`, on its own `Player(alongside=True)` stream) and the controller over it | Did you hear both at once? |
| 3… | The controller in each voice engine that loads (Kokoro; Phonon if installed) | Was it clear, without breaks? |
| last | Four seconds from the microphone, once the person clicks Record, with the level shown; as often as they like | Did you speak while it recorded? |

While it runs, the talk key makes no call and leaves the microphone alone.

Next to each answer it records what the machine can measure without ears: that each output stream opened, how many frames were handed to the sound card, the underruns PortAudio reported (the underflow flag `OutputStream.write` returns; `sd.get_status()` after a whole sentence), the output and input device names, the time from the reply being known to the first sound, how many times faster than real time the speech was made, and whether a piece of speech arrived after the sound before it had run out. A step is a problem when the machine saw a failure or a gap, or the person said no.

The outcome goes into the journal as one `sound_check` note (the prompts are not kept) and into `logs/sound-check.json`, and a one-line verdict is shown in the window. The check never starts by itself, and is refused while the sim is connected and the aircraft is not parked on the ground, or while a controller is talking. The tests (`tests/test_sound_check.py`) stand in for the sound card: nothing in the suite plays a sound or records one, so a passing suite says nothing about how it sounds.

**This computer** in the settings lists what can be checked without the person: whether PortAudio loaded, whether there are speakers and a microphone, and whether the push-to-talk key can be heard (on macOS, the Input Monitoring permission, asked with `IOHIDCheckAccess`; on Linux, whether the session is Wayland, where it cannot). On macOS and Linux a failed item is also told at start-up. The macOS and Linux branches are tested with stand-ins for those systems on every runner (`tests/test_report.py`, `tests/test_macos.py`); on the macOS runner, `tests/test_macos.py` also checks the real thing: IOKit answers, PortAudio loads, the key listener can be made and private files are kept to the user.

To get a tester's results, ask for a **problem report** (the header's "Report a problem", or `proatc report`): one zip in `logs/reports/` with the newest journal (and the last flight before it when the newest is under a minute old or has no flight in it), the versions, the settings without secrets, the last sound check and the checks of this computer. It never holds the OpenRouter key, the SimBrief ID or the pairing code: the settings come from the list the settings window shows, and every file is scrubbed of those values on its way in. "Hide my callsign and positions" masks the callsign and rounds coordinates to one decimal in the copy; the journal on disk is untouched.

### Not tried in a real flight yet

What the tests cover with stand-ins only, as of 0.69.0. Take a line out when somebody has flown it; a fault reported in one of these is to be expected.

| What | Since | What is not known |
|---|---|---|
| The departure runway crossed on the way to its holding point, and what an aircraft waiting to cross is told | 0.69.0 | Flown in simulated flights only, Trondheim's among them |
| The later first descent outside the United States | 0.69.0 | Measured against real arrivals; not flown by a person |
| Plan files | 0.68.0 | No file exported by Navigraph Charts itself has been read |
| Arrivals flown to their end | 0.67.1 | Flown in simulated flights only |
| The callsign kept for each livery | 0.65.1 | The livery's path (`acf_livery_path`) was never read from the real sim |
| X-Plane's own ATIS kept silent | 0.65.0 | The switch was tried against a stand-in for the sim |
| Hotkeys on a joystick's buttons | 0.59.0 | Not tried on a real one. On macOS joysticks were reported not to be found (Logitech Extreme 3D, Honeycomb Foxtrot); the cause is not known, and since 0.59.0 the settings show why none can be read |
| Radios that need power | 0.57.0 | Flown with one airliner, on 0.62.0, with no radio wrongly silent. What other add-on aircraft say about their electrics is not known |
| Local accents | 0.55.0 | Measured for being understood; nobody has said how they sound |
| The radio bar over a full-screen sim | 0.49.0 | Reported to take the sim back to a window; not seen here |
| Datalink | 0.35.0 | The Zibo 737; with the ToLiss, anything after the departure clearance ([cpdlc.md](cpdlc.md)) |

### Known and left

Some arrivals stay too high, or are given the altitudes of an arrival late: about 4 in 100 of the simulated flights gate to gate end with a problem, most of them so. The kinds are listed with their reasons in `KNOWN` (`tests/test_charted_flights.py`). Mending them is on hold by the owner's decision; no change may add to them.

**Too low beyond the 25-mile circle.** Within 25 miles of an airport its published sector altitude is the lowest level, beyond it the terrain grid's. A level given inside is not looked at again when the leg runs on out of the circle. Of 1,000 real flights gate to gate, 25 were vectored below the grid's level there, 15 of them by more than 1,000 ft, all beside mountains. The grid's level is the highest ground of a whole degree square with a margin on top, so this is not always near the ground, but a controller would not do it. Found by a hand of the nightly hunt, which counts it (`GROUND`, `tests/test_charted_flights.py`).

## Golden flights

`tests/golden/*.txt` are transcripts of scripted flights: every call, every answer, and the flight's state after each. A change that alters what a controller says fails the test with a diff.

When the change is intended:

1. Read the diff. It is the clearest description of what your change does to a flight.
2. Regenerate: `PROATC_UPDATE_GOLDEN=1 uv run pytest tests/test_golden.py` (PowerShell: `$env:PROATC_UPDATE_GOLDEN=1`).
3. Read the new transcript as a pilot would. Twice already, reading one found a real fault that no assertion had caught.
4. Commit the transcripts with the code.

Add a scenario when you add a phase of flight. Keep scripts short: positions and calls, no assertions.

## A bug report from a real flight

The app's "Save log" writes a `.txt` transcript and a `.json` file. From 0.8 the `.json` holds, for every call, what the pilot was understood to say and the sim's state, plus the engine's seed.

```bash
uv run proatc replay path/to/flight-20261116-201500.json
```

On unchanged code this prints no differences. To fix a reported fault: replay the log, see the wrong answer, change the code, replay again, and see that answer (and only that answer) change. Then add a unit test or a golden step for it.

### The journal: every flight is on disk

From 0.11 nobody has to remember to save a log. Each time the app runs it writes a journal, a line per event as it happens, to `logs/journal/session-YYYYMMDD-HHMMSS.jsonl` in its data folder:

| System | Data folder |
|---|---|
| Windows | `%APPDATA%\Pro ATC\engine` |
| macOS | `~/Library/Application Support/Pro ATC/engine` |
| Linux | `~/.config/Pro ATC/engine` |
| From source | the project folder |

It holds everything "Save log" does, plus a `session` line (version, seed, model), the `plan` whenever it changes, and a `trace` every twenty seconds while something changes: position, tuned frequency, which station answers on it (or none), and the flight's state. While approach is working the flight in, the trace also has `arrival_plan`: the way in as the controller then had it (the runway, the stage of the vectors, where final is to be joined, the miles still to fly, and each leg with its kind, its miles and where it ends), and how many seconds ago it was made. With real-world traffic on, each trace also has a `traffic` note: how many real aircraft the controllers had, how many were on the ground or left out, how near the nearest was, how old the feed's last answer was, its error if it had one, and how many requests were left for the day. With chatter on it also has `heard`: how many real aircraft the tuned station has, and how many calls to real aircraft were made, said and dropped since the app started. Chatter itself is not written to the journal, and a frequency that stayed silent could not be explained from one: no aircraft on it, aircraft that did nothing new, or calls that were made and never played. The aircraft themselves are kept only with a radio call, and only those within 20 miles. While the runway in use is read from real aircraft, a `runways` note is written each time what is seen changes: the runways landing and departing at each watched airport, and from how many aircraft. A replay is given those notes back, so that it uses the runways the flight did. The last 40 runs are kept. Nothing leaves the computer; there is no key and no audio in it.

To look into a report: open the newest journal, find the time, and read the `trace` lines around it. A frequency with `"station": null` is one nobody answers on. Then replay it:

```bash
uv run proatc replay "path/to/session-20261117-201500.jsonl"
```

## Kept flights

A journal is a whole real flight. Keeping it turns it into a regression test: before a release, every kept flight is replayed and its answers compared with the ones a person last accepted for it.

**Keep one** after a flight worth keeping (a fault was found in it, or it went through something new):

```bash
uv run proatc journals keep
```

It copies the newest journal (or the one named: `proatc journals keep path/to/session-….jsonl`) into `logs/regression/` in the data folder, names it by date and route (`2026-11-17-1008-EGLL-LFPG`), and accepts what the engine answers to it now. Beside each kept journal, `<name>.accepted.json` lists every replayed answer: where in the journal, what the pilot said, what the controller says now, and what it said in the real flight where that differs. `proatc journals list` shows what is kept.

**Check before a release:**

```bash
uv run proatc journals check
```

For each kept flight it prints the counts (calls replayed, unprompted calls replayed, calls that could not be, moments the controller could speak, new unprompted calls) and every answer that changed since it was accepted, with the time into the flight, the frequency and the position. It exits 1 if anything changed.

**What a change means.** Nothing changed: the release does not alter these flights. A change is either a fault or the intended effect of a change to the code. Read each one as a pilot would. A fixed fault changes the answers after it too (the flight goes another way from there), so expect a run of changes after the first. When every change is intended:

```bash
uv run proatc journals accept 2026-11-17-1008-EGLL-LFPG   # or --all
```

and say in the pull request what changed and why.

**It stays on this computer.** A journal holds the pilot's callsign and every position of the flight. The corpus lives in the data folder, never in the repository; do not commit a journal, an accepted file or a line of either. To paste a result into a public issue, use `proatc journals check --anonymous`: it masks the callsign and rounds positions to a tenth of a degree. Read it before pasting all the same: a callsign the pilot spoke in an unusual way can survive the mask.

**What a replay reproduces, and what it cannot.**

- The seed, so squawk codes, stands and delays are the same; the plan, at the points it was loaded or changed; the engine's clock, run on the journal's times and stopped while the sim was paused, so a readback reminder runs out where it did.
- The controller may speak unprompted at every record that holds the sim's state, the trace above all. A call it now makes where none was logged, or no longer makes, is reported. The app looks every half second and the trace every twenty, so an unprompted call made now up to thirty seconds before or after the logged one is taken as the same call (`shifted` in the counts), not reported.
- A readback the copilot or the "Read back" button made is made again from what the engine now expects, as they would. What the pilot said or typed is replayed as said.
- The station lookup's memory of who answers on each frequency is cleared before each replay.
- The runways in use: those real aircraft were seen using, and (journals from 0.47.2) those the airport's real ATIS gave, each time either changed. A flight whose airport turned round under it is replayed turning round where it did.
- Not reproduced: the reported weather (the journal does not hold the METAR, and X-Plane's METAR file changes daily, so kept flights use the sim's weather at the aircraft for every airport); other aircraft between calls (the trace leaves them out); anything the language model said. The holding and traffic settings are the ones the flight was kept with.
- A kept flight depends on this machine's X-Plane data. After an X-Plane or navigation data update, expect changes; read them, then accept.
### Flight review

```bash
uv run proatc review
```

```bash
uv run proatc review "path/to/session-20261117-201500.jsonl" --share
```

The health report below, and what a person reading the journal line by line would stop at (`src/proatc/flightreview.py`). The app shows the same list under "Review flight". `--share` also writes the anonymous copy of the flight that the app's "Save an anonymous copy" writes, to `logs/shared/`: a zip with the journal (the callsign replaced by N123AB, secrets removed, positions and words kept) and the review. `uv run proatc journals keep flight.jsonl` on the journal inside makes it a kept flight.

| Finding | What it means |
|---|---|
| Sent to the tower far too early | "Contact X Tower" at 6,000 ft or more above the ground, or 15 NM or more from the destination and still above 4,500 ft |
| A long silence near the airport | Airborne on approach's, departure's or the tower's frequency, six minutes with nothing said by anyone |
| Took off or landed without a clearance | On a tower's frequency, after talking to it, with no takeoff or landing clearance from it |
| The same call again and again | The same unprompted call three times or more (traffic calls apart) |
| A station name that is not how it is said | An abbreviation left in a name ("Regl", "Clnc"), or two roles ("Center Approach") |
| A level nobody is cleared to | "Flight level three eight one" from a controller, or in a call the app wrote for the pilot (not the level being passed) |
| Real-world traffic stopped answering | Three minutes or more with an error or no fresh answer, while the flight went on |
| Calls decided and never heard | A controller's call that was dropped before it was said |

Each was first a fault found by hand in a real flight that the health report had passed. Run over the forty journals of one computer it found the faults fixed in 0.30.1 in the flights that had them, and one that was not known: clearance delivery called "Clnc Delivery" at several airports.

### Health report

Before reading a journal line by line, let it be read for you:

```bash
uv run proatc health
```

```bash
uv run proatc health "path/to/session-20261117-201500.jsonl"
```

Without a path it takes the newest journal, from the project folder or the installed app's data folder. It prints what went wrong on the radio's side of the flight, grouped, with the time, the frequency, the stations and the position for each, and exits with 1 when there is anything to report. The app shows the same list under "Flight health" in the debrief, and writes it into the journal as a `health` line.

What it looks for (`src/proatc/health.py`):

| Finding | What it means |
|---|---|
| Nobody answered on the tuned frequency | Airborne for over a minute on a frequency with `"station": null` |
| Controller had no answer | The free-form fallback said "unable, say again your request", "say intentions" or "standby" (new journals mark those replies `"fallback": true`; older ones are read by their words) |
| Station changed on the same frequency | Mid-conversation and airborne, a different station started answering on the same frequency |
| Hand-off not followed | "Contact X on 128.525" in flight, and 128.525 was not tuned within two minutes |
| Hand-offs close together | Two hand-offs under thirty seconds apart |
| Readback trouble | Three or more corrected or repeated readbacks, or three or more "say again" |
| Never reached approach or tower | Landed without talking to an approach or tower controller near the destination |
| Approach reached late | The first call to approach was inside 15 NM of the destination |
| Errors | Errors the app reported during the flight |

Each was found on a real flight. A false alarm costs more than a missed fault, so these are not reported: a parked aircraft, a paused sim, the time the app was closed, an ATIS frequency, the seconds between a hand-off and its tuning, a hand-off on the ground, a station that changes when nobody is talking on the frequency. Distance to the destination needs X-Plane's airport data; without it, it is judged from where the aircraft landed.

When a new kind of fault is found in a journal, add a detector and a test for it, including one for the ordinary flight it must stay quiet about.

## Stress tests: whole flights

Unit tests hand the engine the station they mean. A real flight does not: the station is whatever answers on the tuned frequency where the aircraft is. Every serious fault found in flight so far lived in that gap: a centre that fell silent at its boundary, a neighbouring airport's approach controller answering and giving vectors to the wrong runway, two hand-offs seconds apart, runways whose approach was never found. `flights.fly` flies a flight the way the radio loop and a copilot do, and a flight has a problem when it is:

- left on a frequency nobody answers on, in airspace that has a centre;
- sent to a frequency nobody answers on;
- vectored to an airport that is not its destination;
- bounced between the same controllers;
- sent to another centre a few miles from the airport;
- never handed to its destination's controller, or not given an instruction by it.

Two things use it.

**In CI, on every change:** `tests/test_world.py` builds a world from nothing with the things that broke real flights, and flies 90 flights across it (17 seconds). `PROATC_STRESS=1 uv run pytest tests/test_world.py` flies every pair, over 400 flights. Both must have no problems. When a new kind of fault is found in flight, add what caused it to that world.

**Before every release, on a machine with X-Plane:**

```bash
uv run proatc verify-flights --flights 1000
```

Every 25 flights it says how far it is, how many had a problem, and how long is left. At the end it prints the problems grouped by kind with example flights. To see one flight's radio work:

```bash
uv run proatc verify-flights --show KBOS-KIAD
```

When this was first run, 180 of 300 flights had a problem. The rules that fixed them are general, not per airport: a station has a ceiling as well as a range; the station being talked to keeps answering; a flight that is handed to a station is answered by that station; the next centre is given before the boundary and not for a clipped corner, nor straight back, nor twice in twenty miles; an airport without approach is handed over inside its tower's range; a sector across the date line does not cover the world. A release that makes the numbers below worse is not ready.

| Run (0.14, real X-Plane data) | Flights with a problem |
|---|---|
| `verify-flights --flights 300`, before the rules | 180 |
| `verify-flights --flights 300`, after | 1 |
| 1,000 other flights, after | 2 |

The ones left: a route across the date line near the pole (Siberia to Alaska), and one where two entries for the same centre in the sim's data overlap. Both recover later in the flight.

The date-line flight, Golovin to Anadyr (PAGL-UHMA), was the test's fault, not the engine's: `fly` moved the aircraft from -163 to +177 by adding 340 degrees of longitude, the long way round over Canada, Iceland and Norway, while its heading and its distance were the short way's. Heading west and moving east, it was never handed from Reykjavik to Bodo, because the next centre is looked for ahead of the heading; real flights from Iceland and Greenland to Norway are (to Bodo Radio, 123.170). It now flies the short way, and with that `verify-flights --flights 1000` has no problem at all. The gate-to-gate model aircraft had the same fault: across the date line it flew on to a longitude of -194, where no station is found. Two faults of the engine's own came with it, both for a real aircraft within a degree or two of the line: an airport across it was not found on its frequency, and a centre whose airspace ends at 180 stopped answering an aircraft just across it.

### Gate to gate

`fly` starts in the climb and stops at the destination controller's first instruction. `flights.fly_full` flies the whole flight, from a stand at the origin to a stand at the destination, as a competent pilot with a copilot: the engine's suggested calls are the menu, every instruction is read back with the "Read back" call, every hand-off is tuned and checked in on, and the aircraft does what it is told. It asks for the IFR clearance, push and start, and taxi; taxis along the route the controller gave, stopping short of every runway on the way until it is cleared to cross; lines up at the end of the route and takes off when cleared; flies the SID's track, climbs to each cleared level, flies each heading and descent approach gives, intercepts final or flies an R NAV approach from its initial fix, contacts the tower, lands when cleared, vacates onto the taxiways, and taxis to the stand it is given. Without an approach controller it flies its own approach to the runway the tower gave and reports final. The aircraft is a simple model: it moves along its heading at a plausible speed, turns at rate one and climbs or descends toward its cleared level.

The pilot cannot hide a fault of the engine:

- it acts only on what it hears: headings, levels, speeds, the approach and its runway, the circling runway, the landing clearance and every frequency come from the controllers' words and readback items, never from the engine's state; it reads charts only for what a pilot has them for (the taxi route on the map, an approach's fixes, the minimum safe altitudes);
- it tunes by frequency, from what it was told or from the chart, and never tells the engine who should answer;
- it stops at every runway its route goes onto unless it was cleared to cross it, and does not move the aircraft by magic (only circling to another runway is not flown);
- every descent is checked against the minimum safe altitude where the aircraft is (within 25 miles of the airport the altitude of the sector the aircraft is in, read from its position alone with none of the margin the engine keeps round a sector's edge, or an altitude an approach to the runway publishes; the terrain below further out), and every intercept against where it joins final and how high above a three degree path;
- each flight has one of six winds, light to a 30 knot crosswind, and one in three has a different wind from the middle of the flight on;
- it stops at the first fault in a hand-off rather than finding its own way.

A flight has a problem, named with the stage of the flight it happened in and the last radio work, when:

- an exception is raised, or a controller's sentence or a suggested call matches `BAD_TEXT`;
- a suggested call, spoken, is taken for another call by its words (`heard.py`), or a readback for a right one when one of its items is changed;
- a suggested call is not answered (the app would fall back to the language model), or no call moves the flight on;
- a correct readback is refused, or the controller says the pilot erred (a level bust, a heading not flown, a runway incursion, a low altitude alert, off the route) although it did as it was told;
- it is handed to a frequency nobody answers on, or another controller answers there, or it is left on a silent one in a centre's airspace;
- it is vectored to another airport, cleared below the minimum safe altitude, given an intercept that joins final too close or too high, or the vectors never bring it to final (more than 12 headings, or 150 miles with the destination's controllers);
- it is never handed to the destination's controller, or not to the tower by four miles out;
- it lands without a landing clearance, is cleared to land on another runway than the one its approach clearance named, is not told to vacate, or cannot land (over the threshold high or off the centreline);
- there is no taxi route, a route crosses a runway the controller did not name, a route does not reach its runway or stand, or the flight does not end parked.

```bash
uv run proatc verify-flights --full --flights 300
```

```bash
uv run proatc verify-flights --full --show KBOS-KIAD
```

The same flights with another pace on the way in (`--seed`: where the arrival is slowed, and the speed it is held to on final, are drawn from it), and flown by a pilot who asks for a short approach and for normal speed as soon as each is offered (`--asks`):

```bash
uv run proatc verify-flights --full --flights 1000 --seed 2
```

```bash
uv run proatc verify-flights --full --flights 1000 --asks
```

With other aircraft kept on final for the landing runway while the flight is vectored in (`--stream N`: its final is longer, its downwind leg may be extended, it lands behind them), and filing an arrival (STAR) where the destination has one that begins on the flight's side, flown as published to the runway the pilot is told to expect, until a heading is given (`--stars`). A heading, or a routing direct past waypoints, given to a flight with more than five miles of its arrival still to fly is a problem of its own ("turned off its arrival"), except for the base turn off a downwind leg:

```bash
uv run proatc verify-flights --full --flights 1000 --stream 3
```

```bash
uv run proatc verify-flights --full --flights 1000 --stars
```

Each takes about eight minutes for 1,000 flights on its own (fifteen filing arrivals). Three at once each run at half that speed, so a battery of them finishes sooner three abreast than one after another.

Both ends of each flight have a tower that controls traffic (not an information service). In CI, `tests/test_world_full.py` flies 24 flights gate to gate across test_world's made-up world (about 20 seconds), the same 24 again with other seeds and the pilot who asks, and again behind one to three aircraft on final, and every flight into the airport with procedures on an arrival with a downwind leg, with taxiway networks and stands added to half its towered airports, a short runway that the way to the main one crosses, and published procedures at one airport. `PROATC_STRESS=1` flies every pair, 278 flights. `tests/test_gate.py` holds a test for each fault below.

Engine faults found, all fixed as general rules:

- a tower with no ground controller offered "request push and start" and did not answer it;
- on the ground, a departure or approach controller that shares the tower's frequency answered a parked aircraft; in the air, a flight sent to the tower, the departure controller, a centre or another centre on a shared frequency was answered by whoever else works it; who a flight was sent to was not forgotten when a new flight began;
- "Landshut Info" was called "Tower"; "BREMEN INFO", listed at an airport, is Bremen Information, and flights are handed to the airport's real tower;
- the initial climb was below the runway at a high airport (5,000 ft at an airport 5,500 ft high);
- a tower or departure controller whose airport no centre covers never handed a departure on (now to the centre ahead on the way to the destination, never one the climb-out only points at; a centre gives no level outside its airspace); a tower handed an arrival to a centre as if it were a departure; an oceanic sector never gave a descent;
- a runway the scenery's taxi network writes "04R" was not found for the airport's "4R"; a runway the network does not tag was crossed without a clearance; where two runways meet on a route only one was a crossing; with no taxiway to the threshold there was no departure at all (now from an entry in the nearer half of the runway); a route started on the runway the aircraft had just left; a runway the scenery shows no taxiway joining was given for departure; stands no taxiway reaches were assigned; taxiways named "None" and stand names with doubled spaces read wrong;
- base was turned so close in that the 30 degree intercept joined final a mile or two from the runway, far above the glide path; a base leg that drifted in, and a wide downwind beyond thirty miles, never got the next vector; a dogleg was given from far to the side; no vector beyond 25 miles now goes below the terrain there;
- approach handed a flight to the tower abeam the airport forty miles out, or while it was flying away over final toward an initial fix;
- an R NAV approach was cleared via an initial fix on the far side of the airport, or one nobody could get down from; one on the far side that the arrival ends at was then ruled out too, and a pilot on the arrival to Spokane was sent 69 miles round the field to another approach's fix (the R NAV Y's, without saying "Y", when the R NAV Z had been asked for); a waypoint with digits ("AA690") was read as a word; final was joined closer in than the joining altitude allows;
- the approach altitude could be below the field, or, with nothing published, below the sector altitude;
- the tower cleared a flight to land on the runway in use when approach had brought it straight in to the other end;
- at Miami, landing 27 and 30 by its real ATIS, the centre told a flight planned for 30 to expect 27, the first the ATIS named, while approach would have cleared 30;
- the aircraft's altitude was its true height, not its pressure altitude: level at flight level 250 on standard pressure in air ten degrees warmer than standard, a flight was told "check your altitude" and "expedite descent";
- the box asking for the destination of a clearance request, opened before the flight plan had loaded, stayed open once the plan gave the destination and the clearance was given, hiding the calls offered from then on;
- on an arrival into Miami, a waypoint with only a speed limit held back the descent to the level restriction after it until it was passed, forty miles late;
- on the same flight, approach took the aircraft off an arrival that ends at the fix the I L S starts from, and cleared the I L S with headings 26 miles out;
- "check your altitude" was said seconds after a new level was read back: on a twitch of the vertical speed away from a level far off, and to an aircraft still climbing when told to descend;
- an aircraft level 1,400 ft above its cleared level was not told: a bust was called only while it was still climbing, and a sped-up sim took it through the level between two looks;
- a late WILCO to an older datalink instruction accepted the newer one waiting, which was then never answered; "readback correct, contact ground" did not make that frequency the next one to tune; a clearance asked for with no plan had no altitude and gave the flight nothing to be brought down to; loading a plan while stopped at a holding point wiped the clearance; "FL35O" was read as 3,500 ft;
- a higher level was given fourteen miles before a waypoint to be crossed below it, and taken back a minute and a half later;
- "unable" to be level by a waypoint was taken for "unable" to the hand-off given just before it;
- after X-Plane was closed, the copilot's readback went to the language model with no flight state, and its reasoning was spoken as the controller.

Two attempts to fix faults were wrong and were taken back after review: taxi routes along a runway (a backtrack needs its own clearance from the tower, read back and checked against traffic, which is not modelled), and an initial fix cleared at its own published altitude below the sector altitude, up to 45 miles out. An airport whose taxiways reach a runway only along it has no taxi route, as before.

| Run (0.14 data, real X-Plane, `verify-flights --full`, 300 flights) | Flights with a problem |
|---|---|
| `--flights 100`, before the engine fixes (the model pilot as it is now) | 87 |
| `--flights 100`, after | 3 |
| `--flights 300`, after | 5 |
| 1,000 other flights (`pick_flights(db, 1000, seed=2, towered=True)`), after | 16 (27 before the last round of fixes) |
| `--flights 300`, 0.15 as released (after the review's safety fixes and the level-bust fix below) | 70, of which 49 "no taxi route" and 14 "not parked" (no route along a runway without a backtrack clearance, a known limit), 5 too high to land over high ground, 3 stands too far from a taxiway, 1 the date-line flight. No level busts, no hand-off faults. |
| First run, the first model pilot (100 flights) | 88 of 100 |
| First model pilot, after the first engine fixes | 5 |
| First model pilot, after the fixes from review | 77 (49 of them no taxi route once routes along runways were taken back) |
| The pilot that acts only on what it hears, first run | 105 |
| The same pilot, after the engine faults it showed were fixed | 55 |

On 1,000 flights (`verify-flights --full --flights 1000`, the pilot that acts only on what it hears):

| Run | With a problem | No taxi route | No way to land | Intercept too high | Crossing not given |
|---|---|---|---|---|---|
| These fixes, before their review | 218 | 165 | 26 | 15 | 3 |
| After the review's fixes (0.17) | 291 | 251 | 22 | 7 | 1 |
| With backtrack clearances (0.18) | 86 | 33 | 25 | 11 | 2 |
| With the arrival's vertical profile and the runway choice (0.19) | 51 | 21 | 9 | 4 | 2 |

The review's fixes made the count worse on purpose. An intersection departure must now leave the runway the aircraft needs (1,800 m for a jet). The 86 more flights with no taxi route were jets that had been sent off part-way along a short runway with less than that ahead. At a real airport like those, the aircraft enters the runway and backtracks to the threshold; 0.18 clears that ("backtrack runway two seven left, line up and wait"), which took the count from 291 to 86. The 33 departures still without a taxi route are the scenery's: a runway its taxi network leaves out altogether (UAUU 15R, CYUL 28), or one no taxiway touches (the dry-lakebed runways at KEDW). A final may now be joined up to 30 miles out, so an arrival held at a high sector altitude is less often too high. Where the vectors still turn it in at about 20 miles, it is up to 2,500 ft above the path (7 flights, all with a sector altitude well above the airport).

0.19 came from a real flight into Los Angeles: cleared for the ILS thirty miles out at 7,800 ft, 2,400 ft above the glide path, then handed to the tower sixteen miles out 2,700 ft above it. Outside the 25 mile circle of the sector altitudes the joining altitude had been raised to the terrain's floor and never lowered again, and nothing checked that the aircraft could get down. Approach now gives the next descent as the aircraft comes down to the last one, clears the approach only from where a descent of 400 ft a mile reaches the glide path, turns an aircraft out once when it is too high close in, turns a base leg toward final without the clearance beyond the circle and clears it inside, and says so when an aircraft on the localizer is more than 1,000 ft above the path. The first version of this turned an aircraft out again on every look, and called a turn of 180 degrees a heading not flown and a descent on the glide path a level bust; the sweep found each. It also found that the circle had been measured from the runway's threshold, not the airport (a vector at Denver 200 ft below the floor), and that the SID and STAR parts of runways 1 to 9 never matched ("01R" against "1R"). The runway choice: the flight plan's runway is used where the wind allows it (the wind alone had picked another direction at Las Vegas), the ATIS and every controller give the same one, and a grass runway beside a paved one, or a runway no taxiway reaches, is not in use: 12 fewer departures with no taxi route. The 4 intercepts still too high are over high ground (the Alps, the Andes, the Caucasus), where final is joined beyond the sector altitude's circle.

The next flight into Los Angeles, on 0.19.1, was stepped down and then cleared for the ILS thirty miles out at 7,800 ft again: low enough to reach the glide path at that altitude, which is where the 0.19 check stopped. The path is at 7,800 ft twenty-four miles from the runway, where no glideslope is received. It flew level through the path and was 1,600 ft above it by eighteen miles. The approach is no longer cleared from the terrain's floor: the clearance comes inside the sector altitude's circle, with the descent to the approach's own altitude (4,000 ft there, level before the glide path).

The same flight's journal had no record of the controller saying that approach clearance, though the engine had given it. The "Read back" button offered the clearance from the moment it was decided, seconds before its voice was ready (the voice of that clearance takes about three seconds to make and eighteen to say); a readback clicked then settled the instruction, and it was never said. `tests/test_session_timing.py` reproduces it with a slow voice. An instruction is now open to a readback only once it is on the air.

Also found by the 0.18 work, from a kept real flight: 0.17 called a taxiway passing 28 m beyond the end of Boston's runway 4L a crossing ("hold short runway four left", then a runway incursion). A route now crosses a runway only on its pavement, up to 15 m past an end; the test pilot holds short where told.

For comparison, 0.16 as released, flown by the earlier model pilot (which took the runway and the approach from the engine, so it saw fewer faults): 189 of 1,000 with a problem, 166 of them no taxi route. From the climb to the destination's controller (`verify-flights --flights 1000`), 0.16 and 0.17 both have 2 problems in 1,000 flights, both on the same flight across the date line near the pole.

An independent review of the first version of these fixes found that some were unsafe: taxi routes along the departure runway with no clearance for it, an initial approach fix cleared below the minimum safe altitude, altitude alerts silenced however far out once cleared for the approach, intercepts that could not be flown. They were reverted to the safe behaviour. Fixing the alerts then made the controller call a correct descent a level bust 24 times in 300 flights; past the initial fix of a cleared procedure, or on the localizer on a long final at or above the glide path, it no longer does.

The first model pilot hid faults: it took the approach and the runway from the engine, tuned with the engine's own hand-off lookup, teleported to the threshold and from the runway, flew in one wind, and found its own way after a hand-off fault. The 5 of 300 it reported were not the truth.

What was left before backtracks (on 300 flights, before the review fixes): 40 flights from or to an airport whose taxiways reach the runway in use only along a runway (cleared as a backtrack since 0.18); 14 arrivals over high ground (the Andes, the Himalaya, the Alps) where, with only the sector altitude to vector by, final is joined too high to land; 3 stands that no taxiway comes within 300 metres of. Not modelled by the pilot: holds, circling (it is put on the circling runway's threshold), missed approaches, STAR speed restrictions, wind drift and other traffic.

### What a flight looked like: measures and findings

A problem says a flight could not be completed. It says nothing about a flight that could: one held level for ten minutes on its way down, or given a descent every six miles, passed like any other. So the gate-to-gate sweep also measures every flight that landed (`flown.py`), the way real flights were measured, by the miles the aircraft then still had to fly:

- how many descent clearances it was given, and how many of them by approach;
- level flight of a minute or more on the way down (below the cruise, and ending more than 8 miles before touchdown: the altitude final is joined at is not a level-off), how many and for how long, and those of them in the last 50 miles;
- where the cruise was left, and the height above the airport with 60, 40, 30 and 20 miles to fly;
- where final was joined and how high;
- how far out the controller's plan of the way in was (`arrivalplan.py`): the miles it said were still to fly, each time it was made, minus the miles the aircraft then flew. As it fell (too few miles is below nought), and whichever way.

It prints the medians after the problems, and then the **findings**: flights that landed and are worth reading all the same. A flight is one when it levelled off three times or more, flew level for ten minutes or more, was given nine descents or more, joined final more than 20 miles out, was cleared for the approach 500 ft or more above a three degree path (1,000 ft is a problem), was told "you appear well above the glide path", or flew 100 miles or more above 10,000 ft with nobody answering on the radio (a gap in the sim's data, or centres the engine did not load: Sweden and Norway were silent through 0.47.0, and that was never a problem). A finding is not a problem and does not change the command's result.

```bash
uv run proatc verify-flights --full --flights 1000 --dump before.jsonl          # one line a flight
uv run proatc verify-flights --full --flights 1000 --against before.jsonl      # after a change: flight by flight
uv run proatc verify-flights --full --flights 300 --aircraft mixed             # not every flight an A320neo
uv run proatc verify-flights --full --show KMIA-KTPA                           # one flight, with its level-offs
```

`--dump` writes each flight's problems by kind, its measures and its findings (with `--mistakes`, the problems alone: that pilot's flights are not measured). `--against` compares a sweep with such a file from an earlier one of the same flights: which flights have a problem now and had none, which had one and have none, which have another, and how each measure moved over the flights that landed in both. A count of problems that stays the same can hide ten flights fixed and ten broken; this shows them. Every sweep says it is an Airbus A320neo; `--aircraft` gives another type, and `--aircraft mixed` gives each flight one of six by its city pair (a heavy, a 737 MAX, a turboprop, a business jet, a light single), so that the rules that read the type (the runway an aircraft needs, its stand) are flown with more than one. The model aircraft flies the same whatever it says it is.

0.43.1, `verify-flights --full --flights 1000` (42 flights with a problem; the 982 that landed):

| Measure | Median (middle half) |
|---|---|
| Descent clearances | 4 (4 to 7) |
| of which from approach | 0 (0 to 4) |
| Level-offs of a minute or more on the way down | 3 (2 to 3) |
| Seconds level on the way down | 678 (464 to 832) |
| Level-offs in the last 50 miles to fly | 2 (1 to 2) |
| Seconds level in the last 50 miles | 526 (368 to 680) |
| Cruise left, miles to fly | 144 (130 to 159) |
| Ft above the airport, 60 miles to fly | 8,986 (7,590 to 12,339) |
| 40 miles to fly | 6,627 (3,587 to 8,272) |
| 30 miles to fly | 3,209 (3,000 to 6,829) |
| 20 miles to fly | 3,000 (2,980 to 3,475) |
| Final joined, miles out | 11.5 (11.1 to 13.7) |
| Ft above the airport where final was joined | 3,000 (2,692 to 3,000) |

Findings: 590 flights level for ten minutes or more, 547 levelled off three times or more, 64 joined final more than 20 miles out, 10 were given nine descents or more, 8 were told they were well above the glide path, 5 were cleared for the approach 500 ft or more above it. With `--stars --seed 1` the figures are within a few of these.

The first thing they showed, on the day they were added: across the world, half of the flights are at the altitude final is joined at with 30 miles still to fly, and stay there. Real arrivals are 7,700 ft above the airport at that point. Two things do it, and only one is the engine's:

- At an airport with no approach controller (half of the sweep's destinations), the centre hands the flight to the tower 25 miles out and the model pilot flies its own way onto final from there, at the altitude it will join at. That is the pilot.
- At an airport with one (488 of the 982 flights), the flight is 4,200 ft above the airport with 30 miles to fly and 3,000 ft with 20. It is the altitude that comes with a heading: the first one is given 30 miles out, and the leg's altitude with it, however many miles the leg is (LRIS to EDHI: 3,000 ft from 33 miles to fly to 9, seven minutes level). That is the engine.

No sweep had counted either, because the flight lands.

0.44.0 changed the second (the altitude that comes with a heading goes by the miles still to fly: `vectors.with_the_miles`), and the same 1,000 flights, compared flight by flight with `--against`, are how it was measured. Over the 487 flights that landed in both and were worked by an approach controller:

| Measure (median) | 0.43.1 | 0.44.0 |
|---|---|---|
| Ft above the airport, 60 miles to fly | 10,345 | 12,642 |
| 40 miles to fly | 6,606 | 8,972 |
| 30 miles to fly | 4,177 | 6,733 |
| 20 miles to fly | 2,966 | 3,281 |
| Seconds level in the last 50 miles | 460 | 360 |
| Descent clearances from approach (mean) | 3.32 | 3.41 |

The price is in the last line: 138 flights were given one descent more by approach, or two, and 89 fewer. Over all 981 flights the findings are 588 level for ten minutes or more, 532 levelled off three times or more, 66 joined final more than 20 miles out, 8 told they were well above the glide path, 4 given nine descents or more, 2 cleared 500 ft or more above the path. The problems: 41 flights (42), with one flight that no longer has one (LTAL to UBBN) and one that failed before and now fails earlier (TKPK to SKGB, in the Andes: handed to the tower 31 miles out, beyond its reach).

Two faults were found by reading that comparison, not by the count of problems, and both were in the new rule: a descent on a leg slanting in to final repeated the leg's heading as it is worked out afresh, which for an aircraft already on a base leg is another one (15 flights joined final up to ten miles further out); and over high ground an aircraft kept high on its downwind leg was held up by the terrain's floor beyond the 25 mile circle (one flight, into Mazatlan, turned onto final 2,700 ft above the path). Each has a test in `tests/test_descents_ahead.py`.

From 0.44.1 approach keeps its plan of the way in (`arrivalplan.py`: the legs still to fly, from the aircraft to the runway), and the sweeps set it beside the flight: each time a plan is made, the miles it says are still to fly, minus the miles the flight then flew. Over the 488 flights of `verify-flights --full --flights 1000` that an approach controller worked, the plan said a median 2.5 miles more than was flown (middle half 1.5 to 2.9): the plan turns square corners and an aircraft does not. 373 were within 3 miles and 425 within 5. Four were more than 10 miles out, each with fewer miles than were flown, and each joined final 19 to 36 miles out. The one furthest out (WIMM to WAHI, 29 miles) was turned away from final over high ground to lose height ("too high to join the glide path"): a plan is the controller's intention at one look, and that turn is not in it until it is made. With arrivals filed (`--stars --seed 1`) 19 of 489 were more than 10 miles out, 13 of them with more miles than were flown. The four of those that were read are the model pilot's: told "continue on the arrival, cleared approach via" a fix, it flies direct to the fix, 13 to 33 miles shorter than the arrival the plan follows.

The sweeps' pilot starts down at once at 2,500 ft a minute and keeps that rate to the ground: below 10,000 ft, at 250 knots, that is about twice as steep as a jet comes down. It reaches each level early, which is what a sweep wants (it meets the floors first), and then waits there, so its level-offs are more and longer than a person's would be. The sweep's figures compare one version with another. For the engine beside real flights there is `proatc bench-real` (under "Benchmarks"), whose pilot comes down as a jet does.

### A pilot to whom unusual things happen

`--unusual` flies the same gate-to-gate flights with one or two unusual events in each (`unusual.UnusualPilot`), and the pilot then does what the controller says. The flight must still reach a stand, at the airport asked for. The events:

- a go-around of the pilot's own, with the landing clearance or while waiting for it;
- an aircraft on the runway on short final, on one approach or on two in a row;
- a diversion, to an airport by its code or by its name;
- an emergency, then cancelled, or flown to a landing at the destination or at the airport the controller offers;
- a hold at a waypoint on the way, for ten minutes;
- a direct to a waypoint that is not on the route;
- another departure runway asked for;
- the wind turned against the departure runway, before the taxi or at the holding point;
- a call made in the seconds before a hand-off is heard.

```bash
uv run proatc verify-flights --unusual --flights 300
```

```bash
uv run proatc verify-flights --unusual 2 --show KBOS-KIAD
```

Checked on every flight, on top of the gate-to-gate checks: no landing clearance while going around; no takeoff clearance with more than 10 knots behind while another runway has less; an instruction within four minutes of each event; a hand-off that was not heard is given; the diversion is to the airport asked for, and the old route is no longer watched; a hold is given with a time, and ends; a waypoint ahead is cleared; the squawk from before an emergency is given back; the departure leaves from the runway given.

| `verify-flights --unusual --flights 60`, real X-Plane data | 0.49.4 | 0.50.0 |
|---|---|---|
| Flights with a problem | 50 | 4 |
| Takeoff clearance with too much tailwind | 19 | 0 |
| Nothing to go by | 11 | 0 |
| Diverted to another airport than asked for | 7 | 0 |
| Emergency code kept | 5 | 0 |

On 0.50.0, 1,000 flights with each of two seeds: 54 and 37 with a problem. Of those 91, 61 have the same problem in the ordinary sweep, where nothing unusual happens (a strip with no taxiway drawn, an approach between mountains). Of the 30 others, 14 met an airport whose taxiways in the sim's data do not join the runway to a stand, most of them after a diversion. The standard battery over the same build has no flight with a new problem except one: a pilot who lined up on another runway than the one given, and whom the test pilot cannot taxi back.

On 0.52.0 the sweep draws other events as well (an emergency, a hold, a new route), so its flights are not those of 0.50.0: 53 and 48 of 1,000 with a problem, most of the new ones at airports whose taxiways do not join. In the standard battery no ordinary flight has a problem that it did not have on 0.50.0.

### Airports nobody controls

`--alone` flies between airports with a paved runway of 1,500 m, an advisory frequency and no controller, 120 to 600 miles apart, under a centre with radar (`alone.Alone`). One flight in five is between airports whose identifier is not an ICAO one ("26N"), and one in two asks the centre for vectors once it is cleared for the approach. The pilot asks the radar controller for a clearance on the ground, waits for the release, reports airborne, flies the approach the centre gives, lands at its own discretion and cancels I F R. Checked on top of the checks in the air: every one of those calls is offered and answered, and the flight is released to the advisory frequency before three miles.

```bash
uv run proatc verify-flights --alone --show KSYF-KCFV
```

On 0.53.0, every airport that qualifies: 834 flights, 5 with a problem. Three join final high, between mountains; one is given 11,400 ft at the edge of a sector of 13,400; and one airport's position in the sim's data is six miles from its runway. Before it, the centre dropped such a flight 25 miles out with no approach.

### A pilot who makes mistakes

`--mistakes` flies the same gate-to-gate flights with a pilot who makes one or two mistakes in each, then does what the controller says (`mistakes.MistakenPilot`). The flight must still reach its stand. The mistakes:

- the flight starts on a neighbouring airport's delivery, ground or tower frequency;
- the pilot calls the wrong controller of the right airport;
- the pilot makes a hand-off late, does not hear it, or forgets it;
- the pilot dials a wrong frequency, then the right one;
- the pilot reads back a wrong item, or leaves one out;
- the pilot makes a call twice, asks for taxi before the clearance, or says it is ready for departure before it has taxied.

```bash
uv run proatc verify-flights --mistakes --flights 300
```

```bash
uv run proatc verify-flights --mistakes 2 --show KBOS-KIAD
```

The number after `--mistakes` is the seed (1 without it): the same seed makes the same mistakes. `tests/test_mistakes.py` flies 33 flights with mistakes in CI, each kind three times.

Every reply is also checked, in these flights and in the ordinary gate-to-gate ones (`replychecks.ReplyWatch`):

- a runway, taxi route or SID named to an aircraft on the ground is of the airport it is at;
- nobody is cleared for takeoff away from the runway;
- on the ground, a frequency given is answered there, by the controller it was said to be;
- the squawk and the cleared level do not change without being said;
- a controller does not say the same thing over and over by itself.

Engine faults found and fixed, each with a test:

- a flight with a filed plan and no clearance was cleared for takeoff; a controller who gives clearances now gives it first, any other says who to call, and after a taxi the clearance keeps the runway the flight taxied to;
- on its stand, the same flight was given push or taxi by a controller who does not give clearances; it is now told who to call for its clearance;
- the tower cleared an aircraft on its stand for takeoff; it now sends it to ground for taxi, or gives the taxi itself where there is no ground controller;
- a departure that checked in again with the tower it had left, or with a tower it had not been sent to, was cleared to land; it is now sent on to the right controller, unless it is arriving there or on final, or that controller can no longer be reached;
- a controller asked for a clearance or a taxi at an airport with no delivery or no ground controller did not say who to call.

| `verify-flights --mistakes --flights 300`, real X-Plane data | Before the fixes | After |
|---|---|---|
| Flights with a problem | 130 | 15 (13 after the date-line and UHF fixes) |
| Cleared for takeoff without an IFR clearance | 104 | 0 |
| Cleared for takeoff away from the runway | 25 | 0 |
| No way forward | 8 | 0 |
| The wrong controller does not say who to call | 8 | 0 |

The 15 left are faults of flights without mistakes too. With seed 2, after the fixes, it is 16 flights; the one that is not among the 15 asks for taxi on the runway and is told to report ready for departure, which gets it its clearance (VYKT-VTW5).

Flights without mistakes are as before: 52 of 1,000 with a problem gate to gate (`--full`), 2 of 1,000 from the climb on.

After the date-line and UHF fixes: 47 of 1,000 gate to gate, 0 of 1,000 from the climb on, and 13 of 300 with mistakes. The five gate-to-gate flights fixed, and no other changed: two across the date line, which were sent to a tower the model aircraft could not find (PAGX-UHPX, UHMK-PABV), and three handed to a military UHF frequency listed before the VHF one, whose readback was refused (LIED-EGNJ, Cagliari Approach 372.425; LFPO-EBCV, Brussels Approach 369.2; KBTV-KEGI, Burlington Departure 278.8). A civil aircraft is now sent only to the airband, 118.000 to 136.975.

Not fixed, with or without mistakes: no taxi route (CYUL-KFAR, SIAQ-SBPJ), no way to land (SAVS-SCEL, ZWTC-VNDH), a taxi route that does not reach its stand (ZLHZ-RCPO, WBMU-VTBU), a crossing not given (UKKT-XED08), and an intercept too high (TKPK-SKGB).

With arrivals slowed by their miles to run, the pilot's requests and the centre's shortcut (0.39): 48 of 1,000 gate to gate, against 47 on 0.38 flown on the same flights and data; 0 of 1,000 from the climb on and 13 of 300 with mistakes, as before. The one flight more joins final 1,172 ft above the path beyond the sector altitude's circle, in high terrain (VTUV-RPLC): the kind listed above as not fixed, and one that changes with the speed the aircraft is turned in at. With `--seed 2` it is 47 (VTUV-RPLC in, LTAL-UBBN out) and with `--seed 3` 48 (those two, and UERO-UOOO, whose taxi route does not reach the other stand that seed gives it).

Flown by the pilot who asks (`--asks`): 48 with seed 1 and 47 with seed 2, the same flights as without the asking. The first run of it had 52. The four more were all at airports in high terrain, and each was a request that should not have been given as it was; fixed as rules, each with a test in `tests/test_arrival_pace.py`:

| Fault | Rule now |
| --- | --- |
| A short approach given where the downwind leg is flown at the sector altitude, 11,000 ft above the altitude final is joined at: the long final was what got the aircraft down (LTFH-URMN, over the threshold at 6,800 ft, 5,300 ft up; SVVG-SKIB) | No short approach where the downwind leg is flown more than 1,000 ft above the joining altitude: "unable short approach due to terrain" |
| On a short final, joined inside where the glide path comes down to the joining altitude, nothing said how high was too high: cleared at 14,000 ft, ten miles out (LTFH-URMN) | Not cleared from where it could not be down at the joining altitude by the time it joins; it flies on, and its height decides how long final is |
| Normal speed given on the base leg, or with the approach clearance, to an aircraft thousands of feet above what it could lose (SA7Q-SLTJ, SVVG-SKIB) | Refused on the base leg ("for the turn onto final") and to an aircraft more than 1,000 ft above a three degree path for its miles ("for the descent"). "Unable" to a speed is still honoured |
| Given its own speed 44 miles out, then cleared from the sector altitude at 290 knots (LGKS-LICC, 900 ft over the threshold) | Its own speed lapses once the aircraft is high for its miles: it is slowed like anyone else |

Not flown by the runs up to 0.39: arrivals (STARs) and the centre's shortcut, because those sweeps' flights are filed direct. Those were tried on real navigation data and on the author's own recorded flights instead: 40 flights replayed on 0.38 and on 0.39 with no exception, the answers differing only in the speeds and in a descent that was missing (an arrival whose only restriction is a speed limit, `tests/test_procedures.py`). Arrivals are flown from 0.40 on (`--stars`); the shortcut still is not.

With the length of final following the traffic, arrivals left on their STAR and the descent by level (0.40): 48 of 1,000 gate to gate, the same flights as on 0.39; 47 with `--seed 2` and 48 with `--seed 3` (47 and 48 on 0.39); 48 flown by the pilot who asks, as before; 0 of 1,000 from the climb on and 13 of 300 with mistakes (0 and 13). Behind three aircraft kept on final (`--stream 3`): 48, the same kinds.

Filing an arrival (`--stars`), which no run had done before: 45 of 1,000 with seed 1, 44 with seed 2, and 46 with seed 3 behind two aircraft on final. Fewer than filed direct: four flights that arrive too high from a straight line do not when they file an arrival (SAVS-SCEL, ZWTC-VNDH, VVBM-ZPLJ, UWPP-EYPA). The first run of it had 26 of 300 with a problem, and the first 1,000 had 51. What it found in the engine, each now a rule with a test (`tests/test_arrival_star.py`, `tests/test_flow.py`, `tests/test_fitting.py`):

| Fault | Rule now |
| --- | --- |
| A centre gave an arrival's restriction in the cruise, far out over terrain higher than it ("cross ... at three thousand" 118 miles out over mountains): cleared below the minimum safe altitude on 6 of 300 flights. Older than 0.40; no run had filed an arrival | A restriction below the terrain's safe altitude where the aircraft is now is not given from there. The centre's own descent comes first, and the restriction over lower ground |
| With a final of six or eight miles, an aircraft flying in beside the centreline was still with approach four miles out: the hand-off was tied to four miles inside where final is joined (WPDL-WBKW, VDSR-WBGG, LEEM-EGKA) | With the tower five miles out at the latest, however short the final |
| From the end of an arrival that ends beside final, the miles to run were counted round a whole pattern, nine too many, and the descent came late (SCTB-SCCF, over the threshold 1,300 ft up) | Counted straight in from the arrival's end |
| Over high ground the shorter final took away the miles that got the aircraft down (LTFH-URMN, a final of 8 miles where it had 10), and an aircraft left on its arrival came to final at the sector altitude | Where the sector altitude is more than 3,000 ft above the altitude final is joined at, finals are 9 to 18 miles as before and an aircraft on its arrival is vectored as before |

And in the model pilot, which had never flown an arrival: it ignored a waypoint's speed limit (7 flights told they had missed a restriction), flew on past the airport after its arrival's last waypoint where nobody vectors (KFMN-KEGE, LEVN-EGKB), and filed an arrival from the first waypoint of its part for one runway, half way along it (SNJN-SBJV, RJFY-ZGKL, told they were off the arrival).

Filing an arrival found four more faults that 0.40 left in. Fixed in 0.40.1, each with a test:

| Fault | Rule now |
| --- | --- |
| An arrival that leads to an R NAV approach by an initial fix beyond the runway: the way to the fix crosses final, and there the aircraft was told "you appear well above the glide path" and sent to the tower with the whole procedure still to fly. The model pilot turned onto final there too, and came over the threshold 6,200 ft up (LYKA-LESO) | Until it is at the fix, an aircraft cleared via an initial fix is not on final, where its track crosses it or not; and being nearer the runway than the fix no longer counts as having reached it while the fix is still ahead (`tests/test_procedures.py`) |
| An arrival brought the aircraft to 0.7 miles beside final, 24 miles out. It was given the final course as its heading, flew on beside the centreline and never met it (YIMT-YMAV) | The final course is the heading only within 0.3 miles of the centreline; from there to 0.7 miles, a 20 degree cut (`tests/test_gate.py`) |
| X-Plane's atc.dat gives six centres (Sweden, Polaris, Rhein, Hannover, Vilnius, Ljubljana) only as 8.33 kHz `CHAN` lines; the reader took `FREQ` lines only, dropped them, and their airspace had no controller (0.47.0) | Both kinds of line are read; where X-Plane is installed, every centre its atc.dat gives is checked to load (`tests/test_handoff.py`) |
| Between one centre's airspace and the next the sim's data has a gap. The last centre, still heard along its boundary, looked for the next one only where the aircraft was, and the flight came into the next centre's airspace on a frequency going quiet (LZDB-EFVA, Riga to Helsinki) | Out of its sector and over nobody's, a centre gives the one a minute and a half ahead, as it does from inside (`tests/test_handoff.py`) |
| Told the runway it had filed, the flight's arrival was laid again as a new track, and the model pilot began it again from a waypoint behind the aircraft (EW5-KPWK). In the model pilot, not the engine: 0.40's notes took it for an oceanic sector | An arrival laid again as it was is the same track (`tests/test_arrival_star.py`) |

Looking at the third found a fault that the flights filed direct had carried, on 0.39 and on 0.40, as "left on a dead frequency" (UKDD-EPSC, UKHP-EHBK, ZWQT-UTSK): two sectors with one name and different frequencies, Kyiv's lower and upper airspace and two pieces of Tashkent's. The flight was "with Kyiv already", so no frequency was given, and the one it was on went quiet 45 miles into the other sector. The new frequency is now given ("contact Kyiv Control one one eight decimal six seven"), unless the next sector works the one the flight is on.

After those (0.40.1), with 0.40's figures in brackets: filed direct, 45 of 1,000 with seed 1, 44 with seed 2 and 45 with seed 3 (48, 47, 48); by the pilot who asks 45 (48); behind three aircraft on final 45 (48); filing an arrival 40 with seed 1, 39 with seed 2 and 40 with seed 3 behind two (45, 44, 46); 0 of 1,000 from the climb on and 13 of 300 with mistakes, as before. In every run the flights that no longer have a problem are the ones named above, and no flight has a new one. What is left are the kinds listed above for flights filed direct.

The Miami to Tampa flight this began with (the Blfrg three arrival, landing south) was replayed from its recording and flown again by the model pilot on 0.39's rules and on 0.40's: the centre's descent 98 miles out and at the pilot's discretion (115, as an instruction), no heading until the arrival's last waypoint (a heading 29 miles out, 11 miles before the arrival's own downwind leg), cleared 17 miles from touchdown with nobody ahead (21), and 21 behind three. ![The two tracks](arrival-on-the-star.png)

With the minimum sector altitude read sector by sector (0.43.1, `tests/test_sector_altitude.py`), and 0.43.0's figures in brackets: filing an arrival 38 of 1,000 (40), filed direct 42 (44), 0 of 1,000 from the climb on (0), 12 of 300 with mistakes (13). Three flights no longer have a problem, and no flight has a new one. Into Catania from the east (LGKS-LICC): cleared for the approach from Etna's 13,300 ft with 24 miles to run, over the threshold at 600 ft; now turned away for the descent, on the glide path 15 miles out, and landed. Into Lijiang (VVBM-ZPLJ), which did not get down either. And into Utsunomiya (ZYJX-RJTU), joined 35 miles out at 9,600 ft and sent to the tower 31 miles out, where another airport's tower on the same frequency answered; now joined 21 miles out at 5,000 ft and with the tower at 17. No flight was cleared below the altitude of the sector it was in, which the check reads from the aircraft's position with none of the engine's margin. The model pilot's aircraft has no magnetic variation, so these flights read the sectors' magnetic bearings as true ones; the variation is tried in the tests, and on the author's recorded flights, where one altitude changes (7,700 ft for 7,800 at Los Angeles, the sector's own in place of the highest).

## Real-world traffic

Off by default, and nothing in the test suite asks the service: `tests/test_real_traffic.py` reads sample answers in `tests/fixtures/real_traffic/` (made-up aircraft) for the feed's parsing, ageing, request budget and the merge with the sim's own aircraft, and `tests/test_fitting.py` holds a test for each rule by which a controller fits the flight in among real aircraft, one that the engine's answers are the same as before when there is no real traffic, and one that runs a departure against a saved feed.

To try it without the network or the time of day mattering, save a few minutes of a busy airport and play it back:

```bash
uv run proatc traffic record KLAX ../klax.jsonl --minutes 6
```

```bash
uv run proatc traffic show ../klax.jsonl
```

`record` asks adsb.lol every 15 seconds (each question is one of the 500 a day it answers without a key) and sends only the airport's position. `show` plays the file through the code the app uses and prints, answer by answer, who is on final for which runway, who is on a runway, how many were left out, and when a departure holding short would be cleared. With `real_traffic_file = "…/klax.jsonl"` under `[atc]` in `config.toml` and "Real-world traffic" switched on, the app plays the file in a loop instead of asking the service: put the sim's aircraft at that airport and the map and the controllers work from it. Keep saved feeds outside the repository. For one run, without writing to any file, the environment does the same: `PROATC_REAL_TRAFFIC=1` switches real traffic on and `PROATC_REAL_TRAFFIC_FILE` names the saved feed. That is the way to try it from source on the data folder of an installed app (`PROATC_HOME`): an installed version that does not know `real_traffic` refuses a `config.toml` that names it. For the same reason the app's own switch is remembered under `config_newer` in `settings.json`, apart from the other settings, which an older version reads as before.

Not verified by any test: the map in the window against a live feed for a whole flight, a plugin that draws real traffic in the sim (the duplicate rule is tested with invented targets only), and how the limits feel in a real flight. They are constants in `fitting.py`, `traffic.py` and `realtraffic.py` so they can be changed after flying it.

The route on the map: `tests/test_route_map.py` covers the points of a plan (SID, STAR, approach, vectors, a destination only, no plan), which leg is being flown as the flight goes on, that the distance off the track is the controllers' own, and that with real-world traffic off the map opens no connection. `map.test.ts` and `TrafficMap.test.tsx` cover how it is drawn. Not verified by any test: how it looks over a whole flight.

What the map draws under the aircraft (terrain, water, borders, airspace, city names): `tests/test_map_layers.py` makes its own X-Plane in a temporary folder, with a scenery tile a few posts wide packed as X-Plane packs them, a shapefile of one lake and a file of borders, and checks the archive reader, the heights, the pictures (their colours, their light, water left clear), the tiles and lines as they are sent, that a request is refused before anything is made of it, and that answers go only to the window that asked. `map.test.ts`, `store.test.ts` and `TrafficMap.test.tsx` cover which tiles and lines the map asks for, where it puts them, and each switch. Not verified by any test: how the layers look. Look at them against the real scenery after changing how they are made or drawn: with real-world traffic on (a saved feed will do), check that the coast in the picture of the ground meets the water, that there is no line between two tiles, and that an airport's control zone is around the airport.

## Timing tests: two things at once

Three things run at the same time in the app: the session's job loop (the pilot's calls and the copilot), the ATIS broadcaster (which also makes the controllers' unprompted calls and plays the chatter) and the second radio. Every other test calls them one step at a time, so none can see a fault that needs two of them at the same moment. One such fault lost a real flight its hand-off to approach: a centre said "contact approach" while the copilot was tuning the previous hand-off, and the copilot checked in with the wrong centre.

`tests/sim.py` runs the real `Session`, `AtisBroadcaster` and `SecondRadio` threads against stand-ins: a sim whose aircraft flies a straight line and whose radio reports a new frequency after a delay (or never, or refuses it, or a few kHz off what was written), a sound card on which a sentence lasts as long as it takes to say and which notes every sentence cut off by another, voices that can take seconds to make (`voice_delay`, as the real engines do), a microphone that hears only while the key is down, a push-to-talk key and a language model. Every wait and sleep in `voice_loop.py` and `radio.py` goes through a clock (`proatc/clock.py`); the tests pass `SimTime`, which runs one thread at a time and moves time on only when all of them are waiting. A minute of flight takes a fraction of a second and gives the same result on every run.

To add a scenario, in `tests/test_session_timing.py`:

```python
def test_what_happens_as_a_sentence(rigs):
    rig = rigs(tune_delay=1.8)  # copilot, auto_tune, refuse, chatter, seed, ...
    rig.controller_says(5, handoff_to_next_centre)  # the controller on frequency says it at 5 s
    rig.run_until(12)
    rig.tune_by_hand(EAST_2)  # or rig.say(text, Intent(...)), rig.click(...)
    rig.run_until(50)
    ok(rig, rig.settled_on(EAST, "Eastland Control"))  # frequency, checked in, nothing owed, nobody talked over
```

`rig.transcript()` prints the run with times and the station on frequency. **A new fault involving the copilot, or two things happening at once, is reproduced here first**, then fixed. Run a new scenario twenty times in a row: it must pass every time.

## Dead ends

A call the rules engine has no rule for falls to the language model, which may only inform or decline: for the pilot, a dead end. `tests/deadends.py` builds the whole matrix on invented airports, without X-Plane or a model: every intent the app knows, on every kind of station (delivery, ground, tower, departure, approach, centre, oceanic, unicom, information service), in every main state of an instrument and a visual flight, one of them just after the controller has asked a question ("confirm you are following the departure").

```bash
uv run python -m tests.deadends            # the matrix, state by state
uv run python -m tests.deadends --missing  # only the unanswered calls a pilot plausibly makes
uv run python -m tests.deadends --false    # answers that are not true of the flight, with the rule that made them
```

An answer only counts when it is true. Every reply is read against the flight's state at that moment: a level after "climb", "descend" or "maintain" must be the level the flight is now cleared to, and a climb is never given to an aircraft above it nor a descent to one below; a heading, squawk or speed said must be the one assigned; a frequency must be the hand-off or one of the airport's own; a runway cleared for takeoff or landing must exist and suit the wind; no approach is cleared on the ground. Each cell records which function made the reply, and the answers are counted by kind: specific, a bare "roger", a bare "unable"/"say again", "contact …" (another controller's), silence. `tests/test_answers.py` holds the plausible gaps at zero; `tests/test_answers_state.py` holds the false answers at zero and reads the text of the cells an independent review found wrong (on final, after landing, after a diversion, after a hand-off, on the takeoff roll, on an information service). Only `other` (speech nobody foresaw) and a blind call to other traffic are left to the model. A new intent is measured as soon as it is in `intents.py`.

| Matrix (0.14) | Plausible cells | No rule | False | Specific | Roger | Unable | Contact | Silence |
|---|---|---|---|---|---|---|---|---|
| Main, before | 2,220 | 742 | | | | | | |
| First version of this work, new intents | 4,110 | 0 | 61 | 2,674 | 90 | 378 | 361 | 546 |
| After the review | 4,110 | 0 | 0 | 2,615 | 250 | 320 | 379 | 546 |

The rogers that grew are mostly an information service acknowledging a request it can neither grant nor refuse, which is what it should do.

A yes or a no counts as plausible only where a question was asked.

## Fuzz tests

Every random choice is seeded. A failure message names the seed and the step (`seed 137 step 22 Westfield Tower`); `one_flight(make, stations, 137)` in `tests/test_robust.py` reproduces it. Do not loosen `BAD_TEXT` in `src/proatc/verify.py` to make a failure pass: it lists what a controller's sentence must never contain.

## The real-data sweep

`proatc verify-data` runs clearances, taxi routes, procedures, arrivals, VFR calls and chatter at the airports with the most frequencies and a random sample of the rest. It reports exceptions and sentences that read wrong, grouped, with example airports. Last full run: 400 airports, about 80,000 checks in under a minute, no failures.

## Benchmarks

Not run in CI: they need the speech models or a language model.

- `proatc bench-speech` speaks 25 radio calls in four voices, clean and through the radio effect with two levels of noise, and measures word errors and whether the numbers survive. `--quick` runs a third of it.
- `proatc bench-intents` runs three sets of transcripts through the configured model and checks the intent and every value: 99 ordinary ones, 66 in the pilot's own words, and 60 held out. It costs a fraction of a cent on OpenRouter. `--builtin gemma-4-e2b` measures a built-in model, downloaded in the app. The small models' examples were improved with the first two sets; the third is only for the score, so do not change anything because of what goes wrong in it.
- `proatc bench-off-script` runs 23 calls in the pilot's own words ("it's getting bumpy, any chance of a bit lower"), each in a situation (cruise, approach, ground, an open controller question, a mayday, short final), through both readings as the app reads them. It counts calls placed on the first reading, acted on or asked back on the second, left unclear, and the one that matters most: WRONG AND ACTED ON, a call the rules would carry out that the pilot did not ask for. It exits with an error when there is one.

Baseline on 0.8 (Windows, NVIDIA graphics card, `small.en`, default model `anthropic/claude-haiku-5.5`):

| Benchmark | Result |
|---|---|
| `bench-speech`, 300 calls | word errors 8.3%; numbers right in 284 of 300 calls (95%); 0.15 s a call |
| `bench-speech`, by condition | clean 8.0%, radio effect 7.5%, noisy radio 9.3% word errors |
| `bench-intents`, 61 transcripts | 60 understood exactly (98%); the miss was a blind call taken for a position report, which the engine treats the same way |
| `bench-intents` on 0.15, 89 transcripts | 85 understood exactly (96%). The misses: "roger" to an instruction taken as an acknowledgement (treated as the readback anyway); a blind call taken for a position report; "request frequency change to get the ATIS" taken as a request for information; "negative, request vectors back to the departure" taken as "negative" (it still gets a way back, direct to the next waypoint) |
| `bench-intents` on 0.16, 89 transcripts | 85 understood exactly (96%). "Negative, request vectors back to the departure" is now right; "request wind check" is now taken as a request for the weather, which is also answered with the wind. The other three misses are as on 0.15 |
| `bench-off-script` on 0.16, 23 calls | 23 right: 22 on the first reading, "the coffee on this flight is terrible" left unclear; 0 wrong and acted on. Without the situation given to the first reading: 20 right, 3 wrong and acted on ("correcting back onto it now" to the off-track question, "head back to where we came from" after a mayday, "are we good to land") |

The small models on 0.56, each read as the app reads it. Right / asked again / taken for something else:

| Model (4-bit) | Held out, 60 | A call, four processor cores | On a graphics card (RTX 4070) | Memory |
|---|---|---|---|---|
| Gemma 4 E2B | 44 / 7 / 9 | 0.27 s | under 0.1 s | 3.1 GB |
| Nanbeige 4.3 3B | 35 / 10 / 15 | 1.43 s | 0.1 to 0.2 s | 6.0 GB |
| Qwen 3.5 2B | 32 / 22 / 6 | 0.33 s | 0.1 s | 2.3 GB |
| Granite 4.0 H 1B (not offered) | 27 / 19 / 14 (graphics card) | not measured | 0.2 s | |
| LFM2.5 1.2B (not offered) | 18 / 32 / 10 (graphics card) | not measured | 0.2 s | |

On a graphics card the scores differ by a call or two. The limit on how sure a model must be was chosen with the first two sets. Before it was there the held-out set had been scored once: the same 44 right for Gemma, with 16 taken for something else.

The two voice engines, compared on 0.9 (same machine; `proatc bench-speech --engine kokoro` and `--engine phonon`):

| | Kokoro | Phonon (trial) |
|---|---|---|
| Wait from the reply being known to the first sound, 16 calls | median 1.5 s, longest 6.0 s | median 0.25 s, longest 1.9 s |
| Word errors when heard back, 300 calls | 8.0% | 9.0% |
| Calls with every number right | 282 of 300 (94%) | 276 of 300 (92%) |

Phonon made 1 of 16 calls more slowly than it is spoken, on a 24-thread processor: on a slower one its speech may break up. Nobody has listened to either result: the clarity figures are speech recognition hearing the voices back.

Run the relevant one before and after changing `stt.py`, the recognition prompt, `intents.py` or the default model, and put both results in the pull request.

### The engine's flights beside real ones

`proatc bench-real <file>` flies given city pairs gate to gate with the model pilot, measures each flight as the sweep does (see "What a flight looked like"), and prints every measure beside the same one of real flights of that pair: the engine's median, the real one, the difference, and the pairs furthest out. The pairs furthest out are the ones to read: `--show <label>` prints their radio work.

The sweeps prove that a flight can be completed. They cannot show that it was flown like a real one: the four arrival faults fixed in 0.43.0 (a final joined at 9,000 ft on a 29 mile final among them) had passed every sweep for many releases, and were found only by setting the engine beside real arrivals. This command is that comparison, kept.

Its pilot is the sweeps' pilot with one difference: below 10,000 ft it comes down at 1,500 ft a minute, as a jet does at 250 knots, not at the sweeps' 2,500 (`--descent 2500` flies that one). At 2,500 it is level at every step, waiting for the next, where a real aircraft is still coming down, and the comparison would blame the engine for the pilot.

The file is your own. It is not part of the app and nothing here downloads or ships flight data: it holds the pairs to fly (origin, destination, cruise level, the arrival to file, the wind) and, for each, the medians of real flights, from wherever you measured them. `realcheck.py` describes it. A pair with no real figures is flown and measured, and compared with nothing.

0.43.1, 28 city pairs in the United States (84 flights by the model pilot, all landed) beside 222 real jet arrivals of the same pairs that landed the same way (ADS-B, one day). A median for each pair, then the median over the pairs, with the middle half in brackets:

| Measure | Engine | Real | Engine minus real |
|---|---|---|---|
| Descent clearances | 6 (5 to 8) | not known from a track | |
| of which from approach | 4 (3 to 5) | | |
| Level-offs of a minute or more on the way down | 2 (1 to 3) | 1 (0 to 2) | +1 (0 to 2) |
| Seconds level on the way down | 418 (252 to 552) | 112 (30 to 234) | +219 (100 to 424) |
| Level-offs in the last 50 miles to fly | 1 (1 to 1) | 1 (0 to 1) | 0 (0 to 1) |
| Seconds level in the last 50 miles | 154 (112 to 380) | 66 (0 to 112) | +100 (36 to 312) |
| Cruise left, miles to fly | 116 (95 to 147) | 100 (91 to 177) | -2 (-19 to 14) |
| Ft above the airport, 60 miles to fly | 12,979 | 14,576 | -2,219 (-3,633 to 266) |
| 40 miles to fly | 9,689 | 10,217 | -809 (-2,785 to 595) |
| 30 miles to fly | 7,484 | 7,742 | -72 (-1,851 to 804) |
| 20 miles to fly | 5,000 | 5,686 | -573 (-1,811 to 118) |
| Final joined, miles out | 9.7 (8.7 to 13.0) | 10.2 (7.7 to 12.8) | +0.2 (-3.0 to 3.1) |
| Ft above the airport where final was joined | 2,355 | 2,562 | -475 (-862 to 75) |

What it shows. On these pairs, which all file an arrival into a large airport, the path is close to the real one: the cruise is left within a few miles of where real flights leave it, the heights from 40 miles in are within a few hundred feet, final is as long. The way down is not as smooth: the engine's flight is level for seven minutes where a real one is for two. About half of that is one long hold at the level the centre hands the flight to approach at, which this pilot reaches long before the hand-off because it starts down the moment a descent is given; the rest is a minute or two at a time at the steps below it. 32 of the 84 flights levelled off three times or more, 19 were level for ten minutes or more. That is the next thing to change, and this table is what the change is measured against.

0.44.0, the same pairs:

| Measure | 0.43.1 | With Miami Center's fix alone | 0.44.0 | Real |
|---|---|---|---|---|
| Descent clearances | 6 (5 to 8) | 6 (4 to 7) | 6 (5 to 7) | |
| of which from approach | 4 (3 to 5) | 4 (3 to 5) | 4 (3 to 5) | |
| Level-offs of a minute or more on the way down | 2 (1 to 3) | 2 (1 to 3) | 2 (1 to 3) | 1 (0 to 2) |
| Seconds level on the way down | 418 | 420 | 430 | 112 |
| Seconds level in the last 50 miles | 154 | 158 | 162 | 66 |
| Ft above the airport, 60 miles to fly, minus real | -2,219 | -2,841 | -2,841 | |
| 40 miles to fly | -809 | -1,173 | -511 | |
| 30 miles to fly | -72 | -72 | +296 | |
| 20 miles to fly | -573 | -251 | +41 | |
| Final joined, miles out | 9.7 | 9.6 | 9.6 | 10.2 |
| Ft above the airport where final was joined, minus real | -475 | -475 | -400 | |

Two changes are in it, and the middle column separates them. Miami Center's airspace below flight level 180 is no longer "Miami Radio" (see "Oceanic airspace" in how-it-works): the flights into and out of Florida, a third of these pairs, are now brought down by a radar centre as everywhere else in the United States, which is earlier than the real ones come down, and they are lower with 60 and 40 miles to fly than they were. The altitude that comes with a heading then puts the flights within a few hundred feet of the real ones from 40 miles in. Neither changes the time level: an aircraft that comes down more steeply than the line real arrivals follow, as this pilot does and most pilots do when cleared, reaches each level early and waits. Steps of different sizes (2,000 and 3,000 ft, drawn by the flight's seed) were measured for that: one descent fewer a flight, and 482 seconds level with 304 of them in the last 50 miles. They were not kept.

The same flights by the sweeps' pilot (`--descent 2500`): three level-offs a flight (2 to 4) and two in the last 50 miles (1 to 3), 506 seconds level. The difference between the two is the pilot, not the engine, which is why this command does not fly that one.

Run it before and after a change to the descent, the hand-off to approach, the vectors or the length of final, and put both in the pull request. It takes about four minutes for 28 pairs.

## Releasing

1. On the commit to release, with X-Plane installed and not running: `uv run python scripts/verify_release.py`. It checks that the kept flights are answered as by the last release (on a computer that has none, `--without-kept`), the engine at real airports (`verify-data`), and six sweeps of the battery, some 20,000 flights, against those of the last release, which it flies first if they are not there. It takes about half an hour on a fast computer, and twice that the first time. When nothing is worse it marks the commit on GitHub, and the release workflow asks for that mark: **without it nothing is built**. The release commit itself changes only the version, so the mark of the commit before it counts. A flight that is worse, or a kept one answered otherwise, and right: `--accept "the reason"`. In an emergency: `gh variable set SKIP_REAL_FLIGHTS --body true`, and delete it afterwards.
2. On a branch from `origin/main`: `npm run version:set -- X.Y.Z`, `uv lock`, and a commit `chore: release X.Y.Z` with the four files that changed (`package.json`, `package-lock.json`, `pyproject.toml`, `uv.lock`). `uv.lock` should differ in Pro ATC's own version only: an older uv also lowers `revision` at its top, which is put back by hand. Push to `main`, then push a tag `vX.Y.Z`.
3. The release workflow builds and self-tests the installers for Windows, macOS and Linux into a **draft** release.
4. **Wait until every build job has finished** and all files are attached (three installers, their permanent-name copies, three `.yml` files, the `.zip` and the `.blockmap`). Publishing earlier releases a version with no installer: this has happened once.
5. Write the notes. The app shows them to everybody who updates (`whatsNew.ts`), so they are short and plain: what changed, what was tested, what was not. They describe the product: no "you", and no story of anybody's flight. A change that can be seen comes with a picture from `docs/`, linked at the tag (`https://raw.githubusercontent.com/gustavorubim/proatc/vX.Y.Z/docs/….png`), with the callsign N123AB and no SimBrief ID in it.
6. Publish. `published.yml` then does what a person would: it checks that all eleven files are there and are the ones the update lists name, downloads the installer for each system by the link in the README, installs it on a clean computer and starts it. If one fails it opens an issue with the label `release`.

A build cancelled because GitHub had no macOS runner only needs "Re-run failed jobs" (`gh run rerun <run> --failed`), also after the release is published: its files are added to it.

With `SKIP_MACOS_CHECKS` set, the macOS installer is still attempted. If it gets no runner, the release has seven files and no macOS ones: say so in its notes, and when the runners are back use "Re-run failed jobs" on the release run, which builds the macOS installer and attaches it to the same release. Until then the macOS link in the README does not work and a Mac does not see the update.

## Rules for this repository

- It is public. No keys, no personal identifiers, no private notes, no planning documents. Use placeholders in tests.
- Stage files by name. Other work may be going on in the same checkout.
- Work on a branch, open a pull request with a Conventional Commit title, merge when CI passes.
- The language model interprets speech; it never decides what a controller says. Anything operational goes through the rules engine.
