"""Unit tests for the melody transcription and the score writers (karastrum/melody.py, karastrum/score.py):
no model, a few seconds (one short synthetic wav goes through the real tracker for the cache test).

    python tests/melody_unit.py [-v]

- note-making pieces: tuning, semitone DP (vibrato, steps, glides, blips), merging, key prior, octave
  correction, grid choice, quantisation (late onsets, anticipations, crowding), beats / ticks;
- transcribe() end to end on a synthetic f0 track with known notes (scoops, vibrato, a melisma, a tie,
  an unvoiced word, an uncertain word, alignment errors);
- MusicXML: every (start, end) inside a measure splits into notatable values that add up; lead sheets
  with a pickup, an irregular bar, ties, triplets, melismas, low-confidence notes, slash chords, flat and
  minor keys have every measure's length right (own check; music21 parses them when installed - the
  test says SKIP when it is not);
- MIDI: format 1, the tempo map puts every note at its melody time (< 1 ms), pre-roll and pickups,
  time-signature changes, byte-identical output;
- melody.json: the input key, the cache, the failure reasons;
- every installed tracker (SwiftF0, FCPE, pYIN) on a two-note tone: 16 ms frames, pitch, voicing;
- the melody test songs' truth (tests/make_test_song.py --song melody --truth-only);
- piano score (M2): chord segments, the three left hands (registers, patterns, sevenths, sus, slash
  basses, N bars, spelling from the chord name), the right hand's octave, every measure of both staves
  (own check + music21: two staves, pitches of both hands), the piano MIDI's left-hand track.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from karastrum import melody as MEL  # noqa: E402
from karastrum import score as SC  # noqa: E402

VERBOSE = "-v" in sys.argv
fails = []
HOP = MEL.HOP


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and (VERBOSE or not cond) else ""))
    if not cond:
        fails.append(name)


def make_bars(n, bpm=90.0, start=1.0, ts=4, pickup=0, irregular=None, chords=None):
    """n regular bars of ts beats (bar `irregular` has 2 beats); a pickup bar of `pickup` beats first."""
    ibi = 60.0 / bpm
    t, bars = start, []
    sizes = ([pickup] if pickup else []) + [2 if irregular is not None and k == irregular else ts for k in range(n)]
    for k, nb in enumerate(sizes):
        bb = [round(t + i * ibi, 4) for i in range(nb)]
        t = t + nb * ibi
        b = {"index": k, "start": bb[0], "end": round(t, 4), "beats": bb, "bpm": bpm}
        if pickup and k == 0:
            b.update(pickup=True, beat_offset=ts - nb)
        elif nb != ts:
            b["irregular"] = True
        ch = (chords or ["C"])[k % len(chords or ["C"])]
        b["chord_changes"] = [{"at_beat": 0, "chord": ch}] if isinstance(ch, str) else \
            [{"at_beat": 0, "chord": c} if isinstance(c, str) else {"at_beat": c[0], "chord": c[1]} for c in ch]
        b["chord"] = b["chord_changes"][0]["chord"]
        bars.append(b)
    return bars


# ----------------------------------------------------------------------- pieces
x = 64.3 + 0.05 * np.random.default_rng(1).standard_normal(200)
check("tuning offset of a singer 30 cents sharp", abs(MEL.tuning_offset(x) - 0.3) < 0.02, f"{MEL.tuning_offset(x):.3f}")
check("tuning offset wraps (frames at +-0.5)", abs(abs(MEL.tuning_offset(np.r_[np.full(50, 64.49), np.full(50, 63.51)])) - 0.5) < 0.02)
check("median filter keeps the length", len(MEL.median_filter(np.arange(10.0))) == 10)

D_MAJOR = MEL.key_scale("D")
check("key scale D major", D_MAJOR == {2, 4, 6, 7, 9, 11, 1})
check("key scale B minor has the raised 7th", MEL.key_scale("Bm") == {11, 1, 2, 4, 6, 7, 9, 10})


def word_states(xs, scale=D_MAJOR, min_frames=6):
    st = MEL.segment_states(np.asarray(xs, float), scale)
    segs, sts = [], []
    for i, s in enumerate(st):
        if i == 0 or s != st[i - 1]:
            segs.append([i, i + 1])
            sts.append(int(s))
        else:
            segs[-1][1] = i + 1
    return MEL.merge_segments(segs, sts, min_frames, MEL.MAX_NOTES_PER_WORD)


tt = np.arange(int(1.2 / HOP)) * HOP
seg, sts = word_states(66 + 0.35 * np.sin(2 * np.pi * 5.5 * tt))
check("vibrato +-35 cents stays one note", sts == [66], str(sts))
seg, sts = word_states(np.r_[np.full(25, 64.1), np.full(25, 61.9)])
check("a step E -> D inside a word is two notes", sts == [64, 62], str(sts))
glide = np.r_[np.full(25, 64.0), np.linspace(64, 62, 4), np.full(25, 62.0)]
seg, sts = word_states(glide)
check("a glide between two notes adds no note", sts == [64, 62], str(sts))
seg, sts = word_states(np.r_[np.full(20, 64.0), np.full(3, 76.0), np.full(20, 64.0)])
check("a 3-frame octave blip is no note", sts == [64], str(sts))
seg, sts = word_states(np.r_[np.full(12, 64.0), np.full(12, 66.0), np.full(12, 67.0), np.full(12, 69.0)])
check("at most 3 notes per word", len(sts) == 3, str(sts))
seg, sts = word_states(np.r_[np.full(30, 64.0), np.full(3, 66.0)], min_frames=6)
check("a second note shorter than the minimum is merged", sts == [64], str(sts))
check("key prior: 65.3 in D major stays F (evidence wins)", MEL.choose_pitch(65.3, D_MAJOR) == 65)
check("key prior: 65.4 in D major becomes F#", MEL.choose_pitch(65.4, D_MAJOR) == 66)
check("no key: plain rounding", MEL.choose_pitch(65.4, None) == 65 and MEL.choose_pitch(65.6, None) == 66)
check("chord-tone bonus tips a borderline note", MEL.choose_pitch(66.55, None, {2, 6, 9}) == 66
      and MEL.choose_pitch(66.55, None) == 67)

check("octave: a lone note an octave up comes down", MEL.octave_fix([66, 67, 81, 69, 67], 67) == [66, 67, 69, 69, 67])
check("octave: a real leap to a held note is kept", MEL.octave_fix([62, 74, 74, 74], 70) == [62, 74, 74, 74])
check("octave: a line far below the singer's range moves up", MEL.octave_fix([45, 47, 45], 66) == [57, 59, 57])
check("octave: an ordinary line is untouched", MEL.octave_fix([62, 64, 66, 67, 69, 71], 66) == [62, 64, 66, 67, 69, 71])

bars90 = make_bars(4, bpm=90)
B = MEL.Beats(bars90)
check("beats: tick -> time -> tick", all(abs(B.tick(B.time(k)) - k) < 1e-6 for k in (0, 5, 12, 47, 100)))
check("beats: position of a tick", B.pos(12 * 5 + 6) == (1, 18))
bp = make_bars(2, pickup=1)
Bp = MEL.Beats(bp)
check("beats: a pickup bar counts its ticks from the full bar (grid.py numbering)", Bp.pos(0) == (0, 36) and Bp.pos(12) == (1, 0))

ibi = 60 / 90
on8 = [bars90[1]["beats"][0] + 0.06, bars90[1]["beats"][0] + ibi / 2 + 0.05, bars90[1]["beats"][1] - 0.04]
check("grid: 90 BPM -> 16ths", MEL.line_grid(on8, B, {}) == 16)
bars120 = make_bars(4, bpm=120)
B120 = MEL.Beats(bars120)
b0 = bars120[1]["beats"]
check("grid: 120 BPM, eighth onsets -> 8ths", MEL.line_grid([b0[0], b0[0] + 0.25, b0[1], b0[2] + 0.25], B120, {}) == 8)
check("grid: 120 BPM, clear 16th onsets -> 16ths",
      MEL.line_grid([b0[0], b0[0] + 0.125, b0[1] + 0.375, b0[2], b0[3] + 0.125], B120, {}) == 16)
check("grid: the strum analysis found triplets -> 12", MEL.line_grid(on8, B, {"strum_analysis": {"grid": 12}}) == 12)

q = MEL.quantize_line(on8, 16, B)
check("quantise: onsets 40-60 ms off land on their 8th / beat", q == [48, 54, 60], str(q))
ant = [bars90[1]["beats"][3] + ibi / 2 + 0.02, bars90[2]["beats"][0] + 0.5 * ibi]
q = MEL.quantize_line(ant, 8, B)
check("quantise: an anticipation (the 'and' of 4) is not pulled onto the beat", q == [90, 102], str(q))
crowd = [bars90[1]["beats"][0] + 0.01, bars90[1]["beats"][0] + 0.03, bars90[1]["beats"][0] + 0.05]
q = MEL.quantize_line(crowd, 16, B)
check("quantise: three onsets in one slot get three increasing slots", q == sorted(set(q)) and len(q) == 3, str(q))
q = MEL.quantize_line([bars90[0]["beats"][0]], 8, B, min_tick=24)
check("quantise: never before the previous line", q[0] >= 24, str(q))

# syllable onsets: words the aligner squeezed against their neighbour go back to the voicing onsets
strong = lambda t: (t, "voicing", True)  # noqa: E731
weak = lambda t: (t, "voicing", False)  # noqa: E731
a = MEL.assign_onsets([0.0, 1.0, 1.05, 1.1], [False] * 4, [strong(0.0), strong(0.4), strong(0.75), strong(1.1)])
check("onsets: squeezed words (aligner 300-650 ms late) take the clear voicing onsets", a == [0, 1, 2, 3], str(a))
a = MEL.assign_onsets([0.0, 0.35, 0.7], [False] * 3, [strong(0.0), weak(0.72), weak(0.80)])
check("onsets: a word without any onset keeps its aligned time, the next takes its own", a == [0, None, 1], str(a))
a = MEL.assign_onsets([0.0, 0.5], [False] * 2, [strong(0.02), (0.3, "pitch", False), strong(0.52)])
check("onsets: a melisma's pitch step is left alone", a == [0, 2], str(a))
check("onsets: no candidates -> nothing assigned", MEL.assign_onsets([0.0, 0.5], [False, False], []) == [None, None])
fo = MEL.fold_octaves(np.r_[np.full(20, 69.0), np.full(9, 81.0), np.full(10, 69.1)])
check("octave folding: a run of octave-up frames inside a word folds back", np.allclose(fo[20:29], 69.0), str(fo[18:31]))


# ----------------------------------------------------------------------- transcribe() on a synthetic f0 track
def synth_track(bars, words, gaps=0.05, seed=3, octave_blip=None, tune=0.0):
    """f0 frames for words [(text, [(midi, start tick, length ticks)])] on the bars: scoop, vibrato,
    an unvoiced gap of `gaps` s before every word; words with no notes are unvoiced."""
    rng = np.random.default_rng(seed)
    Bx = MEL.Beats(bars)
    T = Bx.t[-1] + 1.0
    t = np.arange(int(T / HOP)) * HOP
    hz, conf = np.zeros(len(t)), np.zeros(len(t))
    for wi, (_, notes) in enumerate(words):
        if not notes:
            continue
        w0 = Bx.time(notes[0][1])
        for j, (m, a, ln) in enumerate(notes):
            s, e = Bx.time(a), Bx.time(a + ln)
            if j == len(notes) - 1:
                e -= gaps
            k = (t >= s) & (t < e)
            r = t[k] - s
            mm = m + tune + 0.3 * np.sin(2 * np.pi * 5.5 * r) * (r > 0.25) + 0.02 * rng.standard_normal(k.sum())
            if j == 0:
                mm -= 0.7 * np.exp(-(t[k] - w0) / 0.045)
            hz[k] = 440 * 2 ** ((mm - 69) / 12)
            conf[k] = 0.9
    if octave_blip is not None:
        k = (t >= octave_blip) & (t < octave_blip + 0.05)
        hz[k] *= 2
    return MEL.F0(t, hz, conf, np.where(conf > 0, -20.0, -80.0), "synthetic", "0")


def make_tl(bars, words, key="D", jitter=None, uncertain=()):
    Bx = MEL.Beats(bars)
    ws = []
    for wi, (text, notes) in enumerate(words):
        s = Bx.time(notes[0][1]) if notes else Bx.time(words[wi - 1][1][-1][1] + words[wi - 1][1][-1][2])
        e = Bx.time(notes[-1][1] + notes[-1][2]) if notes else s + 0.3
        if jitter:
            s += jitter[wi % len(jitter)]
        ws.append({"text": text, "start": round(s, 3), "end": round(e, 3), "uncertain": wi in uncertain})
    return {"version": 1, "title": "unit", "time_signature": 4, "tempo": 90, "key": key, "bars": bars,
            "sections": [{"name": "Verse", "label": "Verse", "start": bars[0]["start"], "end": bars[-1]["end"]}],
            "lyrics": [{"line": "".join(w[0] for w in words), "section": "Verse", "uncertain": False, "words": ws}]}


# D major, 90 BPM; ticks: 12 per beat. A melisma (路: E -> D), a note tied over the bar line (長),
# a 16th pickup (的), a dotted rhythm.
bars = make_bars(4, bpm=90, chords=["D", "G", ["A", (2, "Bm")], "D"])
W = [("清", [(66, 0, 6)]), ("晨", [(66, 6, 6)]), ("的", [(64, 12, 9)]), ("風", [(62, 21, 3)]),
     ("吹", [(64, 24, 12)]), ("過", [(66, 36, 6)]), ("路", [(64, 48, 12), (62, 60, 12)]),
     ("長", [(69, 84, 24)]), ("啊", [(71, 108, 12)])]
tl = make_tl(bars, W)
f0 = synth_track(bars, W)
res = MEL.transcribe(tl, f0, log=lambda *a: None)
got = [(n["text"], n["pitch"], n["tick"], n["len"]) for n in res["notes"]]
want = [(t, m, a, ln) if j == 0 else ("", m, a, ln) for t, ns in W for j, (m, a, ln) in enumerate(ns)]
check("transcribe: pitches, onsets and lengths of every note", got == want,
      "\n  got  " + str(got) + "\n  want " + str(want))
check("transcribe: tuning ~0, nothing low / guessed", abs(res["tuning_cents"]) < 5 and res["stats"]["low"] == 0
      and res["stats"]["guessed"] == 0, str(res["stats"]))
check("transcribe: 90 BPM line uses 16ths", res["lines"][0]["grid"] == 16)
check("transcribe: notes carry bar / at / t0 / t1", all(k in res["notes"][0] for k in ("bar", "at", "t0", "t1", "end_bar")))

jit = [0.06, -0.05, 0.03, -0.07, 0.08, -0.04, 0.05, -0.06, 0.07]
res_j = MEL.transcribe(make_tl(bars, W, jitter=jit), f0, log=lambda *a: None)
got_j = [(n["text"], n["pitch"], n["tick"]) for n in res_j["notes"]]
check("transcribe: word starts 40-80 ms off (alignment) give the same onsets", got_j == [g[:3] for g in want],
      str(got_j))
res_t = MEL.transcribe(tl, synth_track(bars, W, tune=0.35), log=lambda *a: None)
check("transcribe: a singer 35 cents sharp is still read on the right semitones",
      [n["pitch"] for n in res_t["notes"]] == [n["pitch"] for n in res["notes"]] and abs(res_t["tuning_cents"] - 35) < 6,
      f"{res_t['tuning_cents']}")
res_o = MEL.transcribe(tl, synth_track(bars, W, octave_blip=MEL.Beats(bars).time(30)), log=lambda *a: None)
check("transcribe: a 50 ms octave jump of the tracker changes nothing", [n["pitch"] for n in res_o["notes"]] ==
      [n["pitch"] for n in res["notes"]])
W2 = W[:4] + [("吹", [])] + W[5:]
res_g = MEL.transcribe(make_tl(bars, W2, uncertain=(5,)), synth_track(bars, W2), log=lambda *a: None)
gn = {n["wi"]: n for n in res_g["notes"] if n["first"]}
check("transcribe: an unvoiced word gets a guessed, low note", 4 in gn and gn[4]["low"] and res_g["stats"]["guessed"] == 1,
      str(res_g["stats"]))
check("transcribe: an uncertain word's note has half the confidence", gn[5]["conf"] <= 0.5 * gn[1]["conf"] + 0.01,
      f"{gn[5]['conf']} vs {gn[1]['conf']}")
try:
    MEL.transcribe(dict(tl, lyrics=[]), f0)
    check("transcribe: no lyrics -> MelodyUnavailable(no_lyrics)", False)
except MEL.MelodyUnavailable as e:
    check("transcribe: no lyrics -> MelodyUnavailable(no_lyrics)", e.reason == "no_lyrics")

# ----------------------------------------------------------------------- MusicXML
bad = []
for s in range(48):
    for e in range(s + 1, 49):
        p = SC.split_durations(s, e)
        if sum(x for _, x in p) != e - s or any(v not in SC._TYPES for _, v in p) or \
                any(a + v != b for (a, v), (b, _) in zip(p, p[1:])) or p[0][0] != s:
            bad.append((s, e, p))
check("split_durations: every [s, e) in a 4/4 measure is notatable and adds up", not bad, str(bad[:3]))
check("split_durations: a dotted quarter on the beat, a syncopated 8th + quarter",
      SC.split_durations(0, 18) == [(0, 18)] and SC.split_durations(6, 24) == [(6, 6), (12, 12)])
check("split_durations: triplet eighths", SC.split_durations(0, 4) == [(0, 4)] and SC.split_durations(4, 12) == [(4, 8)])
fk = {"D": 2, "Bb": -2, "F#m": 3, "Ebm": -6, "Gb": -6, "F#": 6, "C#m": 4, "A": 3, "Em": 1, "Dm": -1, "C": 0, "Db": -5}
check("key_fifths", all(SC.key_fifths(k)[0] == v for k, v in fk.items()) and SC.key_fifths("Am") == (0, "minor"),
      str({k: SC.key_fifths(k) for k in fk}))

try:
    import music21  # noqa: F401
    HAVE_M21 = True
except ImportError:
    HAVE_M21 = False
    print("SKIP music21 checks: music21 is not installed (only the own divisions check runs)")


def m21_measures(xml):
    import music21

    s = music21.converter.parse(xml, format="musicxml")
    p = s.parts[0]
    ms = list(p.getElementsByClass("Measure"))
    return s, p, ms


def check_score(name, tl_, mel, n_words, extra=None):
    xml = SC.lead_sheet(tl_, mel)
    probs = SC.check_measures(xml, tl_)
    check(f"{name}: every measure's divisions = its bar (own check)", not probs, "; ".join(probs[:4]))
    import xml.etree.ElementTree as ET

    root = ET.fromstring(xml.encode("utf-8"))
    check(f"{name}: well-formed MusicXML 4.0 partwise with DOCTYPE", root.tag == "score-partwise"
          and root.get("version") == "4.0" and "<!DOCTYPE score-partwise" in xml)
    if HAVE_M21:
        s, p, ms = m21_measures(xml)
        bars_ = SC.measures(tl_)
        lens = [float(sum(n.duration.quarterLength for n in m.notesAndRests)) for m in ms]
        check(f"{name}: music21 reads {len(bars_)} measures of the right lengths",
              len(ms) == len(bars_) and all(abs(a - b["beats"]) < 1e-9 for a, b in zip(lens, bars_)),
              f"{lens} vs {[b['beats'] for b in bars_]}")
        heads = [n for n in p.recurse().getElementsByClass("Note") if not (n.tie and n.tie.type in ("stop", "continue"))]
        check(f"{name}: music21 sees every note once (ties joined) with its pitch",
              [n.pitch.midi for n in heads] == [n["pitch"] for n in mel["notes"]],
              f"{[n.pitch.midi for n in heads]}")
        lyr = [n.lyric for n in p.recurse().getElementsByClass("Note") if n.lyric]
        check(f"{name}: one lyric per word", len(lyr) == n_words, f"{len(lyr)} vs {n_words}: {lyr}")
        if extra:
            extra(s, p, xml)
    return xml


xml = check_score("lead sheet (transcribed)", tl, res, len(W))
check("lead sheet: chord symbols incl. the half-bar change", xml.count("<harmony") == 5, str(xml.count("<harmony")))
check("lead sheet: the melisma is slurred with a lyric extender", 'slur type="start"' in xml and 'extend type="stop"' in xml)
check("lead sheet: the tie over the bar line", xml.count('<tie type="start"/>') >= 1 and xml.count('<tied type="stop"/>') >= 1)


def hand_mel(bars_, notes, ts=4):
    """melody.json-like notes from [(text, pitch, tick, len, low)]."""
    Bx = MEL.Beats(bars_)
    out, wi = [], -1
    for text, pitch, tick, ln, *low in notes:
        low = bool(low and low[0])
        if text:
            wi += 1
        bar, at = Bx.pos(tick)
        eb, ea = Bx.pos(tick + ln)
        out.append({"li": 0, "wi": wi, "text": text, "first": bool(text), "pitch": pitch, "bar": bar, "at": at,
                    "tick": tick, "len": ln, "end_bar": eb, "end_at": ea, "t0": Bx.time(tick), "t1": Bx.time(tick + ln),
                    "conf": 0.2 if low else 0.9, "low": low})
    return {"notes": out}


# pickup (1 beat), an irregular 2-beat bar, triplets, a tie over two bar lines, a low-confidence note,
# slash chords, Bb major
bars_h = make_bars(4, bpm=76, pickup=1, irregular=2,
                   chords=["F", "Bb", ["Gm", (1, "F/A")], "Eb/G", "Bb"])
mel_h = hand_mel(bars_h, [("a", 65, 0, 6), ("b", 67, 6, 6),                          # pickup: two 8ths
                          ("c", 70, 12, 4), ("d", 72, 16, 4), ("e", 74, 20, 4),      # triplet 8ths
                          ("f", 72, 24, 8), ("g", 70, 32, 4),                        # triplet quarter + 8th
                          ("h", 69, 36, 24, True),                                   # half note, low conf
                          ("i", 67, 60, 3), ("j", 65, 63, 9),                        # 16th + dotted 8th
                          ("k", 70, 72, 48), ("", 69, 120, 24)])   # tied into the 2-beat bar, melisma tied on
tl_h = {"title": "Bb & <test>", "time_signature": 4, "tempo": 76, "key": "Bb", "bars": bars_h,
        "sections": [{"name": "Verse", "start": bars_h[0]["start"], "end": bars_h[-1]["end"]}]}


def extra_h(s, p, xml):
    import music21

    ks = p.recurse().getElementsByClass("KeySignature")
    check("hand score: Bb major key signature", ks and ks[0].sharps == -2)
    tsigs = [t.ratioString for t in p.recurse().getElementsByClass("TimeSignature")]
    check("hand score: 4/4, then 2/4 for the irregular bar, then 4/4 again", tsigs == ["4/4", "2/4", "4/4"], str(tsigs))
    m0 = p.getElementsByClass("Measure")[0]
    check("hand score: the pickup is an implicit measure 0", m0.number == 0)
    trip = [n for n in p.recurse().getElementsByClass("Note") if n.duration.tuplets]
    check("hand score: triplets read as tuplets", len(trip) == 5, str(len(trip)))
    hs = [h.figure for h in p.recurse().getElementsByClass(music21.harmony.ChordSymbol)]
    check("hand score: chord symbols with slash bass (music21 spells flats with -)", hs == ["F", "B-", "Gm", "F/A", "E-/G", "B-"], str(hs))


xml_h = check_score("hand score", tl_h, mel_h, 11, extra_h)
check("hand score: the low-confidence note is grey", f'color="{SC.LOW_COLOR}"' in xml_h)
check("hand score: the title is escaped", "Bb &amp; &lt;test&gt;" in xml_h)
check("lead sheet is deterministic", SC.lead_sheet(tl_h, mel_h) == xml_h)
xml_low = SC.lead_sheet(tl_h, mel_h, transpose=-15)
check("a low voice gets the treble 8vb clef", "<clef-octave-change>-1</clef-octave-change>" in xml_low)
check("no lyrics / no chords options", "<lyric" not in SC.lead_sheet(tl_h, mel_h, lyrics=False)
      and "<harmony" not in SC.lead_sheet(tl_h, mel_h, chords=False))
# (the piano score of M2 is tested at the end of the file)

# ----------------------------------------------------------------------- MIDI
for name, tl_, mel in (("transcribed", tl, res), ("hand (pickup, 2/4 bar)", tl_h, mel_h)):
    data = SC.midi_file(tl_, mel)
    rd = SC.read_midi(data)
    ns = [n for n in rd["notes"] if n[0] == 1]
    on_err = max(abs(a[1] - b["t0"]) for a, b in zip(ns, mel["notes"]))
    off_err = max(abs(a[2] - b["t1"]) for a, b in zip(ns, mel["notes"]))
    check(f"MIDI {name}: format 1, PPQ 480, every note at its melody time (< 1 ms)",
          rd["format"] == 1 and rd["ppq"] == 480 and len(ns) == len(mel["notes"]) and on_err < 1e-3 and off_err < 1e-3,
          f"on {1000 * on_err:.3f} ms off {1000 * off_err:.3f} ms, {len(ns)} notes")
    check(f"MIDI {name}: pitches and lyrics", [n[3] for n in ns] == [n["pitch"] for n in mel["notes"]]
          and len(rd["lyrics"]) == sum(1 for n in mel["notes"] if n["text"]))
    n_pre, pre_s = SC.preroll(tl_)
    check(f"MIDI {name}: tempo per beat after the pre-roll, pre-roll = first beat",
          len(rd["tempos"]) == n_pre + MEL.Beats(tl_["bars"]).n and abs(n_pre * pre_s - tl_["bars"][0]["beats"][0]) < 1e-6)
    check(f"MIDI {name}: byte-identical when made again", SC.midi_file(tl_, mel) == data)
n_pre, _ = SC.preroll(tl_h)
check("MIDI: a 1-beat pickup -> pre-roll of whole bars + 3 beats", n_pre % 4 == 3, str(n_pre))
data = SC.midi_file(tl_h, mel_h)
check("MIDI: time signature 2/4 for the irregular bar and back to 4/4",
      data.count(bytes([0xFF, 0x58, 4, 2, 2])) == 1 and data.count(bytes([0xFF, 0x58, 4, 4, 2])) == 2)

# ----------------------------------------------------------------------- melody.json, cache, failures
k1 = MEL.input_key(tl, "f0", MEL.Params())
tl2 = json.loads(json.dumps(tl))
tl2["title"] = "other"
check("input key ignores the title", MEL.input_key(tl2, "f0", MEL.Params()) == k1)
tl2["lyrics"][0]["words"][3]["start"] += 0.01
check("input key changes with a word time", MEL.input_key(tl2, "f0", MEL.Params()) != k1)
tl3 = json.loads(json.dumps(tl))
tl3["bars"][2]["chord_changes"][0]["chord"] = "E"
check("input key changes with a chord (key prior / chord tones)", MEL.input_key(tl3, "f0", MEL.Params()) != k1)

try:
    import soundfile as sf

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        song = td / "unit"
        (song / "unit_work").mkdir(parents=True)
        try:
            MEL.ensure_melody(song, log=lambda *a: None)
            check("ensure_melody: no timeline -> no_timeline", False)
        except MEL.MelodyUnavailable as e:
            check("ensure_melody: no timeline -> no_timeline", e.reason == "no_timeline")
        (song / "unit.timeline.json").write_text(json.dumps(tl, ensure_ascii=False), encoding="utf-8")
        try:
            MEL.ensure_melody(song, log=lambda *a: None)
            check("ensure_melody: no vocals.wav -> no_vocals", False)
        except MEL.MelodyUnavailable as e:
            check("ensure_melody: no vocals.wav -> no_vocals", e.reason == "no_vocals")
        sr = 16000
        tt = np.arange(int((bars[-1]["end"] + 1) * sr)) / sr
        fr = np.interp(tt, f0.t, f0.hz)
        y = 0.3 * np.sin(2 * np.pi * np.cumsum(fr) / sr) * (fr > 0)
        y = y + 0.15 * np.sin(4 * np.pi * np.cumsum(fr) / sr) * (fr > 0)
        sf.write(str(song / "unit_work" / "vocals.wav"), y.astype(np.float32), sr)
        logs = []
        m1 = MEL.ensure_melody(song, log=logs.append)
        check("ensure_melody on a synthetic wav (real tracker): the notes", [(n["pitch"], n["tick"]) for n in m1["notes"]]
              == [(m, a) for _, ns in W for m, a, _ in ns], str([(n["pitch"], n["tick"]) for n in m1["notes"]]))
        check("ensure_melody writes <slug>.melody.json and _work/f0.npz", (song / "unit.melody.json").is_file()
              and (song / "unit_work" / "f0.npz").is_file())
        logs2 = []
        m2 = MEL.ensure_melody(song, log=logs2.append)
        check("ensure_melody: second call is a cache hit", any("[cache] unit.melody.json" in s for s in logs2) and m2 == json.loads(
            (song / "unit.melody.json").read_text(encoding="utf-8")))
        tl4 = json.loads(json.dumps(tl))
        tl4["lyrics"][0]["words"][0]["start"] += 0.02
        (song / "unit.timeline.json").write_text(json.dumps(tl4, ensure_ascii=False), encoding="utf-8")
        logs3 = []
        MEL.ensure_melody(song, log=logs3.append)
        check("ensure_melody: a changed timeline remakes the melody, the f0 comes from the cache",
              not any("[cache] unit.melody.json" in s for s in logs3) and any("[cache] f0.npz" in s for s in logs3), str(logs3))
        rc = MEL.main([str(song), "--out-dir", str(td / "out")])
        check("CLI writes .melody.musicxml and .melody.mid", rc == 0 and (td / "out" / "unit.melody.musicxml").is_file()
              and (td / "out" / "unit.melody.mid").is_file())
        import os as _os

        st = (song / "unit_work" / "vocals.wav").stat()
        _os.utime(song / "unit_work" / "vocals.wav", ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
        logs4 = []
        try:
            MEL.ensure_melody(song, log=logs4.append)
            ok4 = not any("[cache]" in s for s in logs4)
        except Exception as e:  # noqa: BLE001
            ok4, logs4 = False, [f"{type(e).__name__}: {e}"]
        check("ensure_melody: new vocals (re-analysis) replace the cached f0.npz (Windows: file closed first)", ok4, str(logs4))
except MEL.MelodyUnavailable as e:
    print(f"SKIP tracker tests: {e}")

# every installed tracker reads a plain sung-like tone (harmonics, two notes with a gap) on the 16 ms grid
sr = 16000
tt = np.arange(int(2.0 * sr)) / sr
fr = np.where(tt < 0.9, 220.0, np.where(tt < 1.1, 0.0, 330.0))
ph = 2 * np.pi * np.cumsum(fr) / sr
tone = (0.3 * np.sin(ph) + 0.15 * np.sin(2 * ph) + 0.08 * np.sin(3 * ph)) * (fr > 0)
tone = (tone + 1e-4 * np.random.default_rng(5).standard_normal(len(tt))).astype(np.float32)
for trk in ("swiftf0", "fcpe", "pyin"):
    if not MEL.tracker_version(trk):
        print(f"SKIP tracker {trk}: not installed")
        continue
    f = MEL.track_array(tone, trk)
    v, m = f.voiced(), f.midi()
    a = (f.t > 0.2) & (f.t < 0.8)
    b = (f.t > 1.3) & (f.t < 1.9)
    gap = (f.t > 0.95) & (f.t < 1.05)
    check(f"tracker {trk}: 16 ms frames, A3 then E4, unvoiced gap",
          abs(f.t[1] - f.t[0] - MEL.HOP) < 1e-9 and v[a].mean() > 0.9 and v[b].mean() > 0.9 and v[gap].mean() < 0.5
          and abs(np.median(m[a & v]) - 57) < 0.3 and abs(np.median(m[b & v]) - 64.02) < 0.3,
          f"voiced {v[a].mean():.2f}/{v[b].mean():.2f}/{v[gap].mean():.2f}, midi {np.median(m[a & v]):.2f}/{np.median(m[b & v]):.2f}")

# ----------------------------------------------------------------------- melody test songs (truth only)
import make_test_song as M  # noqa: E402

with tempfile.TemporaryDirectory() as td:
    tr = {}
    for nm in M.MELODY_SONGS:
        p = M.make_melody_song(nm, td, truth_only=True, log=lambda *a: None)
        tr[nm] = json.loads(Path(p).read_text(encoding="utf-8"))
    again = M.make_melody_song("melody_l1", Path(td) / "again", truth_only=True, log=lambda *a: None)
    check("melody songs: truth is reproducible", again.read_bytes() == (Path(td) / "melody_l1.truth.json").read_bytes())
t1 = tr["melody_l1"]
ok, prev = True, -1
for c in t1["melody"]:
    for n in c["notes"]:
        g = n["bar"] * 16 + n["slot"]
        ok &= g > prev and 0 <= n["slot"] < 16 and n["dur"] >= 1
        prev = g + n["dur"] - 1
check("melody songs: notes in order, never overlapping", ok)
check("melody songs: 53 characters, 59 notes, melismas of 2 and 3", len(t1["melody"]) == 53
      and sum(len(c["notes"]) for c in t1["melody"]) == 59 and max(len(c["notes"]) for c in t1["melody"]) == 3)
check("melody songs: the three M-L2 variants share one performance",
      tr["melody_l2"]["melody"] == tr["melody_l2_rev"]["melody"] == tr["melody_l2_harm"]["melody"]
      and tr["melody_l2"]["beats"] == tr["melody_l2_harm"]["beats"])
check("melody songs: the low voice is an octave down", [n["midi"] for c in tr["melody_l1_low"]["melody"] for n in c["notes"]]
      == [n["midi"] - 12 for c in t1["melody"] for n in c["notes"]])
check("melody songs: words are the lyric lines' characters", all(
    "".join(w["text"] for w in ln["words"]) == ln["line"] for ln in t1["lyrics"]))

# ----------------------------------------------------------------------- piano score (M2)
check("chord_segments: pickup, a chord changing on beat 2, a 2-beat bar", SC.chord_segments(tl_h) == [
    (0, 0, 12, "F"), (1, 0, 48, "Bb"), (2, 0, 12, "Gm"), (2, 12, 48, "F/A"), (3, 0, 24, "Eb/G"), (4, 0, 48, "Bb")],
    str(SC.chord_segments(tl_h)))
bars_c = make_bars(3, bpm=80, chords=[["C", (2, "C")], [(2, "G")], "N"])
check("chord_segments: a bar without a chord on beat 1 continues the last one; repeats merge; N is None",
      SC.chord_segments({"bars": bars_c}) == [(0, 0, 48, "C"), (1, 0, 24, "C"), (1, 24, 48, "G"), (2, 0, 48, None)],
      str(SC.chord_segments({"bars": bars_c})))


def lh_in_bars(tl_, lh):
    ms_ = SC.measures(tl_)
    prev = 0
    for ev in lh:
        m = ms_[ev["bar"]]
        if not (m["tick0"] <= ev["tick"] and ev["tick"] + ev["len"] <= m["tick0"] + m["beats"] * 12 and ev["tick"] >= prev
                and ev["len"] > 0 and ev["pitches"] == sorted(ev["pitches"]) and len(ev["spell"]) == len(ev["pitches"])):
            return False
        prev = ev["tick"] + ev["len"]
    return True


def spelled_midi(sp):
    nat = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
    return (sp[2] + 1) * 12 + nat[sp[0]] + sp[1]


# sevenths, sus, a slash chord, an N bar, a key with sharps
bars_7 = make_bars(5, bpm=96, chords=["G7", ["Cmaj7", (2, "Am7")], "Dsus4", "N", "D/F#"])
tl_7 = {"title": "sevenths", "time_signature": 4, "tempo": 96, "key": "G", "bars": bars_7}
mel_7 = hand_mel(bars_7, [("a", 67, 0, 24), ("b", 71, 24, 24), ("c", 74, 48, 48), ("d", 72, 96, 24, True),
                          ("e", 71, 120, 12), ("f", 69, 132, 12), ("g", 67, 192, 48)])
for name, tl_, mel in (("transcribed", tl, res), ("hand (Bb, pickup, 2/4 bar)", tl_h, mel_h), ("sevenths / sus / N", tl_7, mel_7)):
    for d in SC.DIFFICULTIES:
        lh = SC.left_hand(tl_, d)
        check(f"left hand {d} / {name}: events inside their bars, in order, spelled", lh and lh_in_bars(tl_, lh))
        check(f"left hand {d} / {name}: every spelling is the right pitch",
              all(spelled_midi(sp) == p for ev in lh for p, sp in zip(ev["pitches"], ev["spell"])))
        xml = SC.piano_score(tl_, mel, difficulty=d)
        probs = SC.check_measures(xml, tl_)
        check(f"piano score {d} / {name}: every measure of both staves adds up (own check)", not probs, "; ".join(probs[:3]))
        if HAVE_M21:
            import music21

            s = music21.converter.parse(xml, format="musicxml")
            ps = list(s.parts)
            bars_ = SC.measures(tl_)
            ok = len(ps) == 2
            for p in ps:
                ms_ = list(p.getElementsByClass("Measure"))
                ok &= len(ms_) == len(bars_) and all(abs(float(sum(n.duration.quarterLength for n in m.notesAndRests)) - b["beats"]) < 1e-9
                                                     for m, b in zip(ms_, bars_))
            check(f"piano score {d} / {name}: music21 reads two staves, every measure the length of its bar", ok)
            shift = SC.rh_octave_shift(mel)
            heads = [n for n in ps[0].recurse().getElementsByClass("Note") if not (n.tie and n.tie.type in ("stop", "continue"))]
            check(f"piano score {d} / {name}: right hand = the melody (+ its octave)",
                  [n.pitch.midi for n in heads] == [n["pitch"] + shift for n in sorted(mel["notes"], key=lambda n: n["tick"])])
            got_lh = []
            for el in ps[1].recurse().notes:
                if el.tie and el.tie.type in ("stop", "continue"):
                    continue
                got_lh.append(sorted(p.midi for p in el.pitches))
            check(f"piano score {d} / {name}: left hand = left_hand() (chords, ties joined)", got_lh == [ev["pitches"] for ev in lh],
                  f"{got_lh[:6]} vs {[ev['pitches'] for ev in lh][:6]}")
            clefs = [c.sign for c in ps[1].recurse().getElementsByClass("Clef")]
            check(f"piano score {d} / {name}: bass clef on the left hand", clefs[:1] == ["F"], str(clefs))

lh_e = SC.left_hand(tl_h, "easy")
check("left hand easy: one root / slash bass per chord, A1..G#2, whole bar or chord length",
      [(ev["pitches"], ev["len"]) for ev in lh_e] == [([41], 12), ([34], 48), ([43], 12), ([33], 36), ([43], 24), ([34], 48)],
      str([(ev["pitches"], ev["len"]) for ev in lh_e]))
check("left hand: spelled from the chord name (Bb1 in Bb major, the slash bass A of F/A)",
      lh_e[1]["spell"] == [("B", -1, 1)] and lh_e[3]["spell"] == [("A", 0, 1)])
lh_s = SC.left_hand(tl_h, "standard")
blocks = [ev for ev in lh_s if len(ev["pitches"]) >= 3]
check("left hand standard: root + fifth on the first beat, the bass of a slash chord in octaves",
      lh_s[1]["pitches"] == [34, 41] and lh_s[1]["len"] == 24 and [ev["pitches"] for ev in lh_s if ev["chord"] == "F/A"][0] == [33, 45])


def chord_tones(label):
    r, q, _ = SC.parse_chord(label)
    return {(r + i) % 12 for i in SC.QUALITIES[q]}


check("left hand standard: block chords inside C3..C4, chord tones only",
      blocks and all(48 <= p <= 60 for ev in blocks for p in ev["pitches"])
      and all({p % 12 for p in ev["pitches"]} <= chord_tones(ev["chord"]) for ev in blocks),
      str([ev["pitches"] for ev in blocks]))
check("left hand standard: a 1-beat chord gets only the bass, a 3-beat one bass + a half-note block",
      [ev["len"] for ev in lh_s if ev["chord"] == "Gm"] == [12] and [ev["len"] for ev in lh_s if ev["chord"] == "F/A"] == [12, 24])
moves = [sum(min(abs(p - q) for q in a["pitches"]) for p in b["pitches"]) for a, b in zip(blocks, blocks[1:])]
check("left hand standard: nearest inversion (block chords move little)", max(moves) <= 8, str(moves))
lh_7s = SC.left_hand(tl_7, "standard")
b7 = {ev["chord"]: ev["pitches"] for ev in lh_7s if len(ev["pitches"]) >= 3}
check("left hand standard: sevenths keep the seventh, sus chords as written",
      5 in {p % 12 for p in b7["G7"]} and 11 in {p % 12 for p in b7["Cmaj7"]} and 7 in {p % 12 for p in b7["Am7"]}
      and {p % 12 for p in b7["Dsus4"]} == {2, 7, 9}, str(b7))
check("left hand: an N bar is a rest (no event; whole-measure rest on staff 2)", not [ev for ev in lh_7s if ev["bar"] == 3]
      and '<rest measure="yes"/><duration>48</duration><voice>5</voice><staff>2</staff>' in SC.piano_score(tl_7, mel_7, difficulty="standard"))
check("left hand: D/F# spells its bass F#", [ev["spell"][0] for ev in lh_7s if ev["chord"] == "D/F#"][0] == ("F", 1, 2))
lh_b = SC.left_hand(tl_7, "broken")
pat = {c: [ev["pitches"][0] for ev in lh_b if ev["chord"] == c][:4] for c in ("G7", "Cmaj7", "Dsus4", "D/F#")}
check("left hand broken: eighths 1-5-8-5 (seventh: 1-5-8-b7 / maj7, sus: the sus tone above the octave, slash: bass 5 8 5)",
      all(ev["len"] == 6 for ev in lh_b) and pat == {"G7": [43, 50, 55, 53], "Cmaj7": [36, 43, 48, 47],
                                                      "Dsus4": [38, 45, 50, 55], "D/F#": [42, 45, 50, 45]}, str(pat))
check("left hand broken: a half-bar chord plays one group", [ev["pitches"][0] for ev in lh_b if ev["chord"] == "Am7"] == [33, 40, 45, 43])
xml_b = SC.piano_score(tl_7, mel_7, difficulty="broken")
check("left hand broken: eighths beamed per half bar", xml_b.count('<beam number="1">begin</beam>') == xml_b.count('<beam number="1">end</beam>')
      == sum(1 for ev in lh_b if (ev["tick"] % 24) == 0))
check("right hand: the melody's median goes into C4..E5 by octaves", SC.rh_octave_shift(mel_h) == 0
      and SC.rh_octave_shift(mel_h, -15) == 12 and SC.rh_octave_shift({"notes": [{"pitch": 84}] * 3}) == -12
      and SC.rh_octave_shift({"notes": []}) == 0)
xml_p = SC.piano_score(tl_h, mel_h, difficulty="standard", subtitle="鋼琴譜・調 Bb", rights="CCLI 1 & 2")
check("piano score: <staves>2</staves>, treble + bass clef, chord symbols and marks on staff 1, subtitle / rights",
      "<staves>2</staves>" in xml_p and '<clef number="2"><sign>F</sign><line>4</line></clef>' in xml_p
      and "<staff>1</staff></harmony>" in xml_p and "<credit-type>subtitle</credit-type>" in xml_p
      and "<rights>CCLI 1 &amp; 2</rights>" in xml_p and "<backup>" in xml_p)
check("piano score: deterministic; lead sheet unchanged by the new arguments' defaults",
      SC.piano_score(tl_h, mel_h, difficulty="standard", subtitle="鋼琴譜・調 Bb", rights="CCLI 1 & 2") == xml_p
      and SC.lead_sheet(tl_h, mel_h) == xml_h and "<credit" not in xml_h and "<rights>" not in xml_h)
try:
    SC.left_hand(tl_h, "hard")
    check("left hand: unknown difficulty -> ValueError", False)
except ValueError:
    check("left hand: unknown difficulty -> ValueError", True)
for d in SC.DIFFICULTIES:
    data = SC.piano_midi(tl_h, mel_h, difficulty=d)
    rd = SC.read_midi(data)
    lh = SC.left_hand(tl_h, d)
    Bx = MEL.Beats(tl_h["bars"])
    lhn = sorted((n for n in rd["notes"] if n[0] == 2), key=lambda n: (n[1], n[3]))
    want_lh = sorted(((Bx.time(ev["tick"]), Bx.time(ev["tick"] + ev["len"]), p) for ev in lh for p in ev["pitches"]),
                     key=lambda x: (x[0], x[2]))
    err = max((max(abs(a[1] - b[0]), abs(a[2] - b[1])) for a, b in zip(lhn, want_lh)), default=1)
    check(f"piano MIDI {d}: left-hand track = left_hand() at its beat times (< 1 ms), melody track as the right hand",
          len(lhn) == len(want_lh) and [a[3] for a in lhn] == [b[2] for b in want_lh] and err < 1e-3
          and [n[3] for n in rd["notes"] if n[0] == 1] == [n["pitch"] + SC.rh_octave_shift(mel_h) for n in mel_h["notes"]],
          f"{len(lhn)} vs {len(want_lh)}, err {err}")

print(f"\n{len(fails)} failure(s)" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
