#!/usr/bin/env python
"""THIRD-PARTY-NOTICES.txt for the Windows installer: what we redistribute and its licenses.

    python packaging/make_notices.py STAGED_PYTHON_DIR OUT_FILE [--version X.Y.Z] [--vendor VENDOR_DIR]
                                     [--packages licenses.json --lock requirements.lock.txt]

The installer redistributes: KaraStrum (LICENSE.md, installed next to this file), the unmodified
third-party files its pages and exporters load (vendor/<name>/ with LICENSE.txt + VERSION.txt, e.g.
Signalsmith Stretch, MIT; OpenSheetMusicDisplay, BSD-3-Clause, with VexFlow and the other MIT parts
it bundles) and an unmodified CPython 3.11 build from python-build-standalone (STAGED_PYTHON_DIR).
Every vendor folder needs a LICENSE.txt; its other license files (e.g. a bundle's own
<file>.LICENSE.txt) follow it, and the files its VERSION.txt lists with a sha256 must match (else
SystemExit: a vendor file was changed without updating VERSION.txt).
This collects the vendor licenses, CPython's LICENSE.txt (its Windows layout already appends bzip2,
Tcl/Tk and Tix), the licenses of the other libraries compiled into it (OpenSSL, SQLite, zlib,
libffi, XZ, mpdecimal, Expat) and of the packages it bundles (pip and everything it vendors).

The Python packages of requirements.lock.txt (PyTorch, yt-dlp, whisperx, demucs ...), ffmpeg,
NVIDIA CUDA and the models are not in the installer: the first-run setup downloads them from their
original sources. The last section still lists every package of the lock file with its version
and license (--packages: licenses.json, written by make_requirements.py from PyPI metadata), so a
package added to the lock file appears on the next build without editing this file; --lock makes
the build fail when licenses.json and the lock file disagree. about.html lists the licenses of the
packages actually installed on the user's computer.
Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

RULE = "=" * 78

# Licenses of libraries compiled into the CPython build (python-build-standalone's install_only
# archive keeps only CPython's LICENSE.txt). Apache-2.0's full text is taken from the copy pip ships.
BUILT_IN = [
    ("OpenSSL 3 (libcrypto-3-x64.dll, libssl-3-x64.dll)",
     "Copyright (c) 1998-2025 The OpenSSL Project Authors\n"
     "Copyright (c) 1995-1998 Eric A. Young, Tim J. Hudson\nAll rights reserved.\n\n"
     "Licensed under the Apache License, Version 2.0 (the full text follows at the end of this section).\n"
     "Source: https://www.openssl.org/source/", "apache"),
    ("SQLite (sqlite3.dll)",
     "The author disclaims copyright to this source code. In place of a legal notice, here is a blessing:\n"
     "    May you do good and not evil.\n    May you find forgiveness for yourself and forgive others.\n"
     "    May you share freely, never taking more than you give.\n"
     "SQLite is in the public domain: https://www.sqlite.org/copyright.html", None),
    ("zlib (zlib1.dll)",
     "Copyright (C) 1995-2024 Jean-loup Gailly and Mark Adler\n\n"
     "This software is provided 'as-is', without any express or implied warranty. In no event will the\n"
     "authors be held liable for any damages arising from the use of this software.\n\n"
     "Permission is granted to anyone to use this software for any purpose, including commercial\n"
     "applications, and to alter it and redistribute it freely, subject to the following restrictions:\n\n"
     "1. The origin of this software must not be misrepresented; you must not claim that you wrote the\n"
     "   original software. If you use this software in a product, an acknowledgment in the product\n"
     "   documentation would be appreciated but is not required.\n"
     "2. Altered source versions must be plainly marked as such, and must not be misrepresented as being\n"
     "   the original software.\n"
     "3. This notice may not be removed or altered from any source distribution.", None),
    ("libffi (libffi-8.dll)",
     "Copyright (c) 1996-2024 Anthony Green, Red Hat, Inc and others.\n\n" + "MIT", None),
    ("XZ Utils / liblzma (in _lzma.pyd)",
     "Copyright (C) The XZ Utils authors and contributors\n\n" + "0BSD", None),
    ("mpdecimal / libmpdec (in _decimal.pyd)",
     "Copyright (c) 2008-2024 Stefan Krah. All rights reserved.\n\n" + "BSD2", None),
    ("Expat (in pyexpat.pyd)",
     "Copyright (c) 1998-2000 Thai Open Source Software Center Ltd and Clark Cooper\n"
     "Copyright (c) 2001-2025 Expat maintainers\n\n" + "MIT", None),
]

MIT = """Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge, publish, distribute,
sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or
substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT
NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES
OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE."""

ZERO_BSD = """Permission to use, copy, modify, and/or distribute this software for any purpose with or without
fee is hereby granted.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH REGARD TO THIS
SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE
AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT,
NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF
THIS SOFTWARE."""

BSD2 = """Redistribution and use in source and binary forms, with or without modification, are permitted
provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions
   and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice, this list of
   conditions and the following disclaimer in the documentation and/or other materials provided
   with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR
IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND
FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR
CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE
USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE."""

BODIES = {"MIT": MIT, "0BSD": ZERO_BSD, "BSD2": BSD2}


def section(title: str, body: str) -> str:
    return f"\n{RULE}\n{title}\n{RULE}\n\n{body.rstrip()}\n"


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def vendor_licenses(d: Path) -> list[Path]:
    """LICENSE.txt of a vendor folder first, then its other license files (e.g. foo.min.js.LICENSE.txt)."""
    if not (d / "LICENSE.txt").is_file():
        raise SystemExit(f"{d} has no LICENSE.txt")
    more = sorted(p for p in d.iterdir() if p.is_file() and p.name != "LICENSE.txt"
                  and re.search(r"(LICENSE|LICENCE|COPYING|NOTICE)[^\\/]*\.(txt|md)$", p.name, re.I))
    return [d / "LICENSE.txt"] + more


def check_vendor(d: Path) -> int:
    """The "<sha256>  <file>" lines of a vendor folder's VERSION.txt must match its files. Returns how many."""
    ver = d / "VERSION.txt"
    if not ver.is_file():
        return 0
    want = re.findall(r"^([0-9a-f]{64})\s+(\S+)\s*$", read(ver), re.M)
    bad = [fn for sha, fn in want
           if not (d / fn).is_file() or hashlib.sha256((d / fn).read_bytes()).hexdigest() != sha]
    if bad:
        raise SystemExit(f"vendor/{d.name}: files differ from the sha256 in its VERSION.txt: {', '.join(bad)}")
    return len(want)


def lock_versions(lock: Path) -> dict[str, str]:
    """{normalized name: version} of every `name==version [; marker]` line of a lock file."""
    out = {}
    for raw in read(lock).splitlines():
        line = raw.split("#", 1)[0].split(";", 1)[0].strip()
        if not line:
            continue
        m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)\s*==\s*(\S+)", line)
        if not m:
            raise SystemExit(f"{lock.name}: not 'name==version': {raw!r}")
        out[norm(m.group(1))] = m.group(2)
    return out


COMPONENTS = [("base", "base component (YouTube download, audio / video conversion, PowerPoint export)"),
              ("torch", "PyTorch (from download.pytorch.org: the +cpu or the +cu126 build, as chosen)"),
              ("analysis", "analysis component")]


def packages_section(data: dict, lock: dict[str, str] | None = None) -> str:
    """The list of the lock file's packages (licenses.json of make_requirements.py). With `lock`, every
    package of the lock file must be in it at the same version, and nothing else (else SystemExit)."""
    pkgs = [p for p in data.get("packages") or [] if isinstance(p, dict)]
    gone = [p for p in data.get("not_installed") or [] if isinstance(p, dict)]
    if lock is not None:
        have = {norm(p["name"]): p["version"] for p in pkgs + gone}
        bad = sorted(f"{n}=={v}" for n, v in lock.items() if have.get(n) != v)
        bad += sorted(f"{n} (not in the lock file)" for n in have if n not in lock)
        if bad:
            raise SystemExit("licenses.json does not match the lock file (run make_requirements.py again): "
                             + ", ".join(bad[:20]))
    width = max([len(p["name"]) for p in pkgs] + [20]) + 2
    body = [f"""KaraStrum's setup page installs exactly these versions ({data.get('lock') or 'requirements.lock.txt'},
{len(pkgs)} packages, every file checked against its SHA-256) from PyPI, and PyTorch from
download.pytorch.org, into %LOCALAPPDATA%\\KaraStrum\\env on your computer. They are NOT part of this
installer; each keeps its own license, and each package's own license files are installed with it
(env\\Lib\\site-packages\\<package>-<version>.dist-info\\). Some packages bundle native programs or
libraries under their own licenses (e.g. imageio-ffmpeg's ffmpeg executable: GPLv3); their license
files come with the package. The license column is each package's metadata on PyPI
(https://pypi.org/project/<package>/<version>/); "(see PyPI)" = not stated there.
Exception: the "update yt-dlp" button installs yt-dlp's newest release (Unlicense)."""]
    for comp, title in COMPONENTS:
        rows = sorted((p for p in pkgs if p.get("component") == comp), key=lambda p: norm(p["name"]))
        if rows:
            body.append(f"\n{title} - {len(rows)}:")
            body += [f"  {p['name']:<{width}}{p['version']:<16}{p.get('license') or '(see PyPI)'}" for p in rows]
    others = sorted((p for p in pkgs if p.get("component") not in dict(COMPONENTS)), key=lambda p: norm(p["name"]))
    if others:
        body.append(f"\nother - {len(others)}:")
        body += [f"  {p['name']:<{width}}{p['version']:<16}{p.get('license') or '(see PyPI)'}" for p in others]
    if gone:
        body.append("\nin the lock file but not installed on Windows x64 / Python 3.11:")
        body += [f"  {p['name']:<{width}}{p['version']:<16}({p.get('marker') or ''})" for p in gone]
    return section("Python packages downloaded by the first-run setup (not in this installer)", "\n".join(body))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("python_dir", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--version", default="")
    ap.add_argument("--python-build", default="", help="e.g. cpython-3.11.18+20261110 (shown in the header)")
    ap.add_argument("--vendor", type=Path, help="the staged vendor/ folder (one sub-folder per library)")
    ap.add_argument("--packages", type=Path, help="licenses.json of make_requirements.py (the lock file's packages)")
    ap.add_argument("--lock", type=Path, help="requirements.lock.txt: every package must be in --packages")
    a = ap.parse_args(argv)
    pk_data = json.loads(read(a.packages)) if a.packages else None
    if a.lock and pk_data is None:
        raise SystemExit("--lock needs --packages")
    pk_section = packages_section(pk_data, lock_versions(a.lock) if a.lock else None) if pk_data else None
    py = a.python_dir
    lic = py / "LICENSE.txt"
    if not lic.is_file():
        raise SystemExit(f"{lic} not found")
    site = py / "Lib" / "site-packages"
    apache = next(iter(sorted(site.glob("pip-*.dist-info/licenses/**/packaging/LICENSE.APACHE"))), None)
    if apache is None:
        raise SystemExit("Apache-2.0 text (pip's vendored packaging/LICENSE.APACHE) not found")

    vendors = sorted(d for d in a.vendor.iterdir() if d.is_dir()) if a.vendor and a.vendor.is_dir() else []
    vendor_lic = {d: vendor_licenses(d) for d in vendors}
    for d in vendors:
        check_vendor(d)
    names = ", ".join(d.name for d in vendors) or "none"
    out = [f"KaraStrum {a.version} - third-party notices for the Windows installer".strip(), RULE, """
What the installer contains:

  1. KaraStrum itself (app\\ folder): PolyForm Noncommercial License 1.0.0, see LICENSE.md.
     Unmodified third-party files used by its pages are in app\\vendor\\ ({names}); their
     licenses follow below and are also next to them (LICENSE.txt; VERSION.txt has source + sha256).
  2. CPython 3.11 for Windows x64 (python\\ folder), an unmodified build by the
     python-build-standalone project (https://github.com/astral-sh/python-build-standalone){build}.
     CPython is licensed under the PSF License Agreement; it includes the libraries listed below.

Nothing else is redistributed. PyTorch, yt-dlp, imageio-ffmpeg (ffmpeg executable: GPLv3), the
NVIDIA CUDA runtime (NVIDIA EULA, only with the NVIDIA option) and the analysis models are
downloaded by KaraStrum's first-run setup directly from their original sources (PyPI,
download.pytorch.org, Hugging Face, ...) onto your computer, under their own licenses.{pk_note}
KaraStrum's "關於與授權" page (about.html) lists every package installed that way with its license.
""".format(build=f" - {a.python_build}" if a.python_build else "", names=names,
           pk_note="\nThe last section lists every one of those Python packages with its version and license." if pk_section
           else "")]

    for d in vendors:
        head = read(d / "VERSION.txt").strip() + "\n\n" if (d / "VERSION.txt").is_file() else ""
        for i, f in enumerate(vendor_lic[d]):  # VERSION.txt (source, sha256) heads the folder's first section
            out.append(section(f"app\\vendor\\{d.name} - {f.name}", (head if i == 0 else "") + read(f)))

    out.append(section("CPython - LICENSE.txt (python\\LICENSE.txt)", read(lic)))
    for title, text, extra in BUILT_IN:
        body = text
        for key, full in BODIES.items():
            if body.endswith("\n\n" + key):
                body = body[: -len(key)] + full
        if extra == "apache":
            body += "\n\n" + read(apache)
        out.append(section(f"Built into CPython: {title}", body))
    for terms in (py / "tcl" / "tcl8.6" / "license.terms", py / "tcl" / "tk8.6" / "license.terms"):
        if terms.is_file():
            out.append(section(f"Tcl/Tk - {terms.relative_to(py).as_posix()}", read(terms)))
    for dist in sorted(site.glob("*.dist-info")):
        files = sorted(p for p in (dist / "licenses").rglob("*") if p.is_file()) if (dist / "licenses").is_dir() \
            else sorted(p for p in dist.iterdir() if p.name.upper().startswith(("LICENSE", "COPYING", "NOTICE")))
        for f in files:
            rel = f.relative_to(dist).as_posix()
            out.append(section(f"Bundled with CPython: {dist.name[:-10]} - {rel}", read(f)))
    if pk_section:
        out.append(pk_section)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\r\n")
    print(f"{a.out}: {a.out.stat().st_size:,} bytes, {len(out) - 1} sections")
    return 0


if __name__ == "__main__":
    sys.exit(main())
