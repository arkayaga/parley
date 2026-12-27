"""Talks to the real speech service. Run with: pytest -m live"""
import threading

import pytest

from parley import audio, tts

pytestmark = pytest.mark.live


def test_dialogue_render(tmp_path):
    lines = [tts.Line("Barista", "Hi! What can I get you? [pause 500ms] We have fresh croissants."),
             tts.Line("Customer", "A latte, please.")]
    voices = {"Barista": tts.Voice("en-US-AvaNeural"), "Customer": tts.Voice("en-GB-OliverNeural", rate=10, pitch=-5)}
    from parley.cache import ClipCache

    result = tts.render(lines, voices, 400, threading.Event(), cache=ClipCache(tmp_path))
    assert result["seconds"] > 2
    assert audio.duration(result["mp3"]) == pytest.approx(result["seconds"])
    s = result["segments"]
    assert [x["line"] for x in s] == [0, 1] and s[0]["end"] < s[1]["start"]
    assert len(result["cues"]) >= 3


def test_voices_list():
    import asyncio

    from parley.profiles import DEFAULT_PROFILES

    names = {v["ShortName"] for v in asyncio.run(tts.list_voices())}
    used = {p["voice"] for p in DEFAULT_PROFILES} | {p["alt"] for p in DEFAULT_PROFILES if p["alt"]}
    used |= {v["ShortName"] for v in tts.FALLBACK_VOICES}
    assert used <= names, f"voices no longer offered by the service: {sorted(used - names)}"


def test_unknown_voice_is_reported_as_unavailable():
    import asyncio

    asyncio.run(tts.list_voices())  # the app loads the list at start-up
    with pytest.raises(tts.VoiceUnavailable):
        asyncio.run(tts.synthesize("Hello.", tts.Voice("en-GB-NoSuchVoiceNeural"), threading.Event()))


def test_dropped_voice_is_replaced_in_a_real_render(tmp_path):
    import asyncio

    from parley.cache import ClipCache

    asyncio.run(tts.list_voices())
    r = tts.render([tts.Line("T", "Good morning.")], {"T": tts.Voice("en-GB-NoSuchVoiceNeural")}, 0,
                   threading.Event(), cache=ClipCache(tmp_path))
    assert r["seconds"] > 0.5 and list(r["substituted"]) == ["en-GB-NoSuchVoiceNeural"]
    assert r["substituted"]["en-GB-NoSuchVoiceNeural"].startswith("en-GB-")
