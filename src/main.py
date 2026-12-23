"""Daily pipeline.

  python -m src.main run                  # make tomorrow's video, upload it (private), open a review issue
  python -m src.main run --no-upload      # dry run: just render out/<date>/video.mp4
  python -m src.main run --date 2027-01-05
  python -m src.main approve --issue 12   # schedule that video for a random time on its day
  python -m src.main reject --issue 12    # delete that video and make a replacement for the same day
"""
from __future__ import annotations

import argparse
import json
import random
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from . import review, youtube
from .common import OUT, load_config, load_history, log, save_history
from .facts import Fact, pick_fact
from .images import find_images
from .render import check_text_shaping, render
from .tts import speed_up, synthesize

LEAD, TAIL = 0.4, 1.4  # must match render.py


ACTIVE = ("pending", "scheduled")


def random_publish_time(day: date, tz: ZoneInfo, min_lead_min: int, rng: random.Random) -> datetime | None:
    """Random moment on `day` (local time), at least min_lead_min from now. None if the day is over."""
    now = datetime.now(tz)
    start = max(datetime.combine(day, time(0, 0), tz), now + timedelta(minutes=min_lead_min))
    end = datetime.combine(day, time(23, 45), tz)
    if start >= end:
        return None
    return start + timedelta(seconds=rng.uniform(0, (end - start).total_seconds()))


def build_description(fact: Fact, images, lang: str) -> str:
    src_label = "स्रोत / Source" if lang == "hi" else "Source"
    img_label = "चित्र / Images" if lang == "hi" else "Images"
    lines = [fact.narration, "",
             f"📖 {src_label} – Wikipedia: “{fact.article}” (revision {fact.revid})",
             fact.permalink, f"Quote: “{fact.quote}”", ""]
    if images:
        lines.append(f"🖼️ {img_label} – Wikimedia Commons:")
        lines += [f"• {i.file.removeprefix('File:')} – {i.artist} ({i.license}) {i.page}" for i in images]
        lines.append("")
    lines.append("Text adapted from Wikipedia (CC BY-SA 4.0). Voice-over is AI-generated.")
    lines.append(" ".join(f"#{h}" for h in ["Shorts", *fact.hashtags]))
    return "\n".join(lines)


def issue_body(fact: Fact, video_id: str | None, target: date, publish_at: datetime | None, images) -> str:
    links = (f"▶️ Preview: https://youtu.be/{video_id}  ·  ✏️ Studio: https://studio.youtube.com/video/{video_id}/edit"
             if video_id else "_(dry run – not uploaded)_")
    caps = "\n".join(f"{n}. {c}" for n, c in enumerate(fact.captions, 1))
    warn = ""
    if fact.warnings:
        warn = ("\n> [!WARNING]\n> **AI fact-checker: these points are NOT stated in the quote – check them before approving:**\n"
                + "\n".join(f"> - {w}" for w in fact.warnings) + "\n")
    else:
        warn = "\n✅ AI fact-checker: every claim in the script is supported by the quote.\n"
    imgs = "\n".join(f"- [{i.file}]({i.page}) – {i.artist} ({i.license})" for i in images) or "- (none – gradient background)"
    if publish_at:
        head = f"**Goes live automatically: {publish_at:%a %d %b %Y, %I:%M %p %Z}**"
        foot = ("✅ Nothing to do if it looks right – it publishes automatically.\n"
                "❌ Comment **`/reject`** to delete this video and generate a replacement for the same day.")
    else:
        head = f"**⏳ Waiting for your approval – planned for {target:%a %d %b %Y}**"
        foot = ("✅ Comment **`/approve`** after checking the quote → it is scheduled for a random time on that day.\n"
                "❌ Comment **`/reject`** → this video is deleted and a replacement is generated for review.\n"
                "Not approved by the end of that day → it simply stays private.")
    return f"""{head}

{links}

{warn}
### Verify the fact
> {fact.quote}

Source: [{fact.article} (revision {fact.revid})]({fact.permalink}) – Ctrl+F the quote on that page.

### Script
**Title:** {fact.title}

**Narration:** {fact.narration}

**On-screen captions:**
{caps}

### Images
{imgs}

---
{foot}
"""


def run(target: date | None, no_upload: bool, force: bool = False) -> None:
    cfg = load_config()
    lang = cfg["language"]
    check_text_shaping(lang)
    tz = ZoneInfo(cfg["timezone"])
    target = target or (datetime.now(tz).date() + timedelta(days=1))
    history = load_history()
    if not force and not no_upload and any(h["date"] == str(target) and h["status"] in ACTIVE for h in history):
        log.info("A video already exists for %s – nothing to do.", target)
        return

    rng = random.Random()
    work = OUT / str(target)
    work.mkdir(parents=True, exist_ok=True)
    used = {h["passage_hash"] for h in history}
    dmin, dmax = cfg["duration"]["min_seconds"], cfg["duration"]["max_seconds"]

    fact, dur, shorter = None, 0.0, False
    for _ in range(5):
        fact = pick_fact(cfg, used, rng, shorter=shorter)
        audio = work / "narration.mp3"
        dur = synthesize(fact.narration, cfg, audio)
        over = (LEAD + dur + TAIL) / dmax
        if 1 < over <= 1.12:   # slightly long: speed the same voice up a little more
            dur = speed_up(work / "raw_narration.mp3", audio, float(cfg["tts"].get("speed", 1.0)) * over * 1.01)
        total = LEAD + dur + TAIL
        log.info("Narration %.1fs → video %.1fs", dur, total)
        used.add(fact.passage_hash)
        if not dmin <= total <= dmax:
            shorter = total > dmax
            fact = None
            continue
        images = find_images(fact.image_titles, fact.image_query, work / "images", article=fact.article)
        if len(images) >= 2:
            break
        log.info("Only %d image(s) for this fact – trying another one", len(images))
        fact = None
    if fact is None:
        raise RuntimeError("Could not produce a fact with good narration length and images.")

    video = work / "video.mp4"
    render(images=[i.path for i in images], title=fact.title, captions=fact.captions,
           year_label=fact.year_label, era=fact.era, article=fact.article, narration_audio=audio,
           audio_dur=dur, out=video, cfg=cfg, lang=lang, seed=rng.randint(0, 10**6))

    auto = cfg.get("review_mode", "approve") == "auto"
    publish_at = random_publish_time(target, tz, cfg["min_lead_minutes"], rng) if auto else None
    if auto and publish_at is None:
        raise SystemExit(f"No time left on {target} to schedule a video.")
    title = f"{fact.title} #Shorts"
    desc = build_description(fact, images, lang)
    tags = list(dict.fromkeys([*cfg["youtube"]["tags"], *fact.hashtags, fact.article]))
    (work / "metadata.json").write_text(json.dumps({
        "title": title, "description": desc, "tags": tags, "publish_at": publish_at.isoformat() if publish_at else None,
        "fact": {k: v for k, v in fact.__dict__.items() if k != "image_titles"},  # includes warnings
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    if no_upload:
        log.info("Dry run complete → %s", video)
        return

    video_id = youtube.upload(video, title, desc, tags, publish_at, cfg, lang)
    issue = review.open_issue(f"Review {target}: {fact.title}", issue_body(fact, video_id, target, publish_at, images))
    history.append({
        "date": str(target), "status": "scheduled" if publish_at else "pending", "video_id": video_id,
        "issue": issue, "publish_at": publish_at.isoformat() if publish_at else None, "article": fact.article, "revid": fact.revid,
        "quote": fact.quote, "title": fact.title, "passage_hash": fact.passage_hash,
    })
    save_history(history)


def approve(issue: int) -> None:
    cfg = load_config()
    history = load_history()
    entry = next((h for h in history if h.get("issue") == issue and h["status"] == "pending"), None)
    if not entry:
        log.info("No video waiting for approval on issue #%s", issue)
        return
    tz = ZoneInfo(cfg["timezone"])
    day = date.fromisoformat(entry["date"])
    publish_at = random_publish_time(day, tz, cfg["min_lead_minutes"], random.Random())
    if publish_at is None:
        entry["status"] = "expired"
        save_history(history)
        review.comment_and_close(issue, f"⌛ Too late to publish on {day} – the video stays private. "
                                        "You can still publish it by hand in YouTube Studio.", "expired")
        return
    youtube.schedule(entry["video_id"], publish_at, cfg)
    entry["status"], entry["publish_at"] = "scheduled", publish_at.isoformat()
    save_history(history)
    review.comment_and_close(issue, f"✅ Approved – goes live **{publish_at:%a %d %b %Y, %I:%M %p %Z}**.", "approved")


def reject(issue: int) -> None:
    cfg = load_config()
    history = load_history()
    entry = next((h for h in history if h.get("issue") == issue and h["status"] in ACTIVE), None)
    if not entry:
        log.info("No pending/scheduled video for issue #%s", issue)
        return
    try:
        youtube.delete(entry["video_id"])
    except Exception as e:  # already deleted by hand, etc.
        log.warning("Delete failed (continuing): %s", e)
    entry["status"] = "rejected"
    save_history(history)
    review.comment_and_close(issue, "🗑️ Video deleted. Generating a replacement for the same day…", "rejected")

    day = date.fromisoformat(entry["date"])
    tz = ZoneInfo(cfg["timezone"])
    if datetime.now(tz) + timedelta(minutes=cfg["min_lead_minutes"]) < datetime.combine(day, time(23, 45), tz):
        run(day, no_upload=False)
    else:
        log.info("Too late to replace the video for %s.", day)


def main() -> None:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--date", type=date.fromisoformat)
    r.add_argument("--no-upload", action="store_true")
    r.add_argument("--force", action="store_true")
    for name in ("approve", "reject"):
        sub.add_parser(name).add_argument("--issue", type=int, required=True)
    a = p.parse_args()
    if a.cmd == "run":
        run(a.date, a.no_upload, a.force)
    elif a.cmd == "approve":
        approve(a.issue)
    else:
        reject(a.issue)


if __name__ == "__main__":
    main()
