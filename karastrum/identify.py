"""Find the YouTube original of a local file (step 1 「使用本機檔案」): who/what is this song, then a
YouTube search the user picks from. Nothing is chosen automatically; when nothing fits, the local file is
simply analysed as it is.

Where the song name comes from, in order:
  1. AcoustID (optional, off by default): an audio *fingerprint* (not the audio) computed by Chromaprint's
     `fpcalc` is looked up at api.acoustid.org. Only used when the user set KARASTRUM_ACOUSTID_KEY (their own
     free key from acoustid.org; the service is free for non-commercial use) and fpcalc is installed
     (PATH or KARASTRUM_FPCALC). See docs/licensing.md for why Shazam is not used.
  2. The file's own tags (title / artist).
  3. The file name ("Artist - Title (Official MV).mp4" is cleaned up).

YouTube search uses yt-dlp's search extractor only (ytsearchN:, flat: no video pages are opened).
Standard library only (yt-dlp is imported lazily).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unicodedata
import urllib.parse
import urllib.request
from difflib import SequenceMatcher
from pathlib import Path

from .paths import getenv  # KARASTRUM_<X>, else the legacy AUTOSTRUM_<X>

YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
MAX_QUERY = 120
ACOUSTID_URL = "https://api.acoustid.org/v2/lookup"
ACOUSTID_MIN_SCORE = 0.5


# ------------------------------------------------------------------ query
def clean_query(q) -> str:
    """A search string safe to hand to yt-dlp: no control characters, one line, at most MAX_QUERY chars."""
    if not isinstance(q, str):
        return ""
    q = re.sub(r"[\x00-\x1f\x7f]", " ", q)
    q = re.sub(r"\s+", " ", q).strip()
    return q[:MAX_QUERY].strip()


def build_query(title: str | None, artist: str | None) -> str:
    parts = [p for p in (artist, title) if p]
    if artist and title and artist.lower() in title.lower():
        parts = [title]
    return clean_query(" ".join(parts))


# ------------------------------------------------------------------ AcoustID (optional)
def acoustid_config() -> tuple[str | None, str | None]:
    """(api key, fpcalc path) when the optional AcoustID lookup is set up, else (None, None)."""
    key = (getenv("KARASTRUM_ACOUSTID_KEY") or "").strip()
    if not key or not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", key):
        return None, None
    fp = (getenv("KARASTRUM_FPCALC") or "").strip() or shutil.which("fpcalc")
    if not fp or not Path(fp).is_file():
        return None, None
    return key, fp


def fingerprint(path: Path, fpcalc: str, timeout: float = 60) -> tuple[int, str]:
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    r = subprocess.run([fpcalc, "-json", "-length", "120", str(path)], capture_output=True, timeout=timeout,
                       stdin=subprocess.DEVNULL, **kw)
    if r.returncode != 0:
        raise RuntimeError("fpcalc failed")
    d = json.loads(r.stdout.decode("utf-8", "replace"))
    return int(round(float(d["duration"]))), str(d["fingerprint"])


def parse_acoustid(resp: dict) -> dict | None:
    """Best recording of an AcoustID lookup response -> {"title","artist","score"} (None below the threshold)."""
    if not isinstance(resp, dict) or resp.get("status") != "ok":
        return None
    best = None
    for res in resp.get("results") or []:
        score = float(res.get("score") or 0)
        for rec in res.get("recordings") or []:
            title = rec.get("title")
            if not isinstance(title, str) or not title.strip():
                continue
            artists = [a.get("name") for a in rec.get("artists") or [] if isinstance(a, dict) and a.get("name")]
            cand = {"title": title.strip()[:300], "artist": " & ".join(artists)[:300] or None, "score": round(score, 3)}
            if best is None or score > best["score"]:
                best = cand
            break  # the first recording of a result is enough
    return best if best and best["score"] >= ACOUSTID_MIN_SCORE else None


def acoustid_lookup(path: Path, key: str, fpcalc: str, timeout: float = 20, opener=None) -> dict | None:
    dur, fp = fingerprint(path, fpcalc)
    data = urllib.parse.urlencode({"client": key, "duration": dur, "fingerprint": fp, "meta": "recordings",
                                   "format": "json"}).encode()
    req = urllib.request.Request(ACOUSTID_URL, data=data, headers={"User-Agent": "KaraStrum"})
    with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
        return parse_acoustid(json.loads(r.read(1 << 20).decode("utf-8", "replace")))


# ------------------------------------------------------------------ YouTube search
def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    return re.sub(r"[\W_]+", " ", s).strip()


def title_similarity(query: str, title: str) -> float:
    """0..1: how much of the query shows up in the candidate title (word overlap and character ratio)."""
    q, t = _norm(query), _norm(title)
    if not q or not t:
        return 0.0
    qw, tw = set(q.split()), set(t.split())
    overlap = len(qw & tw) / len(qw) if qw else 0.0
    if not overlap and re.search(r"[^\x00-\x7f]", q):  # CJK titles have no spaces: compare characters
        qc, tc = set(q.replace(" ", "")), set(t.replace(" ", ""))
        overlap = len(qc & tc) / len(qc) if qc else 0.0
    return max(overlap, SequenceMatcher(None, q, t).ratio())


def duration_close(a, b) -> bool:
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or a <= 0 or b <= 0:
        return False
    return abs(a - b) <= max(3.0, 0.02 * a)


def _thumb(e: dict, vid: str) -> str:
    for t in reversed(e.get("thumbnails") or []):
        u = t.get("url") if isinstance(t, dict) else None
        if isinstance(u, str) and re.match(r"^https://i\d?\.ytimg\.com/", u):
            return u
    return f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"


def rank_candidates(entries, query: str, duration=None) -> list[dict]:
    """yt-dlp flat search entries -> [{"video_id","title","uploader","duration","thumbnail","url",
    "duration_match","score","best"}], best first; at most one is marked best (similar title + length)."""
    out = []
    for e in entries or []:
        if not isinstance(e, dict):
            continue
        vid = e.get("id")
        if not isinstance(vid, str) or not YT_ID_RE.match(vid):
            continue
        if e.get("live_status") in ("is_live", "is_upcoming"):
            continue
        title = str(e.get("title") or vid)[:300]
        dur = e.get("duration") if isinstance(e.get("duration"), (int, float)) else None
        dm = duration_close(duration, dur)
        sim = title_similarity(query, title)
        if isinstance(duration, (int, float)) and dur:
            dscore = 1.0 if dm else max(0.0, 1.0 - abs(dur - duration) / 60.0)
        else:
            dscore = 0.5
        out.append({"video_id": vid, "title": title,
                    "uploader": str(e.get("channel") or e.get("uploader") or "")[:200] or None,
                    "duration": dur, "thumbnail": _thumb(e, vid), "url": f"https://www.youtube.com/watch?v={vid}",
                    "duration_match": dm, "score": round(0.6 * sim + 0.4 * dscore, 3)})
    out.sort(key=lambda c: -c["score"])
    for c in out:
        c["best"] = False
    if out and out[0]["score"] >= 0.6 and (out[0]["duration_match"] or duration is None):
        out[0]["best"] = True
    return out


def youtube_search(query: str, n: int = 5, timeout: float = 30) -> list[dict]:
    """Flat yt-dlp search results (raw entries). Only the YouTube search extractor is enabled."""
    import yt_dlp

    q = clean_query(query)
    if not q:
        return []
    opts = {"quiet": True, "no_warnings": True, "noprogress": True, "skip_download": True,
            "extract_flat": True, "socket_timeout": timeout, "retries": 2,
            "allowed_extractors": [r"youtube:search"]}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{int(n)}:{q}", download=False)
    return list((info or {}).get("entries") or [])


# ------------------------------------------------------------------ all together
def identify(mp3: Path, meta: dict, query: str | None = None, search=None, acoustid=None, log=print) -> dict:
    """-> {"query","source","acoustid","candidates"} for meta.json's "youtube_match".
    query given (the user edited it) -> just search; else AcoustID (when set up) > tags > file name."""
    found = None
    source = "user" if query else None
    if not query:
        key, fp = acoustid_config() if acoustid is None else acoustid
        if key and fp:
            try:
                found = acoustid_lookup(mp3, key, fp)
                if found:
                    log(f"AcoustID：{found.get('artist') or '?'} - {found['title']}（相似度 {found['score']:.2f}）")
                else:
                    log("AcoustID 沒有找到相符的錄音")
            except Exception as e:  # noqa: BLE001 - optional service: fall back to tags / file name
                log(f"AcoustID 查詢失敗（{type(e).__name__}），改用檔案資訊")
        if found:
            query, source = build_query(found["title"], found.get("artist")), "acoustid"
        elif meta.get("tag_title"):
            query, source = build_query(meta.get("tag_title"), meta.get("tag_artist")), "tags"
        else:
            query, source = build_query(meta.get("title"), meta.get("uploader")), "filename"
    query = clean_query(query)
    entries = (search or youtube_search)(query) if query else []
    cands = rank_candidates(entries, query, meta.get("duration"))
    return {"query": query, "source": source, "acoustid": found, "candidates": cands}
