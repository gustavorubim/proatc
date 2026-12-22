"""A voice for each controller.

Every station keeps the same voice for the whole session and from one session to the next:
it is picked from the station's name, not at random. Where the installed voices allow it the
accent follows the country: British voices in the United Kingdom and Ireland, American ones
in the United States and Canada, any of them elsewhere.

Local accents: Kokoro also has French, Spanish, Italian, Portuguese, Hindi, Japanese and Chinese
voices. Given English to say, written as English is spoken, they speak it with the accent of their
own language, as a controller there does. Only the voices in `LOCAL_VOICES` are used: those that a
speech recogniser understands through the radio effect nearly as well as the English voices (see
the comment there). A country with fewer than `LOCAL_AT_LEAST` of them hears the English voices too.
"""

from __future__ import annotations

import zlib

from .countries import in_us

BRITISH = ("EG", "EI", "LX", "FA", "VH", "WS", "WM")  # prefixes where a British voice fits best
SPEEDS = (-0.05, 0.0, 0.0, 0.05)  # small differences in pace, relative to the speed in the settings

# Where controllers speak English with the accent of a language Kokoro has a voice for: ICAO prefixes, by Kokoro's
# letter for the language. Spanish: Spain and the Canaries, Mexico, Central America, Cuba, the Dominican Republic and
# Spanish-speaking South America. Portuguese: Portugal and Brazil. Chinese: mainland China, Hong Kong, Macau, Taiwan.
LOCAL_PREFIXES = {
    "f": ("LF", "LN"),
    "e": ("LE", "GC", "MM", "MG", "MH", "MN", "MR", "MS", "MP", "MU", "MD", "SA", "SC", "SE", "SG", "SK", "SL", "SP",
          "SU", "SV"),
    "p": ("LP", "SB", "SD", "SI", "SJ", "SN", "SS", "SW"),
    "i": ("LI",),
    "h": ("VA", "VE", "VI", "VO"),
    "j": ("RJ", "RO"),
    "z": ("ZB", "ZG", "ZH", "ZJ", "ZL", "ZP", "ZS", "ZU", "ZW", "ZY", "VH", "VM", "RC"),
}  # fmt: skip
# The local voices a controller may have. Measured on 18 December 2026: twelve controller calls said by each voice,
# through the radio effect, written down by the speech recogniser the app uses (faster-whisper small.en, no hints), and
# the words compared with what was said. Seven English voices were misheard at 0 to 4.3 words in a hundred; a voice is
# kept when it is misheard at no more than LOCAL_WORST_ERROR. Left out: zf_xiaoxiao (10.2) and zm_yunyang (10.0), and
# em_santa and pm_santa, novelty voices. Most of what the others got wrong was the callsign ("Speedboat").
LOCAL_VOICES: tuple[str, ...] = (
    "ef_dora", "em_alex",  # 6.9, 1.4
    "ff_siwis",  # 3.1
    "hf_alpha", "hf_beta", "hm_omega", "hm_psi",  # 0.0, 3.0, 1.4, 2.9
    "if_sara", "im_nicola",  # 2.8, 5.1
    "jf_alpha", "jf_gongitsune", "jf_nezumi", "jf_tebukuro", "jm_kumo",  # 3.8, 0.4, 2.8, 5.0, 1.8
    "pf_dora", "pm_alex",  # 3.0, 2.8
    "zf_xiaobei", "zf_xiaoni", "zf_xiaoyi", "zm_yunjian", "zm_yunxi", "zm_yunxia",  # 4.6, 7.4, 5.2, 0.0, 6.3, 4.4
)  # fmt: skip
LOCAL_WORST_ERROR = 0.08
LOCAL_AT_LEAST = 2  # fewer local voices than this for a country: the English voices are heard there too


def accent(ident: str | None) -> str | None:
    """'b' (British), 'a' (American) or None (no preference) for an airport or centre identifier."""
    ident = (ident or "").upper()
    if in_us(ident):  # "N14" and "EDU" too, which begin as places elsewhere do
        return "a"
    if ident[:2] in BRITISH or ident[:1] in ("Y", "N"):  # Australia and New Zealand: nearer British than American
        return "b"
    if ident[:1] in ("K", "C", "P") or ident[:2] in ("TJ", "MM"):
        return "a"
    return None


def local_accent(ident: str | None) -> str | None:
    """Kokoro's letter for the language whose accent controllers here speak English with, if it has voices."""
    if in_us(ident or ""):
        return None
    prefix = (ident or "").upper()[:2]
    return next((letter for letter, prefixes in LOCAL_PREFIXES.items() if prefix in prefixes), None)


def language(voice: str) -> str:
    """The pronunciation Kokoro should use for a voice. Every controller speaks English: British voices, and the Indian
    ones (Indian English is nearer the British), with British pronunciation, all the others with American."""
    return "en-gb" if voice[:1] in ("b", "h") else "en-us"


def voice_for(
    key: str, ident: str | None, voices: list[str], exclude: tuple[str, ...] = (), local: tuple[str, ...] = ()
) -> tuple[str, float] | None:
    """(voice, speed offset) for the station with this key, or None when there is nothing to choose from. `local`:
    the local voices that may be used, when local accents are on."""
    pool = sorted(voice for voice in voices if voice not in exclude)
    wanted = accent(ident)
    regional = [voice for voice in pool if voice[:1] == wanted]
    pool = regional or pool
    letter = local_accent(ident)
    here = sorted(voice for voice in local if voice[:1] == letter and voice not in exclude) if letter else []
    if here:
        # Too few for a country's every controller: as many turns of them as of all the English voices together.
        pool = here if len(here) >= LOCAL_AT_LEAST else here * max(len(pool), 1) + pool
    if not pool:
        return None
    number = zlib.crc32(key.encode("utf-8"))
    return pool[number % len(pool)], SPEEDS[(number >> 8) % len(SPEEDS)]
