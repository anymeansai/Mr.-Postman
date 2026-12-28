"""Finds the beat grid, bar lines and drops of a drum & bass track from the audio alone.

It assumes one constant tempo, which is true for anything exported from a music program.
The tempo and the beat are measured to a few milliseconds. Which beat is "beat 1" and where
the drop is are educated guesses: `bar_ok` / `drop_ok` mean "the clues agree", never "certain",
so the screen should always let the person check them by ear.
"""
import numpy as np

from . import dsp

SR, HOP, NFFT = 44100, 256, 1024
FPS = SR / HOP                       # analysis frames per second (5.8 ms each)
LO, HI = 160.0, 180.0                # where drum & bass lives
DEFAULT_BPM = 174.0                  # only used when there is nothing to measure
MIN_SECONDS = 6.0                    # about 4 bars; less than this says nothing about bars
LEVEL_STEP = 0.1                     # seconds per value of analysis["level"]
PULSE_STEP = 0.05                    # seconds per value of analysis["pulse"]
BUILD = 4                            # bars without a drop's bass and drums: anything shorter is only a stop in it
EARLY = 0.03                         # a downbeat may sit this much before the first audible sample
ATTACK = 22                          # samples per attack value, 0.5 ms
FREQS = np.arange(NFFT // 2 + 1) * SR / NFFT


# ---------------------------------------------------------------- listening

def _magnitudes(y, block=4096):
    """Centred Hann STFT magnitudes (same framing as librosa), yielded in blocks to keep memory small."""
    frames = np.lib.stride_tricks.sliding_window_view(np.pad(y, NFFT // 2), NFFT)[::HOP]
    win = dsp.hann(NFFT).astype(np.float32)
    for i in range(0, len(frames), block):
        yield np.abs(dsp.rfft(frames[i:i + block] * win))


def _listen(y):
    """Everything the detector needs: per analysis frame the onset strength per band, the sub and full power
    and the mid-range spectrum, plus the attacks as log energy every 0.5 ms."""
    band = {k: (FREQS >= a) & (FREQS < b) for k, (a, b) in
            dict(kick=(30, 130), snare=(180, 5000), hat=(7000, 16000)).items()}
    mids = (FREQS > 180) & (FREQS < 2000)
    top = max(float(m.max()) for m in _magnitudes(y)) + 1e-9
    onset = {k: [] for k in band}
    sub, total, tone, last = [], [], [], None
    for m in _magnitudes(y):
        log = np.log1p(100 * m / top)
        rise = np.maximum(0, np.diff(log, axis=0, prepend=log[:1] if last is None else last))
        last = log[-1:]
        for k, b in band.items():
            onset[k].append(rise[:, b].mean(1))
        power = m ** 2
        sub.append(power[:, band["kick"]].sum(1))
        total.append(power.sum(1))
        tone.append(m[:, mids])
    onset = {k: np.concatenate(v).astype(np.float64) for k, v in onset.items()}
    return ({k: v / (v.std() + 1e-9) for k, v in onset.items()},
            np.concatenate(sub), np.concatenate(total), np.concatenate(tone), _attacks(y))


def _attacks(y):
    y = dsp.highpass(y, 4, 1000, SR)   # ignore bass
    return np.log10(np.add.reduceat(y ** 2, np.arange(0, len(y) - ATTACK, ATTACK)) + 1e-6)


def _going_on(heard, seconds):
    """How much is going on, every 0.05 s, busiest = 1: the hits that fall there, worth more with bass and volume
    behind them. A pad has no hits, so it stays low however loud it is, and a snare roll without bass ends up between."""
    cells = int(np.ceil(seconds / PULSE_STEP - 1e-9))
    if heard is None:
        return [0.] * cells
    onset, sub, total = heard[:3]
    # Little of the lowest band: a held bass note flickers there, more on one note than on another. Kicks click higher up too.
    hits = .2 * onset["kick"] + onset["snare"] + .6 * onset["hat"]
    # Chords, noise and hiss flicker all the time without being a hit. A hit lasts as long as an analysis window at
    # least, and sticks out of its surroundings.
    hits = dsp.uniform_filter1d(hits, NFFT // HOP + 1)
    hits = np.maximum(0, hits - dsp.percentile_filter(hits, 25, int(.3 * FPS)))
    hits = dsp.uniform_filter1d(hits, int(.35 * FPS))     # a beat long, so it does not blink
    v = hits / (np.percentile(hits, 99) + 1e-9)
    for power, quiet in ((sub, 24), (total, 30)):        # dB under the loud parts where it stops helping
        power = dsp.uniform_filter1d(power.astype(np.float64), int(.35 * FPS))
        v = v * (.7 + .3 * np.clip(1 + 10 * np.log10(power / (np.percentile(power, 95) + 1e-20) + 1e-12) / quiet, 0, 1))
    at = (np.arange(cells) + .5) * PULSE_STEP * FPS
    return [round(float(x), 3) for x in np.clip(np.interp(at, np.arange(len(v)), v), 0, 1)]


# ---------------------------------------------------------------- tempo

def _pulse(env, lo, hi, step):
    """How strongly the whole track pulses at 1x, 2x and 4x each tempo, phase kept from start to end. 1 = every hit."""
    n = int(round((hi - lo) / step)) + 1
    w = env - env.mean()
    s = sum(np.abs(dsp.zoom_fft(w, lo / 60 * h, hi / 60 * h, n, FPS)) for h in (1, 2, 4))
    return np.linspace(lo, hi, n), s / (np.abs(w).sum() + 1e-9)


def _scan(env, lo, hi):
    # The longer the song the sharper the peaks, so the steps shrink with it or the peak is missed.
    return _pulse(env, lo, hi, min(.1, 4 * FPS / len(env)))


def _peak(env, about, width=.15):
    """The exact tempo next to `about`."""
    c, s = _pulse(env, about - width, about + width, .005 * min(1, 100 * FPS / len(env)))
    i = int(s.argmax())
    if not 0 < i < len(c) - 1:
        return float(c[i])
    a, m, z = s[i - 1:i + 2]                             # parabola through the peak
    return float(c[i] + (c[1] - c[0]) * .5 * (a - z) / (a - 2 * m + z - 1e-12))


def _tempo(env):
    """Best tempo. One outside 160-180 has to pulse clearly stronger, and when nothing stands out it is 174."""
    c, s = _scan(env, 70, 200)
    inside = np.flatnonzero((c >= LO) & (c <= HI))
    i = inside[s[inside].argmax()]
    same = np.abs(c - c[i]) < 1.5                        # the top may lie just outside the range
    i = np.flatnonzero(same)[s[same].argmax()]
    other = (c < LO) | (c > HI)
    other &= ~same & (np.abs(c - c[i] / 2) > 1.5)
    j = np.flatnonzero(other)[s[other].argmax()]
    if s[j] > max(.12, 1.2 * s[i]):
        # Half and double tempo look alike; pick the one people would write down.
        return _peak(env, c[j] * (2 if c[j] < 85 else .5 if c[j] > 188 else 1), .3)
    best = _peak(env, c[i])
    if s[np.abs(c - DEFAULT_BPM).argmin()] > .9 * s[i] and not _trust_tempo(env, best):
        return DEFAULT_BPM
    return best


def _round_tempo(bpm, seconds):
    """174.003 was made at 174. Only rounds when that moves the beat less than 15 ms over the whole song."""
    for near in (round(bpm), round(bpm * 2) / 2):
        if abs(bpm - near) / bpm * seconds < .015:
            return float(near)
    return bpm


def _trust_tempo(env, bpm):
    """Does the audio back this tempo up? Fails on weak pulses, tempo changes and lookalikes (140 against 175)."""
    if abs(_peak(env, bpm) - bpm) / bpm * len(env) / FPS > .05:   # would drift by more than 50 ms
        return False
    c, s = _scan(env, min(70, bpm - 12), max(200, bpm + 12))
    own = np.abs(c - bpm) < .2
    rival = np.all([np.abs(c - bpm * k) > 1.5 for k in (.5, 1, 2)], axis=0)
    close = np.abs(c - bpm) < 12
    top = s[own].max()
    return bool(top > .12 and top > 2 * s[rival & close].max() and top > 1.05 * s[rival].max())


# ---------------------------------------------------------------- phase

def _fold(env, period, nb):
    """Average the envelope modulo `period` seconds."""
    k = ((np.arange(len(env)) / FPS / period) % 1 * nb).astype(int) % nb
    return np.bincount(k, env, nb) / np.maximum(1, np.bincount(k, minlength=nb))


def _attack_phase(e, beat, approx, use):
    """Millisecond beat position: average the energy around every loud beat and take the steepest rise."""
    fs = SR / ATTACK
    w = int(.025 * fs)
    acc, n = np.zeros(2 * w), 0
    for k in range(int((len(e) / fs - approx) / beat)):
        c = approx + k * beat
        i = int(round(c * fs))
        if use(c) and i - w >= 0 and i + w < len(e):
            acc += e[i - w:i + w]
            n += 1
    if n < 8:
        return approx
    g = np.convolve(np.diff(acc / n), np.hanning(9) / np.hanning(9).sum(), "same")
    return approx + (int(g.argmax()) + 1 - w) / fs


# ---------------------------------------------------------------- bars and drops
# From here on the song is a row of half-beats: `ph` = time of the first one, `h` = its length.

def _slices(ph, h, count):
    return [slice(int((ph + i * h) * FPS), int((ph + (i + 1) * h) * FPS) + 1) for i in range(count)]


def _levels(sub, total, cells):
    """Per half-beat in dB: sub level, sustained sub (median = bass, not kick hits), full level."""
    out = []
    for x, fn in ((sub, np.mean), (sub, np.median), (total, np.mean)):
        v = np.array([fn(x[c]) for c in cells], dtype=np.float64)
        out.append(10 * np.log10(v + 1e-4 * np.percentile(v, 95) + 1e-20))
    return out


def _step_score(levels, i, w):
    """How many dB louder the w half-beats after i are than the w before."""
    if i < 8 or i > len(levels[0]) - 16:
        return -1.
    t = sum(g * (np.mean(x[i:i + w]) - np.mean(x[max(0, i - w):i])) for x, g in zip(levels, (.3, .4, .3)))
    return t * min(1, i / w) ** .5


def _find_drops(levels, r, w=64):
    """Strong steps up into the loud part, on half-bar lines. Returns [(half-beat, dB)], earliest first."""
    idx = np.arange(r % 4, len(levels[0]), 4)
    sc = np.array([(_step_score(levels, i, w) + _step_score(levels, i, w // 2)) / 2 for i in idx])   # 8 and 4 bars
    lev = .3 * levels[0] + .4 * levels[1] + .3 * levels[2]
    p85, p10 = np.percentile(lev, 85), np.percentile(lev, 10)
    found = []
    for k in np.argsort(-sc):
        if sc[k] < 3:                                    # under 3 dB is not a drop
            break
        if any(abs(idx[k] - i) < 48 for i, _ in found):  # within 6 bars of a stronger one
            continue
        if np.mean(lev[idx[k]:idx[k] + 32]) > p85 - .35 * (p85 - p10):
            found.append((int(idx[k]), float(sc[k])))
    top = max([s for _, s in found], default=1.)
    return sorted((_where_it_steps(levels, i, idx), s) for i, s in found if s > .33 * top)


def _where_it_steps(levels, i, idx):
    """After a break of a bar or two the bars behind the drop score as well as the drop itself, as the stretches compared
    are longer than that. When nothing happens at i, the drop is where it gets louder at once, up to 3 bars away."""
    if _step_score(levels, i, 8) > 3:
        return i
    step, best = max((_step_score(levels, j, 8), int(j)) for j in idx if abs(j - i) <= 24)
    return best if step > 6 else i


def _with_drums(drops, pulse, beat):
    """A pad after a quiet intro is a big step up too. That is no drop when next to nothing goes on in the 8 bars after it
    and the song has a real one."""
    after = [np.mean(pulse[int(d["at"] / PULSE_STEP):int((d["at"] + 32 * beat) / PULSE_STEP) + 1]) for d in drops]
    return [d for d, much in zip(drops, after) if much >= .25 * max(after)]


def _with_a_build(drops, a):
    """Only the drops that something leads up to. A stop of two bars inside a drop, a switch or a drop that gets heavier is
    a big step up too, but nobody was waiting for it. And one that came in too softly to be noticed is added.
    `a` is the answer so far: the grid and `full`."""
    out = []
    for b, z, build in _stretches(_full(a)):
        if build >= BUILD and z - b >= BUILD:
            at = a["first_downbeat"] + b * 4 * a["beat"]
            # The steps are more exact when they are clear. A roll of kicks and snares makes them slow, and up to two bars early.
            # One bar before it is fine: some bass lines only get going in the second one.
            near = [d for d in drops if -5.2 < (d["at"] - at) / a["beat"] < (4.4 if d["sharp"] else 1.2)]
            out.append(max(near, key=lambda d: d["step"]) if near else
                       {"at": at, "step": 0., "moved": bool(drops) and drops[0]["moved"], "sharp": False})
    return out


def _bar_profile(env, ph, h, idx):
    """Average kick and snare strength on each 16th of the bar, over the half-beats in idx."""
    w = int(round(.018 * FPS))
    kick, snare, cnt = np.zeros((8, 2)), np.zeros((8, 2)), np.zeros(8) + 1e-9
    for i in idx:
        for s in range(2):
            j = int((ph + i * h + s * h / 2) * FPS)
            a, b = max(0, j - w), j + w
            if b < len(env["kick"]):
                kick[i % 8, s] += env["kick"][a:b].max()
                snare[i % 8, s] += env["snare"][a:b].max()
        cnt[i % 8] += 1
    unit = lambda x: (x - x.min()) / (np.ptp(x) + 1e-9)
    return unit((kick / cnt[:, None]).ravel()), unit((snare / cnt[:, None]).ravel())


def _pattern_scores(kick, snare):
    """For each of the 8 half-beats: how much the bar looks like drum & bass if it started there."""
    out = []
    for r in range(8):
        k, s = np.roll(kick, -2 * r), np.roll(snare, -2 * r)
        off = np.mean(s[[2, 6, 10, 14]])                 # snares do not sit on off-beats
        two = (s[4] + s[12]) - (s[0] + s[8]) / 2 - off + (k[0] - k[8]) + .5 * (k[10] - k[2])     # snare on 2 and 4
        half = 2 * s[8] - max(s[4], s[12]) - .5 * s[0] - off + (k[0] - k[8]) + .25 * (k[6] - k[14])   # half-time
        out.append(max(two, half))
    return np.array(out)


def _detect(heard, bpm=None, tick=lambda f: None):
    """The detector itself. Takes what `_listen` returns; `analyse` turns the raw findings into the public answer."""
    env, sub, total, tone, attacks = heard
    mix = env["kick"] + env["snare"] + .5 * env["hat"]
    seconds = len(mix) / FPS
    bpm = bpm or _round_tempo(_tempo(mix), seconds)
    tempo_ok = _trust_tempo(mix, bpm)
    beat = 60 / bpm
    h = beat / 2
    tick(.7)

    # Position inside a 16th note, then which 16th carries the beats and off-beats.
    ph16 = _fold(mix, beat / 4, 48).argmax() / 48 * beat / 4
    prof = _fold(env["kick"] + env["snare"], h, 96)
    prof = np.convolve(np.r_[prof[-3:], prof, prof[:3]], np.ones(5) / 5, "same")[3:-3]
    ph = max(((ph16 + j * beat / 4) % h for j in range(2)), key=lambda x: prof[int(x / h * 96) % 96])

    count = int((len(mix) / FPS - ph) / h)
    cells = _slices(ph, h, count)
    levels = _levels(sub, total, cells)
    lev = .3 * levels[0] + .4 * levels[1] + .3 * levels[2]
    lev = np.convolve(np.pad(lev, 4, mode="edge"), np.ones(9) / 9, "valid")   # over a bar, so off-beat bass is not split
    loud = lev > (np.percentile(lev, 90) + np.percentile(lev, 10)) / 2
    if loud.mean() < .15:
        loud[:] = True

    # Three independent clues for where bars start: drum pattern, level steps, chord changes.
    pat = _pattern_scores(*_bar_profile(env, ph, h, np.where(loud)[0]))
    struct = np.zeros(8)
    st = np.array([_step_score(levels, i, 32) for i in range(count)])
    top = st.max()
    if top > 3:
        for i in range(1, count - 1):
            if st[i] > .6 * top and st[i] == st[max(0, i - 24):i + 25].max():
                struct[i % 8] += st[i] / top
    b = np.array([np.log1p(50 * tone[c].mean(0) / tone.max()) for c in cells])
    b /= np.linalg.norm(b, axis=1, keepdims=True) + 1e-9
    hc, hn = np.zeros(8), np.zeros(8) + 1e-9
    for i in range(4, count - 4):
        hc[i % 8] += 1 - (b[i - 4:i].mean(0) * b[i:i + 4].mean(0)).sum()
        hn[i % 8] += 1
    hc /= hn
    hc = (hc - hc.mean()) / (hc.std() + 1e-9)
    tot = pat + .8 * np.minimum(struct, 2) + .25 * hc
    r = int(tot.argmax())
    tick(.85)

    bar = 4 * beat
    rough = ph + r * h

    def is_loud(t):
        i = int((t + .03 - ph) // h)
        return 0 <= i < count and loud[i]
    fb = _attack_phase(attacks, beat, rough % beat, is_loud)
    fb += round((rough - fb) / beat) * beat
    tick(.95)

    # Each drop gets its own bar check, which catches a half-bar inserted by the arrangement.
    drops = []
    for i, s in _find_drops(levels, r):
        near = [j for j in range(i, min(count, i + 128)) if loud[j]]
        p = _pattern_scores(*_bar_profile(env, ph, h, near))
        moved = (i - r) % 8 == 4 and p[(r + 4) % 8] > p[r]        # both clues must agree
        drops.append({"at": fb + (i - r) * h, "step": s, "moved": bool(moved), "sharp": _step_score(levels, i, 8) > 6})

    full = np.sqrt(total)
    start = np.flatnonzero(full > .004 * full.max())[0] / FPS
    fb -= np.floor((fb - (start - EARLY)) / bar) * bar
    order = np.sort(tot)
    return {"bpm": bpm, "tempo_ok": tempo_ok, "first_downbeat": float(fb), "sound_start": float(start), "drops": drops,
            "margin": float(order[-1] - order[-2])}      # how far the best bar position beats the next one


# ---------------------------------------------------------------- where it is full on

def _where_full(heard, d, pulse):
    """[[from, to]] in seconds: where bass and drums play together, the way they do in the drops of this song. A riser, a
    voice over light drums, a drum intro or a snare roll over a held note lack one of them, however loud they were made."""
    (env, sub, total, tone), bar = heard[:4], 240 / d["bpm"]
    one = max(0, d["first_downbeat"])
    bars = int((len(sub) / FPS - one) / bar)
    if bars < 1:
        return []
    edges = ((one + np.arange(bars + 1) * bar) * FPS).astype(int)
    per_bar = lambda x, how: np.array([how(x[y:z]) for y, z in zip(edges, edges[1:])], dtype=np.float64)
    db = lambda power: 10 * np.log10(power + 1e-12 * sub.max() + 1e-20)
    hits = between({"pulse": pulse, "first_downbeat": one, "beat": bar / 4}, np.arange(bars + 1) * 4)
    busy = hits >= .5 * np.percentile(hits, 90)
    level = db(per_bar(total, np.mean))
    quiet = np.clip(np.percentile(level[busy], 90) - level, 0, 10)           # some drops start softly, with everything in it

    # Bass is held. A kick is as loud down there, but gone again before the next one: so the quiet part of each half beat
    # counts, and that of the fullest beats, for a bass line may rest for the others. Loud kicks ring on: they stand out more
    # from what is held than they do where the bass is.
    held_of = lambda power: dsp.percentile_filter(power.astype(np.float64), 10, int(.18 * FPS))
    held = db(per_bar(held_of(sub), lambda x: np.percentile(x, 90)))
    kicks = db(per_bar(sub, lambda x: np.percentile(x, 95))) - held
    less = np.percentile(held[busy], 90) - held
    alone = kicks - np.median(kicks[busy & (less <= 2)])
    bass = less + 2 * np.maximum(0, alone - 3) <= 6 + .6 * quiet
    if not (bass & busy).any():
        return []
    # Some kicks ring on as loud as a bass. Drums alone they are when nothing sounds higher up between the hits, unlike in
    # the drops, and down there it is quieter than in those for half of the time.
    higher = db(per_bar(held_of((tone ** 2).sum(1)), lambda x: np.percentile(x, 90))) - level
    low = db(per_bar(sub, np.median))
    bass &= (higher > np.percentile(higher[bass & busy], 75) - 8) | (low > np.percentile(low[busy], 90) - 3.5)

    # As busy as usual are the drums of a drop. With fewer hits they are when the snares sit where they do in the drops,
    # or on the 3 for half time. The snares of a build come evenly.
    hits = hits / (np.median(hits[bass & busy]) + 1e-9)
    w = int(round(.018 * FPS))
    at = ((one + np.arange(16 * bars) * bar / 16) * FPS).astype(int)[:, None] + np.arange(-w, w)
    snare = env["snare"][np.clip(at, 0, len(sub) - 1)].max(1).reshape(bars, 16)
    like = _like_them(snare, np.flatnonzero(bass & (hits >= .8)))
    half = snare[:, 8] > 1.5 * np.maximum(snare[:, 4], snare[:, 12])
    drums = (hits >= .8) | (hits >= .62) & (less <= 2) | (hits >= .3) & (like >= .87) | (hits >= .45) & half
    # A cymbal on the drop hides them for a bar. There the bass comes in, and they are back in the next one.
    drums |= bass & ~np.r_[True, bass[:-1]] & np.r_[drums[1:], False]
    return [[round(float(one + y * bar), 3), round(float(one + z * bar), 3)] for y, z in _rows(_smooth(bass & drums))]


def _like_them(snare, sure):
    """How much the snares of each bar sit where they do in the bars we are sure of, the next ones or all of them. 1 = the same."""
    if not len(sure):
        return np.zeros(len(snare))

    def even(x):
        x = x - x.mean(-1, keepdims=True)
        return x / (np.sqrt((x ** 2).sum(-1, keepdims=True)) + 1e-9)
    one, every = even(snare), even(snare[sure].mean(0))
    out = one @ every
    for b, row in enumerate(one):
        soon = sure[sure > b][:16]
        if len(soon) >= 4:
            out[b] = max(out[b], row @ even(snare[soon].mean(0)))
    return out


# ---------------------------------------------------------------- second opinion

def _jumps(sub, total, beat):
    """[(seconds, dB, sharpness)] of the moments the music suddenly gets louder, to a few milliseconds.

    New sections start on beat 1 whatever the drums do, so this checks the bar lines independently.
    """
    n, bar, one = len(total), int(round(4 * beat * FPS)), int(beat * FPS)
    if n < 3 * bar:
        return []
    rise = np.zeros(n)                                   # one bar after against one bar before
    i = np.arange(bar, n - bar)
    power = np.zeros(n + 1)
    for p in (sub, total):
        p = p / (np.percentile(p, 95) + 1e-20)
        c = np.r_[0, np.cumsum(p, dtype=np.float64)]
        rise[i] += 5 * np.log10((c[i + bar] - c[i] + 1e-4 * bar) / (c[i] - c[i - bar] + 1e-4 * bar))
        power += c
    out = []
    for _ in range(8):
        k = int(rise.argmax())
        if rise[k] < 6:
            break
        j = np.arange(max(one, k - int(2.2 * one)), min(n - one, k + int(2.2 * one)))
        edge = 10 * np.log10((power[j + one] - power[j] + .003 * one) / (power[j] - power[j - one] + .003 * one))
        out.append((float(j[edge.argmax()] / FPS), float(rise[k]), float(edge.max())))
        rise[max(0, k - 4 * bar):k + 4 * bar] = 0
    return out


def _wrap(x, period):
    return (x + period / 2) % period - period / 2


def _settle(d, sub, total):
    """Checks the detector's bars and drops against the loudness jumps.

    Returns (first downbeat, drop times, bar_ok, drop_ok).
    """
    beat = 60 / d["bpm"]
    bar, first = 4 * beat, d["first_downbeat"]
    jumps = [j for j in _jumps(sub, total, beat) if j[2] >= 4]
    off = [_wrap(t - first, bar) / beat for t, _, _ in jumps]     # beats away from our bar lines
    on = sum(abs(o) < .12 for o in off)

    # When two or more jumps agree with each other and none agrees with us, they are probably right.
    # Not when the drums are clear, though: a fill before every drop also gives early jumps. Only "a 16th
    # late" is never a fill.
    shift = 0
    if off and not on:
        same = max(([p for p in off if abs(_wrap(p - o, 4)) < .08] for o in off), key=len)
        by = round((same[0] + np.median([_wrap(p - same[0], 4) for p in same])) * 4) / 4
        if len(same) > 1 and (by == .25 or d["margin"] < .75):
            shift = by
    first += shift * beat

    line = lambda t: round((t - first) / bar)
    found = []
    moved = [x["moved"] for x in d["drops"]]
    if moved and moved[0]:                               # half a bar was added before the drop: the drop decides
        first += 2 * beat
    for x in d["drops"]:
        if x["moved"] != moved[0] or x["at"] < d["sound_start"] + 1.5 * bar:   # off the bars, or just the song starting
            continue
        # A bar of drums after a quiet part jumps too. It is only the fill when the bass comes in with a jump of its own.
        near = [j for j in jumps if -(.6 if x["sharp"] else 1.4) * bar < j[0] - x["at"] < 1.4 * bar]
        t, proof = (max(near, key=lambda j: j[1])[0], True) if near else (x["at"], False)
        n = line(t + .01)
        if not proof and n % 4 == 3 and (n + 1) % 8 == 0:         # a loud fill in the bar before looks like the drop
            t, n = t + bar, n + 1
        found.append((t, n, proof, x["step"]))
    bar_ok = not shift and not any(moved) and on > 0 and on >= len(off) - on and d["margin"] > .3
    drop_ok = bool(found) and (found[0][2] or found[0][3] > 8) and found[0][1] % 4 == 0
    return float(first), [float(f[0]) for f in found], bool(bar_ok), bool(bar_ok and drop_ok)


# ---------------------------------------------------------------- the public answer

class BeatsError(Exception):
    """The message is plain words for the screen."""


def analyse(path, bpm=None, on_progress=None):
    """Listen to a song file. `on_progress` gets a number from 0 to 1.

    tempo_ok, bar_ok and drop_ok mean "the clues agree". When one is False, ask the person to check;
    when it is True the answer is very likely right, but still let them hear it.
    Besides the documented keys the answer holds "level" (loudness every 0.1 s, so the bar energies can
    follow when the grid moves), "pulse" (how much is going on every 0.05 s, for `busy`), "full" (from where to
    where bass and drums play together, for `builds`), "heard_drops" (where the drops sounded, before snapping to bars)
    and "by_hand" (somebody put the first drop there).
    """
    from . import ff
    tick = on_progress or (lambda f: None)
    bpm = _check_bpm(bpm)
    y = ff.decode_audio(path, SR)
    tick(.15)
    out = _analyse_audio(y, bpm, lambda f: tick(.15 + .85 * f))
    tick(1.0)
    return out


def _check_bpm(bpm):
    if bpm is None:
        return None
    try:
        bpm = float(bpm)
    except (TypeError, ValueError):
        bpm = 0.
    if not 40 <= bpm <= 300:                             # also catches nan
        raise BeatsError("Type the tempo as a number between 40 and 300, for example 174.")
    return bpm


def listen_again(path, analysis):
    """For songs analysed by an older version: the same answer with `pulse` and `full` added, and without the drops that are
    none. The beat, the drop that was put somewhere by hand and everything else the person set stay as they are."""
    from . import ff
    y, seconds, peak = _measure(ff.decode_audio(path, SR))
    heard = _listen(y) if _enough(seconds, peak) else None
    a = {**analysis, "pulse": _going_on(heard, seconds), "full": []}
    if heard is None:
        return a
    d, steps, real = _steps(heard, a, a["bpm"])
    a["full"] = d["full"]
    (_, then, _, sure_then), (_, now, _, sure_now) = (_settle({**d, "drops": x}, heard[1], heard[2]) for x in (steps, real))
    was = a.get("heard_drops", a["drops"])
    if a.get("by_hand") is None:                         # sure of its first drop, but it is not the one that was found
        a["by_hand"] = bool(a["drop_ok"] and was) and not (sure_then and abs(was[0] - then[0]) < .005)
    if not real:
        return a
    now = [next((t for t in was if abs(t - at) < a["beat"]), at) for at in now]       # the ones that stay do not move
    if a["by_hand"]:
        now = [was[0], *(t for t in now if t > was[0] + 20 * a["beat"])]
    if now == was:
        return a
    gone = set(was) - set(now)
    past = [{**p, "heard_drops": [t for t in p["heard_drops"] if t not in gone] or now} for p in a.get("past", [])]
    return _finish({**a, "heard_drops": now, "drop_ok": a["by_hand"] or bool(a["tempo_ok"] and sure_now), **({"past": past} if past else {})})


def _steps(heard, a, bpm, tick=lambda f: None):
    """(what the detector says, with `full`, its drops, only the ones with a build before them). `a` has `pulse`."""
    d = _detect(heard, bpm, tick)
    d["full"] = _where_full(heard, d, a["pulse"])
    steps = _with_drums(d["drops"], a["pulse"], 60 / d["bpm"])
    grid = {k: d[k] for k in ("bpm", "sound_start", "first_downbeat", "full")}
    return d, steps, _with_a_build(steps, _finish({**a, "heard_drops": [], **grid}))


def _measure(y):
    y = np.nan_to_num(np.asarray(y, dtype=np.float32), posinf=0, neginf=0)
    return y, len(y) / SR, float(np.abs(y).max()) if len(y) else 0.


def _enough(seconds, peak):
    """Silence and snippets say nothing about beats."""
    return peak >= 1e-3 and seconds >= MIN_SECONDS


def _analyse_audio(y, bpm=None, tick=lambda f: None):
    y, seconds, peak = _measure(y)
    out = {"bpm": bpm or DEFAULT_BPM, "duration": seconds, "level": _loudness(y), "waveform": _waveform(y, peak),
           "pulse": _going_on(None, seconds), "full": [],
           "first_downbeat": 0., "sound_start": 0., "heard_drops": [], "drops": [],
           "tempo_ok": False, "bar_ok": False, "drop_ok": False, "by_hand": False}
    if not _enough(seconds, peak):                       # a plain grid from the first sound
        if peak >= 1e-3:
            out["sound_start"] = out["first_downbeat"] = float(np.argmax(np.abs(y) > .02 * peak)) / SR
        return _finish(out)

    heard = _listen(y)
    tick(.6)
    out["pulse"] = _going_on(heard, seconds)
    d, steps, real = _steps(heard, out, bpm, tick)       # a song without any real drop keeps the best it has
    first, drops, bar_ok, drop_ok = _settle({**d, "drops": real or steps}, heard[1], heard[2])
    # Outside 160-180 there is no telling a tempo from its half or double, so ask.
    tempo_ok = d["tempo_ok"] and (bpm is not None or LO <= d["bpm"] <= HI)
    out.update(bpm=d["bpm"], first_downbeat=first, sound_start=d["sound_start"], heard_drops=drops, full=d["full"],
               tempo_ok=tempo_ok, bar_ok=tempo_ok and bar_ok, drop_ok=tempo_ok and drop_ok)
    return _finish(out)


def _loudness(y):
    """RMS every 0.1 s, loudest = 1."""
    n = int(SR * LEVEL_STEP)
    if not len(y):
        return []
    v = np.sqrt(np.add.reduceat(y.astype(np.float64) ** 2, np.arange(0, len(y), n)) / n)
    return [round(float(x), 3) for x in v / (v.max() + 1e-12)]


def _waveform(y, peak, points=1500):
    """Peaks for drawing, loudest = 1."""
    if not len(y):
        return []
    edges = np.linspace(0, len(y), min(points, len(y)) + 1).astype(int)[:-1]
    return [round(float(x), 3) for x in np.maximum.reduceat(np.abs(y), edges) / max(peak, 1e-9)]


def _finish(a):
    """Puts everything that depends on the grid in step with bpm and first_downbeat."""
    a = dict(a)
    a["bpm"] = float(a["bpm"])
    a["beat"] = 60 / a["bpm"]
    bar = 4 * a["beat"]
    first = a["first_downbeat"]
    first -= np.floor((first - (a["sound_start"] - EARLY)) / bar + 1e-9) * bar
    if first < 0:
        # Songs that start right on beat 1 measure a hair early. Longer than that and bar 1 is not in the file.
        first = 0. if first > -.012 else first + bar
    a["first_downbeat"] = float(first)
    # An exact loop may come out a hair short (one video frame at most), and its last bar should still count.
    a["bars"] = max(0, int((a["duration"] - first + 1 / 30) / bar))
    last = max(0, a["bars"] - 1)
    snap = lambda t: float(first + min(max(round((t + .01 - first) / bar), 0), last) * bar)
    a["heard_drops"] = [float(t) for t in a.get("heard_drops", a["drops"])]
    a["drops"] = sorted({snap(t) for t in a["heard_drops"]}) if a["bars"] else []
    a["energy"] = _bar_energy(a, bar)
    return a


def _bar_energy(a, bar):
    """Loudness per bar, loudest = 1, from the fixed 0.1 s steps so it can be redone after every nudge."""
    level = a.get("level")
    if not a["bars"]:
        return []
    if not level:                                        # an older or hand-made analysis: keep what is there
        return (list(a.get("energy") or []) + [0.] * a["bars"])[:a["bars"]]
    total = np.r_[0, np.cumsum(np.square(level))]
    edges = (a["first_downbeat"] + np.arange(a["bars"] + 1) * bar) / LEVEL_STEP
    power = np.maximum(0, np.diff(np.interp(edges, np.arange(len(total)), total)))
    return [round(float(x), 3) for x in np.sqrt(power / (power.max() + 1e-12))]


def between(analysis, places):
    """How much is going on from each of these places to the next one, as it is in `pulse`. The places are beats, counted
    from the first bar line of the grid as it is now. [] for an analysis without `pulse`."""
    pulse = analysis.get("pulse")
    if not pulse:
        return np.zeros(0)
    total, places = np.r_[0, np.cumsum(pulse)], np.asarray(places, dtype=float)
    at = (analysis["first_downbeat"] + places * analysis["beat"]) / PULSE_STEP
    steps = np.diff(places) * analysis["beat"] / PULSE_STEP
    return np.maximum(0, np.diff(np.interp(at, np.arange(len(total)), total))) / np.maximum(steps, 1e-9)


def busy(analysis):
    """How much is going on in each half bar of the grid as it is now, busiest = 1. [] for an analysis without `pulse`."""
    if not analysis["bars"]:
        return []
    v = between(analysis, np.arange(2 * analysis["bars"] + 1) * 2)
    return [round(float(x), 3) for x in v / (v.max(initial=0) + 1e-12)]


# ---------------------------------------------------------------- build-ups

def _full(a):
    """For each bar: do bass and drums play together there? Songs that were analysed before `full` was noted have to do with
    how loud and how busy they are."""
    bars = a["bars"]
    if a.get("full") is not None:
        edges = a["first_downbeat"] + np.arange(bars + 1) * 4 * a["beat"]
        inside = sum((np.clip(edges, y, z) for y, z in a["full"]), np.zeros(bars + 1))
        return np.diff(inside) > 2 * a["beat"]
    if not bars:
        return np.zeros(0, bool)
    level = np.asarray((list(a.get("energy") or []) + [1.] * bars)[:bars], dtype=float)
    pulse = between(a, np.arange(bars + 1) * 4)
    if not len(pulse):
        pulse = np.ones(bars)
    loud = level >= .63 * np.percentile(level, 90)       # 4 dB
    usual = pulse[loud & (pulse >= .5 * np.percentile(pulse, 90))]
    return loud & (pulse >= .54 * (np.median(usual) if len(usual) else 1))


def _smooth(full):
    """One bar alone says nothing, whether it is with or without drums."""
    beside = lambda x: (np.r_[False, x[:-1]], np.r_[x[1:], False])
    full = full | np.logical_and(*beside(full))
    return full & np.logical_or(*beside(full))


def _rows(full):
    """[(first bar, bar after the last)] of the bars that are full."""
    edges = np.flatnonzero(np.diff(np.r_[False, full, False])).tolist()
    return list(zip(edges[::2], edges[1::2]))


def _stretches(full):
    """The drops as one hears them, stops and switches included: [(first bar, bar after the last, bars of build before it)]."""
    out = []
    for b, z in _rows(_smooth(full)):
        if out and b - out[-1][1] < BUILD:
            out[-1][1] = z
        else:
            out.append([b, z, b - (out[-1][1] if out else 0)])
    return [tuple(x) for x in out]


def builds(analysis):
    """For each of the `drops`: (how many bars of build are right before it, how many bars it lasts). 0 bars of build when
    it comes in the middle of a drop, 1 to 3 when there is only a stop before it."""
    full = _full(analysis)
    found = _builds(analysis, full)
    if by_hand(analysis) and found[0][1] < BUILD:
        found = _builds(analysis, full | _goes_on(analysis))
    return found


def by_hand(analysis):
    """Did somebody put the first drop there? Before 1.5 that was not noted: then it was, when it is sure and does not sound
    like one. For the program itself a drop has to last."""
    if not analysis["drops"] or not analysis.get("drop_ok"):
        return False
    mine = analysis.get("by_hand")
    return _builds(analysis, _full(analysis))[0][1] < BUILD if mine is None else mine


def _goes_on(a):
    """For each bar: is it still the drop that somebody put there, whatever that sounds like? It goes on as it began, or
    with more, until 4 bars in a row have only half as much."""
    bars = np.arange(a["bars"] + 1)
    first = min(_bar_of(a, a["drops"][0]), a["bars"] - 1)
    out = bars[:-1] >= first
    for v in (between(a, bars * 4), np.asarray(a.get("energy") or [], dtype=float)[:a["bars"]]):
        if len(v) == a["bars"]:
            out &= v >= .5 * np.median(v[first:first + BUILD])
    out[first:first + BUILD] = True
    return out & (bars[:-1] < next((b for b in range(first, a["bars"]) if not out[b:b + BUILD].any()), a["bars"]))


def _bar_of(a, at):
    return round((at - a["first_downbeat"]) / (4 * a["beat"]))


def _builds(a, full):
    stretches, out = _stretches(full), []
    for d in (_bar_of(a, at) for at in a["drops"]):
        # Two bars early or late is the same drop: a fill of kicks and snares before it sounds nearly like one.
        here = next(((b, z, build) for b, z, build in stretches if b - 2 <= d < z), None)
        if here and d <= here[0] + 2:
            out.append((max(0, here[2] + d - here[0]), here[1] - d))
        else:
            before = full[:d][::-1]
            out.append((int(before.argmax()) if before.any() else d, here[1] - d if here else 0))
    return out


# ---------------------------------------------------------------- the person knows better

STEPS = 40                                           # that many corrections can be undone


def _correct(analysis, **new):
    """One correction by the person. What was there before goes to `past`, for `undo`.

    The drops stay where they sounded (`heard_drops`) and only take the nearest line of the new grid. So they never
    wander through the song, however often the grid is moved.
    """
    a = {"heard_drops": analysis["drops"], "by_hand": None, **analysis}
    was = {k: a[k] for k in ("bpm", "tempo_ok", "first_downbeat", "heard_drops", "bar_ok", "drop_ok", "by_hand", "full") if k in a}
    b = _finish({**a, **new})
    lines = lambda x: [x["bpm"], x["first_downbeat"], *x["drops"]]
    if len(b["drops"]) != len(a["drops"]) or max(map(abs, np.subtract(lines(b), lines(a)))) > .0005:   # else nobody sees a change
        b["past"] = [*a.get("past", []), was][-STEPS:]
    return b


def undo(analysis):
    """Exactly what was there before the last correction."""
    if not analysis.get("past"):
        raise BeatsError("There is nothing to undo.")
    *past, was = analysis["past"]
    return _finish({**analysis, "by_hand": None, **was, "past": past})


def nudge(analysis, beats):
    """Slide the whole grid by some beats (0.25, -1, ...)."""
    return _correct(analysis, first_downbeat=analysis["first_downbeat"] + float(beats) * analysis["beat"])


def set_downbeat(analysis, at_s, exact=False):
    """The person showed where beat 1 is.

    Tapped along with the music, fingers and speakers are tens of milliseconds off while the measured beats are not, so
    the tap only picks which beat is beat 1. Without a trustworthy beat the tap itself is all there is. `exact` is for
    a line that was dragged there: then every millisecond is meant.
    """
    at, first, beat = float(at_s), analysis["first_downbeat"], analysis["beat"]
    if analysis["tempo_ok"] and not exact:
        at = first + round((at - first) / beat) * beat
    return _correct(analysis, first_downbeat=at, bar_ok=True)


def set_drop(analysis, at_s):
    """The person pointed at the drop. It goes on the nearest bar line and becomes the first drop."""
    at = min(max(float(at_s), 0.), analysis["duration"])
    # Anything earlier, or right behind it, was a wrong guess for the same moment.
    later = [t for t in analysis.get("heard_drops", analysis["drops"]) if t > at + 20 * analysis["beat"]]
    return _correct(analysis, heard_drops=[at, *later], drop_ok=True, by_hand=True)


def set_bpm(analysis, path, bpm):
    """The person typed the tempo: listen again with it fixed. Lines they moved themselves stay where they are at the drop."""
    if bpm is None:
        raise BeatsError("Type the tempo as a number between 40 and 300, for example 174.")
    new = analyse(path, bpm=bpm)
    if analysis.get("past"):
        new.update({k: analysis[k] for k in ("heard_drops", "bar_ok", "drop_ok")}, by_hand=analysis.get("by_hand"),
                   first_downbeat=(analysis["drops"] or [analysis["first_downbeat"]])[0])
    return _correct(analysis, **new)
