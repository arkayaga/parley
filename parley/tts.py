"""Speech synthesis on top of edge-tts: retries, cancellation, caching, assembly."""
from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass

from . import audio
from .cache import ClipCache
from .script import split_pauses, split_text

FALLBACK_VOICES = [
    {"ShortName": "en-US-AvaNeural", "Gender": "Female", "Locale": "en-US"},
    {"ShortName": "en-US-AndrewNeural", "Gender": "Male", "Locale": "en-US"},
    {"ShortName": "en-US-AriaNeural", "Gender": "Female", "Locale": "en-US"},
    {"ShortName": "en-US-GuyNeural", "Gender": "Male", "Locale": "en-US"},
    {"ShortName": "en-US-JennyNeural", "Gender": "Female", "Locale": "en-US"},
    {"ShortName": "en-GB-HollieNeural", "Gender": "Female", "Locale": "en-GB"},
    {"ShortName": "en-GB-OliverNeural", "Gender": "Male", "Locale": "en-GB"},
    {"ShortName": "en-AU-NatashaNeural", "Gender": "Female", "Locale": "en-AU"},
    {"ShortName": "en-AU-WilliamMultilingualNeural", "Gender": "Male", "Locale": "en-AU"},
]

# Voices the service stopped offering, with the closest voice it still lists.
RETIRED = {
    "en-GB-SoniaNeural": "en-GB-HollieNeural",
    "en-GB-LibbyNeural": "en-GB-HollieNeural",
    "en-GB-RyanNeural": "en-GB-OliverNeural",
    "en-GB-ThomasNeural": "en-GB-OliverNeural",
    "en-GB-MaisieNeural": "en-US-AnaNeural",
}
_known: list[dict] = []  # last voice list received from the service


class Cancelled(Exception):
    pass


class ServiceError(RuntimeError):
    """The speech service could not be used. ``blocked`` means it refused us (e.g. HTTP 403)."""

    def __init__(self, message: str, blocked: bool = False):
        super().__init__(message)
        self.blocked = blocked


class VoiceUnavailable(ServiceError):
    """The service accepted the connection but sent no audio for this voice: it no longer offers it."""

    def __init__(self, voice: str):
        super().__init__(f"The voice {voice} is no longer offered by the speech service. Choose another voice.")
        self.voice = voice


def _unlisted(voice: str) -> bool:
    return voice in RETIRED or (bool(_known) and all(v["ShortName"] != voice for v in _known))


def replacement_for(voice: str) -> str:
    """The closest voice that is still offered: same accent and gender if possible."""
    if voice in RETIRED:
        return RETIRED[voice]
    known = _known or FALLBACK_VOICES
    locale = voice[:5]
    gender = next((v["Gender"] for v in FALLBACK_VOICES if v["ShortName"] == voice), None)
    for match in (
        lambda v: v["Locale"] == locale and (gender is None or v["Gender"] == gender),
        lambda v: v["Locale"] == locale,
        lambda v: v["Locale"] == "en-US" and (gender is None or v["Gender"] == gender),
    ):
        found = next((v["ShortName"] for v in known if v["ShortName"] != voice and match(v)), None)
        if found:
            return found
    return "en-US-AvaNeural"


@dataclass
class Line:
    speaker: str
    text: str


@dataclass
class Voice:
    voice: str
    rate: int = 0  # percent, -50..100
    pitch: int = 0  # Hz, -50..50


def _check(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise Cancelled()


async def _cancellable(coro, cancel: threading.Event):
    task = asyncio.create_task(coro)
    try:
        while not task.done():
            _check(cancel)
            await asyncio.sleep(0.05)
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _is_blocked(exc: Exception) -> bool:
    text = f"{type(exc).__name__} {exc}"
    return "403" in text or "Handshake" in text


async def list_voices() -> list[dict]:
    import edge_tts

    voices = await asyncio.wait_for(edge_tts.list_voices(), 25)
    keep = ("ShortName", "Gender", "Locale", "FriendlyName")
    result = sorted(({k: v.get(k, "") for k in keep} for v in voices), key=lambda v: (v["Locale"], v["ShortName"]))
    _known[:] = result
    return result


async def _stream(text: str, voice: Voice) -> tuple[bytes, list]:
    import edge_tts

    speech = edge_tts.Communicate(
        text, voice.voice, rate=f"{voice.rate:+d}%", pitch=f"{voice.pitch:+d}Hz",
        connect_timeout=15, receive_timeout=35,
    )
    data, cues = bytearray(), []
    async for chunk in speech.stream():
        if chunk["type"] == "audio":
            data += chunk["data"]
        elif chunk["type"] in ("SentenceBoundary", "WordBoundary"):
            cues.append([chunk["offset"] / 1e7, (chunk["offset"] + chunk["duration"]) / 1e7, chunk["text"]])
    return bytes(data), cues


async def synthesize(text: str, voice: Voice, cancel: threading.Event, retry_note=lambda n: None):
    last: Exception | None = None
    for attempt in range(3):
        _check(cancel)
        try:
            data, cues = await _cancellable(asyncio.wait_for(_stream(text, voice), 110), cancel)
            if not audio.frames(data):
                raise RuntimeError("empty audio")
            return data, cues
        except Cancelled:
            raise
        except Exception as exc:
            last = exc
            # Older edge-tts says NoAudioReceived for a voice the service dropped; newer
            # releases close the connection instead, which can also be a passing hiccup,
            # so that one only counts when the voice is missing from the service's list.
            kind = type(exc).__name__
            if kind == "NoAudioReceived" or (kind == "ConnectionClosedBeforeAudio" and _unlisted(voice.voice)):
                raise VoiceUnavailable(voice.voice) from exc
            if _is_blocked(exc):
                break  # retrying a refused handshake will not help
            if attempt < 2:
                retry_note(attempt + 1)
                await _cancellable(asyncio.sleep(1.5 * (attempt + 1)), cancel)
    blocked = last is not None and _is_blocked(last)
    message = (
        "The speech service refused the connection. Parley can repair its speech engine automatically."
        if blocked
        else "Could not reach the speech service. Check your internet connection and try again."
    )
    raise ServiceError(f"{message}\n\nDetails: {type(last).__name__}: {str(last)[:200]}", blocked=blocked)


def render(lines: list[Line], voices: dict[str, Voice], gap_ms: int, cancel: threading.Event,
           progress=lambda fraction, message: None, cache: ClipCache | None = None) -> dict:
    """Synthesize every line and assemble one MP3.

    Returns {"mp3": bytes, "seconds": float, "segments": [{"line", "start", "end"}],
    "cues": [{"start", "end", "text"}], "substituted": {old voice: new voice}} with times in seconds.
    A voice the service no longer offers is replaced by the closest one it still has.
    """
    voices = dict(voices)
    substituted: dict[str, str] = {}
    cache = cache or ClipCache()
    jobs = []  # (line index, piece) where piece is text or pause ms
    for index, line in enumerate(lines):
        if line.speaker not in voices:
            raise ValueError(f"Choose a voice for {line.speaker}.")
        for piece in split_pauses(line.text):
            if isinstance(piece, int):
                jobs.append((index, piece))
            else:
                jobs.extend((index, chunk) for chunk in split_text(piece))
    if not any(isinstance(piece, str) for _, piece in jobs):
        raise ValueError("There is nothing to read aloud yet.")
    total_text = sum(1 for _, piece in jobs if isinstance(piece, str))

    builder = audio.Mp3Builder()
    segments: dict[int, dict] = {}
    cues = []
    done = 0
    previous_line = None

    async def run():
        nonlocal done, previous_line
        for index, piece in jobs:
            _check(cancel)
            if previous_line is not None and index != previous_line and gap_ms:
                builder.add_silence(gap_ms)
            previous_line = index
            start = builder.seconds
            if isinstance(piece, int):
                builder.add_silence(piece)
            else:
                voice = voices[lines[index].speaker]
                key = cache.key(piece, voice.voice, voice.rate, voice.pitch)
                hit = cache.get(key)
                if hit:
                    data, clip_cues = hit
                else:
                    progress(done / total_text, f"Reading line {index + 1} of {len(lines)}")
                    note = lambda n: progress(done / total_text, f"Connection hiccup, retrying ({n}/2)…")
                    try:
                        data, clip_cues = await synthesize(piece, voice, cancel, note)
                    except VoiceUnavailable:
                        old = voice.voice
                        voice = Voice(replacement_for(old), voice.rate, voice.pitch)
                        for name, v in voices.items():
                            if v.voice == old:
                                voices[name] = voice
                        substituted[old] = voice.voice
                        key = cache.key(piece, voice.voice, voice.rate, voice.pitch)
                        data, clip_cues = await synthesize(piece, voice, cancel, note)
                    cache.put(key, data, clip_cues)
                clip_start, clip_end = builder.add_clip(data)
                sentence_cues = [c for c in clip_cues if c] or [[0, clip_end - clip_start, piece]]
                for c_start, c_end, c_text in sentence_cues:
                    cues.append({"start": clip_start + c_start, "end": min(clip_start + c_end, clip_end),
                                 "text": c_text})
                done += 1
                progress(done / total_text, f"Reading line {index + 1} of {len(lines)}")
            seg = segments.setdefault(index, {"line": index, "start": start, "end": builder.seconds})
            seg["end"] = builder.seconds

    asyncio.run(run())
    _check(cancel)
    return {"mp3": builder.build(), "seconds": builder.seconds,
            "segments": [segments[i] for i in sorted(segments)], "cues": cues, "substituted": substituted}


def to_srt(cues: list[dict]) -> str:
    def stamp(t: float) -> str:
        ms = int(round(t * 1000))
        h, ms = divmod(ms, 3_600_000)
        m, ms = divmod(ms, 60_000)
        s, ms = divmod(ms, 1000)
        return f"{h:02}:{m:02}:{s:02},{ms:03}"

    blocks = [f"{i}\n{stamp(c['start'])} --> {stamp(c['end'])}\n{c['text']}\n" for i, c in enumerate(cues, 1)]
    return "\n".join(blocks)
