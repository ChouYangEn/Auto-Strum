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


def onset_envelope(path, sr: int = 22050, hop: int = 512):
    """Onset strength of the accompaniment (no_vocals.wav), for the tempo-level check of
    build_bars. Returns (envelope, frames per second)."""
    import librosa

    y, sr = load_audio(path, sr=sr, mono=True)
    return librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop).astype(np.float32), sr / hop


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
# tempo level: beat_this sometimes tracks a whole song (or a long stretch) at the eighth-note
# level, with its "downbeats" every half bar. A stretch tracked faster than HALVE_BPM is halved
# (every other detection dropped, the ones the downbeats fall on kept) when the downbeats fit
# the halved grid and the onset envelope repeats every two tracked beats rather than every one
# (or the kept beats are clearly the accented ones, or, without audio, the tracker's bar is 8
# of its beats). Below HALVE_BPM nothing is halved: 120-130 BPM songs are often really fast.
HALVE_BPM = 140.0
HALVE_MIN = 16        # detections in a fast stretch before it is judged
HALVE_EVEN = 0.75     # share of its downbeat gaps that must be an even number of detections
HALVE_PERIOD = 1.15   # beat-synchronous onset autocorrelation at 2 beats / at 1 beat
HALVE_ACCENT = 1.3    # onset strength on the kept beats / on the dropped ones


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


def _meter(dbt, g, t=None, raw=None):
    """Beats per bar: the most common gap between consecutive detected downbeats, counted in
    local-period beats of t (so missed / extra beat detections and tempo changes do not change
    the count; gaps that are not near a whole number of beats are ignored). The tracker often
    puts downbeats on the half bar of a 4/4 song, while in a real 2/4 song a 4-beat gap only
    shows up where a downbeat was missed, so 2-beat gaps count as 4/4 once 4-beat gaps are
    a quarter of the two. A 2-beat gap holding 4 raw detections was tracked at double tempo
    (the tracker's own bar there is 4 of its beats, i.e. half a bar) and counts as 4.
    Ties go to 4, then 3."""
    dbt = np.asarray(dbt, float)
    if len(dbt) < 2:
        return 4
    mids = (dbt[1:] + dbt[:-1]) / 2
    per = local_period(t, g, mids) if t is not None and len(t) > 2 else np.full(len(mids), g)
    d = np.diff(dbt) / per
    m = np.round(d)
    ok = (np.abs(d - m) < 0.25) & (m >= 2) & (m <= 7)
    if raw is not None:
        raw = np.sort(np.asarray(raw, float))
        cnt = np.searchsorted(raw, dbt[1:] - 0.07) - np.searchsorted(raw, dbt[:-1] - 0.07)
        m[(m == 2) & (cnt >= 4)] = 4
    c = Counter(int(x) for x in m[ok])
    if c[2] and c[4] >= 0.25 * (c[2] + c[4]):
        c[4] += c.pop(2)
    return max(c, key=lambda k: (c[k], k == 4, k == 3)) if c else 4


def _beat_sync_ac(env, fps, b, nb=8):
    """Onset envelope resampled to nb points per tracked beat (gaps far from the median are
    blanked); returns its autocorrelation at 1 and at 2 beats."""
    b = np.asarray(b, float)
    gaps = np.diff(b)
    T = float(np.median(gaps))
    x = np.full((len(gaps), nb), np.nan)
    for i, (a, c) in enumerate(zip(b[:-1], b[1:])):
        if 0.7 * T < c - a < 1.4 * T:
            x[i] = np.interp((a + (c - a) * np.arange(nb) / nb) * fps, np.arange(len(env)), env)
    x = x.ravel() - np.nanmean(x)

    def ac(lag):
        u, v = x[:-lag], x[lag:]
        ok = ~np.isnan(u) & ~np.isnan(v)
        den = np.sqrt((u[ok] ** 2).sum() * (v[ok] ** 2).sum())
        return float((u[ok] * v[ok]).sum() / den) if ok.sum() > 2 * nb and den > 0 else 0.0

    return ac(nb), ac(2 * nb)


def _tempo_level(t, isdb, onset):
    """Halve stretches tracked at the eighth-note level (see HALVE_BPM). Returns (kept mask,
    decisions): one dict per stretch tracked faster than HALVE_BPM, with the evidence."""
    n = len(t)
    keep = np.ones(n, bool)
    out = []
    if n < HALVE_MIN:
        return keep, out
    d = np.diff(t)
    p = np.array([np.median(d[max(0, i - 8):i + 9]) for i in range(len(d))])  # tracker's local period
    fast = p < 60.0 / HALVE_BPM
    i = 0
    while i < len(d):
        if not fast[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(d) and fast[j + 1]:
            j += 1
        a, b = i, j + 1  # detections a..b
        i = j + 1
        if b - a + 1 < HALVE_MIN:
            continue
        idx = np.arange(a, b + 1)
        db = idx[isdb[idx]]
        dg = np.diff(db)
        bpm = 60.0 / float(np.median(d[a:b]))
        rec = {"start": round(float(t[a]), 2), "end": round(float(t[b]), 2), "from": round(bpm, 1),
               "to": round(bpm / 2, 1), "halved": False, "db_even": None, "db_period": None,
               "period_ratio": None, "accent": None}
        out.append(rec)
        if len(dg) < 2:
            continue
        rec["db_even"] = round(float(np.mean(dg % 2 == 0)), 2)
        rec["db_period"] = int(Counter(dg.tolist()).most_common(1)[0][0])
        # kept = even number of detections after the last downbeat (before the first: before it)
        ref = db[np.clip(np.searchsorted(db, idx, side="right") - 1, 0, None)]
        on = ((idx - ref) % 2 == 0) | isdb[idx]
        ev = rec["db_period"] == 8
        if onset is not None:
            env, fps = np.asarray(onset[0], float), float(onset[1])
            a1, a2 = _beat_sync_ac(env, fps, t[idx])
            rec["period_ratio"] = round(a2 / a1, 2) if a1 > 0 else (9.99 if a2 > 0 else 0.0)
            fr = np.clip(np.round(t[idx] * fps).astype(int), 0, len(env) - 1)
            acc = np.array([env[max(0, f - 2):f + 3].max() for f in fr])
            rec["accent"] = round(float(acc[on].mean() / max(acc[~on].mean(), 1e-9)), 2) if (~on).any() else None
            ev = ev or rec["period_ratio"] >= HALVE_PERIOD or (rec["accent"] or 0) >= HALVE_ACCENT
        if rec["db_even"] >= HALVE_EVEN and ev:
            rec["halved"] = True
            keep[idx[~on]] = False
    return keep, out


def fit_beats(beats, downbeats, stats: dict | None = None, onset=None):
    """Clean up a raw beat track and give every beat its position in the bar.

    Dynamic programme over (kept detection, position in the bar): between two kept
    detections k beats are assumed (k - 1 interpolated), paying for tempo deviation from the
    local period, for interpolated beats and for every dropped detection (duplicate,
    half-beat, off-beat); a bar starting off a detected downbeat, or a detected downbeat
    inside a bar, costs MISS_C / FALSE_C, and a bar of irregular length SWITCH_C. So
    missed beats are filled, doubled beats and double-tempo stretches are thinned out, an
    isolated half-bar downbeat is outvoted, and a real inserted 2/4 bar (the downbeats
    after it keep agreeing) is kept.

    Before that, stretches tracked at the eighth-note level are halved (_tempo_level; onset =
    (onset envelope, fps) of the accompaniment, optional) and the time signature is counted in
    local beats (_meter).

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
    raw, n0 = t, len(t)
    keep, level = _tempo_level(t, isdb, onset)
    t, isdb = t[keep], isdb[keep]
    n = len(t)
    st = {} if stats is None else stats
    st["tempo_level"] = level
    g = main_period(t)
    ts = _meter(t[isdb], g, t, raw)
    if n < 2:
        st.update(detected=n0, dropped=n0 - n, inserted=0, phase_jumps=0)
        return t, np.zeros(n, bool), np.zeros(n, int), ts

    # pass 1 measures tempo deviation against the song's main period (robust where the
    # detections are dense but off the grid), pass 2 against the local tempo of pass 1. A song
    # that changes tempo (one section at 70 BPM, the next at 90) has no single main period:
    # pass 1 is also run against the local tempo of the raw detections, and the fit with the
    # lower cost is kept (only tried where the local tempo is >11% off the main period for a
    # tenth of the song).
    best, raw_per = None, local_period(t, g, t)
    tempo_change = np.mean(np.abs(np.log2(raw_per / g)) > 0.15) >= 0.1
    for per in (np.full(n, g), raw_per) if tempo_change else (np.full(n, g),):
        out = _dp(t, isdb, per, ts)[0]
        r = _dp(t, isdb, local_period(out, g, t), ts)
        if best is None or r[-1] < best[-1] - 1e-9:
            best = r
    out, est, ph, path, jumps, _ = best
    st.update(detected=n0, dropped=n0 - len(path), inserted=int(est.sum()), phase_jumps=jumps)
    return out, est, ph, ts


def _dp(t, isdb, per, ts):
    """The dynamic programme of fit_beats for one tempo curve (per = local beat period at
    every detection). Returns (times, estimated, position, kept path, phase jumps, cost)."""
    n = len(t)
    skip = np.where(isdb, SKIP_DB_C, SKIP_C)
    cum = np.concatenate([[0.0], np.cumsum(skip)])
    em = np.zeros((n, ts))
    em[:, 0] = np.where(isdb, 0.0, MISS_C)
    em[:, 1:] = np.where(isdb, FALSE_C, 0.0)[:, None]
    cost = cum[:n, None] + em  # a path starting at j drops every detection before it
    back = np.full((n, ts, 3), -1)  # (previous kept detection, k, its position)
    shift = [(np.arange(ts) - s) % ts for s in range(ts)]  # shift[k % ts] = np.roll by k, faster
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
                free = v[shift[k % ts]]  # free[q] = v[(q - k) % ts]: position advances by k
                a = int(np.argmin(v))
                c = np.minimum(free, v[a] + SWITCH_C) + em[j]
                for q in np.flatnonzero(c < best):
                    best[q] = c[q]
                    back[j, q] = (i, k, (q - k) % ts if free[q] <= v[a] + SWITCH_C else a)
                bmax = best.max()
        cost[j] = best

    end = cost + (cum[n] - cum[1:])[:, None]  # a path ending at j drops everything after
    j, q = np.unravel_index(int(np.argmin(end)), end.shape)
    total = float(end[j, q])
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
    return np.array(out), np.array(est), np.array(ph), path, int(jumps), total


def build_bars(beats, downbeats, duration: float, stats: dict | None = None, onset=None):
    """Group beats into bars. Returns (bars, time_signature).

    The raw beat track is cleaned up and every beat placed in its bar first (fit_beats). A
    bar whose beat count still differs from the time signature (a real 2/4 bar, a fermata, a
    free-tempo intro) is kept as fitted and marked "irregular": true; interpolated beats are
    listed in "beats_est" (indices into "beats"). `stats`, if given, receives the repair
    counts and, in "tempo_level", the halving decisions. `onset` = onset_envelope(no_vocals)
    lets those use the audio (without it only an 8-beat tracker bar halves a stretch).
    """
    st = {} if stats is None else stats
    t, est, ph, ts = fit_beats(beats, downbeats, st, onset=onset)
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
