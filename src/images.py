"""Find freely-licensed images (Wikimedia Commons) for a fact and download them."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from pathlib import Path

from .common import http, log

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
WIKI_API = "https://en.wikipedia.org/w/api.php"
BAD_NAME = re.compile(
    r"logo|icon|flag_of|symbol|commons-|wiki|question_book|ambox|edit-clear|padlock|folder|"
    r"disambig|portal|lock-|crystal|nuvola|stub|signature|audio|speaker|increase|decrease|"
    r"blank|placeholder|coat_of_arms|emblem|seal_of|red_pog|location_dot|star_of",
    re.I,
)
OK_EXT = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp")


@dataclass
class Img:
    file: str          # "File:Something.jpg"
    path: Path         # local download
    page: str          # description page URL
    artist: str
    license: str


def _strip_html(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", s or ""))).strip()


def _info(titles: list[str], api: str) -> list[dict]:
    out = []
    for i in range(0, len(titles), 40):
        r = http().get(api, params={
            "action": "query", "format": "json", "formatversion": 2,
            "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1600,
            "titles": "|".join(titles[i:i + 40]),
        }, timeout=60)
        r.raise_for_status()
        out += r.json()["query"].get("pages", [])
    return out


def _acceptable(p: dict) -> dict | None:
    ii = (p.get("imageinfo") or [None])[0]
    if not ii:
        return None
    # Only files hosted on Commons are freely licensed (local en-wiki files may be non-free "fair use").
    if "commons.wikimedia.org" not in ii.get("descriptionurl", ""):
        return None
    if ii.get("width", 0) < 600 or ii.get("height", 0) < 450:
        return None
    meta = ii.get("extmetadata", {})
    lic = _strip_html(meta.get("LicenseShortName", {}).get("value", ""))
    if not re.search(r"public domain|pd|cc0|cc[- ]by", lic, re.I):
        return None
    if "nc" in lic.lower().split("-") or "nd" in lic.lower().split("-"):
        return None
    return {
        "file": p["title"], "thumb": ii.get("thumburl") or ii["url"], "page": ii["descriptionurl"],
        "artist": _strip_html(meta.get("Artist", {}).get("value", "Unknown"))[:120] or "Unknown",
        "license": lic,
    }


def _commons_search(query: str, limit: int = 15) -> list[str]:
    r = http().get(COMMONS_API, params={
        "action": "query", "format": "json", "formatversion": 2, "list": "search",
        "srsearch": f"{query} filetype:bitmap", "srnamespace": 6, "srlimit": limit,
    }, timeout=60)
    r.raise_for_status()
    return [s["title"] for s in r.json()["query"]["search"]]


def find_images(article_images: list[str], query: str, out_dir: Path, want: int = 4) -> list[Img]:
    out_dir.mkdir(parents=True, exist_ok=True)
    names = [t for t in article_images if t.lower().endswith(OK_EXT) and not BAD_NAME.search(t)]
    candidates = [c for c in map(_acceptable, _info(names, WIKI_API)) if c] if names else []
    if len(candidates) < want:
        try:
            extra = [t for t in _commons_search(query) if not BAD_NAME.search(t)]
            seen = {c["file"] for c in candidates}
            candidates += [c for c in map(_acceptable, _info(extra, COMMONS_API)) if c and c["file"] not in seen]
        except Exception as e:  # search is best-effort
            log.warning("Commons search failed: %s", e)

    imgs: list[Img] = []
    s = http()
    for c in candidates:
        if len(imgs) >= want:
            break
        try:
            r = s.get(c["thumb"], timeout=60)
            r.raise_for_status()
            path = out_dir / f"img{len(imgs)}{Path(c['thumb']).suffix.split('?')[0] or '.jpg'}"
            path.write_bytes(r.content)
            imgs.append(Img(c["file"], path, c["page"], c["artist"], c["license"]))
        except Exception as e:
            log.warning("Image download failed (%s): %s", c["file"], e)
    log.info("Got %d image(s): %s", len(imgs), [i.file for i in imgs])
    return imgs
