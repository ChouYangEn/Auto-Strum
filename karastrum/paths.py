"""Where AutoStrum keeps its files (standard library only).

Two modes:

- **development** (default, ``start.bat`` / ``python server.py``): everything stays inside the
  repository, as before - the song library is ``<repo>/library``.
- **installed** (the installer's launcher sets ``AUTOSTRUM_MODE=installed``): the library goes
  to ``Documents\\AutoStrum\\library`` (kept when the program is uninstalled); the Python
  environment, models, logs and settings go to ``%LOCALAPPDATA%\\AutoStrum``.

Overrides, strongest first (each one is optional):

    server.py --library DIR          (command line, only for that server)
    AUTOSTRUM_LIBRARY=DIR            the song library folder itself
    AUTOSTRUM_DATA=DIR               data folder; the library is DIR\\library
    settings.json {"library": DIR}   installed mode only (%LOCALAPPDATA%\\AutoStrum\\settings.json)
    AUTOSTRUM_LOCAL=DIR              replaces %LOCALAPPDATA%\\AutoStrum (env, models, logs, settings)

Per song: ``<library>/<slug>/`` holds the mp3, meta.json, lyrics, timeline and the analysis
work folder ``<slug>_work/``; files produced by the export page are cached in ``<slug>_export/``.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

APP_NAME = "AutoStrum"
ROOT = Path(__file__).resolve().parents[1]  # the folder with server.py / analyze.py

ENV_MODE = "AUTOSTRUM_MODE"        # "installed" | "dev"
ENV_DATA = "AUTOSTRUM_DATA"
ENV_LIBRARY = "AUTOSTRUM_LIBRARY"
ENV_LOCAL = "AUTOSTRUM_LOCAL"


def _env_path(name: str) -> Path | None:
    v = os.environ.get(name, "").strip()
    return Path(os.path.expandvars(os.path.expanduser(v))) if v else None


def is_installed() -> bool:
    """True when running from the installer (the launcher sets AUTOSTRUM_MODE=installed)."""
    return os.environ.get(ENV_MODE, "").strip().lower() == "installed"


def app_root() -> Path:
    """The program folder (server.py, the pages, karastrum/)."""
    return ROOT


def documents_dir() -> Path:
    """The user's Documents folder (also when Windows moved it, e.g. to OneDrive or D:)."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]

            # FOLDERID_Documents {FDD39AD0-238F-46AF-ADB4-6C85480369C7}
            fid = GUID(0xFDD39AD0, 0x238F, 0x46AF, (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7))
            out = ctypes.c_wchar_p()
            shell32, ole32 = ctypes.windll.shell32, ctypes.windll.ole32
            if shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(out)) == 0:
                try:
                    if out.value:
                        return Path(out.value)
                finally:
                    ole32.CoTaskMemFree(out)
        except Exception:  # noqa: BLE001 - fall back to the usual place
            pass
    return Path.home() / "Documents"


def local_dir() -> Path:
    """Per-machine program data: %LOCALAPPDATA%\\AutoStrum (env, models, logs, settings.json)."""
    p = _env_path(ENV_LOCAL)
    if p:
        return p
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Local") / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / APP_NAME


def env_dir() -> Path:
    """Python packages installed by the first-run setup (installed mode)."""
    return local_dir() / "env"


def models_dir() -> Path:
    """Model downloads (the launcher points HF_HOME / TORCH_HOME here in installed mode)."""
    return local_dir() / "models"


def logs_dir() -> Path:
    return local_dir() / "logs"


def settings_path() -> Path:
    return local_dir() / "settings.json"


def load_settings() -> dict:
    """settings.json as a dict ({} when missing or unreadable)."""
    try:
        v = json.loads(settings_path().read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def data_dir() -> Path:
    """Folder that holds the library: AUTOSTRUM_DATA, else Documents\\AutoStrum (installed) or the repo (dev)."""
    p = _env_path(ENV_DATA)
    if p:
        return p
    return documents_dir() / APP_NAME if is_installed() else ROOT


def library_dir() -> Path:
    """The song library (see the module docstring for the order of the overrides)."""
    p = _env_path(ENV_LIBRARY)
    if p:
        return p
    if _env_path(ENV_DATA):
        return data_dir() / "library"
    if is_installed():
        s = load_settings().get("library")
        if isinstance(s, str) and s.strip():
            return Path(os.path.expandvars(os.path.expanduser(s.strip())))
    return data_dir() / "library"


def song_dir(library: Path, slug: str) -> Path:
    return Path(library) / slug


def work_dir(library: Path, slug: str) -> Path:
    """Analysis intermediates (stems, ASR cache) of one song."""
    return Path(library) / slug / f"{slug}_work"


def export_cache_dir(library: Path, slug: str) -> Path:
    """Files the export page produced for one song (PDF, MP4, ZIP ...); safe to delete."""
    return Path(library) / slug / f"{slug}_export"
