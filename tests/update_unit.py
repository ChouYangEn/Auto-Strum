"""Unit tests for the update check (karastrum/update.py) and its API: no network (urlopen is replaced), ~2 s.

    python tests/update_unit.py [-v]

- version comparison table (semver: leading v, missing parts, prereleases, build metadata, garbage)
- which release counts: drafts never, prereleases only when the running version is one
- the request: exactly one GET to the releases API, User-Agent KaraStrum-update-check, nothing else sent
- answers: newer release with installer + .sha256 assets, links outside the repository refused, 404 (no
  release yet), empty answer, timeout, offline, malformed JSON, rate limit (403 / 429), other HTTP errors
- state: 24 h throttle, automatic check off (settings.json / KARASTRUM_UPDATE_CHECK=0) while the button still
  works, an error keeps the last known release, dismissed version hides the banner until a newer one,
  update.json / settings.json written with their schema versions, a development checkout writes nothing
  and never checks by itself, the background check never blocks
- API (server.py in this process, temp installed-mode folders): GET /api/update, POST /api/update/check,
  /dismiss, /settings, /api/about/check-update, same-site and argument checks
"""
from __future__ import annotations

import http.client
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

VERBOSE = "-v" in sys.argv
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and (VERBOSE or not cond) else ""))
    if not cond:
        fails.append(name)


# ---------------------------------------------------------------- no real network, ever
REAL_CALLS = []


def _forbidden(*a, **kw):
    REAL_CALLS.append(a)
    raise AssertionError("real network access in a unit test")


urllib.request.urlopen = _forbidden

TMP = Path(tempfile.mkdtemp(prefix="karastrum_update_"))
for k in list(os.environ):
    if k.startswith(("KARASTRUM_", "AUTOSTRUM_")):
        os.environ.pop(k)
os.environ["KARASTRUM_LOCAL"] = str(TMP / "local")
os.environ["KARASTRUM_LIBRARY"] = str(TMP / "library")
(TMP / "library").mkdir()

from karastrum import __version__, migrate, paths  # noqa: E402
from karastrum import update as U  # noqa: E402

REPO = "https://github.com/ChouYangEn/KaraStrum"


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class Opener:
    """Fake urlopen: records each request; answer = bytes | dict/list (JSON) | an exception to raise."""

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, req, timeout=None):
        self.calls.append((req, timeout))
        a = self.answer
        if isinstance(a, BaseException):
            raise a
        if isinstance(a, (dict, list)):
            a = json.dumps(a).encode()
        return Resp(a)


def http_error(code, headers=None):
    return urllib.error.HTTPError(U.API + "/latest", code, "x", headers or {}, io.BytesIO(b"{}"))


def release(tag, draft=False, pre=False, assets=True, page=None):
    v = tag.lstrip("v")
    a = [{"name": f"KaraStrum-Setup-{v}.exe", "size": 16_000_000,
          "browser_download_url": f"{REPO}/releases/download/{tag}/KaraStrum-Setup-{v}.exe"},
         {"name": f"KaraStrum-Setup-{v}.exe.sha256", "size": 90,
          "browser_download_url": f"{REPO}/releases/download/{tag}/KaraStrum-Setup-{v}.exe.sha256"}] if assets else []
    return {"tag_name": tag, "name": f"KaraStrum {v}", "draft": draft, "prerelease": pre, "assets": a,
            "html_url": page or f"{REPO}/releases/tag/{tag}", "body": "## 新功能\n- 很多", "published_at": "2027-01-01T00:00:00Z"}


# ---------------------------------------------------------------- versions
print("== version comparison")
TABLE = [  # (a, b, a newer than b)
    ("0.1.1", "0.1.0", True), ("0.2.0", "0.1.1", True), ("0.1.0", "0.1.1", False), ("0.1.0", "0.1.0", False),
    ("v0.2.0", "0.1.9", True), ("V0.2.0", "v0.2.0", False), ("0.10.0", "0.9.9", True), ("1.0.0", "0.99.99", True),
    ("0.2", "0.1.9", True), ("0.2.0", "0.2", False), ("1", "0.9", True),
    ("1.0.0", "1.0.0-rc.1", True), ("1.0.0-rc.1", "1.0.0", False), ("1.0.0-rc.2", "1.0.0-rc.1", True),
    ("1.0.0-beta", "1.0.0-alpha", True), ("1.0.0-alpha.1", "1.0.0-alpha", True), ("1.0.0-beta.11", "1.0.0-beta.2", True),
    ("1.0.0-rc.1", "1.0.0-beta.11", True), ("1.0.0-alpha.beta", "1.0.0-alpha.1", True), ("0.2.0-rc.1", "0.1.0", True),
    ("1.0.0+build.5", "1.0.0", False), ("1.0.0", "1.0.0+build.5", False),
    ("garbage", "0.1.0", False), ("0.1.0", "garbage", False), ("", "0.1.0", False), ("0.1.0.4", "0.1.0", False),
]
bad = [(a, b, want) for a, b, want in TABLE if U.newer(a, b) != want]
check(f"newer(): {len(TABLE)} pairs as semver says", not bad, str(bad))
check("parse_version: v prefix, missing parts, prerelease ids",
      U.parse_version("v1.2.3-beta.1") == (1, 2, 3, ("beta", 1)) and U.parse_version("0.2") == (0, 2, 0, ())
      and U.parse_version(None) is None and U.parse_version("x1.2") is None)
check("is_prerelease", U.is_prerelease("0.3.0-beta.1") and not U.is_prerelease("0.3.0") and not U.is_prerelease("v1.0.0+b1"))

print("== which release counts")
rels = [release("v0.9.0", draft=True), release("v0.5.0-beta.1", pre=True), release("v0.4.0"), release("v0.3.0"),
        release("nightly"), "junk", {"tag_name": None}]
check("drafts and prereleases ignored for a release build", U.pick_release(rels, "0.1.0")["tag_name"] == "v0.4.0")
check("a prerelease build also sees prereleases (never drafts)", U.pick_release(rels, "0.5.0-alpha")["tag_name"] == "v0.5.0-beta.1")
check("a tag without the prerelease flag but with -beta is still a prerelease",
      U.pick_release([release("v0.6.0-beta.2"), release("v0.4.0")], "0.1.0")["tag_name"] == "v0.4.0")
check("nothing usable -> None", U.pick_release([release("v1.0.0", draft=True), "x"], "0.1.0") is None
      and U.pick_release("nope", "0.1.0") is None)

# ---------------------------------------------------------------- the request and the answers
print("== fetch (mocked)")
op = Opener(release("v9.1.0"))
r = U.fetch("0.1.0", opener=op)
req, timeout = op.calls[0]
check("one request", len(op.calls) == 1)
check("GET .../releases/latest, no body", req.full_url == "https://api.github.com/repos/ChouYangEn/KaraStrum/releases/latest"
      and req.get_method() == "GET" and req.data is None, req.full_url)
hdrs = {k.lower(): v for k, v in req.header_items()}
check("only User-Agent KaraStrum-update-check + Accept are sent (no ids, no version, no cookies)",
      hdrs == {"user-agent": "KaraStrum-update-check", "accept": "application/vnd.github+json"}, str(hdrs))
check(f"timeout of a few seconds ({timeout})", timeout is not None and 0 < timeout <= 10)
check("newer release: status ok, version without v", r["status"] == "ok" and r["latest"] == "9.1.0" and r["tag"] == "v9.1.0")
check("installer + .sha256 asset links", r["installer"]["name"] == "KaraStrum-Setup-9.1.0.exe"
      and r["installer"]["url"].startswith(REPO + "/releases/download/") and r["sha256"]["name"] == "KaraStrum-Setup-9.1.0.exe.sha256")
check("release page = notes link", r["url"] == r["notes_url"] == REPO + "/releases/tag/v9.1.0")
op = Opener(release("v0.4.0"))
U.fetch("0.4.0-beta.1", opener=op)
check("a prerelease build asks for the release list", op.calls[0][0].full_url.endswith("/releases?per_page=20"))

evil = release("v9.0.0", page="https://evil.example/releases/tag/v9.0.0")
evil["assets"][0]["browser_download_url"] = "https://evil.example/KaraStrum-Setup-9.0.0.exe"
evil["assets"].append({"name": "KaraStrum-Setup-9.0.0.exe.bat", "browser_download_url": REPO + "/releases/download/v9.0.0/x.bat"})
r = U.fetch("0.1.0", opener=Opener(evil))
check("links outside the repository refused (page -> releases list, installer dropped)",
      r["url"] == REPO + "/releases" and r["installer"] is None and r["sha256"] is None, str(r))
r = U.fetch("0.1.0", opener=Opener(release("v9.0.0", assets=False)))
check("release without installer asset: page link only", r["status"] == "ok" and r["installer"] is None)

cases = [
    ("404 (no release published yet)", http_error(404), "none", None),
    ("empty object", {}, "none", None),
    ("empty list", [], "none", None),
    ("timeout", TimeoutError("timed out"), "error", "timeout"),
    ("URLError(timeout)", urllib.error.URLError(TimeoutError()), "error", "timeout"),
    ("offline", urllib.error.URLError("getaddrinfo failed"), "error", "offline"),
    ("connection reset", ConnectionResetError(), "error", "offline"),
    ("malformed JSON", b"{not json", "error", "bad_response"),
    ("not UTF-8", b"\xff\xfe\x00", "error", "bad_response"),
    ("JSON but not a release", {"message": "hi"}, "error", "bad_response"),
    ("JSON scalar", b"42", "error", "bad_response"),
    ("oversized answer", b" " * (U.MAX_BYTES + 10), "error", "bad_response"),
    ("rate limit 403", http_error(403, {"X-RateLimit-Remaining": "0"}), "error", "rate_limited"),
    ("rate limit 429", http_error(429), "error", "rate_limited"),
    ("server error 500", http_error(500), "error", "http_500"),
    ("only a draft", release("v9.0.0", draft=True), "none", None),
]
for name, ans, status, err in cases:
    try:
        r = U.fetch("0.1.0", opener=Opener(ans))
        check(f"{name} -> {status}{'/' + err if err else ''} (no exception)", r["status"] == status and r["error"] == err, str(r))
    except Exception as e:  # noqa: BLE001
        check(f"{name} -> no exception", False, repr(e))

# ---------------------------------------------------------------- state: throttle, setting, dismiss
print("== state (installed mode, temp folders)")
os.environ["KARASTRUM_MODE"] = "installed"
local = Path(os.environ["KARASTRUM_LOCAL"])
T0 = 1_900_000_000.0
op = Opener(release("v9.1.0"))
st = U.check(now=T0, opener=op, current="0.1.0")
check("first automatic check asks GitHub", len(op.calls) == 1 and st["newer"] and st["banner"] and st["latest"] == "9.1.0")
saved = json.loads((local / "update.json").read_text(encoding="utf-8"))
check("update.json written with schema 1, only the release summary (no ids)", saved.get("schema") == 1
      and set(saved) == {"schema", "checked", "status", "error", "release"}, str(sorted(saved)))
U.check(now=T0 + 3600, opener=op, current="0.1.0")
U.check(now=T0 + 23.9 * 3600, opener=op, current="0.1.0")
check("24 h throttle: no second request within a day", len(op.calls) == 1)
U.check(now=T0 + 24 * 3600 + 1, opener=op, current="0.1.0")
check("after 24 h: asks again", len(op.calls) == 2)
U.check(now=T0 - 7 * 86400, opener=op, current="0.1.0")
check("clock went back a week: asks again", len(op.calls) == 3)
U.check(force=True, now=T0 - 7 * 86400 + 5, opener=op, current="0.1.0")
check("the button (force) ignores the throttle", len(op.calls) == 4)

T1 = T0 + 10 * 86400
off = Opener(urllib.error.URLError("offline"))
st = U.check(now=T1, opener=off, current="0.1.0")
check("offline: recorded quietly, the known release is kept", st["status"] == "error" and st["error"] == "offline"
      and st["latest"] == "9.1.0" and st["newer"])
st = U.check(force=True, now=T1 + 5, opener=Opener(http_error(404)), current="0.1.0")
check("404 after a release: no release now -> nothing newer", st["status"] == "none" and st["latest"] is None and not st["banner"])
st = U.check(force=True, now=T1 + 6, opener=Opener(release("v0.1.0")), current="0.1.0")
check("same version: up to date, no banner", st["status"] == "ok" and not st["newer"] and not st["banner"])

st = U.check(force=True, now=T1 + 7, opener=Opener(release("v0.2.0")), current="0.1.0")
check("newer release -> banner", st["banner"])
st = U.dismiss("v0.2.0", current="0.1.0")
check("dismissed version: no banner, still 'newer' for the settings page", st["dismissed"] == "0.2.0" and st["newer"] and not st["banner"])
st = U.check(force=True, now=T1 + 8, opener=Opener(release("v0.2.0")), current="0.1.0")
check("dismissed survives the next check of the same version", not st["banner"])
st = U.check(force=True, now=T1 + 9, opener=Opener(release("v0.2.1")), current="0.1.0")
check("a newer version than the dismissed one shows the banner again", st["banner"] and st["latest"] == "0.2.1")
try:
    U.dismiss("not a version")
    check("dismiss: bad version rejected", False)
except ValueError:
    check("dismiss: bad version rejected", True)

# setting off
U.set_auto(False)
s = json.loads(paths.settings_path().read_text(encoding="utf-8"))
check("set_auto(False): settings.json update_check=false, schema 2", s.get("update_check") is False and s.get("schema") == 2, str(s))
op = Opener(release("v9.9.9"))
st = U.check(now=T1 + 30 * 86400, opener=op, current="0.1.0")
check("check disabled: no automatic request even when due", not op.calls and st["enabled"] is False and st["auto"] is False)
check("check disabled: start_background does nothing", U.start_background(delay=0) is None)
U.check(force=True, now=T1 + 30 * 86400, opener=op, current="0.1.0")
check("check disabled: the button still asks (user's request)", len(op.calls) == 1)
U.set_auto(True)
os.environ["KARASTRUM_UPDATE_CHECK"] = "0"
op = Opener(release("v9.9.9"))
U.check(now=T1 + 60 * 86400, opener=op, current="0.1.0")
check("KARASTRUM_UPDATE_CHECK=0 also turns the automatic check off", not op.calls and not U.auto_enabled())
os.environ.pop("KARASTRUM_UPDATE_CHECK")

# newer settings.json: not rewritten
p = paths.settings_path()
p.write_text(json.dumps({"schema": 99, "update_check": True, "future": 1}), encoding="utf-8")
before = p.read_bytes()
try:
    U.set_auto(False)
    check("settings.json of a newer KaraStrum is not rewritten", False)
except Exception as e:  # noqa: BLE001
    check("settings.json of a newer KaraStrum is not rewritten (SetupError, file unchanged)",
          type(e).__name__ == "SetupError" and p.read_bytes() == before, repr(e))
check("...and still read: the automatic check follows its update_check", U.auto_enabled())
p.write_text(json.dumps({"update_check": True}), encoding="utf-8")

# background check: due -> one check in a thread, the caller is not blocked
(local / "update.json").unlink()
seen = []
real_check = U.check
U.check = lambda **kw: seen.append(kw) or {}
t0 = time.time()
th = U.start_background(delay=0.3)
check("background check returns at once (does not block startup)", th is not None and time.time() - t0 < 0.2)
th.join(3)
check("background check ran once", len(seen) == 1)
U.check = real_check
(local / "update.json").write_text(json.dumps({"schema": 1, "checked": time.time()}), encoding="utf-8")
check("background check not started within 24 h", U.start_background(delay=0) is None)

# development checkout: nothing written, never by itself
os.environ.pop("KARASTRUM_MODE")
shutil.rmtree(local, ignore_errors=True)
op = Opener(release("v9.1.0"))
st = U.check(now=T0, opener=op, current="0.1.0")
check("development checkout: no automatic check", not op.calls and st["auto"] is False)
check("development checkout: start_background does nothing", U.start_background(delay=0) is None)
st = U.check(force=True, now=T0, opener=op, current="0.1.0")
check("development checkout: the button works, result kept in memory only",
      len(op.calls) == 1 and st["newer"] and not local.exists() and U.status(current="0.1.0")["latest"] == "9.1.0")
U._MEMORY.clear()

# ---------------------------------------------------------------- API (server.py in this process)
print("== API")
os.environ["KARASTRUM_MODE"] = "installed"
import server as SRV  # noqa: E402

SRV.LIBRARY = TMP / "library"
srv = SRV.Server(("127.0.0.1", 0), SRV.Handler)
srv.quiet = True
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
ORIGIN = f"http://127.0.0.1:{PORT}"


def call(method, path, body=None, origin=ORIGIN, extra=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    h = dict(extra or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    if origin:
        h["Origin"] = origin
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    raw = r.read()
    try:
        return r.status, json.loads(raw.decode())
    except ValueError:
        return r.status, None


fake = Opener(release("v9.2.0"))
urllib.request.urlopen = fake  # what update.fetch() uses when no opener is given
shutil.rmtree(local, ignore_errors=True)
st, j = call("GET", "/api/update", origin=None)
check("GET /api/update: no network, nothing known yet", st == 200 and j["latest"] is None and not fake.calls and j["installed"], str(j))
st, j = call("POST", "/api/update/check", {})
check("POST /api/update/check: asks now -> newer + installer", st == 200 and j["newer"] and j["installer"]
      and len(fake.calls) == 1, str(j)[:200])
st, j = call("GET", "/api/update", origin=None)
check("GET /api/update: banner after the check", st == 200 and j["banner"] and j["latest"] == "9.2.0")
st, j = call("POST", "/api/update/dismiss", {"version": "9.2.0"})
check("POST /api/update/dismiss -> no banner", st == 200 and not j["banner"] and j["dismissed"] == "9.2.0")
st, j = call("POST", "/api/update/dismiss", {"version": 3})
check("dismiss: version must be a string (400)", st == 400)
st, j = call("POST", "/api/update/dismiss", {"version": "x.y"})
check("dismiss: bad version (400)", st == 400)
st, j = call("POST", "/api/update/settings", {"auto": False})
check("POST /api/update/settings {auto:false}", st == 200 and j["enabled"] is False
      and json.loads(paths.settings_path().read_text(encoding="utf-8"))["update_check"] is False)
st, j = call("POST", "/api/update/settings", {"auto": "no"})
check("settings: auto must be a boolean (400)", st == 400)
st, j = call("POST", "/api/update/settings", {"auto": True, "x": 1})
check("settings: unknown fields (400)", st == 400)
st, j = call("POST", "/api/update/check", {"x": 1})
check("check: no arguments (400)", st == 400)
st, j = call("POST", "/api/update/check", {}, origin="http://evil.example")
check("check: cross-site POST refused (403)", st == 403)
st, j = call("GET", "/api/update", origin="http://evil.example")
check("GET /api/update: cross-site refused (403)", st == 403)
st, j = call("GET", "/api/update", origin=None, extra={"Sec-Fetch-Site": "cross-site"})
check("GET /api/update: Sec-Fetch-Site cross-site refused (403)", st == 403)
st, j = call("GET", "/api/update?x=1", origin=None)
check("GET /api/update: no query parameters (400)", st == 400)
st, j = call("GET", "/api/migrations", origin=None)
check("GET /api/migrations", st == 200 and j["ok"] is True)
fake.answer = urllib.error.URLError("offline")
st, j = call("POST", "/api/update/check", {})
check("check offline: 200 with status error (the page says so), never 500", st == 200 and j["status"] == "error" and j["error"] == "offline")
st, j = call("POST", "/api/about/check-update", {})
check("about.html's check-update: 502 when GitHub cannot be reached", st == 502)
fake.answer = http_error(404)
st, j = call("POST", "/api/about/check-update", {})
check("about.html's check-update: no release -> latest null", st == 200 and j["latest"] is None and j["newer"] is False)
os.environ.pop("KARASTRUM_MODE")
st, j = call("POST", "/api/update/settings", {"auto": True})
check("settings in a development checkout: 409 (it never checks by itself)", st == 409)
srv.shutdown()
srv.server_close()

check("no real network access", not REAL_CALLS)
shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{len(fails)} failure(s)" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
