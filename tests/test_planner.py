"""Cut plans: on the beat to half a frame, inside the song, and no two videos alike."""
import json
import math
import random

import numpy as np
import pytest

from postman import planner
from postman.planner import FPS

SONG = {"song_path": "/songs/a.wav", "cover_path": "/songs/a.jpg", "title": "Title", "artist": "Artist"}
TWELVE = [12, 8, 15, .9, 1.5, 30, 7, 22, 9, 14, 6, 11]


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


def clips(lengths):
    return [{"id": f"c{i}", "path": f"/clips/{i}.mp4", "duration": s, "width": 1080, "height": 1920} for i, s in enumerate(lengths)]


def batch(a, lengths=TWELVE, count=28, seed=1, **options):
    return planner.plan_batch(SONG, a, clips(lengths), count, seed, {"hooks": [f"hook {i}" for i in range(count)], **options})


def check(plan, a, lengths):
    """Everything that must hold for any plan."""
    json.dumps(plan)
    bar = 4 * a["beat"]
    assert set(plan) == {"song_path", "cover_path", "fps", "width", "height", "start", "frames", "bpm", "bars", "kind",
                         "drop_frame", "segments", "hook", "cover", "grade", "flash"}
    assert plan["bars"] in (8, 12, 16)
    assert plan["frames"] / FPS < 58
    assert plan["start"] >= 0 and plan["start"] + plan["frames"] / FPS <= a["duration"] + 1e-6
    n = (plan["start"] - a["first_downbeat"]) / bar
    assert abs(n - round(n)) < 1e-4
    assert sum(s["frames"] for s in plan["segments"]) == plan["frames"]
    assert abs(plan["frames"] - plan["bars"] * bar * FPS) <= 1
    at = 0
    for s in plan["segments"]:
        beats = at / FPS / a["beat"]                     # every cut within half a frame of a beat
        assert abs(beats - round(beats)) * a["beat"] * FPS <= .5 + 1e-6
        at += s["frames"]
        length = lengths[int(s["clip_id"][1:])]
        assert s["frames"] > 0 and 1.0 <= s["zoom"] <= 1.15 and s["src_start"] >= 0
        assert s["src_start"] + s["frames"] / FPS <= length + 1e-3 or s["src_start"] == 0     # too short: loops from its start
    cuts = cut_frames(plan)
    if plan["drop_frame"] is not None:
        assert plan["drop_frame"] in cuts
        t = plan["start"] + plan["drop_frame"] / FPS
        assert min(abs(t - d) for d in a["drops"]) <= .5 / FPS + 1e-5
        assert len(lengths) == 1 or not over_the_drop(plan), "the picture has to change on the drop"
    assert plan["cover"]["from_frame"] in cuts
    assert plan["hook"]["style"] in planner.STYLES and plan["hook"]["pos"] in ("top", "center")
    assert plan["cover"]["layout"] in {"none", *planner.COVERS} and plan["grade"] in planner.GRADES
    assert plan["flash"] in (True, False) and not (plan["flash"] and not plan["drop_frame"])   # never on the first frame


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
            assert set(w) == {"start", "bars", "kind", "drop_bar", "score"}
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
    a = song(bpm=bpm)
    for w in planner.windows(a, 16)[::7]:
        for style in ("auto", "calm", "hard"):
            shots = planner.cut_plan(a, w, style, seed=3)
            at, beat = 0, 0
            for s in shots:
                assert set(s) == {"at_frame", "frames", "beats"} and s["at_frame"] == at and s["frames"] > 0
                assert abs(at / FPS - beat * a["beat"]) <= .5 / FPS + 1e-9
                at, beat = at + s["frames"], beat + s["beats"]
            assert beat == 64 and at == round(64 * a["beat"] * FPS)


def test_cut_speed_follows_the_song():
    a = song()
    bar = 4 * a["beat"]
    for seed in range(20):
        w = {"start": a["first_downbeat"] + 24 * bar, "bars": 16, "kind": "drop", "drop_bar": 8, "score": 1.0}
        beat, rows = 0, {}
        for s in planner.cut_plan(a, w, seed=seed):
            rows.setdefault(beat // 4, []).append(s["beats"])
            beat += s["beats"]
        assert all(b in ([4], [8]) for i, b in rows.items() if i < 8)              # one shot per bar, or two bars
        assert rows[0] == [4]                                                      # but never to open with
        assert rows[8] == [1, 1, 1, 1] and rows[9] == rows[10] == [2, 2]           # the drop bar is a burst
        assert rows[11] in ([1, 1, 1, 1], [2, 1, 1], [1, 1, 2])                    # and so is the end of the phrase
        assert all(rows[i] in ([2, 2], [4]) for i in range(12, 16))
        away = {"start": a["first_downbeat"] + 40 * bar, "bars": 8, "kind": "loud", "drop_bar": None, "score": 1.0}
        assert {s["beats"] for s in planner.cut_plan(a, away, seed=seed)} <= {2, 4}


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
    assert plans == batch(a, lengths) == batch(a, lengths, seed=1)
    assert plans != batch(a, lengths, seed=2)


def test_neighbours_never_look_alike():
    for seed in range(5):
        plans = batch(song(), seed=seed)
        for p, q in zip(plans, plans[1:]):
            assert p["bars"] != q["bars"] and p["start"] != q["start"]
            assert p["hook"]["style"] != q["hook"]["style"]
            assert p["cover"]["layout"] != q["cover"]["layout"]
            assert p["grade"] != q["grade"]
            assert p["segments"][0]["clip_id"] != q["segments"][0]["clip_id"]
        looks = {(p["hook"]["style"], p["cover"]["layout"], p["grade"]) for p in plans}
        assert len(looks) == 28
        assert len({(p["start"], p["bars"]) for p in plans}) >= 26


def test_no_video_opens_white():
    """Instagram takes the first frame as the cover of the Reel, and that cannot be changed later."""
    plans = [p for seed in range(5) for p in batch(song(), seed=seed)]
    straight_in = [p for p in plans if p["drop_frame"] == 0]
    assert len(straight_in) >= 5 and not any(p["flash"] for p in straight_in)
    assert sum(p["flash"] for p in plans) > 40                                    # later drops still flash


@pytest.mark.parametrize("lengths", [[4, 4], [30, 3], [4, 4, 4], [5, 4, 6, 4], [2, 40, 2]])
def test_a_few_clips_still_change_on_the_drop(lengths):
    for seed in range(40):
        plans = batch(song(), lengths, 6, seed)
        assert sum(bool(p["drop_frame"]) for p in plans) >= 3
        for p in plans:
            check(p, song(), lengths)


def test_footage_is_not_reused_before_it_runs_out():
    lengths = [12, 8, 15, 30, 7, 22, 9, 14, 6, 11]
    for count, seed in ((6, 1), (28, 2)):
        used = {i: np.zeros(math.ceil(s * FPS) + 1, int) for i, s in enumerate(lengths)}
        plans = batch(song(), lengths, count, seed)
        in_a_row = sum(s["clip_id"] == t["clip_id"] for p in plans for s, t in zip(p["segments"], p["segments"][1:]))
        # The first shots of all videos are handed out before anything else.
        for shots in [[(p, 0) for p in plans]] + [[(p, k) for k in range(1, len(p["segments"]))] for p in plans]:
            for p, k in shots:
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
        assert in_a_row <= 2 if count == 6 else in_a_row < 28
        spread = [u[:int((s - .2) * FPS)] for u, s in zip(used.values(), lengths)]
        assert count == 6 or min(u.min() for u in spread) >= 1


def test_plenty_of_clips_never_repeats_anything():
    plans = batch(song(), [10] * 100)
    for p in plans:
        ids = [s["clip_id"] for s in p["segments"]]
        assert all(x != y for x, y in zip(ids, ids[1:]))
    moments = [(s["clip_id"], s["src_start"], s["frames"]) for p in plans for s in p["segments"]]
    moments.sort()
    assert all(a[0] != b[0] or a[1] + a[2] / FPS <= b[1] + 1e-3 for a, b in zip(moments, moments[1:]))


def test_order_of_the_clips_does_not_matter():
    a, c = song(), clips(TWELVE)
    mixed = random.Random(4).sample(c, len(c))
    assert planner.plan_batch(SONG, a, c, 3, 9, {"hooks": list("abc")}) == planner.plan_batch(SONG, a, mixed, 3, 9, {"hooks": list("abc")})


def test_one_video_at_a_time_still_varies():
    a = song()
    assert len({(p["start"], p["bars"]) for s in range(12) for p in batch(a, count=1, seed=s)}) >= 4
    assert all(batch(a, count=1, seed=s)[0]["drop_frame"] for s in range(12))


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


def test_hooks_are_topped_up_from_our_own_list():
    plans = planner.plan_batch(SONG, song(), clips(TWELVE), 5, 1, {"hooks": ["mine"]})
    texts = [p["hook"]["text"] for p in plans]
    assert "mine" in texts and len(set(texts)) == 5 and all(texts)


def test_wait_for_the_drop_gets_a_drop_to_wait_for():
    from postman import words
    a = song()
    for p in planner.plan_batch(SONG, a, clips(TWELVE), 6, 3, {"hooks": [words.DROP_HOOKS[0]] * 6}):
        assert p["drop_frame"]
