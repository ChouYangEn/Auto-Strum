"""Where KaraStrum keeps its files (standard library only).

Two modes:

- **development** (default, ``start.bat`` / ``python server.py``): everything stays inside the
  repository, as before - the song library is ``<repo>/library``.
- **installed** (the installer's launcher sets ``KARASTRUM_MODE=installed``): the library goes
  to ``Documents\\KaraStrum\\library`` (kept when the program is uninstalled); the Python
  environment, models, logs and settings go to ``%LOCALAPPDATA%\\KaraStrum``.

Overrides, strongest first (each one is optional):

    server.py --library DIR          (command line, only for that server)
    KARASTRUM_LIBRARY=DIR            the song library folder itself
    KARASTRUM_DATA=DIR               data folder; the library is DIR\\library
    settings.json {"library": DIR}   installed mode only (%LOCALAPPDATA%\\KaraStrum\\settings.json)
    KARASTRUM_LOCAL=DIR              replaces %LOCALAPPDATA%\\KaraStrum (env, models, logs, settings)

Before the rename (up to 0.2.x) the program was called AutoStrum (legacy name). So that an update
orphans nothing, every KARASTRUM_<X> variable falls back to the legacy AUTOSTRUM_<X> (getenv()), and a
legacy ...\\AutoStrum folder (Documents, %LOCALAPPDATA%, %ProgramData%) keeps being used while there is
no ...\\KaraStrum folder (app_folder()). Folders are never moved: the env\\ in there is a venv with
absolute paths inside.

Per song: ``<library>/<slug>/`` holds the mp3, meta.json, lyrics, timeline and the analysis
work folder ``<slug>_work/``; files produced by the export page are cached in ``<slug>_export/``.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

APP_NAME = "KaraStrum"
LEGACY_APP_NAME = "AutoStrum"      # legacy name (<= 0.2.x): its folders are still used, see app_folder()
ROOT = Path(__file__).resolve().parents[1]  # the folder with server.py / analyze.py

ENV_PREFIX = "KARASTRUM_"
LEGACY_ENV_PREFIX = "AUTOSTRUM_"   # legacy variables, still read by getenv()
ENV_MODE = "KARASTRUM_MODE"        # "installed" | "dev"
ENV_DATA = "KARASTRUM_DATA"
ENV_LIBRARY = "KARASTRUM_LIBRARY"
ENV_LOCAL = "KARASTRUM_LOCAL"


def getenv(name: str, default: str | None = None) -> str | None:
    """Environment variable KARASTRUM_<X> (``name`` given with or without the prefix), else the legacy
    AUTOSTRUM_<X> (legacy, from before the rename); ``default`` when neither is set to a non-blank value."""
    x = name[len(ENV_PREFIX):] if name.startswith(ENV_PREFIX) else name
    for k in (ENV_PREFIX + x, LEGACY_ENV_PREFIX + x):
        v = os.environ.get(k)
        if v is not None and v.strip():
            return v
    return default


def app_folder(parent: Path) -> Path:
    """parent/KaraStrum - or the legacy parent/AutoStrum when only that one exists (data written before
    the rename: library, Python environment, models and settings stay where they are, never moved)."""
    new, legacy = Path(parent) / APP_NAME, Path(parent) / LEGACY_APP_NAME
    return legacy if not new.exists() and legacy.exists() else new


def _env_path(name: str) -> Path | None:
    v = (getenv(name) or "").strip()
    return Path(os.path.expandvars(os.path.expanduser(v))) if v else None


def is_installed() -> bool:
    """True when running from the installer (the launcher sets KARASTRUM_MODE=installed)."""
    return (getenv(ENV_MODE) or "").strip().lower() == "installed"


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
    """Per-machine program data: %LOCALAPPDATA%\\KaraStrum (env, models, logs, settings.json);
    the legacy ...\\AutoStrum folder while only that one exists (app_folder())."""
    p = _env_path(ENV_LOCAL)
    if p:
        return p
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        return app_folder(Path(base) if base else Path.home() / "AppData" / "Local")
    if sys.platform == "darwin":
        return app_folder(Path.home() / "Library" / "Application Support")
    return app_folder(Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"))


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
    """Folder that holds the library: KARASTRUM_DATA, else Documents\\KaraStrum (installed;
    the legacy Documents\\AutoStrum while only that one exists) or the repo (dev)."""
    p = _env_path(ENV_DATA)
    if p:
        return p
    return app_folder(documents_dir()) if is_installed() else ROOT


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
