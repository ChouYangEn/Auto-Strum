"""Update check: is there a newer KaraStrum release on GitHub? Standard library only.

The one request (docs/security.md "檢查更新"):

    GET https://api.github.com/repos/ChouYangEn/KaraStrum/releases/latest
        User-Agent: KaraStrum-update-check
        Accept: application/vnd.github+json

(a prerelease build - e.g. 0.3.0-beta.1 - asks for .../releases?per_page=20 instead, to see prereleases too).
Nothing else is sent: no version, no id, no library data, no cookie. The answer is read for the tag, the
release page and the installer / .sha256 asset links; nothing is downloaded or installed - the user clicks
the link, downloads KaraStrum-Setup-<version>.exe and runs it (it upgrades in place, same AppId).

When:
- automatically at most once per 24 h, in a background thread at server start (the launcher starts the
  server), only in the installed version and only while settings.json "update_check" is not false
  (default on; KARASTRUM_UPDATE_CHECK=0 also turns it off). A development checkout never checks by itself.
- on demand: the 檢查更新 button of the settings page (POST /api/update/check), also when the automatic
  check is off - pressing the button is the user's request.
A check times out after TIMEOUT seconds; offline, rate-limited (HTTP 403/429), 404 (no release yet) or a
malformed answer are recorded quietly and never raise. The last result and the dismissed version are kept
in %LOCALAPPDATA%\\KaraStrum\\update.json (installed version; in memory only in a development checkout).
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__, paths

REPO = "ChouYangEn/KaraStrum"
API = f"https://api.github.com/repos/{REPO}/releases"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
USER_AGENT = "KaraStrum-update-check"
TIMEOUT = 5.0                 # seconds for the whole request
INTERVAL = 24 * 3600          # automatic checks at most this often
MAX_BYTES = 1 << 20
STATE_FILE = "update.json"    # in paths.local_dir() (installed version)
SETTING = "update_check"      # settings.json: false turns the automatic check off
ASSET_RX = re.compile(r"KaraStrum-Setup-[0-9A-Za-z][0-9A-Za-z.+-]{0,40}\.exe")
SEMVER_RX = re.compile(r"[vV]?(\d{1,6})(?:\.(\d{1,6}))?(?:\.(\d{1,6}))?(?:-([0-9A-Za-z.-]{1,40}))?(?:\+[0-9A-Za-z.-]{0,40})?")

_LOCK = threading.Lock()
_MEMORY: dict = {}            # development checkout: the state lives here only


# ------------------------------------------------------------------ versions

def parse_version(s) -> tuple | None:
    """'v1.2.3-beta.1' -> (1, 2, 3, ('beta', 1)); '0.2' -> (0, 2, 0, ()); None when it is not a version.
    A leading v is ignored, build metadata (+...) too."""
    if not isinstance(s, str):
        return None
    m = SEMVER_RX.fullmatch(s.strip())
    if not m:
        return None
    pre = tuple(int(x) if x.isdigit() else x for x in m.group(4).split(".")) if m.group(4) else ()
    return int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0), pre


def _pre_key(pre: tuple) -> tuple:
    # semver: a release sorts after its prereleases; numeric identifiers sort before alphanumeric ones
    if not pre:
        return (1,)
    return (0,) + tuple((0, x, "") if isinstance(x, int) else (1, 0, x) for x in pre)


def version_key(s) -> tuple | None:
    v = parse_version(s)
    return None if v is None else (v[0], v[1], v[2], _pre_key(v[3]))


def is_prerelease(s) -> bool:
    v = parse_version(s)
    return bool(v and v[3])


def newer(a, b) -> bool:
    """True when version a is newer than version b (False when either is not a version)."""
    ka, kb = version_key(a), version_key(b)
    return ka is not None and kb is not None and ka > kb


# ------------------------------------------------------------------ the answer

def _asset(release: dict, name_ok) -> dict | None:
    for a in release.get("assets") or []:
        if not isinstance(a, dict):
            continue
        name, url = a.get("name"), a.get("browser_download_url")
        if (isinstance(name, str) and name_ok(name) and isinstance(url, str)
                and url.startswith(f"https://github.com/{REPO}/releases/download/") and len(url) < 400):
            size = a.get("size")
            return {"name": name, "url": url, "size": size if isinstance(size, int) and size >= 0 else None}
    return None


def summarize(release: dict) -> dict:
    """The parts of a GitHub release the pages show; every link is checked to point into this repository."""
    tag = str(release.get("tag_name") or "")[:60]
    page = release.get("html_url")
    if not (isinstance(page, str) and page.startswith(f"https://github.com/{REPO}/releases/") and len(page) < 400):
        page = RELEASES_PAGE
    installer = _asset(release, lambda n: bool(ASSET_RX.fullmatch(n)))
    sha = _asset(release, lambda n: installer is not None and n == installer["name"] + ".sha256") if installer else None
    body = release.get("body")
    pub = release.get("published_at")
    return {"latest": tag.lstrip("vV") or None, "tag": tag or None, "url": page, "notes_url": page,
            "name": str(release.get("name") or "")[:120] or None,
            "notes": body[:2000] if isinstance(body, str) else "",
            "published": pub if isinstance(pub, str) and len(pub) <= 40 else None,
            "installer": installer, "sha256": sha}


def pick_release(releases, current: str = __version__) -> dict | None:
    """The newest usable release of a GitHub answer (one release or a list): drafts never; prereleases only
    when the running version is itself a prerelease; tags that are not versions are ignored."""
    if isinstance(releases, dict):
        releases = [releases]
    if not isinstance(releases, list):
        return None
    want_pre = is_prerelease(current)
    best, best_key = None, None
    for r in releases:
        if not isinstance(r, dict) or r.get("draft") is True:
            continue
        tag = r.get("tag_name")
        k = version_key(tag)
        if k is None:
            continue
        if (r.get("prerelease") is True or is_prerelease(tag)) and not want_pre:
            continue
        if best_key is None or k > best_key:
            best, best_key = r, k
    return best


def fetch(current: str = __version__, timeout: float = TIMEOUT, opener=None) -> dict:
    """Ask GitHub once. Returns {"status": "ok"|"none"|"error", "error": None|"offline"|"timeout"|
    "rate_limited"|"bad_response"|"http_<code>", + summarize() fields when ok}. Never raises."""
    opener = opener or urllib.request.urlopen
    url = f"{API}?per_page=20" if is_prerelease(current) else f"{API}/latest"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    try:
        with opener(req, timeout=timeout) as r:
            raw = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:  # the repository has no (non-draft, non-prerelease) release yet
            return {"status": "none", "error": None}
        if e.code in (403, 429):
            return {"status": "error", "error": "rate_limited"}
        return {"status": "error", "error": f"http_{e.code}"}
    except TimeoutError:
        return {"status": "error", "error": "timeout"}
    except urllib.error.URLError as e:
        return {"status": "error", "error": "timeout" if isinstance(e.reason, TimeoutError) else "offline"}
    except (OSError, ValueError):
        return {"status": "error", "error": "offline"}
    except Exception:  # noqa: BLE001 - an update check must never break anything
        return {"status": "error", "error": "offline"}
    if len(raw) > MAX_BYTES:
        return {"status": "error", "error": "bad_response"}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {"status": "error", "error": "bad_response"}
    if data in ({}, [], None):
        return {"status": "none", "error": None}
    if not isinstance(data, (dict, list)):
        return {"status": "error", "error": "bad_response"}
    rel = pick_release(data, current)
    if rel is None:
        if isinstance(data, dict) and "tag_name" not in data:
            return {"status": "error", "error": "bad_response"}
        return {"status": "none", "error": None}
    return {"status": "ok", "error": None, **summarize(rel)}


# ------------------------------------------------------------------ settings and state

def auto_enabled() -> bool:
    """The automatic check is on: settings.json "update_check" is not false and KARASTRUM_UPDATE_CHECK != 0."""
    env = (paths.getenv("KARASTRUM_UPDATE_CHECK") or "").strip().lower()
    if env in ("0", "false", "no", "off"):
        return False
    return paths.load_settings().get(SETTING) is not False


def set_auto(on: bool) -> bool:
    from . import setup_api  # settings.json has one writer (migrate-aware, atomic)
    setup_api.save_settings(**{SETTING: bool(on)})
    return auto_enabled()


def state_path() -> Path | None:
    """update.json in the program data folder (installed version), None in a development checkout."""
    return paths.local_dir() / STATE_FILE if paths.is_installed() else None


def load_state() -> dict:
    p = state_path()
    if p is None:
        return dict(_MEMORY)
    try:
        v = json.loads(p.read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(st: dict) -> None:
    p = state_path()
    if p is None:
        _MEMORY.clear()
        _MEMORY.update(st)
        return
    from . import migrate
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        migrate.write_json("update", p, st)
    except (OSError, migrate.NewerSchema):
        pass  # never let the update check break anything (a newer update.json is left alone)


def due(st: dict, now: float | None = None) -> bool:
    """24 h since the last attempt (or never; or the clock went back)."""
    now = time.time() if now is None else now
    last = st.get("checked")
    return not isinstance(last, (int, float)) or now - last >= INTERVAL or last > now + 60


def check(force: bool = False, now: float | None = None, opener=None, current: str = __version__) -> dict:
    """Check (force: the button; else only when automatic checks are on and due) and return status()."""
    with _LOCK:
        st = load_state()
        if not force and (not paths.is_installed() or not auto_enabled() or not due(st, now)):
            return status(st, current)
        res = fetch(current, opener=opener)
        st["checked"] = time.time() if now is None else now
        st["status"], st["error"] = res["status"], res["error"]
        if res["status"] == "ok":
            st["release"] = {k: v for k, v in res.items() if k not in ("status", "error")}
        elif res["status"] == "none":
            st["release"] = None
        # an error keeps the last known release (offline for a day does not hide a known update)
        save_state(st)
        return status(st, current)


def dismiss(version: str, current: str = __version__) -> dict:
    """Do not show the home page banner again for this version (a newer one shows it again)."""
    if parse_version(version) is None:
        raise ValueError("版本格式不正確")
    with _LOCK:
        st = load_state()
        st["dismissed"] = version.strip().lstrip("vV")[:40]
        save_state(st)
        return status(st, current)


def status(st: dict | None = None, current: str = __version__) -> dict:
    """What the pages show (no network): GET /api/update."""
    st = load_state() if st is None else st
    rel = st.get("release") if isinstance(st.get("release"), dict) else None
    latest = rel.get("latest") if rel else None
    is_new = bool(latest) and newer(latest, current)
    dismissed = st.get("dismissed") if isinstance(st.get("dismissed"), str) else None
    checked = st.get("checked") if isinstance(st.get("checked"), (int, float)) else None
    return {
        "current": current, "installed": paths.is_installed(),
        "auto": paths.is_installed() and auto_enabled(), "enabled": auto_enabled(),
        "checked": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(checked)) if checked else None,
        "status": st.get("status") if st.get("status") in ("ok", "none", "error") else None,
        "error": st.get("error") if isinstance(st.get("error"), str) else None,
        "latest": latest, "newer": is_new,
        "url": rel.get("url") if rel else None, "notes_url": rel.get("notes_url") if rel else None,
        "name": rel.get("name") if rel else None, "notes": rel.get("notes", "") if rel else "",
        "published": rel.get("published") if rel else None,
        "installer": rel.get("installer") if rel else None, "sha256": rel.get("sha256") if rel else None,
        "dismissed": dismissed,
        "banner": is_new and (dismissed is None or newer(latest, dismissed)),
    }


def start_background(delay: float = 2.0) -> threading.Thread | None:
    """Server start: one automatic check in a daemon thread (installed version, setting on, 24 h passed).
    Never blocks the caller."""
    try:
        if not paths.is_installed() or not auto_enabled() or not due(load_state()):
            return None
    except Exception:  # noqa: BLE001
        return None

    def work():
        time.sleep(delay)
        try:
            check()
        except Exception:  # noqa: BLE001 - offline / anything: silent
            pass

    t = threading.Thread(target=work, name="update-check", daemon=True)
    t.start()
    return t
