"""Turns a song's beat grid and a pile of clips into one exact cut list per video, and changes one afterwards.

Every time here is counted in beats from a bar line and turned into a frame only once, so rounding
never adds up: each cut is within half a frame of its beat, however long the video is.

How a video gets its shape:
  the track says how fast the pictures change: a video has the parts that the song has there, each with its level, 0 to 4,
  the flow says how they change: in which rhythm, with whose clips, what happens before the drop and at the end.
"""
import copy
import itertools
import math
import random

import numpy as np

from . import beats, layers, textart, words

FPS = 30
WIDTH, HEIGHT = 1080, 1920
SECONDS = 15                         # as long as TikTok's own default
SHORTEST, LONGEST = 5, 60            # seconds
LONGEST_FADE = 5                     # seconds
TAIL = 0.05                          # seconds left alone at the end of a clip, where files are often a frame short
BLINK = 6                            # frames: no picture at the very end is shorter than this

# How often each look turns up. Neighbours never share one, so nothing here can dominate.
STYLES = {"outline": 1, "white_box": 1, "black_box": 1, "big_center": 1, "plain": .7, "neon": .4}
# The strong ones are for people who pick them: a whole page of red videos is a statement.
GRADES = {"none": 3, "punch": 3, "warm": .8, "cold": .8, "mono": 0, "gritty": 0, "vhs": 0, "night": 0, "red": 0, "faded": .5}
COVERS = {"endcard": 1.5, "center": 1, "poster": 1}                     # "none" only without cover art. The small "corner" is for
                                                                        # people who pick it: at the end it looks like a mistake
ENDCARD = "endcard"                                                     # the one with the song's name over it and words under it
ALL_COVERS = {*COVERS, "corner"}
BIG = ("endcard", "center", "poster")                                   # these cover the middle of the picture
ARTWORK = "artwork"                  # the "clip_id" of a picture that is the artwork

PACES = {"calm": -1, "auto": 0, "hard": 1}
TRANSITIONS = ("cut", "zoom", "flash", "glitch", "shake", "whip", "fade")
FRAMES = {"cut": 0, "zoom": 8, "flash": 3, "glitch": 4, "shake": 5, "whip": 6, "fade": 20}     # at most

# The order matters: "another shape" takes the next one that suits, and neighbours here look nothing alike.
FLOWS = {
    "straight": "Straight in",
    "answer": "Two clips take turns",
    "runup": "Speeds up",
    "drums": "On the drums",
    "breakdown": "Calm, then the drop",
    "threes": "Three quick, one long",
    "freeze": "Stop before the drop",
    "jump": "Jump cuts",
    "quick": "Short build",
    "hold": "Hold, then burst",
    "swing": "Off the beat",
    "stutter": "Stutter",
    "drift": "Slow and deep",
}
ONE = "one"                          # a single clip runs from start to end. Only when somebody asks for it
OLD = "old"                          # what a video from before the flows is called
OTHER_FLOWS = {ONE: "One clip", OLD: "As it was"}


class PlanError(Exception):
    """The message is plain words for the screen."""


# ---------------------------------------------------------------- the parts of the song

SPLIT = .03                          # how much better the parts must fit before there is one more of them
CALM, BUSY = (.12, .3, .6), 3        # up to where a part is level 0, 1 and 2, and what is above that


def _mean(values):
    return sum(values) / len(values)                     # these lists are tiny, and numpy is slow with those


def _bar(analysis):
    return 4 * analysis["beat"]


def _bar_index(analysis, t):
    return round((t - analysis["first_downbeat"]) / _bar(analysis))


def _going_on(analysis, drops):
    """For each bar: how much is going on, from 0 to 1 = the calmest and the busiest this song gets."""
    bars = max(1, analysis["bars"])
    v = beats.between(analysis, np.arange(bars + 1) * 4)
    if not len(v):
        e = [float(x) for x in (analysis.get("energy") or [])[:bars]]
        v = np.array(e + [1.] * (bars - len(e)))
    else:
        # What the drums do in the last two beats is what people hear before a drop: a stop, or a fill. (Not the very
        # last half beat, where the drop itself can be heard already.) Compared with the same beats of the bars before it.
        for d in (d for d in drops if d >= 4):
            ends = beats.between(analysis, [p for b in range(d - 4, d) for p in (4 * b + 2, 4 * b + 3.5)])[::2]
            usual, whole, last = v[d - 4:d - 1].mean(), v[d - 1] - v[d - 4:d - 1].mean(), ends[3] - ends[:3].mean()
            v[d - 1] = max(0, usual + max(whole, last, key=abs))
    low, high = np.percentile(v, (5, 95))
    # A song that is full on from start to end has no calm parts, however small differences look big then.
    return np.clip(1 - (high - v) / max(high - low, .5 * high, 1e-9), 0, 1.1)


def _changes_in(x):
    """Where a row of bars changes: the parts it falls into when each is as even as possible, and another one has to be
    worth it. A change of one bar has to be a big one, a change that stays may be small."""
    sums, squares = np.r_[0, np.cumsum(x)], np.r_[0, np.cumsum(x * x)]
    best, back = np.zeros(len(x) + 1), [0]
    for z in range(1, len(x) + 1):
        a = np.arange(z)
        cost = best[:z] + SPLIT + squares[z] - squares[a] - (sums[z] - sums[a]) ** 2 / (z - a)
        back.append(int(cost.argmin()))
        best[z] = cost.min()
    out, z = [], len(x)
    while z:
        z = back[z]
        out.append(z)
    return out[::-1]


def _song_parts(analysis):
    """What the track does, as [(first bar, bar after the last, how busy, level)]. A drop always starts a part."""
    drops = {_bar_index(analysis, d) for d in analysis.get("drops") or []} & set(range(max(1, analysis["bars"])))
    x = _going_on(analysis, drops)
    # The bar before a drop counts for itself as soon as it differs: people hold their breath there, or drum along.
    last = {d - 1 for d in drops if d >= 4 and abs(x[d - 1] - x[d - 4:d - 1].mean()) > .1}
    lines = sorted({0, len(x), *drops, *last})
    cuts = [a + e for a, z in zip(lines, lines[1:]) for e in _changes_in(x[a:z])] + [len(x)]
    parts = [(a, z, float(x[a:z].mean())) for a, z in zip(cuts, cuts[1:])]
    level = [sum(v >= top for top in CALM) for _, _, v in parts]
    loud = [v for (a, z, _), n in zip(parts, level) if n == BUSY for v in x[a:z]]
    if loud:                                             # and among the busy parts, the busiest ones
        low, high = np.percentile(loud, (10, 90))
        if high - low > .08:
            level = [n + (n == BUSY and v > low + .7 * (high - low)) for (_, _, v), n in zip(parts, level)]
    out = []
    for (a, z, v), n in zip(parts, level):
        if out and out[-1][3] == n and a not in drops:
            first, _, before, _ = out.pop()
            a, v = first, (before * (a - first) + v * (z - a)) / (z - first)
        out.append((a, z, v, int(n)))
    return out


# ---------------------------------------------------------------- where in the song

# How long the wait for a drop may be, in bars, and how much worse than the best one each is. Never without one. A video of
# half a minute has room for a whole build, and those are 8 bars long. In a shorter one half of that is enough.
WAITS = {1: .8, 2: .7, 3: .5, 4: 0, 5: .55, 6: .3, 7: .5}
LONG_WAITS = {1: .8, 2: .6, 3: .5, 4: .3, 5: .3, 6: .2, 7: .25, 8: 0}
LONGEST_BUILD = max(LONG_WAITS)
# The same for a song without a drop: how long it may take until it gets busier.
RISES = {1: .5, 2: .26, 3: .22, 4: 0, 5: .3, 6: .12, 7: .3, 8: .02}


def _seconds(wanted):
    return min(max(float(wanted), SHORTEST), LONGEST) if type(wanted) in (int, float) and wanted == wanted else SECONDS


def _room(analysis):
    """How many frames there are from the first bar line to the end of the song."""
    return max(0, math.floor((analysis["duration"] - analysis["first_downbeat"]) * FPS + 1e-6))


def _frames(analysis, seconds):
    """Video length in frames. A shorter song gives what it has."""
    frames = min(round(seconds * FPS), _room(analysis))
    if frames < SHORTEST * FPS:
        raise PlanError(f"This song is too short to make a video from. It has to be at least {SHORTEST} seconds long.")
    return frames


def _begun(frames, long):
    """How many beats or bars a video has, counting the last one that was begun. `long`: how many seconds each is. One
    frame more or less comes from rounding."""
    return max(1, math.ceil((frames - 1) / FPS / long))


def _last_start(analysis, frames):
    """The last bar a video of this length can start on."""
    return max(0, math.floor((_room(analysis) - frames) / FPS / _bar(analysis) + 1e-9))


def _longest_build(bars):
    """How many bars may come before the drop: about two fifths of the video, and never two thirds."""
    return int(min(LONGEST_BUILD, max(2, .4 * bars + .3), bars * 2 / 3 + 1e-9))


def _waits(bars):
    """The waits for a drop that a video this long has room for. 15 seconds take one of 5 bars too: more than half is drop then."""
    longest = _longest_build(bars)
    return LONG_WAITS if longest == LONGEST_BUILD else {d: w for d, w in WAITS.items() if d <= max(longest, min(5, .475 * bars))}


def _window(analysis, b, frames, track, drop=None):
    """The part of the song from bar b on, `track` is _song_parts(). "before" and "after" the drop: [[beats, level]], as the
    track has them there. drop: which bar it is on, when that is settled."""
    bars = frames / FPS / _bar(analysis)
    drops = [_bar_index(analysis, d) - b for d in analysis.get("drops") or []]
    end, longest = _begun(frames, _bar(analysis)), _longest_build(bars)
    if drop is None:
        drop = max((d for d in drops if 0 <= d * _bar(analysis) <= (frames - BLINK) / FPS), key=lambda d: _build_worth(d, bars), default=None)
    parts = [(max(a - b, 0), end if z == track[-1][1] else min(z - b, end), v, level) for a, z, v, level in track]
    # Less than a bar at the very end is no part.
    parts = [p for k, p in enumerate(p for p in parts if p[0] < p[1]) if not k or p[0] <= bars - 1 or p[0] == drop]
    before, after = _around([[4 * (z - a), level] for (a, _, _, level), z in zip(parts, [*(p[0] for p in parts[1:]), end])],
                            4 * (drop or 0))
    if drop is not None:
        # What comes after it should not run out into a calm part.
        calm = sum(n for n, level in after if level <= 1) / sum(n for n, _ in after)
        kind, score = "drop", .5 + .5 * _build_worth(drop, bars) - .3 * calm
    else:
        # The best that a song without a drop has: a place where it gets busier. The intro is the least of it.
        rise = max((q[2] - p[2] - RISES[q[0]] for p, q in zip(parts, parts[1:]) if q[0] <= longest), default=0)
        level = _level_of(after)
        kind = "loud" if level >= 2.5 else "build" if end in drops else "quiet"
        score = .2 + .3 * min(max(rise, 0), 1) + .04 * level + .02 * (b % 4 == 0)
    return {"start": analysis["first_downbeat"] + b * _bar(analysis), "start_bar": b, "frames": frames, "bars": bars,
            "kind": kind, "drop_bar": drop, "before": before, "after": after, "score": round(score, 4)}


def _around(parts, beat):
    """The parts before this beat and the ones from it on. One that runs over it is in both."""
    before, after, at = [], [], 0
    for n, level in parts:
        here = min(max(beat - at, 0), n)
        before += [[here, level]] if here else []
        after += [[n - here, level]] if n - here else []
        at += n
    return before, after


def _build_worth(d, bars):
    """1 for the best number of bars before a drop, 0 or less when there is no build, or nobody would wait that long."""
    waits = _waits(bars)
    return 1 - waits[d] if d in waits else 0 if not d else -.1 * d


def _level_of(parts):
    """The mean level of some parts of a video."""
    return sum(n * level for n, level in parts) / max(1, sum(n for n, _ in parts))


def windows(analysis, seconds):
    """Every part of the song that a video this long can show, best first: always a build and then the drop, where the
    song has one with room before it."""
    track, frames = _song_parts(analysis), _frames(analysis, seconds)
    found = (_window(analysis, b, frames, track) for b in range(_last_start(analysis, frames) + 1))
    return sorted(found, key=lambda w: (-w["score"], w["start"]))


# ---------------------------------------------------------------- the parts of a video

def _wanted(window, pace, beats_there):
    """The parts of a video as the track and the pace want them: [[beats, level]]."""
    drop, before, after = window["drop_bar"], *([list(p) for p in window[k]] for k in ("before", "after"))
    if drop is not None:
        after[0][1] = max(after[0][1], BUSY)             # the drop is the drop, also when it is in half time
    left = sum(n for n, _ in before)
    for i, (n, level) in enumerate(before):              # what comes before it is always a step slower, or it is no drop
        left -= n
        fill = i and not left and n <= 4 and level > before[i - 1][1]
        if left < LONGEST_BUILD * 4:                     # put there by hand, it may start in the drop before that one
            before[i][1] = min(level, after[0][1] - (not fill))
    parts = before + after
    if parts[0][1] == 0:
        parts[0][1] = 1                                  # the opening is where people decide whether to stay
    out, at = [], 0
    for n, level in parts:
        level = min(max(level + PACES[pace], 0), 4)
        if out and out[-1][1] == level and at != 4 * (drop or 0):
            out[-1][0] += n
        else:
            out.append([n, level])
        at += n
    out[-1][0] += beats_there - at
    return out


def _sections(window, pace, whole, own=()):
    """The "sections" of a plan: the parts the track wants, and over them the ones that were set by hand, [(from beat, to
    beat, level)]."""
    cells = [(i, level, level, False) for i, (n, level) in enumerate(_wanted(window, pace, whole)) for _ in range(n)]
    for k, (a, z, level) in enumerate(own):
        a, z = max(a, 0), min(z, whole)
        if a < z:
            cells[a:z] = [(f"own {k}", level, _most([c[2] for c in cells[a:z]]), True)] * (z - a)
    out = []
    for (_, level, auto, mine), row in itertools.groupby(cells):
        out.append({"beats": len(list(row)), "level": level, "auto": auto, "own": mine, "name": ""})
    return _named(out, 4 * window["drop_bar"] if window["drop_bar"] is not None else None)


def _most(values):
    """The one that comes most often, the first of them when there are two."""
    return max(dict.fromkeys(values), key=values.count)


def _named(sections, drop):
    """Fills in the names: what a musician would call that part. One that runs over the drop is neither."""
    for s, at in zip(sections, _starts(sections)):
        s["name"] = "" if drop is None else "Drop" if at == drop else "Build-up" if at + s["beats"] <= drop else ""
    return sections


def _starts(sections):
    """The beat every part starts on."""
    return list(itertools.accumulate((s["beats"] for s in sections[:-1]), initial=0))


# ---------------------------------------------------------------- the shapes

_FAST = [.5] * 4
# How two bars are cut, in beats, per level. Level 0 is always one picture. Where there are two ways, the one that
# has its cuts where the track is busier wins.
RHYTHMS = {
    "even": {1: [[4, 4]], 2: [[2, 2, 2, 2]], 3: [[1] * 8], 4: [_FAST + [1] * 4 + _FAST, [1] * 4 + _FAST * 2]},
    "waves": {1: [[4, 4], [5, 3]], 2: [[4, 2, 2], [2, 2, 4]], 3: [[2, 2, 1, 1, 1, 1], [1, 1, 1, 1, 2, 2]],
              4: [[2, 1, 1] + _FAST * 2, _FAST * 2 + [1, 1, 2]]},
    # Where the kick and the snare are in drum & bass: beats 1, 2, 3.5 and 4.
    "kit": {1: [[4, 4], [6.5, 1.5]], 2: [[2.5, 1.5, 2.5, 1.5], [1, 2, 2, 2, 1]], 3: [[1, 1.5, .5, 1] * 2],
            4: [[1, .5, 1, .5, .5, .5] * 2]},
    "threes": {1: [[6, 2], [2, 6]], 2: [[5, 1, 1, 1], [1, 1, 1, 5]], 3: [[.5, .5, .5, 2.5] * 2, [1, 1, 1, 2, 1, 1, 1]],
               4: [[.5, .5, .5, 1.5] * 2 + [.5, .5, 1]]},
    "hold": {1: [[7, 1], [6, 2]], 2: [[6, 1, 1], [5, 1, 1, 1]], 3: [[4, 1, 1] + _FAST, [5] + [.5] * 6],
             4: [[3] + [.5] * 10, ([2] + _FAST) * 2]},
    "swing": {1: [[3, 5], [5, 3]], 2: [[3, 3, 2], [1.5, 1.5, 5]], 3: [[1.5, 1.5, 1] * 2, [1.5] * 4 + [1, 1]],
              4: [[1.5, 1.5, 1] + _FAST + [1, 1], [1.5, .5, 1.5, .5] + _FAST + [1, 1]]},
    "stutter": {1: [[4, 4]], 2: [[6, .5, .5, 1], [2, .5, .5, 5]], 3: [[2, .5, .5, 1] * 2, [3, .5, .5, 1, 2, 1]],
                4: [[1, .5, .5, 1, 1] * 2, (_FAST + [1, 1]) * 2]},
}
PICTURES = {0: (1, 1), 1: (2, 2), 2: (3, 5), 3: (6, 8), 4: (9, 16)}      # in two bars, per level
LEAST = {0: 4, 1: 2, 2: 1, 3: 1, 4: .5}                                  # beats: anything shorter is a splinter there
LANDINGS = {"burst": {2: [1, 1, 2, 2, 2], 3: [1] * 8, 4: _FAST + [1] * 6},
            "impact": {2: [4, 2, 2], 3: [3, 1, 1, 1, 1, 1], 4: [2] + _FAST + [1] * 4}}

# rhythm: the one a phrase starts with ("" = any); before: what may happen just before the drop; drop: how it lands;
# end: how the video may stop ("loop" = on the clip it opened with, so it runs round); like: transitions that suit.
SHAPES = {
    "straight": {"rhythm": "waves", "drop": ["burst"], "like": ["flash", "shake"], "end": ["loop", "long"]},
    "answer": {"rhythm": "", "before": ["", "pickup"], "like": ["whip"], "end": ["", "long"]},
    "runup": {"rhythm": "even", "before": ["ramp"], "drop": ["impact"], "like": ["flash", "zoom"], "end": ["long", "loop"]},
    "drums": {"rhythm": "kit", "before": ["", "pickup"], "like": ["shake", "zoom"], "end": ["", "loop"]},
    "breakdown": {"rhythm": "", "before": ["hold"], "drop": ["burst", "impact"], "like": ["shake", "flash"],
                  "end": ["burst", "loop"]},
    "threes": {"rhythm": "threes", "before": ["", "pickup"], "like": ["zoom", "whip"], "end": ["", "loop"]},
    "freeze": {"rhythm": "", "before": ["stop"], "drop": ["burst", "impact"], "like": ["glitch", "shake"],
               "end": ["loop", "burst"]},
    "jump": {"rhythm": "", "before": ["", "stutter"], "like": ["glitch", "zoom"], "end": ["long", "burst"]},
    "quick": {"rhythm": "even", "before": ["pickup", "stutter"], "drop": ["impact"], "like": ["zoom", "whip"],
              "end": ["burst", "loop"]},
    "hold": {"rhythm": "hold", "before": ["hold"], "like": ["flash", "zoom"], "end": ["burst", "long"]},
    "swing": {"rhythm": "swing", "before": ["", "pickup"], "like": ["whip", "shake"], "end": ["", "loop"]},
    "stutter": {"rhythm": "stutter", "before": ["stutter"], "like": ["glitch", "flash"], "end": ["", "burst"]},
    "drift": {"rhythm": "waves", "before": ["hold"], "like": ["whip", "zoom"], "end": ["long", "loop"]},
    **{flow: {"rhythm": "even", "drop": ["burst"], "like": ["flash", "zoom"], "end": [""]} for flow in (OLD, ONE)},
}


def _suits(flow, window):
    """0 to 1: does this part of the song have what the flow needs?"""
    drop, before, after = window["drop_bar"], window["before"], window["after"]
    if flow == "straight":
        return 1 if drop == 0 else .6 if drop is None and after[0][1] >= BUSY else 0
    if flow == "quick":
        return 1 if drop in (2, 3) else .4 if drop == 1 else 0
    if flow == "runup":                                  # best when the track itself is winding up, never when it stops
        return 0 if not drop or drop < 3 or before[-1][1] < before[0][1] else 1 if before[-1][1] > before[0][1] else .8
    if flow == "breakdown":
        return 1 if drop and drop >= 3 and _level_of(before) <= 1.5 else 0
    if flow == "freeze":
        return 1 if drop else 0
    if flow == "drift":
        # A build that stops where the drop should come is only a letdown.
        calm = drop is None and _level_of(after) <= 1.5 and max(level for _, level in after) <= 2
        return 0 if not calm else .2 if window["kind"] == "build" else 1
    loud = sum(n for n, level in after if level >= BUSY) / sum(n for n, _ in after)
    return loud if loud >= .5 else .4 if _level_of(after) > 1.5 else 0


def _trim(pattern, n):
    """The first n beats of a pattern."""
    out = []
    while sum(out) < n:
        out.append(min(pattern[len(out)], n - sum(out)))
    return out


def _piece(pattern, skip, n):
    """`n` beats of a pattern, from beat `skip` of it on."""
    places = [p for p in itertools.accumulate(pattern[:-1]) if skip < p < skip + n]
    return [z - a for a, z in zip([skip, *places], [*places, skip + n])]


def _pattern(ways, level, skip, n, busy, turn):
    """One way to cut n beats that start `skip` beats into two bars of the song, so that the cuts stay on its drums
    wherever a part starts. `busy`: how much is going on in each half bar of them."""
    if level == 0:
        return [n]
    few, many = (x * n / 8 for x in PICTURES[level])
    fits = [p for p in (_piece(way, skip, n) for way in ways[level]) if few <= len(p) <= many + .5]
    if not fits:                                         # this one has nothing for a stretch this short
        even = [_piece(way, skip, n) for way in RHYTHMS["even"][level]]
        fits = [p for p in even if len(p) >= few][:1] or even[:1]
    if len(busy) * 2 == n and max(busy) - min(busy) > .1:
        mean = _mean(busy)
        fit = lambda p: sum(busy[int(at // 2)] - mean for at in itertools.accumulate(p[:-1], initial=0))
        if max(map(fit, fits)) - min(map(fit, fits)) > .05:
            return max(fits, key=fit)
    return fits[turn % len(fits)]


def _holding(level, n):
    """n beats that end on one long picture."""
    out, step, least = [], *{0: (8, 8), 1: (2, 5), 2: (2, 3.5), 3: (1, 2.5), 4: (.5, 2)}[level]
    while n - step >= least:
        out.append(step)
        n -= step
        step = 1 if level == 4 and n <= 5 else step
    return [*out, n]


def _ramp(level, start, a, z):
    """Beats a to z of a build that runs from beat `start` to the drop on beat 0: the closer the drop, the quicker."""
    places, step = [0.], {0: 8, 1: 4, 2: 2, 3: 1, 4: .5}[level]
    for n in itertools.chain([.5] * 4 if level else [], [1] * 2, [2] * 2, itertools.repeat(8)):
        places.append(places[-1] - min(n, step))
        if places[-1] <= start:
            break
    # One or two beats that are left over at the start go to the first picture.
    inside = sorted(p for p in places if a < p < z and (p - start >= min(step, 2) or a > start))
    return [q - p for p, q in zip([a, *inside], [*inside, z])]


def _cuts(flow, stretches, drop, total, busy, rng):
    """The shots of some stretches of a video: [{"beat", "beats", "who", "level", "line"}].

    stretches: [(from beat, to beat, level, own)], never over the drop. drop: its beat, or None. total: the beats of the
    whole video, busy: per half bar of it, may be empty.
    who: "new" clip, "same" clip as the shot before but another moment, "again" the same moment, "still" the last
    picture standing, "open" the clip the video opened with, or a name: every shot with that name shares a clip.
    line: see _line().
    """
    shape, zero = SHAPES[flow], drop or 0
    rest = [r for r in RHYTHMS if r not in (shape["rhythm"], "stutter")]
    rng.shuffle(rest)
    main = shape["rhythm"] or rest.pop()
    phrases = [main, rest[0], main, rest[1]]             # its own rhythm comes back; in between something else happens
    trick, landing, ending = (rng.choice(shape.get(k, [""])) for k in ("before", "drop", "end"))
    fast = "again" if flow == "stutter" else "each" if flow == "threes" else rng.choice(["same", "same", "again"])
    shots = []
    for a, z, level, own in stretches:
        # The last bar or two of the video, with an end of their own.
        tail = 4 * int((z - 4) // 4) if z == total and not own and level and ending in ("long", "burst") else z
        tail = z if tail < max(a, zero + 8 if drop is not None else 0) else tail
        lines = [a, *(p for p in _twos(zero, a, tail) if a < p < tail), *([tail] if a < tail else [])]
        for p, q in zip(lines, lines[1:]):
            two = math.floor((p - zero) / 8)             # which two bars, counted from the drop
            early = drop is not None and p < drop
            near = busy[int(p // 2):int(q // 2)] if p % 2 == q % 2 == 0 else []
            ways = RHYTHMS[rest[2]] if early else RHYTHMS[phrases[two // 2 % 4]]
            row = _pattern(ways, level, p - zero - 8 * two, q - p, near, two)
            if early and trick == "ramp" and not own:
                row = _ramp(level, -drop, p - drop, q - drop)
            elif early and q == drop:
                shots += _shots_of(_before_drop(row, level, trick), p, level)
                continue
            elif p == drop and landing and level > 1 and not own and q - p > 4:
                row = _trim(LANDINGS[landing][level], q - p)
            shots += _shots_of([(b, "new") for b in row], p, level)
        if tail < z:
            row = _holding(level, z - tail) if ending == "long" else _bursting(level, z - tail)
            shots += _shots_of([(b, "new") for b in row], tail, level)
        _no_splinters(shots, a, z, level, tail < z and ending == "burst")
        shots[-1]["beats"] = z - shots[-1]["beat"]
        for s in shots:
            if s["beat"] >= a:
                s["line"] = _line(s["beat"], zero, s["beat"] == a)
    if stretches[-1][1] == total and not stretches[-1][3]:
        _end_well(shots, stretches[-1][0])
    _give_clips(shots, flow, zero, fast)
    last = shots[-1]
    if ending == "loop" and stretches[-1][1] == total and len(shots) > 1 and last["who"] not in ("again", "same", "still"):
        last["who"] = "open"
    return shots


def _line(beat, zero, starts=False):
    """2 where a part or four bars start, counted from the drop, 1 where two bars start, else 0."""
    off = (beat - zero) % 16
    return 2 if starts or off == 0 else 1 if off == 8 else 0


def _twos(zero, a, z):
    """The beats between a and z where two bars start, counted from the drop."""
    return range(zero + 8 * math.floor((a - zero) / 8), math.ceil(z), 8)


def _shots_of(row, at, level):
    """[(beats, who)] in a row from beat `at` on."""
    places = itertools.accumulate((b for b, _ in row), initial=at)
    return [{"beat": p, "beats": b, "who": who, "level": level} for p, (b, who) in zip(places, row)]


def _bursting(level, n):
    """n beats that end on some quick ones."""
    quick = {1: [2], 2: [1, 1], 3: _FAST, 4: _FAST}[level]
    left = math.floor(n) - sum(quick)
    row = _trim({1: [8], 2: [2] * 4, 3: [2] + [1] * 6, 4: [1] * 8}[level], left) + quick
    return [*row[:-1], n - sum(row[:-1])]


def _no_splinters(shots, a, z, level, bursts):
    """A part that starts or ends between two bar lines has no picture there that is over before it was seen."""
    least = LEAST[level]
    while a % 4 and len(shots) > 1 and shots[-1]["beat"] > a:
        first = next(k for k, s in enumerate(shots) if s["beat"] >= a)
        if shots[first]["beats"] >= least or shots[first + 1]["who"] != "new":
            break
        shots[first]["beats"] += shots.pop(first + 1)["beats"]
    while z % 4 and not bursts and shots[-1]["beat"] > a and z - shots[-1]["beat"] < least and shots[-1]["who"] == "new":
        shots.pop()


def _before_drop(pattern, level, trick):
    """The last shots before the drop, with something happening in the last beat or two."""
    n, last = sum(pattern), []
    if trick == "stop" and n >= 3:                       # the picture stands still for the last beat
        pattern, last = _trim(pattern, n - 1), [(1, "still")]
        if pattern[-1] < 1 < len(pattern):               # too short to be seen before it stops
            pattern[-2:] = [sum(pattern[-2:])]
    elif trick == "stutter" and n >= 4:
        pattern, last = _trim(pattern, n - 2), [(.5, "again")] * 4
    elif trick == "pickup" and level and pattern[-1] >= 3:
        pattern = pattern[:-1] + [pattern[-1] - 1, 1] if level > 1 else [n - 1, 1]
    elif trick == "hold" and level:                      # hold your breath
        pattern = _holding(level, n)
    return [(b, "new") for b in pattern] + last


def _end_well(shots, a):
    """The last picture stays for a beat: another one for the blink of an eye looks like a mistake. After four quick ones
    in a row the end is a burst, that is meant. a: where the last part starts, that is a cut in any case."""
    row = len(list(itertools.takewhile(lambda s: s["beats"] <= .5, reversed(shots))))
    if shots[-1]["beats"] < 1 and row < 4 and shots[-1]["beat"] > a and shots[-1]["who"] == shots[-2]["who"] == "new":
        shots[-2]["beats"] += shots.pop()["beats"]


def _give_clips(shots, flow, zero, fast):
    """Who is in each shot. Half beats mostly stay in one clip: flicking between clips that fast is hard on the eyes,
    and jumps inside one clip look like they are meant."""
    phrase, turn = None, 0
    for two, group in itertools.groupby(shots, key=lambda s: math.floor((s["beat"] - zero) / 8)):
        shots, was, phrase = list(group), phrase, max(two // 2, -1)
        turn = turn if phrase == was else 0
        run = 0
        for k, s in enumerate(shots):
            run = run + 1 if s["beats"] <= .5 else 0
            if s["who"] != "new":
                continue
            row = len(list(itertools.takewhile(lambda x: x["beats"] <= .5, shots[k:]))) + run - 1
            if run and k and fast == "again" and flow == "stutter":
                s["who"] = "again"
            elif 0 < run == row < 3 and k and flow != "jump":       # one or two of them alone: a jump, not another clip
                s["who"] = "same"
            elif row > 3 and (run - 1) % 4:
                s["who"] = "same" if fast == "each" else fast
            elif flow == "answer":                       # a few quick ones in a row are one answer
                turn += not 1 < run <= row <= 3
                s["who"] = f"{'ab'[turn % 2]}{phrase}"
            elif flow == "jump":
                s["who"] = f"j{two}"


def _shots(cuts, beat, total, frames, drop_frame):
    """The shots with their place in frames. A frame comes straight from its beat, never from the shot before it. The last
    of all (beat `total`) ends where the video does."""
    out = []
    for s in cuts:
        a, z = (frames if b >= total - .01 else round(b * beat * FPS) for b in (s["beat"], s["beat"] + s["beats"]))
        out.append({**s, "at": a, "frames": z - a, "drop": a == drop_frame})
    return out


def _no_blink(shots):
    """The end is where the seconds say, not on a beat: what is left for the last picture may be nothing worth looking at."""
    while len(shots) > 1 and shots[-1]["frames"] < BLINK:
        _longer(shots[-2], shots.pop())


def _longer(shot, by):
    """The picture goes on for the time of the next one too."""
    shot.update({key: shot[key] + by[key] for key in ("frames", "beats")})
    if "segment" in shot:
        shot["segment"] = _lasting({**shot["segment"], "frames": shot["frames"], "beats": shot["beats"]})


def _lasting(segment):
    """A picture that is there for longer now. It starts a little earlier when its clip would run out."""
    seconds = segment.get("clip_seconds")
    if not seconds or segment.get("still"):
        return segment
    latest = max(0, round(seconds - TAIL - segment["frames"] / FPS, 4))
    return {**segment, "src_start": min(segment["src_start"], latest)}


# ---------------------------------------------------------------- how one picture changes into the next

def _into(kind, before, after):
    """`before` and `after`: the frames of the two pictures. A fade and a whip need room on both sides of the cut."""
    n = FRAMES[kind]
    n = 2 * max(1, min(n // 2, before // 2, after // 2)) if kind in ("whip", "fade") else min(n, after)
    return {"type": kind, "frames": n}


def _hits(flow, allowed, rng, before=None):
    """(for the hits, for the middle): what a video mostly uses, nothing that the video `before` it mostly used."""
    middle = [t for t in ("whip", "zoom") if t in allowed]
    middle = [t for t in middle if t not in (before or ())] or middle
    mid = rng.choice(middle) if middle else "cut"
    hits = [t for t in ("flash", "glitch", "shake", mid) if t in allowed and t != "cut"]
    hits = [t for t in hits if t not in (before or ())] or hits
    return (rng.choices(hits, [4 if t in SHAPES[flow]["like"] else 1 for t in hits])[0] if hits else "cut"), mid


def _flash_fits(beat, others, room=4):
    """Never two flashes within a bar: many people get ill from quick flashes."""
    return all(abs(beat - b) >= room - .01 for b in others)


def _change_pictures(shots, allowed, hit, mid, rng):
    """Fills in "into" where it is missing: fades where it is calm, slides and punches in the middle, hits on the hits.
    Most cuts in the fast parts stay plain, or nothing would stand out."""
    flashes = [s["beat"] for s in shots if s.get("into", {}).get("type") == "flash"]
    drop = next((s["beat"] for s in shots if s["drop"]), 0)
    for k, s in enumerate(shots):
        if "into" in s:
            continue
        before, kind = shots[k - 1] if k else None, "cut"
        if not k or s["who"] in ("again", "still"):
            pass
        elif s["drop"]:
            kind = hit
        elif s["level"] <= 1:
            if "fade" in allowed and min(before["frames"], s["frames"]) >= 16:
                kind = "fade" if rng.random() < .8 else "cut"
            elif rng.random() < .3:
                kind = mid
        elif s["level"] == 2:
            kind = mid if rng.random() < .5 and s["beats"] >= 1 else "cut"
        else:                                            # the start of a phrase nearly always, a bar line now and then
            odds = (0, .4, .9)[s["line"]] or (.2 if s["beat"] % 4 == 0 or before["beats"] >= 2 else 0)
            # The first hit is the drop. What hits before it takes something away from that.
            kind = (hit if s["beat"] >= drop else mid) if rng.random() < odds else "cut"
        if kind == "flash" and not _flash_fits(s["beat"], flashes, 16):     # one per phrase, or it is just blinking
            kind = mid if s["beats"] >= 1 and (s["line"] or s["drop"]) else "cut"
        if kind == "flash":
            flashes.append(s["beat"])
        s["into"] = _into(kind, before["frames"] if k else 0, s["frames"])


# ---------------------------------------------------------------- which footage

APART = .5                           # seconds: moments of a clip that are closer than this look the same to people
ROOMY = .75                          # as long as this much of all footage is new, new videos keep that distance. With .5 the clips ended up
                                     # in small pieces, and the footage lasted for a quarter fewer videos
AWAY = 5                             # seconds: two pictures in a row from one clip are this far apart when they can. By then most scenes
                                     # have moved on, and closer than that the cut is hardly seen
SPARE = 1                            # seconds of every stretch nobody saw yet that no video can count on: the long pictures do not fit in there
# What it costs to show one frame, and the shot with the lowest sum wins. Each is worth more than a whole shot full of the one before it, so
# that one is only taken when there is nothing without it: next to what an earlier video showed, in an earlier version of this very video,
# in another video (and more when that was not long ago), in this very place of another video, in this video already.
CLOSE, TRIED, SHOWN, RECENT, SAME_PLACE, TWICE = 1, 10 ** 6, 10 ** 9, 15 * 10 ** 7, 10 ** 12, 10 ** 15


class _Clips(list):
    """The clips, and what was shown of them. shown: by the other videos, the oldest first. Every video is a list of what
    `shown_in` says about it: one that is open in the editor is there as it was saved and as it looks now. tried: by earlier
    versions of the video that is made, in the same way. Nobody else saw those."""

    def __init__(self, clips, shown=(), tried=()):
        super().__init__(clips)
        self.shown, self.tried = shown or (), tried or ()


def shown_in(plan):
    """What a video shows: {"shots": [[clip_id, first frame, frames], ...], "drop": which one of them is on the drop, "frames": how
    long it is}. A stutter and a freeze are one picture to the eye, and one here."""
    shots, drop, before = [], None, None
    for s, at in zip(plan["segments"], _places(plan["segments"])):
        if s["clip_id"] == ARTWORK:
            before = None
            continue
        start, n = max(0, round(s["src_start"] * FPS)), 1 if s.get("still") else s["frames"]
        if before and _same_picture(before, s):
            shots[-1][2] = max(shots[-1][2], start + n - shots[-1][1])
        else:
            shots.append([s["clip_id"], start, n])
        if at == plan.get("drop_frame"):
            drop = len(shots) - 1
        before = s
    return {"shots": shots, "drop": drop, "frames": sum(s["frames"] for s in plan["segments"])}


def _once_each(looks):
    """[(clip_id, from, to)] of one video. What it shows more than once, or before and after a change, counts once."""
    out = []
    for clip, start, n in sorted(tuple(shot) for look in looks for shot in look["shots"]):
        if out and out[-1][0] == clip and start <= out[-1][2]:
            out[-1] = clip, out[-1][1], max(out[-1][2], start + n)
        else:
            out.append((clip, start, start + n))
    return out


def new_footage(clips, shown):
    """For the screen: {clip_id: (seconds that are still new, seconds that some video showed)}. SPARE is left out of what is new,
    so that nobody is promised more videos than there will be."""
    seen = {c["id"]: np.zeros(max(1, int((float(c.get("duration") or 0) - TAIL) * FPS)), bool) for c in clips}
    for looks in shown:
        for clip, a, z in _once_each(looks):
            if clip in seen:
                seen[clip][a:z] = True
    out = {}
    for c in clips:
        edges = np.flatnonzero(np.diff(np.r_[True, seen[c["id"]], True]))
        fresh = np.maximum(edges[1::2] - edges[::2] - SPARE * FPS, 0).sum()
        out[c["id"]] = float(fresh) / FPS, float(c.get("duration") or 0) * float(seen[c["id"]].mean())
    return out


class _Footage:
    """Remembers which frames of every clip were shown, in the earlier videos and in this batch. What nobody saw yet always
    comes first, and after that what was shown least and the longest time ago."""

    def __init__(self, clips, longest, rng):
        """longest: the longest shot, in frames."""
        self.rng, self.longest, self.taken = rng, longest, 0
        self.gap = max(round(APART * FPS), longest // 4 + 1)             # two beats, so that a quick shot can still go in between
        self.clips = []
        for c in sorted(clips, key=lambda c: str(c["id"])):              # the order they came in must not matter
            n = int((float(c.get("duration") or 0) - TAIL) * FPS)
            if n > 0:
                self.clips.append({"clip": c, "used": np.zeros(n, np.int64), "tried": np.zeros(n, bool), "when": np.full(n, -9),
                                   "close": np.zeros(n, np.int64), "whose": None, "sums": None, "fits": {}, "new": n, "shown": 0})
        if not self.clips:
            raise PlanError("There are no video clips to use. Add some clips, then try again.")
        self.by_id = {c["clip"]["id"]: c for c in self.clips}
        self.size = self.fresh = sum(len(c["used"]) for c in self.clips)
        self.firsts, self.drops, self.after, self.ahead = [], [], {}, {}
        self.turns = {"first": [], "before": [], "drop": []}             # whose clip was there in each video, the newest last
        self.now = 0, True                               # which quarter of all footage is being shown, and is there still a lot of it
        earlier = [(looks, tried) for tried in (False, True) for looks in getattr(clips, "tried" if tried else "shown", ())]
        for looks, tried in earlier:
            for clip, a, z in _once_each(looks):
                if clip in self.by_id:
                    self._show(self.by_id[clip], a, z, tried)
            for look in looks:
                for place, k in (("first", 0), ("before", (look["drop"] or 0) - 1), ("drop", look["drop"])):
                    self.turns[place] += [look["shots"][k][0]] if k is not None and 0 <= k < len(look["shots"]) else []
                last = None
                for k, (clip, a, n) in enumerate([] if tried else look["shots"]):    # a tried one may come back in the same place
                    now = clip, a, a + n
                    self.note(last, now, not k, k == look["drop"])
                    last = now

    def find(self, clip_id):
        return self.by_id.get(clip_id)

    def _show(self, c, a, z, tried=False):
        """These frames are in a video now, or were in an earlier version of the one that is made."""
        used = c["used"][a:z]
        new = int(((used == 0) & ~c["tried"][a:z]).sum())
        self.fresh -= new
        c["new"] -= new
        if tried:
            c["tried"][a:z] = True
        else:
            used += 1
            c["when"][a:z] = 4 * self.taken // self.size
            c["shown"] += len(used)
            self.taken += len(used)
        c["close"][max(0, a - self.gap):z + self.gap] += 1
        c["sums"], c["fits"] = None, {}
        now = 4 * self.taken // self.size, self.fresh > ROOMY * self.size
        if now != self.now:                              # what was new is not so new any more
            self.now = now
            for x in self.clips:
                x["sums"], x["fits"] = None, {}

    def note(self, last, now, first, drop):
        """Where in a video a shot was, (clip_id, from, to) each: the opening, the one on the drop, and what came before it."""
        if now[0] not in self.by_id:
            return
        self.firsts += [now] * first
        self.drops += [now] * drop
        if last:
            self.after.setdefault(last[0], []).append((last, now))
            self.ahead.setdefault(now[0], []).append((now, last))

    def spoiled(self, last, following, first, drop):
        """{clip_id: [(from, to)]}: what cannot come here without looking like an earlier video."""
        out = {}
        found = self.firsts * first + self.drops * drop
        for this, pairs in ((last, self.after), (following, self.ahead)):
            found += [other for one, other in pairs.get(this[0], ()) if one[1] < this[2] and this[1] < one[2]] if this else []
        for clip, a, z in found:
            out.setdefault(clip, []).append((a, z))
        return out

    def _each(self, c, own):
        """What every frame of a clip costs in a video that shows `own` of it, [(from, to)], already."""
        quarter, roomy = self.now
        each = c["used"] * SHOWN + np.clip(c["when"] - quarter + 2, 0, 2) * RECENT + c["tried"] * TRIED + c["close"] * (CLOSE * roomy)
        for a, z in own:
            each[a:z] += TWICE
            if roomy:                                    # only what other videos show has to be far away
                each[max(0, a - self.gap):z + self.gap] -= CLOSE
        return each

    def _costs(self, c, n, seen, spoiled, beside=()):
        """What a shot of n frames costs, for every frame it can start on. A clip that is too short loops. beside: the
        pictures next to it, (clip_id, from, to) each."""
        clip, size = c["clip"]["id"], len(c["used"])
        beside = [(a, z) for other, a, z in filter(None, beside) if other == clip]
        if clip in spoiled or beside:
            each, far = self._each(c, seen.get(clip, ())), AWAY * FPS
            for a, z in spoiled.get(clip, ()):
                each[a:z] += SAME_PLACE
            for a, z in beside:                          # the further away the better
                at = np.arange(size)
                each += np.clip(far - np.maximum(a - at, at - z), 0, far) * CLOSE
            sums = np.cumsum(each)
        else:
            if c["sums"] is None:
                c["sums"] = np.cumsum(self._each(c, seen.get(clip, ())))
            sums = c["sums"]
        if n > size:
            return sums[-1:] + math.ceil(n / size - 1) * n * SHOWN
        costs = sums[n - 1:].copy()
        costs[1:] -= sums[:-n]
        return costs

    def worn(self, c, n, seen, spoiled):
        """The best n frames of this clip: 0 when nobody saw them, .1 when they were only in an earlier version of this
        video, or else how often they were shown."""
        clip, size = c["clip"]["id"], len(c["used"])
        whose = seen if clip in seen else None
        if c["whose"] is not whose:                      # another video has other plans with it
            c["whose"], c["sums"], c["fits"] = whose, None, {}
        if clip not in spoiled and n in c["fits"]:
            return c["fits"][n]
        low = int(self._costs(c, n, seen, spoiled).min()) if c["new"] < size or n > size else 0
        worn = 0 if low < TRIED else .1 if low < SHOWN else math.ceil(4 * low / n / SHOWN) / 4
        if clip not in spoiled:
            c["fits"][n] = worn
        return worn

    @staticmethod
    def _runs(costs, n):
        """[(from, to)] of the stretches in which a shot of n frames costs the least, wherever it starts in there."""
        starts = np.flatnonzero(costs == costs.min())
        gaps = np.flatnonzero(starts[1:] - starts[:-1] > 1).tolist()
        return [(int(starts[a]), int(starts[z]) + n) for a, z in zip([0, *(k + 1 for k in gaps)], [*gaps, -1])]

    def _place(self, runs, n):
        """A spot in the smallest gap it fits in, so that there is room for long shots for as long as possible, and one that
        leaves no gap too small for a later shot."""
        a, z = min(runs, key=lambda run: (run[1] - run[0], self.rng.random()))
        # Mostly from the middle of a long clip: with nothing but beginnings and ends all videos would show the same scenes.
        if z - a - n >= 2 * self.longest and self.rng.random() < .7:
            return self.rng.randint(a + self.longest, z - n - self.longest)
        return self.rng.choice([a, z - n])

    def take(self, n, near, seen, whole, video, never=None, place=None, spoiled=None, beside=()):
        """The clip and moment for a shot of n frames. `near`: the clips next to it. `seen` has the moments in this video so
        far. `whole` and `video`: how many frames the shots need that will share this clip, and all shots of the video. `never`:
        the clip on the other side of the drop. That cut is the one everybody waits for, so any other one wins that has
        something as new. `place`: "first", "before" the drop or on the "drop", where people look the most. `spoiled`: what an
        earlier video showed in this very place. `beside`: the pictures next to it."""
        spoiled, given = spoiled or {}, {clip: sum(z - a for a, z in own) for clip, own in seen.items()}
        # All new footage has to last for the same number of videos, so this one takes the same share of what each clip has left.
        # When there is not enough for a whole video, they give by their length.
        new = self.fresh + sum(given.values())
        # A clip with a share of half a shot or more left is behind, and it comes first. Shots shorter than three beats count as three:
        # with many clips even the long ones are not in every video.
        due = max(whole, self.longest // 3) / 2
        # Where people look the most, the clips go round, or the videos of a week look alike there: those that were there in the last
        # few videos come last, yesterday's at the very end. The others are drawn like lots, more often the more new footage they have.
        lately = {clip: k for k, clip in enumerate(self.turns[place][-min(5, len(self.clips) // 2):], 1)} if place else {}

        def cost(c):
            clip, close = c["clip"]["id"], any(c is x for x in near)
            worn, had = self.worn(c, n, seen, spoiled), given.get(clip, 0)
            left = ((c["new"] + had) / new if new >= video else len(c["used"]) / self.size) * video - had
            # Long clips have the biggest share, so they get the long shots, which are handed out first. The short ones are there
            # once each, and those that were used the least go first: so they take turns from day to day.
            turn = (0, close, 0, -left) if left >= due else (1, close, len(seen.get(clip, ())), 0)
            if place:                                    # four times as much, or it eats up a short clip
                turn = c["new"] < 4 * whole, close, lately.get(clip, 0), -self.rng.random() ** (video / max(left, 1))
            # What is new always wins, and then what only an earlier version showed. From a quarter on it was in another video, and
            # then better a third showing than the same clip twice in a row. The .02 is a coin toss between clips that were used
            # as much as each other.
            return (min(worn, 1 / 4), c is never, worn and worn + 1.5 * close, *turn,
                    (c["shown"] + n) / len(c["used"]) + .02 * self.rng.random())
        c = min(self.clips, key=cost)
        return self.put(c, self.spot(c, n, seen, spoiled, beside), n, seen)

    def spot(self, c, n, seen, spoiled=None, beside=()):
        """Where the least used n frames of this clip are."""
        return self._place(self._runs(self._costs(c, n, seen, spoiled or {}, beside), n), n) if n <= len(c["used"]) else 0

    def more_of(self, c, n, seen, after=None, until=None, spoiled=None):
        """Another moment of this clip: the next one a little further on (`after`), or the one that ends at `until`.
        None when all of it was used while other clips still have something new. Once everything was seen, the shape of
        the video counts more than one showing extra."""
        spoiled = spoiled or {}
        least, worn = min(self.worn(x, n, seen, spoiled) for x in self.clips), self.worn(c, n, seen, spoiled)
        if n > len(c["used"]) or worn > least + (least >= 1 / 4):
            return None
        costs = self._costs(c, n, seen, spoiled)
        if until is not None and 0 <= until - n < len(costs) and costs[until - n] < max(TRIED, costs.min() + 1):
            return self.put(c, until - n, n, seen)
        runs = self._runs(costs, n)
        for a, z in runs if after is not None else ():
            start = max(a, after + max(n, 8))
            if start + n <= z:
                return self.put(c, start, n, seen)
        return self.put(c, self._place(runs, n), n, seen)

    def put(self, c, start, n, seen):
        """Uses these n frames."""
        end = min(start + n, len(c["used"]))
        again = n > len(c["used"]) or bool(c["used"][start:end].any())
        self._show(c, start, end)
        seen.setdefault(c["clip"]["id"], []).append((start, end))
        return {"clip": c, "start": start, "again": again}


def _needs(shots, k):
    """How many frames of its clip a shot shows: a stutter may be a frame longer the next time, and a freeze holds the next one.
    Quick ones in a row from one clip become a stutter when it has no other moment."""
    n, who = shots[k]["frames"], shots[k]["who"]
    most = n
    for s in shots[k + 1:]:
        if s["who"] in ("again", "still"):
            n = s["frames"] if s["who"] == "again" else n
            most = max(most, n + (s["who"] == "still"))
        elif s["beats"] <= .5 and (s["who"] == "same" or s["who"] == who != "new"):
            most = max(most, s["frames"])
        else:
            break
    return most


def _span(picture, frames):
    """(clip_id, from, to), or None for the artwork and for a clip that is gone."""
    clip = picture and picture["clip"] and picture["clip"]["clip"]["id"]
    return (clip, picture["start"], picture["start"] + frames) if clip and clip != ARTWORK else None


def _groups(shots):
    """[numbers of the shots that share a clip], a stutter and a freeze left out: they belong to the shot before them. What is
    hardest to find something for comes first: the opening, the two at the drop, and then the long ones."""
    groups, names, here, before = [], {}, None, None
    for k, s in enumerate(shots):
        who = s["who"]
        if who in ("again", "still"):
            if "picture" in s or not before or before.get("picture", {"clip": 1})["clip"]:
                continue
            who = s["who"] = "new"                       # more of a clip that was deleted since
        if who != "same" or not here:
            here = names.get(who) or []
            if not here:
                groups.append(here)
                names |= {"open": here} if not k else {}
                names |= {who: here} if who != "new" else {}
        here.append(k)
        before = s
    drop = next((k for k, s in enumerate(shots) if s["drop"]), 0)
    first = {drop: 1, _beside(shots, drop, -1): 1, 0: 0}
    return sorted(groups, key=lambda ks: (min(first.get(k, 2) for k in ks), -sum(_needs(shots, k) for k in ks)))


def _beside(shots, k, step):
    """The number of the next picture (step 1) or the one before (-1), as people see it. None at both ends."""
    return next((i for i in (range(k + 1, len(shots)) if step > 0 else range(k - 1, -1, -1))
                 if shots[i]["who"] not in ("again", "still")), None)


def _find_pictures(shots, footage, seen, only=None):
    """Gives every shot its "picture". One that has it already stays as it is. "keep" is what was there before a change:
    it stays when it fits. "avoid" is a clip that is only used again when there is nothing else. only: just that many of the
    groups, the hardest ones."""
    def find(k, clip, end, whole):
        s, n, keep = shots[k], _needs(shots, k), shots[k].get("keep")
        i, j = _beside(shots, k, -1), _beside(shots, k, 1)
        last, due = (shots[x] if x is not None else {} for x in (i, j))
        was, comes = last.get("picture"), due.get("picture") or due.get("keep")
        beside = [was and _span(was, last["frames"]), comes and _span(comes, due["frames"])]
        spoiled, never = footage.spoiled(*beside, not k, s["drop"]), None
        other = beside[0] if s["drop"] else beside[1] if due.get("drop") and "picture" in due else None
        if other and len(footage.clips) > 1:             # whatever was planned, the drop shows somebody else
            never = footage.find(other[0])
            clip = None if clip is never else clip
            keep = None if keep and keep["clip"] is never else keep
            # When only this clip has something new: a second away at least, or nobody sees that anything happens.
            spoiled.setdefault(other[0], []).append((max(0, other[1] - FPS), other[2] + FPS))
        picture = None
        if keep and (clip is None or clip is keep["clip"]):
            picture = _keep(keep, n, footage, seen, spoiled)
        elif clip:                                       # "open" runs straight into the start: the video goes round
            goes_on = {"until": shots[0]["picture"]["start"]} if s["who"] == "open" else {"after": end}
            picture = footage.more_of(clip, n, seen, **goes_on, spoiled=spoiled)
            if not picture and s["beats"] <= .5 and was and clip is was["clip"]:
                return _once_more(was, n)                # better a stutter than another clip for the blink of an eye
        near = [p["clip"] for p in (was, comes) if p]
        return picture or footage.take(n, near + [s.get("avoid")], seen, whole, video, never, place(k), spoiled, beside)

    def place(k):
        after = _beside(shots, k, 1)
        return "drop" if shots[k]["drop"] else "first" if not k else "before" if after is not None and shots[after]["drop"] else None

    video = sum(_needs(shots, k) for group in _groups(shots) for k in group if not _is_artwork(shots[k]))
    for group in _groups(shots)[:only]:
        clip, end, whole = None, None, sum(_needs(shots, k) for k in group)
        for k in group:
            s = shots[k]
            if "picture" not in s:
                s["picture"] = find(k, shots[0]["picture"]["clip"] if s["who"] == "open" else clip, end, whole)
                if _span(s["picture"], 1) and (not k or s["drop"]):
                    footage.note(None, _span(s["picture"], s["frames"]), not k, s["drop"])
                if place(k):
                    footage.turns[place(k)].append(s["picture"]["clip"]["clip"]["id"])
            whole -= _needs(shots, k)
            clip, end = s["picture"]["clip"], s["picture"]["start"] + s["frames"]
    if only:
        return
    before = None                                        # the last one that was not simply more of the one before it
    for k, s in enumerate(shots):
        if "picture" not in s:
            last = shots[k - 1]["picture"]
            # A freeze is the frame that was due next, held.
            s["picture"] = _once_more(last, s["frames"]) if s["who"] == "again" else {
                **last, "start": min(last["start"] + shots[k - 1]["frames"], len(last["clip"]["used"]) - 1), "exact": None}
        if s["who"] not in ("again", "still") and _span(s["picture"], 1):
            if before:
                footage.note(before, _span(s["picture"], s["frames"]), False, False)
            before = _span(s["picture"], s["frames"])


def _once_more(picture, n):
    """The same moment again. From a little earlier when it would run out of clip; one frame over is fine."""
    size = len(picture["clip"]["used"])
    fits = picture["start"] + n <= size + 1
    return picture if fits else {**picture, "start": max(0, size - n), "exact": None}


def _keep(picture, n, footage, seen, spoiled):
    """The same moment for a shot of another length; when that does not fit, another moment of the same clip."""
    c, start, was = picture["clip"], picture["start"], picture["frames"]
    size = len(c["used"])
    if n > size:
        return {**footage.put(c, 0, n, seen), "exact": picture["exact"] if start == 0 else None}
    here = any(a < start + n and start < z for a, z in seen.get(c["clip"]["id"], ()))
    # It is there for longer now, and what comes next in the clip was in another video.
    known = c["used"][start + was:start + n].any() and any(not footage.worn(x, n, seen, spoiled) for x in footage.clips)
    if start + n > size or here or known:
        return footage.more_of(c, n, seen, spoiled=spoiled)
    return {**footage.put(c, start, n, seen), "exact": picture["exact"]}


def _clip_facts(clip):
    seconds = clip["duration"]
    return {"clip_id": clip["id"], "path": str(clip["path"]), "clip_seconds": seconds and round(float(seconds), 3)}


def _artwork(path):
    """The artwork as the picture of a shot."""
    return {"clip": {"clip": {"id": ARTWORK, "path": path, "duration": None}, "used": np.zeros(1)}, "start": 0, "again": 0}


def _mix_in(shots, path, until, rng):
    """The artwork between the clips: every fourth to sixth picture, a bit more often after the drop, and once at least.
    Never the first one, never the one on the drop, neither for the blink of an eye nor for long, and not where the artwork
    lies on top anyway. Only shots that have no picture yet get it."""
    drop = next((k for k, s in enumerate(shots) if s["drop"]), 0)

    def room(k, longest):
        s, after = shots[k], shots[k + 1]["who"] if k + 1 < len(shots) else ""
        return ("picture" not in s and s["at"] < until and k and not s["drop"] and 1 <= s["beats"] <= longest
                and s["who"] not in ("again", "still", "same", "open") and after not in ("again", "still", "same"))

    def put(k):
        shots[k].update(who=ARTWORK, picture=_artwork(path))
    row, gap = 0, rng.choice([4, 5])
    for k, s in enumerate(shots):
        if s["who"] in ("again", "still"):
            continue
        row += 1
        near = any(_is_artwork(x) for x in shots[k + 1:k + 4])
        if row >= gap and not near and room(k, 2 if k >= drop else 5):
            put(k)
        if _is_artwork(s):
            row, gap = 0, rng.choice([4, 5] if k >= drop else [5, 6])
    if not any(map(_is_artwork, shots)):                 # a short video, or one that stays in its clips for long
        spots = [k for k in range(len(shots)) if room(k, 8)]
        if spots:
            put(max(spots, key=lambda k: (k > drop, -shots[k]["beats"])))


def _is_artwork(shot):
    return shot.get("segment", {}).get("clip_id") == ARTWORK or shot["who"] == ARTWORK


def _segment(s, rng):
    """One shot the way it is saved."""
    p, clip = s["picture"], s["picture"]["clip"]["clip"]
    # Always a little movement: long pictures creep, hits jump, and footage seen before comes closer to look different.
    push = [1.04, 1.08, 1.1] if s["beats"] >= 4 else [1.0, 1.04, 1.08] if s["level"] < 3 else [1.0, 1.08, 1.15]
    zoom = rng.choice(push) + (.06 if p["again"] else 0)
    out = {**_clip_facts(clip),
           "src_start": p.get("exact") or round(p["start"] / FPS, 4), "frames": s["frames"], "beats": round(float(s["beats"]), 3),
           "zoom": round(min(zoom, 1.15), 3), "into": s["into"]}
    return {**out, "zoom": 1.0, "still": True} if s["who"] == "still" else out


def _segments(shots, rng):
    out = [{**s["segment"], "into": s["into"]} if "segment" in s else _segment(s, rng) for s in shots]
    for a, b, before, s in zip(out, out[1:], shots, shots[1:]):
        if b.get("still"):
            a["zoom"] = 1.0                              # or the picture would jump back when it stops
        if "segment" not in s or "segment" not in before:
            _no_ghost(a, b)
    return out


def _no_ghost(a, b):
    """A clip does not fade into itself: a face would have two heads for a moment. And a picture that comes back as it was
    is a stutter, which has nothing to whip or zoom to."""
    if a and a["clip_id"] == b["clip_id"] and (b["into"]["type"] == "fade" or a["src_start"] == b["src_start"]):
        b["into"] = _into("cut", 0, 0)


# ---------------------------------------------------------------- the batch

def _looks(count, covers, rng, before=()):
    """Hook style, cover layout and grade per video: neighbours differ in all three, no combination comes twice, and three
    in a row have three styles and layouts.
    covers: the layouts there are to choose from. `before`: the looks of the videos made earlier, oldest first."""
    pools = STYLES, covers, {k: v for k, v in GRADES.items() if v}
    used, out = {}, list(before)
    for look in out:
        for x in enumerate(look):
            used[x] = used.get(x, 0) + 1
    for _ in range(count):
        nothing = (None, None, None)
        older, last = [nothing, nothing, *out][-2:]

        def cost(look):
            same = 2 * sum(a == b for a, b, pool in zip(look, last, pools) if len(pool) > 1)
            same += sum(a == b for a, b, pool in zip(look[:2], older, pools) if len(pool) > 2)
            wear = sum((used.get(x, 0) + 1) / pool[x[1]] for x, pool in zip(enumerate(look), pools))
            return same, look in out, wear + rng.random()
        look = min(itertools.product(*pools), key=cost)
        for x in enumerate(look):
            used[x] = used.get(x, 0) + 1
        out.append(look)
    return out[len(before):]


def _art_from(frames, drop, cuts, beat):
    """The frame the artwork comes in on by itself: for the last quarter, but at least half of what follows the drop is
    left to the pictures. On a cut when there is one close by."""
    seen = (frames + (drop or 0)) / 2
    want = max(.75 * frames, seen)
    near = [f for f in cuts if f >= seen - 1 and abs(f - want) <= 2 * beat * FPS]
    return min(near, key=lambda f: abs(f - want), default=round(math.ceil(want / FPS / beat - .01) * beat * FPS))


def _place_art(plan, cuts):
    """Puts artwork that nobody moved near the end. The words that come with it need that moment without artwork too."""
    cover = plan["cover"]
    if cover["own"] or cover["layout"] == "none" and not _ending(plan):
        return
    cover["from"] = _art_from(plan["frames"], plan["drop_frame"], cuts, 60 / plan["bpm"])


def _art_on(plan):
    """From which frame on there is artwork over the video. The end when there is none."""
    return plan["frames"] if plan["cover"]["layout"] == "none" else layers.art_from(plan)


def _ending(plan):
    """The words over and under the artwork at the end."""
    return [t for t in plan["texts"] if t["pos"] in layers.ENDING]


def _ending_text(place, text, look=None):
    """look: what somebody made of such words before."""
    return {"text": " ".join(text.split()), **layers.TEXT, "style": "big_center", "from": "art", **(look or {}), "pos": place}


def _crowd(spots, history):
    """How much of each window was seen lately: the last video counts most."""
    start = np.array([w["start"] for w in spots])
    end, out = start + spots[0]["frames"] / FPS, np.zeros(len(spots))
    for age, h in enumerate(reversed(history)):
        weight = .5 if age == 0 else .3 if age < 3 else .18 if age < 8 else .08
        shared = np.minimum(end, h["end"]) - np.maximum(start, h["start"])
        out += weight * np.clip(shared / np.minimum(end - start, h["end"] - h["start"]), 0, 1)
        out += (weight / 2 + .05) * (np.abs(start - h["start"]) < .1)
    return out


def _pick(spots, history, rng):
    """(flow, window) for the next video: a shape that was not used lately, where the song has what it needs."""
    worth = np.array([w["score"] for w in spots]) - _crowd(spots, history)
    worth += np.array([.06 * rng.random() for _ in spots])
    best = {}
    for flow in FLOWS:
        fit = np.array([_suits(flow, w) for w in spots], dtype=float)
        if fit.any():
            twin = [any(h["flow"] == flow and abs(h["start"] - w["start"]) < .1 for h in history) for w in spots]
            value = np.where(fit > 0, worth - .5 * (1 - fit) - .4 * np.array(twin), -9)
            best[flow] = float(value.max()), spots[int(value.argmax())]
    if not best:                                         # nothing stands out in this song
        return "drums", spots[int(worth.argmax())]
    lately = [h["flow"] for h in history][-max(1, round(.7 * len(best))):]
    fresh = [f for f in best if f not in lately] or list(best)
    low = min(best[f][0] for f in fresh)
    flow = rng.choices(fresh, [.15 + best[f][0] - low for f in fresh])[0]
    return flow, best[flow][1]


def _allowed(transitions):
    """The transitions somebody ticked, in a fixed order. A plain cut is always one of them."""
    if transitions is None:
        return list(TRANSITIONS)
    return [t for t in TRANSITIONS if t == "cut" or t in transitions]


def facts(plan):
    """What `before` wants to know about a video that was made."""
    used = {s["into"]["type"] for s in plan["segments"] if "into" in s} - {"cut", "fade"}
    return {"start": plan["start"], "bars": plan["bars"], "flow": plan.get("flow"), "style": plan["hook"]["style"],
            "layout": plan["cover"]["layout"], "grade": plan["grade"], "main": sorted(used)}


def _history(before, analysis):
    """The videos made earlier, oldest first. `before` comes newest first, and older videos know less about themselves."""
    out = []
    for h in reversed(before or []):
        if h.get("start") is None or not h.get("bars"):
            continue
        like = SHAPES.get(h.get("flow"), SHAPES[OLD])["like"]
        out.append({"start": h["start"], "end": h["start"] + h["bars"] * _bar(analysis), "flow": h.get("flow"),
                    "used": h.get("main") or like[:1], "look": (h.get("style"), h.get("layout"), h.get("grade"))})
    return out


def _good(spots, analysis):
    """The windows of the best kind this song has, and no others: being used before is no reason to take a worse one. Other
    clips, cuts and looks make a video a new one, not a start in the middle of a drop."""
    bars = spots[0]["bars"]
    waits, longest = _waits(bars), _longest_build(bars)
    real, short = _drops_with_a_build(analysis)

    def before(drop, least, most):
        """The windows with so many bars before this drop."""
        return [w for w in spots if w["drop_bar"] and w["start_bar"] + w["drop_bar"] == drop and least <= w["drop_bar"] <= most]

    def usual(drops):
        """The windows that start in the build of one of these drops: with all of a short build, up to 8 bars of it in a long
        video, and in the others one bar more or less for a change. Where there is a hole, a shorter build that is heard."""
        out = []
        for drop, (build, _) in drops.items():
            there = _heard(before(drop, 1, min(build, max(waits))), analysis)
            most = max((w["drop_bar"] for w in there), default=0)
            out += [w for w in there if w["drop_bar"] >= (most if waits is LONG_WAITS else min(most, 3 if bars > 8 else 2))]
        return _heard(sorted(out, key=spots.index), analysis)      # still the best first
    build = usual(real)
    if build:                                            # two bars of drums and then calm again are not what people wait for
        lasts = [real[w["start_bar"] + w["drop_bar"]][1] / (bars - w["drop_bar"]) for w in build]
        most = max((min(1, much) for much in lasts if much < math.inf), default=0)
        return [w for w, much in zip(build, lasts) if much >= .75 * most]
    most = max(bars * 2 / 3, bars - 3)
    late = [w for drop, (build, _) in real.items() for w in before(drop, longest + 1, min(build, most))]
    if late:                                             # the song is over soon after it: rather a long wait than no drop
        return _soonest(sorted(late, key=spots.index), analysis)
    build = usual(short)
    if build:
        return build
    # No drop that anything leads up to. Then a drop at least, and else the places where it gets busier.
    build = _heard([w for w in spots if 1 <= (w["drop_bar"] or 0) <= longest], analysis)
    if build:
        return [w for w in build if w["drop_bar"] > 1] or build
    late = [w for w in spots if longest < (w["drop_bar"] or 0) <= most]
    if late:
        return _soonest(late, analysis)
    calm = _heard([w for w in spots if not w["drop_bar"]] or spots, analysis)       # rather no drop than one when the video is over
    return [w for w in calm if w["score"] > calm[0]["score"] - .15]


def _drops_with_a_build(analysis):
    """({bar: (how many bars of build are before it, how many it lasts)} of the drops, the same of those with a stop of 2 or 3
    bars before them). The first drop is one when somebody put it there, whatever it sounds like and for as long as it takes."""
    real, short = {}, {}
    if not analysis.get("drops"):
        return real, short
    for i, (d, (build, lasts)) in enumerate(zip(analysis["drops"], beats.builds(analysis))):
        d, sure = _bar_index(analysis, d), not i and analysis.get("drop_ok")
        if sure:
            build, lasts = d if build < 2 else build, math.inf if beats.by_hand(analysis) else max(lasts, beats.BUILD)
        if sure or min(build, lasts) >= beats.BUILD:
            real[d] = build, lasts
        elif build >= 2:
            short[d] = build, lasts
    return real, short


def _soonest(spots, analysis):
    spots = _heard(spots, analysis)
    least = min(w["drop_bar"] for w in spots)
    return [w for w in spots if w["drop_bar"] <= least + 2]


def _heard(spots, analysis):
    """Not the ones that start in a hole, a stop of two bars before a drop for one: nobody waits for the sound to begin."""
    level = analysis.get("level") or []

    def silent(w):
        first_bar = level[int(w["start"] / beats.LEVEL_STEP):int((w["start"] + _bar(analysis)) / beats.LEVEL_STEP)]
        return len(first_bar) and np.median(first_bar) < .02
    return [w for w in spots if not silent(w)] or spots


def plan_batch(song, analysis, clips, count, seed, options=None):
    """`count` VideoPlans. Same input and seed, same plans.

    song: "song_path" (or "path"), "cover_path" (or "cover").
    options: "hooks" (texts, one per video), "seconds" (how long the videos are), "pace" ("calm", "auto", "hard"),
    "transitions" (the allowed ones), "art" {"over": near the end, "mixed": between the clips},
    "art_look" (how the artwork near the end looks, as in layers.ART, or nothing: every video another way),
    "ending" {"above", "below"} (words over and under it), "ending_look" (the same with how they look),
    "one" (every video is a single clip), "fade" (of the music, as in layers.FADE),
    "before" (facts of the last videos of this song, newest first: "start", "bars", "flow", "style", "layout", "grade"),
    "shown" (what every earlier video shows of the clips, of all songs, oldest first: for each a list of what `shown_in` says),
    "tried" (the same for earlier versions of this very video, which nobody else saw).
    """
    options = options or {}
    rng = random.Random(f"batch {seed}")
    beat = analysis["beat"]
    path = song.get("song_path") or song["path"]
    cover = song.get("cover_path") or song.get("cover") or None
    art = {"over": True, "mixed": False, **(options.get("art") or {})}
    pace = options.get("pace") if options.get("pace") in PACES else "auto"
    allowed = _allowed(options.get("transitions"))

    spots = _good(windows(analysis, _seconds(options.get("seconds"))), analysis)
    if not any(analysis.get("energy") or [1]):
        raise PlanError("This song file is silent. Export it again and add the new file.")
    texts = words.lines(count, options.get("hooks"))
    history = _history(options.get("before"), analysis)
    ending, styles = options.get("ending") or {}, options.get("ending_look") or {}
    ending = [_ending_text(k, ending[k], styles.get(k)) for k in layers.ENDING if ending.get(k) and (art["over"] or not cover)]
    model = dict(options.get("art_look") or {})
    covers = COVERS if cover and art["over"] else {"none": 1}
    if covers is COVERS and (ending or model.get("layout") in ALL_COVERS):
        covers = {model.get("layout") or ENDCARD: 1}
    looks = _looks(count, covers, rng, [h["look"] for h in history])
    one, drafts = bool(options.get("one")), []
    for i, look in enumerate(looks):
        flow, window = _pick(spots, history, rng)
        flow = ONE if one else flow
        # Dice of their own: what is ticked must not change which parts of the song get picked.
        hits = _hits(flow, allowed, random.Random(f"hits {seed}/{i}"), history[-1]["used"] if history else None)
        history.append({"start": window["start"], "end": window["start"] + window["frames"] / FPS, "flow": flow, "used": hits})
        plan = {"song_path": str(path), "cover_path": str(cover) if cover else None, "fps": FPS, "width": WIDTH, "height": HEIGHT,
                **_song_place(window, analysis), "flow": flow, "pace": pace, "transitions": allowed,
                "sections": _sections(window, pace, _begun(window["frames"], beat)), "segments": [],
                # Lower down is where faces are.
                "hook": {"text": texts[i], **layers.TEXT, "style": look[0]},
                "texts": [{"id": f"t{k}", **text} for k, text in enumerate(ending, 1)],
                "cover": {**layers.ART, **model, "from": None, "to": None, "layout": look[1], "mixed": bool(cover and art["mixed"]), "own": False},
                "grade": look[2], "amount": 1.0, "flash": False, "fade": {**layers.FADE, **(options.get("fade") or {})}}
        dice = random.Random(f"cuts {seed}/{i}")
        if one:
            _put_on_top(plan)
            drafts.append((plan, hits, dice))
            continue
        shots = _new_shots(plan, analysis, _anew(plan), dice)
        _no_blink(shots)
        _place_art(plan, [s["at"] for s in shots])
        _make_room(plan)
        if plan["cover"]["mixed"]:
            _mix_in(shots, plan["cover_path"], _art_on(plan), dice)
        _change_pictures(shots, allowed, *hits, dice)
        drafts.append((plan, shots, {}))

    footage = _Footage(_Clips(clips, options.get("shown"), options.get("tried")), round(8 * beat * FPS) + 1, rng)
    if one:
        for plan, hits, dice in drafts:
            _run_one(plan, footage, dice, hits=hits)
        return [plan for plan, _, _ in drafts]
    # The first shots are what people see first, and the drop is what they wait for. So all videos get those before anything else
    # is handed out.
    for only in (1, 3, None):
        for _, shots, seen in drafts:
            _find_pictures(shots, footage, seen, only)
    for plan, shots, _ in drafts:
        plan["segments"] = _segments(shots, rng)
    return [plan for plan, _, _ in drafts]


def _song_place(window, analysis):
    """Which part of the song a plan is, as it is saved."""
    return {"start": round(window["start"], 6), "start_bar": window["start_bar"], "bpm": analysis["bpm"], "kind": window["kind"],
            "frames": window["frames"], "seconds": round(window["frames"] / FPS, 3), "bars": _begun(window["frames"], _bar(analysis)),
            "drop_frame": _drop_frame(window, analysis)}


def _drop_frame(window, analysis):
    return None if window["drop_bar"] is None else round(window["drop_bar"] * _bar(analysis) * FPS)


def _beats(plan):
    """How many beats a video has. It rarely ends on one; what is only a frame off does."""
    beat = 60 / plan["bpm"] * FPS
    half = round(2 * plan["frames"] / beat) / 2
    return half if abs(half * beat - plan["frames"]) <= 1 else plan["frames"] / beat


def _drop_beat(plan):
    return None if plan["drop_frame"] is None else 4 * round(plan["drop_frame"] * plan["bpm"] / (240 * FPS))


def _anew(plan, before=()):
    """The stretches that get new pictures: [(from beat, to beat, level, own)], everywhere the level is another one than
    `before`, which has the old one for each beat. A part and the drop always start a new stretch."""
    out, drop, total = [], _drop_beat(plan), _beats(plan)
    for s, at in zip(plan["sections"], _starts(plan["sections"])):
        goes_on = False
        for beat in range(at, at + s["beats"]):
            new = beat >= len(before) or before[beat] != s["level"]
            if new and goes_on and beat != drop:
                out[-1][1] = beat + 1
            elif new:
                out.append([beat, beat + 1, s["level"], s["own"]])
            goes_on = new
    if out and out[-1][1] >= total:
        out[-1][1] = total
    return out


def _new_shots(plan, analysis, stretches, rng):
    """The shots of these stretches, still without pictures."""
    first = 2 * max(0, _bar_index(analysis, plan["start"]))
    busy, total = beats.busy(analysis)[first:first + 2 * plan["bars"]], _beats(plan)
    cuts = _cuts(plan["flow"], stretches, _drop_beat(plan), total, busy, rng)
    return _shots(cuts, 60 / plan["bpm"], total, plan["frames"], plan["drop_frame"])


# ---------------------------------------------------------------- changing a video

NOTHING = "Nothing to change there."
NO_ART = "This song has no cover art yet. Add it to the song first, then choose where it goes."
OF_THE_VIDEO = {"start_bar", "seconds", "pace", "transitions", "flow"}
CHANGES = {*OF_THE_VIDEO, "slide", "sections", "section", "segment", "clips", "hook", "text", "ending", "art", "fade", "grade", "amount"}
DETAILS = {"level", "clip_id", "src_start", "clip", "into", "set"}      # of a part, a picture or a text


def replan(plan, song, analysis, clips, change, seed, shown=(), tried=()):
    """A new plan with one thing changed, or a few. The old plan is left alone, and so is everything not asked for.
    shown, tried: what the other videos show, and the earlier versions of this one, as in plan_batch."""
    clips = _Clips(clips, shown, tried)
    if not isinstance(change, dict) or not set(change) & CHANGES or set(change) - CHANGES - DETAILS:
        raise PlanError(NOTHING)
    new, rng = _complete(plan, analysis, clips), random.Random(f"change {seed}")
    new["cover_path"] = new["cover_path"] or song.get("cover_path") or song.get("cover") or None
    if set(change) & OF_THE_VIDEO:
        _change_video(new, analysis, clips, change, rng)
    if "slide" in change:
        _slide(new, analysis, clips, change["slide"], rng)
    if "clips" in change:
        _only(change["clips"], ["other"])
        _other_pictures(new, clips, rng)
    if "sections" in change:
        _change_sections(new, analysis, clips, change["sections"], rng)
    if "section" in change:
        _change_section(new, analysis, clips, change, rng)
    if "segment" in change:
        _change_segment(new, clips, change, rng)
    if "hook" in change:
        _change_text(new, "hook", _from_outside(change["hook"]))
    if "text" in change:
        if "set" not in change:
            raise PlanError(NOTHING)
        _change_text(new, change["text"], change["set"])
    if "ending" in change:
        _change_ending(new, change["ending"])
    if "fade" in change:
        _change_fade(new, change["fade"])
    if {"grade", "amount"} & set(change):
        new.pop("old_grade", None)
    if "grade" in change:
        new["grade"] = _only(change["grade"], GRADES)
    if "amount" in change:
        new["amount"] = _number(change["amount"], 0, 1)
    if "art" in change:
        _change_art(new, clips, change["art"], rng)
    return new


def _only(value, choices):
    if value not in choices:
        raise PlanError(NOTHING)
    return value


def _number(value, low, high, why=NOTHING):
    if type(value) not in (int, float) or not low <= value <= high:
        raise PlanError(why)
    return value


def _places(segments):
    """The frame every picture starts on."""
    return list(itertools.accumulate((s["frames"] for s in segments[:-1]), initial=0))


def _edges(plan):
    """The frames where the parts start, and the end."""
    return [min(round(at * 60 / plan["bpm"] * FPS), plan["frames"]) for at in _starts(plan["sections"])] + [plan["frames"]]


def _texts(plan):
    return [plan["hook"], *plan["texts"]]


def _complete(plan, analysis, clips=()):
    """A copy with everything in it, in the way of today. An older plan gets what it lacks from what it has: its cuts stay
    as they are, and so does everything people see."""
    new = copy.deepcopy(plan)
    seconds = {c["id"]: round(float(c["duration"]), 3) for c in clips if c.get("duration")}
    beat = 60 / new["bpm"] * FPS
    halves = [round(2 * f / beat) / 2 for f in [*_places(new["segments"]), new["frames"]]]
    for s, at, a, z in zip(new["segments"], _places(new["segments"]), halves, halves[1:]):
        hard = "cut" if at == 0 or at != new["drop_frame"] else "flash" if new.get("flash") else "zoom"   # as it looked
        s.setdefault("beats", z - a)
        s.setdefault("into", _into(hard, 0, s["frames"]))
        s.setdefault("clip_seconds", seconds.get(s["clip_id"]))
        if s["clip_id"] == ARTWORK:                      # another picture may have been added to the song since
            s["path"] = new["cover_path"] or s["path"]
    new.setdefault("start_bar", max(0, _bar_index(analysis, new["start"])))
    new.setdefault("flow", OLD)
    new.setdefault("pace", "auto")
    new.setdefault("transitions", list(TRANSITIONS))
    new.setdefault("seconds", round(new["frames"] / FPS, 3))
    new["fade"] = {**layers.FADE, **new.get("fade", {})}
    if "amount" not in new:
        new["amount"] = 1.0
        if new["grade"] != "none":
            new["old_grade"] = True                      # in the colours it has, until somebody touches the filter
    if "sections" not in new:                            # from before 1.1
        new["flash"], new["sections"] = False, []
        auto = _per_beat(_sections(_where(new, analysis), new["pace"], 4 * new["bars"]))
        for at in range(0, 4 * new["bars"], 8):
            pictures = sum(a < at + 8 and z > at for a, z in zip(halves, halves[1:]))
            now = 0 if pictures <= 1 else 1 if pictures == 2 else 2 if pictures <= 5 else 3 if pictures <= 8 else 4
            new["sections"].append({"level": now, "auto": _most(auto[at:at + 8]), "own": False})
    for s in new["sections"]:
        s.setdefault("beats", 8)
    _named(new["sections"], _drop_beat(new))
    hook, *new["texts"] = layers.texts(new)
    new["hook"] = {k: hook[k] for k in ("text", *layers.TEXT)}
    if "from" not in new["cover"]:                       # the way of 1.1: near the end, or there from the start
        layout, start = new["cover"]["layout"], new["cover"].get("from_frame") or None
        new["cover"] = {**layers.ART, "layout": layout, "from": start, "own": layout != "none" and not start}
        if "size" not in plan["hook"]:                   # else it got the words of a video of today
            _as_it_was(new, start)
        _make_room(new)
    new["cover"] = {**layers.ART, "own": True, **new["cover"]}
    return new


def _as_it_was(new, start):
    """1.1 made the words smaller above the artwork, or above the small one. Only lower ones and the very big ones had their
    full size until it came: those end there now."""
    hook, layout = new["hook"], new["cover"]["layout"] if new["cover_path"] else "none"
    if layout in BIG and start and (hook["pos"] != "top" or hook["style"] == "big_center"):
        return
    if layout in BIG:
        hook["pos"] = "top"
    hook.update(textart.without_room(hook, textart.CARDS[layout].hook_box if layout in textart.CARDS else textart.SAFE))


def _per_beat(sections):
    return [s["level"] for s in sections for _ in range(s["beats"])]


def _where(plan, analysis):
    """The window of a plan. By its place in the song, as the grid may have moved since."""
    drop = _drop_beat(plan)
    return _window(analysis, max(0, _bar_index(analysis, plan["start"])), plan["frames"], _song_parts(analysis),
                   None if drop is None else drop // 4)


def _wanted_sections(plan, analysis, own=()):
    """The parts that the track wants in this plan, and over them the ones set by hand."""
    return _sections(_where(plan, analysis), plan["pace"], _begun(plan["frames"], 60 / plan["bpm"]), own)


def _set_by_hand(plan):
    return [(at, at + s["beats"], s["level"]) for s, at in zip(plan["sections"], _starts(plan["sections"])) if s["own"]]


def _change_video(new, analysis, clips, change, rng):
    """Another part of the song, length, pace, flow or other transitions: new cuts, with the same pictures as far as they fit."""
    ticked, frames, start_bar = new["transitions"], new["frames"], new["start_bar"]
    if "transitions" in change:
        if not isinstance(change["transitions"], (list, tuple)) or set(change["transitions"]) - set(TRANSITIONS):
            raise PlanError(NOTHING)
        new["transitions"] = _allowed(change["transitions"])
    if "seconds" in change:
        frames = _frames(analysis, _number(change["seconds"], SHORTEST, LONGEST,
                                           f"A video can be {SHORTEST} to {LONGEST} seconds long. Type a number between those."))
        start_bar = _start_for(new, frames, analysis)
    if "start_bar" in change:
        start_bar = round(_number(change["start_bar"], -9999, 9999))
    start_bar = min(max(start_bar, 0), _last_start(analysis, frames))    # dragged past the end: as far as it goes
    if "pace" in change and _only(change["pace"], PACES) != new["pace"]:
        before, new["pace"] = _per_beat(new["sections"]), change["pace"]
        new["sections"] = _wanted_sections(new, analysis, _set_by_hand(new))
        _recut(new, analysis, clips, _anew(new, before), rng)
    if {"start_bar", "seconds", "flow"} & set(change):
        there, drop = _is_there(new, analysis), _drop_beat(new)
        if "flow" in change or not there or start_bar != new["start_bar"]:
            # Only somebody who puts it on another bar wants another drop, or one who leaves no room for this one.
            stays = there and drop is not None and (start_bar == new["start_bar"] or "start_bar" not in change)
            drop = new["start_bar"] + drop // 4 - start_bar if stays else None
            drop = None if drop is None or drop * _bar(analysis) > (frames - BLINK) / FPS else drop
            _move(new, _window(analysis, start_bar, frames, _song_parts(analysis), drop), analysis, change.get("flow"))
            _recut(new, analysis, clips, _anew(new), rng, moved=True, clip=change.get("clip_id"))
        elif frames != new["frames"]:
            _other_length(new, frames, analysis, clips, rng)
    if "transitions" in change:
        _other_transitions(new, ticked, rng)


def _start_for(plan, frames, analysis):
    """The bar to start on when the video gets another length. The same one, but never so that the drop is lost, or comes
    when the video is nearly over."""
    start, drop, bars = plan["start_bar"], _drop_beat(plan), frames / FPS / _bar(analysis)
    if not drop or drop // 4 <= bars * 2 / 3:
        return start
    return start + drop // 4 - max(1, _longest_build(bars))


def _is_there(plan, analysis):
    """Is the music still where the plan has it? Not when the beat was put right since, or the drop, by hand. One that is only
    not called a drop any more stays the drop of this video: 1.4 found some that are none."""
    window = _window(analysis, plan["start_bar"], plan["frames"], _song_parts(analysis))
    if abs(plan["bpm"] - analysis["bpm"]) > .001 or abs(plan["start"] - window["start"]) > .001:
        return False
    return (plan["drop_frame"] == _drop_frame(window, analysis) or window["drop_bar"] is None or not beats.by_hand(analysis)
            or plan["start_bar"] + window["drop_bar"] != _bar_index(analysis, analysis["drops"][0]))


def _move(new, window, analysis, flow=None):
    """Puts the plan on another part of the song, and in another flow when it is asked for or needed."""
    if flow == "other":
        flow = _next_flow(new["flow"], window)
    elif not flow:
        flow = new["flow"]
        if flow == OLD or flow != ONE and not _suits(flow, window):      # not the two that would throw out most of the clips
            flow = _next_flow(flow, window, skip=("answer", "jump"))
    # A speed set by hand belongs to that part of the music.
    shift = 4 * (window["start_bar"] - new["start_bar"])
    own = [(a - shift, z - shift, level) for a, z, level in _set_by_hand(new)]
    new.update(**_song_place(window, analysis), flow=_only(flow, {*FLOWS, ONE}))
    new["sections"] = _wanted_sections(new, analysis, own)


def _next_flow(flow, window, skip=()):
    """The next shape after this one that suits this part of the song. Asked again and again it goes round all of them."""
    names = [f for f in FLOWS if f not in skip or f == flow]
    fits = {f: _suits(f, window) for f in names}
    if flow not in names:
        return max(names, key=fits.get) if any(fits.values()) else "drums"
    turn = names[names.index(flow) + 1:] + names[:names.index(flow)]
    return next((f for f in turn if fits[f]), "drums" if flow != "drums" else "threes")


def _other_length(new, frames, analysis, clips, rng):
    """The same start with another end: what was there stays, only the last pictures are new."""
    own, before, beat, was = _set_by_hand(new), _per_beat(new["sections"]), 60 / new["bpm"], []
    if before != _per_beat(_wanted_sections(new, analysis, own)):    # an older version chose the speeds, and they stay too
        was = [(at, at + s["beats"], s["level"]) for s, at in zip(new["sections"], _starts(new["sections"]))]
    if frames > new["frames"]:
        # The end was made for an end: go on from the last bar line with a cut on it.
        ends, places = _beats(new), [round(2 * at / FPS / beat) / 2 for at in _places(new["segments"])]
        before = before[:int(max(p for p in places if p % 4 == 0 and (p <= ends - 2 or not p)))]
    else:
        new["segments"] = _cut_off(new["segments"], frames, _beats({**new, "frames": frames}))
    drop, room = _drop_beat(new), _covered_from(new)
    drop = None if drop is None or drop >= _begun(frames, beat) else drop // 4
    new.update(_song_place(_window(analysis, new["start_bar"], frames, _song_parts(analysis), drop), analysis))
    new["sections"] = _wanted_sections(new, analysis, was or own)
    for s, at in zip(new["sections"], _starts(new["sections"])):
        if s["own"] and not any(a <= at < z for a, z, _ in own):
            s.update(own=False, auto=s["level"])
    _place_art(new, _places_for_art(new))
    _make_room(new, room)
    _recut(new, analysis, clips, _anew(new, before), rng)


def _slides(plan, analysis):
    """[bars to the left, bars to the right] that the drop can go: a bar of build and a bar of drop stay in the video, and the song
    has to be there."""
    drop, start = _drop_beat(plan), plan["start_bar"]
    there = abs(plan["bpm"] - analysis["bpm"]) < .001 and abs(plan["start"] - analysis["first_downbeat"] - start * _bar(analysis)) < .001
    if not drop or not there:                            # when the beat was put right since, the bars are somewhere else now
        return [0, 0]
    left = max(1 - drop // 4, start - _last_start(analysis, plan["frames"]))
    return [min(0, left), max(0, min(start, math.floor(plan["frames"] / FPS / _bar(analysis) + 1e-6) - 1 - drop // 4))]


def _slide(new, analysis, clips, by, rng):
    """The drop comes so many bars later, or earlier, and everything goes with it: the cuts, the clips, the words and the artwork
    stay where they are in the music. Only what is empty then, at the start or at the end, gets new pictures."""
    least, most = _slides(new, analysis)
    if type(by) is not int or not by or not least <= by <= most:
        raise PlanError(NOTHING)
    old, beat, whole = copy.deepcopy(new), 60 / new["bpm"], 4 * abs(by)
    own = [(a + 4 * by, z + 4 * by, level) for a, z, level in _set_by_hand(new)]
    new.update(_song_place(_window(analysis, new["start_bar"] - by, new["frames"], _song_parts(analysis), _drop_beat(new) // 4 + by), analysis))
    new["sections"] = _wanted_sections(new, analysis, own)
    shift = new["drop_frame"] - old["drop_frame"]
    _slide_what_is_on_top(new, old, shift)
    if new["flow"] == ONE:
        return _one_again(new, clips, rng, later=4 * by)
    kept = _slid(new, 4 * by, beat)
    if by > 0:
        gap = {**kept[0], "clip_id": None, "frames": round(whole * beat * FPS), "beats": float(whole), "into": _into("cut", 0, 0)}
        new["segments"] = [gap, *kept]
        rest = _as_shots(new)[1:]
        del rest[0]["into"]                              # it was the opening, and has something before it now
        stretches = [(a, min(z, whole), level, mine) for a, z, level, mine in _anew(new) if a < whole]
    else:                                                # the end was made for an end: go on from the last bar line with a cut on it
        ends, new["segments"] = _beats(new) - whole, kept
        rest = _as_shots(new)
        edge = int(max((s["beat"] for s in rest if s["beat"] % 4 == 0 and s["beat"] <= ends - 2), default=0))
        rest = [s for s in rest if s["beat"] < edge]
        stretches = _anew(new, _per_beat(new["sections"])[:edge])
    _put_together(new, _new_shots(new, analysis, stretches, rng) + rest, _Footage(clips, round(8 * beat * FPS) + 1, rng), rng)
    _fit_transitions(new["segments"])


def _slid(plan, by, beat):
    """The pictures of a plan so many beats later, or earlier, as far as they are still in the video. Every frame comes from its
    beat again."""
    total, out = _beats(plan), []
    starts = [round(2 * at / FPS / beat) / 2 for at in _places(plan["segments"])]
    for s, a, z in zip(plan["segments"], starts, [*starts[1:], total]):
        a, z = a + by, min(z + by, total)
        if z <= 0 or a >= total:
            continue
        if a < 0:                                        # the video starts in the middle of it now
            src, whole = s["src_start"] - a * beat * (s["clip_id"] != ARTWORK and not s.get("still")), s.get("clip_seconds")
            s, a = {**s, "src_start": round(src % whole if whole and src >= whole else src, 4)}, 0
        first, last = (plan["frames"] if b >= total - .01 else round(b * beat * FPS) for b in (a, z))
        out.append({**s, "frames": last - first, "beats": round(z - a, 3)})
    out[0]["into"] = _into("cut", 0, 0)
    if by > 0:                                           # a last one that is hardly there looks like a mistake
        while len(out) > 1 and (out[-1]["beats"] <= .5 or out[-1]["frames"] < BLINK):
            short, last = out.pop(), out.pop()
            out.append({**last, **{k: last[k] + short[k] for k in ("frames", "beats")}})
    out = [_lasting(s) for s in out]
    for before, s in zip(out, out[1:]):
        if s.get("still") and not before.get("still"):   # the one before it may be a frame shorter or longer now
            s["src_start"] = _held(before)
    return out


def _slide_what_is_on_top(new, old, shift):
    """Whatever has a time of its own goes along. What would be out of the video then, or hardly in it, stays at its edge, as long
    as it was."""
    covered, frames, beat = _covered_from(old), new["frames"], 60 / new["bpm"] * FPS
    _slide_art(new, shift, beat)
    was, now = ((layers.art_from(p) if _ending(p) else _covered_from(p)) or frames for p in (old, new))
    for text in _texts(new):
        a, z = text["from"], text["to"]
        first, last = layers.when(text, old)
        room = now if last <= was else frames            # what was over before the ending does not come to lie on it
        lasts = min(last - first, room)
        least = min(lasts, FPS)                          # less than that nobody can read
        first, last = (x + shift if type(end) is int else x for x, end in ((first, a), (last, z)))
        if covered and z == covered:                     # its end is where the artwork comes in
            last = _covered_from(new)
        if type(a) is int and type(z) is int and min(last, room) - max(first, 0) < least:
            first, last = (0, lasts) if first < 0 else (room - lasts, room)
        if type(a) is int:
            text["from"] = max(0, first) if room - first >= least else room - lasts
        if type(z) is int:
            text["to"] = min(last, room) if last >= least else lasts


def _slide_art(new, shift, beat):
    """Artwork that somebody put somewhere goes along with the drop. By itself it is the ending: that stays near the end, or it
    would lie over the new pictures there, or be cut off."""
    cover, frames = new["cover"], new["frames"]
    if not cover["own"] and cover["to"] is None:
        if type(cover["from"]) is int:
            soonest = _art_from(frames, new["drop_frame"], [f + shift for f in _places(new["segments"])], beat / FPS)
            cover["from"] = round(min(math.ceil(soonest / beat - .01), (frames - 45) // beat) * beat)       # and a second and a half are left
        return
    a, z = cover["from"], cover["to"]
    lasts = (z if type(z) is int else frames) - (a if type(a) is int else 0)
    least = min(lasts, 45)                               # frames: less than that is not seen
    if type(a) is int:
        cover["from"] = min(max(0, a + shift), frames - least)
    if type(z) is int:
        cover["to"] = min(max(z + shift, least), frames)
        if type(a) is int and cover["to"] - cover["from"] < least:
            cover["from"], cover["to"] = (0, lasts) if a + shift < 0 else (frames - lasts, frames)


# ---------------------------------------------------------------- one clip from start to end

def _put_on_top(plan):
    """Where the artwork comes in when nobody moved it, and the words that make room for it."""
    was = _covered_from(plan)
    _place_art(plan, _places_for_art(plan))
    _make_room(plan, was)


def _places_for_art(plan):
    """The cuts it can come in on. A single clip has none to go by, so there it is the bar lines."""
    bar = 240 / plan["bpm"] * FPS
    return [round(k * bar) for k in range(math.ceil(plan["frames"] / bar))] if plan["flow"] == ONE else _places(plan["segments"])


def _one_again(new, clips, rng, clip=None, moment=None, other=False, later=0, art=True):
    """The single clip after a change: the same one with the same moments, as far as nothing else was asked for. clip: the id of
    another one. moment: (frame, second), what is to be seen there. other: any other clip. later: the video is so many beats
    later in it than before. art: a picture that somebody made the artwork stays that."""
    footage, beat = _Footage(clips, round(480 / new["bpm"] * FPS) + 1, rng), 60 / new["bpm"] * FPS
    shown = [s["clip_id"] for s in new["segments"] for _ in range(s["frames"]) if s["clip_id"] != ARTWORK]
    now = max(dict.fromkeys(shown), key=shown.count, default=None)
    if clip is not None and not footage.find(clip):
        raise PlanError("That clip is not with your clips any more. Choose another one.")
    same, old = clip in (None, now) and not other, new["segments"]
    known = _moments(old, round(later * beat)) if same and set(shown) == {now} else {}   # one that had many clips has none to go on from
    by_hand = [(at, at + s["frames"]) for at, s in zip(_places(old), old) if s["clip_id"] == ARTWORK and art and not new["cover"]["mixed"]]
    if not later:
        _put_on_top(new)
    _run_one(new, footage, rng, footage.find(now if same else clip), known, moment, footage.find(now) if other else None)
    spans = [[new["frames"] if f >= new["frames"] - 2 else max(0, round((round(2 * f / beat) / 2 + later) * beat)) for f in span] for span in by_hand]
    spans = [(a, z) for a, z in spans if a < z]
    if spans:
        new["segments"] = _split(new["segments"], {f for span in spans for f in span}, beat)
        for at, s in zip(_places(new["segments"]), new["segments"]):
            if any(a <= at < z for a, z in spans):
                _show([s], _artwork(new["cover_path"])["clip"]["clip"], 0)
    if set(shown) == {now}:                              # the same places have the same way in
        ways = {at + round(later * beat): s["into"] for at, s in zip(_places(old), old) if at}
        for at, s in zip(_places(new["segments"]), new["segments"]):
            s["into"] = dict(next((way for f, way in ways.items() if at and abs(f - at) <= 2), s["into"]))
        _fit_transitions(new["segments"])


def _moments(segments, shift):
    """{frame: the frame of the clip that is seen there} for every place where a single clip starts over, when all of it comes
    `shift` frames later. The first one is what the video begins with."""
    out, before, at = {}, None, shift
    for s in segments:
        a, at = at, at + s["frames"]
        if s["clip_id"] == ARTWORK:
            continue
        here = round(s["src_start"] * FPS)
        if at > 0 and not out:                           # the first one that is still in the video
            out[0] = max(0, here - a)
        elif at > 0 and (before is None or abs(here - a - before) > 1):
            out[a] = here
        before = here - a
    return out


def _run_one(plan, footage, rng, clip=None, known=(), moment=None, never=None, hits=None):
    """Fills a video with one clip that runs through. A clip that is too short starts over at the drop, or on a bar line. known,
    moment: what is seen where, _moments() and _one_again(). The drop gets a hit, and the artwork comes in between when that was
    asked for."""
    beat, frames, seen = 60 / plan["bpm"] * FPS, plan["frames"], {}
    c = clip or min((c for c in footage.clips if c is not never or len(footage.clips) == 1), key=lambda c: _fits_whole(c, footage, frames, rng))
    size, total, drop = len(c["used"]), _beats(plan), plan["drop_frame"] or None
    lines = {round(b * beat): b for b in range(4, math.ceil(total), 4)}
    runs, at = [], 0                                     # [from, to, the frame of the clip it starts with]
    while at < frames:
        ends = [f for f in lines if at < f <= at + size]
        end = frames if frames - at <= size or not ends else drop if drop in ends else max(ends)
        n = min(end - at, size)
        first = next((known[f] for f in known if abs(f - at) <= 2), None)
        if moment and at <= moment[0] < end:
            first = round(moment[1] * FPS) - (moment[0] - at)
        first = footage.spot(c, n, seen) if first is None else min(max(0, first), size - n)
        footage.put(c, first, n, seen)
        runs.append((at, end, first))
        at = end
    footage.turns["first"].append(c["clip"]["id"])
    hit, mid = hits or _hits(ONE, plan["transitions"], rng)
    hit = hit if hit not in ("cut", "whip", "fade") else "zoom" if "zoom" in plan["transitions"] else "cut"      # nothing to slide to
    art = _one_mixed(plan, lines) if plan["cover"]["mixed"] else {}
    cuts = sorted({0, *(a for a, *_ in runs), *([drop] if drop else []), *art, *art.values()})
    plan["segments"], facts = [], _clip_facts(c["clip"])
    for a, z in zip(cuts, [*cuts[1:], frames]):
        run = max((r for r in runs if r[0] <= a), key=lambda r: r[0])
        beats_long = round(2 * ((total if z == frames else z / beat) - a / beat)) / 2
        kind = hit if a == drop else mid if a in art or a == run[0] and a else "cut"
        into = _into(kind if a and kind != "fade" else "cut", a - cuts[max(0, cuts.index(a) - 1)], z - a)
        plan["segments"].append({**(_clip_facts(_artwork(plan["cover_path"])["clip"]["clip"]) if a in art else facts),
                                 "src_start": 0 if a in art or run[1] - run[0] > size else round((run[2] + a - run[0]) / FPS, 4), "frames": z - a,
                                 "beats": float(beats_long), "zoom": 1.0, "into": into})


def _fits_whole(c, footage, frames, rng):
    """What it costs to make a whole video of this clip, the least is best. What was in another video already counts as much as
    a clip that has to start over right in the middle, and more than one that is only a bit too short."""
    n = min(frames, len(c["used"]))
    turns = footage.turns["first"][-(len(footage.clips) + 1) // 2:]
    cost = min(footage.worn(c, n, {}, {}), 1) + .8 * (frames / len(c["used"]) - 1 if n < frames else 0)
    return round(cost, 1), turns.count(c["clip"]["id"]), rng.random()


def _one_mixed(plan, lines):
    """{from: to} of the artwork between the pictures of a single clip: two beats, every four bars, never on the drop."""
    beat, until, drop = 60 / plan["bpm"] * FPS, _art_on(plan), _drop_beat(plan) or 0
    fits = [b for f, b in lines.items() if b != drop and round((b + 2) * beat) <= until and not drop - 4 <= b < drop]
    spots = [b for b in fits if (b - drop) % 16 == 8] or fits[-1:]
    return {round(b * beat): round((b + 2) * beat) for b in spots}


def _cut_off(segments, frames, total):
    """The pictures up to this frame, which is beat `total`. A last one that is hardly there looks like a mistake: then the
    one before it stays."""
    out = [{**s, "frames": min(s["frames"], frames - at)} for s, at in zip(segments, _places(segments)) if at < frames]
    out[-1]["beats"] = round(total - sum(s["beats"] for s in out[:-1]), 3)
    while len(out) > 1 and (out[-1]["beats"] <= .5 or out[-1]["frames"] < BLINK):
        short, last = out.pop(), out.pop()
        out.append(_lasting({**last, **{k: last[k] + short[k] for k in ("frames", "beats")}}))
    _fit_transitions(out)
    return out


def _recut(new, analysis, clips, stretches, rng, moved=False, clip=None):
    """New cuts in these stretches. Everything else stays the same to the frame. moved: it is another part of the song now.
    clip: the one to use, when the video becomes a single clip."""
    if not stretches:
        return
    if new["flow"] == ONE:
        return _one_again(new, clips, rng, clip)
    beat, room = 60 / new["bpm"], _covered_from(new)
    shots, rest = _new_shots(new, analysis, stretches, rng), []
    old = list(zip(_places(new["segments"]), new["segments"]))
    if not moved:
        total = _beats(new)
        spans = [[new["frames"] if b >= total else round(b * beat * FPS) for b in (a, z)] for a, z, *_ in stretches]
        new["segments"] = _split(new["segments"], {f for span in spans for f in span}, beat)
        now, old = _as_shots(new), []
        for s in now:
            if any(a <= s["at"] < z for a, z in spans):
                old.append((s["at"], s["segment"]))
            else:
                rest.append(s)
    footage = _Footage(clips, round(8 * beat * FPS) + 1, rng)
    _hand_over(old, shots, footage)
    _put_together(new, shots + rest, footage, rng, lambda cuts: (_place_art(new, cuts), _make_room(new, room)))


def _put_together(new, shots, footage, rng, on_top=lambda cuts: None):
    """The video out of the shots it still has and new ones, which get their pictures here. on_top: what the cuts mean for the
    things that lie over them."""
    shots, seen = _go_on(sorted(shots, key=lambda s: s["at"]), _starts(new["sections"])), {}
    _no_blink(shots)
    for s in shots:
        if "segment" in s:
            s["picture"] = _picture_of(s["segment"], footage, seen)
    for a, b in zip(shots, shots[1:]):                   # it is the picture before it that stops there, also a new one
        if b["who"] == "still" and "segment" in b and "segment" not in a:
            del b["segment"], b["picture"]
    on_top([s["at"] for s in shots])
    if new["cover"]["mixed"]:
        _mix_in(shots, new["cover_path"], _art_on(new), rng)
    _find_pictures(shots, footage, seen)
    _change_pictures(shots, new["transitions"], *_habits(new, rng), rng)
    new["segments"] = _segments(shots, rng)
    _fit_transitions(new["segments"])


def _fit_transitions(segments):
    """A long fade next to a picture that is shorter now has less room."""
    for a, b in zip(segments, segments[1:]):
        fits = _into(b["into"]["type"], a["frames"], b["frames"])
        if fits["frames"] < b["into"]["frames"]:
            b["into"] = fits


def _go_on(shots, starts):
    """Somebody made a slow part a beat longer: then the picture that was there goes on for that beat, instead of another
    one for the blink of an eye."""
    out = []
    for s in shots:
        before = out[-1] if out else {}
        kept, short = before.get("segment"), "segment" not in s and s["beats"] < LEAST[s["level"]]
        if kept and short and not s["drop"] and s["beat"] not in starts and before["level"] == s["level"] and kept["clip_seconds"] \
                and kept["src_start"] + (kept["frames"] + s["frames"]) / FPS <= kept["clip_seconds"] - TAIL:
            _longer(before, s)
        else:
            out.append(s)
    return out


def _same_picture(a, b):
    """Is b still the picture a? A stutter and a freeze are several pieces on the screen, but one picture to the eye."""
    return bool(b.get("still")) or (a["clip_id"], a["src_start"]) == (b["clip_id"], b["src_start"])


def _split(segments, edges, beat):
    """Cuts every segment that runs over one of the edges in two, without anything changing for the eye."""
    out = []
    for s, at in zip(segments, _places(segments)):
        inside = sorted(e for e in edges if at < e < at + s["frames"])
        first = round(2 * at / beat / FPS) / 2
        places = [first, *(round(2 * e / beat / FPS) / 2 for e in inside), first + s["beats"]]
        for a, z, b, c in zip([at, *inside], [*inside, at + s["frames"]], places, places[1:]):
            src, whole = s["src_start"] + (a - at) / FPS * (s["clip_id"] != ARTWORK and not s.get("still")), s.get("clip_seconds")
            if whole and src >= whole:                   # it was going round
                src %= whole
            out.append({**s, "src_start": round(src, 4), "frames": z - a, "beats": round(c - b, 3),
                        "into": s["into"] if a == at else _into("cut", 0, 0)})
    return out


def _as_shots(plan):
    """The segments of a plan as shots, to change one thing about them."""
    beat, out = 60 / plan["bpm"] * FPS, []
    starts, zero, levels = _starts(plan["sections"]), _drop_beat(plan) or 0, _per_beat(plan["sections"])
    for s, at in zip(plan["segments"], _places(plan["segments"])):
        b = round(2 * at / beat) / 2
        who = "still" if s.get("still") else "again" if out and _same_picture(out[-1]["segment"], s) else "new"
        out.append({"beats": s["beats"], "who": who, "level": levels[min(int(b), len(levels) - 1)], "beat": b, "at": at,
                    "line": _line(b, zero, b in starts), "frames": s["frames"], "drop": at == plan["drop_frame"],
                    "into": s["into"], "segment": s})
    return out


def _picture_of(segment, footage, seen):
    """The picture of a segment that is there already, noted down as used."""
    c, start = footage.find(segment["clip_id"]), max(0, round(segment["src_start"] * FPS))
    if c and not segment.get("still"):
        footage.put(c, start, segment["frames"], seen)
    return {"clip": c, "start": start, "again": 0, "exact": segment["src_start"]}


def _hand_over(pictures, shots, footage):
    """Offers the pictures that were there before, [(frame, segment)], to the new shots: each to the one that starts
    closest to it."""
    free = [s for s in shots if s["who"] not in ("again", "still", "same")]
    for k, (at, p) in enumerate(pictures):
        c = footage.find(p["clip_id"])
        if not c or not free or k and _same_picture(pictures[k - 1][1], p):
            continue
        s = min(free, key=lambda s: abs(s["at"] - at))
        free.remove(s)
        s["keep"] = {"clip": c, "start": max(0, round(p["src_start"] * FPS)), "frames": p["frames"], "exact": p["src_start"]}


def _habits(plan, rng):
    """(for the hits, for the middle): the transitions this video uses already, as far as they are allowed."""
    hit, mid = _hits(plan["flow"], plan["transitions"], rng)
    used = [s["into"]["type"] for s in plan["segments"] if "into" in s and s["into"]["type"] in plan["transitions"]]
    slides = [t for t in used if t in ("whip", "zoom")]
    hits = [t for t in used if t in ("flash", "glitch", "shake")] or slides
    return max(hits, key=hits.count, default=hit), max(slides, key=slides.count, default=mid)


def _other_transitions(new, before, rng):
    """All transitions chosen again. What was just ticked is seen at once, not only what was there already."""
    hit, mid = _habits(new, rng)
    added = [t for t in new["transitions"] if t not in before]
    hit = rng.choice([t for t in added if t in ("flash", "glitch", "shake")] or [hit])
    mid = rng.choice([t for t in added if t in ("whip", "zoom")] or [mid])
    shots = [{k: v for k, v in s.items() if k != "into"} for s in _as_shots(new)]
    _change_pictures(shots, new["transitions"], hit, mid, rng)
    for before, shot, segment in zip([None, *new["segments"]], shots, new["segments"]):
        segment["into"] = shot["into"]
        _no_ghost(before, segment)


def _other_pictures(new, clips, rng):
    """The same cuts with other clips. Clips that took turns still do, one clip in jump cuts becomes another one, and the
    artwork stays where it is."""
    clips = _Clips(clips, clips.shown, [*clips.tried, [shown_in(new)]])   # what is there now is an earlier version from here on
    if new["flow"] == ONE:
        return _one_again(new, clips, rng, other=True)
    footage, seen = _Footage(clips, round(8 * 60 / new["bpm"] * FPS) + 1, rng), {}
    shots, before, zero = _as_shots(new), None, _drop_beat(new) or 0
    for s in shots:
        s["avoid"] = footage.find(s["segment"]["clip_id"])
    for k, s in enumerate(shots):
        now = s["segment"]["clip_id"]
        if now == ARTWORK:
            s["picture"] = _artwork(s["segment"]["path"])
        else:
            del s["segment"]
            if s["who"] == "new" and k:
                if now == before:
                    s["who"] = "same"
                elif new["flow"] == "answer":
                    s["who"] = f"{(s['beat'] - zero) // 16} {now}"
        before = now
    _find_pictures(shots, footage, seen)
    new["segments"] = _segments(shots, rng)


def _change_sections(new, analysis, clips, wish, rng):
    """All the parts at once, after some were stretched, split or joined. "auto": the way the track wants them."""
    before = _per_beat(new["sections"])
    if wish == "auto":
        new["sections"] = _wanted_sections(new, analysis)
    else:
        new["sections"] = _given(new, analysis, wish)
    _recut(new, analysis, clips, _anew(new, before), rng)


def _given(plan, analysis, wish):
    """The parts somebody made. One that is where it was, with the level it had, stays as it was."""
    if not isinstance(wish, (list, tuple)) or not wish or not all(isinstance(w, dict) for w in wish):
        raise PlanError(NOTHING)
    whole, wanted = _begun(plan["frames"], 60 / plan["bpm"]), _per_beat(_wanted_sections(plan, analysis))
    was = {(at, s["beats"]): s for s, at in zip(plan["sections"], _starts(plan["sections"]))}
    out, at = [], 0
    for k, w in enumerate(wish):
        n, level = _number(w.get("beats"), 1, 1e4), w.get("level")
        if n != int(n) and k < len(wish) - 1:
            raise PlanError("A part has to be some whole beats long.")
        if at >= whole:                                  # the video is over before it
            break
        n = whole - at if k == len(wish) - 1 else min(int(n), whole - at)       # the last one runs to the end
        auto, same = _most(wanted[at:at + n]), was.get((at, n))
        # Nobody touched it. What the track wants there may be another speed by now, in a video from before 1.2 for one.
        if same and (not same["own"] if level is None else same["level"] == _only(level, range(5))):
            out.append(dict(same))
        elif level is None:
            out.append({"beats": n, "level": auto, "auto": auto, "own": False})
        else:
            out.append({"beats": n, "level": _only(level, range(5)), "auto": auto, "own": True})
        at += n
    return _named(out, _drop_beat(plan))


def _change_section(new, analysis, clips, change, rng):
    i, level = change["section"], change.get("level")
    if type(i) is not int or not 0 <= i < len(new["sections"]) or "level" not in change:
        raise PlanError(NOTHING)
    s, before = new["sections"][i], _per_beat(new["sections"])
    s["own"] = level is not None
    s["level"] = s["auto"] if level is None else _only(level, range(5))
    _recut(new, analysis, clips, _anew(new, before), rng)


def _change_segment(new, clips, change, rng):
    """Another clip, another moment of it, or another way in, for one picture."""
    segments, i = new["segments"], change["segment"]
    if type(i) is not int or not 0 <= i < len(segments):
        raise PlanError("That picture is not there any more. Press the one you want to change again.")
    if not set(change) & {"clip_id", "clip", "src_start", "into"}:
        raise PlanError(NOTHING)
    if "into" in change:
        _change_into(new, i, _only(change["into"], TRANSITIONS))
    if not set(change) & {"clip_id", "clip", "src_start"}:
        return
    if new["flow"] == ONE and change.get("clip_id") != ARTWORK and segments[i]["clip_id"] != ARTWORK:       # it is all one clip
        moment = None if "src_start" not in change else (_places(segments)[i], _number(change["src_start"], 0, 1e6))
        if "clip" in change:
            _only(change["clip"], ["other"])
        return _one_again(new, clips, rng, change.get("clip_id"), moment, "clip" in change)
    a, z = _all_of_it(segments, i)
    now, n = segments[a], max(s["frames"] for s in segments[a:z + 1])
    if change.get("clip_id") == ARTWORK:
        if not new["cover_path"]:
            raise PlanError(NO_ART)
        return _show(segments[a:z + 1], _artwork(new["cover_path"])["clip"]["clip"], 0)
    footage, seen = _Footage(clips, n, rng), {}
    for s in segments:
        _picture_of(s, footage, seen)
    beside = [next(((s["clip_id"], round(s["src_start"] * FPS), round(s["src_start"] * FPS) + s["frames"]) for s in one), None)
              for one in (segments[max(0, a - 1):a], segments[z + 1:z + 2])]
    spoiled = footage.spoiled(*beside, not a, _places(segments)[a] == new["drop_frame"])
    if "clip_id" in change:
        c = footage.find(change["clip_id"])
        if not c:
            raise PlanError("That clip is not with your clips any more. Choose another one.")
    elif "clip" in change:
        _only(change["clip"], ["other"])
        c = _other_clip(footage, now["clip_id"], [x[0] for x in beside if x], lambda c: footage.worn(c, n, seen, spoiled),
                        _here_before(segments, a, z, clips.tried))
    elif now["clip_id"] == ARTWORK:                      # it has no other moments
        raise PlanError(NOTHING)
    else:
        c = footage.find(now["clip_id"])
    if "src_start" in change:
        seconds = float(c["clip"]["duration"]) if c else now["clip_seconds"] or 0
        start = round(min(_number(change["src_start"], 0, 1e6), max(0., seconds - TAIL - n / FPS)), 4)
    elif c["clip"]["id"] == now["clip_id"] and "clip_id" in change:
        return
    else:
        spots = [round(f / FPS, 4) for f in (footage.spot(c, n, seen, spoiled, beside), 0, max(0, len(c["used"]) - n))]
        start = next((s for s in spots if (c["clip"]["id"], s) != (now["clip_id"], now["src_start"])), None)
        if start is None:
            raise PlanError("This is the only clip there is, and it is too short for another moment. Add more clips first.")
    _show(segments[a:z + 1], c and c["clip"], start)


def _all_of_it(segments, i):
    """The first and the last segment that show the same picture as this one: a stutter changes as a whole."""
    a = z = i
    while a and _same_picture(segments[a - 1], segments[a]):
        a -= 1
    while z + 1 < len(segments) and _same_picture(segments[z], segments[z + 1]):
        z += 1
    return a, z


def _show(segments, clip, start):
    """Puts another picture in these segments, which are one to the eye. Without a clip: another moment of the same one."""
    for before, s in zip([None, *segments], segments):
        s.update(_clip_facts(clip) if clip else {}, src_start=start)
        if before and s.get("still"):
            s["src_start"] = _held(before)


def _held(segment):
    """The moment a segment has come to when the picture stops."""
    if segment["clip_id"] == ARTWORK:
        return 0
    end, seconds = segment["src_start"] + segment["frames"] / FPS, segment.get("clip_seconds")
    return round(min(end, max(0, seconds - TAIL - 1 / FPS)) if seconds else end, 4)


def _here_before(segments, a, z, tried):
    """The clips that earlier versions of this video had where segments a to z are now, the oldest first. A version with more
    pictures or less had other places."""
    before, after = (len(shown_in({"segments": rest})["shots"]) for rest in (segments[:a], segments[z + 1:]))
    return [look["shots"][before][0] for looks in tried for look in looks if len(look["shots"]) == before + 1 + after]


def _other_clip(footage, now, near, worn, here):
    """Pressed again and again it shows all clips: first those that were not here yet, and of those the ones with something new,
    and then the one that was here the longest time ago. Never one that is next to it, while there is another."""
    last, ids = {clip: k for k, clip in enumerate([*here, now])}, [c["clip"]["id"] for c in footage.clips]
    k = ids.index(now) if now in ids else -1             # from this one on, so that not every picture gets the same clip
    turn = [footage.clips[(k + step) % len(ids)] for step in range(1, len(ids) + (now not in ids))] or footage.clips
    return min(turn, key=lambda c: (c["clip"]["id"] in near, last.get(c["clip"]["id"], -1), worn(c)))


def _change_into(new, i, kind):
    segments = new["segments"]
    if not i and kind != "cut":
        raise PlanError("The first picture has nothing before it. Pick another picture for that.")
    if kind == "flash":
        shots = _as_shots(new)
        flashes = [s["beat"] for k, s in enumerate(shots) if k != i and s["into"]["type"] == "flash"]
        if not _flash_fits(shots[i]["beat"], flashes):
            raise PlanError("There is a flash close to this one already. Many flashes in a row can make people ill. "
                            "Change the other one first.")
    segments[i]["into"] = _into(kind, segments[i - 1]["frames"] if i else 0, segments[i]["frames"])


def _change_text(new, name, wish):
    """The words of a text, how they look, and where and when they are there."""
    texts, thing = new["texts"], next((t for t in new["texts"] if t["id"] == name), None)
    if name == "hook":
        thing, wish = new["hook"], {"text": ""} if wish is None else wish
    elif name == "new":
        if len(texts) >= layers.MOST_TEXTS:
            raise PlanError(f"A video can have {layers.MOST_TEXTS + 1} texts. Take one off first, then add this one.")
        taken = {t["pos"] for t in _texts(new) if t["text"]}
        place = next((p for p in ("bottom", "center", "top") if p not in taken), "bottom")
        number = next(n for n in itertools.count(1) if f"t{n}" not in {t["id"] for t in texts})
        thing = {"id": f"t{number}", "text": "", **layers.TEXT, "pos": place}
    elif not thing:
        raise PlanError("That text is not there any more. Press the one you want to change again.")
    elif wish is None:
        texts.remove(thing)
        return
    try:
        after = layers.changed(thing, wish, styles=STYLES)
    except ValueError:
        raise PlanError(NOTHING) from None
    after["text"] = "\n".join(" ".join(line.split()) for line in after["text"].splitlines()).strip("\n")
    if "pos" in wish:                                    # a new place, unless they were put somewhere at the same time
        after.update({k: None for k in "xy" if k not in wish})
    elif "big_center" in (thing["style"], after["style"]) and thing["style"] != after["style"] and after["y"] is None \
            and after["pos"] not in layers.ENDING:
        after["pos"] = "center" if after["style"] == "big_center" else "top"       # the big words belong in the middle
    covered = _covered_from(new)
    if covered and "to" not in wish and after["y"] is None and (name == "new" or _on_art(new, after) != _on_art(new, thing)):
        if not _on_art(new, after) and after["to"] == covered:
            after["to"] = None
        _step_aside(new, after, covered)
    if name == "new":
        texts.append(after)
    thing.update(after)


def _change_ending(new, wish):
    """The words over and under the artwork: {"above": text, "below": text}, and nothing takes them off."""
    if not isinstance(wish, dict) or not set(wish) & {*layers.ENDING} or any(not isinstance(wish.get(k) or "", str) for k in layers.ENDING):
        raise PlanError(NOTHING)
    covered = _covered_from(new)
    for place in (k for k in layers.ENDING if k in wish):
        there, text = next((t for t in new["texts"] if t["pos"] == place), None), " ".join((wish[place] or "").split())
        if there and text:
            there["text"] = text
        elif there:
            new["texts"].remove(there)
        elif text:
            _change_text(new, "new", _ending_text(place, text, (wish.get("look") or {}).get(place)))
    _place_art(new, _places_for_art(new))
    _make_room(new, covered, True)


def _change_fade(new, wish):
    if not isinstance(wish, dict) or not wish or set(wish) - set(layers.FADE):
        raise PlanError(NOTHING)
    new["fade"].update({k: round(_number(v, 0, LONGEST_FADE), 2) for k, v in wish.items()})


def _from_outside(hook):
    """The words the way Review and other videos send them: they say "until" the end or the drop."""
    if not isinstance(hook, dict) or not hook or hook.get("until", "end") not in ("end", "drop"):
        raise PlanError(NOTHING)
    out = {k: v for k, v in hook.items() if k != "until"}
    return {**out, "to": "drop" if hook["until"] == "drop" else None} if "until" in hook else out


def _covered_from(plan):
    """The frame from which big artwork lies over the middle of the picture, or None."""
    return _art_on(plan) if plan["cover"]["layout"] in BIG else None


def _on_art(plan, text):
    """Would the words lie on the big artwork? Lower than the top always, and at the top when they have many lines, or when the
    song's name comes there."""
    return text["pos"] not in layers.ENDING and (text["pos"] != "top" or bool(_ending(plan)) or textart.meets(text, plan))


def _step_aside(plan, text, covered):
    """Words that nobody moved and that would lie on the artwork go when it comes."""
    if text["y"] is None and text["to"] is None and _on_art(plan, text) \
            and layers.when(text, plan)[0] + layers.SHORTEST < covered:
        text["to"] = covered


def _make_room(plan, was=None, other=False):
    """The artwork came, moved or went: the words that end with it follow. was: where it covered the picture before.
    other: it is bigger or smaller now."""
    covered = _covered_from(plan)
    for text in _texts(plan):
        if was and text["to"] == was:
            text["to"] = covered or None
        elif covered and (other or not was):
            _step_aside(plan, text, covered)


def words_of(model, plan):
    """The words of one video for another. Those that go when the big artwork comes there, go when it comes here."""
    new = {**plan, "hook": dict(model["hook"]), "texts": [dict(t) for t in model.get("texts") or []]}
    if "to" in new["hook"] and "from" in model["cover"] and "from" in plan["cover"]:         # one from before 1.2 has another way
        _make_room(new, _covered_from(model), True)
    for text in _texts(new):
        text.update(layers.in_time(text, model["frames"], plan["frames"], _covered_from(plan)))
    out = {"hook": new["hook"], "texts": new["texts"]}
    if _ending(new) and plan["cover"]["layout"] == "none" and plan["cover"].get("from", 0) is None:
        new["cover"] = out["cover"] = dict(plan["cover"])        # they come where the artwork would, and it never had a place here
        _place_art(new, _places_for_art(new))
    return out


def ending_of(model, plan):
    """The words over and under the artwork of one video for another, which keeps the texts of its own."""
    new = {**plan, "hook": dict(plan["hook"]), "texts": [dict(t) for t in plan.get("texts") or [] if t["pos"] not in layers.ENDING],
           "cover": dict(plan["cover"])}
    covered = _covered_from(new)
    for text in _ending(model):
        name = next(f"t{n}" for n in itertools.count(1) if f"t{n}" not in {t["id"] for t in new["texts"]})
        new["texts"] += [{**text, "id": name}] * (len(new["texts"]) < layers.MOST_TEXTS)
    if new["cover"]["from"] is None and new["cover"]["layout"] == "none":        # it never had a place here
        _place_art(new, _places_for_art(new))
    _make_room(new, covered, True)
    return {k: new[k] for k in ("hook", "texts", "cover")}


def _change_art(new, clips, wish, rng):
    """Where and when the artwork lies over the video, and whether it is one of the pictures too."""
    was, covered, before = new["cover"], _covered_from(new), _art_on(new)
    try:
        now = layers.changed(was, wish, layouts=("none", *ALL_COVERS))
    except ValueError:
        raise PlanError(NOTHING) from None
    if (now["mixed"] or now["layout"] != "none") and not new["cover_path"]:
        raise PlanError(NO_ART)
    new["cover"] = {**now, "own": was["own"] or bool({"from", "to"} & set(wish))}
    if was["layout"] == "none" and not _ending(new):     # what is there already keeps its moment, also after the drop was moved
        _place_art(new, _places_for_art(new))
    _make_room(new, covered, was["layout"] != now["layout"])
    lonely = sum(s["clip_id"] == ARTWORK for s in new["segments"]) < 2 and _art_on(new) > before     # it lay over most of the video
    if wish.get("mixed") is False or now["mixed"] and (lonely or not was["mixed"]):
        _mix_again(new, clips, rng)


def _mix_again(new, clips, rng):
    """Puts the artwork between the clips, or clips where the artwork was. The cuts stay."""
    if new["flow"] == ONE:
        return _one_again(new, clips, rng, art=False)
    segments, shots = new["segments"], _as_shots(new)
    if new["cover"]["mixed"]:
        _mix_in(shots, new["cover_path"], _art_on(new), rng)
        for s in shots:
            if "picture" in s:
                _show([s["segment"]], s["picture"]["clip"]["clip"], 0)
    else:
        footage, seen = _Footage(clips, round(8 * 60 / new["bpm"] * FPS) + 1, rng), {}
        art = [k for k, s in enumerate(segments) if s["clip_id"] == ARTWORK and (not k or not _same_picture(segments[k - 1], s))]
        for s in shots:
            if s["segment"]["clip_id"] != ARTWORK:
                s["picture"] = _picture_of(s["segment"], footage, seen)
        _find_pictures(shots, footage, seen)
        for a, z in [_all_of_it(segments, k) for k in art]:
            _show(segments[a:z + 1], shots[a]["picture"]["clip"]["clip"], round(shots[a]["picture"]["start"] / FPS, 4))
    for before, s in zip([None, *segments], segments):
        _no_ghost(before, s)


# ---------------------------------------------------------------- for the screen

def describe(plan, analysis, clips=()):
    """Everything the editor shows about a plan. `clips` is only needed for the length of the clips in plans from before 1.1."""
    p = _complete(plan, analysis, clips)
    window, edges, last = _where(p, analysis), _edges(p), _last_start(analysis, p["frames"])
    flows = {f: label for f, label in FLOWS.items() if f == p["flow"] or _suits(f, window)}

    def when(thing):
        at, end = layers.when(thing, p)
        return {"at": at, "frames": end - at}
    return {
        "slide": _slides(p, analysis), "one": p["flow"] == ONE, "fade": p["fade"],
        "start": p["start"], "start_bar": min(window["start_bar"], last), "last_start_bar": last,
        "seconds": p["seconds"], "most_seconds": min(LONGEST, math.floor(_room(analysis) / FPS * 10) / 10),
        "frames": p["frames"], "fps": p["fps"], "bpm": p["bpm"], "beat": 60 / p["bpm"], "beats": round(_beats(p), 3),
        "drop_frame": p["drop_frame"],
        "flow": p["flow"], "flows": flows if p["flow"] in FLOWS else {p["flow"]: OTHER_FLOWS[p["flow"]], **flows},
        "pace": p["pace"], "transitions": p["transitions"],
        "sections": [{"at": a, "frames": z - a, **s} for a, z, s in zip(edges, edges[1:], p["sections"])],
        "segments": [{"at": at, **{k: s[k] for k in ("frames", "beats", "clip_id", "src_start", "clip_seconds")},
                      "into": s["into"]["type"]} for at, s in zip(_places(p["segments"]), p["segments"])],
        "texts": [{**text, **when(text)} for text in layers.texts(p)], "has_art": bool(p["cover_path"]),
        "art": {**{k: p["cover"][k] for k in layers.ART}, **when(p["cover"])} if p["cover_path"] else None,
        "grade": p["grade"], "amount": p["amount"],
    }
