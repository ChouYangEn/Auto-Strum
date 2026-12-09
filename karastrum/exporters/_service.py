"""What server.py calls: describe a song's formats, validate options, produce files and previews,
background jobs with a per-options cache, ZIP packages, and the check of an uploaded timeline.json.
Standard library only."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import os
import re
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import quote

from .. import paths
from ..sheet import Voicing, transform_timeline
from ._base import (ExportContext, ExportError, Exporter, ExportUnavailable, Song, all_exporters, broken_modules,
                    clean_text, get, GROUPS, missing_modules)

TEXT_PREVIEW_MAX = 200_000
CACHE_KEEP = 24          # newest cached files kept per song
ZIP_MAX_ITEMS = 20
BINARY_EXT = {"mp3", "mp4", "m4a", "wav", "png", "jpg", "pdf", "pptx", "zip"}
PIP_NAMES = {"pptx": "python-pptx", "yt_dlp": "yt-dlp", "imageio_ffmpeg": "imageio-ffmpeg", "PIL": "Pillow"}

# Common combinations shown under the package list. A preset appears once all its formats are
# registered (the other export tracks add pdf / mp3_stems / openlyrics / pptx).
PRESETS = [
    {"id": "band", "label": "樂手包", "desc": "歌譜 PDF + MP3 伴奏",
     "items": [{"format": "pdf"}, {"format": "mp3_stems", "options": {"content": "instrumental"}}]},
    {"id": "projection", "label": "交給放映同工", "desc": "OpenLyrics + TXT + PPTX",
     "items": [{"format": "openlyrics"}, {"format": "txt"}, {"format": "pptx"}]},
    {"id": "sing", "label": "練唱包", "desc": "MP3 原曲 + LRC + ASS 卡拉OK字幕",
     "items": [{"format": "mp3"}, {"format": "lrc"}, {"format": "ass"}]},
]


def load_song(library, slug) -> Song:
    """Song of the library; ValueError for a bad slug, SongNotFound when there is no mp3."""
    return Song(library, slug)


# ------------------------------------------------------------------ availability
def install_hint(mods) -> str:
    names = " ".join(PIP_NAMES.get(m, m) for m in mods)
    if paths.is_installed():
        return "到「設定」頁安裝元件"
    return f".venv\\Scripts\\python -m pip install {names}"


def availability(exp: Exporter, song: Song) -> dict | None:
    """None when the format can be produced, else {"kind", "reason", "install"}.
    kind: analysis (not analysed) | lyrics | audio | component (module missing) | other"""
    for n in exp.needs:
        if n == "timeline" and not song.has_timeline:
            return {"kind": "analysis", "reason": "分析完成後才能匯出", "install": None}
        if n == "lyrics" and not song.lyric_lines():
            return {"kind": "lyrics", "reason": "需要歌詞（在工作區貼上歌詞）", "install": None}
        if n == "audio" and not song.audio_path.is_file():
            return {"kind": "audio", "reason": "找不到音檔", "install": None}
    miss = missing_modules(exp)
    if miss:
        return {"kind": "component", "reason": "需要安裝元件（" + "、".join(PIP_NAMES.get(m, m) for m in miss) + "）",
                "install": exp.install or install_hint(miss)}
    if exp.check:
        r = exp.check(song)
        if isinstance(r, dict) and r.get("reason"):
            return {"kind": r.get("kind") or "other", "reason": str(r["reason"]), "install": r.get("install")}
        if r:
            return {"kind": "other", "reason": str(r), "install": None}
    return None


def require(exp: Exporter, song: Song):
    a = availability(exp, song)
    if a:
        raise ExportUnavailable(a["reason"], a["kind"], a["install"])


# ------------------------------------------------------------------ options
def parse_options(exp: Exporter, song: Song, raw: Mapping | None) -> dict:
    """Validated options (defaults filled in). Unknown names or values outside the schema -> ValueError."""
    raw = dict(raw or {})
    known = {o.id: o for o in exp.options_for(song)}
    unknown = sorted(k for k in raw if k not in known)
    if unknown:
        raise ValueError("未知的參數：" + "、".join(str(k)[:32] for k in unknown[:5]))
    return {oid: o.parse(raw.get(oid)) for oid, o in known.items()}


def voicing_for(song: Song, opts: Mapping) -> Voicing | None:
    """Transpose / capo / chord mode of options that have them (None for formats without chords)."""
    if "transpose" not in opts and "capo" not in opts:
        return None
    return Voicing(song.key, opts.get("transpose", 0), opts.get("capo", 0), opts.get("chords", "shape"))


def chord_timeline(song: Song, opts: Mapping) -> dict | None:
    """The song's timeline as a chord format should write it: user title + transpose / capo applied."""
    tl = song.export_timeline()
    v = voicing_for(song, opts)
    return transform_timeline(tl, v) if (tl is not None and v is not None) else tl


def default_info(exp: Exporter, song: Song, opts: Mapping) -> str:
    v = voicing_for(song, opts)
    return v.describe() if v is not None else ""


# ------------------------------------------------------------------ file names
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESERVED = re.compile(r"(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])", re.I)


def safe_filename(name: str, max_len: int = 150) -> str:
    """A file name Windows accepts: no <>:"/\\|?* or control characters, no trailing dot/space,
    no reserved device name; at most max_len characters (the extension is kept)."""
    name = re.sub(r"\s+", " ", _BAD_CHARS.sub(" ", clean_text(name, 1000))).strip(" .")
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem or len(ext) > 16 or " " in ext:
        stem, ext = name, ""
    stem = stem.strip(" .") or "AutoStrum"
    if _RESERVED.fullmatch(stem.split(".")[0]):
        stem = "_" + stem
    room = max(8, max_len - (len(ext) + 1 if ext else 0))
    stem = stem[:room].rstrip(" .") or "AutoStrum"
    return f"{stem}.{ext}" if ext else stem


def filename_for(exp: Exporter, song: Song, opts: Mapping) -> str:
    """"<title> - <kind>[ (<key>[, Capo n])].<ext>" unless the format names its files itself."""
    if exp.filename:
        base = exp.filename(song, opts)
    else:
        base = f"{song.title[:90]} - {exp.kind}"
        v = voicing_for(song, opts)
        if v is not None and song.key:
            base += f" ({v.actual_key}" + (f", Capo {v.capo}" if v.capo else "") + ")"
    return safe_filename(f"{base}.{exp.ext}")


def content_disposition(filename: str, disposition: str = "attachment") -> str:
    """RFC 6266 / 5987: an ASCII fallback name plus the UTF-8 name (filename*)."""
    stem, dot, ext = filename.rpartition(".")
    if not dot:
        stem, ext = filename, ""
    fb = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9.()-]+", "_", stem)).strip("._")
    if not re.search(r"[A-Za-z0-9]", fb):
        fb = "karastrum"
    ext = re.sub(r"[^A-Za-z0-9.]", "", ext)
    fb = fb + (f".{ext}" if ext else "")
    return f"{disposition}; filename=\"{fb}\"; filename*=UTF-8''{quote(filename, safe='')}"


# ------------------------------------------------------------------ producing
@dataclass
class Output:
    filename: str
    mime: str
    data: bytes | None = None
    path: Path | None = None

    @property
    def size(self) -> int:
        return len(self.data) if self.data is not None else self.path.stat().st_size


def _as_output(exp: Exporter, filename: str, res, ctx: ExportContext) -> Output:
    if isinstance(res, str):
        return Output(filename, exp.mime, data=res.encode("utf-8"))
    if isinstance(res, (bytes, bytearray)):
        return Output(filename, exp.mime, data=bytes(res))
    if isinstance(res, Path):
        if not res.is_file():
            raise ExportError("產生的檔案不見了")
        if res in ctx._temps:  # a temp file of a direct build: read it, the temp is deleted afterwards
            return Output(filename, exp.mime, data=res.read_bytes())
        return Output(filename, exp.mime, path=res)
    raise TypeError(f"{exp.id}.build returned {type(res).__name__}")


def produce(exp: Exporter, song: Song, opts: Mapping, ctx: ExportContext | None = None) -> Output:
    """Build the file now (direct formats; also used for each direct item of a ZIP)."""
    require(exp, song)
    own = ctx is None
    ctx = ctx or ExportContext(work_dir=song.cache_dir)
    if ctx.work_dir is None:
        ctx.work_dir = song.cache_dir
    try:
        res = exp.build(song, dict(opts), ctx)
        return _as_output(exp, filename_for(exp, song, opts), res, ctx)
    finally:
        if own:
            ctx.cleanup()


def _cache_key(*parts) -> str:
    raw = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def prune_cache(d: Path, keep: int = CACHE_KEEP):
    """Keep the newest ``keep`` files of a song's export cache; drop temp files older than a day."""
    try:
        files = [p for p in d.iterdir() if p.is_file()]
    except OSError:
        return
    now = time.time()
    done = []
    for p in files:
        if p.name.startswith(".tmp-"):
            try:
                if now - p.stat().st_mtime > 86400:
                    p.unlink(missing_ok=True)
            except OSError:
                pass
        else:
            done.append(p)
    done.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    for p in done[keep:]:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def export_to_file(exp: Exporter, song: Song, opts: Mapping, ctx: ExportContext) -> Output:
    """Background (job) build: the result is a file in the song's export cache, reused when the
    same format is asked for again with the same options and unchanged inputs."""
    require(exp, song)
    fname = filename_for(exp, song, opts)
    target = song.cache_dir / f"{exp.id}-{_cache_key(exp.id, exp.version, dict(opts), song.fingerprint())}.{exp.ext}"
    if target.is_file():
        try:
            os.utime(target)
        except OSError:
            pass
        ctx.progress(1.0, "使用先前產生的檔案（選項與內容都沒變）")
        return Output(fname, exp.mime, path=target)
    song.cache_dir.mkdir(parents=True, exist_ok=True)
    if ctx.work_dir is None:
        ctx.work_dir = song.cache_dir
    try:
        res = exp.build(song, dict(opts), ctx)
        ctx.check()
        if isinstance(res, Path):
            if not res.is_file():
                raise ExportError("產生的檔案不見了")
            if res not in ctx._temps:  # an existing file (e.g. the library mp3): served as it is
                return Output(fname, exp.mime, path=res)
            os.replace(res, target)
        elif isinstance(res, (str, bytes, bytearray)):
            tmp = ctx.temp("." + exp.ext)
            tmp.write_bytes(res.encode("utf-8") if isinstance(res, str) else bytes(res))
            os.replace(tmp, target)
        else:
            raise TypeError(f"{exp.id}.build returned {type(res).__name__}")
    finally:
        ctx.cleanup()
    prune_cache(song.cache_dir)
    ctx.progress(1.0)
    return Output(fname, exp.mime, path=target)


def _unique(name: str, used: set) -> str:
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    out, n = name, 2
    while out.lower() in used:
        out = f"{stem} ({n})" + (f".{ext}" if ext else "")
        n += 1
    used.add(out.lower())
    return out


def zip_filename(song: Song) -> str:
    return safe_filename(f"{song.title[:90]} - 匯出.zip")


def parse_zip_items(song: Song, items) -> list[tuple[Exporter, dict]]:
    """[{"format": id, "options": {...}}] -> [(exporter, options)]; ValueError / ExportUnavailable."""
    if not isinstance(items, list) or not items:
        raise ValueError("打包清單是空的")
    if len(items) > ZIP_MAX_ITEMS:
        raise ValueError(f"一次最多打包 {ZIP_MAX_ITEMS} 個檔案")
    out, seen = [], set()
    for it in items:
        if not isinstance(it, dict) or not isinstance(it.get("format"), str):
            raise ValueError("打包清單格式不對")
        exp = get(it["format"])
        if exp is None:
            raise ValueError("沒有這種匯出格式：" + it["format"][:32])
        if not exp.zip:
            raise ValueError(f"{exp.label} 不能放進 ZIP")
        o = it.get("options") or {}
        if not isinstance(o, dict):
            raise ValueError("打包清單格式不對")
        opts = parse_options(exp, song, o)
        require(exp, song)
        k = _cache_key(exp.id, opts)
        if k not in seen:
            seen.add(k)
            out.append((exp, opts))
    return out


def export_zip(song: Song, items: list[tuple[Exporter, dict]], ctx: ExportContext) -> Output:
    """One ZIP with every item (job formats are produced / taken from the cache first)."""
    fname = zip_filename(song)
    key = _cache_key("zip", [(e.id, e.version, dict(o)) for e, o in items], song.fingerprint())
    target = song.cache_dir / f"zip-{key}.zip"
    if target.is_file():
        ctx.progress(1.0, "使用先前打包的檔案（內容都沒變）")
        return Output(fname, "application/zip", path=target)
    song.cache_dir.mkdir(parents=True, exist_ok=True)
    if ctx.work_dir is None:
        ctx.work_dir = song.cache_dir
    tmp = ctx.temp(".zip")
    used: set = set()
    n = len(items)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for i, (exp, opts) in enumerate(items):
                ctx.check()
                ctx.progress(i / n, f"（{i + 1}/{n}）{exp.group_label} {exp.label}")
                sub = ctx.child(i / n, (i + 1) / n)
                out = export_to_file(exp, song, opts, sub) if exp.mode == "job" else produce(exp, song, opts, sub)
                sub.cleanup()
                name = _unique(out.filename, used)
                ct = zipfile.ZIP_STORED if exp.ext.rsplit(".", 1)[-1] in BINARY_EXT else zipfile.ZIP_DEFLATED
                if out.path is not None:
                    z.write(out.path, name, compress_type=ct)
                else:
                    zi = zipfile.ZipInfo(name, time.localtime()[:6])
                    zi.compress_type = ct
                    zi.external_attr = 0o644 << 16
                    z.writestr(zi, out.data)
        ctx.check()
        os.replace(tmp, target)
    finally:
        ctx.cleanup()
    prune_cache(song.cache_dir)
    ctx.progress(1.0, f"完成：{n} 個檔案")
    return Output(fname, "application/zip", path=target)


# ------------------------------------------------------------------ previews
def make_preview(exp: Exporter, song: Song, opts: Mapping) -> dict:
    """What the page shows for these options:
    {"format", "type", "filename", "info", ...} plus, by type,
      text:   "text", "truncated"          iframe: "html" (static page, shown sandboxed)
      audio / image: "file": true  (the server turns it into a URL: .../preview/file?<same options>)
      slides: "slides": [{"label", "lines": [..]}], "theme", "total"      none: optional "text" note"""
    require(exp, song)
    ctx = ExportContext(work_dir=song.cache_dir)
    try:
        if exp.make_preview:
            p = dict(exp.make_preview(song, dict(opts), ctx) or {})
        elif exp.preview == "text":
            out = produce(exp, song, opts, ctx)
            data = out.data if out.data is not None else out.path.read_bytes()[: TEXT_PREVIEW_MAX * 4]
            p = {"type": "text", "text": data.decode("utf-8-sig", "replace")}
        elif exp.preview in ("audio", "image") and exp.mode == "direct":
            p = {"type": exp.preview, "file": True}
        else:
            p = {"type": "none"}
    finally:
        ctx.cleanup()
    t = p.get("type") or exp.preview
    out = {"format": exp.id, "type": t, "filename": filename_for(exp, song, opts),
           "info": (exp.info(song, opts) if exp.info else default_info(exp, song, opts)) or ""}
    if t == "text":
        text = str(p.get("text") or "")
        out.update(text=text[:TEXT_PREVIEW_MAX], truncated=len(text) > TEXT_PREVIEW_MAX)
    elif t == "iframe":
        out["html"] = str(p.get("html") or "")
    elif t in ("audio", "image"):
        out["file"] = True
    elif t == "slides":
        slides = []
        for s in (p.get("slides") or [])[:60]:
            if isinstance(s, dict):
                slides.append({"label": clean_text(s.get("label") or "", 60),
                               "lines": [clean_text(x, 300) for x in (s.get("lines") or [])][:8]})
        out.update(slides=slides, theme=str(p.get("theme") or "black"), total=int(p.get("total") or len(slides)))
    else:
        out["type"] = "none"
        out["text"] = clean_text(p.get("text") or "", 300)
    if exp.fallback:
        fb = exp.fallback(song, dict(opts)) or {}
        url = fb.get("url")
        if isinstance(url, str) and url.startswith("/") and not url.startswith("//") and "\\" not in url:
            out["fallback"] = {"label": clean_text(fb.get("label") or "改用瀏覽器開啟", 40), "url": url,
                               "note": clean_text(fb.get("note") or "", 160)}
    return out


def preview_file(exp: Exporter, song: Song, opts: Mapping) -> tuple[Path, str]:
    """(file, mime) behind an audio / image preview. The file must last (cache / library), not a temp."""
    require(exp, song)
    ctx = ExportContext(work_dir=song.cache_dir)
    try:
        if exp.make_preview:
            p = dict(exp.make_preview(song, dict(opts), ctx) or {})
            path, mime = p.get("path"), p.get("mime")
        else:
            out = produce(exp, song, opts, ctx)
            path, mime = out.path, out.mime
    finally:
        ctx.cleanup()
    if not isinstance(path, Path) or not path.is_file():
        raise ExportError("這個格式沒有可播放／顯示的預覽")
    return path, mime or exp.mime


# ------------------------------------------------------------------ describe (GET /api/export/<slug>)
def _date(p: Path) -> str | None:
    try:
        return _dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d")
    except OSError:
        return None


def song_json(song: Song) -> dict:
    tl = song.timeline()
    dur = song.meta.get("duration")
    if not isinstance(dur, (int, float)) and tl:
        dur = tl.get("duration")
    return {
        "slug": song.slug, "title": song.title, "video_title": song.video_title, "display_title": song.display_title,
        "duration": dur if isinstance(dur, (int, float)) else None,
        "key": song.key, "capo": (tl or {}).get("capo") if isinstance((tl or {}).get("capo"), int) else 0,
        "has_timeline": tl is not None, "has_lyrics_file": song.lyrics_path.is_file(),
        "has_lyrics": bool(song.lyric_lines()),
        "timeline_source": song.timeline_source,
        "timeline_date": _date(song.timeline_path) if tl is not None else None,
        "analysis_date": _date(song.orig_timeline_path) if song.timeline_source == "uploaded" else (
            _date(song.timeline_path) if tl is not None else None),
        "audio": f"/library/{song.slug}/{song.slug}.mp3",
        "timeline": f"/library/{song.slug}/{song.slug}.timeline.json" if tl is not None else None,
        "stems": {n: song.stem(n) is not None for n in ("vocals", "no_vocals")},
    }


def format_json(exp: Exporter, song: Song) -> dict:
    av = availability(exp, song)
    opts = exp.options_for(song)
    defaults = {o.id: o.default for o in opts}
    return {
        "id": exp.id, "group": exp.group, "group_label": exp.group_label, "label": exp.label, "desc": exp.desc,
        "kind": exp.kind, "ext": exp.ext, "mode": exp.mode, "preview": exp.preview, "advanced": exp.advanced,
        "zip": exp.zip, "available": av is None, "reason": av["reason"] if av else None,
        "reason_kind": av["kind"] if av else None, "install": av["install"] if av else None,
        "options": [o.to_json() for o in opts], "filename": filename_for(exp, song, defaults),
    }


def describe(song: Song) -> dict:
    """Everything export.html needs to draw itself for one song."""
    formats, by_id = [], {}
    for e in all_exporters():
        try:
            f = format_json(e, song)
        except Exception as ex:  # noqa: BLE001 - one broken format must not hide the others
            import sys
            import traceback

            sys.stderr.write(f"[exporters] describe {e.id} failed: {ex!r}\n{traceback.format_exc()}")
            continue
        formats.append(f)
        by_id[e.id] = (e, f)
    presets = []
    for p in PRESETS:
        if not all(it["format"] in by_id for it in p["items"]):
            continue
        items, reason = [], None
        try:
            for it in p["items"]:
                e, f = by_id[it["format"]]
                o = parse_options(e, song, it.get("options") or {})
                items.append({"format": e.id, "options": o, "label": f"{e.group_label} {e.label}"})
                if not f["available"] and reason is None:
                    reason = f"{e.label}：{f['reason']}"
        except ValueError:
            continue
        presets.append({"id": p["id"], "label": p["label"], "desc": p["desc"], "items": items,
                        "available": reason is None, "reason": reason})
    counts = {g: sum(1 for f in formats if f["group"] == g) for g, _ in GROUPS}
    return {"song": song_json(song),
            "groups": [{"id": g, "label": label, "count": counts[g]} for g, label in GROUPS],
            "formats": formats, "presets": presets, "broken": sorted(broken_modules()),
            "zip_max": ZIP_MAX_ITEMS}


# ------------------------------------------------------------------ uploaded timeline.json / title
def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def validate_timeline(tl) -> dict:
    """A timeline.json the user uploads (e.g. exported from the player after fixing chords):
    the fields the pages and exporters rely on must be there with the right types. Returns a
    cleaned copy; ValueError names what is missing."""
    if not isinstance(tl, dict):
        raise ValueError("這不是 timeline.json（內容不是 JSON 物件）")
    missing = [k for k in ("bars", "lyrics") if not isinstance(tl.get(k), list)]
    if not _num(tl.get("duration")):
        missing.append("duration")
    if missing:
        raise ValueError("這不是 AutoStrum 的 timeline.json：缺少 " + "、".join(missing))
    bars, lyrics = tl["bars"], tl["lyrics"]
    if len(bars) > 20000 or len(lyrics) > 5000:
        raise ValueError("timeline.json 太大")
    probs = []
    if not bars:
        probs.append("bars 是空的")
    for i, b in enumerate(bars):
        if len(probs) >= 6:
            break
        if not isinstance(b, dict):
            probs.append(f"第 {i + 1} 小節格式不對")
            continue
        beats = b.get("beats")
        if not isinstance(beats, list) or not beats or not all(_num(x) for x in beats):
            probs.append(f"第 {i + 1} 小節缺少 beats")
        if not _num(b.get("start")):
            probs.append(f"第 {i + 1} 小節缺少 start")
        ch = b.get("chord_changes")
        if ch is not None and (not isinstance(ch, list) or any(
                not isinstance(c, dict) or not isinstance(c.get("chord"), str)
                or not (isinstance(c.get("at_beat", 0), int) and not isinstance(c.get("at_beat", 0), bool)
                        and 0 <= c.get("at_beat", 0) < 64) for c in ch)):
            probs.append(f"第 {i + 1} 小節的 chord_changes 格式不對")
        if not ch and not isinstance(b.get("chord"), str):
            probs.append(f"第 {i + 1} 小節缺少 chord")
    for i, ln in enumerate(lyrics):
        if len(probs) >= 6:
            break
        if not isinstance(ln, dict) or not isinstance(ln.get("words"), list):
            probs.append(f"第 {i + 1} 行歌詞缺少 words")
            continue
        if len(ln["words"]) > 2000:
            probs.append(f"第 {i + 1} 行歌詞太長")
        if any(not isinstance(w, dict) or not isinstance(w.get("text"), str) or not _num(w.get("start"))
               or not _num(w.get("end")) for w in ln["words"]):
            probs.append(f"第 {i + 1} 行歌詞的字缺少 text／start／end")
        for k in ("section", "line"):
            if ln.get(k) is not None and not isinstance(ln[k], str):
                probs.append(f"第 {i + 1} 行歌詞的 {k} 格式不對")
    if probs:
        raise ValueError("timeline.json 格式不對：" + "；".join(probs[:5]) + ("…" if len(probs) > 5 else ""))
    out = dict(tl)
    for k, lo, hi in (("time_signature", 1, 32), ("tempo", 1, 1000), ("capo", 0, 24), ("duration", 0, 1e6)):
        if k in out and not (_num(out[k]) and lo <= out[k] <= hi):
            del out[k]
    if "duration" not in out:
        raise ValueError("timeline.json 格式不對：duration 不合理")
    for k, n in (("title", 300), ("key", 16), ("strum", 64)):
        if k in out:
            if isinstance(out[k], str):
                out[k] = clean_text(out[k], n)
            else:
                del out[k]
    _clean_chord_confidence(out)
    return out


def _clean_chord_confidence(out: dict) -> None:
    """Chord confidence (analyze.py, docs/architecture.md): chord_changes[j].conf (0..1) and .alt (a chord name),
    analysis.chord_confidence (1). Optional - a missing one means certain - so an unusable value is dropped
    instead of refusing the file. The bars are copied where something is dropped (the caller's dict stays)."""
    an = out.get("analysis")
    if isinstance(an, dict) and "chord_confidence" in an and an["chord_confidence"] != 1:
        out["analysis"] = {k: v for k, v in an.items() if k != "chord_confidence"}

    def ok_conf(c):
        return "conf" not in c or (_num(c["conf"]) and 0 <= c["conf"] <= 1)

    def ok_alt(c):  # a chord name (D, F#m7, Bb/D ...): no markup can come through it
        return "alt" not in c or (isinstance(c["alt"], str) and _CHORD_NAME.fullmatch(c["alt"]) is not None)

    bars = out["bars"]
    for i, b in enumerate(bars):
        ch = b.get("chord_changes")
        if not ch or all(ok_conf(c) and ok_alt(c) for c in ch):
            continue
        if bars is out["bars"]:
            bars = out["bars"] = list(bars)
        new = []
        for c in ch:
            c = dict(c)
            if not ok_conf(c):
                del c["conf"]
            if not ok_alt(c):
                del c["alt"]
            new.append(c)
        bars[i] = dict(b, chord_changes=new)


_CHORD_NAME = re.compile(r"[A-G][A-Za-z0-9#/+()-]{0,15}")


def clean_title(s) -> str:
    return clean_text(s, 120)
