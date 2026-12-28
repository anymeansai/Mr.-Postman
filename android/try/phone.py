"""The emulator, for test_phone.py: a finger, eyes, and the running app in place of the program that tests/test_whole.py starts."""
import io
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx
import numpy as np
import test_whole
from PIL import Image
from websockets.sync.client import connect

APP, PORT = os.environ["APP"], os.environ["PORT"]
FILES = f"/data/data/{APP}/files"
SEEN = Path(__file__).parents[1] / "out/seen"
AT_HOME = "10.0.2.2"  # what the emulator calls the computer it runs on: reached over its network like any other address


def adb(*words, **how):
    done = subprocess.run(["adb", *map(str, words)], capture_output=True, timeout=180, **how)
    assert not done.returncode, f"adb {words}: {(done.stdout + done.stderr).decode(errors='replace')[-1500:]}"
    return done.stdout


def shell(line) -> str:
    return adb("shell", line).decode(errors="replace").strip()


def pid() -> str:
    """There are two of them for a moment while the app starts another program: it copies itself first. The app is the older one."""
    return min(shell(f"pidof {APP} || true").split(), key=int, default="")


def screen() -> bytes:
    """What is to be seen now, as a PNG. Where the phone cannot take it (Android 17 on this emulator), the emulator does."""
    said, png, taken = adb("exec-out", "screencap -p 2>&1 || true").partition(b"\x89PNG")
    if png:
        return png + taken
    with tempfile.TemporaryDirectory() as folder:
        adb("emu", "screenrecord", "screenshot", folder)
        time.sleep(1)
        files = list(Path(folder).iterdir())
        assert files, f"no picture of the screen: {said[-300:]}"
        return files[0].read_bytes()


def picture(name):
    """Into the log of the workflow and into its files."""
    time.sleep(.7)  # what moves has come to rest
    file = SEEN / f"{name}.png"
    file.write_bytes(screen())
    subprocess.run(["python", Path(__file__).with_name("picture.py"), file], check=True)


def until(true, seconds, what, pause=.3):
    end, look = time.monotonic() + seconds, time.monotonic() + 3
    while True:
        if found := true():
            return found
        if time.monotonic() > look:
            calm()
            look = time.monotonic() + 3
        if time.monotonic() > end:
            picture(f"no {re.sub('[^a-zA-Z ]', '', what)[:40]}")
            print("on the screen:", on_top(), *(n[0] for n in nodes() if n[0].strip("|")), sep="\n  ")
            raise AssertionError(f"{what} did not happen within {seconds} s")
        time.sleep(pause)


# ---------------------------------------------------------------- everything on the screen, also of other apps

def nodes():
    """What a screen reader sees: (words, x, y, class, bounds) of everything."""
    shell("uiautomator dump /data/local/tmp/see.xml || true")
    try:
        tree = ET.fromstring(shell("cat /data/local/tmp/see.xml"))
    except ET.ParseError:
        return []
    found = []
    for node in tree.iter("node"):
        box = [int(n) for n in re.findall(r"\d+", node.get("bounds", ""))]
        if len(box) == 4:
            words = f"{node.get('text', '')}|{node.get('content-desc', '')}|{node.get('resource-id', '')}"
            found.append((words, (box[0] + box[2]) // 2, (box[1] + box[3]) // 2, node.get("class", ""), box))
    return found


def calm():
    """A freshly started emulator is sometimes too slow for itself and says so on top of everything. Never waved away for our app."""
    said = shell("dumpsys window windows | grep -m1 'Not Responding' || true")
    if said and APP not in said:
        print("the emulator:", said)
        for button in find("aerr_wait" if "Responding: system" in said else "aerr_close"):
            shell(f"input tap {button[1]} {button[2]}")
            time.sleep(1)
    if "com.android.chrome" in on_top() and (again := find("sad_tab_button")):  # Chrome itself crashed, on the page of the login
        print("the browser crashed:", shell("logcat -b crash -d -t 40"))
        shell(f"input tap {again[0][1]} {again[0][2]}")
        time.sleep(3)


def find(words):
    return [n for n in nodes() if re.search(words, n[0])]


def press(words, seconds=30, which=0):
    found = until(lambda: find(words), seconds, f"seeing {words}")
    shell(f"input tap {found[which][1]} {found[which][2]}")
    time.sleep(1)


def key(name):
    shell(f"input keyevent KEYCODE_{name}")
    time.sleep(1)


def on_top() -> str:
    return shell("dumpsys activity activities | grep -m1 -E 'topResumedActivity|ResumedActivity:'")


# ---------------------------------------------------------------- the app's own page

class Page:
    """Finds things on the page with its own words, and touches them with a real finger."""
    corner = None

    def js(self, code):
        app = pid()
        adb("forward", "tcp:9333", f"localabstract:webview_devtools_remote_{app}")
        for again in range(3):  # this line to the page breaks now and then while the app is well: nothing was asked of it yet
            try:
                pages = httpx.get("http://127.0.0.1:9333/json", trust_env=False, timeout=20).json()
                break
            except httpx.RemoteProtocolError:
                if again == 2 or pid() != app or not app:
                    raise
                print("the line to the page broke, the app is well:", app)
                time.sleep(.5)
        page = next(p for p in pages if p["type"] == "page" and f":{PORT}" in p["url"])
        with connect(f"ws://127.0.0.1:9333/devtools/page/{page['id']}", max_size=None, proxy=None, origin=None) as line:
            line.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {
                "expression": code, "returnByValue": True, "awaitPromise": True, "replMode": True, "userGesture": True}}))
            while (answer := json.loads(line.recv(60))).get("id") != 1:
                pass
        result = answer["result"]
        if "exceptionDetails" in result:
            raise AssertionError(f"{code}: {result['exceptionDetails']['exception'].get('description')}")
        return result["result"].get("value")

    def there(self):
        """Once the page is open again and knows what there is."""
        def known():
            try:
                return self.js("typeof S === 'object' && !!S")
            except (StopIteration, httpx.HTTPError, OSError, KeyError, AssertionError):
                return None
        until(known, 90, "the page")
        self.corner = None

    def tap(self, what, seconds=30):
        """what: a selector, or code that gives the element."""
        code = what if what.startswith("document.") else f"document.querySelector({json.dumps(what)})"
        spot = lambda: self.js(f"""(() => {{ const e = {code}; if (!e || e.disabled || !e.getClientRects().length) return null;
            e.scrollIntoView({{ block: 'center', behavior: 'instant' }}); const r = e.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
            const top = document.elementFromPoint(x, y); return top && (e.contains(top) || top.contains(e) || top.closest('label') === e.closest('label') && e.closest('label')) ? [x, y, devicePixelRatio] : null }})()""")
        until(spot, seconds, f"being able to touch {what}")
        time.sleep(.4)
        x, y, much = until(spot, seconds, f"being able to touch {what}")
        left, top = self.place()
        calm()
        shell(f"input tap {left + x * much:.0f} {top + y * much:.0f}")
        time.sleep(.6)

    def place(self):
        """Where on the screen the page begins."""
        if not self.corner:
            self.corner = until(lambda: [n[4][:2] for n in nodes() if n[3] == "android.webkit.WebView"], 30, "seeing the page")[0]
        return self.corner

    def shown(self, what):
        """The lower part of something, as it really looks on the screen."""
        x, y, right, bottom, much = self.js(f"(() => {{ const r = document.querySelector({json.dumps(what)}).getBoundingClientRect(); return [r.x, r.y + r.height / 2, r.right, r.bottom, devicePixelRatio] }})()")
        left, top = self.place()
        whole = Image.open(io.BytesIO(screen())).convert("L")
        return np.asarray(whole.crop([round(v) for v in (left + x * much, top + y * much, left + right * much, top + bottom * much)]), float)

    def wait(self, code, seconds=30):
        return until(lambda: self.js(code), seconds, code)


# ---------------------------------------------------------------- in place of the program on a computer

class Process:
    """What tests/test_whole.py wants to know. Android starts the service again by itself after a kill, so kills are counted."""

    def __init__(self, phone):
        self.phone, self.kills, self.seen, self.returncode = phone, 0, 0, None
        self.there = time.monotonic()  # the last time

    def ended(self):
        if pid():
            self.there = time.monotonic()
        return self.kills > self.seen or time.monotonic() - self.there > 8  # for a moment it is also gone while it starts

    def poll(self):
        return None if pid() else 0

    def wait(self, timeout=60):
        self.there = time.monotonic()
        until(self.ended, timeout * 4, "ending")
        if self.kills > self.seen:
            self.seen, self.returncode = self.seen + 1, -signal.SIGKILL
        else:
            self.returncode = 0
            self.phone.fetch()
        return self.returncode


class Phone(test_whole.Program):
    window = True  # False: only the service, and no page that saves changes by itself

    def __init__(self, folder, addresses):
        self.home, self.data, self.url, self.process = folder / "home", folder / "data", f"http://127.0.0.1:{PORT}", None
        self.log = open(folder / "printed.txt", "ab")
        shell(f"pm clear {APP}")
        adb("forward", f"tcp:{PORT}", f"tcp:{PORT}")
        self.note, self.addresses = folder / "addresses.json", addresses
        self.add_address()

    def add_address(self, name=None, address=None):
        """Where the app finds the pretended services. It reads this when it starts."""
        self.addresses |= {name: address} if name else {}
        self.note.write_text(json.dumps(self.addresses))
        adb("push", self.note, "/data/local/tmp/addresses.json")
        shell("chmod 644 /data/local/tmp/addresses.json")

    def launch(self):
        self.process = self.process or Process(self)
        shell(f"am start -W -n {APP}/io.github.anymeansai.mrpostman.Screen" if self.window else
              f"am start-foreground-service --include-stopped-packages -n {APP}/io.github.anymeansai.mrpostman.Program")

    def open_page(self):
        def there():
            try:
                return httpx.get(self.url + "/api/hello", trust_env=False, timeout=10).status_code == 200
            except httpx.HTTPError:
                return None
        until(there, 90, "starting")
        key = shell(f"sqlite3 {FILES}/data/postman.db \"SELECT value FROM settings WHERE key = '_token'\"").strip('"')
        self.http = httpx.Client(base_url=self.url, headers={"X-Postman": key, "Cookie": f"key={key}"}, trust_env=False, timeout=180)

    def ask(self, method, path, *what, **how):
        answer = super().ask(method, path, *what, **how)
        for _ in range(9):  # after ten seconds it answers that it goes on looking; a slow emulator takes longer
            if path != "/api/refresh" or answer["done"]:
                break
            answer = super().ask(method, path, *what, **how)
        return answer

    def kill(self):
        was = pid()
        shell(f"kill -9 {was}")
        until(lambda: pid() != was, 20, "being killed", .05)
        self.process.kills += 1

    def fetch(self):
        """Its folders, so that the test finds the files where a computer has them."""
        for here, there in ((self.home, "home"), (self.data, "data")):
            for again in range(5):  # the app goes on meanwhile: a file that it throws away in the middle of this ends the whole copy
                shutil.rmtree(here, ignore_errors=True)
                try:
                    adb("pull", f"{FILES}/{there}", here)
                    break
                except AssertionError as e:
                    if again == 4 or "No such file or directory" not in str(e):
                        raise

    def videos(self, ids):
        try:
            return super().videos(ids)
        except (AssertionError, OSError):
            self.fetch()
            return super().videos(ids)

    def finished(self, ids, seconds=90):
        found = super().finished(ids, seconds)
        self.fetch()
        return found


class Google:
    """The page where Google asks for the login, pretended. It opens in the phone's real browser."""

    def __init__(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import parse_qsl, urlencode, urlsplit
        google = self
        self.youtube = None  # the pretended YouTube that gives out the login afterwards

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                asked = dict(parse_qsl(urlsplit(self.path).query))
                body = b""
                if "redirect_uri" in asked:
                    google.youtube.code = ("4/yes", asked["code_challenge"], asked["redirect_uri"])
                    back = asked["redirect_uri"] + "?" + urlencode({"state": asked["state"], "code": "4/yes"})
                    body = ("<!doctype html><meta name=viewport content='width=device-width'><title>Pretended login</title>"
                            "<body style='font:24px sans-serif;padding:40px'><h1>Pretended login</h1><p>Mr. Postman wants to send videos.</p>"
                            f"<a style='font-size:32px' href='{back.replace('&', '&amp;')}'>Allow it</a>").encode()
                self.send_response(200 if body else 404)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://{AT_HOME}:{self.server.server_port}/auth"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
