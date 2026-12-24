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


def random_publish_time(day: date, tz: ZoneInfo, min_lead_min: int, rng: random.Random,
                        window: tuple[str, str] = ("00:00", "23:45")) -> datetime | None:
    """Random moment on `day` within the publish window (local time), at least min_lead_min from now."""
    now = datetime.now(tz)
    w_start, w_end = (time.fromisoformat(x) for x in window)
    start = max(datetime.combine(day, w_start, tz), now + timedelta(minutes=min_lead_min))
    end = datetime.combine(day, w_end, tz)
    if start >= end:
        return None
    return start + timedelta(seconds=rng.uniform(0, (end - start).total_seconds()))


GENERIC_HASHTAGS = {"hi": ["Shorts", "IndianHistory"], "en": ["Shorts", "IndianHistory"]}


def youtube_title(fact: Fact) -> str:
    t = fact.title.strip()
    if fact.title_en and len(t) + 3 + len(fact.title_en) <= 100:
        t = f"{t} | {fact.title_en}"
    return t[:100]


def hashtags_for(fact: Fact, lang: str) -> list[str]:
    """3-5 hashtags in total (YouTube ignores all of them if there are more than 15)."""
    return list(dict.fromkeys([*GENERIC_HASHTAGS[lang], *fact.hashtags]))[:5]


def build_tags(fact: Fact, cfg: dict) -> list[str]:
    tags, total = [], 0
    for t in [*fact.search_tags, fact.article, fact.title_en, *cfg["youtube"]["tags"]]:
        t = t.replace("<", "").replace(">", "").strip()
        if t and t.lower() not in {x.lower() for x in tags} and total + len(t) + 3 <= 480:
            tags.append(t)
            total += len(t) + 3   # YouTube counts quotes/commas toward its 500-char limit
    return tags


def build_description(fact: Fact, images, lang: str) -> str:
    src_label = "स्रोत / Source" if lang == "hi" else "Source"
    img_label = "चित्र / Images" if lang == "hi" else "Images"
    lines = [fact.title + (f" | {fact.title_en}" if fact.title_en else ""), "", fact.narration, "",
             f"📖 {src_label} – Wikipedia: “{fact.article}” (revision {fact.revid})",
             fact.permalink, f"Quote: “{fact.quote}”", ""]
    if images:
        lines.append(f"🖼️ {img_label} – Wikimedia Commons:")
        lines += [f"• {i.file.removeprefix('File:')} – {i.artist} ({i.license}) {i.page}" for i in images]
        lines.append("")
    lines.append("Text adapted from Wikipedia (CC BY-SA 4.0). Voice-over is AI-generated.")
    lines.append(" ".join(f"#{h}" for h in hashtags_for(fact, lang)))
    return "\n".join(lines)


def english_description(fact: Fact) -> str:
    return "\n".join([fact.title_en, "", " ".join(fact.subtitles_en), "",
                      f"Source – Wikipedia: “{fact.article}” (revision {fact.revid})",
                      fact.permalink, f"“{fact.quote}”", "",
                      "Text adapted from Wikipedia (CC BY-SA 4.0). Voice-over is AI-generated.",
                      "#Shorts #IndianHistory"])


def issue_body(fact: Fact, video_id: str | None, target: date, publish_at: datetime | None, images) -> str:
    links = (f"▶️ Preview: https://youtu.be/{video_id}  ·  ✏️ Studio: https://studio.youtube.com/video/{video_id}/edit"
             if video_id else "_(dry run – not uploaded)_")
    caps = "\n".join(f"{n}. {c}" for n, c in enumerate(fact.captions, 1))
    subs = "\n".join(f"- {x}" for x in fact.subtitles_en) or "- (none)"
    warn = ""
    if fact.warnings:
        warn = ("\n> [!WARNING]\n> **AI fact-checker: these points are NOT stated in the quote – check them before approving:**\n"
                + "\n".join(f"> - {w}" for w in fact.warnings) + "\n")
    else:
        warn = "\n✅ AI fact-checker: every claim in the script is supported by the quote.\n"
    imgs = "\n".join(f"- [{i.file}]({i.page}) – {i.artist} ({i.license})" for i in images) or "- (none – gradient background)"
    if publish_at:
        head = f"**Goes live automatically: {publish_at:%a %d %b %Y, %I:%M %p %Z}**"
        foot = ("✅ Looks right? Nothing to do – it publishes automatically at the time above "
                "(or comment **`/approve`** to confirm).\n"
                "❌ Comment **`/reject`** before then → this video is deleted and a replacement is generated for the same day.\n"
                "🚀 Comment **`/publish`** → it goes public right now.")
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

**English title:** {fact.title_en}

**English subtitles:**
{subs}

### Images
{imgs}

---
{foot}
"""


def run(target: date | None, no_upload: bool, force: bool = False) -> int | None:
    cfg = load_config()
    lang = cfg["language"]
    check_text_shaping(lang)
    tz = ZoneInfo(cfg["timezone"])
    target = target or (datetime.now(tz).date() + timedelta(days=1))
    if not no_upload:
        sweep()
    history = load_history()
    if not force and not no_upload and any(h["date"] == str(target) and h["status"] in ACTIVE + ("published",) for h in history):
        log.info("A video already exists for %s – nothing to do.", target)
        return None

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
        if len(images) >= 1:
            break
        log.info("No usable image for this fact – trying another one")
        fact = None
    if fact is None:
        raise RuntimeError("Could not produce a fact with good narration length and images.")

    video = work / "video.mp4"
    render(images=[i.path for i in images], title=fact.title, captions=fact.captions,
           year_label=fact.year_label, era=fact.era, article=fact.article, narration_audio=audio,
           audio_dur=dur, out=video, cfg=cfg, lang=lang, seed=rng.randint(0, 10**6),
           subtitles=fact.subtitles_en if lang != "en" else None)

    auto = cfg.get("review_mode", "approve") == "auto"
    window = tuple(cfg.get("publish_window", ["00:00", "23:45"]))
    publish_at = random_publish_time(target, tz, cfg["min_lead_minutes"], rng, window) if auto else None
    if auto and publish_at is None:
        raise SystemExit(f"No time left on {target} to schedule a video.")
    title = youtube_title(fact)
    desc = build_description(fact, images, lang)
    tags = build_tags(fact, cfg)
    localizations = {"en": {"title": fact.title_en, "description": english_description(fact)}} \
        if fact.title_en and lang != "en" else None
    (work / "metadata.json").write_text(json.dumps({
        "title": title, "description": desc, "tags": tags, "publish_at": publish_at.isoformat() if publish_at else None,
        "fact": {k: v for k, v in fact.__dict__.items() if k != "image_titles"},  # includes warnings
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    if no_upload:
        log.info("Dry run complete → %s", video)
        return None

    video_id = youtube.upload(video, title, desc, tags, publish_at, cfg, lang, localizations)
    if cfg["youtube"].get("playlists", True):
        try:
            from .render import UI
            pl = f"{UI[lang]['eras'].get(fact.era, fact.era)} | {UI['en']['eras'].get(fact.era, fact.era)}"
            youtube.add_to_playlist(video_id, pl, f"Daily verified facts – {UI['en']['eras'].get(fact.era, '')}. Source: Wikipedia.")
        except Exception as e:  # playlists are a bonus; never fail the run on them
            log.warning("Playlist step failed: %s", e)
    issue = review.open_issue(f"Review {target}: {fact.title}", issue_body(fact, video_id, target, publish_at, images))
    history.append({
        "date": str(target), "status": "scheduled" if publish_at else "pending", "video_id": video_id,
        "issue": issue, "publish_at": publish_at.isoformat() if publish_at else None, "article": fact.article, "revid": fact.revid,
        "quote": fact.quote, "title": fact.title, "passage_hash": fact.passage_hash,
    })
    save_history(history)
    return issue


def approve(issue: int) -> None:
    cfg = load_config()
    history = load_history()
    entry = next((h for h in history if h.get("issue") == issue and h["status"] in ACTIVE), None)
    if not entry:
        log.info("No video waiting for approval on issue #%s", issue)
        return
    if entry["status"] == "scheduled":
        when = datetime.fromisoformat(entry["publish_at"])
        review.comment_and_close(issue, f"✅ Confirmed – goes live **{when:%a %d %b %Y, %I:%M %p %Z}**.", "approved")
        return
    tz = ZoneInfo(cfg["timezone"])
    day = date.fromisoformat(entry["date"])
    publish_at = random_publish_time(day, tz, cfg["min_lead_minutes"], random.Random(),
                                     tuple(cfg.get("publish_window", ["00:00", "23:45"])))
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


def publish_now(issue: int) -> None:
    history = load_history()
    entry = next((h for h in history if h.get("issue") == issue and h["status"] in ACTIVE), None)
    if not entry:
        log.info("No pending/scheduled video for issue #%s", issue)
        return
    cfg = load_config()
    try:
        youtube.publish_now(entry["video_id"], cfg)
    except Exception as e:
        review.comment(issue, f"⚠️ Could not publish: {e}")
        raise
    entry["status"] = "published"
    entry["publish_at"] = datetime.now(ZoneInfo(cfg["timezone"])).isoformat()
    save_history(history)
    review.comment_and_close(issue, f"📺 Published now: https://youtu.be/{entry['video_id']}", "published")


def sweep() -> None:
    """Default-approve undecided videos and tidy up issues of videos that are already live."""
    cfg = load_config()
    tz = ZoneInfo(cfg["timezone"])
    now = datetime.now(tz)
    history = load_history()
    window = tuple(cfg.get("publish_window", ["00:00", "23:45"]))
    changed = False
    for h in history:
        day = date.fromisoformat(h["date"])
        if h["status"] == "pending" and cfg.get("review_mode", "auto") == "auto":
            publish_at = random_publish_time(day, tz, cfg["min_lead_minutes"], random.Random(), window)
            if publish_at is None:
                if day < now.date():
                    h["status"] = "expired"
                    changed = True
                    if h.get("issue"):
                        review.comment_and_close(h["issue"], "⌛ Its day has passed – the video stays private.", "expired")
                continue
            try:
                youtube.schedule(h["video_id"], publish_at, cfg)
            except Exception as e:
                log.warning("Could not auto-schedule %s: %s", h["video_id"], e)
                continue
            h["status"], h["publish_at"] = "scheduled", publish_at.isoformat()
            changed = True
            if h.get("issue"):
                review.comment(h["issue"], f"⏰ No decision yet – **auto-approved**: goes live **{publish_at:%a %d %b %Y, %I:%M %p %Z}**.\n"
                                           "Comment `/reject` before then to cancel it and get a replacement.")
        elif h["status"] == "scheduled" and h.get("publish_at") and datetime.fromisoformat(h["publish_at"]) < now:
            h["status"] = "published"
            changed = True
            if h.get("issue"):
                try:
                    review.comment_and_close(h["issue"], f"📺 Published: https://youtu.be/{h['video_id']}", "published")
                except Exception as e:   # issue may already be closed by /approve
                    log.info("Issue #%s not updated: %s", h["issue"], e)
    if changed:
        save_history(history)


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
        new_issue = run(day, no_upload=False)
        if new_issue:
            review.comment(issue, f"➡️ Replacement ready for review: #{new_issue}")
    else:
        log.info("Too late to replace the video for %s.", day)


def main() -> None:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--date", type=date.fromisoformat)
    r.add_argument("--no-upload", action="store_true")
    r.add_argument("--force", action="store_true")
    for name in ("approve", "reject", "publish"):
        sub.add_parser(name).add_argument("--issue", type=int, required=True)
    a = p.parse_args()
    if a.cmd == "run":
        run(a.date, a.no_upload, a.force)
    elif a.cmd == "approve":
        approve(a.issue)
    elif a.cmd == "publish":
        publish_now(a.issue)
    else:
        reject(a.issue)


if __name__ == "__main__":
    main()
