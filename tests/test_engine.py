"""The engine and the web server together, through real HTTP. Everything they lean on is a small stand-in."""

import contextlib
import copy
import http.client
import io
import json
import logging
import math
import os
import random
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
import types
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from datetime import time as clock_time
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
import uvicorn
from PIL import Image, ImageCms

from postman import engine as engine_module
from postman import server, textart  # noqa: F401  textart is real here, so it has to meet the real ff before the stand-in
from postman.engine import Engine, Refused, busiest_day, clean_name, plan_times, scrub, song_name
from postman.store import Store, iso, parse_iso

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "the-page-token"
NEW_YORK = ZoneInfo("America/New_York")
UTC = timezone.utc
KEYS = ("SECRET-pixabay-123456", "sk_SECRET-zernio-123456")
GO = {"previewed": True, "consent": True}
TIKTOK = {"privacy": "PUBLIC_TO_EVERYONE"}


def until(true, seconds=8.0, what="it"):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = true()
        if found:
            return found
        time.sleep(0.01)
    raise AssertionError(f"{what} did not happen within {seconds} s")


# ---------------------------------------------------------------- stand-ins


class PlainError(Exception):
    """Like the errors our own modules raise: the text is for the person."""


class PublishError(Exception):
    def __init__(self, message, retryable=False, maybe_sent=False, retry_after=None, reconnect=False):
        super().__init__(message)
        self.retryable, self.maybe_sent, self.retry_after, self.reconnect = retryable, maybe_sent, retry_after, reconnect


PlainError.__module__ = PublishError.__module__ = "postman.fake"


class World:
    """The platforms. Lives outside the program, so it survives a restart, and it counts what really went out."""

    def __init__(self):
        self.lock = threading.Lock()
        self.out = {}  # idem_key -> post
        self.made = Counter()  # (video file, platform) -> how many posts were really created
        self.sent = []  # every Outgoing handed over
        self.trouble = []  # errors the next sends run into, before anything is created
        self.lost = []  # the post is created, then this happens
        self.hold = {}  # "upload" or "create": an Event a send waits for at that point
        self.reached = {"upload": threading.Event(), "create": threading.Event()}
        self.state = {}  # platform -> what a "now" post becomes
        self.checks = {p: {"ok": True, "name": f"@me-{p}", "detail": "Connected"} for p in engine_module.PLATFORMS}
        self.stuck = None  # an error cancel() raises
        self.kept = True
        self.refreshed = []
        self.can_move = True

    def stop_at(self, point, sender):
        self.reached[point].set()
        if point in self.hold:
            self.hold[point].wait(10)

    def get(self, platform, settings):
        return Publisher(self, platform, settings["routes"][platform])


class Publisher:
    def __init__(self, world, platform, route):
        self.world, self.platform, self.route = world, platform, route

    def check(self):
        return dict(self.world.checks[self.platform])

    def limits(self):
        return {"privacy": [{"value": "PUBLIC_TO_EVERYONE", "label": "Everyone"}, {"value": "SELF_ONLY", "label": "Me"}]}

    def send(self, o):
        w, notes = self.world, dict(o.resume)
        w.sent.append(o)
        if notes.get("posting"):
            if o.idem_key in w.out:  # the last try got through after all
                return self.read(o.idem_key)
            notes["posting"] = False  # looked, and nothing is there
            o.save(dict(notes))
        if not notes.get("upload"):
            w.stop_at("upload", o)
            notes["upload"] = "done"
            o.save(dict(notes))
        if w.trouble:
            raise w.trouble.pop(0)
        notes["posting"] = True
        o.save(dict(notes))
        w.stop_at("create", o)
        with w.lock:
            state = "scheduled" if o.when else w.state.get(o.platform, "posted")
            w.out[o.idem_key] = {"state": state, "when": o.when}
            w.made[Path(o.video_path).name, o.platform] += 1
        if w.lost:
            raise w.lost.pop(0)
        notes["post_id"] = o.idem_key
        o.save(dict(notes))
        return self.read(o.idem_key)

    def read(self, key):
        post = self.world.out[key]
        return types.SimpleNamespace(
            state=post["state"],
            remote_id=key,
            url="https://example.com/p" if post["state"] == "posted" else "",
            detail=post.get("detail", ""),
            extra={"media_kept": self.world.kept, **post.get("extra", {})},
        )

    def status(self, remote_id, extra):
        return self.read(remote_id)

    def cancel(self, remote_id, extra):
        if self.world.stuck:
            raise self.world.stuck
        self.world.out[remote_id]["state"] = "gone"

    def move(self, remote_id, extra, when):
        if not self.world.can_move:
            return None
        self.world.out[remote_id]["when"] = when
        return self.read(remote_id)

    def refresh_media(self, remote_id, extra, path):
        self.world.refreshed.append(remote_id)
        return self.read(remote_id)

    def connect_url(self, platform):
        return f"https://example.com/connect/{platform}"

    def disconnect(self):
        self.world.checks[self.platform] = {"ok": False, "name": "", "detail": f"{self.platform} is not connected yet."}


def shade(plan, frame):
    """What the stand-ins paint for one frame of a video: another colour for another plan, and for another moment."""
    return frame % 200, zlib.crc32(json.dumps([plan["segments"], plan["hook"]]).encode()) % 200, 120


def painted(jpg, plan, frame):
    """Is this the picture of that frame of that plan?"""
    with Image.open(io.BytesIO(jpg)) as seen:
        got = seen.convert("RGB").getpixel((seen.width // 2, seen.height // 2))
    return all(abs(a - b) <= 6 for a, b in zip(got, shade(plan, frame)))


class Parts:
    """Stand-ins for the other modules, with knobs."""

    def __init__(self, home):
        self.home = home
        self.render_gate = self.preview_gate = self.warm_gate = None
        self.deaf = False  # a render that does not notice it is no longer wanted
        self.rendered = []
        self.begun = []  # every render as it starts: "video" or "preview", and the plan
        self.previewed = []
        self.asked = []  # the options of every plan_batch
        self.replanned = []  # what every replan got
        self.heard_again = []
        self.no_pictures = False
        self.broken_song = None
        self.fetches = []
        self.fetch_error = self.fetch_note = self.fetch_gate = None
        self.secrets = {"pixabay": KEYS[0], "zernio": KEYS[1]}
        self.world = World()

    def analyse(self, path, bpm=None, on_progress=None):
        on_progress(0.5)
        if self.broken_song:
            raise self.broken_song
        return self.analysis(bpm or 174.0)

    @staticmethod
    def analysis(bpm=174.0, first=0.0):
        return {
            "bpm": bpm,
            "beat": 60 / bpm,
            "first_downbeat": first,
            "duration": 200.0,
            "drops": [22.0],
            "bars": 140,
            "energy": [0.5],
            "waveform": [0.1, 0.2],
            "pulse": [0.2, 0.9],
            "tempo_ok": True,
            "bar_ok": True,
            "drop_ok": True,
        }

    def scan(self):
        return [
            {
                "id": f.stem,
                "path": str(f),
                "name": f.name,
                "duration": 5.0,
                "width": 1080,
                "height": 1920,
                "hdr": False,
                "source": "pixabay" if f.name.startswith("pix") else "mine",
                "thumb": str(f),
            }
            for f in sorted((self.home / "Clips").glob("*.mp4"))
        ]

    def problems(self):
        return [{"name": f.name, "why": "It may be damaged."} for f in (self.home / "Clips").glob("*.bad")]

    def add_file(self, path, name):
        data = Path(path).read_bytes()
        if data.startswith(b"broken"):
            raise PlainError(f"{name} was not added. It may be damaged.")
        target = self.home / "Clips" / name
        target.write_bytes(data)
        return next(c for c in self.scan() if c["name"] == name)

    def choose(self, mode, ids, analysis, options):
        clips = self.scan()
        if mode == "pick":
            return [c for c in clips if c["id"] in ids]
        return [c for c in clips if c["source"] == "mine"] * (mode != "stock") + options.get("stock", [])

    def fetch(self, key, terms, how_many, on_progress, least=0):
        self.fetches.append((terms, how_many))
        if self.fetch_gate:
            self.fetch_gate.wait(10)
        if self.fetch_error:
            raise self.fetch_error
        on_progress(1, how_many)
        (self.home / "Clips" / "pix1.mp4").write_bytes(b"stock")
        return [c for c in self.scan() if c["source"] == "pixabay"]

    def listen_again(self, path, analysis):
        self.heard_again.append(path)
        return {**analysis, "pulse": [0.3, 0.4], "first_downbeat": 99.0}  # 99: how it was when this began

    def plan_batch(self, song, analysis, clips, count, seed, options):
        rng = random.Random(seed)
        self.asked.append(options)
        return [
            {
                "song_path": song["song_path"],
                "cover_path": song["cover_path"],
                "fps": 30,
                "start": 11.0,
                "frames": 330,
                "bars": 8,
                "kind": "drop",
                "drop_frame": 0,
                "bpm": analysis["bpm"],
                "start_bar": 4,
                "flow": f"flow{seed % 1000}",
                "pace": options["pace"],
                "transitions": options["transitions"],
                "cover": {"layout": "corner"},
                "grade": "none",
                "segments": [
                    {"clip_id": c["id"], "path": c["path"], "src_start": rng.random(), "frames": 330, "zoom": 1.0}
                    for c in clips
                ],
                "hook": {"text": "from the planner", "style": "outline", "pos": "top"},
            }
            for _ in range(count)
        ]

    def replan(self, plan, song, analysis, clips, change, seed):
        self.replanned.append({"song": song, "clips": [c["id"] for c in clips], "change": change, "seed": seed})
        new = copy.deepcopy(plan)
        if change.get("flow") == "impossible":
            raise PlainError("This part of the song is too short for that. Choose another one.")
        if "bars" in change:
            new["bars"], new["frames"] = change["bars"], round(change["bars"] * 41.25)
        for key in ("start_bar", "pace", "transitions", "flow", "grade"):
            if key in change:
                new[key] = change[key]
        if "segment" in change:
            shot = new["segments"][change["segment"]]  # IndexError when it is not there
            shot["clip_id"] = change.get("clip_id", shot["clip_id"])
        if "cover" in change:
            new["cover"]["layout"] = change["cover"]
        new["hook"].update(change.get("hook", {}))
        return new

    @staticmethod
    def describe(plan, analysis):
        at = 0
        return {**{k: plan.get(k) for k in ("start_bar", "bars", "frames", "drop_frame", "flow", "pace", "transitions", "hook",
                                            "grade")},
                "fps": 30, "bpm": plan["bpm"], "beat": analysis["beat"], "cover": plan["cover"]["layout"], "has_art": None,
                "lengths": [8, 12, 16], "last_start_bar": 100, "flows": {"straight": "Straight in"}, "sections": [],
                "segments": [{"at": at, "frames": s["frames"], "clip_id": s["clip_id"], "src_start": s["src_start"]}
                             for s in plan["segments"]]}

    def render(self, plan, out_path, on_progress=None, preview=False):
        self.begun.append(("preview" if preview else "video", plan))
        gate = lambda: self.preview_gate if preview else self.render_gate
        on_progress(0.3)
        while gate() and not gate().wait(0.01):
            if not self.deaf:
                on_progress(0.4)
        if not self.deaf:
            on_progress(0.9)
        (self.previewed if preview else self.rendered).append(plan)
        if plan["hook"]["text"] == "break it":
            raise ZeroDivisionError("a stack trace nobody should see")
        Path(out_path).write_bytes(json.dumps(plan).encode().ljust(5000, b" "))
        thumb = self.home.parent / "data" / "thumbs" / f"{Path(out_path).stem}.jpg"
        Image.new("RGB", (360, 640)).save(thumb)
        return {"path": str(out_path), "duration": 11.0, "size": 5000, "thumb": str(thumb)}

    def warm(self, plan, on_progress=None):
        self.begun.append(("clips", plan))
        while self.warm_gate and not self.warm_gate.wait(0.01):
            on_progress(0.5)

    def picture(self, plan, frame, out, w=1080, h=1920):
        if self.no_pictures:
            raise PlainError("The clip “clip0.mp4” is not there any more.")
        Image.new("RGB", (w, h), shade(plan, frame)).save(out, "JPEG", quality=95)
        return out

    def thumbnail(self, video, out, at=None, width=360):
        """Out of a finished video, which here is its plan written down."""
        plan = json.loads(Path(video).read_text())
        self.picture(plan, math.ceil(at * 30 - 1e-6), out, width, width * 16 // 9)

    @staticmethod
    def post_cover(source, out, w=1080, h=1920):
        with Image.open(source) as given:
            given.convert("RGB").resize((w, h)).save(out, "JPEG", quality=95)
        return out


def module(name, **contents):
    made = types.ModuleType(name)
    made.__dict__.update(contents)
    return made


@pytest.fixture
def parts(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (tmp_path / "user").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "user"))  # on a Mac, deleted files must not land in the real Trash
    monkeypatch.setenv("MRPOSTMAN_HOME", str(home))
    monkeypatch.setenv("MRPOSTMAN_DATA", str(tmp_path / "data"))
    folders = {
        name: (home if up else tmp_path / "data") / folder
        for name, up, folder in (
            ("clips_dir", 1, "Clips"),
            ("songs_dir", 1, "Songs"),
            ("videos_dir", 1, "Videos"),
            ("home", 1, ""),
            ("data", 0, ""),
            ("cache_dir", 0, "cache"),
            ("thumbs_dir", 0, "thumbs"),
        )
    }
    for folder in folders.values():
        folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(engine_module, "LOOK_AGAIN", 0.2)
    p = Parts(home)
    key_check = lambda value: (value.startswith(("SECRET", "sk_")), "Works." if "SECRET" in value else f"Bad key {value}")
    fakes = {
        "paths": module(
            "paths",
            db_path=lambda: tmp_path / "data" / "postman.db",
            **{k: (lambda f: lambda: f)(v) for k, v in folders.items()},
        ),
        "beats": module(
            "beats",
            analyse=p.analyse,
            nudge=lambda a, n: time.sleep(0.005) or {**a, "first_downbeat": a["first_downbeat"] + n},
            set_downbeat=lambda a, t, exact=False: {**a, "first_downbeat": t if exact else round(t), "past": [a]},
            undo=lambda a: a["past"][-1],
            set_drop=lambda a, t: {**a, "drops": [t]},
            set_bpm=lambda a, path, bpm: {**a, "bpm": bpm},
            busy=lambda a: a.get("pulse") or [],
            listen_again=lambda path, a: p.listen_again(path, a),
        ),
        "clips": module(
            "clips",
            scan=p.scan,
            problems=p.problems,
            add_file=p.add_file,
            choose=p.choose,
            grab_downloads=lambda: [],
            pexels_search_url=lambda t: f"https://example.com/{t}",
        ),
        "pixabay": module("pixabay", fetch=p.fetch, check=key_check, note=lambda: p.fetch_note),
        "planner": module("planner", plan_batch=p.plan_batch, replan=p.replan, describe=p.describe),
        "render": module("render", render=p.render, picture=p.picture, warm=p.warm),
        "ff": module("ff", run=lambda args: Path(args[-1]).write_bytes(b"RIFF wav copy"), thumbnail=p.thumbnail),
        "secrets": module("secrets", get=p.secrets.get, set=p.secrets.__setitem__, delete=lambda n: p.secrets.pop(n, None),
                          refused=lambda: False),
        "publish": module(
            "publish", get=p.world.get, PublishError=PublishError, Outgoing=lambda **k: types.SimpleNamespace(**k)
        ),
        "publish.zernio": module("zernio", check_key=key_check),
        "publish.youtube": module(
            "youtube",
            save_client=lambda i, s: None,
            begin=lambda uri: f"https://google/?to={uri}",
            finish=lambda q: {"ok": q.get("code") == "good", "name": "My channel", "detail": "No."},
        ),
        "publish.facebook": module(
            "facebook",
            list_pages=lambda *a: [{"id": "1", "name": "Page", "token": KEYS[1]}],
            choose_page=lambda i: {"ok": True, "name": "Page", "detail": ""},
        ),
    }
    for name, fake in fakes.items():
        monkeypatch.setitem(sys.modules, f"postman.{name}", fake)
    monkeypatch.setattr(textart, "post_cover", p.post_cover, raising=False)
    return p


class App:
    """A running copy of the program: engine, real web server, and a client that acts like the page."""

    def __init__(self, parts, **options):
        self.parts, self.world, self.options = parts, parts.world, options
        self.closed = threading.Event()
        self.open()

    def open(self):
        self.engine = Engine(**self.options)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        app = server.create_app(self.engine, self.port, TOKEN, self.closed.set)
        self.server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False, lifespan="off"))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [sock]}, daemon=True)
        self.engine.start()
        self.thread.start()
        until(lambda: self.server.started, what="the web server")
        self.http = httpx.Client(
            base_url=f"http://127.0.0.1:{self.port}", headers={"X-Postman": TOKEN}, trust_env=False, timeout=20
        )

    def close(self, wait=3):
        self.http.close()
        self.server.should_exit = True
        self.engine.stop(wait)
        self.thread.join(5)

    def restart(self, wait=3):
        self.close(wait)
        self.open()

    def ok(self, method, path, body=None, **kw):
        answer = self.http.request(method, path, json=body, **kw)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def no(self, method, path, body=None, status=None, **kw):
        answer = self.http.request(method, path, json=body, **kw)
        assert answer.status_code >= 400, answer.text
        assert status in (None, answer.status_code), answer.text
        return answer.json()["error"]

    def state(self):
        return self.ok("GET", "/api/state")

    def add_song(self, name="Someone - Night Bus.wav", **fields):
        song = self.ok("POST", "/api/songs", files={"file": (name, b"RIFF" + b"x" * 9000)}, data=fields)
        until(lambda: self.song(song["id"])["status"] != "analysing", what="listening")
        return self.song(song["id"])

    def song(self, song_id):
        return next(s for s in self.state()["songs"] if s["id"] == song_id)

    def add_clips(self, n=3):
        self.ok("POST", "/api/clips", files=[("files", (f"clip{i}.mp4", b"video%d" % i)) for i in range(n)])

    def videos(self, count=1, song=None, wait=True, **request):
        if not any(self.parts.scan()):
            self.add_clips()
        song = song or self.add_song()
        ids = self.ok("POST", "/api/batches", {"song_id": song["id"], "count": count, "mode": "folder", **request})[
            "video_ids"
        ]
        if wait:
            until(lambda: all(self.video(i)["status"] in ("ready", "failed") for i in ids), 10 + count, "making videos")
        return ids

    def plan(self, video_id):
        return self.engine.store.get("videos", video_id)["plan"]

    def video(self, video_id):
        return next(v for v in self.state()["videos"] if v["id"] == video_id)

    def approve(self, videos, platforms, **request):
        return self.ok(
            "POST", "/api/approve", {"video_ids": videos, "platforms": platforms, "when": "now", **GO, **request}
        )["posts"]

    def post(self, post_id):
        return next(p for p in self.state()["posts"] if p["id"] == post_id)

    def wait_post(self, post_id, *status):
        until(lambda: self.post(post_id)["status"] in status, what=f"{status}, still {self.post(post_id)}")
        return self.post(post_id)


@pytest.fixture
def start(parts):
    running = []

    def start(**options):
        running.append(App(parts, **options))
        return running[-1]

    yield start
    for event in parts.world.hold.values():
        event.set()
    for gate in filter(None, (parts.render_gate, parts.preview_gate, parts.warm_gate)):
        gate.set()
    for app in running:
        app.close()


@pytest.fixture
def app(start):
    return start()


class Clock:
    def __init__(self, text):
        self.at = datetime.fromisoformat(text).astimezone(UTC)

    def __call__(self):
        return self.at


# ---------------------------------------------------------------- who may ask


def test_only_our_own_page_gets_in(app):
    raw = httpx.Client(base_url=f"http://127.0.0.1:{app.port}", trust_env=False)
    assert raw.get("/api/state", headers={"Host": "evil.example"}).status_code == 403
    assert raw.get("/api/state", headers={"Host": "127.0.0.1:1"}).status_code == 403
    assert raw.get("/api/state", headers={"Host": f"localhost:{app.port}"}).status_code == 200
    for headers in ({}, {"X-Postman": "wrong"}, {"X-Postman": ""}):
        for method, path in (
            ("POST", "/api/quit"),
            ("DELETE", "/api/songs/x"),
            ("PUT", "/api/settings"),
            ("POST", "/api/approve"),
        ):
            answer = raw.request(method, path, headers=headers, json={})
            assert answer.status_code == 403 and "Reload" in answer.json()["error"]
    # No CORS: another site can neither ask first nor read an answer.
    asked = raw.options("/api/state", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert asked.status_code == 403
    answer = raw.get("/api/state", headers={"Origin": "https://evil.example"})
    assert not [h for h in answer.headers if h.startswith("access-control")]
    assert answer.headers["cross-origin-resource-policy"] == "same-origin"


def test_the_page_carries_the_token_and_a_strict_policy(app, tmp_path, monkeypatch):
    ui = tmp_path / "ui"
    (ui / "art").mkdir(parents=True)
    script = "\nconsole.log('<b>hi</b>')\n"
    (ui / "index.html").write_text(f'<meta name="postman-token" content="__TOKEN__"><script>{script}</script>')
    (ui / "art" / "logo.svg").write_text("<svg/>")
    (tmp_path / "secret.txt").write_text("no")
    monkeypatch.setattr(server, "UI", ui)
    page = app.http.get("/")
    assert f'content="{TOKEN}"' in page.text and page.headers["content-type"].startswith("text/html")
    import base64
    import hashlib

    policy = page.headers["content-security-policy"]
    assert f"'sha256-{base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()}'" in policy
    assert "default-src 'none'" in policy and "frame-ancestors 'none'" in policy
    assert "unsafe-inline" not in policy.split("script-src")[1].split(";")[0]
    assert app.http.get("/art/logo.svg").headers["content-type"] == "image/svg+xml"
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/art/..%2f..%2fsecret.txt", "/nope", "/api/nope"):
        assert app.http.get(path).status_code == 404


def test_the_real_screen_is_served(app):
    if not (server.UI / "index.html").exists():
        pytest.skip("the screen is not here yet")
    page = app.http.get("/")
    assert page.status_code == 200 and "__TOKEN__" not in page.text and TOKEN in page.text


def test_keys_never_come_back(app, caplog):
    caplog.set_level(logging.DEBUG)
    assert app.ok("PUT", "/api/keys/pixabay", {"value": KEYS[0]}) == {"ok": True, "message": "Works."}
    refused = app.ok("PUT", "/api/keys/zernio", {"value": "nonsense-key-value"})
    assert refused["ok"] is False and "nonsense" not in refused["message"]
    assert app.parts.secrets["zernio"] == KEYS[1]  # a bad key does not replace a good one
    pages = app.ok("PUT", "/api/keys/facebook", {"app_id": "1", "app_secret": KEYS[0], "user_token": KEYS[1]})
    assert pages == {"pages": [{"id": "1", "name": "Page"}]}
    app.world.trouble.append(PublishError(f"Broke. access_token={KEYS[1]}"))
    post = app.approve(app.videos(), ["instagram"])[0]
    app.wait_post(post["id"], "failed")
    seen = json.dumps(app.state()) + caplog.text
    assert not [k for k in KEYS if k in seen]
    assert app.state()["keys"] == {"pixabay": True, "zernio": True, "youtube_client": False, "facebook": False}


def test_the_screen_does_not_wait_for_the_keychain(parts, start, monkeypatch):
    """After an update macOS asks for a password for every saved key, and everything that reads one waits for that."""
    answered, asked = threading.Event(), []

    def get(name):
        asked.append(name)
        answered.wait(20)
        return parts.secrets.get(name)

    monkeypatch.setattr(sys.modules["postman.secrets"], "get", get)
    app = start()
    try:
        until(lambda: asked, what="looking which keys are there")
        state = app.http.get("/api/state", timeout=3).json()
        assert not any(state["keys"].values()) and state["songs"] == []
    finally:
        answered.set()
    until(lambda: app.state()["keys"]["pixabay"] and app.state()["keys"]["zernio"], what="noting the keys")
    app.restart()
    asked.clear()
    assert app.state()["keys"] == {"pixabay": True, "zernio": True, "youtube_client": False, "facebook": False}
    app.ok("POST", "/api/refresh")
    assert not {"pixabay", "zernio"} & set(asked), "what is known needs no other look"


def test_the_notes_about_keys_follow_the_real_ones(app, parts):
    until(lambda: app.state()["keys"]["zernio"] and app.state()["keys"]["pixabay"], what="noting the keys")
    parts.secrets.clear()  # taken out in Keychain Access
    for platform in ("instagram", "tiktok"):
        app.world.checks[platform] = {"ok": False, "name": "", "detail": "Paste your Zernio key."}
    assert "Paste your Zernio key first" in app.no("POST", "/api/connect/zernio/tiktok")
    app.ok("PUT", "/api/keys/zernio", {"value": KEYS[1]})
    parts.secrets.clear()
    app.ok("POST", "/api/refresh")
    assert app.state()["keys"]["zernio"] is False
    app.add_clips()
    wanted = {"song_id": app.add_song()["id"], "count": 1, "mode": "stock", "stock_term": "rave"}
    assert "free Pixabay key" in app.no("POST", "/api/batches", wanted)
    assert app.state()["keys"]["pixabay"] is False
    app.ok("PUT", "/api/keys/pixabay", {"value": KEYS[0]})
    parts.secrets["youtube_client"] = "{}"
    app.ok("PUT", "/api/keys/youtube", {"client_id": "a", "client_secret": "b"})
    assert app.state()["keys"] == {"pixabay": True, "zernio": False, "youtube_client": True, "facebook": False}
    parts.secrets["zernio"] = KEYS[1]  # it was there all along, but the Keychain was locked
    app.ok("POST", "/api/refresh")
    assert app.state()["keys"]["zernio"] is True


def test_scrub():
    for text in (
        "Bearer abcdef123456",
        'access_token="abcdef123456"',
        "https://x/?code=abcdef123456&scope=y",
        "client_secret: abcdef123456",
        "PUT https://x/upload?part=a&upload_id=abcdef123456",
    ):
        assert "abcdef123456" not in scrub(text)
    assert scrub("Paste the key again.") == "Paste the key again."


# ---------------------------------------------------------------- songs and files


def test_song_goes_in_and_can_be_played(app):
    picture = io.BytesIO()
    Image.new("RGB", (40, 40), "red").save(picture, "PNG")
    song = app.ok(
        "POST",
        "/api/songs",
        files={
            "file": ("Someone - Night Bus (master v3).wav", b"RIFF" + bytes(range(256)) * 40),
            "cover": ("cover.png", picture.getvalue()),
        },
    )
    assert (song["title"], song["artist"], song["has_cover"]) == ("Night Bus", "Someone", True)
    until(lambda: app.song(song["id"])["status"] == "ready")
    assert app.song(song["id"])["analysis"]["bpm"] == 174.0 and app.song(song["id"])["confirmed"] is False

    audio = f"/api/songs/{song['id']}/audio"
    whole = app.http.get(audio)
    assert whole.headers["accept-ranges"] == "bytes" and whole.headers["content-type"] == "audio/wav"
    part = app.http.get(audio, headers={"Range": "bytes=0-1"})  # Safari always starts with this
    assert (part.status_code, part.content, part.headers["content-range"]) == (206, b"RI", f"bytes 0-1/{len(whole.content)}")
    assert app.http.get(audio, headers={"Range": "bytes=100-"}).content == whole.content[100:]
    assert app.http.get(audio, headers={"Range": "bytes=-5"}).content == whole.content[-5:]
    assert app.http.get(audio, headers={"Range": "bytes=99999999-"}).status_code == 416
    assert app.http.get(f"/api/songs/{song['id']}/cover").headers["content-type"] == "image/jpeg"

    changed = app.ok(
        "PATCH",
        f"/api/songs/{song['id']}",
        {"title": "Bus", "link": "https://example.com/x", "hashtags": ["#dnb", " dnb", "174"]},
    )
    assert (changed["title"], changed["hashtags"]) == ("Bus", ["dnb", "174"])
    assert "https://" in app.no("PATCH", f"/api/songs/{song['id']}", {"link": "javascript:alert(1)"})
    assert app.http.post(f"/api/songs/{song['id']}/cover", files={"file": ("a.png", b"not a picture")}).status_code == 400


def test_a_cover_keeps_its_look(app):
    """What is kept is a JPG, so a see-through logo needs a background now, and a colour profile has to be used now."""
    song = app.add_song()

    def kept(picture, **how):
        file = io.BytesIO()
        picture.save(file, "PNG", **how)
        app.ok("POST", f"/api/songs/{song['id']}/cover", files={"file": ("logo.png", file.getvalue())})
        return Image.open(io.BytesIO(app.http.get(f"/api/songs/{song['id']}/cover").content))

    for ink in (0, 255):  # nothing shows under the clear parts, but the file has the colour of the ink there too
        logo = Image.new("RGBA", (400, 400), (ink, ink, ink, 0))
        logo.paste((ink, ink, ink, 255), (150, 150, 250, 250))
        seen = kept(logo).convert("L")
        assert abs(seen.getpixel((200, 200)) - ink) < 8 and abs(seen.getpixel((50, 50)) - ink) > 200

    normal = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    swapped = normal.replace(b"rXYZ", b"____").replace(b"gXYZ", b"rXYZ").replace(b"____", b"gXYZ")  # says that red is green
    red, green, blue = kept(Image.new("RGB", (40, 40), "red"), icc_profile=swapped).getpixel((20, 20))
    assert green > 240 and red < 15 and blue < 15


def test_bad_uploads_get_plain_answers(app):
    assert "WAV" in app.no("POST", "/api/songs", files={"file": ("notes.txt", b"x")})
    assert "Choose a song" in app.no("POST", "/api/songs", files={"file": ("empty.wav", b"")})
    assert "No file" in app.no("POST", "/api/songs", {"file": 1})
    cut = app.http.post(
        "/api/songs",
        content=b'--x\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n\r\nabc',
        headers={"content-type": "multipart/form-data; boundary=x"},
    )
    assert cut.status_code == 400 and "in one piece" in cut.json()["error"]
    assert app.http.post("/api/batches", content=b"{nope").status_code == 400
    assert not list(app.engine.uploads.iterdir()) and not app.state()["songs"]  # nothing left lying around


def test_new_song_details_leave_a_failed_post_its_words(app):
    """The other places hold on to the video, so it could not be approved with new words, and Try again would say no for
    ever."""
    song = app.add_song()
    video, free = app.videos(2, song)
    for v in (video, free):
        app.world.trouble.append(PublishError("The file arrived damaged."))
        failed = app.approve([v], ["facebook"])[0]["id"]
        app.wait_post(failed, "failed")
        if v == video:
            post = failed
            app.wait_post(app.approve([v], ["instagram"])[0]["id"], "posted")
    app.ok("PATCH", f"/api/songs/{song['id']}", {"hashtags": ["new"]})
    words = app.video(video)["captions"]
    assert "#new" in words["tiktok"]["caption"] and "#new" not in words["facebook"]["caption"] + words["instagram"]["caption"]
    app.ok("POST", f"/api/posts/{post}/retry")
    app.wait_post(post, "posted")
    assert "#new" in app.video(free)["captions"]["facebook"]["caption"]  # nothing holds on to this one
    assert "post it again" in app.no("POST", f"/api/posts/{failed}/retry")


def test_new_words_after_new_cover_art(app):
    """The picture the video was made with was thrown away when the new one came."""
    song = app.add_song()

    def cover(colour):
        file = io.BytesIO()
        Image.new("RGB", (40, 40), colour).save(file, "PNG")
        app.ok("POST", f"/api/songs/{song['id']}/cover", files={"file": ("cover.png", file.getvalue())})

    cover("red")
    (video,) = app.videos(1, song)
    old = app.parts.rendered[-1]["cover_path"]
    cover("blue")
    assert not Path(old).exists()
    app.ok("PATCH", f"/api/videos/{video}", {"hook": "new words"})
    until(lambda: app.video(video)["status"] == "ready")
    assert Path(app.parts.rendered[-1]["cover_path"]).exists() and app.parts.rendered[-1]["hook"]["text"] == "new words"


def test_a_song_that_cannot_be_read(app):
    app.parts.broken_song = ZeroDivisionError("numpy exploded")
    song = app.add_song()
    assert song["status"] == "failed" and "WAV or MP3" in song["error"] and "numpy" not in song["error"]
    app.parts.broken_song = PlainError("This song is too short.")
    assert app.add_song()["error"] == "This song is too short."


def test_aiff_gets_a_copy_chrome_can_play(app):
    song = app.add_song("Someone - Dub.aiff")
    played = app.http.get(f"/api/songs/{song['id']}/audio")
    assert played.content == b"RIFF wav copy" and played.headers["content-type"] == "audio/wav"


@pytest.mark.parametrize(
    "given, kept",
    [
        ("../../etc/passwd.mp4", "passwd.mp4"),
        ("..\\..\\boot.mov", "boot.mov"),
        ("/tmp/x.wav", "x.wav"),
        (".hidden.mp4", "hidden.mp4"),
        ("a\x00b\n.mp4", "ab.mp4"),
        ("", "file"),
        ("...", "file"),
        ("Früh–Bus.wav", "Früh–Bus.wav"),
        ("CON:<>|?.mp4", "CON.mp4"),
    ],
)
def test_file_names_are_only_names(given, kept):
    assert clean_name(given) == kept


@pytest.mark.parametrize(
    "file, name",
    [
        ("Nova - Night Drive (master v3)", "Nova - Night Drive"),
        ("Night Drive - Master", "Night Drive"),
        ("night_drive_mixdown_FINAL_v12", "night drive"),
        ("Night Drive [Mastered] 24bit", "Night Drive"),
        ("Night Drive premaster-2 24 bit", "Night Drive"),
        ("Night Drive (VIP)", "Night Drive (VIP)"),
        ("Masterplan v", "Masterplan v"),
        ("Final", "Final"),
        ("_master", "master"),
        ("Nova - Night Drive (VIP v2)", "Nova - Night Drive (VIP v2)"),  # half a bracket went into the posts
        ("Night Drive (Original Mix v3)", "Night Drive (Original Mix v3)"),
        ("Night Drive (VIP) [Final Master 24bit]", "Night Drive (VIP)"),
        ("Night Drive final master", "Night Drive"),
        ("Nova - Dungeon Master", "Nova - Dungeon Master"),
        ("Nova - Grand Final_v2", "Nova - Grand Final"),
        ("Hold It Like This (ABC Master 2)", "Hold It Like This"),  # this once went out as a title
        ("Hold It Like This (ABC Master 2) (1)", "Hold It Like This"),
        ("Night Drive [Club Bounce] (Export 3)", "Night Drive"),
        ("Night Drive (Dungeon Master Remix)", "Night Drive (Dungeon Master Remix)"),
        ("Night Drive (feat. Nova)", "Night Drive (feat. Nova)"),
        ("Night Drive (Remastered)", "Night Drive (Remastered)"),
        ("(Master 2)", "(Master 2)"),
        ("Nova – Night Drive", "Nova - Night Drive"),
        ("Nova_-_Night_Drive_174bpm", "Nova - Night Drive"),
        ("Night Drive MASTER 24bit 44.1", "Night Drive"),
        ("Night Drive (Master) 48kHz 174 BPM", "Night Drive"),
        ("01 - Nova - Night Drive", "Nova - Night Drive"),
        ("03_night_drive", "night drive"),
        ("12. Night Drive", "Night Drive"),
        ("07 Night Drive", "Night Drive"),
        ("99 Problems", "99 Problems"),
        ("24 - 7", "24 - 7"),
        ("174", "174"),
        ("Night-Drive", "Night-Drive"),
        ("Nova - Night Drive MASTER 2", "Nova - Night Drive"),  # the same words without a bracket around them
        ("Nova - Night Drive - MIXDOWN 4", "Nova - Night Drive"),
        ("Night Drive_PREMASTER_-6dB", "Night Drive"),
        ("Night Drive bounce 3", "Night Drive"),
        ("Night Drive final master-2 copy", "Night Drive"),
        ("Night Drive WIP", "Night Drive"),
        ("Night Bounce", "Night Bounce"),
        ("Carbon Copy", "Carbon Copy"),
        ("Hold It Like This 2", "Hold It Like This 2"),
    ],
)
def test_studio_words_stay_out_of_the_posts(file, name):
    assert song_name(file) == name


def test_made_up_words_of_older_versions_go_away(app):
    song = app.add_song()
    app.ok("PATCH", f"/api/songs/{song['id']}", {"title": "Night Bus (ABC Master 2)"})
    free, typed, sent = app.videos(3, song)
    old = {p: {"title": "x", "caption": "for the ones who never sit down"} for p in ("instagram", "tiktok", "youtube", "facebook")}
    store = app.engine.store
    for video in (free, typed, sent):
        store.update("videos", video, captions=old, edited=["tiktok"] if video == typed else [])
    app.approve([sent], ["tiktok"], tiktok=TIKTOK)
    store.set_setting("_plain_words", False)
    for _ in range(2):
        app.restart()
        assert app.ok("GET", "/api/state")["songs"][0]["title"] == "Night Bus"
        captions = {v: app.video(v)["captions"] for v in (free, typed, sent)}
        assert "never sit" not in str(captions[free]) and captions[typed]["tiktok"] == captions[sent]["tiktok"] == old["tiktok"]
        assert "never sit" not in str(captions[typed]["instagram"])


def test_uploads_land_in_the_right_folder(app):
    app.ok("POST", "/api/songs", files={"file": ("../../../evil.wav", b"RIFFx")})
    app.ok("POST", "/api/songs", files={"file": ("evil.wav", b"RIFFy")})
    assert sorted(f.name for f in (app.parts.home / "Songs").iterdir()) == ["evil 2.wav", "evil.wav"]


def test_nudges_that_arrive_together_add_up(app):
    song, path = app.add_song(), "/api/songs/{}/beat"
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: app.ok("POST", path.format(song["id"]), {"nudge": 0.25}), range(16)))
    assert app.song(song["id"])["analysis"]["first_downbeat"] == 4.0
    assert app.ok("POST", path.format(song["id"]), {"confirm": True})["confirmed"] is True
    assert app.ok("POST", path.format(song["id"]), {"bpm": 87})["confirmed"] is False  # something moved: listen again
    assert "between 40" in app.no("POST", path.format(song["id"]), {"bpm": 9000})
    for bad in ({"nudge": "x"}, {"nudge": True}, {}):
        app.no("POST", path.format(song["id"]), bad)


def test_a_line_that_was_dragged_is_exact_and_can_be_undone(app):
    song = app.add_song()
    send = lambda body: app.ok("POST", f"/api/songs/{song['id']}/beat", body)["analysis"]["first_downbeat"]
    was = song["analysis"]["first_downbeat"] if song["analysis"] else app.song(song["id"])["analysis"]["first_downbeat"]
    assert send({"downbeat": 1.3}) == 1 and send({"downbeat": 1.3, "exact": True}) == 1.3
    assert send({"undo": True}) == 1 and send({"undo": True}) == was


def test_clips(app):
    added = app.ok(
        "POST", "/api/clips", files=[("files", ("a.mp4", b"1")), ("files", ("b.mp4", b"broken")), ("files", ("c.mp4", b"3"))]
    )
    assert added["added"] == 2 and added["problems"] == [{"name": "b.mp4", "why": "b.mp4 was not added. It may be damaged."}]
    assert app.no("POST", "/api/clips", files=[("files", ("b.mp4", b"broken"))]) == "b.mp4 was not added. It may be damaged."
    clips = app.ok("GET", "/api/clips")
    assert [c["name"] for c in clips] == ["a.mp4", "c.mp4"] and "path" not in clips[0]
    assert app.http.get(clips[0]["thumb"]).status_code == 200
    assert app.http.get(f"/api/clips/{clips[0]['id']}/file", headers={"Range": "bytes=0-0"}).status_code == 206
    (app.parts.home / "Clips" / "odd.bad").write_text("x")  # dropped in with Finder
    until(lambda: app.state()["clips"]["problems"])
    alert = next(a for a in app.state()["alerts"] if a["id"].startswith("clips"))
    assert "odd.bad" in alert["text"] and alert["action"]["view"] == "make"
    app.ok("DELETE", f"/api/clips/{clips[0]['id']}")
    assert app.state()["clips"]["count"] == 1
    assert "not in your Clips folder" in app.no("DELETE", f"/api/clips/{clips[0]['id']}", status=404)


def test_added_clips_are_known_at_once(app):
    """Also when the folder is being read at that moment, by a look that began before the clip was there."""
    until(lambda: app.engine._clips_read)
    scan, looking, go_on = app.parts.scan, threading.Event(), threading.Event()

    def slow():
        found = scan()
        looking.set()
        go_on.wait(5)
        return found

    clips = sys.modules["postman.clips"]
    clips.scan = slow
    app.engine._wake["look"].set()
    assert looking.wait(5)
    added = app.ok("POST", "/api/clips", files=[("files", ("new.mp4", b"new"))])["clips"][0]
    assert added in app.ok("GET", "/api/clips")
    clips.scan = scan
    go_on.set()
    for _ in range(20):
        assert added in app.ok("GET", "/api/clips")
        time.sleep(0.01)
    app.ok("DELETE", f"/api/clips/{added['id']}")
    assert added not in app.ok("GET", "/api/clips")


def test_big_uploads_stream(app):
    """200 MB in and the program does not hold it in memory: the staging file grows while the body is still coming."""
    size, block, seen = 200, b"v" * (1 << 20), []

    def body():
        yield b'--x\r\nContent-Disposition: form-data; name="files"; filename="big.mp4"\r\n\r\n'
        for i in range(size):
            yield block
            if i == size // 2:
                seen.append(sum(f.stat().st_size for f in app.engine.uploads.iterdir()))
        yield b"\r\n--x--\r\n"

    answer = app.http.post("/api/clips", content=body(), headers={"content-type": "multipart/form-data; boundary=x"})
    assert answer.json()["added"] == 1
    assert (app.parts.home / "Clips" / "big.mp4").stat().st_size == size << 20
    assert seen[0] > 20 << 20


# ---------------------------------------------------------------- making videos


def test_a_month_of_videos(app):
    song = app.add_song()
    app.ok("PATCH", f"/api/songs/{song['id']}", {"hashtags": ["dnb"]})
    ids = app.videos(30, song, hooks=["my own words", "more of mine"])
    videos = [app.video(i) for i in ids]
    assert {v["status"] for v in videos} == {"ready"} and {v["progress"] for v in videos} == {1.0}
    assert [v["hook"] for v in videos] == ["my own words", "more of mine"] * 15  # theirs take turns, nothing is made up
    assert videos[3]["captions"]["tiktok"]["caption"] == "Someone - Night Bus\n\n#dnb"
    assert videos[3]["captions"]["youtube"]["title"] == "more of mine | Someone - Night Bus"
    assert all(p["hook"]["text"] != "from the planner" for p in app.parts.rendered)
    names = sorted(f.name for f in (app.parts.home / "Videos").iterdir())
    assert len(names) == 30 and names[0] == "Someone - Night Bus 01.mp4"  # finished files only
    assert app.http.get(f"/api/videos/{ids[0]}/file", headers={"Range": "bytes=0-9"}).status_code == 206
    assert painted(app.http.get(f"/api/videos/{ids[0]}/thumb").content, app.plan(ids[0]), 12)  # just after the drop
    assert {app.video(i)["hook"] for i in app.videos(5, song)} == {""}  # nothing typed, nothing on the video
    typed = [app.video(i)["hook"] for i in app.videos(2, song, hooks=["my own words", "newer words"])]
    assert typed == ["newer words", "my own words"]  # what the person typed is used, even a second time


def test_batches_that_cannot_work_say_why(app):
    song = app.add_song()
    ask = lambda **k: app.no("POST", "/api/batches", {"song_id": song["id"], "count": 1, "mode": "folder", **k})
    assert "Clips folder is empty" in ask()
    app.add_clips()
    for count in (0, 31, True, "7", 2.0, None):
        assert "between 1 and 30" in ask(count=count)
    assert "Calm, Follow the track or Busy" in ask(pace="wild")
    assert "do not know that transition" in ask(transitions=["star wipe"])
    assert "Pick at least one clip" in ask(mode="pick", clip_ids=["gone"])
    assert "where the clips come from" in ask(mode="magic")
    app.parts.secrets.pop("pixabay")
    assert "Pixabay key" in ask(mode="stock")
    app.no("POST", "/api/batches", {"song_id": "nope", "count": 1, "mode": "folder"}, status=404)


def test_stock_clips_come_first(app):
    gate = threading.Event()
    fetch, app.parts.render_gate = app.parts.fetch, gate
    video = app.videos(2, mode="mix", stock_term="laser", wait=False)[0]
    until(lambda: app.video(video)["status"] == "rendering")
    assert app.parts.fetches == [(["laser"], 6)] and fetch
    plan = app.engine.store.get("videos", video)["plan"]
    assert {s["clip_id"] for s in plan["segments"]} == {"clip0", "clip1", "clip2", "pix1"}
    gate.set()
    until(lambda: app.video(video)["status"] == "ready")
    assert app.state()["clips"]["count"] == 3  # "from my folder" does not use the stock clip, so it does not count it


def test_a_new_video_has_its_words_while_others_are_still_waiting(app):
    # One gate for the first video and one for all others. Not swapped on the way: the first might wait at the new one.
    first, others = threading.Event(), threading.Event()
    app.parts.render_gate = types.SimpleNamespace(wait=lambda s: (others if app.parts.rendered else first).wait(s),
                                                  set=lambda: (first.set(), others.set()))
    ids = app.videos(3, wait=False)
    until(lambda: app.video(ids[0])["status"] == "rendering")
    new = app.videos(1, hooks=["typed on the first page"], wait=False)[0]
    first.set()  # the second one never gets done
    until(lambda: app.video(ids[1])["status"] == "rendering")
    video = app.video(new)
    assert (video["status"], video["hook"]) == ("queued", "typed on the first page") and video["captions"]["tiktok"]["caption"]


def test_the_words_are_there_while_the_clips_are_still_coming_in(app):
    """Three videos with stock clips: the editor opened with empty boxes, and the words came minutes later or never."""
    app.parts.fetch_gate = gate = threading.Event()
    ids = app.videos(3, mode="stock", stock_term="anger, fire", hooks=["one", "two", "three"], wait=False)
    seen = [app.video(i) for i in ids]
    assert [v["hook"] for v in seen] == ["one", "two", "three"] and not any(v["planned"] for v in seen)
    assert all(v["captions"][p]["caption"] for v in seen for p in ("tiktok", "instagram", "youtube", "facebook"))
    assert seen[1]["captions"]["youtube"]["title"].startswith("two | ") and seen[1]["captions"]["youtube"]["tags"]
    until(lambda: app.parts.fetches)
    assert app.parts.fetches[0][0][:2] == ["anger", "fire"]  # two searches, not one for all of it
    # What is typed now counts, also when the cuts were nearly chosen.
    app.ok("PATCH", f"/api/videos/{ids[0]}", {"hook": "typed while waiting"})
    app.ok("PATCH", f"/api/videos/{ids[1]}", {"captions": {"all": {"caption": "my own caption"}}, "same": True})
    assert app.video(ids[0])["hook"] == "typed while waiting"
    gate.set()
    until(lambda: all(app.video(i)["status"] == "ready" for i in ids), 15)
    assert [app.plan(i)["hook"]["text"] for i in ids] == ["typed while waiting", "two", "three"]
    assert app.video(ids[0])["captions"]["youtube"]["title"].startswith("typed while waiting | ")
    assert app.video(ids[1])["captions"]["tiktok"]["caption"] == "my own caption" and app.video(ids[1])["planned"]


def test_a_video_that_did_not_work_keeps_its_words(app):
    app.parts.fetch_error = PlainError("Pixabay is having problems right now.")
    video = app.videos(1, mode="stock", hooks=["still here"])[0]
    assert (app.video(video)["status"], app.video(video)["hook"]) == ("failed", "still here")
    app.ok("PATCH", f"/api/videos/{video}", {"hook": "another line"})
    app.parts.fetch_error = None
    app.ok("POST", f"/api/videos/{video}/remix")
    until(lambda: app.video(video)["status"] == "ready")
    assert app.plan(video)["hook"]["text"] == "another line"


def test_pixabay_trouble(app):
    app.parts.fetch_note = "Pixabay only had 1 usable clip for that search."
    app.videos(1, mode="stock")
    assert app.parts.fetch_note in [a["text"] for a in app.state()["alerts"]]
    app.parts.fetch_error = PlainError("Pixabay is having problems right now.")
    failed = app.video(app.videos(1, mode="stock")[0])
    assert failed["status"] == "failed" and failed["error"] == "Pixabay is having problems right now."
    mixed = app.video(app.videos(1, mode="mix")[0])  # their own clips carry it, and the screen says so
    assert mixed["status"] == "ready"
    assert any("only use your own clips" in a["text"] for a in app.state()["alerts"])


@pytest.mark.parametrize("deaf", [False, True])
def test_new_words_make_the_video_again(app, deaf):
    app.parts.render_gate = gate = threading.Event()
    app.parts.deaf = deaf
    video = app.videos(1, wait=False)[0]
    until(lambda: app.video(video)["status"] == "rendering")
    app.ok("PATCH", f"/api/videos/{video}", {"captions": {"tiktok": {"title": "", "caption": "mine"}}})
    app.ok("PATCH", f"/api/videos/{video}", {"hook": "new words"})  # while the old version is being made
    if not deaf:
        until(lambda: app.video(video)["progress"] == 0.4 and app.video(video)["status"] == "rendering")
        time.sleep(0.05)
    gate.set()
    until(lambda: app.video(video)["status"] == "ready")
    assert json.loads(app.http.get(f"/api/videos/{video}/file").text)["hook"]["text"] == "new words"
    captions = app.video(video)["captions"]
    assert captions["tiktok"]["caption"] == "mine" and captions["youtube"]["title"].startswith("new words | ")
    assert "100 characters" in app.no("PATCH", f"/api/videos/{video}", {"captions": {"youtube": {"title": "x" * 101}}})
    before = app.engine.store.get("videos", video)
    app.ok("POST", f"/api/videos/{video}/remix")
    until(lambda: app.video(video)["status"] == "ready")
    after = app.engine.store.get("videos", video)
    assert before["plan"]["segments"] != after["plan"]["segments"]
    assert (after["hook"], after["path"], after["rev"]) == ("new words", before["path"], before["rev"] + 1)
    app.ok("PATCH", f"/api/videos/{video}", {"hook": ""})  # no words at all is fine too
    app.ok("POST", f"/api/videos/{video}/remix")
    until(lambda: app.video(video)["status"] == "ready")
    assert app.video(video)["hook"] == ""


def test_a_render_that_breaks(app):
    video = app.video(app.videos(1, hooks=["break it"])[0])
    assert video["status"] == "failed" and "New version" in video["error"] and "trace" not in video["error"]
    assert not list((app.parts.home / "Videos").iterdir())
    assert "could not be made" in app.no(
        "POST", "/api/approve", {"video_ids": [video["id"]], "platforms": ["youtube"], "when": "now", **GO}
    )


def test_deleting_while_it_is_being_made(app):
    app.parts.render_gate = gate = threading.Event()
    first, second = app.videos(2, wait=False)
    until(lambda: app.video(first)["status"] == "rendering")
    song = app.state()["songs"][0]["id"]
    assert "still being made" in app.no("DELETE", f"/api/songs/{song}", status=409)
    assert "still being made" in app.no("DELETE", "/api/clips/clip0", status=409)
    app.ok("DELETE", f"/api/videos/{first}")
    until(lambda: app.video(second)["status"] == "rendering")
    gate.set()
    until(lambda: app.video(second)["status"] == "ready")
    assert [v["id"] for v in app.state()["videos"]] == [second]
    assert len(list((app.parts.home / "Videos").iterdir())) == 1


def test_a_restart_carries_on_making(app):
    app.parts.render_gate = threading.Event()
    ids = app.videos(3, wait=False)
    until(lambda: app.video(ids[0])["status"] == "rendering")
    app.close()
    app.parts.render_gate.set()
    app.open()
    until(lambda: {app.video(i)["status"] for i in ids} == {"ready"})


# ---------------------------------------------------------------- approving


def test_approval_needs_everything(app):
    video = app.videos()[0]
    good = {"video_ids": [video], "platforms": ["instagram", "tiktok"], "when": "now", "tiktok": TIKTOK, **GO}
    refuse = lambda **k: app.no("POST", "/api/approve", {**good, **k})
    for not_yes in (False, None, "true", 1):
        assert "Watch the videos first" in refuse(previewed=not_yes)
        assert "Tick the box" in refuse(consent=not_yes)
    assert "who can see your videos on TikTok" in refuse(tiktok={})
    assert "who can see your videos on TikTok" in refuse(tiktok=None)
    assert "paid promotion" in refuse(tiktok={"privacy": "SELF_ONLY", "commercial": "brand_content"})
    assert "at least one place" in refuse(platforms=[]) and "at least one place" in refuse(platforms=["myspace"])
    assert "at least one video" in refuse(video_ids=[])
    assert "Choose Right now" in refuse(when="later")
    assert "start date" in refuse(when="schedule") and "start date" in refuse(when="schedule", start_date="soon", time="9")
    app.world.checks["tiktok"] = {"ok": False, "name": "", "detail": "TikTok is not connected yet."}
    app.engine.check_connections()
    assert "TikTok is not connected yet. Open Connections" in refuse()
    app.parts.render_gate = threading.Event()
    app.ok("POST", f"/api/videos/{video}/remix")
    assert "still being made" in refuse(platforms=["instagram"])
    assert app.state()["posts"] == [] and not app.world.sent


def test_post_now(app):
    video = app.videos()[0]
    posts = app.approve(
        [video], ["instagram", "tiktok", "youtube"], tiktok={**TIKTOK, "allow_comment": True, "allow_duet": "yes"}
    )
    for post in posts:
        assert app.wait_post(post["id"], "posted")["url"].startswith("https://")
    sent = {o.platform: o for o in app.world.sent}
    options = sent["tiktok"].options
    assert options["privacy"] == "PUBLIC_TO_EVERYONE" and options["previewed"] is options["consent"] is True
    assert (options["allow_comment"], options["allow_duet"], options["allow_stitch"]) == (True, False, False)
    assert sent["youtube"].title == app.video(video)["captions"]["youtube"]["title"] and sent["youtube"].when is None
    assert "already has a post on Instagram" in app.no(
        "POST", "/api/approve", {"video_ids": [video], "platforms": ["instagram"], "when": "now", **GO}, status=409
    )
    assert "already on" in app.no("PATCH", f"/api/videos/{video}", {"hook": "too late"}, status=409)
    assert "already on" in app.no("POST", f"/api/videos/{video}/remix", status=409)


def test_double_click_posts_once(app):
    videos, start = app.videos(3), threading.Barrier(6)

    def click(_):
        start.wait()
        return app.http.post(
            "/api/approve", json={"video_ids": videos, "platforms": ["instagram", "youtube"], "when": "now", **GO}
        )

    with ThreadPoolExecutor(6) as pool:
        answers = sorted(a.status_code for a in pool.map(click, range(6)))
    assert answers == [200, 409, 409, 409, 409, 409]
    until(lambda: {p["status"] for p in app.state()["posts"]} == {"posted"})
    assert len(app.world.made) == 6 and set(app.world.made.values()) == {1}


def test_the_database_refuses_a_second_live_post(tmp_path):
    store = Store(tmp_path / "x.db")
    add = lambda n, status: store.insert("posts", id=n, video_id="v", platform="tiktok", status=status, cancel=False)
    add("1", "approved")
    with pytest.raises(Exception, match="UNIQUE"):
        add("2", "approved")
    store.update("posts", "1", status="failed")
    add("2", "approved")
    with pytest.raises(Exception, match="UNIQUE"):
        store.update("posts", "1", status="approved")
    with pytest.raises(ZeroDivisionError), store.tx():  # all or nothing, also when nested
        store.update("posts", "2", status="posted")
        with store.tx():
            store.set_setting("a", 1)
        1 / 0  # noqa: B018
    assert store.get("posts", "2")["status"] == "approved" and store.setting("a") is None
    store._db.execute("ALTER TABLE posts DROP COLUMN next_try")  # a database from an older version
    store.close()
    assert Store(tmp_path / "x.db").get("posts", "2")["next_try"] is None


def test_too_many_in_a_day(app):
    videos = app.videos(16)
    ask = {"video_ids": videos, "platforms": ["tiktok"], "when": "now", "tiktok": TIKTOK, **GO}
    assert "at most 15" in app.no("POST", "/api/approve", ask)
    assert len(app.approve(videos[:15], ["tiktok"], tiktok=TIKTOK)) == 15
    assert "at most 15" in app.no("POST", "/api/approve", {**ask, "video_ids": videos[15:]})
    t = datetime(2027, 1, 1, tzinfo=UTC)
    assert busiest_day([t + timedelta(hours=8 * i) for i in range(10)]) == 3 and busiest_day([]) == 0


# ---------------------------------------------------------------- the editor


def edit(app, video, **change):
    return app.ok("POST", f"/api/videos/{video}/edit", change)


def seen(app, video):
    return app.ok("GET", f"/api/videos/{video}/edit")


def shown(app, video, state="ready"):
    """Waits for the preview, like the screen does."""
    until(lambda: seen(app, video)["state"] == state, what=f"a preview that is {state}, now {seen(app, video)}")
    return seen(app, video)


def ready(app, *videos):
    until(lambda: all(app.video(v)["status"] == "ready" for v in videos), what="making it")
    return app.video(videos[0])


def played(app, path):
    return json.loads(app.http.get(path).text)


def test_nothing_changes_until_save(app):
    (video,) = app.videos(1, hooks=["one"])
    before, file = app.plan(video), app.http.get(f"/api/videos/{video}/file").content
    view = seen(app, video)
    assert (view["n"], view["changed"], view["state"], view["can_undo"], view["progress"]) == (0, False, "same", False, 1)
    assert view["segments"][0]["clip_seconds"] == 5.0 and view["cover"] == "corner" and view["has_art"] is False

    first = edit(app, video, pace="hard")
    assert (first["n"] > 0, first["changed"], first["can_undo"], first["pace"]) == (True, True, True, "hard")
    second = edit(app, video, hook={"text": " two ", "style": "white_box"}, junk=1)
    assert second["n"] > first["n"] and second["pace"] == "hard" and second["hook"]["text"] == "two"
    assert app.parts.replanned[-1]["change"] == {"hook": {"text": "two", "style": "white_box"}}
    assert app.parts.replanned[-1]["seed"] != app.parts.replanned[-2]["seed"]  # "Other clip" twice is two other clips
    done = shown(app, video)
    assert done["n"] == second["n"] and done["progress"] == 1
    path = f"/api/videos/{video}/edit/file"
    assert played(app, path)["hook"]["text"] == played(app, f"{path}?n={done['n']}")["hook"]["text"] == "two"
    assert app.http.get(path, headers={"Range": "bytes=0-9"}).status_code == 206
    assert played(app, f"{path}?n=0")["hook"]["text"] == "one"
    assert "not ready yet" in app.no("GET", f"{path}?n=999", status=404)
    # The video itself is as it was, everywhere.
    assert app.plan(video) == before and app.http.get(f"/api/videos/{video}/file").content == file
    assert (app.video(video)["rev"], app.video(video)["hook"], app.video(video)["unsaved"]) == (1, "one", True)

    assert app.ok("DELETE", f"/api/videos/{video}/edit") == {"ok": True}
    assert (seen(app, video)["n"], seen(app, video)["pace"], app.video(video)["unsaved"]) == (0, "auto", False)
    assert app.ok("POST", f"/api/videos/{video}/edit/save")["rev"] == 1  # nothing to save is not a new version

    edit(app, video, bars=16, hook={"text": "three"})
    saved = app.ok("POST", f"/api/videos/{video}/edit/save")
    assert (saved["rev"], saved["hook"], saved["bars"], saved["duration"], saved["unsaved"]) == (2, "three", 16, 22, False)
    assert saved["captions"]["youtube"]["title"].startswith("three | ")
    ready(app, video)
    assert played(app, f"/api/videos/{video}/file")["bars"] == 16 and seen(app, video)["n"] == 0
    assert not list((app.engine.trying).iterdir())  # the previews are gone
    assert "Something" not in app.no("POST", f"/api/videos/{video}/edit", {})


def test_undo(app):
    (video,) = app.videos(1)
    for pace in ("hard", "calm"):
        edit(app, video, pace=pace)
        shown(app, video)
    made = len(app.parts.previewed)
    back = edit(app, video, undo=True)
    assert (back["pace"], back["state"], back["can_undo"]) == ("hard", "ready", True)  # there at once
    assert len(app.parts.previewed) == made and played(app, f"/api/videos/{video}/edit/file")["pace"] == "hard"
    back = edit(app, video, undo=True)
    assert (back["pace"], back["n"], back["changed"], back["state"]) == ("auto", 0, False, "same")
    assert "nothing to take back" in app.no("POST", f"/api/videos/{video}/edit", {"undo": True}, status=409)
    for i in range(engine_module.READY_TO_SHOW + 3):  # the oldest previews are thrown away, and made again when needed
        edit(app, video, start_bar=i)
        shown(app, video)
    assert len(list(app.engine.trying.glob("*.mp4"))) == engine_module.READY_TO_SHOW
    for i in reversed(range(engine_module.READY_TO_SHOW + 2)):
        assert edit(app, video, undo=True)["start_bar"] == i
        shown(app, video)


def test_a_newer_change_stops_the_older_preview(app):
    (video,) = app.videos(1)
    app.parts.preview_gate = gate = threading.Event()
    edit(app, video, pace="hard")
    until(lambda: app.parts.begun[-1][0] == "preview" and seen(app, video)["progress"] == 0.4)
    edit(app, video, pace="calm")
    until(lambda: [p["pace"] for kind, p in app.parts.begun if kind == "preview"] == ["hard", "calm"])
    gate.set()
    shown(app, video)
    assert [p["pace"] for p in app.parts.previewed] == ["calm"]
    app.parts.preview_gate = None
    assert edit(app, video, undo=True)["state"] in ("making", "ready")  # it was never finished, so it is made now
    assert shown(app, video)["pace"] == "hard" and played(app, f"/api/videos/{video}/edit/file")["pace"] == "hard"


def test_opening_the_editor_reads_the_clips_early(app):
    (video,) = app.videos(1)
    kinds = lambda: [kind for kind, _ in app.parts.begun]
    seen(app, video)
    until(lambda: kinds().count("clips") == 1)
    seen(app, video)
    time.sleep(0.1)
    assert kinds().count("clips") == 1  # once is enough, however often the screen asks
    (other,) = app.videos(1, app.state()["songs"][0])
    app.parts.warm_gate = threading.Event()  # never opens
    seen(app, other)
    until(lambda: kinds().count("clips") == 2)
    edit(app, other, pace="hard")  # somebody waits for this one now
    shown(app, other)
    assert app.parts.previewed[-1]["pace"] == "hard"


def test_the_preview_goes_before_the_batch(app):
    (video,) = app.videos(1)
    app.parts.render_gate = gate = threading.Event()
    app.parts.preview_gate = preview = threading.Event()
    (other,) = app.videos(1, app.state()["songs"][0], wait=False)
    until(lambda: app.video(other)["status"] == "rendering" and app.video(other)["progress"] == 0.4)
    edit(app, video, pace="hard")
    until(lambda: app.parts.begun[-1][0] == "preview")
    gate.set()  # nothing holds the batch up any more, except the preview
    time.sleep(0.2)
    assert app.video(other)["status"] == "rendering" and seen(app, video)["state"] == "making"
    preview.set()
    shown(app, video)
    ready(app, other)
    assert [kind for kind, _ in app.parts.begun] == ["video", "video", "preview"]  # it went on, and did not start again


def test_save_while_a_preview_runs(app):
    (video,) = app.videos(1)
    app.parts.preview_gate = threading.Event()  # never opens
    edit(app, video, pace="hard")
    until(lambda: app.parts.begun[-1][0] == "preview")
    path = f"/api/videos/{video}/edit/save"
    with ThreadPoolExecutor(4) as pool:  # an impatient person
        revs = {v["rev"] for v in pool.map(lambda _: app.ok("POST", path), range(4))}
    assert revs == {2} and ready(app, video)["rev"] == 2 and app.plan(video)["pace"] == "hard"
    assert not app.parts.previewed and seen(app, video)["state"] == "same"


def test_save_while_the_first_version_is_being_made(app):
    app.parts.render_gate = gate = threading.Event()
    (video,) = app.videos(1, wait=False)
    until(lambda: app.video(video)["status"] == "rendering")
    edit(app, video, pace="hard")
    shown(app, video)
    app.ok("POST", f"/api/videos/{video}/edit/save")
    until(lambda: [kind for kind, _ in app.parts.begun] == ["video", "preview", "video"], what="starting again")
    gate.set()
    assert ready(app, video)["rev"] == 2 and [p["pace"] for p in app.parts.rendered] == ["hard"]


def test_what_is_not_saved_is_not_posted(app):
    (video,) = app.videos(1, hooks=["one"])
    edit(app, video, hook={"text": "two"})
    ask = {"video_ids": [video], "platforms": ["instagram"], "when": "now", **GO}
    refused = app.no("POST", "/api/approve", ask, status=409)
    assert "“one” has changes that are not saved yet" in refused and "Undo" in refused
    edit(app, video, undo=True)
    (post,) = app.approve([video], ["instagram"])
    app.wait_post(post["id"], "posted")
    for change in ({"pace": "hard"}, {"undo": True}):
        assert "already on Instagram" in app.no("POST", f"/api/videos/{video}/edit", change, status=409)
    assert seen(app, video)["n"] == 0  # looking is always allowed


def test_trying_again_after_a_change(app):
    """What was approved is what goes out, also the tags and the cover."""
    (video,) = app.videos(1)
    app.world.trouble += [PublishError("The file arrived damaged.")] * 3
    for path, change in (("", {"captions": {"youtube": {"tags": ["other"]}}}), ("/cover", {"kind": "frame", "frame": 99})):
        (post,) = app.approve([video], ["youtube"])
        app.wait_post(post["id"], "failed")
        app.ok("PUT" if path else "PATCH", f"/api/videos/{video}{path}", change)
        assert "an older version of the video or its words" in app.no("POST", f"/api/posts/{post['id']}/retry", status=409)
        app.ok("POST", f"/api/posts/{post['id']}/cancel")
    (post,) = app.approve([video], ["youtube"])
    app.wait_post(post["id"], "failed")
    app.ok("POST", f"/api/posts/{post['id']}/retry")
    app.wait_post(post["id"], "posted")
    assert app.world.sent[-1].options["tags"] == ["other"] and app.world.sent[-1].options["cover"]["ms"] == 3316


def test_no_editing_while_it_is_on_the_calendar(app):
    (video,) = app.videos(1)
    app.world.trouble.append(PublishError("The file arrived damaged."))
    (post,) = app.approve([video], ["facebook"])
    app.wait_post(post["id"], "failed")
    edit(app, video, pace="hard")  # free again
    assert "not saved yet" in app.no("POST", f"/api/posts/{post['id']}/retry", status=409)
    app.ok("DELETE", f"/api/videos/{video}/edit")
    app.world.hold["upload"] = go_on = threading.Event()
    app.ok("POST", f"/api/posts/{post['id']}/retry")
    assert app.world.reached["upload"].wait(5)
    for method, path, body in (("POST", "/edit", {"pace": "hard"}), ("PUT", "/cover", {"kind": "frame", "frame": 5}),
                               ("PATCH", "", {"hook": "x"}), ("POST", "/remix", {})):
        assert "on its way to Facebook. Cancel that post first" in app.no(method, f"/api/videos/{video}{path}", body, status=409)
    go_on.set()
    app.wait_post(post["id"], "posted")


def test_an_edit_and_an_approval_at_the_same_moment(app):
    """Either the change comes first and the approval is refused, or the other way round. Never both."""
    for video in app.videos(12):
        together, answers = threading.Barrier(2), {}

        def press(name, path, body):
            together.wait()
            answers[name] = app.http.post(path, json=body).status_code

        both = [threading.Thread(target=press, args=args) for args in (
            ("edit", f"/api/videos/{video}/edit", {"pace": "hard"}),
            ("post", "/api/approve", {"video_ids": [video], "platforms": ["instagram"], "when": "now", **GO}))]
        [t.start() for t in both]
        [t.join() for t in both]
        assert sorted(answers.values()) == [200, 409], answers
        assert app.video(video)["unsaved"] is (answers["edit"] == 200)


def test_a_change_or_a_new_cover_in_the_middle_of_an_approval(app, monkeypatch):
    """Between the first look at the videos and the moment the posts are written down."""
    (video,) = app.videos(1)
    ask, connected = {"video_ids": [video], "platforms": ["instagram"], "when": "now", **GO}, app.engine._must_be_connected
    cover_made, slip = app.engine._picture_cover, [lambda: edit(app, video, pace="hard")]
    monkeypatch.setattr(app.engine, "_must_be_connected", lambda *a, **kw: (slip.pop()() if slip else None, connected(*a, **kw)))
    assert "not saved yet" in app.no("POST", "/api/approve", ask, status=409)
    app.ok("DELETE", f"/api/videos/{video}/edit")

    def late(video_id):
        made = cover_made(video_id)
        monkeypatch.setattr(app.engine, "_picture_cover", cover_made)
        app.engine.store.update("videos", video, cover={"kind": "frame", "frame": 200})
        return made

    monkeypatch.setattr(app.engine, "_picture_cover", late)
    assert "was changed just now. Press the button again" in app.no("POST", "/api/approve", ask, status=409)
    assert not app.state()["posts"] and "last_post" not in app.state()["settings"]
    (post,) = app.approve([video], ["instagram"])
    app.wait_post(post["id"], "posted")
    assert painted(Path(app.world.sent[-1].options["cover"]["path"]).read_bytes(), app.plan(video), 200)


def test_a_draft_ends_with_its_video(app):
    one, two = app.videos(2)
    app.parts.preview_gate = gate = threading.Event()
    edit(app, one, pace="hard")
    until(lambda: app.parts.begun[-1][0] == "preview")
    app.ok("POST", f"/api/videos/{one}/remix")
    ready(app, one)
    assert (seen(app, one)["n"], seen(app, one)["pace"], app.video(one)["unsaved"]) == (0, "auto", False)
    edit(app, two, pace="hard")
    until(lambda: len([1 for kind, _ in app.parts.begun if kind == "preview"]) == 2)
    app.ok("DELETE", f"/api/videos/{two}")
    for method, path in (("GET", "/edit"), ("GET", "/edit/file"), ("POST", "/edit"), ("POST", "/edit/save"), ("GET", "/cover"),
                         ("GET", "/frame/3"), ("DELETE", "/edit")):
        assert "not here any more" in app.no(method, f"/api/videos/{two}{path}", {} if method == "POST" else None, status=404)
    gate.set()
    until(lambda: not app.engine._preview_first.is_set())
    assert not app.engine._drafts and not list(app.engine.trying.glob("*.mp4"))


def test_closing_the_program_loses_no_change(app):
    (video,) = app.videos(1)
    edit(app, video, pace="hard")
    app.parts.preview_gate = threading.Event()
    edit(app, video, grade="mono")
    until(lambda: app.parts.begun[-1][1]["grade"] == "mono")
    app.close()
    app.parts.preview_gate = None
    app.open()
    back = shown(app, video)
    assert (back["pace"], back["grade"], back["changed"], app.video(video)["unsaved"]) == ("hard", "mono", True, True)
    assert app.video(video)["status"] == "ready" and app.plan(video)["pace"] == "auto"
    assert played(app, f"/api/videos/{video}/edit/file")["grade"] == "mono"
    assert edit(app, video, undo=True)["changed"] is False
    app.restart()
    assert seen(app, video)["n"] == 0


def test_two_windows(app):
    (video,) = app.videos(1)
    with ThreadPoolExecutor(2) as pool:  # neither change gets lost
        list(pool.map(lambda c: edit(app, video, **c), ({"pace": "hard"}, {"grade": "mono"})))
    now = seen(app, video)
    assert (now["pace"], now["grade"]) == ("hard", "mono")
    # One that says what it was looking at does not hit the picture that sits there by now.
    late = app.no("POST", f"/api/videos/{video}/edit", {"segment": 0, "clip_id": "clip1", "n": 0}, status=409)
    assert "another window" in late and seen(app, video)["n"] == now["n"]
    assert edit(app, video, segment=0, clip_id="clip1", n=now["n"])["segments"][0]["clip_id"] == "clip1"
    # A page from before a restart does not know the number of any change made after it.
    app.restart()
    assert edit(app, video, pace="calm")["n"] > now["n"] + 1 and edit(app, video, undo=True)["pace"] == "hard"
    # New words from somewhere else go on top of what is open here, and both are saved.
    assert app.ok("PATCH", f"/api/videos/{video}", {"hook": "from the other window"})["unsaved"] is False
    ready(app, video)
    plan = app.plan(video)
    assert (plan["pace"], plan["grade"], plan["hook"]["text"]) == ("hard", "mono", "from the other window")
    assert plan["segments"][0]["clip_id"] == "clip1"


def test_changes_that_do_not_work(app):
    (video,) = app.videos(1)
    ask = lambda **change: app.no("POST", f"/api/videos/{video}/edit", change)
    assert ask(flow="impossible") == "This part of the song is too short for that. Choose another one."
    assert ask(segment=99, src_start=1) == "That did not work. Try something else, or press Undo."
    assert "not in your Clips folder" in ask(segment=0, clip_id="gone")
    assert ask(what=1) == "There is nothing to change there."
    assert seen(app, video)["n"] == 0 and app.video(video)["unsaved"] is False

    edit(app, video, hook={"text": "break it"})
    broken = shown(app, video, "failed")
    assert broken["error"] == "This change did not work." and broken["can_undo"]
    assert app.no("POST", f"/api/videos/{video}/edit/save", status=409).endswith("Press Undo to take back the last change.")
    assert edit(app, video, undo=True)["state"] == "same"
    assert app.no("GET", f"/api/videos/{video}/frame/soon", status=404)


def test_the_editor_gets_the_right_clips(app):
    song = app.add_song()
    app.add_clips(5)
    (video,) = app.videos(1, song, mode="pick", clip_ids=["clip1", "clip2"])
    edit(app, video, clips="other")
    assert set(app.parts.replanned[-1]["clips"]) == {"clip1", "clip2"}
    assert edit(app, video, segment=0, clip_id="clip4")["segments"][0]["clip_id"] == "clip4"  # any clip, when asked for
    edit(app, video, segment=1, clip="other")
    assert set(app.parts.replanned[-1]["clips"]) == {"clip1", "clip2", "clip4"}
    assert "still being made" in app.no("DELETE", "/api/clips/clip4", status=409)  # the change needs it
    app.ok("DELETE", f"/api/videos/{video}/edit")
    app.ok("DELETE", "/api/clips/clip4")
    file = io.BytesIO()
    Image.new("RGB", (40, 40)).save(file, "PNG")
    app.ok("POST", f"/api/songs/{song['id']}/cover", files={"file": ("cover.png", file.getvalue())})
    assert edit(app, video, cover="endcard")["has_art"] is True  # artwork that came after the video was made
    assert Path(app.engine._top(video).plan["cover_path"]).exists()
    app.ok("DELETE", f"/api/songs/{song['id']}")
    assert "song was deleted" in app.no("POST", f"/api/videos/{video}/edit", {"pace": "hard"}, status=409)


# ---------------------------------------------------------------- the cover of the post


def cover(app, video, path="cover"):
    answer = app.http.get(f"/api/videos/{video}/{path}")
    assert answer.status_code == 200 and answer.headers["content-type"] == "image/jpeg", answer.text
    return answer.content


def colour_png(colour, size=(300, 300)):
    file = io.BytesIO()
    Image.new("RGB", size, colour).save(file, "PNG")
    return file.getvalue()


def middle(jpg):
    with Image.open(io.BytesIO(jpg)) as seen:
        return seen.convert("RGB").getpixel((seen.width // 2, seen.height // 2))


def close_to(colour):
    return lambda jpg: all(abs(a - b) < 8 for a, b in zip(middle(jpg), colour))


def test_choosing_a_cover(app):
    song = app.add_song()
    (video,) = app.videos(1, song)
    plan, path = app.plan(video), f"/api/videos/{video}/cover"
    until(lambda: app.video(video)["picture"])
    first = app.video(video)
    assert first["cover"] == {"kind": "frame", "frame": 12}  # just after the drop, as it always was
    assert painted(cover(app, video), plan, 12) and painted(cover(app, video, "thumb"), plan, 12)
    assert Image.open(io.BytesIO(cover(app, video))).size == (1080, 1920)
    small = Image.open(io.BytesIO(cover(app, video, "frame/200")))
    assert small.size == (360, 640) and painted(cover(app, video, "frame/200"), plan, 200)
    assert painted(cover(app, video, "frame/99999"), plan, 329)  # the last one there is

    chosen = app.ok("PUT", path, {"kind": "frame", "frame": 90})
    assert chosen["cover"] == {"kind": "frame", "frame": 90} and chosen["picture"] != first["picture"] and chosen["rev"] == 1
    assert painted(cover(app, video), plan, 90) and painted(cover(app, video, "thumb"), plan, 90)

    assert "no cover art yet" in app.no("PUT", path, {"kind": "art"})
    app.ok("POST", f"/api/songs/{song['id']}/cover", files={"file": ("cover.png", colour_png("red"))})
    assert app.ok("PUT", path, {"kind": "art"})["cover"] == {"kind": "art"}
    assert close_to((254, 0, 0))(cover(app, video)) and close_to((254, 0, 0))(cover(app, video, "thumb"))
    app.ok("POST", f"/api/songs/{song['id']}/cover", files={"file": ("cover.png", colour_png("blue"))})
    until(lambda: close_to((0, 0, 254))(cover(app, video, "thumb")), what="the new artwork on the cover")

    own = app.ok("POST", path, files={"file": ("me.png", colour_png("lime"))})
    assert own["cover"] == {"kind": "picture"} and close_to((0, 254, 0))(cover(app, video))
    assert "Use a JPG or PNG" in app.no("POST", path, files={"file": ("me.png", b"not a picture")})
    assert "Choose a picture" in app.no("POST", path, files={"other": ("me.png", b"x")})
    app.ok("DELETE", f"/api/songs/{song['id']}")
    assert close_to((0, 254, 0))(cover(app, video))
    for bad in ({}, {"kind": "frame"}, {"kind": "frame", "frame": -1}, {"kind": "frame", "frame": True}, {"kind": "video"}):
        assert "Choose a moment" in app.no("PUT", path, bad)
    folder = app.engine.paths.thumbs_dir()
    assert len(list(folder.glob(f"cover-{video}-*"))) == 1  # the others are gone
    app.ok("DELETE", f"/api/videos/{video}")
    assert not list(folder.glob("cover-*")) and app.http.get(f"/api/videos/{video}/thumb").status_code == 200


def test_the_cover_follows_the_video(app):
    (video,) = app.videos(1)
    app.ok("PUT", f"/api/videos/{video}/cover", {"kind": "frame", "frame": 300})
    edit(app, video, bars=4, hook={"text": "new"})  # shorter now: 165 frames
    draft = app.engine._top(video).plan
    assert painted(cover(app, video), draft, 164) and painted(cover(app, video, "frame/20"), draft, 20)  # what is on the screen
    assert painted(cover(app, video, "thumb"), app.plan(video), 300)
    assert app.video(video)["cover"] == {"kind": "frame", "frame": 164}  # the slider stands where the picture is from
    app.ok("POST", f"/api/videos/{video}/edit/save")
    assert ready(app, video)["cover"]["frame"] == 164
    until(lambda: painted(cover(app, video, "thumb"), app.plan(video), 164))
    app.ok("POST", f"/api/videos/{video}/remix")  # other pictures, so that moment means nothing any more
    assert ready(app, video)["cover"] == {"kind": "frame", "frame": 12}
    until(lambda: painted(cover(app, video), app.plan(video), 12))
    app.ok("POST", f"/api/videos/{video}/cover", files={"file": ("me.png", colour_png("lime"))})
    app.ok("PATCH", f"/api/videos/{video}", {"hook": "new words, same cover"})
    assert ready(app, video)["cover"] == {"kind": "picture"}
    until(lambda: app.video(video)["picture"])
    assert close_to((0, 254, 0))(cover(app, video, "thumb")) and close_to((0, 254, 0))(cover(app, video))


def test_a_moment_out_of_a_preview_that_is_thrown_away(app, monkeypatch):
    """The page asks for ten pictures at once, and somebody presses Undo or New version meanwhile."""
    (video,) = app.videos(1)
    edit(app, video, pace="hard")
    shown(app, video)
    draft = app.engine._top(video)
    first, cut = app.engine.frame_picture(video, 20), app.parts.thumbnail

    def gone(path, *more, **how):
        Path(path).unlink()
        return cut(path, *more, **how)

    with monkeypatch.context() as patched:
        patched.setattr(sys.modules["postman.ff"], "thumbnail", gone)
        assert painted(cover(app, video, "frame/40"), draft.plan, 40)
    edit(app, video, pace="calm")
    shown(app, video)
    cover(app, video, "frame/40")
    assert painted(first.read_bytes(), draft.plan, 20)  # that one may just be on its way to the page
    os.utime(first, (1, 1))
    cover(app, video, "frame/41")
    assert not first.exists()


def test_asking_for_the_cover_while_the_video_is_made_again(app):
    """Not one broken picture on the way, and at the end the one of the last version."""
    (video,) = app.videos(1)
    done, wrong = threading.Event(), []

    def look():
        while not done.is_set():
            for path in ("cover", "thumb", "frame/12"):
                answer = app.http.get(f"/api/videos/{video}/{path}")
                try:
                    Image.open(io.BytesIO(answer.content)).load()
                except Exception:
                    wrong.append((path, answer.status_code, answer.content[:200]))

    lookers = [threading.Thread(target=look) for _ in range(3)]
    [t.start() for t in lookers]
    try:
        for i in range(8):
            app.ok("PATCH", f"/api/videos/{video}", {"hook": f"words {i}"})
            app.ok("PUT", f"/api/videos/{video}/cover", {"kind": "frame", "frame": 20 + i})
            if i % 3 == 0:
                ready(app, video)
        ready(app, video)
    finally:
        done.set()
        [t.join() for t in lookers]
    assert not wrong
    until(lambda: painted(cover(app, video, "thumb"), app.plan(video), 27))
    assert painted(cover(app, video), app.plan(video), 27) and app.plan(video)["hook"]["text"] == "words 7"


def test_the_approved_cover_goes_out(app):
    first, second, third = app.videos(3)
    app.ok("PUT", f"/api/videos/{first}/cover", {"kind": "frame", "frame": 90})
    app.ok("POST", f"/api/videos/{second}/cover", files={"file": ("me.png", colour_png("lime"))})
    for post in app.approve([first, second], ["instagram", "youtube"]):
        app.wait_post(post["id"], "posted")
    sent = {(Path(o.video_path).name[-6:-4], o.platform): o.options for o in app.world.sent}
    options = sent["01", "instagram"]["cover"]
    assert (options["kind"], options["ms"]) == ("frame", 3016)  # the middle of frame 90
    approved = Path(options["path"]).read_bytes()
    assert painted(approved, app.plan(first), 90) and sent["02", "youtube"]["cover"].keys() == {"kind", "path"}
    assert sent["01", "youtube"]["tags"] == app.video(first)["captions"]["youtube"]["tags"]
    assert "tags" not in sent["01", "instagram"]
    # Another one for the places that are still to come leaves that file alone.
    app.ok("PUT", f"/api/videos/{first}/cover", {"kind": "frame", "frame": 150})
    assert Path(options["path"]).read_bytes() == approved and painted(cover(app, first), app.plan(first), 150)
    # No cover is no reason not to post.
    app.parts.no_pictures = True
    app.engine.store.update("videos", third, pictured=None)
    for file in app.engine.paths.thumbs_dir().glob(f"cover-{third}-*"):
        file.unlink()
    (post,) = app.approve([third], ["instagram"])
    app.wait_post(post["id"], "posted")
    assert "cover" not in app.world.sent[-1].options
    assert "Try another moment" in app.no("PUT", f"/api/videos/{third}/cover", {"kind": "frame", "frame": 7}, status=409)


def test_a_cover_that_goes_there_later(app, monkeypatch):
    """YouTube takes the picture only when it is done with the video. Looking is what sends it, so that comes soon."""
    (video,) = app.videos(1)
    looked, read = [], Publisher.read

    def slow_with_covers(self, key):
        looked.append(key)
        found = read(self, key)
        found.extra["cover_waits"] = len(looked) < 3
        return found

    monkeypatch.setattr(Publisher, "read", slow_with_covers)
    day = (date.today() + timedelta(days=9)).isoformat()
    (post,) = app.approve([video], ["youtube"], when="schedule", start_date=day, time="18:00")
    app.wait_post(post["id"], "scheduled")
    for _ in range(4):
        app.engine._check_posts(False)
    assert len(looked) == 3  # and then its time is far away again


# ---------------------------------------------------------------- the words of a post


def test_one_caption_for_all_places(app):
    song = app.add_song()
    app.ok("PATCH", f"/api/songs/{song['id']}", {"link": "https://example.com/bus", "hashtags": ["dnb", "Nova"]})
    first, second = app.videos(2, song)
    path = f"/api/videos/{first}"
    texts = lambda video: {p: w["caption"] for p, w in app.video(video)["captions"].items()}
    assert app.state()["settings"]["same_caption"] is True and set(texts(first).values()) == {"Someone - Night Bus\n\n#dnb #Nova"}
    app.ok("PATCH", path, {"captions": {"all": {"caption": "mine"}, "youtube": {"title": "My title"}}, "same": True})
    assert set(texts(first).values()) == {"mine"} and app.video(first)["captions"]["youtube"]["title"] == "My title"
    assert "Instagram takes up to 2200 characters. This one has 2201." in app.no(
        "PATCH", path, {"captions": {"all": {"caption": "x" * 2199 + "\U0001f525"}}, "same": True})
    assert set(texts(first).values()) == {"mine"}  # all or nothing

    # What is approved keeps its words, the others can still change.
    (post,) = app.approve([first], ["tiktok"], tiktok=TIKTOK)
    app.wait_post(post["id"], "posted")
    app.ok("PATCH", path, {"captions": {"all": {"caption": "later"}}, "same": True})
    assert texts(first) == {"instagram": "later", "tiktok": "mine", "youtube": "later", "facebook": "later"}
    assert "already has a post on TikTok" in app.no("PATCH", path, {"captions": {"tiktok": {"caption": "x"}}}, status=409)

    # Each place its own: then Facebook gets the link again, where nobody typed anything. The screen sends all it shows.
    all_of_it = {p: {"caption": text} for p, text in texts(second).items()} | {"instagram": {"caption": "only here"}}
    app.ok("PATCH", f"/api/videos/{second}", {"captions": all_of_it, "same": False})
    now = texts(second)
    assert now["instagram"] == "only here" and "https://example.com/bus" in now["facebook"] and "http" not in now["tiktok"]
    assert app.state()["settings"]["same_caption"] is False
    assert "https://example.com/bus" in texts(app.videos(1, song)[0])["facebook"]  # remembered
    assert "do not know that platform" in app.no("PATCH", path, {"captions": {"myspace": {"caption": "x"}}})


def test_a_caption_for_the_next_videos_too(app):
    song = app.add_song()
    (first,) = app.videos(1, song)
    typed = "Night Bus by Someone is out now\n\n#drumandbass #dnb"
    app.ok("PATCH", f"/api/videos/{first}", {"captions": {"all": {"caption": typed}}, "same": True, "keep": True})
    assert app.song(song["id"])["caption"] == "{song} by {artist} is out now\n\n{hashtags}"
    assert app.video(app.videos(1, song)[0])["captions"]["tiktok"]["caption"] == typed
    other = app.add_song("Nova - Long Way Home.wav")
    app.ok("PATCH", f"/api/songs/{other['id']}", {"hashtags": ["bass"]})
    (video,) = app.videos(1, other)
    assert app.video(video)["captions"]["facebook"]["caption"] == "Long Way Home by Nova is out now\n\n#bass"
    app.ok("PATCH", f"/api/videos/{video}", {"captions": {"all": {"caption": "just this once"}}, "same": True})
    assert "is out now" in app.video(app.videos(1, other)[0])["captions"]["tiktok"]["caption"]
    # Back to the plain one, by typing it or by emptying both places where it is kept.
    plain = "Someone - Night Bus\n\n#drumandbass #dnb"
    app.ok("PATCH", f"/api/videos/{first}", {"captions": {"all": {"caption": plain}}, "keep": True})
    assert app.song(song["id"])["caption"] == app.state()["settings"]["caption"] == ""
    assert app.video(app.videos(1, song)[0])["captions"]["tiktok"]["caption"] == plain
    app.ok("PATCH", f"/api/songs/{other['id']}", {"caption": ""})
    app.ok("PUT", "/api/settings", {"caption": " "})
    assert app.video(app.videos(1, other)[0])["captions"]["tiktok"]["caption"] == "Nova - Long Way Home\n\n#bass"


def test_youtube_tags(app):
    song = app.add_song()
    (first,) = app.videos(1, song)
    path, tags = f"/api/videos/{first}", app.video(first)["captions"]["youtube"]["tags"]
    assert tags[:4] == ["Someone", "Night Bus", "Someone Night Bus", "drum and bass"]
    typed = [t for t in tags if t != "dnb"] + ["liquid", "neuro <funk>"]
    app.ok("PATCH", path, {"captions": {"youtube": {"tags": typed}}, "keep": True})
    typed[-1] = "neuro funk"
    assert app.video(first)["captions"]["youtube"]["tags"] == typed
    assert app.state()["settings"]["tags"] == ["liquid", "neuro funk"]  # what follows from the song is not theirs
    (second,) = app.videos(1, song)
    assert app.video(second)["captions"]["youtube"]["tags"][:3] == ["liquid", "neuro funk", "Someone"]
    # Typed tags stay when the title and the caption follow the song.
    app.ok("PATCH", f"/api/songs/{song['id']}", {"title": "Day Bus"})
    now = app.video(first)["captions"]["youtube"]
    assert now["tags"] == typed and now["title"] == "Someone - Day Bus" and now["caption"].startswith("Someone - Day Bus")
    assert "Day Bus" in app.video(second)["captions"]["youtube"]["tags"]
    assert "up to 100 characters" in app.no("PATCH", path, {"captions": {"youtube": {"tags": ["x" * 101]}}})
    too_many = app.no("PATCH", path, {"captions": {"youtube": {"tags": [f"{i:03d}{'y' * 90}" for i in range(6)]}}})
    assert "up to 500 characters of tags, and these have 563" in too_many
    app.ok("PATCH", path, {"captions": {"youtube": {"tags": []}}})  # none is fine
    assert app.video(first)["captions"]["youtube"]["tags"] == []


def test_new_songs_start_with_the_hashtags_of_the_last_one(app):
    one, two = app.add_song(), app.add_song("Nova - Two.wav")
    assert one["hashtags"] == two["hashtags"] == []
    app.ok("PATCH", f"/api/songs/{two['id']}", {"hashtags": ["two"]})
    app.ok("PATCH", f"/api/songs/{one['id']}", {"hashtags": ["one"]})
    assert app.add_song("Nova - Three.wav")["hashtags"] == ["one"]
    app.ok("PATCH", f"/api/songs/{one['id']}", {"hashtags": []})
    assert app.add_song("Nova - Four.wav")["hashtags"] == []


# ---------------------------------------------------------------- what the program remembers


def test_the_next_post_starts_like_the_last_one(app):
    app.world.checks["tiktok"]["account"] = "acc-1"
    app.engine.check_connections()
    one, two, three = app.videos(3)
    assert "last_post" not in app.state()["settings"]
    ask = {"video_ids": [one], "platforms": ["tiktok"], "when": "now", "tiktok": {}, **GO}
    app.no("POST", "/api/approve", ask)
    assert "last_post" not in app.state()["settings"]  # only one that worked
    app.approve([one], ["tiktok"], tiktok={"privacy": "SELF_ONLY", "allow_comment": True})
    answers = {"account": "acc-1", "privacy": "SELF_ONLY", "allow_comment": True, "allow_duet": False, "allow_stitch": False,
               "commercial": "none"}
    assert app.state()["settings"]["last_post"] == {"platforms": ["tiktok"], "when": "now", "tiktok": answers}
    assert app.state()["connections"]["tiktok"]["account"] == "acc-1"
    day = (date.today() + timedelta(days=3)).isoformat()
    app.approve([two, three], ["youtube", "instagram"], when="schedule", start_date=day, time="19:30", vary=True,
                cadence={"youtube": "every2"})
    assert app.state()["settings"]["last_post"] == {
        "platforms": ["instagram", "youtube"], "when": "schedule", "tiktok": answers, "time": "19:30", "vary": True,
        "cadence": {"instagram": "daily", "youtube": "every2"}}
    app.restart()
    assert app.state()["settings"]["last_post"]["time"] == "19:30"


def test_who_posted_before_1_1_does_not_start_over(app):
    app.world.checks["tiktok"]["account"] = "acc-1"
    app.engine.check_connections()
    answers = {"privacy": "SELF_ONLY", "allow_comment": True, "allow_duet": False, "allow_stitch": False, "commercial": "none"}
    app.approve(app.videos(1), ["tiktok", "youtube"], tiktok=answers)
    app.engine.store.set_setting("last_post", None)  # 1.0.x did not write that down
    again = app.state()["settings"]
    assert not again.get("last_post")
    app.restart()
    last = app.state()["settings"]["last_post"]
    assert last["platforms"] == ["tiktok", "youtube"] and last["when"] == "now"
    assert {k: last["tiktok"][k] for k in answers} == answers and last["tiktok"]["account"] == "acc-1"


def test_the_look_is_remembered_and_the_last_videos_count(app):
    song = app.add_song()
    everything = list(engine_module.TRANSITIONS)
    assert app.state()["settings"]["look"] == {"pace": "auto", "transitions": everything}
    (first,) = app.videos(1, song, pace="calm", transitions=["fade", "whip"])
    asked = app.parts.asked[-1]
    assert (asked["pace"], asked["transitions"], asked["before"]) == ("calm", ["cut", "whip", "fade"], [])
    assert app.state()["settings"]["look"] == {"pace": "calm", "transitions": ["cut", "whip", "fade"]}
    (second,) = app.videos(1, song)  # nothing said: like the last time
    assert app.parts.asked[-1]["pace"] == "calm"
    facts = lambda video: {"start": 11.0, "bars": 8, "flow": app.plan(video)["flow"], "main": [], "style": "outline", "layout": "corner",
                           "grade": "none"}
    before = [facts(second), facts(first)]
    app.ok("DELETE", f"/api/videos/{first}")  # seen, so it still counts
    app.videos(1, song)
    assert app.parts.asked[-1]["before"] == before
    old = facts(second)
    app.ok("POST", f"/api/videos/{second}/remix")
    ready(app, second)
    assert app.parts.asked[-1]["before"][0] == old  # above all it has to differ from what it was
    app.videos(14, song)
    app.videos(1, song)
    assert len(app.parts.asked[-1]["before"]) == 12 and app.parts.asked[-1]["pace"] == "calm"
    assert "Calm, Follow the track or Busy" in app.no("PUT", "/api/settings", {"look": {"pace": "warp"}})


# ---------------------------------------------------------------- the same for the others


def test_use_this_for_all(app):
    song = app.add_song()
    app.ok("POST", f"/api/songs/{song['id']}/cover", files={"file": ("cover.png", colour_png("red"))})
    one, two, three, sent = app.videos(4, song, hooks=["line a", "line b", "line c", "line d"])
    (post,) = app.approve([sent], ["youtube"])
    app.wait_post(post["id"], "posted")
    share = lambda what: app.ok("POST", f"/api/videos/{one}/share", {"video_ids": [one, two, three, sent, "gone"], "what": what})
    made = len(app.parts.rendered)

    app.ok("PATCH", f"/api/videos/{one}", {"captions": {"all": {"caption": "mine"}, "youtube": {
        "title": "line a - Night Bus, out now", "tags": ["liquid"]}}, "same": True})
    before = app.video(sent)
    assert share(["caption"]) == {"changed": 2, "making": 0, "left": 1}
    words = app.video(three)["captions"]
    assert {w["caption"] for w in words.values()} == {"mine"} and words["youtube"]["tags"] == ["liquid"]
    assert words["youtube"]["title"] == "line c - Night Bus, out now"  # its own line in the same place
    assert app.video(sent) == before

    # What is open in the editor is what the person sees, so that goes, and nothing open elsewhere is lost.
    edit(app, one, hook={"text": "same words", "style": "white_box", "pos": "bottom", "until": "drop"}, grade="mono", pace="calm")
    edit(app, two, start_bar=33)
    assert share(["words"]) == {"changed": 2, "making": 2, "left": 1}
    ready(app, two, three)
    assert {app.video(v)["hook"] for v in (two, three)} == {"same words"} and app.plan(two)["start_bar"] == 33
    assert app.plan(three)["hook"] == {"text": "same words", "style": "white_box", "pos": "bottom", "until": "drop"}
    assert app.video(three)["captions"]["youtube"]["title"] == "line c - Night Bus, out now"  # typed is typed
    assert (app.plan(three)["grade"], app.plan(one)["hook"]["text"], app.video(two)["unsaved"]) == ("none", "line a", False)
    assert share(["words"]) == {"changed": 0, "making": 0, "left": 1}  # they have them already
    assert edit(app, one, hook={"until": "drop", "size": 3})["hook"] == app.plan(three)["hook"]  # no idea what a size is
    edit(app, one, undo=True)
    assert share(["look"])["making"] == 2
    ready(app, two, three)
    assert {(app.plan(v)["grade"], app.plan(v)["pace"]) for v in (two, three)} == {("mono", "calm")}
    assert len(app.parts.rendered) >= made + 4

    edit(app, one, hook={"until": "end"})  # only how long they stay is another one
    assert share(["words"])["making"] == 2
    ready(app, two, three)
    assert {app.plan(v)["hook"]["until"] for v in (two, three)} == {"end"}

    app.ok("DELETE", f"/api/videos/{one}/edit")
    share(["caption"])
    assert app.video(three)["captions"]["youtube"]["title"] == "same words - Night Bus, out now"
    app.ok("POST", f"/api/videos/{one}/cover", files={"file": ("me.png", colour_png("lime"))})
    assert share(["cover"]) == {"changed": 2, "making": 0, "left": 1}
    assert close_to((0, 254, 0))(cover(app, two)) and close_to((0, 254, 0))(cover(app, three, "thumb"))
    app.ok("PUT", f"/api/videos/{one}/cover", {"kind": "frame", "frame": 200})
    share(["cover"])
    assert app.video(two)["cover"] == {"kind": "frame", "frame": 12}  # frame 200 of another video says nothing here
    app.ok("PUT", f"/api/videos/{two}/cover", {"kind": "frame", "frame": 77})
    assert share(["cover"])["changed"] == 0 and app.video(two)["cover"]["frame"] == 77
    app.ok("PUT", f"/api/videos/{one}/cover", {"kind": "art"})
    assert share(["cover"])["changed"] == 2 and app.video(three)["cover"] == {"kind": "art"}
    for bad in ([], ["everything"], None):
        assert "what the other videos should get" in app.no("POST", f"/api/videos/{one}/share", {"video_ids": [two], "what": bad})


# ---------------------------------------------------------------- songs and videos from before


def test_songs_from_before_are_heard_again(app):
    song = app.add_song()
    assert app.song(song["id"])["analysis"]["busy"] == [0.2, 0.9] and "pulse" not in app.song(song["id"])["analysis"]
    old = {k: v for k, v in app.parts.analysis().items() if k != "pulse"}
    app.engine.store.update("songs", song["id"], analysis=old)
    assert app.song(song["id"])["analysis"]["busy"] == []
    listening, go_on, listen = threading.Event(), threading.Event(), app.parts.listen_again

    def slow(path, analysis):
        listening.set()
        go_on.wait(5)
        return listen(path, analysis)

    app.parts.listen_again = slow
    app.engine._wake["listen"].set()
    assert listening.wait(5)
    app.ok("POST", f"/api/songs/{song['id']}/beat", {"nudge": 0.25})  # meanwhile the person works on it
    go_on.set()
    until(lambda: app.song(song["id"])["analysis"]["busy"] == [0.3, 0.4])
    assert app.song(song["id"])["analysis"]["first_downbeat"] == 0.25 and len(app.parts.heard_again) == 1


def test_a_song_that_cannot_be_heard_again_still_works(app):
    song = app.add_song()
    app.engine.store.update("songs", song["id"], analysis={k: v for k, v in app.parts.analysis().items() if k != "pulse"})

    def broken(path, analysis):
        app.parts.heard_again.append(path)
        raise PlainError("no")

    app.parts.listen_again = broken
    (video,) = app.videos(1, song)
    edit(app, video, pace="hard")
    app.engine._wake["listen"].set()
    time.sleep(0.1)
    assert app.video(video)["status"] == "ready" and len(app.parts.heard_again) == 1  # tried once


OLD_TABLES = """
CREATE TABLE songs (id TEXT PRIMARY KEY, title TEXT, artist TEXT, link TEXT, hashtags TEXT, status TEXT, error TEXT, audio TEXT,
    playback TEXT, cover TEXT, analysis TEXT, confirmed INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0, created TEXT);
CREATE TABLE batches (id TEXT PRIMARY KEY, song_id TEXT, request TEXT, seed INTEGER, created TEXT);
CREATE TABLE videos (id TEXT PRIMARY KEY, song_id TEXT, batch_id TEXT, n INTEGER, status TEXT, error TEXT, hook TEXT, captions TEXT,
    edited TEXT, plan TEXT, seed INTEGER, rev INTEGER, path TEXT, thumb TEXT, duration REAL, bars INTEGER, kind TEXT,
    deleted INTEGER NOT NULL DEFAULT 0, created TEXT);
CREATE TABLE posts (id TEXT PRIMARY KEY, video_id TEXT, platform TEXT, route TEXT, status TEXT, at TEXT, title TEXT, caption TEXT,
    options TEXT, idem_key TEXT, resume TEXT, remote_id TEXT, url TEXT, detail TEXT, extra TEXT, tries INTEGER, next_try TEXT,
    cancel INTEGER NOT NULL DEFAULT 0, uploaded TEXT, seq INTEGER, created TEXT);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE events (id INTEGER PRIMARY KEY, at TEXT, kind TEXT, ref TEXT, text TEXT);
"""


def old_database(parts, tmp_path):
    """What 1.0.2 leaves behind: one song, three videos (free, with typed YouTube words, on the calendar), one still queued."""
    audio, clip = parts.home / "Songs" / "bus.wav", parts.home / "Clips" / "clip0.mp4"
    audio.write_bytes(b"RIFF")
    clip.write_bytes(b"video")
    now = "2026-12-20T10:00:00.000Z"
    analysis = {k: v for k, v in Parts.analysis().items() if k != "pulse"}
    plan = {"song_path": str(audio), "cover_path": None, "fps": 30, "width": 1080, "height": 1920, "start": 11.0, "frames": 330,
            "bpm": 174.0, "bars": 8, "kind": "drop", "drop_frame": 100,
            "segments": [{"clip_id": "clip0", "path": str(clip), "src_start": 0.5, "frames": 330, "zoom": 1.0}],
            "hook": {"text": "one", "style": "outline", "pos": "top"}, "cover": {"layout": "none", "from_frame": 0},
            "grade": "warm", "flash": True}
    text = "Nova - Night Bus\n\n#dnb"
    words = {p: {"title": "one | Nova - Night Bus" if p == "youtube" else "", "caption": text} for p in engine_module.PLATFORMS}
    words["facebook"]["caption"] = "Nova - Night Bus\n\nhttps://example.com/bus\n\n#dnb"
    typed = {**words, "youtube": {"title": "My own title", "caption": "My own words"}}
    db = sqlite3.connect(tmp_path / "data" / "postman.db")
    db.executescript(OLD_TABLES)
    add = lambda table, *values: db.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(values))})", [
        json.dumps(v) if isinstance(v, dict | list) else v for v in values])
    add("songs", "s", "Night Bus", "Nova", "https://example.com/bus", ["dnb"], "ready", None, str(audio), None, None, analysis,
        1, 0, now)
    add("batches", "b", "s", {"mode": "folder", "clip_ids": [], "stock_term": "", "hooks": ["one"]}, 5, now)
    for n, (name, status, captions, edited) in enumerate((
            ("free", "ready", words, []), ("typed", "ready", typed, ["youtube"]), ("sent", "ready", words, []),
            ("half", "rendering", words, []), ("new", "queued", {}, [])), 1):
        path = parts.home / "Videos" / f"{name}.mp4"
        if status == "ready":
            path.write_text(json.dumps(plan))
            (tmp_path / "data" / "thumbs" / f"video-{name}.jpg").write_bytes(b"old")
        add("videos", name, "s", "b", n, status, None, None if name == "new" else "one", captions, edited,
            None if name == "new" else plan, 5, 1, str(path) if status == "ready" else None,
            str(tmp_path / "data" / "thumbs" / f"video-{name}.jpg") if status == "ready" else None, 11.0, 8, "drop", 0, now)
    options = {"duration": 11.0, "rev": 1, "account": None}
    add("posts", "p", "sent", "instagram", "zernio", "approved", "2099-01-01T10:00:00.000Z", "", text, options, "p-1", {}, None,
        None, None, {}, 0, None, 0, None, 0, now)
    add("posts", "q", "sent", "youtube", "direct", "failed", None, "one | Nova - Night Bus", text, options, "q-1", {}, None, None,
        "No.", {}, 1, None, 0, None, 1, now)
    db.execute("INSERT INTO settings VALUES ('_plain_words', 'true')")
    db.commit()
    db.close()
    return plan, words


def test_a_database_from_1_0_2(parts, start, tmp_path):
    plan, words = old_database(parts, tmp_path)
    app = start()
    until(lambda: app.video("half")["status"] == app.video("new")["status"] == "ready", what="carrying on")
    assert app.post("p")["status"] == "scheduled"
    (went,) = [o for o in app.world.sent if o.idem_key == "p-1"]  # exactly what was approved then: no cover, no tags
    assert (went.caption, went.options) == (words["instagram"]["caption"], {"duration": 11.0, "rev": 1, "account": None})
    assert parts.asked[-1]["pace"] == "auto" and parts.asked[-1]["transitions"] == list(engine_module.TRANSITIONS)
    before = {"start": 11.0, "bars": 8, "flow": None, "main": [], "style": "outline", "layout": "none", "grade": "warm"}
    assert parts.asked[-1]["before"] == [before] * 4
    until(lambda: app.song("s")["analysis"]["busy"] == [0.3, 0.4], what="listening again")
    assert app.song("s")["caption"] == "" and app.song("s")["confirmed"] is True

    # Words: nothing that was there changed, YouTube got its tags.
    now = app.video("free")["captions"]
    assert {p: {**now[p], "tags": 0} for p in now} == {p: {**words[p], "tags": 0} for p in words}
    assert now["youtube"]["tags"][:2] == ["Nova", "Night Bus"]
    app.ok("PATCH", "/api/songs/s", {"title": "Day Bus"})
    assert app.video("typed")["captions"]["youtube"] | {"tags": 0} == {"title": "My own title", "caption": "My own words", "tags": 0}
    assert app.video("typed")["captions"]["tiktok"]["caption"].startswith("Nova - Day Bus")
    assert app.video("sent")["captions"]["instagram"] == words["instagram"]

    # The videos: they play, get a cover, can be posted, edited and made again.
    assert played(app, "/api/videos/free/file") == plan and app.plan("free") == plan
    until(lambda: app.video("free")["picture"], what="a cover for the old video")
    assert painted(cover(app, "free", "thumb"), plan, 112)
    assert app.video("free")["cover"] == {"kind": "frame", "frame": 112} and painted(cover(app, "free"), plan, 112)
    assert seen(app, "free")["n"] == 0 and edit(app, "free", grade="cold")["grade"] == "cold"
    app.ok("POST", "/api/videos/free/edit/save")
    ready(app, "free")
    assert app.plan("free")["grade"] == "cold" and app.plan("free")["flash"] is True
    app.ok("POST", "/api/posts/q/retry")
    app.wait_post("q", "posted")
    (post,) = app.approve(["typed"], ["youtube"])
    app.wait_post(post["id"], "posted")
    assert app.world.sent[-1].title == "My own title" and app.world.sent[-1].options["cover"]["kind"] == "frame"
    app.ok("POST", "/api/videos/half/remix")
    ready(app, "half")
    assert app.add_song("Nova - Next.wav")["hashtags"] == ["dnb"]
    app.restart()
    assert app.video("typed")["captions"]["youtube"]["title"] == "My own title"


def test_a_youtube_title_typed_in_1_0_1_stays(parts, start, tmp_path):
    old_database(parts, tmp_path)
    with sqlite3.connect(tmp_path / "data" / "postman.db") as db:
        db.execute("DELETE FROM settings WHERE key = '_plain_words'")  # 1.0.2 was never opened
        db.execute("UPDATE songs SET title = 'Night Bus (ABC Master 2)'")
    app = start()
    for _ in range(2):
        words = app.video("typed")["captions"]["youtube"]
        assert (words["title"], words["caption"]) == ("My own title", "My own words")
        assert words["tags"][:2] == ["Nova", "Night Bus"]
        app.restart()


def test_a_change_left_open_does_not_lock_a_video_that_1_0_2_posted(app):
    (video,) = app.videos(1)
    posts = app.approve([video], ["youtube", "instagram"])
    for post in posts:
        app.wait_post(post["id"], "posted")
    # As it is after an unsaved change, a day with 1.0.2 where it was posted, and the update.
    store = app.engine.store
    store.update("videos", video, draft={**app.plan(video), "grade": "mono"})
    store.update("posts", posts[1]["id"], status="failed")
    app.restart()
    assert app.video(video)["unsaved"] is False and seen(app, video)["grade"] == app.plan(video)["grade"] != "mono"
    app.ok("POST", f"/api/posts/{posts[1]['id']}/retry")
    app.wait_post(posts[1]["id"], "posted")


# ---------------------------------------------------------------- the calendar


def times(
    count,
    platforms=("instagram",),
    cadence=None,
    start="2027-01-10",
    at="18:00",
    vary=False,
    tz=NEW_YORK,
    now="2027-01-09T12:00:00-05:00",
    seed=1,
):
    return plan_times(
        count,
        platforms,
        cadence or {},
        date.fromisoformat(start),
        clock_time.fromisoformat(at),
        vary,
        tz,
        datetime.fromisoformat(now).astimezone(UTC),
        random.Random(seed),
    )


@pytest.mark.parametrize("start, offsets", [("2027-03-12", [-5, -5, -4, -4]), ("2027-11-05", [-4, -4, -5, -5])])
def test_the_clock_on_the_wall_wins_when_the_clocks_change(start, offsets):
    out = [t.astimezone(NEW_YORK) for _, _, t in times(4, start=start, now=f"{start}T01:00:00-04:00")]
    assert [t.hour for t in out] == [18] * 4
    assert [t.utcoffset().total_seconds() / 3600 for t in out] == offsets


def test_an_hour_that_does_not_exist_and_one_that_comes_twice():
    gap = times(1, start="2027-03-14", at="02:30", now="2027-03-13T12:00:00-05:00")[0][2]
    assert gap.astimezone(NEW_YORK).strftime("%d %H:%M") == "14 03:30"
    twice = times(1, start="2027-11-07", at="01:30", now="2027-11-06T12:00:00-04:00")[0][2]
    assert iso(twice).startswith("2027-11-07T05:30")  # the first of the two


def test_cadence_skips_videos_and_not_days():
    out = times(7, ("instagram", "tiktok", "youtube"), {"tiktok": "every2", "youtube": "every3"})
    of = lambda p: [i for i, platform, _ in out if platform == p]
    assert of("instagram") == list(range(7)) and of("tiktok") == [0, 2, 4, 6] and of("youtube") == [0, 3, 6]
    for i, _, t in out:
        assert t.astimezone(NEW_YORK).day == 10 + i


@pytest.mark.parametrize("seed", range(5))
def test_vary_stays_close_and_never_in_the_past(seed):
    exact = times(28, ("instagram", "facebook"))
    varied = times(28, ("instagram", "facebook"), vary=True, seed=seed)
    apart = [abs((a[2] - b[2]).total_seconds()) / 60 for a, b in zip(exact, varied, strict=True)]
    assert 10 < max(apart) <= 20 and len({round(a) for a in apart}) > 10
    now = datetime.fromisoformat("2027-01-10T17:55:00-05:00")
    for platform, notice in (("instagram", 0), ("facebook", 15)):
        at = "18:00" if platform == "instagram" else "18:12"
        for _, _, t in times(1, (platform,), at=at, now=now.isoformat(), vary=True, seed=seed):
            assert t >= now + timedelta(minutes=notice)
    late = times(1, at="23:50", vary=True, seed=seed)[0][2].astimezone(NEW_YORK)
    assert late.day == 10  # the day on the calendar is the day that was picked


def test_times_a_platform_does_not_take():
    with pytest.raises(Refused, match="already gone by"):
        times(1, start="2027-01-09", at="11:00")
    with pytest.raises(Refused, match="15 minutes"):
        times(1, ("facebook",), start="2027-01-09", at="12:10")
    assert times(1, start="2027-01-09", at="12:10")
    assert len(times(28, ("facebook",), start="2027-01-10")) == 28  # a month fits
    assert len(times(28, ("facebook",), start="2027-01-15")) == 23  # what is too far away skips it
    with pytest.raises(Refused, match="29 days"):
        times(28, ("facebook",), start="2027-02-15")
    assert len(times(28, ("youtube",), start="2027-01-15")) == 28


def test_the_end_of_a_long_month_skips_facebook(start):
    engine = start(tz=NEW_YORK, now=Clock("2027-01-09T12:00:00-05:00")).engine
    plan = lambda count, places=("instagram", "facebook"), day="2027-01-10", **more: engine._slots(
        {"start_date": day, "time": "18:00", **more}, count, list(places))
    for count in (28, 29, 30):  # the 29th would be six hours more than 29 days ahead
        got = [p for _, p, _ in plan(count)]
        assert (got.count("instagram"), got.count("facebook")) == (count, 28)
    with pytest.raises(Refused, match="29 days"):  # not one of them fits
        plan(3, day="2027-03-01")


def test_scheduled_posts_go_up_right_away(start):
    clock = Clock("2027-03-12T09:00:00-05:00")
    app = start(tz=NEW_YORK, now=clock)
    videos = app.videos(4)
    posts = app.approve(
        videos,
        ["instagram", "youtube"],
        when="schedule",
        start_date="2027-03-12",
        time="18:00",
        cadence={"youtube": "every2"},
    )
    assert [p["when"][:16] for p in posts if p["platform"] == "instagram"] == [
        "2027-03-12T23:00",
        "2027-03-13T23:00",
        "2027-03-14T22:00",
        "2027-03-15T22:00",
    ]
    assert sum(p["platform"] == "youtube" for p in posts) == 2
    until(lambda: {p["status"] for p in app.state()["posts"]} == {"scheduled"})  # the Mac may go off now
    assert [iso(o.when)[:13] for o in app.world.sent] == sorted(p["when"][:13] for p in posts)
    assert app.state()["timezone"] == "America/New_York" and app.state()["jobs"]["sending"] == 0

    first = posts[0]["id"]
    moved = app.ok("POST", f"/api/posts/{first}/move", {"when": "2027-03-20T18:00:00Z"})
    assert moved["when"].startswith("2027-03-20T18:00") and moved["status"] == "scheduled"
    app.world.can_move = False  # then: take it back over there, and send it again with the new time
    app.ok("POST", f"/api/posts/{first}/move", {"when": "2027-03-21T10:00:00"})
    until(lambda: app.post(first)["status"] == "scheduled" and len(app.world.sent) == 7)
    assert app.world.sent[-1].when == datetime(2027, 3, 21, 14, tzinfo=UTC) and app.world.sent[-1].idem_key == f"{first}-2"
    assert "gone by" in app.no("POST", f"/api/posts/{first}/move", {"when": "2027-03-01T10:00:00Z"})
    assert "Pick a date" in app.no("POST", f"/api/posts/{first}/move", {"when": "tomorrow"})

    clock.at += timedelta(hours=10)
    for post in app.world.out.values():
        if post["state"] == "scheduled" and post["when"] < clock.at:
            post["state"] = "posted"
    assert app.ok("POST", "/api/refresh") == {"ok": True, "done": True}
    assert Counter(p["status"] for p in app.state()["posts"]) == {"posted": 1, "scheduled": 5}
    out = next(p["id"] for p in app.state()["posts"] if p["status"] == "posted")
    assert "already out" in app.no("POST", f"/api/posts/{out}/cancel", status=409)
    assert "no longer be moved" in app.no("POST", f"/api/posts/{out}/move", {"when": "2027-03-20T18:00:00Z"}, status=409)


def test_too_close_or_too_late(start):
    clock = Clock("2027-01-10T12:00:00+00:00")
    app = start(tz=UTC, now=clock)
    ask = lambda v, p, at: app.approve([v], [p], when="schedule", start_date="2027-01-10", time=at)[0]["id"]
    a, b, c = app.videos(3)
    soon = ask(a, "instagram", "12:02")
    time.sleep(0.2)
    assert app.post(soon)["status"] == "approved" and not app.world.sent  # two minutes: wait here, then post it
    clock.at += timedelta(minutes=3)
    app.engine._wake["send"].set()
    app.wait_post(soon, "posted")
    assert app.world.sent[0].when is None

    app.world.hold["upload"] = threading.Event()  # b keeps the line busy while c's time goes by
    busy, late = ask(b, "instagram", "13:00"), ask(c, "instagram", "14:00")
    app.wait_post(busy, "sending")
    clock.at += timedelta(hours=9)
    app.world.hold.pop("upload").set()
    assert "time went by" in app.wait_post(late, "failed")["detail"]
    app.ok("POST", f"/api/posts/{late}/retry")
    app.wait_post(late, "posted")


# ---------------------------------------------------------------- sending


def test_trouble_that_passes_is_tried_again(start):
    clock = Clock("2027-01-10T12:00:00+00:00")
    app = start(tz=UTC, now=clock)
    app.world.trouble += [PublishError("Busy.", retryable=True), PublishError("Busy.", retryable=True, retry_after=900)]
    post = app.approve(app.videos(), ["instagram"])[0]["id"]
    tried = lambda n: until(lambda: len(app.world.sent) == n and app.post(post)["status"] == "approved")
    tried(1)
    assert app.post(post)["detail"] == "Busy. I will try again at 12:00."
    time.sleep(0.1)
    assert len(app.world.sent) == 1  # not before its time
    clock.at += timedelta(seconds=31)
    app.engine._wake["send"].set()
    tried(2)
    assert "12:15" in app.post(post)["detail"]  # the platform asked for a longer wait
    app.ok("POST", f"/api/posts/{post}/retry")  # the person does not want to wait
    app.wait_post(post, "posted")
    assert len({o.idem_key for o in app.world.sent}) == 1 and app.world.sent[2].resume == {"upload": "done"}


def test_after_five_tries_it_asks_for_help(start):
    clock = Clock("2027-01-10T12:00:00+00:00")
    app = start(tz=UTC, now=clock)
    app.world.trouble += [PublishError("Couldn't reach Instagram.", retryable=True)] * 5
    post, waits = app.approve(app.videos(), ["instagram"])[0]["id"], []
    for n in range(1, 5):
        until(lambda n=n: len(app.world.sent) == n and app.post(post)["status"] == "approved")
        waits.append((parse_iso(app.engine.store.get("posts", post)["next_try"]) - clock.at).total_seconds())
        clock.at += timedelta(hours=1)
        app.engine._wake["send"].set()
    assert waits == sorted(waits) and waits[0] == 30 and waits[-1] == 1800
    assert app.wait_post(post, "failed")["detail"] == "Couldn't reach Instagram." and len(app.world.sent) == 5
    alert = app.state()["alerts"][0]
    assert alert["level"] == "error" and "1 Instagram post did not go out. Couldn't reach Instagram." == alert["text"]
    app.ok("POST", f"/api/posts/{post}/retry")
    app.wait_post(post, "posted")
    assert app.state()["alerts"] == []


@pytest.mark.parametrize(
    "problem", [PublishError("The line dropped.", retryable=True, maybe_sent=True), KeyError("surprise")]
)
def test_when_we_cannot_know_we_ask(app, problem):
    app.world.lost.append(problem)
    post = app.approve(app.videos(), ["instagram"])[0]["id"]
    app.wait_post(post, "unsure")
    time.sleep(0.2)
    assert len(app.world.sent) == 1  # never tried again by itself
    assert "may or may not be on Instagram" in app.state()["alerts"][0]["text"]
    assert "It posted or Send again" in app.no("POST", f"/api/posts/{post}/retry", status=409)
    app.no("POST", f"/api/posts/{post}/resolve", {})
    # "Send again" while it did get through: same key and notes, so the platform recognises it.
    app.ok("POST", f"/api/posts/{post}/resolve", {"posted": False})
    app.wait_post(post, "posted")
    assert set(app.world.made.values()) == {1}


def test_try_again_after_a_flat_no(app):
    a, b, c = app.videos(3)
    app.world.trouble.append(PublishError("The file arrived damaged."))
    post = app.approve([a], ["facebook"])[0]["id"]
    app.wait_post(post, "failed")
    app.ok("POST", f"/api/posts/{post}/retry")
    app.wait_post(post, "posted")
    first, second = app.world.sent
    assert second.resume == {} and second.idem_key == first.idem_key  # uploaded again, not the same bad copy

    app.world.trouble.append(PublishError("Signed out.", reconnect=True))  # nothing wrong with the copy
    post = app.approve([b], ["facebook"])[0]["id"]
    app.wait_post(post, "failed")
    until(lambda: any("no longer connected" in a["text"] for a in app.state()["alerts"]))
    app.ok("POST", "/api/refresh")
    app.ok("POST", f"/api/posts/{post}/retry")
    app.wait_post(post, "posted")
    assert app.world.sent[-1].resume == {"upload": "done"}

    app.world.lost.append(PublishError("No."))  # a "no" that is wrong: the notes say it may be out
    post = app.approve([c], ["facebook"])[0]["id"]
    app.wait_post(post, "failed")
    app.ok("POST", f"/api/posts/{post}/retry")
    app.wait_post(post, "posted")
    assert set(app.world.made.values()) == {1}


def test_a_post_that_vanishes(app):
    """Gone from Zernio, which only passes posts on, is a question. Gone from YouTube itself is an answer."""
    a, b = app.videos(2)
    app.world.state = {"instagram": "processing", "youtube": "processing"}
    now = {p["platform"]: p["id"] for p in app.approve([a], ["instagram", "youtube"])}
    day = (datetime.now(UTC) + timedelta(days=2)).date().isoformat()
    later = app.approve([b], ["instagram"], when="schedule", start_date=day, time="18:00")[0]["id"]
    app.wait_post(later, "scheduled")
    until(lambda: {app.post(p)["status"] for p in now.values()} == {"processing"})
    for post in app.world.out.values():
        post.update(state="failed", detail="It is no longer there.", extra={"gone": True})
    app.ok("POST", "/api/refresh")
    assert app.post(now["instagram"])["status"] == "unsure"
    assert app.post(now["youtube"])["status"] == app.post(later)["status"] == "failed"


def test_it_posted(app):
    app.world.lost.append(PublishError("The line dropped.", maybe_sent=True))
    post = app.approve(app.videos(), ["instagram"])[0]["id"]
    app.wait_post(post, "unsure")
    assert app.ok("POST", f"/api/posts/{post}/resolve", {"posted": True})["status"] == "posted"
    assert "not waiting for an answer" in app.no("POST", f"/api/posts/{post}/resolve", {"posted": True}, status=409)
    assert len(app.world.sent) == 1


@pytest.mark.parametrize("point", ["upload", "create"])
def test_restart_in_the_middle_of_sending(app, point):
    """The program is closed at the worst moments, comes back, and still posts exactly once."""
    videos = app.videos(2)
    app.world.hold[point] = threading.Event()
    app.world.reached[point].clear()
    posts = [p["id"] for p in app.approve(videos, ["instagram"])]
    assert app.world.reached[point].wait(5)
    assert app.state()["posts"][0]["status"] == "sending"
    held = app.world.hold.pop(point)
    app.close(wait=0.2)  # the old copy is stuck in the middle of a call, as if its line hangs
    app.open()
    assert app.post(posts[0])["status"] != "unsure"  # no notes yet means that nothing is out, so there is nothing to ask
    for post in posts:
        app.wait_post(post, "posted")
    held.set()
    time.sleep(0.1)
    assert {app.post(p)["status"] for p in posts} == {"posted"}


CRASH = textwrap.dedent("""
    import os, signal, sys, types
    from pathlib import Path
    ledger = Path(sys.argv[1]) / "really-posted"
    class PublishError(Exception): pass
    class Publisher:
        def check(self): return {"ok": True, "name": "me", "detail": ""}
        def send(self, o):
            made = ledger.read_text().split() if ledger.exists() else []
            if not (o.resume.get("posting") and o.idem_key in made):
                o.save({**o.resume, "posting": True})
                with ledger.open("a") as f: f.write(o.idem_key + "\\n")
                if len(made) == 0: os.kill(os.getpid(), signal.SIGKILL)   # the power goes out right here
            return types.SimpleNamespace(state="posted", remote_id=o.idem_key, url="", detail="", extra={})
    fake = types.ModuleType("postman.publish")
    fake.PublishError, fake.get = PublishError, lambda platform, settings: Publisher()
    fake.Outgoing = lambda **k: types.SimpleNamespace(**k)
    sys.modules["postman.publish"] = fake
    from postman.engine import Engine
    from postman.store import iso
    engine = Engine()
    video = Path(sys.argv[1]) / "v.mp4"
    if not video.exists():
        video.write_bytes(b"x")
        for n in "ab":
            engine.store.insert("videos", id=n, status="ready", path=str(video), hook="", captions={}, n=1)
            engine.store.insert("posts", id=n, video_id=n, platform="youtube", route="direct", status="approved", options={},
                                idem_key=n + "-1", resume={}, tries=0, cancel=False, seq=1, created=iso(engine.now()))
    engine.start()
    import time
    for _ in range(400):
        time.sleep(.02)
        if all(p["status"] == "posted" for p in engine.store.rows("posts")): print("all posted"); break
""")


def test_power_cut_right_after_posting(tmp_path):
    """A real kill -9 between "it is posted" and "I know that it is posted"."""
    env = {
        **os.environ,
        "MRPOSTMAN_HOME": str(tmp_path / "h"),
        "MRPOSTMAN_DATA": str(tmp_path / "d"),
        "PYTHONPATH": str(ROOT),
    }
    run = lambda: subprocess.run(
        [sys.executable, "-c", CRASH, str(tmp_path)], env=env, capture_output=True, text=True, timeout=30
    )
    assert run().returncode == -signal.SIGKILL
    again = run()
    assert "all posted" in again.stdout, again.stderr
    assert sorted((tmp_path / "really-posted").read_text().split()) == ["a-1", "b-1"]


@pytest.mark.parametrize(
    "point, state, left", [("upload", "posted", 0), ("create", "processing", 0), ("create", "posted", 1)]
)
def test_cancel_while_it_is_being_sent(app, point, state, left):
    app.world.state["instagram"] = state
    app.world.hold[point] = gate = threading.Event()
    post = app.approve(app.videos(), ["instagram"])[0]["id"]
    assert app.world.reached[point].wait(5)
    answer = app.ok("POST", f"/api/posts/{post}/cancel")
    assert answer["status"] == "sending" and answer["cancelling"] is True
    gate.set()
    if left:  # it was already on its way out: say so honestly
        assert "It went out before I could take it back" in app.wait_post(post, "posted")["detail"]
    else:
        app.wait_post(post, "cancelled")
    assert sum(p["state"] == "posted" for p in app.world.out.values()) == left
    if point == "upload":
        assert not app.world.out  # stopped before the step that posts


def test_cancel_a_blink_before_it_starts(app, monkeypatch):
    pick = app.engine._due

    def pick_then_cancel():
        post = pick()
        if post:
            app.engine.cancel_post(post["id"])
        return post

    monkeypatch.setattr(app.engine, "_due", pick_then_cancel)
    post = app.approve(app.videos(), ["instagram"])[0]["id"]
    app.wait_post(post, "cancelled")
    time.sleep(0.1)
    assert not app.world.sent and app.post(post)["status"] == "cancelled"


def test_cancel_other_posts(app):
    a, b, c = app.videos(3)
    soon = (datetime.now(UTC) + timedelta(days=2)).date().isoformat()
    ids = [p["id"] for p in app.approve([a, b], ["youtube"], when="schedule", start_date=soon, time="18:00")]
    for post in ids:
        app.wait_post(post, "scheduled")
    assert app.ok("POST", f"/api/posts/{ids[0]}/cancel")["status"] == "cancelled"
    assert app.ok("POST", f"/api/posts/{ids[0]}/cancel")["status"] == "cancelled"  # pressing it twice is fine
    app.world.stuck = PublishError("It just went out.")
    assert "did not let me cancel" in app.no("POST", f"/api/posts/{ids[1]}/cancel", status=409)
    assert app.post(ids[1])["status"] == "scheduled"
    again = app.approve([a], ["youtube"])[0]["id"]  # cancelled, so it may be approved again
    app.wait_post(again, "posted")
    app.world.trouble.append(PublishError("No."))
    failed = app.approve([c], ["youtube"])[0]["id"]
    app.wait_post(failed, "failed")
    newer = app.approve([c], ["youtube"])[0]["id"]
    app.wait_post(newer, "posted")
    assert "already has a new post" in app.no("POST", f"/api/posts/{failed}/retry", status=409)
    assert app.ok("POST", f"/api/posts/{failed}/cancel")["status"] == "cancelled"


def test_history_outlives_the_video_and_the_song(app):
    a, b = app.videos(2)
    posted = app.approve([a], ["instagram"])[0]["id"]
    app.wait_post(posted, "posted")
    day = (datetime.now(UTC) + timedelta(days=2)).date().isoformat()
    waiting = app.approve([b], ["instagram"], when="schedule", start_date=day, time="18:00")[0]["id"]
    app.wait_post(waiting, "scheduled")
    hook = app.video(a)["hook"]
    for video in (a, b):
        app.ok("DELETE", f"/api/videos/{video}")
    app.ok("DELETE", f"/api/songs/{app.state()['songs'][0]['id']}")
    app.restart()
    state = app.state()
    assert state["songs"] == state["videos"] == []
    assert (app.post(posted)["status"], app.post(posted)["hook"]) == ("posted", hook)
    assert app.post(waiting)["status"] == "cancelled"  # deleting takes the posts that are not out yet along
    assert app.world.out[f"{waiting}-1"]["state"] == "gone"
    assert app.http.get(f"/api/videos/{a}/thumb").status_code == 200
    app.no("GET", f"/api/videos/{a}/file", status=404)
    assert app.ok("POST", "/api/refresh")["ok"]


def test_deleting_a_video_that_is_being_sent(app):
    app.world.hold["upload"] = gate = threading.Event()
    video = app.videos()[0]
    post = app.approve([video], ["instagram"])[0]["id"]
    assert app.world.reached["upload"].wait(5)
    assert "stopping that" in app.no("DELETE", f"/api/videos/{video}", status=409)
    gate.set()
    app.wait_post(post, "cancelled")
    app.ok("DELETE", f"/api/videos/{video}")
    assert not app.world.out


def test_waiting_videos_are_uploaded_again(start):
    clock = Clock("2027-01-10T12:00:00+00:00")
    app = start(tz=UTC, now=clock)
    app.world.kept = False
    near, far = [
        p["id"] for p in app.approve(app.videos(20), ["instagram"], when="schedule", start_date="2027-01-11", time="18:00")
    ][::19]
    until(lambda: {p["status"] for p in app.state()["posts"]} == {"scheduled"})
    warning = lambda: next(a["text"] for a in app.state()["alerts"] if a["id"] == "open-weekly")
    assert "once a week" in warning() and "Sunday 17 January" in warning()
    clock.at += timedelta(days=1)
    app.ok("POST", "/api/refresh")
    assert app.world.refreshed == []  # still fresh
    clock.at += timedelta(days=3)
    app.ok("POST", "/api/refresh")
    assert f"{far}-1" in app.world.refreshed and f"{near}-1" not in app.world.refreshed
    assert "Thursday 21 January" in warning()
    assert len(app.world.out) == 20  # new files, not new posts


# ---------------------------------------------------------------- connections, settings, closing


def test_connections(app):
    until(lambda: app.state()["connections"]["youtube"]["ok"])
    state = app.state()["connections"]
    assert state["tiktok"] == {
        "route": "zernio",
        "ok": True,
        "name": "@me-tiktok",
        "detail": "Connected",
        "privacy_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"],
        "account": None,
    }
    app.world.checks["youtube"] = {
        "ok": False,
        "name": "",
        "detail": "Couldn't reach YouTube. Check your internet connection.",
        "passing": True,
    }
    app.ok("POST", "/api/refresh")
    assert app.state()["connections"]["youtube"]["ok"] and app.state()["alerts"] == []  # offline is not signed out
    app.world.checks["youtube"] |= {"detail": "YouTube has signed you out.", "passing": False}
    app.ok("POST", "/api/refresh")
    gone = app.state()
    assert gone["connections"]["youtube"]["ok"] is False and gone["connections"]["youtube"]["name"] == "@me-youtube"
    assert "no longer connected" in gone["alerts"][0]["text"] and gone["alerts"][0]["action"]["view"] == "connections"
    app.world.checks["youtube"] |= {"code": "signed_out"}  # only its weekly sign-out, and nothing waits for it
    app.ok("POST", "/api/refresh")
    weekly = app.state()
    assert weekly["alerts"] == [{"id": "lost-youtube-week", "level": "info", "text": weekly["connections"]["youtube"]["detail"],
                                 "action": {"label": "Connect", "view": "connections"}}]
    assert "It does that every week. Posts already at YouTube still go out." in weekly["alerts"][0]["text"]
    app.ok("DELETE", "/api/connections/youtube")
    assert app.state()["alerts"] == [] and app.state()["connections"]["youtube"]["name"] == ""

    assert app.ok("POST", "/api/connect/zernio/tiktok")["url"] == "https://example.com/connect/tiktok"
    url = app.ok("POST", "/api/connect/youtube")["url"]
    assert url.endswith(f"http://127.0.0.1:{app.port}/api/connect/youtube/callback")
    page = app.http.get("/api/connect/youtube/callback", params={"code": "good", "state": "x"})
    assert "YouTube is connected" in page.text and "good" not in page.text
    page = app.http.get("/api/connect/youtube/callback", params={"error": "<script>"})
    assert "not connected yet" in page.text and "<p>No.</p><p>Close this tab and go back to Mr. Postman.</p>" in page.text
    assert app.ok("POST", "/api/connect/facebook", {"page_id": "1"})["ok"]


def test_signing_in_elsewhere_is_noticed(app):
    app.world.checks["tiktok"] = {"ok": False, "name": "", "detail": "Not yet."}
    app.engine.check_connections()
    app.ok("POST", "/api/connect/zernio/tiktok")
    app.world.checks["tiktok"] = {"ok": True, "name": "@me", "detail": ""}
    app.engine._wake["tend"].set()
    until(lambda: app.state()["connections"]["tiktok"]["ok"])


def test_a_post_keeps_the_route_it_was_approved_on(app):
    day = (datetime.now(UTC) + timedelta(days=2)).date().isoformat()
    post = app.approve(app.videos(), ["youtube"], when="schedule", start_date=day, time="18:00")[0]["id"]
    app.wait_post(post, "scheduled")
    assert (
        app.ok("PUT", "/api/settings", {"routes": {"youtube": "zernio"}, "time": "18:00"})["routes"]["youtube"] == "zernio"
    )
    assert app.state()["connections"]["youtube"]["route"] == "zernio" and app.post(post)["route"] == "direct"
    assert app.state()["settings"]["routes"]["facebook"] == "direct"
    assert "only works through Zernio" in app.no("PUT", "/api/settings", {"routes": {"tiktok": "direct"}})
    app.no("PUT", "/api/settings", {"_token": "mine now"})
    assert "_connections" not in app.state()["settings"]


def test_quit_says_so_while_uploading(app):
    app.world.hold["upload"] = gate = threading.Event()
    app.approve(app.videos(), ["instagram"])
    assert app.world.reached["upload"].wait(5)
    answer = app.http.post("/api/quit", json={})
    assert (
        answer.status_code == 409
        and answer.json()["uploading"] == 1
        and "still has to be uploaded" in answer.json()["error"]
    )
    assert any("Keep Mr. Postman open until uploading finishes" in a["text"] for a in app.state()["alerts"])
    assert not app.closed.is_set()
    app.ok("POST", "/api/quit", {"force": True})
    assert app.closed.wait(2)
    gate.set()


def test_deleted_files_go_to_the_trash_on_a_mac(app, monkeypatch, tmp_path):
    trash = tmp_path / "user" / ".Trash"
    trash.mkdir()
    (trash / "clip0.mp4").write_bytes(b"an older one")
    app.add_clips(2)
    with monkeypatch.context() as mac:
        mac.setattr(engine_module.sys, "platform", "darwin")
        app.ok("DELETE", "/api/clips/clip0")
    assert sorted(f.name for f in trash.iterdir()) == ["clip0 2.mp4", "clip0.mp4"]
    assert (trash / "clip0.mp4").read_bytes() == b"an older one"
    assert [f.name for f in (app.parts.home / "Clips").iterdir()] == ["clip1.mp4"]


def test_two_programs_never_share_a_port():
    from postman.__main__ import _open_port
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        first = free.getsockname()[1]
    socks = [_open_port(first) for _ in range(3)]
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    assert len(set(ports)) == 3


def test_awake_on_a_mac(monkeypatch):
    started = []

    class Process:
        def __init__(self, args):
            self.args, self.running = args, True
            started.append(self)

        def terminate(self):
            self.running = False

        def wait(self):
            pass

    monkeypatch.setattr(engine_module.sys, "platform", "darwin")
    monkeypatch.setattr(engine_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(engine_module.subprocess, "Popen", Process)
    awake = engine_module.Awake()
    with awake, awake:
        assert started[0].args == ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())] and started[0].running
    assert len(started) == 1 and not started[0].running


# ---------------------------------------------------------------- the program itself


@contextlib.contextmanager
def program(tmp_path, *args):
    env = {
        **os.environ,
        "MRPOSTMAN_HOME": str(tmp_path / "h"),
        "MRPOSTMAN_DATA": str(tmp_path / "d"),
        "PYTHONPATH": str(ROOT),
        "PYTHONUNBUFFERED": "1",
        "BROWSER": "true",
    }
    p = subprocess.Popen(
        [sys.executable, "-m", "postman", *args],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        cwd=ROOT,
    )
    try:
        yield p
    finally:
        if p.poll() is None:
            p.kill()
        p.wait()
        p.stdout.close()


def ask(port, path, method="GET", headers=None, body=None):
    line = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    line.request(method, path, body, headers or {})
    answer = line.getresponse()
    data = answer.read()
    line.close()
    return answer.status, data


def test_the_program_starts_once_and_stops_cleanly(tmp_path):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        first = taken.getsockname()[1]
        with program(tmp_path, "--no-browser", "--port", str(first)) as one:
            port = int(re.search(r":(\d+)/", one.stdout.readline())[1])
            assert port > first  # the first door was taken
            assert json.loads(ask(port, "/api/hello")[1])["app"] == "mr-postman"
            with program(tmp_path, "--no-browser") as two:  # only one copy may run, or things could post twice
                assert f"already open: http://127.0.0.1:{port}/" in two.communicate(timeout=20)[0] and two.returncode == 0
            assert (tmp_path / "d" / "running.json").stat().st_mode & 0o077 == 0
            one.send_signal(signal.SIGINT)
            out = one.communicate(timeout=20)[0]
            assert one.returncode == 0 and "is closed" in out and "Traceback" not in out
    assert not (tmp_path / "d" / "running.json").exists()


def test_closing_the_terminal_and_quitting_from_outside(tmp_path):
    helper = "from postman import __main__ as p; print(p.running_url()); print(p.stop_running())"
    env = {**os.environ, "MRPOSTMAN_HOME": str(tmp_path / "h"), "MRPOSTMAN_DATA": str(tmp_path / "d")}
    with program(tmp_path, "--no-browser", "--port", "8450") as one:
        port = int(re.search(r":(\d+)/", one.stdout.readline())[1])
        page = ask(port, "/")[1].decode()
        assert ask(port, "/api/quit", "POST", {"Host": f"127.0.0.1:{port}"})[0] == 403  # not without the token
        out = subprocess.run([sys.executable, "-c", helper], env=env, cwd=ROOT, capture_output=True, text=True, timeout=20)
        assert out.stdout.splitlines()[0] == f"http://127.0.0.1:{port}/", out.stderr  # what the Mac app window relies on
        assert one.wait(20) == 0
    with program(tmp_path, "--no-browser", "--port", "8450") as again:
        port = int(re.search(r":(\d+)/", again.stdout.readline())[1])
        if "postman-token" in page:  # a page left open keeps working after a restart
            token = re.search(r'name="postman-token" content="([^"]+)"', page)[1]
            assert ask(port, "/api/refresh", "POST", {"Host": f"127.0.0.1:{port}", "X-Postman": token})[0] == 200
        again.stdout.close()
        again.send_signal(signal.SIGHUP)  # the Terminal window is closed
        again.wait(20)
    assert not (tmp_path / "d" / "running.json").exists()
    assert "Traceback" not in (tmp_path / "d" / "postman.log").read_text()
