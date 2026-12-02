"""Tests of the music / video export formats (autostrum/exporters/media.py, youtube_video.py).

    python tests/export_media_test.py [--song DIR] [--no-server] [-v]

Runs on a temporary library whose path has Chinese characters and spaces; synthetic songs are made
with ffmpeg (sine tones: original 440 Hz, instrumental stem 220 Hz, vocal stem 880 Hz), so no models,
no network and nothing in library/ is touched. Needs imageio-ffmpeg, numpy, Pillow, soundfile, yt-dlp.
Checks:
  - registry: mp3_stems / mp4 / mp4_video registered, option schemas, availability (no stems ->
    "重新分析", unanalysed -> analysis, no lyrics, not from YouTube)
  - mp3_stems: instrumental and vocals produced (right stem = right tone), length == stem == original,
    file names, audio preview = the stem, cache reuse, ZIP
  - mp4: H.264 + AAC, resolution per option, length == audio, audio track = original / instrumental;
    karaoke timing: the \\kf events == the timeline word starts (every word), and sampled frames of
    the video (before / during / after a line: the fill colour 0 % / partly / ~100 %); title intro;
    themes; preview frame (cached); CJK font choice + libass glyph fallback with a missing font
  - cancel: ffmpeg's process is gone afterwards (checked by PID), no half-made file, nothing cached
  - mp4_video with a fake yt-dlp (no download): canonical URL, youtube extractor only, no playlists,
    max_filesize / match_filter = the server's LIMITS (also when server.py changes them), too long /
    live / too big / wrong id refused before downloading, readable network error, cancel
  - server (a real server.py on a free random port, unless --no-server): describe, previews, a job +
    download, 409 / 400, cancel of a running video job ends the ffmpeg child process
--song DIR: also run on an analysed song folder (e.g. library/<slug>, copied to the temp library;
            needs <slug>_work/vocals.wav + no_vocals.wav) and print the production times.
"""
from __future__ import annotations

import argparse
import ctypes
import http.client
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from autostrum import exporters as X  # noqa: E402
from autostrum.exporters import _ffmpeg as F  # noqa: E402
from autostrum.exporters import media as M  # noqa: E402
from autostrum.exporters import youtube_video as YV  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--song", help="an analysed song folder to time (copied; never modified)")
ap.add_argument("--no-server", action="store_true")
ap.add_argument("-v", action="store_true")
args = ap.parse_args()
VERBOSE = args.v
fails: list[str] = []
FF = F.ffmpeg_exe()
NOWIN = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
VID = "Ab3_dEf-9hI"  # a well-formed (fake) YouTube id


def check(name, cond, detail=""):
    if VERBOSE or not cond:
        shown = not (isinstance(detail, str) and detail == "")
        print(("PASS " if cond else "FAIL ") + name + (f"  [{str(detail)[:300]}]" if shown else ""), flush=True)
    if not cond:
        fails.append(name)
    return cond


def raises(fn, exc=Exception, match=None):
    try:
        fn()
    except exc as e:  # noqa: BLE001
        return match is None or match in str(e)
    return False


def ff(*a):
    r = subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *map(str, a)],
                       capture_output=True, **NOWIN)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace")[-500:])
    return r.stdout


# ------------------------------------------------------------------ fixtures
LINES = [("清晨的風吹過山岡", 5.0), ("陽光灑在小路上", 10.0), ("我把心事寫成歌", 15.0), ("唱給遠方的你聽", 20.0),
         (["Amazing ", "grace ", "how ", "sweet"], 25.0)]


def make_timeline(duration: float, repeat: int = 1) -> dict:
    lyrics, step = [], 25.0
    for r in range(repeat):
        for i, (text, t0) in enumerate(LINES):
            t0 += r * step
            words = []
            for j, ch in enumerate(text):
                s = round(t0 + 0.45 * j, 3)
                words.append({"text": ch, "start": s, "end": round(s + 0.4, 3), "uncertain": False, "score": 1.0})
            lyrics.append({"section": "Verse" if i < 2 else "Chorus", "line": "".join(text), "words": words})
    bars = [{"start": float(t), "beats": [t + 0.5 * k for k in range(4)], "chord": "G"} for t in range(0, int(duration) - 2, 2)]
    return {"title": "合成歌", "key": "G", "tempo": 120, "time_signature": 4, "duration": duration, "bars": bars,
            "lyrics": lyrics}


def tone(path: Path, freq: int, dur: float, mp3: bool):
    codec = ["-c:a", "libmp3lame", "-b:a", "128k"] if mp3 else ["-c:a", "pcm_s16le"]
    ff("-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration={dur}", "-ac", "2", *codec, path)


def make_song(lib: Path, slug: str, dur: float = 30.0, timeline: dict | None | bool = True, stems=("vocals", "no_vocals"),
              meta: dict | None = None, lyrics: str | None = None):
    d = lib / slug
    d.mkdir(parents=True)
    tone(d / f"{slug}.mp3", 440, dur, True)
    if timeline is True:
        timeline = make_timeline(dur, max(1, int(dur // 25)))
    if timeline:
        (d / f"{slug}.timeline.json").write_text(json.dumps(timeline, ensure_ascii=False), encoding="utf-8")
    if lyrics:
        (d / f"{slug}.lyrics.txt").write_text(lyrics, encoding="utf-8")
    if stems:
        w = d / f"{slug}_work"
        w.mkdir()
        for s in stems:
            tone(w / f"{s}.wav", 220 if s == "no_vocals" else 880, dur, False)
    (d / "meta.json").write_text(json.dumps(dict({"slug": slug, "title": f"歌 {slug}", "duration": dur}, **(meta or {})),
                                            ensure_ascii=False), encoding="utf-8")


def make_lib(tmp: Path) -> Path:
    lib = tmp / "曲庫 測試 (中文 空白)" / "library"
    lib.mkdir(parents=True)
    make_song(lib, "full", meta={"video_id": VID, "url": f"https://www.youtube.com/watch?v={VID}"})
    make_song(lib, "nostems", stems=())
    make_song(lib, "onlyvocals", stems=("vocals",))
    make_song(lib, "un", timeline=None, stems=(), lyrics="[Verse]\n第一句\n")
    tl = make_timeline(30.0)
    for ln in tl["lyrics"]:
        ln["words"] = []
    make_song(lib, "nolyrics", timeline=tl, stems=())
    make_song(lib, "long", dur=600.0, stems=("no_vocals",))
    return lib


# ------------------------------------------------------------------ helpers: audio / frames / processes
def decode_audio(path: Path, sr: int = 8000) -> np.ndarray:
    raw = ff("-i", path, "-map", "0:a:0", "-ac", "1", "-ar", str(sr), "-f", "s16le", "pipe:1")
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32)


def main_freq(path: Path) -> float:
    a = decode_audio(path)[8000:8000 * 6]
    spec = np.abs(np.fft.rfft(a * np.hanning(len(a))))
    return float(np.argmax(spec) * 8000 / len(a))


def frame(path: Path, t: float) -> np.ndarray:
    png = ff("-ss", f"{t:.3f}", "-i", path, "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "pipe:1")
    return np.asarray(Image.open(io.BytesIO(png)).convert("RGB")).astype(np.int16)


def text_pixels(img: np.ndarray, band: tuple[float, float]) -> tuple[int, int]:
    """(sung, unsung) pixel counts in a horizontal band (fractions of the height), dark theme colours."""
    h = img.shape[0]
    a = img[int(band[0] * h):int(band[1] * h)]
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    amber = (r > 180) & (g > 120) & (g < 235) & (b < 90)
    white = (r > 200) & (g > 200) & (b > 200)
    return int(amber.sum()), int(white.sum())


ROW_BAND = {0: (250 / 720, 356 / 720), 1: (364 / 720, 470 / 720)}  # row A (upper), row B (lower)


def pid_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        k32.GetExitCodeProcess(h, ctypes.byref(code))
        return code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


class PopenRecorder:
    """Records the PID of every child process started while active (ctx.run uses subprocess.Popen)."""

    def __init__(self):
        self.procs: list[tuple[int, str]] = []

    def __enter__(self):
        real = self.real = subprocess.Popen
        rec = self.procs

        class Rec(real):
            def __init__(self, cmd, *a, **k):
                super().__init__(cmd, *a, **k)
                rec.append((self.pid, str(cmd[0]) if isinstance(cmd, (list, tuple)) else str(cmd)))

        subprocess.Popen = Rec
        return self

    def __exit__(self, *exc):
        subprocess.Popen = self.real

    def ffmpeg_pids(self):
        return [pid for pid, exe in self.procs if Path(exe).name.lower().startswith("ffmpeg")]


def opts(fid, song, **o):
    return X.parse_options(X.get(fid), song, o)


def export(fid, song, prog=None, cancel=None, **o):
    ctx = X.ExportContext(on_progress=(prog.append if prog is not None else None),
                          is_cancelled=cancel, work_dir=song.cache_dir)
    return X.export_to_file(X.get(fid), song, opts(fid, song, **o), ctx)


# ------------------------------------------------------------------ sections
def sec_registry(lib: Path):
    ids = [e.id for e in X.all_exporters()]
    check("formats registered: mp3_stems, mp4, mp4_video", all(i in ids for i in ("mp3_stems", "mp4", "mp4_video")), ids)
    check("no exporter module failed to load", not X.broken_modules(), list(X.broken_modules()))
    full = X.load_song(lib, "full")
    d = {f["id"]: f for f in X.describe(full)["formats"]}
    json.dumps(d)
    for fid in ("mp3_stems", "mp4", "mp4_video"):
        f = d[fid]
        check(f"{fid}: media group, background job, available", f["group"] == "media" and f["mode"] == "job" and f["available"], f)
    check("mp3_stems options: content instrumental / vocals", [(c["value"], c["disabled"]) for c in d["mp3_stems"]["options"][0]["choices"]]
          == [("instrumental", None), ("vocals", None)])
    check("mp4 options: size 1080/720, bg dark/black/light, audio original/instrumental",
          [(o["id"], o["default"], [c["value"] for c in o["choices"]]) for o in d["mp4"]["options"]]
          == [("size", 1080, [1080, 720]), ("bg", "dark", ["dark", "black", "light"]), ("audio", "original", ["original", "instrumental"])])
    check("mp4_video: says 請確認你有使用權, not in ZIPs", "請確認你有使用權" in d["mp4_video"]["desc"] and d["mp4_video"]["zip"] is False)
    check("file names", d["mp3_stems"]["filename"] == "歌 full - 伴奏.mp3" and d["mp4"]["filename"] == "歌 full - 字幕影片.mp4"
          and d["mp4_video"]["filename"] == "歌 full - 原影片.mp4", [d[k]["filename"] for k in ("mp3_stems", "mp4", "mp4_video")])
    check("band preset item (mp3_stems content=instrumental) parses", opts("mp3_stems", full, content="instrumental") == {"content": "instrumental"})
    # availability without stems / analysis / lyrics / YouTube id
    ns = {f["id"]: f for f in X.describe(X.load_song(lib, "nostems"))["formats"]}
    check("no stems: mp3_stems unavailable, says re-analyse (not a server error)",
          not ns["mp3_stems"]["available"] and ns["mp3_stems"]["reason_kind"] == "other" and "重新分析" in ns["mp3_stems"]["reason"], ns["mp3_stems"])
    check("no stems: mp4 available, instrumental option disabled with the reason",
          ns["mp4"]["available"] and "重新分析" in (ns["mp4"]["options"][2]["choices"][1]["disabled"] or ""))
    nss = X.load_song(lib, "nostems")
    check("no stems: produce refused with ExportUnavailable", raises(lambda: X.export_to_file(X.get("mp3_stems"), nss, {"content": "instrumental"},
                                                                                              X.ExportContext()), X.ExportUnavailable, "重新分析"))
    check("no stems: mp4 audio=instrumental refused (400)", raises(lambda: opts("mp4", nss, audio="instrumental"), ValueError, "重新分析"))
    check("no stems: not from YouTube -> mp4_video unavailable", not ns["mp4_video"]["available"] and "YouTube" in ns["mp4_video"]["reason"])
    ov = X.load_song(lib, "onlyvocals")
    o = X.get("mp3_stems").options_for(ov)[0]
    check("only vocals: default vocals, instrumental disabled", o.default == "vocals" and o.choice_list()[0]["disabled"]
          and raises(lambda: opts("mp3_stems", ov, content="instrumental"), ValueError))
    un = {f["id"]: f for f in X.describe(X.load_song(lib, "un"))["formats"]}
    check("unanalysed: mp3_stems + mp4 need analysis", un["mp3_stems"]["reason_kind"] == "analysis" and un["mp4"]["reason_kind"] == "analysis")
    nl = {f["id"]: f for f in X.describe(X.load_song(lib, "nolyrics"))["formats"]}
    check("no lyric timing: mp4 unavailable (lyrics)", not nl["mp4"]["available"] and nl["mp4"]["reason_kind"] == "lyrics", nl["mp4"])
    t0 = time.time()
    for _ in range(5):
        X.describe(full)
    check("describe stays fast (< 0.2 s)", (time.time() - t0) / 5 < 0.2, f"{(time.time() - t0) / 5:.3f}s")


def sec_stems(lib: Path):
    song = X.load_song(lib, "full")
    orig = F.duration_of(song.audio_path)
    for content, stem, hz in (("instrumental", "no_vocals", 220), ("vocals", "vocals", 880)):
        prog = []
        out = export("mp3_stems", song, prog, content=content)
        p = F.probe(out.path)
        check(f"mp3_stems {content}: one mp3 audio stream", [s["codec"] for s in p["streams"]] == ["mp3"], p)
        import soundfile as sf

        info = sf.info(str(out.path))
        wav = sf.info(str(song.stem(stem)))
        check(f"mp3_stems {content}: length == stem (< 0.1 s) == original (< 0.5 s)",
              abs(info.duration - wav.duration) < 0.1 and abs(info.duration - orig) < 0.5, (info.duration, wav.duration, orig))
        check(f"mp3_stems {content}: it is the {stem} stem ({hz} Hz)", abs(main_freq(out.path) - hz) < 5, main_freq(out.path))
        check(f"mp3_stems {content}: progress reported, ends at 1", prog and max(prog) == 1.0 and len(prog) >= 3, prog)
        check(f"mp3_stems {content}: file name", out.filename == f"歌 full - {'伴奏' if content == 'instrumental' else '人聲'}.mp3", out.filename)
        pv = X.make_preview(X.get("mp3_stems"), song, opts("mp3_stems", song, content=content))
        pf = X.preview_file(X.get("mp3_stems"), song, opts("mp3_stems", song, content=content))
        check(f"mp3_stems {content}: audio preview = the stem wav", pv["type"] == "audio" and pf == (song.stem(stem), "audio/wav")
              and ("伴奏" if content == "instrumental" else "人聲") in pv["info"], pv)
    msgs = []
    again = X.export_to_file(X.get("mp3_stems"), song, {"content": "vocals"}, X.ExportContext(on_log=msgs.append))
    check("mp3_stems: same options -> cached file", any("先前產生" in m for m in msgs) and again.path.is_file())
    items = X.parse_zip_items(song, [{"format": "mp3_stems", "options": {"content": "instrumental"}}, {"format": "lrc"}])
    z = X.export_zip(song, items, X.ExportContext())
    with zipfile.ZipFile(z.path) as zf:
        names = zf.namelist()
        ok = zf.read("歌 full - 伴奏.mp3")[:3] in (b"ID3", b"\xff\xfb") if "歌 full - 伴奏.mp3" in names else False
    check("ZIP with mp3_stems (伴奏) + lrc", ok and len(names) == 2, names)
    check("no temp files left", not list(song.cache_dir.glob(".tmp-*")))


def ass_time(s: str) -> float:
    h, m, sec = s.split(":")
    return int(h) * 3600 + int(m) * 60 + float(sec)


def ass_events(text: str):
    """[(style, show, [word start times])] of the karaoke Dialogue lines (cumulative \\k / \\kf)."""
    import re

    out = []
    for line in text.splitlines():
        m = re.match(r"Dialogue: \d+,(\d+):(\d\d):(\d\d\.\d\d),(\d+):(\d\d):(\d\d\.\d\d),(Karaoke[AB]),,0,0,0,karaoke,(.*)", line)
        if not m:
            continue
        show = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        hide = int(m.group(4)) * 3600 + int(m.group(5)) * 60 + float(m.group(6))
        t, starts = show, []
        for tag, dur, txt in re.findall(r"\{\\(kf|k)(\d+)\}([^{]*)", m.group(8)):
            if tag == "kf":
                starts.append(round(t, 2))
            t += int(dur) / 100
        out.append((m.group(7), show, hide, starts))
    return out


def sec_mp4(lib: Path):
    song = X.load_song(lib, "full")
    tl = song.export_timeline()
    rows = M.lyric_rows(tl)
    # --- subtitle script: every word starts when the timeline says (the .ass \kf timing)
    ass = M.video_ass(tl, "dark", title=song.title)
    ev = ass_events(ass)
    want = [[round(w["start"], 2) for w in r["words"]] for r in rows]
    check("ASS: one karaoke event per sung line, rows alternate A/B", len(ev) == len(rows)
          and [e[0] for e in ev] == ["KaraokeA" if i % 2 == 0 else "KaraokeB" for i in range(len(rows))])
    worst = max(abs(a - b) for e, w in zip(ev, want) for a, b in zip(e[3], w))
    check("ASS: every \\kf word start == timeline word start (< 10 ms)",
          all(len(e[3]) == len(w) for e, w in zip(ev, want)) and worst <= 0.011, worst)
    plain_ass = X.produce(X.get("ass"), song, {}).data.decode("utf-8-sig")
    check("ASS: events = the .ass export's events (same \\kf text)",
          [x for x in ass.splitlines() if ",karaoke," in x] == [x for x in plain_ass.splitlines() if ",karaoke," in x])
    intro = [x for x in ass.splitlines() if ",Title,," in x]
    check("ASS: title shown before the first line only", len(intro) == 1 and intro[0].endswith("{\\fad(300,300)}歌 full")
          and intro[0].startswith("Dialogue: 1,0:00:00.30,") and ass_time(intro[0].split(",")[2]) < ev[0][1], intro)
    check("ASS: styles = CJK font, two rows around the middle", ",8,60,60,372,1" in ass and ",2,60,60,372,1" in ass
          and f"KaraokeA,{M.pick_font()}," in ass)
    weird = M.video_ass(dict(tl, lyrics=[dict(rows[0], words=[dict(rows[0]["words"][0], text="{\\b1}x")])]), "light", title="a{b}\\c")
    check("ASS: braces / backslashes in text cannot inject override tags", "{\\b1}" not in weird and "a(b)＼c" in weird)
    # --- 720p, dark, original audio
    prog = []
    t0 = time.time()
    out = export("mp4", song, prog, size="720", bg="dark", audio="original")
    took = time.time() - t0
    p = F.probe(out.path)
    st = {s["type"]: s for s in p["streams"]}
    dur = F.duration_of(song.audio_path)
    check("mp4 720p: h264 video + aac audio", st.get("video", {}).get("codec") == "h264" and st.get("audio", {}).get("codec") == "aac"
          and len(p["streams"]) == 2, p)
    check("mp4 720p: 1280x720", (st["video"]["width"], st["video"]["height"]) == (1280, 720))
    check("mp4 720p: length == audio (< 0.5 s)", abs(p["duration"] - dur) < 0.5, (p["duration"], dur))
    check("mp4: audio track = the original (440 Hz)", abs(main_freq(out.path) - 440) < 5, main_freq(out.path))
    check("mp4: progress 0 -> 1 with steps", prog and max(prog) == 1.0 and len(prog) >= 4, prog[:10])
    check("mp4: file name", out.filename == "歌 full - 字幕影片.mp4")
    if VERBOSE:
        print(f"     (30 s song, 720p: {took:.1f}s)")
    # --- sampled frames: before / during / after a line
    for i in (0, len(rows) // 2, len(rows) - 1):
        w = rows[i]["words"]
        band = ROW_BAND[i % 2]
        b_am, b_wh = text_pixels(frame(out.path, w[0]["start"] - 0.3), band)
        m_am, m_wh = text_pixels(frame(out.path, (w[0]["start"] + w[-1]["end"]) / 2), band)
        a_am, a_wh = text_pixels(frame(out.path, w[-1]["end"] + 0.15), band)
        check(f"frames, line {i + 1}: shown but unsung before its first word", b_wh > 300 and b_am < 0.03 * (b_am + b_wh), (b_am, b_wh))
        check(f"frames, line {i + 1}: partly sung in the middle", 0.15 < m_am / max(1, m_am + m_wh) < 0.85, (m_am, m_wh))
        check(f"frames, line {i + 1}: fully sung after its last word", a_am > 300 and a_am > 0.9 * (a_am + a_wh), (a_am, a_wh))
    bg = frame(out.path, 1.0)
    check("frames: plain dark background before the lyrics (#202020)", np.abs(bg[:50, :50] - 32).max() <= 6, bg[0, 0])
    # --- 1080p, black, instrumental
    out2 = export("mp4", song, size="1080", bg="black", audio="instrumental")
    p2 = F.probe(out2.path)
    v2 = next(s for s in p2["streams"] if s["type"] == "video")
    check("mp4 1080p: 1920x1080, length == audio", (v2["width"], v2["height"]) == (1920, 1080) and abs(p2["duration"] - dur) < 0.5, p2)
    check("mp4 instrumental: audio track = the no_vocals stem (220 Hz)", abs(main_freq(out2.path) - 220) < 5, main_freq(out2.path))
    w = rows[1]["words"]
    am, wh = text_pixels(frame(out2.path, w[-1]["end"] + 0.15), ROW_BAND[1])
    check("1080p frame: lyrics rendered (scaled), black background", am > 600 and np.abs(frame(out2.path, 1.0)[:50, :50]).max() <= 6, (am, wh))
    check("mp4 instrumental: file name says 伴奏", out2.filename == "歌 full - 字幕影片 (伴奏).mp4", out2.filename)
    # --- preview (one frame, cached)
    o = opts("mp4", song, bg="light")
    pv = X.make_preview(X.get("mp4"), song, o)
    f1, mime = X.preview_file(X.get("mp4"), song, o)
    im = np.asarray(Image.open(f1).convert("RGB")).astype(np.int16)
    dark_text = ((im[..., 0] < 90) & (im[..., 1] < 90) & (im[..., 2] < 90)).sum()
    check("preview: image of the middle of the song, light theme with dark text", pv["type"] == "image" and mime == "image/png"
          and im.shape == (720, 1280, 3) and abs(int(im[5, 5, 0]) - 0xF2) <= 3 and dark_text > 300, (im[5, 5], dark_text))
    mt = f1.stat().st_mtime_ns
    f2, _ = X.preview_file(X.get("mp4"), song, o)
    check("preview: cached (same file, not redrawn)", f2 == f1 and f2.stat().st_mtime_ns == mt and f1.parent.name == "preview")
    check("preview: no temp files left", not list(f1.parent.glob(".tmp-*")) and not list(song.cache_dir.glob(".tmp-*")))
    check("info line", pv["info"].startswith("1920×1080・淺色背景・原曲・0:30"), pv["info"])
    # --- fonts
    tmpf = song.cache_dir / "fonts"
    (tmpf / "sub").mkdir(parents=True, exist_ok=True)
    (tmpf / "sub" / "msyh.ttc").write_bytes(b"x")
    check("pick_font: first CJK font found (sub folders too); none -> default",
          M.pick_font([tmpf]) == "Microsoft YaHei" and M.pick_font([tmpf / "nope"]) == M.DEFAULT_FONT)
    shutil.rmtree(tmpf)
    fake = song.cache_dir / "fallback.ass"
    fake.write_text(M.video_ass(tl, "dark", font="NoSuchFont XYZ", title=""), encoding="utf-8")
    t = (rows[0]["words"][0]["start"] + rows[0]["words"][-1]["end"]) / 2
    F.run_ffmpeg(X.ExportContext(), ["-f", "lavfi", "-i", "color=c=0x202020:s=1280x720:r=1:d=1", "-vf",
                                     f"setpts=PTS+{t}/TB,ass={fake.name}", "-frames:v", "1", "-update", "1", "fb.png"],
                 cwd=song.cache_dir)
    im = np.asarray(Image.open(song.cache_dir / "fb.png").convert("RGB")).astype(np.int16)
    am, wh = text_pixels(im, ROW_BAND[0])
    check("missing font: libass falls back to a font with Chinese (text drawn)", am + wh > 1500, (am, wh))
    fake.unlink()
    (song.cache_dir / "fb.png").unlink()
    bad = ["-i", "no_such_file.wav", "x.mp3"]
    check("ffmpeg failure -> readable ExportError",
          raises(lambda: F.run_ffmpeg(X.ExportContext(), bad, cwd=song.cache_dir), X.ExportError, "ffmpeg 轉檔失敗"))


def sec_cancel(lib: Path):
    song = X.load_song(lib, "long")
    flag = {"c": False}
    prog = []
    res = {}

    def run():
        try:
            res["out"] = export("mp4", song, prog, cancel=lambda: flag["c"], size="1080")
        except Exception as e:  # noqa: BLE001
            res["err"] = e

    with PopenRecorder() as rec:
        th = threading.Thread(target=run)
        th.start()
        t0 = time.time()
        while time.time() - t0 < 30 and not (rec.ffmpeg_pids() and prog and max(prog) > 0.06):
            time.sleep(0.05)
        pids = rec.ffmpeg_pids()
        running = [p for p in pids if pid_alive(p)]
        flag["c"] = True
        t1 = time.time()
        th.join(30)
    check("cancel: ffmpeg was running (progress > 5 %)", running and max(prog) > 0.05, (pids, max(prog or [0])))
    check("cancel: ExportCancelled, quickly", isinstance(res.get("err"), X.ExportCancelled) and time.time() - t1 < 10, res)
    time.sleep(0.3)
    check("cancel: every ffmpeg process started by the job has ended (by PID)", pids and not any(pid_alive(p) for p in pids), pids)
    check("cancel: no half-made file, nothing cached", not list(song.cache_dir.glob(".tmp-*")) and not list(song.cache_dir.glob("mp4-*")),
          [p.name for p in song.cache_dir.iterdir()] if song.cache_dir.exists() else [])


# ------------------------------------------------------------------ mp4_video (fake yt-dlp: nothing is downloaded)
class FakeYDL:
    calls: list = []
    info: dict = {}
    mode = "ok"
    sample: Path | None = None

    def __init__(self, params):
        self.params = params
        FakeYDL.calls.append(("init", params))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=True):
        FakeYDL.calls.append(("extract", url, download))
        if FakeYDL.mode == "network":
            import yt_dlp

            raise yt_dlp.utils.DownloadError("ERROR: [youtube] x: Unable to download API page: <urlopen error [Errno 11001] getaddrinfo failed>")
        return dict(FakeYDL.info)

    def process_ie_result(self, info, download=True):
        FakeYDL.calls.append(("download", info.get("id")))
        out = Path(self.params["outtmpl"]["default"].replace("%(ext)s", "mp4"))
        n = 100 if FakeYDL.mode == "slow" else 4
        tot = sum(f.get("filesize") or 0 for f in info.get("requested_formats") or []) or n * 1000
        for i in range(n):
            for h in self.params["progress_hooks"]:
                h({"status": "downloading", "filename": str(out) + ".part", "downloaded_bytes": (i + 1) * tot // n,
                   "total_bytes": tot, "info_dict": info})
            if FakeYDL.mode == "slow":
                time.sleep(0.05)
        out.write_bytes(b"partial")
        for h in self.params.get("postprocessor_hooks") or []:
            h({"status": "started", "postprocessor": "Merger", "info_dict": info})
        shutil.copy2(FakeYDL.sample, out)


def sec_video(lib: Path, tmp: Path):
    import yt_dlp

    song = X.load_song(lib, "full")
    exp = X.get("mp4_video")
    check("mp4_video: id from meta.json, canonical URL", YV.video_id(song) == VID and YV.video_url(VID) == f"https://www.youtube.com/watch?v={VID}")
    pv = X.make_preview(exp, song, opts("mp4_video", song))
    check("mp4_video preview: rights note", pv["type"] == "none" and "請確認你有使用權" in pv["text"] and "請確認你有使用權" in pv["info"], pv)
    check("mp4_video: quality option 720 (default) / 1080", [o.id for o in exp.options_for(song)] == ["quality"]
          and opts("mp4_video", song) == {"quality": 720} and opts("mp4_video", song, quality="1080") == {"quality": 1080})
    # options without the server: the same defaults as server.py
    check("no server loaded -> default limits", YV.server_module() is None and YV.limits() == {"max_duration": 900, "max_filesize": 100 << 20})
    o = YV.ydl_options(X.ExportContext(), tmp, 720)
    check("yt-dlp options: youtube extractor only, no playlists, max_filesize",
          o["allowed_extractors"] == ["youtube"] and o["noplaylist"] is True and o["max_filesize"] == 100 << 20, o)
    check("yt-dlp options: match_filter refuses > 15 min / live / playlists, passes a normal video",
          o["match_filter"]({"duration": 901}) and o["match_filter"]({"duration": 200, "is_live": True})
          and o["match_filter"]({"_type": "playlist", "entries": []}) and o["match_filter"]({"duration": 200}) is None
          and o["match_filter"]({"duration": 901}, incomplete=True) is None)
    check("yt-dlp options: format <= 720p, size filter, mp4 output, files only in the temp folder",
          "[height<=720]" in o["format"] and f"[filesize<?{100 << 20}]" in o["format"] and o["merge_output_format"] == "mp4"
          and Path(o["outtmpl"]["default"]).parent == tmp and o["writethumbnail"] is False and o["cachedir"] is False)
    with yt_dlp.YoutubeDL(dict(o, logger=None, quiet=True)) as y:
        sel = y.build_format_selector(o["format"])
    check("yt-dlp accepts the options and the format selector (offline)", callable(sel))
    # inside the server process: the server's LIMITS (incl. --max-duration / --max-filesize) are used
    import server

    keep = dict(server.LIMITS)
    try:
        server.LIMITS.update(max_duration=120, max_filesize=5 << 20)
        o2 = YV.ydl_options(X.ExportContext(), tmp, 1080)
        check("server loaded: its LIMITS apply (max_filesize, match_filter, format)", YV.server_module() is server
              and o2["max_filesize"] == 5 << 20 and o2["match_filter"]({"duration": 121}) and o2["match_filter"]({"duration": 100}) is None
              and f"[filesize<?{5 << 20}]" in o2["format"] and "[height<=1080]" in o2["format"], o2["format"])
        check("server loaded: same base options as the audio download (socket_timeout, retries)",
              o2["socket_timeout"] == server.ydl_opts()["socket_timeout"] and o2["retries"] == server.ydl_opts()["retries"])
        check("server loaded: video_problem = server.video_problem", YV.video_problem({"duration": 121}) == server.video_problem({"duration": 121}))
    finally:
        server.LIMITS.clear()
        server.LIMITS.update(keep)
        del sys.modules["server"]
    # a fake YoutubeDL: what the exporter asks for and how it reacts (no network)
    sample = tmp / "sample.mp4"
    ff("-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=2", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
       "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", sample)
    FakeYDL.sample = sample
    good = {"id": VID, "duration": 200, "height": 720, "title": "影片",
            "requested_formats": [{"filesize": 8 << 20}, {"filesize": 2 << 20}]}
    real = yt_dlp.YoutubeDL
    yt_dlp.YoutubeDL = FakeYDL
    try:
        FakeYDL.calls, FakeYDL.info, FakeYDL.mode = [], good, "ok"
        prog = []
        out = export("mp4_video", song, prog)
        params = FakeYDL.calls[0][1]
        check("download: canonical URL of the stored id, extract then download",
              [c[0] for c in FakeYDL.calls] == ["init", "extract", "download"] and FakeYDL.calls[1][1] == f"https://www.youtube.com/watch?v={VID}"
              and FakeYDL.calls[1][2] is False)
        check("download: the safety options reach yt-dlp", params["allowed_extractors"] == ["youtube"] and params["noplaylist"] is True
              and params["max_filesize"] == 100 << 20 and params["match_filter"]({"duration": 901}))
        p = F.probe(out.path)
        check("download: result = the merged mp4 (video + audio), cached as a job result",
              sorted(s["type"] for s in p["streams"]) == ["audio", "video"] and out.path.parent == song.cache_dir
              and out.filename == "歌 full - 原影片.mp4", p)
        check("download: progress from the hooks", prog and max(prog) == 1.0 and any(0.3 < x < 0.9 for x in prog), prog)
        check("download: temp folder removed", not list(song.cache_dir.glob(".tmp-*")))
        for name, info, want in (("too long", dict(good, duration=901), "太長"), ("live", dict(good, is_live=True), "直播"),
                                 ("unknown length", dict(good, duration=None), "長度"),
                                 ("too big", dict(good, requested_formats=[{"filesize": 90 << 20}, {"filesize": 20 << 20}]), "太大"),
                                 ("other id", dict(good, id="zzzzzzzzzzz"), "id"),
                                 ("playlist", {"_type": "playlist", "entries": [], "id": VID}, "播放清單")):
            FakeYDL.calls, FakeYDL.info = [], info
            s2 = X.load_song(lib, "full")
            check(f"refused before downloading: {name}", raises(lambda: export("mp4_video", s2, quality="1080"), X.ExportError, want)
                  and "download" not in [c[0] for c in FakeYDL.calls], FakeYDL.calls[-1:])
        FakeYDL.calls, FakeYDL.info, FakeYDL.mode = [], good, "network"
        err = None
        try:
            export("mp4_video", song, quality="1080")
        except X.ExportError as e:
            err = str(e)
        check("network failure: readable message", err and err.startswith("下載原影片失敗：") and "Unable to download" in err
              and "Traceback" not in err, err)
        FakeYDL.calls, FakeYDL.info, FakeYDL.mode = [], good, "slow"
        flag = {"c": False}
        threading.Timer(0.4, lambda: flag.update(c=True)).start()
        t0 = time.time()
        check("download cancel: ExportCancelled from the progress hook", raises(lambda: export("mp4_video", song, cancel=lambda: flag["c"], quality="1080"),
                                                                                X.ExportCancelled) and time.time() - t0 < 4)
        check("download cancel: partial files removed, nothing cached", not list(song.cache_dir.glob(".tmp-*"))
              and len(list(song.cache_dir.glob("mp4_video-*"))) == 1)  # only the 720p one from before
    finally:
        yt_dlp.YoutubeDL = real
    check("not from YouTube: unavailable", raises(lambda: X.require(exp, X.load_song(lib, "nostems")), X.ExportUnavailable, "YouTube"))


# ------------------------------------------------------------------ server
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def child_processes(pid: int) -> list[tuple[int, str]]:
    """All descendants (pid, name) of a process (the venv's python.exe is a launcher: the server
    runs as its child, ffmpeg as a grandchild)."""
    if os.name != "nt":
        return []
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId) $($_.ParentProcessId) $($_.Name)\" }"],
                       capture_output=True, text=True, timeout=60, **NOWIN)
    kids: dict[int, list] = {}
    for line in r.stdout.splitlines():
        a = line.strip().split(" ", 2)
        if len(a) == 3 and a[0].isdigit() and a[1].isdigit():
            kids.setdefault(int(a[1]), []).append((int(a[0]), a[2]))
    out, todo = [], [pid]
    while todo:
        for c in kids.get(todo.pop(), []):
            if c[0] != pid and c not in out:
                out.append(c)
                todo.append(c[0])
    return out


def sec_server(lib: Path, tmp: Path):
    port = free_port()
    log = open(tmp / "server.log", "w", encoding="utf-8")
    srv = subprocess.Popen([sys.executable, str(ROOT / "server.py"), "--port", str(port), "--quiet", "--library", str(lib)],
                           cwd=str(ROOT), env=dict(os.environ, PYTHONIOENCODING="utf-8"), stdout=log, stderr=log, **NOWIN)

    def req(method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        try:
            h = dict(headers or {})
            if body is not None:
                body = json.dumps(body).encode("utf-8")
                h["Content-Type"] = "application/json"
            c.request(method, path, body=body, headers=h)
            r = c.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            c.close()

    def jreq(method, path, body=None):
        st, h, b = req(method, path, body)
        return st, (json.loads(b) if h.get("content-type", "").startswith("application/json") else b)

    def wait_job(jid, until=("done", "error", "cancelled"), timeout=120):
        t0 = time.time()
        while time.time() - t0 < timeout:
            st, v = jreq("GET", f"/api/jobs/{jid}")
            if st == 200 and v["status"] in until:
                return v
            time.sleep(0.1)
        return {"status": "timeout"}

    try:
        for _ in range(150):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/library", timeout=1).read()
                break
            except OSError:
                time.sleep(0.1)
        st, d = jreq("GET", "/api/export/full")
        f = {x["id"]: x for x in d["formats"]} if st == 200 else {}
        check("server: describe lists the media formats", st == 200 and all(f.get(i, {}).get("available") for i in ("mp3_stems", "mp4", "mp4_video")), st)
        st, p = jreq("GET", "/api/export/full/mp4/preview?size=720&bg=black&audio=original")
        check("server: mp4 preview -> image URL", st == 200 and p["type"] == "image" and p["url"].startswith("/api/export/full/mp4/preview/file?"), p)
        if st == 200:
            st, h, b = req("GET", p["url"])
            check("server: preview image served", st == 200 and h.get("content-type") == "image/png" and b[:4] == b"\x89PNG", (st, h.get("content-type")))
        st, p = jreq("GET", "/api/export/full/mp3_stems/preview?content=vocals")
        st2, h, b = req("GET", p["url"], headers={"Range": "bytes=0-99"}) if st == 200 else (st, {}, b"")
        check("server: stem preview = wav with Range", st2 == 206 and len(b) == 100 and b[:4] == b"RIFF", (st, st2))
        st, _, _ = req("GET", "/api/export/full/mp3_stems?content=vocals")
        check("server: GET of a job format -> 400", st == 400)
        st, v = jreq("POST", "/api/export/nostems/mp3_stems", {"options": {}})
        check("server: no stems -> 409 with the reason (not 500)", st == 409 and "重新分析" in v.get("error", ""), (st, v))
        st, v = jreq("POST", "/api/export/nostems/mp4", {"options": {"audio": "instrumental"}})
        check("server: disabled choice -> 400", st == 400, (st, v))
        st, v = jreq("POST", "/api/export/full/mp4", {"options": {"size": 1080, "bg": "nope"}})
        check("server: bad option -> 400", st == 400, (st, v))
        st, v = jreq("POST", "/api/export/full/mp3_stems", {"options": {"content": "instrumental"}})
        j = wait_job(v["job"]) if st == 200 else {}
        ok = j.get("status") == "done"
        if ok:
            st, h, b = req("GET", j["result"]["url"])
            name = unquote(h.get("content-disposition", "").split("filename*=UTF-8''", 1)[-1])
            ok = st == 200 and name == "歌 full - 伴奏.mp3" and len(b) == j["result"]["size"] and h.get("content-type") == "audio/mpeg"
        check("server: mp3_stems job -> download with the Chinese name", ok, j)
        # cancel a running video job: the server's ffmpeg child process ends
        st, v = jreq("POST", "/api/export/long/mp4", {"options": {"size": 1080}})
        jid = v.get("job") if st == 200 else None
        t0, ff_pids = time.time(), []
        while jid and time.time() - t0 < 60:
            s, jv = jreq("GET", f"/api/jobs/{jid}")
            if jv.get("status") == "running" and jv.get("progress", 0) > 0.06:
                if os.name == "nt":
                    ff_pids = [p for p, n in child_processes(srv.pid) if n.lower().startswith("ffmpeg")]
                break
            if jv.get("status") in ("done", "error", "cancelled"):
                break
            time.sleep(0.1)
        st, _ = jreq("POST", f"/api/jobs/{jid}/cancel", {})
        j = wait_job(jid, timeout=20)
        time.sleep(0.3)
        check("server: cancel -> status cancelled", st == 200 and j.get("status") == "cancelled", j.get("status"))
        if os.name == "nt":
            check("server: the job's ffmpeg was running and is gone after cancel (by PID)", ff_pids and not any(pid_alive(p) for p in ff_pids)
                  and not [n for _, n in child_processes(srv.pid) if n.lower().startswith("ffmpeg")], ff_pids)
        check("server: cancelled -> no half-made file", not list((lib / "long" / "long_export").glob(".tmp-*"))
              and not list((lib / "long" / "long_export").glob("mp4-*")))
    finally:
        if os.name == "nt":  # the whole tree of our server, by PID (the venv python.exe is a launcher)
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(srv.pid)], capture_output=True, **NOWIN)
        else:
            srv.terminate()
        try:
            srv.wait(10)
        except subprocess.TimeoutExpired:
            srv.kill()
        log.close()
        if fails:
            print("---- server log (tail)\n" + "\n".join((tmp / "server.log").read_text(encoding="utf-8", errors="replace").splitlines()[-20:]))


# ------------------------------------------------------------------ an analysed song (optional, timing)
def sec_real(src: Path, tmp: Path):
    slug = src.name
    lib = tmp / "真歌 測試" / "library"
    d = lib / slug
    (d / f"{slug}_work").mkdir(parents=True)
    for f in (f"{slug}.mp3", f"{slug}.timeline.json", "meta.json"):
        shutil.copy2(src / f, d / f)
    for f in ("vocals.wav", "no_vocals.wav"):
        if (src / f"{slug}_work" / f).exists():
            shutil.copy2(src / f"{slug}_work" / f, d / f"{slug}_work" / f)
    song = X.load_song(lib, slug)
    dur = F.duration_of(song.audio_path)
    print(f"     song: {slug} ({dur:.0f} s)")
    for content in ("instrumental", "vocals"):
        t0 = time.time()
        out = export("mp3_stems", song, content=content)
        took = time.time() - t0
        ln = F.duration_of(out.path)
        check(f"real song mp3_stems {content}: length == original (< 0.5 s)", abs(ln - dur) < 0.5, (ln, dur))
        print(f"     mp3_stems {content}: {took:.1f} s, {out.size / 2**20:.1f} MB")
    for size in ("1080", "720"):
        t0 = time.time()
        out = export("mp4", song, size=size)
        took = time.time() - t0
        p = F.probe(out.path)
        v = next(s for s in p["streams"] if s["type"] == "video")
        check(f"real song mp4 {size}p: h264 {size}p, length == audio", v["codec"] == "h264" and v["height"] == int(size)
              and abs(p["duration"] - dur) < 0.5, p)
        check(f"real song mp4 {size}p: produced in under half the song's length", took < dur / 2, f"{took:.1f}s")
        print(f"     mp4 {size}p: {took:.1f} s for a {dur / 60:.1f} min song ({took / dur * 60:.1f} s per minute), {out.size / 2**20:.1f} MB")


def main():
    tmp = Path(tempfile.mkdtemp(prefix="autostrum_media_test_"))
    sections = [("registry", lambda: sec_registry(lib)), ("mp3_stems", lambda: sec_stems(lib)), ("mp4", lambda: sec_mp4(lib)),
                ("cancel", lambda: sec_cancel(lib)), ("mp4_video (fake yt-dlp)", lambda: sec_video(lib, tmp))]
    if not args.no_server:
        sections.append(("server", lambda: sec_server(lib, tmp)))
    if args.song:
        sections.append(("real song", lambda: sec_real(Path(args.song).resolve(), tmp)))
    try:
        t0 = time.time()
        lib = make_lib(tmp)
        print(f"fixtures ({time.time() - t0:.1f}s)", flush=True)
        for name, fn in sections:
            n = len(fails)
            t0 = time.time()
            try:
                fn()
            except Exception:  # noqa: BLE001
                import traceback

                traceback.print_exc()
                check(f"{name}: no exception", False)
            print(f"{'ok  ' if len(fails) == n else 'FAIL'} {name} ({time.time() - t0:.1f}s)", flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAIL: ' + ', '.join(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
