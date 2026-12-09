"""Export formats for export.html (see docs/export.md).

Adding a format = adding one module to this package that defines ``EXPORTERS``::

    from karastrum.exporters import Exporter, Option, chord_timeline, key_options

    def _build(song, opts, ctx):          # -> str | bytes | Path
        tl = chord_timeline(song, opts)   # timeline with title / transpose / capo applied
        return "..."

    EXPORTERS = [Exporter(id="cho", group="sheet", label="ChordPro", ext="cho", kind="歌譜",
                          desc="給 OpenLP／FreeShow", needs=("timeline",), options=key_options(),
                          build=_build)]

Modules are found automatically (names starting with "_" are skipped); server.py and
export.html need no change: the page is drawn from ``describe(song)``
(GET /api/export/<slug>), and every request is validated against the options declared here.
"""
from __future__ import annotations

from ..sheet import Voicing, lyric_blocks, place_chords, transform_timeline  # noqa: F401
from ._base import (GROUPS, ExportCancelled, ExportContext, ExportError, Exporter, ExportUnavailable,  # noqa: F401
                    Option, Song, SongNotFound, all_exporters, broken_modules, clean_text, footer_option, get,
                    key_options, mime_of, register, unregister)
from ._service import (PRESETS, Output, availability, chord_timeline, clean_title, content_disposition,  # noqa: F401
                       default_info, describe, export_to_file, export_zip, filename_for, format_json, load_song,
                       make_preview, parse_options, parse_zip_items, preview_file, produce, prune_cache, require,
                       safe_filename, song_json, validate_timeline, voicing_for, zip_filename)
