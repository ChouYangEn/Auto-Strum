"""Synthesise 4/4 test songs with exact ground truth (beats, bars, chords, per-char onsets, strokes).

test_song (default; lyrics / chords acceptance, unchanged audio): drums + bass + Karplus-Strong
strummed guitar following D-DU-UDU, tempo drifting 88-96 BPM (so a fixed-BPM grid would fail).
Vocals: Windows SAPI TTS (zh-TW voice), one character at a time, placed on the beat grid ->
exact per-character start times. Its truth also lists the strokes (docs/strum.md), but
htdemucs_6s does not hear that guitar as a guitar.

Strum songs (strum_pop, strum_shuffle, strum_folk; tests/strum_bench.py): a guitar model that
htdemucs_6s puts in its guitar stem, a different strum per section (8 / 16 / triplet grids,
chucks, all-down eighths, arpeggios, a section without guitar), human timing, TTS vocals.
Their truth.json holds every stroke (time of the first string, direction, kind) and every
section's pattern / grid / style, and they also write the guitar alone (.guitar.wav).

    python tests/make_test_song.py tests/data [zh|en]                 # test_song[_en]
    python tests/make_test_song.py tests/data --stems                  # + test_song.guitar.wav
    python tests/make_test_song.py OUT --song strum [zh|en] [--no-vocals]   # all strum songs
    python tests/make_test_song.py OUT --song strum_pop --truth-only   # truth only, no audio
    python tests/make_test_song.py OUT --song holdout [zh|en]          # hold-out songs (not for tuning)
Writes <song>[_en].wav, .lyrics.txt, .truth.json (+ .guitar.wav)
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from scipy.signal import butter, lfilter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autostrum.chordutil import QUALITIES, parse_chord  # noqa: E402

SR = 44100
rng = np.random.default_rng(7)

LYRICS = [
    ("Verse", "清晨的風吹過山岡"),
    ("Verse", "陽光灑在小路上"),
    ("Verse", "我把心事寫成歌"),
    ("Verse", "輕輕唱給你聽"),
    ("Chorus", "一起唱這首歌"),
    ("Chorus", "讓旋律飛向遠方"),
    ("Chorus", "不管路有多長"),
    ("Chorus", "有你就不害怕"),
]
LYRICS_EN = [
    ("Verse", "Morning light is on the hill"),
    ("Verse", "Walking down the river road"),
    ("Verse", "I will write a little song"),
    ("Verse", "Sing it softly just for you"),
    ("Chorus", "Come and sing along with me"),
    ("Chorus", "Let the music fly away"),
    ("Chorus", "Never mind how long the road"),
    ("Chorus", "You are here so I am fine"),
]
VOICE = {"zh": "Microsoft Hanhan Desktop", "en": "Microsoft Zira Desktop"}
# chords per bar; a list of two = half-bar change
INTRO = [["D"], ["A/C#"]]
VERSE = [["D"], ["A/C#"], ["Bm"], ["G"], ["Em7"], ["A"], ["D", "Bm"], ["G", "A"]]
CHORUS = [["G"], ["A"], ["F#m"], ["Bm"], ["G"], ["A"], ["Dmaj7"], ["Asus4", "A"]]
OUTRO = [["G"], ["D"]]
BAR_CHORDS = INTRO + VERSE + CHORUS + OUTRO


def tts_chars(chars, outdir: Path, voice="Microsoft Hanhan Desktop"):
    ps = outdir / "tts.ps1"
    lines = [
        "Add-Type -AssemblyName System.Speech",
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer",
        f"$s.SelectVoice('{voice}')",
        "$s.Rate = 1",
        "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(22050, "
        "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, "
        "[System.Speech.AudioFormat.AudioChannel]::Mono)",
    ]
    for i, c in enumerate(chars):
        lines.append(f"$s.SetOutputToWaveFile('{outdir / f'c{i}.wav'}', $fmt); $s.Speak('{c}')")
    lines.append("$s.SetOutputToNull()")
    ps.write_text("\n".join(lines), encoding="utf-8-sig")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps)],
                   check=True)
    import soundfile as sf
    import librosa

    out = []
    for i in range(len(chars)):
        y, sr = sf.read(str(outdir / f"c{i}.wav"), dtype="float32")
        y = librosa.resample(y, orig_sr=sr, target_sr=SR)
        env = np.abs(y)
        thr = 0.06 * env.max()
        nz = np.flatnonzero(env > thr)
        y = y[max(0, nz[0] - 40): nz[-1] + 1]  # onset at ~0
        out.append(y / (np.abs(y).max() + 1e-9))
    return out


def ks_note(midi, dur, amp=0.3, bright=0.5):
    f = 440.0 * 2 ** ((midi - 69) / 12)
    N = max(2, int(round(SR / f)))
    n = int(dur * SR)
    x = np.zeros(n)
    burst = rng.uniform(-1, 1, N)
    burst = lfilter([bright, 1 - bright], [1], burst)
    x[:N] = burst
    a = np.zeros(N + 2)
    a[0] = 1
    a[N] = a[N + 1] = -0.5 * 0.996
    y = lfilter([1], a, x)
    return amp * y / (np.abs(y).max() + 1e-9)


def voicing(chord):
    root, q, bass = parse_chord(chord)
    b = bass if bass is not None else root
    low = 40 + ((b - 4) % 12)  # E2..D#3
    tones = sorted({(root + iv) % 12 for iv in QUALITIES[q]})
    notes = [low]
    m = low + 7
    while len(notes) < 6 and m < 72:
        if m % 12 in tones:
            notes.append(m)
        m += 1
    return notes


def add(buf, sig, t):
    i = int(round(t * SR))
    if i >= len(buf):
        return
    j = min(len(buf), i + len(sig))
    buf[i:j] += sig[: j - i]


def main(outdir, lang="zh", stems=False):
    import re

    outdir = Path(outdir)
    lyrics = LYRICS if lang == "zh" else LYRICS_EN
    stem = "test_song" if lang == "zh" else "test_song_en"
    split = (lambda l: list(l)) if lang == "zh" else (lambda l: re.findall(r"[A-Za-z']+", l))
    outdir.mkdir(parents=True, exist_ok=True)
    nbar = len(BAR_CHORDS)
    # tempo map: bar-wise drifting BPM
    t = 1.0
    beats, downbeats = [], []
    bars = []
    for k in range(nbar):
        bpm = 92 + 4 * np.sin(2 * np.pi * k / 12)
        ibi = 60 / bpm
        bb = [t + i * ibi for i in range(4)]
        beats += bb
        downbeats.append(bb[0])
        bars.append({"start": bb[0], "beats": bb, "chords": BAR_CHORDS[k], "bpm": bpm})
        t = bb[-1] + ibi
    end_t = t
    dur = end_t + 2.5
    n = int(dur * SR)
    drums, bass, gtr, vox = (np.zeros(n) for _ in range(4))

    # drums
    tt = np.arange(int(0.35 * SR)) / SR
    kick = np.sin(2 * np.pi * (50 * tt + 70 / 30 * (1 - np.exp(-30 * tt)))) * np.exp(-9 * tt)
    bn, an = butter(2, [1500 / (SR / 2), 7000 / (SR / 2)], "band")
    sn_t = np.arange(int(0.2 * SR)) / SR
    snare = lfilter(bn, an, rng.uniform(-1, 1, len(sn_t))) * np.exp(-22 * sn_t) * 1.6 \
        + 0.4 * np.sin(2 * np.pi * 185 * sn_t) * np.exp(-30 * sn_t)
    bh, ah = butter(2, 7000 / (SR / 2), "high")
    ht = np.arange(int(0.05 * SR)) / SR
    hat = lfilter(bh, ah, rng.uniform(-1, 1, len(ht))) * np.exp(-90 * ht) * 0.5
    crash = lfilter(bh, ah, rng.uniform(-1, 1, int(1.2 * SR))) * np.exp(-3 * np.arange(int(1.2 * SR)) / SR) * 0.35

    pattern = "D-DU-UDU"
    truth_chords = []
    truth_strums = []  # strokes as rendered below: time = first string (strings follow 12 ms apart)
    for k, bar in enumerate(bars):
        bb = bar["beats"]
        ibi = bb[1] - bb[0]
        if k % 4 == 0:
            add(drums, crash, bb[0])
        for i, b in enumerate(bb):
            add(drums, kick if i in (0, 2) else snare, b)
            add(drums, hat, b)
            add(drums, hat * 0.6, b + ibi / 2)
        chs = bar["chords"]
        halves = [(0, chs[0]), (2, chs[-1])] if len(chs) == 2 else [(0, chs[0])]
        for at, c in halves:
            truth_chords.append({"time": bb[at], "bar": k, "at_beat": at, "chord": c})
        for slot, sym in enumerate(pattern):
            if sym == "-":
                continue
            bi = slot // 2
            st = bb[bi] + (ibi / 2 if slot % 2 else 0)
            truth_strums.append({"time": round(st, 4), "dir": sym, "kind": "strum", "bar": k, "slot": slot, "grid": 8})
            c = chs[0] if (len(chs) == 1 or bi < 2) else chs[1]
            notes = voicing(c)
            order = notes if sym == "D" else notes[::-1][:4]
            for j, m in enumerate(order):
                add(gtr, ks_note(m, 1.2, amp=0.16 if sym == "D" else 0.11), st + j * 0.012)
        for i, b in enumerate(bb):
            c = chs[0] if (len(chs) == 1 or i < 2) else chs[1]
            add(bass, ks_note(voicing(c)[0] - 12 + 12, ibi * 0.95, amp=0.45, bright=0.1), b)

    # vocals: line L occupies 2 bars starting at bar 2 + 2L, one char per beat
    chars = [c for _, l in lyrics for c in split(l)]
    with tempfile.TemporaryDirectory() as td:
        clips = tts_chars(chars, Path(td), VOICE[lang])
    words, ci = [], 0
    truth_lines = []
    for L, (sec, line) in enumerate(lyrics):
        b0 = 2 + 2 * L
        grid = bars[b0]["beats"] + bars[b0 + 1]["beats"]
        tl = []
        for j, ch in enumerate(split(line)):
            st = grid[j]
            clip = clips[ci]
            ci += 1
            nxt = grid[j + 1] if j + 1 < len(grid) else st + 0.8
            maxlen = int((nxt - st) * 0.97 * SR)
            c = clip[:maxlen].copy()
            fade = min(400, len(c))
            c[-fade:] *= np.linspace(1, 0, fade)
            add(vox, c * 0.5, st)
            tl.append({"text": ch, "start": round(st, 4)})
        truth_lines.append({"section": sec, "line": line, "words": tl})

    mix = 0.9 * drums + 0.8 * bass + 1.0 * gtr + 1.1 * vox
    mix /= np.abs(mix).max() * 1.12
    stereo = np.stack([mix, mix], 1)
    import soundfile as sf

    sf.write(str(outdir / f"{stem}.wav"), stereo, SR, subtype="PCM_16")
    if stems:  # the guitar exactly as it is in the mix (L1 of tests/strum_bench.py)
        g = 1.0 * gtr / (np.abs(0.9 * drums + 0.8 * bass + 1.0 * gtr + 1.1 * vox).max() * 1.12)
        sf.write(str(outdir / f"{stem}.guitar.wav"), g, SR, subtype="PCM_16")
    lyr = []
    sec = None
    for s, l in lyrics:
        if s != sec:
            lyr.append(f"[{s}]")
            sec = s
        lyr.append(l)
    (outdir / f"{stem}.lyrics.txt").write_text("\n".join(lyr) + "\n", encoding="utf-8")
    # strum truth (docs/strum.md): every bar plays D-DU-UDU; sections as in make_strum_fixture.py
    n_intro, n_verse, n_chorus = len(INTRO), len(VERSE), len(CHORUS)
    marks = [("Intro", 0), ("Verse", n_intro), ("Chorus", n_intro + n_verse),
             ("Outro", n_intro + n_verse + n_chorus), (None, nbar)]
    truth_sections = [{"name": nm, "start": round(bars[a]["start"], 3),
                       "end": round(bars[z]["start"] if z < nbar else end_t, 3),
                       "pattern": pattern, "grid": 8, "style": "strum"}
                      for (nm, a), (_, z) in zip(marks, marks[1:])]
    truth = {"duration": dur, "time_signature": 4, "key": "D", "beats": beats,
             "downbeats": downbeats, "chords": truth_chords, "lyrics": truth_lines,
             "strums": truth_strums, "sections": truth_sections}
    (outdir / f"{stem}.truth.json").write_text(json.dumps(truth, ensure_ascii=False, indent=1),
                                                encoding="utf-8")
    print(f"wrote {outdir}/{stem}.wav ({dur:.1f}s), lyrics, truth")


# ======================================================================= strum test songs
# Songs whose guitar plays a different strum in every section (8 / 16 / triplet grids, up and
# down strokes, chucks, all-down eighths, arpeggios, a section without guitar), with every
# stroke in the truth. The guitar has to sound enough like a real one for htdemucs_6s to put it
# in its guitar stem: the Karplus-Strong guitar of the song above lands in drums / piano (0.1 %
# guitar). What made the difference in tests (scratch experiments, 2026-12): real open-chord
# shapes, one voice per string (a new pluck stops the string, a chuck stops them all), a pitch
# that starts sharp and settles (tension modulation of a hard pluck) plus a slow wobble, pick
# noise, a guitar-body response and a little room. Without the pitch glide the same model went
# to the piano stem.

OPEN_STRINGS = (40, 45, 50, 55, 59, 64)  # E2 A2 D3 G3 B3 E4; string 0 = low E
SHAPES = {  # open-position chord shapes: fret per string, low E -> high E, None = not played
    "G": (3, 2, 0, 0, 0, 3), "C": (None, 3, 2, 0, 1, 0), "D": (None, None, 0, 2, 3, 2),
    "Em": (0, 2, 2, 0, 0, 0), "Am": (None, 0, 2, 2, 1, 0), "A": (None, 0, 2, 2, 2, 0),
    "E": (0, 2, 2, 1, 0, 0), "Dm": (None, None, 0, 2, 3, 1), "F": (1, 3, 3, 2, 1, 1),
    "Bm": (None, 2, 4, 4, 3, 2),
}
G_LOOP_S = 0.25        # string loop: y[n] = x[n] + g ((1 - s) y[n-N] + s y[n-N-1])
G_DETUNE = 0.0015      # second polarisation: slightly detuned, decays twice as fast (two-stage decay)
G_GLIDE_CENTS = 35.0   # pitch starts this sharp ...
G_GLIDE_TAU = 0.08     # ... and settles with this time constant (s)
G_WOBBLE_CENTS = 6.0   # slow 3-6 Hz pitch wobble that fades in over 0.2 s
G_TONE_S = 3.0         # cached tone length (let-ring notes fade out over the last 0.4 s)
G_VARIANTS = 3         # different excitations per pitch, used in turn

# One entry per song. Sections: (name, bars, style, grid, pattern, chords cycled bar by bar).
# style "strum": pattern on grid (D / U / X = chuck / - rest); "arpeggio": single-string
# plucks on every slot of the grid; "none": no guitar. Every section but the Intro has sung
# lines (2 bars each), so analyze.py's lyric sections line up with these.
STRUM_SONGS = {
    "strum_pop": {
        "seed": 101, "bpm": (92, 4), "key": "G",
        "sections": [
            ("Intro", 2, "none", None, None, ["G", "D"]),
            ("Verse", 8, "strum", 8, "D-DU-UDU", ["G", "D", "Em", "C"]),
            ("Pre-Chorus", 4, "strum", 16, "D-DUX-DUD-DUX-DU", ["Am", "C", "G", "D"]),
            ("Chorus", 8, "strum", 8, "DDDDDDDD", ["C", "G", "D", "Em"]),  # all down: against the pendulum
            ("Outro", 2, "strum", 8, "D-------", ["G"]),
        ]},
    "strum_shuffle": {
        "seed": 202, "bpm": (76, 3), "key": "Am",
        "sections": [
            ("Intro", 2, "arpeggio", 12, None, ["Am", "E"]),
            ("Verse", 8, "strum", 12, "D-UD-UD-UD-U", ["Am", "F", "C", "G"]),
            ("Chorus", 8, "strum", 12, "D--D-UD-UD-U", ["F", "G", "Am", "E"]),
            ("Bridge", 4, "arpeggio", 12, None, ["Dm", "Am", "E", "E"]),
            ("Outro", 2, "strum", 12, "D-----------", ["Am"]),
        ]},
    "strum_folk": {
        "seed": 303, "bpm": (108, 5), "key": "D",
        "sections": [
            ("Intro", 2, "strum", 8, "D---D-DU", ["D", "A"]),
            ("Verse", 8, "strum", 8, "D-XU-UXU", ["D", "A", "Bm", "G"]),  # boom-chuck
            ("Chorus", 8, "strum", 16, "D-D-DUDU-UDUD-DU", ["G", "D", "A", "Bm"]),
            ("Bridge", 4, "arpeggio", 8, None, ["Em", "G", "A", "A"]),
            ("Outro", 2, "strum", 8, "D-DU-UDU", ["D"]),
        ]},
}
# Hold-out songs (tests/strum_bench.py --holdout): never used to tune the detector / summary.
# They were written before the second strum round (feat/strum-sections) and are only scored
# after a change is frozen. holdout_* have patterns, tempos, section lengths and grid changes
# the songs above do not have; *_v2 are the songs above played and rendered with other seeds
# (other timing, string counts, excitations), same patterns.
HOLDOUT_SONGS = {
    "holdout_ballad": {
        "seed": 404, "bpm": (70, 3), "key": "C",
        "sections": [
            ("Intro", 2, "arpeggio", 8, None, ["C", "G"]),
            ("Verse", 6, "strum", 16, "D-DU-UDUD-DU-UDU", ["C", "G", "Am", "F"]),
            ("Pre-Chorus", 2, "strum", 8, "D-D-D-D-", ["F", "G"]),
            ("Chorus", 8, "strum", 8, "D-D-DUDU", ["C", "G", "Am", "F"]),
            ("Outro", 2, "strum", 8, "D---D---", ["C"]),
        ]},
    "holdout_rock": {
        "seed": 505, "bpm": (120, 4), "key": "E",
        "sections": [
            ("Intro", 2, "none", None, None, ["E", "A"]),
            ("Verse", 6, "strum", 8, "DUDUDUDU", ["E", "A", "D", "A"]),
            ("Pre-Chorus", 4, "strum", 16, "D-D-DUDUD-D-DUDU", ["Am", "C", "G", "D"]),
            ("Chorus", 8, "strum", 8, "DDDDDDDD", ["A", "E", "D", "E"]),
            ("Bridge", 2, "strum", 8, "D-X-D-X-", ["C", "G"]),
            ("Outro", 2, "strum", 8, "D-------", ["E"]),
        ]},
    "holdout_shuffle": {
        "seed": 606, "bpm": (84, 3), "key": "G",
        "sections": [
            ("Intro", 2, "strum", 12, "D-----D-----", ["G", "C"]),
            ("Verse", 8, "strum", 12, "D--D-UD--D-U", ["G", "Em", "C", "D"]),
            ("Chorus", 8, "strum", 8, "D-DU-UDU", ["C", "D", "G", "Em"]),
            ("Bridge", 4, "arpeggio", 12, None, ["Am", "C", "D", "D"]),
            ("Outro", 2, "strum", 12, "D-UD-UD-UD-U", ["G"]),
        ]},
    "strum_pop_v2": dict(STRUM_SONGS["strum_pop"], seed=111),
    "strum_shuffle_v2": dict(STRUM_SONGS["strum_shuffle"], seed=212),
    "strum_folk_v2": dict(STRUM_SONGS["strum_folk"], seed=313),
}


def song_spec(name):
    """The spec of a strum song or a hold-out song."""
    return STRUM_SONGS[name] if name in STRUM_SONGS else HOLDOUT_SONGS[name]


STRUM_LYRICS = {  # sung lines, 2 bars each, one character (zh) / word (en) per beat
    "zh": ["風吹過小山坡", "我們走在月光下", "把昨天輕輕放下", "明天會更好", "心裡有一首歌",
           "唱給遠方的你", "雨停了天就亮", "一路有你陪伴", "抬頭看滿天星", "每一顆都在閃",
           "讓我們一起唱"],
    "en": ["Walking on the morning road", "Every step is new today", "Leave the rain behind us now",
           "Tomorrow will be bright", "There is a song inside my heart", "Singing it to you",
           "When the night is over", "You are always here", "Look up at the stars",
           "Every one is shining", "Let us sing together"],
}
ARP_ROLES = {8: ["bass", 3, 4, 5, "alt", 3, 4, 5],          # string per slot ("bass" = lowest string
             12: ["bass", 3, 4, 5, 4, 3, "alt", 3, 4, 5, 4, 3],  # of the shape, "alt" = the next one)
             16: ["bass", 3, 4, 5, 4, 3, 4, 5, "alt", 3, 4, 5, 4, 3, 4, 5]}


def _string_tone(midi, string, rng, mute=False):
    """One plucked string (mono, peak 1): two detuned Karplus-Strong polarisations, pick
    position comb on the excitation, then the pitch glide / wobble as a time warp. A muted
    string (chuck) decays in ~60 ms."""
    f0 = 440.0 * 2 ** ((midi - 69) / 12)
    t60 = 0.06 if mute else 7.0 - 0.8 * string
    n = int((0.3 if mute else G_TONE_S) * SR)
    out = np.zeros(n)
    for det, t6, amp in ((0.0, t60, 1.0), (G_DETUNE, 0.5 * t60, 0.6)):
        f = f0 * (1 + det)
        N = max(2, int(round(SR / f - G_LOOP_S)))
        burst = rng.uniform(-1, 1, N)
        d = max(1, int(round(rng.uniform(0.08, 0.14) * N)))  # plucked 8-14 % from the bridge
        ex = burst.copy()
        ex[d:] -= burst[:-d]
        x = np.zeros(n)
        x[:N] = ex
        g = 10 ** (-3 / (t6 * f))
        den = np.zeros(N + 2)
        den[0], den[N], den[N + 1] = 1.0, -g * (1 - G_LOOP_S), -g * G_LOOP_S
        y = lfilter([1.0], den, x)
        out += amp * y / (np.abs(y).max() + 1e-9)
    t = np.arange(n) / SR
    cents = (G_GLIDE_CENTS * np.exp(-t / G_GLIDE_TAU)
             + G_WOBBLE_CENTS * np.sin(2 * np.pi * rng.uniform(3, 6) * t + rng.uniform(0, 2 * np.pi))
             * (1 - np.exp(-t / 0.2)))
    r = 2 ** (cents / 1200)
    out = np.interp(np.cumsum(r) - r[0], np.arange(n), out, right=0.0)
    if not mute:
        f = int(0.4 * SR)
        out[-f:] *= np.linspace(1, 0, f)
    return out / (np.abs(out).max() + 1e-9)


def _body_ir(rng, dur=0.4):
    """Guitar body: air and top-plate modes around 100-500 Hz, a dense set of weaker modes up to
    7 kHz, and the direct sound."""
    t = np.arange(int(dur * SR)) / SR
    modes = [(100, 0.035, 1.0), (205, 0.03, 0.9), (245, 0.025, 0.5), (390, 0.02, 0.6), (515, 0.018, 0.4)]
    for f in np.exp(rng.uniform(np.log(600), np.log(7000), 70)):
        modes.append((f, rng.uniform(0.004, 0.015), 0.5 * (600 / f) ** 0.6 * rng.uniform(0.3, 1)))
    ir = np.zeros_like(t)
    for f, tau, a in modes:
        ir += a * np.sin(2 * np.pi * f * t + rng.uniform(0, 2 * np.pi)) * np.exp(-t / tau)
    ir /= np.abs(ir).max()
    ir[0] += 1.5
    return ir / np.sqrt(np.sum(ir ** 2))


def _room_ir(rng, t60=0.5, dur=0.8):
    t = np.arange(int(dur * SR)) / SR
    x = lfilter(*butter(1, 5000 / (SR / 2)), rng.standard_normal(len(t)) * np.exp(-6.9 * t / t60))
    x[: int(0.01 * SR)] = 0
    return x / np.sqrt(np.sum(x ** 2))


def render_guitar(notes, damps, n, seed):
    """Acoustic guitar from string notes [(time, string, midi, velocity, muted)]; `damps` are the
    times at which the fretting hand stops every string (chucks). One voice per string: a new
    note on a string ends the one before. Returns ((2, n) stereo, [sample index of each note])."""
    from scipy.signal import fftconvolve, sosfilt

    rng = np.random.default_rng(seed)
    nb, na = butter(2, [1500 / (SR / 2), 10000 / (SR / 2)], "band")
    pick_n = int(0.01 * SR)
    pick_env = np.exp(-np.arange(pick_n) / (0.002 * SR))
    fade = int(0.005 * SR)
    notes = sorted(notes)
    damps = np.sort(np.asarray(damps, float))
    ends, nxt = [None] * len(notes), {}
    for k in range(len(notes) - 1, -1, -1):
        ends[k] = nxt.get(notes[k][1])
        nxt[notes[k][1]] = notes[k][0]
    cache, count, at = {}, {}, []
    buf = np.zeros(n)
    for k, (t, s, m, vel, mute) in enumerate(notes):
        c = count.get((m, mute), 0)
        count[(m, mute)] = c + 1
        key = (m, mute, c % G_VARIANTS)
        if key not in cache:
            cache[key] = _string_tone(m, s, rng, mute)
        sig = cache[key] * (0.2 * vel)
        end = ends[k]
        j = int(np.searchsorted(damps, t + 1e-4))
        if j < len(damps) and (end is None or damps[j] < end):
            end = damps[j]
        if end is not None:
            L = max(fade, int(round((end - t) * SR)) + fade)
            if L < len(sig):
                sig = sig[:L].copy()
                sig[-fade:] *= np.linspace(1, 0, fade)
        add(buf, sig, t)
        at.append(int(round(t * SR)))
        add(buf, lfilter(nb, na, rng.standard_normal(pick_n) * pick_env) * (0.15 * vel), t)
    g = fftconvolve(buf, _body_ir(rng))[:n]
    g = sosfilt(butter(1, 80 / (SR / 2), "high", output="sos"), g)
    room = [_room_ir(rng), _room_ir(rng)]
    return np.stack([g + 0.2 * fftconvolve(g, room[0])[:n], 0.8 * g + 0.2 * fftconvolve(g, room[1])[:n]]), at


def _bass_tone(midi, dur, rng):
    f0 = 440.0 * 2 ** ((midi - 69) / 12)
    t = np.arange(int(dur * SR)) / SR
    y = sum(np.sin(2 * np.pi * k * f0 * t + rng.uniform(0, 0.3)) * np.exp(-t * (1.5 + 1.2 * k)) / k ** 1.2
            for k in range(1, 7))
    y *= np.minimum(1, t / 0.004) * np.minimum(1, (t[-1] - t) / 0.02 + 1e-9)
    return y / (np.abs(y).max() + 1e-9)


def _drum_kit(rng):
    tt = np.arange(int(0.35 * SR)) / SR
    kick = np.sin(2 * np.pi * (50 * tt + 70 / 30 * (1 - np.exp(-30 * tt)))) * np.exp(-9 * tt)
    bn, an = butter(2, [1500 / (SR / 2), 7000 / (SR / 2)], "band")
    sn_t = np.arange(int(0.2 * SR)) / SR
    snare = lfilter(bn, an, rng.uniform(-1, 1, len(sn_t))) * np.exp(-22 * sn_t) * 1.6 \
        + 0.4 * np.sin(2 * np.pi * 185 * sn_t) * np.exp(-30 * sn_t)
    bh, ah = butter(2, 7000 / (SR / 2), "high")
    ht = np.arange(int(0.05 * SR)) / SR
    hat = lfilter(bh, ah, rng.uniform(-1, 1, len(ht))) * np.exp(-90 * ht) * 0.5
    crash = lfilter(bh, ah, rng.uniform(-1, 1, int(1.2 * SR))) * np.exp(-3 * np.arange(int(1.2 * SR)) / SR) * 0.35
    return kick, snare, hat, crash


def _root_midi(chord):
    root, _, bass = parse_chord(chord)
    return 28 + (((bass if bass is not None else root) - 4) % 12)  # E1 .. D#2


def perform(name):
    """The performance of a strum song, without audio: bars, strokes (truth) and string notes.
    Deterministic (its own random generator), so the truth does not depend on the rendering."""
    from autostrum import grid as G

    spec = song_spec(name)
    rng = np.random.default_rng(spec["seed"])
    base, swing_bpm = spec["bpm"]
    plan = [(si, sec) for si, sec in enumerate(spec["sections"]) for _ in range(sec[1])]
    t, bars = 1.0, []
    for k, (si, sec) in enumerate(plan):
        ibi = 60 / (base + swing_bpm * np.sin(2 * np.pi * k / 12))
        bb = [t + i * ibi for i in range(4)]
        t = bb[-1] + ibi
        k_in = k - next(j for j, (s2, _) in enumerate(plan) if s2 == si)
        bars.append({"index": k, "start": bb[0], "end": t, "beats": bb, "section": si,
                     "chord": sec[5][k_in % len(sec[5])]})
    strokes, notes, damps = [], [], []
    for bar in bars:
        name_, _, style, grid, pattern, _ = spec["sections"][bar["section"]]
        if style == "none":
            continue
        shape = SHAPES[bar["chord"]]
        played = [s for s in range(6) if shape[s] is not None]
        slots = G.bar_slots(bar, grid, 4)
        for k, t0 in enumerate(slots):
            t = float(t0 + np.clip(rng.normal(0, 0.005), -0.012, 0.012))  # human timing
            if style == "arpeggio":
                role = ARP_ROLES[grid][k % len(ARP_ROLES[grid])]
                s = played[0] if role == "bass" else played[1] if role == "alt" else role
                vel = (0.7 if isinstance(role, str) else 0.5) * rng.uniform(0.9, 1.1)
                notes.append((t, s, OPEN_STRINGS[s] + shape[s], vel, False))
                strokes.append({"time": round(t, 4), "dir": None, "kind": "pluck", "bar": bar["index"],
                                "slot": k, "grid": grid})
                continue
            sym = G.pattern_at(pattern, k)
            if sym == "-":
                continue
            kind = "mute" if sym == "X" else "strum"
            d = sym if sym in "DU" else G.pendulum(grid, k)
            if kind == "mute":
                vel, gap = 0.85, rng.uniform(0.003, 0.006)
            elif d == "D":
                vel, gap = (0.95 if k % G.per_beat(grid) == 0 else 0.8), rng.uniform(0.004, 0.009)
            else:
                vel, gap = 0.62, rng.uniform(0.003, 0.007)
            vel *= rng.uniform(0.9, 1.1)
            strings = played if d == "D" else played[::-1][: int(rng.choice([3, 4, 4, 5]))]
            for j, s in enumerate(strings):
                notes.append((t + j * gap, s, OPEN_STRINGS[s] + shape[s], vel * rng.uniform(0.85, 1.0),
                              kind == "mute"))
            if kind == "mute":
                damps.append(t)
            strokes.append({"time": round(t, 4), "dir": d, "kind": kind, "bar": bar["index"], "slot": k,
                            "grid": grid, "strings": len(strings)})
    sections = []
    for si, (nm, nb, style, grid, pattern, _) in enumerate(spec["sections"]):
        mine = [b for b in bars if b["section"] == si]
        s = {"name": nm, "start": round(mine[0]["start"], 3), "end": round(mine[-1]["end"], 3), "style": style}
        if style == "strum":
            s.update(pattern=pattern, grid=grid)
        elif style == "arpeggio":
            s["grid"] = grid
        sections.append(s)
    return {"bars": bars, "strokes": strokes, "notes": notes, "damps": damps, "sections": sections, "end": t}


def make_strum_song(name, outdir, lang="zh", vocals=True, truth_only=False, log=print):
    """Write <name>[_en].wav (mix), .guitar.wav (the guitar exactly as in the mix, mono: L1 of
    tests/strum_bench.py), .lyrics.txt and .truth.json (beats, chords, lyrics, strums, sections).
    Returns the truth path."""
    import re

    spec = song_spec(name)
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    stem = name if lang == "zh" else f"{name}_en"
    split = (lambda l: list(l)) if lang == "zh" else (lambda l: re.findall(r"[A-Za-z']+", l))
    perf = perform(name)
    bars, end_t = perf["bars"], perf["end"]
    dur = end_t + 2.5
    n = int(dur * SR)

    # lyrics: 2 bars per line, sections other than the Intro
    pool = iter(STRUM_LYRICS[lang])
    lines = []  # (section, line, first bar)
    for si, (nm, nb, *_r) in enumerate(spec["sections"]):
        if nm == "Intro":
            continue
        first = next(b["index"] for b in bars if b["section"] == si)
        lines += [(nm, next(pool), first + 2 * j) for j in range(max(1, nb // 2))]
    truth_lines = []
    for sec, line, b0 in lines:
        grid = bars[b0]["beats"] + (bars[b0 + 1]["beats"] if b0 + 1 < len(bars) else [])
        truth_lines.append({"section": sec, "line": line,
                            "words": [{"text": w, "start": round(grid[j], 4)} for j, w in enumerate(split(line))]})
    lyr, cur = [], None
    for sec, line, _ in lines:
        if sec != cur:
            lyr.append(f"[{sec}]")
            cur = sec
        lyr.append(line)
    (outdir / f"{stem}.lyrics.txt").write_text("\n".join(lyr) + "\n", encoding="utf-8", newline="\n")
    truth = {"version": 1, "song": name, "generator": f"tests/make_test_song.py --song {name}",
             "duration": round(dur, 3), "time_signature": 4, "key": spec["key"],
             "beats": [b for bar in bars for b in bar["beats"]], "downbeats": [bar["start"] for bar in bars],
             "chords": [{"time": bar["start"], "bar": bar["index"], "at_beat": 0, "chord": bar["chord"]}
                        for bar in bars],
             "lyrics": truth_lines, "strums": perf["strokes"], "sections": perf["sections"]}
    tp = outdir / f"{stem}.truth.json"
    tp.write_text(json.dumps(truth, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    if truth_only:
        log(f"wrote {tp}")
        return tp

    # audio
    import soundfile as sf

    seed = spec["seed"]
    gtr, at = render_guitar(perf["notes"], perf["damps"], n, seed + 1)
    # self-check: every stroke's time in the truth is where its first string starts in the audio
    first = {}
    for (t, *_r), i in zip(sorted(perf["notes"]), at):
        first.setdefault(round(t, 4), i)
    err = max((abs(first[s["time"]] / SR - s["time"]) for s in perf["strokes"]), default=0.0)
    assert err < 0.002, f"stroke times off by {1000 * err:.2f} ms"
    drng = np.random.default_rng(seed + 2)
    kick, snare, hat, crash = _drum_kit(drng)
    drums, bass, vox = np.zeros(n), np.zeros(n), np.zeros(n)
    for bar in bars:
        bb = bar["beats"]
        ibi = bb[1] - bb[0]
        if bar["index"] % 4 == 0:
            add(drums, crash, bb[0])
        for i, b in enumerate(bb):
            add(drums, kick if i in (0, 2) else snare, b)
            add(drums, hat, b)
            add(drums, hat * 0.6, b + ibi / 2)
            add(bass, _bass_tone(_root_midi(bar["chord"]), ibi * 0.95, drng), b)
    if vocals:
        chars = [c for _, l, _ in lines for c in split(l)]
        with tempfile.TemporaryDirectory() as td:
            clips = tts_chars(chars, Path(td), VOICE[lang])
        ci = 0
        for tl in truth_lines:
            ws = tl["words"]
            for j, w in enumerate(ws):
                st = w["start"]
                nxt = ws[j + 1]["start"] if j + 1 < len(ws) else st + 0.8
                c = clips[ci][: int((nxt - st) * 0.97 * SR)].copy()
                ci += 1
                f = min(400, len(c))
                c[-f:] *= np.linspace(1, 0, f)
                add(vox, c * 0.5, st)
    # levels: energy shares of a guitar-led pop mix
    parts = {"drums": np.stack([drums, drums]), "bass": np.stack([bass, bass]), "guitar": gtr,
             "vocals": np.stack([vox, vox])}
    share = {"drums": 0.25, "bass": 0.2, "guitar": 0.25, "vocals": 0.3}
    for k, v in parts.items():
        e = float(np.sum(v ** 2))
        if e > 0:
            parts[k] = v * np.sqrt(share[k] / e)
    mix = sum(parts.values())
    peak = np.abs(mix).max() * 1.12
    sf.write(str(outdir / f"{stem}.wav"), (mix / peak).T, SR, subtype="PCM_16")
    sf.write(str(outdir / f"{stem}.guitar.wav"), parts["guitar"].mean(0) / peak, SR, subtype="PCM_16")
    log(f"wrote {outdir / stem}.wav ({dur:.1f}s, {len(perf['strokes'])} strokes, stroke time check "
        f"{1000 * err:.3f} ms), .guitar.wav, .lyrics.txt, .truth.json")
    return tp


def cli(argv=None):
    import argparse

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("outdir", nargs="?", type=Path, default=Path(__file__).parent / "data")
    ap.add_argument("lang", nargs="?", default="zh", choices=["zh", "en"])
    ap.add_argument("--song", default="test_song",
                    help="test_song (default: the lyrics / chords song) | " + " | ".join(STRUM_SONGS)
                         + " | strum (all strum songs) | " + " | ".join(HOLDOUT_SONGS)
                         + " | holdout (all hold-out songs, never used for tuning)")
    ap.add_argument("--no-vocals", action="store_true", help="strum songs: no TTS vocals")
    ap.add_argument("--truth-only", action="store_true", help="strum songs: only .truth.json / .lyrics.txt")
    ap.add_argument("--stems", action="store_true", help="test_song: also write the dry guitar (.guitar.wav)")
    a = ap.parse_args(argv)
    if a.song == "test_song":
        return main(a.outdir, a.lang, stems=a.stems)
    names = list(STRUM_SONGS) if a.song == "strum" else list(HOLDOUT_SONGS) if a.song == "holdout" else [a.song]
    for nm in names:
        if nm not in STRUM_SONGS and nm not in HOLDOUT_SONGS:
            ap.error(f"unknown song {nm!r}")
        make_strum_song(nm, a.outdir, a.lang, vocals=not a.no_vocals, truth_only=a.truth_only)


if __name__ == "__main__":
    cli()
