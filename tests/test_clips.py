"""The Clips folder: scanning, adding, grabbing Pexels downloads, choosing."""

import errno
import io
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from postman import clips


class FakeFF:
    """Stands in for postman.ff. A "video" here is a text file: b"VID 1080x1920 12.5 hdr"."""

    class FFError(Exception):
        pass

    def __init__(self):
        self.looked = []

    def exe(self):
        return "ffmpeg"

    def probe(self, path, measure=False):
        self.looked.append(Path(path).name)
        words = Path(path).read_bytes().split()
        if not words or words[0] not in (b"VID", b"SND"):
            raise self.FFError(f"“{Path(path).name}” can't be read. It may be damaged.")
        w, h = map(int, words[1].split(b"x"))
        return SimpleNamespace(duration=float(words[2]), width=w, height=h, fps=30.0, hdr=b"hdr" in words,
                               has_video=words[0] == b"VID", has_audio=words[0] == b"SND")

    def thumbnail(self, path, out_jpg, at=None, width=360):
        if b"badpicture" in Path(path).read_bytes():
            raise self.FFError("cannot decode")
        Path(out_jpg).write_bytes(b"jpg")


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A person's folders, empty, with a fake ff."""
    def folder(*parts):
        def make():
            path = tmp_path.joinpath(*parts)
            path.mkdir(parents=True, exist_ok=True)
            return path
        return make

    paths = SimpleNamespace(clips_dir=folder("home", "Clips"), cache_dir=folder("data", "cache"),
                            thumbs_dir=folder("data", "thumbs"))
    ff = FakeFF()
    monkeypatch.setattr(clips, "_paths", lambda: paths)
    monkeypatch.setattr(clips, "_ff", lambda: ff)
    monkeypatch.setattr(clips, "downloads_dir", folder("Downloads"))
    monkeypatch.setattr(clips, "_loaded_from", None)
    return SimpleNamespace(clips=paths.clips_dir(), downloads=folder("Downloads")(), thumbs=paths.thumbs_dir(),
                           cache=paths.cache_dir(), ff=ff)


def video(path: Path, text="VID 1080x1920 12.5", old=True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(f"{text} {path.name}".encode())
    if old:
        os.utime(path, (1_700_000_000, 1_700_000_000))
    return path


def restart(monkeypatch):
    monkeypatch.setattr(clips, "_loaded_from", None)


# --- scan ---


def test_scan_describes_clips_and_lists_problems(box):
    video(box.clips / "phone.MOV", "VID 1080x1920 12.5 hdr")
    video(box.clips / "2024 rave" / "crowd.mp4", "VID 3840x2160 8")
    video(box.clips / "4040404-hd_1080_1920_25fps.mp4")
    video(box.clips / "Pixabay" / "pixabay-125.mp4")
    video(box.clips / "sound.mp4", "SND 0x0 9")
    video(box.clips / "tiny.mp4", "VID 1080x1920 0.1")
    video(box.clips / "odd.mp4", "VID 1080x1920 9 badpicture")
    (box.clips / "broken.mp4").write_bytes(b"garbage")
    (box.clips / "empty.mp4").write_bytes(b"")
    for ignored in ("notes.txt", "._phone.MOV", ".adding-1.part", "half.mp4.crdownload"):
        video(box.clips / ignored)

    found = {c["name"]: c for c in clips.scan()}
    assert set(found) == {"phone.MOV", "crowd.mp4", "4040404-hd_1080_1920_25fps.mp4", "pixabay-125.mp4"}
    phone = found["phone.MOV"]
    assert (phone["duration"], phone["width"], phone["height"], phone["hdr"]) == (12.5, 1080, 1920, True)
    assert phone["path"] == str(box.clips / "phone.MOV") and Path(phone["thumb"]).exists()
    assert set(phone) == {"id", "path", "name", "duration", "width", "height", "hdr", "source", "thumb"}
    assert {n: c["source"] for n, c in found.items()} == {
        "phone.MOV": "mine", "crowd.mp4": "mine", "pixabay-125.mp4": "pixabay",
        "4040404-hd_1080_1920_25fps.mp4": "pexels"}
    why = {p["name"]: p["why"] for p in clips.problems()}
    assert set(why) == {"sound.mp4", "tiny.mp4", "odd.mp4", "broken.mp4", "empty.mp4"}
    assert "no picture" in why["sound.mp4"] and "too short" in why["tiny.mp4"] and "empty" in why["empty.mp4"]


def test_scan_remembers_and_notices_changes(box, monkeypatch):
    a, b = video(box.clips / "a.mp4"), video(box.clips / "b.mp4")
    first = clips.scan()
    assert sorted(box.ff.looked) == ["a.mp4", "b.mp4"]
    assert clips.scan() == first and len(box.ff.looked) == 2
    restart(monkeypatch)
    assert clips.scan() == first and len(box.ff.looked) == 2  # also after the program restarts

    ids = {c["name"]: c["id"] for c in first}
    b.unlink()
    video(a, "VID 720x1280 5")
    now = clips.scan()
    assert [c["width"] for c in now] == [720] and now[0]["id"] != ids["a.mp4"]
    assert [p.name for p in box.thumbs.iterdir()] == [f"clip-{now[0]['id']}.jpg"]  # old ones tidied up


def test_a_file_still_being_copied_is_looked_at_again(box, monkeypatch):
    path = box.clips / "big.mp4"
    path.write_bytes(b"half")  # just written, so maybe not finished
    old = video(box.clips / "bad.mp4", "junk")
    assert clips.scan() == [] and len(clips.problems()) == 2
    clips.scan()
    assert sorted(box.ff.looked) == ["bad.mp4", "big.mp4", "big.mp4"]
    path.write_bytes(b"VID 1080x1920 7")
    assert [c["name"] for c in clips.scan()] == ["big.mp4"]
    assert [p["name"] for p in clips.problems()] == [old.name]


def test_notes_from_before_lengths_were_measured_are_made_again(box, monkeypatch):
    """They hold the length of the longest track, often the sound. What was grabbed before must stay known."""
    video(box.downloads / "12345678-hd_1080_1920_30fps.mp4")
    clip = clips.grab_downloads()[0]
    notes = json.loads((box.cache / "clips.json").read_text())
    old = {"clips": {clip["id"]: {**notes["clips"][clip["id"]], "duration": 20.0}}, "grabbed": notes["grabbed"]}
    (box.cache / "clips.json").write_text(json.dumps(old))
    restart(monkeypatch)
    assert [(c["id"], c["duration"]) for c in clips.scan()] == [(clip["id"], 12.5)]
    Path(clip["path"]).unlink()
    video(box.clips / "mine.mp4")
    assert clips.grab_downloads() == []


def test_scan_says_so_when_the_video_tool_is_missing(box, monkeypatch):
    video(box.clips / "a.mp4")

    def gone():
        raise box.ff.FFError("The video tool is missing.")
    monkeypatch.setattr(box.ff, "exe", gone)
    with pytest.raises(box.ff.FFError):
        clips.scan()


def test_damaged_notes_are_no_problem(box):
    (box.cache / "clips.json").write_text("{oops")
    video(box.clips / "a.mp4")
    assert len(clips.scan()) == 1


# --- add_file ---


def test_add_file_copies_and_never_adds_twice(box, tmp_path):
    source = video(tmp_path / "card" / "IMG_1.MOV")
    one = clips.add_file(source)
    assert source.exists() and Path(one["path"]) == box.clips / "IMG_1.MOV"
    assert clips.add_file(source, "other name.mov")["id"] == one["id"]
    other = video(tmp_path / "other" / "IMG_1.MOV", "VID 1080x1920 3")
    assert clips.add_file(other)["name"] == "IMG_1 2.MOV"
    assert len(clips.scan()) == 2 and len(box.ff.looked) == 2


def test_a_clip_that_was_deleted_and_comes_back_is_the_same_one(box, tmp_path, monkeypatch):
    source, other = video(tmp_path / "card" / "IMG_1.MOV"), video(tmp_path / "other" / "IMG_1.MOV", "VID 1080x1920 3")
    one = clips.add_file(source)
    clips.going(one["path"])
    Path(one["path"]).unlink()
    assert clips.scan() == []
    monkeypatch.setattr(clips, "_loaded_from", None)                     # also after the app was closed
    assert clips.add_file(io.BytesIO(source.read_bytes()), "video (1).mov") == one
    clips.going(one["path"])
    Path(one["path"]).unlink()
    new = clips.add_file(other)                                          # another video has its name now
    assert new["id"] != one["id"] and new["name"] == "IMG_1.MOV"
    assert clips.add_file(source)["name"] == "IMG_1 2.MOV" and len(clips.scan()) == 2
    clips.going(tmp_path / "gone.mp4")


def test_add_file_from_an_upload_with_a_nasty_name(box):
    clip = clips.add_file(io.BytesIO(b"VID 1080x1920 4"), "../../.ssh/..a:b\n.mp4")
    assert Path(clip["path"]).parent == box.clips and clip["name"] == "a-b.mp4"
    upload = SimpleNamespace(file=io.BytesIO(b"VID 1080x1920 5"))
    assert clips.add_file(upload, "ü" * 300 + ".mp4")["duration"] == 5


def test_add_file_refuses_and_leaves_nothing_behind(box, tmp_path, monkeypatch):
    with pytest.raises(clips.ClipError, match="not a video"):
        clips.add_file(io.BytesIO(b"x"), "cover.jpg")
    with pytest.raises(clips.ClipError, match="“bad.mp4” was not added. This file can't be read"):
        clips.add_file(io.BytesIO(b"junk"), "bad.mp4")
    with pytest.raises(clips.ClipError, match="not there any more"):
        clips.add_file(tmp_path / "gone.mp4")

    def full(*_):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(clips.shutil, "copyfileobj", full)
    with pytest.raises(clips.ClipError, match="out of space"):
        clips.add_file(io.BytesIO(b"VID 1080x1920 5"), "ok.mp4")
    assert list(box.clips.iterdir()) == []


# --- Pexels ---


@pytest.mark.parametrize("name,is_pexels", [
    ("12345678-hd_1080_1920_30fps.mp4", True), ("7654321-uhd_2160_3840_24fps.mp4", True),
    ("7654321-uhd_2160_3840_24fps (1).mp4", True), ("5532771-sd_540_960_29.97fps.mp4", True),
    ("pexels-someone-12345 (2160p).mp4", True), ("production_id_4062991 (1080p).mp4", True),
    ("Pexels Videos 2795750.mp4", True), ("IMG_1234.MOV", False), ("my pexels edit.mp4", False),
    ("song-hd.mp4", False), ("2024-05-01 rave.mp4", False)])
def test_pexels_names(name, is_pexels):
    assert bool(clips._PEXELS.match(name)) == is_pexels


def test_grab_downloads(box):
    down = box.downloads
    video(down / "12345678-hd_1080_1920_30fps.mp4")
    video(down / "pexels-someone-12345 (2160p).mp4")
    video(down / "holiday.mp4")
    video(down / "111111-hd_1080_1920_30fps.mp4.crdownload")
    (down / "222222-hd_1080_1920_30fps.mp4.download").mkdir()        # Safari
    (down / "333333-hd_1080_1920_30fps.mp4").write_bytes(b"")        # Firefox's empty stand-in
    video(down / "444444-hd_1080_1920_30fps.mp4")
    video(down / "444444-hd_1080_1920_30fps.mp4.part")
    got = clips.grab_downloads()
    names = {"12345678-hd_1080_1920_30fps.mp4", "pexels-someone-12345 (2160p).mp4"}
    assert {c["name"] for c in got} == names and {c["source"] for c in got} == {"pexels"}
    assert all((down / n).exists() for n in names)  # copied, not moved
    assert clips.grab_downloads() == []
    assert len(clips.scan()) == 2


def test_grab_skips_renamed_deleted_and_second_copies(box, monkeypatch):
    first = video(box.downloads / "12345678-hd_1080_1920_30fps.mp4")
    video(box.clips / "mine.mp4", "VID 1080x1920 3")
    clip = clips.grab_downloads()[0]
    (box.downloads / "12345678-hd_1080_1920_30fps (1).mp4").write_bytes(first.read_bytes())
    Path(clip["path"]).rename(box.clips / "sunset.mp4")
    assert clips.grab_downloads() == []
    (box.clips / "sunset.mp4").unlink()  # they did not like it: it stays gone, also after a restart
    restart(monkeypatch)
    assert clips.grab_downloads() == []
    (box.clips / "mine.mp4").unlink()    # an emptied folder is a fresh start
    assert len(clips.grab_downloads()) == 1


def test_grab_reports_broken_downloads(box):
    video(box.downloads / "12345678-hd_1080_1920_30fps.mp4", "junk")
    with pytest.raises(clips.ClipError, match="could not open them"):
        clips.grab_downloads()
    video(box.downloads / "22345678-hd_1080_1920_30fps.mp4")
    assert len(clips.grab_downloads()) == 1
    assert [p["name"] for p in clips.problems()] == ["12345678-hd_1080_1920_30fps.mp4"]
    video(box.downloads / "12345678-hd_1080_1920_30fps.mp4", "VID 1080x1920 9")  # downloaded again
    assert len(clips.grab_downloads()) == 1 and clips.problems() == []


def test_grab_explains_when_the_mac_says_no(box, monkeypatch):
    def refuse(_):
        raise PermissionError(errno.EPERM, "Operation not permitted")
    monkeypatch.setattr(clips.os, "listdir", refuse)
    with pytest.raises(clips.ClipError, match="Files and Folders"):
        clips.grab_downloads()
    monkeypatch.undo()
    monkeypatch.setattr(clips, "downloads_dir", lambda: box.downloads / "nowhere")
    with pytest.raises(clips.ClipError, match="could not find"):
        clips.grab_downloads()


def test_pexels_search_url():
    assert clips.pexels_search_url(" neon  city ") == \
        "https://www.pexels.com/search/videos/neon%20city/?orientation=portrait"
    assert clips.pexels_search_url("a/b?c&d") == "https://www.pexels.com/search/videos/a%20b%20c%26d/?orientation=portrait"
    assert "//?" not in clips.pexels_search_url("")


# --- choose ---


def test_choose(box):
    for i in range(3):
        video(box.clips / f"mine{i}.mp4")
    video(box.clips / "12345678-hd_1080_1920_30fps.mp4")
    for i in range(2):
        video(box.clips / "Pixabay" / f"pixabay-{i}.mp4")
    names = lambda *a: [c["name"] for c in clips.choose(*a)]
    by_name = {c["name"]: c for c in clips.scan()}

    assert len(names("folder", [], {}, {})) == 4 and not any("pixabay" in n for n in names("folder"))
    picks = [by_name["pixabay-1.mp4"]["id"], "nope", by_name["mine2.mp4"]["id"], by_name["mine2.mp4"]["id"]]
    assert names("pick", picks, {}, {}) == ["pixabay-1.mp4", "mine2.mp4"]
    assert sorted(names("stock", [], {}, {})) == ["pixabay-0.mp4", "pixabay-1.mp4"]
    fetched = [by_name["pixabay-0.mp4"]]
    assert names("stock", [], {}, {"stock": fetched}) == ["pixabay-0.mp4"]
    mix = names("mix", [], {}, {"stock": fetched})
    assert mix[1] == "pixabay-0.mp4" and len(mix) == 5
    assert len(names("mix")) == 6 == len(set(names("mix")))
    assert len(names("mix", [], {}, {"stock": []})) == 4  # Pixabay was down: their own still work
    known = [by_name["mine0.mp4"], by_name["pixabay-0.mp4"]]  # what is known is enough for somebody who cannot wait
    assert names("folder", [], {}, {"clips": known}) == ["mine0.mp4"] and len(names("mix", [], {}, {"clips": known})) == 2


def test_choose_explains_when_there_is_nothing(box):
    for mode, words in (("folder", "empty"), ("stock", "no Pixabay clips"), ("mix", "no clips"), ("huh", "Choose")):
        with pytest.raises(clips.ClipError, match=words):
            clips.choose(mode, [], {}, {})
    with pytest.raises(clips.ClipError, match="at least one"):
        clips.choose("pick", [], {}, {})
    with pytest.raises(clips.ClipError, match="any more"):
        clips.choose("pick", ["gone"], {}, {})
    video(box.clips / "Pixabay" / "pixabay-1.mp4")
    assert len(clips.choose("folder")) == 1  # only stock on disk: better than nothing


# --- with the real parts ---


def test_with_real_ffmpeg(tmp_path, monkeypatch):
    ff = pytest.importorskip("postman.ff")
    pytest.importorskip("postman.paths")
    monkeypatch.setenv("MRPOSTMAN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MRPOSTMAN_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(clips, "_loaded_from", None)
    source = tmp_path / "in.mp4"
    subprocess.run([ff.exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc=s=180x320:r=30:d=1", "-pix_fmt",
                    "yuv420p", str(source)], check=True)
    clip = clips.add_file(source, "real.mp4")
    assert (clip["width"], clip["height"], clip["hdr"]) == (180, 320, False)
    assert clip["duration"] == pytest.approx(1, abs=0.1)
    assert Path(clip["thumb"]).read_bytes()[:2] == b"\xff\xd8"
    subprocess.run([ff.exe(), "-v", "error", "-i", str(source), "-f", "lavfi", "-i", "sine=d=4", "-c:v", "copy",
                    str(tmp_path / "loud.mp4")], check=True)
    loud = clips.add_file(tmp_path / "loud.mp4")
    assert ff.probe(loud["path"]).duration == pytest.approx(4, abs=0.1)   # what the file says: the sound
    assert loud["duration"] == pytest.approx(1, abs=0.04)                 # what can be shown: the picture
    (Path(clip["path"]).parent / "bad.mp4").write_bytes(source.read_bytes()[:200])
    assert {c["id"] for c in clips.scan()} == {clip["id"], loud["id"]}
    assert [p["name"] for p in clips.problems()] == ["bad.mp4"]
    assert clips.problems()[0]["why"].startswith("This file ")
