"""The whole program, the way the person uses it: a song goes in, posts come out at the right time.

Everything is real (its own process, its web address, the beat finder, the renderer, the files on disk) except Zernio,
YouTube, Facebook and Pixabay, which are strict copies on this computer. The program is also killed five times, as if
the power went: once while it makes a video, once with a change that is not saved yet, and once on each service right
after it made the post but before it said so.
"""

import hashlib
import io
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, parse_qsl, urlsplit
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import pytest
from PIL import Image
from scipy.signal import correlate
from test_beats import save, track
from test_pixabay import KEY as PIXABAY_KEY
from test_pixabay import hit

import test_publish as fakes
from postman import beats, ff, planner, textart

ROOT = Path(__file__).resolve().parents[1]
HERE = "America/New_York"  # the Mac's own clock; the services must be told UTC
BEAT = 60 / 174
# No two of one row are equally bright: some videos come out in black and white, and a cut has to be seen there too.
# None is nearly white, or the white flash on the drop would not be seen after it.
COLOURS = ("e02020", "20c030", "2030e0", "e0d020", "d020d0", "20d0d0", "f0a020", "101010")
STOCK = ("702090", "a0e060", "4070c0", "301020")  # four that also differ in black and white
SIZES = ("360x640", "640x360", "540x960", "400x400")  # upright, wide, sharp, square

# The real program, told where its four outside addresses are.
LAUNCH = """
import importlib, json, os, sys
for name, address in json.loads(os.environ["ADDRESSES"]).items():
    module, constant = name.split(":")
    setattr(importlib.import_module("postman." + module), constant, address)
from postman.__main__ import main
sys.exit(main(["--no-browser"]))
"""


def until(true, seconds, what):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = true()
        if found:
            return found
        time.sleep(0.05)
    raise AssertionError(f"{what} did not happen within {seconds} s")


class Program:
    """The running program, and a client that acts like its page."""

    def __init__(self, folder: Path, addresses: dict):
        self.home, self.data = folder / "home", folder / "data"
        self.env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")} | {
            "HOME": str(folder / "user"), "TZ": HERE, "PYTHONPATH": str(ROOT), "ADDRESSES": json.dumps(addresses),
            "MRPOSTMAN_HOME": str(self.home), "MRPOSTMAN_DATA": str(self.data)}
        (folder / "user").mkdir()
        self.data.mkdir()
        self.log = open(folder / "printed.txt", "ab")
        self.process = None

    def launch(self):
        (self.data / "running.json").unlink(missing_ok=True)  # a killed program leaves its note behind
        self.process = subprocess.Popen([sys.executable, "-c", LAUNCH], env=self.env, stdout=self.log, stderr=self.log)

    def open_page(self):
        note = self.data / "running.json"
        until(lambda: note.exists() and note.read_text(), 20, "starting")
        self.url = f"http://127.0.0.1:{json.loads(note.read_text())['port']}"
        page = httpx.get(self.url, trust_env=False).text
        token = re.search(r'<meta name="postman-token" content="([^"]+)"', page)[1]
        self.http = httpx.Client(base_url=self.url, headers={"X-Postman": token}, trust_env=False, timeout=30)

    def kill(self):
        self.process.send_signal(signal.SIGKILL)

    def launch_again(self):
        """After a kill() that has come or is about to."""
        self.process.wait(timeout=40)
        assert self.process.returncode == -signal.SIGKILL, "it should have been killed, not stopped"
        self.launch()

    def ask(self, method, path, body=None, **how):
        answer = self.http.request(method, path, json=body, **how)
        assert answer.status_code == 200, f"{method} {path}: {answer.status_code} {answer.text}"
        return answer.json()

    def state(self):
        return self.ask("GET", "/api/state")

    def videos(self, ids):
        found = {v["id"]: v for v in self.state()["videos"]}
        failed = [found[i]["error"] for i in ids if found[i]["status"] == "failed"]
        assert not failed, "\n".join(failed + (self.data / "postman.log").read_text().splitlines()[-40:])
        return [found[i] for i in ids]

    def finished(self, ids, seconds=90):
        until(lambda: all(v["status"] == "ready" for v in self.videos(ids)), seconds, "making the videos")
        return self.videos(ids)

    def settled(self, seconds=30):
        """All posts, once nothing is left to hand over."""
        until(lambda: not self.state()["jobs"]["sending"], seconds, "sending")
        return self.state()["posts"]


def pull_the_plug(program, fake):
    """The next post this service makes is made, and then the program dies before it hears about it."""
    handle, before = fake.handle, len(fake.live())

    def once(request):
        answer = handle(request)
        if len(fake.live()) > before:
            fake.handle = handle
            program.kill()
            raise fakes.Drop
        return answer

    fake.handle = once


class AnyVideo:
    """What the copies of YouTube and Facebook compare an upload with: the bytes of a video in the Videos folder."""

    def __init__(self, folder):
        self.folder, self.size = folder, 0

    def __eq__(self, sent):
        self.size = len(sent)
        return any(f.stat().st_size == len(sent) and f.read_bytes() == bytes(sent) for f in self.folder.glob("*.mp4"))

    def __ne__(self, sent):
        return not self == sent

    def __len__(self):
        return self.size


def colour_clip(path, rgb, size):
    ff.run(["-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=0x{rgb}:s={size}:r=30:d=4",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", path])
    return path


@pytest.fixture
def pixabay(tmp_path):
    """Four stock clips, for one search word."""
    site = SimpleNamespace(searches=[])
    files = {f"/video/{n}.mp4": colour_clip(tmp_path / f"stock{n}.mp4", rgb, "360x640").read_bytes()
             for n, rgb in enumerate(STOCK)}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            asked = dict(parse_qsl(url.query))
            if url.path in files:
                kind, body = "video/mp4", files[url.path]
            else:
                site.searches.append(asked)
                found = []
                if asked.get("key") == PIXABAY_KEY and "neon street" in asked["q"]:
                    for n in range(len(STOCK)):
                        one = hit(n, user=f"maker{n}", large=False)
                        one["videos"]["medium"]["url"] = f"{site.url}/video/{n}.mp4"
                        found.append(one)
                kind, body = "application/json", json.dumps({"total": len(found), "hits": found}).encode()
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    site.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield site
    server.shutdown()
    server.server_close()


@pytest.fixture
def world(tmp_path, monkeypatch, pixabay):
    zernio, youtube, facebook = made = fakes.FakeZernio(), fakes.FakeYouTube(), fakes.FakeFacebook()
    program = Program(tmp_path, {
        "publish.zernio:BASE": zernio.url + "/v2", "pixabay:API_URL": pixabay.url + "/api/videos/",
        "publish.facebook:GRAPH": facebook.url + "/v27.0", "publish.facebook:RUPLOAD": facebook.url + "/rupload",
        **{f"publish.youtube:{name}": youtube.url + path for name, path in
           (("TOKEN", "/token"), ("REVOKE", "/revoke"), ("API", "/api"), ("UPLOAD", "/upload"))}})
    monkeypatch.setattr(fakes, "VIDEO", AnyVideo(program.home / "Videos"))
    yield SimpleNamespace(program=program, zernio=zernio, youtube=youtube, facebook=facebook, pixabay=pixabay)
    if program.process and program.process.poll() is None:
        program.kill()
        program.process.wait()
    program.log.close()
    for fake in made:
        fake.close()


def connect_everything(w):
    """Through the same doors as the Connections screen."""
    ask = w.program.ask
    assert ask("PUT", "/api/keys/pixabay", {"value": PIXABAY_KEY})["ok"]
    assert ask("PUT", "/api/keys/zernio", {"value": fakes.ZERNIO_KEY})["ok"]
    ask("PUT", "/api/keys/youtube", {"client_id": fakes.CLIENT_ID, "client_secret": fakes.CLIENT_SECRET})
    google = {k: v[0] for k, v in parse_qs(urlsplit(ask("POST", "/api/connect/youtube")["url"]).query).items()}
    w.youtube.code = ("4/yes", google["code_challenge"], google["redirect_uri"])
    back = w.program.http.get(google["redirect_uri"], params={"state": google["state"], "code": "4/yes"})
    assert "YouTube is connected" in back.text and "Nova" in back.text
    pages = ask("PUT", "/api/keys/facebook", {"app_id": fakes.APP_ID, "app_secret": fakes.APP_SECRET,
                                              "user_token": fakes.USER_TOKEN})["pages"]
    assert pages == [{"id": "555000111", "name": "Nova Beats"}]
    ask("POST", "/api/connect/facebook", {"page_id": pages[0]["id"]})
    known = w.program.state()["connections"]
    assert {p: c["ok"] for p, c in known.items()} == dict.fromkeys(("instagram", "tiktok", "youtube", "facebook"), True)
    assert known["tiktok"]["privacy_options"] == ["PUBLIC_TO_EVERYONE", "SELF_ONLY"]


def check_on_the_beat(file, song, one, drop, view):
    """Plays the finished file: every change of picture has to sit on a beat of the song as it is heard there, or half way
    between two: that is where the second kick of drum and bass is."""
    heard = ff.decode_audio(file, 22050)
    song = ff.decode_audio(song, 22050)
    start = int(np.argmax(correlate(song, heard, "valid"))) / 22050
    # A strip below everything that is drawn on top, so only the clips themselves are seen. It is averaged here and
    # not by ffmpeg: on a Mac, ffmpeg's shrinking to a few pixels now and then gets one frame's colours wrong.
    raw = file.with_suffix(".strip")
    ff.run(["-y", "-loglevel", "error", "-i", file, "-an", "-vf", "crop=1000:240:40:1560", "-f", "rawvideo", "-pix_fmt", "yuv420p", raw])
    strip = np.memmap(raw, np.uint8, "r").reshape(-1, 1000 * 240 * 3 // 2)
    seen = np.array([[f[:240000].mean(), f[240000:300000].mean(), f[300000:].mean()] for f in strip])
    del strip
    raw.unlink()
    changes = np.flatnonzero(np.abs(np.diff(seen, axis=0)).max(1) > 4) + 1
    hit_at = round((drop - start) * 30)
    cuts = [c for c in changes if not 0 < c - hit_at <= 3]  # the white flash on the drop takes three frames to fade
    # Not every cut can be seen: in jump cuts a clip follows itself, and these clips have one colour from start to end. In
    # black and white two of them can look alike as well.
    meant = [b["at"] for a, b in zip(view["segments"], view["segments"][1:]) if a["clip_id"] != b["clip_id"]]
    if view["art"]["layout"] != "none" and view["art"]["soft"]:
        meant.append(view["art"]["at"])  # everything behind big artwork goes dark, on the beat too
    off = [abs((start + c / 30 - one + BEAT / 4) % (BEAT / 2) - BEAT / 4) for c in cuts]
    good = set(cuts) <= set(meant) and len(cuts) > len(meant) / 2 and max(off) < 1 / 60 + 0.003
    assert good, "\n".join(  # which frames, how far off, and what was seen around them
        [f"{file.name}: starts at {start:.3f}, drop at frame {hit_at}, changes {changes.tolist()}, meant {meant}"]
        + [f"frame {c} is {x * 1000:.0f} ms off: {seen[c - 2:c + 3].round().tolist()}" for c, x in zip(cuts, off) if x > 1 / 60])
    # The drop has its own cut. With one colour left, the two clips can look the same: then the plan has to say so.
    assert hit_at in (meant if view["grade"] in ("mono", "gritty", "red") else cuts), (
        f"no cut on frame {hit_at}, the drop: {seen[hit_at - 2:hit_at + 5].round().tolist()}, changes {changes.tolist()}, meant {meant}")
    # Nobody wants a post without a build-up: at least two bars of it, and then there is time for the drop.
    assert hit_at == view["drop_frame"] and 8 * BEAT * 30 - 1 <= hit_at <= len(seen) * 2 / 3, (hit_at, len(seen))
    assert abs(len(heard) / 22050 - len(seen) / 30) < 0.05  # sound and picture stop together


def picture_of(jpg_or_png, *size):
    return np.asarray(Image.open(io.BytesIO(jpg_or_png)).convert("RGB").resize(size), float)


def frame_of(file, frame, *size):
    raw = subprocess.run([ff.exe(), "-loglevel", "error", "-i", file, "-vf", f"select=eq(n\\,{frame}),scale={size[0]}:{size[1]}",
                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(size[1], size[0], 3).astype(float)


def as_the_page_shows_it(program, film, view, frame):
    """The film with the texts over it, put together like the browser does. And where the texts are."""
    seen = Image.fromarray(frame_of(film, frame, 540, 960).astype(np.uint8))
    where = Image.new("L", seen.size)
    for text in view["texts"]:
        if text["at"] <= frame < text["at"] + text["frames"]:
            asked = {k: text[k] for k in ("text", "style", "color", "pos", "size") if text[k] is not None}
            png = program.http.get("/api/text.png", params={**asked, "k": .5}).content
            cut_out = Image.open(io.BytesIO(png)).convert("RGBA").rotate(-text["turn"], Image.BICUBIC, expand=True)
            corner = round(text["x"] * 540 - cut_out.width / 2), round(text["y"] * 960 - cut_out.height / 2)
            seen.paste(cut_out, corner, cut_out)
            where.paste(255, (*corner, corner[0] + cut_out.width, corner[1] + cut_out.height))
    return np.asarray(seen, float), np.asarray(where) > 0


def edit_it(program, video):
    """The person changes the words, the artwork and the speed, the power goes, and only then they are happy with it."""
    path, old = f"/api/videos/{video['id']}", program.http.get(f"/api/videos/{video['id']}/file").content
    see = lambda: program.ask("GET", f"{path}/edit")
    film = lambda: until(lambda: (v := see())["film"]["state"] == "ready" and v, 60, "the film")
    before = film()
    assert (before["n"], before["changed"], before["texts"][0]["text"]) == (0, False, "my first line")
    assert (before["seconds"], before["frames"], before["art"]["layout"] != "none") == (15, 450, True)

    # What lies on top is there at once: it is the same film.
    first = {"text": "my better\nline", "style": "white_box", "x": .45, "y": .4, "size": 1.3, "turn": -8}
    more = {"text": "out now", "from": before["drop_frame"], "y": .62, "color": "#ff2d55"}
    for change in ({"text": "hook", "set": first}, {"text": "new", "set": more}, {"art": {"layout": "corner", "from": 300}}):
        view = program.ask("POST", f"{path}/edit", change)
        assert view["film"] == before["film"] and view["changed"], change
    assert {k: view["texts"][0][k] for k in first} == first and [t["at"] for t in view["texts"]] == [0, 300, before["drop_frame"]]  # the name of the song goes with the artwork
    shots = {shot["clip_id"]: shot["at"] + 3 for shot in view["segments"]}  # one of the clips is grey, but not two of them
    colour = {grade: max(np.ptp(picture_of(program.http.get(f"{path}/edit/look/{grade}.jpg", params={"at": at}).content, 90, 160),
                                axis=2).mean() for at in list(shots.values())[:2]) for grade in ("none", "mono")}
    assert colour["mono"] < 6 and colour["none"] > 60, colour

    asked = program.ask("POST", f"{path}/edit", {"pace": "hard"})
    assert asked["film"]["key"] != before["film"]["key"] and len(asked["segments"]) > len(before["segments"])
    program.kill()
    program.launch_again()
    program.open_page()
    view = film()
    assert [view[k] for k in ("segments", "texts", "art")] == [asked[k] for k in ("segments", "texts", "art")]
    assert view["changed"] and view["can_undo"]
    quick = program.home.parent / "film.mp4"
    quick.write_bytes(program.http.get(f"{path}/edit/film", params={"key": view["film"]["key"]}).content)
    seen = ff.probe(quick, measure=True)
    assert (seen.width, seen.height, round(seen.duration * 30)) == (540, 960, 450)
    assert program.http.get(f"{path}/file").content == old
    no = program.http.post("/api/approve", json={"video_ids": [video["id"]], "platforms": ["instagram"], "when": "now",
                                                 "previewed": True, "consent": True})
    assert no.status_code == 409 and "“my first line” has changes that are not saved yet" in no.json()["error"], no.text

    saved = program.ask("POST", f"{path}/edit/save")
    assert saved["rev"] == 2 and saved["hook"] == "my better\nline" and not saved["unsaved"]
    program.finished([video["id"]])
    after = see()
    assert after["n"] == 0 and [after[k] for k in ("segments", "texts", "art")] == [asked[k] for k in ("segments", "texts", "art")]

    # What was seen is what goes out: both texts, in their place, in their size, turned.
    saved = program.home / "Videos/Nova - Night Bus 01.mp4"
    for frame in (view["drop_frame"] - 20, view["drop_frame"] + 40):
        shown, where = as_the_page_shows_it(program, quick, view, frame)
        real = frame_of(saved, frame, 540, 960)
        bare = frame_of(quick, frame, 540, 960)
        far, near = np.abs(real - bare)[where].mean(), np.abs(real - shown)[where].mean()
        assert near < 10 and near < far / 3, (frame, near, far)

    # The cover is that very frame of the video, and what the slider in the editor shows.
    frame = after["segments"][3]["at"]  # the first one of a new picture: one too early would have another colour
    video = program.ask("PUT", f"{path}/cover", {"kind": "frame", "frame": frame})
    whole = [picture_of(program.http.get(f"{path}/{name}").content, 360, 640) for name in ("cover", "thumb", f"frame/{frame}")]
    real = frame_of(saved, frame, 360, 640)
    assert all(np.abs(real - picture).mean() < 6 for picture in whole), [np.abs(real - p).mean() for p in whole]
    return video


def test_from_a_song_to_posts(world, tmp_path):
    w, program = world, world.program
    program.launch()
    program.open_page()
    connect_everything(w)

    # The song, its cover and eight clips.
    sound, one, (drop, *_), bar = track(174., lead=.31, plan=(8, 8, 0, 0))
    wav = save(tmp_path / "Nova - Night Bus.wav", sound)
    Image.new("RGB", (900, 900), "#3060c0").save(tmp_path / "cover.png")
    clips = [colour_clip(tmp_path / f"clip {n}.mp4", rgb, SIZES[n % 4]) for n, rgb in enumerate(COLOURS)]
    song = program.ask("POST", "/api/songs", files={"file": (wav.name, wav.read_bytes()),
                                                     "cover": ("cover.png", (tmp_path / "cover.png").read_bytes())})
    added = program.ask("POST", "/api/clips", files=[("files", (c.name, c.read_bytes())) for c in clips])
    assert added["added"] == 8 and not added["problems"]

    # The beat, found by itself, moved away and back by hand, and confirmed.
    until(lambda: program.state()["songs"][0]["status"] == "ready", 20, "listening")
    ready = program.state()["songs"][0]
    found, beat = ready["analysis"], f"/api/songs/{song['id']}/beat"
    assert (ready["title"], ready["artist"], ready["has_cover"]) == ("Night Bus", "Nova", True)
    assert found["bpm"] == 174 and found["tempo_ok"] and found["bar_ok"] and found["drop_ok"]
    assert abs(found["first_downbeat"] - one) < .005 and abs(found["drops"][0] - drop) < .005
    assert program.ask("POST", beat, {"nudge": .25})["analysis"]["first_downbeat"] == pytest.approx(one + BEAT / 4, abs=.005)
    program.ask("POST", beat, {"nudge": -.25})
    song = program.ask("POST", beat, {"confirm": True})
    assert song["confirmed"] and song["analysis"]["first_downbeat"] == pytest.approx(found["first_downbeat"])
    program.ask("PATCH", f"/api/songs/{song['id']}", {"hashtags": ["#NightBus"], "link": "https://example.com/night-bus"})

    # Two videos, 15 seconds each because nobody said anything else. The power goes while the first is being made; the program
    # carries on by itself. Plain cuts only, because a fade has no one frame where the picture changes.
    ids = program.ask("POST", "/api/batches", {"song_id": song["id"], "count": 2, "mode": "folder", "transitions": ["cut"],
                                                 "hooks": ["my first line"]})["video_ids"]
    until(lambda: program.videos(ids)[0]["progress"] > .1, 30, "making the first video")
    program.kill()
    program.launch_again()
    program.open_page()
    first, second = program.finished(ids)
    assert first["hook"] == second["hook"] == "my first line" and first["duration"] == second["duration"] == 15
    first = edit_it(program, first)
    files = {v["id"]: program.http.get(f"/api/videos/{v['id']}/file").content for v in (first, second)}
    folder = program.home / "Videos"
    assert sorted(f.name for f in folder.iterdir()) == ["Nova - Night Bus 01.mp4", "Nova - Night Bus 02.mp4"]
    view = lambda video: program.ask("GET", f"/api/videos/{video['id']}/edit")
    for video, file in zip((first, second), sorted(folder.iterdir()), strict=True):
        check_on_the_beat(file, wav, one, drop, view(video))

    # One text for all places, until the person wants them apart: then Facebook gets the link too.
    assert {w["caption"] for w in first["captions"].values()} == {"Nova - Night Bus\n\n#NightBus"}
    typed = {"title": "", "caption": "my own words #dnb"}
    program.ask("PATCH", f"/api/videos/{first['id']}", {"captions": {"tiktok": typed}, "same": False})
    program.ask("PATCH", f"/api/videos/{second['id']}", {"captions": {"all": {"caption": "Night Bus is out"}, "youtube": {
        "tags": [*second["captions"]["youtube"]["tags"], "liquid dnb"]}}, "same": True, "keep": True})
    first, second = program.videos(ids)
    assert first["captions"]["tiktok"] == typed and "https://example.com/night-bus" in first["captions"]["facebook"]["caption"]
    assert {w["caption"] for w in second["captions"].values()} == {"Night Bus is out"}

    # Approved for all four places, each on the day that was picked for it.
    days = [date.today() + timedelta(days=n) for n in (2, 5)]
    everywhere = ["instagram", "tiktok", "youtube", "facebook"]
    go = {"platforms": everywhere, "tiktok": {"privacy": "SELF_ONLY", "allow_comment": True}, "previewed": True, "consent": True}
    program.ask("POST", "/api/approve", {**go, "video_ids": ids, "when": "schedule", "vary": 0,
                                         "times": {video: f"{day}T18:05" for video, day in zip(ids, days)}})
    posts = program.settled()
    assert {p["status"] for p in posts} == {"scheduled"}, posts
    for day, video in zip(days, (first, second), strict=True):
        assert [p["platform"] for p in posts if p["video_id"] == video["id"]] == everywhere
        due = datetime.combine(day, clock_time(18, 5), ZoneInfo(HERE)).astimezone(UTC)
        assert {datetime.fromisoformat(p["when"]) for p in posts if p["video_id"] == video["id"]} == {due}
        check_arrived(w, video, files[video["id"]], due)
    remembered = program.state()["settings"]["last_post"]
    assert (remembered["time"], remembered["vary"], remembered["tiktok"]["privacy"]) == ("18:05", 0, "SELF_ONLY")
    assert remembered["tiktok"]["account"] == program.state()["connections"]["tiktok"]["account"]

    # One more, from stock clips, posted right now. Each service makes the post and the program dies there and then.
    stock = program.ask("POST", "/api/batches", {"song_id": song["id"], "count": 1, "mode": "stock", "transitions": ["cut"],
                                                 "stock_term": "neon street"})["video_ids"]
    (third,) = program.finished(stock)
    assert {w["caption"] for w in third["captions"].values()} == {"Night Bus is out"}  # kept from the last one, like its tag
    assert third["captions"]["youtube"]["tags"][:3] == ["liquid dnb", "Nova", "Night Bus"]
    third = program.ask("PUT", f"/api/videos/{third['id']}/cover", {"kind": "art"})
    (file,) = {*folder.iterdir()} - {folder / f"Nova - Night Bus {n:02d}.mp4" for n in (1, 2)}
    check_on_the_beat(file, wav, one, drop, view(third))
    credit = json.loads((program.home / "Clips/Pixabay/credit.json").read_text())
    assert {c["maker"] for c in credit.values()} == {f"maker{n}" for n in range(4)}
    assert any("Pixabay only had 4" in a["text"] for a in program.state()["alerts"])
    for fake in (w.zernio, w.youtube, w.facebook):
        pull_the_plug(program, fake)
    program.ask("POST", "/api/approve", {**go, "video_ids": stock, "when": "now"})
    for _ in range(3):  # it posts as soon as it is back, so the next cut can come before there is a page to open
        program.launch_again()
    program.open_page()
    posts = [p for p in program.settled() if p["video_id"] == third["id"]]
    assert [p["platform"] for p in posts] == everywhere
    check_arrived(w, third, file.read_bytes(), None)

    # The services finish their side, and the calendar says so.
    for post in w.zernio.posts.values():
        if "publishNow" in post["body"]:
            post["status"] = "published"
    for video in w.youtube.videos.values():
        video["upload"] = "processed"
    program.ask("POST", "/api/refresh")
    now = [p for p in program.state()["posts"] if p["video_id"] == third["id"]]
    assert {p["status"] for p in now} == {"posted"} and all(p["url"].startswith("https://") for p in now)
    # YouTube takes the cover last, when it is done with the video.
    sha = hashlib.sha256(program.http.get(f"/api/videos/{third['id']}/cover").content).hexdigest()
    sent = [v for fake in (w.youtube, w.facebook) for v in fake.live() if v.get("cover") == sha]
    assert len(sent) == 2 and [w.zernio.cover(p) for p in w.zernio.live() if "publishNow" in p["body"]] == [sha, sha]

    # Everything went out exactly once: 8 planned and 4 now. Nothing broke a rule of a service, and no key was written down.
    assert (len(w.zernio.live()), len(w.youtube.live()), len(w.facebook.live())) == (6, 3, 3)
    assert w.zernio.problems == w.youtube.problems == w.facebook.problems == []
    program.ask("POST", "/api/quit", {"force": True})
    assert program.process.wait(timeout=10) == 0
    told = (program.data / "postman.log").read_text() + (tmp_path / "printed.txt").read_text()
    assert "Traceback" not in told, told[-3000:]
    assert not [s for s in (*fakes.SECRETS, PIXABAY_KEY) if s in told]


def check_arrived(w, video, file, due):
    """The right file, words and time, at every service, once."""
    words, sha, stamp = video["captions"], hashlib.sha256(file).hexdigest(), due and due.strftime("%Y-%m-%dT%H:%M:%SZ")
    zernio = [p for p in w.zernio.live() if p["sha"] == sha]
    to = {p["body"]["platforms"][0]["platform"]: p["body"] for p in zernio}
    assert len(zernio) == 2 and set(to) == {"instagram", "tiktok"}
    for platform, body in to.items():
        assert body["content"] == words[platform]["caption"]
        assert (body.get("scheduledFor"), body.get("publishNow")) == (stamp, None if due else True)
    if video["cover"]["kind"] == "frame":
        assert {w.zernio.cover(p) for p in zernio} == {int((video["cover"]["frame"] + .5) * 1000 / 30)}
    chosen = to["tiktok"]["platforms"][0]["platformOptions"]
    assert (chosen["privacyLevel"], chosen["allowComment"], chosen["allowDuet"]) == ("SELF_ONLY", True, False)

    (youtube,) = [v for v in w.youtube.sessions.values() if v["video"] and v["got"] == file]
    body = youtube["body"]
    assert body["snippet"]["title"] == words["youtube"]["title"]
    assert body["snippet"]["description"] == words["youtube"]["caption"]
    assert body["snippet"]["tags"] == words["youtube"]["tags"]
    assert body["status"]["privacyStatus"] == ("private" if due else "public") and body["status"].get("publishAt") == stamp

    (facebook,) = [v for v in w.facebook.live() if v["got"] == file]
    assert facebook["text"] == words["facebook"]["caption"]
    assert (facebook["state"], facebook.get("at")) == (("SCHEDULED", due.timestamp()) if due else ("PUBLISHED", None))
