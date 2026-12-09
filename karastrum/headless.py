"""The system's Edge / Chrome in headless mode: print a static HTML file to PDF or capture it as PNG.

No new dependency: Windows 10/11 always has Microsoft Edge; Chrome / Chromium are used when Edge
is missing. Every run gets its own temporary profile (``--user-data-dir``), so it never touches or
attaches to the user's open browser, and is killed (whole process tree, by PID) on cancel / timeout.

    exe = find_browser()                         # Path or None
    print_pdf(exe, html_file, out_pdf, run=ctx.run)
    screenshot(exe, html_file, out_png, width=794, height=4000, scale=2, run=ctx.run)
    dump_dom(exe, html_file, run=ctx.run)        # the DOM after the page's scripts ran (staff notation)

``AUTOSTRUM_BROWSER`` overrides the search: a path to msedge.exe / chrome.exe; a path that does not
exist (or "none") means "no browser on this computer" (used by the tests of the fallback).
Standard library only.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable

from .paths import getenv

ENV_BROWSER = "KARASTRUM_BROWSER"  # the legacy AUTOSTRUM_BROWSER is read too (paths.getenv)
TIMEOUT = 90  # seconds per browser run

# flags of every run: no first-run UI, no sync / updates / extensions, nothing in the background
BASE_FLAGS = [
    "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
    "--disable-sync", "--disable-background-networking", "--disable-component-update", "--disable-default-apps",
    "--disable-features=Translate,MediaRouter,OptimizationHints", "--mute-audio", "--hide-scrollbars",
    "--run-all-compositor-stages-before-draw",
]


class BrowserError(Exception):
    """The browser ran but did not produce the file (message is for the user)."""


def _candidates() -> list[Path]:
    out: list[Path] = []
    if os.name == "nt":
        for env, rel in (("ProgramFiles(x86)", r"Microsoft\Edge\Application\msedge.exe"),
                         ("ProgramFiles", r"Microsoft\Edge\Application\msedge.exe"),
                         ("LOCALAPPDATA", r"Microsoft\Edge\Application\msedge.exe"),
                         ("ProgramFiles", r"Google\Chrome\Application\chrome.exe"),
                         ("ProgramFiles(x86)", r"Google\Chrome\Application\chrome.exe"),
                         ("LOCALAPPDATA", r"Google\Chrome\Application\chrome.exe"),
                         ("LOCALAPPDATA", r"Chromium\Application\chrome.exe")):
            base = os.environ.get(env)
            if base:
                out.append(Path(base) / rel)
        try:  # "App Paths" registration (installs to unusual folders)
            import winreg

            for exe in ("msedge.exe", "chrome.exe"):
                for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                    try:
                        with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as k:
                            v = winreg.QueryValue(k, None)
                            if v:
                                out.append(Path(v.strip('"')))
                    except OSError:
                        pass
        except ImportError:
            pass
    elif sys.platform == "darwin":
        for app in ("Microsoft Edge", "Google Chrome", "Chromium"):
            out.append(Path(f"/Applications/{app}.app/Contents/MacOS/{app}"))
    else:
        for name in ("microsoft-edge", "microsoft-edge-stable", "google-chrome", "google-chrome-stable",
                     "chromium", "chromium-browser"):
            w = shutil.which(name)
            if w:
                out.append(Path(w))
    return out


def find_browser() -> Path | None:
    """Edge (preferred) or Chrome / Chromium; None when there is none (or AUTOSTRUM_BROWSER says so)."""
    env = getenv(ENV_BROWSER)
    if env is not None and env.strip():
        v = env.strip().strip('"')
        if v.lower() == "none":
            return None
        p = Path(os.path.expandvars(os.path.expanduser(v)))
        return p if p.is_file() else None
    for p in _candidates():
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def browser_label(exe: Path | None) -> str:
    s = str(exe or "").lower()
    if "edge" in s:
        return "Microsoft Edge"
    if "chromium" in s:
        return "Chromium"
    return "Google Chrome" if "chrome" in s else "瀏覽器"


# ------------------------------------------------------------------ running
def _default_run(cmd, *, timeout=None, on_line=None):
    from .exporters import ExportContext  # local: the exporters package imports this module

    return ExportContext().run(cmd, timeout=timeout, on_line=on_line)


def _rm_profile(d: Path):
    """The browser's helper processes may hold the profile for a moment after the main one exits."""
    for _ in range(25):
        shutil.rmtree(d, ignore_errors=True)
        if not d.exists():
            return
        time.sleep(0.2)


def run_browser(exe: Path, args: list[str], url: str, *, run: Callable | None = None,
                timeout: float = TIMEOUT, keep: int = 300) -> list[str]:
    """Run the browser once with a throwaway profile; returns its output lines (each cut to ``keep``
    characters; 0 = whole lines, for dump_dom). ``run`` is ``ExportContext.run`` (cancel + timeout kill
    the whole process tree)."""
    prof = Path(tempfile.mkdtemp(prefix="karastrum-headless-"))
    lines: list[str] = []
    try:
        (run or _default_run)([str(exe), *BASE_FLAGS, f"--user-data-dir={prof}", *args, url],
                              timeout=timeout, on_line=lambda s: lines.append(s[:keep] if keep else s))
    finally:
        _rm_profile(prof)
    return lines


def _check_output(out: Path, lines: list[str], what: str, magic: bytes):
    try:
        ok = out.is_file() and out.stat().st_size > 0 and out.read_bytes()[:len(magic)] == magic
    except OSError:
        ok = False
    if not ok:
        tail = " / ".join(x for x in lines[-3:] if x.strip())
        raise BrowserError(f"瀏覽器沒有產生 {what}（可能被公司或學校的電腦管理原則停用 headless 模式）"
                           + (f"：{tail[:200]}" if tail else ""))


def print_pdf(exe: Path, html: Path, out: Path, *, run: Callable | None = None, timeout: float = TIMEOUT):
    """``html`` printed to ``out`` (paper size and margins come from the page's CSS @page)."""
    out.unlink(missing_ok=True)
    lines = run_browser(exe, ["--no-pdf-header-footer", "--print-to-pdf-no-header", f"--print-to-pdf={out}"],
                        Path(html).resolve().as_uri(), run=run, timeout=timeout)
    _check_output(out, lines, "PDF", b"%PDF-")


def screenshot(exe: Path, html: Path, out: Path, *, width: int, height: int, scale: float = 1,
               run: Callable | None = None, timeout: float = TIMEOUT):
    """The top ``width`` x ``height`` CSS px of ``html`` as PNG (``scale`` device pixels per CSS px)."""
    out.unlink(missing_ok=True)
    lines = run_browser(exe, [f"--window-size={int(width)},{int(height)}", f"--force-device-scale-factor={scale:g}",
                              f"--screenshot={out}"], Path(html).resolve().as_uri(), run=run, timeout=timeout)
    _check_output(out, lines, "PNG", b"\x89PNG")


def dump_dom(exe: Path, html: Path, *, run: Callable | None = None, timeout: float = TIMEOUT,
             budget_ms: int = 20000) -> str:
    """The DOM of ``html`` (``document.documentElement.outerHTML``) after its scripts ran: ``--dump-dom``
    once a virtual-time budget is used up, so the page's timers and promises settle first (virtual time
    runs ahead while the page is idle: a page that finishes at once is dumped at once). The browser's
    own log is turned down to fatal errors, but its stderr still shares the pipe with the DOM: the page
    should put its result between markers it can recognise, with a done flag, and the caller check them."""
    lines = run_browser(exe, ["--log-level=3", f"--virtual-time-budget={int(budget_ms)}", "--dump-dom"],
                        Path(html).resolve().as_uri(), run=run, timeout=timeout, keep=0)
    return "\n".join(lines)
