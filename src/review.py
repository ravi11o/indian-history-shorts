"""Review queue as GitHub Issues (GitHub e-mails you each one; comment /reject to cancel)."""
from __future__ import annotations

import os

from .common import http, log

API = "https://api.github.com"


def _enabled() -> bool:
    return bool(os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPOSITORY"))


def _s():
    s = http()
    s.headers.update({"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                      "Accept": "application/vnd.github+json"})
    return s


def open_issue(title: str, body: str) -> int | None:
    if not _enabled():
        log.info("GitHub not configured – skipping review issue.")
        return None
    repo = os.environ["GITHUB_REPOSITORY"]
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER") or repo.split("/")[0]
    # an @mention always notifies, even when the run was triggered by the owner's own comment
    body = f"@{owner} – new video ready for review.\n\n{body}"
    r = _s().post(f"{API}/repos/{repo}/issues", json={"title": title, "body": body, "labels": ["review"]}, timeout=30)
    r.raise_for_status()
    num = r.json()["number"]
    log.info("Opened review issue #%d", num)
    return num


def comment(number: int, text: str) -> None:
    if not _enabled():
        return
    repo = os.environ["GITHUB_REPOSITORY"]
    _s().post(f"{API}/repos/{repo}/issues/{number}/comments", json={"body": text}, timeout=30).raise_for_status()


def comment_and_close(number: int, text: str, label: str) -> None:
    if not _enabled():
        return
    repo = os.environ["GITHUB_REPOSITORY"]
    s = _s()
    s.post(f"{API}/repos/{repo}/issues/{number}/comments", json={"body": text}, timeout=30).raise_for_status()
    s.post(f"{API}/repos/{repo}/issues/{number}/labels", json={"labels": [label]}, timeout=30).raise_for_status()
    s.patch(f"{API}/repos/{repo}/issues/{number}", json={"state": "closed"}, timeout=30).raise_for_status()
