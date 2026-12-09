"""Unit tests of the installer's pieces (no network, nothing installed, temp folders only).

    python tests/packaging_test.py

  - packaging/make_requirements.py: wheel tag filter, lock parsing with markers, hashed lines,
    dependency markers, license names from PyPI metadata, licenses to review
  - packaging/make_notices.py: vendor/ licenses (Signalsmith Stretch; OpenSheetMusicDisplay with VexFlow and
    the bundle's own notice; a vendor file not matching its VERSION.txt sha256 fails the build), the lock
    file's package list (a package added to the lock file, e.g. swift-f0, appears without code changes; a
    stale licenses.json fails the build)
  - karastrum/setup_api.py: component states, PyTorch variant, plan validation (english / strum), hardware rules
    (driver / VRAM, KARASTRUM_FAKE_GPU), pip progress parsing, requirement pins, venv relocation
    (pyvenv.cfg home), cancel kills the process tree, installed-mode environment, version compare,
    every install ends with the self-check; the self-check itself (tools/selfcheck.py, base scope, in
    this interpreter): result kept in selfcheck.json, tracebacks only in setup.log, stale after a change;
    vendor files checked, swift_f0 / melody / score imports listed, torchfcpe optional (skipped);
    htdemucs_6s optional: models_ok without it, downloaded only when the plan asks (strum)
  - tools/fetch_models.py: model selection (htdemucs_6s only with strum), cache detection (HF / torch hub
    checkpoints), resumable download against a local HTTP server (interrupted transfer, server ignoring
    Range, bad hash)
  - Hugging Face offline mode: fetch_models.needed() / missing() per Whisper size, language (registry or the
    language's repo) and strum; setup_api.hub_offline auto / on / off, an HF_HUB_OFFLINE already set is kept
  - server.py: static whitelist has setup.html / about.html, analyze and 整理歌詞 (prepare_lyrics) use
    the Whisper size from settings.json in installed mode only, lang "auto" / missing = automatic; the
    strum switch without htdemucs_6s: "first use downloads it" in the job log, offline one plain sentence;
    the commands it builds, run for real against the stand-in caches: offline mode exactly when every model
    of that run is there
  - launcher.pyw --stop: no run file -> nothing to do; never ends a process that is not ours
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="karastrum_packaging_test 測試 "))
for k in ("MODE", "LOCAL", "DATA", "LIBRARY", "FAKE_GPU", "ASCII_DIR"):  # also the legacy AUTOSTRUM_* (paths.getenv)
    os.environ.pop("KARASTRUM_" + k, None)
    os.environ.pop("AUTOSTRUM_" + k, None)
os.environ["KARASTRUM_LOCAL"] = str(TMP / "本機 資料" / "KaraStrum")  # never the real %LOCALAPPDATA%\KaraStrum
fails: list[str] = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    if not cond:
        fails.append(name)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ make_requirements.py
MR = load("make_requirements", ROOT / "packaging" / "make_requirements.py")
ok = lambda fn: MR.wheel_ok(fn)[0]  # noqa: E731
check("wheel: cp311 win_amd64", ok("numpy-2.4.6-cp311-cp311-win_amd64.whl"))
check("wheel: py3-none-any", ok("tqdm-4.70.1-py3-none-any.whl"))
check("wheel: py2.py3-none-any", ok("six-1.17.0-py2.py3-none-any.whl"))
check("wheel: abi3 cp39", ok("av-18.1.1-cp39-abi3-win_amd64.whl"))
check("wheel: not cp312", not ok("numpy-2.4.6-cp312-cp312-win_amd64.whl"))
check("wheel: not linux", not ok("numpy-2.4.6-cp311-cp311-manylinux_2_28_x86_64.whl"))
check("wheel: not win32", not ok("numpy-2.4.6-cp311-cp311-win32.whl"))
check("wheel: not abi3 newer than 3.11", not ok("x-1.0-cp312-abi3-win_amd64.whl"))
check("wheel: platform wheel ranks above pure", MR.wheel_ok("a-1-cp311-cp311-win_amd64.whl")[1]
      > MR.wheel_ok("a-1-py3-none-any.whl")[1])
lock = TMP / "lock.txt"
lock.write_text("# c\ntorch==2.8.0   # via x\ncolorama==0.4.6 ; sys_platform == \"win32\"   # via tqdm\n"
                "typing_extensions==4.16.0\n", encoding="utf-8")
L = MR.parse_lock(lock)
check("lock: names, versions, markers", [(e["norm"], e["version"], e["marker"]) for e in L] ==
      [("torch", "2.8.0", None), ("colorama", "0.4.6", 'sys_platform == "win32"'), ("typing-extensions", "4.16.0", None)])
line = MR.req_line("colorama", "0.4.6", 'sys_platform == "win32"', ["b" * 64, "a" * 64, "a" * 64])
check("hashed line: marker + sorted unique hashes",
      line == 'colorama==0.4.6 ; sys_platform == "win32" \\\n    --hash=sha256:' + "a" * 64 + " \\\n    --hash=sha256:" + "b" * 64)
check("markers evaluated for Windows / CPython 3.11", MR.deps_of(
    ["colorama; sys_platform == 'win32'", "uvloop; sys_platform != 'win32'", "pytest; extra == 'test'",
     "tomli; python_version < '3.11'", "numpy>=2"]) == ["colorama", "numpy"])
MIT_CLS = "License :: OSI Approved :: MIT License"
for info, want in [({"license_expression": "MIT", "license": "whatever"}, "MIT"),
                   ({"license": "BSD-3-Clause", "classifiers": [MIT_CLS]}, "BSD-3-Clause"),
                   ({"license": "Copyright (c) 2005, NumPy Developers.\nAll rights reserved.\n\nRedistribution and use in "
                                "source and binary forms ...", "classifiers": ["License :: OSI Approved :: BSD License"]},
                    "BSD License"),
                   ({"license": "                    GNU LESSER GENERAL PUBLIC LICENSE\n  Version 2.1 ..."}, "LGPL"),
                   ({"license": None, "classifiers": ["Programming Language :: Python"]}, "")]:
    check(f"license name from PyPI metadata -> {want or '(none)'}", MR.license_of(info) == want, MR.license_of(info))
check("licenses to review: copyleft / non-commercial / unstated",
      [MR.needs_review(x) for x in ("MIT", "Apache-2.0", "BSD-3-Clause AND MIT", "MPL-2.0", "LGPL-2.1-or-later",
                                     "GPL-3.0", "CC-BY-NC-4.0", "Other/Proprietary License", "")]
      == [False, False, False, False, True, True, True, True, True])

# ------------------------------------------------------------------ make_notices.py
MN = load("make_notices", ROOT / "packaging" / "make_notices.py")
real = MN.lock_versions(ROOT / "requirements.lock.txt")
check("real lock file parsed (python-pptx, torch, whisperx ...)", len(real) >= 100 and real.get("python-pptx")
      and real.get("torch") and real.get("whisperx"), str(len(real)))
pyd = TMP / "staged python"
(pyd / "Lib" / "site-packages" / "pip-26.3.dist-info" / "licenses" / "src" / "pip" / "_vendor" / "packaging").mkdir(
    parents=True)
(pyd / "LICENSE.txt").write_text("PSF LICENSE AGREEMENT FOR PYTHON 3.11\n", encoding="utf-8")
(pyd / "Lib" / "site-packages" / "pip-26.3.dist-info" / "licenses" / "src" / "pip" / "_vendor" / "packaging"
 / "LICENSE.APACHE").write_text("Apache License\nVersion 2.0, January 2004\n", encoding="utf-8")
lock2 = TMP / "lock2.txt"
lock2.write_text("torch==2.8.0\nyt-dlp==2026.11.23  # via requirements.txt\npython-pptx==1.0.2\n"
                 "swift-f0==0.3.0   # a package added later (melody track)\n"
                 "uvloop==0.21.0 ; sys_platform != \"win32\"\n", encoding="utf-8")
lic = {"lock": "lock2.txt", "packages": [
    {"name": "torch", "version": "2.8.0", "license": "BSD-3-Clause", "component": "torch"},
    {"name": "yt-dlp", "version": "2026.11.23", "license": "Unlicense", "component": "base"},
    {"name": "python-pptx", "version": "1.0.2", "license": "MIT", "component": "base"},
    {"name": "swift-f0", "version": "0.3.0", "license": "MIT", "component": "analysis"}],
    "not_installed": [{"name": "uvloop", "version": "0.21.0", "marker": 'sys_platform != "win32"'}]}
(TMP / "licenses.json").write_text(json.dumps(lic), encoding="utf-8")
out = TMP / "notices" / "THIRD-PARTY-NOTICES.txt"
args = [str(pyd), str(out), "--version", "9.9.9", "--vendor", str(ROOT / "vendor"),
        "--packages", str(TMP / "licenses.json"), "--lock", str(lock2)]
rc = MN.main(args)
txt = out.read_text(encoding="utf-8") if out.is_file() else ""
check("notices written", rc == 0 and txt.startswith("KaraStrum 9.9.9"))
check("notices: vendor/signalsmith-stretch with its MIT license and VERSION.txt",
      "app\\vendor\\signalsmith-stretch - LICENSE.txt" in txt and "MIT License" in txt and "1.3.2" in txt)
check("notices: vendor/opensheetmusicdisplay: OSMD (BSD-3-Clause) + VexFlow (MIT) + the bundle's own notice",
      "app\\vendor\\opensheetmusicdisplay - LICENSE.txt" in txt and "OpenSheetMusicDisplay 3.0.0\nLicense: BSD-3-Clause" in txt
      and "VexFlow 1.2.93" in txt and "app\\vendor\\opensheetmusicdisplay - opensheetmusicdisplay.min.js.LICENSE.txt" in txt
      and "JSZip v3.10.2" in txt and "opensheetmusicdisplay 3.0.0" in txt)
check("notices: CPython license", "PSF LICENSE AGREEMENT" in txt and "Apache License" in txt)
bad_vendor = TMP / "vendor copy"
shutil.copytree(ROOT / "vendor", bad_vendor)
with open(bad_vendor / "opensheetmusicdisplay" / "opensheetmusicdisplay.min.js", "ab") as fh:
    fh.write(b"\n// changed\n")
try:
    MN.main([str(pyd), str(TMP / "notices2.txt"), "--vendor", str(bad_vendor)])
    check("vendor file differing from its VERSION.txt sha256 -> build fails", False)
except SystemExit as e:
    check("vendor file differing from its VERSION.txt sha256 -> build fails", "opensheetmusicdisplay.min.js" in str(e), str(e))
rows = {ln.split()[0]: ln.split()[1:] for ln in txt.splitlines() if ln.startswith("  ") and len(ln.split()) >= 3}
check("notices: every locked package with version + license (swift-f0 added to the lock: listed)",
      rows.get("swift-f0") == ["0.3.0", "MIT"] and rows.get("python-pptx") == ["1.0.2", "MIT"]
      and rows.get("torch") == ["2.8.0", "BSD-3-Clause"] and rows.get("yt-dlp") == ["2026.11.23", "Unlicense"], str(rows))
check("notices: not-installed lock entry listed with its marker", "uvloop" in txt and 'sys_platform != "win32"' in txt)
check("notices: CRLF line ends (Notepad)", b"\r\n" in out.read_bytes())
lock2.write_text(lock2.read_text(encoding="utf-8") + "onnx==1.20.0\n", encoding="utf-8")
try:
    MN.main(args)
    check("lock file newer than licenses.json -> build fails", False)
except SystemExit as e:
    check("lock file newer than licenses.json -> build fails", "onnx==1.20.0" in str(e), str(e))
lock2.write_text("torch==2.8.0\nyt-dlp==2026.11.23\npython-pptx==1.0.2\nswift-f0==0.4.0\nuvloop==0.21.0\n",
                 encoding="utf-8")
try:
    MN.main(args)
    check("version changed in the lock file -> build fails", False)
except SystemExit as e:
    check("version changed in the lock file -> build fails", "swift-f0==0.4.0" in str(e), str(e))

# ------------------------------------------------------------------ setup_api.py
from karastrum import paths  # noqa: E402
from karastrum import setup_api as S  # noqa: E402

check("state ok", S.component_state({"a": "1.0", "b": "2"}, {"a": "1.0", "b": "2"}) == "ok")
check("state missing", S.component_state({}, {"a": "1.0"}) == "missing")
check("state partial", S.component_state({"a": "1.0"}, {"a": "1.0", "b": "2"}) == "partial")
check("state outdated", S.component_state({"a": "0.9"}, {"a": "1.0"}) == "outdated")
check("state: yt-dlp may be newer", S.component_state({"yt-dlp": "2027.1.1"}, {"yt-dlp": "2026.11.23"}) == "ok")
check("state: torch +cpu matches 2.8.0", S.component_state({"torch": "2.8.0+cpu"}, {"torch": "2.8.0+cu126"}) == "ok")
check("variant from torch", (S.torch_variant({"torch": "2.8.0+cu126"}), S.torch_variant({"torch": "2.8.0+cpu"}),
                             S.torch_variant({"torch": "2.8.0"}), S.torch_variant({})) == ("cu126", "cpu", "cpu", None))


def hw(fake):
    os.environ["KARASTRUM_FAKE_GPU"] = fake
    return S.hardware(refresh=True)


h = hw("none")
check("no GPU -> cpu + medium", h["gpu"] is None and h["recommend"] == {"variant": "cpu", "asr": "medium"})
h = hw("NVIDIA GeForce RTX 4070|610.88|12282")
check("RTX 4070 -> cu126 + large-v3", h["recommend"] == {"variant": "cu126", "asr": "large-v3"})
h = hw("NVIDIA GeForce GTX 1650|551.23|4096")
check("4 GB card -> cu126 + medium", h["recommend"] == {"variant": "cu126", "asr": "medium"})
h = hw("NVIDIA GeForce GTX 960|472.12|2048")
check("old driver -> cpu, flagged", h["gpu"] is None and h["old_driver"] and h["recommend"]["variant"] == "cpu")
hw("none")
for body, want in [({"components": ["models"]}, {"components": ["models"], "variant": "cpu", "asr": "medium",
                                                  "english": False, "strum": False}),
                   ({"components": ["analysis", "models"], "asr": "large-v3", "english": True, "strum": True},
                    {"components": ["base", "analysis", "models"], "variant": "cpu", "asr": "large-v3", "english": True,
                     "strum": True})]:
    check(f"plan {body}", S.parse_plan(body) == want, str(S.parse_plan(body)))
for bad in [{}, {"components": "base"}, {"components": ["base"], "variant": "cu126"}, {"components": ["base"], "x": 1},
            {"components": ["base"], "asr": "tiny"}, {"components": ["base"], "english": 1},
            {"components": ["base"], "strum": "yes"}]:
    try:
        S.parse_plan(bad)
        check(f"plan rejects {bad}", False)
    except ValueError:
        check(f"plan rejects {bad}", True)

progress = []
logged = []
pl = S._PipLines(S.Ctx(log=logged.append), progress.append)
for ln in ["Collecting a==1 (from -r C:\\x y\\req.txt (line 3))", "Progress 0 of 100", "Progress 50 of 100",
           "Progress 100 of 100", "Requirement already satisfied: b", "Progress 0 of 40", "Progress 40 of 40",
           "Installing collected packages: a"]:
    pl(ln)
check("pip progress accumulates over files", progress == [0, 50, 100, 100, 140], str(progress))
check("pip log: progress hidden, req path dropped", logged == ["Collecting a==1", "Installing collected packages: a"],
      str(logged))

req = TMP / "req"
req.mkdir()
(req / "requirements-base.txt").write_text("# x\nyt-dlp==2026.11.23 \\\n    --hash=sha256:" + "0" * 64 +
                                          "\ncolorama==0.4.6 ; sys_platform == \"win32\" \\\n    --hash=sha256:1\n",
                                          encoding="utf-8")
S.REQ_DIR, old_req = req, S.REQ_DIR
check("pins from a hashed file", S.pinned("requirements-base.txt") == {"yt-dlp": "2026.11.23", "colorama": "0.4.6"})
S.REQ_DIR = old_req

cfg = TMP / "pyvenv.cfg"
newhome = TMP / "新 位置" / "python"
newhome.mkdir(parents=True)
cfg.write_text("home = C:\\old place\\python\ninclude-system-site-packages = false\nversion = 3.11.18\n"
               "executable = C:\\old place\\python\\python.exe\ncommand = x -m venv y\n", encoding="utf-8")
S._fix_home(cfg, newhome, log=lambda s: None)
txt = cfg.read_text(encoding="utf-8")
check("venv moved: home rewritten (Chinese + space)", f"home = {newhome}" in txt and "executable" not in txt
      and "version = 3.11.18" in txt, txt)

t0 = time.time()
flag = {"c": False}
threading.Timer(1.0, lambda: flag.__setitem__("c", True)).start()
try:
    S.run_cmd(S.Ctx(log=lambda s: None, cancelled=lambda: flag["c"]),
              [sys.executable, "-c", "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',"
               "'import time; time.sleep(60)']); print('started', flush=True); time.sleep(60)"])
    check("cancel raises Cancelled", False)
except S.Cancelled:
    check("cancel ends the command tree within seconds", time.time() - t0 < 10, f"{time.time() - t0:.1f}s")

os.environ.pop("HF_HOME", None)
os.environ.pop("TORCH_HOME", None)
S.configure_environment()
check("dev mode: model caches untouched", "HF_HOME" not in os.environ)
os.environ["KARASTRUM_MODE"] = "installed"
ascii_base = Path(tempfile.mkdtemp(prefix="karastrum_ascii_"))
os.environ["KARASTRUM_ASCII_DIR"] = str(ascii_base)
old_torch = paths.models_dir() / "torch" / "hub" / "checkpoints"
old_torch.mkdir(parents=True)
(old_torch / "beat_this-final0.ckpt").write_bytes(b"x")
S.configure_environment()
th = Path(os.environ["TORCH_HOME"])
check("installed: HF_HOME in KARASTRUM_LOCAL", os.environ["HF_HOME"] == str(paths.models_dir() / "huggingface"))
check("installed + Chinese path: TORCH_HOME in an ASCII folder", str(th).isascii() and th.parent.parent ==
      ascii_base / "KaraStrum" and len(th.parent.name) == 12, str(th))
check("torch files fetched earlier moved there", (th / "hub" / "checkpoints" / "beat_this-final0.ckpt").is_file()
      and not (paths.models_dir() / "torch").exists())
check("models-location.txt for the uninstaller", (paths.local_dir() / S.LOCATION_FILE).read_text("utf-8") == str(th.parent))
os.environ.pop("TORCH_HOME")
os.environ["KARASTRUM_LOCAL"], saved_local = str(ascii_base / "plain local"), os.environ["KARASTRUM_LOCAL"]
check("ASCII local folder: TORCH_HOME stays in models", S.torch_home() == paths.models_dir() / "torch")
os.environ["KARASTRUM_LOCAL"] = saved_local
os.environ.pop("KARASTRUM_MODE")
shutil.rmtree(ascii_base, ignore_errors=True)
from karastrum import update as U  # noqa: E402 - the version compare moved there (tests/update_unit.py has the table)
check("version compare", U.newer("0.10.0", "0.9.1") and not U.newer("0.2.0", "0.2.0"))
try:
    S.folder("../../Windows")
    check("folder: fixed list only", False)
except ValueError:
    check("folder: fixed list only", True)

vc = S.vc_runtime()
check("VC++ runtime found on this PC (msvcp140.dll + version)", vc["ok"] and vc["version"], str(vc))
os.environ["KARASTRUM_FAKE_VCRT"] = "missing"
check("VC++ runtime missing -> not ok, Microsoft's link", not S.vc_runtime()["ok"] and S.vc_runtime()["url"]
      == "https://aka.ms/vs/17/release/vc_redist.x64.exe")
os.environ["KARASTRUM_FAKE_VCRT"] = "old"
check("VC++ runtime 14.16 -> old", S.vc_runtime()["ok"] and S.vc_runtime()["old"])
os.environ.pop("KARASTRUM_FAKE_VCRT")
hw("none")
steps = S._steps({"components": ["base", "analysis", "models"], "variant": "cpu", "asr": "medium", "english": False})
check("every install ends with the self-check", steps[-1]["id"] == "check", str([s["id"] for s in steps]))
check("estimate leaves the self-check out (nothing to download)", "check" not in [
    s["id"] for s in S.estimate({"components": ["base"], "variant": "cpu", "asr": "medium", "english": False})["steps"]])
logged = []
try:
    res = S.run_check(S.Ctx(log=logged.append), scope="base", models=False)
    check("self-check (base scope, this interpreter) passes", res["ok"], str(logged[-5:]))
except S.SetupError as e:
    check("self-check (base scope, this interpreter) passes", False, f"{e} {logged[-8:]}")
cs = S.check_status()
check("self-check kept in selfcheck.json: items, not stale, base scope only", cs and cs["ok"] and not cs["stale"]
      and not cs["full"] and {c["id"] for c in cs["checks"]} >= {"import:yt_dlp", "import:imageio_ffmpeg", "import:pptx",
                                                              "native:ffmpeg"}, str(cs)[:300])
check("self-check: vendor files (Signalsmith Stretch, OpenSheetMusicDisplay) match their VERSION.txt sha256",
      {c["id"]: c["ok"] for c in cs["checks"]}.get("files:vendor:opensheetmusicdisplay") is True
      and {c["id"]: c["ok"] for c in cs["checks"]}.get("files:vendor:signalsmith-stretch") is True, str(cs)[:300])
SC = load("selfcheck_t", ROOT / "tools" / "selfcheck.py")
check("self-check imports swift_f0 + the melody / score modules (analysis scope)",
      {"swift_f0", "karastrum.melody", "karastrum.score", "karastrum.exporters.score"}
      <= {m for m, _, scope in SC.IMPORTS if scope == "analysis"})
check("self-check: torchfcpe optional (skipped when not installed, never a failure)",
      [m for m, _, _ in SC.OPTIONAL_IMPORTS] == ["torchfcpe"] and "torchfcpe" not in [m for m, _, _ in SC.IMPORTS])
sk = SC.Checks(machine=False)
sk.skip("import:x", "import", "x", "沒有安裝（選用，略過）")
check("a skipped item passes", sk.items[0]["ok"] and sk.items[0]["skip"])
try:
    SC.vendor_files("no-such-library")
    check("vendor check: a missing folder fails", False)
except FileNotFoundError:
    check("vendor check: a missing folder fails", True)
check("one log line per item", sum(1 for ln in logged if ln.startswith(("✓ ", "✗ "))) == len(cs["checks"]))
check("self-check stale when the packages change", S.check_status({"numpy": "0.0.1"})["stale"]
      and not S.check_status({**S.installed_dists(), "yt-dlp": "2099.1.1"})["stale"])
old_sc = S.SELF_CHECK
S.SELF_CHECK = TMP / "fake_selfcheck.py"
S.SELF_CHECK.write_text('import json\nprint("@check " + json.dumps({"id": "import:torch", "group": "import", "label": '
                        '"import torch", "ok": False, "error": "OSError: [WinError 126] fbgemm.dll", "trace": "Traceback '
                        'XYZ"}))\nraise SystemExit(1)\n', encoding="utf-8")
try:
    S.run_check(S.Ctx(log=lambda s: None), scope="analysis", models=False)
    check("failed self-check raises SetupError naming the item", False)
except S.SetupError as e:
    check("failed self-check raises SetupError naming the item", "import torch" in str(e) and "WinError 126" in str(e), str(e))
S.SELF_CHECK = old_sc
cs = S.check_status()
check("failed item in the status, traceback only in setup.log", cs["failed"] == 1 and "trace" not in cs["checks"][0]
      and "Traceback XYZ" in (paths.logs_dir() / "setup.log").read_text("utf-8"))

# ------------------------------------------------------------------ fetch_models.py
FM = load("fetch_models_t", ROOT / "tools" / "fetch_models.py")
ids = lambda ms: [m["id"] for m in ms]  # noqa: E731
check("select medium (htdemucs_6s is optional: not by default)",
      ids(FM.select("medium")) == ["whisper-medium", "align-zh", "htdemucs", "beat_this"], str(ids(FM.select("medium"))))
check("select medium + strum: htdemucs_6s added", ids(FM.select("medium", strum=True)) == [
    "whisper-medium", "align-zh", "htdemucs", "beat_this", "htdemucs_6s"] and FM.BY_ID["htdemucs_6s"]["group"] == "strum")
check("no torch hub code download (faster-whisper brings its own VAD)", all(m["kind"] in ("hf", "url") for m in FM.MODELS))
check("select large-v3 + english", "whisper-large-v3" in ids(FM.select("large-v3", True))
      and "align-en" in ids(FM.select("large-v3", True)) and "whisper-medium" not in ids(FM.select("large-v3", True)))
check("align-zh: only pytorch_model.bin + json", set(FM.BY_ID["align-zh"]["files"]) ==
      {"config.json", "preprocessor_config.json", "special_tokens_map.json", "vocab.json", "pytorch_model.bin"})
cache = TMP / "模型 cache"
os.environ["HF_HOME"] = str(cache / "hf")
os.environ["TORCH_HOME"] = str(cache / "torch")
os.environ.pop("HF_HUB_CACHE", None)
m = FM.BY_ID["htdemucs"]
check("hf model absent", not FM.present(m))
snap = FM.hf_repo_dir(m["repo"]) / "snapshots" / "abc"
snap.mkdir(parents=True)
(FM.hf_repo_dir(m["repo"]) / "refs").mkdir()
(FM.hf_repo_dir(m["repo"]) / "refs" / "main").write_text("abc", encoding="utf-8")
(snap / "htdemucs.yaml").write_text("x", encoding="utf-8")
check("hf model partial", not FM.present(m))
(snap / "955717e8.safetensors").write_bytes(b"x")
check("hf model present (refs/main + every file)", FM.present(m))
check("torch hub checkpoint absent", not FM.present(FM.BY_ID["beat_this"]))
# demucs 4.1 falls back to Meta's server (torch.hub -> TORCH_HOME/hub/checkpoints/<sig>-<hash>.th)
# when Hugging Face fails: that copy loads offline too, so it counts as downloaded
m6 = FM.BY_ID["htdemucs_6s"]
ck = FM.torch_hub() / "checkpoints"
check("demucs Meta copy: htdemucs_6s absent (no HF snapshot, no .th)", not FM.present(m6))
ck.mkdir(parents=True, exist_ok=True)
(ck / m6["meta_file"]).write_bytes(b"")
check("demucs Meta copy: an empty .th is not a download", not FM.present(m6))
(ck / m6["meta_file"]).write_bytes(b"x")
check("demucs Meta copy: TORCH_HOME/hub/checkpoints/5c90dfd2-34c22ccb.th alone -> present",
      FM.present(m6) and m6["meta_file"] == "5c90dfd2-34c22ccb.th" and FM.done_bytes(m6) == m6["size"])
(ck / m6["meta_file"]).unlink()
check("demucs Meta copy: gone again -> absent", not FM.present(m6))
_spec = importlib.util.find_spec("demucs")
if _spec and _spec.origin:  # the names demucs' own legacy repo would download (without importing torch)
    _files = (Path(_spec.origin).parent / "remote" / "files.txt").read_text(encoding="utf-8").split()
    check("demucs Meta copy: meta_file == demucs/remote/files.txt (htdemucs, htdemucs_6s)",
          all(FM.BY_ID[i]["meta_file"] in _files and any(FM.BY_ID[i]["meta_file"].startswith(f.split(".")[0] + "-")
                                                          for f in FM.BY_ID[i]["files"] if f.endswith(".safetensors"))
              for i in ("htdemucs", "htdemucs_6s")),
          [FM.BY_ID[i]["meta_file"] for i in ("htdemucs", "htdemucs_6s")])
else:
    print("  (demucs not installed: meta_file names not compared with demucs/remote/files.txt)")


def fake_present(mid: str):
    """Put a stand-in of a model into the caches (every file, as present() checks)."""
    m = FM.BY_ID[mid]
    if m["kind"] == "url":
        (FM.torch_hub() / "checkpoints").mkdir(parents=True, exist_ok=True)
        (FM.torch_hub() / "checkpoints" / m["file"]).write_bytes(b"x")
        return
    d = FM.hf_repo_dir(m["repo"])
    (d / "refs").mkdir(parents=True, exist_ok=True)
    (d / "refs" / "main").write_text("abc", encoding="utf-8")
    (d / "snapshots" / "abc").mkdir(parents=True, exist_ok=True)
    for name in m["files"]:
        (d / "snapshots" / "abc" / name).write_bytes(b"x")


# models_ok / the install plan with the optional htdemucs_6s (setup_api reads the same registry and caches)
for mid in ("whisper-medium", "align-zh", "htdemucs", "beat_this"):
    fake_present(mid)
hw("none")
st = S.status()
m6 = next(m for m in st["models"] if m["id"] == "htdemucs_6s")
check("status: every needed model there, htdemucs_6s missing -> models_ok (optional, not needed)",
      st["models_ok"] and not m6["present"] and not m6["needed"] and m6["group"] == "strum", str(m6))
check("strum_model_missing(): the htdemucs_6s entry while not downloaded", (S.strum_model_missing() or {}).get("id")
      == "htdemucs_6s")
plan_ = {"components": ["models"], "variant": "cpu", "asr": "medium", "english": False, "strum": False}
check("install plan without strum: no model step left", "models" not in [s["id"] for s in S._steps(plan_)])
ms = [s for s in S._steps(dict(plan_, strum=True)) if s["id"] == "models"]
check("install plan with strum: htdemucs_6s downloaded (1 model, its size)", ms and ms[0]["label"] == "模型（1 個）"
      and ms[0]["bytes"] == FM.BY_ID["htdemucs_6s"]["size"], str(ms))
fake_present("htdemucs_6s")
st = S.status()
check("htdemucs_6s downloaded later (first strum analysis): listed as present, models_ok still true",
      st["models_ok"] and next(m for m in st["models"] if m["id"] == "htdemucs_6s")["present"]
      and S.strum_model_missing() is None)

# Hugging Face offline mode (analyze.py / prepare_lyrics.py --offline auto): the models one run loads, per language
check("needed(): A1 htdemucs, beat_this, Whisper, the language's alignment model (+ htdemucs_6s with strum)",
      ids(FM.needed("medium", "zh")) == ["htdemucs", "beat_this", "whisper-medium", "align-zh"]
      and ids(FM.needed("medium", "zh", strum=True))[-1] == "htdemucs_6s"
      and ids(FM.needed("large-v3", "en")) == ["htdemucs", "beat_this", "whisper-large-v3", "align-en"],
      str(ids(FM.needed("medium", "zh", strum=True))))
check("needed(): prepare_lyrics = htdemucs + Whisper only", ids(FM.needed("medium", beats=False)) == ["htdemucs", "whisper-medium"])
check("missing(): everything of a zh / medium / strum run there -> []",
      FM.missing(FM.needed("medium", "zh", strum=True)) == [])
check("missing(): another Whisper size / English alignment not downloaded",
      FM.missing(FM.needed("large-v3", "zh")) == ["whisper-large-v3"] and FM.missing(FM.needed("medium", "en")) == ["align-en"])
check("missing(): a model the registry does not know counts as missing (never offline)",
      FM.missing(FM.needed("small", "zh")) == ["whisper-small"] and FM.missing(FM.needed("medium", "zh", demucs="mdx_extra")) == ["mdx_extra"])
fake_present("align-en")
check("English alignment (torch hub) there -> nothing missing", FM.missing(FM.needed("medium", "en")) == [])
ja = FM.align_entry("ja")
check("align_entry: a language outside the registry -> its Hugging Face repo (languages.py)",
      ja["kind"] == "hf" and ja["repo"] == "jonatasgrosman/wav2vec2-large-xlsr-53-japanese"
      and FM.align_entry("zh") is FM.BY_ID["align-zh"] and FM.align_entry("vi") is None, str(ja))
jd = FM.hf_repo_dir(ja["repo"])
(jd / "refs").mkdir(parents=True)
(jd / "refs" / "main").write_text("abc", encoding="utf-8")
(jd / "snapshots" / "abc").mkdir(parents=True)
for name in ("config.json", "preprocessor_config.json", "vocab.json"):
    (jd / "snapshots" / "abc" / name).write_bytes(b"x")
check("ja alignment: json files but no weights yet -> missing", FM.missing(FM.needed("medium", "ja")) == ["align-ja"])
(jd / "snapshots" / "abc" / "model.safetensors").write_bytes(b"x")
check("ja alignment: + a weight file (either) -> there", FM.missing(FM.needed("medium", "ja")) == [])
shutil.rmtree(jd)
saved_off = os.environ.pop("HF_HUB_OFFLINE", None)
said = []
check("hub_offline auto, every model there: HF_HUB_OFFLINE=1",
      S.hub_offline("auto", said.append, asr="medium", lang="zh", strum=True) and os.environ.get("HF_HUB_OFFLINE") == "1"
      and "offline mode" in said[-1], str(said))
os.environ.pop("HF_HUB_OFFLINE")
check("hub_offline auto, one missing (large-v3): not set, the missing model named",
      not S.hub_offline("auto", said.append, asr="large-v3", lang="zh") and "HF_HUB_OFFLINE" not in os.environ
      and "whisper-large-v3" in said[-1], said[-1])
check("hub_offline auto, other language's model missing (ja): not set",
      not S.hub_offline("auto", said.append, asr="medium", lang="ja") and "HF_HUB_OFFLINE" not in os.environ)
check("hub_offline off: never set", not S.hub_offline("off", said.append, asr="medium", lang="zh")
      and "HF_HUB_OFFLINE" not in os.environ)
os.environ["HF_HUB_OFFLINE"] = "0"
check("hub_offline auto: an HF_HUB_OFFLINE already set is kept", not S.hub_offline("auto", said.append, asr="medium",
                                                                                lang="zh") and os.environ["HF_HUB_OFFLINE"] == "0")
check("hub_offline on: set even with a model missing", S.hub_offline("on", said.append, asr="large-v3", lang="zh")
      and os.environ["HF_HUB_OFFLINE"] == "1")
os.environ.pop("HF_HUB_OFFLINE")
if saved_off is not None:
    os.environ["HF_HUB_OFFLINE"] = saved_off
shutil.rmtree(FM.hf_repo_dir(FM.BY_ID["htdemucs_6s"]["repo"]))  # back to "not downloaded" for the server tests below

payload = os.urandom(3 * 1024 * 1024 + 123)
sha = hashlib.sha256(payload).hexdigest()
state = {"cut": True, "ignore_range": False}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        start = 0
        rng = self.headers.get("Range")
        if rng and not state["ignore_range"]:
            start = int(rng.split("=")[1].split("-")[0])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(len(payload) - start))
        self.end_headers()
        body = payload[start:]
        if state["cut"]:  # the network drops after 1 MB
            state["cut"] = False
            self.wfile.write(body[:1024 * 1024])
            self.wfile.flush()
            self.connection.shutdown(2)
            return
        self.wfile.write(body)


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_address[1]}/final0.ckpt"
fake = {"id": "t", "label": "t", "kind": "url", "url": url, "file": "t.ckpt", "sha256": sha, "size": len(payload),
        "group": "core", "license": "MIT"}
f = FM.Fetcher(retries=4)
f.log = lambda s: None
orig_sleep = FM.time.sleep
FM.time.sleep = lambda s: None
f.fetch(fake)
dest = FM.torch_hub() / "checkpoints" / "t.ckpt"
check("download resumed after a broken connection", dest.is_file() and dest.read_bytes() == payload)
check("no .part left", not dest.with_name("t.ckpt.part").exists())
dest.unlink()
state.update(cut=True, ignore_range=True)
f.fetch(fake)
check("server ignoring Range: starts over, still correct", dest.read_bytes() == payload)
dest.unlink()
state.update(cut=False, ignore_range=False)
try:
    f.fetch(dict(fake, sha256="0" * 64))
    check("wrong SHA-256 refused", False)
except FM.IntegrityError:
    check("wrong SHA-256 refused, part file deleted", not dest.exists() and not dest.with_name("t.ckpt.part").exists())
FM.time.sleep = orig_sleep
srv.shutdown()
check("done_bytes of a partial download", FM.done_bytes(dict(fake, file="none.ckpt")) == 0)
import urllib.error  # noqa: E402

check("retried: network errors", FM._network_error(urllib.error.URLError("x")) and FM._network_error(TimeoutError())
      and FM._network_error(ConnectionResetError()))
check("not retried: a model that cannot be loaded", not FM._network_error(RuntimeError("open file failed")))

# ------------------------------------------------------------------ server.py
import server  # noqa: E402

check("whitelist: setup.html, about.html", server.static_file("/setup.html") == ROOT / "setup.html"
      and server.static_file("/about.html") == ROOT / "about.html")
check("whitelist: no launcher / packaging", server.static_file("/launcher.pyw") is None
      and server.static_file("/packaging/build.ps1") is None and server.static_file("/tools/fetch_models.py") is None)
lib = TMP / "lib"
(lib / "abc").mkdir(parents=True)
(lib / "abc" / "abc.mp3").write_bytes(b"x")
server.LIBRARY = lib
seen = []
server.run_proc = lambda job, cmd, on_line: seen.append(cmd) or 0


def analyze_cmd():
    seen.clear()
    job = {"id": "x", "progress": 0.0, "log": __import__("collections").deque()}
    try:
        server.analyze_job("abc", "t")(job)
    except server.JobError:
        pass
    return seen[0]


def lyrics_cmd():
    seen.clear()
    job = {"id": "l", "progress": 0.0, "log": __import__("collections").deque()}
    try:
        server.lyrics_prep_job("abc", "歌詞")(job)
    except server.JobError:
        pass  # the stand-in run_proc writes no result
    return seen[0]


check("dev: analyze has no --asr-model", not any(a.startswith("--asr-model") for a in analyze_cmd()))
check("dev: prepare_lyrics has no --asr-model", not any(a.startswith("--asr-model") for a in lyrics_cmd()))
os.environ["KARASTRUM_MODE"] = "installed"
paths.settings_path().parent.mkdir(parents=True, exist_ok=True)
paths.settings_path().write_text('{"asr_model": "medium"}', encoding="utf-8")
check("installed: --asr-model=medium from settings.json", "--asr-model=medium" in analyze_cmd())
check("installed: prepare_lyrics gets the same --asr-model=medium", "--asr-model=medium" in lyrics_cmd())
paths.settings_path().write_text('{"asr_model": "--evil"}', encoding="utf-8")
check("installed: unknown asr setting ignored", not any(a.startswith("--asr-model") for a in analyze_cmd())
      and not any(a.startswith("--asr-model") for a in lyrics_cmd()))
os.environ.pop("KARASTRUM_MODE")
job = {"id": "y", "progress": 0.0, "log": __import__("collections").deque()}
server.run_proc = lambda job, cmd, on_line: [on_line(s) for s in (
    "beat backend madmom unavailable: ModuleNotFoundError: No module named 'madmom'",
    "chord backend madmom unavailable: RuntimeError: broken")] and 0
try:
    server.analyze_job("abc", "t")(job)
except server.JobError:
    pass
logtxt = " | ".join(job["log"])
check("job log: a missing optional backend is not shown as an error, a real error is",
      "選用的 madmom 沒有安裝" in logtxt and "ModuleNotFoundError" not in logtxt and "RuntimeError: broken" in logtxt, logtxt)


def strum_job(lines, strum=True):
    """analyze_job with a stand-in analyze.py printing `lines`: (job log, server log)."""
    jb = {"id": "s", "progress": 0.0, "log": __import__("collections").deque()}
    srv_log = []
    server.run_proc = lambda job, cmd, on_line: [on_line(s) for s in lines] and 0
    saved, server.server_log = server.server_log, srv_log.append
    try:
        server.analyze_job("abc", "t", strum=strum)(jb)
    except server.JobError:
        pass  # the stand-in writes no timeline.json
    finally:
        server.server_log = saved
    return list(jb["log"]), srv_log


HF_RETRY = ("'(MaxRetryError('HTTPSConnectionPool(host=\\'huggingface.co\\', port=443): Max retries exceeded with url: "
            "/adefossez/HTDemucs-6s/resolve/main/htdemucs_6s.yaml (Caused by ProxyError(...)))'), '(Request ID: x)')' thrown "
            "while requesting HEAD https://huggingface.co/adefossez/HTDemucs-6s/resolve/main/htdemucs_6s.yaml")
OFFLINE = ["[A3] chords", HF_RETRY, "Retrying in 1s [Retry 1/5].", HF_RETRY, "Retrying in 2s [Retry 2/5].",
           'Downloading: "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/5c90dfd2-34c22ccb.th" to C:\\x\\5c90dfd2.th',
           "htdemucs_6s separation failed: URLError: <urlopen error [Errno 11001] getaddrinfo failed>",
           "chord source: no_vocals (error)", "[A5] strum analysis (htdemucs_6s guitar stem)",
           "strum analysis failed: URLError: <urlopen error [Errno 11001] getaddrinfo failed>",
           "sections: 0/3 with a detected pattern, the rest use D-DU-UDU", "done: x"]
jl, sl = strum_job(OFFLINE)
size_mb = f"{FM.BY_ID['htdemucs_6s']['size'] / 2**20:.0f}"
check("strum on, htdemucs_6s not downloaded: the job log says it is downloaded first (its size)",
      sum(f"第一次需要下載吉他分軌模型（約 {size_mb} MB）" in x for x in jl) == 1, " | ".join(jl))
check("offline: one plain sentence instead of the urllib errors (they go to the server log), the rest goes on",
      sum("沒辦法下載吉他分軌模型" in x for x in jl) == 1 and not any("URLError" in x for x in jl)
      and sum("URLError" in x for x in sl) == 2 and any(x.startswith("done:") for x in jl), " | ".join(jl))
check("offline: huggingface_hub's retry warnings and torch.hub's fallback line only in the server log",
      not any("MaxRetryError" in x or x.startswith(("Retrying in", "Downloading:")) for x in jl)
      and sum("MaxRetryError" in x for x in sl) == 2 and any("dl.fbaipublicfiles.com" in x for x in sl), " | ".join(jl))
jl, _ = strum_job(["[A3] chords", "done: x"], strum=False)
check("strum off: nothing said about the guitar-stem model", not any("吉他分軌模型" in x for x in jl), " | ".join(jl))
fake_present("htdemucs_6s")
jl, _ = strum_job(["strum analysis failed: RuntimeError: broken", "done: x"])
check("htdemucs_6s already there: no download line, a strum error is shown as it is",
      not any("吉他分軌模型" in x for x in jl) and any("RuntimeError: broken" in x for x in jl), " | ".join(jl))
check("lang: missing / \"auto\" / \"\" = automatic, a code is kept",
      [server.body_lang(b) for b in ({}, {"lang": "auto"}, {"lang": ""}, {"lang": "zh"})] == ["auto", "auto", "auto", "zh"])
try:
    server.body_lang({"lang": "xx"})
    check("lang: unknown code refused", False)
except ValueError:
    check("lang: unknown code refused", True)



def child_says(cmd):
    """Run the command server.py built (up to the point where analyze.py / prepare_lyrics.py fail on the
    stand-in mp3): its output."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.pop("HF_HUB_OFFLINE", None)
    r = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, timeout=300)
    return (r.stdout + r.stderr).decode("utf-8", "replace")


# the command server.py builds: analyze.py / prepare_lyrics.py decide on the offline mode themselves (--offline
# auto, after the lyrics' language is known), so the server passes nothing
(lib / "abc" / "abc.lyrics.txt").write_text("[Verse]\n奇異恩典何等甘甜\n我罪已得赦免\n", encoding="utf-8")
server.run_proc = lambda job, cmd, on_line: seen.append(cmd) or 0
check("server: no --offline in the commands (the children's auto applies)",
      not any(a.startswith("--offline") for a in analyze_cmd() + lyrics_cmd()))
out = child_says(analyze_cmd())
check("server's analyze command, dev (large-v3 not downloaded): online as before, the missing model named",
      "whisper-large-v3 not downloaded yet" in out and "offline mode" not in out, out[-600:])
os.environ["KARASTRUM_MODE"] = "installed"
paths.settings_path().write_text('{"asr_model": "medium"}', encoding="utf-8")
out = child_says(analyze_cmd())
check("server's analyze command, installed (medium; zh lyrics; every model there): HF offline mode",
      "every model this run needs is downloaded: offline mode" in out, out[-600:])
out = child_says(lyrics_cmd())
check("server's 整理歌詞 command (htdemucs + medium there): HF offline mode",
      "every model this run needs is downloaded: offline mode" in out, out[-600:])
os.environ.pop("KARASTRUM_MODE")

# ------------------------------------------------------------------ launcher.pyw --stop
env = dict(os.environ, KARASTRUM_LOCAL=str(TMP / "launcher local"))
r = subprocess.run([sys.executable, str(ROOT / "launcher.pyw"), "--stop"], env=env, capture_output=True, timeout=60)
check("launcher --stop without a run file: exit 0", r.returncode == 0, r.stderr.decode("utf-8", "replace")[-300:])
victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
run = TMP / "launcher local" / "run"
run.mkdir(parents=True, exist_ok=True)
(run / "launcher.json").write_text(json.dumps({"port": 1, "token": "x", "server_pid": victim.pid,
                                               "launcher_pid": victim.pid}), encoding="utf-8")
r = subprocess.run([sys.executable, str(ROOT / "launcher.pyw"), "--stop"], env=env, capture_output=True, timeout=90)
check("launcher --stop never ends a process that is not KaraStrum's", victim.poll() is None and r.returncode == 0)
check("launcher --stop removes the run file", not (run / "launcher.json").exists())
victim.kill()

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{'ALL PASS' if not fails else f'{len(fails)} FAIL: ' + '; '.join(fails)}")
sys.exit(1 if fails else 0)
