import threading

from parley import audio, tts
from parley.cache import ClipCache

CLIP = bytes.fromhex("fff364c4") + b"\x11" * 140


def test_replacement_for():
    assert tts.replacement_for("en-GB-RyanNeural") == "en-GB-OliverNeural"
    assert tts.replacement_for("xx-YY-NobodyNeural") == "en-US-AvaNeural"


def test_render_replaces_a_voice_the_service_dropped(tmp_path, monkeypatch):
    used = []

    async def fake(text, voice, cancel, note=None):
        used.append(voice.voice)
        if voice.voice == "en-GB-SoniaNeural":
            raise tts.VoiceUnavailable(voice.voice)
        return CLIP * 10, []

    monkeypatch.setattr(tts, "synthesize", fake)
    lines = [tts.Line("T", "Hello."), tts.Line("S", "Hi."), tts.Line("T", "Bye.")]
    voices = {"T": tts.Voice("en-GB-SoniaNeural"), "S": tts.Voice("en-US-AvaNeural")}
    r = tts.render(lines, voices, 0, threading.Event(), cache=ClipCache(tmp_path))
    assert r["substituted"] == {"en-GB-SoniaNeural": "en-GB-HollieNeural"}
    assert used == ["en-GB-SoniaNeural", "en-GB-HollieNeural", "en-US-AvaNeural", "en-GB-HollieNeural"]
    assert voices["T"].voice == "en-GB-SoniaNeural"  # caller's dict untouched
    assert audio.duration(r["mp3"]) > 0
