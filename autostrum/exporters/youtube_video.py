"""MP4 原影片 (``mp4_video``): the song's YouTube video downloaded again with yt-dlp (the library only
keeps the mp3). The user must have the right to use the video - the page says so.

The download uses the same safety limits as server.py's audio downloads:
  - only the single-video YouTube extractor (``allowed_extractors=["youtube"]``, ``noplaylist``), and
    only the canonical https://www.youtube.com/watch?v=<id> of the id stored in meta.json;
  - video_problem(): no playlists / live streams, duration <= --max-duration, size <= --max-filesize
    (checked before the download, again by yt-dlp's match_filter, and ``max_filesize`` per stream).
Inside the server process the server's own ``ydl_opts()`` / ``video_problem()`` / ``LIMITS`` are used
(so --max-duration / --max-filesize apply); elsewhere (CLI, tests) the same defaults below.
"""
from __future__ import annotations

import re
import shutil
import sys

from ._base import ExportCancelled, ExportError
from ._ffmpeg import ffmpeg_exe
from . import Exporter, Option

YT_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")
DEFAULT_LIMITS = {"max_duration": 15 * 60, "max_filesize": 100 << 20}  # = server.py LIMITS defaults
QUALITY = {720: "720p", 1080: "1080p"}
RIGHTS = "請確認你有使用權（例如自己教會的影片，或已取得授權）；AutoStrum 不提供影片的授權。"


# ------------------------------------------------------------------ the server's limits
def server_module():
    """server.py when this runs inside it (``python server.py`` = __main__, or imported as ``server``)."""
    for name in ("server", "__main__"):
        m = sys.modules.get(name)
        if m is not None and isinstance(getattr(m, "LIMITS", None), dict) and callable(getattr(m, "ydl_opts", None)) \
                and callable(getattr(m, "video_problem", None)):
            return m
    return None


def limits() -> dict:
    srv = server_module()
    lim = dict(DEFAULT_LIMITS)
    if srv is not None:
        for k in lim:
            v = srv.LIMITS.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                lim[k] = v
    return lim


def _fmt_dur(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def video_problem(info: dict) -> str | None:
    """Why this video may not be downloaded (None = fine): server.video_problem when available."""
    srv = server_module()
    if srv is not None:
        return srv.video_problem(info)
    lim = limits()
    if info.get("_type") in ("playlist", "multi_video") or "entries" in info:
        return "這是播放清單；請貼單一影片的網址"
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
        return "不支援直播（或尚未開始、剛結束還在處理的直播）；請等它變成一般影片再下載"
    dur = info.get("duration")
    if not isinstance(dur, (int, float)) or dur <= 0:
        return "無法得知影片長度；為了避免下載過大的檔案而停止"
    if dur > lim["max_duration"]:
        return f"影片太長（{_fmt_dur(dur)}）；上限是 {_fmt_dur(lim['max_duration'])}（啟動伺服器時可用 --max-duration 調整）"
    size = info.get("filesize") or info.get("filesize_approx")
    if isinstance(size, (int, float)) and size > lim["max_filesize"]:
        return (f"檔案太大（約 {size / 2**20:.0f} MB）；上限是 {lim['max_filesize'] / 2**20:.0f} MB"
                "（啟動伺服器時可用 --max-filesize 調整）")
    return None


def _match_filter(info, *, incomplete=False):
    return None if incomplete else video_problem(info)


def video_id(song) -> str | None:
    """The YouTube id of the song (meta.json ``video_id``; downloaded songs also use it as the slug)."""
    vid = song.meta.get("video_id")
    if isinstance(vid, str) and YT_ID_RE.fullmatch(vid):
        return vid
    return None


def video_url(vid: str) -> str:
    if not YT_ID_RE.fullmatch(vid or ""):
        raise ValueError("bad video id")
    return f"https://www.youtube.com/watch?v={vid}"


def format_selector(height: int, max_bytes: int) -> str:
    """H.264 + AAC in MP4 (plays everywhere) up to ``height``; every stream within the size limit."""
    fs = f"[filesize<?{int(max_bytes)}]"
    h = f"[height<={int(height)}]"
    return "/".join([
        f"bv*{h}[vcodec^=avc1]{fs}+ba[ext=m4a]{fs}",
        f"b{h}[ext=mp4]{fs}",
        f"bv*{h}{fs}+ba{fs}",
        f"b{h}{fs}",
    ])


class _Logger:
    def __init__(self, ctx):
        self.ctx = ctx

    def debug(self, msg):
        if not msg.startswith(("[debug] ", "[download]")):
            self.ctx.log(msg)

    def info(self, msg):
        self.ctx.log(msg)

    def warning(self, msg):
        self.ctx.log("WARNING: " + msg)

    def error(self, msg):
        self.ctx.log(msg)


def ydl_options(ctx, out_dir, height: int, hooks=(), pp_hooks=()) -> dict:
    """yt-dlp options of the download: the server's base options (youtube extractor only, no playlists,
    match_filter, max_filesize) + format / output folder / ffmpeg / hooks. The safety keys are set
    again here so they hold even when the base options change."""
    lim = limits()
    srv = server_module()
    o = dict(srv.ydl_opts()) if srv is not None else {
        "quiet": True, "no_warnings": False, "noprogress": True, "socket_timeout": 30, "retries": 3}
    o.update(noplaylist=True, allowed_extractors=["youtube"], max_filesize=int(lim["max_filesize"]),
             match_filter=o.get("match_filter") or _match_filter)
    o.update(format=format_selector(height, lim["max_filesize"]), merge_output_format="mp4",
             outtmpl={"default": str(out_dir / "video.%(ext)s")}, paths={"home": str(out_dir), "temp": str(out_dir)},
             ffmpeg_location=ffmpeg_exe(), progress_hooks=list(hooks), postprocessor_hooks=list(pp_hooks),
             logger=_Logger(ctx), overwrites=True, noprogress=True, writethumbnail=False, writesubtitles=False,
             writeinfojson=False, cachedir=False, updatetime=False)
    return o


def _requested_size(info: dict) -> int:
    fmts = info.get("requested_formats") or [info]
    return int(sum((f.get("filesize") or f.get("filesize_approx") or 0) for f in fmts if isinstance(f, dict)))


def _build(song, opts, ctx):
    import yt_dlp

    vid = video_id(song)
    if not vid:
        raise ExportError("這首歌不是從 YouTube 下載的，沒有原影片")
    url = video_url(vid)
    lim = limits()
    out_dir = ctx.temp("")  # a folder; removed afterwards (cleanup deletes folders too)
    out_dir.mkdir(parents=True, exist_ok=True)
    state = {"total": 0, "done": {}}

    def hook(d):
        if ctx.cancelled():
            raise yt_dlp.utils.DownloadCancelled("已取消")
        if d.get("status") == "downloading":
            fn = str(d.get("filename") or "")
            state["done"][fn] = d.get("downloaded_bytes") or 0
            total = state["total"] or d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                ctx.progress(0.05 + 0.85 * min(1.0, sum(state["done"].values()) / total))

    def pp_hook(d):
        if ctx.cancelled():
            raise yt_dlp.utils.DownloadCancelled("已取消")
        if d.get("status") == "started" and d.get("postprocessor") == "Merger":
            ctx.progress(0.92, "合併影像與聲音 …")

    ctx.progress(0.01, f"讀取影片資訊：{url}")
    try:
        with yt_dlp.YoutubeDL(ydl_options(ctx, out_dir, opts["quality"], [hook], [pp_hook])) as ydl:
            info = ydl.extract_info(url, download=False)
            if not isinstance(info, dict):
                raise ExportError("讀不到影片資訊")
            problem = video_problem(info)  # playlist / live / too long / too big
            if problem:
                raise ExportError(problem)
            if info.get("id") != vid:
                raise ExportError("影片 id 不符")
            size = _requested_size(info)
            if size > lim["max_filesize"]:
                raise ExportError(f"影片檔太大（約 {size / 2**20:.0f} MB）；上限是 {lim['max_filesize'] / 2**20:.0f} MB，"
                                  "請改選較低畫質（或啟動伺服器時用 --max-filesize 調整）")
            state["total"] = size
            ctx.check()
            ctx.progress(0.05, f"下載原影片（{info.get('height') or '?'}p，{_fmt_dur(info.get('duration') or 0)}）…")
            ydl.process_ie_result(info, download=True)
    except ExportError:
        raise
    except Exception as e:  # noqa: BLE001 - yt-dlp errors: cancelled, network, unavailable ...
        if ctx.cancelled() or isinstance(e, getattr(yt_dlp.utils, "DownloadCancelled", ())):
            raise ExportCancelled() from None
        lines = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).strip().splitlines()
        msg = re.sub(r"^ERROR:\s*", "", lines[0]) if lines else e.__class__.__name__
        raise ExportError("下載原影片失敗：" + msg[:200]) from None
    ctx.check()
    got = sorted(out_dir.glob("video.mp4"))
    if not got:
        raise ExportError("找不到下載的影片（可能超過大小上限，或合併影像與聲音失敗）")
    out = ctx.temp(".mp4")
    shutil.move(str(got[0]), str(out))
    return out


def _check(song):
    if not video_id(song):
        return "這首歌不是從 YouTube 下載的，沒有原影片"
    return None


def _preview(song, opts, ctx):
    lim = limits()
    return {"type": "none", "text": f"畫質上限 {QUALITY[opts['quality']]}，需要網路，下載大小上限 "
                                    f"{lim['max_filesize'] / 2**20:.0f} MB、長度上限 {_fmt_dur(lim['max_duration'])}。{RIGHTS}"}


def _info(song, opts):
    lim = limits()
    return f"畫質上限 {QUALITY[opts['quality']]}・需要網路・上限 {lim['max_filesize'] / 2**20:.0f} MB・請確認你有使用權"


def _name(song, opts):
    return f"{song.title[:90]} - 原影片"


EXPORTERS = [
    Exporter(id="mp4_video", group="media", label="MP4 原影片", kind="原影片", ext="mp4", order=40, mode="job",
             desc="從 YouTube 重新下載原影片（請確認你有使用權）", requires=("yt_dlp", "imageio_ffmpeg"),
             preview="none", make_preview=_preview, check=_check, info=_info, filename=_name, build=_build, zip=False,
             options=[Option("quality", "畫質上限", "choice", 720, choices=[(720, "720p"), (1080, "1080p")],
                             section="影片", help="1080p 檔案較大，可能超過下載大小上限")]),
]
