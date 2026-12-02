#!/usr/bin/env python
"""requirements.lock.txt -> the hash-checked requirement files of the installer's first-run setup.

    python packaging/make_requirements.py [--lock requirements.lock.txt] [--out DIR] [--offline-ok]

Writes into DIR (default: packaging/_build/req):

    requirements-base.txt          yt-dlp, imageio-ffmpeg, python-pptx ... and their dependencies
    requirements-torch-cpu.txt     torch / torchaudio / torchvision  +cpu   (download.pytorch.org/whl/cpu)
    requirements-torch-cu126.txt   torch / torchaudio / torchvision  +cu126 (download.pytorch.org/whl/cu126)
    requirements-analysis.txt      everything else in the lock file (analysis: whisperx, demucs ...)
    components.json                download sizes per component (shown on setup.html)

Every line carries the SHA-256 of each file pip may pick on Windows x64 / CPython 3.11
(PyPI JSON API, PyTorch index #sha256 fragments), so `pip install --require-hashes` refuses any
file that differs from what we tested. The lock file stays the single source of truth: new
packages (e.g. python-pptx from the export tracks) are picked up on the next build.

It also checks that the lock file is complete: the dependency closure of the packages it pins
(PyPI metadata, markers evaluated for Windows / CPython 3.11) must not need anything unpinned.
Standard library + pip's vendored `packaging`; run it with the staged Python (build.ps1 does).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

try:
    from packaging.markers import Marker
    from packaging.requirements import Requirement
except ImportError:  # the staged CPython has no `packaging`, but pip vendors it
    from pip._vendor.packaging.markers import Marker
    from pip._vendor.packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
PY = "311"
TORCH = ("torch", "torchaudio", "torchvision")
TORCH_INDEX = {"cpu": "https://download.pytorch.org/whl/cpu", "cu126": "https://download.pytorch.org/whl/cu126"}
# the base component: what the server needs without the analysis (YouTube download, mp3 / video
# conversion, PowerPoint export); their dependencies are added from PyPI metadata
BASE_ROOTS = ("yt-dlp", "imageio-ffmpeg", "python-pptx")
MARKER_ENV = {"sys_platform": "win32", "platform_system": "Windows", "os_name": "nt",
              "platform_machine": "AMD64", "python_version": "3.11", "python_full_version": "3.11.18",
              "implementation_name": "cpython", "platform_python_implementation": "CPython", "extra": ""}
UA = {"User-Agent": "autostrum-build/1 (make_requirements.py)"}


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def get(url: str, tries: int = 5) -> bytes:
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404 or i == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if i == tries - 1:
                raise
        time.sleep(2 * (i + 1))
    raise RuntimeError(url)


def parse_lock(path: Path) -> list[dict]:
    """[{"name","norm","version","marker","line"}] for every `name==version [; marker]` line."""
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        req, _, marker = (s.strip() for s in line.partition(";"))
        m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)\s*==\s*([^\s;]+)", req)
        if not m:
            raise SystemExit(f"lock line is not 'name==version': {raw!r}")
        out.append({"name": m.group(1), "norm": norm(m.group(1)), "version": m.group(2), "marker": marker or None})
    return out


def wheel_ok(filename: str) -> tuple[bool, int]:
    """Whether pip on Windows x64 / CPython 3.11 may install this wheel, and a preference rank."""
    parts = filename[:-4].split("-")
    if len(parts) < 5:
        return False, 0
    pys, abis, plats = parts[-3].split("."), parts[-2].split("."), parts[-1].split(".")
    best = 0
    for plat in plats:
        if plat not in ("win_amd64", "any"):
            continue
        for py in pys:
            for abi in abis:
                rank = 0
                if py == f"cp{PY}" and abi in (f"cp{PY}", "abi3", "none"):
                    rank = 3
                elif py.startswith("cp3") and abi == "abi3" and py[2:].isdigit() and int(py[3:] or 0) <= 11:
                    rank = 2
                elif abi == "none" and (py in ("py3", f"py{PY}", "py2.py3") or re.fullmatch(r"py3\d*", py)
                                        and int(py[3:] or 0) <= 11):
                    rank = 1
                best = max(best, rank + (1 if plat == "win_amd64" and rank else 0))
    return best > 0, best


def pypi_files(name: str, version: str) -> tuple[list[dict], list[str]]:
    """(files pip may use [{"filename","sha256","size","rank"}], requires_dist) of one release."""
    d = json.loads(get(f"https://pypi.org/pypi/{name}/{version}/json"))
    files = []
    for f in d.get("urls", []):
        fn = f["filename"]
        if fn.endswith(".whl"):
            ok, rank = wheel_ok(fn)
            if not ok:
                continue
        elif f.get("packagetype") == "sdist":
            rank = 0
        else:
            continue
        files.append({"filename": fn, "sha256": f["digests"]["sha256"], "size": f.get("size") or 0, "rank": rank})
    if not files:
        raise SystemExit(f"{name}=={version}: no file for Windows x64 / CPython 3.11 on PyPI")
    return files, d["info"].get("requires_dist") or []


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)


def torch_files(variant: str, name: str, version: str) -> dict:
    """The one Windows x64 cp311 wheel of name==version+variant on the PyTorch index (hash + size)."""
    p = _Links()
    p.feed(get(f"{TORCH_INDEX[variant]}/{name}/").decode("utf-8", "replace"))
    want = f"{name}-{version}+{variant}-cp{PY}-cp{PY}-win_amd64.whl"
    for href in p.links:
        url, _, frag = href.partition("#")
        if unquote(url.rsplit("/", 1)[-1]) == want and frag.startswith("sha256="):
            size = 0
            try:
                req = urllib.request.Request(url if url.startswith("http") else "https://download.pytorch.org" + url,
                                             method="HEAD", headers=UA)
                with urllib.request.urlopen(req, timeout=60) as r:
                    size = int(r.headers.get("Content-Length") or 0)
            except (urllib.error.URLError, TimeoutError, ValueError):
                pass
            return {"filename": want, "sha256": frag[7:], "size": size}
    raise SystemExit(f"{want} not found on {TORCH_INDEX[variant]}")


def req_line(name: str, version: str, marker: str | None, hashes: list[str]) -> str:
    head = f"{name}=={version}" + (f" ; {marker}" if marker else "")
    return " \\\n    ".join([head] + [f"--hash=sha256:{h}" for h in sorted(set(hashes))])


def applies(marker: str | None) -> bool:
    return marker is None or Marker(marker).evaluate(MARKER_ENV)


def deps_of(requires_dist: list[str]) -> list[str]:
    """Normalized names of the unconditional dependencies (no extras) on Windows / CPython 3.11."""
    out = []
    for r in requires_dist:
        try:
            req = Requirement(r)
        except Exception:  # noqa: BLE001 - malformed metadata: ignore the line
            continue
        if req.marker is not None and not req.marker.evaluate(MARKER_ENV):
            continue
        out.append(norm(req.name))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--lock", type=Path, default=ROOT / "requirements.lock.txt")
    ap.add_argument("--out", type=Path, default=ROOT / "packaging" / "_build" / "req")
    args = ap.parse_args(argv)
    lock = parse_lock(args.lock)
    by = {e["norm"]: e for e in lock}
    for t in TORCH:
        if t not in by:
            raise SystemExit(f"{t} is missing from {args.lock}")

    info, deps = {}, {}
    for i, e in enumerate(lock, 1):
        if e["norm"] in TORCH:
            continue
        if not applies(e["marker"]):
            continue
        print(f"[{i}/{len(lock)}] {e['name']}=={e['version']}", flush=True)
        files, rd = pypi_files(e["name"], e["version"])
        info[e["norm"]] = files
        deps[e["norm"]] = deps_of(rd)
    torch_deps = {}
    for t in TORCH:  # dependencies of the torch family: from the PyPI release with the same version
        torch_deps[t] = deps_of(pypi_files(t, by[t]["version"])[1])

    # completeness: everything a pinned package needs must be pinned too
    missing = sorted({f"{d} (needed by {n})" for n, ds in list(deps.items()) + list(torch_deps.items())
                      for d in ds if d not in by})
    if missing:
        print("ERROR: requirements.lock.txt is incomplete; add these packages:\n  " + "\n  ".join(missing))
        return 2

    def closure(roots) -> set[str]:
        seen, todo = set(), [norm(r) for r in roots if norm(r) in by]
        while todo:
            n = todo.pop()
            if n in seen:
                continue
            seen.add(n)
            todo += deps.get(n, []) + torch_deps.get(n, [])
        return seen

    base = closure(BASE_ROOTS)
    if base & set(TORCH):
        raise SystemExit("the base component must not need torch")

    def size_of(n):  # what pip downloads: the best-ranked file
        return max(info[n], key=lambda f: (f["rank"], f["size"]))["size"]

    args.out.mkdir(parents=True, exist_ok=True)
    src = args.lock.name
    hdr = ("# Generated by packaging/make_requirements.py from {src} - do not edit.\n"
           "# pip install --require-hashes -r <this file>   (Windows x64, CPython 3.11)\n").format(src=src)
    lines_base = [req_line(by[n]["name"], by[n]["version"], by[n]["marker"], [f["sha256"] for f in info[n]])
                  for n in sorted(base)]
    rest = [n for n in sorted(info) if n not in base]
    lines_rest = [req_line(by[n]["name"], by[n]["version"], by[n]["marker"], [f["sha256"] for f in info[n]])
                  for n in rest]
    (args.out / "requirements-base.txt").write_text(hdr + "\n".join(lines_base) + "\n", encoding="utf-8")
    (args.out / "requirements-analysis.txt").write_text(
        hdr + "# Install the matching requirements-torch-<variant>.txt first (pip --no-deps).\n"
        + "\n".join(lines_rest) + "\n", encoding="utf-8")
    comp = {"lock": src, "python": "3.11", "generated": time.strftime("%Y-%m-%d"),
            "base": {"packages": len(base), "download": sum(size_of(n) for n in base)},
            "analysis": {"packages": len(rest), "download": sum(size_of(n) for n in rest)},
            "torch": {}}
    for v in TORCH_INDEX:
        files = {t: torch_files(v, t, by[t]["version"]) for t in TORCH}
        txt = "".join(req_line(t, f"{by[t]['version']}+{v}", None, [f["sha256"]]) + "\n" for t, f in files.items())
        (args.out / f"requirements-torch-{v}.txt").write_text(
            hdr + f"# --index-url {TORCH_INDEX[v]} --no-deps (their dependencies are in requirements-analysis.txt)\n"
            + txt, encoding="utf-8")
        comp["torch"][v] = {"index": TORCH_INDEX[v], "download": sum(f["size"] for f in files.values()),
                            "version": by["torch"]["version"] + "+" + v}
    (args.out / "components.json").write_text(json.dumps(comp, indent=1) + "\n", encoding="utf-8")
    mb = lambda b: f"{b / 2**20:,.0f} MB"  # noqa: E731
    print(f"base {len(base)} packages ({mb(comp['base']['download'])}), analysis {len(rest)} "
          f"({mb(comp['analysis']['download'])}), torch cpu {mb(comp['torch']['cpu']['download'])}, "
          f"cu126 {mb(comp['torch']['cu126']['download'])} -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
