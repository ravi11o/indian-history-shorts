"""Voice-over.

Primary:  Gemini TTS (natural, prompt-controllable "storyteller" delivery; uses GEMINI_API_KEY).
Fallback: Microsoft Edge neural voices via the free `edge-tts` package (no key).
"""
from __future__ import annotations

import asyncio
import base64
import os
import subprocess
import time
from pathlib import Path

import edge_tts

from .common import http, log


def _gemini_tts(text: str, cfg: dict, out: Path) -> None:
    t = cfg["tts"]
    language = {"hi": "Hindi", "en": "Indian English"}[cfg["language"]]
    prompt = t["gemini_style"].format(language=language) + "\n\n" + text
    last = None
    for model in t["gemini_models"]:
        try:
            r = http().post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                params={"key": os.environ["GEMINI_API_KEY"]},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "responseModalities": ["AUDIO"],
                        "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": t["gemini_voice"]}}},
                    },
                },
                timeout=180,
            )
        except Exception as e:  # timeouts / connection errors -> next model, then edge fallback
            last = f"{model}: {type(e).__name__}"
            log.warning("Gemini TTS failed – %s", last)
            continue
        if r.status_code != 200:
            last = f"{model}: {r.status_code} {r.text[:200]}"
            log.warning("Gemini TTS failed – %s", last)
            continue
        part = r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]
        pcm = out.with_suffix(".pcm")
        pcm.write_bytes(base64.b64decode(part["data"]))
        rate = 24000
        if "rate=" in part.get("mimeType", ""):
            rate = int(part["mimeType"].split("rate=")[1].split(";")[0])
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-f", "s16le", "-ar", str(rate), "-ac", "1",
                        "-i", str(pcm), "-b:a", "192k", str(out)], check=True)
        pcm.unlink()
        log.info("Voice: Gemini TTS (%s, %s)", model, t["gemini_voice"])
        return
    raise RuntimeError(f"Gemini TTS unavailable ({last})")


def _edge_tts(text: str, voice: str, rate: str, out: Path) -> None:
    for attempt in range(5):
        try:
            asyncio.run(edge_tts.Communicate(text, voice, rate=rate).save(str(out)))
            log.info("Voice: edge-tts (%s, %s)", voice, rate)
            return
        except Exception as e:  # the free service occasionally drops connections
            log.warning("edge-tts attempt %d failed: %s", attempt + 1, type(e).__name__)
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("edge-tts failed 5 times")


def synthesize(text: str, cfg: dict, out: Path) -> float:
    """Create the narration file (loudness-normalised) and return its duration in seconds."""
    t = cfg["tts"]
    lang = cfg["language"]
    done = False
    raw = out.with_name("raw_" + out.name)
    if t["engine"] == "gemini" and os.environ.get("GEMINI_API_KEY"):
        try:
            _gemini_tts(text, cfg, raw)
            done = True
        except Exception as e:
            log.warning("Falling back to edge-tts: %s", e)
    if not done:
        _edge_tts(text, t["edge_voices"][lang], t["edge_rate"], raw)
    return speed_up(raw, out, float(t.get("speed", 1.0)))


def speed_up(src: Path, out: Path, factor: float) -> float:
    """Re-time without changing pitch (same voice), normalise loudness for Shorts (-14 LUFS)."""
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-i", str(src),
                    "-af", f"atempo={factor:.3f},loudnorm=I=-14:TP=-1.5:LRA=11",
                    "-ar", "48000", "-b:a", "192k", str(out)], check=True, timeout=120)
    return audio_duration(out)


def audio_duration(path: Path) -> float:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    )
    return float(res.stdout.strip())
