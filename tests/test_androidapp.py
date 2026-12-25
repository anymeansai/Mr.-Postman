"""The entry of the Android app, with a pretended phone. The app itself is tried on an emulator (.github/workflows/android.yml)."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# In a process of its own, because it is started once and lives as long as its process. Not on the main thread, as in the app.
USE = """
import json, sys, threading
import httpx
import postman
postman.DEVICE = "phone"  # before the rest of it is read
from postman import androidapp, ff
from postman.publish import youtube

told, over = [], threading.Event()
class Phone:
    def busy(self, now): told.append(["busy", now])
    def zone(self): return "Europe/Lisbon"
    def seen(self): return False
    def scan(self): androidapp.scanned("no code of ours")
    def browse(self, url): told.append(["browse", url])
    def front(self): told.append(["front"])
    def save(self, path, name): told.append(["save", open(path).read(), name])
    def closed(self): over.set()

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
androidapp.leave()
print(json.dumps({"page": ['data-on="phone"' in page, " Mac" in page, "your phone" in page], "zone": state["timezone"], "tool": ff.exe(),
                  "told": told, "saved": saved, "gone": [gone.status_code, gone.json()["error"]], "refused": refused, "scanned": [scanned.status_code, "code from your computer" in scanned.text], "strangers": strangers, "over": over.wait(20),
                  "scipy": "scipy" in sys.modules or "keyring" in sys.modules or "tzlocal" in sys.modules}))
"""


def test_the_program_inside_the_app(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("MRPOSTMAN")} | {"PYTHONPATH": str(ROOT)}
    done = subprocess.run([sys.executable, "-c", USE, tmp_path / "home", tmp_path / "data", "/bin/echo"], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout.splitlines()[-1])
    assert got["page"] == [True, False, True] and got["zone"] == "Europe/Lisbon" and got["tool"] == "/bin/echo"
    assert got["told"][:3] == [["browse", "https://www.pexels.com/search/videos/fog/?orientation=portrait"], ["save", "a film", "Nova - Night Bus 01.mp4"],
                               ["busy", True]], got["told"]
    assert ["busy", False] in got["told"] and got["saved"] == {"ok": True}
    assert got["gone"] == [404, "The video file is gone. Press New version to make it again."]
    assert got["scanned"] == [400, True]
    assert got["strangers"] == [403, 403, 403, 200, 200, 200] * 2  # other apps on the phone
    assert got["refused"] == [] and got["over"] and not got["scipy"]
