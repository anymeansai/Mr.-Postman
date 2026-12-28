"""Cut plans: on the beat to half a frame, inside the song, as fast as the music, and no two videos alike."""
import copy
import functools
import itertools
import json
import math
import random
import time
from collections import Counter

import numpy as np
import pytest
from PIL import Image

from postman import layers, planner, render, textart
from postman.planner import FPS

SONG = {"song_path": "/songs/a.wav", "cover_path": "/songs/a.jpg", "title": "Title", "artist": "Artist"}
TWELVE = [12, 8, 15, .9, 1.5, 30, 7, 22, 9, 14, 6, 11]
# Three minutes that change all the time: (what plays, bars). And how much of a pulse beats.py hears in it.
PARTS = [("intro", 24), ("build", 8), ("drop", 12), ("wild", 8), ("half", 4), ("drop", 8), ("pad", 16),
         ("build", 8), ("drop", 8), ("wild", 8), ("half", 4), ("drop", 12), ("intro", 8)]
PULSE = {"intro": .05, "drop": .75, "wild": .95, "half": .37, "pad": .06}


def song(bpm=174., seconds=240., first=.417, drops=(32, 96)):
    """An analysis as beats.analyse returns it: quiet, 32 loud bars after every drop."""
    beat = 60 / bpm
    bars = int((seconds - first) / (4 * beat) + 1e-9)
    energy = [.25] * bars
    for d in drops:
        energy[d:d + 32] = [.95 + .05 * (d == drops[0])] * len(energy[d:d + 32])
    return {"bpm": bpm, "beat": beat, "first_downbeat": first, "duration": seconds, "sound_start": first, "bars": bars,
            "drops": [first + d * 4 * beat for d in drops], "energy": energy if drops else [1.0] * bars, "waveform": [],
            "tempo_ok": True, "bar_ok": True, "drop_ok": True}


def lively(bpm=174., parts=PARTS):
    """A song with drums, busy drums, half time, builds and calm parts, the way beats.py describes it now."""
    kinds = [kind for kind, n in parts for _ in range(n)]
    starts = [b for b, kind in enumerate(kinds) if kind == "drop" and (not b or kinds[b - 1] in ("build", "pad", "intro"))]
    a = song(bpm, .417 + len(kinds) * 240 / bpm + .5, drops=starts)
    rise = iter(np.linspace(.15, .35, 8).tolist() * 99)
    per_bar = [next(rise) if kind == "build" else PULSE[kind] for kind in kinds]
    at = ((np.arange(int(a["duration"] * 20)) + .5) / 20 - a["first_downbeat"]) / (4 * a["beat"])
    return {**a, "pulse": [per_bar[min(max(int(b), 0), len(kinds) - 1)] for b in at], "kinds": kinds}


def clips(lengths):
    return [{"id": f"c{i}", "path": f"/clips/{i}.mp4", "duration": s, "width": 1080, "height": 1920} for i, s in enumerate(lengths)]


def batch(a, lengths=TWELVE, count=28, seed=1, **options):
    return planner.plan_batch(SONG, a, clips(lengths), count, seed, {"hooks": [f"hook {i}" for i in range(count)], **options})


def anywhere(a, lengths=TWELVE, count=28, seed=1, **options):
    """Videos from every part of the song, the way somebody can put them by hand. By itself it is always a drop."""
    step = max(1, (a["bars"] - 12) // count)
    return [change(p, a, lengths, seed, start_bar=k * step + seed % 3) for k, p in enumerate(batch(a, lengths, count, seed, **options))]


PICTURES = {0: (1, 1), 1: (2, 2), 2: (3, 5), 3: (6, 8), 4: (9, 16)}      # in two bars, per level


def check(plan, a, lengths, by_hand=False):
    """Everything that must hold for any plan. by_hand: somebody put the parts where they wanted them."""
    json.dumps(plan)
    bar = 4 * a["beat"]
    assert set(plan) == {"song_path", "cover_path", "fps", "width", "height", "start", "start_bar", "frames", "seconds", "bpm",
                         "bars", "kind", "drop_frame", "flow", "pace", "transitions", "sections", "segments", "hook", "texts",
                         "cover", "grade", "amount", "flash", "fade"}
    assert plan["flow"] in {*planner.FLOWS, planner.ONE} and plan["pace"] in planner.PACES
    assert plan["frames"] == round(plan["seconds"] * FPS) and 5 <= plan["seconds"] <= 60
    assert plan["bars"] - 1 < plan["frames"] / FPS / bar < plan["bars"] + .04
    assert plan["start"] >= 0 and plan["start"] + plan["frames"] / FPS <= a["duration"] + 1e-5
    assert abs(plan["start"] - a["first_downbeat"] - plan["start_bar"] * bar) < 1e-4
    assert sum(s["frames"] for s in plan["segments"]) == plan["frames"]
    cuts, places = cut_frames(plan), beat_places(plan)
    for at, beats, s in zip(cuts, places, plan["segments"]):
        assert set(s) - {"still"} == {"clip_id", "path", "clip_seconds", "src_start", "frames", "beats", "zoom", "into"}
        # Every cut within half a frame of a beat, or of a half beat.
        assert beats * 2 == int(beats * 2) and abs(at - beats * a["beat"] * FPS) <= .5 + 1e-6
        assert s["frames"] > 0 and 1.0 <= s["zoom"] <= 1.15 and s["src_start"] >= 0
        if s["clip_id"] == "artwork":
            assert s["path"] == plan["cover_path"] and s["src_start"] == 0 and s["clip_seconds"] is None
            continue
        length = lengths[int(s["clip_id"][1:])]
        assert s["clip_seconds"] == length
        # Too short: loops from its start. A picture that stands still needs one frame only.
        assert s["src_start"] + (1 if s.get("still") else s["frames"]) / FPS <= length + 1e-3 or s["src_start"] == 0
    for before, s in zip(plan["segments"], plan["segments"][1:]):
        if "still" in s and s["clip_id"] != "artwork":   # it stops where the picture was, without a jump in size
            end = before["src_start"] + before["frames"] / FPS
            looped = before["frames"] / FPS > s["clip_seconds"] - .2
            assert -.09 < s["src_start"] - end < .001 and before["zoom"] == s["zoom"] == 1 or looped
    # The end is where the seconds say, and what is there can be seen.
    assert abs(places[-1] * a["beat"] * FPS - plan["frames"]) <= 1.02 and plan["segments"][-1]["frames"] >= 6
    if plan["drop_frame"] is not None:
        assert plan["drop_frame"] in cuts
        t = plan["start"] + plan["drop_frame"] / FPS
        assert min(abs(t - d) for d in a["drops"]) <= .5 / FPS + 1e-5
        assert len(lengths) == 1 or plan["flow"] == planner.ONE or not over_the_drop(plan), "the picture has to change on the drop"
    check_parts(plan, by_hand)
    check_transitions(plan)
    cover = plan["cover"]
    assert set(cover) == {*layers.ART, "own"} and cover["layout"] in {"none", *planner.ALL_COVERS}
    if cover["layout"] != "none" and not cover["own"]:   # on a cut, or on a beat where the pictures are long
        assert cover["from"] in cuts or min(abs(cover["from"] - b * a["beat"] * FPS) for b in range(4 * plan["bars"])) <= .51
    assert set(plan["hook"]) == {"text", *layers.TEXT}
    assert plan["hook"]["style"] in planner.STYLES and plan["hook"]["pos"] in ("top", "center", "bottom")
    assert plan["grade"] in planner.GRADES and 0 <= plan["amount"] <= 1
    assert plan["flash"] is False                        # only for plans from before 1.1


def starts_of(plan):
    """The beat every part starts on, and the end."""
    return np.cumsum([0] + [s["beats"] for s in plan["sections"]]).tolist()


def drop_beat(plan):
    """The beat of the video that the drop is on, or None."""
    return None if plan["drop_frame"] is None else round(plan["drop_frame"] / FPS * plan["bpm"] / 60)


def check_parts(plan, by_hand=False):
    """The parts cover the video in whole beats, start with a cut, and have as many pictures as their level says."""
    places, starts, drop = beat_places(plan), starts_of(plan), drop_beat(plan)
    assert abs(starts[-1] - .5 - places[-1]) <= .61
    for k, (s, a, z) in enumerate(zip(plan["sections"], starts, starts[1:])):
        assert set(s) == {"beats", "level", "auto", "own", "name"} and type(s["beats"]) is int and s["beats"] >= 1
        assert s["level"] in range(5) and (s["own"] or s["level"] == s["auto"])
        assert s["name"] == ("" if drop is None else "Drop" if a == drop else "Build-up" if z <= drop else "")
        if by_hand or plan["flow"] == planner.ONE:
            continue
        # By itself: on the bar lines, a bar or more, and neighbours differ. The drop always starts one.
        last = k == len(plan["sections"]) - 1
        assert a % 4 == 0 and (z - a >= 4 or last and z - a >= 3) and a in places
        assert last or z == drop or s["level"] != plan["sections"][k + 1]["level"]
        assert drop is None or drop in starts
        if not (plan["flow"] == "runup" and z <= (drop or 0)):       # that one gets quicker inside the part
            low, high = (n * (min(z, places[-1]) - a) / 8 for n in PICTURES[s["level"]])
            inside = [k for k, b in enumerate(places[:-1]) if a <= b < z]
            seen = sum(k == inside[0] or not same_picture(plan, k) for k in inside)
            low -= 1.5 + (last and s["beats"] < 8)       # the last picture may stay a little
            assert low <= len(inside) and seen <= high + 1, (plan["flow"], s, [plan["segments"][k]["beats"] for k in inside])


def check_transitions(plan):
    segments, places = plan["segments"], beat_places(plan)
    assert segments[0]["into"] == {"type": "cut", "frames": 0}
    for before, s in zip(segments, segments[1:]):
        kind, n = s["into"]["type"], s["into"]["frames"]
        assert kind in plan["transitions"]
        if kind == "cut":
            assert n == 0
        elif kind in ("fade", "whip"):                   # half of it before the cut and half after, inside both pictures
            assert n >= 2 and n % 2 == 0 and n <= before["frames"] and n <= s["frames"]
        else:
            assert 1 <= n <= s["frames"]
    flashes = [b for b, s in zip(places, segments) if s["into"]["type"] == "flash"]
    assert all(z - y >= 4 for y, z in zip(flashes, flashes[1:])), "flashes this close make people ill"


def same_picture(plan, k):
    """Is segment k the same picture as the one before it: a stutter, or the frame standing still?"""
    s, before = plan["segments"][k], plan["segments"][k - 1]
    return "still" in s or (s["clip_id"], s["src_start"]) == (before["clip_id"], before["src_start"])


def beat_places(plan):
    """The beat every picture starts on, and the end."""
    return np.cumsum([0] + [s["beats"] for s in plan["segments"]]).tolist()


def over_the_drop(plan):
    """The number of the shot on the drop when it shows the same clip as the shot before it, and less than a second away: then
    nobody sees that anything changes."""
    i, segments = cut_frames(plan).index(plan["drop_frame"]) if plan["drop_frame"] else 0, plan["segments"]
    if not i or segments[i]["clip_id"] != segments[i - 1]["clip_id"]:
        return 0
    before, now = segments[i - 1], segments[i]
    apart = max(now["src_start"] - before["src_start"] - (0 if before.get("still") else before["frames"] / FPS), before["src_start"] - now["src_start"] - now["frames"] / FPS)
    return i if apart < .99 else 0


def cut_frames(plan):
    return np.cumsum([0] + [s["frames"] for s in plan["segments"]]).tolist()


# ---------------------------------------------------------------- windows

def test_windows_are_on_bars_and_inside_the_song():
    a = song()
    for seconds in (5, 15, 40):
        found = planner.windows(a, seconds)
        bars = seconds / (4 * a["beat"])
        assert len(found) == math.floor((a["duration"] - a["first_downbeat"] - seconds) / (4 * a["beat"])) + 1
        assert [w["score"] for w in found] == sorted((w["score"] for w in found), reverse=True)
        for w in found:
            assert set(w) == {"start", "start_bar", "frames", "bars", "kind", "drop_bar", "before", "after", "score"}
            n = (w["start"] - a["first_downbeat"]) / (4 * a["beat"])
            assert abs(n - round(n)) < 1e-9 and w["frames"] == seconds * FPS and w["start"] + seconds <= a["duration"]
            inside = [d for d in (32, 96) if round(n) <= d < round(n) + bars]
            assert (w["drop_bar"] is None) == (not inside) and (w["kind"] == "drop") == bool(inside)
            if inside:
                assert round(n) + w["drop_bar"] in inside
                assert sum(beats for beats, _ in w["before"]) == 4 * w["drop_bar"]
        assert found[0]["kind"] == "drop" and found[0]["drop_bar"] == {5: 2, 15: 4, 40: 8}[seconds]   # a build first, then the drop
    kinds = {w["kind"] for w in planner.windows(lively(), 11.04)}
    assert kinds == {"drop", "build", "loud", "quiet"}


@pytest.mark.parametrize("bpm", [174., 172.5, 87., 40., 300.])
def test_a_loop_of_exactly_eight_bars_is_enough(bpm):
    """A song that is shorter than the video should be gives what it has."""
    a = song(bpm=bpm, seconds=32 * 60 / bpm, first=0., drops=())
    plan, = batch(a, count=1, seconds=60)
    check(plan, a, TWELVE)
    assert plan["start_bar"] == 0 and plan["frames"] == int(a["duration"] * FPS + 1e-6) and plan["bars"] == 8
    assert len(planner.windows(a, 60)) == 1 and planner.describe(plan, a)["most_seconds"] == math.floor(10 * a["duration"]) / 10


def test_too_short_silent_or_without_clips_is_said_in_plain_words():
    with pytest.raises(planner.PlanError, match="too short.*5 seconds"):
        batch(song(seconds=5., drops=()))
    with pytest.raises(planner.PlanError, match="silent"):
        batch({**song(), "energy": [0.] * song()["bars"]})
    with pytest.raises(planner.PlanError, match="Add some clips"):
        batch(song(), lengths=[])
    with pytest.raises(planner.PlanError, match="Add some clips"):
        batch(song(), lengths=[0, .01])


# ---------------------------------------------------------------- cuts

@pytest.mark.parametrize("bpm", [174., 173.7, 175.25, 140., 90.])
def test_every_cut_is_within_half_a_frame_of_its_beat(bpm):
    a, halves = lively(bpm), 0
    for pace in ("auto", "calm", "hard"):
        for p in batch(a, seed=3, pace=pace):
            check(p, a, TWELVE)                          # looks at every cut
            halves += sum(b % 1 == .5 for b in beat_places(p))
    assert halves > 200                                  # and many of them fall between two beats


def test_the_parts_are_the_parts_of_the_song():
    """"Your speeds aren't matching up to the song sections." """
    a, seen, later = lively(), {}, 0
    kinds = ["pad" if kind == "intro" else kind for kind in a["kinds"]]      # the same to the ear
    changes = {b for b in range(1, len(kinds)) if kinds[b] != kinds[b - 1]}
    # A build creeps in: its first bar may still go with what was before it.
    creeping = {b for b in changes if kinds[b] == "build"}
    changes |= {b + 1 for b in creeping}
    for seed in range(3):
        for seconds in (15, 30, 60):
            for p in anywhere(a, seed=seed, seconds=seconds):
                for s, at in zip(p["sections"], starts_of(p)):
                    first = p["start_bar"] + at // 4
                    last = p["start_bar"] + int(beat_places(p)[-1] / 4)            # not the piece of a bar at the end
                    bars = range(first, max(first + 1, min(first + s["beats"] // 4, last)))
                    here = {kinds[b] for b in bars if b not in creeping} or {"build"}
                    assert s["auto"] == s["level"] and not s["own"]
                    # The first picture never stands for two bars, so a calm part and a build are one there.
                    assert len(here) == 1 or at == 0 and here == {"pad", "build"}, (here, at)
                    assert at in (0, drop_beat(p)) or first in changes
                    if at:
                        later += 1
                        seen.setdefault(here.pop(), set()).add(s["level"])
    assert seen == {"pad": {0}, "build": {1}, "half": {2}, "drop": {3}, "wild": {4}} and later > 300


def test_a_stop_and_a_fill_before_the_drop_are_parts():
    parts = [("intro", 12), ("half", 7), ("pad", 1), ("drop", 16), ("pad", 8), ("half", 7), ("wild", 1), ("drop", 9),
             ("pad", 2), ("drop", 13)]
    a = lively(parts=parts)
    a["drops"] = [a["first_downbeat"] + b * 4 * a["beat"] for b in (20, 52)]
    a["energy"] = [.25 if PULSE[kind] < .1 else 1. for kind in a["kinds"]]
    found = [(z - y, level) for y, z, _, level in planner._song_parts(a)]
    assert found == [(12, 0), (7, 2), (1, 0), (16, 3), (8, 0), (7, 2), (1, 3), (9, 3), (2, 0), (13, 3)]
    seen = set()
    for p in batch(a, seconds=20):
        check(p, a, TWELVE)
        seen.add(tuple(s["level"] for s in p["sections"]))
    # The stop holds its breath, the fill goes for it, and the hole in the middle of the drop is there too.
    assert {s[:3] for s in seen} == {(2, 0, 3), (2, 3, 3)} and any(0 in s[3:] for s in seen)


def test_the_parts_survive_a_real_recording():
    """No two bars of a real song are equal. That must not make parts out of nothing, or move their edges."""
    a, dice = lively(), np.random.default_rng(5)
    clean, starts = planner._song_parts(a), {32, 88}
    bar = ((np.arange(len(a["pulse"])) + .5) / 20 - a["first_downbeat"]) / (4 * a["beat"])
    for _ in range(20):
        per_bar, per_beat = dice.normal(1, .06, a["bars"] + 9), dice.normal(1, .1, 4 * a["bars"] + 36)
        noisy = {**a, "pulse": np.clip(np.array(a["pulse"]) * per_bar[bar.astype(int)] * per_beat[(4 * bar).astype(int)], 0, 1).tolist()}
        found = planner._song_parts(noisy)
        assert len(found) <= len(clean) + 3 and starts <= {y for y, *_ in found}
        same = sum(level == m for y, z, _, level in found for v, w, _, m in clean for b in range(max(y, v), min(z, w)))
        assert same >= .9 * a["bars"], (same, found)


def test_calm_and_busy_parts_of_a_video_differ_clearly():
    """In every single video the drop has a lot more pictures than what comes before it."""
    usual = many(lively()) + many(song()) + many(lively(), seconds=30)
    for p in usual + many(lively(), pace="calm") + many(lively(), pace="hard"):
        drop, places = drop_beat(p), beat_places(p)
        build = drop / 2 if p["flow"] == "runup" else drop               # that one gets quicker and quicker up to the drop
        new = [b for k, b in enumerate(places[:-1]) if not k or not same_picture(p, k)]
        slow, fast = sum(b < build for b in new) / build, sum(b >= drop for b in new) / (places[-1] - drop)
        assert fast > (1.3 if p["pace"] == "auto" else 1.1) * slow, (p["flow"], slow, fast)
        assert max(s["level"] for s in p["sections"] if s["name"] == "Build-up") <= next(
            s["level"] for s in p["sections"] if s["name"] == "Drop")


def levels(plan):
    """The level of every beat."""
    return [s["level"] for s in plan["sections"] for _ in range(s["beats"])]


def test_the_pace_moves_everything_one_step():
    a = lively()
    auto, calm, hard = (batch(a, pace=pace, seconds=30) for pace in ("auto", "calm", "hard"))
    for p, c, h in zip(auto, calm, hard):
        assert p["start"] == c["start"] == h["start"] and p["flow"] == c["flow"] == h["flow"]
        for s, t, u in zip(levels(p), levels(c), levels(h), strict=True):
            assert t == max(0, s - 1) and u == min(4, s + 1)
    pictures = [sum(len(p["segments"]) for p in plans) for plans in (calm, auto, hard)]
    assert 1.3 * pictures[0] < pictures[1] and 1.2 * pictures[1] < pictures[2]
    assert batch(a, pace="nonsense", seconds=30) == auto


def test_a_song_from_before_1_1_goes_by_its_loudness():
    a = {k: v for k, v in lively().items() if k != "pulse"}
    a["energy"] = [{"pad": .2, "intro": .2, "build": .3}.get(kind, 1.) for kind in a["kinds"]]
    for p in batch(a):
        check(p, a, TWELVE)
        assert [s["level"] for s in p["sections"]] == [1, 3]


# ---------------------------------------------------------------- the shapes

def two_bars(plan):
    """The pictures of every two bars, counted from the drop."""
    out, zero = {}, drop_beat(plan) or 0
    for b, s in zip(beat_places(plan), plan["segments"]):
        out.setdefault((b - zero) // 8, []).append(s)
    return list(out.values())


def before_the_drop(plan):
    return plan["segments"][:cut_frames(plan).index(plan["drop_frame"])]


def lengths_of(plan):
    return [s["beats"] for s in plan["segments"]]


def rows(plan, *pattern):
    """How often these lengths come one after another."""
    b, n = lengths_of(plan), len(pattern)
    return sum(b[i:i + n] == list(pattern) for i in range(len(b)))


def runs_faster(plan):
    b = [s["beats"] for s in before_the_drop(plan)]
    return b[0] >= 2 and b[-1] == .5 and b == sorted(b, reverse=True) and np.mean(b[:len(b) // 2]) > 2 * np.mean(b[len(b) // 2:])


def one_clip_at_a_time(plan):
    """Two bars, one clip. A last picture that leads back to the start makes it two."""
    return all(len({s["clip_id"] for s in pictures}) <= 2 for pictures in two_bars(plan))


def in_turns(plan):
    """How often a change of clip goes back to the clip before the last one."""
    ids = [s["clip_id"] for s in plan["segments"]]
    ids = [x for x, y in zip(ids, [None] + ids) if x != y]
    return np.mean([x == z for x, z in zip(ids, ids[2:])])


def held_then_quick(plan):
    b = lengths_of(plan)
    return any(x >= 3 and y <= 1 and z <= 1 for x, y, z in zip(b, b[1:], b[2:]))


# What somebody would say about each of them.
LOOKS_LIKE = {
    "straight": lambda p: p["drop_frame"] == 0 or p["drop_frame"] is None and p["sections"][0]["level"] >= 3,
    "answer": lambda p: in_turns(p) > .5,
    "runup": runs_faster,
    "drums": lambda p: rows(p, 1, 1.5, .5, 1) + rows(p, 1, .5, 1, .5) + rows(p, 2.5, 1.5) >= 2,
    "breakdown": lambda p: len(before_the_drop(p)) <= .4 * sum(b["beats"] for b in before_the_drop(p)),
    "threes": lambda p: rows(p, .5, .5, .5, 2.5) + rows(p, .5, .5, .5, 1.5) + rows(p, 1, 1, 1, 2) + rows(p, 1, 1, 1, 5)
    + rows(p, 5, 1, 1, 1) >= 1,
    "freeze": lambda p: before_the_drop(p)[-1].get("still") and before_the_drop(p)[-1]["beats"] == 1,
    "jump": one_clip_at_a_time,
    "quick": lambda p: 1 <= beat_places(p)[len(before_the_drop(p))] / 4 <= 3,
    "hold": held_then_quick,
    "swing": lambda p: lengths_of(p).count(1.5) + lengths_of(p).count(3) >= 3,
    "stutter": lambda p: sum(same_picture(p, k) for k in range(1, len(p["segments"]))) >= 4,
    "drift": lambda p: np.mean(lengths_of(p)) >= 2.5 and max(s["level"] for s in p["sections"]) <= 2,
}


def test_every_shape_looks_like_its_name():
    a, seen = lively(), {}
    for seed in range(8):
        for p in anywhere(a, [30] * 40, seed=seed) + batch(a, [30] * 40, seed=seed):
            if beat_places(p)[-1] - (drop_beat(p) or 0) >= 8:            # by hand the drop can be on the last few beats
                seen.setdefault(p["flow"], []).append(p)
    assert set(seen) == set(planner.FLOWS) == set(LOOKS_LIKE)
    for flow, plans in seen.items():
        assert len(plans) >= 5 and all(LOOKS_LIKE[flow](p) for p in plans), flow
    # And no other shape looks the same: that is what made every video feel like the last one.
    others = [p for seed in range(8) for p in batch(a, [30] * 40, seed=seed)]
    assert not any(LOOKS_LIKE["freeze"](p) for p in others if p["flow"] != "freeze")
    assert not any(LOOKS_LIKE["answer"](p) for p in others if p["flow"] != "answer")
    # Twelve clips for a month run dry now and then. The shapes that live from staying in a clip survive that.
    plans = [p for seed in range(8) for p in anywhere(a, [10] * 12, seed=seed) if p["flow"] in ("jump", "answer")]
    assert np.mean([LOOKS_LIKE[p["flow"]](p) for p in plans]) > .92


def test_the_quick_pictures_are_where_the_track_is_busier():
    """Also inside two bars: every other bar of the drums has fills here, and that is where the short pictures go."""
    a, mean = lively(), {}
    for odd in (0, 1):
        v = np.array(a["pulse"])
        bar = ((np.arange(len(v)) + .5) / 20 - a["first_downbeat"]) / (4 * a["beat"]) // 1 % 2
        b = {**a, "pulse": np.where((v > .7) & (bar != odd), .6, v).tolist()}
        for p in anywhere(b) + anywhere(b, seed=2):
            check(p, b, TWELVE)
            for at, s in zip(beat_places(p), p["segments"]):
                if levels(p)[int(at)] >= 3 and 0 < at < 4 * p["bars"] - 8:
                    mean.setdefault((at + 4 * p["start_bar"]) // 4 % 2 == odd, []).append(s["beats"])
    assert np.mean(mean[True]) < .95 * np.mean(mean[False])


def test_the_pattern_changes_within_a_video():
    """Not the same few lengths over and over: the speeds go up and down, and so does the way they are cut."""
    a = lively()
    for p in batch(a, seed=5) + batch(a, seed=5, seconds=30):
        assert len({tuple(s["beats"] for s in pictures) for pictures in two_bars(p)}) >= (5 if p["seconds"] > 15 else 3)
    ends = {tuple(lengths_of(p)[-3:]) for p in batch(a, seed=5)}
    assert len(ends) >= 6


def test_the_end_can_run_into_the_start():
    """Shorts and Reels start over by themselves, so some videos end where they began."""
    ends = [(p["segments"][0], p["segments"][-1]) for seed in range(3) for p in batch(lively(), [30] * 60, seed=seed)]
    assert sum(a["clip_id"] == z["clip_id"] and abs(z["src_start"] + z["frames"] / FPS - a["src_start"]) < .05
               for a, z in ends) >= 6


def test_transitions_fit_the_moment():
    a, seen, plain, fast = lively(), {}, 0, 0
    for seed in range(4):
        for p in batch(a, seed=seed):
            for k, (at, b, s) in enumerate(zip(cut_frames(p), beat_places(p), p["segments"])):
                level, kind = levels(p)[int(b)], s["into"]["type"]
                seen.setdefault(kind, []).append(level)
                assert kind != "fade" or level <= 1 and s["into"]["frames"] >= 8
                assert kind not in ("flash", "glitch", "shake") or level >= 2 or at == p["drop_frame"]
                if k and same_picture(p, k):
                    assert kind == "cut"
                if level >= 3 and at != p["drop_frame"]:
                    plain, fast = plain + (kind == "cut"), fast + 1
    assert set(seen) == set(planner.TRANSITIONS) and min(map(len, seen.values())) >= 20
    assert plain / fast > .75                            # or nothing would stand out


def test_only_the_transitions_that_were_ticked():
    a = lively()
    for ticked in ([], ["cut"], ["fade"], ["flash"], ["whip", "zoom"]):
        plans = batch(a, count=14, transitions=ticked)
        for p in plans:
            check(p, a, TWELVE)
            assert p["transitions"] == [t for t in planner.TRANSITIONS if t in {"cut", *ticked}]
        assert {s["into"]["type"] for p in plans for s in p["segments"]} == {"cut", *ticked}
        # Which cuts there are has nothing to do with it.
        assert [cut_frames(p) for p in plans] == [cut_frames(p) for p in batch(a, count=14)]


def test_videos_made_one_at_a_time_differ_from_each_other():
    """The complaint about 1.0: every video had the best part of the song and the same shape."""
    a, made = lively(), []
    for seed in range(12):
        p, = batch(a, count=1, seed=seed, before=[planner.facts(q) for q in made])
        check(p, a, TWELVE)
        made.insert(0, p)
    # Two drops, and 3, 4 or 5 bars before them: every way to build up gets its turn.
    assert len({p["flow"] for p in made}) >= 9 and len({p["start_bar"] for p in made}) == 6
    assert all(p["drop_frame"] for p in made)            # somebody who makes one now and then never gets one without a build
    for p, q in zip(made, made[1:]):
        assert p["flow"] != q["flow"] and p["start"] != q["start"]
        assert p["hook"]["style"] != q["hook"]["style"] and p["cover"]["layout"] != q["cover"]["layout"] and p["grade"] != q["grade"]
    assert len({(p["hook"]["style"], p["cover"]["layout"], p["grade"]) for p in made}) == 12
    # Neighbours do not lean on the same transition, only a fade may come back: calm parts have nothing else.
    main = [set(planner.facts(p)["main"]) for p in made]
    assert sum(bool(x & y) for x, y in zip(main, main[1:])) <= 3


def test_what_before_knows_may_be_little():
    a = lively()
    odd = [{"start": 40.}, {}, {"start": None, "bars": 8}, {"start": 44.2, "bars": 8, "flow": None}, {"start": 9., "bars": 99, "flow": "old"}]
    p, = batch(a, count=1, before=odd)
    check(p, a, TWELVE)
    q, = batch(a, count=1, before=None)
    check(q, a, TWELVE)


# ---------------------------------------------------------------- batches

@pytest.mark.parametrize("lengths", [TWELVE, [20], [1.0], [.3], [10] * 40], ids=["12 clips", "1 clip", "1 s clip", "tiny clip", "40 clips"])
def test_a_month_of_videos(lengths):
    a = song()
    plans = batch(a, lengths)
    assert len(plans) == 28
    for p in plans:
        check(p, a, lengths)
    assert {(p["seconds"], p["frames"], p["bars"]) for p in plans} == {(15, 450, 11)}    # 15 seconds, exactly
    assert plans[0]["kind"] == "drop" and sum(p["kind"] == "drop" for p in plans) >= 10
    assert len({p["flow"] for p in plans}) >= 8
    assert plans == batch(a, lengths) == batch(a, lengths, seed=1)
    assert plans != batch(a, lengths, seed=2)


@pytest.mark.parametrize("count", [1, 2, 5, 7, 14, 30])
def test_any_number_of_days(count):
    a = lively()
    plans = batch(a, [5, 8, 6], count=count)
    assert len(plans) == count and len({p["flow"] for p in plans}) >= min(count, 8)
    for p in plans:
        check(p, a, [5, 8, 6])


def test_neighbours_never_look_alike():
    for seed in range(5):
        plans = batch(song(), seed=seed)
        for p, q in zip(plans, plans[1:]):
            assert p["flow"] != q["flow"] and p["start"] != q["start"]
            assert p["hook"]["style"] != q["hook"]["style"]
            assert p["cover"]["layout"] != q["cover"]["layout"] and p["grade"] != q["grade"]
            assert p["segments"][0]["clip_id"] != q["segments"][0]["clip_id"]
        for three in zip(plans, plans[1:], plans[2:]):   # most people make three at a time
            assert len({p["flow"] for p in three}) == len({p["hook"]["style"] for p in three}) == 3
            assert len({p["cover"]["layout"] for p in three}) == 3
        assert len({(p["hook"]["style"], p["cover"]["layout"], p["grade"]) for p in plans}) == 28
        # Six places to start from make a month. Hardly ever is one of them cut in the same shape again.
        assert len({p["start"] for p in plans}) == 6 and len({(p["start"], p["flow"]) for p in plans}) >= 26


def test_a_build_first_then_the_drop():
    """Somebody made three videos, and the first one played the drop right away. Now every single one builds up first."""
    waits = Counter()
    for a in (song(), lively(), song(bpm=140.), lively(bpm=172.5)):
        for seconds in (10, 15, 24, 45, 60):
            for seed in range(3):
                for p in batch(a, seed=seed, count=7, seconds=seconds):
                    first, wait = p["sections"][0], p["drop_frame"] / FPS / a["beat"] / 4
                    assert first["name"] == "Build-up" and wait >= .99 and p["drop_frame"] / p["frames"] <= 2 / 3
                    waits[seconds, round(wait)] += 1
        assert all(p["drop_frame"] for p in batch(a, [30] * 40, count=30))      # and in a month of them too
    short = [waits[15, n] for n in (3, 4, 5)]
    assert sum(short) == 84 and short[1] == max(short) and min(short) > 0       # 3 to 5 bars, 4 most often
    assert {n for s, n in waits if s in (45, 60)} == {8}                        # and a long one gets a whole build


@pytest.mark.parametrize("bars, drop, seconds", [(32, 24, 30), (28, 24, 15), (28, 24, 30), (56, 40, 60), (96, 88, 60)])
def test_a_drop_near_the_end_of_the_song(bars, drop, seconds):
    """There is no room for the usual build and the rest of the video after it. Then the wait is longer: a video that is over
    just before the drop is the worst of all."""
    a = song(seconds=.417 + bars * 240 / 174 + .1, drops=(drop,))
    last = planner.windows(a, seconds)[0]["bars"]
    for p in batch(a, count=7, seconds=seconds):
        check(p, a, TWELVE)
        assert p["drop_frame"] and last - drop_beat(p) / 4 >= 3


STOPS = [("intro", 16), ("build", 8), ("drop", 16), ("pad", 2), ("drop", 16), ("pad", 16), ("build", 8), ("drop", 18)]


def with_drops(a, *bars, **more):
    """The same song with its drops in other places."""
    return {**a, "drops": [a["first_downbeat"] + b * 4 * a["beat"] for b in bars],
            "energy": [.25 if kind == "build" or PULSE[kind] < .1 else 1. for kind in a["kinds"]], **more}


@pytest.mark.parametrize("noted", [False, True])
def test_a_stop_inside_a_drop_is_nothing_to_wait_for(noted):
    """Somebody got a video that started half way through a drop. In songs from before 1.5 such a stop is in the list of drops, and
    nothing is noted about bass and drums. Many videos later the good places are taken again, and never the stop."""
    a = with_drops(lively(parts=STOPS), 24, 42, 82)
    if noted:
        a["full"] = [[a["first_downbeat"] + b * 4 * a["beat"] for b in part] for part in ((24, 40), (42, 58), (82, 100))]
    for seconds in (8, 15, 30):
        made = []
        for seed in range(20):
            made += batch(a, count=1, seed=seed, seconds=seconds, before=[planner.facts(p) for p in made[::-1]])
        found = Counter((p["start_bar"], drop_beat(p) // 4) for p in made)
        assert {start + wait for start, wait in found} == {24, 82}
        assert {wait for _, wait in found} == {8: {2}, 15: {3, 4, 5}, 30: {8}}[seconds] and min(found.values()) >= 2


def test_the_drop_somebody_pointed_at_is_one():
    """Whatever it sounds like: here in the middle of a drop, and after a stop of two bars. The others still have to be real."""
    a = lively(parts=STOPS)
    for mine, waits in ((50, {3, 4, 5}), (42, {2})):     # two bars of stop before it are as good as it gets there
        found = {(p["start_bar"] + drop_beat(p) // 4, drop_beat(p) // 4) for p in batch(with_drops(a, mine, 82), count=14)}
        assert found == {(mine, n) for n in waits} | {(82, n) for n in (3, 4, 5)}
    # Not sure of it: then it is only a guess.
    assert {p["start_bar"] + drop_beat(p) // 4 for p in batch(with_drops(a, 50, 82, drop_ok=False), count=14)} == {82}


def test_a_short_drop_only_counts_when_somebody_put_it_there():
    """Four bars and then calm again are not what people wait for, when there is a longer one. But whoever points at it means it."""
    a = lively(parts=[("intro", 16), ("build", 8), ("drop", 4), ("pad", 12), ("build", 8), ("drop", 32)])
    for mine, drops in ((False, {48}), (True, {24, 48})):
        for seconds in (15, 30):
            plans = batch(with_drops(a, 24, 48, by_hand=mine), count=8, seconds=seconds)
            assert {p["start_bar"] + drop_beat(p) // 4 for p in plans} == drops


def test_a_song_without_a_real_drop_still_builds_up_to_the_best_it_has():
    a = with_drops(lively(parts=[("intro", 2), ("drop", 16), ("pad", 2), ("drop", 16), ("pad", 3), ("drop", 24)]), 20, 39)
    assert {(p["start_bar"], drop_beat(p) // 4) for p in batch(a, count=14)} <= {(18, 2), (36, 3), (37, 2)}
    # Not even that: one bar without drums, or none at all.
    for parts, drops in (([("drop", 20), ("pad", 1), ("drop", 40)], (21,)), ([("drop", 60)], (30,)), ([("drop", 60)], ())):
        for p in batch(with_drops(lively(parts=parts), *drops), count=7):
            assert not drops or p["drop_frame"] and p["start_bar"] + drop_beat(p) // 4 == drops[0]


def test_no_video_starts_in_a_hole():
    """Two bars of silence before the drop: somebody who sees the video first hears nothing for three seconds."""
    a = lively(parts=[("intro", 16), ("build", 8), ("pad", 2), ("drop", 32), ("pad", 8), ("build", 8), ("drop", 16)])
    a["drops"] = [a["first_downbeat"] + b * 4 * a["beat"] for b in (26, 74)]
    at = [(k / 10 - a["first_downbeat"]) / (4 * a["beat"]) for k in range(int(a["duration"] * 10))]
    a["level"] = [.004 if 24.2 < b < 26 else .5 for b in at]             # the last snare rings on for a moment
    for seconds in (8, 15):
        plans = batch(a, count=9, seconds=seconds)
        assert {p["start_bar"] for p in plans} & {21, 22, 23, 72} and all(p["drop_frame"] and p["start_bar"] != 24 for p in plans)


@pytest.mark.parametrize("seconds, starts", [(15, {21, 22, 23, 61, 62, 63}), (30, {19, 59}), (60, {19, 59})])
def test_no_long_video_starts_in_a_hole(seconds, starts):
    """Long ones start 8 bars before the drop, and there the song holds its breath, both times: then one bar later."""
    a = with_drops(lively(parts=[("intro", 18), ("build", 8), ("drop", 32), ("build", 8), ("drop", 44)]), 26, 66)
    at = [(k / 10 - a["first_downbeat"]) / (4 * a["beat"]) for k in range(int(a["duration"] * 10))]
    a["level"] = [.004 if 18 < b < 19 or 58 < b < 59 else .5 for b in at]
    assert {p["start_bar"] for p in batch(a, count=14, seconds=seconds)} == starts


def test_a_stutter_never_gets_a_whip():
    for seed in range(14):
        for p in batch(song(), seed=seed):
            assert all(p["segments"][k]["into"]["type"] == "cut" for k in range(1, len(p["segments"])) if same_picture(p, k))


def test_no_video_opens_white():
    """Instagram takes the first frame as the cover of the Reel, and that cannot be changed later."""
    a = song()
    plans = [p for seed in range(5) for p in batch(a, seed=seed, transitions=["flash"])]
    straight_in = [change(p, a, start_bar=32) for p in plans[:12]]      # by hand
    assert all(p["drop_frame"] == 0 for p in straight_in)
    assert all(p["segments"][0]["into"]["type"] == "cut" for p in plans + straight_in)
    later = [p["segments"][cut_frames(p).index(p["drop_frame"])] for p in plans if p["drop_frame"]]
    assert len(later) > 40 and all(s["into"]["type"] == "flash" for s in later)  # later drops still flash


@pytest.mark.parametrize("lengths", [[4, 4], [30, 3], [4, 4, 4], [5, 4, 6, 4], [2, 40, 2]])
def test_a_few_clips_still_change_on_the_drop(lengths):
    a, drops = lively(), 0
    for seed in range(40):
        for p in batch(a, lengths, 6, seed):
            check(p, a, lengths)
            drops += bool(p["drop_frame"])
    assert drops > 60


def many(a, **options):
    """Videos of every kind: batches, and ones made for people who write "wait for it"."""
    return [p for seed in range(4) for p in batch(a, seed=seed, **options)] + batch(a, count=12, hooks=["wait for it"] * 12)


def test_the_artwork_never_hides_the_drop():
    """At least half of what comes after the drop is pictures, also when somebody changes the video afterwards."""
    a, seen = lively(), Counter()
    for p in many(a) + many(a, seconds=30):
        for q in (p, change(p, a, seconds=10 if p["seconds"] > 10 else 20), change(p, a, start_bar=p["start_bar"] - 1)):
            if q["drop_frame"] is not None:
                beat, start = a["beat"] * FPS, q["cover"]["from"]
                seen[q["cover"]["layout"]] += 1
                assert start - q["drop_frame"] >= (q["frames"] - q["drop_frame"]) / 2 - 2 * beat
                assert .55 * q["frames"] <= start <= q["frames"] - 2 * beat and q["cover"]["to"] is None
    assert set(seen) == set(planner.COVERS) and min(seen.values()) > 50


def test_artwork_only_where_it_was_asked_for():
    a = lively()
    assert all(p["cover"]["layout"] != "none" and not p["cover"]["mixed"] for p in batch(a))        # near the end is how it starts out
    for over in (True, False):
        for mixed in (True, False):
            for p in batch(a, seed=4, art={"over": over, "mixed": mixed}) + batch(a, count=3, seconds=6, art={"over": over, "mixed": mixed}):
                check(p, a, TWELVE)
                assert (p["cover"]["layout"] != "none") == over and p["cover"]["mixed"] == mixed
                assert any(s["clip_id"] == "artwork" for s in p["segments"]) == mixed


def test_the_artwork_between_the_clips():
    """A picture here and there, for a beat or two where the drop plays, and never two in a row."""
    a = lively()
    for p in batch(a, seed=2, art={"mixed": True}) + batch(a, seed=2, seconds=40, art={"over": False, "mixed": True}):
        art = [k for k, s in enumerate(p["segments"]) if s["clip_id"] == "artwork"]
        assert 0 not in art
        new = [k for k in range(len(p["segments"])) if not k or not same_picture(p, k)]
        long = [k for k in new if p["segments"][k]["beats"] >= 1]        # never for the blink of an eye
        assert art and set(art) <= set(long)
        for j, k in zip(art, art[1:]):
            assert sum(j < i < k for i in new) >= 2 and sum(j < i < k for i in long) <= 9
        assert p["drop_frame"] not in [cut_frames(p)[k] for k in art]    # that is the moment for the best clip
        over = p["cover"]["from"] if p["cover"]["layout"] != "none" else p["frames"]
        assert all(cut_frames(p)[k] < over for k in art)                 # it is on the screen from there on anyway


def test_the_first_hit_is_the_drop():
    """Nothing flashes, breaks or shakes in the build. The drop does something, whatever came before it."""
    a, landed = lively(), 0
    for p in many(a, pace="hard"):
        drop = p["drop_frame"] or 0
        kinds = {at: s["into"]["type"] for at, s in zip(cut_frames(p), p["segments"])}
        assert not {kind for at, kind in kinds.items() if at < drop} & {"flash", "glitch", "shake"}
        assert not drop or kinds[drop] != "cut"
        landed += bool(drop)
    assert landed > 40


def test_no_blinks():
    """One or two pictures of half a beat between longer ones: that is a jump inside a clip, not another clip for five
    frames. And the last clip of a video is there for a beat at least."""
    a, seen = lively(), 0
    for p in many(a):
        beats, ids = [s["beats"] for s in p["segments"]], [s["clip_id"] for s in p["segments"]]
        places = beat_places(p)
        for k in range(1, len(beats)):
            z = next((i for i in range(k, len(beats)) if beats[i] > .5 or places[i] % 8 == 0), len(beats))
            if beats[k] <= .5 and (beats[k - 1] > .5 or places[k] % 8 == 0) and z - k < 3:
                if z - k == 2 or places[k] % 8:
                    seen += 1
                    assert len(set(ids[k:z] + (ids[k - 1:k] if z - k == 1 else []))) == 1
        assert beats[-1] >= 1 or beats[-2:] == [.5] * 2 and ids[-2] == ids[-1]
    assert seen > 100


def test_a_clip_never_fades_into_itself():
    """A face that fades into the same face has two heads for a moment."""
    a, fades = lively(), 0
    for lengths in ([30], [30, 20], TWELVE):
        for seed in range(3):
            for p in batch(a, lengths, seed=seed):
                for q in (p, change(p, a, lengths, transitions=["fade", "zoom"])):
                    for before, s in zip(q["segments"], q["segments"][1:]):
                        fades += s["into"]["type"] == "fade"
                        assert s["into"]["type"] != "fade" or before["clip_id"] != s["clip_id"]
    assert fades > 50


def test_quick_ones_are_one_answer():
    """Two clips that take turns: three quick pictures and a long one are a question and an answer, not four."""
    turns = [p for seed in range(8) for p in batch(lively(), seed=seed, pace="hard") if p["flow"] == "answer"]
    runs = 0
    for p in turns:
        s = p["segments"]
        for w, x, y, z in zip(s, s[1:], s[2:], s[3:]):
            if [w["beats"], x["beats"], y["beats"]] == [.5] * 3 and z["beats"] == 1.5:
                runs += w["clip_id"] == x["clip_id"] == y["clip_id"] != z["clip_id"]
    assert len(turns) > 8 and runs > 8


def test_words_leave_the_faces_alone():
    """Faces are in the middle, so nobody gets words there who did not ask for it. Not the very big ones either."""
    plans = many(song())
    hooks = [p["hook"] for p in plans]
    assert {h["pos"] for h in hooks} == {"top"} and {h["style"] for h in hooks} == set(planner.STYLES)
    assert all({k: h[k] for k in layers.TEXT} == {**layers.TEXT, "style": h["style"], "to": h["to"]} for h in hooks)       # nothing moved
    assert all(p["hook"]["to"] is None or p["cover"]["layout"] in planner.BIG and p["hook"]["style"] == "big_center"
               and p["hook"]["to"] == p["cover"]["from"] for p in plans)                                    # two very big lines reach the artwork


def test_flashes_stay_special():
    """One in four bars at most, where a phrase starts."""
    seen = 0
    for p in many(lively(), pace="hard") + many(lively(), transitions=["flash"]):
        at = [round(b) for b, s in zip(beat_places(p), p["segments"]) if s["into"]["type"] == "flash"]
        seen += len(at)
        assert all(b - a >= 16 for a, b in zip(at, at[1:]))
    assert seen > 100


def test_footage_is_not_reused_before_it_runs_out():
    """Whatever is shown twice, by two videos or by one: nothing as long as it was left that nobody saw."""
    lengths = [12, 8, 15, 30, 7, 22, 9, 14, 6, 11]
    for count, seed in ((6, 1), (28, 2)):
        used = {f"c{i}": np.zeros(int((s - planner.TAIL) * FPS), int) for i, s in enumerate(lengths)}
        plans = batch(song(), lengths, count, seed)
        for clip, a, z in (x for p in plans for x in pictures(p)):
            used[clip][a:z] += 1
        gaps = max(max(map(len, "".join("0" if x else "1" for x in u).split("0"))) for u in used.values())
        assert all(z - a > gaps for p in plans for clip, a, z in pictures(p) if (used[clip][a:z] > 1).all())
        assert count == 28 or max(u.max() for u in used.values()) == 1
        assert count == 6 or min(u.min() for u in used.values()) >= 1


def test_plenty_of_clips_never_repeats_anything():
    plans = batch(lively(), [10] * 100)
    for p in plans:
        places, segments = beat_places(p), p["segments"]
        for k in range(1, len(segments)):                # the same clip twice in a row only where it is meant
            if segments[k]["clip_id"] == segments[k - 1]["clip_id"]:
                assert p["flow"] == "jump" or segments[k]["beats"] <= .5 or same_picture(p, k), (p["flow"], places[k])
    moments = [(s["clip_id"], s["src_start"], s["frames"]) for p in plans for k, s in enumerate(p["segments"])
               if not k or not same_picture(p, k)]
    moments.sort()
    assert all(a[0] != b[0] or a[1] + a[2] / FPS <= b[1] + 1e-3 for a, b in zip(moments, moments[1:]))


# ---------------------------------------------------------------- what earlier videos showed

def pictures(plan):
    """[(clip, first frame, end)] of everything somebody sees in a video, a stutter and a freeze once."""
    return [(clip, a, a + n) for clip, a, n in planner.shown_in(plan)["shots"]]


def frames_of(plans):
    return {(clip, f) for p in plans for clip, a, z in pictures(p) for f in range(a, z)}


def a_video_a_day(songs, lengths, days, seed=0, **options):
    """The way it goes with somebody who posts every day: always one video, now of this song and then of that one."""
    plans, shown = [], []
    for day in range(days):
        a = songs[day % len(songs)]
        before = [planner.facts(p) for p in plans[::-1][len(songs) - 1::len(songs)]][:12]
        plans += planner.plan_batch(SONG, a, clips(lengths), 1, 100 * seed + day, {"before": before, "shown": shown, **options})
        shown.append([planner.shown_in(plans[-1])])
    return plans


def seen_before(plans):
    """Per video: how much of it was in an earlier one, from 0 to 1."""
    mine = [frames_of([p]) for p in plans]
    return [len(now & set().union(*mine[:k])) / len(now) for k, now in enumerate(mine)]


def same_moment(x, y):
    return x[0] == y[0] and x[1] < y[2] and y[1] < x[2]


def frames_in(lengths):
    return sum(int((s - planner.TAIL) * FPS) for s in lengths)


@pytest.mark.parametrize("songs", [1, 2])
def test_no_video_shows_what_an_earlier_one_showed(songs):
    """Eight clips of 12 s have 2864 frames, and a video takes 440 of them. So the sixth one is the last that can be all new."""
    lengths, both = [12] * 8, [lively(), song()][:songs]
    for seed in range(3):
        plans = a_video_a_day(both, lengths, 8, seed)
        for p in plans:
            check(p, both[plans.index(p) % songs], lengths)
        fits = int(np.searchsorted(np.cumsum([len(frames_of([p])) for p in plans]), frames_in(lengths), "right"))
        again = seen_before(plans)
        assert fits == 6 and max(again[:5]) == 0 and again[5] < .15, again           # a long shot may find no long gap at the very end
        assert len(frames_of(plans[:7])) > .97 * frames_in(lengths)                  # nothing is left lying around


def test_a_big_library_lasts_as_long_as_it_can():
    rng = random.Random(5)
    lengths = [round(rng.uniform(5, 40), 2) for _ in range(30)]                      # room for 46 videos
    plans = a_video_a_day([lively(), song()], lengths, 30)
    assert max(seen_before(plans)) == 0
    shots = [(k, x) for k, p in enumerate(plans[:11]) for x in pictures(p)]          # and with a distance, while three quarters are new
    close = [k for k, (c, a, z) in shots if any(j < k and same_moment((c, a - 15, z + 15), y) for j, y in shots)]
    assert len(close) <= .02 * len(shots)
    assert np.mean([len({c for c, *_ in pictures(p)}) for p in plans]) >= 20         # and many clips in one video, as in 1.4.0


ONE_LONG = [300] + [8] * 7                               # room for 24 videos


@functools.cache
def one_long_clip():
    return a_video_a_day([lively()], ONE_LONG, 24)


def test_the_drop_and_the_opening_are_new_too():
    """With one long clip and a few short ones the drop was an old picture from the sixth day on: it had to be another clip than
    the one before it, and only the long one had something new."""
    plans, shown = one_long_clip()[:22], set()
    for p in plans:
        check(p, lively(), ONE_LONG)                     # the same clip on both sides of the drop, but not the same moment
        frames, look = [{(clip, f) for f in range(a, z)} for clip, a, z in pictures(p)], planner.shown_in(p)
        assert not shown & frames[0] and not shown & frames[look["drop"]]
        shown |= set().union(*frames)
    kept = [p for p in plans[:16] if planner.shown_in(p)["drop"] and p["segments"][cut_frames(p).index(p["drop_frame"])]["clip_id"] == "c0"
            and p["segments"][cut_frames(p).index(p["drop_frame"]) - 1]["clip_id"] == "c0"]
    assert not kept, "as long as the short clips have something new, the drop is another clip"


@pytest.mark.parametrize("lengths", [[180, 60] + [6] * 10, [120, 90] + [8] * 12, [90, 60, 45] + [3, 4, 5, 6, 9] * 3], ids=str)
def test_a_mixed_library_shows_many_clips_in_every_video(lengths):
    """Two long clips and many short ones: from the fourth day on it went back and forth between the long ones."""
    plans = [p for p in a_video_a_day([lively()], lengths, 12) if p["flow"] not in ("jump", "answer")]   # those are made of few clips
    clips_in = [len({clip for clip, *_ in pictures(p)}) for p in plans]
    assert len(plans) > 6 and min(clips_in) >= 7 and np.mean(clips_in) >= .75 * len(lengths), clips_in


def test_the_next_day_has_other_clips():
    """With hundreds of clips there is no reason to show yesterday's again, although they have something new as well."""
    rng = random.Random(3)
    plans = a_video_a_day([lively()], [round(rng.uniform(5, 30), 2) for _ in range(200)], 10)
    of = [[clip for clip, *_ in pictures(p)] for p in plans]
    assert np.mean([np.mean([clip in then for clip in now]) for then, now in zip(of, of[1:])]) < .12
    assert np.mean([len(set(now)) for now in of]) >= 20
    # Nor does every day open with the one long clip, as long as others can.
    first = [pictures(p)[0][0] for p in a_video_a_day([lively()], [300] + [8] * 40, 8)]
    assert all(then != now for then, now in zip(first, first[1:])), first


@pytest.mark.parametrize("lengths, twice, kinds", [([round(5 + 35 * k / 29, 2) for k in range(30)], 0, 9), ([180, 60] + [6] * 10, 2, 5)],
                         ids=["many", "two long"])   # four fifths of the second one are the two long clips: they have to be there often
def test_the_clips_take_turns_where_people_look_the_most(lengths, twice, kinds):
    """The clip with the most new footage was on the drop day after day, a few seconds further on: videos in a row looked alike there."""
    drops, before = [], []
    for p in a_video_a_day([lively()], lengths, 12):
        look = planner.shown_in(p)
        drops.append(look["shots"][look["drop"]][0])
        before.append(look["shots"][look["drop"] - 1][0])
    for who in (drops, before):
        assert sum(then == now for then, now in zip(who, who[1:])) <= twice and len(set(who)) >= kinds, who


@pytest.mark.parametrize("lengths, days", [([12] * 8, 6), (ONE_LONG, 24), ([90, 12], 6)], ids=["short", "one long", "two"])
def test_what_the_page_promises_is_true(lengths, days):
    """When it says five videos, the next four show nothing old: less than one frame in fifty."""
    plans = one_long_clip() if lengths is ONE_LONG else a_video_a_day([lively()], lengths, days)
    again, looks = seen_before(plans), [[planner.shown_in(p)] for p in plans]
    says = [int(sum(new for new, _ in planner.new_footage(clips(lengths), looks[:k]).values()) / plans[0]["seconds"]) for k in range(days)]
    assert says == sorted(says, reverse=True) and says[0] >= .75 * days, says
    assert all(max([0, *again[k:k + n - 1]]) < .02 for k, n in enumerate(says)), (says, again)


def test_the_oldest_comes_first():
    """Two moments that were shown equally often: the one from the longest time ago, as people remember yesterday."""
    old, new = ["c0", 0, 60], ["c1", 0, 60]
    videos = [[{"shots": [shot], "drop": None, "frames": 60}] for shot in (old, *[["c2", 0, 240]] * 2, new)]
    for seed in range(10):
        footage = planner._Footage(planner._Clips(clips([2.1, 2.1, 8.1]), videos), 60, random.Random(seed))
        assert footage.take(60, [], {}, 60, 60)["clip"]["clip"]["id"] == "c0"


def test_when_everything_was_seen_it_comes_in_another_place():
    lengths = [12] * 8
    plans = a_video_a_day([lively()], lengths, 24)
    everything = [pictures(p) for p in plans]
    for k, now in enumerate(everything):
        for then in everything[:k]:
            assert not same_moment(now[0], then[0]), "the same opening"
            assert not any(same_moment(a, c) and same_moment(b, d) for a, b in zip(now, now[1:]) for c, d in zip(then, then[1:]))
    drops = [pictures(p)[planner.shown_in(p)["drop"]] for p in plans]
    assert not any(same_moment(x, y) for x, y in itertools.combinations(drops, 2)), "the same shot on the drop"
    # What was there the longest time ago comes first: hardly ever something from the last two videos, and from many videos at once.
    late = range(8, 24)
    assert np.mean([len(frames_of([plans[k]]) & frames_of(plans[k - 2:k])) / len(frames_of([plans[k]])) for k in late]) < .06
    assert max(len(frames_of([plans[k]]) & frames_of([p])) / len(frames_of([plans[k]])) for k in late for p in plans[:k]) < .5


def test_a_month_in_one_go_after_other_videos():
    lengths = [30] * 20
    first = batch(lively(), lengths, 14)
    plans = batch(song(), lengths, 20, shown=[[planner.shown_in(p)] for p in first])
    assert not frames_of(first) & frames_of(plans) and max(seen_before(plans)) == 0


def test_what_a_video_shows():
    a, plans = one_of_each()
    for p in plans:
        look = planner.shown_in(p)
        assert look["frames"] == p["frames"] and json.loads(json.dumps(look)) == look
        assert look["drop"] is None or p["drop_frame"] is not None and look["shots"][look["drop"]][0] == next(
            s["clip_id"] for at, s in zip(cut_frames(p), p["segments"]) if at == p["drop_frame"])
        assert len(look["shots"]) == 1 + sum(not same_picture(p, k) for k in range(1, len(p["segments"])))
        assert len(frames_of([p])) <= p["frames"] + 2
    mixed = batch(a, count=6, art={"over": False, "mixed": True})
    assert all(clip != "artwork" for p in mixed for clip, *_ in pictures(p))
    # A video that is open in the editor is there twice, and what both show counts once.
    p, q = plans[0], change(plans[0], a, clips="other")
    each = planner.new_footage(clips(TWELVE), [[planner.shown_in(p), planner.shown_in(q)]])
    assert abs(sum(s for _, s in each.values()) * FPS - len(frames_of([p, q]))) < 60
    # New is only what a video can count on: a gap of a second is none.
    some = [{"shots": [["c0", 60, 60], ["c0", 150, 30]], "drop": None, "frames": 90}]
    assert planner.new_footage(clips([9.1, 5.1]), [some]) == {"c0": pytest.approx((1 + 0 + 2, 9.1 * 3 / 9), abs=.05), "c1": pytest.approx((4, 0), abs=.05)}


@pytest.mark.parametrize("kw", [dict(clips="other"), dict(flow="other"), dict(pace="hard"), dict(pace="calm"), dict(seconds=22), dict(start_bar=60),
                                dict(section=0, level=4),
                                dict(sections=[{"beats": 9, "level": 3}, {"beats": 8, "level": 4}, {"beats": 9, "level": 1}]),
                                dict(segment=0, clip="other"), dict(segment=3, clip="other")], ids=str)
def test_a_change_takes_moments_nobody_saw(kw):
    a, lengths = lively(), [12] * 10
    plans = a_video_a_day([a], lengths, 4)
    others, p = [[planner.shown_in(q)] for q in plans[:3]], plans[3]
    for seed in range(4):
        q = planner.replan(p, ART, a, clips(lengths), kw, seed, others)
        assert moments(q) != moments(p)
        assert not frames_of([q]) & frames_of(plans[:3])


def test_other_clip_finds_something_nobody_saw():
    """Pressed for every picture of a video. A clip that has nothing new for it is left out, as long as another one has."""
    a, lengths = lively(), [12] * 10 + [3]
    plans = a_video_a_day([a], lengths, 4)
    others, p, tried = [[planner.shown_in(q)] for q in plans[:3]], plans[3], set()
    worn = [{"shots": [["c10", 0, 90]], "drop": None, "frames": 450}]                # the short one was in another video from start to end
    for k in range(len(p["segments"])):
        q = planner.replan(p, ART, a, clips(lengths), {"segment": k, "clip": "other"}, k, [*others, worn])
        assert not frames_of([q]) & frames_of(plans[:3]) and q["segments"][k]["clip_id"] not in ("c10", p["segments"][k]["clip_id"])
        tried.add(q["segments"][k]["clip_id"])
    assert len(tried) >= 7
    # Picked by hand it may be anything.
    assert planner.replan(p, ART, a, clips(lengths), {"segment": 2, "clip_id": "c10"}, 1, [*others, worn])["segments"][2]["clip_id"] == "c10"


@pytest.mark.parametrize("lengths, day, drop", [([12] * 8, 6, False), ([12] * 8, 7, True), (ONE_LONG, 9, True), (ONE_LONG, 9, False)], ids=str)
def test_other_clip_goes_round_all_clips(lengths, day, drop):
    """Pressed again and again. It went back and forth between two, and took the one right next to it."""
    a = lively()
    plans = a_video_a_day([a], lengths, day)
    others, p, looks = [[planner.shown_in(q)] for q in plans[:-1]], plans[-1], [planner.shown_in(plans[-1])]
    k = cut_frames(p).index(p["drop_frame"]) if drop else 3
    x, z = planner._all_of_it(p["segments"], k)
    near, n = {s["clip_id"] for s in p["segments"][x - 1:x] + p["segments"][z + 1:z + 2]}, max(s["frames"] for s in p["segments"][x:z + 1])
    seen = frames_of(plans)
    nobody_saw = {f"c{i}": "".join("0" if (f"c{i}", f) in seen else "1" for f in range(frames_in([s]))) for i, s in enumerate(lengths)}
    pressed, there = [], p["segments"][k]["clip_id"]
    for press in range(25):
        p = planner.replan(p, ART, a, clips(lengths), {"segment": k, "clip": "other"}, press, others, [looks])
        looks.append(planner.shown_in(p))
        pressed.append(p["segments"][k]["clip_id"])
    first = list(dict.fromkeys(pressed))
    assert set(pressed) == {f"c{i}" for i in range(len(lengths))} - near, "all of them, but never one right next to it"
    assert all(pressed[i] == pressed[i % len(first)] for i in range(25)), "always the same round"
    new = ["1" * n in nobody_saw[clip] for clip in first if clip != there]
    assert new == sorted(new, reverse=True), "those with something new come first"


def test_a_new_version_in_the_editor_is_all_new():
    a, lengths = lively(), [12] * 14                     # room for eleven videos
    plans = a_video_a_day([a], lengths, 4)
    others, versions = [[planner.shown_in(q)] for q in plans[:3]], [plans[3]]
    for press in range(3):
        tried = [[planner.shown_in(q) for q in versions]]
        new = planner.replan(versions[-1], ART, a, clips(lengths), {"flow": "other", "clips": "other"}, press, others, tried)
        check(new, a, lengths)
        assert not frames_of([new]) & frames_of(plans[:3]), "what another video shows"
        assert not frames_of([new]) & frames_of(versions), "what it showed before"
        versions.append(new)


def test_better_what_only_an_earlier_version_showed_than_what_a_video_shows():
    """Nobody got to see the earlier versions. So with nothing new left it is those that come back."""
    a, lengths = lively(), [12] * 4                      # room for three videos
    first = a_video_a_day([a], lengths, 1)
    shown, tried = [[planner.shown_in(p)] for p in first], []
    for seed in range(4):
        p = planner.plan_batch(SONG, a, clips(lengths), 1, seed, {"shown": shown, "tried": tried})[0]
        assert len(frames_of([p]) & frames_of(first)) < .02 * len(frames_of([p]))
        tried.append([planner.shown_in(p)])


def test_artwork_that_goes_makes_room_for_something_new():
    a, lengths = lively(), [12] * 10
    first = batch(a, lengths, 4)
    p = planner.plan_batch(SONG, a, clips(lengths), 1, 9, {"art": {"mixed": True}, "shown": [[planner.shown_in(q)] for q in first]})[0]
    q = planner.replan(p, ART, a, clips(lengths), {"art": {"mixed": False}}, 1, [[planner.shown_in(q)] for q in first])
    assert len(pictures(q)) > len(pictures(p)) and not frames_of([q]) & frames_of(first)


def test_planning_stays_quick_after_a_year():
    """It runs on a phone. Far more than it takes."""
    rng = random.Random(1)
    a, lengths = lively(), [round(rng.uniform(5, 40), 2) for _ in range(500)]
    some = batch(a, lengths, 30)
    shown = [[planner.shown_in(p)] for p in some] * 10
    clock = time.perf_counter()
    p = batch(a, lengths, 1, shown=shown)[0]
    planner.replan(p, ART, a, clips(lengths), {"section": 0, "level": 3}, 1, shown)
    planner.new_footage(clips(lengths), shown)
    assert time.perf_counter() - clock < 3


def test_order_of_the_clips_does_not_matter():
    a, c = song(), clips(TWELVE)
    mixed = random.Random(4).sample(c, len(c))
    assert planner.plan_batch(SONG, a, c, 3, 9, {"hooks": list("abc")}) == planner.plan_batch(SONG, a, mixed, 3, 9, {"hooks": list("abc")})


def test_one_video_at_a_time_still_varies():
    a = song()
    assert len({(p["start"], p["flow"]) for s in range(12) for p in batch(a, count=1, seed=s)}) >= 6
    assert all(batch(a, count=1, seed=s)[0]["kind"] == "drop" for s in range(12))


@pytest.mark.parametrize("kw", [dict(drops=()), dict(drops=(0,)), dict(drops=(170,)), dict(seconds=30., drops=(8,)),
                                dict(bpm=60.), dict(bpm=128., drops=(16, 24))], ids=str)
def test_odd_songs(kw):
    a = song(**kw)
    for p in batch(a, count=8):
        check(p, a, TWELVE)


def test_no_cover_art_and_own_hooks():
    plans = planner.plan_batch({"path": "/s.wav"}, song(), clips(TWELVE), 4, 1, {"hooks": ["one", "two", "three", "four"]})
    assert [p["hook"]["text"] for p in plans] == ["one", "two", "three", "four"]
    assert all(p["cover_path"] is None and p["cover"]["layout"] == "none" and not p["cover"]["mixed"] for p in plans)
    assert all(p["cover"]["layout"] != "none" for p in batch(song(), count=8))      # with art, every video shows it


def test_no_words_are_ever_made_up():
    assert [p["hook"]["text"] for p in planner.plan_batch(SONG, song(), clips(TWELVE), 3, 1, {"hooks": ["mine"]})] == ["mine"] * 3
    assert [p["hook"]["text"] for p in planner.plan_batch(SONG, song(), clips(TWELVE), 3, 1)] == [""] * 3


def test_wait_for_the_drop_gets_a_drop_to_wait_for():
    a = song()
    for p in planner.plan_batch(SONG, a, clips(TWELVE), 6, 3, {"hooks": ["wait for the drop"]}):
        assert p["drop_frame"]


# ---------------------------------------------------------------- changing a video

ART = {**SONG, "id": "s1"}


def change(plan, a, lengths=TWELVE, seed=5, **kw):
    """replan, and the plan that went in has to come out untouched."""
    before = copy.deepcopy(plan)
    new = planner.replan(plan, ART, a, clips(lengths), kw, seed)
    assert plan == before
    assert new == planner.replan(plan, ART, a, clips(lengths)[::-1], kw, seed)       # same seed, same answer
    return new


def without(d, *keys):
    return {k: v for k, v in d.items() if k not in keys}


def moments(plan):
    return {(s["clip_id"], s["src_start"]) for s in plan["segments"]}


def one_of_each():
    """A plan of every shape."""
    a = lively()
    return a, list({p["flow"]: p for seed in range(3) for p in anywhere(a, seed=seed) + batch(a, seed=seed)}.values())


def outside(plan, *stretches):
    """All pictures that do not start in one of these stretches of beats. One right after it may come in a little quicker,
    when there is less room for its fade."""
    ends = [z for _, z in stretches]
    return [(at, {**s, "into": s["into"]["type"]} if b in ends else s)
            for at, b, s in zip(cut_frames(plan), beat_places(plan), plan["segments"]) if not any(a <= b < z for a, z in stretches)]


def test_changing_one_part_leaves_the_rest_alone():
    a, plans = one_of_each()
    assert len(plans) == len(planner.FLOWS)
    for p in plans:
        for i, (old, x, z) in enumerate(zip(p["sections"], starts_of(p), starts_of(p)[1:])):
            for level in (0, 1, 2, 3, 4):
                q = change(p, a, section=i, level=level)
                check(q, a, TWELVE, by_hand=True)
                assert q["sections"][i] == {**old, "level": level, "own": True}
                assert [s for k, s in enumerate(q["sections"]) if k != i] == [s for k, s in enumerate(p["sections"]) if k != i]
                assert without(q, "sections", "segments", "cover") == without(p, "sections", "segments", "cover")
                assert outside(q, (x, z)) == outside(p, (x, z))
                if level == old["level"]:
                    assert q["segments"] == p["segments"]
                back = change(q, a, section=i, level=None)                       # "back to the track"
                assert back["sections"] == p["sections"]


def parts_of(plan):
    return [{"beats": s["beats"], "level": s["level"]} for s in plan["sections"]]


def test_stretching_only_touches_what_changed():
    """The edge between two parts was dragged: every picture that is not on the way stays to the frame."""
    a, seen = lively(), 0
    for seed in range(3):
        for p in batch(a, seed=seed, count=13):
            x, wish = starts_of(p)[1], parts_of(p)
            for by in (-5, -4, -1, 1, 2, 7):             # any beat will do, not only a bar line
                if wish[0]["beats"] + by < 1:
                    continue
                now = [{**wish[0], "beats": wish[0]["beats"] + by}, {**wish[1], "beats": wish[1]["beats"] - by}, *wish[2:]]
                q = change(p, a, sections=now)
                check(q, a, TWELVE, by_hand=True)
                assert parts_of(q) == now and q["sections"][2:] == p["sections"][2:]
                changed = (min(x, x + by), max(x, x + by))
                kept = [(at, s["clip_id"], s["src_start"]) for at, s in outside(p, changed)]
                assert {k[:2] for k in kept} <= {(at, s["clip_id"]) for at, s in outside(q, changed)}
                # A picture that went on over the new edge is shorter now. No other one changed its length.
                before = {at: s["frames"] for at, s in outside(p, changed)}
                other = [at for at, s in outside(q, changed) if before.get(at) != s["frames"]]
                assert len(other) <= 1 and q["frames"] == p["frames"] and q["drop_frame"] == p["drop_frame"]
                assert without(q, "sections", "segments", "cover") == without(p, "sections", "segments", "cover")
                assert parts_of(change(q, a, sections=wish)) == wish
                seen += 1
    assert seen > 200


def test_parts_split_and_joined():
    a = lively()
    p = batch(a, count=1, seed=4, seconds=30)[0]
    first, second, *rest = parts_of(p)
    split = change(p, a, sections=[first, {"beats": 6, "level": second["level"]}, {"beats": second["beats"] - 6, "level": 1}, *rest])
    check(split, a, TWELVE, by_hand=True)
    start, end = first["beats"] + 6, first["beats"] + second["beats"]
    assert outside(split, (start, end)) == outside(p, (start, end))      # six beats with the level they had: nothing new there
    assert [s["own"] for s in split["sections"]][:3] == [False, True, True] and split["sections"][2]["auto"] == second["level"]
    assert [s["name"] for s in split["sections"]][:3] == ["Build-up", "Drop", ""]
    joined = change(split, a, sections=[{"beats": end, "level": 2}, *rest])
    check(joined, a, TWELVE, by_hand=True)
    assert joined["sections"][0]["name"] == "" and joined["drop_frame"] == p["drop_frame"]
    assert not any(over_the_drop({**joined, "segments": q["segments"]}) for q in (joined, split))
    # Back to the way the track wants it: one part, or all of them.
    alone = change(joined, a, sections=[{"beats": end, "level": None}, *rest])
    assert alone["sections"][0]["own"] is False and alone["sections"][0]["level"] == alone["sections"][0]["auto"]
    assert change(joined, a, sections="auto")["sections"] == p["sections"]


def test_the_parts_somebody_sends_may_be_untidy():
    a = lively()
    p = batch(a, count=1)[0]
    total = sum(s["beats"] for s in p["sections"])
    for wish, beats in [([{"beats": 5, "level": 2}], [total]), ([{"beats": 10, "level": 1}, {"beats": 3, "level": 4}], [10, total - 10]),
                        ([{"beats": 10, "level": 1}, {"beats": 999, "level": 4}, {"beats": 4, "level": 0}], [10, total - 10]),
                        ([{"beats": 1, "level": 4}] * 60, [1] * total)]:
        q = change(p, a, sections=wish)
        check(q, a, TWELVE, by_hand=True)
        assert [s["beats"] for s in q["sections"]] == beats
    for wish in ([], "x", None, [3], {}, [{"level": 2}], [{"beats": 0, "level": 1}], [{"beats": -4, "level": 1}],
                 [{"beats": 4.5, "level": 1}, {"beats": 8, "level": 1}], [{"beats": 4, "level": 5}], [{"beats": 4, "level": "2"}],
                 [{"beats": True, "level": 2}], [{"beats": float("nan"), "level": 2}]):
        with pytest.raises(planner.PlanError):
            change(p, a, sections=wish)


def test_the_pace_only_recuts_what_changes_speed():
    a, plans = one_of_each()
    for p in plans:
        mine = change(p, a, section=0, level=2)          # set by hand: the pace leaves it alone
        x, z = 0, starts_of(p)[1]
        for pace in ("calm", "hard"):
            q = change(mine, a, pace=pace)
            check(q, a, TWELVE, by_hand=True)
            assert q["pace"] == pace and q["sections"][0] == {**q["sections"][0], "beats": z, "level": 2, "own": True}
            part = [[without(s, "into") for b, s in zip(beat_places(r), r["segments"]) if x <= b < z] for r in (q, mine)]
            assert part[0] == part[1]
            step = planner.PACES[pace]
            assert levels(q)[z:] == [min(max(n + step, 0), 4) for n in levels(p)[z:]]
            assert change(q, a, pace="auto")["sections"] == mine["sections"]


def test_another_part_length_or_shape_keeps_the_pictures():
    a, plans = one_of_each()
    kept = []
    for p in plans:
        for kw in ({"start_bar": p["start_bar"] + 2}, {"start_bar": max(0, p["start_bar"] - 3)}, {"seconds": 9}, {"seconds": 22.4},
                   {"flow": "other"}):
            q = change(p, a, **kw)
            check(q, a, TWELVE)
            assert q["seconds"] == kw.get("seconds", p["seconds"]) and q["hook"] == p["hook"] and q["grade"] == p["grade"]
            if "start_bar" in kw:                        # dragged too far: as far as it goes
                assert q["start_bar"] == min(kw["start_bar"], planner.describe(p, a)["last_start_bar"])
            assert q["cover"]["layout"] == p["cover"]["layout"] and (q["flow"] != p["flow"]) >= ("flow" in kw)
            n = min(len(moments(p)), len(moments(q)))
            kept.append(len(moments(p) & moments(q)) / n)
            if q["start"] == p["start"] and q["seconds"] == p["seconds"] and "flow" not in kw:
                assert q == p
    assert np.mean(kept) > .7
    p = plans[0]
    end = change(p, a, start_bar=9999)
    check(end, a, TWELVE)
    bar = 4 * a["beat"]
    assert end["start"] + 15 <= a["duration"] < end["start"] + 15 + bar and change(p, a, start_bar=-5)["start_bar"] == 0


def test_another_length_only_changes_the_end():
    a, longer = lively(), 0
    for p in batch(a, count=26, seed=7):
        for seconds in (15.5, 21, 33.3, 60):
            q = change(p, a, seconds=seconds)
            check(q, a, TWELVE)
            if p["start"] + seconds > a["duration"]:     # the song is over before that: then it starts earlier
                assert q["frames"] == round(seconds * FPS) and q["start_bar"] == planner.describe(q, a)["last_start_bar"]
                continue
            assert q["start"] == p["start"] and q["frames"] == round(seconds * FPS) and q["drop_frame"] == p["drop_frame"]
            # All pictures up to the last few are the same to the frame. The end was made for an end, so that is new.
            same = sum(s == t for s, t in itertools.takewhile(lambda x: x[0] == x[1], zip(p["segments"], q["segments"])))
            assert cut_frames(p)[same] > p["frames"] - 8.6 * a["beat"] * FPS, (p["flow"], same)
            longer += 1
        for seconds in (8.2, 12):
            q = change(p, a, seconds=seconds)
            check(q, a, TWELVE)
            if q["start"] == p["start"]:
                same = [s == t for s, t in zip(p["segments"], q["segments"])]
                assert all(same[:-1]) and abs(p["segments"][len(same) - 1]["src_start"] - q["segments"][-1]["src_start"]) < .5
            else:                                        # or the drop would come when the video is nearly over
                assert p["drop_frame"] / FPS > 2 / 3 * seconds
            assert q["drop_frame"] and q["drop_frame"] / FPS <= 2 / 3 * seconds
    assert longer > 80


def test_another_length_keeps_a_drop_that_is_not_in_the_list_any_more():
    """1.4 took a stop inside a drop for one, and made videos for it. Nobody asked for another part of the song."""
    a = lively(parts=STOPS)
    made, now = with_drops(a, 42), with_drops(a, 24, 82, by_hand=False)
    for p in batch(made, count=6):
        assert change(p, now, start_bar=p["start_bar"]) == p
        for seconds in (8.2, 15.5, 21, 30):
            assert change(p, now, seconds=seconds) == change(p, made, seconds=seconds)
        early = change(p, made, start_bar=38)            # four bars before it, and then three and a half in all: no room for it
        assert early["drop_frame"] and change(early, now, start_bar=38, seconds=5, flow="other")["drop_frame"] is None
        assert change(p, now, start_bar=20)["drop_frame"] == planner._drop_frame({"drop_bar": 4}, a)     # another part has its own drop
        # And when somebody puts the drop right, the video goes along.
        right = change(p, with_drops(a, 43, 82, by_hand=True), seconds=15.5)
        assert right["start_bar"] + drop_beat(right) // 4 == 43


@pytest.mark.parametrize("bpm", [128, 174, 200, 300])
def test_a_shorter_video_ends_with_a_picture_that_can_be_seen(bpm):
    """Wherever the end falls: nothing for the blink of an eye, and a picture that takes over what is left does not run
    over the end of its clip."""
    a, longer = lively(bpm), 0
    for p in batch(a, [10] * 40, count=6):
        for s in p["segments"]:                          # all of them show the very end of their clips
            if s["clip_id"] != "artwork" and not s.get("still"):
                s["src_start"] = round(10 - .12 - s["frames"] / FPS, 4)
        for hundredths in range(813, 1300, 37):
            q = change(p, a, [10] * 40, seconds=hundredths / 100)
            last = q["segments"][-1]
            assert last["frames"] >= 6 and last["src_start"] + last["frames"] / FPS <= 10
            assert starts_of(q)[-1] - 1 < beat_places(q)[-1] <= starts_of(q)[-1] + 1e-6      # as long as the parts are
            longer += last["frames"] > p["segments"][len(q["segments"]) - 1]["frames"]
    assert longer > 5


def test_a_drop_needs_room_to_be_seen():
    """Three frames of the drop at the very end are no drop: then the video has none."""
    a = lively(128)                                      # a bar is 56 frames and a bit
    p = batch(a, count=1)[0]
    for seconds, drop in ((7.6, None), (7.8, 225)):
        q = change(change(p, a, seconds=seconds), a, start_bar=28)
        check(q, a, TWELVE, by_hand=True)
        assert q["start_bar"] == 28 and q["drop_frame"] == drop


def test_a_picture_that_stops_after_the_artwork():
    """Somebody put the artwork where a clip was that stops on its last picture. There is no last picture then."""
    a, seen = lively(), 0
    for p in batch(a, [10] * 40):
        for k, s in enumerate(p["segments"]):
            if s.get("still") and s["clip_id"] != "artwork":
                q = change(p, a, [10] * 40, segment=k - 1, clip_id="artwork")
                for r in (q, change(q, a, [10] * 40, sections="auto"), change(q, a, [10] * 40, pace="hard"), change(q, a, [10] * 40, clips="other")):
                    check(r, a, [10] * 40, by_hand=True)
                seen += 1
    assert seen


def test_seconds_somebody_types():
    a = lively()
    p = batch(a, count=1)[0]
    for wrong in (4.9, 61, 0, -3, "20", None, float("nan"), float("inf"), True):
        with pytest.raises(planner.PlanError):
            change(p, a, seconds=wrong)
    with pytest.raises(planner.PlanError, match="5 to 60 seconds"):
        change(p, a, seconds=90)
    short = song(seconds=21.3, drops=(4,))               # a song shorter than what was asked for gives what it has
    q = change(batch(short, count=1)[0], short, seconds=60)
    check(q, short, TWELVE)
    d = planner.describe(q, short)
    assert q["seconds"] == pytest.approx(21.3 - .417, abs=1 / FPS) and abs(d["most_seconds"] - q["seconds"]) < .1
    assert d["last_start_bar"] == 0
    # What was made for another length says so: anything odd in the options is 15 seconds.
    for odd in (None, "30", float("nan"), []):
        assert batch(a, count=1, seconds=odd)[0]["seconds"] == 15
    assert batch(a, count=1, seconds=1000)[0]["seconds"] == 60 and batch(a, count=1, seconds=.1)[0]["seconds"] == 5


def test_a_speed_set_by_hand_moves_with_the_music():
    a = lively()
    p = next(p for p in batch(a, seconds=30) if drop_beat(p) == 32)
    n = [s["name"] for s in p["sections"]].index("Drop")
    p = change(p, a, section=n, level=1)
    q = change(p, a, start_bar=p["start_bar"] + 3)       # what was bar 4 of the video is bar 1 now
    k, = [i for i, s in enumerate(q["sections"]) if s["own"]]
    assert starts_of(q)[k] == starts_of(p)[n] - 12 and q["sections"][k] == p["sections"][n]
    assert not any(s["own"] for s in change(p, a, start_bar=p["start_bar"] + 40)["sections"])       # it is outside now


def test_other_shapes_come_round():
    a = lively()
    p = batch(a, count=1, seconds=20)[0]
    fits, seen = set(planner.describe(p, a)["flows"]), [p["flow"]]
    for _ in fits:
        p = change(p, a, flow="other", clips="other")    # "New version"
        check(p, a, TWELVE)
        seen.append(p["flow"])
    assert set(seen) == fits and len(fits) >= 5 and seen[0] == seen[-1]
    for flow in planner.FLOWS:                           # and every single one can be asked for
        check(change(p, a, flow=flow), a, TWELVE)


def test_other_transitions_keep_cuts_and_pictures():
    a, plans = one_of_each()
    for p in plans:
        for ticked in ([], ["fade"], ["flash"], ["whip", "zoom"], ["glitch", "shake"]):
            q = change(p, a, transitions=ticked)
            check(q, a, TWELVE)
            assert {s["into"]["type"] for s in q["segments"]} <= {"cut", *ticked}
            assert [without(s, "into") for s in q["segments"]] == [without(s, "into") for s in p["segments"]]
        if p["drop_frame"]:                              # what was just ticked is seen where it matters most
            q = change(change(p, a, transitions=["zoom"]), a, transitions=["zoom", "shake"])
            assert q["segments"][cut_frames(q).index(q["drop_frame"])]["into"]["type"] == "shake"


def test_other_clips_keep_the_cuts():
    a, plans = one_of_each()
    keys = "clip_id", "path", "clip_seconds", "src_start", "zoom"
    for p in plans:
        q = change(p, a, [9] * 30, clips="other") if p["flow"] == "jump" else change(p, a, clips="other")
        assert [without(s, *keys) for s in q["segments"]] == [without(s, *keys) for s in p["segments"]]
        assert without(q, "segments") == without(p, "segments")
        assert sum(s["clip_id"] == t["clip_id"] for s, t in zip(p["segments"], q["segments"])) <= .1 * len(p["segments"])
        assert LOOKS_LIKE[p["flow"]](q) or not LOOKS_LIKE[p["flow"]](p)


def test_changing_one_picture():
    a, plans = one_of_each()
    keys = "clip_id", "path", "clip_seconds", "src_start"
    for p in plans:
        for i in {*range(0, len(p["segments"]), 5), *(k for k, s in enumerate(p["segments"]) if "still" in s)}:
            s = p["segments"][i]
            first = i
            while first and same_picture(p, first):
                first -= 1
            group = [first] + [k for k in range(first + 1, len(p["segments"])) if all(same_picture(p, j) for j in range(first + 1, k + 1))]
            for kw in ({"clip": "other"}, {"clip_id": "c5" if s["clip_id"] != "c5" else "c7"}, {"clip_id": "c5", "src_start": 6.4},
                       {"src_start": 0}, {"src_start": 9999}):
                q = change(p, a, segment=i, **kw)
                if q["drop_frame"] is None or not over_the_drop(q):     # by hand, even that is allowed
                    check(q, a, TWELVE)
                for k, (x, y) in enumerate(zip(p["segments"], q["segments"])):
                    assert x == y if k not in group else without(x, *keys) == without(y, *keys)
                now = q["segments"][first]
                assert "clip" not in kw or now["clip_id"] != s["clip_id"]
                assert "clip_id" not in kw or now["clip_id"] == kw["clip_id"]
                if kw.get("src_start") in (0, 6.4):
                    assert now["src_start"] == kw["src_start"]
                for k in group[1:]:                      # a stutter stays a stutter
                    assert q["segments"][k].get("still") or q["segments"][k]["src_start"] == now["src_start"]
    q, tried = plans[0], [planner.shown_in(plans[0])]
    for _ in range(11):                                  # pressing "Other clip" again and again shows all of them
        q = planner.replan(q, ART, a, clips(TWELVE), {"segment": 2, "clip": "other"}, 5, (), [tried])
        tried.append(planner.shown_in(q))
    assert len({look["shots"][2][0] for look in tried}) >= len(TWELVE) - 2          # but not the two next to it


def test_changing_how_a_picture_comes_in():
    a, plans = one_of_each()
    for p in plans:
        k = next(k for k, b in enumerate(beat_places(p)) if b >= 8)
        for kind in planner.TRANSITIONS:
            if kind == "flash":
                p = {**p, "segments": [{**s, "into": {"type": "cut", "frames": 0}} for s in p["segments"]]}
            q = change(p, a, segment=k, into=kind)
            assert q["segments"][k]["into"]["type"] == kind and (q["segments"][k]["into"]["frames"] > 0) == (kind != "cut")
            assert without(q["segments"][k], "into") == without(p["segments"][k], "into")
            assert [s for i, s in enumerate(q["segments"]) if i != k] == [s for i, s in enumerate(p["segments"]) if i != k]
            check_transitions({**q, "transitions": planner.TRANSITIONS})


def test_words_and_colours():
    a = lively()
    p = batch(a, count=1)[0]
    q = change(p, a, text="hook", set={"text": " two  lines \n here\n", "pos": "bottom"}, grade="mono", amount=.4)
    assert q["hook"] == {**p["hook"], "text": "two lines\nhere", "pos": "bottom", "to": q["cover"]["from"]}
    assert (q["grade"], q["amount"]) == ("mono", .4) and q["segments"] == p["segments"]
    assert change(q, a, text="hook", set={"text": ""})["hook"] == {**q["hook"], "text": ""} == change(q, a, text="hook", set=None)["hook"]
    big = change(q, a, text="hook", set={"style": "big_center"})         # those belong in the middle, the others do not
    assert big["hook"]["pos"] == "center" and change(big, a, text="hook", set={"style": "outline"})["hook"]["pos"] == "top"
    assert change(big, a, text="hook", set={"style": "big_center", "pos": "top"})["hook"]["pos"] == "top"
    put = change(p, a, text="hook", set={"x": .3, "y": .62, "size": 1.8, "turn": -12, "color": "#ff0055"})
    assert put["hook"] == {**p["hook"], "x": .3, "y": .62, "size": 1.8, "turn": -12, "color": "#ff0055"}
    assert change(put, a, text="hook", set={"style": "big_center"})["hook"]["y"] == .62           # where somebody put it
    assert change(put, a, text="hook", set={"pos": "top"})["hook"]["y"] is None                   # unless they want the usual place
    # The words of another video, the way Review sends them.
    sent = change(p, a, hook={"text": "from there", "style": "neon", "pos": "center", "until": "drop"})
    assert (sent["hook"]["text"], sent["hook"]["style"], sent["hook"]["pos"], sent["hook"]["to"]) == ("from there", "neon", "center", "drop")
    assert change(sent, a, hook={"until": "end"})["hook"]["to"] is None


def test_more_texts():
    a = lively()
    p = batch(a, count=1)[0]
    q = change(p, a, text="new", set={"text": "out now"})
    check(q, a, TWELVE)
    first, = q["texts"]
    assert first["id"] == "t1" and first["text"] == "out now" and first["pos"] == "bottom"      # the hook is at the top
    assert without(q, "texts") == without(p, "texts")
    q = change(q, a, text="new", set={"text": "two", "from": 60, "to": 90, "style": "plain"})
    q = change(q, a, text="new", set={"text": "three", "x": .5, "y": .5})
    assert [t["id"] for t in q["texts"]] == ["t1", "t2", "t3"] and [t["pos"] for t in q["texts"]] == ["bottom", "center", "bottom"]
    full = change(change(q, a, text="new", set={"text": "four"}), a, text="new", set={"text": "five"})
    with pytest.raises(planner.PlanError, match="6 texts. Take one off first"):
        change(full, a, text="new", set={"text": "six"})
    q = change(q, a, text="t2", set=None)
    assert [t["text"] for t in q["texts"]] == ["out now", "three"]
    q = change(q, a, text="new", set={"text": "again"})
    assert [t["id"] for t in q["texts"]] == ["t1", "t3", "t2"]           # a name that is free, and nothing else moves
    q = change(q, a, text="t3", set={"to": 200, "color": "#00ffcc"})
    assert q["texts"][1] == {**q["texts"][1], "text": "three", "to": 200, "color": "#00ffcc", "y": .5}
    with pytest.raises(planner.PlanError, match="not there any more"):
        change(p, a, text="t1", set={"text": "x"})
    for wrong in ({"x": 7}, {"size": "big"}, {"style": "comic"}, {"color": "red"}, {"from": -5}, {"nonsense": 1}, {"text": 5}, "x", 3, []):
        with pytest.raises(planner.PlanError):
            change(q, a, text="t1", set=wrong)


def test_the_artwork_over_the_video():
    a = lively()
    p = batch(a, count=1, art={"over": False})[0]
    assert p["cover"]["layout"] == "none" and planner.describe(p, a)["art"]["layout"] == "none"
    q = change(p, a, art={"layout": "poster"})
    check(q, a, TWELVE)
    assert .7 * q["frames"] <= q["cover"]["from"] <= .85 * q["frames"] and q["segments"] == p["segments"]
    assert change(q, a, art={"layout": "none"})["cover"]["layout"] == "none"
    # Dragged and pulled: from then on it is where somebody put it, whatever else changes.
    mine = change(q, a, art={"x": .2, "y": .8, "size": .5, "turn": 8})
    assert mine["cover"] == {**q["cover"], "x": .2, "y": .8, "size": .5, "turn": 8}
    mine = change(mine, a, art={"from": 30, "to": 100})
    for kw in ({"pace": "hard"}, {"start_bar": p["start_bar"] - 1}, {"seconds": 20}, {"art": {"layout": "corner"}}, {"flow": "other"}):
        now = change(mine, a, **kw)
        assert (now["cover"]["from"], now["cover"]["to"], now["cover"]["x"]) == (30, 100, .2)
    # One that nobody moved keeps its place near the end.
    longer = change(q, a, seconds=40)
    assert .7 * 1200 <= longer["cover"]["from"] <= .85 * 1200
    bare = {**p, "cover_path": None}
    assert change(bare, a, art={"layout": "corner"})["cover_path"] == SONG["cover_path"]          # artwork that was added since
    for wish in ({"layout": "corner"}, {"mixed": True}):
        with pytest.raises(planner.PlanError, match="no cover art yet"):
            planner.replan(bare, {"path": "/s.wav"}, a, clips(TWELVE), {"art": wish}, 1)
    for wrong in ({"layout": "x"}, {"size": 99}, {"mixed": "yes"}, {"from": "drop", "to": -3}, {"own": True}, "poster", None):
        with pytest.raises(planner.PlanError):
            change(p, a, art=wrong)


def test_words_and_big_artwork_do_not_lie_on_top_of_each_other():
    a = lively()
    p = batch(a, count=1, art={"over": False})[0]
    p = change(change(p, a, text="hook", set={"pos": "center"}), a, text="new", set={"text": "down here"})
    q = change(p, a, art={"layout": "endcard"})
    at = q["cover"]["from"]
    assert q["hook"]["to"] == at and q["texts"][0]["to"] == at           # they go when it comes
    longer = change(q, a, seconds=30)
    assert longer["hook"]["to"] == longer["cover"]["from"] > at          # and go with it when it moves
    for off in ({"layout": "none"}, {"layout": "corner"}):               # the small one is in nobody's way
        assert change(q, a, art=off)["hook"]["to"] is None
    assert change(q, a, text="hook", set={"to": None})["hook"]["to"] is None     # somebody wants both
    top = batch(a, count=9)
    assert all(t["hook"]["to"] is None for t in top) and {"endcard", "poster"} <= {t["cover"]["layout"] for t in top}


LONG = "this one goes out to everybody on the last night bus home"


def test_long_words_at_the_top_go_before_they_lie_on_big_artwork():
    """Four lines reach down into it: nobody can read words on somebody else's letters."""
    top = {"endcard": 590, "center": 630, "poster": 688}                                                # where they start, of 1920
    def lie_on_it(p):
        """Are the letters lower than where the artwork starts, while both are there?"""
        img, at = textart.on_frame(p["hook"], "text", 540, 960)
        lowest = at[1] + img.getchannel("A").point([255 * (v > 200) for v in range(256)]).getbbox()[3]  # without the shadow
        there = layers.span(p["hook"], p["frames"], p["drop_frame"])[1] > layers.span(p["cover"], p["frames"], p["drop_frame"])[0]
        return there and lowest * 2 > top[p["cover"]["layout"]] + 6
    a, seen = lively(), set()
    for p in batch(a, count=24, hooks=[LONG] * 24):
        if p["cover"]["layout"] in planner.BIG:
            assert not lie_on_it(p) and p["hook"]["to"] in (None, p["cover"]["from"])
            seen.add((p["cover"]["layout"], p["hook"]["to"] is None))
    assert {(k, False) for k in ("endcard", "poster")} <= seen                                          # not a test of nothing
    p = next(p for p in batch(a, count=24) if p["cover"]["layout"] == "endcard")
    p = change(p, a, text="hook", set={"style": "white_box"})
    at = p["cover"]["from"]
    assert p["hook"]["to"] is None
    longer = change(p, a, text="hook", set={"text": LONG})
    assert longer["hook"]["to"] == at and change(longer, a, text="hook", set={"text": "short"})["hook"]["to"] is None
    assert change(longer, a, art={"layout": "corner"})["hook"]["to"] is None                            # there is room again
    assert change(change(longer, a, art={"layout": "corner"}), a, art={"layout": "endcard"})["hook"]["to"] == at
    assert change(longer, a, text="hook", set={"to": None})["hook"]["to"] is None                       # somebody wants both
    assert change(p, a, text="hook", set={"text": LONG, "y": .9})["hook"]["to"] is None                 # or put them there


def test_the_words_of_another_video_go_when_the_artwork_comes_here():
    a = lively()
    plans = {p["cover"]["layout"]: p for p in batch(a, count=24, hooks=["words"] * 24)[::-1]}
    end, corner = change(plans["endcard"], a, art={"from": 300}), change(plans["center"], a, art={"layout": "corner"})
    other, middle = change(plans["poster"], a, art={"from": 380}), {"pos": "center"}
    words = change(end, a, text="hook", set=middle)
    words = change(words, a, text="new", set={"text": "gone soon", "from": 30, "to": 90})
    assert words["hook"]["to"] == 300
    for plan, to in ((other, 380), (corner, None), (end, 300)):
        got = planner.words_of(words, plan)
        assert got["hook"] == {**words["hook"], "to": to} and got["texts"] == words["texts"]                # the others keep their time
        assert planner.words_of(words, {**plan, **got}) == got
    got = planner.words_of(change(corner, a, text="hook", set=middle), end)                                # and nothing lies on it
    assert got["hook"]["to"] == 300 and end["hook"]["to"] is None
    old = {"frames": 300, "hook": {"text": "x", "style": "outline", "pos": "center", "until": "end"}, "cover": {"layout": "endcard", "from_frame": 9}}
    assert planner.words_of(old, corner) == {"hook": old["hook"], "texts": []}


def test_a_video_of_1_1_can_get_the_words_of_today():
    a = lively()
    model = change(batch(a, count=1)[0], a, text="hook", set={"text": LONG, "size": 1.7, "x": .3, "y": .7})
    old = {**old_plan(a), "cover": {"layout": "endcard", "from_frame": 0}}
    assert planner.describe({**old, **planner.words_of(model, old)}, a)["texts"][0].items() >= model["hook"].items()


def test_artwork_in_and_out_from_between_the_clips():
    a = lively()
    for p in batch(a, count=13, seed=4):
        q = change(p, a, art={"mixed": True})
        check(q, a, TWELVE)
        art = {k for k, s in enumerate(q["segments"]) if s["clip_id"] == "artwork"}
        # The cuts and the way pictures come in stay, and so do all other pictures.
        assert art and cut_frames(q) == cut_frames(p) and without(q, "segments", "cover") == without(p, "segments", "cover")
        for k, (s, t) in enumerate(zip(p["segments"], q["segments"])):
            assert s == t if k not in art else (s["frames"], s["beats"]) == (t["frames"], t["beats"])
        hard = change(q, a, pace="hard")                 # and it is still a part of the video after other changes
        assert any(s["clip_id"] == "artwork" for s in hard["segments"])
        back = change(q, a, art={"mixed": False})
        check(back, a, TWELVE)
        assert not back["cover"]["mixed"] and cut_frames(back) == cut_frames(p)
        assert all(s["clip_id"] != "artwork" for s in back["segments"])
        assert [s for k, s in enumerate(back["segments"]) if k not in art] == [s for k, s in enumerate(q["segments"]) if k not in art]


def test_artwork_that_moves_to_the_end_leaves_room_for_it_between_the_clips():
    """While it lies over the video from the drop on, there is hardly a place for it between the clips. Then it moves, or goes."""
    a = lively()
    for p in batch(a, count=4, seed=8):
        early = change(change(p, a, art={"layout": "endcard", "from": "drop"}), a, art={"mixed": True})
        count = lambda q: sum(s["clip_id"] == "artwork" for s in q["segments"])
        assert count(early) <= 1
        for where in ({"from": p["cover"]["from"]}, {"layout": "none"}):
            late = change(early, a, art=where)
            check(late, a, TWELVE)
            assert count(late) >= 3 and cut_frames(late) == cut_frames(p)
            again = change(late, a, art={"layout": "endcard", "from": p["cover"]["from"] + 20})      # only the overlay moves
            assert again["segments"] == late["segments"]


def test_one_picture_becomes_the_artwork():
    a = lively()
    p = batch(a, count=1)[0]
    q = change(p, a, segment=3, clip_id="artwork")
    check(q, a, TWELVE)
    assert q["segments"][3] == {**p["segments"][3], "clip_id": "artwork", "path": "/songs/a.jpg", "clip_seconds": None, "src_start": 0}
    assert [s for k, s in enumerate(q["segments"]) if k != 3] == [s for k, s in enumerate(p["segments"]) if k != 3]
    assert change(q, a, segment=3, clip="other")["segments"][3]["clip_id"] != "artwork"
    assert change(q, a, segment=3, clip_id="c4")["segments"][3]["clip_id"] == "c4"
    other = change(q, a, clips="other")
    assert other["segments"][3]["clip_id"] == "artwork" and other["segments"][2]["clip_id"] != q["segments"][2]["clip_id"]
    with pytest.raises(planner.PlanError):               # there are no other moments in a picture
        change(q, a, segment=3, src_start=2)
    with pytest.raises(planner.PlanError, match="no cover art yet"):
        planner.replan({**p, "cover_path": None}, {"path": "/s.wav"}, a, clips(TWELVE), {"segment": 3, "clip_id": "artwork"}, 1)


def test_words_that_go_at_the_drop():
    """They follow the drop. What has a time of its own stays where it is."""
    a = lively()
    p = next(p for p in batch(a) if drop_beat(p) == 16)
    q = change(change(p, a, text="hook", set={"to": "drop"}), a, text="new", set={"text": "now", "from": "drop", "to": 400})
    assert q["hook"]["to"] == "drop" and q["texts"][0]["from"] == "drop"

    def shown(plan):
        return [(t["at"], t["at"] + t["frames"]) for t in planner.describe(plan, a)["texts"]]
    assert shown(q) == [(0, q["drop_frame"]), (q["drop_frame"], 400)]
    later = change(q, a, start_bar=p["start_bar"] + 2)
    assert later["drop_frame"] < q["drop_frame"] and shown(later) == [(0, later["drop_frame"]), (later["drop_frame"], 400)]
    # Without a drop there is nothing to go at, so they stay. And a shorter video never leaves a text without an end.
    assert shown(change(q, a, start_bar=64))[0] == (0, 450)
    assert all(z <= 180 for _, z in shown(change(q, a, seconds=6)))
    for wrong in ("later", 5, None):
        with pytest.raises(planner.PlanError):
            change(p, a, hook={"until": wrong})


@pytest.mark.parametrize("until", ["end", "drop", None])
def test_words_in_plans_from_before_1_2(until):
    a = lively()
    p = batch(a, count=1)[0]
    old = {**without(p, "texts"), "hook": {"text": "old", "style": "outline", "pos": "top", **({"until": until} if until else {})}}
    q = change(old, a, grade="cold")
    assert q["hook"] == {"text": "old", **layers.TEXT, "style": "outline", "to": "drop" if until == "drop" else None}
    assert planner.describe(old, a)["texts"][0]["frames"] == (p["drop_frame"] if until == "drop" else p["frames"])


def test_the_color_can_be_a_little():
    a = lively()
    plans = many(a)
    assert all(p["amount"] == 1 for p in plans)
    # Most videos are left alone or only a bit clearer, and nobody gets an old camera without asking for it.
    grades = Counter(p["grade"] for p in plans)
    assert grades["none"] + grades["punch"] >= .5 * len(plans) and not {"vhs", "night", "red"} & set(grades)
    for name in planner.GRADES:
        q = change(plans[0], a, grade=name, amount=.35)
        assert (q["grade"], q["amount"]) == (name, .35) and without(q, "grade", "amount") == without(plans[0], "grade", "amount")
    for wrong in (-.1, 1.2, "x", None, True):
        with pytest.raises(planner.PlanError):
            change(plans[0], a, amount=wrong)


def test_what_cannot_be_changed_is_said_in_plain_words():
    a = lively()
    p, k = next((p, k) for p in batch(a, transitions=["flash"]) for k, s in enumerate(p["segments"])
                if s["into"]["type"] == "flash" and s["beats"] < 4)
    for kw, words in [
            (dict(segment=0, into="fade"), "first picture has nothing before it"),
            (dict(segment=k + 1, into="flash"), "flash close to this one"),
            (dict(segment=999, clip="other"), "not there any more"), (dict(segment=-1, clip="other"), "not there any more"),
            (dict(segment=1, clip_id="gone"), "not with your clips any more")]:
        with pytest.raises(planner.PlanError, match=words):
            change(p, a, **kw)
    for kw in ({}, dict(nonsense=1), dict(level=2), dict(section=99, level=2), dict(section=0), dict(section=0, level=7), dict(pace="x"),
               dict(flow="x"), dict(transitions="flash"), dict(transitions=["x"]), dict(start_bar="4"), dict(start_bar=float("nan")),
               dict(segment=1), dict(segment=1, into="x"), dict(segment=1, src_start=-3), dict(grade="x"), dict(cover="corner"),
               dict(hook={}), dict(hook={"pos": "x"}), dict(hook="x"), dict(clips="x"), dict(segment=True, clip="other"),
               dict(clip="other"), dict(bars=12), dict(text="hook"), dict(set={"text": "x"}), dict(text=5, set={"text": "x"})):
        with pytest.raises(planner.PlanError):
            change(p, a, **kw)
    with pytest.raises(planner.PlanError, match="too short for another moment"):
        change(batch(a, [.3], count=1)[0], a, [.3], segment=1, clip="other")
    with pytest.raises(planner.PlanError, match="Add some clips"):
        change(p, a, [], clips="other")


def test_changes_on_top_of_each_other():
    """What somebody does in the editor: one thing after another, and it has to hold up every time."""
    a = lively()
    for seed, p in enumerate(batch(a, [6, 9, 4, 12], count=6, seed=8)):
        rng = random.Random(seed)
        for step in range(40):
            i, k = rng.randrange(len(p["sections"])), rng.randrange(1, len(p["segments"]))
            row, total = [], int(beat_places(p)[-1])
            while sum(s["beats"] for s in row) < total:
                row.append({"beats": rng.randint(1, 20), "level": rng.choice([0, 1, 2, 3, 4, None])})
            kw = rng.choice([dict(section=i, level=rng.choice([0, 1, 2, 3, 4, None])), dict(pace=rng.choice(["calm", "auto", "hard"])),
                             dict(start_bar=rng.randrange(120)), dict(seconds=rng.choice([5, 9.7, 15, 31, 60])), dict(flow="other"),
                             dict(clips="other"), dict(transitions=rng.sample(planner.TRANSITIONS, 3)), dict(segment=k, into="zoom"),
                             dict(segment=k, clip="other"), dict(segment=k, clip_id="artwork"), dict(sections=row), dict(sections="auto"),
                             dict(art={"mixed": rng.random() < .5}), dict(art={"layout": rng.choice(["none", "poster", "corner"])}),
                             dict(text="hook", set={"to": rng.choice([None, "drop", 100])})])
            p = change(p, a, [6, 9, 4, 12], seed=step, **kw)
            check_transitions({**p, "transitions": planner.TRANSITIONS})
            if p["drop_frame"] is None or not over_the_drop(p):
                check({**p, "transitions": planner.TRANSITIONS}, a, [6, 9, 4, 12], by_hand=True)
            json.dumps(planner.describe(p, a))


@pytest.mark.parametrize("bpm", [87, 128, 174, 300])
def test_whatever_somebody_does_the_video_stays_a_good_one(bpm):
    """Long chains of changes in songs with odd parts: this is where a picture ran over the end of its clip, stood still
    without the one before it, or was there for the blink of an eye at the end."""
    rng, ten = random.Random(bpm), [10] * 40
    kinds = ["pad", "intro", "build", "drop", "wild", "half"]
    for round_ in range(14):
        a = lively(bpm, [(rng.choice(kinds), rng.choice([1, 2, 4, 7, 8, 16])) for _ in range(rng.randint(4, 9))] + [("drop", 8)])
        for p in batch(a, ten, 2, round_, seconds=rng.choice([7.77, 15, 31.4]), art={"mixed": rng.random() < .5, "over": True}):
            for step in range(6):
                picture = {"segment": rng.randrange(len(p["segments"]))}
                kw = rng.choice([
                    {"sections": [{"beats": rng.randint(1, 13), "level": rng.randint(0, 4)} for _ in range(rng.randint(1, 8))]},
                    {"section": rng.randrange(len(p["sections"])), "level": rng.randint(0, 4)}, {"sections": "auto"},
                    {"seconds": rng.choice([5, 8.13, 15, 40])}, {"flow": rng.choice([*planner.FLOWS, "one"])}, {"slide": 0},
                    {"start_bar": rng.randrange(60)}, {"art": {"mixed": rng.random() < .5}}, {**picture, "clip_id": "artwork"}])
                if "slide" in kw:                        # as far as the drop can go, or as far as it wants to
                    least, most = planner.describe(p, a)["slide"]
                    kw = {"slide": rng.choice([b for b in (least, most, 1, -1) if b and least <= b <= most] or [None])}
                p = change(p, a, ten, step, **(kw if None not in kw.values() else {"pace": "hard"}))
                check(p, a, ten, by_hand=True)


def test_a_clip_was_deleted_since():
    """The video still plays in the editor's plan, and every change works with the clips that are left."""
    a, plans = one_of_each()
    for p in plans:
        gone = p["segments"][len(p["segments"]) // 2]["clip_id"]
        left = [c for c in clips(TWELVE) if c["id"] != gone]
        k = next(k for k, s in enumerate(p["segments"]) if s["clip_id"] == gone)
        assert planner.describe(p, a, left)["segments"][k]["clip_seconds"] == p["segments"][k]["clip_seconds"]
        for kw in (dict(segment=k, clip="other"), dict(segment=k, clip_id=left[0]["id"]), dict(section=0, level=2), dict(section=0, level=4),
                   dict(sections=[{"beats": 7, "level": 0}, {"beats": 9, "level": 3}]), dict(pace="hard"), dict(pace="calm"), dict(start_bar=p["start_bar"] + 2),
                   dict(seconds=22), dict(flow="other"), dict(flow="stutter"), dict(clips="other"), dict(transitions=["fade"]), dict(grade="warm")):
            q = planner.replan(p, ART, a, left, kw, 3)
            check_parts(q, by_hand=True)
            check_transitions(q)
            if {"start_bar", "flow", "clips"} & set(kw) or "segment" in kw and p["segments"][k + 1:k + 2] != p["segments"][k:k + 1]:
                changed = q["segments"] if "segment" not in kw else q["segments"][k:k + 1]
                assert gone not in {s["clip_id"] for s in changed}
        assert planner.replan(p, ART, a, left, dict(segment=k, src_start=1), 3)["segments"][k]["src_start"] <= 1


def test_the_beat_was_put_right_since():
    """Moved the grid after the video was made: it stays as it is until its cuts change, then it follows the new grid."""
    a = lively()
    p = next(p for p in batch(a) if p["start_bar"] > 4)
    moved = {**a, "first_downbeat": a["first_downbeat"] + .08, "drops": [d + .08 for d in a["drops"]]}
    assert change(p, moved, grade="mono") == {**p, "grade": "mono"}
    q = change(p, moved, start_bar=p["start_bar"])
    check(q, moved, TWELVE)
    assert abs(q["start"] - p["start"] - .08) < 1e-5


# ---------------------------------------------------------------- videos from before 1.1

def old_plan(a, flash=True, start=(4, 8, 4)):
    """The way 1.0 saved them: no flow, no sections, no transitions, whole beats, one long picture per two bars."""
    beats = [*start, 1, 1, 1, 1, 2, 2, 2, 2, 4]
    edges = [round(b * a["beat"] * FPS) for b in np.cumsum([0, *beats])]
    ids = [0, 5, 2, 7, 9, 0, 5, 8, 10, 11, 7, 2]
    return {"song_path": "/songs/a.wav", "cover_path": "/songs/a.jpg", "fps": FPS, "width": 1080, "height": 1920,
            "start": round(a["first_downbeat"] + 28 * 4 * a["beat"], 6), "frames": edges[-1], "bpm": a["bpm"], "bars": 8,
            "kind": "drop", "drop_frame": edges[len(start)], "flash": flash,
            "segments": [{"clip_id": f"c{c}", "path": f"/clips/{c}.mp4", "src_start": 1.5, "frames": z - y, "zoom": 1.08}
                         for c, y, z in zip(ids, edges, edges[1:])],
            "hook": {"text": "old words", "style": "outline", "pos": "top"},
            "cover": {"layout": "corner", "from_frame": 0}, "grade": "none"}


def test_an_old_video_can_be_shown_and_changed():
    a = lively()
    for flash in (True, False):
        p = old_plan(a, flash=flash)
        d = planner.describe(p, a, clips(TWELVE))
        assert d["flow"] == "old" and d["flows"]["old"] == "As it was" and len(d["flows"]) > 3
        assert d["start_bar"] == 28 and [(s["beats"], s["level"]) for s in d["sections"]] == [(8, 1), (8, 1), (8, 3), (8, 2)]
        assert [s["name"] for s in d["sections"]] == ["Build-up", "Build-up", "Drop", ""]
        assert [s["beats"] for s in d["segments"]] == [4, 8, 4, 1, 1, 1, 1, 2, 2, 2, 2, 4] and d["beats"] == 32
        assert [s["into"] for s in d["segments"]] == ["cut"] * 3 + ["flash" if flash else "zoom"] + ["cut"] * 8    # as it looked
        assert d["segments"][1]["clip_seconds"] == 30 and planner.describe(p, a)["segments"][1]["clip_seconds"] is None
        assert (d["art"]["layout"], d["art"]["at"], d["art"]["frames"], d["amount"]) == ("corner", 0, p["frames"], 1)
        d = planner.describe(old_plan(a, flash, (4, 4, 8)), a)
        assert [s["level"] for s in d["sections"]] == [1, 0, 3, 2]
        # Pictures and cuts stay until something about them is changed.
        q = change(p, a, grade="mono")
        assert as_they_were(q["segments"]) == p["segments"]
        assert q["grade"] == "mono" and q["flash"] is False and q["segments"][3]["into"]["type"] == ("flash" if flash else "zoom")
        # One part: the rest stays, and a picture that ran over its edge is cut there and shows the same.
        q = change(p, a, section=3, level=4)
        n = beat_places(q).index(24)
        assert as_they_were(q["segments"][:n]) == p["segments"][:beat_places(q).index(24)] and 9 <= len(q["segments"]) - n <= 16
        for old in (p, old_plan(a, flash, (4, 4, 8))):   # the screen sends all of them, and a level only for those set by hand
            sent = [{"beats": 8, "level": level} for level in (None, None, None, 4)]
            assert change(old, a, sections=sent) == change(old, a, section=3, level=4)
            assert as_they_were(change(old, a, seconds=15)["segments"])[:11] == old["segments"][:11]     # longer: only the end is new
            assert as_they_were(change(old, a, seconds=10)["segments"])[:10] == old["segments"][:10]
        q = change(p, a, section=0, level=2)
        n, edge = beat_places(q).index(8), round(8 * a["beat"] * FPS)
        s, whole = p["segments"][1], cut_frames(p)[2]
        rest = {**s, "src_start": round(s["src_start"] + (edge - cut_frames(p)[1]) / FPS, 4), "frames": whole - edge}
        assert as_they_were(q["segments"][n:]) == [rest, *p["segments"][2:]]
        # Something bigger makes it a video of today, with the clips it had.
        q = change(p, a, start_bar=30)
        check(q, a, TWELVE, by_hand=True)
        assert q["flow"] != "old" and len(moments(p) & moments(q)) >= .6 * len(moments(p))
        for kw in (dict(seconds=25), dict(flow="other"), dict(pace="hard"), dict(clips="other"), dict(transitions=["fade"]),
                   dict(segment=4, clip="other"), dict(segment=4, into="whip"), dict(section=0, level=None), dict(sections="auto"),
                   dict(art={"mixed": True}), dict(text="new", set={"text": "x"})):
            q = change(p, a, **kw)
            json.dumps(planner.describe(q, a))
            assert sum(s["frames"] for s in q["segments"]) == q["frames"]


def as_they_were(segments):
    """Without what 1.0 did not write down."""
    return [without(s, "beats", "into", "clip_seconds") for s in segments]


def test_a_video_from_1_1_can_be_shown_and_changed():
    """Two bars for every part, whole bars, a hook "until" and artwork "from_frame" on."""
    a = lively()
    p = {**change(old_plan(a), a, grade="mono"), "flow": "drums"}
    old = {**without(p, "texts", "seconds", "amount"), "sections": [without(s, "beats", "name") for s in p["sections"]],
           "hook": {"text": "words", "style": "big_center", "pos": "center", "until": "end"},
           "cover": {"layout": "endcard", "from_frame": 250}}
    old["sections"][2]["own"] = True
    d = planner.describe(old, a)
    assert [(s["at"], s["beats"], s["own"]) for s in d["sections"]] == [
        (round(b * a["beat"] * FPS), 8, b == 16) for b in (0, 8, 16, 24)]
    assert (d["art"]["at"], d["art"]["frames"]) == (250, old["frames"] - 250) and (d["texts"][0]["at"], d["texts"][0]["frames"]) == (0, 250)
    q = change(old, a, grade="cold")
    assert q["segments"] == p["segments"] and q["sections"] == [{**s, "own": k == 2} for k, s in enumerate(p["sections"])]
    q = change(old, a, sections=[{"beats": 16, "level": 1}, {"beats": 10, "level": 3}, {"beats": 6, "level": 2}])
    assert outside(q, (24, 26)) == outside({**q, "segments": p["segments"]}, (24, 26))
    q = change(old, a, seconds=15)
    assert q["old_grade"] and "old_grade" not in change(q, a, grade="mono")      # the colours of 1.1, until somebody picks others
    check(without(q, "old_grade"), a, TWELVE, by_hand=True)
    assert q["segments"][:6] == p["segments"][:6] and q["cover"]["from"] > 300 and q["hook"]["to"] == q["cover"]["from"]


def test_pictures_of_an_older_video_stay_when_something_else_changes():
    """An older version heard other parts in the song. The page sends null for every part that nobody touched."""
    a = lively()
    p = change(old_plan(a), a, grade="mono")
    p["sections"][1].update(level=2, auto=2)             # the track wants 1 there now
    heard = [(s["beats"], s["level"]) for s in p["sections"]]
    assert heard == [(8, 1), (8, 2), (8, 3), (8, 2)] != [(s["beats"], s["auto"]) for s in p["sections"]]
    q = change(p, a, sections=[{"beats": 8, "level": None}, {"beats": 8, "level": None}, {"beats": 10, "level": 3}, {"beats": 6, "level": 2}])
    assert [(s["beats"], s["level"], s["own"]) for s in q["sections"]] == [(8, 1, False), (8, 2, False), (10, 3, True), (6, 2, True)]
    assert outside(q, (24, 26)) == outside(p, (24, 26))
    for seconds in (9, 10.5, 20):
        q = change(p, a, seconds=seconds)
        n = beat_places(p).index(20 if seconds < 11 else 28)
        assert [s["level"] for s in q["sections"]][:3] == [1, 2, 3] and q["segments"][:n] == p["segments"][:n]


def words_on(plan, frame):
    """The words of one frame as the video gets them."""
    out = Image.new("RGBA", (270, 480), "#787878")
    for thing in render._on_top(plan):
        if thing.kind == "text" and thing.first <= frame < thing.last:
            img, at = textart.on_frame(thing.about, "text", 270, 480, box=thing.box)
            out.alpha_composite(img, at)
    return np.asarray(out.convert("L")).astype(int)


@pytest.mark.parametrize("layout,start", [("none", 0), ("corner", 0), ("endcard", 250), ("center", 0), ("poster", 250)])
def test_the_words_of_an_old_video_stay_as_they_were(layout, start):
    """1.1 had less room for them next to the artwork. The editor shows them as a video of today, and so does the next change."""
    a = lively()
    for style in ("outline", "white_box", "black_box", "big_center"):
        if style == "big_center" and start:
            continue                                                         # those had two sizes: now they go when it comes
        for text in (LONG, "wait for the drop", "one more \U0001f525 for\n\nthe crew at the back who never stop"):
            old = {**old_plan(a), "hook": {"text": text, "style": style, "pos": "top"}, "cover": {"layout": layout, "from_frame": start}}
            new = change(old, a, grade="mono")
            for frame in (start - 10, start + 10) if start else (10,):
                was, now = words_on(old, frame), words_on(new, frame)
                seen, other = np.abs(was - 120).mean(), np.abs(was - now).mean()
                assert seen > 2 and other < .1 * seen, (style, text, frame)          # one more line, or smaller: .4 and up
            shown = planner.describe(old, a)["texts"][0]
            assert all(shown[k] == new["hook"][k] for k in ("text", "size", "pos"))


def test_describe_tells_the_editor_everything():
    a, plans = one_of_each()
    for p in plans:
        p = change(p, a, text="new", set={"text": "more", "from": 60, "to": 90})
        before = copy.deepcopy(p)
        d = planner.describe(p, a)
        json.dumps(d)
        assert p == before
        assert set(d) == {"slide", "one", "fade", "start", "start_bar", "last_start_bar", "seconds", "most_seconds", "beats", "frames", "fps", "bpm", "beat",
                          "drop_frame",
                          "flow", "flows", "pace", "transitions", "sections", "segments", "texts", "art", "has_art", "grade", "amount"}
        assert d["seconds"] == 15 and d["most_seconds"] == 60 and d["frames"] == 450 and d["has_art"]
        assert d["start"] == p["start"]  # the second of the song that the page plays from while the film is being made
        assert d["beats"] == pytest.approx(15 / a["beat"], abs=.001)
        assert planner.windows(a, 15)[0]["frames"] == 450 and d["last_start_bar"] == max(w["start_bar"] for w in planner.windows(a, 15))
        assert [s["at"] for s in d["segments"]] == cut_frames(p)[:-1] and [s["into"] for s in d["segments"]] == [
            s["into"]["type"] for s in p["segments"]]
        assert set(d["segments"][0]) == {"at", "frames", "beats", "clip_id", "src_start", "clip_seconds", "into"}
        assert [without(s, "at", "frames") for s in d["sections"]] == p["sections"]
        assert {s["at"] for s in d["sections"]} <= set(cut_frames(p)) and sum(s["frames"] for s in d["sections"]) == p["frames"]
        assert d["flow"] in d["flows"] and set(d["flows"].items()) <= set(planner.FLOWS.items())
        hook, more = d["texts"]
        assert without(hook, "at", "frames") == {"id": "hook", **p["hook"]} and (hook["at"], hook["frames"]) == (0, 450)
        assert without(more, "at", "frames") == p["texts"][0] and (more["at"], more["frames"]) == (60, 30)
        assert set(d["art"]) == {*layers.ART, "at", "frames"} and d["art"]["at"] == p["cover"]["from"]
        assert (d["grade"], d["amount"]) == (p["grade"], 1)
    assert planner.describe({**p, "cover_path": None}, a)["art"] is None
    short = song(bpm=174., seconds=32 * 60 / 174, first=0., drops=())
    d = planner.describe(batch(short, count=1)[0], short)
    assert d["most_seconds"] == 11 and d["last_start_bar"] == 0


def test_the_shapes_on_offer_suit_that_part_of_the_song():
    a = lively()
    p = batch(a, count=1)[0]

    def offered(start_bar, seconds=15):
        return set(planner.describe(change(p, a, start_bar=start_bar, seconds=seconds), a)["flows"])
    assert offered(66) == {"drift"}                      # only a pad
    assert not offered(56) & {"drift", "freeze", "runup", "quick", "breakdown"}            # drums that stop, no drop
    assert offered(28) >= {"freeze", "runup", "drums"} and not offered(28) & {"straight", "quick", "drift"}
    assert "straight" in offered(32) and "quick" in offered(30)


def test_quick_enough_to_drag_with():
    """The editor asks after every drag, and a whole month is planned while somebody waits. Far more than it takes."""
    a, plans = one_of_each()
    clock = time.perf_counter()
    batch(a, [10] * 60, count=30)
    assert time.perf_counter() - clock < 5
    clock = time.perf_counter()
    for p in plans:
        planner.replan(p, ART, a, clips(TWELVE), {"section": 0, "level": 3}, 1)
        planner.describe(p, a)
    assert (time.perf_counter() - clock) / len(plans) < .3


def test_labels_are_short_and_plain():
    assert len(planner.FLOWS) >= 8 and all(0 < len(label) <= 24 and "-" not in label for label in planner.FLOWS.values())


# ---------------------------------------------------------------- 1.6: the ending, a single clip, and the drop that can be dragged

def test_the_artwork_is_never_the_small_one_by_itself():
    a = lively()
    for options in ({}, {"ending": {"above": "Nova"}}, {"one": True}):
        assert "corner" not in {p["cover"]["layout"] for p in batch(a, count=20, **options)}
    assert {p["cover"]["layout"] for p in batch(a, count=4, art_look={"layout": "corner", "size": 2.})} == {"corner"}     # unless they want it


def test_the_ending_by_itself():
    a, words = lively(), {"above": "Nova", "below": "out  now"}
    for p in batch(a, count=8, ending=words):
        check(p, a, TWELVE)
        name, under = p["texts"]
        assert (name["text"], name["pos"], under["text"], under["pos"]) == ("Nova", "above", "out now", "below")
        assert p["cover"]["layout"] == "endcard" and layers.when(name, p) == layers.when(under, p) == layers.when(p["cover"], p)
        assert layers.when(p["hook"], p)[1] == p["cover"]["from"], "the hook goes when the name comes"
        moved = change(p, a, art={"from": p["cover"]["from"] - 40})
        assert layers.when(moved["texts"][0], moved)[0] == p["cover"]["from"] - 40 and moved["hook"]["to"] == p["cover"]["from"] - 40
        longer = change(p, a, seconds=22)
        assert layers.when(longer["texts"][1], longer) == layers.when(longer["cover"], longer) and longer["cover"]["from"] > 450
        alone = change(p, a, ending={"below": ""})
        assert [t["pos"] for t in alone["texts"]] == ["above"]
        assert [t["text"] for t in change(alone, a, ending={"above": "Nova 2", "below": "June 5"})["texts"]] == ["Nova 2", "June 5"]
    look = {"above": {"style": "neon", "size": 1.4, "anim": "pop"}}
    p, = batch(a, count=1, ending=words, ending_look=look, art_look={"layout": "center", "size": 1.2, "soft": False})
    assert p["texts"][0].items() >= look["above"].items() and (p["cover"]["layout"], p["cover"]["size"], p["cover"]["soft"]) == ("center", 1.2, False)
    assert not batch(a, count=1, ending=words, art={"over": False})[0]["texts"]
    bare, = planner.plan_batch({**SONG, "cover_path": None}, a, clips(TWELVE), 1, 1, {"ending": words})
    assert 225 < layers.when(bare["texts"][0], bare)[0] < 420                                        # without a cover: only the words
    for wrong in ({}, None, {"middle": "x"}, {"above": 5}):
        with pytest.raises(planner.PlanError):
            change(p, a, ending=wrong)


def run_through(plan):
    """The clip of a single-clip video and the moment it would start at, seen from every segment of it."""
    return {(s["clip_id"], round(s["src_start"] - at / FPS, 1)) for s, at in zip(plan["segments"], cut_frames(plan)) if s["clip_id"] != "artwork"}


def test_one_clip_as_the_whole_video():
    a, lengths = lively(), [40, 60, 33, 8]
    plans = batch(a, lengths, 5, one=True, art={"over": True, "mixed": True})
    shown = []
    for p in plans:
        check(p, a, lengths)
        (clip, start), = run_through(p)
        assert clip != "c3" and p["flow"] == "one" and any(s["clip_id"] == "artwork" for s in p["segments"])
        assert p["segments"][cut_frames(p).index(p["drop_frame"])]["into"]["type"] != "cut"            # something happens on the drop
        assert all(clip != c or abs(start - s) > 14.9 for c, s in shown), "every video shows something else"
        shown.append((clip, start))
        plain = change(p, a, lengths, art={"mixed": False})
        assert len(plain["segments"]) <= 2 and run_through(plain) == {(clip, start)}
        assert run_through(change(p, a, lengths, pace="hard")) == {(clip, start)}
        assert run_through(change(p, a, lengths, segment=0, clip_id="c1", src_start=7.)) == {("c1", 7.)}
        assert {c for c, _ in run_through(change(p, a, lengths, clips="other"))} != {clip}
        many = change(p, a, lengths, flow="other")
        check(many, a, lengths)
        assert many["flow"] in planner.FLOWS and len(many["segments"]) > 6
        back = change(many, a, lengths, flow="one", clip_id="c0")
        assert {c for c, _ in run_through(back)} == {"c0"} and back["drop_frame"] == p["drop_frame"]
        d = planner.describe(p, a)
        assert d["one"] and d["flows"]["one"] == "One clip"
    assert len({clip for clip, _ in shown[:3]}) == 3                      # three videos, three clips


def test_one_clip_that_is_too_short_starts_over_on_the_drop():
    a = lively()
    for lengths in ([9.], [3.], [.9]):
        for p in batch(a, lengths, 3, one=True):
            check(p, a, lengths)
            assert p["drop_frame"] in cut_frames(p)


def test_the_drop_goes_and_everything_with_it():
    a = lively()
    for seed, p in enumerate(batch(a, count=10, seed=6, ending={"above": "Nova"})):
        p = change(p, a, text="new", set={"text": "hey", "from": p["drop_frame"] - 10, "to": p["drop_frame"] + 50})
        p = change(p, a, section=len(p["sections"]) - 1, level=2)
        least, most = planner.describe(p, a)["slide"]
        assert least <= -1 and most >= 1
        for by in {least, -1, 1, most}:
            q, bar = change(p, a, seed=seed, slide=by), 4 * a["beat"] * FPS
            check(q, a, TWELVE, by_hand=True)
            shift = q["drop_frame"] - p["drop_frame"]
            assert abs(shift - by * bar) <= 1 and q["start_bar"] == p["start_bar"] - by and q["frames"] == p["frames"]
            # The same pictures at the same moments of the song, but for the end that was cut off, or made for an end.
            before, after = (dict(zip(cut_frames(x), x["segments"])) for x in (p, q))
            stays = [f for f in before if 0 <= f + shift < q["frames"] + min(shift, 0) - 2.2 * bar]
            assert len(stays) > 2 or by in (least, most)
            for f in stays:
                same = after[min(after, key=lambda g: abs(g - f - shift))]
                assert same["clip_id"] == before[f]["clip_id"] and abs(same["src_start"] - before[f]["src_start"]) < .04
                assert abs(same["frames"] - before[f]["frames"]) <= 1
            hey, was = q["texts"][-1], p["texts"][-1]
            assert (hey["from"], hey["to"]) == (max(0, was["from"] + shift), min(was["to"] + shift, q["cover"]["from"]))   # not on the ending
            assert layers.when(q["texts"][0], q) == layers.when(q["cover"], q) and layers.when(q["cover"], q)[0] <= q["frames"] - 45
            assert q["hook"]["to"] == q["cover"]["from"]
            for more in ({"soft": False}, {"size": 1.2}, {"layout": "center"}):          # and it keeps that place
                assert change(q, a, art=more)["cover"]["from"] == q["cover"]["from"]
        for wrong in (0, most + 1, least - 1, None, .5):
            with pytest.raises(planner.PlanError):
                change(p, a, slide=wrong)
    one, = batch(a, [50, 60], 1, one=True)
    (clip, start), = run_through(one)
    gone = change(one, a, [50, 60], slide=-1)
    (same, later), = run_through(gone)
    assert same == clip and abs(later - start - 4 * a["beat"]) < .11      # the clip goes along too


def test_there_and_back_again():
    """The drop goes one way and then back: the ending is where it was, and no text became a flash."""
    a = lively()
    for p in batch(a, count=6, ending={"above": "Nova"}):
        least, most = planner.describe(p, a)["slide"]
        for by in (most, least, -1, 1):
            there = change(p, a, slide=by)
            assert .7 * p["frames"] <= there["cover"]["from"] <= p["frames"] - 45, "it lies over the new pictures, or is cut off"
            back = change(there, a, slide=-by)
            assert abs(back["cover"]["from"] - p["cover"]["from"]) <= 42 and back["hook"]["to"] == back["cover"]["from"]
    p = change(p, a, art={"from": p["drop_frame"] + 60})                   # by hand: it stays at the drop
    assert change(p, a, slide=1)["cover"]["from"] == pytest.approx(p["cover"]["from"] + 41, abs=1)
    least, most = planner.describe(p, a)["slide"]
    for start, end in ((20, 80), (None, 60), (300, 340), (400, None), (30, 40)):
        q = change(p, a, text="new", set={"text": "hey", "from": start, "to": end})
        was = layers.when(q["texts"][-1], q)
        for by in range(least, most + 1):
            if by:
                moved = change(q, a, slide=by)
                (first, last), shift = layers.when(moved["texts"][-1], moved), moved["drop_frame"] - q["drop_frame"]
                assert last - first >= min(30, was[1] - was[0]) and 0 <= first < last <= 450, (start, end, by)
                if was[0] + shift >= 0 and was[1] + shift <= 450 and None not in (start, end):
                    assert (first, last) == (was[0] + shift, was[1] + shift)


def test_an_own_text_never_ends_up_on_the_ending():
    a = lively()
    for p in batch(a, count=4, ending={"above": "Nova"}):
        p = change(p, a, text="new", set={"text": "hey", "from": 285, "to": p["cover"]["from"]})
        for by in range(planner.describe(p, a)["slide"][0], planner.describe(p, a)["slide"][1] + 1):
            if by:
                q = change(p, a, slide=by)
                first, last = layers.when(q["texts"][-1], q)
                assert last - first >= 30 and last <= q["cover"]["from"], by


def test_the_way_in_that_was_picked_stays_in_a_single_clip():
    a = lively()
    for length in (12., 40.):
        for seed in range(5):
            p, = planner.plan_batch(SONG, a, clips([length]), 1, seed, {"one": True})
            p = change(p, a, [length], segment=cut_frames(p).index(p["drop_frame"]), into="glitch")
            for wish in ({"slide": 1}, {"slide": -1}, {"seconds": 17}, {"art": {"mixed": True}}, {"segment": 0, "src_start": .5}, {"clips": "other"}):
                q = change(p, a, [length], **wish)
                assert q["segments"][cut_frames(q).index(q["drop_frame"])]["into"]["type"] == "glitch", wish


def test_the_drop_stays_when_the_beat_was_put_right_since():
    a = lively()
    p, = batch(a, count=1)
    for now in ({**a, "bpm": 172., "beat": 60 / 172}, {**a, "first_downbeat": a["first_downbeat"] + a["beat"]}):
        assert planner.describe(p, now)["slide"] == [0, 0]
        with pytest.raises(planner.PlanError):
            change(p, now, slide=1)


def clip_at(plan):
    """{frame: second of the clip} for every picture that is no artwork."""
    return {at: s["src_start"] for s, at in zip(plan["segments"], cut_frames(plan)) if s["clip_id"] != "artwork"}


def test_a_short_single_clip_keeps_its_moments():
    """It starts over at the drop, and what is seen there is a moment of its own: it can be chosen, and nothing else changes it."""
    a = lively()
    for length in (14., 12., 8.):
        p, = batch(a, [length], 1, one=True)
        drop, was = p["drop_frame"], clip_at(p)
        chosen = change(p, a, [length], segment=cut_frames(p).index(drop), src_start=1.)
        check(chosen, a, [length])
        assert clip_at(chosen)[drop] == 1 and all(clip_at(chosen)[f] == t for f, t in was.items() if f < drop)
        for by in (-1, 1):
            q = change(chosen, a, [length], slide=by)
            check(q, a, [length], by_hand=True)
            assert clip_at(q)[q["drop_frame"]] == 1
        mixed = change(chosen, a, [length], art={"mixed": True})
        assert clip_at(mixed)[drop] == 1 and any(s["clip_id"] == "artwork" for s in mixed["segments"])
        assert clip_at(change(mixed, a, [length], art={"mixed": False})) == clip_at(chosen)
        if length == 14:                                                   # the others have not enough left for that
            assert clip_at(change(chosen, a, [length], seconds=17))[drop] == 1


def test_a_single_clip_with_the_artwork_put_in_by_hand():
    a = lively()
    p, = batch(a, [9.], 1, one=True)
    k = cut_frames(p).index(p["drop_frame"])
    q = change(p, a, [9.], segment=k, clip_id="artwork")
    assert [s["clip_id"] == "artwork" for s in q["segments"]] == [i == k for i in range(len(p["segments"]))]
    for wish in ({"slide": 1}, {"slide": -1}, {"seconds": 20}, {"clips": "other"}):
        after = change(q, a, [9.], **wish)
        assert next(s["clip_id"] for s, at in zip(after["segments"], cut_frames(after)) if at == after["drop_frame"]) == "artwork", wish
        assert clip_at(after), wish
    for i in range(len(p["segments"])):                                    # all of it, and then the drop goes
        p = change(p, a, [9.], segment=i, clip_id="artwork")
    assert clip_at(change(p, a, [9.], slide=1))


def test_words_at_the_end_for_a_video_without_artwork():
    a = lively()
    model, = batch(a, count=1, ending={"above": "Nova", "below": "out now"})
    for cover in (SONG["cover_path"], None):
        bare, = planner.plan_batch({**SONG, "cover_path": cover}, a, clips(TWELVE), 1, 1, {"art": {"over": False}})
        both = {**bare, **planner.words_of(model, bare)}
        for text in both["texts"]:
            assert 225 < layers.when(text, both)[0] < 420, "it stands there from the first second"
        assert "cover" not in planner.words_of(bare, model)


def test_only_the_words_at_the_end_for_another_video():
    a = lively()
    model, other = batch(a, count=2, ending={"above": "Nova", "below": "out now"})
    model = change(model, a, ending={"below": "Friday"})
    other = change(other, a, text="new", set={"text": "mine", "from": 20, "to": 90})
    both = {**other, **planner.ending_of(model, other)}
    check(both, a, TWELVE, by_hand=True)
    assert [t["text"] for t in both["texts"]] == ["mine", "Nova", "Friday"] and len({t["id"] for t in both["texts"]}) == 3
    assert both["hook"] == other["hook"] and [t["text"] for t in other["texts"]] == ["Nova", "out now", "mine"]
    none = change(change(model, a, ending={"below": ""}), a, ending={"above": ""})
    assert [t["text"] for t in planner.ending_of(none, other)["texts"]] == ["mine"]
    bare, = planner.plan_batch({**SONG, "cover_path": None}, a, clips(TWELVE), 1, 1, {"ending": {"below": "soon"}, "art": {"over": False}})
    assert [t["text"] for t in bare["texts"]] == ["soon"], "a song without artwork has no artwork to switch off"


def test_the_music_comes_and_goes():
    a = lively()
    p, = batch(a, count=1, fade={"out": 2})
    assert p["fade"] == {"in": 0, "out": 2} and change(p, a, fade={"in": 1.5})["fade"] == {"in": 1.5, "out": 2} == planner.describe(
        change(p, a, fade={"in": 1.5}), a)["fade"]
    for wrong in ({}, None, {"in": -1}, {"in": 5.1}, {"in": "1"}, {"up": 1}):
        with pytest.raises(planner.PlanError):
            change(p, a, fade=wrong)
    assert planner.describe(old_plan(a), a)["fade"] == {"in": 0, "out": 0}
