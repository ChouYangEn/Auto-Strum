"""Step A2: beats, downbeats, bars, time signature, per-bar tempo.

Backends (first that works wins, or force with --beat-backend):
  madmom    RNNDownBeatProcessor + DBNDownBeatTrackingProcessor(beats_per_bar=[3, 4])
  beat_this CPJKU "Beat This!" transformer (pure PyTorch, pip-installable, no compiler)
  librosa   beat_track + low-frequency-accent downbeat phase (last-resort fallback)

Bars are built from the detected beats and downbeats after a clean-up pass (missed or
doubled beats, stretches tracked at double tempo, half-bar downbeats); the average BPM is
never used to extrapolate bar lines.
"""
from __future__ import annotations

from collections import Counter

import numpy as np

from .audio import load_audio


# ------------------------------------------------------------------ backends
def _madmom(path, device, log):
    from madmom.features.downbeats import DBNDownBeatTrackingProcessor, RNNDownBeatProcessor

    act = RNNDownBeatProcessor()(str(path))
    res = DBNDownBeatTrackingProcessor(beats_per_bar=[3, 4], fps=100)(act)
    beats = res[:, 0].astype(float)
    downbeats = beats[res[:, 1].astype(int) == 1]
    return beats, downbeats


def _beat_this(path, device, log):
    from beat_this.inference import Audio2Beats

    audio, sr = load_audio(path, sr=22050, mono=True)
    a2b = Audio2Beats(checkpoint_path="final0", device=device, dbn=False)
    beats, downbeats = a2b(audio, sr)
    return np.asarray(beats, float), np.asarray(downbeats, float)


def _librosa(path, device, log):
    import librosa

    y, sr = load_audio(path, sr=22050, mono=True)
    hop = 512
    oenv = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    _, bf = librosa.beat.beat_track(onset_envelope=oenv, sr=sr, hop_length=hop, units="frames")
    beats = librosa.frames_to_time(bf, sr=sr, hop_length=hop)
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=hop))
    low = S[: int(150 / (sr / 2048)) + 1]
    lowenv = librosa.onset.onset_strength(S=librosa.amplitude_to_db(low, ref=np.max), sr=sr)
    vals = lowenv[np.minimum(bf, len(lowenv) - 1)]
    best = (4, 0, -1e9)
    for meter, bias in ((4, 1.0), (3, 0.85)):
        for ph in range(meter):
            on = vals[ph::meter]
            off = np.delete(vals, np.arange(ph, len(vals), meter))
            score = (on.mean() - off.mean()) * bias if len(on) and len(off) else -1e9
            if score > best[2]:
                best = (meter, ph, score)
    meter, ph, _ = best
    return beats, beats[ph::meter]


BACKENDS = {"madmom": _madmom, "beat_this": _beat_this, "librosa": _librosa}


def track_beats(path, backend: str = "auto", device: str = "cpu", log=print):
    order = ["madmom", "beat_this", "librosa"] if backend == "auto" else [backend]
    last_err = None
    for name in order:
        try:
            beats, downbeats = BACKENDS[name](path, device, log)
            if len(beats) < 4 or len(downbeats) < 1:
                raise RuntimeError("too few beats detected")
            log(f"  beat backend: {name} ({len(beats)} beats, {len(downbeats)} downbeats)")
            return beats, downbeats, name
        except Exception as e:  # noqa: BLE001
            last_err = e
            log(f"  beat backend {name} unavailable: {type(e).__name__}: {str(e)[:200]}")
    raise RuntimeError(f"no beat backend worked: {last_err}")


# ------------------------------------------------------------------ beat clean-up + bars
# beat_this without its DBN post-processor (madmom needs a C compiler) is a plain peak
# picker with no tempo continuity: quiet or piano-only passages get missed beats, doubled
# beats, stretches tracked at twice the tempo and downbeats on the half bar. One dynamic
# programme decides which detections to keep, how many beats to interpolate between kept
# ones and where every beat sits in its bar. Costs are in units of "one dropped detection".
DEV_W = 10.0      # per beat: tempo deviation, x log2(interval / local period) ** 2
INS_C = 0.1       # per interpolated beat (a beat the tracker missed)
SKIP_C = 1.0      # per dropped detection (duplicate / half-beat / off-beat)
SKIP_DB_C = 2.0   # per dropped detection that the tracker also called a downbeat
KMAX = 32         # longest gap (in beats) that is filled with interpolated beats
MISS_C = 1.0      # a bar starts on a detected beat that is not a detected downbeat
                  # (an interpolated beat carries no evidence either way)
FALSE_C = 1.0     # a detected downbeat falls inside a bar
SWITCH_C = 3.0    # a bar of irregular length (the position in the bar jumps)
BAND = (0.75, 1.33)  # gaps within this factor of the main period measure the local tempo
SPAN = 8          # local tempo window: +-SPAN beats, widened where gaps are sparse
MIN_GAPS = 4      # gaps needed in the window


def _near_gaps(t, g):
    """1- and 2-step gaps within BAND x g (a stretch tracked at double tempo still has
    2-step gaps at the main level). Returns (midpoints, gaps)."""
    lo, hi = BAND[0] * g, BAND[1] * g
    mids, gaps = [np.zeros(0)], [np.zeros(0)]
    for s in (1, 2):
        if len(t) > s:
            d = t[s:] - t[:-s]
            ok = (d > lo) & (d < hi)
            mids.append(((t[s:] + t[:-s]) / 2)[ok])
            gaps.append(d[ok])
    return np.concatenate(mids), np.concatenate(gaps)


def main_period(t) -> float:
    """The song's main beat period: the time-weighted median inter-beat interval (a stretch
    tracked at double tempo has twice the intervals but not twice the time), refined on the
    gaps near it."""
    t = np.asarray(t, float)
    d = np.diff(t)
    d = np.sort(d[(d > 0.15) & (d < 2.5)])
    if not len(d):
        return 0.5
    cw = np.cumsum(d)
    g = float(d[min(len(d) - 1, int(np.searchsorted(cw, cw[-1] / 2)))])
    near = _near_gaps(t, g)[1]
    return float(np.median(near)) if len(near) >= 3 else g


def local_period(t, g, at):
    """Beat period around each time in `at`: median of the near-g gaps of t within +-SPAN
    beats (the window is widened where there are fewer than MIN_GAPS)."""
    mids, gaps = _near_gaps(np.asarray(t, float), g)
    out = np.full(len(at), float(g))
    for n, q in enumerate(at):
        for w in (SPAN, 2 * SPAN, 4 * SPAN, 8 * SPAN):
            sel = gaps[np.abs(mids - q) <= w * g]
            if len(sel) >= MIN_GAPS:
                out[n] = float(np.median(sel))
                break
    return out


def _meter(dbt, g):
    """Beats per bar: the most common gap between consecutive detected downbeats, counted in
    main-period beats (so missed / extra beat detections do not change the count; gaps
    that are not near a whole number of beats are ignored). The tracker often puts
    downbeats on the half bar of a 4/4 song, while in a real 2/4 song a 4-beat gap only
    shows up where a downbeat was missed, so 2-beat gaps count as 4/4 once 4-beat gaps are
    a quarter of the two. Ties go to 4, then 3."""
    d = np.diff(np.asarray(dbt, float)) / g
    m = np.round(d)
    c = Counter(int(x) for x in m[(np.abs(d - m) < 0.25) & (m >= 2) & (m <= 7)])
    if c[2] and c[4] >= 0.25 * (c[2] + c[4]):
        c[4] += c.pop(2)
    return max(c, key=lambda k: (c[k], k == 4, k == 3)) if c else 4


def fit_beats(beats, downbeats, stats: dict | None = None):
    """Clean up a raw beat track and give every beat its position in the bar.

    Dynamic programme over (kept detection, position in the bar): between two kept
    detections k beats are assumed (k - 1 interpolated), paying for tempo deviation from the
    local period, for interpolated beats and for every dropped detection (duplicate,
    half-beat, off-beat); a bar starting off a detected downbeat, or a detected downbeat
    inside a bar, costs MISS_C / FALSE_C, and a bar of irregular length SWITCH_C. So
    missed beats are filled, doubled beats and double-tempo stretches are thinned out, an
    isolated half-bar downbeat is outvoted, and a real inserted 2/4 bar (the downbeats
    after it keep agreeing) is kept.

    Returns (times, estimated, position, ts): estimated[i] is True for an interpolated beat,
    position[i] is the beat's index in its bar (0 = downbeat).
    """
    beats = np.sort(np.asarray(beats, float))
    downbeats = np.sort(np.asarray(downbeats, float))
    cand = list(beats)
    for d in downbeats:  # every downbeat is a candidate beat
        if not len(beats) or np.min(np.abs(beats - d)) > 0.07:
            cand.append(float(d))
    t = np.unique(np.round(cand, 4))
    isdb = np.array([len(downbeats) > 0 and float(np.min(np.abs(downbeats - x))) <= 0.07 for x in t], bool)
    n = len(t)
    st = {} if stats is None else stats
    g = main_period(t)
    ts = _meter(t[isdb], g)
    if n < 2:
        st.update(detected=n, dropped=0, inserted=0, phase_jumps=0)
        return t, np.zeros(n, bool), np.zeros(n, int), ts

    # pass 1 measures tempo deviation against the song's main period (robust where the
    # detections are dense but off the grid), pass 2 against the local tempo of pass 1
    out, est, ph, path, jumps = _dp(t, isdb, np.full(n, g), ts)
    out, est, ph, path, jumps = _dp(t, isdb, local_period(out, g, t), ts)
    st.update(detected=n, dropped=n - len(path), inserted=int(est.sum()), phase_jumps=jumps)
    return out, est, ph, ts


def _dp(t, isdb, per, ts):
    """The dynamic programme of fit_beats for one tempo curve (per = local beat period at
    every detection). Returns (times, estimated, position, kept path, phase jumps)."""
    n = len(t)
    skip = np.where(isdb, SKIP_DB_C, SKIP_C)
    cum = np.concatenate([[0.0], np.cumsum(skip)])
    em = np.zeros((n, ts))
    em[:, 0] = np.where(isdb, 0.0, MISS_C)
    em[:, 1:] = np.where(isdb, FALSE_C, 0.0)[:, None]
    cost = cum[:n, None] + em  # a path starting at j drops every detection before it
    back = np.full((n, ts, 3), -1)  # (previous kept detection, k, its position)
    for j in range(1, n):
        best = cost[j].copy()
        bmax = best.max()
        for i in range(j - 1, max(-1, j - 128), -1):
            r = (t[j] - t[i]) / (0.5 * (per[i] + per[j]))
            if r > KMAX + 0.5:
                if i == j - 1:  # a long silence: nothing is filled in, the bar grid may restart after it
                    a = int(np.argmin(cost[i]))
                    c = cost[i, a] + SWITCH_C + em[j]
                    for q in np.flatnonzero(c < best):
                        best[q] = c[q]
                        back[j, q] = (i, 1, a)
                break
            sk = cum[j] - cum[i + 1]
            if cost[i].min() + sk >= bmax:
                continue
            k0 = max(1, int(round(r)))
            for k in range(max(1, k0 - 1), k0 + 2):
                v = cost[i] + sk + k * DEV_W * np.log2(r / k) ** 2 + INS_C * (k - 1)
                free = np.roll(v, k)  # free[q] = v[(q - k) % ts]: position advances by k
                a = int(np.argmin(v))
                c = np.minimum(free, v[a] + SWITCH_C) + em[j]
                for q in np.flatnonzero(c < best):
                    best[q] = c[q]
                    back[j, q] = (i, k, (q - k) % ts if free[q] <= v[a] + SWITCH_C else a)
                bmax = best.max()
        cost[j] = best

    end = cost + (cum[n] - cum[1:])[:, None]  # a path ending at j drops everything after
    j, q = np.unravel_index(int(np.argmin(end)), end.shape)
    path = []  # (detection, position, k)
    while j >= 0:
        i, k, p = back[j, q]
        path.append((int(j), int(q), int(k)))
        j, q = i, p
    path = path[::-1]
    out, est, ph = [t[path[0][0]]], [False], [path[0][1]]
    jumps = 0
    for (i, p, _), (j, q, k) in zip(path, path[1:]):
        for m in range(1, k):
            out.append(t[i] + (t[j] - t[i]) * m / k)
            est.append(True)
            ph.append((p + m) % ts)
        out.append(t[j])
        est.append(False)
        ph.append(q)
        jumps += q != (p + k) % ts
    return np.array(out), np.array(est), np.array(ph), path, int(jumps)


def build_bars(beats, downbeats, duration: float, stats: dict | None = None):
    """Group beats into bars. Returns (bars, time_signature).

    The raw beat track is cleaned up and every beat placed in its bar first (fit_beats). A
    bar whose beat count still differs from the time signature (a real 2/4 bar, a fermata, a
    free-tempo intro) is kept as fitted and marked "irregular": true; interpolated beats are
    listed in "beats_est" (indices into "beats"). `stats`, if given, receives the repair
    counts.
    """
    st = {} if stats is None else stats
    t, est, ph, ts = fit_beats(beats, downbeats, st)
    if not len(t):
        return [], 4
    starts = [i for i in range(len(t)) if ph[i] == 0]
    if not starts or starts[0] != 0:
        starts = [0] + starts
    groups = [list(range(s, e)) for s, e in zip(starts, starts[1:] + [len(t)])]
    ibi = np.diff(t)
    tail = float(np.median(ibi[-8:])) if len(ibi) else 0.5

    bars = []
    for n, g in enumerate(groups):
        bt = [float(t[i]) for i in g]
        if n + 1 < len(groups):
            end = float(t[groups[n + 1][0]])
        else:
            end = min(duration, bt[-1] + tail) if duration else bt[-1] + tail
            end = max(end, bt[-1] + 0.05)
        bar = {
            "index": len(bars),
            "start": round(bt[0], 3),
            "end": round(end, 3),
            "beats": [round(b, 3) for b in bt],
            "bpm": round(60.0 / float(np.mean(np.diff(bt + [end]))), 1),
        }
        if n == 0 and ph[0] != 0 and len(bt) < ts:
            bar["pickup"] = True
            bar["beat_offset"] = ts - len(bt)  # first beat's position inside a full bar
        elif len(bt) != ts and not (n + 1 == len(groups) and len(bt) < ts):  # short last bar = song end
            bar["irregular"] = True
        e = [k for k, i in enumerate(g) if est[i]]
        if e:
            bar["beats_est"] = e
        bars.append(bar)
    st.update(time_signature=int(ts), bars=len(bars), irregular=sum(1 for b in bars if b.get("irregular")))
    return bars, int(ts)
