"""Synthesise a 4/4 test song with exact ground truth (beats, bars, chords, per-char onsets).

Backing: drums + bass + Karplus-Strong strummed guitar following D-DU-UDU, tempo drifting
88-96 BPM (so a fixed-BPM grid would fail). Vocals: Windows SAPI TTS (zh-TW voice), one
character at a time, placed on the beat grid -> exact per-character start times.

    python tests/make_test_song.py tests/data [zh|en]
Writes test_song[_en].wav, .lyrics.txt, .truth.json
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


def main(outdir, lang="zh"):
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
    lyr = []
    sec = None
    for s, l in lyrics:
        if s != sec:
            lyr.append(f"[{s}]")
            sec = s
        lyr.append(l)
    (outdir / f"{stem}.lyrics.txt").write_text("\n".join(lyr) + "\n", encoding="utf-8")
    truth = {"duration": dur, "time_signature": 4, "key": "D", "beats": beats,
             "downbeats": downbeats, "chords": truth_chords, "lyrics": truth_lines}
    (outdir / f"{stem}.truth.json").write_text(json.dumps(truth, ensure_ascii=False, indent=1),
                                                encoding="utf-8")
    print(f"wrote {outdir}/{stem}.wav ({dur:.1f}s), lyrics, truth")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent / "data",
         sys.argv[2] if len(sys.argv) > 2 else "zh")
