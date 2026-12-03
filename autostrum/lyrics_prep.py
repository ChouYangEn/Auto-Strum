"""Turn raw lyrics (e.g. a YouTube description) into an AutoStrum lyrics.txt in SUNG order.

1. extract_language(): keep only the lines of one language from multilingual text
   (zh / ko / en ... lines interleaved, credits, links ...), grouped into stanzas by blank lines
   (or by existing [Section] headers). Lines are told apart by script (autostrum.languages.line_script);
   two languages of the same script (e.g. Spanish lyrics + English translation) by stop words.
2. arrange_stanzas(): descriptions list each stanza once, but songs repeat them. The vocals are
   transcribed with Whisper and every stanza is located in the transcript by pinyin-aware local
   alignment, scanning left to right -> the real order, including repeats and partially sung
   stanzas (only the lines that were actually sung are kept).
3. name_sections(): Verse 1/2..., Chorus (most repeated), Bridge (first seen after the chorus).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np

from . import languages
from .align import CJK_RE, SECTION_RE, UNIT_RE, norm_unit, unit_similarity

JUNK = re.compile(r"https?://|www\.|@\w|#\w|[：:]|^[\-–—=*_~]+$|^[【\[(（].*[】\])）]$")


def _line_lang(line: str) -> str | None:
    """Script class of one line: "zh" / "ja" / "ko" / "latin" / "cyrillic" / ... (None: no letters)."""
    return languages.line_script(line)


def _keep_line(line: str, lang: str, script: str) -> bool:
    if _line_lang(line) != script:
        return False
    if script == "latin" and len(re.findall(r"[^\W\d_]+", line)) >= 3:
        other = languages.latin_language(line, min_hits=2)  # a translation line in another Latin language
        return other in (None, lang)
    return True


def extract_language(text: str, lang: str = "auto"):
    """-> (lang, [{"name": str|None, "lines": [str]}]) stanzas of the chosen language.
    lang "auto": Chinese when there are >= 3 Chinese lines (as before), else the most common script, and
    the language of those lines (autostrum.languages.detect)."""
    raw_lines = [l.strip() for l in text.replace("\r", "").split("\n")]
    if lang == "auto":
        counts, by_script = {}, {}
        for l in raw_lines:
            if l and not SECTION_RE.match(l) and not JUNK.search(l):
                lg = _line_lang(l)
                if lg:
                    counts[lg] = counts.get(lg, 0) + 1
                    by_script.setdefault(lg, []).append(l)
        script = "zh" if counts.get("zh", 0) >= 3 else max(counts, key=counts.get) if counts else "zh"
        lang = script if script in ("zh", "ja", "ko") else languages.detect("\n".join(by_script[script]))
    script = languages.script_of(lang)
    stanzas, cur, name = [], [], None

    def flush():
        nonlocal cur, name
        if cur:
            stanzas.append({"name": name, "lines": cur})
        cur, name = [], None

    for l in raw_lines:
        if not l:
            flush()
            continue
        m = SECTION_RE.match(l)
        if m:
            flush()
            name = m.group(1).strip()
            continue
        if JUNK.search(l) or not _keep_line(l, lang, script):
            continue
        cur.append(re.sub(r"\s+", " ", l))
    flush()
    return lang, stanzas


def _units(text: str, lang: str):
    return [norm_unit(m.group(0), lang) for m in UNIT_RE.finditer(text)]


def _local_align(s_units, a_units, gap=-0.6, threshold=None):
    """Smith-Waterman. Returns (score, a_start, a_end, matched stanza unit indices).

    With ``threshold`` the EARLIEST occurrence whose score reaches it is returned (extended to
    its local maximum), not the globally best one: when a stanza is sung twice in a row and
    the first time is transcribed worse, the best match would skip the first repetition.
    """
    n, m = len(s_units), len(a_units)
    if n == 0 or m == 0:
        return 0.0, 0, 0, set()
    sim = np.array([[unit_similarity(x, y) for y in a_units] for x in s_units])
    H = np.zeros((n + 1, m + 1))
    P = np.zeros((n + 1, m + 1), np.int8)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d = H[i - 1, j - 1] + sim[i - 1, j - 1]
            u = H[i - 1, j] + gap
            l = H[i, j - 1] + gap
            best = max(0.0, d, u, l)
            H[i, j] = best
            P[i, j] = 0 if best == 0 else (1 if best == d else 2 if best == u else 3)
    colmax = H.max(0)
    if threshold is not None and (colmax >= threshold).any():
        j0 = int(np.argmax(colmax >= threshold))
        j1 = min(m, j0 + n)  # extend to the end of this occurrence (a repeat starts >= ~n later)
        j = j0 + int(np.argmax(colmax[j0:j1 + 1]))
        i = int(np.argmax(H[:, j]))
    else:
        i, j = np.unravel_index(int(np.argmax(H)), H.shape)
    score, a_end = float(H[i, j]), int(j)
    matched = set()
    while i > 0 and j > 0 and P[i, j] != 0:
        if P[i, j] == 1:
            if sim[i - 1, j - 1] > 0:
                matched.add(i - 1)
            i, j = i - 1, j - 1
        elif P[i, j] == 2:
            i -= 1
        else:
            j -= 1
    return score, int(j), a_end, matched


def arrange_stanzas(stanzas, asr_text_units, lang, min_norm=0.3, log=print):
    """Scan the ASR unit stream and return the sung sequence as [(stanza_idx, [line_idx...])]."""
    st_units, line_of = [], []
    for s in stanzas:
        u, lo = [], []
        for li, line in enumerate(s["lines"]):
            lu = _units(line, lang)
            u += lu
            lo += [li] * len(lu)
        st_units.append(u)
        line_of.append(lo)
    a = asr_text_units
    pos, seq = 0, []
    while pos < len(a):
        cands = []
        for k, su in enumerate(st_units):
            if not su:
                continue
            win = a[pos: pos + 2 * len(su) + 30]
            score, s0, s1, matched = _local_align(su, win, threshold=min_norm * 2.0 * len(su))
            norm = score / (2.0 * len(su))
            if norm >= min_norm and len(matched) >= max(3, 0.25 * len(su)):
                cands.append((pos + s0, pos + s1, norm, k, matched))
        if not cands:
            break
        first = min(c[0] for c in cands)
        # among stanzas starting near the earliest one, take the best-scoring
        near = [c for c in cands if c[0] <= first + 6]
        s0, s1, norm, k, matched = max(near, key=lambda c: c[2])
        lines_hit = {}
        for ui in matched:
            lines_hit[line_of[k][ui]] = lines_hit.get(line_of[k][ui], 0) + 1
        n_lines = len(stanzas[k]["lines"])
        sizes = [sum(1 for x in line_of[k] if x == li) for li in range(n_lines)]
        sung = [li for li in range(n_lines) if lines_hit.get(li, 0) >= max(1, 0.2 * sizes[li])]
        lines = list(range(sung[0], sung[-1] + 1)) if sung else list(range(n_lines))
        seq.append((k, lines))
        log(f"  stanza {k + 1} ({'full' if len(lines) == n_lines else f'lines {lines[0]+1}-{lines[-1]+1}'}) "
            f"at ASR unit {s0}, match {norm:.2f}")
        pos = max(s1, pos + 1)
    return seq


def name_sections(stanzas, seq):
    counts = {}
    for k, _ in seq:
        counts[k] = counts.get(k, 0) + 1
    names = {k: s["name"] for k, s in enumerate(stanzas) if s.get("name")}
    unnamed = [k for k in dict.fromkeys(k for k, _ in seq) if k not in names]
    chorus = max(unnamed, key=lambda k: (counts[k], -unnamed.index(k))) if unnamed else None
    if chorus is not None and counts[chorus] < 2:
        chorus = None
    first_chorus = next((i for i, (k, _) in enumerate(seq) if k == chorus), len(seq))
    v = b = 0
    for i, (k, _) in enumerate(seq):
        if k in names:
            continue
        if k == chorus:
            names[k] = "Chorus"
        elif i < first_chorus:
            v += 1
            names[k] = f"Verse {v}"
        else:
            b += 1
            names[k] = "Bridge" if b == 1 else f"Bridge {b}"
    for k, s in enumerate(stanzas):
        names.setdefault(k, f"Part {k + 1}")
    return names


def build_lyrics_txt(stanzas, seq, names) -> str:
    out = []
    for k, lines in seq:
        out.append(f"[{names[k]}]")
        out += [stanzas[k]["lines"][li] for li in lines]
        out.append("")
    return "\n".join(out).strip() + "\n"


def prepare_lyrics(audio_path, raw_text: str, work_dir, device: str = "auto", lang: str = "auto",
                   asr_model: str = "large-v3", log=print) -> str:
    """Raw (possibly multilingual, unordered) lyrics -> lyrics.txt text in sung order.

    work_dir should be the analysis work dir (<out-dir>/<stem>_work) so the separated stems and
    the ASR transcript are cached and reused by analyze.py.
    """
    from .audio import load_audio, pick_device
    from .separate import separate

    lang, stanzas = extract_language(raw_text, lang)
    stanzas = [s for s in stanzas if s["lines"]]
    if not stanzas:
        raise ValueError("沒有找到歌詞行（請確認貼上的文字含有歌詞）")
    log(f"  {len(stanzas)} stanza(s), {sum(len(s['lines']) for s in stanzas)} lines ({lang})")
    device = pick_device(device)
    work_dir = Path(work_dir)
    vocals, _ = separate(Path(audio_path), work_dir, device=device, log=log)
    segs = cached_asr(vocals, work_dir, lang, device, asr_model, log=log)
    units = []
    for s in segs:
        units += _units(s["text"], lang)
    seq = arrange_stanzas(stanzas, units, lang, log=log)
    if not seq:
        log("  could not locate stanzas in the recording; keeping the given order")
        seq = [(k, list(range(len(s["lines"])))) for k, s in enumerate(stanzas)]
    names = name_sections(stanzas, seq)
    log("  sung order: " + " → ".join(names[k] for k, _ in seq))
    return build_lyrics_txt(stanzas, seq, names)


def cached_asr(vocals_path, work_dir, lang, device, asr_model="large-v3", log=print):
    """Whisper segments for the vocals, cached in work_dir/asr.json (shared with analyze.py)."""
    from .align import run_asr
    from .audio import load_audio

    cache = Path(work_dir) / "asr.json"
    vp = Path(vocals_path)
    if cache.exists() and cache.stat().st_mtime > vp.stat().st_mtime:
        d = json.loads(cache.read_text(encoding="utf-8"))
        if d.get("model") == asr_model and d.get("lang") == lang:
            log("  [cache] asr.json")
            return d["segments"]
    audio, _ = load_audio(vp, sr=16000)
    segs = run_asr(audio, lang, device, asr_model, log=log)
    segs = [{"start": float(s["start"]), "end": float(s["end"]), "text": s["text"]} for s in segs]
    cache.write_text(json.dumps({"model": asr_model, "lang": lang, "segments": segs},
                                ensure_ascii=False), encoding="utf-8")
    return segs
