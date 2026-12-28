"""Real renders with tiny clips: every frame, the sound position and the file format are checked in the output."""

import json
import os
import re
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

from postman import ff, layers, paths, planner, render, textart
from postman.ff import FFError

RED, GREEN, BLUE, YELLOW = (220, 30, 30), (30, 200, 40), (30, 40, 220), (220, 210, 30)
QUIET = ["-y", "-loglevel", "error"]


@pytest.fixture(autouse=True)
def folders(tmp_path, monkeypatch):
    monkeypatch.setenv("MRPOSTMAN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MRPOSTMAN_DATA", str(tmp_path / "it's data: 100%"))  # the worst folder name a Mac allows


def colour_clip(out, rgb, seconds=1.0, size="320x180", rate=30, extra=()):
    ff.run([*QUIET, "-f", "lavfi", "-i", "color=c=#%02x%02x%02x:s=%s:r=%s:d=%s" % (*rgb, size, rate, seconds),
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", *extra, out])
    return out


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("media")
    m = {
        "red": colour_clip(d / "red, it's [one]: 100%.mp4", RED),
        "green": colour_clip(d / "green.mp4", GREEN, rate=60, size="181x321", extra=["-pix_fmt", "yuv444p"]),
        "blue": colour_clip(d / "blue.mp4", BLUE, rate=24),
        "short": colour_clip(d / "short.mp4", YELLOW, seconds=0.2),
    }
    # White on the left quarter, held the way a phone holds a portrait video: sideways, plus a note to turn it.
    ff.run([*QUIET, "-f", "lavfi", "-i", "color=black:s=320x180:r=30:d=0.5,drawbox=w=80:h=180:c=white:t=fill",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", d / "flat.mp4"])
    ff.run([*QUIET, "-display_rotation", "90", "-i", d / "flat.mp4", "-c", "copy", d / "phone.mov"])
    m["phone"] = d / "phone.mov"
    # 75 % HLG is what an iPhone records for plain white paper.
    ff.run([*QUIET, "-f", "lavfi", "-i", "color=black:s=180x320:r=30:d=0.5,format=yuv420p10le,lutyuv=y=721:u=512:v=512",
            "-c:v", "libx265", "-preset", "ultrafast", "-tag:v", "hvc1", "-color_primaries", "bt2020",
            "-color_trc", "arib-std-b67", "-colorspace", "bt2020nc",
            "-x265-params", "log-level=error:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc", d / "hlg.mov"])
    m["hlg"] = d / "hlg.mov"
    (d / "broken.mp4").write_bytes(m["blue"].read_bytes()[:900])
    m["broken"] = d / "broken.mp4"

    rng = np.random.default_rng(7)
    song = np.zeros((8 * 48000, 2), np.float32)
    for at in rng.integers(0, len(song) - 5000, 90):  # hits at random moments: only one position can match
        song[at:at + 4000] += (rng.standard_normal((4000, 2)) * np.exp(-np.arange(4000) / 700)[:, None]).astype(np.float32)
    song = np.clip(song, -1, 1)  # as loud as a master gets
    song.astype("<f4").tofile(d / "song.f32")
    raw = [*QUIET, "-f", "f32le", "-ar", "48000", "-ac", "2", "-i", d / "song.f32"]
    ff.run([*raw, d / "song.wav"])
    ff.run([*raw, "-ar", "44100", "-c:a", "libmp3lame", "-q:a", "2", d / "song.mp3"])
    ff.run([*raw, "-ac", "1", d / "mono.wav"])
    ff.run([*raw, "-ar", "44100", "-c:a", "aac", d / "song.m4a"])
    m.update({k: d / k for k in ("song.wav", "song.mp3", "mono.wav", "song.m4a")})

    cover = Image.new("RGB", (400, 400), (200, 0, 200))
    cover.save(d / "cover.png")
    m["cover"] = d / "cover.png"
    return m


def make_plan(media, names, song="song.wav", start=1.0, **more):
    segments = [{"clip_id": n, "path": str(media[n]), "src_start": s, "frames": f, "zoom": 1.0} for n, f, s in names]
    return {"song_path": str(media[song]), "cover_path": None, "fps": 30, "width": 1080, "height": 1920, "start": start,
            "frames": sum(s["frames"] for s in segments), "bpm": 174.0, "bars": 1, "kind": "drop", "drop_frame": None,
            "segments": segments, "hook": {"text": "", "style": "outline", "pos": "top"},
            "cover": {"layout": "none", "from_frame": 0}, "grade": "none", "flash": False, **more}


def small(plan):
    """The same video a quarter of the size: everything is on it, and it is made in a moment."""
    return {**plan, "width": 540, "height": 960}


def frames_of(path, w=54, h=96):
    """Every frame, shrunk, in RGB. Done here and not by ffmpeg, whose shrinking on a Mac now and then gets a frame's colours wrong."""
    p = ff.probe(path)
    raw = subprocess.run([ff.exe(), "-loglevel", "error", "-i", str(path), "-fps_mode", "passthrough", "-f", "rawvideo",
                          "-pix_fmt", "yuv420p", "-"], capture_output=True).stdout
    area, out = p.width * p.height, []
    for f in np.frombuffer(raw, np.uint8).reshape(-1, area * 3 // 2):
        planes = (f[:area].reshape(p.height, p.width), *f[area:].reshape(2, p.height // 2, p.width // 2))
        y, u, v = (x.reshape(h, x.shape[0] // h, w, x.shape[1] // w).mean((1, 3)) for x in planes)
        y, u, v = (y - 16) / 219, (u - 128) / 224, (v - 128) / 224
        out.append(np.stack([y + 1.5748 * v, y - 0.1873 * u - 0.4681 * v, y + 1.8556 * u], -1))
    return (np.array(out).clip(0, 1) * 255).round().astype(int)


def sync_error_ms(video, song, start):
    from scipy.signal import fftconvolve

    out, source = ff.decode_audio(video, 48000), ff.decode_audio(song, 48000)
    first, slack = round(start * 48000), 4800
    window = source[first - slack:first + len(out) + slack]
    return (int(np.argmax(fftconvolve(window, out[::-1], "valid"))) - slack) / 48


# ---------------------------------------------------------------- the finished video

def test_every_frame_is_from_the_right_clip(media, tmp_path):
    names = [("red", 11, 0.1), ("green", 10, 0.3), ("blue", 21, 0.0), ("red", 1, 0.9), ("short", 20, 0.1), ("green", 7, 0.0)]
    seen = []
    result = render.render(small(make_plan(media, names)), tmp_path / "out.mp4", seen.append)
    colours = {"red": RED, "green": GREEN, "blue": BLUE, "short": YELLOW}  # `short` is 6 frames long, so it loops
    want = np.array([colours[n] for n, count, _ in names for _ in range(count)])
    got = frames_of(result["path"]).mean((1, 2))
    assert len(got) == len(want) == 70
    assert np.abs(got - want).max() < 14
    assert seen[0] == 0 and seen[-1] == 1 and seen == sorted(seen)
    assert result["duration"] == pytest.approx(70 / 30)
    assert result["size"] == (tmp_path / "out.mp4").stat().st_size
    assert Image.open(result["thumb"]).size == (360, 640)


@pytest.mark.parametrize("song", ["song.wav", "song.mp3", "song.m4a", "mono.wav"])
def test_song_starts_exactly_where_the_plan_says(media, tmp_path, song):
    start = 2.3456
    piece = render._audio(make_plan(media, [], song=song, start=start), 3.0, tmp_path)
    assert abs(sync_error_ms(piece, media[song], start)) < 1
    out = ff.decode_audio(piece, 48000, channels=2)
    assert render._true_peak(out) <= 10 ** (-0.9 / 20)  # -1 dBTP
    assert np.abs(out[:, 0]).max() > 0.3 and np.abs(out[:, 1]).max() > 0.3  # mono plays on both sides


def test_file_is_what_the_platforms_ask_for(media, tmp_path):
    plan = make_plan(media, [("blue", 12, 0), ("red", 33, 0)], start=1.5)
    result = render.render(plan, tmp_path / "full.mp4")
    about = subprocess.run([ff.exe(), "-hide_banner", "-i", result["path"]], capture_output=True, text=True).stderr
    assert "h264 (High)" in about and "yuv420p(tv, bt709, progressive), 1080x1920" in about and " 30 fps, 30 tbr" in about
    assert "aac (LC)" in about and "48000 Hz, stereo" in about
    data = (tmp_path / "full.mp4").read_bytes()
    assert data.find(b"moov") < data.find(b"mdat")
    assert b"elst" not in data  # Instagram: "no edit lists"
    probe = ff.probe(result["path"])
    assert (probe.width, probe.height, probe.duration) == (1080, 1920, pytest.approx(1.5, abs=0.011))
    assert abs(sync_error_ms(result["path"], media["song.wav"], 1.5)) < 1
    assert not list(tmp_path.glob(".*part*"))


def test_drop_flash_cover_and_hook(media, tmp_path):
    plan = make_plan(media, [("blue", 10, 0), ("blue", 20, 0)], drop_frame=10, flash=True, cover_path=str(media["cover"]),
                     cover={"layout": "endcard", "from_frame": 18}, hook={"text": "drop", "style": "black_box", "pos": "center"})
    f = frames_of(render.render(small(plan), tmp_path / "drop.mp4")["path"])
    corner = f[:, 2:8, 2:8].mean((1, 2, 3))
    assert corner[9] < 110 and corner[10] > 225 and corner[10] > corner[11] > corner[12] > corner[14] + 10
    assert abs(corner[14] - corner[9]) < 6
    assert corner[18] < 0.75 * corner[17]  # the footage goes dark behind the cover, on that very frame
    middle = f[:, 45:50, 24:30].mean((1, 2))
    assert np.abs(middle[26] - (200, 0, 200)).max() < 16
    assert f[10, 38:43, 22:32].min() < 40  # the hook stays readable during the flash


def test_a_video_that_starts_on_the_drop_does_not_open_white(media, tmp_path):
    plan = make_plan(media, [("blue", 10, 0)], drop_frame=0, flash=True)  # plans saved by older versions say so
    f = frames_of(render.render(small(plan), tmp_path / "open.mp4")["path"])
    assert np.abs(f[:4].mean((1, 2)) - BLUE).max() < 14


def test_a_clip_that_ends_a_blink_too_soon_does_not_jump_back(tmp_path):
    ramp = tmp_path / "ramp.mp4"  # frame n is n steps brighter than black
    ff.run([*QUIET, "-f", "lavfi", "-i", "color=black:s=180x320:r=30:d=1,format=yuv420p,geq=lum=16+7*N:cb=128:cr=128",
            "-c:v", "libx264", "-qp", "4", ramp])

    def steps(frames):
        shot = render._Shot(str(ramp), 0.9, frames, 0, frames, 1.0, None, False)
        decoder, out = render._Decoder(shot, 180, 320, "none"), []
        for _ in range(frames):
            frame = decoder.frame()
            out.append(round((frame[:180 * 320].mean() - 16) / 7))
            frame[:] = 16  # as the hook and the cover are drawn right on it
        return out

    assert steps(3) == [27, 28, 29]
    assert steps(8) == [27, 28, 29, 29, 29, 29, 29, 29]
    assert steps(12) == [27, 28, 29, *range(9)]  # really too short: round again


def test_a_reader_that_will_not_close_on_a_busy_mac(media, tmp_path, monkeypatch):
    """All its pictures are here, so a video does not fail because the program behind them takes long to go away."""
    wait = subprocess.Popen.wait

    def slow(self, timeout=None):
        if timeout == 5:
            raise subprocess.TimeoutExpired("ffmpeg", timeout)
        return wait(self, timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", slow)
    names = [("red", 11, 0.1), ("short", 20, 0.1), ("green", 7, 0.0)]  # `short` ends early and goes round
    got = frames_of(render.render(small(make_plan(media, names)), tmp_path / "out.mp4")["path"]).mean((1, 2))
    assert len(got) == 38 and np.abs(got[12:30] - YELLOW).max() < 14


@pytest.mark.parametrize("kind", ["mpegts", "mpeg"])
def test_a_camcorder_clip_starts_where_the_plan_says(tmp_path, kind):
    """ffmpeg starts these files at the next key frame. That was up to half a second late, and so short of pictures at the end."""
    ramp = tmp_path / "ramp"  # frame n is 3n steps brighter than black, and every 15th is a key frame
    ff.run([*QUIET, "-f", "lavfi", "-i", "color=black:s=180x320:r=30:d=2,format=yuv420p,geq=lum=16+3*N:cb=128:cr=128", "-c:v",
            "libx264" if kind == "mpegts" else "mpeg2video", "-qmin", "1", "-q:v", "1", "-g", "15", "-bf", "2", "-f", kind, ramp])
    for start in (0, 10, 40, 47):
        shot = render._Shot(str(ramp), start / 30, 12, 0, 12, 1.0, None, False)
        decoder = render._Decoder(shot, 180, 320, "none")
        shown = [(decoder.frame()[:180 * 320].mean() - 16) / 3 for _ in range(12)]
        assert np.abs(np.array(shown) - np.arange(start, start + 12)).max() < 1.1


def test_zoom_starts_at_rest_and_punches_on_the_drop(media):
    def edge(**kw):  # how far down the white part starts in each of 12 frames: 240 of 320 when nothing is zoomed
        shot = render._Shot(**{**dict(path=str(media["phone"]), src_start=0, frames=12, first=0, length=12, zoom=1.0, drop=None, soft=False), **kw})
        decoder = render._Decoder(shot, 180, 320, "none")
        return np.array([(decoder.frame()[:180 * 320].reshape(320, 180)[:, 90] < 128).sum() for _ in range(12)])

    assert set(edge()) == {240}
    push, punch = edge(zoom=1.15), edge(drop=6)
    assert push[0] == 240 and push[11] == pytest.approx(160 + 80 * 1.149, abs=1) and (np.diff(push) >= 0).all()
    assert set(punch[:6]) == {240} and punch[6] == pytest.approx(160 + 80 * 1.17, abs=1) and (np.diff(punch[6:]) <= 0).all()


def test_phone_clips_stay_upright_and_hdr_looks_normal(media, tmp_path):
    f = frames_of(render.film(make_plan(media, [("phone", 6, 0), ("hlg", 6, 0)]), tmp_path / "p.mp4")["path"])
    flat = Image.fromarray(np.zeros((180, 320), np.uint8))
    ImageDraw.Draw(flat).rectangle((0, 0, 79, 179), fill=255)
    turned = np.asarray(flat.rotate(90, expand=True).resize((54, 96))).astype(int)  # what the phone's own player shows
    assert np.abs(f[2, :69, :, 0] - turned[:69]).max() < 25 and np.abs(f[2, 75:, :, 0] - turned[75:]).max() < 25
    paper = f[9].mean((0, 1))
    assert paper.min() > 215 and paper.max() < 248 and np.ptp(paper) < 5  # white, not grey, not burnt out, no tint


def test_broken_clip_is_named_and_nothing_is_left_behind(media, tmp_path):
    out = tmp_path / "v" / "bad.mp4"
    with pytest.raises(FFError, match="broken.mp4") as e:
        render.render(small(make_plan(media, [("red", 5, 0), ("broken", 5, 0)])), out)
    assert e.value.detail
    with pytest.raises(FFError, match="gone.mp4"):
        render.film(make_plan({**media, "gone": tmp_path / "gone.mp4"}, [("gone", 5, 0)]), out)
    with pytest.raises(FFError, match="after the end of “song.wav”"):
        render.film(make_plan(media, [("red", 5, 0)], start=99), out)
    assert list(out.parent.iterdir()) == []


def test_the_encoder_of_a_killed_program_cannot_spoil_the_next_try(media, tmp_path):
    old = [tmp_path / name for name in (".one.part.mp4", ".one.0123abcd.part.mp4")]
    keep = [tmp_path / name for name in (".one 2.0123abcd.part.mp4", ".one.jpg")]
    for file in (*old, *keep):
        file.write_bytes(b"left behind")
    names, ghosts = set(), [open(file, "r+b") for file in old]

    def still_writing(done):
        for ghost in ghosts:
            ghost.seek(0)
            ghost.write(b"x" * 100_000)
            ghost.flush()
        names.update(file.name for file in tmp_path.glob(".one.*part.mp4"))

    for _ in range(2):
        result = render.film(make_plan(media, [("red", 20, 0)]), tmp_path / "one.mp4", still_writing)
        assert np.abs(frames_of(result["path"]).mean((1, 2)) - RED).max() < 14
    assert len(names) == 2 and all(re.fullmatch(r"\.one\.[0-9a-f]{8}\.part\.mp4", name) for name in names)
    assert {*tmp_path.glob(".*")} == {*keep}
    for ghost in ghosts:
        ghost.close()


@pytest.mark.parametrize("make", [render.render, render.film])
def test_render_can_be_stopped(media, tmp_path, make):
    class Stop(Exception):
        pass

    def stop(done):
        if done > 0.1:
            raise Stop

    began = time.time()
    with pytest.raises(Stop):
        make(small(make_plan(media, [("red", 30, 0)] * 6)), tmp_path / "s" / "stop.mp4", stop)
    assert time.time() - began < 15 and list((tmp_path / "s").iterdir()) == []


# ---------------------------------------------------------------- from one picture to the next

W, H = 180, 320                    # small, but upright like the real ones


@pytest.fixture(scope="session")
def ramp(tmp_path_factory):
    """Frame n is 3n steps brighter than black, 60 frames, so every frame says which one it is."""
    out = tmp_path_factory.mktemp("ramp") / "ramp.mp4"
    ff.run([*QUIET, "-f", "lavfi", "-i", "color=black:s=180x320:r=30:d=2,format=yuv420p,geq=lum=21+3*N:cb=128:cr=128",
            "-c:v", "libx264", "-qp", "2", out])
    return out


@pytest.fixture(scope="session")
def busy(tmp_path_factory):
    """A clip with a lot to see, everywhere different from frame to frame."""
    out = tmp_path_factory.mktemp("busy") / "busy.mp4"
    ff.run([*QUIET, "-f", "lavfi", "-i", "testsrc2=s=360x640:r=30:d=3", "-c:v", "libx264", "-crf", "10", "-pix_fmt", "yuv420p", out])
    return out


def new_plan(clips, cuts, **more):
    """clips: a file and a start per picture. cuts: (frames, how it comes in, how many frames that takes)."""
    segments = [{"clip_id": "c", "path": str(path), "src_start": start, "frames": frames, "zoom": 1.0, "beats": 1.0,
                 "into": {"type": kind, "frames": n}} for (path, start), (frames, kind, n) in zip(clips, cuts)]
    return {**make_plan({"song.wav": "none"}, []), "segments": segments, "frames": sum(c[0] for c in cuts), **more}


def shown(plan, w=W, h=H, film=False, grade="none", baked=False):
    """Every frame before the filter and the words, not squeezed by an encoder."""
    footage = render._Footage(render._shots(plan, render._soft_before(plan)), w, h, grade, baked, film)
    try:
        return np.array(list(footage))
    finally:
        footage.close()


def level(frames):
    """Which picture of the ramp each frame is. On a Mac the video tool makes every scaled picture about 2 of 255 darker."""
    return (frames[:, :W * H].mean(1) - 20) / 3


@pytest.mark.parametrize("kind,n", [("fade", 12), ("fade", 20), ("whip", 6)])
def test_the_new_picture_takes_over_on_the_cut_frame(media, kind, n):
    f = shown(new_plan([(media["red"], 0.3), (media["green"], 0.3)], [(20, "cut", 0), (20, kind, n)]))
    assert len(f) == 40
    light = (f[:, :W * H].mean(1) - 16) ** (2 if kind == "fade" else 1)        # a fade mixes light, a whip mixes places
    share = (light - light[0]) / (light[-1] - light[0])
    assert share[20] == pytest.approx(0.5, abs=0.09) and share[19] < 0.44 and share[21] > 0.56
    assert np.abs(share[:20 - n // 2 + 1]).max() < 0.02 and np.abs(share[20 + n // 2:] - 1).max() < 0.02
    assert (np.diff(share[20 - n // 2:20 + n // 2 + 1]) >= -0.01).all()


def test_both_clips_keep_running_while_they_change(ramp):
    def read(**kw):
        shot = render._Shot(str(ramp), kw.pop("start") - 0.001, 6, 0, 6, 1.0, None, False, **kw)  # early, like _shots does
        decoder = render._Decoder(shot, W, H, "none", baked=False)
        return level(np.array([decoder.frame() for _ in range(shot.lead + 6 + shot.tail)])).round().tolist()

    assert read(start=1.0, lead=3, tail=4) == [*range(27, 40)]
    assert read(start=0.0, lead=3) == [0, 0, 0, *range(6)]                      # nothing before it: its first picture waits
    assert read(start=1 / 30, lead=3) == [0, 0, *range(7)]
    assert read(start=1.8, tail=6) == [*range(54, 60), *[59] * 6]              # over before the change is: it stands still
    assert read(start=1.9, tail=3) == [57, 58, 59, 59, 59, 59, 59, 59, 59]
    assert read(start=2 - 1 / 30, lead=2, tail=3) == [57, 58, 59, *[59] * 8][:11]


def test_a_clip_that_loops_can_fade_too(media, ramp):
    short = media["short"]                                                     # 6 frames long
    f = shown(new_plan([(ramp, 0), (short, 0), (ramp, 0.5)], [(20, "cut", 0), (30, "fade", 12), (20, "fade", 12)]))
    assert len(f) == 70
    yellow = f[35][W * H:].mean()
    assert np.abs(f[26:44, W * H:].mean(1) - yellow).max() < 1.5               # as it is, for as long as it is alone


@pytest.mark.parametrize("frames", [1, 2, 3, 5, 6])
def test_half_a_beat_is_long_enough_for_any_change(media, ramp, frames):
    kinds = ["fade", "whip", "glitch", "fade", "shake", "whip", "flash", "zoom", "fade", "whip"]
    plan = new_plan([(ramp, 0.1 * i) for i in range(11)], [(frames, "cut", 0), *((frames, k, 20) for k in kinds)])
    shots = render._shots(plan, None)
    assert all(shot.lead + after.lead < frames for shot, after in zip(shots, shots[1:]))  # two changes never meet
    assert [shot.lead for shot in shots if shot.into in ("fade", "whip")] == [(frames - 1) // 2] * 6
    assert len(shown(plan)) == 11 * frames


def test_every_effect_ends_when_it_should(busy):
    cuts = {kind: shown(new_plan([(busy, 0), (busy, 1.5)], [(12, "cut", 0), (24, kind, n)]))
            for kind, n in {"cut": 0, "glitch": 4, "shake": 5, "flash": 3, "zoom": 0}.items()}
    plain, luma = cuts.pop("cut"), slice(0, W * H)
    for kind, last in {"glitch": 4, "shake": 5}.items():
        changed = np.abs(cuts[kind][:, luma].astype(int) - plain[:, luma]).mean(1)
        assert set(np.flatnonzero(changed)) == {12 + i for i in range(last)}, kind
        assert changed[12] > 8 and changed[12] > changed[11 + last]            # a hit that dies away
    white = [np.percentile(cuts["flash"][n][luma], 5) for n in range(11, 17)]
    assert white[1] > 200 > white[2] > white[3] > white[4] + 10
    for kind in ("zoom", "flash"):
        assert (cuts[kind][:12] == plain[:12]).all() and (cuts[kind][33:] == plain[33:]).all()
        assert (cuts[kind][16] != plain[16]).any()


def test_a_shake_never_shows_the_edge_of_the_picture():
    white = np.full(W * H * 3 // 2, 200, np.uint8)
    for at in (10, 11):
        shot = render._Shot("", 0, 9, 0, 9, 1.0, None, False, at=at, into="shake", move=6)
        look = render._Look(shot, W, H, W, H, "none")
        assert all(look(white, n).min() == 200 for n in range(9))
        assert render._pose(shot, 0)[0] < 1.16                                 # small moves: hardly any picture is lost


def test_the_first_picture_comes_from_nowhere(busy):
    plain = shown(new_plan([(busy, 0)], [(9, "cut", 0)]))
    for kind in ("flash", "fade", "glitch", "shake", "zoom", "whip"):          # Instagram shows frame 0 as the cover of the Reel
        assert (shown(new_plan([(busy, 0)], [(9, kind, 6)])) == plain).all()


def test_a_picture_can_stand_still(media, ramp):
    plan = new_plan([(ramp, 0), (ramp, 0.5), (media["red"], 0)], [(15, "cut", 0), (10, "cut", 0), (10, "whip", 6)])
    plan["segments"][1]["still"] = True
    assert level(shown(plan))[:23].round().tolist() == [*range(15), *[15] * 8]


def test_only_a_few_clips_are_read_at_once(ramp, monkeypatch):
    alive, most, stop = set(), [], render._Decoder.stop

    class Counted(render._Decoder):
        def __init__(self, *a, **kw):
            alive.add(self)
            most.append(len(alive))
            super().__init__(*a, **kw)

        def stop(self):
            alive.discard(self)
            stop(self)
    monkeypatch.setattr(render, "_Decoder", Counted)
    plan = new_plan([(ramp, 0.1 * i) for i in range(9)], [(8, "fade", 8)] * 9)
    for film, limit in ((False, 3), (True, 6)):
        most.clear()
        assert len(shown(plan, film=film)) == 72
        assert max(most) == limit and not alive


# ---------------------------------------------------------------- old videos, films and single pictures

def test_old_plans_are_made_the_old_way(media, busy, tmp_path, monkeypatch):
    made, command = [], render._Decoder._command

    def watched(self, *a):
        args, folder = command(self, *a)
        made.append((self.shot.at, self.shot.lead, self.shot.tail, args[args.index("-vf") + 1]))
        return args, folder
    monkeypatch.setattr(render._Decoder, "_command", watched)
    plan = make_plan({**media, "busy": busy}, [("busy", 6, 0), ("busy", 9, 1)], drop_frame=6, grade="punch")
    render.render(plan, tmp_path / "old.mp4")
    made.sort()                                                                # two are read at once, in either order
    made = [m[1:] for m in made]
    assert [m[:2] for m in made] == [(0, 0)] * 2 and all(render.OLD_GRADES["punch"] in m[2] for m in made)
    assert "perspective" not in made[0][2] and f"gte((on-1+0),0)*{render.PUNCH}" in made[1][2]


def test_a_clip_starts_on_the_frame_the_plan_means(media, ramp):
    start = 0.3667                                                             # the planner's way to write frame 11
    new = new_plan([(ramp, start), (ramp, start)], [(5, "cut", 0), (5, "whip", 4)])
    assert level(shown(new))[[0, 1, 2, 8, 9]].round().tolist() == [11, 12, 13, 14, 15]
    old = make_plan({**media, "ramp": ramp}, [("ramp", 5, start)])             # one late since 1.0, and it has to stay like that
    for baked in (True, False):
        assert level(shown(old, baked=baked)).round().tolist() == [12, 13, 14, 15, 16]


@pytest.mark.parametrize("grade", render.OLD_GRADES)
def test_the_quick_way_looks_like_the_real_thing(media, busy, grade):
    plan = make_plan({**media, "busy": busy}, [("busy", 4, 0), ("busy", 6, 1)], drop_frame=4, cover_path=str(media["cover"]),
                     cover={"layout": "endcard", "from_frame": 8})
    plan["segments"][0]["zoom"] = 1.15
    old, new = (shown(plan, 1080, 1920, grade=grade, baked=baked).astype(int) for baked in (True, False))
    assert len(old) == len(new) == 10
    apart = np.abs(old - new).mean(1)
    assert apart[:8].max() < 2.5 and apart[8:].max() < 4                       # of 255. From frame 8 on it is blurred


def test_a_film_shows_what_the_video_will_be(busy):
    kinds = [("cut", 0), ("whip", 6), ("glitch", 4), ("shake", 5), ("fade", 10), ("flash", 3)]
    plan = new_plan([(busy, 0.4 * i) for i in range(6)], [(12, *k) for k in kinds])
    big, small = shown(plan, 360, 640), shown(plan, 180, 320, film=True)
    half = big[:, :360 * 640].reshape(-1, 320, 2, 180, 2).mean((2, 4)).reshape(len(big), -1)
    apart = np.abs(half - small[:, :180 * 320]).mean(1)
    assert len(big) == len(small) == 72 and apart.max() < 6
    for n in range(12, 72):                                                    # and it is the same moment, not just the same clip
        assert apart[n] < np.abs(half[n - 1] - small[n, :180 * 320]).mean()


def test_a_change_only_reads_what_is_new(media, busy, tmp_path, monkeypatch):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(busy.read_bytes())
    plan = new_plan([(clip, 0.1 * i) for i in range(5)], [(9, "cut", 0), (9, "whip", 6), (9, "zoom", 0), (9, "fade", 8), (9, "cut", 0)],
                    song_path=str(media["song.wav"]))
    read, popen = [], subprocess.Popen

    def counted(args, *a, **kw):
        read.extend(["clip"] * (str(clip) in args) + ["song"] * (str(media["song.wav"]) in args))
        return popen(args, *a, **kw)
    monkeypatch.setattr(subprocess, "Popen", counted)

    def again():
        read.clear()
        path = render.film(plan, tmp_path / "x.mp4")["path"]
        reads = read.count("clip"), read.count("song")
        return *reads, frames_of(path)

    monkeypatch.setattr(render, "_probe", lambda *a: ff.Probe(3, 360, 640, 30, True, False, False))
    clips, songs, first = again()
    assert (clips, songs) == (5, 1)
    assert again()[:2] == (0, 0)
    plan["grade"], plan["segments"][2]["zoom"] = "warm", 1.1
    plan["segments"][1]["into"] = {"type": "glitch", "frames": 4}
    clips, songs, second = again()
    assert (clips, songs) == (0, 0) and np.abs(first - second).mean() > 5
    plan["segments"][4]["src_start"] = 2.0
    assert again()[:2] == (1, 0)
    ff.run([*QUIET, "-i", media["red"], "-t", "0.9", clip])                    # another clip under the same name
    clips, _, third = again()
    assert clips >= 5 and np.abs(third[20, 60] - third[20, 20]).max() < 25


def test_the_shelf_never_gets_too_full():
    kept = render._Kept(100)
    for i in range(10):
        kept.put(i, b"x" * 30)
        kept.get(0)                                                            # used all the time, so it stays
    assert list(kept.things) == [8, 9, 0] and kept.size == 90
    kept.put(0, b"")
    assert kept.get(0) == b"" and kept.get(1) is None and kept.size == 60


def test_one_picture_is_the_one_in_the_video(media, busy, tmp_path):
    plan = new_plan([(busy, 0.2), (busy, 1.5), (media["short"], 0.1), (busy, 0.0)], [(12, "cut", 0), (12, "whip", 6), (20, "fade", 8), (12, "flash", 3)],
                    song_path=str(media["song.wav"]), cover_path=str(media["cover"]), cover={"layout": "corner", "from_frame": 0},
                    hook={"text": "night bus", "style": "outline", "pos": "bottom"}, grade="cold")
    video = frames_of(render.render(small(plan), tmp_path / "v.mp4")["path"])
    for n in (0, 5, 11, 12, 14, 20, 24, 30, 43, 44, 50, 99):                   # 30: long after the short clip went round
        out = render.picture(plan, n, tmp_path / "p" / "one.jpg", 540, 960)
        got = np.asarray(Image.open(out).resize((54, 96), Image.BOX)).astype(int)
        apart = np.abs(video - got).mean((1, 2, 3))
        assert apart[min(n, 55)] < 5 and apart[min(n, 55)] < apart.min() + 1, n
    assert Image.open(render.picture(plan, 3, tmp_path / "big.jpg")).size == (1080, 1920)
    assert {f.name for f in tmp_path.rglob("*.jpg")} >= {"one.jpg", "big.jpg"} and not list(tmp_path.rglob(".*part*"))
    with pytest.raises(FFError, match="gone.mp4"):
        render.picture(new_plan([(tmp_path / "gone.mp4", 0)], [(9, "cut", 0)]), 0, tmp_path / "no.jpg")


def test_words_that_go_at_the_drop(media, busy, tmp_path):
    """Gone on the very frame of the drop, with the artwork too. Nothing to go at: they stay to the end."""
    def words(until, drop, **more):
        plan = new_plan([(media["blue"], 0), (media["blue"], 0)], [(10, "cut", 0), (12, "cut", 0)], drop_frame=drop,
                        song_path=str(media["song.wav"]), hook={"text": "night bus", "style": "white_box", "pos": "top", **until}, **more)
        out = render.render(small(plan), tmp_path / "w.mp4")["path"]
        there = [int(f[12:40].min(axis=2).max()) > 150 for f in frames_of(out)]           # white in a blue picture
        for n in (9, 10, 21):                                                             # the cover picture is the same
            one = np.asarray(Image.open(render.picture(plan, n, tmp_path / "w.jpg", 540, 960)).resize((54, 96), Image.BOX))
            assert (int(one[12:40].min(axis=2).max()) > 150) == there[n]
        return there
    stay, go = [True] * 22, [True] * 10 + [False] * 12
    assert words({"until": "drop"}, 10) == go
    assert words({"until": "drop"}, 10, cover_path=str(media["cover"]), cover={"layout": "corner", "from_frame": 0}) == go
    assert words({"until": "end"}, 10) == words({}, 10) == stay                           # {}: a plan from before 1.1
    assert words({"until": "drop"}, None) == words({"until": "drop"}, 0) == stay


# ---------------------------------------------------------------- what is new in 1.2: the film, the filters, things on top

@pytest.fixture(scope="session")
def club(tmp_path_factory):
    """Dark, with coloured lights and something pale in the middle, and it moves."""
    out = tmp_path_factory.mktemp("club") / "club.mp4"
    ff.run([*QUIET, "-f", "lavfi", "-i", "color=0x120c20:s=540x960:r=30:d=3", "-vf",
            "drawbox=x=40:y=60:w=90:h=500:c=0x20d0c0:t=fill,drawbox=x=400:y=100:w=70:h=520:c=0xd030c0:t=fill,"
            "drawbox=x=190:y=300:w=160:h=200:c=0xe0b090:t=fill,drawbox=x=0:y=700:w=540:h=260:c=0x302018:t=fill,scroll=h=0.004",
            "-c:v", "libx264", "-qp", "8", "-pix_fmt", "yuv420p", out])
    return out


def plan_12(clip, art=None, cuts=((20, "cut", 0), (20, "fade", 8), (20, "cut", 0)), **more):
    """A plan of 1.2: it has seconds."""
    plan = new_plan([(clip, .3 * i) for i in range(len(cuts))], cuts, cover_path=art and str(art))
    return {**plan, "seconds": plan["frames"] / 30, "amount": 1.0, "hook": {**layers.TEXT, "text": ""}, "cover": {**layers.ART}, **more}


def seen(plan, n, folder, w=540, h=960, **how):
    return np.asarray(Image.open(render.picture(plan, n, folder / "seen.jpg", w, h, **how)).convert("RGB")).astype(int)


STOOD = {   # where 1.1 had "night bus, out now" and its artwork, in a full frame. Only wide words are in the middle now
    ("outline", "top"): (247, 251, 833, 467), ("outline", "center"): (247, 696, 833, 912), ("outline", "bottom"): (247, 1140, 833, 1356),
    ("white_box", "top"): (308, 232, 772, 446), ("white_box", "center"): (308, 698, 772, 912), ("white_box", "bottom"): (308, 1164, 772, 1379),
    ("black_box", "top"): (295, 232, 785, 456), ("black_box", "center"): (295, 693, 785, 917), ("black_box", "bottom"): (295, 1154, 785, 1378),
    ("big_center", "top"): (155, 260, 926, 651), ("big_center", "center"): (277, 269, 810, 1342), ("big_center", "bottom"): (155, 959, 926, 1351),
    "corner": (415, 1110, 665, 1360), "center": (190, 630, 890, 1330), "endcard": (150, 590, 930, 1370), "poster": (218, 688, 862, 1332)}


@pytest.mark.parametrize("what", STOOD)
def test_things_nobody_moved_stand_where_1_1_had_them(media, what):
    art = isinstance(what, str)
    thing = {**layers.ART, "layout": what} if art else {**layers.TEXT, "text": "night bus, out now", "style": what[0], "pos": what[1]}
    kind, cover = ("art", str(media["cover"])) if art else ("text", None)
    assert np.abs(np.subtract(solid(drawn(thing, kind, cover=cover)), STOOD[what])).max() <= 1
    if not art:
        assert np.abs(np.subtract(solid(textart.hook_png(thing)), STOOD[what])).max() <= 1
    # And by itself it is the same picture, with its middle where `placed` says.
    alone = textart.art_png(cover, thing) if art else textart.text_png(thing)
    at = textart.placed(thing, {"cover_path": cover}, kind)
    assert np.abs(np.subtract(alone.size, (at["w"] * 1080, at["h"] * 1920))).max() <= .5
    left, top = at["x"] * 1080 - alone.width / 2, at["y"] * 1920 - alone.height / 2
    box = solid(alone)
    assert np.abs(np.add(box, (left, top, left, top)) - STOOD[what]).max() <= 1.6


@pytest.mark.parametrize("layout, pos", [("corner", "top"), ("corner", "center"), ("corner", "bottom"), ("center", "top"),
                                         ("endcard", "top"), ("poster", "top")])
def test_words_of_1_1_stay_beside_the_artwork(layout, pos):
    """Any change turns its plan into one of today, and the editor shows that one from the start."""
    analysis = {"bpm": 174.0, "beat": 60 / 174, "first_downbeat": 0.0, "duration": 60.0, "bars": 43, "drops": [], "energy": [1.0] * 43}
    for style in ("outline", "white_box", "black_box"):
        for text in ("wait for it", "this one is for everybody on the night bus home"):
            old = make_plan({"c": "/c.mp4", "song.wav": "/s.wav"}, [("c", 331, 0)], start=0.0, bars=8, cover_path="/a.jpg",
                            cover={"layout": layout, "from_frame": 0 if layout == "corner" else 250},
                            hook={"text": text, "style": style, "pos": pos, "until": "end"})
            words = next(thing for thing in render._on_top(old) if thing.kind == "text")
            was = solid(drawn(words.about, box=words.box))
            now = solid(drawn(planner.replan(old, {}, analysis, [], {"grade": "warm"}, 1)["hook"]))
            assert now[3] <= textart.CARDS[layout].hook_box[3] and abs(sum(now[::2]) - 1080) <= 12        # clear of it, in the middle
            edge = {"top": now[1] - was[1], "bottom": now[3] - was[3]}.get(pos, (now[1] + now[3] - was[1] - was[3]) / 2)
            assert abs(edge) <= 4 and .6 < (now[2] - now[0]) / (was[2] - was[0]) < 1.25


@pytest.mark.parametrize("style", textart.STYLES)
def test_a_bigger_text_is_drawn_bigger_and_not_blown_up(style):
    text = {**layers.TEXT, "text": "this one goes out to everybody on the last bus home", "style": style}
    one, three = textart.text_png(text), textart.text_png({**text, "size": 3.0})
    assert np.abs(np.subtract(three.size, np.multiply(one.size, 3))).max() <= 2
    on = lambda img: np.asarray(Image.alpha_composite(Image.new("RGBA", img.size, (90, 90, 90, 255)), img).convert("L")).astype(int)
    assert np.abs(on(three.resize(one.size, Image.LANCZOS)) - on(one)).mean() < 5           # the same lines: other breaks give 10 to 70
    steps = lambda img: np.percentile(np.abs(np.diff(on(img), axis=1)), 99.7)
    if style != "neon":                                                                      # that one is soft by nature
        assert steps(three) > 1.7 * steps(one.resize(three.size, Image.BICUBIC))             # with edges of its own
    half = textart.text_png({**text, "size": 3.0}, .5)
    assert np.abs(np.subtract(half.size, np.divide(three.size, 2))).max() <= 1


def test_line_breaks_stay():
    lines = lambda text: textart._block(text, "outline", "top", textart.SAFE).lines
    assert lines("night\nbus") == ("night", "bus") and lines("night bus") == ("night bus",)
    assert lines("\n night \n\n bus\n") == ("night", "", "bus")                             # a gap that somebody made
    typed = "this one goes\nout to everybody\non the night bus\ntonight"                      # all of them fit: no other breaks for bigger letters
    for style in textart.STYLES:
        for pos in ("top", "center"):
            assert "\n".join(textart._block(typed, style, pos, textart.SAFE).lines).lower() == typed, (style, pos)
    tall = lambda text: (lambda box: box[3] - box[1])(solid(drawn({"text": text, "style": "white_box"})))
    assert tall("night\n\nbus") > 1.4 * tall("night\nbus")
    gap = drawn({"text": "night\n\nbus", "style": "white_box"}).getchannel("A").crop((540, 0, 541, 1920))
    assert (np.diff((np.asarray(gap).ravel() > 200).astype(int)) == 1).sum() == 2            # no empty box between the two


def test_colours_of_a_text():
    def colours(**how):
        img = textart.text_png({"text": "HHH", **how})
        x = np.asarray(img)[..., :3][np.asarray(img)[..., 3] > 250]
        return {tuple(int(v) for v in c) for c, n in zip(*np.unique(x, axis=0, return_counts=True)) if n > .05 * len(x)}
    assert colours(style="outline") == {(255, 255, 255), (0, 0, 0)}
    assert colours(style="outline", color="#ff2030") == {(255, 32, 48), (0, 0, 0)}
    assert colours(style="outline", color="#101010") == {(16, 16, 16), (255, 255, 255)}      # black in black: nobody could read that
    for style in ("white_box", "black_box"):
        assert colours(style=style, color="#ffe600") == {(255, 230, 0), textart.BLACK}
        assert colours(style=style, color="#1030a0") == {(16, 48, 160), (255, 255, 255)}
    assert (255, 32, 48) in colours(style="plain", color="#ff2030")
    glow = np.asarray(textart.text_png({"text": "HHH", "style": "neon", "color": "#20ff40"}))
    rim = glow[(glow[..., 3] > 60) & (glow[..., 3] < 200)].astype(int)
    assert (rim[:, 1] > rim[:, 0] + 60).mean() > .8                                          # the light around it has the colour
    assert textart.text_png({"text": " \n", "style": "neon"}).size == (1, 1)


def test_what_the_page_shows_is_what_comes_out(media, club, tmp_path):
    """Built the way the page does it: the film, soft and dark behind big artwork, and the cut out pictures on it."""
    art = Image.linear_gradient("L").resize((300, 200)).convert("RGB")
    art.save(tmp_path / "art.png")
    plan = plan_12(club, tmp_path / "art.png", drop_frame=20, grade="warm", amount=.6,
                   hook={**layers.TEXT, "text": "wait for\nthe drop", "x": .4, "y": .3, "size": 1.3, "turn": 12.0, "to": "drop"},
                   texts=[{**layers.TEXT, "id": "t1", "text": "night bus", "style": "neon", "from": 10},
                          {**layers.TEXT, "id": "t2", "text": "out friday", "style": "white_box", "color": "#ffe600", "x": .97, "y": .8, "size": 1.8, "turn": -70.0}],
                   cover={**layers.ART, "layout": "endcard", "x": .55, "y": .6, "size": .8, "turn": -9.0, "from": 40})
    for n, there in {5: "hook t2", 19: "hook t1 t2", 20: "t1 t2", 58: "art t1 t2"}.items():
        page = Image.fromarray(seen(plan, n, tmp_path, top=False).astype(np.uint8))
        if "art" in there:
            soft, dark = render.SOFT["blur"] * 540, render.SOFT["dark"]
            page = page.filter(ImageFilter.GaussianBlur(soft)).point(lambda v: v * (1 - dark))
        bare, page = np.asarray(page).astype(int), page.convert("RGBA")
        for thing in [plan["cover"], *layers.texts(plan)]:
            kind = "art" if "layout" in thing else "text"
            if thing.get("id", "art") in there.split():
                at = textart.placed(thing, plan, kind)
                png = textart.art_png(plan["cover_path"], thing, .5) if kind == "art" else textart.text_png(thing, .5)
                png = png.resize((round(at["w"] * 540), round(at["h"] * 960))).rotate(-thing["turn"], Image.BICUBIC, expand=True)
                sheet = Image.new("RGBA", page.size, (0, 0, 0, 0))
                sheet.paste(png, (round(at["x"] * 540 - png.width / 2), round(at["y"] * 960 - png.height / 2)))
                page.alpha_composite(sheet)
        real, page = seen(plan, n, tmp_path), np.asarray(page.convert("RGB")).astype(int)
        assert np.abs(real - page).mean() < 2.5, n
        assert np.abs(real - bare).mean() > 3 * np.abs(real - page).mean(), n               # and there is a lot on it


def test_things_come_and_go_when_they_should(media, club, tmp_path):
    def there(plan, spot):
        frames = frames_of(render.render(small(plan), tmp_path / "v.mp4")["path"])
        bare = frames_of(render.render(small({**plan, "hook": {**layers.TEXT, "text": ""}}), tmp_path / "v.mp4")["path"])
        return np.abs(frames - bare)[:, spot].mean((1, 2, 3))
    text, song = {**layers.TEXT, "text": "XXXX", "style": "white_box"}, str(media["song.wav"])
    how_much = there(plan_12(club, drop_frame=40, song_path=song, hook={**text, "from": 10, "to": "drop"}), slice(12, 21))
    assert how_much[:10].max() < 2 and how_much[40:].max() < 2                               # not a frame longer
    full = how_much[12:40].min()
    assert .15 * full < how_much[10] < .6 * full < how_much[11] < .95 * full                 # soft for two frames, then it is there
    how_much = there(plan_12(club, drop_frame=40, song_path=song, hook=text), slice(12, 21))
    assert how_much.min() > .8 * how_much.max()                                              # there from the first frame: at once, and to the end


def on_grey(plan, w=270, h=480):
    """Only what lies on top, for every frame, on plain grey: the brightness."""
    overlay, out = render._Overlay(plan, w, h), []
    for n in range(plan["frames"]):
        frame = np.full(w * h * 3 // 2, 128, np.uint8)
        overlay.draw(n, render._planes(frame, w, h))
        out.append(frame[:w * h].reshape(h, w).astype(int))
    return np.array(out)


def test_the_ending_stands_at_the_artwork(media):
    under = {**layers.TEXT, "text": "January 22nd", "style": "big_center", "pos": "below", "from": "art"}
    over = {**under, "text": "Nova", "pos": "above"}
    plan = plan_12("/c.mp4", media["cover"], hook=over, texts=[{**under, "id": "t1"}], cover={**layers.ART, "layout": "endcard", "from": 30})
    where = lambda **art: [solid(drawn(t.about, t.kind, cover=plan["cover_path"])) for t in render._on_top({**plan, "cover": {**plan["cover"], **art}})]
    art, nova, date = where()
    assert 655 < date[2] - date[0] < 695 and 90 < date[3] - date[1] < 125                     # one line, in big letters
    assert 0 < art[1] - nova[3] < 30 and 0 < date[1] - art[3] < 30 and nova[3] - nova[1] == pytest.approx(date[3] - date[1], abs=3)
    art, nova, date = where(x=.4, y=.45, size=.6)                                             # they go where it goes
    assert 0 < art[1] - nova[3] < 30 and 0 < date[1] - art[3] < 30 and (date[0] + date[2]) / 2 == pytest.approx(432, abs=4)
    assert [(t.first, t.last) for t in render._on_top(plan)] == [(30, 60)] * 3
    for size in (2.2, 3.4):                                                                   # it fills the picture: they lie on it
        nova, date = where(size=size)[1:]
        assert nova[1] > 10 and date[3] < 1910 and nova[3] - nova[1] > 90 and date[3] - date[1] > 90
    nova, date = where(layout="none")                                                         # nothing there: both sides of its place
    assert 0 < 980 - nova[3] < 30 and 0 < date[1] - 980 < 30
    for text in (over, under):
        at = textart.placed(text, plan)
        assert np.abs(np.subtract(textart.text_png(text).size, (at["w"] * 1080, at["h"] * 1920))).max() <= .5 and not textart.meets(text, plan)
    long = {**under, "text": "out everywhere on the twenty second of january, and the vinyl comes a week after that"}
    block = textart._shape(long, "text")[0]
    assert len(block.lines) > 2 and 150 < block.tall <= 300 and block.size > 54
    assert textart.stood({**under, "x": .2}, plan)["x"] == .2 and textart.stood(layers.TEXT, plan) == layers.TEXT


def test_how_a_text_comes_in(media):
    beat = 10.0
    how = lambda anim, frames=range(3), first=20, last=60: [tuple(round(x, 3) for x in render.moves(anim, n, last - first - n, first + n, beat)) for n in frames]
    assert how("none") == [(1, .35, 0), (1, .7, 0), (1, 1, 0)] and how("none", first=0) == [(1, 1, 0)] * 3
    assert how("pop", range(6), 0) == [(.5, .4, 0), (.85, .8, 0), (1.12, 1, 0), (1.06, 1, 0), (.98, 1, 0), (1, 1, 0)]
    assert how("slam", (0, 4, 5)) == [(2.2, .25, 0), (.97, 1, 0), (1, 1, 0)]
    assert how("fade", (0, 5, 11, 31, 32, 39)) == [(1, .083, 0), (1, .5, 0), (1, 1, 0), (1, 1, 0), (1, .889, 0), (1, .111, 0)]
    assert how("slide", (0, 4, 8, 9)) == [(1, .2, .042), (1, 1, .005), (1, 1, 0), (1, 1, 0)]
    assert how("beat", (0, 5, 6, 10, 20), 0) == [(1.09, 1, 0), (1.005, 1, 0), (1, 1, 0), (1.09, 1, 0), (1.09, 1, 0)]
    assert [render.written("type", n, 200, 12, beat) for n in (0, 1, 2, 22, 23, 90)] == [1, 1, 2, 12, 12, 12]      # two frames for each letter
    assert [render.written("type", n, 10, 12, beat) for n in (0, 5, 9)] == [2, 12, 12]                                # and faster when it goes soon
    assert [render.written("words", n, 200, 3, beat) for n in (0, 9, 10, 19, 20, 90)] == [1, 1, 2, 2, 3, 3]
    # And on the pictures: what is not written yet is not there, and in the end every way leads to the same text.
    text = {**layers.TEXT, "text": "XX XX\nXX", "style": "white_box", "from": 10, "to": 50}
    plan = lambda anim, **more: {**plan_12("/c.mp4", hook={**text, "anim": anim, **more}), "bpm": 180.0}
    for more in ({}, {"turn": 25.0, "size": 1.7, "y": .5}):
        whole = np.abs(on_grey(plan("none", **more)) - 128)
        for anim in layers.ANIMS[1:]:
            seen = np.abs(on_grey(plan(anim, **more)) - 128)
            assert not seen[:10].any() and not seen[50:].any() and np.array_equal(seen[36], whole[36]), anim
            if anim in ("type", "words"):
                much = (seen[10:36] > 0).sum((1, 2)) / (whole[36] > 0).sum()
                assert 0 < much[0] < .4 and (np.diff(much) >= 0).all() and len(set(much)) == {"type": 6, "words": 3}[anim]
                assert (np.abs(seen[12] - whole[36]) > 2)[seen[12] > 2].mean() < .15          # cut off with a soft edge, not drawn anew


@pytest.mark.parametrize("style", textart.STYLES)
def test_the_steps_of_a_text_are_all_of_its_picture(style):
    for text, letters, words in (("wait for\n\nthe drop", 14, 4), ("Nova", 4, 1), (LONG, None, None)):
        steps = textart.steps({**layers.TEXT, "text": text, "style": style})
        assert letters is None or (len(steps["letters"]), len(steps["words"])) == (letters, words)
        for parts in steps.values():
            assert sum((bottom - top) * (right - left) for top, bottom, left, right in parts) == pytest.approx(1, abs=1e-6)
            assert parts == sorted(parts) and parts[0][0] == parts[0][2] == 0 and parts[-1][1] == parts[-1][3] == 1
            for one, two in zip(parts, parts[1:]):                                            # each begins where the last one ended
                assert two[:3] == [one[0], one[1], one[3]] or [one[3], two[0], two[2]] == [1, one[1], 0]
    assert textart.steps({**layers.TEXT, "text": " "}) == {"letters": [], "words": []}


@pytest.mark.skipif(not any(Path(f).exists() for f in textart.OTHER_FONTS), reason="no font with these letters here")
def test_hebrew_is_written_from_the_right():
    steps = textart.steps({**layers.TEXT, "text": "\u05d7\u05db\u05d5 \u05dc\u05d3\u05e8\u05d5\u05e4\n\u05e9\u05d9\u05e8"})
    assert len(steps["letters"]) == 11 and len(steps["words"]) == 3
    first, second, third = steps["words"]
    assert first[3] == 1 and first[2] == second[3] and second[2] == 0 and third[2:] == [0, 1] and third[0] == first[1]


def test_a_text_that_slides_in_over_the_edge_of_the_picture():
    """What sticks out at the top is there as long as it is lower."""
    plan = plan_12("/c.mp4", hook={**layers.TEXT, "text": "XXXX", "style": "white_box", "y": .01, "size": 2, "anim": "slide", "from": 10})
    seen = on_grey(plan)
    lower = round(render.moves("slide", 2, 48, 12, 10)[2] * 480)
    assert lower > 5 and (np.abs(seen[12, lower:lower + 20] - 128) > 0).mean() > .5 and (np.abs(seen[12, :lower] - 128) > 0).mean() > .5


def test_the_soft_pictures_are_optional(media, club, tmp_path):
    def sharp(**art):
        plan = plan_12(club, media["cover"], cover={**layers.ART, "from": 30, **art})
        return [np.abs(np.diff(seen(plan, n, tmp_path)[:120], axis=1)).max() > 60 for n in (20, 40)]
    assert sharp(layout="endcard") == sharp(layout="poster", soft=True) == [True, False]
    assert sharp(layout="endcard", soft=False) == sharp(layout="poster") == sharp(layout="none", soft=True) == [True, True]


def test_the_music_comes_up_and_goes_away(media, club, tmp_path):
    plan = plan_12(club, song_path=str(media["song.wav"]), start=1.0)
    def loud(up, down):
        """How loud it is, a tenth of a second at a time. AAC never gives the same samples twice."""
        out = ff.decode_audio(render._audio({**plan, "fade": {"in": up, "out": down}}, 6.0, tmp_path), 48000)
        return np.sqrt((out[:59 * 4800].reshape(59, -1) ** 2).mean(1))
    plain, t = loud(0, .1), np.arange(59) / 10 + .05                                          # .1: the short one at the end is longer than that
    assert np.array_equal(plain, loud(0, 0))
    for up, down in ((2.0, 3.0), (5.0, 5.0)):                                                 # and more than there is: one on top of the other
        line = np.minimum(t / up, 1) * np.minimum((6 - t) / down, 1)                          # straight, and nothing gets louder for it
        assert np.abs(loud(up, down) - plain * line).max() < .03 * plain.max()
    # Only in the finished video: the page does it itself while somebody tries it.
    faded = {**plan, "fade": {"in": 2.0, "out": 0.0}}
    film, was, now = (ff.decode_audio(make(p, tmp_path / "v.mp4")["path"], 48000) for make, p in (
        (render.film, faded), (lambda p, out: render.render(small(p), out), plan), (lambda p, out: render.render(small(p), out), faded)))
    early = slice(4800, 24000)
    assert np.abs(film - was)[early].max() < .01 and np.abs(now[early]).mean() < .4 * np.abs(was[early]).mean()
    assert render.film_key(faded) == render.film_key(plan)


def test_a_turned_thing_has_smooth_edges(media):
    box = drawn({**layers.ART, "layout": "center", "turn": 10.0, "size": .8}, "art", cover=media["cover"])
    alpha = np.asarray(box.getchannel("A")).astype(int)
    row = alpha[500:1400, :540]
    left = (row > 250).argmax(1)[400:700]
    ahead = np.array([alpha[900 + i, x - 1] for i, x in enumerate(left)])
    assert len(set(ahead)) > 25                                                              # every row meets the edge at another place
    assert np.abs(np.diff(left)).max() <= 1


def test_things_outside_the_frame_are_no_trouble(media):
    for x, y, turn in ((0, 0, 0), (1, 1, 30), (0, 1, 180), (1, .5, -90)):
        for size in (.2, 1, 5):
            for kind, thing in (("text", {**layers.TEXT, "text": "night bus"}), ("art", {**layers.ART, "layout": "poster"})):
                img, at = textart.on_frame({**thing, "x": x, "y": y, "turn": turn, "size": size}, kind, 270, 480, cover=media["cover"])
                assert img.getbbox() and at[0] % 2 == at[1] % 2 == 0
                assert at[0] >= 0 and at[1] >= 0 and at[0] + img.width <= 270 and at[1] + img.height <= 480


def test_where_the_artwork_is_when_its_file_is_gone(media, tmp_path):
    thing = {**layers.ART, "layout": "center"}
    gone = textart.placed(thing, {"cover_path": str(tmp_path / "gone.jpg")}, "art")           # the editor still opens
    assert gone == textart.placed(thing, {"cover_path": str(media["cover"])}, "art")
    assert textart.placed({**layers.ART}, {"cover_path": None}, "art") == {"x": .5, "y": .5, "w": 0, "h": 0}
    nothing = textart.placed({**layers.TEXT, "text": ""}, {}, "text")
    assert nothing["w"] == 0 and nothing["x"] == .5 and .1 < nothing["y"] < .2


# ---- the artwork between the clips

def test_the_artwork_as_a_picture(media, club, tmp_path):
    art = Image.new("RGB", (400, 400), (200, 40, 40))
    ImageDraw.Draw(art).rectangle((0, 0, 399, 399), outline=(40, 220, 40), width=24)          # all four edges have to be seen
    art.save(tmp_path / "art.png")
    plan = plan_12(club, tmp_path / "art.png", ((12, "cut", 0), (60, "whip", 6), (12, "fade", 8), (12, "cut", 0)), song_path=str(media["song.wav"]))
    for i in (1, 2):
        plan["segments"][i] |= {"clip_id": "artwork", "path": str(tmp_path / "art.png"), "src_start": 0, "clip_seconds": None}
    f = shown(plan, 270, 480)
    assert len(f) == 96
    def green(n):  # from where to where the edge is seen, on the line through the middle
        y, u, v = (np.asarray(Image.fromarray(p).resize((270, 480))).astype(float)[240] for p in render._planes(f[n], 270, 480))
        hits = np.flatnonzero((v < 110) & (u < 115) & (y > 90))
        return hits[0], hits[-1]
    first, last = green(16), green(66)
    assert first[0] > 8 and first[1] < 262 and last[0] > 2 and last[1] < 268                  # whole, from begin to end
    assert last[0] < first[0] - 5 and last[1] > first[1] + 5                                  # and it came closer
    y, _, v = render._planes(f[40], 270, 480)
    assert 20 < y[30].mean() < .75 * y[240, 80:190].mean() and v[15].mean() > 150             # behind it a dark copy, just as red
    assert np.abs(f[12].astype(int) - f[40]).mean() > 3                                       # the whip shows the clip as well
    assert (shown(plan, 270, 480, film=True) == f).mean() > .3
    with pytest.raises(FFError, match="gone.png"):
        render.film({**plan, "segments": [{**plan["segments"][1], "path": str(tmp_path / "gone.png"), "frames": 96}]}, tmp_path / "x.mp4")


# ---- the film

def test_the_film_has_nothing_on_top(media, club, tmp_path):
    plan = plan_12(club, media["cover"], song_path=str(media["song.wav"]), start=1.0, grade="red", hook={**layers.TEXT, "text": "night bus"},
                   cover={**layers.ART, "layout": "endcard", "from": 30})
    bare = {**plan, "hook": {**layers.TEXT, "text": ""}, "cover": {**layers.ART}}
    made = render.film(plan, tmp_path / "film.mp4")
    assert made["path"] == str(tmp_path / "film.mp4") and made["duration"] == 2 and set(made) == {"path", "duration", "size"}
    film, video = frames_of(made["path"]), frames_of(render.render(small(bare), tmp_path / "bare.mp4")["path"])
    assert len(film) == 60 and np.abs(film - video).mean() < 2
    assert abs(sync_error_ms(made["path"], media["song.wav"], 1.0)) < 1
    about = ff.probe(made["path"])
    assert (about.width, about.height, about.fps) == (540, 960, 30)
    for n in (3, 40):
        assert np.abs(seen(plan, n, tmp_path, top=False) - seen(bare, n, tmp_path)).max() == 0


def test_the_key_of_a_film(media, club, tmp_path):
    plan = plan_12(club, media["cover"], grade="warm")
    plan["segments"][1] |= {"clip_id": "artwork", "path": str(media["cover"])}
    change = lambda **new: {**json.loads(json.dumps(plan)), **new}
    key = render.film_key(plan)
    assert isinstance(key, str) and render.film_key(json.loads(json.dumps(plan))) == key
    for same in (change(hook={**layers.TEXT, "text": "night bus"}), change(texts=[{**layers.TEXT, "id": "t1", "text": "x"}]),
                 change(cover={**layers.ART, "layout": "endcard", "from": 30}), change(flow="x", pace="hard", sections=[], bars=9)):
        assert render.film_key(same) == key
    pictures = [change() for _ in range(5)]
    pictures[0]["segments"][0]["src_start"] = .5
    pictures[1]["segments"][0]["path"] = "other.mp4"
    pictures[2]["segments"][2]["into"] = {"type": "zoom", "frames": 0}
    pictures[3]["segments"][0]["frames"], pictures[3]["segments"][1]["frames"] = 21, 19
    pictures[4]["segments"][0]["zoom"] = 1.1
    others = [*pictures, change(grade="cold"), change(amount=.5), change(start=2.0), change(song_path="other.wav")]
    assert len({key, *map(render.film_key, others)}) == 1 + len(others)
    off = render.film_key(change(grade="none"))
    assert off == render.film_key(change(amount=0)) == render.film_key(change(grade="none", amount=.4))
    cover = tmp_path / "art.png"
    keys = []
    for colour in ("red", "blue"):                                             # other artwork under the same name
        Image.new("RGB", (50, 50), colour).save(cover)
        os.utime(cover, ns=(len(keys), len(keys)))
        plan["segments"][1]["path"] = str(cover)
        keys.append(render.film_key(plan))
    assert keys[0] != keys[1]


def test_ten_looks_read_the_clip_once(club, tmp_path, monkeypatch):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(club.read_bytes())
    plan, started, popen = plan_12(clip, grade="gritty", amount=.5), [], subprocess.Popen
    monkeypatch.setattr(render, "_probe", lambda *a: ff.Probe(3, 540, 960, 30, True, False, False))
    monkeypatch.setattr(subprocess, "Popen", lambda args, *a, **kw: started.append(1) or popen(args, *a, **kw))
    looks = {}
    for grade in render.GRADES:
        path = render.look(plan, 45, grade, tmp_path / f"{grade}.jpg")
        looks[grade] = np.asarray(Image.open(path)).astype(int)
        assert looks[grade].shape == (320, 180, 3)
    assert len(started) == 1
    plain = seen({**plan, "grade": "none"}, 45, tmp_path, 180, 320)
    assert np.abs(looks["none"] - plain).mean() < 2


# ---- the filters

def test_there_are_ten_filters_and_they_differ(club, tmp_path):
    assert list(render.GRADES) == list(render.GRADE_NAMES) == ["none", "punch", "warm", "cold", "mono", "gritty", "vhs", "night", "red", "faded"]
    looks = {g: seen(plan_12(club, grade=g), 30, tmp_path, 270, 480) for g in render.GRADES}
    for a in looks:
        for b in looks:
            assert a == b or np.abs(looks[a] - looks[b]).mean() > 5, (a, b)
        dark, light = np.percentile(looks[a].max(-1), (5, 99))
        assert dark < 80 and light > 150, a                                                   # deep enough, and never only mud
    tint = {g: looks[g].mean((0, 1)) for g in looks}
    assert np.ptp(looks["mono"], -1).max() < 12 and np.ptp(looks["gritty"], -1).max() < 12
    assert tint["red"][0] > 3 * tint["red"][1:].max() and tint["night"][2] > 1.5 * tint["night"][0]
    assert tint["warm"][0] - tint["warm"][2] > tint["none"][0] - tint["none"][2] + 8 > tint["cold"][0] - tint["cold"][2] + 12
    assert np.percentile(looks["faded"], 2) > np.percentile(looks["none"], 2) + 15


@pytest.mark.parametrize("grade", [g for g in render.GRADES if g != "none"])
def test_a_filter_is_the_same_in_every_size_and_as_strong_as_asked(club, tmp_path, grade):
    plan = plan_12(club, grade=grade)
    big, little = (seen(plan, 30, tmp_path, w, w * 16 // 9) for w in (1080, 540))
    coarse = lambda x: x.reshape(48, x.shape[0] // 48, 27, x.shape[1] // 27, 3).mean((1, 3))
    assert np.abs(coarse(big) - coarse(little)).mean() < 5                                    # without a filter it is 3: the video tool shrinks a bit darker
    none, half = seen({**plan, "grade": "none"}, 30, tmp_path), seen({**plan, "amount": .5}, 30, tmp_path)
    assert (seen({**plan, "amount": 0}, 30, tmp_path) == none).all()
    assert np.abs(coarse(half) - (coarse(none) + coarse(little)) / 2).max() < 8               # in the middle between the two


def test_grain_never_stands_still(club, tmp_path):
    still = plan_12(club, cuts=((30, "cut", 0),), grade="gritty")
    still["segments"][0]["still"] = True
    a, b, again = (seen(still, n, tmp_path) for n in (10, 11, 10))
    assert np.abs(a - b).mean() > 1 and (a == again).all()


def test_a_video_of_1_1_keeps_its_colours(club, tmp_path):
    old = {**new_plan([(club, .5)], [(20, "cut", 0)]), "grade": "cold"}
    made = seen(old, 5, tmp_path)
    assert np.abs(made - seen({**old, "amount": 1.0}, 5, tmp_path)).mean() > 4                # 1.2 does it its own way
    curves = render._curves("cold", False)
    planes = [Image.fromarray(p).point(t) for p, t in zip(render._planes(shown(old, 540, 960)[5], 540, 960), curves)]
    by_hand = render._as_image(np.concatenate([np.asarray(p).reshape(-1) for p in planes]), 540, 960, (540, 960))
    assert np.abs(np.asarray(by_hand).astype(int) - made).mean() < 2


def test_a_video_of_1_1_keeps_its_colours_when_something_else_is_changed(club, media, tmp_path):
    analysis = {"bpm": 174.0, "beat": 60 / 174, "first_downbeat": 0.0, "duration": 60.0, "bars": 43, "drops": [], "energy": [1.0] * 43}
    old = {**new_plan([(club, .5), (club, .2), (club, .9)], [(21, "cut", 0)] * 3), "grade": "mono", "cover_path": str(media["cover"])}

    def change(plan, **what):
        return planner.replan(plan, {}, analysis, [], what, 1)
    typed = change(change(old, text="hook", set={"text": "hello"}), art={"layout": "corner"})
    assert render.film_key(typed) == render.film_key(old)                                     # nothing to wait for either
    assert (seen(typed, 5, tmp_path, top=False) == seen(old, 5, tmp_path, top=False)).all()
    mixed = change(typed, segment=1, clip_id="artwork")                                       # and what is new looks the same
    assert np.ptp(seen(mixed, 30, tmp_path, top=False), axis=2).max() <= 3 and render._grade(mixed)[2]
    for what in ({"grade": "mono"}, {"amount": .9}, {"grade": "cold"}):
        today = change(typed, **what)
        assert render._grade(today) == (what.get("grade", "mono"), what.get("amount", 1.0), False)
        assert render.film_key(today) != render.film_key(old)


# ---------------------------------------------------------------- reading files

def test_probe_reads_phone_and_hdr_files(media):
    p = ff.probe(media["phone"])
    assert (p.width, p.height, p.hdr, p.has_video, p.has_audio) == (180, 320, False, True, False)
    assert ff.probe(media["hlg"]).hdr and ff.probe(media["green"]).fps == 60
    assert ff.probe(media["song.mp3"]).duration == pytest.approx(8, abs=0.1)
    for name in ("broken", "gone"):
        with pytest.raises(FFError, match=f"{name}.mp4"):
            ff.probe(media["blue"].with_name(f"{name}.mp4"))


def test_the_length_is_that_of_the_picture(media, tmp_path):
    loud, whole, half = (tmp_path / f"{n}.mp4" for n in ("loud", "whole", "half"))
    ff.run([*QUIET, "-i", media["red"], "-f", "lavfi", "-i", "sine=d=3", "-c:v", "copy", loud])
    assert ff.probe(loud).duration == pytest.approx(3, abs=0.05)
    assert ff.probe(loud, measure=True).duration == pytest.approx(1, abs=0.001)
    ff.run([*QUIET, "-f", "lavfi", "-i", "testsrc2=s=180x320:r=30:d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", whole])
    half.write_bytes(whole.read_bytes()[:whole.stat().st_size // 2])
    assert ff.probe(half).duration == ff.probe(whole, measure=True).duration == pytest.approx(4, abs=0.001)
    assert 1 < ff.probe(half, measure=True).duration < 3
    streamed = tmp_path / "recording.webm"  # says nothing about its length
    ff.run([*QUIET, "-i", whole, "-c:v", "libvpx", "-deadline", "realtime", "-f", "webm", "-live", "1", streamed])
    assert "Duration: N/A" in subprocess.run([ff.exe(), "-i", streamed], capture_output=True, text=True).stderr
    assert ff.probe(streamed).duration == pytest.approx(4, abs=0.04)


def test_the_length_of_old_files_without_display_times(media, tmp_path):
    film, tape = tmp_path / "film.avi", tmp_path / "tape.mpg"
    ff.run([*QUIET, "-f", "lavfi", "-i", "testsrc2=s=180x320:r=30:d=2", "-f", "lavfi", "-i", "sine=d=5",
            "-c:v", "libx264", "-bf", "3", "-pix_fmt", "yuv420p", film])
    assert ff.probe(film).duration > 4.9 and ff.probe(film, measure=True).duration == pytest.approx(2, abs=0.04)
    ff.run([*QUIET, "-i", media["red"], "-c:v", "mpeg2video", "-bf", "0", "-f", "mpeg2video", tape])  # says nothing about its length
    assert ff.probe(tape, measure=True).duration == pytest.approx(1, abs=0.04)


def test_a_file_too_big_to_measure_keeps_the_length_it_states(media, tmp_path, monkeypatch):
    silent = tmp_path / "recording.webm"
    ff.run([*QUIET, "-i", media["red"], "-c:v", "libvpx", "-deadline", "realtime", "-f", "webm", "-live", "1", silent])
    run = subprocess.run

    def slow_disk(cmd, **how):
        if "framecrc" in cmd:
            raise subprocess.TimeoutExpired(cmd, how["timeout"])
        return run(cmd, **how)
    monkeypatch.setattr(ff.subprocess, "run", slow_disk)
    assert ff.probe(media["red"], measure=True).duration == pytest.approx(1, abs=0.01)
    with pytest.raises(FFError, match="far too long"):
        ff.probe(silent, measure=True)


def test_probe_text():
    p = ff._parse("""Input #0, mov,mp4,m4a, from 'Stream #0:9: Video: h264, 5x5.mov':
  Duration: 01:02:03.50, start: 0.000000, bitrate: 9000 kb/s
  Stream #0:0[0x1](und): Video: hevc (Main 10) (hvc1 / 0x31637668), yuv420p10le(tv, bt2020nc/bt2020/smpte2084), 3840x2160, 9000 kb/s, 59.94 fps, 60 tbr, 600 tbn (default)
      Side data:
        displaymatrix: rotation of -90.00 degrees
  Stream #0:1[0x2](und): Audio: aac (LC) (mp4a / 0x6134706D), 48000 Hz, stereo, fltp, 160 kb/s (default)
  Stream #0:2[0x3](und): Data: none (mebx / 0x7862656D), 0 kb/s (default)
""")
    assert (p.width, p.height, p.hdr, p.fps, p.duration, p.has_audio, p.channels) == (2160, 3840, True, 59.94, 3723.5, True, 2)
    p = ff._parse("""Input #0, mp3, from 'x.mp3':
  Duration: 00:04:05.00, start: 0.025057, bitrate: 320 kb/s
  Stream #0:0: Audio: mp3 (mp3float), 44100 Hz, stereo, fltp, 320 kb/s
  Stream #0:1: Video: mjpeg (Baseline), yuvj444p(pc, bt470bg/unknown/unknown), 600x600 [SAR 1:1 DAR 1:1], 90k tbr, 90k tbn (attached pic)
""")
    assert p.has_audio and not p.has_video


@pytest.mark.parametrize("colour", [(221, 28, 30), (255, 165, 0), (30, 160, 60), (40, 90, 200)])
def test_pictures_out_of_a_video_have_its_colours(tmp_path, colour):
    clip = tmp_path / "clip.mp4"
    ff.run([*QUIET, "-f", "lavfi", "-i", "color=0x%02x%02x%02x:s=180x320:r=30:d=1" % colour, "-vf", "scale=out_color_matrix=bt709:out_range=tv",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "8", clip])
    ff.thumbnail(clip, tmp_path / "a.jpg", at=0.5)
    render.picture(new_plan([(clip, 0)], [(20, "cut", 0)]), 9, tmp_path / "b.jpg", 180, 320)
    for name in ("a.jpg", "b.jpg"):
        assert np.abs(np.subtract(Image.open(tmp_path / name).getpixel((90, 160)), colour)).max() <= 8, name  # 1 or 2 here, up to 7 on a Mac


def test_thumbnail_and_sound_errors(media, tmp_path):
    out = tmp_path / "new folder" / "50% off.jpg"
    ff.thumbnail(media["phone"], out, at=99, width=90)  # past the end: falls back to the first frame
    assert Image.open(out).size == (90, 160)
    ff.thumbnail(media["hlg"], out)
    assert Image.open(out).size == (360, 640)
    with pytest.raises(FFError, match="has no sound"):
        ff.decode_audio(media["red"])
    assert ff.decode_audio(media["mono.wav"], 22050).shape == (8 * 22050,)


# ---------------------------------------------------------------- text and cover

def drawn(thing, kind="text", w=1080, h=1920, **more):
    """A whole clear frame with the thing on it, the way the video gets it."""
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if part := textart.on_frame(thing, kind, w, h, **more):
        out.paste(*part)
    return out


def solid(img):
    """Where it is really there: leaves out the soft shadow."""
    return img.getchannel("A").point([255 * (v > 200) for v in range(256)]).getbbox()


LONG = "when the bassline comes in and everyone in the car stops talking and stares straight ahead for sixteen bars " * 4


@pytest.mark.parametrize("style", textart.STYLES)
def test_hooks_are_never_clipped(style):
    for text in ("wait for the drop...", LONG, "A" * 70):
        for box in (None, textart.CARDS["endcard"].hook_box):
            box = box or textart.SAFE
            x0, y0, x1, y1 = box
            seen = solid(drawn({"text": text, "style": style, "pos": "center" if box == textart.SAFE else "top"}, w=540, h=960, box=box))
            assert x0 / 2 <= seen[0] and y0 / 2 <= seen[1] and seen[2] <= x1 / 2 and seen[3] <= y1 / 2


@pytest.mark.parametrize("style", textart.STYLES)
def test_words_stand_in_the_middle(style):
    """Wide ones went up to 50 pixels to the left, to clear the buttons of the apps. That looked like a mistake."""
    for text in ("out now", "wait for the drop", "this one goes out to everyone", "WWWWWWWWWWWWWW", "one\nand a much longer line", LONG):
        for pos in ("top", "center", "bottom"):
            x0, _, x1, _ = solid(drawn({"text": text, "style": style, "pos": pos}))
            assert (x0 + x1) / 2 == pytest.approx(540, abs=8), (text, pos)  # a letter can have a bit more air on one side
            assert textart.placed({"text": text, "style": style, "pos": pos}, {})["x"] == 0.5 and x1 <= 940  # there the buttons begin


def test_a_video_from_before_with_words_beside_the_middle_is_known():
    was = lambda **hook: textart.stood_aside({"hook": {**layers.TEXT, **hook}, "texts": []})
    assert was(text="see you friday", style="neon") and was(text="wait for the drop...", style="big_center")
    assert not textart.stood_aside({"hook": {"text": "see you friday", "style": "neon", "pos": "top"}}), "1.1 has its own way"
    assert not was(text="see you friday") and not was(text="") and not was(text="see you friday", style="neon", x=0.4)


def test_a_hook_can_sit_at_the_bottom():
    def where(**hook):
        box = solid(drawn({"text": "night bus", "style": "white_box", **hook}, w=540, h=960))
        return box[1], box[3]
    top, middle, bottom = (where(pos=pos) for pos in ("top", "center", "bottom"))
    assert top[1] < middle[0] and middle[1] < bottom[0] and bottom[1] == pytest.approx(textart.SAFE[3] / 2, abs=2)
    for style in textart.STYLES:
        for text in ("", "  \n ", None):
            assert textart.on_frame({"text": text, "style": style, "pos": "bottom"}, "text", 54, 96) is None


def test_big_words_that_are_not_in_the_middle_leave_room_for_a_face():
    """In the middle they fill the picture. Low or high they take a quarter of it at most, and are still the biggest."""
    def height(pos, style="big_center", text="night bus out now"):
        box = solid(drawn({"text": text, "style": style, "pos": pos}, w=540, h=960))
        return (box[3] - box[1]) / 960
    assert height("center") > .35
    for pos in ("top", "bottom"):
        for text in ("wait for it", "night bus out now", "this one goes out to everybody on the last bus home"):
            assert height(pos, text=text) < .29
        assert height(pos) > height(pos, "outline")


def test_words_at_the_bottom_make_room_for_the_artwork(media):
    def lowest(layout, n):
        plan = make_plan(media, [("red", 40, 0)], hook={"text": "night bus", "style": "outline", "pos": "bottom"},
                         cover_path=str(media["cover"]), cover={"layout": layout, "from_frame": 0 if layout == "corner" else 20})
        there = [t for t in render._on_top(plan) if t.kind == "text" and t.first <= n < t.last]
        assert len(there) == 1
        return solid(drawn(there[0].about, box=there[0].box))[3]
    assert lowest("none", 0) > 1360 and lowest("corner", 0) <= 1110            # the small artwork starts at 1110
    for layout in ("center", "endcard", "poster"):                             # the big ones fill the middle: up it goes
        assert lowest(layout, 0) > 1360 and lowest(layout, 30) <= 700


def test_hook_text_is_cleaned():
    style = textart.STYLES["outline"]
    assert textart._clean("this \U0001f525\U0001f525 one ❤️ hits — “hard”", style)[0] == "this one hits — “hard”"
    assert textart.on_frame({"text": "\U0001f525", "style": "outline", "pos": "top"}, "text", 54, 96) is None


@pytest.mark.parametrize("text,left_to_right", [
    ("wait for the drop (174 BPM)", "wait for the drop (174 BPM)"),
    ("\u05d7\u05db\u05d5 \u05dc\u05d3\u05e8\u05d5\u05e4", "\u05e4\u05d5\u05e8\u05d3\u05dc \u05d5\u05db\u05d7"),
    ("play \u05e9\u05d9\u05e8 (\u05d7\u05db)?", "play (\u05db\u05d7) \u05e8\u05d9\u05e9?"),        # a Hebrew title in one of our own hooks
    ("\u05e9\u05d9\u05e8 (Dub Mix) 50%!", "!50% (Dub Mix) \u05e8\u05d9\u05e9"),              # numbers and names keep their order
    ("\u05d1-174 BPM", "BPM 174-\u05d1"),
    ("\u0628 10:30 \u0628", "\u0628 10:30 \u0628"),
])
def test_right_to_left_text_is_put_in_drawing_order(text, left_to_right):
    assert textart._drawn(text, textart._side(text)) == left_to_right


def test_arabic_letters_are_joined(monkeypatch):
    monkeypatch.setattr(textart, "_has", lambda font, char: True)
    # "marhaban la": start, middle, end, start, end, then lam and alef as one sign. The vowel mark goes.
    assert textart._join("\u0645\u064e\u0631\u062d\u0628\u0627 \u0644\u0627", "") == "\ufee3\ufeae\ufea3\ufe92\ufe8e \ufefb"
    assert textart._join("ab\u0301 12", "") == "ab\u0301 12"
    monkeypatch.setattr(textart, "_has", lambda font, char: char < "\ufb50")  # a font without the joined shapes: still readable
    assert textart._join("\u0645\u0631 \u0644\u0627", "") == "\u0645\u0631 \u0644\u0627"


def test_the_half_space_of_persian_keeps_letters_apart(monkeypatch):
    monkeypatch.setattr(textart, "_has", lambda font, char: char != "\u200c")  # it is never drawn itself
    outline = textart.STYLES["outline"]
    # "mi" and "khaham": the last letter of the first ends there, the first letter of the second starts anew.
    assert textart._clean("\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645", outline)[0] == "\ufee3\ufbfd\ufea7\ufeee\ufe8d\ufeeb\ufee2"
    assert textart._clean("dr\u200cop", outline)[0] == "drop"


@pytest.mark.skipif(not any(Path(f).exists() for f in textart.OTHER_FONTS), reason="no font with these letters here")
def test_a_hebrew_hook_is_not_drawn_backwards(monkeypatch):
    lines, text = [], ImageDraw.ImageDraw.text
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", lambda pen, at, line, **how: (lines.append(line), text(pen, at, line, **how)))
    hook = "\u05d0\u05d1\u05d2 " * 9 + "\u05d3\u05d4\u05d5"
    textart.on_frame({"text": hook, "style": "white_box"}, "text", 270, 480)
    assert len(lines) > 1 and set(lines[0].split()) == {"\u05d2\u05d1\u05d0"}  # the first words stay on the first line
    assert lines[-1].startswith("\u05d5\u05d4\u05d3 \u05d2\u05d1\u05d0")


def test_covers_of_every_kind(tmp_path):
    art = Image.linear_gradient("L").resize((300, 300)).convert("RGB")
    art.convert("CMYK").save(tmp_path / "print.jpg")
    art.resize((9, 9)).save(tmp_path / "tiny.png")
    art.resize((900, 100)).save(tmp_path / "banner.webp")
    Image.new("RGBA", (300, 300), (0, 0, 0, 0)).save(tmp_path / "clear.png")
    Image.fromarray(np.full((90, 90), 40000, np.uint16)).save(tmp_path / "deep.png")
    art.quantize(8).save(tmp_path / "old.gif")
    for file in tmp_path.iterdir():
        img = drawn({"layout": "center"}, "art", 270, 480, cover=file)
        assert img.mode == "RGBA" and img.getpixel((135, 245))[3] == 255
    for layout in textart.CARDS:
        assert drawn({"layout": layout}, "art", 270, 480, cover=tmp_path / "print.jpg").getbbox()
    assert textart.on_frame({"layout": "center"}, "art", 270, 480) is None
    assert textart.on_frame({"layout": "none"}, "art", 270, 480, cover=tmp_path / "tiny.png") is None
    (tmp_path / "notes.jpg").write_text("not a picture")
    logo = Image.new("RGBA", (900, 90), (0, 0, 0, 0))  # wide and see-through: shown whole, on a background it stands out from
    logo.paste((0, 0, 0, 255), (0, 0, 60, 90))
    logo.save(tmp_path / "logo.png")
    shown = textart.open_cover(tmp_path / "logo.png", 450)
    assert shown.size == (900, 450) and shown.getpixel((30, 225)) == (0, 0, 0) and min(shown.getpixel((450, 225))) > 200
    art.convert("RGBA").resize((900, 100)).save(tmp_path / "solid.png")
    assert textart.open_cover(tmp_path / "solid.png", 450).size == (200, 100)
    for name in ("notes.jpg", "gone.jpg"):
        with pytest.raises(FFError, match=name):
            textart.on_frame({"layout": "center"}, "art", 270, 480, cover=tmp_path / name)


def test_a_dark_16_bit_cover_stays_dark(tmp_path):
    for brightest, shown in ((10922, 42), (65535, 255)):
        Image.fromarray(np.linspace(0, brightest, 90 * 90).astype(np.uint16).reshape(90, 90)).save(tmp_path / "grey.png")
        assert Image.open(tmp_path / "grey.png").mode.startswith("I")
        low, high = textart.open_cover(tmp_path / "grey.png", 90).convert("L").getextrema()
        assert low < 2 and high == pytest.approx(shown, abs=2)


def test_folders_are_made(tmp_path):
    for folder in (paths.clips_dir(), paths.songs_dir(), paths.videos_dir(), paths.cache_dir(), paths.thumbs_dir(), paths.db_path().parent):
        assert folder.is_dir() and tmp_path in folder.parents


# ---------------------------------------------------------------- the cover of the post

def test_an_upright_picture_fills_the_cover(tmp_path):
    for size in ((900, 1200), (1080, 1350), (1080, 1920), (1170, 2532)):
        photo = Image.new("RGB", size, (20, 60, 200))
        ImageDraw.Draw(photo).rectangle((size[0] // 4, 0, size[0] * 3 // 4, size[1]), fill=(250, 200, 20))
        photo.save(tmp_path / "photo.png")
        out = Image.open(textart.post_cover(tmp_path / "photo.png", tmp_path / "new" / "cover.jpg"))
        assert out.size == (1080, 1920) and out.format == "JPEG" and out.mode == "RGB"
        for y in (3, 960, 1916):
            assert np.abs(np.subtract(out.getpixel((540, y)), (250, 200, 20))).max() < 8
            assert np.abs(np.subtract(out.getpixel((4, y)), (20, 60, 200))).max() < 8


@pytest.mark.parametrize("size", [(1400, 1400), (1600, 900), (3000, 400), (300, 300)])
def test_other_pictures_sit_whole_on_a_dark_copy(tmp_path, size):
    art = Image.new("RGB", size, (220, 40, 40))
    pen = ImageDraw.Draw(art)
    pen.rectangle((0, 0, size[0] // 10, size[1]), fill=(40, 220, 40))          # both ends have to be seen
    pen.rectangle((size[0] * 9 // 10, 0, size[0], size[1]), fill=(40, 40, 220))
    art.save(tmp_path / "art.png")
    out = Image.open(textart.post_cover(tmp_path / "art.png", tmp_path / "cover.jpg"))
    tall = round(1080 * size[1] / size[0])
    middle = [out.getpixel((x, 960)) for x in (30, 540, 1050)]
    assert np.abs(np.subtract(middle, [(40, 220, 40), (220, 40, 40), (40, 40, 220)])).max() < 12
    above = out.getpixel((540, 960 - tall // 2 - 120))
    assert 20 < above[0] < 150 and above[0] > 2 * above[1]                     # its own colour, but darker


def test_a_cover_stays_small_enough_for_youtube(tmp_path):
    noise = np.random.default_rng(3).integers(0, 2, (1920, 1080, 3), np.uint8) * 255   # 3 MB at the usual quality
    Image.fromarray(noise).save(tmp_path / "noise.png")
    out = Path(textart.post_cover(tmp_path / "noise.png", tmp_path / "cover.jpg"))
    assert 500_000 < out.stat().st_size < 2_000_000
    (tmp_path / "notes.jpg").write_text("not a picture")
    for name in ("notes.jpg", "gone.jpg"):
        with pytest.raises(FFError, match=f"The picture “{name}”"):
            textart.post_cover(tmp_path / name, tmp_path / "cover.jpg")
    assert Path(out).stat().st_size > 500_000 and not list(tmp_path.glob(".*part*"))  # what was there is still there
