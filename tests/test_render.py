"""Real renders with tiny clips: every frame, the sound position and the file format are checked in the output."""

import re
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from postman import ff, paths, render, textart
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
    result = render.render(make_plan(media, names), tmp_path / "out.mp4", seen.append, preview=True)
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
    f = frames_of(render.render(plan, tmp_path / "drop.mp4", preview=True)["path"])
    corner = f[:, 2:8, 2:8].mean((1, 2, 3))
    assert corner[9] < 110 and corner[10] > 225 and corner[10] > corner[11] > corner[12] > corner[14] + 10
    assert abs(corner[14] - corner[9]) < 6
    assert corner[18] < 0.75 * corner[17]  # the footage goes dark behind the cover, on that very frame
    middle = f[:, 45:50, 24:30].mean((1, 2))
    assert np.abs(middle[26] - (200, 0, 200)).max() < 16
    assert f[10, 38:43, 22:32].min() < 40  # the hook stays readable during the flash


def test_a_video_that_starts_on_the_drop_does_not_open_white(media, tmp_path):
    plan = make_plan(media, [("blue", 10, 0)], drop_frame=0, flash=True)  # plans saved by older versions say so
    f = frames_of(render.render(plan, tmp_path / "open.mp4", preview=True)["path"])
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
    f = frames_of(render.render(make_plan(media, [("phone", 6, 0), ("hlg", 6, 0)]), tmp_path / "p.mp4", preview=True)["path"])
    flat = Image.fromarray(np.zeros((180, 320), np.uint8))
    ImageDraw.Draw(flat).rectangle((0, 0, 79, 179), fill=255)
    turned = np.asarray(flat.rotate(90, expand=True).resize((54, 96))).astype(int)  # what the phone's own player shows
    assert np.abs(f[2, :69, :, 0] - turned[:69]).max() < 25 and np.abs(f[2, 75:, :, 0] - turned[75:]).max() < 25
    paper = f[9].mean((0, 1))
    assert paper.min() > 215 and paper.max() < 248 and np.ptp(paper) < 5  # white, not grey, not burnt out, no tint


def test_broken_clip_is_named_and_nothing_is_left_behind(media, tmp_path):
    out = tmp_path / "v" / "bad.mp4"
    with pytest.raises(FFError, match="broken.mp4") as e:
        render.render(make_plan(media, [("red", 5, 0), ("broken", 5, 0)]), out, preview=True)
    assert e.value.detail
    with pytest.raises(FFError, match="gone.mp4"):
        render.render(make_plan({**media, "gone": tmp_path / "gone.mp4"}, [("gone", 5, 0)]), out, preview=True)
    with pytest.raises(FFError, match="after the end of “song.wav”"):
        render.render(make_plan(media, [("red", 5, 0)], start=99), out, preview=True)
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
        result = render.render(make_plan(media, [("red", 20, 0)]), tmp_path / "one.mp4", still_writing, preview=True)
        assert np.abs(frames_of(result["path"]).mean((1, 2)) - RED).max() < 14
    assert len(names) == 2 and all(re.fullmatch(r"\.one\.[0-9a-f]{8}\.part\.mp4", name) for name in names)
    assert {*tmp_path.glob(".*")} == {*keep}
    for ghost in ghosts:
        ghost.close()


def test_render_can_be_stopped(media, tmp_path):
    class Stop(Exception):
        pass

    def stop(done):
        if done > 0.1:
            raise Stop

    began = time.time()
    with pytest.raises(Stop):
        render.render(make_plan(media, [("red", 30, 0)] * 6), tmp_path / "s" / "stop.mp4", stop, preview=True)
    assert time.time() - began < 15 and list((tmp_path / "s").iterdir()) == []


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

LONG = "when the bassline comes in and everyone in the car stops talking and stares straight ahead for sixteen bars " * 4


@pytest.mark.parametrize("style", textart.STYLES)
def test_hooks_are_never_clipped(style):
    for text in ("wait for the drop...", LONG, "A" * 70):
        for box in (None, textart.CARDS["endcard"].hook_box):
            img = textart.hook_png({"text": text, "style": style, "pos": "top" if box else "center"}, 540, 960, box)
            solid = img.getchannel("A").point([255 * (v > 200) for v in range(256)]).getbbox()  # leaves out the soft shadow
            x0, y0, x1, y1 = box or textart.SAFE
            assert x0 / 2 <= solid[0] and y0 / 2 <= solid[1] and solid[2] <= x1 / 2 and solid[3] <= y1 / 2


def test_hook_text_is_cleaned():
    style = textart.STYLES["outline"]
    assert textart._clean("this \U0001f525\U0001f525 one ❤️ hits — “hard”", style)[0] == "this one hits — “hard”"
    assert textart.hook_png({"text": "\U0001f525", "style": "outline", "pos": "top"}, 54, 96).getbbox() is None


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
    drawn, text = [], ImageDraw.ImageDraw.text
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", lambda pen, at, line, **how: (drawn.append(line), text(pen, at, line, **how)))
    hook = "\u05d0\u05d1\u05d2 " * 9 + "\u05d3\u05d4\u05d5"
    textart.hook_png({"text": hook, "style": "white_box"}, 270, 480)
    assert len(drawn) > 1 and set(drawn[0].split()) == {"\u05d2\u05d1\u05d0"}  # the first words stay on the first line
    assert drawn[-1].startswith("\u05d5\u05d4\u05d3 \u05d2\u05d1\u05d0")


def test_covers_of_every_kind(tmp_path):
    art = Image.linear_gradient("L").resize((300, 300)).convert("RGB")
    art.convert("CMYK").save(tmp_path / "print.jpg")
    art.resize((9, 9)).save(tmp_path / "tiny.png")
    art.resize((900, 100)).save(tmp_path / "banner.webp")
    Image.new("RGBA", (300, 300), (0, 0, 0, 0)).save(tmp_path / "clear.png")
    Image.fromarray(np.full((90, 90), 40000, np.uint16)).save(tmp_path / "deep.png")
    art.quantize(8).save(tmp_path / "old.gif")
    for file in tmp_path.iterdir():
        img = textart.cover_png(file, "center", 270, 480)
        assert img.size == (270, 480) and img.mode == "RGBA" and img.getpixel((135, 245))[3] == 255
    for layout in textart.CARDS:
        assert textart.cover_png(tmp_path / "print.jpg", layout, 270, 480).getbbox()
    assert textart.cover_png(None, "center", 270, 480) is None and textart.cover_png(tmp_path / "tiny.png", "none", 270, 480) is None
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
            textart.cover_png(tmp_path / name, "center", 270, 480)


def test_a_dark_16_bit_cover_stays_dark(tmp_path):
    for brightest, shown in ((10922, 42), (65535, 255)):
        Image.fromarray(np.linspace(0, brightest, 90 * 90).astype(np.uint16).reshape(90, 90)).save(tmp_path / "grey.png")
        assert Image.open(tmp_path / "grey.png").mode.startswith("I")
        low, high = textart.open_cover(tmp_path / "grey.png", 90).convert("L").getextrema()
        assert low < 2 and high == pytest.approx(shown, abs=2)


def test_folders_are_made(tmp_path):
    for folder in (paths.clips_dir(), paths.songs_dir(), paths.videos_dir(), paths.cache_dir(), paths.thumbs_dir(), paths.db_path().parent):
        assert folder.is_dir() and tmp_path in folder.parents
