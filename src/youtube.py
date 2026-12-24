"""YouTube Data API v3: upload as private with a scheduled publish time; delete on reject."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from .common import env, log

SCOPES = ["https://www.googleapis.com/auth/youtube"]


def _client():
    creds = Credentials(
        token=None,
        refresh_token=env("YT_REFRESH_TOKEN"),
        client_id=env("YT_CLIENT_ID"),
        client_secret=env("YT_CLIENT_SECRET"),
        token_uri="https://oauth2.googleapis.com/token",
        scopes=SCOPES,
    )
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def _clean(s: str) -> str:
    return s.replace("<", "‹").replace(">", "›")  # YouTube rejects angle brackets


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def upload(video: Path, title: str, description: str, tags: list[str], publish_at: datetime | None,
           cfg: dict, lang: str, localizations: dict | None = None) -> str:
    """Upload as private. With publish_at, YouTube makes it public at that time; without, it stays private."""
    yt = _client()
    body = {
        "snippet": {
            "title": _clean(title)[:100],
            "description": _clean(description)[:4900],
            "tags": tags[:30],
            "categoryId": cfg["youtube"]["category_id"],
            "defaultLanguage": lang,
            "defaultAudioLanguage": lang,
        },
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": bool(cfg["youtube"]["contains_synthetic_media"]),
        },
    }
    if publish_at:
        body["status"]["publishAt"] = _utc(publish_at)
    parts = "snippet,status"
    if localizations:
        body["localizations"] = {k: {"title": _clean(v["title"])[:100], "description": _clean(v["description"])[:4900]}
                                 for k, v in localizations.items() if k != lang}
        parts += ",localizations"
    media = MediaFileUpload(str(video), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part=parts, body=body, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            log.info("Upload %d%%", int(status.progress() * 100))
    vid = resp["id"]
    st = resp.get("status", {})
    log.info("Uploaded video %s  privacy=%s publishAt=%s uploadStatus=%s",
             vid, st.get("privacyStatus"), st.get("publishAt"), st.get("uploadStatus"))
    if publish_at and not st.get("publishAt"):
        log.warning("YouTube did not keep the publish schedule. Your API project may still be "
                    "unverified (uploads locked to private) – see README 'Audit'.")
    return vid


def schedule(video_id: str, publish_at: datetime, cfg: dict) -> None:
    """Give an existing private video a publish time (used when you /approve it)."""
    yt = _client()
    items = yt.videos().list(part="status", id=video_id).execute().get("items", [])
    if not items:
        raise RuntimeError(f"Video {video_id} not found on YouTube")
    cur = items[0]["status"]
    # videos.update replaces the whole status object, so carry the existing values over
    status = {
        "privacyStatus": "private",
        "publishAt": _utc(publish_at),
        "selfDeclaredMadeForKids": False,
        "containsSyntheticMedia": bool(cfg["youtube"]["contains_synthetic_media"]),
        "embeddable": cur.get("embeddable", True),
        "license": cur.get("license", "youtube"),
        "publicStatsViewable": cur.get("publicStatsViewable", True),
    }
    resp = yt.videos().update(part="status", body={"id": video_id, "status": status}).execute()
    log.info("Scheduled %s for %s (YouTube says publishAt=%s)", video_id, status["publishAt"],
             resp.get("status", {}).get("publishAt"))
    if not resp.get("status", {}).get("publishAt"):
        raise RuntimeError("YouTube did not accept the publish time (project may be unverified – see README 'Audit').")


def publish_now(video_id: str, cfg: dict) -> str:
    """Make a video public immediately (clears any scheduled publish time). Returns the new privacy status."""
    yt = _client()
    items = yt.videos().list(part="status", id=video_id).execute().get("items", [])
    if not items:
        raise RuntimeError(f"Video {video_id} not found on YouTube")
    cur = items[0]["status"]
    status = {
        "privacyStatus": "public",
        "selfDeclaredMadeForKids": False,
        "containsSyntheticMedia": bool(cfg["youtube"]["contains_synthetic_media"]),
        "embeddable": cur.get("embeddable", True),
        "license": cur.get("license", "youtube"),
        "publicStatsViewable": cur.get("publicStatsViewable", True),
    }
    resp = yt.videos().update(part="status", body={"id": video_id, "status": status}).execute()
    privacy = resp.get("status", {}).get("privacyStatus")
    log.info("Publish now %s -> privacy=%s", video_id, privacy)
    if privacy != "public":
        raise RuntimeError(f"YouTube kept the video '{privacy}' – the API project may be unverified (see README 'Audit').")
    return privacy


def add_to_playlist(video_id: str, playlist_title: str, description: str = "") -> None:
    """Add the video to a public playlist with this title, creating the playlist if needed."""
    yt = _client()
    pid, page = None, None
    while pid is None:
        resp = yt.playlists().list(part="snippet", mine=True, maxResults=50, pageToken=page).execute()
        pid = next((p["id"] for p in resp.get("items", []) if p["snippet"]["title"] == playlist_title), None)
        page = resp.get("nextPageToken")
        if not page:
            break
    if pid is None:
        pid = yt.playlists().insert(part="snippet,status", body={
            "snippet": {"title": _clean(playlist_title)[:150], "description": _clean(description)[:4900]},
            "status": {"privacyStatus": "public"}}).execute()["id"]
        log.info("Created playlist '%s'", playlist_title)
    yt.playlistItems().insert(part="snippet", body={
        "snippet": {"playlistId": pid, "resourceId": {"kind": "youtube#video", "videoId": video_id}}}).execute()
    log.info("Added %s to playlist '%s'", video_id, playlist_title)


def delete(video_id: str) -> None:
    _client().videos().delete(id=video_id).execute()
    log.info("Deleted video %s", video_id)
