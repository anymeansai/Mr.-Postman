"""Turns a song's beat grid and a pile of clips into one exact cut list per video, and changes one afterwards.

Every time here is counted in beats from a bar line and turned into a frame only once, so rounding
never adds up: each cut is within half a frame of its beat, however long the video is.

How a video gets its shape:
  the track says how fast the pictures change in every two bars (its level, 0 to 4),
  the flow says how they change: in which rhythm, with whose clips, what happens before the drop and at the end.
"""
import copy
import itertools
import math
import random

import numpy as np

from . import beats, words

FPS = 30
WIDTH, HEIGHT = 1080, 1920
LENGTHS = (8, 12, 16)                # bars
MAX_SECONDS = 58
TAIL = 0.05                          # seconds left alone at the end of a clip, where files are often a frame short

# How often each look turns up. Neighbours never share one, so nothing here can dominate.
STYLES = {"outline": 1, "white_box": 1, "black_box": 1, "big_center": 1}
GRADES = {"none": 2, "punch": 1.5, "warm": 1, "cold": 1, "mono": .6}
COVERS = {"corner": 1.5, "endcard": 1.5, "center": 1, "poster": 1}      # "none" only without cover art
PLACES = ("top", "center", "bottom")
UNTIL = ("end", "drop")              # how long the words stay. Without a drop to go at, "drop" means the end too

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
OLD = "old"                          # what a video from before the flows is called
OLD_LABEL = "As it was"


class PlanError(Exception):
    """The message is plain words for the screen."""


# ---------------------------------------------------------------- where in the song

def _mean(values):
    return sum(values) / len(values)                     # these lists are tiny, and numpy is slow with those


def _bar(analysis):
    return 4 * analysis["beat"]


def _length(analysis, start, bars):
    """Video length in frames. Never past the end of the song, even by part of a frame."""
    left = math.floor((analysis["duration"] - start) * FPS + 1e-6)
    return min(round(bars * _bar(analysis) * FPS), left)


def _bar_index(analysis, t):
    return round((t - analysis["first_downbeat"]) / _bar(analysis))


def _last_start(analysis, bars):
    """The last bar a video of this length can start on. Below 0: the song is too short for it."""
    room = analysis["duration"] + 1 / FPS - analysis["first_downbeat"]   # a loop exported to the exact length still fits
    return math.floor(room / _bar(analysis) - bars + 1e-9)


def _lengths(analysis, wanted=LENGTHS):
    return [n for n in wanted if n * _bar(analysis) < MAX_SECONDS - .5 and _last_start(analysis, n) >= 0]


def _energy(analysis, first, bars):
    """Energy of `bars` bars from bar `first`; a missing value counts as loud."""
    e = analysis.get("energy") or []
    return [float(e[i]) if 0 <= i < len(e) else 1.0 for i in range(first, first + bars)]


def _window(analysis, b, bars, track):
    """The `bars` bars from bar b of the song, and what the track does in them."""
    levels = [track[min(max(i, 0), len(track) - 1)] for i in range(b, b + bars, 2)]
    drops = [_bar_index(analysis, d) - b for d in analysis.get("drops") or []]
    inside = [d for d in drops if 0 <= d < bars]
    drop = max(inside, key=lambda d: _score(bars, d, levels, drops), default=None)
    kind = "drop" if inside else "loud" if _mean(levels) >= 2 else "build" if bars in drops else "quiet"
    return {"start": analysis["first_downbeat"] + b * _bar(analysis), "start_bar": b, "bars": bars, "kind": kind,
            "drop_bar": drop, "levels": levels, "score": round(_score(bars, drop, levels, drops), 4)}


def _score(bars, drop, levels, drops):
    """How good a part of the song is for a video, whatever its shape. `drops`: where they are, counted from its start."""
    if drop is not None:
        after = bars - drop
        full = _mean([n >= 3 for n in levels[drop // 2:]])
        # Nobody waits 12 bars for a drop, that is 16 seconds. And without a build it is no drop, only loud.
        wait = .6 if drop % 2 or drop > 8 or not drop else .1 if drop in (2, 6) or drop > after else 0
        return (1.0 if after >= 4 else .15 * after) * (.8 + .2 * full) - wait
    # Parts that change speed on the way are worth more than parts that never do. The intro is the least of a song.
    value = .6 + .05 * _mean(levels) + .04 * min(3, sum(a != b for a, b in zip(levels, levels[1:])))
    off = min(-d % 8 for d in drops) if drops else 0     # dance music moves in 8s, counted from the drop
    value -= 0 if off == 0 else .08 if off == 4 else .4
    return value - .1 * (levels[-1] < levels[0]) - .15 * (bool(drops) and min(drops) > 0)


def windows(analysis, bars):
    """Every stretch of `bars` bars that fits in the song, best first."""
    track, count = _track_levels(analysis), _last_start(analysis, bars) + 1 if bars > 0 else 0
    return sorted((_window(analysis, b, bars, track) for b in range(count)), key=lambda w: (-w["score"], w["start"]))


# ---------------------------------------------------------------- how fast the track wants it

def _track_levels(analysis):
    """For each bar of the song: the level that suits the two bars from there on, compared with the rest of this song."""
    v = beats.busy(analysis) or np.repeat(_energy(analysis, 0, max(1, analysis["bars"])), 2)
    two = np.array([np.mean(v[i:i + 4]) for i in range(0, len(v), 2)])
    low, high = np.percentile(two, (5, 95))
    # A song that is full on from start to end has no calm parts, however small differences look big then.
    x = 1 - (high - two) / max(high - low, .5 * high, 1e-9)
    level = np.select([x < .12, x < .3, x < .6], [0, 1, 2], 3)
    loud = two[level == 3]
    if len(loud):                                        # and among the busy parts, the busiest ones
        a, z = np.percentile(loud, (10, 90))
        if z - a > .08 * high:
            level[(level == 3) & (two > a + .7 * (z - a))] = 4
    return [int(n) for n in level]


def _levels(window, pace, flow):
    """The level of each two bars of a video, as the track, the pace and the flow want it."""
    out, drop = list(window["levels"]), window["drop_bar"]
    if flow == "runup" and drop and drop > 1:
        n = drop // 2
        out[:n] = ([0] * n + [0, 1, 2, 4])[-n:]
    elif out[0] == 0:
        out[0] = 1                                       # the opening is where people decide whether to stay
    if drop is not None:
        out[drop // 2] = max(out[drop // 2], 3)
    return [min(max(n + PACES[pace], 0), 4) for n in out]


# ---------------------------------------------------------------- the shapes

_FAST = [.5] * 4
# How two bars are cut, in beats, per level. Level 0 is always one picture. Where there are two ways, the one that
# has its cuts where the track is busier wins.
RHYTHMS = {
    "even": {1: [[4, 4]], 2: [[2, 2, 2, 2]], 3: [[1] * 8], 4: [[1] * 4 + _FAST * 2, _FAST + [1] * 4 + _FAST]},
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
RAMP = {1: [[4, 4]], 2: [[2, 2, 2, 2]], 3: [[2, 2, 1, 1, 1, 1]], 4: [[1] * 4 + _FAST * 2]}
LANDINGS = {"burst": {2: [1, 1, 2, 2, 2], 3: [1] * 8, 4: _FAST + [1] * 6},
            "impact": {2: [4, 2, 2], 3: [3, 1, 1, 1, 1, 1], 4: [2] + _FAST + [1] * 4}}
ENDINGS = {"long": {1: [2, 6], 2: [2, 2, 4], 3: [1, 1, 1, 1, 1, 3], 4: [.5] * 6 + [1, 1, 3]},
           "burst": {1: [6, 2], 2: [4, 2, 1, 1], 3: [2, 1, 1, 1, 1, .5, .5, 1], 4: [1] * 4 + _FAST * 2}}

# rhythm: the one a phrase starts with ("" = any); before: what may happen just before the drop; drop: how it lands;
# end: how the video may stop ("loop" = on the clip it opened with, so it runs round); like: transitions that suit.
SHAPES = {
    "straight": {"rhythm": "waves", "drop": ["burst"], "like": ["flash", "shake"], "end": ["loop", "long"]},
    "answer": {"rhythm": "", "before": ["", "pickup"], "like": ["whip"], "end": ["", "long"]},
    "runup": {"rhythm": "even", "drop": ["impact"], "like": ["flash", "zoom"], "end": ["long", "loop"]},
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
    OLD: {"rhythm": "even", "drop": ["burst"], "like": ["flash", "zoom"], "end": [""]},
}


def _suits(flow, window):
    """0 to 1: does this part of the song have what the flow needs? `window` also has the track's "levels"."""
    drop, levels = window["drop_bar"], window["levels"]
    before = levels[:drop // 2] if drop else []
    if flow == "straight":
        return 1 if drop == 0 else .6 if drop is None and levels[0] >= 3 else 0
    if flow == "quick":
        return 1 if drop == 2 else .4 if drop in (1, 3) else 0
    if flow == "runup":                                  # best when the track itself is winding up
        return 0 if not before or drop < 4 or before[-1] > 2 else 1 if before[-1] > min(before) else .6
    if flow == "breakdown":
        return 1 if drop and drop >= 4 and _mean(before) <= 1.5 else 0
    if flow == "freeze":
        return 1 if drop else 0
    if flow == "drift":
        # A build that stops where the drop should come is only a letdown.
        return 0 if drop is not None or _mean(levels) > 1.5 or max(levels) > 2 else .2 if window["kind"] == "build" else 1
    after = levels[len(before):]
    loud = _mean([n >= 3 for n in after])
    return loud if loud >= .5 else .4 if _mean(after) > 1.5 else 0


def _trim(pattern, n):
    """The first n beats of a pattern."""
    out = []
    while sum(out) < n:
        out.append(min(pattern[len(out)], n - sum(out)))
    return out


def _pattern(ways, level, n, busy, turn):
    """One way to cut n beats. `busy`: how much is going on in each half bar of them."""
    if level == 0:
        return [n]
    ways = [_trim(p, n) for p in ways[max(level, min(ways))]]
    if len(busy) * 2 == n and max(busy) - min(busy) > .1:
        mean = _mean(busy)
        fit = lambda p: sum(busy[int(at // 2)] - mean for at in itertools.accumulate(p[:-1], initial=0))
        if max(map(fit, ways)) - min(map(fit, ways)) > .05:
            return max(ways, key=fit)
    return ways[turn % len(ways)]


def _cuts(flow, levels, own, drop, bars, busy, rng):
    """The shots of each two bars: [[{"beats", "who"}]].

    drop: the bar of the video it falls on, or None. busy: per half bar of the video, may be empty.
    who: "new" clip, "same" clip as the shot before but another moment, "again" the same moment, "still" the last
    picture standing, "open" the clip the video opened with, or a name: every shot with that name shares a clip.
    """
    shape = SHAPES[flow]
    rest = [r for r in RHYTHMS if r not in (shape["rhythm"], "stutter")]
    rng.shuffle(rest)
    main = shape["rhythm"] or rest.pop()
    phrases = [main, rest[0], main, rest[1]]             # its own rhythm comes back; in between something else happens
    early = RAMP if flow == "runup" else RHYTHMS[rest[2]]
    trick, landing, ending = (rng.choice(shape.get(k, [""])) for k in ("before", "drop", "end"))
    fast = "again" if flow == "stutter" else "each" if flow == "threes" else rng.choice(["same", "same", "again"])
    first = 0 if drop is None else (drop + 1) // 2       # the two bars the phrases are counted from
    out = []
    for i, level in enumerate(levels):
        n = min(8, 4 * (bars - 2 * i))
        near = list(busy[4 * i:4 * i + n // 2])
        shots = []
        if drop == 2 * i + 1:                            # the drop falls in the middle: that is always a cut
            shots = _before_drop(_pattern(early, max(level - 1, 0), 4, near[:2], i), 0, trick)
            here, n, near = RHYTHMS[main], 4, near[2:]
        elif drop is not None and 2 * i < drop:
            here = early
        else:
            here = RHYTHMS[phrases[(i - first) // 2 % 4]]
        rows = _pattern(here, level, n, near, i - first)
        if not own[i] and level:
            lands, ends = drop is not None and drop // 2 == i, i == len(levels) - 1
            if lands and landing and level > 1:
                rows = _trim(LANDINGS[landing][level], n)
            elif ends and ending in ENDINGS and n == 8:
                rows = ENDINGS[ending][level]
        part = _before_drop(rows, level, trick) if drop == 2 * i + 2 else [(b, "new") for b in rows]
        out.append([{"beats": b, "who": who} for b, who in shots + part])
    if not own[-1]:
        _end_well(out[-1])
    _give_clips(out, flow, first, fast)
    if ending == "loop" and len(out[-1]) > 1 and out[-1][-1]["who"] not in ("again", "same", "still"):
        out[-1][-1]["who"] = "open"
    return out


def _before_drop(pattern, level, trick):
    """The last shots before the drop, with something happening in the last beat or two."""
    n, last = sum(pattern), []
    if trick == "stop":                                  # the picture stands still for the last beat
        pattern, last = _trim(pattern, n - 1), [(1, "still")]
        if pattern[-1] < 1 < len(pattern):               # too short to be seen before it stops
            pattern[-2:] = [sum(pattern[-2:])]
    elif trick == "stutter":
        pattern, last = _trim(pattern, n - 2), [(.5, "again")] * 4
    elif trick == "pickup" and level and pattern[-1] >= 3:
        pattern = pattern[:-1] + [pattern[-1] - 1, 1] if level > 1 else [n - 1, 1]
    elif trick == "hold" and level and n == 8:           # hold your breath
        pattern = ENDINGS["long"][level]
    return [(b, "new") for b in pattern] + last


def _end_well(shots):
    """The last picture stays for a beat: another one for the blink of an eye looks like a mistake. After four quick ones
    in a row the end is a burst, that is meant."""
    row = len(list(itertools.takewhile(lambda s: s["beats"] <= .5, reversed(shots))))
    if 1 < row < 4 and shots[-1]["who"] == shots[-2]["who"] == "new":
        shots[-2:] = [{**shots[-1], "beats": shots[-2]["beats"] + shots[-1]["beats"]}]


def _give_clips(sections, flow, first, fast):
    """Who is in each shot. Half beats mostly stay in one clip: flicking between clips that fast is hard on the eyes,
    and jumps inside one clip look like they are meant."""
    phrase, turn = None, 0
    for i, shots in enumerate(sections):
        was, phrase = phrase, (i - first) // 2 if i >= first else -1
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
                s["who"] = f"j{i}"


def _shots(sections, levels, beat, total, drop_frame):
    """The shots of a whole video in a row, each with its place. A frame comes straight from its beat, never from the
    shot before it."""
    out = []
    for i, row in enumerate(sections):
        for at, s in zip(itertools.accumulate((s["beats"] for s in row), initial=8 * i), row):
            a, z = (min(round(b * beat * FPS), total) for b in (at, at + s["beats"]))
            out.append({**s, "section": i, "level": levels[i], "beat": at, "at": a, "frames": z - a, "drop": a == drop_frame})
    out[-1]["frames"] = total - out[-1]["at"]
    return out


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
        starts = before and s["section"] != before["section"]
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
            odds = (.4 if s["section"] % 2 else .9) if starts else .2 if s["beat"] % 4 == 0 or before["beats"] >= 2 else 0
            # The first hit is the drop. What hits before it takes something away from that.
            kind = (hit if s["beat"] >= drop else mid) if rng.random() < odds else "cut"
        if kind == "flash" and not _flash_fits(s["beat"], flashes, 16):     # one per phrase, or it is just blinking
            kind = mid if s["beats"] >= 1 and (starts or s["drop"]) else "cut"
        if kind == "flash":
            flashes.append(s["beat"])
        s["into"] = _into(kind, before["frames"] if k else 0, s["frames"])


# ---------------------------------------------------------------- which footage

class _Footage:
    """Remembers how often every frame of every clip was used in this batch, so nothing repeats too early."""

    def __init__(self, clips, longest, demand, rng):
        """longest: the longest shot, demand: all shots of the batch together, both in frames."""
        self.rng, self.longest, self.taken = rng, longest, 0
        self.clips = []
        for c in sorted(clips, key=lambda c: str(c["id"])):              # the order they came in must not matter
            n = int((float(c.get("duration") or 0) - TAIL) * FPS)
            if n > 0:
                self.clips.append({"clip": c, "used": np.zeros(n, np.int32), "taken": 0, "fits": {}, "opened": 0,
                                   "lead": rng.uniform(.05, .25)})
        if not self.clips:
            raise PlanError("There are no video clips to use. Add some clips, then try again.")
        self.goal = max(1, min(demand, sum(len(c["used"]) for c in self.clips)))

    def find(self, clip_id):
        return next((c for c in self.clips if c["clip"]["id"] == clip_id), None)

    @staticmethod
    def _runs(free, n):
        """[(start, end)] of the stretches of at least n free frames."""
        edges = np.flatnonzero(np.diff(np.r_[False, free, False]))
        return [(int(a), int(z)) for a, z in edges.reshape(-1, 2) if z - a >= n]

    def _fit(self, c, n):
        """(times the best n-frame moment was already used, where it can start). A clip that is too short loops."""
        if n not in c["fits"]:
            size, need = len(c["used"]), min(n, len(c["used"]))
            level = int(c["used"].min())
            while not (runs := self._runs(c["used"] <= level, need)):
                level += 1
            c["fits"][n] = level + math.ceil(n / size) - 1, runs
        return c["fits"][n]

    def _place(self, runs, n):
        """A random spot that leaves no gap too small for a later shot."""
        a, z = self.rng.choice(runs)
        room = z - a - n
        if room >= 2 * self.longest and self.rng.random() < .7:
            return self.rng.randint(a + self.longest, z - n - self.longest)
        return self.rng.choice([a, a + room])

    def take(self, n, near, seen, never=None, opens=False):
        """The clip and moment for a shot of n frames. `near`: the clips next to it, the one before it first. `seen`
        counts the clips in this video so far. `never`: the clip on the other side of the drop. Any other one wins, even
        over fresh footage: that cut is the one everybody waits for."""
        progress = self.taken / self.goal

        def cost(c):
            size, close = len(c["used"]), any(c is x for x in near)
            # Spread short clips over the whole batch, or the last videos would show nothing but the longest one.
            early = c["taken"] > size * (progress + c["lead"])
            tired = c["taken"] / size + .15 * seen.get(c["clip"]["id"], 0) + .1 * self.rng.random()
            if opens:
                tired += .3 * c["opened"]
            # Fresh footage always wins. Once there is none, better a third showing than the same clip twice in a row.
            uses = self._fit(c, n)[0]
            return c is never, uses and uses + 1.5 * close, close + 2 * early, tired
        c = min(self.clips, key=cost)
        if opens:
            c["opened"] += 1
        return self.put(c, self.spot(c, n), n, seen)

    def spot(self, c, n):
        """Where the least used n frames of this clip are."""
        return self._place(self._fit(c, n)[1], n) if n <= len(c["used"]) else 0

    def more_of(self, c, n, seen, after=None, until=None):
        """Another moment of this clip: the next one a little further on (`after`), or the one that ends at `until`.
        None when all of it was used while other clips still have something new. Once everything was seen, the shape of
        the video counts more than one showing extra."""
        least = min(self._fit(x, n)[0] for x in self.clips)
        if n > len(c["used"]) or self._fit(c, n)[0] > least + (least > 0):
            return None
        runs = self._fit(c, n)[1]
        if until is not None and any(a <= until - n and until <= z for a, z in runs):
            return self.put(c, until - n, n, seen)
        for a, z in runs if after is not None else ():
            start = max(a, after + max(n, 8))
            if start + n <= z:
                return self.put(c, start, n, seen)
        return self.put(c, self._place(runs, n), n, seen)

    def put(self, c, start, n, seen):
        """Uses these n frames."""
        size = len(c["used"])
        again = int(c["used"][start:start + n].max(initial=0)) + math.ceil(n / size) - 1
        c["used"][start:start + n] += math.ceil(n / size)
        c["taken"] += n
        c["fits"] = {}
        self.taken += n
        seen[c["clip"]["id"]] = seen.get(c["clip"]["id"], 0) + 1
        return {"clip": c, "start": start, "again": again}


def _find_pictures(shots, footage, seen):
    """Gives every shot its "picture". One that has it already stays as it is. "keep" is what was there before a change:
    it stays when it fits. "avoid" is a clip that is only used again when there is nothing else."""
    clip_of, end_of = {}, {}                             # per name: its clip, and where the last shot from it ended

    def find(k, s, last):
        n, who, keep = s["frames"], s["who"], s.get("keep")
        if who == "still":                               # the frame that was due next, held
            end = min(last["start"] + shots[k - 1]["frames"], len(last["clip"]["used"]) - 1)
            return {**last, "start": end, "exact": None}
        if who == "again":
            return _once_more(last, n)
        # The next one that is not simply more of this one.
        following = next((t for t in shots[k + 1:] if t["who"] not in ("again", "same", "still")), {})
        near = [p["clip"] for p in (last, following.get("picture") or following.get("keep")) if p]
        c = None if who == "new" else clip_of.get(who)
        never = None                                     # whatever was planned, the drop shows somebody else
        if s["drop"] and k:
            never = last["clip"]
        elif following.get("drop") and "picture" in following:
            never = following["picture"]["clip"]
        if never and len(footage.clips) > 1:
            c = None if c is never else c
            keep = None if keep and keep["clip"] is never else keep
        picture = None
        if keep and (c is None or c is keep["clip"]):
            picture = _keep(keep, n, footage, seen)
        elif c:                                          # "open" runs straight into the start: the video goes round
            picture = footage.more_of(c, n, seen, **{"until" if who == "open" else "after": end_of[who]})
            if not picture and s["beats"] <= .5 and c is last["clip"]:
                return _once_more(last, n)               # better a stutter than another clip for the blink of an eye
        return picture or footage.take(n, near + [s.get("avoid")], seen, never, opens=not k)

    for k, s in enumerate(shots):
        if "picture" not in s:
            s["picture"] = find(k, s, shots[k - 1]["picture"] if k else None)
        now, end = s["picture"], s["picture"]["start"] + s["frames"]
        if not k:
            clip_of["open"], end_of["open"] = now["clip"], now["start"]
        clip_of[s["who"]] = clip_of["same"] = now["clip"]
        end_of[s["who"]] = end_of["same"] = end


def _once_more(picture, n):
    """The same moment again. From a little earlier when it would run out of clip; one frame over is fine."""
    size = len(picture["clip"]["used"])
    fits = picture["start"] + n <= size + 1
    return picture if fits else {**picture, "start": max(0, size - n), "exact": None}


def _keep(picture, n, footage, seen):
    """The same moment for a shot of another length; when that does not fit, another moment of the same clip."""
    c, start = picture["clip"], picture["start"]
    size = len(c["used"])
    if n > size:
        return {**footage.put(c, 0, n, seen), "exact": picture["exact"] if start == 0 else None}
    if start + n > size or c["used"][start:start + n].any():
        return footage.more_of(c, n, seen)
    return {**footage.put(c, start, n, seen), "exact": picture["exact"]}


def _clip_facts(clip):
    return {"clip_id": clip["id"], "path": str(clip["path"]), "clip_seconds": round(float(clip["duration"]), 3)}


def _segment(s, rng):
    """One shot the way it is saved."""
    p, clip = s["picture"], s["picture"]["clip"]["clip"]
    # Always a little movement: long pictures creep, hits jump, and footage seen before comes closer to look different.
    push = [1.04, 1.08, 1.1] if s["beats"] >= 4 else [1.0, 1.04, 1.08] if s["level"] < 3 else [1.0, 1.08, 1.15]
    zoom = rng.choice(push) + (.06 if p["again"] else 0)
    out = {**_clip_facts(clip),
           "src_start": p.get("exact") or round(p["start"] / FPS, 4), "frames": s["frames"], "beats": float(s["beats"]),
           "zoom": round(min(zoom, 1.15), 3), "into": s["into"]}
    return {**out, "zoom": 1.0, "still": True} if s["who"] == "still" else out


def _segments(shots, rng):
    out = [s.get("segment") or _segment(s, rng) for s in shots]
    for a, b, s in zip(out, out[1:], shots[1:]):
        if b.get("still"):
            a["zoom"] = 1.0                              # or the picture would jump back when it stops
        if "segment" not in s:
            _no_ghost(a, b)
    return out


def _no_ghost(a, b):
    """A clip does not fade into itself: a face would have two heads for a moment. And a picture that comes back as it was
    is a stutter, which has nothing to whip or zoom to."""
    if a and a["clip_id"] == b["clip_id"] and (b["into"]["type"] == "fade" or a["src_start"] == b["src_start"]):
        b["into"] = _into("cut", 0, 0)


# ---------------------------------------------------------------- the batch

def _looks(count, has_cover, rng, before=()):
    """Hook style, cover layout and grade per video: neighbours differ in all three, no combination comes twice.
    `before`: the looks of the videos made earlier, oldest first."""
    covers = COVERS if has_cover else {"none": 1}
    pools, used, out = (STYLES, covers, GRADES), {}, list(before)
    for look in out:
        for x in enumerate(look):
            used[x] = used.get(x, 0) + 1
    for _ in range(count):
        last = out[-1] if out else (None, None, None)

        def cost(look):
            same = sum(a == b for a, b, pool in zip(look, last, pools) if len(pool) > 1)
            wear = sum(used.get(x, 0) / pool[x[1]] for x, pool in zip(enumerate(look), pools))
            return same, look in out, wear + rng.random()
        look = min(itertools.product(STYLES, covers, GRADES), key=cost)
        for x in enumerate(look):
            used[x] = used.get(x, 0) + 1
        out.append(look)
    return out[len(before):]


def _cover_from(layout, bars, beat, cuts, drop=None):
    """The frame the cover art shows up on. The small one stays all video; the big ones close it, but the drop comes
    first: they leave at least half of what follows it (from bar `drop` on) to the pictures."""
    if layout in ("none", "corner"):
        return 0
    last = {"endcard": 2, "center": bars // 4, "poster": bars // 4 + 1}[layout]
    last = min(last, (bars - (drop or 0)) / 2)
    want = round((bars - last) * 4 * beat * FPS)
    return min(cuts, key=lambda f: abs(f - want))        # always on a cut


def _crowd(spots, history, bar):
    """How much of each window was seen lately: the last video counts most. `bar`: seconds."""
    start, bars = (np.array([w[k] for w in spots]) for k in ("start", "bars"))
    end, out = start + bars * bar, np.zeros(len(spots))
    for age, h in enumerate(reversed(history)):
        weight = .5 if age == 0 else .3 if age < 3 else .18 if age < 8 else .08
        shared = np.minimum(end, h["end"]) - np.maximum(start, h["start"])
        out += weight * np.clip(shared / np.minimum(end - start, h["end"] - h["start"]), 0, 1)
        same = np.abs(start - h["start"]) < .1
        out += (weight / 2 + .05) * same + (weight / 2 + .2) * (same & (bars == h["bars"]))
    return out


def _pick(spots, history, bar, rng):
    """(flow, window) for the next video: a shape that was not used lately, where the song has what it needs."""
    has_drop = np.array([w["drop_bar"] is not None for w in spots])
    if not history and has_drop.any():                   # the first video of a song is about the drop
        spots, has_drop = [w for w in spots if w["drop_bar"] is not None], has_drop[has_drop]
    if history and len({w["bars"] for w in spots}) > 1:
        keep = [w["bars"] != history[-1]["bars"] for w in spots]
        spots, has_drop = [w for w, k in zip(spots, keep) if k], has_drop[keep]
    worth = np.array([w["score"] for w in spots]) - _crowd(spots, history, bar)
    worth += np.array([.06 * rng.random() for _ in spots])
    if len(history) > 1 and history[-1]["drop"] == history[-2]["drop"]:
        worth -= .2 * (has_drop == history[-1]["drop"])
    best = {}
    for flow in FLOWS:
        fit = np.array([_suits(flow, w) for w in spots], dtype=float)
        if fit.any():
            value = np.where(fit > 0, worth - .5 * (1 - fit), -9)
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
    drops, out = analysis.get("drops") or [], []
    for h in reversed(before or []):
        if h.get("start") is None or not h.get("bars"):
            continue
        end = h["start"] + h["bars"] * _bar(analysis)
        like = SHAPES.get(h.get("flow"), SHAPES[OLD])["like"]
        out.append({"start": h["start"], "end": end, "bars": h["bars"], "flow": h.get("flow"),
                    "used": h.get("main") or like[:1], "drop": any(h["start"] - .1 < d < end for d in drops),
                    "look": (h.get("style"), h.get("layout"), h.get("grade"))})
    return out


def plan_batch(song, analysis, clips, count, seed, options=None):
    """`count` VideoPlans. Same input and seed, same plans.

    song: "song_path" (or "path"), "cover_path" (or "cover").
    options: "hooks" (texts, one per video), "lengths" (bars), "only_drops" (False: any part of the song, not just the ones
    that build up to a drop; for songs with drops), "pace" ("calm", "auto", "hard"), "transitions" (the allowed
    ones), "before" (facts of the last videos of this song, newest first: "start", "bars", "flow", "style", "layout", "grade").
    """
    options = options or {}
    rng = random.Random(f"batch {seed}")
    beat, bar = analysis["beat"], _bar(analysis)
    path = song.get("song_path") or song["path"]
    cover = song.get("cover_path") or song.get("cover") or None
    pace = options.get("pace") or options.get("energy_style")
    pace = pace if pace in PACES else "auto"
    allowed = _allowed(options.get("transitions"))

    spots = [w for bars in _lengths(analysis, options.get("lengths") or LENGTHS) for w in windows(analysis, bars)]
    # Always a build and then the drop, however many videos there are. Anything else is only made by hand.
    if options.get("only_drops", True):
        good = [w for w in spots if w["drop_bar"]]
        spots = [w for w in good if w["score"] > .6] or good or spots
    if not spots:
        raise PlanError(f"This song is too short to make a video from. It has to be at least "
                        f"{math.ceil(8 * 4 * beat)} seconds long.")
    if not any(analysis.get("energy") or [1]):
        raise PlanError("This song file is silent. Export it again and add the new file.")
    texts = words.lines(count, options.get("hooks"))
    history = _history(options.get("before"), analysis)
    looks = _looks(count, bool(cover), rng, [h["look"] for h in history])
    drafts = []
    for i, text in enumerate(texts):
        waits = [w for w in spots if w["drop_bar"]] if words.needs_drop(text) else []      # there has to be one to wait for
        flow, w = _pick(waits or spots, history, bar, rng)
        # Dice of their own: what is ticked must not change which parts of the song get picked.
        hits = _hits(flow, allowed, random.Random(f"hits {seed}/{i}"), history[-1]["used"] if history else None)
        history.append({"start": w["start"], "end": w["start"] + w["bars"] * bar, "bars": w["bars"], "flow": flow, "used": hits,
                        "drop": w["drop_bar"] is not None})
        levels = _levels(w, pace, flow)
        drafts.append(_draft(analysis, w, flow, levels, hits, random.Random(f"cuts {seed}/{i}"), allowed))

    footage = _Footage(clips, round(8 * beat * FPS) + 1, sum(s["frames"] for d in drafts for s in d["shots"]), rng)
    # First shots are what people see first, so every video gets its own before anything else is handed out.
    seen = [{} for _ in drafts]
    last = []
    for d, own in zip(drafts, seen):
        d["shots"][0]["picture"] = footage.take(d["shots"][0]["frames"], last, own, opens=True)
        last = [d["shots"][0]["picture"]["clip"]]
    plans = []
    for d, own, text, (style, layout, grade) in zip(drafts, seen, texts, looks):
        _find_pictures(d["shots"], footage, own)
        w = d["window"]
        plans.append({
            "song_path": str(path), "cover_path": str(cover) if cover else None,
            "fps": FPS, "width": WIDTH, "height": HEIGHT,
            "start": round(w["start"], 6), "start_bar": w["start_bar"], "frames": d["frames"],
            "bpm": analysis["bpm"], "bars": w["bars"], "kind": w["kind"], "drop_frame": d["drop_frame"],
            "flow": d["flow"], "pace": pace, "transitions": allowed,
            "sections": [{"level": n, "auto": n, "own": False} for n in d["levels"]],
            "segments": _segments(d["shots"], rng),
            "hook": {"text": text, "style": style, "pos": "top", "until": "end"},      # lower down is where faces are
            "cover": {"layout": layout,
                      "from_frame": _cover_from(layout, w["bars"], beat, [s["at"] for s in d["shots"]], w["drop_bar"])},
            "grade": grade, "flash": False,
        })
    return plans


def _draft(analysis, window, flow, levels, hits, rng, allowed):
    """The cuts of one video, still without pictures."""
    busy = beats.busy(analysis)[2 * window["start_bar"]:][:2 * window["bars"]]
    drop, total = window["drop_bar"], _length(analysis, window["start"], window["bars"])
    drop_frame = _drop_frame(window, analysis)
    sections = _cuts(flow, levels, [False] * len(levels), drop, window["bars"], busy, rng)
    shots = _shots(sections, levels, analysis["beat"], total, drop_frame)
    _change_pictures(shots, allowed, *hits, rng)
    return {"window": window, "flow": flow, "levels": levels, "shots": shots, "frames": total, "drop_frame": drop_frame}


# ---------------------------------------------------------------- changing a video

NOTHING = "Nothing to change there."
OF_THE_VIDEO = {"start_bar", "bars", "pace", "transitions", "flow"}
CHANGES = {*OF_THE_VIDEO, "section", "segment", "clips", "hook", "cover", "grade"}
DETAILS = {"level", "clip_id", "src_start", "clip", "into"}             # of a section or a segment


def replan(plan, song, analysis, clips, change, seed):
    """A new plan with one thing changed, or a few. The old plan is left alone, and so is everything not asked for."""
    if not isinstance(change, dict) or not set(change) & CHANGES or set(change) - CHANGES - DETAILS:
        raise PlanError(NOTHING)
    new, rng = _complete(plan, analysis, clips), random.Random(f"change {seed}")
    cuts = [s["frames"] for s in new["segments"]]
    if set(change) & OF_THE_VIDEO:
        _change_video(new, analysis, clips, change, rng)
    if "clips" in change:
        _only(change["clips"], ["other"])
        _other_pictures(new, clips, rng)
    if "section" in change:
        _change_section(new, analysis, clips, change, rng)
    if "segment" in change:
        _change_segment(new, clips, change, rng)
    if "hook" in change:
        _change_hook(new["hook"], change["hook"])
    if "grade" in change:
        new["grade"] = _only(change["grade"], GRADES)
    if "cover" in change:
        layout = _only(change["cover"], ["none", *COVERS])
        new["cover_path"] = new["cover_path"] or song.get("cover_path") or song.get("cover") or None
        if layout != "none" and not new["cover_path"]:
            raise PlanError("This song has no cover art yet. Add it to the song first, then choose where it goes.")
        new["cover"]["layout"] = layout
    if "cover" in change or [s["frames"] for s in new["segments"]] != cuts:
        new["cover"]["from_frame"] = _cover_from(new["cover"]["layout"], new["bars"], 60 / new["bpm"], _places(new["segments"]),
                                                 _drop_bar(new))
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
    """The frames where the sections start, and the end."""
    return [min(round(8 * i * 60 / plan["bpm"] * FPS), plan["frames"]) for i in range(len(plan["sections"]))] + [plan["frames"]]


def _complete(plan, analysis, clips=()):
    """A copy with everything in it. A plan from before 1.1 gets what it lacks from its own cuts, which stay as they are."""
    new = copy.deepcopy(plan)
    seconds = {c["id"]: round(float(c["duration"]), 3) for c in clips if c.get("duration")}
    beat = 60 / new["bpm"] * FPS
    old = "sections" not in new
    halves = [round(2 * f / beat) / 2 for f in [*_places(new["segments"]), new["frames"]]]
    for s, at, a, z in zip(new["segments"], _places(new["segments"]), halves, halves[1:]):
        hard = "cut" if at == 0 or at != new["drop_frame"] else "flash" if new.get("flash") else "zoom"   # as it looked
        s.setdefault("beats", z - a)
        s.setdefault("into", _into(hard, 0, s["frames"]))
        s.setdefault("clip_seconds", seconds.get(s["clip_id"]))
    if old:
        new["flash"] = False
    new.setdefault("start_bar", max(0, _bar_index(analysis, new["start"])))
    new.setdefault("flow", OLD)
    new.setdefault("pace", "auto")
    new.setdefault("transitions", list(TRANSITIONS))
    new["hook"].setdefault("until", "end")
    if old:
        auto = _auto(new, analysis)
        new["sections"] = []
        for i, level in enumerate(auto):
            pictures = sum(a < 8 * i + 8 and z > 8 * i for a, z in zip(halves, halves[1:]))
            now = 0 if pictures <= 1 else 1 if pictures == 2 else 2 if pictures <= 5 else 3 if pictures <= 8 else 4
            new["sections"].append({"level": now, "auto": level, "own": False})
    return new


def _drop_bar(plan):
    return None if plan["drop_frame"] is None else round(plan["drop_frame"] * plan["bpm"] / (240 * FPS))


def _where(plan, analysis):
    """The window of a plan. By its place in the song, as the grid may have moved since."""
    window = _window(analysis, max(0, _bar_index(analysis, plan["start"])), plan["bars"], _track_levels(analysis))
    return {**window, "drop_bar": _drop_bar(plan)}


def _auto(plan, analysis):
    """What the track asks for in each two bars of this plan."""
    return _levels(_where(plan, analysis), plan["pace"], plan["flow"])


def _change_video(new, analysis, clips, change, rng):
    """Another part of the song, length, pace, flow or other transitions: new cuts, with the same pictures as far as they fit."""
    ticked, bars, start_bar = new["transitions"], new["bars"], new["start_bar"]
    if "transitions" in change:
        if not isinstance(change["transitions"], (list, tuple)) or set(change["transitions"]) - set(TRANSITIONS):
            raise PlanError(NOTHING)
        new["transitions"] = _allowed(change["transitions"])
    if "pace" in change:
        new["pace"] = _only(change["pace"], PACES)
    if "bars" in change:
        bars = _number(change["bars"], 1, 999)
        if bars not in _lengths(analysis, {*LENGTHS, new["bars"]}):
            raise PlanError("This song is too short for a video that long. Choose a shorter one.")
    if "start_bar" in change:
        start_bar = round(_number(change["start_bar"], -9999, 9999))
    start_bar = min(max(start_bar, 0), max(0, _last_start(analysis, bars)))     # dragged past the end: as far as it goes
    which = []
    if {"start_bar", "bars", "flow"} & set(change):
        window = _window(analysis, start_bar, bars, _track_levels(analysis))
        if "flow" in change or not _is_there(new, window, analysis):
            _move(new, window, analysis, change.get("flow"))
            which = range(len(new["sections"]))
    if "pace" in change and not which:
        for i, (s, auto) in enumerate(zip(new["sections"], _auto(new, analysis))):
            level = s["level"] if s["own"] else auto
            if level != s["level"]:
                which.append(i)
            s.update(level=level, auto=auto)
    _recut(new, analysis, clips, which, rng)
    if "transitions" in change:
        _other_transitions(new, ticked, rng)


def _drop_frame(window, analysis):
    return None if window["drop_bar"] is None else round(window["drop_bar"] * _bar(analysis) * FPS)


def _is_there(plan, window, analysis):
    """Is this window what the plan has already? Not when the beat or the drop was put right since."""
    return (plan["bars"] == window["bars"] and plan["drop_frame"] == _drop_frame(window, analysis)
            and abs(plan["start"] - window["start"]) < .001 and abs(plan["bpm"] - analysis["bpm"]) < .001)


def _move(new, window, analysis, flow=None):
    """Puts the plan on another part of the song, and in another flow when it is asked for or needed."""
    if flow == "other":
        flow = _next_flow(new["flow"], window)
    elif not flow:
        flow = new["flow"]
        if flow == OLD or not _suits(flow, window):      # not the two that would throw out most of the clips
            flow = _next_flow(flow, window, skip=("answer", "jump"))
    shift, own = window["start_bar"] - new["start_bar"], {i: s["level"] for i, s in enumerate(new["sections"]) if s["own"]}
    new.update(start=round(window["start"], 6), start_bar=window["start_bar"], bars=window["bars"], kind=window["kind"],
               bpm=analysis["bpm"], flow=_only(flow, FLOWS), frames=_length(analysis, window["start"], window["bars"]),
               drop_frame=_drop_frame(window, analysis))
    new["sections"] = [{"level": n, "auto": n, "own": False} for n in _auto(new, analysis)]
    for i, level in own.items():                         # a speed set by hand belongs to that part of the music
        if shift % 2 == 0 and 0 <= i - shift // 2 < len(new["sections"]):
            new["sections"][i - shift // 2].update(level=level, own=True)


def _next_flow(flow, window, skip=()):
    """The next shape after this one that suits this part of the song. Asked again and again it goes round all of them."""
    names = [f for f in FLOWS if f not in skip or f == flow]
    fits = {f: _suits(f, window) for f in names}
    if flow not in names:
        return max(names, key=fits.get) if any(fits.values()) else "drums"
    turn = names[names.index(flow) + 1:] + names[:names.index(flow)]
    return next((f for f in turn if fits[f]), "drums" if flow != "drums" else "threes")


def _recut(new, analysis, clips, which, rng):
    """New cuts in the sections in `which`. Everything else stays the same to the frame."""
    if not which:
        return
    beat, levels = 60 / new["bpm"], [s["level"] for s in new["sections"]]
    first = max(0, _bar_index(analysis, new["start"]))
    busy = beats.busy(analysis)[2 * first:][:2 * new["bars"]]
    sections = _cuts(new["flow"], levels, [s["own"] for s in new["sections"]], _drop_bar(new), new["bars"], busy, rng)
    shots = [s for s in _shots(sections, levels, beat, new["frames"], new["drop_frame"]) if s["section"] in which]
    edges = _edges(new)
    if len(which) == len(levels):
        rest, old = [], list(zip(_places(new["segments"]), new["segments"]))
    else:
        new["segments"] = _split(new["segments"], edges, beat)
        now = _as_shots(new)
        rest = [s for s in now if s["section"] not in which]
        old = [(s["at"], s["segment"]) for s in now if s["section"] in which]
    footage = _Footage(clips, round(8 * beat * FPS) + 1, new["frames"], rng)
    seen = {}
    for s in rest:
        s["picture"] = _picture_of(s["segment"], footage, seen)
    _hand_over(old, shots, footage)
    shots = sorted(shots + rest, key=lambda s: s["at"])
    _find_pictures(shots, footage, seen)
    _change_pictures(shots, new["transitions"], *_habits(new, rng), rng)
    new["segments"] = _segments(shots, rng)
    for a, b in zip(new["segments"], new["segments"][1:]):       # a long fade next door may have less room now
        fits = _into(b["into"]["type"], a["frames"], b["frames"])
        if fits["frames"] < b["into"]["frames"]:
            b["into"] = fits


def _same_picture(a, b):
    """Is b still the picture a? A stutter and a freeze are several pieces on the screen, but one picture to the eye."""
    return bool(b.get("still")) or (a["clip_id"], a["src_start"]) == (b["clip_id"], b["src_start"])


def _split(segments, edges, beat):
    """Cuts every segment that runs over one of the edges in two, without anything changing for the eye.
    Only videos from before 1.1 have such segments."""
    out = []
    for s, at in zip(segments, _places(segments)):
        inside = [e for e in edges if at < e < at + s["frames"]]
        for a, z in zip([at, *inside], [*inside, at + s["frames"]]):
            src, whole = s["src_start"] + (a - at) / FPS, s.get("clip_seconds")
            if whole and src >= whole:                   # it was going round
                src %= whole
            first, last = (round(2 * f / beat / FPS) / 2 for f in (a, z))
            out.append({**s, "src_start": round(src, 4), "frames": z - a, "beats": last - first,
                        "into": s["into"] if a == at else _into("cut", 0, 0)})
    return out


def _as_shots(plan):
    """The segments of a plan as shots, to change one thing about them."""
    beat, out = 60 / plan["bpm"] * FPS, []
    for s, at in zip(plan["segments"], _places(plan["segments"])):
        b = round(2 * at / beat) / 2
        i = min(int(b // 8), len(plan["sections"]) - 1)
        who = "still" if s.get("still") else "again" if out and _same_picture(out[-1]["segment"], s) else "new"
        out.append({"beats": s["beats"], "who": who, "section": i, "level": plan["sections"][i]["level"], "beat": b, "at": at,
                    "frames": s["frames"], "drop": at == plan["drop_frame"], "into": s["into"], "segment": s})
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
        s["keep"] = {"clip": c, "start": max(0, round(p["src_start"] * FPS)), "exact": p["src_start"]}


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
    """The same cuts with other clips. Clips that took turns still do, and one clip in jump cuts becomes another one."""
    footage, seen = _Footage(clips, round(8 * 60 / new["bpm"] * FPS) + 1, new["frames"], rng), {}
    shots = _as_shots(new)
    for s in shots:
        s["avoid"] = _picture_of(s["segment"], footage, seen)["clip"]
    before = None
    for k, s in enumerate(shots):
        now = s.pop("segment")["clip_id"]
        if s["who"] == "new" and k:
            if now == before:
                s["who"] = "same"
            elif new["flow"] == "answer":
                s["who"] = f"{s['section'] // 2} {now}"
        before = now
    _find_pictures(shots, footage, seen)
    new["segments"] = _segments(shots, rng)


def _change_section(new, analysis, clips, change, rng):
    i, level = change["section"], change.get("level")
    if type(i) is not int or not 0 <= i < len(new["sections"]) or "level" not in change:
        raise PlanError(NOTHING)
    s, before = new["sections"][i], new["sections"][i]["level"]
    s["own"] = level is not None
    s["level"] = s["auto"] if level is None else _only(level, range(5))
    if s["level"] != before:
        _recut(new, analysis, clips, [i], rng)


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
    a = z = i
    while a and _same_picture(segments[a - 1], segments[a]):
        a -= 1
    while z + 1 < len(segments) and _same_picture(segments[z], segments[z + 1]):
        z += 1
    now, n = segments[a], max(s["frames"] for s in segments[a:z + 1])
    footage, seen = _Footage(clips, n, new["frames"], rng), {}
    for s in segments:
        _picture_of(s, footage, seen)
    if "clip_id" in change:
        c = footage.find(change["clip_id"])
        if not c:
            raise PlanError("That clip is not with your clips any more. Choose another one.")
    elif "clip" in change:
        _only(change["clip"], ["other"])
        c = _other_clip(footage, now["clip_id"], [s["clip_id"] for s in segments[max(0, a - 1):a] + segments[z + 1:z + 2]])
    else:
        c = footage.find(now["clip_id"])
    if "src_start" in change:
        seconds = float(c["clip"]["duration"]) if c else now["clip_seconds"] or 0
        start = round(min(_number(change["src_start"], 0, 1e6), max(0., seconds - TAIL - n / FPS)), 4)
    elif c["clip"]["id"] == now["clip_id"] and "clip_id" in change:
        return
    else:
        spots = [round(f / FPS, 4) for f in (footage.spot(c, n), 0, max(0, len(c["used"]) - n))]
        start = next((s for s in spots if (c["clip"]["id"], s) != (now["clip_id"], now["src_start"])), None)
        if start is None:
            raise PlanError("This is the only clip there is, and it is too short for another moment. Add more clips first.")
    for s in segments[a:z + 1]:
        if c:
            s.update(_clip_facts(c["clip"]))
        s["src_start"] = start
    for k in range(a + 1, z + 1):
        if segments[k].get("still"):
            segments[k]["src_start"] = _held(segments[k - 1])


def _held(segment):
    """The moment a segment has come to when the picture stops."""
    end, seconds = segment["src_start"] + segment["frames"] / FPS, segment.get("clip_seconds")
    return round(min(end, max(0, seconds - TAIL - 1 / FPS)) if seconds else end, 4)


def _other_clip(footage, now, near):
    """The clip after this one in a fixed order, so pressing again and again shows all of them. Not one that is next to it."""
    ids = [c["clip"]["id"] for c in footage.clips]
    k = ids.index(now) if now in ids else -1
    turn = [footage.clips[(k + step) % len(ids)] for step in range(1, len(ids) + 1)]
    others = [c for c in turn if c["clip"]["id"] != now]
    return next((c for c in others if c["clip"]["id"] not in near), (others or turn)[0])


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


def _change_hook(hook, change):
    if not isinstance(change, dict) or not change or set(change) - {"text", "style", "pos", "until"}:
        raise PlanError(NOTHING)
    if "text" in change:
        hook["text"] = " ".join(str(change["text"] or "").split())
    if "style" in change:
        middle = "big_center" in (hook["style"], change["style"]) and hook["style"] != change["style"]
        hook["style"] = _only(change["style"], STYLES)
        if middle:                                       # the big words belong in the middle, the others at the top
            hook["pos"] = "center" if hook["style"] == "big_center" else "top"
    if "pos" in change:
        hook["pos"] = _only(change["pos"], PLACES)
    if "until" in change:
        hook["until"] = _only(change["until"], UNTIL)


# ---------------------------------------------------------------- for the screen

def describe(plan, analysis, clips=()):
    """Everything the editor shows about a plan. `clips` is only needed for the length of the clips in plans from before 1.1."""
    p = _complete(plan, analysis, clips)
    beat, bars, last = 60 / p["bpm"], p["bars"], max(0, _last_start(analysis, p["bars"]))
    window = _where(p, analysis)
    edges = _edges(p)
    flows = {f: label for f, label in FLOWS.items() if f == p["flow"] or _suits(f, window)}
    return {
        "start_bar": min(window["start_bar"], last), "last_start_bar": last,
        "bars": bars, "lengths": sorted({*_lengths(analysis), bars}),
        "frames": p["frames"], "fps": p["fps"], "bpm": p["bpm"], "beat": beat, "drop_frame": p["drop_frame"],
        "flow": p["flow"], "flows": flows if p["flow"] in FLOWS else {p["flow"]: OLD_LABEL, **flows},
        "pace": p["pace"], "transitions": p["transitions"],
        "sections": [{"at": a, "frames": z - a, **s} for a, z, s in zip(edges, edges[1:], p["sections"])],
        "segments": [{"at": at, **{k: s[k] for k in ("frames", "beats", "clip_id", "src_start", "clip_seconds")},
                      "into": s["into"]["type"]} for at, s in zip(_places(p["segments"]), p["segments"])],
        "hook": p["hook"], "cover": p["cover"]["layout"], "has_art": bool(p["cover_path"]), "grade": p["grade"],
    }
