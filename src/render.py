"""Render a vertical 1080x1920 animated short: Ken Burns slides + animated captions + voice-over.

Frames are drawn with Pillow (using libraqm for correct Devanagari shaping) and piped to ffmpeg.
"""
from __future__ import annotations

import math
import os
import random
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, features

from .common import ASSETS, log

UI = {
    "hi": {
        "brand": "भारत का इतिहास", "source": "स्रोत", "follow": "रोज़ एक नया तथ्य",
        "eras": {"ancient": "प्राचीन भारत", "early_medieval": "पूर्व-मध्यकालीन भारत",
                 "medieval": "मध्यकालीन भारत", "mughal": "प्रारंभिक आधुनिक भारत",
                 "british": "औपनिवेशिक भारत", "world_wars": "विश्व युद्ध में भारतीय सेना",
                 "modern_military": "भारतीय सशस्त्र सेनाएँ", "peacekeeping": "संयुक्त राष्ट्र शांति मिशन",
                 "global_contributions": "विश्व को भारत का योगदान"},
    },
    "en": {
        "brand": "Indian History", "source": "Source", "follow": "A new fact every day",
        "eras": {"ancient": "Ancient India", "early_medieval": "Early Medieval India",
                 "medieval": "Medieval India", "mughal": "Early Modern India",
                 "british": "Colonial India", "world_wars": "Indian Army in the World Wars",
                 "modern_military": "Indian Armed Forces", "peacekeeping": "UN Peacekeeping",
                 "global_contributions": "India's Gift to the World"},
    },
}
SAFFRON = (255, 153, 51)
CREAM = (255, 244, 225)


def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    name = "Mukta-Bold.ttf" if bold else "Mukta-Medium.ttf"
    engine = ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC
    return ImageFont.truetype(str(ASSETS / "fonts" / name), size, layout_engine=engine)


def check_text_shaping(lang: str) -> None:
    if lang == "hi" and not features.check("raqm") and not os.environ.get("ALLOW_BASIC_LAYOUT"):
        raise SystemExit("Hindi needs libraqm for correct text shaping (apt install libraqm0 / brew install libraqm).")


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if draw.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def _text_box(text: str, size: int, max_w: int, fill=(255, 255, 255), box=(0, 0, 0, 170),
              accent=SAFFRON, pad=36) -> Image.Image:
    """Rounded translucent box with wrapped, centred text."""
    font = _font(size)
    tmp = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    lines = _wrap(tmp, text, font, max_w - 2 * pad)
    asc, desc = font.getmetrics()
    lh = int((asc + desc) * 1.12)
    w = max(int(tmp.textlength(l, font=font)) for l in lines) + 2 * pad
    h = lh * len(lines) + 2 * pad - int(lh * 0.12)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, w - 1, h - 1], radius=28, fill=box)
    d.rounded_rectangle([0, 0, 10, h - 1], radius=5, fill=accent + (255,))
    for i, line in enumerate(lines):
        lw = d.textlength(line, font=font)
        light = sum(fill[:3]) > 380
        d.text(((w - lw) / 2, pad + i * lh), line, font=font, fill=fill,
               stroke_width=2 if light else 0, stroke_fill=(0, 0, 0))
    return img


def _make_slide(src: Path | None, sw: int, sh: int, seed: int) -> Image.Image:
    """Slide canvas larger than the output so we can pan/zoom inside it."""
    if src is None:  # fallback: warm gradient
        base = Image.new("RGB", (sw, sh))
        d = ImageDraw.Draw(base)
        top, bot = (92, 26, 27), (20, 10, 30)
        for y in range(sh):
            t = y / sh
            d.line([(0, y), (sw, y)], fill=tuple(int(top[i] * (1 - t) + bot[i] * t) for i in range(3)))
        return base
    im = Image.open(src).convert("RGB")
    # background: cover + blur + darken
    scale = max(sw / im.width, sh / im.height)
    bg = im.resize((math.ceil(im.width * scale), math.ceil(im.height * scale)), Image.LANCZOS)
    bg = bg.crop(((bg.width - sw) // 2, (bg.height - sh) // 2, (bg.width - sw) // 2 + sw, (bg.height - sh) // 2 + sh))
    bg = bg.filter(ImageFilter.GaussianBlur(40)).point(lambda v: int(v * 0.45))
    # foreground: fit into the middle area
    fw, fh = int(sw * 0.92), int(sh * 0.56)
    fs = min(fw / im.width, fh / im.height)
    fg = im.resize((max(1, int(im.width * fs)), max(1, int(im.height * fs))), Image.LANCZOS)
    x, y = (sw - fg.width) // 2, int(sh * 0.40 - fg.height / 2)
    shadow = Image.new("RGBA", (fg.width + 60, fg.height + 60), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rectangle([30, 30, fg.width + 30, fg.height + 30], fill=(0, 0, 0, 200))
    shadow = shadow.filter(ImageFilter.GaussianBlur(18))
    bg.paste(shadow, (x - 30, y - 18), shadow)
    bg.paste(fg, (x, y))
    return bg


def _ff(args: list[str], timeout: int = 90, tries: int = 3) -> None:
    """Run an ffmpeg step; if it stalls (seen intermittently on macOS), kill it and retry."""
    for attempt in range(1, tries + 1):
        try:
            subprocess.run(["ffmpeg", "-nostdin", "-y", "-loglevel", "error", *args], check=True, timeout=timeout)
            return
        except subprocess.TimeoutExpired:
            log.warning("ffmpeg step stalled (attempt %d/%d) – retrying", attempt, tries)
    raise RuntimeError("ffmpeg step kept stalling: " + " ".join(args[-1:]))


def _ease(t: float) -> float:
    return 0.5 - 0.5 * math.cos(math.pi * max(0.0, min(1.0, t)))


def _subtitle_box(text: str, max_w: int) -> Image.Image:
    """Small English subtitle strip: white text on a soft dark band."""
    return _text_box(text, 40, max_w, fill=(255, 255, 255), box=(0, 0, 0, 150), accent=(0, 0, 0), pad=18)


def render(*, images: list[Path], title: str, captions: list[str], year_label: str, era: str,
           article: str, narration_audio: Path, audio_dur: float, out: Path, cfg: dict,
           lang: str, seed: int, subtitles: list[str] | None = None) -> float:
    check_text_shaping(lang)
    ui = UI[lang]
    W, H, FPS = cfg["video"]["width"], cfg["video"]["height"], cfg["video"]["fps"]
    lead, tail = 0.4, 1.4
    total = lead + audio_dur + tail
    n_frames = int(total * FPS)
    rng = random.Random(seed)

    # --- slides
    SW, SH = int(W * 1.18), int(H * 1.18)
    srcs = images or [None]
    slides = [_make_slide(p, SW, SH, seed + i) for i, p in enumerate(srcs)]
    seg = total / len(slides)
    moves = []
    for _ in slides:  # random zoom direction + pan target per slide
        zin = rng.random() < 0.6
        moves.append((1.0 if zin else 1.15, 1.15 if zin else 1.0, rng.uniform(-0.5, 0.5), rng.uniform(-0.5, 0.5)))

    def slide_frame(i: int, t_local: float) -> Image.Image:
        z0, z1, px, py = moves[i]
        p = _ease(t_local / seg)
        z = z0 + (z1 - z0) * p
        bw, bh = SW / z, SH / z
        cx = SW / 2 + px * (SW - bw) / 2 * p
        cy = SH / 2 + py * (SH - bh) / 2 * p
        return slides[i].resize((W, H), Image.BICUBIC, box=(cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2))

    # --- static overlay: top/bottom shading, era + year
    static = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(static)
    for y in range(360):
        d.line([(0, y), (W, y)], fill=(0, 0, 0, int(170 * (1 - y / 360))))
    for y in range(500):
        d.line([(0, H - y), (W, H - y)], fill=(0, 0, 0, int(200 * (1 - y / 500))))
    era_txt = ui["eras"].get(era, "") + (f"  •  {year_label}" if year_label else "")
    f_era = _font(46, bold=False)
    ew = d.textlength(era_txt, font=f_era)
    d.text(((W - ew) / 2, 100), era_txt, font=f_era, fill=CREAM, stroke_width=2, stroke_fill=(0, 0, 0))

    # --- title card and captions (timed)
    title_img = _text_box(title, 70, int(W * 0.88), fill=CREAM, box=(60, 15, 10, 215))
    cap_imgs = [_text_box(c, 62, int(W * 0.9)) for c in captions]
    weights = [max(len(c), 8) for c in captions]
    cap_times, t0 = [], lead
    for w in weights:
        d_ = audio_dur * w / sum(weights)
        cap_times.append((t0, t0 + d_))
        t0 += d_
    # English subtitles: one per narration sentence, timed by sentence length across the voice-over
    subtitles = subtitles or []
    sub_imgs = [_subtitle_box(s, int(W * 0.9)) for s in subtitles]
    sub_times, t0 = [], lead
    sw = [max(len(s), 10) for s in subtitles]
    for w in sw:
        d_ = audio_dur * w / sum(sw)
        sub_times.append((t0, t0 + d_))
        t0 += d_

    def place(frame: Image.Image, ov: Image.Image, cx: int, cy: int, alpha: float, rise: int = 30):
        if alpha <= 0:
            return
        ov2 = ov if alpha >= 1 else ov.copy()
        if alpha < 1:
            ov2.putalpha(ov.getchannel("A").point(lambda v: int(v * alpha)))
        frame.alpha_composite(ov2, (cx - ov.width // 2, int(cy - ov.height / 2 + (1 - alpha) * rise)))

    def fade(t: float, a: float, b: float, f: float = 0.25) -> float:
        if t < a or t > b:
            return 0.0
        return _ease(min((t - a) / f, (b - t) / f, 1.0))

    # --- pass 1: frames -> silent video (pipe has a single input, so ffmpeg can never stall on audio)
    silent = out.with_name("silent_" + out.name)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", str(silent)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)

    xfade = 0.6
    log.info("Rendering %d frames (%.1fs)…", n_frames, total)
    for fi in range(n_frames):
        t = fi / FPS
        si = min(int(t / seg), len(slides) - 1)
        frame = slide_frame(si, t - si * seg)
        if si + 1 < len(slides) and (si + 1) * seg - t < xfade:   # crossfade into next slide
            nxt = slide_frame(si + 1, 0.0)
            frame = Image.blend(frame, nxt, _ease(1 - ((si + 1) * seg - t) / xfade))
        frame = frame.convert("RGBA")
        frame.alpha_composite(static)
        place(frame, title_img, W // 2, int(H * 0.27), fade(t, 0.0, 2.6, 0.35))
        for img, (a, b) in zip(cap_imgs, cap_times):
            place(frame, img, W // 2, int(H * 0.72), fade(t, a, b))
        for img, (a, b) in zip(sub_imgs, sub_times):
            place(frame, img, W // 2, int(H * 0.85), fade(t, a, b, 0.12), rise=0)
        ImageDraw.Draw(frame).rectangle([0, 0, int(W * t / total), 9], fill=SAFFRON + (255,))
        proc.stdin.write(frame.convert("RGB").tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg (video) failed")

    # --- pass 2: soundtrack as WAV of exactly the video length (narration + optional music)
    #     Kept separate from the MP4 mux: ffmpeg 9.x can hang when apad/concat feed the mp4 muxer.
    vid_len = n_frames / FPS
    track = out.with_name("track.wav")
    music = sorted((ASSETS / "music").glob("*.mp3"))
    delay = int(lead * 1000)
    cmd = ["-i", str(narration_audio)]
    if music:
        cmd += ["-stream_loop", "-1", "-i", str(rng.choice(music))]
        vol = cfg["video"]["music_volume"]
        fc = (f"[0:a]aresample=48000,adelay={delay}:all=1,apad=whole_dur={vid_len:.3f}[n];"
              f"[1:a]aresample=48000,volume={vol},afade=t=in:d=1,afade=t=out:st={vid_len - 2:.2f}:d=2[m];"
              f"[n][m]amix=inputs=2:duration=first:normalize=0[a]")
    else:
        fc = f"[0:a]aresample=48000,adelay={delay}:all=1,apad=whole_dur={vid_len:.3f}[a]"
    cmd += ["-filter_complex", fc, "-map", "[a]", "-t", f"{vid_len:.3f}", "-c:a", "pcm_s16le", str(track)]
    _ff(cmd)

    # --- pass 3: encode audio, then mux by stream copy (no filters), web-optimised
    aac = out.with_name("track.m4a")
    _ff(["-i", str(track), "-ac", "2", "-c:a", "aac", "-b:a", "192k", str(aac)])  # stereo: ffmpeg 9.1 aac hangs on mono@192k
    _ff(["-i", str(silent), "-i", str(aac), "-map", "0:v", "-map", "1:a", "-c", "copy",
         "-movflags", "+faststart", str(out)])
    track.unlink()
    aac.unlink()
    silent.unlink()
    log.info("Video written: %s", out)
    return total
