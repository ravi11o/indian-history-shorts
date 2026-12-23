# Indian History Shorts – automated daily YouTube bot

Every night (00:05 IST) GitHub Actions:

1. picks a random passage from a curated list of ~195 English Wikipedia articles (Vedic period → 1947),
2. has Gemini (free tier) extract **one** fact, with a **verbatim quote** that the code checks really exists in the article, plus number-matching and an independent AI fact-check,
3. writes a Hindi script (20–40 s), voices it with a free neural Hindi voice (edge-tts),
4. animates freely-licensed Wikimedia Commons paintings/maps/photos (pan & zoom, captions, title card),
5. uploads it to YouTube as **private**, for the next day,
6. opens a **GitHub Issue** (GitHub e-mails it to you) with the quote, the Wikipedia link pinned to the exact revision, and a preview link.

**Nothing is published until you verify it:** comment `/approve` on the issue → it's scheduled for a random time on its day.
Comment `/reject` → the video is deleted and a new one is generated for you to review. Not approved in time → it stays private.
(Prefer hands-off? Set `review_mode: auto` in `config.yaml` – then it publishes unless you `/reject`.)

Cost: ₹0. No credit card needed anywhere.

---

## One-time setup (≈ 30 minutes)

### 1. GitHub repository
1. Create a GitHub account if needed, then a **new public repository** (public = unlimited free Actions minutes).
2. Push this folder to it:
   ```bash
   cd indian-history-shorts
   git init && git add . && git commit -m "Initial bot"
   git branch -M main
   git remote add origin https://github.com/<you>/<repo>.git
   git push -u origin main
   ```
   (Secrets are **not** in the code – they go in GitHub Secrets below. `client_secret*.json` is git-ignored.)

### 2. Gemini API key (free)
1. Go to <https://aistudio.google.com/apikey> → **Create API key** (no billing needed).
2. Save it as GitHub secret `GEMINI_API_KEY` (repo → Settings → Secrets and variables → Actions → New repository secret).
3. *(Optional backup)* free key from <https://console.groq.com/keys> → secret `GROQ_API_KEY`.

### 3. YouTube channel
Create the channel on your Google account and verify it with your phone (YouTube → Settings → Channel status and features).

### 4. Google Cloud project for YouTube uploads (free)
1. <https://console.cloud.google.com/> → **New project**.
2. **APIs & Services → Library →** enable **YouTube Data API v3**.
3. **APIs & Services → OAuth consent screen** (Google Auth Platform):
   - User type **External**, app name e.g. "History Shorts Uploader", your e-mail as support/developer contact.
   - **Audience → Publish app → "In production"**. ⚠️ If you leave it in *Testing*, the login expires every 7 days and the bot stops.
     (You'll see an "unverified app" warning when you log in – that's fine for your own use; click *Advanced → Go to app*.)
4. **Credentials → Create credentials → OAuth client ID → Desktop app** → download the JSON.
5. On your computer:
   ```bash
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements-setup.txt
   python scripts/get_refresh_token.py ~/Downloads/client_secret_XXXX.json
   ```
   Log in **with the account that owns the channel** and allow access. Copy the 3 printed values into GitHub secrets
   `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN`. Then delete the downloaded JSON.

### 5. Watch the repo
GitHub → your repo → **Watch → All Activity**, so every review issue is e-mailed to you.

### 6. Test
1. **Actions → Daily short → Run workflow**, tick **dry_run**. When it finishes, download the `short-…` artifact and watch the MP4.
2. Run it again **without** dry_run. Check YouTube Studio: the video should be *Scheduled*, and a review issue should open.

### ⚠️ Audit (check during the test)
Google has said that videos uploaded through API projects created after July 2020 are **locked to private** until the project
passes a free [compliance audit](https://support.google.com/youtube/contact/yt_api_form). Reports in late 2026 suggest this may have been relaxed.
After the test upload, open it in YouTube Studio: if it says *"Locked – private (unverified API)"*, submit that form
(describe: "personal channel, uploads one educational Short per day from my own automation"). It's free; approval takes days to weeks.
Until then the bot keeps working, but videos stay private.

---

## Daily life
- You get an e-mail each night: **"Review YYYY-MM-DD: <title>"** containing the quote + source link + preview link.
- Check the quote on Wikipedia and watch the preview, then comment `/approve` or `/reject` (only the repo owner's comments count).
- You have until the end of the video's day to approve; it is then scheduled at a random time in what's left of that day.
- If a run fails, GitHub e-mails you the failure; the next night's run continues normally.
- `data/history.json` records every fact used (never repeated). The daily commit also keeps GitHub's schedule from auto-disabling.

## Customising
| What | Where |
|---|---|
| Switch to English | `config.yaml` → `language: en` |
| Voice (Gemini narrator / Edge fallback) | `config.yaml` → `tts` |
| Narration speed (1.1–1.25×; captions & animation follow) | `config.yaml` → `tts.speed` |
| Approval required vs automatic | `config.yaml` → `review_mode` |
| Topics / eras | `data/topics.yaml` (any English Wikipedia article titles) |
| Background music | put royalty-free `.mp3` files in `assets/music/` (e.g. from YouTube Studio → Audio Library) |
| Publish time zone | `config.yaml` → `timezone` |

## Free services used
| Service | Used for | Account? |
|---|---|---|
| Wikipedia / Wikimedia Commons API | facts + images | no |
| Google AI Studio (Gemini) | fact extraction, Hindi script, fact-check | yes (free key) |
| Groq (optional) | backup LLM | yes (free key) |
| edge-tts (Microsoft Edge voices) | Hindi voice-over | no (unofficial endpoint – if it ever breaks, swap `src/tts.py` for Piper/Kokoro) |
| YouTube Data API v3 | upload + scheduling (10,000 units/day; one upload ≈ 1,600) | yes (Google Cloud project) |
| GitHub Actions | daily scheduler + review issues | yes |

## Licensing
Facts are adapted from Wikipedia (CC BY-SA 4.0) and images come from Wikimedia Commons (public domain / CC BY / CC BY-SA);
every video description credits the article revision and each image's author and licence automatically. Font: Mukta (SIL OFL).
Videos are marked as containing synthetic media (AI voice) as YouTube requires.

## Run locally (optional)
Needs `ffmpeg` and `libraqm` (`brew install ffmpeg libraqm` on macOS).
```bash
source .venv/bin/activate && pip install -r requirements.txt
export GEMINI_API_KEY=...
export DYLD_LIBRARY_PATH=/opt/homebrew/lib   # macOS only: lets Pillow find libraqm for Hindi text
python -m src.main run --no-upload      # → out/<date>/video.mp4
```
