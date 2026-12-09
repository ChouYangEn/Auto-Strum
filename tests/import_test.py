"""Local files (step 1 「使用本機檔案」) and the YouTube-original search: unit tests + a real server.py.

    python tests/import_test.py [--port 8797] [--online]

No network and no models: the YouTube search is replaced by fixed results (a small runner patches
karastrum.identify.youtube_search before starting server.py), media files are made with the bundled ffmpeg.
--online also runs one real YouTube search through yt-dlp (needs network).

Checks: ffmetadata parsing (escapes, lyrics tags), titles from tags / file names, candidate ranking (length
match, CJK titles, best mark), AcoustID response parsing and the optional lookup order, upload → import job →
library (mp4 with tags and embedded lyrics, mp3 remux, same file = same song), meta.json, song view, identify
with an edited query, upload refusals (type, extension, size, origin, length, not media, too long), the upload
folder is never served, analyze / lyrics "lang" validation, /api/languages.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from karastrum import identify as ID  # noqa: E402
from karastrum import media_import as MI  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=8797)
ap.add_argument("--online", action="store_true")
args = ap.parse_args()

fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""), flush=True)
    if not cond:
        fails.append(name)


# ------------------------------------------------------------------ units
meta_txt = ";FFMETADATA1\ntitle=主我神\nartist=A\\=B\\;C\nlyrics-eng=第一句\\\n第二句\\\\\nencoder=Lavf\n[STREAM]\ntitle=x\n"
md = MI.parse_ffmetadata(meta_txt)
check("ffmetadata: escapes and continuation lines", md.get("artist") == "A=B;C" and md.get("lyrics-eng") == "第一句\n第二句\\",
      repr(md))
check("ffmetadata: stream section ignored", md.get("title") == "主我神")
tags = MI.clean_tags(md)
check("clean_tags: lyrics-eng -> lyrics", tags.get("lyrics", "").startswith("第一句"), repr(tags))
check("clean_tags: album_artist fallback", MI.clean_tags({"album_artist": "X"}).get("artist") == "X")
check("title: tags win", MI.title_from({"title": "T", "artist": "A"}, "x - y.mp3") == ("T", "A"))
check("title: Artist - Title file name", MI.title_from({}, "Hillsong_United - Oceans (Official Music Video).mp4")
      == ("Oceans", "Hillsong United"))
check("title: noise removed", MI.title_from({}, "奇異恩典【動態歌詞】.mp3") == ("奇異恩典", None))

check("query: control chars removed, length capped", ID.clean_query("a\x00b\n" + "x" * 300) == ("a b " + "x" * 300)[:120].strip())
check("query: artist inside title not repeated", ID.build_query("讚美之泉 - 主我神", "讚美之泉") == "讚美之泉 - 主我神")
check("similarity: CJK title", ID.title_similarity("主我神 讚美之泉", "【主我神】讚美之泉 官方MV") > 0.6)
entries = [
    {"id": "aaaaaaaaaaa", "title": "Cover of Oceans", "duration": 400, "channel": "x"},
    {"id": "bbbbbbbbbbb", "title": "Oceans (Where Feet May Fail) - Hillsong UNITED", "duration": 539, "channel": "Hillsong"},
    {"id": "bad id", "title": "broken"},
    {"id": "ccccccccccc", "title": "Oceans live", "duration": 600, "live_status": "is_live"},
]
r = ID.rank_candidates(entries, "Hillsong United Oceans", 540.5)
check("rank: invalid ids and live streams dropped", [c["video_id"] for c in r] == ["bbbbbbbbbbb", "aaaaaaaaaaa"], repr(r))
check("rank: length match and best", r[0]["duration_match"] and r[0]["best"] and not r[1]["best"])
check("rank: thumbnail on ytimg", r[0]["thumbnail"].startswith("https://i.ytimg.com/vi/bbbbbbbbbbb/"))
check("rank: no best without a similar title", not any(c["best"] for c in ID.rank_candidates(entries[:1], "zzz qqq", 400)))
check("acoustid: best recording", ID.parse_acoustid({"status": "ok", "results": [
    {"score": 0.4, "recordings": [{"title": "Low"}]},
    {"score": 0.93, "recordings": [{"title": "Oceans", "artists": [{"name": "Hillsong UNITED"}]}]}]})
      == {"title": "Oceans", "artist": "Hillsong UNITED", "score": 0.93})
check("acoustid: below threshold / error", ID.parse_acoustid({"status": "ok", "results": [{"score": 0.3, "recordings": [{"title": "x"}]}]})
      is None and ID.parse_acoustid({"status": "error"}) is None)
os.environ.pop("AUTOSTRUM_ACOUSTID_KEY", None)
check("acoustid: off unless configured", ID.acoustid_config() == (None, None))

seen = []
fake = lambda q: (seen.append(q), entries[:2])[1]  # noqa: E731
res = ID.identify(Path("x.mp3"), {"title": "Oceans", "uploader": "Hillsong United", "duration": 540}, search=fake,
                  acoustid=(None, None), log=lambda m: None)
check("identify: file name query", res["source"] == "filename" and seen[-1] == "Hillsong United Oceans", repr(res))
res = ID.identify(Path("x.mp3"), {"title": "f", "tag_title": "Oceans", "tag_artist": "H", "duration": 540}, search=fake,
                  acoustid=(None, None), log=lambda m: None)
check("identify: tags before file name", res["source"] == "tags" and seen[-1] == "H Oceans")
orig = ID.acoustid_lookup
ID.acoustid_lookup = lambda *a, **k: {"title": "Oceans (Where Feet May Fail)", "artist": "Hillsong UNITED", "score": 0.9}
res = ID.identify(Path("x.mp3"), {"title": "f", "tag_title": "t", "duration": 540}, search=fake, acoustid=("key", "fpcalc"),
                  log=lambda m: None)
check("identify: AcoustID first when configured", res["source"] == "acoustid" and res["acoustid"]["score"] == 0.9)
ID.acoustid_lookup = lambda *a, **k: (_ for _ in ()).throw(OSError("offline"))
res = ID.identify(Path("x.mp3"), {"title": "f", "tag_title": "t", "duration": 540}, search=fake, acoustid=("key", "fpcalc"),
                  log=lambda m: None)
check("identify: AcoustID failure falls back to tags", res["source"] == "tags")
ID.acoustid_lookup = orig
res = ID.identify(Path("x.mp3"), {"title": "f"}, query="  my query ", search=fake, log=lambda m: None)
check("identify: user query", res["source"] == "user" and seen[-1] == "my query")

if args.online:
    try:
        got = ID.youtube_search("Amazing Grace hymn", n=3)
        check("online: real YouTube search returns videos", len(ID.rank_candidates(got, "Amazing Grace", None)) > 0)
    except Exception as e:  # noqa: BLE001
        check("online: real YouTube search", False, repr(e))

# ------------------------------------------------------------------ media files
tmp = Path(tempfile.mkdtemp(prefix="karastrum_import_"))
ff = MI._ffmpeg(None)


def make(name, *a):
    p = tmp / name
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", *a, str(p)], check=True)
    return p


mp4 = make("讚美之泉 - 主我神 (Official MV).mp4", "-f", "lavfi", "-i", "sine=frequency=440:duration=12",
           "-f", "lavfi", "-i", "color=c=blue:s=160x120:d=12", "-shortest", "-metadata", "title=主我神",
           "-metadata", "artist=讚美之泉", "-metadata", "lyrics=[Verse]\n第一句\n第二句", "-c:v", "libx264", "-c:a", "aac")
mp3 = make("Hillsong United - Oceans.mp3", "-f", "lavfi", "-i", "sine=frequency=330:duration=9", "-c:a", "libmp3lame")
long_mp3 = make("long.mp3", "-f", "lavfi", "-i", "sine=frequency=330:duration=20", "-c:a", "libmp3lame")
silent = make("silent.mp4", "-f", "lavfi", "-i", "color=c=red:s=64x64:d=2", "-c:v", "libx264")
notmedia = tmp / "notes.mp3"
notmedia.write_text("this is not audio", encoding="utf-8")

p = MI.probe(mp4)
check("probe: duration and tags of an mp4", abs(p["duration"] - 12) < 0.2 and p["tags"].get("artist") == "讚美之泉"
      and "第二句" in p["tags"].get("lyrics", ""), repr(p))
check("to_mp3: mp3 is remuxed", MI.to_mp3(mp3, tmp / "o1.mp3") == "copy")
check("to_mp3: mp4 is encoded", MI.to_mp3(mp4, tmp / "o2.mp3") == "encode")
try:
    import soundfile as sf

    check("to_mp3: output readable by soundfile", abs(sf.info(str(tmp / "o2.mp3")).duration - 12) < 0.3)
except ImportError:
    print("skip soundfile check (not installed)")

# ------------------------------------------------------------------ server
lib = tmp / "library"
lib.mkdir()
(lib / "yt_song").mkdir()
(lib / "yt_song" / "yt_song.mp3").write_bytes(mp3.read_bytes())
(lib / "yt_song" / "meta.json").write_text(json.dumps({"slug": "yt_song", "title": "YT"}), encoding="utf-8")
runner = tmp / "run_server.py"
runner.write_text(f"""import sys
sys.path.insert(0, {str(ROOT)!r})
from karastrum import identify
FAKE = {json.dumps(entries[:2])}
identify.youtube_search = lambda q, n=5, timeout=30: [dict(e, title=e["title"] + " " + q) for e in FAKE]
import server
sys.exit(server.main(sys.argv[1:]))
""", encoding="utf-8")
env = dict(os.environ, PYTHONIOENCODING="utf-8")
env.pop("AUTOSTRUM_ACOUSTID_KEY", None)
srv = subprocess.Popen([sys.executable, str(runner), "--port", str(args.port), "--quiet", "--library", str(lib),
                        "--max-upload", "2", "--max-duration", "15"], cwd=str(ROOT), env=env)
ORIGIN = f"http://127.0.0.1:{args.port}"


def req(method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", args.port, timeout=30)
    h = {"Origin": ORIGIN}
    h.update(headers or {})
    if isinstance(body, (dict, list)):
        body = json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    try:
        return r.status, json.loads(data.decode("utf-8"))
    except ValueError:
        return r.status, data


def upload(path: Path, name=None, ctype="application/octet-stream", headers=None):
    h = {"Content-Type": ctype, "X-Filename": urllib.parse.quote(path.name if name is None else name)}
    h.update(headers or {})
    return req("POST", "/api/upload", path.read_bytes(), h)


def wait_job(jid, timeout=60):
    t = time.time()
    while time.time() - t < timeout:
        st, v = req("GET", f"/api/jobs/{jid}")
        if v.get("status") in ("done", "error"):
            return v
        time.sleep(0.2)
    return {"status": "timeout"}


try:
    for _ in range(100):
        try:
            if req("GET", "/api/library")[0] == 200:
                break
        except OSError:
            time.sleep(0.1)

    st, langs = req("GET", "/api/languages")
    codes = [x["code"] for x in langs] if st == 200 else []
    check("/api/languages lists aligned languages only", st == 200 and {"zh", "en", "ja", "ko", "es"} <= set(codes)
          and "vi" not in codes, repr(langs)[:200])

    st, j = upload(mp4)
    check("upload mp4: accepted", st == 200 and j.get("slug", "").startswith("local_") and len(j["slug"]) == 16, repr(j))
    slug = j.get("slug", "")
    v = wait_job(j.get("job", ""))
    check("import job: done", v.get("status") == "done", repr(v))
    check("import job: log mentions candidates", any("找到 2 個可能的版本" in l for l in v.get("log", [])), repr(v.get("log")))
    meta = json.loads((lib / slug / "meta.json").read_text(encoding="utf-8")) if (lib / slug / "meta.json").exists() else {}
    check("meta: source, file name, tags, embedded lyrics as description",
          meta.get("source") == "local" and meta.get("filename") == mp4.name and meta.get("title") == "主我神"
          and meta.get("uploader") == "讚美之泉" and "第一句" in meta.get("description", "") and meta.get("url") is None, repr(meta))
    ym = meta.get("youtube_match") or {}
    check("meta: youtube_match from tags", ym.get("source") == "tags" and ym.get("query") == "讚美之泉 主我神"
          and len(ym.get("candidates", [])) == 2, repr(ym))
    files = sorted(p.name for p in (lib / slug).iterdir())
    check("library: only the mp3 is kept", files == sorted(["meta.json", f"{slug}.mp3"]), repr(files))
    check("upload folder emptied", not any((lib / ".uploads").iterdir()))
    st, lst = req("GET", "/api/library")
    e = next((x for x in lst if x["slug"] == slug), {})
    check("library list: source local", e.get("source") == "local" and next(x for x in lst if x["slug"] == "yt_song")["source"] == "youtube")
    st, sv = req("GET", f"/api/song/{slug}?fetch=1")
    check("song view: description = embedded lyrics, no fetch error", st == 200 and "第二句" in sv.get("description", "")
          and not sv.get("description_error") and sv.get("youtube_match"), repr(sv)[:300])
    st, au = req("GET", f"/library/{slug}/{slug}.mp3")
    check("imported mp3 served", st == 200 and isinstance(au, bytes) and len(au) > 1000)

    st, j2 = upload(mp4, name="another name.mp4")
    v2 = wait_job(j2.get("job", "")) if st == 200 else {}
    check("same file again: same song, conversion skipped", j2.get("slug") == slug and v2.get("status") == "done"
          and any("已經在曲庫中" in l for l in v2.get("log", [])), repr((j2, v2)))

    st, j3 = upload(mp3)
    v3 = wait_job(j3.get("job", "")) if st == 200 else {}
    m3 = json.loads((lib / j3["slug"] / "meta.json").read_text(encoding="utf-8")) if v3.get("status") == "done" else {}
    check("upload mp3: title / artist from file name, filename query", m3.get("title") == "Oceans"
          and m3.get("uploader") == "Hillsong United" and m3.get("youtube_match", {}).get("source") == "filename", repr(m3))
    check("upload mp3: audio bytes copied (no re-encode)", (lib / j3["slug"] / f"{j3['slug']}.mp3").stat().st_size > 0)

    st, r = req("POST", "/api/identify", {"slug": slug, "query": "主我神 live"})
    check("identify: edited query", st == 200 and r["source"] == "user" and r["query"] == "主我神 live"
          and r["candidates"][0]["title"].endswith("主我神 live"), repr(r)[:300])
    check("identify: saved in meta", json.loads((lib / slug / "meta.json").read_text(encoding="utf-8"))["youtube_match"]["query"] == "主我神 live")
    st, r = req("POST", "/api/identify", {"slug": "yt_song"})
    check("identify: only local songs", st == 400, repr(r))
    st, r = req("POST", "/api/identify", {"slug": slug, "query": "  \n "})
    check("identify: empty query refused", st == 400)
    st, r = req("POST", "/api/identify", {"slug": "../x"})
    check("identify: bad slug refused", st == 400)

    # refusals
    st, r = upload(mp3, ctype="text/plain")
    check("upload: text/plain refused (415)", st == 415)
    st, r = upload(mp3, ctype="application/json")
    check("upload: JSON content type refused (415)", st == 415)
    st, r = upload(mp3, name="evil.exe")
    check("upload: unknown extension refused (400)", st == 400)
    st, r = upload(mp3, name="")
    check("upload: missing name refused (400)", st == 400)
    st, r = upload(mp3, headers={"Origin": "http://evil.example"})
    check("upload: other origin refused (403)", st == 403)
    c = http.client.HTTPConnection("127.0.0.1", args.port, timeout=10)  # headers only: refused before the body
    c.putrequest("POST", "/api/upload")
    for k, val in (("Origin", ORIGIN), ("Content-Type", "application/octet-stream"), ("X-Filename", "big.mp3"),
                   ("Content-Length", str(3 << 20))):
        c.putheader(k, val)
    c.endheaders()
    resp = c.getresponse()
    check("upload: over --max-upload refused (413) before reading the body", resp.status == 413
          and resp.getheader("Connection") == "close", resp.status)
    c.close()
    st, r = req("GET", "/api/limits")
    check("/api/limits: upload and duration limits for the page", st == 200 and r.get("max_upload") == 2 << 20
          and r.get("max_duration") == 15, repr(r))
    c = http.client.HTTPConnection("127.0.0.1", args.port, timeout=10)
    c.putrequest("POST", "/api/upload")
    c.putheader("Origin", ORIGIN)
    c.putheader("Content-Type", "application/octet-stream")
    c.putheader("X-Filename", "a.mp3")
    c.endheaders()
    resp = c.getresponse()
    check("upload: missing Content-Length refused (411)", resp.status == 411)
    c.close()
    st, j = upload(notmedia)
    v = wait_job(j.get("job", "")) if st == 200 else {}
    check("upload: a text file named .mp3 fails the import job", v.get("status") == "error" and v.get("error"), repr(v))
    check("failed import leaves no song", not (lib / j.get("slug", "x") / f"{j.get('slug', 'x')}.mp3").exists())
    st, j = upload(silent)
    v = wait_job(j.get("job", "")) if st == 200 else {}
    check("upload: video without sound fails", v.get("status") == "error" and "聲音" in (v.get("error") or ""), repr(v))
    st, j = upload(long_mp3)
    v = wait_job(j.get("job", "")) if st == 200 else {}
    check("upload: longer than --max-duration fails", v.get("status") == "error" and "太長" in (v.get("error") or ""), repr(v))
    st, r = req("GET", "/library/.uploads/x.mp3")
    check("upload folder never served", st == 404)
    st, r = req("GET", f"/library/{slug}/meta.json")
    check("meta.json of a local song not served", st == 404)

    # languages on analyze / lyrics
    st, r = req("POST", "/api/analyze", {"slug": slug, "lyrics": "a", "lang": "vi"})
    check("analyze: language without a usable model refused", st == 400, repr(r))
    st, r = req("POST", "/api/analyze", {"slug": slug, "lyrics": "a", "lang": "<x>"})
    check("analyze: junk language refused", st == 400)
    st, r = req("POST", "/api/lyrics/prepare", {"slug": slug, "raw": "a", "lang": 3})
    check("lyrics/prepare: non-string language refused", st == 400)
finally:
    srv.terminate()
    try:
        srv.wait(10)
    except subprocess.TimeoutExpired:
        srv.kill()

print()
print("ALL PASS" if not fails else f"{len(fails)} FAIL: " + ", ".join(fails))
sys.exit(1 if fails else 0)
