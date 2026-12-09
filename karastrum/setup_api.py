"""First-run setup of the installed version (setup.html, about.html, launcher.pyw). Standard library only.

The installer ships a relocatable CPython 3.11 + the program; everything heavy is installed here,
on the user's request, into %LOCALAPPDATA%\\AutoStrum (karastrum/paths.py local_dir()):

    env\\             a venv of the bundled Python; the launcher runs server.py with it
    models\\          HF_HOME = models\\huggingface, TORCH_HOME = models\\torch (configure_environment);
                     torch hub files go to an ASCII folder when this path is not ASCII (torch_home())
    cache\\pip\\      pip's download cache during an install (a retry resumes from it; removed when done);
                     cache\\ is also XDG_CACHE_HOME, so stray library caches stay inside AutoStrum's folder
    logs\\setup.log   full pip / download output and the self-check's tracebacks
    selfcheck.json   the last self-check (tools/selfcheck.py): every import, ffmpeg, PyTorch, each model
                     loaded and run once; status()["ready"] needs it to pass for the current environment
    settings.json    {"variant": "cpu"|"cu126", "asr_model": "medium"|"large-v3", "library": ...}

Components (sizes in packaging/components.json; hash-locked requirement files next to it, both
generated from requirements.lock.txt by packaging/make_requirements.py when the installer is built):

    base      requirements-base.txt                      yt-dlp, imageio-ffmpeg (+ python-pptx ...)
    analysis  requirements-torch-<cpu|cu126>.txt (PyTorch index, --no-deps) + requirements-analysis.txt
    models    tools/fetch_models.py (Whisper medium on CPU / large-v3 on NVIDIA, alignment, demucs ...);
              htdemucs_6s (strum analysis only) is optional: the first analysis with the strum switch on
              downloads it when the setup left it out (strum_model_missing(), server.py analyze_job)
    check     tools/selfcheck.py in the env: the end of every install job (and POST /api/setup/check);
              a failed check fails the job, with the reason of each failed item on setup.html

Only the installed version (AUTOSTRUM_MODE=installed, with packaging/components.json) installs
anything; a development checkout only reports what its own environment has.
Every command is fixed (no user text reaches a command line); pip runs with --require-hashes,
--only-binary :all: and --isolated, so only the exact files we tested are installed. The one
exception is "update yt-dlp" (pip install -U yt-dlp), which deliberately takes the newest release.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import importlib
import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__, paths

REQ_DIR = paths.app_root() / "packaging"          # components.json + requirements-*.txt (installed version)
FETCH_MODELS = paths.app_root() / "tools" / "fetch_models.py"
SELF_CHECK = paths.app_root() / "tools" / "selfcheck.py"
CHECK_FILE = "selfcheck.json"  # in local_dir()
VARIANTS = ("cpu", "cu126")
ASR_MODELS = ("medium", "large-v3")
MIN_DRIVER = (528, 33)        # oldest NVIDIA Windows driver that runs CUDA 12.x builds (minor-version compatibility)
LARGE_V3_VRAM_MB = 7000       # Whisper large-v3 float16 + alignment peaks at ~6 GB
REPO = "ChouYangEn0401/Auto-Strum"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Disk space after installing (measured on Windows 11, 2026-12: CPU env 4.4 GB of which torch 3.0 GB;
# torch cu126 6.6 GB); the pip cache needs the download size on top while installing.
# Models: their own sizes from tools/fetch_models.py (CPU set with Whisper medium: 2.9 GB).
INSTALLED_BYTES = {"env": 60 << 20, "base": 170 << 20, "analysis": 1300 << 20,
                   "torch-cpu": 3100 << 20, "torch-cu126": 6800 << 20}
MARGIN = 500 << 20


class SetupError(RuntimeError):
    """A failure whose message is meant for the user (no paths, no internals)."""


class Cancelled(Exception):
    """The user cancelled the setup job."""


# ------------------------------------------------------------------ environment / locations

ASCII_ENV = "KARASTRUM_ASCII_DIR"      # (or the legacy AUTOSTRUM_ASCII_DIR) replaces %ProgramData% as the base of torch_home()'s ASCII folder
LOCATION_FILE = "models-location.txt"  # in local_dir(): that ASCII folder, for the uninstaller to remove


def torch_home() -> Path:
    """TORCH_HOME of the installed version: models\\torch, unless that path has non-ASCII characters.
    torch.jit.load (e.g. whisperx's silero VAD fallback; the default ASR uses faster-whisper's bundled
    ONNX VAD) hands the UTF-8 path to the C runtime's fopen, which fails with "Illegal byte sequence"
    for a Chinese user name (Hugging Face models, ctranslate2 and torch.load are fine). So the torch
    hub files (beat_this, the English alignment model) go to an ASCII folder,
    %ProgramData%\\AutoStrum\\<id>\\torch; the uninstaller finds it through local_dir()\\models-location.txt."""
    p = paths.models_dir() / "torch"
    if os.name != "nt" or str(p).isascii():
        return p
    base = Path(paths.getenv(ASCII_ENV) or os.environ.get("ProgramData") or "C:/ProgramData")
    if not str(base).isascii():
        base = Path(os.environ.get("PUBLIC") or "C:/Users/Public")
    uid = hashlib.sha1(str(paths.local_dir()).lower().encode("utf-8")).hexdigest()[:12]
    return paths.app_folder(base) / uid / "torch"  # the legacy base\AutoStrum while only that one exists


def configure_environment() -> None:
    """Installed version: point the model caches into local_dir() (torch hub: torch_home()) so
    uninstalling removes them, and keep Python's I/O in UTF-8 (Chinese user names / paths).
    Child processes inherit all of it."""
    if not paths.is_installed():
        return
    m = paths.models_dir()
    os.environ.setdefault("HF_HOME", str(m / "huggingface"))
    if "TORCH_HOME" not in os.environ:
        th = torch_home()
        if th != m / "torch":
            try:
                paths.local_dir().mkdir(parents=True, exist_ok=True)
                (paths.local_dir() / LOCATION_FILE).write_text(str(th.parent), encoding="utf-8")
                if (m / "torch").is_dir() and not th.exists():  # fetched before this rule existed: move
                    th.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(m / "torch"), str(th))
            except OSError:
                pass
        os.environ["TORCH_HOME"] = str(th)
    os.environ.setdefault("XDG_CACHE_HOME", str(paths.local_dir() / "cache"))  # other libraries' caches
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")


def env_python(windowed: bool = False) -> Path:
    return paths.env_dir() / "Scripts" / ("pythonw.exe" if windowed else "python.exe") if os.name == "nt" \
        else paths.env_dir() / "bin" / "python3"


def env_site_packages() -> Path:
    return paths.env_dir() / "Lib" / "site-packages" if os.name == "nt" \
        else paths.env_dir() / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"


def base_python() -> Path:
    """The bundled interpreter ({app}\\python\\python.exe next to {app}\\app), else this one's base."""
    exe = "python.exe" if os.name == "nt" else "python3"
    p = paths.app_root().parent / "python" / exe
    if p.is_file():
        return p
    return Path(getattr(sys, "_base_executable", "") or sys.executable)


def running_in_env() -> bool:
    try:
        return Path(sys.prefix).resolve() == paths.env_dir().resolve()
    except OSError:
        return False


def ensure_env(log=print) -> Path:
    """Create %LOCALAPPDATA%\\AutoStrum\\env (venv of the bundled Python, with pip) or, when the program
    moved (pyvenv.cfg 'home' points elsewhere), repoint it. Returns the env's python.exe."""
    env, py, base = paths.env_dir(), env_python(), base_python()
    cfg = env / "pyvenv.cfg"
    if py.is_file() and cfg.is_file():
        _fix_home(cfg, base.parent, log)
        return py
    log("建立 Python 環境 …")
    env.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([str(base), "-X", "utf8", "-I", "-m", "venv", str(env)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                       creationflags=CREATE_NO_WINDOW, timeout=600)
    if r.returncode != 0 or not py.is_file():
        _setup_log(r.stdout or "")
        raise SetupError("無法建立 Python 環境（詳細內容在 logs\\setup.log）")
    return py


def _fix_home(cfg: Path, home: Path, log=print):
    try:
        text = cfg.read_text(encoding="utf-8")
    except OSError:
        return
    m = re.search(r"^home\s*=\s*(.*)$", text, re.M)
    if not m or not home.is_dir():
        return
    try:
        same = Path(m.group(1).strip()).resolve() == home.resolve()
    except OSError:
        same = False
    if same:
        return
    old = m.group(1).strip()
    text = text.replace(m.group(0), f"home = {home}")
    text = re.sub(r"^(executable|command)\s*=.*$\n?", "", text, flags=re.M)
    cfg.write_text(text, encoding="utf-8")
    log(f"Python 環境改用新的程式位置（原本：{old}）")


# ------------------------------------------------------------------ settings / logs

def save_settings(**changes) -> dict:
    s = paths.load_settings()
    s.update({k: v for k, v in changes.items() if v is not None})
    p = paths.settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return s


_LOG_LOCK = threading.Lock()


def _setup_log(text: str):
    try:
        paths.logs_dir().mkdir(parents=True, exist_ok=True)
        with _LOG_LOCK, open(paths.logs_dir() / "setup.log", "a", encoding="utf-8") as f:
            f.write(text if text.endswith("\n") else text + "\n")
    except OSError:
        pass


# ------------------------------------------------------------------ what is installed

def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def components_info() -> dict | None:
    try:
        return json.loads((REQ_DIR / "components.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def can_install() -> bool:
    return paths.is_installed() and components_info() is not None


def pinned(fname: str) -> dict:
    """{normalized name: version} of a requirements-*.txt (version without +local label)."""
    out = {}
    try:
        text = (REQ_DIR / fname).read_text(encoding="utf-8")
    except OSError:
        return out
    for m in re.finditer(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)", text, re.M):
        out[norm(m.group(1))] = m.group(2)
    return out


def installed_dists() -> dict:
    """{normalized name: version} of the environment the analysis runs in: the installed version's
    env folder, else (development) this interpreter's own packages."""
    if paths.is_installed() and not running_in_env():
        sp = env_site_packages()
        dists = importlib.metadata.distributions(path=[str(sp)]) if sp.is_dir() else []
    else:
        dists = importlib.metadata.distributions()
    out = {}
    for d in dists:
        try:
            out[norm(d.metadata["Name"])] = d.version
        except Exception:  # noqa: BLE001 - broken metadata: skip
            continue
    return out


def _vbase(v: str) -> str:
    return v.split("+", 1)[0]


def component_state(have: dict, want: dict, loose=("yt-dlp",)) -> str:
    """ok | missing | partial (some packages missing) | outdated (other versions than the lock file)."""
    if not want:
        return "unknown"
    got = [n for n in want if n in have]
    if not got:
        return "missing"
    if len(got) < len(want):
        return "partial"
    if any(_vbase(have[n]) != _vbase(want[n]) for n in want if n not in loose):
        return "outdated"
    return "ok"


def torch_variant(have: dict) -> str | None:
    v = have.get("torch")
    if not v:
        return None
    local = v.partition("+")[2]
    return "cu126" if local.startswith("cu") else "cpu"


def _fm():
    """tools/fetch_models.py as a module (its MODELS registry and cache checks)."""
    mod = sys.modules.get("karastrum_fetch_models")
    if mod is None:
        spec = importlib.util.spec_from_file_location("karastrum_fetch_models", FETCH_MODELS)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules["karastrum_fetch_models"] = mod
    return mod


STRUM_MODEL = "htdemucs_6s"  # optional model (fetch_models group "strum"): only the strum analysis loads it


def strum_model_missing() -> dict | None:
    """The htdemucs_6s entry of tools/fetch_models.py when it is not in the model cache (the strum analysis
    will download it, analyze.py through demucs), else None. Never raises: None when it cannot tell."""
    try:
        fm = _fm()
        m = fm.BY_ID[STRUM_MODEL]
        return None if fm.present(m) else m
    except Exception:  # noqa: BLE001 - only decides whether to say "downloading"
        return None


OFFLINE_MODES = ("auto", "on", "off")


def hub_offline(mode: str = "auto", log=print, **need) -> bool:
    """--offline of analyze.py / tools/prepare_lyrics.py: huggingface_hub's offline mode for this process (and
    its children). huggingface_hub asks the Hub for the latest revision of every file it loads, cached or not;
    without a network each request is retried until it times out (about 25 s a file, minutes per analysis)
    before the cached copy is used. HF_HUB_OFFLINE=1 loads the cached copies at once.
      auto  on when every model this run loads is in the cache (fetch_models.needed(**need): asr, lang,
            strum, demucs, beats), so a model still missing is downloaded as before; an HF_HUB_OFFLINE
            already in the environment is left as it is
      on    always (a missing model then fails at once instead of downloading)
      off   never set here
    Must run before huggingface_hub is imported (it reads the variable once; transformers takes its value
    from huggingface_hub, so TRANSFORMERS_OFFLINE is not needed). Returns True if offline mode is on."""
    if mode == "off":
        return False
    if mode == "auto":
        if "HF_HUB_OFFLINE" in os.environ:
            return os.environ["HF_HUB_OFFLINE"].strip().upper() in ("1", "ON", "YES", "TRUE")
        try:
            fm = _fm()
            gone = fm.missing(fm.needed(**need))
        except Exception as e:  # noqa: BLE001 - cannot tell: stay online (the behaviour before)
            log(f"  models: cache not checked ({type(e).__name__}): Hugging Face is asked as usual")
            return False
        if gone:
            log(f"  models: {', '.join(gone)} not downloaded yet: Hugging Face is asked as usual")
            return False
    os.environ["HF_HUB_OFFLINE"] = "1"
    hub = sys.modules.get("huggingface_hub.constants")
    if hub is not None:  # imported already (not by analyze.py / prepare_lyrics.py): switch it there too
        hub.HF_HUB_OFFLINE = True
    log("  models: " + ("every model this run needs is downloaded" if mode == "auto" else "--offline on")
        + ": offline mode, Hugging Face is not contacted")
    return True


# ------------------------------------------------------------------ hardware

_HW: dict = {}


def _driver_tuple(s: str) -> tuple:
    try:
        return tuple(int(x) for x in s.strip().split(".")[:2])
    except ValueError:
        return (0, 0)


def _nvidia_smi() -> list[dict]:
    """GPUs reported by nvidia-smi ([] without an NVIDIA driver). AUTOSTRUM_FAKE_GPU=none or
    'NAME|DRIVER|VRAM_MB' replaces the real query (tests, and to check the CPU-only flow)."""
    fake = os.environ.get("KARASTRUM_FAKE_GPU")
    if fake is not None:
        if fake.strip().lower() in ("", "none", "0"):
            return []
        name, drv, mem = (fake.split("|") + ["", "", "0"])[:3]
        return [{"name": name, "driver": drv, "vram_mb": int(mem or 0)}]
    exe = shutil.which("nvidia-smi")
    if not exe and os.name == "nt":
        cand = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
        exe = str(cand) if cand.is_file() else None
    if not exe:
        return []
    try:
        r = subprocess.run([exe, "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader,nounits"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True,
                           encoding="utf-8", errors="replace", timeout=15, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in (r.stdout or "").splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3 and parts[0]:
            try:
                mem = int(float(parts[2]))
            except ValueError:
                mem = 0
            out.append({"name": parts[0][:80], "driver": parts[1][:20], "vram_mb": mem})
    return out


def _ram_bytes() -> int:
    if os.name != "nt":
        return 0
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(st)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return int(st.ullTotalPhys)
    except Exception:  # noqa: BLE001
        pass
    return 0


# Microsoft Visual C++ 2015-2022 runtime (x64). PyTorch, CTranslate2, ONNX Runtime, numba, scikit-learn ... import
# msvcp140.dll (ONNX Runtime also msvcp140_1.dll); neither is part of Windows or of the bundled Python (which has
# only vcruntime140*.dll), so on a PC without the "Visual C++ Redistributable" every analysis import fails with
# "DLL load failed". The setup page detects that before downloading anything and links Microsoft's installer.
VCRT_DLLS = ("msvcp140.dll", "msvcp140_1.dll")
VCRT_MIN = (14, 40)   # VS 2022 17.10+ builds (PyTorch 2.8, ONNX Runtime 1.32) want a runtime at least this new
VCRT_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"  # Microsoft's permanent link to the current x64 package


def _file_version(p: Path) -> tuple | None:
    """(major, minor, build, private) of a Windows DLL's version resource, None if it has none."""
    try:
        import ctypes
        from ctypes import wintypes

        ver = ctypes.WinDLL("version")
        size = ver.GetFileVersionInfoSizeW(str(p), None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(str(p), 0, size, buf):
            return None
        ptr, n = ctypes.c_void_p(), wintypes.UINT()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(n)) or n.value < 16:
            return None
        ffi = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint32 * 4)).contents  # signature, struc version, MS, LS
        return (ffi[2] >> 16, ffi[2] & 0xFFFF, ffi[3] >> 16, ffi[3] & 0xFFFF)
    except Exception:  # noqa: BLE001
        return None


def vc_runtime() -> dict:
    """{"ok", "old", "version", "missing", "url"} of the Visual C++ runtime in System32 (AUTOSTRUM_FAKE_VCRT=missing
    or old simulates a PC without / with an outdated one)."""
    if os.name != "nt":
        return {"ok": True, "old": False, "version": None, "missing": [], "url": VCRT_URL}
    sysdir = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32"
    missing = [d for d in VCRT_DLLS if not (sysdir / d).is_file()]
    v = _file_version(sysdir / VCRT_DLLS[0]) if VCRT_DLLS[0] not in missing else None
    fake = (os.environ.get("KARASTRUM_FAKE_VCRT") or "").strip().lower()
    if fake == "missing":
        missing, v = list(VCRT_DLLS), None
    elif fake == "old":
        missing, v = [], (14, 16, 27033, 0)
    return {"ok": not missing, "old": bool(v) and v[:2] < VCRT_MIN, "version": ".".join(map(str, v)) if v else None,
            "missing": missing, "url": VCRT_URL}


def hardware(refresh: bool = False) -> dict:
    """{"gpus", "gpu" (best usable NVIDIA or None), "cpu_threads", "ram", "recommend": {variant, asr}, "vcrt"}."""
    if _HW and not refresh and time.time() - _HW["t"] < 300:
        return _HW["v"]
    gpus = _nvidia_smi()
    usable = [g for g in gpus if _driver_tuple(g["driver"]) >= MIN_DRIVER]
    gpu = max(usable, key=lambda g: g["vram_mb"]) if usable else None
    if gpu:
        rec = {"variant": "cu126", "asr": "large-v3" if gpu["vram_mb"] >= LARGE_V3_VRAM_MB else "medium"}
    else:
        rec = {"variant": "cpu", "asr": "medium"}
    v = {"gpus": gpus, "gpu": gpu, "old_driver": bool(gpus) and not usable,
         "min_driver": ".".join(map(str, MIN_DRIVER)), "cpu_threads": os.cpu_count() or 0,
         "ram": _ram_bytes(), "recommend": rec, "vcrt": vc_runtime()}
    _HW.update(t=time.time(), v=v)
    return v


def disk_free(p: Path | None = None) -> int:
    p = Path(p or paths.local_dir())
    while not p.exists() and p.parent != p:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return 0


# ------------------------------------------------------------------ status

def status() -> dict:
    """Everything setup.html shows (no absolute paths: folders are opened with open_folder)."""
    comp = components_info()
    have = installed_dists()
    hw = hardware()
    st = paths.load_settings() if paths.is_installed() else {}
    asr = st.get("asr_model") if st.get("asr_model") in ASR_MODELS else hw["recommend"]["asr"]
    base_want = pinned("requirements-base.txt") or {"yt-dlp": "?", "imageio-ffmpeg": "?"}
    ana_want = pinned("requirements-analysis.txt") or {"whisperx": "?", "demucs": "?", "beat-this": "?"}
    torch_want = pinned("requirements-torch-cpu.txt") or {"torch": "?"}
    if comp is None:  # development checkout: report presence only
        base_state = "ok" if all(n in have for n in ("yt-dlp", "imageio-ffmpeg")) else "missing"
        ana_state = "ok" if all(n in have for n in ("torch", "whisperx", "demucs", "beat-this")) else "missing"
    else:
        base_state = component_state(have, base_want)
        ana_state = component_state(have, {**ana_want, **{k: v for k, v in torch_want.items()}})
    variant = torch_variant(have)
    fm = _fm()
    models = []
    for m in fm.MODELS:
        need = m["group"] == "core" or (m["group"] == "asr" and m["asr"] == asr)
        models.append({"id": m["id"], "label": m["label"], "size": m["size"], "group": m["group"],
                       "asr": m.get("asr"), "present": fm.present(m), "needed": need, "license": m["license"],
                       "note": m.get("note")})
    models_ok = all(m["present"] for m in models if m["needed"])
    check = check_status(have)
    out = {
        "version": __version__, "installed": paths.is_installed(), "can_install": can_install(),
        "hardware": hw, "disk_free": disk_free(), "settings": {"variant": st.get("variant"), "asr_model": asr},
        "components": {
            "base": {"state": base_state, "download": (comp or {}).get("base", {}).get("download"),
                     "yt_dlp": have.get("yt-dlp")},
            "analysis": {"state": ana_state, "variant": variant, "torch": have.get("torch"),
                         "download": {v: ((comp or {}).get("analysis", {}).get("download") or 0)
                                      + ((comp or {}).get("torch", {}).get(v, {}).get("download") or 0)
                                      for v in VARIANTS} if comp else None},
        },
        "models": models, "models_ok": models_ok,
        "installed_bytes": INSTALLED_BYTES,
        "check": check,
    }
    # installed version: "ready" also needs the self-check of this environment to have passed
    check_ok = not paths.is_installed() or bool(check and check["ok"] and not check["stale"] and check["full"])
    out["ready"] = base_state == "ok" and ana_state == "ok" and models_ok and check_ok
    # downloading only needs the base part: it is broken only when a current check says so
    base_broken = bool(paths.is_installed() and check and not check["stale"]
                       and any(not c["ok"] and c["id"] in BASE_CHECKS for c in check["checks"]))
    out["base_ready"] = base_state == "ok" and not base_broken
    return out


# ------------------------------------------------------------------ self-check (tools/selfcheck.py)

BASE_CHECKS = ("import:yt_dlp", "import:imageio_ffmpeg", "import:pptx", "import:PIL", "native:ffmpeg")


def env_signature(have: dict | None = None) -> str:
    """Which packages the environment has (yt-dlp left out: updating it must not invalidate the check)."""
    have = installed_dists() if have is None else have
    text = "\n".join(f"{n}=={v}" for n, v in sorted(have.items()) if n != "yt-dlp")
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def load_check() -> dict | None:
    try:
        v = json.loads((paths.local_dir() / CHECK_FILE).read_text(encoding="utf-8"))
        return v if isinstance(v, dict) and isinstance(v.get("checks"), list) else None
    except (OSError, ValueError):
        return None


def check_status(have: dict | None = None) -> dict | None:
    """The last self-check for setup.html: {"time","ok","stale" (the environment changed since),"full"
    (analysis + models were checked),"failed","checks":[{"id","group","label","ok","detail","error"}]}."""
    c = load_check()
    if not c:
        return None
    checks = [{k: x.get(k) for k in ("id", "group", "label", "ok", "detail", "error")}
              for x in c["checks"] if isinstance(x, dict)]
    return {"time": c.get("time"), "ok": bool(c.get("ok")), "stale": c.get("signature") != env_signature(have),
            "full": c.get("scope") == "analysis" and bool(c.get("models")), "device": c.get("device"),
            "failed": sum(1 for x in checks if not x["ok"]), "checks": checks}


def run_check(ctx: Ctx, scope: str | None = None, models: bool | None = None, asr: str | None = None) -> dict:
    """Run tools/selfcheck.py in the environment, log one line per item, keep the result in selfcheck.json
    (tracebacks only in logs\setup.log). Raises SetupError naming the failed items."""
    have = installed_dists()
    if scope is None:
        scope = "analysis" if "torch" in have else "base"
    if models is None:
        models = scope == "analysis"
    asr = asr or (paths.load_settings().get("asr_model") if paths.is_installed() else None) or "auto"
    py = env_python() if paths.is_installed() else Path(sys.executable)
    if not py.is_file():
        raise SetupError("還沒有建立 Python 環境；請先安裝基本元件")
    cmd = [py, "-X", "utf8", "-I", SELF_CHECK, "--machine", "--scope", scope, "--asr", asr] + (["--models"] if models else [])
    checks, summary = [], {}

    def on_line(ln: str):
        if ln.startswith("@check "):
            try:
                c = json.loads(ln[7:])
            except ValueError:
                return
            checks.append(c)
            ctx.log(("✓ " if c.get("ok") else "✗ ") + str(c.get("label")) +
                    ("" if c.get("ok") else "：" + str(c.get("error") or "")[:300]))
            if not c.get("ok") and c.get("trace"):
                _setup_log(f"---- self-check failed: {c.get('label')}\n{c['trace']}")
            ctx.step({"step": "自我檢查", "checks": len(checks)})
        elif ln.startswith("@summary "):
            try:
                summary.update(json.loads(ln[9:]))
            except ValueError:
                pass
        elif ln.strip() and not ln.startswith("@"):
            _setup_log(ln)

    ctx.log("── 自我檢查：逐一載入元件" + ("與模型（各跑一小段）" if models else ""))
    rc = run_cmd(ctx, cmd, on_line, timeout=1800)
    if not checks:
        raise SetupError("自我檢查沒有辦法執行（Python 環境可能損壞）；詳細內容在記錄資料夾的 setup.log")
    failed = [c for c in checks if not c.get("ok")]
    result = {"time": _dt.datetime.now().astimezone().isoformat(timespec="seconds"), "ok": not failed and rc == 0,
              "scope": scope, "models": models, "signature": env_signature(), "device": summary.get("device"),
              "versions": {k: summary.get(k) for k in ("python", "torch", "cuda")},
              "checks": [{k: c.get(k) for k in ("id", "group", "label", "ok", "detail", "error", "seconds")}
                         for c in checks]}
    try:
        paths.local_dir().mkdir(parents=True, exist_ok=True)
        tmp = paths.local_dir() / (CHECK_FILE + ".tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, paths.local_dir() / CHECK_FILE)
    except OSError:
        pass
    if failed:
        names = "、".join(f"{c.get('label')}（{str(c.get('error') or '')[:120]}）" for c in failed[:3])
        raise SetupError(f"自我檢查有 {len(failed)} 項沒有通過：{names}" + ("…" if len(failed) > 3 else "")
                         + "。設定頁下方列出每一項的原因；完整記錄在記錄資料夾的 setup.log")
    ctx.log(f"自我檢查全部通過（{len(checks)} 項）")
    return result


# ------------------------------------------------------------------ install plan

def parse_plan(body: dict) -> dict:
    """Validate POST /api/setup/install {"components":[...], "variant", "asr", "english", "strum"} (ValueError -> 400).
    english / strum: also the optional English alignment model / htdemucs_6s (strum analysis), default false."""
    allowed = {"components", "variant", "asr", "english", "strum"}
    extra = set(body) - allowed
    if extra:
        raise ValueError("未知的欄位：" + "、".join(sorted(extra))[:100])
    comps = body.get("components")
    if not isinstance(comps, list) or not comps or not all(c in ("base", "analysis", "models") for c in comps):
        raise ValueError("components 必須是 base / analysis / models 的清單")
    hw = hardware()
    variant = body.get("variant", hw["recommend"]["variant"])
    if variant not in VARIANTS:
        raise ValueError("variant 必須是 cpu 或 cu126")
    if variant == "cu126" and not hw["gpu"]:
        raise ValueError("這台電腦沒有可用的 NVIDIA 顯示卡（或驅動程式太舊），只能安裝 CPU 版")
    asr = body.get("asr", hw["recommend"]["asr"])
    if asr not in ASR_MODELS:
        raise ValueError("asr 必須是 medium 或 large-v3")
    english = body.get("english", False)
    if not isinstance(english, bool):
        raise ValueError("english 必須是 true / false")
    strum = body.get("strum", False)
    if not isinstance(strum, bool):
        raise ValueError("strum 必須是 true / false")
    comps = [c for c in ("base", "analysis", "models") if c in comps]
    if "analysis" in comps and "base" not in comps:
        comps.insert(0, "base")  # the analysis environment always has the base packages too
    return {"components": comps, "variant": variant, "asr": asr, "english": english, "strum": strum}


def _steps(plan: dict) -> list[dict]:
    """The work still to do for this plan, with download bytes as progress weights."""
    comp = components_info() or {}
    have = installed_dists()
    steps = []
    if not env_python().is_file():
        steps.append({"id": "env", "label": "建立 Python 環境", "bytes": 20 << 20, "disk": INSTALLED_BYTES["env"]})
    if "base" in plan["components"] and component_state(have, pinned("requirements-base.txt")) != "ok":
        b = comp.get("base", {}).get("download") or (40 << 20)
        steps.append({"id": "base", "label": "基本元件（YouTube 下載、轉檔）", "bytes": b,
                      "disk": INSTALLED_BYTES["base"] + b})
    if "analysis" in plan["components"]:
        v = plan["variant"]
        tw = pinned(f"requirements-torch-{v}.txt").get("torch")
        if not (have.get("torch") and torch_variant(have) == v and tw and have["torch"] == tw):
            b = comp.get("torch", {}).get(v, {}).get("download") or (600 << 20)
            steps.append({"id": "torch", "label": f"PyTorch（{'NVIDIA 顯示卡版' if v == 'cu126' else 'CPU 版'}）",
                          "bytes": b, "disk": INSTALLED_BYTES[f"torch-{v}"] + b})
        if component_state(have, pinned("requirements-analysis.txt")) != "ok":
            b = comp.get("analysis", {}).get("download") or (260 << 20)
            steps.append({"id": "analysis", "label": "分析元件（whisperx、demucs、beat_this…）", "bytes": b,
                          "disk": INSTALLED_BYTES["analysis"] + b})
    if "models" in plan["components"]:
        fm = _fm()
        want = fm.select(plan["asr"], plan["english"], strum=plan.get("strum", False))
        todo = [m for m in want if not fm.present(m)]
        if todo:
            b = sum(m["size"] - fm.done_bytes(m) for m in todo)
            steps.append({"id": "models", "label": f"模型（{len(todo)} 個）", "bytes": max(b, 1 << 20), "disk": b})
    # every install ends with the self-check: imports, ffmpeg, PyTorch (+ the GPU) and each model run once
    steps.append({"id": "check", "label": "自我檢查（逐一載入元件與模型）", "bytes": 60 << 20, "disk": 0})
    return steps


def estimate(plan: dict) -> dict:
    steps = _steps(plan)
    work = [s for s in steps if s["id"] != "check"]  # only the check left: nothing to download or install
    return {"steps": [{"id": s["id"], "label": s["label"], "bytes": s["bytes"]} for s in work],
            "download": sum(s["bytes"] for s in work if s["id"] != "env"),
            "disk": sum(s["disk"] for s in work) + (MARGIN if work else 0), "free": disk_free()}


def check_space(plan: dict) -> dict:
    est = estimate(plan)
    if est["steps"] and est["free"] and est["free"] < est["disk"]:
        gb = lambda b: f"{b / 2**30:.1f} GB"  # noqa: E731
        raise SetupError(f"磁碟空間不足：需要約 {gb(est['disk'])}，目前只剩 {gb(est['free'])}。"
                         "請清出空間（或少選幾個元件）後再試")
    return est


# ------------------------------------------------------------------ running commands

class Ctx:
    """What a setup job reports through (server.py wraps its job dict in one of these)."""

    def __init__(self, log=print, progress=lambda p: None, cancelled=lambda: False, step=lambda info: None):
        self.log, self.progress, self.cancelled, self.step = log, progress, cancelled, step


def kill_tree(pid: int):
    """End a process and its children - by PID only."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=30,
                           creationflags=CREATE_NO_WINDOW)
        else:
            os.kill(int(pid), 9)
    except (OSError, subprocess.SubprocessError):
        pass


def _child_env() -> dict:
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONUNBUFFERED="1",
               PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_INPUT="1")
    for k in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "PIP_REQUIRE_VIRTUALENV", "__PYVENV_LAUNCHER__"):
        env.pop(k, None)
    return env


_PROCS: set = set()  # running setup commands (kill_running() ends them when the server quits)


def kill_running():
    for pid in list(_PROCS):
        kill_tree(pid)


def run_cmd(ctx: Ctx, cmd: list, on_line=None, timeout: float | None = None) -> int:
    """Run a fixed command, streaming its lines to on_line (default: the job log) and logs/setup.log;
    the user's cancel ends the whole process tree. Returns the exit code."""
    _setup_log(f"\n[{_dt.datetime.now():%Y-%m-%d %H:%M:%S}] $ " + " ".join(f'"{c}"' if " " in str(c) else str(c)
                                                                         for c in cmd))
    proc = subprocess.Popen([str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace", bufsize=1,
                            env=_child_env(), cwd=str(paths.app_root()), creationflags=CREATE_NO_WINDOW)
    _PROCS.add(proc.pid)
    done = threading.Event()
    t0 = time.time()

    def watch():
        while not done.wait(0.4):
            if ctx.cancelled() or (timeout and time.time() - t0 > timeout):
                kill_tree(proc.pid)
                return

    threading.Thread(target=watch, daemon=True).start()
    try:
        for line in proc.stdout:
            for part in line.rstrip("\n").split("\r"):
                if part.strip():
                    if not part.startswith("Progress "):
                        _setup_log(part)
                    (on_line or ctx.log)(part.rstrip())
        rc = proc.wait()
    finally:
        done.set()
        _PROCS.discard(proc.pid)
    if ctx.cancelled():
        raise Cancelled()
    return rc


_FROM_RE = re.compile(r"\s+\(from -r .*\)$")


class _PipLines:
    """pip --progress-bar raw output -> progress within one step; noise kept out of the job log."""

    def __init__(self, ctx: Ctx, report):
        self.ctx, self.report = ctx, report
        self.completed = self.cur = self.cur_total = 0

    def __call__(self, line: str):
        m = re.fullmatch(r"Progress (\d+) of (\d+)", line.strip())
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if b != self.cur_total or a < self.cur:
                self.completed += self.cur_total
                self.cur_total = b
            self.cur = a
            self.report(self.completed + self.cur)
            return
        if line.startswith("Requirement already satisfied"):
            return
        self.ctx.log(_FROM_RE.sub("", line))


def env_pip_version() -> tuple:
    """pip's version inside the env (the bundled Python brings pip 26; an older one lacks some options)."""
    try:
        for d in importlib.metadata.distributions(path=[str(env_site_packages())]):
            if norm(d.metadata["Name"] or "") == "pip":
                return tuple(int(x) for x in re.findall(r"\d+", d.version)[:2])
    except Exception:  # noqa: BLE001
        pass
    return (0, 0)


def _pip(ctx: Ctx, py: Path, args: list, report) -> None:
    cache = paths.local_dir() / "cache" / "pip"
    ver = env_pip_version()
    cmd = [py, "-X", "utf8", "-I", "-m", "pip", "install", "--isolated", "--disable-pip-version-check", "--no-input",
           "--retries", "10", "--timeout", "60", "--cache-dir", cache, "--no-warn-script-location"]
    cmd += ["--progress-bar", "raw"] if ver >= (24, 1) else ["--progress-bar", "off"]  # raw: "Progress N of M" lines
    cmd += ["--resume-retries", "5"] if ver >= (25, 1) else []                       # resume a broken download
    cmd += args
    rc = run_cmd(ctx, cmd, _PipLines(ctx, report))
    if rc != 0:
        raise SetupError("下載或安裝套件失敗（多半是網路中斷）。按「繼續安裝」會從中斷處接著下載；"
                         "詳細內容在記錄中")


# ------------------------------------------------------------------ the install job

def run_install(plan: dict, ctx: Ctx) -> dict:
    """Do the plan (parse_plan): env -> base -> PyTorch -> analysis -> models -> self-check.
    Returns a summary for the job result. Raises SetupError (shown to the user) / Cancelled."""
    if not can_install():
        raise SetupError("開發版請照 README 用 pip 安裝元件")
    configure_environment()
    est = check_space(plan)
    vc = hardware(refresh=True)["vcrt"]
    if "analysis" in plan["components"] and not vc["ok"]:  # every analysis import would fail: stop before 4 GB
        raise SetupError("這台電腦沒有安裝 Microsoft Visual C++ 執行階段（PyTorch 等分析元件需要）。請先下載並執行 "
                         f"{VCRT_URL}（微軟官方安裝程式，需要系統管理員權限），裝好後再按「開始安裝」。")
    if "analysis" in plan["components"] and vc["old"]:
        ctx.log(f"注意：Microsoft Visual C++ 執行階段版本較舊（{vc['version']}）；分析元件載入失敗時，請先更新：{VCRT_URL}")
    steps = _steps(plan)
    total = sum(s["bytes"] for s in steps) or 1
    ctx.log(f"開始安裝：{'、'.join(s['label'] for s in steps) or '（全部都已安裝）'}")
    ctx.log(f"預計下載約 {est['download'] / 2**20:,.0f} MB")
    _setup_log(f"plan {json.dumps(plan)} steps {[s['id'] for s in steps]}")
    save_settings(variant=plan["variant"] if "analysis" in plan["components"] else None, asr_model=plan["asr"])
    start = 0
    result = {"warnings": [], "steps": []}
    for i, s in enumerate(steps, 1):
        if ctx.cancelled():
            raise Cancelled()
        ctx.log(f"── {s['label']}")
        info = {"step": s["label"], "index": i, "count": len(steps), "total": est["download"],
                "steps": result["steps"] + [{"id": s["id"], "label": s["label"], "state": "running"}]}
        ctx.step(info)
        step_ctx = Ctx(log=ctx.log, progress=ctx.progress, cancelled=ctx.cancelled, step=lambda _x, info=info: None)

        def report(done, s=s, start=start):
            ctx.progress(min(0.995, (start + min(done, s["bytes"])) / total))

        try:
            _run_step(s, plan, step_ctx, report, result)
        except (SetupError, Cancelled) as e:  # keep which step failed for setup.html
            info["steps"][-1].update(state="cancelled" if isinstance(e, Cancelled) else "error", error=str(e)[:400])
            ctx.step(info)
            raise
        result["steps"].append({"id": s["id"], "label": s["label"], "state": "ok"})
        start += s["bytes"]
        ctx.progress(min(0.995, start / total))
    importlib.invalidate_caches()
    st = status()
    result.update(ready=st["ready"], base_ready=st["base_ready"])
    ctx.log("完成" + ("：可以開始分析歌曲了" if st["ready"] else ""))
    for w in result["warnings"]:
        ctx.log("注意：" + w)
    return result


def _run_step(s: dict, plan: dict, ctx: Ctx, report, result: dict):
    sid = s["id"]
    if sid == "env":
        ensure_env(ctx.log)
        return
    py = ensure_env(ctx.log)
    if sid == "base":
        _pip(ctx, py, ["--require-hashes", "--only-binary", ":all:", "-r", REQ_DIR / "requirements-base.txt"], report)
    elif sid == "torch":
        v = plan["variant"]
        idx = (components_info() or {}).get("torch", {}).get(v, {}).get("index") \
            or f"https://download.pytorch.org/whl/{v}"
        _pip(ctx, py, ["--require-hashes", "--only-binary", ":all:", "--no-deps", "--index-url", idx,
                       "-r", REQ_DIR / f"requirements-torch-{v}.txt"], report)
    elif sid == "analysis":
        _pip(ctx, py, ["--require-hashes", "--only-binary", ":all:", "-r", REQ_DIR / "requirements-analysis.txt"],
             report)
    elif sid == "check":
        if any(x["id"] in ("base", "torch", "analysis") for x in result["steps"]):
            shutil.rmtree(paths.local_dir() / "cache" / "pip", ignore_errors=True)  # only needed to resume
        have = installed_dists()
        scope = "analysis" if "torch" in have else "base"
        fm = _fm()
        models = scope == "analysis" and all(fm.present(m) for m in fm.select(plan["asr"]))
        try:
            res = run_check(ctx, scope=scope, models=models, asr=plan["asr"])
        except SetupError:
            torch_v = have.get("torch", "")
            if plan["variant"] == "cu126" and "analysis" in plan["components"] and "+cu" in torch_v:
                ctx.log("提示：顯示卡版有問題時，可以改選「CPU 版」再按一次安裝（較慢但最穩定）")
            raise
        result["check"] = {"ok": res["ok"], "count": len(res["checks"]), "device": res.get("device")}
        if plan["variant"] == "cu126" and "analysis" in plan["components"] and res.get("versions", {}).get("cuda") is False:
            result["warnings"].append("裝了 NVIDIA 顯示卡版，但 PyTorch 抓不到顯示卡（驅動程式太舊？）。"
                                      "分析仍可用 CPU 執行；也可以更新驅動程式，或改裝 CPU 版")
    elif sid == "models":
        errs = []

        def on_line(ln: str):
            if ln.startswith("@progress "):
                try:
                    done, _tot = (int(x) for x in ln.split()[1:3])
                    report(done)
                except ValueError:
                    pass
            elif ln.startswith("@error "):
                errs.append(ln[7:])
            elif "hf_xet" in ln or "Xet Storage" in ln:
                pass  # huggingface_hub's hint to install hf_xet: plain HTTP is fine (and resumable)
            elif not ln.startswith("@"):
                ctx.log(ln)

        cmd = [py, "-X", "utf8", "-I", FETCH_MODELS, "--machine", "--asr", plan["asr"]] \
            + (["--english"] if plan["english"] else []) + (["--strum"] if plan.get("strum") else [])
        rc = run_cmd(ctx, cmd, on_line)
        if rc != 0:
            raise SetupError(f"有 {max(1, len(errs))} 個模型沒有下載完成（多半是網路中斷）；"
                             "按「繼續安裝」會從中斷處接著下載")


def check_job(ctx: Ctx) -> dict:
    """POST /api/setup/check: the self-check alone (also in a development checkout: its own interpreter)."""
    configure_environment()
    res = run_check(ctx)
    st = status()
    return {"ready": st["ready"], "base_ready": st["base_ready"], "check": {"ok": res["ok"], "count": len(res["checks"])}}


def update_ytdlp(ctx: Ctx) -> dict:
    """pip install -U yt-dlp (newest release, not hash-locked: YouTube changes often)."""
    if not can_install():
        raise SetupError("開發版請自己執行：pip install -U yt-dlp")
    py = ensure_env(ctx.log)
    before = installed_dists().get("yt-dlp")
    _pip(ctx, py, ["--upgrade", "--only-binary", ":all:", "yt-dlp"], lambda b: ctx.progress(min(0.9, b / (4 << 20))))
    shutil.rmtree(paths.local_dir() / "cache" / "pip", ignore_errors=True)
    importlib.invalidate_caches()
    after = installed_dists().get("yt-dlp")
    loaded = "yt_dlp" in sys.modules and running_in_env()
    ctx.log(f"yt-dlp：{before or '未安裝'} → {after}")
    return {"before": before, "after": after, "changed": before != after, "restart": bool(loaded and before != after)}


# ------------------------------------------------------------------ folders, about, updates

def folder(what: str) -> Path:
    """The folders setup.html / about.html may open (fixed list)."""
    table = {"library": paths.library_dir, "logs": paths.logs_dir, "models": paths.models_dir,
             "data": paths.local_dir}
    if what not in table:
        raise ValueError("沒有這個資料夾")
    return table[what]()


def open_folder(what: str, library: Path | None = None) -> None:
    p = Path(library) if what == "library" and library else folder(what)
    p.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.startfile(str(p))  # noqa: S606 - a fixed folder, opened in Explorer
    else:
        subprocess.Popen(["xdg-open" if sys.platform != "darwin" else "open", str(p)])


def _license_of(d) -> str:
    md = d.metadata
    lic = (md.get("License-Expression") or "").strip()
    if not lic:
        raw = (md.get("License") or "").strip()
        lic = raw.splitlines()[0] if raw and len(raw.splitlines()[0]) <= 60 else ""
    if not lic:
        cls = [c.split("::")[-1].strip() for c in (md.get_all("Classifier") or []) if c.startswith("License ::")]
        lic = "、".join(c for c in cls if c != "OSI Approved")
    return lic[:80] or "（未標示，見套件網站）"


def packages() -> list[dict]:
    if paths.is_installed() and not running_in_env():
        sp = env_site_packages()
        dists = list(importlib.metadata.distributions(path=[str(sp)])) if sp.is_dir() else []
    else:
        dists = list(importlib.metadata.distributions())
    seen, out = set(), []
    for d in dists:
        try:
            name = d.metadata["Name"]
        except Exception:  # noqa: BLE001
            continue
        if not name or norm(name) in seen:
            continue
        seen.add(norm(name))
        out.append({"name": name, "version": d.version, "license": _license_of(d)})
    return sorted(out, key=lambda e: e["name"].lower())


NOTES = [
    {"title": "ffmpeg（影音轉檔）",
     "text": "由 imageio-ffmpeg 套件從 PyPI 下載到你的電腦，執行檔來自 gyan.dev 的組建，授權為 GPLv3。"
             "AutoStrum 以獨立程式（子行程）呼叫它，安裝包本身不含 ffmpeg。"},
    {"title": "NVIDIA CUDA 執行庫",
     "text": "只有選「NVIDIA 顯示卡版」時，PyTorch 的 cu126 套件會一併下載 NVIDIA CUDA 執行庫，依 NVIDIA 的授權條款使用。"},
    {"title": "模型",
     "text": "模型在第一次設定時從 Hugging Face、PyTorch、JKU 等原始來源下載，依各自的授權使用（下表）；"
             "中、英文以外的歌詞語言，對齊模型在第一次分析該語言時才從 Hugging Face 下載（都是寬鬆授權）。"},
    {"title": "安裝包內容",
     "text": "安裝包只含 AutoStrum 本身（含播放器與歌譜頁音檔變調用的 Signalsmith Stretch，MIT；匯出五線譜用的 "
             "OpenSheetMusicDisplay，BSD-3-Clause，內含 VexFlow 等 MIT 元件；都未修改）與 CPython 3.11"
             "（python-build-standalone 組建，PSF 授權，內含 OpenSSL、Tcl/Tk、SQLite、zlib 等），完整條文見下方"
             "「安裝包第三方授權」。其餘套件都在首次設定時從 PyPI／PyTorch 下載，"
             "完整清單（requirements.lock.txt 的每個套件與版本、授權）也列在同一份檔案的最後一節。"},
]


def about() -> dict:
    fm = _fm()
    notices = paths.app_root().parent / "THIRD-PARTY-NOTICES.txt"
    return {
        "version": __version__, "installed": paths.is_installed(),
        "python": sys.version.split()[0],
        "license": {"name": "PolyForm Noncommercial 1.0.0",
                    "notice": "Copyright 2026 ChouYangEn0401 (https://github.com/ChouYangEn0401/Auto-Strum)",
                    "url": "https://polyformproject.org/licenses/noncommercial/1.0.0"},
        "repo": f"https://github.com/{REPO}",
        "has_notices": notices.is_file(),
        "packages": packages(),
        "models": [{"label": m["label"], "license": m["license"], "present": fm.present(m),
                    "source": f"https://huggingface.co/{m['repo']}" if m["kind"] == "hf" else m["url"].split("/")[2]}
                   for m in fm.MODELS],
        "notes": NOTES,
    }


def license_text() -> str:
    return (paths.app_root() / "LICENSE.md").read_text(encoding="utf-8")


def notices_text() -> str | None:
    p = paths.app_root().parent / "THIRD-PARTY-NOTICES.txt"
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return None


def _vkey(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4])


def check_update(timeout: float = 10) -> dict:
    """Latest GitHub release (only when the user presses the button; nothing about the user is sent)."""
    url = f"https://api.github.com/repos/{REPO}/releases/latest"
    req = urllib.request.Request(url, headers={"User-Agent": "AutoStrum-update-check",
                                               "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read(1 << 20).decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"current": __version__, "latest": None, "newer": False, "url": None}
        raise SetupError("無法連線到 GitHub 檢查更新") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise SetupError("無法連線到 GitHub 檢查更新") from None
    tag = str(d.get("tag_name") or "")[:40]
    page = d.get("html_url") if isinstance(d.get("html_url"), str) else ""
    if not page.startswith(f"https://github.com/{REPO}/"):
        page = f"https://github.com/{REPO}/releases"
    latest = tag.lstrip("vV")
    newer = bool(latest) and _vkey(latest) > _vkey(__version__)
    return {"current": __version__, "latest": latest or None, "newer": newer, "url": page}
