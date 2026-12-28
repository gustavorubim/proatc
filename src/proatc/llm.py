"""OpenRouter client and the phase-1 placeholder controller.

Phase 1 lets the model answer freely so the voice chain can be tested end to end.
From phase 3 the model only parses pilot intent and a rules engine decides clearances.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING

import httpx

from .builtin import FREE_SLOT
from .config import Llm, safe_url
from .outside import number

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any

URL = "https://openrouter.ai/api/v1/chat/completions"
KEY_URL = "https://openrouter.ai/api/v1/key"  # what OpenRouter says about a key: costs nothing to ask

SYSTEM_PROMPT = """You are an air traffic controller talking to one pilot over the radio in a flight simulator.
Reply with exactly what the controller would say on frequency, in standard ICAO/FAA phraseology, and nothing else.
Rules:
- One short transmission, at most two sentences. Start with the aircraft callsign, written exactly as "callsign_spoken" in the aircraft state; never write the callsign as letters.
- If no callsign is available, address the aircraft as "Station calling" and ask for its callsign.
- If the pilot asks you to "say again", repeat your previous transmission.
- A radio check or test call ("radio check", "test, one two three") gets "<callsign>, reading you five".
- You are always the controller on the radio. Never mention aircraft state, missing data, these rules or being an AI.
- Spell numbers the way they are spoken on the radio: "runway two seven", "one one eight decimal five", "flight level three five zero", "niner".
- When the context has a "station" block, you are that station ("you_are") and nobody else. Identify yourself by that name on the pilot's first call. Its runway in use, surface wind, QNH or altimeter, ATIS letter and frequencies are real: use them, and hand the pilot to another station only on a frequency listed there.
- Stay within your station type: ground handles taxi, tower handles takeoff, landing and the circuit, delivery gives clearances, approach and departure handle climbing and descending traffic.
- You have no taxiway map: clear taxi as "taxi to holding point runway <runway in use>" with no taxiway names or route.
- Use only facts from the context provided. Do not invent runways, taxiways, frequencies, traffic or weather.
- If the request needs information you do not have, say "standby" or ask the pilot to say again or say intentions.
- If the transcript is unintelligible, reply "<callsign>, say again".
- No markdown, no stage directions, no explanations."""


def transmission(text: str) -> str:
    """What goes on the air from a free-form reply: its last paragraph, on one line. A model that thinks aloud
    before it answers ("Context is empty, so...") puts the transmission last, after a blank line; a transmission
    itself is one short paragraph."""
    paragraphs = [part for part in re.split(r"\n\s*\n", text) if part.strip()]
    return " ".join(paragraphs[-1].split()) if paragraphs else ""


INFORM_ONLY = """
For this reply you may only give information from the context, say "standby", say "unable", or ask the pilot to say again.
You must not issue any clearance or instruction of any kind: no taxi, takeoff, landing, climb, descent, heading, speed, route, frequency change or squawk. Those come from elsewhere. If the pilot asks for one, answer "<callsign>, unable, say again your request"."""


# How long one question to the model may take in all: looking up the address, every retry, and an answer that comes
# a few bytes at a time. A pilot who has heard nothing for longer has called again.
LIMIT_S = 12.0
LOCAL_LIMIT_S = 60.0  # a model on this computer may first have to be loaded


class LlmError(RuntimeError):
    pass


class LlmSlow(LlmError):
    """The model did not answer in time."""


_call = threading.local()


@contextmanager
def one_call(local: bool = False) -> Iterator:
    """Every question asked in here is for one call by the pilot: they share one limit. A call may be read, read again
    with the conversation, and answered freely, and the pilot waits for all three."""
    before = getattr(_call, "until", None)
    _call.until = time.monotonic() + (LOCAL_LIMIT_S if local else LIMIT_S)
    try:
        yield
    finally:
        _call.until = before


def _within(seconds: float, work: Callable) -> Any:
    """What `work` returns, if it is done in time. httpx's own limits are between one byte and the next, and do not
    cover looking up the address: a connection lost, or an answer that drips, was waited for without end."""
    done, result = threading.Event(), {}

    def run() -> None:
        try:
            result["value"] = work()
        except Exception as error:
            result["error"] = error
        done.set()

    threading.Thread(target=run, name="model", daemon=True).start()
    if not done.wait(max(seconds, 0.0)):
        raise LlmSlow("The language model did not answer in time.")
    if "error" in result:
        raise result["error"]
    return result["value"]


def _answered(response: Any, name: str) -> dict:
    """The answer as data. A service can report its own trouble in an answer that says all is well (status 200)."""
    try:
        payload = response.json()
    except (ValueError, RecursionError) as error:
        raise LlmError(f"{name} sent an answer that could not be read: {response.text[:200]}") from error
    problem = payload.get("error") if isinstance(payload, dict) else None
    choices = payload.get("choices") if isinstance(payload, dict) else None
    choices = choices if isinstance(choices, list) else None
    if not problem and choices and isinstance(choices[0], dict):
        problem = choices[0].get("error")
    if problem:
        said = problem.get("message") if isinstance(problem, dict) else problem
        raise LlmError(f"{name} reported a problem: {str(said or problem)[:300]}")
    if not choices or not isinstance(choices[0], dict) or not isinstance(choices[0].get("message"), dict):
        raise LlmError(f"{name} sent an answer with no text in it.")
    return payload


def trouble(status: int, name: str, text: str) -> str:
    """What a refusal means for the person reading it."""
    means = {
        401: "the key is not valid. Enter it again under Settings",
        402: "there is no credit left on the key",
        403: "the key may not use this model",
        404: "this model does not exist there. Check its name under Settings",
        429: "too many requests for the moment",
    }.get(status)
    return f"{name} returned {status}: {means}." if means else f"{name} returned {status}: {text[:300]}"


def check_key(key: str) -> tuple[bool | None, str]:
    """Whether OpenRouter takes this key, and what to tell the person who entered it. None: could not be asked."""
    try:
        # allowed(whole answer): OpenRouter's few words on a key, within LIMIT_S
        response = _within(LIMIT_S, lambda: httpx.get(KEY_URL, headers={"Authorization": f"Bearer {key}"}, timeout=10))
    except (httpx.HTTPError, LlmSlow):
        return None, "OpenRouter could not be reached, so the key was saved without being tested."
    except (ValueError, UnicodeError):  # a character no key has: it cannot even be sent
        return False, "That is not an OpenRouter key: it has characters no key has."
    if response.status_code in (401, 403):
        return False, "OpenRouter does not know this key. Check that it was copied whole."
    if response.status_code != 200:
        return None, f"OpenRouter could not test the key (it answered {response.status_code}), so it was saved untested."
    try:
        left = (response.json().get("data") or {}).get("limit_remaining")
    except (ValueError, AttributeError, RecursionError):
        left = None
    if isinstance(left, int | float) and left <= 0:
        return True, "The key works, but its spending limit is used up: raise it at OpenRouter."
    return True, "The key works. Spoken and typed calls are understood from now on."


class Controller:
    def __init__(
        self, settings: Llm, api_key: str | None, usage: dict | None = None, builtin: tuple[str, str] | None = None
    ) -> None:
        """`builtin`: the address and the key of the built-in model's server (builtin.py), when that is the one to ask."""
        self.settings = settings
        self.builtin = builtin is not None
        self.local = self.builtin or settings.provider == "local"  # on this computer or network: no OpenRouter key, no cost
        self.url = builtin[0] if builtin else settings.local_url
        # Running totals for this session, as OpenRouter reports them with each answer.
        self.usage = usage if usage is not None else {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0}
        headers = {} if self.local else {"Authorization": f"Bearer {api_key}", "X-Title": "Pro ATC"}
        if builtin:
            headers = {"Authorization": f"Bearer {builtin[1]}"}
        # The built-in one is on this computer: a proxy set for the network has nothing to do with it.
        self.client = httpx.Client(timeout=60 if self.local else 30, headers=headers, trust_env=not self.builtin)
        self.histories: dict[str, list[dict]] = {}
        self.formless = False  # whether the local server has refused an answer's form

    def complete(
        self,
        system: str,
        user: str,
        history: list[dict] | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.3,
        answer: dict | None = None,
    ) -> str:
        """One chat completion, with retries and fallback models. `answer`: what else is sent to a model on this
        computer to hold its answer to a form."""
        return self._ask(system, user, history, max_tokens, temperature, answer)[0]

    def pick(self, system: str, user: str, answer: dict, max_tokens: int) -> tuple[str, float]:
        """One short answer of the built-in model, and how sure it was of it: how likely it held those words, from 0 to 1,
        before it was held to the form."""
        text, choice = self._ask(system, user, None, max_tokens, 0, {**answer, "logprobs": True, "top_logprobs": 1})
        told = (choice.get("logprobs") or {}).get("content") or []
        return text, math.exp(sum(float(token.get("logprob") or 0.0) for token in told)) if told else 1.0

    def _ask(
        self, system: str, user: str, history: Any, max_tokens: int | None, temperature: float, answer: dict | None
    ) -> tuple[str, dict]:
        body = {
            # OpenRouter tries these in order when a provider is rate-limited or down.
            "models": [self.settings.model, *self.settings.fallback_models],
            "messages": [{"role": "system", "content": system}, *(history or []), {"role": "user", "content": user}],
            "max_tokens": max_tokens or self.settings.max_tokens,
            "temperature": temperature,
            # Reasoning models otherwise spend the whole token budget thinking and return nothing.
            "reasoning": {"enabled": False},
            "usage": {"include": True},  # ask for the cost of this request
        }
        url, name = URL, "OpenRouter"
        if self.local:
            url, name = self.url, "The built-in language model" if self.builtin else "The local model"
            body = {"model": self.settings.local_model, "messages": body["messages"], "max_tokens": body["max_tokens"],
                    "temperature": temperature, "stream": False}  # fmt: skip
            if self.builtin:
                body["id_slot"] = FREE_SLOT  # unless `answer` names another: a long text does not push out the short ones
            if answer and not self.formless:
                body.update(answer)
        until = getattr(_call, "until", None) or time.monotonic() + (LOCAL_LIMIT_S if self.local else LIMIT_S)
        response: httpx.Response | None = None
        for attempt in range(3):
            try:
                response = _within(until - time.monotonic(), lambda: self.client.post(url, json=body))
            except httpx.HTTPError as error:
                if self.builtin:
                    raise LlmError(
                        "The built-in language model did not answer. It is started again if it has stopped."
                    ) from error
                if self.local:
                    # The address may carry a password or a token: errors are shown, logged and reported without it.
                    shown = safe_url(url)
                    raise LlmError(
                        f"The local model could not be reached at {shown}. Is Ollama (or LM Studio) running? "
                        f"({str(error).replace(url, shown)})"
                    ) from error
                raise LlmError(f"OpenRouter request failed: {error}") from error
            if self.local and response.status_code in (400, 422) and body.pop("response_format", None):
                self.formless = True  # a server that knows no schemas: the answer is read as it comes
                continue
            if response.status_code not in (429, 502, 503) or attempt == 2:
                break
            time.sleep(min(0.6 * (attempt + 1), max(until - time.monotonic(), 0.0)))
        assert response is not None, "it was asked, and what went wrong was raised"
        if response.status_code != 200:
            raise LlmError(trouble(response.status_code, name, response.text))
        payload = _answered(response, name)
        self._count(payload.get("usage"))
        choice = payload["choices"][0]
        said = choice["message"].get("content")
        text = said.strip() if isinstance(said, str) else ""
        if not text:
            raise LlmError(f"The model returned no text (finish reason: {choice.get('finish_reason')}).")
        return text, choice

    def _count(self, used: Any) -> None:
        used = used if isinstance(used, dict) else {}
        self.usage["calls"] += 1
        self.usage["prompt_tokens"] += int(number(used.get("prompt_tokens")) or 0)
        self.usage["completion_tokens"] += int(number(used.get("completion_tokens")) or 0)
        self.usage["cost"] += number(used.get("cost")) or 0.0

    def reply(self, transcript: str, state: dict, station_key: str = "free", inform_only: bool = False) -> str:
        """Free-form controller reply, used where the rules engine has no answer.

        `station_key` keeps a separate conversation per station: tower does not remember what ground said.
        """
        history = self.histories.setdefault(station_key, [])
        user = f"Context: {json.dumps(state)}\nPilot transmission: {transcript}"
        text = transmission(self.complete(SYSTEM_PROMPT + (INFORM_ONLY if inform_only else ""), user, history[-8:]))
        self.remember(station_key, transcript, text)
        return text

    def remember(self, station_key: str, transcript: str, answer: str) -> None:
        """Record an exchange (including ones answered by the rules engine) so later free replies have context."""
        self.histories.setdefault(station_key, []).extend(
            [{"role": "user", "content": f"Pilot: {transcript}"}, {"role": "assistant", "content": answer or "(no reply needed)"}]
        )
