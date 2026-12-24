"""Pick one verifiable fact from English Wikipedia and turn it into a short script.

Anti-hallucination design:
  1. The LLM must copy a quote *verbatim* from the passage; we check it is really in the article.
  2. Every number (years, counts) in the script must appear in that quote.
  3. A second LLM call independently checks the script against the quote.
The description of every video carries the article link (pinned to the exact revision) and the quote.
"""
from __future__ import annotations

import hashlib
import random
import re
import unicodedata
from dataclasses import dataclass, field

from .common import http, load_topics, log
from .llm import ask_json

WIKI_API = "https://en.wikipedia.org/w/api.php"
SKIP_SECTIONS = {
    "see also", "references", "notes", "further reading", "external links", "bibliography",
    "sources", "citations", "footnotes", "in popular culture", "legacy in popular culture",
    "gallery", "explanatory notes", "works cited", "popular culture", "historiography",
}
LANG_NAMES = {"hi": "Hindi (Devanagari script)", "en": "English"}
# Passages about these are skipped outright (communally sensitive / graphic), whatever the AI thinks.
SENSITIVE = re.compile(
    r"plunder|loot|sack(?:ed|ing)? (?:of|the)|desecrat|iconoclas|(?:destr\w+|demoli\w+|raz\w+) (?:\w+ ){0,3}(?:temples?|mosques?|shrines?)|"
    r"(?:temples?|mosques?|shrines?) (?:\w+ ){0,3}(?:destr\w+|demoli\w+|razed)|massacr|forced(?:ly)? conver|jizya|"
    r"communal|riot|pogrom|genocide|beheaded|impaled|flayed|rape|slave",
    re.I,
)
# A Devanagari vowel sign / nukta / virama right after a space or at the start is broken text.
BROKEN_DEVANAGARI = re.compile(r"(?:^|\s)[\u0900-\u0903\u093A-\u094F\u0951-\u0957\u0962\u0963]")


@dataclass
class Fact:
    article: str
    era: str
    revid: int
    url: str
    quote: str
    year_label: str
    title: str
    narration: str
    captions: list[str]
    hashtags: list[str]
    image_query: str
    passage_hash: str
    image_titles: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)   # AI fact-checker notes, shown in the review issue
    title_en: str = ""                                   # English title (search + English localization)
    search_tags: list[str] = field(default_factory=list) # phrases people type into YouTube search
    subtitles_en: list[str] = field(default_factory=list) # English translation of the narration, sentence by sentence

    @property
    def permalink(self) -> str:
        return f"https://en.wikipedia.org/w/index.php?title={self.article.replace(' ', '_')}&oldid={self.revid}"


# ---------------------------------------------------------------- Wikipedia
def fetch_article(title: str) -> dict | None:
    r = http().get(WIKI_API, params={
        "action": "query", "format": "json", "formatversion": 2, "redirects": 1,
        "prop": "extracts|revisions|images", "explaintext": 1, "exsectionformat": "wiki",
        "rvprop": "ids", "imlimit": "max", "titles": title,
    }, timeout=60)
    r.raise_for_status()
    pages = r.json()["query"]["pages"]
    if not pages or pages[0].get("missing"):
        log.warning("Wikipedia article not found: %s", title)
        return None
    p = pages[0]
    return {
        "title": p["title"],
        "revid": p["revisions"][0]["revid"],
        "url": f"https://en.wikipedia.org/wiki/{p['title'].replace(' ', '_')}",
        "text": p.get("extract", ""),
        "images": [i["title"] for i in p.get("images", [])],
    }


def paragraphs(text: str) -> list[str]:
    """Body paragraphs, skipping reference-type sections."""
    out, skipping = [], False
    for line in text.split("\n"):
        line = line.strip()
        m = re.match(r"^(=+)\s*(.*?)\s*=+$", line)
        if m:
            level, name = len(m.group(1)), m.group(2).lower()
            if level == 2:
                skipping = name in SKIP_SECTIONS
            elif name in SKIP_SECTIONS:
                skipping = True
            continue
        if not skipping and len(line) >= 350 and line.count(".") >= 2:
            out.append(line)
    return out


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def passage_hash(article: str, para: str) -> str:
    return hashlib.sha1(f"{article}|{para[:200]}".encode()).hexdigest()[:16]


DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def numbers_in(s: str) -> set[str]:
    s = s.translate(DEVANAGARI_DIGITS).replace(",", "")
    return set(re.findall(r"\d+", s))


# ---------------------------------------------------------------- prompts
def _script_prompt(article: str, passage: str, lang: str, words: str) -> str:
    language = LANG_NAMES[lang]
    return f"""You write scripts for 20-40 second YouTube Shorts about Indian history, the Indian armed forces (including Indian soldiers
in both World Wars and UN peacekeeping), and India's contributions to the world.

Below is a passage from the English Wikipedia article "{article}".
Choose ONE concrete, interesting, verifiable fact from it that involves India or Indians.

STRICT RULES:
- "quote": copy 1-2 complete consecutive sentences from the passage EXACTLY, character for character, that state the fact.
- "narration", "title" and "captions" must be in natural, everyday {language} as people actually speak it in India:
  retell the fact in your own words. English words commonly used in Hindi conversation are welcome where they sound
  natural (e.g. आर्मी/army, मिशन, सैटेलाइट, रिकॉर्ड, टीम, ब्रिगेड, ऑपरेशन, मेडल) – but never paste English
  sentences or long English phrases from the quote (a famous quoted line or a proper name may stay in English).
- Everything in the narration, title and captions must be supported by "quote" alone. Add NO outside facts, numbers, names or embellishment.
- Write all numbers with Western digits (0-9) and copy them exactly from the quote. Use the same calendar (BCE/CE) as the quote.
  Write units and abbreviations in {language} words (e.g. "200 गज", not "200 yd (180 m)").
- Neutral, respectful, educational tone. Do not take sides on religious or communal topics, and avoid glorifying violence.
- GOOD facts: concrete events, battles, rulers and their deeds, empires, buildings and monuments, inventions, science,
  trade, travellers, famous firsts, records, numbers that surprise a general audience; acts of bravery and gallantry
  awards of Indian soldiers; rescue/evacuation and humanitarian missions; India's achievements in space, science,
  medicine, agriculture, diplomacy and sport that made India proud.
- For soldiers, wars, peacekeeping and India's contributions, choose facts that make Indians proud: bravery,
  gallantry awards, victories, rescues, achievements, firsts. Use a setback or defeat only if the fact itself is about
  courage or sacrifice.
- Tell military history with respect for all soldiers: celebrate courage and achievement without insulting or
  demeaning any country, people or community, and without graphic violence.
- REJECT (return {{"usable": false}}): religious doctrine or theology, internal details of sects, rituals, caste,
  temple or mosque destruction, plunder, forced conversions, Hindu–Muslim or any communal conflict, massacres,
  disputes between scholars/historiography, dating debates, party politics, elections, politicians' controversies,
  ongoing or disputed recent conflicts (after 2015), or anything that only specialists would find interesting.
- "interest": rate 1-10 how surprising/engaging this fact is for a general Indian YouTube audience. Be strict.

Write in {language}:
- "title": a curiosity hook, max 60 characters, no emojis. Whenever the quote has a striking number, duration, distance,
  size or "first", lead with it (e.g. "सिर्फ़ 6 हफ़्तों में…", "120 सैनिक, 2000 दुश्मन…", "1000 साल पुराना मंदिर…").
  It must stay 100% accurate to the quote – a hook, not clickbait.
- "narration": {words} words, spoken voice-over. Begin with a short hook (a question or surprising statement). End with one short line that adds meaning to THIS specific fact. Never end with generic filler such as
  "यह इतिहास का महत्वपूर्ण हिस्सा है", "इतिहास के पन्नों में…", "यह बहुत रोचक है" or "history has many interesting aspects".
- "captions": 3 to 5 short on-screen lines (each max 38 characters) summarising the narration in order.
- "year_label": the year/period the fact belongs to, as written in the quote (e.g. "1526" or "3rd century BCE"); translate words into {language} but keep the digits. Empty string if none.
- "hashtags": 3 hashtags (without #, no spaces) specific to this fact, e.g. "Vivekananda", "शिकागो_भाषण".
- "title_en": English title, max 55 characters, in the proven Shorts pattern "How/Why … in Just N …" or
  "The … That …", with searchable names/places/years, e.g. "How 120 Soldiers Held Longewala Overnight",
  "The 1893 Speech That Made the World Listen". Same accuracy rule.
- "subtitles_en": the narration translated into simple, natural English, as a list with ONE entry per narration
  sentence, in the same order (used as on-screen English subtitles; each entry max 110 characters).
- "search_tags": 8-12 short search phrases people actually type on YouTube about this fact, mixing Hindi (Devanagari),
  English and Hinglish, including common alternative spellings (e.g. "vivekananda chicago speech",
  "विवेकानंद शिकागो भाषण", "swami vivekanand speech in hindi").
Also give "image_query": 2-5 English keywords naming the main PERSON, PLACE, MONUMENT or EVENT of the fact (e.g. "Raja Ram Mohan Roy", "Battle of Plassey", "Qutb Minar") – used to find portraits, paintings, maps or photos.

Return ONLY JSON:
{{"usable": true, "interest": 8, "quote": "...", "title": "...", "title_en": "...", "subtitles_en": ["..."], "search_tags": ["..."], "narration": "...", "captions": ["..."], "year_label": "...", "hashtags": ["..."], "image_query": "..."}}

PASSAGE:
\"\"\"{passage}\"\"\"
"""


def _check_prompt(quote: str, fact: dict) -> str:
    return f"""You are a strict fact-checker. SOURCE is a quote from Wikipedia. SCRIPT is a video script (may be in Hindi).

Step 1: list EVERY factual claim made in the SCRIPT title, narration and captions (each name of a person, unit,
regiment, brigade, place, date, number, event, cause, result, superlative or description). Translate each to English.
Step 2: for each claim, decide if SOURCE explicitly states it. A name or detail that SOURCE does not contain is
NOT supported, even if it is true in reality. Rhetorical questions and phrases like "did you know" are not claims.

SOURCE: \"\"\"{quote}\"\"\"
SCRIPT title: {fact['title']}
SCRIPT narration: {fact['narration']}
SCRIPT captions: {fact['captions']}
SCRIPT English title: {fact.get('title_en', '')}
SCRIPT English subtitles: {fact.get('subtitles_en', [])}

Return ONLY JSON: {{"claims": [{{"claim": "...", "supported": true}}], "supported": true or false, "problems": ["unsupported claims"]}}
"supported" must be false if ANY claim is unsupported."""


# ---------------------------------------------------------------- main entry
def pick_fact(cfg: dict, used_hashes: set[str], rng: random.Random, shorter: bool = False) -> Fact:
    lang = cfg["language"]
    topics = load_topics()
    # pick a category first (all categories equally likely), then an article inside it
    remaining = {era: rng.sample(titles, len(titles)) for era, titles in topics.items() if titles}
    pool = []
    while remaining:
        era = rng.choice(list(remaining))
        pool.append((era, remaining[era].pop()))
        if not remaining[era]:
            del remaining[era]

    attempts = 0
    for era, title in pool:
        if attempts >= cfg["wikipedia"]["max_attempts"]:
            break
        art = fetch_article(title)
        if not art:
            continue
        paras = [p for p in paragraphs(art["text"])
                 if passage_hash(art["title"], p) not in used_hashes and not SENSITIVE.search(p)]
        if not paras:
            continue
        para = rng.choice(paras)
        attempts += 1
        ph = passage_hash(art["title"], para)
        log.info("Trying '%s' (passage %s)", art["title"], ph)

        speed = float(cfg["tts"].get("speed", 1.0))
        lo, hi = (45, 60) if shorter else (58, 80)
        prompt = _script_prompt(art["title"], para, lang, f"{round(lo * speed)}-{round(hi * speed)}")
        data = ask_json(prompt, cfg)
        if not data.get("usable") or int(data.get("interest") or 0) < 7:
            log.info("  skipped: not usable / not interesting enough (interest=%s)", data.get("interest"))
            used_hashes.add(ph)
            continue

        for key in ("title", "narration"):
            data[key] = unicodedata.normalize("NFC", data.get(key, ""))
        data["captions"] = [unicodedata.normalize("NFC", c) for c in data.get("captions", [])]
        if SENSITIVE.search(data.get("quote", "")):
            log.info("  rejected: sensitive topic in quote")
            used_hashes.add(ph)
            continue
        script_all_ = " ".join([data["title"], data["narration"], *data["captions"]])
        if BROKEN_DEVANAGARI.search(script_all_):
            log.info("  rejected: malformed Hindi text (detached vowel sign/nukta)")
            continue
        narration = data.get("narration", "")
        if lang != "en":
            # common English words are fine; pasted English sentences / mostly-English scripts are not
            words = narration.split()
            latin_words = [w for w in words if re.search(r"[A-Za-z]", w)]
            longest_run = run = 0
            for w in words:
                run = run + 1 if re.search(r"[A-Za-z]", w) else 0
                longest_run = max(longest_run, run)
            if longest_run >= 6 or (words and len(latin_words) / len(words) > 0.35):
                log.info("  rejected: too much English (run of %d English words, %d/%d words English)",
                         longest_run, len(latin_words), len(words))
                continue
        script_all = " ".join([data.get("title", ""), narration, " ".join(data.get("captions", []))])
        foreign = re.findall(r"[^\u0900-\u097F\u0020-\u007E\u00A0-\u00FF\u2010-\u206F\s]", script_all)
        if foreign:
            log.info("  rejected: unexpected characters in script: %s", "".join(foreign[:10]))
            continue
        checks = cfg.get("checks", {})
        n_words = len(narration.split())
        if checks.get("min_words") and n_words < checks["min_words"]:
            log.info("  rejected: narration too short (%d words)", n_words)
            continue

        quote = data.get("quote", "").strip()
        if len(quote) < 40 or norm(quote) not in norm(art["text"]):
            log.info("  rejected: quote not found verbatim in article")
            continue
        subs = [s.strip() for s in data.get("subtitles_en", []) if isinstance(s, str) and s.strip()]
        subs = [s for s in subs if not re.search(r"[\u0900-\u097F]", s)]   # must be English
        data["subtitles_en"] = subs
        script_text = " ".join([data["title"], data.get("title_en", ""), data["narration"], " ".join(data["captions"]),
                                " ".join(subs), data.get("year_label", "")])
        extra_numbers = numbers_in(script_text) - numbers_in(quote)
        if extra_numbers:
            log.info("  rejected: numbers not in quote: %s", extra_numbers)
            continue
        warnings: list[str] = []
        try:
            verdict = ask_json(_check_prompt(quote, data), cfg, prefer="groq")   # independent model
            claims = verdict.get("claims") or []
            warnings = [c.get("claim", "") for c in claims if not c.get("supported")]
            if not verdict.get("supported") and not warnings:
                warnings = [str(p) for p in verdict.get("problems") or []] or ["checker marked the script unsupported"]
        except Exception as e:  # the checker is advisory; never block a video on it
            warnings = [f"AI fact-check could not run ({type(e).__name__}) – please check the script yourself"]
        if warnings and checks.get("strict_fact_check"):
            log.info("  rejected by fact-check: %s", warnings)
            continue
        if warnings:
            log.info("  fact-check warnings (shown in review issue): %s", warnings)

        log.info("  accepted: %s", quote[:120])
        return Fact(
            article=art["title"], era=era, revid=art["revid"], url=art["url"], quote=quote,
            year_label=data.get("year_label", ""), title=data["title"].strip(),
            narration=data["narration"].strip(),
            captions=[c.strip() for c in data["captions"] if c.strip()][:5],
            hashtags=[h.lstrip("#").replace(" ", "_") for h in data.get("hashtags", [])][:3],
            image_query=data.get("image_query", art["title"]),
            passage_hash=ph, image_titles=art["images"], warnings=warnings,
            title_en=re.sub(r"[<>]", "", data.get("title_en", "")).strip()[:60],
            search_tags=[t.strip() for t in data.get("search_tags", []) if t.strip()][:12],
            subtitles_en=[s[:140] for s in data.get("subtitles_en", [])][:12],
        )
    raise RuntimeError("Could not find a verifiable fact this run (all attempts rejected).")
