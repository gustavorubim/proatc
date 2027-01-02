# Development

The engine is Python (`src/proatc`, managed with [uv](https://docs.astral.sh/uv/)); the window is Electron, React and TypeScript (`src/main`, `src/renderer`). They talk over a local WebSocket protected by a per-launch token.

You need Git, uv and Node 22 or newer; on Linux also `libportaudio2`. Python 3.12 comes with uv.

## Desktop app

An Electron window on top of the engine. It starts the engine itself and shows the tuned station, your flight, the airport's ATIS summary and frequencies, the conversation, and the calls you can make right now as buttons. You can speak (hold the push-to-talk key or the on-screen button), click a suggested call, or type one.

```bash
npm ci
```

```bash
uv sync
```

```bash
npm run dev
```

That needs the speech models (see "Setup") and a sound card. To see the page with a flight on it without them, and without X-Plane or a key:

```bash
npm run build
```

```bash
uv run python -m tests.try_app --plan
```

`npm run check` runs format, lint, type-check and tests for the app; `npm run build` builds it. The app talks to the engine over a local WebSocket protected by a per-launch token (`src/proatc/server.py`, `src/shared/protocol.ts`).

## Installer and releases

```bash
npm run dist
```

builds `dist/ProATC-<version>-windows-x64-setup.exe`. The installer is small because it does not contain Python or the speech libraries. It carries the engine's prebuilt Python wheel, its lock file and a copy of `uv` (downloaded by `scripts/fetch-uv.mjs` and checked against a pinned checksum). On first launch the app uses that `uv` to install the locked dependencies and the bundled wheel without building Pro ATC itself or downloading its build backend, then downloads the speech models. That first launch needs an internet connection and several gigabytes of disk; later launches start in seconds. Everything the installed app stores (environment, models, airport index, your key) is under `%APPDATA%\Pro ATC`.

`npm run dist` and `npm run pack:dir` build for the system they run on (Windows, macOS on Apple Silicon, Linux x64); CI and the release workflow run them on all three. `npm run pack:dir` builds the unpacked app and `npm run smoke` runs its self-test: environment built from the lock file, engine started, every dependency loaded, window connected. CI runs both on all three systems for every change.

To release: `npm run version:set -- 0.6.0`, `uv lock`, commit, then push a tag `v0.6.0`. The release workflow runs the checks, builds the installer, self-tests the packaged app and attaches the installers to a draft GitHub release to review and publish ([testing.md](testing.md#releasing) has every step). Running the workflow by hand from the Actions tab is a rehearsal: nothing is published and the installer is kept as an artifact for three days.

The installer is not code-signed, so Windows SmartScreen warns the first time it runs.

Updates: the installed app checks GitHub releases when it starts and every six hours, downloads a newer version in the background, and shows "Restart to update" in the header when it is ready; clicking the version number checks on demand (`src/main/updates.ts`). The release workflow uploads `latest.yml` and the installer's blockmap for this.

Brand assets: `uvx --with pillow python scripts/make-icons.py` redraws the app icon (`build/`) and the in-app logo.

The radio sites of the United States' centres: `python scripts/centre-sites.py AFF.zip` rewrites `src/proatc/centresites.py` from the FAA's 28 Day NASR Subscription.

## Verifying a change

See [testing.md](testing.md): unit tests, golden flights, fuzz and stress tests, the real-data sweep, log replay and the benchmarks.

## Setup

```bash
uv sync
```

Speech-to-text runs on an NVIDIA graphics card when one is present (about 0.3 s per transmission on an RTX 4070, using roughly 1 GB of video memory) and falls back to the CPU otherwise, which measured 2-6 s while the sim was running. Set `stt.device = "cpu"` in `config.toml` to keep the video memory for the sim.

```bash
uv run proatc setup-models
```

Then copy `.env.example` to `.env` and paste your OpenRouter key. Without a key the calls to click, standard calls and exact readbacks work, and other spoken and typed calls are not understood. With X-Plane closed and no key, the app reads your words back, which is enough to test the audio chain.

## Commands

| Command | What it does |
|---|---|
| `uv run proatc check` | Connects to the running sim and prints aircraft state (read-only) |
| `uv run proatc devices` | Lists microphones and speakers |
| `uv run proatc say "text"` | Speaks a sentence through the radio effect |
| `uv run proatc airport EGGW` | Shows an airport's runways and frequencies from the sim's data |
| `uv run proatc airac` | Shows which AIRAC cycle the sim's navigation data is from and whether it is in force |
| `uv run proatc atis EGGW --say` | Prints and speaks the ATIS (live sim weather, or sample weather if the sim is off) |
| `uv run proatc keytest` | Shows key names, to choose a push-to-talk key |
| `uv run proatc run` | Starts the push-to-talk loop (default key: right Ctrl) |
| `uv run proatc health` | What went wrong on the radio in a flight's journal (default: the newest); `review` tells it as a person would |
| `uv run proatc replay <file>` | Runs a saved flight through the engine again and shows what differs |
| `uv run proatc journals check` | Replays the flights kept as regression tests |
| `uv run proatc report` | Writes the problem report a tester attaches to an issue |
| `uv run proatc sound-check` | Plays each sound in turn and asks whether it was heard |
| `uv run proatc traffic` | Saves a few minutes of real-world traffic, or shows a saved feed |
| `uv run proatc serve` | The engine for the desktop app, which starts it itself |
| `uv run proatc verify-data`, `verify-flights`, `verify-battery` | The sweeps over X-Plane's data ([testing.md](testing.md)) |
| `uv run proatc bench-speech`, `bench-intents`, `bench-off-script`, `bench-real` | The benchmarks ([testing.md](testing.md#benchmarks)) |
| `uv run pytest -q -n auto` | The engine's tests, one worker for each core |

Most settings are changed in the app's settings screen and remembered in `settings.json` (written whole or not at all, with a copy beside it, `settings.copy.json`, for a file that is damaged). `config.toml` (copy `config.example.toml`) sets defaults and the few things the app does not offer, such as the speech-to-text model.

## Switches for development

Set in the environment, for one run.

| Variable | What it does |
|---|---|
| `PROATC_HOME` | The engine's data folder: settings, models, journals. To run the source on an installed app's data, or a test on a folder of its own |
| `PROATC_USER_DATA` | The same for the window |
| `PROATC_WEB_DIR` | The folder of the built page, which the engine gives to paired devices |
| `PROATC_REAL_TRAFFIC`, `PROATC_REAL_TRAFFIC_FILE` | Real-world traffic on, and a saved feed in place of the live one |
| `PROATC_UPDATE_GOLDEN` | Writes the golden flights again |
| `PROATC_STRESS` | More flights in the stress tests |
| `PROATC_TEST_HOURS_ON` | The tests at another time of day, in hours from now |
| `PROATC_TEST_LUCK` | Another hand of everything the tests draw at random: any number from 1. What the nightly hunt found is found again with the number it gives |
| `PROATC_PYTHON` | The Python that `npm run look` plays its scenes with, in place of `uv run python` |
| `PROATC_SMOKE_BARE` | `npm run smoke` as on a computer with no developer's tools on its path |
| `PROATC_SHOT`, `PROATC_SHOT_DELAY_MS`, `PROATC_SHOT_CLICK` | Saves a picture of the window to a file after a delay, with a button pressed first, and quits |
| `PROATC_SELFTEST`, `PROATC_SELFTEST_TIMEOUT_MS` | The packaged app checks itself and quits (`npm run smoke`) |
| `PROATC_NO_GPU_LIBS` | Leaves the NVIDIA libraries out of the first-time setup |

`PROATC_TOKEN` and `PROATC_PARENT` are how the window starts the engine, not for use by hand.

## Layout

- `src/proatc/xpbridge.py`: X-Plane Web API client (REST lookup, WebSocket stream, and the COM frequency write)
- `src/proatc/voice_loop.py`: push-to-talk, transcription, controller reply, speech
- `src/proatc/navdata.py`: `apt.dat` parser and airport/frequency index
- `src/proatc/weather.py`, `atis.py`, `phraseology.py`: surface weather, ATIS text, radio pronunciation
- `src/proatc/engine.py`, `ifr.py`, `vectors.py`: the rules engine, the instrument-flight logic and radar vectors
- `src/proatc/arrivalplan.py`: the way in as one thing, legs with their kind, ends and miles: the path approach intends from where the aircraft is to the runway (kept on the arrival and written to the journal), the path the centre counts the miles of, and every leg the aircraft may still be taken along, for the minimum sector altitude. The rules in `ifr.py` read these and decide; the pattern's own legs are `vectors.pattern_miles`
- `src/proatc/procedures.py`, `centers.py`, `flightplan.py`, `taxi.py`: SIDs/STARs/approaches, en-route centres, the filed plan, taxi routes
- `src/proatc/airac.py`: the AIRAC cycle of the sim's navigation data, the one in force by the calendar, and the warning for a plan made on another
- `src/proatc/radio.py`: station on the tuned frequency, controller briefing, ATIS broadcast thread
- `src/proatc/hotkeys.py`: radio calls on keys and joystick buttons; `joystick.py`: the buttons, also for push-to-talk
- `src/proatc/stt.py`, `tts.py`, `radio_fx.py`, `audio_io.py`, `ptt.py`: audio chain
- `src/proatc/llm.py`: OpenRouter or local-model client and the free-form controller prompt
- `src/proatc/heard.py`: what a call says by its words alone: standard calls, readbacks, every value in it
- `src/proatc/smallmodel.py`: reading a call with a small model on this computer
- `src/proatc/builtin.py`: the built-in models: their download, and the server that runs them
- `src/proatc/vfr.py`, `airspace.py`: visual flying, and control zones and restricted areas from the sim's airspace file
- `src/proatc/radiopower.py`: which of the aircraft's radios are off or without power
- `src/proatc/voices.py`, `chatter.py`, `debrief.py`: a voice per controller, other aircraft on the frequency, the post-flight review
- `src/proatc/traffic.py`, `realtraffic.py`, `fitting.py`: the sim's other aircraft, the real ones around from adsb.lol (off by default), and how a controller fits the flight in among aircraft that never give way
- `src/proatc/mapdata.py`, `terrain.py`, `sevenzip.py`: what the traffic map draws under the aircraft, all from X-Plane's own files: water, borders and airspace; the ground as shaded pictures made from the heights in the scenery tiles; and the reader for the 7z archive each tile is. The city names are in `src/renderer/src/places.ts`, made from Natural Earth's populated places (public domain)
- `src/proatc/planfile.py`: flight plans from X-Plane's `.fms` files, and the list of them (`PlanFileForm.tsx`)
- `src/proatc/briefing.py`: what a SimBrief plan holds for the pilot to read (`PlanDialog.tsx`); the controllers never use it
- `src/proatc/faacharts.py`: the FAA's charts for the flight: its index, the choice of charts, the downloads (`PlanCharts.tsx`, and `pdf.ts`, which draws them); the controllers never use them
- `src/proatc/routemap.py`: the flight plan as the traffic map draws it, and where the aircraft is on it
- `src/proatc/realrunways.py`, `partyline.py`: what the real aircraft say without speaking: the runways an airport is using, read from the ones landing and leaving; and the calls heard on the tuned frequency, made to the real aircraft as each is seen to act
- `src/proatc/health.py`, `flightreview.py`: what went wrong in a flight, found in its journal; and the anonymous copy of a flight to share
- `src/main/updates.ts`, `whatsNew.ts`: new versions, and the release notes shown once after an upgrade, read from GitHub (`WhatsNewDialog.tsx`, `ReleaseText.tsx`). The version whose notes were last closed is kept in `version.json`
- `src/proatc/server.py`: the app's WebSocket, and the page and pairing for a phone or tablet
- `src/shared/protocol.ts`: every message between the window and the engine. The engine's tests hold both sides to `tests/protocol.json`, made from it by `node scripts/protocol-schema.mjs`

More of what the controllers do:

- `src/proatc/answers.py`, `questions.py`: what every controller answers, and what a controller asked and how the pilot can answer
- `src/proatc/replychecks.py`, `unheard.py`: what must hold for everything a controller says; an instruction decided that nobody has heard yet
- `src/proatc/restrictions.py`, `speeds.py`, `holding.py`, `reroute.py`: levels along the STAR, speeds on the way in, holds, changes of route
- `src/proatc/emergency.py`, `circuits.py`, `notower.py`: emergencies, circuits with a tower, instrument flying where nobody controls the airport
- `src/proatc/airways.py`, `navfix.py`, `countries.py`, `centresites.py`: airways waypoint by waypoint, waypoints and minimum safe altitudes, which airports are in the United States, where its centres' radios are
- `src/proatc/metar.py`, `datis.py`, `atistext.py`: real weather, the runways in the real digital ATIS, and that ATIS written out to read
- `src/proatc/stands.py`, `chart.py`: where an aircraft parks, and the airport map
- `src/proatc/callsigns.py`, `airframes.py`: a callsign as it is typed, and the one kept for each aircraft
- `src/proatc/datalink.py`, `aircraftlink.py`, `certificate.py`: controllers by text, and how an aircraft is led to them
- `src/proatc/simatis.py`, `simstate.py`: X-Plane's own ATIS kept silent; the names and kinds of the values read from the sim

How a call is understood: `src/proatc/intents.py` (the language model), `resolver.py` (a second reading), `phrasing.py` (the pilot's own words made into the call).

How the engine runs: `src/proatc/cli.py`, `config.py`, `events.py`, `startup.py`, `leaving.py`, `clock.py` (time as the radio's threads see it), `cache.py` (X-Plane's large files read once), `outside.py` (whatever comes from outside the app), `soundcheck.py`, `system_check.py`.

Flights, recorded and simulated: `src/proatc/flightlog.py`, `journals.py`, `replay.py`, `report.py`; and for the sweeps `verify.py`, `flights.py`, `alone.py`, `mistakes.py`, `unusual.py`, `battery.py`, `flown.py` (what a flight looked like on its way down), `realcheck.py` and `bench.py`.

The window, in `src/renderer/src`: `App.tsx` lays it out, `BarWindow.tsx` the radio bar; `useEngine.ts` is the connection and `store.ts` what is shown, a pure function of the messages received. What a component says is worked out beside it, in a file of its own that can be tested (`status.ts`, `bar.ts`, `planFiles.ts`). In `src/main`: `index.ts` starts everything, `engine.ts` the Python engine, `views.ts` and `placement.ts` the two windows; `links.ts` and `reveal.ts` say what the page may open.

The tests' stand-ins, in `tests/`: `try_app.py` (the app in a browser), `whole_app.py` (the server and session), `xplane.py` (X-Plane's Web API), `sim.py` (the radio's threads, with time that is made), `scenes.py` (each way the app is used, for `npm run look`), `luck.py` (what is drawn at random), `anyworld.py` and `anypilot.py` (a made-up world, and a pilot who asks anything), `charted.py` and `charted_pilot.py` (arrivals), `deadends.py` (every call in every state), `invariants.py` (what every reply must keep), `hostile.py` and `storm.py` (bad input, and a great deal of it).


In flight the app reads from the sim and changes two things only. One is the switch of X-Plane's own ATIS (below). The other is a radio, when you ask it to: clicking a frequency in the app, or the "Tune" button that appears after a hand-off, sets that frequency on the COM radio you transmit on. Set `allow_tuning = false` under `[sim]` in `config.toml` to switch that off. Some add-on aircraft manage their own radios; if the aircraft does not take the frequency the app says so.

Outside the sim's state, "Controllers by text" changes files when it is asked to, and puts them back: a script in X-Plane's `PythonPlugins` folder for the Zibo 737, and on Windows a line in the hosts file and a certificate for the ToLiss (`aircraftlink.py`, [cpdlc.md](cpdlc.md)).

X-Plane's own ATIS is off while the app runs (`src/proatc/simatis.py`, `sim/atc/atis_enabled`), so that it is not heard over Pro ATC's on the same frequency. It is switched back on when the app closes. If the app crashed, it is switched back on the next time Pro ATC closes, or when X-Plane is restarted. An ATIS that was off already is left off. "Silence X-Plane's own ATIS" in Settings, or `quiet_atis = false` under `[sim]`, leaves it alone.

A flight that starts on the runway (as X-Plane places them by default) gets its clearance from tower; from a stand, tower and ground send you to delivery. Lined up on a runway it leaves from that runway, is not offered a push back or a taxi, and delivery and ground send it to the tower ("contact Tower when ready for departure").
