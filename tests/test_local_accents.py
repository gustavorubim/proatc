"""Controllers with the local accent: French in France, Spanish in Spain and Latin America, and so on.

The local voices a controller may have are a measured list (`voices.LOCAL_VOICES`); these tests give their own."""

from __future__ import annotations

from proatc import voices
from proatc.config import Tts
from proatc.tts import TextToSpeech

ENGLISH = ["af_bella", "af_sarah", "am_adam", "am_michael", "bf_emma", "bm_george", "bm_lewis"]
LOCAL = ("ef_dora", "em_alex", "ff_siwis", "hf_alpha", "hm_omega", "if_sara", "im_nicola", "jf_alpha", "zf_xiaoxiao")


def picked(ident: str, local=LOCAL, stations: int = 40) -> set[str]:
    return {voices.voice_for(f"{ident}:{number}", ident, ENGLISH, (), local)[0] for number in range(stations)}


def test_each_country_hears_its_own_accent():
    assert picked("LEMD") == {"ef_dora", "em_alex"}  # Madrid
    assert picked("MMMX") == {"ef_dora", "em_alex"}  # Mexico City
    assert picked("SKBO") == {"ef_dora", "em_alex"}  # Bogota
    assert picked("LIRF") == {"if_sara", "im_nicola"}
    assert picked("VABB") == {"hf_alpha", "hm_omega"}  # Mumbai
    assert "zf_xiaoxiao" in picked("VHHH", stations=100)  # Hong Kong


def test_a_country_with_one_local_voice_hears_the_english_ones_too():
    france = picked("LFPG", stations=200)
    assert "ff_siwis" in france and france & set(ENGLISH)
    share = sum(voices.voice_for(f"LFPG:{n}", "LFPG", ENGLISH, (), LOCAL)[0] == "ff_siwis" for n in range(400)) / 400
    assert 0.3 < share < 0.7  # about half the controllers


def test_elsewhere_and_with_local_accents_off_nothing_changes():
    for ident in ("EGLL", "KJFK", "EDDF", "YSSY", "CYYZ"):
        assert picked(ident) == picked(ident, local=())
    assert picked("LEMD", local=()) <= set(ENGLISH)
    assert picked("TJSJ") <= set(ENGLISH)  # Puerto Rico is American


def test_a_controller_keeps_the_same_voice():
    assert voices.voice_for("LEMD:tower", "LEMD", ENGLISH, (), LOCAL) == voices.voice_for(
        "LEMD:tower", "LEMD", ENGLISH, (), LOCAL
    )


def test_every_local_voice_speaks_english():
    assert {voices.language(voice) for voice in LOCAL} == {"en-us", "en-gb"}
    assert voices.language("hf_alpha") == "en-gb" and voices.language("ff_siwis") == "en-us"


def test_the_measured_list_holds_only_voices_of_the_countries_listed():
    assert all(voice[:1] in voices.LOCAL_PREFIXES and voice[1] in "fm" for voice in voices.LOCAL_VOICES)


class Kokoroish:
    """A backend with local voices, as Kokoro has; Phonon has none."""

    name, streams, novelty, sample_rate = "kokoro", False, (), 24000

    def voices(self):
        return ENGLISH

    def local_voices(self):
        return ["ef_dora", "em_alex"]


def test_the_setting_turns_local_accents_on_and_off(monkeypatch):
    on = TextToSpeech(Tts(atis_voice="af_sarah", pilot_voice="am_adam"), Kokoroish())
    assert {on.for_station(f"s{n}", "LEMD")["voice"] for n in range(30)} == {"ef_dora", "em_alex"}
    off = TextToSpeech(Tts(atis_voice="af_sarah", pilot_voice="am_adam", local_accents=False), Kokoroish())
    assert {off.for_station(f"s{n}", "LEMD")["voice"] for n in range(30)} <= set(ENGLISH)


def test_every_country_listed_has_a_local_voice():
    assert {voice[0] for voice in voices.LOCAL_VOICES} == set(voices.LOCAL_PREFIXES)
    assert "zf_xiaoxiao" not in voices.LOCAL_VOICES and "em_santa" not in voices.LOCAL_VOICES
