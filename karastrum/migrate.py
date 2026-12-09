"""Schema versions of KaraStrum's own files and the migrations between them ("the adjuster"). Standard library only.

Every persisted JSON file type has an integer schema version stored in the file itself (KINDS: the field
name and the version this program writes). A file without the field is version 1, so everything written
before this module existed keeps working untouched. MIGRATIONS holds, per kind, one function per step
v -> v+1; run() applies the missing steps to the files that are behind, at server start and from
``python tools/migrate.py --check|--apply``. The inventory of every persisted thing is docs/migrations.md;
how to add a migration is in CONTRIBUTING.md.

Safety rules (each one is tested in tests/migrate_unit.py):

- backup first: before a file changes it is copied to ``<name>.bak-v<old>`` next to it (only the newest
  KEEP_BACKUPS of these are kept per file); backups are the only thing this module ever deletes,
  user data never;
- atomic: every write goes to a temp file in the same folder that then replaces the file (os.replace), so an
  interrupted run leaves either the old or the new file, and the next run simply continues;
- a migration that raises (or a write that fails) restores the file from its backup, the file is skipped
  and reported (Report.failed, shown on the home page), and the program keeps running;
- downgrade protection: a file whose version is NEWER than this program knows is never migrated or rewritten
  (Report.newer; the server keeps such a song read-only and tells the user to update KaraStrum);
- idempotent: a step runs only when the file's version says so, and a step must give the same result when it
  runs again on its own output;
- caches: a step registered with ``same_data=True`` (the data means the same, e.g. only the version field
  was added) keeps the file's modification time, so nothing that keys on mtime (exports, compare.json) is
  redone. The analysis caches (<slug>_work/) never depend on meta.json or settings.json; timeline.json is
  not rewritten at all (it already carries its schema in "version": 1, see docs/migrations.md).
"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

KEEP_BACKUPS = 3
TMP_SUFFIX = ".migrate-tmp"


@dataclass(frozen=True)
class Kind:
    field: str        # the schema-version field inside the file
    current: int      # the version this program writes and understands
    indent: int | None = 1


KINDS: dict[str, Kind] = {
    # %LOCALAPPDATA%\KaraStrum\settings.json (installed version): {"variant","asr_model","library","update_check"}
    "settings": Kind("schema", 2),
    # library/<slug>/meta.json: the song's download / import record
    "meta": Kind("schema", 2),
    # library/<slug>/<slug>.timeline.json (+ .timeline.orig.json), written by analyze.py: "version" is its
    # schema since the first release. Read and checked, never rewritten by a migration (yet).
    "timeline": Kind("version", 1, None),
    # %LOCALAPPDATA%\KaraStrum\update.json: the update check's last result and the dismissed version
    "update": Kind("schema", 1),
}


@dataclass(frozen=True)
class Step:
    fn: Callable[[dict], dict]
    same_data: bool   # True: only the representation changes; keep the file's mtime (no cache is redone)
    note: str


MIGRATIONS: dict[str, dict[int, Step]] = {k: {} for k in KINDS}


def register(kind: str, from_version: int, *, same_data: bool = False, note: str = ""):
    """Decorator: fn(dict at from_version) -> dict at from_version + 1 (the runner sets the version field)."""
    def deco(fn):
        if from_version in MIGRATIONS[kind]:
            raise ValueError(f"two migrations for {kind} v{from_version}")
        MIGRATIONS[kind][from_version] = Step(fn, same_data, note or (fn.__doc__ or "").strip().splitlines()[0])
        return fn
    return deco


# ------------------------------------------------------------------ the migrations

@register("settings", 1, same_data=True)
def _settings_explicit_schema(d: dict) -> dict:
    """v1 -> v2: the schema version is written into the file ("schema": 2); nothing else changes."""
    return d


@register("meta", 1, same_data=True)
def _meta_explicit_schema(d: dict) -> dict:
    """v1 -> v2: the schema version is written into the file ("schema": 2); nothing else changes."""
    return d


def check_registry() -> list[str]:
    """Problems of the registry (a missing step makes a kind unreachable); [] when complete."""
    out = []
    for k, kind in KINDS.items():
        for v in range(1, kind.current):
            if v not in MIGRATIONS[k]:
                out.append(f"{k}: no migration v{v} -> v{v + 1}")
        out += [f"{k}: migration from v{v} is beyond the current v{kind.current}" for v in MIGRATIONS[k] if v >= kind.current]
    return out


# ------------------------------------------------------------------ versions in memory

class MigrationError(Exception):
    """The file cannot be migrated (bad version field, a step failed ...)."""


class NewerSchema(MigrationError):
    """The file was written by a newer KaraStrum: read it, but never migrate or rewrite it."""

    def __init__(self, kind: str, version: int):
        super().__init__(f"{kind} schema v{version} is newer than this KaraStrum understands (v{KINDS[kind].current})")
        self.kind, self.version = kind, version


def version_of(kind: str, data: dict) -> int:
    """The schema version of a parsed file; a missing field is version 1 (everything written before)."""
    v = data.get(KINDS[kind].field, 1)
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise MigrationError(f"{kind}: bad {KINDS[kind].field!r} value {v!r}")
    return v


def state_of(kind: str, data: dict) -> str:
    """'current' | 'outdated' | 'newer' (MigrationError for a bad version field)."""
    v, cur = version_of(kind, data), KINDS[kind].current
    return "current" if v == cur else "outdated" if v < cur else "newer"


def is_newer(kind: str, data) -> bool:
    """True when a parsed file was written by a newer KaraStrum (False for non-dicts and bad fields)."""
    try:
        return isinstance(data, dict) and state_of(kind, data) == "newer"
    except MigrationError:
        return False


def upgrade(kind: str, data: dict) -> dict:
    """data migrated in memory to the current version (a copy; data itself is not changed). NewerSchema when the
    file is newer than this program."""
    v, cur, f = version_of(kind, data), KINDS[kind].current, KINDS[kind].field
    if v > cur:
        raise NewerSchema(kind, v)
    d = copy.deepcopy(data)
    while v < cur:
        step = MIGRATIONS[kind].get(v)
        if step is None:
            raise MigrationError(f"{kind}: no migration v{v} -> v{v + 1}")
        d = step.fn(d)
        if not isinstance(d, dict):
            raise MigrationError(f"{kind}: migration v{v} returned {type(d).__name__}")
        v += 1
        d[f] = v
    return d


def stamp(kind: str, data: dict) -> dict:
    """For writers: data (already in the current format) with the current version field. NewerSchema when the
    data carries a newer version: a newer program's file must not be rewritten."""
    if is_newer(kind, data):
        raise NewerSchema(kind, version_of(kind, data))
    d = dict(data)
    d[KINDS[kind].field] = KINDS[kind].current
    return d


def same_data(kind: str, frm: int) -> bool:
    """True when every step from frm to the current version keeps the data's meaning (mtime is kept)."""
    return all(MIGRATIONS[kind][v].same_data for v in range(frm, KINDS[kind].current))


# ------------------------------------------------------------------ files

def dumps(kind: str, data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=KINDS[kind].indent)


def _replace(src: Path, dst: Path, tries: int = 8):
    """os.replace with a few retries: on Windows a virus scanner or indexer may hold the file for a moment."""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.05 * (i + 1))


def write_atomic(path: Path, text: str | bytes, mtime_ns: int | None = None) -> None:
    """Write text (UTF-8, newlines as Path.write_text writes them: os.linesep; bytes are written as they are) to path through a temp file in the same folder + os.replace: readers see the old
    or the new file, never half of one. mtime_ns: set this modification time afterwards."""
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{os.getpid()}{TMP_SUFFIX}")
    try:
        with open(tmp, "wb") as f:
            f.write(text if isinstance(text, bytes) else text.replace("\n", os.linesep).encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        if mtime_ns is not None:
            os.utime(tmp, ns=(mtime_ns, mtime_ns))
        _replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def write_json(kind: str, path: Path, data: dict) -> dict:
    """The one way to write a versioned file from the program: stamped with the current version, atomic.
    NewerSchema (nothing written) when the file on disk - or data - is from a newer KaraStrum."""
    try:
        on_disk = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        on_disk = None
    if is_newer(kind, on_disk):
        raise NewerSchema(kind, version_of(kind, on_disk))
    d = stamp(kind, data)
    write_atomic(Path(path), dumps(kind, d))
    return d


def backup_path(path: Path, version: int) -> Path:
    return Path(path).with_name(f"{Path(path).name}.bak-v{version}")


def backups(path: Path) -> list[Path]:
    """Backups of one file, newest version first."""
    path = Path(path)
    rx = re.compile(re.escape(path.name) + r"\.bak-v(\d+)$")
    found = [(int(m.group(1)), p) for p in path.parent.glob(path.name + ".bak-v*") if (m := rx.match(p.name))]
    return [p for _, p in sorted(found, reverse=True)]


def _make_backup(path: Path, raw: bytes, version: int, keep: int) -> Path:
    b = backup_path(path, version)
    tmp = b.with_name(b.name + TMP_SUFFIX)
    tmp.write_bytes(raw)
    shutil.copystat(path, tmp)
    _replace(tmp, b)
    for old in backups(path)[max(1, keep):]:
        try:
            old.unlink()  # our own backups only
        except OSError:
            pass
    return b


@dataclass
class Report:
    checked: int = 0
    current: list = field(default_factory=list)      # (label, kind, version)
    outdated: list = field(default_factory=list)     # (label, kind, from, to)   --check only
    migrated: list = field(default_factory=list)     # (label, kind, from, to)
    failed: list = field(default_factory=list)       # (label, kind, error)
    newer: list = field(default_factory=list)        # (label, kind, version)
    unreadable: list = field(default_factory=list)   # (label, kind, error)

    @property
    def ok(self) -> bool:
        return not (self.failed or self.newer or self.unreadable)

    def summary(self) -> dict:
        """For the API and the home page: labels are 'settings' or a song slug, never absolute paths."""
        def song(label):
            return label.split("/", 1)[0]
        return {
            "checked": self.checked, "migrated": len(self.migrated),
            "failed": [{"item": song(a), "kind": k} for a, k, _ in self.failed],
            "newer": [{"item": song(a), "kind": k, "version": v} for a, k, v in self.newer],
            "unreadable": [{"item": song(a), "kind": k} for a, k, _ in self.unreadable],
            "newer_songs": sorted({song(a) for a, k, _ in self.newer if k in ("meta", "timeline")}),
            "ok": self.ok,
        }


def migrate_file(path: Path, kind: str, report: Report, label: str, apply: bool = True,
                 keep: int = KEEP_BACKUPS, log: Callable[[str], None] = lambda s: None) -> str:
    """Check (apply=False) or migrate one file. Returns 'missing' | 'current' | 'outdated' | 'migrated' |
    'newer' | 'unreadable' | 'failed'; the outcome is also added to report."""
    path = Path(path)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return "missing"
    except OSError as e:
        report.unreadable.append((label, kind, str(e)))
        log(f"[migrate] cannot read {path}: {e}")
        return "unreadable"
    report.checked += 1
    try:
        data = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
        st = state_of(kind, data)
    except (ValueError, MigrationError) as e:
        report.unreadable.append((label, kind, str(e)))
        log(f"[migrate] {path}: unreadable, left as is ({e})")
        return "unreadable"
    v, cur = version_of(kind, data), KINDS[kind].current
    if st == "current":
        report.current.append((label, kind, v))
        return "current"
    if st == "newer":
        report.newer.append((label, kind, v))
        log(f"[migrate] {path}: schema v{v} is newer than this KaraStrum (v{cur}); left untouched, read-only")
        return "newer"
    if not apply:
        report.outdated.append((label, kind, v, cur))
        return "outdated"
    backup = None
    try:
        orig_mtime = path.stat().st_mtime_ns
    except OSError:
        orig_mtime = None
    try:
        new = upgrade(kind, data)
        nl = "\r\n" if b"\r\n" in raw else "\n"   # keep the file's own line endings
        text = dumps(kind, new).replace("\n", nl).encode("utf-8")
        mtime = orig_mtime if same_data(kind, v) else None
        backup = _make_backup(path, raw, v, keep)
        write_atomic(path, text, mtime)
    except Exception as e:  # noqa: BLE001 - one bad file must not stop the program
        restored = _restore(path, raw, backup, orig_mtime)
        report.failed.append((label, kind, f"{type(e).__name__}: {e}"))
        log(f"[migrate] {path}: migration v{v} -> v{cur} failed ({type(e).__name__}: {e}); "
            + ("restored from the backup" if restored else "file unchanged"))
        return "failed"
    report.migrated.append((label, kind, v, cur))
    log(f"[migrate] {path}: v{v} -> v{cur} (backup {backup.name})")
    return "migrated"


def _restore(path: Path, raw: bytes, backup: Path | None, mtime_ns: int | None = None) -> bool:
    """Put the original bytes (and modification time) back when the file is not byte-identical to them any more."""
    try:
        if path.read_bytes() == raw:
            return False
    except OSError:
        pass
    try:
        src = backup.read_bytes() if backup and backup.is_file() else raw
        write_atomic(path, src, mtime_ns)
        return True
    except Exception:  # noqa: BLE001
        try:
            path.write_bytes(raw)
            return True
        except OSError:
            return False


def clean_temp(folder: Path) -> None:
    """Leftover temp files of an interrupted run (ours: *.migrate-tmp), never anything else."""
    try:
        for p in Path(folder).glob("*" + TMP_SUFFIX):
            try:
                p.unlink()
            except OSError:
                pass
    except OSError:
        pass


def library_files(library: Path):
    """(path, kind, label) of the versioned files in a song library."""
    library = Path(library)
    try:
        dirs = sorted(p for p in library.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return
    for d in dirs:
        slug = d.name
        yield d / "meta.json", "meta", f"{slug}/meta.json"
        yield d / f"{slug}.timeline.json", "timeline", f"{slug}/{slug}.timeline.json"
        yield d / f"{slug}.timeline.orig.json", "timeline", f"{slug}/{slug}.timeline.orig.json"


def run(library: Path | None = None, local: Path | None = None, apply: bool = True, keep: int = KEEP_BACKUPS,
        log: Callable[[str], None] | None = None) -> Report:
    """Check or migrate the program data folder (local: settings.json, update.json) and the song library.
    Either may be None (skipped). Never raises for a file problem: see the Report."""
    log = log or (lambda s: print(s, file=sys.stderr, flush=True))
    report = Report()
    for problem in check_registry():
        log(f"[migrate] registry: {problem}")
    items = []
    if local is not None:
        items += [(Path(local) / "settings.json", "settings", "settings"),
                  (Path(local) / "update.json", "update", "update")]
    if library is not None:
        items += list(library_files(library))
    folders = {p.parent for p, _, _ in items}
    if apply:
        for f in folders:
            clean_temp(f)
    for path, kind, label in items:
        migrate_file(path, kind, report, label, apply=apply, keep=keep, log=log)
    return report


# ------------------------------------------------------------------ read-only songs (downgrade protection)

NEWER_SONG_MESSAGE = "這首歌是較新版本的 KaraStrum 存的，請更新程式（為了不弄壞資料，目前只能看、不能修改）"
NEWER_SETTINGS_MESSAGE = "設定檔是較新版本的 KaraStrum 寫的，請更新程式（目前不能修改設定）"


def _read(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def song_is_newer(song_dir: Path, slug: str) -> bool:
    """True when the song's meta.json or timeline.json was written by a newer KaraStrum."""
    d = Path(song_dir)
    return (is_newer("meta", _read(d / "meta.json"))
            or is_newer("timeline", _read(d / f"{slug}.timeline.json"))
            or is_newer("timeline", _read(d / f"{slug}.timeline.orig.json")))
