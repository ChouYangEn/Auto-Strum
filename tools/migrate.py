#!/usr/bin/env python
"""Check or migrate KaraStrum's files to the schema versions this program writes (karastrum/migrate.py).

    python tools/migrate.py --check  [--library DIR] [--settings | --no-settings]
    python tools/migrate.py --apply  [--library DIR] [--settings | --no-settings]

--check reads only and lists what is outdated, newer than this program, or unreadable.
--apply migrates the outdated files (backup <name>.bak-v<old> next to each, atomic write); the server does the
same at every start, so this is only needed for maintenance or to see what would change.
The library defaults to the one the server would use (karastrum/paths.py); settings.json / update.json in
%LOCALAPPDATA%\\KaraStrum are included in the installed version (KARASTRUM_MODE=installed) or with --settings.

Exit code: 0 = nothing to do (or everything migrated), 1 = --check found outdated files,
2 = some file failed, is newer than this program, or is unreadable (left untouched).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from karastrum import __version__, migrate, paths  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="check / migrate KaraStrum's data files")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--check", action="store_true", help="only report (nothing is written)")
    g.add_argument("--apply", action="store_true", help="migrate the outdated files")
    ap.add_argument("--library", help="song library folder (default: the server's)")
    s = ap.add_mutually_exclusive_group()
    s.add_argument("--settings", dest="settings", action="store_true", default=None,
                   help="include settings.json / update.json of the program data folder")
    s.add_argument("--no-settings", dest="settings", action="store_false")
    args = ap.parse_args(argv)

    library = Path(args.library) if args.library else paths.library_dir()
    with_settings = paths.is_installed() if args.settings is None else args.settings
    local = paths.local_dir() if with_settings else None
    print(f"KaraStrum {__version__}: schema " + ", ".join(f"{k} v{v.current}" for k, v in migrate.KINDS.items()))
    print(f"library: {library}" + (f"\nprogram data: {local}" if local else ""))
    rep = migrate.run(library=library if library.is_dir() else None, local=local, apply=args.apply,
                      log=lambda m: print(m, flush=True))
    for label, kind, frm, to in rep.outdated:
        print(f"  outdated  {label}  ({kind} v{frm} -> v{to})")
    for label, kind, frm, to in rep.migrated:
        print(f"  migrated  {label}  ({kind} v{frm} -> v{to})")
    for label, kind, v in rep.newer:
        print(f"  NEWER     {label}  ({kind} v{v}: written by a newer KaraStrum, left untouched)")
    for label, kind, err in rep.failed:
        print(f"  FAILED    {label}  ({kind}: {err}; restored)")
    for label, kind, err in rep.unreadable:
        print(f"  UNREADABLE {label}  ({kind}: {err}; left untouched)")
    print(f"{rep.checked} file(s) checked, {len(rep.current)} current, "
          + (f"{len(rep.outdated)} outdated" if args.check else f"{len(rep.migrated)} migrated")
          + f", {len(rep.newer)} newer, {len(rep.failed)} failed, {len(rep.unreadable)} unreadable")
    if not rep.ok:
        return 2
    return 1 if rep.outdated else 0


if __name__ == "__main__":
    sys.exit(main())
