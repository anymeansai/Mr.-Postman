"""The Android app: the same local program, on a thread of the app instead of a process of its own (see android/).

Everything that is different on a phone is in here, so the rest of the program does not have to know. `phone` is the app's
side of it, `Program` in android/src/main/kotlin.
"""
import logging
import os
import queue
import secrets
import threading
import time
import webbrowser
from zoneinfo import ZoneInfo

from postman import __main__ as desk
from postman import logins
from postman.engine import DAY, Engine, Refused, clean_name
from postman.store import iso, parse_iso

log = logging.getLogger("postman")
_engine = _server = None
VISIT = 8 * 60  # seconds. After 10 minutes Android ends it, and lets an app that needs that long come less often


class Awake:
    """Tells the app when something is being made or sent, so that the phone does not doze off in the middle of it."""

    def __init__(self, phone):
        self._phone, self._lock, self._users = phone, threading.Lock(), 0

    def __enter__(self):
        self._count(1)

    def __exit__(self, *_):
        self._count(-1)

    def _count(self, more: int) -> None:
        with self._lock:
            before, self._users = self._users > 0, self._users + more
            if before != (self._users > 0):
                self._phone.busy(self._users > 0)


class Browser(webbrowser.BaseBrowser):
    def __init__(self, phone):
        super().__init__("phone")
        self._phone = phone

    def open(self, url, new=0, autoraise=True):
        self._phone.browse(url)
        return True


class PhoneEngine(Engine):
    def __init__(self, phone, **more):
        super().__init__(**more)
        self._phone, self.awake = phone, Awake(phone)
        self.scans, self._brought = queue.Queue(), None
        self._daily, last = None, self.store.setting("_alive")
        # The phone should have woken it up every day since then (visit). When it did not, the person has to know.
        self._slept = bool(last) and self.now() - parse_iso(last) > 3 * DAY and self._posts_wait()

    @property
    def tz(self):
        return ZoneInfo(self._phone.zone())  # asked each time: a phone travels

    def _posts_wait(self) -> bool:
        return self.store.count("posts", "status IN ('approved', 'sending', 'scheduled', 'processing')") > 0

    def _tend(self) -> bool:
        self._plan_visits()
        return super()._tend()

    def stop(self, timeout: float = 8) -> None:
        super().stop(timeout)
        self._plan_visits()  # something may have been approved a moment ago

    def _plan_visits(self) -> None:
        """While something still has to go out, Android wakes the app up once a day (Daily.kt), so that nobody has to open it."""
        last = self.store.setting("_alive")
        if not last or not 0 <= (self.now() - parse_iso(last)).total_seconds() < 3600:
            self.store.set_setting("_alive", iso(self.now()))
        if (waits := self._posts_wait()) is not self._daily:
            self._daily = waits
            self._phone.daily(waits)

    def _alerts(self, posts: list[dict], videos: dict[str, dict]) -> list[dict]:
        """It does not have to be opened once a week here, unless this phone does not let it wake up."""
        found = super()._alerts(posts, videos)
        if not self._slept:
            return [a for a in found if a["id"] != "open-weekly"]
        return [{**a, "text": a["text"] + " Or let your phone do it: in its settings, under Apps, Mr. Postman, App battery "
                 "usage, choose Unrestricted."} if a["id"] == "open-weekly" else a for a in found]

    def open(self, body: dict) -> dict:
        """There are no folders to look into on a phone. A finished video goes where its other films are instead."""
        if body.get("what") != "save":
            return super().open(body)
        file = self.video_file(body.get("id"), "path")
        if not file or not os.path.isfile(file):
            raise Refused("The video file is gone. Press New version to make it again.", 404)
        self._phone.save(str(file), clean_name(os.path.basename(file), "video.mp4"))
        return {"ok": True}

    def show_logins(self) -> dict:
        raise Refused("Only the Mac shows the code.", 404)

    def scan_logins(self) -> dict:
        """Opens the scanner and waits until it has seen something. Nothing is saved yet: the page asks first when something
        that is here already would go. The page never gets to see the logins themselves."""
        self.scans.put("")  # who still waits for an older one goes home
        self.scans, self._brought = (mine := queue.Queue()), None
        self._phone.scan()
        try:
            text = mine.get(timeout=600)
        except queue.Empty:
            text = ""
        if text is None:
            raise Refused("The scanner did not open. The first time it needs the internet and up to a minute. Try again.")
        self._brought = logins.read(text) if text else None
        return {"found": bool(text), "there": logins.replaced(self, self._brought) if text else ""}

    def keep_logins(self, body: dict) -> dict:
        brought, self._brought = self._brought, None  # also after a no: they are not kept around
        if body.get("yes") is not True:
            return {"ok": False}
        if not brought:
            raise Refused("Scan the code once more.", 409)
        logins.keep(self, brought)
        return {"ok": True}

    def finish_youtube(self, query: dict) -> dict:
        """The browser lies over the app now. When all went well nobody has to look for the way back."""
        info = super().finish_youtube(query)
        if info.get("ok"):
            self._phone.front()
        return info


class Ours:
    """On a phone every other app can ask 127.0.0.1 for something too. Only our own window has the key, as a cookie. The browser,
    which comes back here after a login, needs nothing but the few words that say how it went."""

    def __init__(self, app, key: str):
        self.app, self.key = app, f"key={key}".encode()

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        secret = path == "/" or path.startswith("/api/") and path not in ("/api/hello", "/api/connect/youtube/callback")
        if secret and self.key not in dict(scope["headers"]).get(b"cookie", b"").split(b"; "):
            await send({"type": "http.response.start", "status": 403, "headers": []})
            return await send({"type": "http.response.body", "body": b"Open Mr. Postman itself."})
        await self.app(scope, receive, send)


def start(phone, home: str, data: str, ffmpeg: str) -> str:
    """Comes back with the port and the key for its page, once it can be opened."""
    global _engine, _server
    os.environ.update(MRPOSTMAN_HOME=home, MRPOSTMAN_DATA=data, MRPOSTMAN_FFMPEG=ffmpeg)
    import uvicorn

    from postman.server import create_app

    lock = desk._take_lock()
    if lock is None:
        raise RuntimeError("another copy is running")
    desk._start_log()
    webbrowser.register("phone", None, Browser(phone), preferred=True)
    engine = _engine = PhoneEngine(phone)
    token = engine.store.setting("_token")  # kept, so a page left open still works after a restart
    if not token:
        token = secrets.token_urlsafe(32)
        engine.store.set_setting("_token", token)
    sock = desk._open_port(desk.PORT + (100 if ".dev/" in data else 0))  # the copy for trying can be open at the same time
    port = sock.getsockname()[1]
    server = _server = uvicorn.Server(uvicorn.Config(
        Ours(create_app(engine, port, token, stop), token), log_config=None, access_log=False, server_header=False, lifespan="off",
        timeout_graceful_shutdown=2))

    def run() -> None:
        with lock:
            engine.start()
            try:
                server.run(sockets=[sock])
            except BaseException:
                log.exception("the server stopped")
            finally:
                engine.stop()
        phone.closed()

    threading.Thread(target=run, name="postman").start()
    threading.Thread(target=_tell_parts, name="parts", daemon=True).start()
    return f"{port} {token}"


def scanned(text) -> None:
    """From the scanner: what it read, "" when the person went back, None when it did not open."""
    _engine.scans.put(None if text is None else str(text))


def stop() -> None:
    if _server:
        _server.should_exit = True


def leave() -> None:
    """The person has swiped the app away. What is being made or sent is finished first, then it closes."""
    threading.Thread(target=_close_when_done, name="leave", daemon=True).start()


def visit() -> None:
    """Android has woken it up for a moment, and nobody looks. It looks at everything that waits, sends what is due, and closes."""
    def look() -> None:
        end = time.monotonic() + VISIT
        while not _engine._phone.seen() and time.monotonic() < end and not _engine.refresh()["done"]:
            pass
        _close_when_done(end)

    threading.Thread(target=look, name="visit", daemon=True).start()


def _close_when_done(end: float = float("inf")) -> None:
    while not _engine._phone.seen():
        jobs = _engine.state()["jobs"]
        if time.monotonic() > end or not (jobs["rendering"] or jobs["queued"] or jobs["sending"]):
            return stop()
        time.sleep(5)


def _tell_parts() -> None:
    """Into the log: what this copy is made of. The first thing to know when somebody says that it does not work."""
    import platform
    import sqlite3
    import ssl

    import numpy
    import PIL
    from PIL import features

    from postman import VERSION, ff

    time.sleep(3)  # after the page
    tool = ff._call(["-version"], 20, stdout=-1).stdout.decode("utf-8", "replace").splitlines() or ["does not start"]
    text = (f"Mr. Postman {VERSION}, Python {platform.python_version()} {platform.machine()}, pages of {os.sysconf('SC_PAGE_SIZE')}, "
            f"numpy {numpy.__version__}, Pillow {PIL.__version__} with FreeType {features.version('freetype2')}, "
            f"jpg {features.check('jpg')}, webp {features.check('webp')}, SQLite {sqlite3.sqlite_version}, {ssl.OPENSSL_VERSION}, {tool[0]}")
    log.info(text)
    print(text, flush=True)
