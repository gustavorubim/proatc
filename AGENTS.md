# For agents working on Pro ATC

Read [docs/testing.md](docs/testing.md) before changing anything. It says how every kind of change is verified, and what "verified" does not cover.

The essentials:

- **Before a pull request:** `uvx ruff@0.17.5 format --check . && uvx ruff@0.17.5 check . && uvx mypy@1.18.2`, `uv run pytest -q`, `npm run check`. Packaging changes also need `npm run pack:dir && npm run smoke`.
- **A change to what a controller says** will fail a golden flight (`tests/golden/`). Read the diff, regenerate with `PROATC_UPDATE_GOLDEN=1`, read the new transcript, commit it.
- **A fault that got through** gets a regression test, and then the question which guardrail should have found its kind (docs/testing.md, "Guardrails"): a type, a lint rule, a code rule, a rule for every reply. Do not silence a guardrail without a reason on the line.
- **A bug from a real flight** comes with a saved log: `uv run proatc replay <log>.json` shows the answers the engine gives now.
- **Every run of the app writes a journal** to `logs/journal/` in its data folder (Windows: `%APPDATA%\Pro ATC\engine`): events, plus a trace of position and station every twenty seconds. Read it before guessing at a reported fault; `proatc replay` takes it too.
- **A reported flight: run `uv run proatc health` on its journal first.** It lists silent frequencies, dead-end replies, lost hand-offs and stations that changed mid-conversation, with times, before you read a line.
- **Whole flights are the test that matters.** `tests/test_world.py` flies flights across a made-up world on every change, and `tests/test_world_full.py` flies them gate to gate, from stand to stand. With X-Plane installed, `uv run proatc verify-flights --flights 300` flies real ones from the climb to the destination's controller, and `uv run proatc verify-flights --full --flights 300` from the clearance to the stand; run 1,000 of each before a release. Faults found in flight have been in how the station is found from the tuned frequency, in vectors that never reach final, and on the ground, which unit tests that pass the station and the position in cannot see.
- **With X-Plane installed,** `uv run proatc verify-data` runs the engine over hundreds of real airports.
- **Nothing in the test suite flies the sim.** Say in the pull request what was and was not tried in a real flight.
- **Kept flights:** `uv run proatc journals keep` turns the newest journal into a regression test (private, in `logs/regression/`, never in the repo); `uv run proatc journals check` replays them all and shows every answer that changed since a person accepted it. Run it before a release; `journals accept` once the changes are read.
- **Releases:** publish the draft only after every build job has finished and its files are attached.
- **The repository is public:** no keys, no personal identifiers, no planning notes. Stage files by name.
- **The architecture rule:** the language model turns speech into an intent (`intents.py`). The rules engine (`engine.py`, `ifr.py`, `vfr.py`) decides every reply from X-Plane's own data. Do not let the model issue a clearance.

Where things are: [docs/development.md](docs/development.md). What the controllers do: [docs/how-it-works.md](docs/how-it-works.md).
