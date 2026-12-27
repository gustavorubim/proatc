"""Events the engine emits. The terminal prints them; the desktop app receives them as JSON.

Every event is a dict with a "type":
  info       {text}                             a note for the user (nobody answers, mic silent, ...)
  status     {text}                             start-up progress
  tx         {on}                               the pilot is transmitting
  calling    {labels}                           the clicked calls not yet answered: their buttons wait
  pilot      {text, source}                     what the pilot said; source is voice, typed or clicked
  understood {intent}                           how the transmission was interpreted
  atc        {station, text, unprompted}        a controller transmission
  silent     {}                                 correct readback, the controller says nothing
  timings    {listen, think, voice, total, source}  seconds, from the key let go to the first word
  atis       {airport, mhz, text}               a new ATIS recording started
  error      {text}
  coach      {text}                             the instructor: an explanation, or what to say next
  phrase     {said, text, intent, note}         what the pilot typed in their own words, as the proper call
  capture    {active}                           waiting for the key or button to use for push-to-talk
  log_saved  {path}                             the flight log was written to this file
  chatter    {station, callsign, said, answered} another aircraft heard on the frequency (sound only)
  debrief    {score, verdict, findings, ...}    the review of the flight's radio work (see debrief.py)
  sound_check {state, step, total, title, text, question, verdict, steps}
                                                the sound check (soundcheck.py): state is "running", "question"
                                                (answer with yes or no), "done" (with the verdict) or "refused"
  report_saved {path, issue}                    the problem report was written to this zip
  xplane_folder {wanted}                        the start waits for the X-Plane folder, or has it
  briefing   {id, times, fuel, points, ...}     the flight plan's briefing (briefing.py); to the window that asked
  charts     {id, cycle, airports, ...}         the FAA's charts for the flight (faacharts.py), or {error}; to that window
  chart_page {file, pdf}                        one of them, as a PDF file in base64, or {file, error}; to that window
  key_checked {saved, works, text}              what became of the key entered; to the window that sent it
"""

from __future__ import annotations

import traceback
from collections.abc import Callable
from pathlib import Path

Emit = Callable[[dict], None]


def failure(error: BaseException) -> str:
    """An error as a person can report it: its kind, its message and the line of Pro ATC's code it came from.
    'TypeError: bad operand type for abs(): 'NoneType' (ifr.py:2064)'."""
    whole = list(traceback.extract_tb(error.__traceback__))
    frames = [frame for frame in whole if Path(frame.filename).parent.name == "proatc"] or whole  # the package's own
    at = f" ({Path(frames[-1].filename).name}:{frames[-1].lineno})" if frames else ""
    return f"{type(error).__name__}: {error}{at}"


def console(event: dict) -> None:
    kind = event.get("type")
    if kind in ("info", "error"):
        print(f"  ({event['text']})")
    elif kind == "status":
        print(event["text"])
    elif kind == "tx" and event["on"]:
        print("  [transmitting...]", end="\r", flush=True)
    elif kind == "pilot":
        print(f"PILOT: {event['text']}")
    elif kind == "understood":
        print(f"       (understood: {event['intent']})")
    elif kind == "atc":
        print(f"{event['station']}: {event['text']}")
    elif kind == "silent":
        print(f"       ({event.get('text') or 'readback correct, no reply needed'})")
    elif kind == "timings":
        print(
            f"       [listen {event['listen']:.2f}s | think {event['think']:.2f}s | "
            f"voice {event['voice']:.2f}s | total {event['total']:.2f}s]"
        )
    elif kind == "coach":
        print(f"INSTRUCTOR: {event['text']}")
    elif kind == "phrase":
        print(f"INSTRUCTOR: say “{event['text']}”" if event["text"] else f"INSTRUCTOR: {event['note']}")
    elif kind == "chatter":
        print(f"       ~ {event['said']} / {event['answered']}")
    elif kind == "debrief":
        from .debrief import as_text

        print(as_text(event))
    elif kind == "sound_check" and event.get("state") in ("refused", "done"):
        print(f"  ({event.get('verdict') or event.get('text')})")
    elif kind == "report_saved":
        print(f"  (problem report saved to {event['path']}: attach it to an issue at {event['issue']})")
    elif kind == "log_saved":
        print(f"  (flight log saved to {event['path']})")
    elif kind == "atis":
        print(f"ATIS  ({event['airport']} {event['mhz']}): {event['text']}")
