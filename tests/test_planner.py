"""Cut plans: on the beat to half a frame, inside the song, as fast as the music, and no two videos alike."""
import copy
import json
import math
import random

import numpy as np
import pytest

from postman import planner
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
    return batch(a, lengths, count, seed, only_drops=False, **options)


PICTURES = {0: (1, 1), 1: (2, 2), 2: (3, 5), 3: (6, 8), 4: (9, 16)}      # in two bars, per level


def check(plan, a, lengths):
    """Everything that must hold for any plan."""
    json.dumps(plan)
    bar = 4 * a["beat"]
    assert set(plan) == {"song_path", "cover_path", "fps", "width", "height", "start", "start_bar", "frames", "bpm", "bars",
                         "kind", "drop_frame", "flow", "pace", "transitions", "sections", "segments", "hook", "cover", "grade",
                         "flash"}
    assert plan["bars"] in (8, 12, 16) and plan["flow"] in planner.FLOWS and plan["pace"] in planner.PACES
    assert plan["frames"] / FPS < 58
    assert plan["start"] >= 0 and plan["start"] + plan["frames"] / FPS <= a["duration"] + 1e-6
    assert abs(plan["start"] - a["first_downbeat"] - plan["start_bar"] * bar) < 1e-4
    assert sum(s["frames"] for s in plan["segments"]) == plan["frames"]
    assert abs(plan["frames"] - plan["bars"] * bar * FPS) <= 1
    cuts, places = cut_frames(plan), beat_places(plan)
    for at, beats, s in zip(cuts, places, plan["segments"]):
        assert set(s) - {"still"} == {"clip_id", "path", "clip_seconds", "src_start", "frames", "beats", "zoom", "into"}
        # Every cut within half a frame of a beat, or of a half beat.
        assert beats * 2 == int(beats * 2) and abs(at - beats * a["beat"] * FPS) <= .5 + 1e-6
        length = lengths[int(s["clip_id"][1:])]
        assert s["frames"] > 0 and 1.0 <= s["zoom"] <= 1.15 and s["src_start"] >= 0 and s["clip_seconds"] == length
        # Too short: loops from its start. A picture that stands still needs one frame only.
        assert s["src_start"] + (1 if s.get("still") else s["frames"]) / FPS <= length + 1e-3 or s["src_start"] == 0
    for before, s in zip(plan["segments"], plan["segments"][1:]):
        if "still" in s:                                 # it stops where the picture was, without a jump in size
            end = before["src_start"] + before["frames"] / FPS
            looped = before["frames"] / FPS > s["clip_seconds"] - .2
            assert -.09 < s["src_start"] - end < .001 and before["zoom"] == s["zoom"] == 1 or looped
    assert places[-1] == 4 * plan["bars"]
    if plan["drop_frame"] is not None:
        assert plan["drop_frame"] in cuts
        t = plan["start"] + plan["drop_frame"] / FPS
        assert min(abs(t - d) for d in a["drops"]) <= .5 / FPS + 1e-5
        assert len(lengths) == 1 or not over_the_drop(plan), "the picture has to change on the drop"
    check_speed(plan)
    check_transitions(plan)
    assert plan["cover"]["from_frame"] in cuts
    assert plan["hook"]["style"] in planner.STYLES and plan["hook"]["pos"] in planner.PLACES
    assert plan["cover"]["layout"] in {"none", *planner.COVERS} and plan["grade"] in planner.GRADES
    assert plan["flash"] is False                        # only for plans from before 1.1


def check_speed(plan):
    """Every two bars start with a cut and have as many pictures as their level says."""
    places = beat_places(plan)
    assert len(plan["sections"]) == plan["bars"] // 2
    for i, section in enumerate(plan["sections"]):
        assert set(section) == {"level", "auto", "own"} and 8 * i in places
        low, high = PICTURES[section["level"]]
        inside = [k for k, b in enumerate(places[:-1]) if 8 * i <= b < 8 * i + 8]
        drop = plan["drop_frame"] and places[cut_frames(plan).index(plan["drop_frame"])]
        if any("still" in plan["segments"][k] for k in inside):
            low -= 1                                     # the picture before a freeze is made long enough to be seen
        if drop != 8 * i + 4:                            # a drop in the middle of the two bars is a cut of its own
            assert low <= len(inside) and sum(k == inside[0] or not same_picture(plan, k) for k in inside) <= high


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
    """The number of the shot on the drop when it shows the same clip as the shot before it."""
    i, ids = cut_frames(plan).index(plan["drop_frame"]) if plan["drop_frame"] else 0, [s["clip_id"] for s in plan["segments"]]
    return i if i and ids[i] == ids[i - 1] else 0


def cut_frames(plan):
    return np.cumsum([0] + [s["frames"] for s in plan["segments"]]).tolist()


# ---------------------------------------------------------------- windows

def test_windows_are_on_bars_and_inside_the_song():
    a = song()
    for bars in (8, 12, 16):
        found = planner.windows(a, bars)
        assert len(found) == a["bars"] - bars + 1
        assert [w["score"] for w in found] == sorted((w["score"] for w in found), reverse=True)
        for w in found:
            assert set(w) == {"start", "start_bar", "bars", "kind", "drop_bar", "levels", "score"}
            n = (w["start"] - a["first_downbeat"]) / (4 * a["beat"])
            assert abs(n - round(n)) < 1e-9 and w["start"] + bars * 4 * a["beat"] <= a["duration"] + 1 / FPS
            inside = [d for d in (32, 96) if round(n) <= d < round(n) + bars]
            assert (w["drop_bar"] is None) == (not inside) and (w["kind"] == "drop") == bool(inside)
            if inside:
                assert round(n) + w["drop_bar"] in inside
        assert found[0]["kind"] == "drop" and found[0]["drop_bar"] in (4, 8)       # a build first, then the drop
    kinds = {w["kind"] for w in planner.windows(a, 8)}
    assert kinds == {"drop", "build", "loud", "quiet"}


@pytest.mark.parametrize("bpm", [174., 172.5, 87., 40., 300.])
def test_a_loop_of_exactly_eight_bars_is_enough(bpm):
    a = song(bpm=bpm, seconds=32 * 60 / bpm, first=0., drops=())
    assert len(planner.windows(a, 8)) == 1 and planner.windows(a, 12) == []
    plan, = batch(a, count=1)
    check(plan, a, TWELVE)


def test_too_short_silent_or_without_clips_is_said_in_plain_words():
    with pytest.raises(planner.PlanError, match="too short.*12 seconds"):
        batch(song(seconds=9., drops=()))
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


def test_cut_speed_follows_the_song():
    a = lively()
    seen = {}
    for seed in range(4):
        for p in anywhere(a, seed=seed):
            for i, s in enumerate(p["sections"]):
                kinds = a["kinds"][p["start_bar"] + 2 * i:][:2]
                lifted = i == 0 or p["flow"] == "runup"  # the first picture never stands for two bars
                if kinds[0] == kinds[1] and not lifted:
                    seen.setdefault(kinds[0], set()).add(s["level"])
                assert s["auto"] == s["level"] and not s["own"]
    assert seen["pad"] == {0} and seen["intro"] == {0}
    assert seen["half"] == {2} and seen["drop"] == {3} and seen["wild"] == {4}
    assert seen["build"] <= {1, 2}


def test_the_pace_moves_everything_one_step():
    a = lively()
    auto, calm, hard = (batch(a, pace=pace) for pace in ("auto", "calm", "hard"))
    for p, c, h in zip(auto, calm, hard):
        assert p["start"] == c["start"] == h["start"] and p["flow"] == c["flow"] == h["flow"]
        for s, t, u in zip(p["sections"], c["sections"], h["sections"]):
            assert t["level"] == max(0, s["level"] - 1) and u["level"] == min(4, s["level"] + 1)
    pictures = [sum(len(p["segments"]) for p in plans) for plans in (calm, auto, hard)]
    assert 1.3 * pictures[0] < pictures[1] and 1.2 * pictures[1] < pictures[2]
    assert batch(a, energy_style="hard") == hard         # what 1.0 called it
    assert batch(a, pace="nonsense") == auto


def test_a_song_from_before_1_1_goes_by_its_loudness():
    a = {k: v for k, v in lively().items() if k != "pulse"}
    a["energy"] = [{"pad": .2, "intro": .2, "build": .3}.get(kind, 1.) for kind in a["kinds"]]
    for p in batch(a):
        check(p, a, TWELVE)
        for i, s in enumerate(p["sections"][1:], 1):
            kinds = set(a["kinds"][p["start_bar"] + 2 * i:][:2])
            assert p["flow"] == "runup" or not kinds <= {"pad", "intro", "build"} or s["level"] <= 1
            assert not kinds <= {"drop", "wild"} or s["level"] >= 3


# ---------------------------------------------------------------- the shapes

def in_section(plan, i):
    return [s for b, s in zip(beat_places(plan), plan["segments"]) if 8 * i <= b < 8 * i + 8]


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
    return b[0] >= 2 and b[-1] == .5 and np.mean(b[:len(b) // 2]) > 1.5 * np.mean(b[len(b) // 2:])


def one_clip_at_a_time(plan):
    """Two bars, one clip. A drop in the middle, or a last picture that leads back to the start, makes it two."""
    return all(len({s["clip_id"] for s in in_section(plan, i)}) <= 2 for i in range(len(plan["sections"])))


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
        for p in anywhere(a, [30] * 40, seed=seed):
            seen.setdefault(p["flow"], []).append(p)
    assert set(seen) == set(planner.FLOWS) == set(LOOKS_LIKE)
    for flow, plans in seen.items():
        assert len(plans) >= 5 and all(LOOKS_LIKE[flow](p) for p in plans), flow
    # And no other shape looks the same: that is what made every video feel like the last one.
    others = [p for flow, plans in seen.items() if flow not in ("freeze", "straight") for p in plans]
    assert not any(LOOKS_LIKE["freeze"](p) for p in others if p["drop_frame"])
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
                if p["sections"][int(at // 8)]["level"] >= 3 and 0 < at < 4 * p["bars"] - 8:
                    mean.setdefault((at + 4 * p["start_bar"]) // 4 % 2 == odd, []).append(s["beats"])
    assert np.mean(mean[True]) < .95 * np.mean(mean[False])


def test_the_pattern_changes_within_a_video():
    """Not the same few lengths over and over: the speeds go up and down, and so does the way they are cut."""
    a = lively()
    for p in batch(a, seed=5):
        bars = {tuple(s["beats"] for s in in_section(p, i)) for i in range(len(p["sections"]))}
        assert len(bars) >= 2 + (p["bars"] == 16)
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
                level, kind = p["sections"][int(b // 8)]["level"], s["into"]["type"]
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
    # Two drops, and 2, 4, 6 or 8 bars before them: every way to build up gets its turn.
    assert len({p["flow"] for p in made}) >= 9 and len({p["start_bar"] for p in made}) == 8
    assert all(p["drop_frame"] for p in made)            # somebody who makes one now and then never gets one without a build
    for p, q in zip(made, made[1:]):
        assert p["flow"] != q["flow"] and p["bars"] != q["bars"] and p["start"] != q["start"]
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
    assert {p["bars"] for p in plans} == {8, 12, 16}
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
        plans = anywhere(song(), seed=seed)
        for p, q in zip(plans, plans[1:]):
            assert p["bars"] != q["bars"] and p["start"] != q["start"]
            assert p["hook"]["style"] != q["hook"]["style"]
            assert p["cover"]["layout"] != q["cover"]["layout"]
            assert p["grade"] != q["grade"]
            assert p["segments"][0]["clip_id"] != q["segments"][0]["clip_id"]
        looks = {(p["hook"]["style"], p["cover"]["layout"], p["grade"]) for p in plans}
        assert len(looks) == 28
        assert len({(p["start"], p["bars"]) for p in plans}) >= 26


def test_a_build_first_then_the_drop():
    """Somebody made three videos, and the first one played the drop right away."""
    for a in (song(), lively()):
        for count in (1, 3, 7):
            for seed in range(6):
                plans = batch(a, seed=seed, count=count)
                assert all(p["drop_frame"] and p["drop_frame"] / FPS >= 2 * 4 * a["beat"] - .1 for p in plans)
        assert all(p["drop_frame"] for p in batch(a, [30] * 40, count=30))      # and in a month of them too


def test_a_stutter_never_gets_a_whip():
    for seed in range(14):
        for p in batch(song(), seed=seed):
            assert all(p["segments"][k]["into"]["type"] == "cut" for k in range(1, len(p["segments"])) if same_picture(p, k))


def test_no_video_opens_white():
    """Instagram takes the first frame as the cover of the Reel, and that cannot be changed later."""
    a = song()
    plans = [p for seed in range(5) for p in batch(a, seed=seed, transitions=["flash"])]
    straight_in = [planner.replan(p, SONG, a, clips(TWELVE), {"start_bar": 32}, 1) for p in plans[:12]]  # by hand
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
    a, big = lively(), 0
    for p in many(a):
        for q in (p, change(p, a, cover="poster"), change(p, a, bars=8 if p["bars"] > 8 else 16)):
            if q["drop_frame"] is not None and q["cover"]["layout"] not in ("none", "corner"):
                big, beat = big + 1, a["beat"] * FPS
                assert q["cover"]["from_frame"] - q["drop_frame"] >= (q["frames"] - q["drop_frame"]) / 2 - 2.5 * beat
                assert q["cover"]["from_frame"] >= q["drop_frame"] + 4 * beat - 1
    assert big > 150


def test_nobody_waits_long_for_a_drop():
    a = lively()
    waits = [p["drop_frame"] / FPS / a["beat"] / 4 for p in many(a) if p["drop_frame"]]
    assert len(waits) > 40 and {round(w) for w in waits} == {2, 4, 6, 8}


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
    hooks = [p["hook"] for p in many(song())]
    assert {h["pos"] for h in hooks} == {"top"} and {h["style"] for h in hooks} == set(planner.STYLES)


def test_flashes_stay_special():
    """One in four bars at most, where a phrase starts."""
    seen = 0
    for p in many(lively(), pace="hard") + many(lively(), transitions=["flash"]):
        at = [round(b) for b, s in zip(beat_places(p), p["segments"]) if s["into"]["type"] == "flash"]
        seen += len(at)
        assert all(b - a >= 16 for a, b in zip(at, at[1:]))
    assert seen > 100


def test_footage_is_not_reused_before_it_runs_out():
    lengths = [12, 8, 15, 30, 7, 22, 9, 14, 6, 11]
    for count, seed in ((6, 1), (28, 2)):
        used = {i: np.zeros(math.ceil(s * FPS) + 1, int) for i, s in enumerate(lengths)}
        plans = batch(song(), lengths, count, seed)
        # The first shots of all videos are handed out before anything else.
        for shots in [[(p, 0) for p in plans]] + [[(p, k) for k in range(1, len(p["segments"]))] for p in plans]:
            for p, k in shots:
                if k and same_picture(p, k):             # a stutter shows the same moment again on purpose
                    continue
                s, before = p["segments"][k], p["segments"][k - 1]["clip_id"]
                on_drop = k and cut_frames(p)[k] == p["drop_frame"]  # there the clip before it does not count
                i, a, n = int(s["clip_id"][1:]), round(s["src_start"] * FPS), s["frames"]
                if used[i][a:a + n].any():               # seen before: then nothing fresh this long was left anywhere
                    for c, (u, sec) in enumerate(zip(used.values(), lengths)):
                        if on_drop and before == f"c{c}":
                            continue
                        free = "".join("0" if x else "1" for x in u[:int((sec - planner.TAIL) * FPS)])
                        assert max(map(len, free.split("0"))) < n
                used[i][a:a + n] += 1
        spread = [u[:int((s - .2) * FPS)] for u, s in zip(used.values(), lengths)]
        assert count == 6 or min(u.min() for u in spread) >= 1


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


def test_order_of_the_clips_does_not_matter():
    a, c = song(), clips(TWELVE)
    mixed = random.Random(4).sample(c, len(c))
    assert planner.plan_batch(SONG, a, c, 3, 9, {"hooks": list("abc")}) == planner.plan_batch(SONG, a, mixed, 3, 9, {"hooks": list("abc")})


def test_one_video_at_a_time_still_varies():
    a = song()
    assert len({(p["start"], p["bars"]) for s in range(12) for p in batch(a, count=1, seed=s)}) >= 4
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
    assert all(p["cover_path"] is None and p["cover"] == {"layout": "none", "from_frame": 0} for p in plans)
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
    return a, list({p["flow"]: p for seed in range(3) for p in anywhere(a, seed=seed)}.values())


def test_changing_one_section_leaves_the_rest_alone():
    a, plans = one_of_each()
    assert len(plans) == len(planner.FLOWS)
    for p in plans:
        for i, old in enumerate(p["sections"]):
            for level in (0, 1, 2, 3, 4):
                q = change(p, a, section=i, level=level)
                check(q, a, TWELVE)
                assert q["sections"][i] == {"level": level, "auto": old["auto"], "own": True}
                assert [s for k, s in enumerate(q["sections"]) if k != i] == [s for k, s in enumerate(p["sections"]) if k != i]
                assert without(q, "sections", "segments", "cover") == without(p, "sections", "segments", "cover")

                def outside(plan):
                    # The picture right after it may come in a little quicker, when there is less room for its fade.
                    return [(at, s if b != 8 * i + 8 else {**s, "into": s["into"]["type"]})
                            for at, b, s in zip(cut_frames(plan), beat_places(plan), plan["segments"]) if not 8 * i <= b < 8 * i + 8]
                assert outside(q) == outside(p)
                if level == old["level"]:
                    assert q["segments"] == p["segments"]
                back = change(q, a, section=i, level=None)                       # "back to the track"
                assert back["sections"] == p["sections"]


def test_the_pace_only_recuts_what_changes_speed():
    a, plans = one_of_each()
    for p in plans:
        mine = change(p, a, section=1, level=2)          # set by hand: the pace leaves it alone
        for pace in ("calm", "hard"):
            q = change(mine, a, pace=pace)
            check(q, a, TWELVE)
            assert q["pace"] == pace and q["sections"][1] == {**q["sections"][1], "level": 2, "own": True}
            assert [without(s, "into") for s in in_section(q, 1)] == [without(s, "into") for s in in_section(mine, 1)]
            step = planner.PACES[pace]
            for s, t in list(zip(mine["sections"], q["sections"]))[2:]:
                assert t["level"] == t["auto"] == min(max(s["auto"] + step, 0), 4)
            assert change(q, a, pace="auto")["sections"] == mine["sections"]


def test_another_part_length_or_shape_keeps_the_pictures():
    a, plans = one_of_each()
    kept = []
    for p in plans:
        for kw in ({"start_bar": p["start_bar"] + 2}, {"start_bar": max(0, p["start_bar"] - 3)}, {"bars": 8}, {"bars": 12},
                   {"bars": 16}, {"flow": "other"}):
            q = change(p, a, **kw)
            check(q, a, TWELVE)
            last = a["bars"] - q["bars"]
            assert q["start_bar"] == min(kw.get("start_bar", p["start_bar"]), last) and q["bars"] == kw.get("bars", p["bars"])
            assert q["hook"] == p["hook"] and q["grade"] == p["grade"] and q["cover"]["layout"] == p["cover"]["layout"]
            assert (q["flow"] != p["flow"]) >= ("flow" in kw)
            n = min(len(moments(p)), len(moments(q)))
            kept.append(len(moments(p) & moments(q)) / n)
            if q["start"] == p["start"] and q["bars"] == p["bars"] and "flow" not in kw:
                assert q == p
    assert np.mean(kept) > .7
    p = plans[0]
    assert change(p, a, start_bar=9999)["start_bar"] == a["bars"] - p["bars"]    # dragged too far: as far as it goes
    assert change(p, a, start_bar=-5)["start_bar"] == 0


def test_a_speed_set_by_hand_moves_with_the_music():
    a = lively()
    p = next(p for p in batch(a) if p["bars"] == 16 and 8 <= p["start_bar"] <= 100)
    p = change(p, a, section=3, level=1)
    q = change(p, a, start_bar=p["start_bar"] + 4)       # what was bar 7 of the video is bar 3 now
    assert [i for i, s in enumerate(q["sections"]) if s["own"]] == [1] and q["sections"][1]["level"] == 1
    assert not any(s["own"] for s in change(p, a, start_bar=p["start_bar"] + 8)["sections"])        # it is outside now


def test_other_shapes_come_round():
    a = lively()
    p = next(p for p in batch(a) if p["drop_frame"] and p["bars"] == 16)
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
    seen, q = set(), plans[0]
    for _ in range(40):                                  # pressing "Other clip" again and again shows all of them
        q = change(q, a, segment=2, clip="other")
        seen.add(q["segments"][2]["clip_id"])
    assert len(seen) >= len(TWELVE) - 3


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


def test_words_artwork_and_colours():
    a = lively()
    p = batch(a, count=1)[0]
    q = change(p, a, hook={"text": " two  lines\nhere ", "pos": "bottom"}, grade="mono", cover="endcard")
    assert q["hook"] == {"text": "two lines here", "style": p["hook"]["style"], "pos": "bottom",
                         "until": "end"} and q["grade"] == "mono"
    assert q["cover"]["layout"] == "endcard" and q["cover"]["from_frame"] in cut_frames(q)
    assert abs((q["frames"] - q["cover"]["from_frame"]) / FPS / a["beat"] - 8) <= 2       # about the last two bars
    assert q["segments"] == p["segments"]
    assert change(q, a, hook={"text": ""})["hook"] == {**q["hook"], "text": ""}
    big = change(q, a, hook={"style": "big_center"})     # those belong in the middle, the others do not
    assert big["hook"]["pos"] == "center" and change(big, a, hook={"style": "outline"})["hook"]["pos"] == "top"
    assert change(big, a, hook={"style": "big_center", "pos": "top"})["hook"]["pos"] == "top"
    assert change(q, a, cover="none")["cover"] == {"layout": "none", "from_frame": 0}
    bare = {**p, "cover_path": None, "cover": {"layout": "none", "from_frame": 0}}
    assert change(bare, a, cover="corner")["cover_path"] == SONG["cover_path"]        # artwork that was added since
    with pytest.raises(planner.PlanError, match="no cover art yet"):
        planner.replan(bare, {"path": "/s.wav"}, a, clips(TWELVE), {"cover": "corner"}, 1)


def test_words_that_go_at_the_drop():
    a = lively()
    p = batch(a, count=1)[0]
    assert p["hook"]["until"] == "end" and planner.describe(p, a)["hook"]["until"] == "end"
    q = change(p, a, hook={"until": "drop"})
    assert q == {**p, "hook": {**p["hook"], "until": "drop"}} and planner.describe(q, a)["hook"] == q["hook"]
    assert change(q, a, hook={"text": "other words"}, bars=8)["hook"]["until"] == "drop"
    assert change(q, a, hook={"until": "end"}) == p
    for wrong in ("later", None, 5):
        with pytest.raises(planner.PlanError):
            change(p, a, hook={"until": wrong})
    before_1_1 = {**p, "hook": without(p["hook"], "until")}
    assert planner.describe(before_1_1, a)["hook"]["until"] == "end"
    assert change(before_1_1, a, grade="cold")["hook"] == p["hook"]


def test_what_cannot_be_changed_is_said_in_plain_words():
    a = lively()
    p, k = next((p, k) for p in batch(a, transitions=["flash"]) for k, s in enumerate(p["segments"])
                if s["into"]["type"] == "flash" and s["beats"] < 4)
    for kw, words in [
            (dict(segment=0, into="fade"), "first picture has nothing before it"),
            (dict(segment=k + 1, into="flash"), "flash close to this one"),
            (dict(segment=999, clip="other"), "not there any more"), (dict(segment=-1, clip="other"), "not there any more"),
            (dict(segment=1, clip_id="gone"), "not with your clips any more"),
            (dict(bars=10), "too short for a video that long")]:
        with pytest.raises(planner.PlanError, match=words):
            change(p, a, **kw)
    for kw in ({}, dict(nonsense=1), dict(level=2), dict(section=99, level=2), dict(section=0), dict(section=0, level=7), dict(pace="x"),
               dict(flow="x"), dict(transitions="flash"), dict(transitions=["x"]), dict(start_bar="4"), dict(start_bar=float("nan")),
               dict(segment=1), dict(segment=1, into="x"), dict(segment=1, src_start=-3), dict(grade="x"), dict(cover="x"), dict(hook={}),
               dict(hook={"pos": "x"}), dict(hook="x"), dict(clips="x"), dict(segment=True, clip="other"), dict(clip="other")):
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
        for step in range(25):
            i, k = rng.randrange(len(p["sections"])), rng.randrange(1, len(p["segments"]))
            kw = rng.choice([dict(section=i, level=rng.choice([0, 1, 2, 3, 4, None])), dict(pace=rng.choice(["calm", "auto", "hard"])),
                             dict(start_bar=rng.randrange(120)), dict(bars=rng.choice([8, 12, 16])), dict(flow="other"),
                             dict(clips="other"), dict(transitions=rng.sample(planner.TRANSITIONS, 3)), dict(segment=k, into="zoom"),
                             dict(segment=k, clip="other")])
            p = change(p, a, [6, 9, 4, 12], seed=step, **kw)
            check_speed(p)
            check_transitions({**p, "transitions": planner.TRANSITIONS})
            if p["drop_frame"] is None or not over_the_drop(p):
                check({**p, "transitions": planner.TRANSITIONS}, a, [6, 9, 4, 12])


def test_a_clip_was_deleted_since():
    """The video still plays in the editor's plan, and every change works with the clips that are left."""
    a, plans = one_of_each()
    for p in plans:
        gone = p["segments"][len(p["segments"]) // 2]["clip_id"]
        left = [c for c in clips(TWELVE) if c["id"] != gone]
        k = next(k for k, s in enumerate(p["segments"]) if s["clip_id"] == gone)
        assert planner.describe(p, a, left)["segments"][k]["clip_seconds"] == p["segments"][k]["clip_seconds"]
        for kw in (dict(segment=k, clip="other"), dict(segment=k, clip_id=left[0]["id"]), dict(section=0, level=2), dict(section=1, level=4),
                   dict(section=2, level=3), dict(pace="hard"), dict(pace="calm"), dict(start_bar=p["start_bar"] + 2),
                   dict(bars=16), dict(flow="other"), dict(flow="stutter"), dict(clips="other"), dict(transitions=["fade"]), dict(grade="warm")):
            q = planner.replan(p, ART, a, left, kw, 3)
            check_speed(q)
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
        assert d["flow"] == "old" and d["flows"]["old"] == planner.OLD_LABEL and len(d["flows"]) > 3
        assert d["start_bar"] == 28 and [s["level"] for s in d["sections"]] == [1, 1, 3, 2]
        assert [s["beats"] for s in d["segments"]] == [4, 8, 4, 1, 1, 1, 1, 2, 2, 2, 2, 4]
        assert [s["into"] for s in d["segments"]] == ["cut"] * 3 + ["flash" if flash else "zoom"] + ["cut"] * 8    # as it looked
        assert d["segments"][1]["clip_seconds"] == 30 and planner.describe(p, a)["segments"][1]["clip_seconds"] is None
        d = planner.describe(old_plan(a, flash, (4, 4, 8)), a)
        assert [s["level"] for s in d["sections"]] == [1, 0, 3, 2]
        # Pictures and cuts stay until something about them is changed.
        q = change(p, a, grade="mono")
        assert [without(s, "beats", "into", "clip_seconds") for s in q["segments"]] == p["segments"]
        assert q["grade"] == "mono" and q["flash"] is False and q["segments"][3]["into"]["type"] == ("flash" if flash else "zoom")
        # One section: the picture that ran over its edge is cut there, but shows the same.
        q = change(p, a, section=3, level=4)
        assert [without(s, "beats", "into", "clip_seconds") for s in q["segments"]][:3] == [
            p["segments"][0], {**p["segments"][1], "frames": cut_frames(q)[2] - cut_frames(q)[1]}, q_piece(p, q)]
        assert 9 <= len(in_section(q, 3)) <= 16
        # Something bigger makes it a video of today, with the clips it had.
        q = change(p, a, start_bar=30)
        check(q, a, TWELVE)
        assert q["flow"] != "old" and len(moments(p) & moments(q)) >= .6 * len(moments(p))
        for kw in (dict(bars=16), dict(flow="other"), dict(pace="hard"), dict(clips="other"), dict(transitions=["fade"]),
                   dict(segment=4, clip="other"), dict(segment=4, into="whip"), dict(section=0, level=None)):
            q = change(p, a, **kw)
            json.dumps(q)
            json.dumps(planner.describe(q, a))
            assert sum(s["frames"] for s in q["segments"]) == q["frames"]


def q_piece(p, q):
    """The second half of the old picture that lay over the edge of a section, as it should look now."""
    s, n = p["segments"][1], cut_frames(q)[2] - cut_frames(q)[1]
    return {**s, "src_start": round(s["src_start"] + n / FPS, 4), "frames": s["frames"] - n}


# ---------------------------------------------------------------- for the screen

def test_describe_tells_the_editor_everything():
    a, plans = one_of_each()
    for p in plans:
        before = copy.deepcopy(p)
        d = planner.describe(p, a)
        json.dumps(d)
        assert p == before
        assert set(d) == {"start_bar", "bars", "lengths", "last_start_bar", "frames", "fps", "bpm", "beat", "drop_frame", "flow", "flows",
                          "pace", "transitions", "sections", "segments", "hook", "cover", "has_art", "grade"}
        assert d["lengths"] == [8, 12, 16] and d["last_start_bar"] == a["bars"] - p["bars"] and d["has_art"]
        assert [s["at"] for s in d["segments"]] == cut_frames(p)[:-1] and [s["into"] for s in d["segments"]] == [
            s["into"]["type"] for s in p["segments"]]
        assert set(d["segments"][0]) == {"at", "frames", "beats", "clip_id", "src_start", "clip_seconds", "into"}
        assert set(d["sections"][0]) == {"at", "frames", "level", "auto", "own"}
        assert {s["at"] for s in d["sections"]} <= set(cut_frames(p)) and sum(s["frames"] for s in d["sections"]) == p["frames"]
        assert d["flow"] in d["flows"] and set(d["flows"].items()) <= set(planner.FLOWS.items())
        assert d["cover"] == p["cover"]["layout"] and d["hook"] == p["hook"]
    short = song(bpm=174., seconds=32 * 60 / 174, first=0., drops=())
    d = planner.describe(batch(short, count=1)[0], short)
    assert d["lengths"] == [8] and d["last_start_bar"] == 0


def test_the_shapes_on_offer_suit_that_part_of_the_song():
    a = lively()
    p = batch(a, count=1)[0]

    def offered(start_bar, bars):
        return set(planner.describe(change(p, a, start_bar=start_bar, bars=bars), a)["flows"])
    assert offered(64, 16) == {"drift"}                  # only a pad
    assert not offered(56, 16) & {"drift", "freeze", "runup", "quick", "breakdown"}        # drums that stop, no drop
    assert offered(24, 16) >= {"freeze", "runup", "drums"} and not offered(24, 16) & {"straight", "quick", "drift"}
    assert "straight" in offered(32, 8) and "quick" in offered(30, 12)


def test_labels_are_short_and_plain():
    assert len(planner.FLOWS) >= 8 and all(0 < len(label) <= 24 and "-" not in label for label in planner.FLOWS.values())
