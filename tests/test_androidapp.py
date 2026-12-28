"""The entry of the Android app, with a pretended phone. The app itself is tried on an emulator (.github/workflows/android.yml)."""
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from postman import androidapp, engine
from postman.store import iso

ROOT = Path(__file__).resolve().parents[1]

# In a process of its own, because it is started once and lives as long as its process. Not on the main thread, as in the app.
USE = """
import json, sys, threading
import httpx
import postman
postman.DEVICE = "phone"  # before the rest of it is read
from postman import androidapp, ff
from postman.publish import youtube

told, over, somebody = [], threading.Event(), [True]
class Phone:
    def busy(self, now): told.append(["busy", now])
    def zone(self): return "Europe/Lisbon"
    def seen(self): return somebody[0]
    def daily(self, on): told.append(["daily", on])
    def soon(self, on): told.append(["soon", on])
    def closing(self): told.append(["closing"])
    def notice(self, what): told.append(["notice", what])
    def fetchScanner(self): told.append(["scanner"])
    def settings(self): told.append(["settings"])
    def scan(self): androidapp.scanned("no code of ours")
    def browse(self, url): told.append(["browse", url])
    def front(self): told.append(["front"])
    def save(self, path, name): told.append(["save", open(path).read(), name])
    def closed(self, pressed): told.append(["closed", pressed, somebody[-1:] == [True]]), over.set()
    def looking(self): return False

home, data, tool = sys.argv[1:]
got = {}
begin = threading.Thread(target=lambda: got.update(where=androidapp.start(Phone(), home, data, tool)))
begin.start(); begin.join()
port, key = got["where"].split()
base, key = f"http://127.0.0.1:{port}", {"Cookie": f"other=1; key={key}"}
strangers = [httpx.get(base + path, headers=who, trust_env=False).status_code for who in ({}, {"Cookie": "key=1"})
             for path in ("/", "/api/state", "/api/videos/v/file", "/api/hello", "/connected", "/api/connect/youtube/callback")]
page = httpx.get(base, headers=key, trust_env=False).text
token = page.split('name="postman-token" content="')[1].split('"')[0]
app = httpx.Client(base_url=base, headers={"X-Postman": token, **key}, trust_env=False)
engine = androidapp._engine
state = app.get("/api/state").json()
song = engine.store.insert("songs", id="s", title="Night Bus", audio="x", status="ready", created="2026-01-01T00:00:00Z")
film = engine.paths.videos_dir() / "Nova - Night Bus 01.mp4"
film.write_text("a film")
engine.store.insert("videos", id="v", song_id="s", batch_id="b", n=1, status="ready", path=str(film), created="2026-01-01T00:00:00Z")
app.post("/api/open", json={"what": "pexels", "term": "fog"})
app.post("/api/open", json={"what": "settings"})
saved = app.post("/api/open", json={"what": "save", "id": "v"}).json()
film.unlink()
gone = app.post("/api/open", json={"what": "save", "id": "v"})
scanned = app.post("/api/logins/scan", json={})
with engine.awake, engine.awake:
    pass
refused = []
youtube.secrets.set_json("youtube_token", {"refresh_token": "1//made-up"})
youtube.base.call = lambda *a, **k: refused.append(a)  # Google would end the login of the Mac as well
youtube.YouTube().disconnect()
somebody[0] = False
androidapp.leave()
print(json.dumps({"page": ['data-on="phone"' in page, " Mac" in page, "your phone" in page], "zone": state["timezone"], "tool": ff.exe(),
                  "told": told, "saved": saved, "gone": [gone.status_code, gone.json()["error"]], "refused": refused, "scanned": [scanned.status_code, "code from your computer" in scanned.text], "strangers": strangers, "over": over.wait(20), "port": int(port),
                  "scipy": "scipy" in sys.modules or "keyring" in sys.modules or "tzlocal" in sys.modules}))
"""


def test_the_program_inside_the_app(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("MRPOSTMAN")} | {"PYTHONPATH": str(ROOT)}
    done = subprocess.run([sys.executable, "-c", USE, tmp_path / "home", tmp_path / "data", "/bin/echo"], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout.splitlines()[-1])
    assert got["page"] == [True, False, True] and got["zone"] == "Europe/Lisbon" and got["tool"] == "/bin/echo"
    told = [x for x in got["told"] if x[0] not in ("daily", "soon")]
    assert told.pop(0) == ["scanner"], "on its way before anybody asks for it"
    assert ["daily", False] in got["told"] and ["daily", True] not in got["told"]  # nothing is planned
    assert ["soon", False] in got["told"] and ["soon", True] not in got["told"] and told[-2:] == [["closing"], ["closed", False, False]]
    assert told[:4] == [["browse", "https://www.pexels.com/search/videos/fog/?orientation=portrait"], ["settings"], ["save", "a film", "Nova - Night Bus 01.mp4"],
                               ["busy", True]], told
    assert ["busy", False] in got["told"] and got["saved"] == {"ok": True}
    assert got["gone"] == [404, "The video file is gone. Press New version to make it again."]
    assert got["scanned"] == [400, True]
    assert got["strangers"] == [403, 403, 403, 200, 200, 200] * 2  # other apps on the phone
    assert got["refused"] == [] and got["over"] and not got["scipy"]
    assert 8174 <= got["port"] < 8224


def test_the_moment_once_a_day(tmp_path):
    """Nobody looks: it uploads the waiting video again, and closes by itself."""
    script = """
import json, sys, threading, time
import postman
postman.DEVICE = "phone"
from datetime import timedelta
from postman import androidapp, publish
from postman.store import iso

told, over = [], threading.Event()
class Phone:
    def busy(self, now): told.append(["busy", now])
    def zone(self): return "Europe/Lisbon"
    def seen(self): return False
    def daily(self, on): told.append(["daily", on])
    def soon(self, on): told.append(["soon", on])
    def closing(self): told.append(["closing"])
    def notice(self, what): told.append(["notice", what])
    def looking(self): return False
    def closed(self, pressed):
        told.append(["slept", androidapp._engine.store.setting("_slept")])
        over.set()

class Zernio:
    def __init__(self, platform): self.platform = platform
    def check(self): return {"ok": self.platform == "tiktok", "name": "@nova", "detail": ""}
    def limits(self): return {"privacy": []}
    def status(self, remote_id, extra): return publish.Result(state="scheduled", remote_id=remote_id)
    def refresh_media(self, remote_id, extra, path):
        time.sleep(1)
        told.append(["again", remote_id, open(path).read()])
        return publish.Result(state="scheduled", remote_id=remote_id)
publish.get = lambda platform, settings: Zernio(platform)

home, data = sys.argv[1:]
androidapp.PhoneEngine.start = lambda self, start=androidapp.PhoneEngine.start: (fill(self), start(self))
def fill(engine):
    now = engine.now()
    engine.store.set_setting("_slept", True)
    film = engine.paths.videos_dir() / "one.mp4"
    film.write_text("a film")
    engine.store.insert("songs", id="s", title="Night Bus", audio="x", status="ready", created=iso(now))
    for id, days in (("old", 3), ("new", 1)):
        engine.store.insert("videos", id=id, song_id="s", batch_id="b", n=1, status="ready", path=str(film), created=iso(now))
        engine.store.insert("posts", id=id, video_id=id, platform="tiktok", route="zernio", status="scheduled", options={}, idem_key=id, resume={}, tries=0,
                            cancel=False, seq=1, created=iso(now), at=iso(now + timedelta(days=20)), uploaded=iso(now - timedelta(days=days)), remote_id="post_" + id, extra={"media_kept": False})
port = androidapp.start(Phone(), home, data, "/bin/echo").split()[0]
androidapp.visit()
done = over.wait(40)
print(json.dumps({"told": told, "over": done, "beside": 8274 <= int(port) < 8324}))
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("MRPOSTMAN")} | {"PYTHONPATH": str(ROOT)}
    done = subprocess.run([sys.executable, "-c", script, tmp_path / "home", tmp_path / "a.name.dev" / "data"], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout.splitlines()[-1])
    assert [t for t in got["told"] if t[0] not in ("soon", "closing")] == [
        ["daily", True], ["busy", True], ["again", "post_old", "a film"], ["busy", False], ["slept", False]], (got, done.stderr)
    assert got["over"] and got["beside"], "the copy for trying never takes the place of the real one"
    assert [t[1] for t in got["told"] if t[0] == "soon"] in ([False], [False, True, False], [True, False]) and ["closing"] in got["told"]


@pytest.mark.parametrize("way", ["fine", "opened", "refused", "to pay", "pressed"])
def test_swiped_away_while_a_post_waits_for_its_video(tmp_path, way):
    """It stays, and stays awake in one go, until the video is finished and handed over. Then it closes by itself. What needs the
    person does not keep it open, but they hear of it. And who opens it just then does not lose it a moment later. Pressing Close on the
    page is something else: that ends it at once, and the phone brings it back for the rest."""
    script = """
import json, sys, threading, time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
import postman
postman.DEVICE = "phone"
from postman import androidapp, publish, render
from postman.store import iso

way, home, data = sys.argv[1:]
told, over, somebody = [], threading.Event(), []
class Phone:
    def busy(self, now): told.append(["busy", now])
    def zone(self): return "Europe/Lisbon"
    def seen(self): return bool(somebody)
    def daily(self, on): told.append(["daily", on])
    def soon(self, on): told.append(["soon", on])
    def closing(self):
        told.append(["closing"])
        somebody.extend([True] * (way == "opened"))
    def notice(self, what): told.append(["notice", what])
    def closed(self, pressed): told.append(["closed", pressed, somebody[-1:] == [True]]), over.set()
    def looking(self): return False

class Zernio:
    def __init__(self, platform): self.platform = platform
    def check(self): return {"ok": self.platform == "tiktok", "name": "@nova", "detail": ""}
    def limits(self): return {"privacy": []}
    def status(self, remote_id, extra): return publish.Result(state="posted", remote_id=remote_id)
    def send(self, out):
        told.append(["sent", open(out.video_path).read()])
        if way == "refused":
            raise publish.PublishError("TikTok says no.")
        if way == "to pay":
            raise publish.PublishError("Zernio wants to check your card.", url="https://zernio.com")
        return publish.Result(state="posted", remote_id="r")
publish.get = lambda platform, settings: Zernio(platform)

def make(plan, path, on_progress):
    while androidapp._engine.state()["jobs"]["rendering"] is None:
        time.sleep(0.01)
    told.append(["line", [a["text"] for a in androidapp._engine.state()["alerts"] if a["id"] == "uploading"]])
    androidapp.close() if way == "pressed" else androidapp.leave()
    time.sleep(1)
    Path(path).write_text("the new film")
    return {"path": path}
render.render = make

androidapp.PhoneEngine.start = lambda self, start=androidapp.PhoneEngine.start: (fill(self), start(self))
def fill(engine):
    now, film = iso(engine.now()), engine.paths.videos_dir() / "one.mp4"
    engine._connections["tiktok"] = {"route": "zernio", "ok": True, "name": "@nova", "detail": "", "account": "a"}  # known from before
    film.write_text("the film from before the change")
    engine.store.insert("songs", id="s", title="Night Bus", audio="x", status="ready", created=now)
    engine.store.insert("videos", id="v", song_id="s", batch_id="b", n=1, status="queued", rev=2, plan={"duration": 15, "segments": []}, path=str(film), created=now,
                        captions={place: {"title": "", "caption": ""} for place in ("tiktok", "instagram", "youtube", "facebook")})
    engine.store.insert("posts", id="p", video_id="v", platform="tiktok", route="zernio", status="approved", options={"rev": 2}, idem_key="k", resume={}, tries=0, cancel=False, seq=1, created=now, extra={},
                        at=iso(engine.now() + timedelta(days=2)) if way == "to pay" else None)
androidapp.start(Phone(), home, data, "/bin/echo")
done = over.wait(40)
print(json.dumps({"told": told, "over": done}))
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("MRPOSTMAN")} | {"PYTHONPATH": str(ROOT)}
    done = subprocess.run([sys.executable, "-c", script, way, tmp_path / "home", tmp_path / "data"], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout.splitlines()[-1])
    line = ["line", ["1 video being finished and uploaded. You can close the app, it keeps going."]]
    sent = [["sent", "the new film"]] if way != "pressed" else []
    end = [["closing"], ["closed", False, way == "opened"]] if way != "pressed" else [["closed", True, False]]
    assert got["over"] and [t for t in got["told"] if t[0] not in ("daily", "soon", "notice")] == [
        ["busy", True], line, *sent, ["busy", False], *end], (got, done.stderr)
    assert [t[1] for t in got["told"] if t[0] == "notice"] == ["1 video needs you"] * (way in ("refused", "to pay")), got
    # The phone knows that there is something to finish until there is nothing: what waits for the card is tried again later.
    soon = [t[1] for t in got["told"] if t[0] == "soon"]
    assert soon[0] is True and soon[-1] is (way in ("to pay", "pressed")) and got["told"][-1][0] == "closed", got


def test_the_phone_says_once_that_a_video_needs_somebody(monkeypatch, tmp_path):
    """Only while nobody looks at the app, and not again for every try of a post that waits for a payment."""
    monkeypatch.setenv("MRPOSTMAN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MRPOSTMAN_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(engine.Engine, "_tend", lambda self: False)
    said, looking = [], [False]

    class Phone:
        def daily(self, on): pass
        def soon(self, on): pass
        def zone(self): return "Europe/Lisbon"
        def busy(self, now): pass
        def looking(self): return looking[0]
        def up(self): return 3600.0
        def notice(self, what): said.append(what)

    phone = androidapp.PhoneEngine(Phone())
    now = iso(phone.now())
    phone.store.insert("songs", id="s", title="Night Bus", audio="x", status="ready", created=now)
    for video in "abc":
        phone.store.insert("videos", id=video, song_id="s", batch_id="b", n=1, status="ready", created=now)
        for platform in ("tiktok", "instagram"):
            phone.store.insert("posts", id=video + platform, video_id=video, platform=platform, route="zernio", status="approved", options={}, idem_key=video + platform,
                               resume={}, tries=0, cancel=False, seq=1, created=now, extra={})

    def then(*posts, **new):
        said.clear()
        for post in posts:
            phone.store.update("posts", post, **new)
        phone._tend(), phone._tend()
        return said

    assert then() == []
    assert then("atiktok", "ainstagram", status="failed") == ["1 video needs you"]
    assert then("btiktok", extra={"attention": True}) == ["2 videos need you"]
    assert then("btiktok", status="sending", extra={}) == [] == then("btiktok", status="approved", extra={"attention": True}), "tried again: no news"
    assert then("btiktok", status="failed") == ["2 videos need you"], "but that it did not work is"
    looking[0] = True
    assert then("ctiktok", status="unsure") == []
    looking[0] = False
    assert then() == [], "seen on the page"
    assert then("ctiktok", status="posted") == [] and then("ctiktok", status="failed") == ["3 videos need you"]

    # The phone was started anew before anybody saw it, and then it is gone from its screen.
    phone.store.set_setting("_shown", phone.store.setting("_shown") - 7200)
    assert then() == ["3 videos need you"] and then() == []
    looking[0] = True
    assert then() == []
    looking[0] = False
    assert then() == [] and not phone.store.setting("_shown"), "somebody has seen it: that is not said again after a restart"
    phone.store.close()


def test_a_visit_has_a_few_minutes_and_a_swipe_as_long_as_it_takes(monkeypatch):
    """Opened for a second in the middle of a visit, and swiped away: the end of that visit does not count any more."""
    left = iter([True, True, True, False] * 2)
    phone = SimpleNamespace(seen=lambda: False, closing=lambda: None)
    monkeypatch.setattr(androidapp, "_engine", SimpleNamespace(visiting=True, busy=lambda: next(left), _phone=phone))
    monkeypatch.setattr(androidapp.time, "sleep", lambda s: None)
    monkeypatch.setattr(androidapp, "stop", lambda: None)
    androidapp._close_when_done(0)
    assert next(left) is True, "its time is over, so it closed in the middle"
    monkeypatch.setattr(androidapp.threading, "Thread", lambda target, **_: SimpleNamespace(start=lambda: None))
    androidapp.leave()
    androidapp._close_when_done(0)
    assert next(left) is True and list(left) == [True, True, False], "it was finished"


def test_nothing_goes_along_to_another_phone():
    """allowBackup="false" is not enough for a move from phone to phone, says Android's own page about it."""
    main, android = ROOT / "android/src/main", "{http://schemas.android.com/apk/res/android}"
    app = ElementTree.parse(main / "AndroidManifest.xml").getroot().find("application")
    assert app.get(android + "allowBackup") == "false" and app.get(android + "dataExtractionRules") == "@xml/stay"
    rules = ElementTree.parse(main / "res/xml/stay.xml").getroot()
    assert rules.tag == "data-extraction-rules" and [way.tag for way in rules] == ["cloud-backup", "device-transfer"]
    for way in rules:
        assert {rule.tag for rule in way} == {"exclude"} and {rule.get("path") for rule in way} == {"."}
        assert {rule.get("domain") for rule in way} >= {"root", "file", "database", "sharedpref", "external"}


def test_when_the_phone_wakes_it_up(monkeypatch, tmp_path):
    monkeypatch.setenv("MRPOSTMAN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MRPOSTMAN_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(engine.Engine, "_tend", lambda self: False)
    told, ahead, free = [], [timedelta()], [False]

    class Phone:
        def daily(self, on): told.append(on)
        def soon(self, on): pass
        def looking(self): return True
        def zone(self): return "Europe/Lisbon"
        def busy(self, now): pass
        def free(self): return free[0]

    def look():
        phone = androidapp.PhoneEngine(Phone(), now=lambda: datetime(2026, 5, 1, 12, tzinfo=UTC) + ahead[0])
        phone._tend(), phone._tend()
        return phone

    def alerts():
        return {a["id"]: a for a in phone.state()["alerts"] if a["id"] in ("open-weekly", "asleep")}

    phone = look()
    assert told == [False]
    now = phone.now()
    film = phone.paths.videos_dir() / "one.mp4"
    film.write_text("a film")
    phone._connections["tiktok"] = {"route": "zernio", "ok": True, "name": "", "detail": "", "account": "a"}
    phone.store.set_setting("_connections", phone._connections)
    phone.store.insert("songs", id="s", title="Night Bus", audio="x", status="ready", created=iso(now))
    phone.store.insert("videos", id="v", song_id="s", batch_id="b", n=1, status="ready", path=str(film), created=iso(now))
    phone.store.insert("posts", id="p", video_id="v", platform="tiktok", route="zernio", status="scheduled", options={}, idem_key="k", resume={}, tries=0,
                       cancel=False, seq=1, created=iso(now), at=iso(now + timedelta(days=20)), uploaded=iso(now), remote_id="r", extra={"media_kept": False})
    phone.stop()  # approved, and swiped away at once
    assert told == [False, True] and [a["id"] for a in engine.Engine._alerts(phone, phone.store.rows("posts"), {"v": phone.store.get("videos", "v")})
                                      if a["id"] == "open-weekly"], "on a Mac it has to be opened once a week"
    phone.store.close()
    # Nobody woke it up for 5 days. That it is open now changes nothing about it: the line stays until a wake-up has worked.
    for days, woke, shown in ((1, False, False), (2, False, False), (7, False, True), (8, False, True), (9, True, False), (10, False, False)):
        ahead[0] = timedelta(days=days)
        phone = look()
        phone.store.update("posts", "p", uploaded=iso(phone.now()))
        if woke:
            phone.woke_up()
        assert list(alerts()) == (["asleep"] if shown else []), days
        if shown:
            assert alerts()["asleep"]["action"] == {"label": "Fix it", "open": "settings"}
            assert alerts()["asleep"]["text"].splitlines() == [
                "Your phone keeps me asleep. Posts may not go out.", "Battery: choose Unrestricted."]
            free[0] = True  # done there. But whether that helps is not known before the next day
            assert list(alerts()) == ["open-weekly"]
            free[0] = False
        phone.store.close()
    ahead[0] = timedelta(days=20)
    phone = look()
    assert list(alerts()) == ["asleep"]
    phone.store.update("posts", "p", status="posted")
    assert not alerts(), "nothing waits, so nothing can be late"
    phone.store.update("posts", "p", status="scheduled")
    phone.store.close()
    told.clear()
    phone = look()
    phone.store.update("posts", "p", status="cancelled")
    phone._tend()
    assert told == [True, False]
