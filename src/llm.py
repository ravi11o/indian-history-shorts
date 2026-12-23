"""Free LLM access: Google Gemini (AI Studio free tier), falling back to Groq's free tier."""
from __future__ import annotations

import json
import os
import re
import time

import requests

from .common import http, log


class LLMError(RuntimeError):
    pass


def _gemini(prompt: str, model: str) -> str:
    key = os.environ["GEMINI_API_KEY"]
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.4, "responseMimeType": "application/json"},
    }
    r = http().post(url, params={"key": key}, json=body, timeout=90)
    if r.status_code != 200:
        raise LLMError(f"Gemini {r.status_code}: {r.text[:300]}")
    data = r.json()
    try:
        return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError) as e:
        raise LLMError(f"Gemini returned no text: {json.dumps(data)[:300]}") from e


def _groq(prompt: str, model: str) -> str:
    key = os.environ["GROQ_API_KEY"]
    r = http().post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": model,
            "temperature": 0.4,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=120,
    )
    if r.status_code != 200:
        raise LLMError(f"Groq {r.status_code}: {r.text[:300]}")
    return r.json()["choices"][0]["message"]["content"]


def _parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    return json.loads(text)


def ask_json(prompt: str, cfg: dict, prefer: str | None = None) -> dict:
    """Send a prompt, get a JSON object back. Tries each configured provider with retries.
    `prefer` moves a provider to the front (e.g. an independent model for fact-checking)."""
    providers = []
    order = list(cfg["llm"]["order"])
    if prefer in order:
        order.remove(prefer)
        order.insert(0, prefer)
    for name in order:
        if name == "gemini" and os.environ.get("GEMINI_API_KEY"):
            for m in cfg["llm"]["gemini_models"]:
                providers.append((f"gemini:{m}", lambda p, m=m: _gemini(p, m)))
        if name == "groq" and os.environ.get("GROQ_API_KEY"):
            for m in cfg["llm"]["groq_models"]:
                providers.append((f"groq:{m}", lambda p, m=m: _groq(p, m)))
    if not providers:
        raise SystemExit("No LLM key configured: set GEMINI_API_KEY (and optionally GROQ_API_KEY).")

    errors = []
    waits = [10, 30, 60]
    for name, fn in providers:
        for attempt, wait in enumerate(waits, 1):
            try:
                result = _parse_json(fn(prompt))
                log.info("  (answer from %s)", name)
                return result
            except (LLMError, json.JSONDecodeError, KeyError, requests.RequestException) as e:
                msg = str(e).split("\n")[0][:160]
                errors.append(f"{name}#{attempt}: {msg}")
                log.warning("LLM %s failed (attempt %d): %s", name, attempt, msg)
                if " 404" in msg or " 400" in msg:   # model missing / bad request: next model
                    break
                if attempt < len(waits):
                    time.sleep(wait)
    raise LLMError("All LLM providers failed:\n" + "\n".join(errors))
