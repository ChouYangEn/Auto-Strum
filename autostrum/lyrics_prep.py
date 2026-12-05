"""Turn raw lyrics (e.g. a YouTube description) into the lines that are actually SUNG, in sung order.

1. clean_lyrics(): keep only real lyric lines of one language. Drops titles (《...》, the song title),
   credits (詞／曲／編曲／© / CCLI / "translated by" ...), links, prose paragraphs, bare section names
   ("Verse1", "Chorus", "副歌" -> become [Section] headers) and interleaved translation lines. Lines are told
   apart by script (autostrum.languages.line_script); two languages of the same script (e.g. Spanish lyrics
   + English translation) by stop words.
2. arrange_lines(): descriptions list every stanza once, but songs repeat them. Every lyric line is
   located in the Whisper transcript of the vocals (pinyin-aware semi-global alignment, ALL occurrences),
   then the best non-overlapping chain of occurrences through the recording is chosen (dynamic programme
   with a bonus for consecutive lines). Short lines the ASR cannot pin down are filled into the gaps
   between their anchored neighbours; lines never heard are dropped (never force-fitted somewhere).
   Each sung line carries the time span of its ASR evidence, which the forced alignment uses as window.
3. label_sections(): user headers are kept; the rest Verse 1/2..., Chorus (most repeated), Bridge.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np

from . import languages
from .align import CJK_RE, SECTION_RE, UNIT_RE, norm_unit, unit_similarity

JUNK = re.compile(r"https?://|www\.|@\w|#\w|[：:]|^[\-–—=*_~・•·]+$|^[【\[(（].*[】\])）]$")
# credits / rights lines, in Chinese and English (with or without a colon)
CREDIT = re.compile(
    r"^(?:作?詞|作?曲|詞曲|編曲|製作人?|監製|演唱|主唱|翻譯|譯詞|填詞|譜曲|伴奏|配唱|和聲|錄音|混音|母帶|鍵盤|吉他|貝斯|鼓|"
    r"合唱|重唱|OP|SP|ISRC|版權|出版|發行)"
    r"(?:\s*[/／、&與和]\s*(?:作?詞|作?曲|編曲|製作人?|監製|演唱|翻譯|伴奏|和聲))*\s*[:：/／\s]"
    r"|(?:words|lyrics?|music|melody|composed|written|arranged|produced|performed|translat\w*|translation|vocals?)"
    r"\s*(?:&\s*\w+\s*)?(?:by|:)"
    r"|©|\(c\)|℗|copyright|all rights|ccli|\bbmi\b|ascap|used by permission|administered|publishing|records\b",
    re.I)
# a bare section name on its own line: "Verse1", "Chorus 2:", "(Pre-Chorus)", "副歌", "Bridge x2"
SECTION_WORD = (r"(?:pre[\s\-]?chorus|verse|chorus|bridge|intro|outro|interlude|instrumental|tag|ending|coda|refrain|"
                r"hook|vamp|主歌|副歌|導歌|預備副歌|前副歌|橋段|過門|前奏|間奏|尾奏|結尾|結束|重複|轉調)")
BARE_SECTION = re.compile(rf"^[\(（\[【]?\s*({SECTION_WORD}\s*[\d一二三四五六七八九]*)\s*[\)）\]】]?\s*(?:[xX×]\s*\d+)?\s*[:：]?$",
                          re.I)
TITLE_BRACKETS = re.compile(r"[《【「『〈].*?[》】」』〉]")
DATE_LIKE = re.compile(r"\d{4}\s*[/.\-年]\s*\d{1,2}|\d{1,2}\s*[/.\-月]\s*\d{1,2}")
MAX_LINE_UNITS = 40  # longer "lines" are prose (a paragraph of the description), not lyrics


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


def _strip_title(title: str | None) -> str:
    """The title without the bracketed song name and decorations, for matching header lines."""
    if not title:
        return ""
    t = TITLE_BRACKETS.sub("", title)
    return re.sub(r"[\s\(\)（）\[\]【】\-~～|｜/／,，.。!！?？:：]+", "", t)


def _is_title(line: str, title: str | None) -> bool:
    """Lines that name the song: wrapped in 《》【】「」, or (most of) the channel's title line."""
    cjk = CJK_RE.findall(line)
    inside = CJK_RE.findall("".join(TITLE_BRACKETS.findall(line)))
    if cjk and len(inside) >= 0.6 * len(cjk):
        return True
    core = re.sub(r"[\s\(\)（）\[\]【】\-~～|｜/／,，.。!！?？:：]+", "", line)
    t = _strip_title(title)
    return bool(t) and len(core) >= 6 and (core == t or (len(core) >= 0.8 * len(t) and core in t))


def _section_name(m: re.Match) -> str:
    name = re.sub(r"^[\(（\[【]|[\)）\]】]|[:：]$", "", m.group(1)).strip()
    name = re.sub(r"\s*[xX×]\s*\d+$", "", name).strip()
    name = re.sub(r"(?<=[A-Za-z])(\d)", r" \1", name)  # Verse1 -> Verse 1
    return name


def clean_lyrics(text: str, lang: str = "auto", title: str | None = None):
    """-> (lang, [{"line", "section", "stanza"}]) in the given order, junk removed.

    Lines without a [Section] header get section=None; `stanza` numbers blank-line separated blocks
    (section headers also start a new stanza). lang "auto": Chinese when there are >= 3 Chinese lines, else
    the most common script, and the language of those lines (autostrum.languages.detect)."""
    raw_lines = [l.strip() for l in text.replace("\r", "").split("\n")]

    def junk(l):
        return (SECTION_RE.match(l) or BARE_SECTION.match(l) or JUNK.search(l) or CREDIT.search(l)
                or DATE_LIKE.search(l) or len(UNIT_RE.findall(l)) > MAX_LINE_UNITS)

    if lang == "auto":
        counts, by_script = {}, {}
        for l in raw_lines:
            if l and not junk(l) and not _is_title(l, title):
                lg = _line_lang(l)
                if lg:
                    counts[lg] = counts.get(lg, 0) + 1
                    by_script.setdefault(lg, []).append(l)
        script = "zh" if counts.get("zh", 0) >= 3 else max(counts, key=counts.get) if counts else "zh"
        lang = script if script in ("zh", "ja", "ko") else languages.detect("\n".join(by_script.get(script, [])))
    script = languages.script_of(lang)
    out, section, stanza, seen_in_stanza = [], None, 0, False
    for l in raw_lines:
        if not l:
            if seen_in_stanza:
                stanza += 1
                seen_in_stanza = False
            continue
        m = SECTION_RE.match(l) or BARE_SECTION.match(l)
        if m:
            name = m.group(1).strip() if m.re is SECTION_RE else _section_name(m)
            if seen_in_stanza:
                stanza += 1
                seen_in_stanza = False
            section = name or None
            continue
        if junk(l) or _is_title(l, title) or not _keep_line(l, lang, script):
            continue
        out.append({"line": re.sub(r"\s+", " ", l), "section": section, "stanza": stanza})
        seen_in_stanza = True
    _regroup_single_line_stanzas(out)
    return lang, out


def needs_arrangement(text: str, title: str | None = None) -> bool:
    """analyze.py --arrange auto: True unless the text already is an arranged lyrics.txt, i.e. it has
    [Section] headers and every other line is a lyric line clean_lyrics() keeps (nothing to drop)."""
    raw = [l.strip() for l in text.splitlines() if l.strip()]
    if not any(SECTION_RE.match(l) for l in raw):
        return True
    _, lines = clean_lyrics(text, "auto", title)
    kept = {l["line"] for l in lines}
    return any(re.sub(r"\s+", " ", l) not in kept for l in raw if not SECTION_RE.match(l))


def _regroup_single_line_stanzas(lines, block=4):
    """Descriptions with a blank line after EVERY line carry no stanza structure: group 4 lines per stanza
    (section headers, where given, still bound the groups) so the section naming has something to work with."""
    if len(lines) < 4:
        return
    sizes = {}
    for l in lines:
        sizes[l["stanza"]] = sizes.get(l["stanza"], 0) + 1
    if sum(1 for n in sizes.values() if n == 1) < 0.6 * len(sizes):
        return
    k, run, prev = 0, 0, None
    for l in lines:
        key = l["section"]
        if prev is not None and (key != prev or run >= block):
            k += 1
            run = 0
        l["stanza"], prev = k, key
        run += 1


def extract_language(text: str, lang: str = "auto", title: str | None = None):
    """-> (lang, [{"name": str|None, "lines": [str]}]) stanzas of the chosen language (cleaned)."""
    lang, lines = clean_lyrics(text, lang, title)
    stanzas = []
    for ln in lines:
        if not stanzas or stanzas[-1]["_id"] != ln["stanza"]:
            stanzas.append({"name": ln["section"], "lines": [], "_id": ln["stanza"]})
        stanzas[-1]["lines"].append(ln["line"])
    for s in stanzas:
        del s["_id"]
    return lang, stanzas


def _units(text: str, lang: str):
    return [norm_unit(m.group(0), lang) for m in UNIT_RE.finditer(text)]


def asr_unit_stream(segments, lang):
    """ASR segments -> ([normalised unit], [time of each unit]). Word timestamps when the backend gave them,
    else spread linearly inside the segment."""
    units, times = [], []
    for sg in segments:
        words = sg.get("words") or []
        if words:
            for w in words:
                wu = _units(w["word"], lang)
                if not wu:
                    continue
                a, b = float(w["start"]), max(float(w["end"]), float(w["start"]) + 0.05)
                for i, u in enumerate(wu):
                    units.append(u)
                    times.append(a + (b - a) * i / len(wu))
            continue
        su = _units(sg["text"], lang)
        a, b = float(sg["start"]), float(sg["end"])
        for i, u in enumerate(su):
            units.append(u)
            times.append(a + (b - a) * i / max(1, len(su)))
    return units, times


# ------------------------------------------------------------------ locating lines in the transcript
def _semi_global(s_units, a_units, sim_cache, gap=-0.6):
    """Align the WHOLE line against any stretch of the ASR stream.

    Returns (end_score[m+1], start[m+1], matched[m+1]): for an alignment ending just before ASR
    index j, its score, the ASR index it starts at and how many line units matched positively."""
    n, m = len(s_units), len(a_units)
    sim = np.empty((n, m))
    for i, x in enumerate(s_units):
        row = sim_cache.get(x)
        if row is None:
            row = sim_cache[x] = np.array([unit_similarity(x, y) for y in a_units])
        sim[i] = row
    H = np.zeros(m + 1)          # row i-1
    S = np.arange(m + 1)         # start index of the alignment ending at column j
    M = np.zeros(m + 1, int)     # matched units
    for i in range(1, n + 1):
        Hn = np.empty(m + 1)
        Sn = np.empty(m + 1, int)
        Mn = np.empty(m + 1, int)
        Hn[0] = i * gap
        Sn[0] = 0
        Mn[0] = 0
        diag = H[:-1] + sim[i - 1]
        up = H[1:] + gap
        hit = sim[i - 1] > 0
        for j in range(1, m + 1):
            d, u, l = diag[j - 1], up[j - 1], Hn[j - 1] + gap
            if d >= u and d >= l:
                Hn[j], Sn[j], Mn[j] = d, S[j - 1], M[j - 1] + (1 if hit[j - 1] else 0)
            elif u >= l:
                Hn[j], Sn[j], Mn[j] = u, S[j], M[j]
            else:
                Hn[j], Sn[j], Mn[j] = l, Sn[j - 1], Mn[j - 1]
        H, S, M = Hn, Sn, Mn
    return H, S, M


def _occurrences(line_units, a_units, sim_cache, min_norm, min_match):
    """All places a line is heard: [(a_start, a_end_exclusive, norm_score, matched)], non-overlapping."""
    n = len(line_units)
    if n == 0 or not a_units:
        return []
    H, S, M = _semi_global(line_units, a_units, sim_cache)
    norm = H / (2.0 * n)
    cands = [(norm[j], j) for j in range(1, len(a_units) + 1) if norm[j] >= min_norm and M[j] >= min_match]
    cands.sort(reverse=True)
    kept = []
    for sc, j in cands:
        s = int(S[j])
        if any(min(e, j) - max(b, s) > 0.4 * min(e - b, j - s) for b, e, _, _ in kept):
            continue  # overlaps an occurrence we already keep (its local optimum)
        kept.append((s, j, float(sc), int(M[j])))
    kept.sort()
    return kept


def arrange_lines(lines, asr_units, lang, log=print, min_norm=0.45):
    """lines: [{"line", "section", "stanza"}] (text order); asr_units: normalised ASR unit stream.

    Returns (sung, dropped): sung = [{"line", "section", "stanza", "src": text index,
    "asr": (a_start, a_end) | None}] in the order they are heard (repeats included), dropped = text
    indices never heard."""
    n_lines = len(lines)
    units = [_units(l["line"], lang) for l in lines]
    sizes = [len(u) for u in units]
    sim_cache, occ_cache = {}, {}
    cands = []  # (a_start, a_end, value, line_idx, matched)
    for i, lu in enumerate(units):
        n = len(lu)
        if n < 4:
            continue  # too short to pin down on its own; placed between its neighbours later
        key = tuple(lu)
        if key not in occ_cache:
            min_match = max(3, int(np.ceil(0.5 * n)))
            thr = min_norm if n >= 6 else 0.6
            occ_cache[key] = _occurrences(lu, asr_units, sim_cache, thr, min_match)
        for s, e, sc, mt in occ_cache[key]:
            cands.append((s, e, sc * n, i, mt))
    if not cands:
        return [], list(range(n_lines))
    cands.sort()
    # best chain of non-overlapping occurrences through the recording; consecutive lines get a bonus
    K = len(cands)
    best = [0.0] * K
    prev = [-1] * K
    for k, (s, e, val, i, _) in enumerate(cands):
        b, p = 0.0, -1
        for q in range(k):
            s2, e2, _, i2, _ = cands[q]
            if e2 > s + 1:  # allow one unit of overlap (ASR segment boundaries are fuzzy)
                continue
            if i == i2 + 1:
                bonus = 2.0
            elif i > i2:
                bonus = 0.0
            elif lines[i]["stanza"] != lines[i2]["stanza"]:
                bonus = 0.5  # jumping back to another stanza (a repeat): normal, but not free
            else:
                bonus = -0.5
            if best[q] + bonus > b:
                b, p = best[q] + bonus, q
        best[k] = val + b
        prev[k] = p
    k = int(np.argmax(best))
    chain = []
    while k >= 0:
        chain.append(cands[k])
        k = prev[k]
    chain.reverse()
    seq = [{"src": i, "asr": (s, e)} for s, e, _, i, _ in chain]

    # ---- fill short / unheard lines into the gaps between anchored neighbours
    def need(idx):
        return sum(sizes[i] for i in idx)

    def room(a, b):
        return max(0, b - a)

    filled = []
    first = seq[0]
    lead = [i for i in range(first["src"]) if lines[i]["stanza"] == lines[first["src"]]["stanza"]]
    if lead and len(lead) <= 4 and room(0, first["asr"][0]) >= 0.4 * need(lead):
        filled += [{"src": i, "asr": None} for i in lead]
    for a, b in zip(seq, seq[1:] + [None]):
        filled.append(a)
        ia = a["src"]
        if b is None:
            tail = [i for i in range(ia + 1, n_lines) if lines[i]["stanza"] == lines[ia]["stanza"]]
            if tail and len(tail) <= 4 and room(a["asr"][1], len(asr_units)) >= 0.4 * need(tail):
                filled += [{"src": i, "asr": None} for i in tail]
            break
        ib = b["src"]
        gap_units = room(a["asr"][1], b["asr"][0])
        if ib > ia + 1:
            between = list(range(ia + 1, ib))
            if len(between) <= 4 and gap_units >= 0.4 * need(between):
                filled += [{"src": i, "asr": None} for i in between]
        elif ib <= ia:  # a jump back: finish a's stanza, then start b's stanza from its top
            tail = [i for i in range(ia + 1, n_lines) if lines[i]["stanza"] == lines[ia]["stanza"]]
            head = [i for i in range(ib) if lines[i]["stanza"] == lines[ib]["stanza"]]
            if len(tail) <= 3 and gap_units >= 0.4 * need(tail):
                filled += [{"src": i, "asr": None} for i in tail]
                gap_units -= need(tail)
            if len(head) <= 3 and gap_units >= 0.4 * need(head):
                filled += [{"src": i, "asr": None} for i in head]
    used = {f["src"] for f in filled}
    dropped = [i for i in range(n_lines) if i not in used]
    sung = [dict(lines[f["src"]], src=f["src"], asr=f["asr"]) for f in filled]
    return sung, dropped


def name_sections(stanzas, seq):
    """stanzas: list (index = stanza id) of {"name"}; seq: [(stanza_idx, ...)] occurrences in order."""
    counts = {}
    for k, *_ in seq:
        counts[k] = counts.get(k, 0) + 1
    names = {k: s["name"] for k, s in enumerate(stanzas) if s.get("name")}
    unnamed = [k for k in dict.fromkeys(k for k, *_ in seq) if k not in names]
    chorus = max(unnamed, key=lambda k: (counts[k], -unnamed.index(k))) if unnamed else None
    if chorus is not None and counts[chorus] < 2:
        chorus = None
    first_chorus = next((i for i, (k, *_) in enumerate(seq) if k == chorus), len(seq))
    v = b = 0
    for i, (k, *_) in enumerate(seq):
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


def label_sections(lines, sung):
    """Give every sung line a section name (user headers kept; the rest Verse/Chorus/Bridge) and an
    occurrence number `occ` (a stanza sung again starts a new occurrence)."""
    n_st = (max(l["stanza"] for l in lines) + 1) if lines else 0
    stanzas = [{"name": None} for _ in range(n_st)]
    for l in lines:
        if l["section"]:
            stanzas[l["stanza"]]["name"] = l["section"]
    seq = []
    for s in sung:
        if not seq or seq[-1][0] != s["stanza"] or s["src"] <= seq[-1][1]:
            seq.append([s["stanza"], s["src"]])
        else:
            seq[-1][1] = s["src"]
        s["occ"] = len(seq) - 1
    names = name_sections(stanzas, [tuple(x) for x in seq])
    for s in sung:
        s["section"] = names[s["stanza"]]
    return sung


def arrangement_report(lines, sung, dropped) -> list[str]:
    msgs = []
    order, last = [], None
    for s in sung:
        if s.get("occ") != last:
            order.append(s["section"])
            last = s.get("occ")
    msgs.append("sung order: " + " → ".join(order))
    if dropped:
        msgs.append("not heard in the recording (dropped): " + " | ".join(lines[i]["line"] for i in dropped))
    return msgs


def build_lyrics_txt(sung) -> str:
    out, last = [], None
    for s in sung:
        if s.get("occ") != last:
            if out:
                out.append("")
            out.append(f"[{s['section']}]")
            last = s.get("occ")
        out.append(s["line"])
    return "\n".join(out).strip() + "\n"


def arrange_lyrics(raw_text: str, asr_segments, lang: str = "auto", title: str | None = None, log=print):
    """Raw text + Whisper segments -> (lang, sung lines with sections and time spans, dropped text lines).

    sung[i]["time"] = (start, end) seconds of the ASR evidence, or None for a line placed between its
    neighbours (the aligner then uses the neighbours' bounds)."""
    lang, lines = clean_lyrics(raw_text, lang, title)
    if not lines:
        raise ValueError("沒有找到歌詞行（請確認貼上的文字含有歌詞）")
    units, times = asr_unit_stream(asr_segments, lang)
    sung, dropped = arrange_lines(lines, units, lang, log=log)
    if not sung:
        log("  could not locate any line in the recording; keeping the given order")
        sung = [dict(l, src=i, asr=None) for i, l in enumerate(lines)]
        dropped = []
    for s in sung:
        a = s.get("asr")
        s["time"] = (times[a[0]], times[min(a[1], len(times)) - 1]) if a and times else None
    label_sections(lines, sung)
    for m in arrangement_report(lines, sung, dropped):
        log("  " + m)
    return lang, sung, dropped


def prepare_lyrics(audio_path, raw_text: str, work_dir, device: str = "auto", lang: str = "auto",
                   asr_model: str = "large-v3", title: str | None = None, log=print) -> str:
    """Raw (possibly multilingual, unordered) lyrics -> lyrics.txt text in sung order.

    work_dir should be the analysis work dir (<out-dir>/<stem>_work) so the separated stems and
    the ASR transcript are cached and reused by analyze.py.
    """
    from .audio import pick_device
    from .separate import separate

    lang0, lines = clean_lyrics(raw_text, lang, title)
    if not lines:
        raise ValueError("沒有找到歌詞行（請確認貼上的文字含有歌詞）")
    log(f"  {len(lines)} lyric lines ({lang0}) after cleaning")
    device = pick_device(device)
    work_dir = Path(work_dir)
    vocals, _ = separate(Path(audio_path), work_dir, device=device, log=log)
    segs = cached_asr(vocals, work_dir, lang0, device, asr_model, log=log)
    _, sung, _ = arrange_lyrics(raw_text, segs, lang0, title, log=log)
    return build_lyrics_txt(sung)


ASR_CACHE_VERSION = 2  # 2: faster-whisper segments with word times


def cached_asr(vocals_path, work_dir, lang, device, asr_model="large-v3", log=print):
    """Whisper segments for the vocals, cached in work_dir/asr.json (shared by prepare_lyrics and analyze.py)."""
    from .align import run_asr
    from .audio import load_audio

    cache = Path(work_dir) / "asr.json"
    vp = Path(vocals_path)
    if cache.exists() and cache.stat().st_mtime > vp.stat().st_mtime:
        d = json.loads(cache.read_text(encoding="utf-8"))
        if d.get("model") == asr_model and d.get("lang") == lang and d.get("version") == ASR_CACHE_VERSION:
            log("  [cache] asr.json")
            return d["segments"]
    audio, _ = load_audio(vp, sr=16000)
    segs = run_asr(audio, lang, device, asr_model, log=log)
    cache.write_text(json.dumps({"version": ASR_CACHE_VERSION, "model": asr_model, "lang": lang, "segments": segs},
                                ensure_ascii=False), encoding="utf-8")
    return segs
