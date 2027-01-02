# For agents working on Pro ATC

Pro ATC is a free voice ATC for X-Plane 12: a Python engine that decides what every controller says, and an Electron window. This page is where to start, whichever agent or person you are. [docs/testing.md](docs/testing.md) says how every kind of change is verified, and what "verified" does not cover: read it before changing anything.

## First steps

You need Git, [uv](https://docs.astral.sh/uv/) and Node 22 or newer (on Linux also `libportaudio2`, and `xvfb` without a screen). Python comes with uv. X-Plane, a microphone and an OpenRouter key are not needed to build, test or try a change.

```bash
git clone https://github.com/gustavorubim/proatc.git && cd proatc
npm ci
uv sync
uv run pytest -q -n auto
npm run check
```

Then see it work, with no X-Plane, no key and no sound:

```bash
npm run build
uv run python -m tests.try_app --plan
```

It prints an address and a code: the real page, on the real engine, with an aircraft parked at a made-up airport, where the buttons are answered. `--flying` is the same in the cruise. Open it after every change to the window or the engine's messages.

Start from what is there now: `git fetch`, then a branch from `origin/main`. `gh release list`, `gh issue list` and `gh pr list` say where things stand.

## The rules

- **The architecture rule:** the language model turns speech into an intent (`intents.py`). The rules engine (`engine.py`, `ifr.py`, `vfr.py`) decides every reply from X-Plane's own data. Do not let the model issue a clearance.
- **The repository is public:** no keys, no personal identifiers, no flight journals, no planning notes, no files from Navigraph. Examples use the callsign N123AB or C-GABC. Stage files by name, never `git add -A`.
- **The owner decides** what is merged, released, closed or posted in public, and what changes in the repository's settings. Ask, unless it was asked for.
- **Nothing in the test suite flies the sim.** Say in the pull request what was and was not tried in a real flight.
- **Do not read or print** `.env` (the OpenRouter key) or the SimBrief ID in `settings.json`. `bench-intents` and `bench-off-script` spend the owner's money: ask first.
- **A running X-Plane belongs to its pilot:** the sim's folder is read, not written to, and no sweep or benchmark runs while somebody flies.

## Making a change

- **Before a pull request:** `uvx ruff@0.17.5 format --check . && uvx ruff@0.17.5 check . && uvx mypy@1.18.2`, `uv run pytest -q -n auto`, `npm run check`, and for the window `npm run build && npm run look`. Packaging changes also need `npm run pack:dir && npm run smoke`. The title is a Conventional Commit (`feat:`, `fix:`, `docs:`…), and it is squash-merged when "CI passed" is green.
- **Try every way the app is used, not only the part changed.** Most faults that reached users were in a combination nobody had tried: a plan from SimBrief, from a file, typed in, or none; the app's window, the radio bar, a paired phone; the copilot on and off; before the first call and after it. Then look for the same fault elsewhere.
- **A change to what a controller says** will fail a golden flight (`tests/golden/`). Read the diff, regenerate with `PROATC_UPDATE_GOLDEN=1`, read the new transcript, commit it.
- **Whole flights are the test that matters.** `tests/test_world.py` flies flights across a made-up world on every change, and `tests/test_world_full.py` flies them gate to gate, from stand to stand. With X-Plane installed, `uv run proatc verify-flights --flights 300` flies real ones from the climb to the destination's controller, and `uv run proatc verify-flights --full --flights 300` from the clearance to the stand. For a change to the engine run 1,000 of each on `main` and on the branch **before** opening the pull request, and compare: sweeps have found faults that every test had passed.
- **A release** needs `uv run python scripts/verify_release.py` first, on a computer with X-Plane: the release workflow asks for its mark. An open issue with the label `hunt` or `release` comes first ([docs/testing.md](docs/testing.md), "The nightly hunt").
- **With X-Plane installed,** `uv run proatc verify-data` runs the engine over hundreds of real airports.
- **A fault that got through** gets a regression test, and then the question which guardrail should have found its kind (docs/testing.md, "Guardrails"): a type, a lint rule, a code rule, a rule for every reply. Do not silence a guardrail without a reason on the line.
- **The guides are part of the change.** `tests/test_docs.py` fails when a module, a command or a link in them is missing or gone.

## A fault reported from a flight

- **Every run of the app writes a journal** to `logs/journal/` in its data folder (Windows: `%APPDATA%\Pro ATC\engine`): events, plus a trace of position and station every twenty seconds. Read it before guessing at a reported fault.
- **Run `uv run proatc health` on the journal first.** It lists silent frequencies, dead-end replies, lost hand-offs and stations that changed mid-conversation, with times, before you read a line.
- **`uv run proatc replay <file>`** shows the answers the engine gives now, for a journal or a saved log.
- **Kept flights:** `uv run proatc journals keep` turns the newest journal into a regression test (private, in `logs/regression/`, never in the repo); `uv run proatc journals check` replays them all and shows every answer that changed since a person accepted it. Run it before a release; `journals accept` is the owner's.
- **"The wrong runway"** is measured against what the real airport is using: compare its real digital ATIS with the journal, not the wind or the flight plan.
- **Silence** may be the sim: nothing is said by itself while X-Plane is paused (`paused` in the traces), and calls look late or bunched when the sim is sped up.

## Several agents at once

- Each in its own branch and its own worktree (`git worktree add`). The stash is shared between worktrees: commit instead.
- Nearly everything meets in `ifr.py`, `engine.py`, `server.py`, `protocol.ts` and `styles.css`: agree who has them, and merge `main` often.
- Only a release changes the version and `uv.lock`'s own entry. One agent makes releases, one at a time.
- One full test run at a time on a computer: it takes every core. Two runs need a `--basetemp` of their own each.

## Settled

Decided by the owner. Do not build these, or propose them again, unless asked:

- No online network (VATSIM and the like), no accounts and no server of the app's own. It stays free; the user brings the key, or uses a model on the computer.
- X-Plane 12 only, English only, no window inside the sim for VR.
- Charts for the United States only: no other source is as free to use as the FAA's.
- Nothing is added to the sim. Real traffic is for the map and the radio.
- What other aircraft are heard to say is made from what they are seen to do. No recorded ATC audio.
- SimBrief is the standard source of a plan; a file or typing is the alternative. Numbers are written in words unless chosen otherwise.
- The built-in model is optional and runs on llama.cpp.
- Controllers are calibrated by measuring real flights, not by training a model. The height of arrivals is left as it is for now ("Known and left", docs/testing.md).
- `ifr.py` is large: change it in parts, with the sweeps, not in one rewrite.

Where things are: [docs/development.md](docs/development.md). What the controllers do: [docs/how-it-works.md](docs/how-it-works.md). Making a release: [docs/testing.md](docs/testing.md#releasing).
