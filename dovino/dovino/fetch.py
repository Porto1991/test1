"""Step 1-2 of the brief: keep the source, check it daily, cheaply.

- Conditional GET with ETag / Last-Modified (304 = nothing to do).
- If the PDF URL breaks, rediscover it from the page that links it.
- Low frequency, honest User-Agent, robots.txt respected.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.robotparser
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests

UA = "DovinoBot/0.1 (prototype; daily wine-list check)"
TIMEOUT = 30


@dataclass
class FetchResult:
    status: str            # "new" | "unchanged" | "error" | "blocked_robots"
    url: str
    body: bytes | None = None
    etag: str | None = None
    last_modified: str | None = None
    sha256: str | None = None
    error: str | None = None


_robots: dict[str, urllib.robotparser.RobotFileParser] = {}


def allowed_by_robots(url: str) -> bool:
    p = urlparse(url)
    base = f"{p.scheme}://{p.netloc}"
    rp = _robots.get(base)
    if rp is None:
        rp = urllib.robotparser.RobotFileParser()
        try:
            r = requests.get(base + "/robots.txt", headers={"User-Agent": UA}, timeout=TIMEOUT)
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
        except requests.RequestException:
            rp.parse([])
        _robots[base] = rp
    return rp.can_fetch(UA, url)


def fetch(url: str, prev: dict | None, ignore_robots: bool = False) -> FetchResult:
    # ignore_robots is a per-source exception set explicitly in sources.json,
    # never a global switch: every other source still obeys robots.txt.
    if not ignore_robots and not allowed_by_robots(url):
        return FetchResult("blocked_robots", url)
    headers = {"User-Agent": UA}
    if prev:
        if prev.get("etag"):
            headers["If-None-Match"] = prev["etag"]
        if prev.get("last_modified"):
            headers["If-Modified-Since"] = prev["last_modified"]
    try:
        r = requests.get(url, headers=headers, timeout=TIMEOUT)
    except requests.RequestException as e:
        return FetchResult("error", url, error=str(e))
    if r.status_code == 304:
        return FetchResult("unchanged", url, etag=prev.get("etag"), last_modified=prev.get("last_modified"),
                           sha256=prev.get("sha256"))
    if r.status_code != 200:
        return FetchResult("error", url, error=f"HTTP {r.status_code}")
    sha = hashlib.sha256(r.content).hexdigest()
    status = "unchanged" if prev and prev.get("sha256") == sha else "new"
    return FetchResult(status, url, r.content, r.headers.get("ETag"), r.headers.get("Last-Modified"), sha)


def rediscover_pdf(page_url: str, pattern: str) -> str | None:
    """The file was renamed: find the new link on the page that points to it."""
    try:
        r = requests.get(page_url, headers={"User-Agent": UA}, timeout=TIMEOUT)
    except requests.RequestException:
        return None
    rx = re.compile(pattern, re.I)
    for href in re.findall(r'href="([^"]+)"', r.text, re.I):
        if not rx.search(href):
            continue
        m = re.search(r"drive\.google\.com/file/d/([-\w]{20,})", href)
        if m:   # Google Drive viewer link -> direct download
            return f"https://drive.google.com/uc?export=download&id={m.group(1)}"
        if ".pdf" in href.lower():
            return urljoin(page_url, href)
    return None


class StateStore:
    """Per-source fetch state + last valid rows, as JSON files in data/."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def _p(self, vid: str, kind: str) -> Path:
        return self.root / f"{vid}.{kind}.json"

    def load(self, vid: str, kind: str):
        p = self._p(vid, kind)
        return json.loads(p.read_text()) if p.exists() else None

    def save(self, vid: str, kind: str, obj) -> None:
        self._p(vid, kind).write_text(json.dumps(obj, ensure_ascii=False, indent=1))


def polite_sleep(seconds: float = 2.0) -> None:
    time.sleep(seconds)
