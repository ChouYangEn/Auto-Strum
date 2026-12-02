"""Building blocks of the export framework: errors, Option, Exporter, Song, ExportContext, registry.

Standard library only. Format modules import these from ``autostrum.exporters``.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import pkgutil
import re
import secrets
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

from .. import paths
from ..sheet import lyric_lines_from_text, lyric_lines_from_timeline

SLUG_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
OPT_ID_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
RESERVED_IDS = {"zip", "preview", "file", "result"}

GROUPS = [("sheet", "樂譜"), ("media", "音樂／影片"), ("lyrics", "歌詞")]
GROUP_LABEL = dict(GROUPS)
MODES = ("direct", "job")
PREVIEWS = ("text", "iframe", "audio", "image", "slides", "none")
NEEDS = ("timeline", "lyrics", "audio")
OPTION_TYPES = ("bool", "choice", "int", "text", "transpose", "capo")

MIME = {
    "mst": "text/plain; charset=utf-8", "lrc": "text/plain; charset=utf-8", "txt": "text/plain; charset=utf-8",
    "ass": "text/plain; charset=utf-8", "srt": "text/plain; charset=utf-8", "cho": "text/plain; charset=utf-8",
    "json": "application/json; charset=utf-8", "xml": "application/xml; charset=utf-8",
    "html": "text/html; charset=utf-8", "pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg",
    "mp3": "audio/mpeg", "m4a": "audio/mp4", "wav": "audio/wav", "mp4": "video/mp4", "zip": "application/zip",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


def mime_of(ext: str) -> str:
    return MIME.get(ext.rsplit(".", 1)[-1].lower(), "application/octet-stream")


# ------------------------------------------------------------------ errors
class ExportError(Exception):
    """Generation failed; the message is shown to the user (no paths, no internals)."""


class ExportUnavailable(ExportError):
    """This format cannot be produced for this song (not analysed, no stems, component missing ...)."""

    def __init__(self, reason: str, kind: str = "other", install: str | None = None):
        super().__init__(reason)
        self.kind, self.install = kind, install


class ExportCancelled(ExportError):
    """The user cancelled the job."""

    def __init__(self, msg: str = "已取消"):
        super().__init__(msg)


class SongNotFound(LookupError):
    pass


# ------------------------------------------------------------------ text helpers
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")


def clean_text(s, maxlen: int = 200, oneline: bool = True) -> str:
    """User text for file contents / names: no control characters (newlines too when oneline)."""
    s = str(s or "")
    if oneline:
        s = re.sub(r"\s+", " ", _CTRL_RE.sub(" ", s))
    else:
        s = "\n".join(_CTRL_RE.sub(" ", ln) for ln in s.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    s = s.strip()
    return s[:maxlen]


# ------------------------------------------------------------------ options
@dataclass
class Option:
    """One setting of a format. The page renders it; the server validates every request against it.

    type      bool | choice | int | text | transpose (-11..11 semitones) | capo (0..11)
    choices   for choice (and to label int): [(value, label)] or [{"value", "label", "disabled": reason}]
    when      show only when another option matches: {"id": "capo", "ne": 0} / {"id": "x", "eq": v} /
              {"id": "x", "in": [..]}  (the server still accepts the value; it is just hidden)
    section   heading the option is grouped under on the page ("調與 Capo", "版面" ...)
    persist   the page remembers the value between visits (transpose / capo: per song, never remembered)
    """
    id: str
    label: str
    type: str = "choice"
    default: Any = None
    choices: Sequence = ()
    min: int | None = None
    max: int | None = None
    maxlen: int = 200
    help: str = ""
    section: str = ""
    when: dict | None = None
    persist: bool = True

    def __post_init__(self):
        if not OPT_ID_RE.fullmatch(self.id):
            raise ValueError(f"bad option id {self.id!r}")
        if self.type not in OPTION_TYPES:
            raise ValueError(f"bad option type {self.type!r}")
        if self.type == "transpose":
            self.min, self.max = (-11 if self.min is None else self.min), (11 if self.max is None else self.max)
            self.default = 0 if self.default is None else self.default
        if self.type == "capo":
            self.min, self.max = (0 if self.min is None else self.min), (11 if self.max is None else self.max)
            self.default = 0 if self.default is None else self.default
        if self.type == "bool":
            self.default = bool(self.default)
        if self.type == "text" and self.default is None:
            self.default = ""
        if self.type == "choice":
            vals = [c["value"] for c in self.choice_list()]
            if not vals:
                raise ValueError(f"option {self.id}: no choices")
            if self.default is None:
                self.default = vals[0]
            if self.default not in vals:
                raise ValueError(f"option {self.id}: default {self.default!r} not a choice")

    def choice_list(self) -> list[dict]:
        out = []
        for c in self.choices or ():
            if isinstance(c, dict):
                out.append({"value": c["value"], "label": str(c.get("label", c["value"])), "disabled": c.get("disabled")})
            else:
                out.append({"value": c[0], "label": str(c[1]), "disabled": None})
        return out

    def to_json(self) -> dict:
        d = {"id": self.id, "label": self.label, "type": self.type, "default": self.default,
             "help": self.help, "section": self.section, "persist": self.persist}
        if self.choices:
            d["choices"] = self.choice_list()
        if self.min is not None:
            d["min"] = self.min
        if self.max is not None:
            d["max"] = self.max
        if self.type == "text":
            d["maxlen"] = self.maxlen
        if self.when:
            d["when"] = self.when
        return d

    def parse(self, raw):
        """The value of a request parameter (str from a query string, or a JSON value); ValueError if not allowed."""
        if raw is None:
            return self.default
        bad = ValueError(f"參數 {self.id} 的值不正確")
        if self.type == "bool":
            if isinstance(raw, bool):
                return raw
            s = str(raw).strip().lower()
            if s in ("1", "true", "on", "yes"):
                return True
            if s in ("0", "false", "off", "no"):
                return False
            raise bad
        if self.type in ("int", "transpose", "capo"):
            if isinstance(raw, bool) or not (isinstance(raw, int) or (isinstance(raw, str) and re.fullmatch(r"[+-]?\d{1,6}", raw.strip()))):
                raise bad
            v = int(raw)
            if (self.min is not None and v < self.min) or (self.max is not None and v > self.max):
                raise ValueError(f"參數 {self.id} 超出範圍（{self.min}～{self.max}）")
            if self.type == "int" and self.choices and v not in [c["value"] for c in self.choice_list()]:
                raise bad
            return v
        if self.type == "choice":
            for c in self.choice_list():
                if str(c["value"]) == str(raw) and type(raw) in (str, type(c["value"])):
                    if c["disabled"]:
                        raise ValueError(f"{self.label}「{c['label']}」目前不能用：{c['disabled']}")
                    return c["value"]
            raise bad
        if self.type == "text":
            if not isinstance(raw, str):
                raise bad
            if len(raw) > self.maxlen * 4:
                raise ValueError(f"參數 {self.id} 太長")
            return clean_text(raw, self.maxlen)
        raise bad


# shared options: every chord format uses the same parameter names (transpose / capo / chords)
def key_options() -> list[Option]:
    return [
        Option("transpose", "調", "transpose", 0, section="調與 Capo", persist=False,
               help="相對原調升降幾個半音（只改和弦名稱，不改音檔）"),
        Option("capo", "Capo", "capo", 0, section="調與 Capo", persist=False, help="夾在第幾格"),
        Option("chords", "和弦寫法", "choice", "shape", choices=[("shape", "指型"), ("actual", "實際音")],
               section="調與 Capo", when={"id": "capo", "ne": 0},
               help="指型＝夾 Capo 後手要按的和弦；實際音＝聽到的和弦"),
    ]


def footer_option() -> Option:
    return Option("footer", "頁尾版權文字", "text", "", maxlen=120, section="版面",
                  help="例如 CCLI 授權號；印在頁尾，預設空白")


# ------------------------------------------------------------------ song
_MISSING = object()


class Song:
    """One song folder of the library, read lazily. ``timeline()`` / ``lyric_lines()`` are what formats use."""

    def __init__(self, library, slug):
        if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
            raise ValueError("slug 不合法")
        self.library = Path(library)
        self.slug = slug
        self.dir = self.library / slug
        self.audio_path = self.dir / f"{slug}.mp3"
        if not self.audio_path.is_file():
            raise SongNotFound(slug)
        self.timeline_path = self.dir / f"{slug}.timeline.json"
        self.orig_timeline_path = self.dir / f"{slug}.timeline.orig.json"
        self.lyrics_path = self.dir / f"{slug}.lyrics.txt"
        self.work_dir = paths.work_dir(self.library, slug)
        self.cache_dir = paths.export_cache_dir(self.library, slug)
        try:
            m = json.loads((self.dir / "meta.json").read_text(encoding="utf-8"))
            self.meta = m if isinstance(m, dict) else {}
        except (OSError, ValueError):
            self.meta = {}
        self._tl = _MISSING

    # ---- titles
    @property
    def video_title(self) -> str:
        return clean_text(self.meta.get("title") or self.slug, 300)

    @property
    def display_title(self) -> str:
        return clean_text(self.meta.get("display_title") or "", 120)

    @property
    def title(self) -> str:
        """Title used in file names and inside the files (the edited one if the user set it)."""
        return self.display_title or self.video_title

    # ---- analysis result
    def timeline(self) -> dict | None:
        """The analysis result (dict) or None when the song is not analysed / the file is unreadable."""
        if self._tl is _MISSING:
            tl = None
            try:
                v = json.loads(self.timeline_path.read_text(encoding="utf-8"))
                if isinstance(v, dict) and isinstance(v.get("bars"), list) and isinstance(v.get("lyrics"), list):
                    tl = v
            except (OSError, ValueError):
                pass
            self._tl = tl
        return self._tl

    def export_timeline(self) -> dict | None:
        """The timeline for file contents: the user's title replaces the analysis title if one is set."""
        tl = self.timeline()
        if tl is not None and self.display_title:
            tl = dict(tl, title=self.display_title)
        return tl

    @property
    def has_timeline(self) -> bool:
        return self.timeline() is not None

    @property
    def key(self) -> str:
        tl = self.timeline()
        k = tl.get("key") if tl else None
        return k if isinstance(k, str) else ""

    @property
    def timeline_source(self) -> str | None:
        """"analysis", "uploaded" (a corrected timeline.json replaced it) or None."""
        if not self.has_timeline:
            return None
        return "uploaded" if self.orig_timeline_path.is_file() else "analysis"

    def lyrics_text(self) -> str | None:
        try:
            return self.lyrics_path.read_text(encoding="utf-8")
        except OSError:
            return None

    def lyric_lines(self) -> list[dict]:
        """Sung lines [{"text", "section", "start", "end"}]: from the timeline (sung order, timed) when
        analysed, else from lyrics.txt (untimed)."""
        tl = self.timeline()
        if tl is not None:
            return lyric_lines_from_timeline(tl)
        return lyric_lines_from_text(self.lyrics_text() or "")

    def stem(self, name: str) -> Path | None:
        """A separated track left by the analysis (``vocals`` / ``no_vocals`` ...), None if missing."""
        if not re.fullmatch(r"[A-Za-z0-9_]{1,32}", name):
            return None
        p = self.work_dir / f"{name}.wav"
        return p if p.is_file() else None

    def fingerprint(self) -> str:
        """Changes whenever an input of an export changes (audio, timeline, lyrics, title)."""
        parts = []
        for p in (self.audio_path, self.timeline_path, self.lyrics_path):
            try:
                st = p.stat()
                parts.append(f"{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                parts.append("-")
        parts.append(self.title)
        return "|".join(parts)


# ------------------------------------------------------------------ context passed to build functions
class ExportContext:
    """What a build function may use besides the song and the options.

    ctx.progress(0.4, "產生 PDF …")   progress 0..1 (+ an optional log line)
    ctx.log("…")                       one line in the job log (paths are hidden by the server)
    ctx.check()                        raises ExportCancelled once the user pressed 取消
    ctx.temp(".pdf")                   a temporary file path in the song's export folder, deleted
                                       afterwards unless it is the returned result
    ctx.run([exe, args…])              run a program (no shell); killed on cancel / timeout
    For direct formats (and previews) the context does nothing.
    """

    def __init__(self, on_progress: Callable | None = None, on_log: Callable | None = None,
                 is_cancelled: Callable | None = None, work_dir: Path | None = None,
                 lo: float = 0.0, hi: float = 1.0, _temps: list | None = None):
        self._on_progress, self._on_log, self._is_cancelled = on_progress, on_log, is_cancelled
        self.work_dir = work_dir
        self.lo, self.hi = lo, hi
        self._temps = [] if _temps is None else _temps

    def child(self, lo: float, hi: float) -> "ExportContext":
        """A context whose progress 0..1 maps to lo..hi of this one (ZIP: one slice per file).
        It has its own temp files (cleaned by whoever runs the child)."""
        span = self.hi - self.lo
        return ExportContext(self._on_progress, self._on_log, self._is_cancelled, self.work_dir,
                             self.lo + span * lo, self.lo + span * hi)

    def progress(self, frac: float, msg: str | None = None):
        if msg:
            self.log(msg)
        if self._on_progress:
            f = min(1.0, max(0.0, float(frac)))
            self._on_progress(self.lo + (self.hi - self.lo) * f)

    def log(self, line: str):
        if self._on_log and line:
            self._on_log(str(line))

    def cancelled(self) -> bool:
        return bool(self._is_cancelled and self._is_cancelled())

    def check(self):
        if self.cancelled():
            raise ExportCancelled()

    def temp(self, suffix: str = "") -> Path:
        d = self.work_dir or Path(os.environ.get("TEMP") or os.environ.get("TMPDIR") or ".")
        d.mkdir(parents=True, exist_ok=True)
        p = d / f".tmp-{secrets.token_hex(8)}{suffix}"
        self._temps.append(p)
        return p

    def keep(self, p: Path):
        """Do not delete ``p`` in cleanup()."""
        self._temps[:] = [t for t in self._temps if t != p]

    def cleanup(self):
        for p in self._temps:
            try:
                if p.is_dir():
                    import shutil

                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
            except OSError:
                pass
        self._temps.clear()

    def run(self, cmd: list, *, cwd=None, timeout: float | None = None, on_line: Callable | None = None,
            env: dict | None = None) -> int:
        """Run ``cmd`` (a list, never through a shell); output lines go to on_line (default: the log).
        Raises ExportCancelled when cancelled and ExportError on timeout - the process tree is killed."""
        self.check()
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen([str(c) for c in cmd], cwd=str(cwd) if cwd else None, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                text=True, encoding="utf-8", errors="replace", **kw)
        sink = on_line or self.log

        def pump():
            for line in proc.stdout:
                for part in line.replace("\r", "\n").split("\n"):
                    if part.strip():
                        try:
                            sink(part.rstrip())
                        except Exception:  # noqa: BLE001 - a bad callback must not hang the pipe
                            pass

        th = threading.Thread(target=pump, daemon=True)
        th.start()
        t0 = time.time()
        try:
            while True:
                try:
                    rc = proc.wait(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    if self.cancelled():
                        _kill_tree(proc)
                        raise ExportCancelled() from None
                    if timeout and time.time() - t0 > timeout:
                        _kill_tree(proc)
                        raise ExportError(f"執行逾時（超過 {int(timeout)} 秒）") from None
        finally:
            th.join(2)
        return rc


def _kill_tree(proc: subprocess.Popen):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=10)
        proc.kill()
    except Exception:  # noqa: BLE001 - already gone
        pass
    try:
        proc.wait(5)
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ exporter
@dataclass
class Exporter:
    """One export format. Declare instances in a module's ``EXPORTERS`` list.

    build(song, opts, ctx) -> str | bytes | Path   the file content (str is written as UTF-8) or a
                                                   finished file (ctx.temp() result, or an existing file)
    mode       "direct": produced while the request waits (keep it under ~1 s);
               "job":    produced in the background with progress (POST), result cached per options
    preview    what the page shows: text | iframe | audio | image | slides | none
    make_preview(song, opts, ctx) -> dict          optional; see docs/export.md ("預覽")
    needs      "timeline" (analysed), "lyrics" (lyrics.txt or timeline), "audio"
    requires   importable modules ("pptx"); missing -> "需要安裝元件" + install hint
    check(song) -> str | None                      extra availability test (reason when unavailable)
    info(song, opts) -> str                        one line for the preview header ("共 2 頁")
    filename(song, opts) -> str                    file name without extension (default
                                                   "<title> - <kind>[ (<key>[, Capo n])]")
    fallback(song, opts) -> {"label", "url", "note"} | None
                                                   a link shown under the download button, e.g.
                                                   "改用瀏覽器列印" -> a same-origin URL (must start with "/")
    version    bump when the output of the same options changes (invalidates cached job results)
    """
    id: str
    group: str
    label: str
    ext: str
    build: Callable
    desc: str = ""
    kind: str = ""
    mime: str = ""
    mode: str = "direct"
    preview: str = "text"
    make_preview: Callable | None = None
    options: Any = ()
    needs: tuple = ()
    requires: tuple = ()
    install: str = ""
    check: Callable | None = None
    info: Callable | None = None
    filename: Callable | None = None
    fallback: Callable | None = None
    order: int = 100
    advanced: bool = False
    zip: bool = True
    version: str = "1"
    module: str = field(default="", repr=False)

    def __post_init__(self):
        if not ID_RE.fullmatch(self.id) or self.id in RESERVED_IDS:
            raise ValueError(f"bad exporter id {self.id!r}")
        if self.group not in GROUP_LABEL:
            raise ValueError(f"{self.id}: unknown group {self.group!r}")
        if self.mode not in MODES or self.preview not in PREVIEWS:
            raise ValueError(f"{self.id}: bad mode / preview")
        if any(n not in NEEDS for n in self.needs):
            raise ValueError(f"{self.id}: bad needs {self.needs}")
        if not re.fullmatch(r"[a-z0-9]+(\.[a-z0-9]+)*", self.ext):
            raise ValueError(f"{self.id}: bad ext {self.ext!r}")
        self.mime = self.mime or mime_of(self.ext)
        self.kind = self.kind or self.label
        if not callable(self.options):
            opts = list(self.options)
            self._check_options(opts)
            self.options = tuple(opts)

    def _check_options(self, opts):
        ids = [o.id for o in opts]
        if len(ids) != len(set(ids)):
            raise ValueError(f"{self.id}: duplicate option ids")

    def options_for(self, song) -> list[Option]:
        opts = list(self.options(song) if callable(self.options) else self.options)
        self._check_options(opts)
        return opts

    @property
    def group_label(self) -> str:
        return GROUP_LABEL[self.group]


# ------------------------------------------------------------------ registry
_REG: dict[str, Exporter] = {}
_BROKEN: dict[str, str] = {}
_LOCK = threading.Lock()
_LOADED = False


def register(e: Exporter, module: str = "") -> Exporter:
    """Add an exporter (format modules normally just define EXPORTERS)."""
    with _LOCK:
        if e.id in _REG and _REG[e.id] is not e:
            raise ValueError(f"exporter id {e.id!r} defined twice ({_REG[e.id].module} and {module})")
        e.module = module or e.module
        _REG[e.id] = e
    return e


def unregister(fid: str):
    with _LOCK:
        _REG.pop(fid, None)


def _discover():
    """Import every module of this package (names not starting with "_") and register its EXPORTERS.
    A module that fails to import is skipped (and reported by broken_modules()), the rest still work."""
    global _LOADED
    pkg = sys.modules[__name__.rsplit(".", 1)[0]]
    for m in sorted(pkgutil.iter_modules(pkg.__path__), key=lambda m: m.name):
        if m.name.startswith("_"):
            continue
        name = f"{pkg.__name__}.{m.name}"
        try:
            mod = importlib.import_module(name)
            for e in getattr(mod, "EXPORTERS", ()):
                register(e, m.name)
        except Exception:  # noqa: BLE001
            _BROKEN[m.name] = traceback.format_exc()
            sys.stderr.write(f"[exporters] {m.name} failed to load:\n{_BROKEN[m.name]}")
    _LOADED = True


def all_exporters() -> list[Exporter]:
    """Registered formats, in page order (group, order, id)."""
    if not _LOADED:
        _discover_once()
    gi = {g: i for i, (g, _) in enumerate(GROUPS)}
    return sorted(_REG.values(), key=lambda e: (gi[e.group], e.order, e.id))


_DISCOVER_LOCK = threading.Lock()


def _discover_once():
    with _DISCOVER_LOCK:
        if not _LOADED:
            _discover()


def get(fid: str) -> Exporter | None:
    if not _LOADED:
        _discover_once()
    return _REG.get(fid)


def broken_modules() -> dict[str, str]:
    if not _LOADED:
        _discover_once()
    return dict(_BROKEN)


def missing_modules(e: Exporter) -> list[str]:
    return [m for m in e.requires if importlib.util.find_spec(m) is None]
