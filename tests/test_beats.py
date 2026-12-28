"""The beat finder against small made-up drum & bass tracks whose beats are known exactly."""
import json
import wave
from collections import Counter

import numpy as np
import pytest

from postman import beats, planner

SR = 44100
PATTERNS = {                      # 16th-note steps: kicks, snares, quiet snares
    "twostep": ([0, 10], [4, 12], [7, 9]),
    "halftime": ([0, 6], [8], [15]),
    "amen": ([0, 2, 10, 11], [4, 12], [7, 9, 15]),
    "wild": ([0, 2, 10, 11], [4, 12], [3, 7, 9, 13, 15]),
}
# Three minutes that change all the time, also inside a drop: (what plays, bars).
LONG = [("intro", 24), ("build", 8), ("drop", 12), ("wild", 8), ("half", 4), ("drop", 6), ("wild", 2), ("pad", 16),
        ("build", 8), ("drop", 8), ("wild", 8), ("half", 4), ("drop", 8), ("wild", 4), ("intro", 8)]
FULL = ("drop", "wild", "half", "soft", "stabs", "calls") # bass and drums together: this is what a drop sounds like
IN, BACK, OUT = [("intro", 16), ("build", 8)], [("pad", 16), ("build", 8)], [("intro", 8)]
# The shapes that drum & bass really has.
SHAPES = {
    "plain": IN + [("drop", 32)] + BACK + [("drop", 32)] + OUT,
    "stop of 1 bar": IN + [("drop", 16), ("break", 1), ("wild", 15)] + BACK + [("drop", 16), ("break", 1), ("drop", 15)] + OUT,
    "stop of 2 bars": IN + [("drop", 16), ("break", 2), ("drop", 16)] + BACK + [("drop", 16), ("pad", 2), ("drop", 14)] + OUT,
    "stop of 4 bars": IN + [("drop", 16), ("pad", 4), ("drop", 16)] + BACK + [("drop", 32)] + OUT,
    "fill, then a second drop": IN + [("drop", 31), ("roll", 1), ("wild", 32)] + BACK + [("drop", 15), ("roll", 1), ("drop", 16)] + OUT,
    "half time first": IN + [("half", 16), ("drop", 16)] + BACK + [("half", 15), ("roll", 1), ("drop", 16)] + OUT,
    "drums for 16 bars": [("drums", 16), ("drop", 32)] + BACK + [("drop", 32), ("drums", 16)],
    "drums for 32 bars": [("pad", 8), ("drums", 31), ("roll", 1), ("drop", 32)] + BACK + [("drop", 32), ("drums", 32)],
    "fake drop": IN + [("pad", 4), ("build", 4), ("drop", 32), ("pad", 8), ("build", 8), ("drop", 2), ("pad", 2), ("build", 4), ("drop", 32)] + OUT,
    "voice and light drums": [("intro", 8), ("vocal", 24), ("drop", 32), ("vocal", 16), ("build", 8), ("drop", 32)] + OUT,
    "bass in the build": [("intro", 16), ("hum", 8), ("drop", 32), ("pad", 8), ("hum", 8), ("drop", 32)] + OUT,
    "quiet, then heavy": IN + [("soft", 8), ("drop", 24)] + BACK + [("soft", 8), ("drop", 24)] + OUT,
    "drums at the end": IN + [("drop", 32)] + BACK + [("drop", 32), ("drums", 32)],
    "bass with rests": IN + [("stabs", 16), ("break", 2), ("stabs", 16)] + BACK + [("stabs", 32)] + OUT,
    "drums, then a bass with rests": [("drums", 16), ("stabs", 32)] + BACK + [("stabs", 32), ("drums", 16)],
    "drums, then a bass in every other bar": [("drums", 32), ("calls", 32)] + BACK + [("calls", 32), ("drums", 16)],
    "kicks in the build": [("intro", 16), ("kicks", 8), ("drop", 32), ("pad", 16), ("kicks", 8), ("drop", 32)] + OUT,
    "short builds": IN + [("drop", 32), ("pad", 2), ("build", 4), ("drop", 16), ("build", 2), ("drop", 16)] + OUT,
    "all the time": LONG,
}


def track(bpm=174., lead=.4, pattern="twostep", plan=(8, 16, 8, 8), drum_intro=False, seed=1, pickup=0, parts=None, drive=1.5, glue=0.,
          ring=.08, crash=0.):
    """A song of intro, drop, breakdown, drop, or of the `parts` given. Returns (audio, beat 1, [drop times], seconds per bar).
    drive: how hard it is pushed. glue: how far the quiet parts are pulled up to the loud ones, up to 1 = all the way.
    ring: how long the kicks ring on. crash: how loud the cymbal is that every drop begins with."""
    parts = parts or list(zip(("intro", "drop", "break", "drop"), plan))
    rng = np.random.default_rng(seed)
    beat = 60 / bpm
    bar, one = 4 * beat, lead + pickup * beat
    x = np.zeros(int((one + sum(n for _, n in parts) * bar + .6) * SR))
    t = np.arange(int(.25 * SR)) / SR
    noise = np.diff(rng.standard_normal(len(t) + 1))     # bright, like a snare or a hat
    kick = np.sin(2 * np.pi * (48 * t + 3 * (1 - np.exp(-t / .018)))) * np.exp(-t / ring) + .25 * noise * np.exp(-t / .003)
    snare = .6 * np.sin(2 * np.pi * 195 * t) * np.exp(-t / .05) + .5 * noise * np.exp(-t / .07)
    hat = .3 * np.diff(noise, prepend=0) * np.exp(-t / .02)

    def hit(sound, at, gain):
        i = int(round(at * SR))
        x[i:i + len(sound)] += gain * sound[:len(x) - i]
    kinds = [kind for kind, n in parts for _ in range(n)]
    for b, kind in enumerate(kinds):
        at = one + b * bar
        i, z = int(at * SR), int((at + bar) * SR)
        s = np.arange(z - i) / SR
        root = [55., 49., 65.4, 58.3][b // 2 % 4]
        full, size = kind in FULL, {"soft": .4, "vocal": .35}.get(kind, 1)
        x[i:z] += (.02 if full else .2 if kind in ("pad", "vocal") else .06) * sum(np.sin(2 * np.pi * root * m * s) for m in (4, 4.8, 6))
        if full and crash and (not b or kinds[b - 1] not in FULL):
            long = np.arange(int(2.5 * SR)) / SR
            hit(np.diff(rng.standard_normal(len(long) + 1)) * np.exp(-long / .8), at, crash)
        if full and not (kind == "calls" and b % 2):
            bass = .45 * size * np.tanh(2 * np.sin(2 * np.pi * root * s)) * np.minimum(1, s / .01)
            # A bass that answers: a beat of it, a beat of rest.
            x[i:z] += bass * (np.clip(1 - (s % (2 * beat) - .9 * beat) / .02, 0, 1) if kind == "stabs" else 1)
        if kind == "hum":                                # the bass is there before the drop already, held and half as loud
            x[i:z] += .22 * np.sin(2 * np.pi * root * s)
        if kind == "vocal":                              # a voice: a tone with overtones that slides and stops for breath
            tone = np.cumsum(220 * (1 + .12 * np.sin(2 * np.pi * s / beat / 3))) / SR
            x[i:z] += .16 * sum(np.sin(2 * np.pi * m * tone) / m for m in (1, 2, 3, 4)) * (np.sin(2 * np.pi * s / beat / 2) > -.3)
        if full or kind in ("drums", "vocal") or (kind == "intro" and drum_intro):
            loud = size if full or kind != "intro" else .5
            for steps, sound, gain in zip(PATTERNS[{"wild": "wild", "half": "halftime"}.get(kind, pattern)], (kick, snare, snare), (1, .8, .2)):
                for q in steps:
                    hit(sound, at + q * beat / 4, gain * loud * rng.uniform(.9, 1))
            for q in range(0, 16, {"wild": 1, "half": 16}.get(kind, 2)):
                hit(hat, at + q * beat / 4, .25 * loud)
        elif kind in ("build", "hum", "kicks"):          # a snare roll that gets faster and louder, over rising noise
            k = min(7, next((i for i, x in enumerate(kinds[:b][::-1]) if x != kind), b))
            for q in range(0, 16, 4 if k < 6 else 2) if kind == "kicks" else ():
                hit(kick, at + q * beat / 4, .8)
            for q in range(0, 16, (4, 4, 2, 1)[k // 2]):
                hit(snare, at + q * beat / 4, .15 + .05 * k)
            x[i:z] += .01 * (k + 1) * rng.standard_normal(z - i)
        elif kind == "roll":                             # the fill before a drop: loud snares, still without bass
            for q in range(16):
                hit(snare, at + q * beat / 4, .5 + .3 * (q % 4 == 0))
        elif kind != "pad":
            for q in range(0, 16, 2):
                hit(hat, at + q * beat / 4, .1)
    for k in range(pickup * 2):
        hit(hat, one - (k + 1) * beat / 2, .2)
    x[int(lead * SR):] += .002 * rng.standard_normal(len(x) - int(lead * SR))
    if glue:
        around = np.convolve(np.r_[0, np.cumsum(x ** 2)][::SR // 50], [1, -1], "valid") / (SR // 50)          # power, 50 a second
        around = np.sqrt(np.convolve(np.pad(around, 25, mode="edge"), np.ones(51) / 51, "valid"))
        x *= np.interp(np.arange(len(x)) / (SR // 50) - .5, np.arange(len(around)), np.maximum(around, .003 + .02 * around.max()) ** -glue)
        x /= np.percentile(np.abs(x), 99.5)
    x = np.tanh(drive * x)
    drops = [one + b * bar for b in range(len(kinds)) if kinds[b] == "drop" and (b == 0 or kinds[b - 1] not in FULL)]
    return (.9 * x / np.abs(x).max()).astype(np.float32), one, drops, bar


def save(path, x):
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1), f.setsampwidth(2), f.setframerate(SR)
        f.writeframes((x * 32767).astype("<i2").tobytes())
    return path


def off(a, b, period):
    """Distance in seconds between two grids."""
    return abs((a - b + period / 2) % period - period / 2)


def check_shape(a):
    json.dumps(a)                                        # plain numbers only
    assert set(a) >= {"bpm", "beat", "first_downbeat", "duration", "sound_start", "drops", "bars", "energy", "waveform",
                      "tempo_ok", "bar_ok", "drop_ok"}
    assert a["beat"] == pytest.approx(60 / a["bpm"])
    bar = 4 * a["beat"]
    assert len(a["energy"]) == a["bars"] and all(0 <= e <= 1 for e in a["energy"])
    assert len(a["waveform"]) <= 1500 and all(0 <= p <= 1 for p in a["waveform"])
    assert "pulse" not in a or abs(len(a["pulse"]) - a["duration"] * 20) <= 1 and all(0 <= p <= 1 for p in a["pulse"])
    v = beats.busy(a)
    assert len(v) == ("pulse" in a) * 2 * a["bars"] and all(0 <= p <= 1 for p in v)
    assert a["first_downbeat"] >= 0
    assert a["sound_start"] - .031 <= a["first_downbeat"] < a["sound_start"] + bar + .001
    assert a["bars"] == 0 or a["first_downbeat"] + a["bars"] * bar <= a["duration"] + .034
    assert a["drops"] == sorted(a["drops"])
    for d in a["drops"]:
        assert off(d, a["first_downbeat"], bar) < 1e-6 and 0 <= d < a["duration"]


@pytest.mark.parametrize("kw", [
    dict(),
    dict(bpm=172., pattern="halftime", lead=1.1, seed=2),
    dict(bpm=175.3, pattern="amen", drum_intro=True, pickup=1, seed=3),
    dict(bpm=170., lead=0., seed=4),
], ids=["174", "172 halftime", "175.3 amen with a pickup", "170 starting on beat 1"])
def test_finds_tempo_bars_and_drops(kw, tmp_path):
    x, one, drops, bar = track(**kw)
    seen = []
    a = beats.analyse(save(tmp_path / "song.wav", x), on_progress=seen.append)
    check_shape(a)
    assert a["bpm"] == pytest.approx(kw.get("bpm", 174.), abs=.02)
    assert a["duration"] == pytest.approx(len(x) / SR, abs=.01)
    assert off(a["first_downbeat"], one, bar) < .012
    # Half a video frame at the very end of the song: this is what "never drifts" means.
    last = a["first_downbeat"] + round((drops[1] - a["first_downbeat"]) / (4 * a["beat"])) * 4 * a["beat"]
    assert abs(last - drops[1]) < 1 / 60
    assert [round(d, 1) for d in a["drops"]] == [round(d, 1) for d in drops] or np.allclose(a["drops"], drops, atol=.015)
    assert a["tempo_ok"] and a["bar_ok"] and a["drop_ok"]
    n = round((drops[0] - a["first_downbeat"]) / bar)
    assert np.mean(a["energy"][n:n + 16]) > 2 * np.mean(a["energy"][1:n]) or kw.get("drum_intro")
    assert seen == sorted(seen) and seen[-1] == 1.0


def test_the_tempo_can_be_given(tmp_path):
    x, one, drops, bar = track()
    path = save(tmp_path / "song.wav", x)
    a = beats.analyse(path, bpm=174)
    assert a["bpm"] == 174. and a["tempo_ok"] and off(a["first_downbeat"], one, bar) < .012
    for wrong in (173, 140):                             # used as asked, but the audio does not back it up
        a = beats.analyse(path, bpm=wrong)
        check_shape(a)
        assert a["bpm"] == wrong and not a["tempo_ok"] and not a["bar_ok"] and not a["drop_ok"]
    fixed = beats.set_bpm(a, path, "174")
    assert fixed["bpm"] == 174. and fixed["tempo_ok"]
    assert beats.undo(fixed)["bpm"] == 140 and not beats.undo(fixed)["tempo_ok"]
    # Beat 1 was put somewhere by hand before: typing the tempo does not take that away.
    mine = beats.set_downbeat(fixed, drops[0] + .172, exact=True)
    for bpm in (174, 87, 172.5):
        b = beats.set_bpm(mine, path, bpm)
        check_shape(b)
        assert b["bpm"] == bpm and off(b["first_downbeat"], drops[0] + .172, 240 / bpm) < 1e-6 and b["bar_ok"]
        assert b["drops"][0] == pytest.approx(drops[0] + .172, abs=1e-6)
        if bpm != 174:
            assert {**beats.undo(b), "past": 0} == {**mine, "past": 0}
    for nonsense in ("fast", 0, -174, float("nan"), None):
        with pytest.raises(beats.BeatsError, match="number"):
            beats.set_bpm(a, path, nonsense)


@pytest.mark.parametrize("bpm", [140., 120.])            # both have echoes inside 160-180: 175 and 180
def test_other_kinds_of_music(bpm):
    x, one, drops, bar = track(bpm=bpm, plan=(4, 12, 4, 8))
    a = beats._analyse_audio(x)
    check_shape(a)
    assert a["bpm"] == bpm and not a["tempo_ok"]         # found, but half and double are possible, so ask
    a = beats._analyse_audio(x, bpm)
    assert a["bpm"] == bpm and a["tempo_ok"] and off(a["first_downbeat"], one, bar) < .012


def test_nothing_to_hear():
    for x in (np.zeros(0), np.zeros(SR // 10), np.zeros(SR * 30), np.full(SR * 30, np.nan)):
        a = beats._analyse_audio(x)
        check_shape(a)
        assert a["bpm"] == 174. and a["drops"] == [] and a["duration"] == len(x) / SR
        assert not (a["tempo_ok"] or a["bar_ok"] or a["drop_ok"])


def test_noise_and_snippets_are_never_called_sure():
    rng = np.random.default_rng(5)
    x, one, _, _ = track(plan=(0, 8, 0, 0))
    chord = .2 * np.sin(np.arange(SR * 25) * .031) * (1 + np.sin(np.arange(SR * 25) * 3e-5))
    for y in (.1 * rng.standard_normal(SR * 25), chord, x[:SR * 2], x[:SR * 5], x[:SR * 7]):
        a = beats._analyse_audio(y)
        check_shape(a)
        assert not (a["bar_ok"] or a["drop_ok"])
    a = beats._analyse_audio(x[:SR * 3])
    assert abs(a["first_downbeat"] - one) < .01 and a["bars"] == 1


def test_a_tempo_change_is_noticed():
    a = beats._analyse_audio(np.concatenate([track(172., plan=(2, 12, 0, 0))[0], track(176., plan=(2, 12, 0, 0))[0]]))
    check_shape(a)
    assert not a["tempo_ok"] and not a["bar_ok"]


def test_no_drop():
    x, one, _, bar = track(plan=(0, 24, 0, 0))           # full on from the first beat to the last
    a = beats._analyse_audio(x)
    check_shape(a)
    assert a["drops"] == [] and not a["drop_ok"]
    assert a["bpm"] == 174. and a["tempo_ok"] and off(a["first_downbeat"], one, bar) < .012


def test_spectrum_frames_match_the_textbook():
    """Centred, zero-padded, periodic Hann, hop 256: frame n is the windowed spectrum around sample 256 n."""
    y = np.random.default_rng(2).standard_normal(20_000).astype(np.float32)
    m = np.concatenate(list(beats._magnitudes(y, block=7)))
    assert m.shape == (1 + len(y) // 256, 513)
    pad = np.concatenate([np.zeros(512), y, np.zeros(512)])
    hann = .5 - .5 * np.cos(2 * np.pi * np.arange(1024) / 1024)
    for n in (0, 1, 37, len(m) - 1):
        assert np.allclose(m[n], np.abs(np.fft.rfft(pad[n * 256:n * 256 + 1024] * hann)), atol=1e-3)


# ---------------------------------------------------------------- how much is going on

@pytest.fixture(scope="module")
def long():
    return track(parts=LONG)[0]


def by_part(a):
    """How busy each part of the long song is: [(what plays, [per two bars])]."""
    v, out, b = beats.busy(a), [], 0
    for kind, n in LONG:
        out.append((kind, [round(float(np.mean(v[2 * i:2 * i + 4])), 3) for i in range(b, b + n, 2)]))
        b += n
    return out


@pytest.mark.parametrize("sound", ["as it is", "mastered loud", "with hiss", "quiet"])
def test_busy_tells_drums_builds_and_calm_apart(long, sound):
    x = {"as it is": long, "mastered loud": np.tanh(3 * long), "quiet": .05 * long,
         "with hiss": long + .03 * np.random.default_rng(3).standard_normal(len(long)).astype(np.float32)}[sound]
    a = beats._analyse_audio(x)
    check_shape(a)
    assert a["bars"] == 128
    seen = {}
    for kind, v in by_part(a):
        seen.setdefault(kind, []).extend(v)
    assert max(seen["pad"]) < .25                        # a pad has no hits, however loud it is
    assert max(seen["pad"] + seen["intro"]) < min(seen["half"]) < max(seen["half"]) < min(seen["drop"])
    assert max(seen["drop"]) < min(seen["wild"]) and np.mean(seen["wild"]) > .8
    for kind, v in by_part(a):
        if kind == "build" and sound != "mastered loud":
            assert max(seen["pad"]) < v[-1] < min(seen["drop"]) and v[-1] > 1.3 * v[0]


def test_hats_count_too():
    """The same kick and snare with sixteenths on top is more than without."""
    n = int(16 * beats.FPS)
    drums, hats = np.zeros(n), np.zeros(n)
    drums[::int(.34 * beats.FPS)] = hats[n // 2::int(.086 * beats.FPS)] = 1.
    v = beats._going_on(({"kick": drums, "snare": drums, "hat": hats}, np.ones(n), np.ones(n)), 16.)
    assert np.mean(v[180:300]) > 1.3 * np.mean(v[20:140]) > .2


def test_busy_follows_the_grid_and_old_songs_can_get_it(long, tmp_path):
    path = save(tmp_path / "song.wav", long)
    a = beats.analyse(path)
    b = beats.nudge(a, 2)                                # half a bar: every value moves one place
    assert np.allclose(beats.busy(b)[:-2], beats.busy(a)[1:len(beats.busy(b)) - 1], atol=.01)
    old = {k: v for k, v in beats.set_drop(beats.nudge(a, -.25), 60.).items() if k != "pulse"}
    assert beats.busy(old) == []
    before = dict(old)
    new = beats.listen_again(path, old)
    assert old == before and {k: v for k, v in new.items() if k != "pulse"} == old        # what the person set stays
    assert new["pulse"] == a["pulse"]
    silent = beats.listen_again(save(tmp_path / "silence.wav", np.zeros(SR * 10)), {"bars": 7})
    assert silent["pulse"] == [0.] * 200


def test_how_much_goes_on_between_two_places(long):
    a = beats._analyse_audio(long)
    halves = beats.between(a, np.arange(0, 4 * a["bars"] + 1, 2))
    assert np.allclose(halves / halves.max(), beats.busy(a), atol=.001)
    per_beat = beats.between(a, range(4 * a["bars"] + 1))
    assert np.allclose((per_beat[::2] + per_beat[1::2]) / 2, halves)     # a mean, however long the stretch is
    assert len(beats.between(a, [0])) == 0 and beats.between(a, [8, 8, 12])[0] == 0
    assert np.all(beats.between(a, [-400, -200]) == 0) and np.all(beats.between(a, [9000, 9100]) == 0)   # outside the song
    assert len(beats.between({**a, "pulse": None}, [0, 4])) == 0 and beats.busy({**a, "bars": 0}) == []


# What is in the song, and which speed every bar of it should get. A build is calm, whatever its last bars do.
SPEEDS = {"pad": {0}, "intro": {0, 1}, "build": {0, 1, 2}, "roll": {2, 3}, "half": {1, 2}, "drop": {3, 4}, "wild": {3, 4}}


@pytest.mark.parametrize("parts, edges", [
    (LONG, {32, 88}),
    # A stop, and a fill of loud snares, for one bar before the drop. And the drums go out for two bars in the middle of one.
    ([("intro", 16), ("build", 7), ("pad", 1), ("drop", 16), ("half", 8), ("drop", 8), ("pad", 8)], {23, 24, 40, 48}),
    ([("intro", 16), ("build", 7), ("roll", 1), ("drop", 16), ("pad", 2), ("drop", 14), ("half", 16), ("drop", 8)], {23, 24, 40, 42, 56, 72}),
], ids=["long", "stop", "fill"])
def test_the_parts_of_a_song_are_heard(parts, edges):
    a = beats._analyse_audio(track(parts=parts)[0])
    found = planner._song_parts(a)
    kinds = [kind for kind, n in parts for _ in range(n)]
    assert [y for y, *_ in found] == [0, *(z for _, z, *_ in found[:-1])] and found[-1][1] == a["bars"]
    assert edges <= {y for y, *_ in found} and len(found) <= len(parts) + 4
    wrong = [b for y, z, _, level in found for b in range(y, min(z, len(kinds))) if level not in SPEEDS[kinds[b]]]
    assert len(wrong) <= 2, (wrong, found)               # an edge may be heard a bar early or late


@pytest.mark.parametrize("parts, drops", [
    # Two bars without drums between two halves of a drop: the second half is no drop of its own, nobody was waiting for it.
    ([("intro", 16), ("build", 8), ("drop", 16), ("pad", 2), ("wild", 16), ("pad", 16), ("build", 8), ("drop", 16)], [24, 82]),
    ([("intro", 16), ("build", 8), ("half", 16), ("build", 2), ("drop", 16), ("pad", 16), ("build", 8), ("drop", 16)], [24, 82]),
    # A bar of drums after a quiet part is only the fill: the bass comes in one bar later.
    ([("intro", 15), ("roll", 1), ("drop", 32), ("pad", 8)], [16]),
    # Chords that come in after a quiet start are louder too, but the song has one drop, near its end.
    ([("intro", 16), ("pad", 32), ("build", 8), ("drop", 8)], [56]),
], ids=["double", "double half time", "after a fill", "one near the end"])
def test_a_drop_is_where_the_drums_come_in(parts, drops):
    x, one, _, bar = track(parts=parts)
    a = beats._analyse_audio(x)
    check_shape(a)
    assert np.allclose((np.array(a["drops"]) - one) / bar, drops, atol=.02) and a["drop_ok"]


# ---------------------------------------------------------------- a build, and then the drop

LOUD = {"as it is": {}, "loud": dict(drive=5.), "pulled up": dict(glue=.7, drive=1.2), "both": dict(glue=.85, drive=3.)}


def real_drops(parts):
    """{the bar where bass and drums come in after 4 bars or more without: how many those are}. And they have to stay."""
    kinds, out, calm = [kind for kind, n in parts for _ in range(n)], {}, 0
    for b, kind in enumerate(kinds):
        if kind in FULL and calm >= 4 and all(k in FULL for k in kinds[b:b + 4]):
            out[b] = calm
        calm = 0 if kind in FULL else calm + 1
    return kinds, out


def videos(a, count=12, seconds=15, **options):
    """So many videos of one song, one after the other, each knowing the ones before it."""
    clips, made = [{"id": f"c{i}", "path": f"/clips/{i}.mp4", "duration": 30., "source": "mine"} for i in range(9)], []
    for seed in range(count):
        before = [planner.facts(p) for p in made[::-1]]
        made += planner.plan_batch({"song_path": "/a.wav"}, a, clips, 1, seed, {"before": before, "seconds": seconds, **options})
    return made


def starts(a, one, bar, **options):
    """Counter of (the bar a video starts in, the bar of its drop)."""
    return Counter((round((p["start"] - one) / bar), round((p["start"] + p["drop_frame"] / 30 - one) / bar)) for p in videos(a, **options))


def check_starts(a, one, bar, parts):
    kinds, drops = real_drops(parts)
    for seconds in (15, 30, 60):
        for (start, drop), n in starts(a, one, bar, seconds=seconds).items():
            assert drop in drops and not {*kinds[start:drop]} & {*FULL}, (seconds, start, drop, kinds[start])
            assert drop - start in ((3, 4, 5) if seconds == 15 else (min(8, drops[drop]),)) and drop - start <= drops[drop]


@pytest.mark.parametrize("shape, sound, kw", [
    ("stop of 2 bars", "as it is", dict(bpm=170., pattern="amen")), ("stop of 4 bars", "loud", dict(seed=2)),
    ("fill, then a second drop", "pulled up", {}), ("half time first", "both", dict(bpm=178.)), ("drums for 32 bars", "loud", {}),
    ("fake drop", "as it is", dict(seed=3)), ("voice and light drums", "both", dict(bpm=172.5)), ("bass in the build", "as it is", {}),
    ("bass in the build", "pulled up", {}), ("quiet, then heavy", "as it is", {}), ("quiet, then heavy", "both", dict(bpm=176.)),
    ("drums at the end", "pulled up", dict(pattern="amen", seed=2)), ("bass with rests", "loud", {}), ("kicks in the build", "pulled up", {}),
    ("short builds", "loud", dict(bpm=170.)), ("drums, then a bass with rests", "loud", dict(ring=.17, crash=.4)),
    ("drums, then a bass in every other bar", "as it is", dict(crash=.4)),
], ids=lambda x: x if isinstance(x, str) else "")
def test_every_video_starts_in_the_build_before_a_real_drop(shape, sound, kw):
    """Somebody got one that started half way through a drop. And what is no drop is not called one on the screen."""
    parts = SHAPES[shape]
    x, one, _, bar = track(parts=parts, **LOUD[sound], **kw)
    a = beats._analyse_audio(x)
    check_shape(a)
    _, drops = real_drops(parts)
    assert np.allclose((np.array(a["drops"]) - one) / bar, sorted(drops), atol=.05)
    assert all(abs(build - drops[d]) <= 1 and lasts >= 4 for (build, lasts), d in zip(beats.builds(a), sorted(drops)))
    check_starts(a, one, bar, parts)


@pytest.mark.parametrize("parts, mine, over", [
    # The drop somebody means has no drums, or no bass. (over: the bar where that is over)
    ([("intro", 16), ("build", 8), ("hum", 16), ("pad", 16), ("build", 8), ("drop", 32)] + OUT, [24, 64], 40),
    ([("pad", 16), ("build", 8), ("drums", 16), ("pad", 16), ("build", 8), ("drop", 32)] + OUT, [24, 64], 40),
    # The bass only comes in 8 bars later, and that is no drop of its own.
    (IN + [("drums", 8), ("drop", 24)] + BACK + [("drop", 32)] + OUT, [24, 80], 56),
], ids=["no drums", "no bass", "bass 8 bars later"])
def test_the_drop_somebody_put_there_is_the_drop(parts, mine, over):
    """That is what it is for: the program did not hear it."""
    x, one, _, bar = track(parts=parts)
    a = beats.set_drop(beats._analyse_audio(x), one + 24 * bar)
    for seconds in (15, 30, 60):
        seen = starts(a, one, bar, count=6, seconds=seconds)
        assert {drop for _, drop in seen} == {*mine} and not any(24 <= start < over for start, _ in seen), (seconds, seen)


def test_good_places_come_back_before_a_bad_one_is_taken():
    """Six places to start from, and thirty videos. Being different is what other clips, cuts and looks are for."""
    x, one, _, bar = track(parts=SHAPES["stop of 2 bars"])
    seen = starts(beats._analyse_audio(x), one, bar, count=30)
    assert set(seen) == {(d - n, d) for d in (24, 82) for n in (3, 4, 5)}
    assert min(seen.values()) >= 3 and sum(n for (start, drop), n in seen.items() if drop - start == 4) >= 12      # 4 bars most often


def test_a_song_without_a_real_drop_has_to_do_with_what_there_is():
    # Nothing but stops of two bars: then it starts in one of them, and has a drop.
    parts = [("intro", 2), ("drop", 16), ("break", 2), ("drop", 16), ("pad", 2), ("drop", 16)]
    x, one, _, bar = track(parts=parts)
    a = beats._analyse_audio(x)
    assert len(a["drops"]) >= 2 and max(build for build, _ in beats.builds(a)) <= 3
    seen = starts(a, one, bar)
    assert {start for start, _ in seen} <= {0, 18, 36} and all(drop - start == 2 for start, drop in seen)
    # Full on from start to end: any part will do.
    a = beats._analyse_audio(track(parts=[("drop", 48)])[0])
    assert a["drops"] == [] and len(videos(a, 3)) == 3


@pytest.fixture(scope="module")
def stops(tmp_path_factory):
    """A song with two stops, as 1.4 has it in the database: both are drops, and nothing says how much bass there is."""
    x, one, _, bar = track(parts=SHAPES["stop of 2 bars"])
    path = save(tmp_path_factory.mktemp("stops") / "song.wav", x)
    new = beats.analyse(path)
    old = beats._finish({k: v for k, v in new.items() if k not in ("full", "by_hand")} | {"heard_drops": [one + b * bar for b in (24, 42, 82, 100)]})
    old["heard_drops"][0::2] = new["heard_drops"]
    return path, new, json.loads(json.dumps(old)), one, bar


def at_bars(a, one, bar):
    return [round((d - one) / bar) for d in a["drops"]]


def test_a_song_from_1_4_is_put_right(stops):
    path, new, old, one, bar = stops
    assert at_bars(old, one, bar) == [24, 42, 82, 100] and old["drop_ok"]
    # Until it was listened to again it goes by the drums and by how loud it is.
    assert {drop for _, drop in starts(old, one, bar)} == {24, 82}
    a = beats.listen_again(path, old)
    assert a == new and at_bars(a, one, bar) == [24, 82]
    for unsure in ({**old, "drop_ok": False}, {**old, "heard_drops": [], "drops": [], "drop_ok": False}):
        assert at_bars(beats.listen_again(path, unsure), one, bar) == [24, 82]
    # The grid was moved by hand: that stays, and going back does not bring the false drops back.
    moved = beats.nudge(beats.nudge(old, 1), .25)
    a = beats.listen_again(path, moved)
    assert a["first_downbeat"] == moved["first_downbeat"] and len(a["drops"]) == 2
    a = beats.undo(beats.undo(a))
    assert at_bars(a, one, bar) == [24, 82] and a["first_downbeat"] == pytest.approx(old["first_downbeat"])


def test_a_drop_somebody_put_there_stays_the_first_one(stops):
    """Also when it sounds like the middle of a drop. The ones after it still have to be real."""
    path, new, old, one, bar = stops
    for b, others in ((42, [82]), (50, [82]), (100, [])):
        mine = beats.set_drop(old, one + b * bar + .1)
        a = beats.listen_again(path, mine)
        assert at_bars(a, one, bar) == [b, *others] and a["drop_ok"] and a["heard_drops"][0] == mine["heard_drops"][0]
        assert a == beats.listen_again(path, {k: v for k, v in mine.items() if k != "by_hand"}) and a["by_hand"]      # 1.4 did not note that
        for start, drop in starts(a, one, bar):
            assert drop in (b, *others) and drop - start in ((3, 4, 5) if b == 50 or drop == 82 else (2,))    # in the stop, if there is one
        assert at_bars(beats.undo(a), one, bar)[0] == 24
    again = beats.listen_again(path, {k: v for k, v in beats.set_drop(new, one + 50 * bar).items() if k != "full"})
    assert at_bars(again, one, bar) == [50, 82]


# ---------------------------------------------------------------- the person's corrections

@pytest.fixture(scope="module")
def found():
    x, one, drops, bar = track(lead=1.2)
    return beats._analyse_audio(x), one, drops, bar


def test_nudge(found):
    a, _, _, bar = found
    beat = a["beat"]
    for by in (.25, -.25, 1, -1, 4, -7.5):
        b = beats.nudge(a, by)
        check_shape(b)
        assert off(b["first_downbeat"], a["first_downbeat"] + by * beat, bar) < 1e-6
        assert max(map(abs, np.subtract(b["drops"], a["drops"]))) < 2.1 * beat   # on the line next to where they sounded
    b = a
    for _ in range(8):
        b = beats.nudge(b, .25)
    for _ in range(8):
        b = beats.nudge(b, -.25)
    assert b["drops"] == pytest.approx(a["drops"]) and b["energy"] == pytest.approx(a["energy"], abs=.002)
    assert b["first_downbeat"] == pytest.approx(a["first_downbeat"])
    for _ in range(12):                                  # three bars on, beat by beat: the lines are the same again
        b = beats.nudge(b, 1)
    assert b["drops"] == pytest.approx(a["drops"])       # and the drops did not go along
    assert a == found[0]                                 # the original is left alone


def test_set_downbeat(found):
    a, one, drops, bar = found
    beat = a["beat"]
    for k in range(4):                                   # a tap 60 ms late still means the beat it was meant for
        b = beats.set_downbeat(a, one + 5 * bar + k * beat + .06)
        check_shape(b)
        assert off(b["first_downbeat"], one + k * beat, bar) < .012 and b["bar_ok"]
    # Someone moves beat 1 away and back: the drops are where they were heard.
    b = beats.set_downbeat(beats.set_downbeat(a, one + 2 * beat), one)
    assert np.allclose(b["drops"], drops, atol=.015)
    # Dragged there: every millisecond is meant, however good the beat is. The drops stay next to where they were heard.
    for by in (.137, -.62, 1.9 * beat):
        b = beats.set_downbeat(a, one + 7 * bar + by, exact=True)
        check_shape(b)
        assert off(b["first_downbeat"], one + by, bar) < 1e-9 and b["bar_ok"]
        assert max(map(abs, np.subtract(b["drops"], drops))) < 2.1 * beat
    # Without a tempo to trust there is no beat to snap to.
    b = beats.set_downbeat({**a, "tempo_ok": False}, one + .1)
    assert off(b["first_downbeat"], one + .1, bar) < 1e-6


def test_set_drop(found):
    a, one, drops, bar = found
    b = beats.set_drop(a, one + 5 * bar + .5)
    check_shape(b)
    assert b["drops"][0] == pytest.approx(a["first_downbeat"] + 5 * bar, abs=1e-3) and b["drop_ok"]
    b = beats.set_drop(a, drops[1] + .2)                 # the second one is the one that counts: the first goes
    assert np.allclose(b["drops"], drops[1:], atol=.015)
    for silly in (-5, 1e6):
        check_shape(beats.set_drop(a, silly))
    c = beats.nudge(beats.set_drop(a, one + 5 * bar), 1)
    assert c["drops"][0] == pytest.approx(b["first_downbeat"] + 5 * bar + a["beat"], abs=1e-3)


def test_the_drop_that_was_pointed_at_survives_new_bar_lines(found):
    """The lines were two beats off when the person marked the drop. Once they are right, so is the drop."""
    a, one, _, bar = found
    beat = a["beat"]
    for wrong in (2, -2, 1, .5):
        off_grid = beats.set_downbeat(a, one + wrong * beat, exact=True)
        b = beats.set_downbeat(beats.set_drop(off_grid, one + 9 * bar + .03), one, exact=True)
        assert b["drops"][0] == pytest.approx(one + 9 * bar, abs=.015), wrong


def test_undo_brings_back_exactly_what_was_there(found):
    a, one, drops, bar = found
    a = {**a, "bar_ok": False, "drop_ok": False}         # the note "I was not sure" comes back too
    steps = [lambda x: beats.set_downbeat(x, one + .123, exact=True), lambda x: beats.set_drop(x, one + 20 * bar),
             lambda x: beats.nudge(x, .25), lambda x: beats.set_downbeat(x, one + 2 * a["beat"]),
             lambda x: beats.set_drop(x, 3.)]
    seen = [a]
    for step in steps:
        seen.append(step(seen[-1]))
        json.dumps(seen[-1])
    for was in reversed(seen[:-1]):
        now = beats.undo(seen.pop())
        assert {**now, "past": 0} == {**was, "past": 0} and len(now["past"]) == len(was.get("past", []))
    with pytest.raises(beats.BeatsError, match="undo"):
        beats.undo(a)
    # A song without any drop: one that was marked by mistake goes away again.
    none = {**a, "drops": [], "heard_drops": []}
    assert beats.undo(beats.set_drop(none, 9.))["drops"] == []
    # What changes nothing is no step, and the list does not grow for ever.
    b = beats.set_downbeat(a, one + 3 * bar)
    assert not beats.set_downbeat(b, one, exact=True).get("past") and not beats.nudge(b, 4).get("past")
    for _ in range(200):
        b = beats.nudge(b, 1)
    assert 20 <= len(b["past"]) <= 60


def test_an_analysis_without_the_extra_keys_still_works(found):
    a = {k: v for k, v in found[0].items() if k not in ("level", "heard_drops")}
    for b in (beats.nudge(a, 1), beats.set_downbeat(a, 9.), beats.set_drop(a, 9.), beats.undo(beats.nudge(a, 1))):
        check_shape(b)
