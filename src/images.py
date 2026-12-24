"""Find freely-licensed images (Wikimedia Commons) for a fact and download them."""
from __future__ import annotations

import html
import re
from urllib.parse import urlparse
import time
from dataclasses import dataclass
from pathlib import Path

from .common import http, log

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
WIKI_API = "https://en.wikipedia.org/w/api.php"
BAD_NAME = re.compile(
    r"logo|icon|flag_of|symbol|commons-|wiki|question_book|ambox|edit-clear|padlock|folder|"
    r"disambig|portal|lock-|crystal|nuvola|stub|signature|audio|speaker|increase|decrease|"
    r"blank|placeholder|coat_of_arms|emblem|seal_of|red_pog|location_dot|star_of|hitler|nazi|swastika|"
    r"corpse|dead_bod|massacre_victims|execution",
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


def _api(api: str, params: dict, tries: int = 4) -> dict:
    """GET a MediaWiki API, retrying when the search cluster says it is busy."""
    for attempt in range(tries):
        r = http().get(api, params={"format": "json", "formatversion": 2, **params}, timeout=60)
        r.raise_for_status()
        data = r.json()
        if "error" not in data:
            return data
        log.warning("Wiki API busy (%s) – retry %d", data["error"].get("code"), attempt + 1)
        time.sleep(5 * (attempt + 1))
    return {}


def _commons_search(query: str, limit: int = 15) -> list[str]:
    data = _api(COMMONS_API, {"action": "query", "list": "search", "srsearch": f"{query} filetype:bitmap",
                              "srnamespace": 6, "srlimit": limit})
    return [s["title"] for s in data.get("query", {}).get("search", [])]


def _related_lead_images(query: str, limit: int = 8) -> list[str]:
    """Main images of Wikipedia articles matching the query (portraits, monuments, maps…)."""
    data = _api(WIKI_API, {"action": "query", "generator": "search", "gsrsearch": query, "gsrlimit": limit,
                           "prop": "pageimages", "piprop": "name"})
    pages = sorted(data.get("query", {}).get("pages", []), key=lambda p: p.get("index", 99))
    return [f"File:{p['pageimage']}" for p in pages if p.get("pageimage")]


def find_images(article_images: list[str], query: str, out_dir: Path, want: int = 4,
                article: str = "") -> list[Img]:
    out_dir.mkdir(parents=True, exist_ok=True)
    names = [t for t in article_images if t.lower().endswith(OK_EXT) and not BAD_NAME.search(t)]
    candidates = [c for c in map(_acceptable, _info(names, WIKI_API)) if c] if names else []
    # fallbacks, best first: lead images of related articles, then Commons file search
    sources = [lambda: _related_lead_images(f"{query} {article}".strip()), lambda: _related_lead_images(article),
               lambda: _commons_search(query), lambda: _commons_search(article)]
    for src in sources:
        if len(candidates) >= want:
            break
        try:
            seen = {c["file"] for c in candidates}
            extra = [t for t in dict.fromkeys(src()) if t not in seen and not BAD_NAME.search(t)
                     and t.lower().endswith(OK_EXT)]
            if extra:
                candidates += [c for c in map(_acceptable, _info(extra, WIKI_API)) if c and c["file"] not in seen]
        except Exception as e:  # every fallback is best-effort
            log.warning("Image search step failed: %s", e)

    imgs: list[Img] = []
    s = http()
    for c in candidates:
        if len(imgs) >= want:
            break
        try:
            r = s.get(c["thumb"], timeout=60)
            r.raise_for_status()
            path = out_dir / f"img{len(imgs)}{Path(urlparse(c['thumb']).path).suffix or '.jpg'}"
            path.write_bytes(r.content)
            imgs.append(Img(c["file"], path, c["page"], c["artist"], c["license"]))
        except Exception as e:
            log.warning("Image download failed (%s): %s", c["file"], e)
    log.info("Got %d image(s): %s", len(imgs), [i.file for i in imgs])
    return imgs
