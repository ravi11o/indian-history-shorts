"""Shared helpers: paths, config, HTTP session, logging."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
ASSETS = ROOT / "assets"
OUT = ROOT / "out"
HISTORY_FILE = DATA / "history.json"

log = logging.getLogger("shorts")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def load_config() -> dict:
    with open(ROOT / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_topics() -> dict[str, list[str]]:
    with open(DATA / "topics.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def http() -> requests.Session:
    """Session with a descriptive User-Agent (required by Wikimedia's API policy)."""
    s = requests.Session()
    repo = os.environ.get("GITHUB_REPOSITORY", "local")
    s.headers["User-Agent"] = f"IndianHistoryShortsBot/1.0 (+https://github.com/{repo}) python-requests"
    return s


def load_history() -> list[dict]:
    if HISTORY_FILE.exists():
        return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    return []


def save_history(items: list[dict]) -> None:
    HISTORY_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def env(name: str, required: bool = True) -> str | None:
    val = os.environ.get(name)
    if required and not val:
        raise SystemExit(f"Missing environment variable / GitHub secret: {name}")
    return val
