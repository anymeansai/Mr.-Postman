"""Turns a song's beat grid and a pile of clips into one exact cut list per video.

Every time here is counted in beats from a bar line and turned into a frame only once, so rounding
never adds up: each cut is within half a frame of its beat, however long the video is.
"""
import itertools
import math
import random

import numpy as np

FPS = 30
WIDTH, HEIGHT = 1080, 1920
LENGTHS = (8, 12, 16)                # bars
MAX_SECONDS = 58
LOUD = 0.5                           # a bar at least half as strong as the loudest one counts as loud
TAIL = 0.05                          # seconds left alone at the end of a clip, where files are often a frame short

# How often each look turns up. Neighbours never share one, so nothing here can dominate.
STYLES = {"outline": 1, "white_box": 1, "black_box": 1, "big_center": 1}
GRADES = {"none": 2, "punch": 1.5, "warm": 1, "cold": 1, "mono": .6}
COVERS = {"corner": 1.5, "endcard": 1.5, "center": 1, "poster": 1}      # "none" only without cover art


class PlanError(Exception):
    """The message is plain words for the screen."""


# ---------------------------------------------------------------- where in the song

def _bar(analysis):
    return 4 * analysis["beat"]


def _length(analysis, start, bars):
    """Video length in frames. Never past the end of the song, even by part of a frame."""
    left = math.floor((analysis["duration"] - start) * FPS + 1e-6)
    return min(round(bars * _bar(analysis) * FPS), left)


def _bar_index(analysis, t):
    return round((t - analysis["first_downbeat"]) / _bar(analysis))


def _energy(analysis, first, bars):
    """Energy of `bars` bars from bar `first`; a missing value counts as loud."""
    e = analysis.get("energy") or []
    return [float(e[i]) if 0 <= i < len(e) else 1.0 for i in range(first, first + bars)]


def _judge_window(bars, drop, energy, aligned, leads_in):
    """(kind, score). A drop with 4 or 8 bars of build in front of it is what these videos are for."""
    power = sum(energy) / bars
    if drop is not None:
        after = bars - drop
        if after < 4:                                    # over before it gets going
            base = .1 * after
        elif drop in (4, 8):
            base = 1.0 if after >= drop or bars == 8 else .95
        else:
            base = .7 if drop == 0 else .5               # straight in, or a build of an odd length
        return "drop", base * (.8 + .2 * sum(energy[drop:]) / after)
    if power >= LOUD:
        return "loud", .6 * power - (0 if aligned else .15)
    if leads_in:
        return "build", .3
    return "quiet", .2 * power + (.05 if aligned else 0)


def windows(analysis, bars):
    """Every stretch of `bars` bars that fits in the song, best first."""
    bar, first, end = _bar(analysis), analysis["first_downbeat"], analysis["duration"]
    drops = sorted({_bar_index(analysis, d) for d in analysis.get("drops") or []})
    phrase = drops[0] if drops else 0                    # dance music moves in 4s and 8s, counted from the drop
    out = []
    for b in range(max(0, int((end - first) / bar + 1)) if bars > 0 else 0):
        start = first + b * bar
        if start + bars * bar > end + 1 / FPS:           # a loop exported to the exact length still fits
            break
        inside = [d - b for d in drops if b <= d < b + bars]
        energy = _energy(analysis, b, bars)
        kind, score = "", -1.0
        for drop in inside or [None]:
            k, s = _judge_window(bars, drop, energy, (b - phrase) % 4 == 0, b + bars in drops)
            if s > score:
                kind, score, best = k, s, drop
        out.append({"start": start, "bars": bars, "kind": kind, "drop_bar": best, "score": round(score, 4)})
    return sorted(out, key=lambda w: (-w["score"], w["start"]))


# ---------------------------------------------------------------- where to cut

def _cut_beats(analysis, window, style, rng):
    """Length of every shot in beats."""
    bars = window["bars"]
    b0 = _bar_index(analysis, window["start"])
    loud = [e >= LOUD for e in _energy(analysis, b0, bars)]
    drops = {_bar_index(analysis, d) - b0 for d in analysis.get("drops") or []}
    if window.get("drop_bar") is not None:
        drops.add(window["drop_bar"])
    drops = sorted(d for d in drops if 0 <= d < bars)
    calm = {"calm": 1.0, "hard": 0.0}.get(style)         # None = decide per phrase
    odds = lambda p: rng.random() < (p if calm is None else calm)

    out, i, slow = [], 0, False
    while i < bars:
        since = min((i - d for d in drops if d <= i), default=None)
        if since is not None and since < 4:
            if since in (0, 3):                          # the drop bar, and the last bar of its phrase
                out += [1, 1, 1, 1] if since == 0 else rng.choice([[1, 1, 1, 1], [2, 1, 1], [1, 1, 2]])
            else:
                out += [2, 2]
        elif loud[i] and (since is not None or not drops):
            if (i - (drops[0] if drops else 0)) % 4 == 0 or not out:
                slow = odds(.35)
            out += [4] if slow else [2, 2]
        else:
            # Building up or quiet: one shot per bar. Two bars only when it is quiet, never across
            # a drop, and never as the opening shot, where people decide whether to stay.
            pair = 0 < i < bars - 1 and not loud[i] and not loud[i + 1] and i + 1 not in drops
            if pair and out[-1] != 8 and odds(.4):
                out.append(8)
                i += 1
            else:
                out.append(4)
        i += 1
    return out


def cut_plan(analysis, window, energy_style="auto", seed=0):
    """The shots of one video: [{"at_frame", "frames", "beats"}], back to back from frame 0.

    energy_style: "auto", "calm" (longest shots the rules allow) or "hard" (shortest).
    """
    rng = random.Random(f"cuts {seed}")
    beats = _cut_beats(analysis, window, energy_style, rng)
    # A window starts on a bar line, so beat n of the video is exactly n beats after its start.
    at = [round(b * analysis["beat"] * FPS) for b in itertools.accumulate(beats, initial=0)]
    at[-1] = _length(analysis, window["start"], window["bars"])
    return [{"at_frame": a, "frames": z - a, "beats": n} for a, z, n in zip(at, at[1:], beats)]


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
        self.goal = max(1, min(demand, sum(len(c["used"]) for c in self.clips)))
        self.last_opener = None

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

    def take(self, n, previous, seen, drop=False):
        """The clip and moment for a shot of n frames. `seen` counts the clips already in this video.
        On the drop another clip always wins, even over fresh footage: that cut is the one everybody waits for."""
        progress = self.taken / self.goal
        avoid = previous or self.last_opener             # the shot before, or how the video before this one opened

        def cost(c):
            size = len(c["used"])
            # Spread short clips over the whole batch, or the last videos would show nothing but the longest one.
            early = c["taken"] > size * (progress + c["lead"])
            tired = c["taken"] / size + .15 * seen.get(id(c), 0) + .1 * self.rng.random()
            if previous is None:
                tired += .3 * c["opened"]
            # Fresh footage always wins. Once there is none, better a third showing than the same clip twice in a row.
            uses = self._fit(c, n)[0]
            return drop and c is avoid, uses and uses + 1.5 * (c is avoid), (c is avoid) + 2 * early, tired
        c = min(self.clips, key=cost)
        again, runs = self._fit(c, n)
        size = len(c["used"])
        start = self._place(runs, n) if n <= size else 0
        c["used"][start:start + n] += math.ceil(n / size)
        c["taken"] += n
        self.taken += n
        c["fits"] = {}
        if previous is None:
            c["opened"] += 1
            self.last_opener = c
        seen[id(c)] = seen.get(id(c), 0) + 1
        return c, start / FPS, again


# ---------------------------------------------------------------- the batch

def _pick_window(options, history, rng):
    """The best window that is not too close to what the batch already has."""
    def value(w):
        v = w["score"] + .12 * rng.random()
        a, z = w["start"], w["start"] + w["seconds"]
        for age, (h, ha, hz) in enumerate(reversed(history)):
            shared = max(0., min(z, hz) - max(a, ha)) / min(z - a, hz - ha)
            v -= {0: .45, 1: .15}.get(age, .03) * shared
            if abs(a - ha) < .01:                        # starts on the same bar
                v -= .5 if h == w["bars"] else .25
        return v
    return max(options, key=value)


def _looks(count, has_cover, rng):
    """Hook style, cover layout and grade per video: neighbours differ in all three, no combination comes twice."""
    covers = COVERS if has_cover else {"none": 1}
    used, out = {}, []
    for _ in range(count):
        last = out[-1] if out else (None, None, None)

        def cost(look):
            same = sum(a == b for a, b, pool in zip(look, last, (STYLES, covers, GRADES)) if len(pool) > 1)
            wear = sum(used.get(x, 0) / pool[x[1]] for x, pool in zip(enumerate(look), (STYLES, covers, GRADES)))
            return same, look in out, wear + rng.random()
        # A picture in the middle and words in the middle would sit on top of each other.
        look = min((k for k in itertools.product(STYLES, covers, GRADES)
                    if not (k[0] == "big_center" and k[1] in ("center", "poster"))), key=cost)
        for x in enumerate(look):
            used[x] = used.get(x, 0) + 1
        out.append(look)
    return out


def _hook_texts(song, count, seed, given, with_drop):
    """One hook per video: the given ones, topped up from our own list."""
    if len(given) >= count:
        return given[:count]
    from . import words
    return words.hooks(count, seed, given, song.get("artist") or "", song.get("title") or "", drops=with_drop)


def _needs_drop(text):
    try:
        from . import words
        return words.needs_drop(text)
    except (ImportError, AttributeError):
        return False


def _cover_from(layout, bars, beat, shots):
    """The frame the cover art shows up on. The small one stays all video; the big ones close it."""
    if layout in ("none", "corner"):
        return 0
    last = {"endcard": 2, "center": bars // 4, "poster": bars // 4 + 1}[layout]
    want = round((bars - last) * 4 * beat * FPS)
    return min((s["at_frame"] for s in shots), key=lambda f: abs(f - want))     # always on a cut


def plan_batch(song, analysis, clips, count, seed, options=None):
    """`count` VideoPlans. Same input and seed, same plans.

    song: "song_path" (or "path"), "cover_path" (or "cover"), "title", "artist".
    options: "hooks" (texts, one per video), "lengths" (bars), "energy_style" ("auto", "calm", "hard").
    """
    options = options or {}
    rng = random.Random(f"batch {seed}")
    beat = analysis["beat"]
    path = song.get("song_path") or song["path"]
    cover = song.get("cover_path") or song.get("cover") or None

    spots = {}
    for bars in options.get("lengths") or LENGTHS:
        if bars * 4 * beat < MAX_SECONDS - .5:
            found = [{**w, "seconds": bars * 4 * beat} for w in windows(analysis, bars)]
            if found:
                spots[bars] = found
    if not spots:
        raise PlanError(f"This song is too short to make a video from. It has to be at least "
                        f"{math.ceil(8 * 4 * beat)} seconds long.")
    if not any(analysis.get("energy") or [1]):
        raise PlanError("This song file is silent. Export it again and add the new file.")
    given = [str(t) for t in options.get("hooks") or []]
    history, picks = [], []
    for i in range(count):
        kinds = [b for b in spots if not picks or b != picks[-1]["bars"]] or list(spots)
        pool = [w for b in kinds for w in spots[b]]
        if i < len(given) and _needs_drop(given[i]):     # "wait for the drop" needs one to wait for
            pool = [w for w in pool if w["drop_bar"]] or [w for v in spots.values() for w in v if w["drop_bar"]] or pool
        w = _pick_window(pool, history, rng)
        picks.append(w)
        history.append((w["bars"], w["start"], w["start"] + w["seconds"]))
    texts = _hook_texts(song, count, seed, given, [bool(w["drop_bar"]) for w in picks])
    looks = _looks(count, bool(cover), rng)
    cuts = [cut_plan(analysis, w, options.get("energy_style", "auto"), f"{seed}/{i}") for i, w in enumerate(picks)]
    longest = round(8 * beat * FPS) + 1                  # two bars, the longest shot there is
    footage = _Footage(clips, longest, sum(s["frames"] for shots in cuts for s in shots), rng)
    if not footage.clips:
        raise PlanError("There are no video clips to use. Add some clips, then try again.")

    # First shots are what people see first, so every video gets its own before anything else is handed out.
    openers = []
    for shots in cuts:
        seen = {}
        openers.append((footage.take(shots[0]["frames"], None, seen), seen))

    plans = []
    for w, text, (style, layout, grade), shots, (opener, seen) in zip(picks, texts, looks, cuts, openers):
        drop = w["drop_bar"]
        drop_frame = None if drop is None else round(drop * 4 * beat * FPS)
        plans.append({
            "song_path": str(path), "cover_path": str(cover) if cover else None,
            "fps": FPS, "width": WIDTH, "height": HEIGHT,
            "start": round(w["start"], 6), "frames": shots[-1]["at_frame"] + shots[-1]["frames"],
            "bpm": analysis["bpm"], "bars": w["bars"], "kind": w["kind"], "drop_frame": drop_frame,
            "segments": _segments(shots, drop_frame, footage, opener, seen, rng),
            "hook": {"text": text, "style": style, "pos": "center" if style == "big_center" else "top"},
            "cover": {"layout": layout, "from_frame": _cover_from(layout, w["bars"], beat, shots)},
            # Never white on the very first frame: Instagram shows that one as the cover of the Reel.
            "grade": grade, "flash": bool(drop_frame) and rng.random() < .75,
        })
    return plans


def _segments(shots, drop_frame, footage, opener, seen, rng):
    out = []
    for shot in shots:
        last, start, again = footage.take(shot["frames"], last, seen, shot["at_frame"] == drop_frame) if out else opener
        # Zoom in on the hits, stay calm before them, and make footage seen before look different.
        hit = drop_frame is not None and shot["at_frame"] >= drop_frame and shot["beats"] == 1
        zoom = (rng.choice([1.0, 1.08, 1.15]) if hit else rng.choice([1.0, 1.0, 1.04, 1.08])) + (.06 if again else 0)
        out.append({"clip_id": last["clip"]["id"], "path": str(last["clip"]["path"]), "src_start": round(start, 4),
                    "frames": shot["frames"], "zoom": round(min(zoom, 1.15), 3)})
    return out
