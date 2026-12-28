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
from postman.engine import DAY, Engine, Refused, clean_name, many
from postman.store import iso, parse_iso

log = logging.getLogger("postman")
_engine = _server = None
_pressed = False  # it ends because somebody pressed Close, and not because it was done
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
        self.for_trying, self.visiting = _for_trying(str(self.paths.data())), False
        self._daily, self._net, last = None, None, self.store.setting("_alive")
        # The phone should have woken it up every day since then. When it did not, the person has to know, until it has worked once.
        if last and self.now() - parse_iso(last) > 3 * DAY and self._posts_wait():
            self.store.set_setting("_slept", True)

    @property
    def tz(self):
        return ZoneInfo(self._phone.zone())  # asked each time: a phone travels

    def _posts_wait(self) -> bool:
        return self.store.count("posts", "status IN ('approved', 'sending', 'scheduled', 'processing')") > 0

    def _tend(self) -> bool:
        self._plan_visits()
        self._speak_up()
        return super()._tend()

    def stop(self, timeout: float = 8) -> None:
        super().stop(timeout)
        if not self.visiting or self._phone.seen():  # a wake-up that did not get everything done waits longer and longer for the next one
            self._net = None
        self._plan_visits()  # something may have been approved a moment ago
        self._speak_up()

    def _plan_visits(self) -> None:
        """While something still has to go out, Android wakes the app up once a day (Daily.kt), so that nobody has to open it."""
        last = self.store.setting("_alive")
        if not last or not 0 <= (self.now() - parse_iso(last)).total_seconds() < 3600:
            self.store.set_setting("_alive", iso(self.now()))
        if (waits := self._posts_wait()) is not self._daily:
            self._daily = waits
            self._phone.daily(waits)
        if (soon := self.uploading() > 0) is not self._net:
            self._net = soon
            self._phone.soon(soon)

    def approve(self, request: dict) -> dict:
        """Pressed, and swiped away in the same second: also then the phone knows that there is something to finish."""
        try:
            return super().approve(request)
        finally:
            self._net = None  # told again: the net begins anew with its first minute
            self._plan_visits()

    def busy(self) -> bool:
        """Is there something to finish now? What the person has to put right first does not keep it open: it tries that again
        when it is woken up."""
        jobs, now = self.state()["jobs"], self.now()
        later = lambda p: (p["extra"] or {}).get("attention") and p["next_try"] and parse_iso(p["next_try"]) > now
        return bool(jobs["rendering"] or jobs["queued"] or jobs["renewing"] or [p for p in self._on_the_way() if not later(p)])

    def _speak_up(self) -> None:
        """A video needs the person, and nobody looks at the app: the phone says so, once. Who looks sees it there."""
        posts, looking = self.store.rows("posts", "status IN ('failed', 'unsure', 'approved', 'sending')"), self._phone.looking()
        before = told, shown = self.store.setting("_told", []), self.store.setting("_shown", 0)
        if looking:
            shown = 0
        elif shown and time.time() - shown > self._phone.up():  # started anew since, and then it has forgotten what it showed
            told, shown = [], 0
        need = {p["id"] + (" waits" if p["status"] == "approved" else ""): p["video_id"] for p in posts
                if p["status"] in ("failed", "unsure") or p["status"] == "approved" and (p["extra"] or {}).get("attention")}
        if need.keys() - set(told) and not looking:
            n, shown = len(set(need.values())), time.time()
            self._phone.notice(f"{many(n, 'video')} {'needs' if n == 1 else 'need'} you")
        # One that waits for a payment is tried again and again. That is no news.
        known = sorted(need.keys() | {k for k in told if k in {p["id"] + " waits" for p in posts if p["status"] in ("approved", "sending")}})
        if (known, shown) != before:
            self.store.set_setting("_told", known)
            self.store.set_setting("_shown", shown)

    def _stay_open(self, videos: int, making: int) -> str:
        return f"{many(videos, 'video')} {'being finished and uploaded' if making else 'uploading'}. You can close the app, it keeps going."

    def _alerts(self, posts: list[dict], videos: dict[str, dict]) -> list[dict]:
        """It does not have to be opened once a week here, unless this phone does not let it wake up. That is a setting. When it
        is right and the phone slept all the same, or has not shown yet that it helps, once a week it is."""
        found, slept = super()._alerts(posts, videos), self.store.setting("_slept")
        for a in found:
            if a["id"] == "renewing":
                a["text"] = a["text"].removeprefix("Keep Mr. Postman open for now. ")
        if slept and self._phone.free():
            return found
        found = [a for a in found if a["id"] != "open-weekly"]
        if slept and self._posts_wait():
            found.insert(0, {"id": "asleep", "level": "warn", "action": {"label": "Fix it", "open": "settings"},
                             "text": "Your phone keeps me asleep. Posts may not go out.\nBattery: choose Unrestricted."})
        return found

    def woke_up(self) -> None:
        """Android let it wake up by itself, and there was time enough to look at everything."""
        self.store.set_setting("_slept", False)

    def open(self, body: dict) -> dict:
        """There are no folders to look into on a phone. A finished video goes where its other films are instead."""
        if body.get("what") == "settings":  # its own page there: one press, and no way to find
            self._phone.settings()
            return {"ok": True}
        if body.get("what") != "save":
            return super().open(body)
        file = self.video_file(body.get("id"), "path")
        if not file or not os.path.isfile(file):
            raise Refused("The video file is gone. Press New version to make it again.", 404)
        self._phone.save(str(file), clean_name(os.path.basename(file), "video.mp4"))
        return {"ok": True}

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
        return {"found": True, **logins.replaced(self, self._brought)} if text else {"found": False, "there": ""}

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


def _for_trying(data: str) -> bool:
    return ".dev/" in data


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
    sock = desk._open_port(desk.PORT + (100 if _for_trying(data) else 0))  # the copy for trying can be open at the same time
    port = sock.getsockname()[1]
    server = _server = uvicorn.Server(uvicorn.Config(
        Ours(create_app(engine, port, token, close), token), log_config=None, access_log=False, server_header=False, lifespan="off",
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
        phone.closed(_pressed)

    if phone.seen() and not engine.store.setting("_other"):
        phone.fetchScanner()  # its logins are still to come
    threading.Thread(target=run, name="postman").start()
    threading.Thread(target=_tell_parts, name="parts", daemon=True).start()
    return f"{port} {token}"


def scanned(text) -> None:
    """From the scanner: what it read, "" when the person went back, None when it did not open."""
    _engine.scans.put(None if text is None else str(text))


def stop() -> None:
    if _server:
        _server.should_exit = True


def close() -> None:
    """Somebody pressed Close on the page."""
    global _pressed
    _pressed = True
    stop()


def leave() -> None:
    """The person has swiped the app away. What is being made or sent is finished first, then it closes."""
    _engine.visiting = False  # who opened it in the middle of a visit has ended that, and its few minutes
    threading.Thread(target=_close_when_done, name="leave", daemon=True).start()


def visit() -> None:
    """Android has woken it up for a moment, and nobody looks. It looks at everything that waits, sends what is due, and closes."""
    def look() -> None:
        end, done = time.monotonic() + VISIT, False
        while not (done or _engine._phone.seen()) and time.monotonic() < end:
            done = _engine.refresh()["done"]
        if done:
            _engine.woke_up()
        _close_when_done(end)

    _engine.visiting = True
    threading.Thread(target=look, name="visit", daemon=True).start()


def _close_when_done(end: float = float("inf")) -> None:
    while not _engine._phone.seen():
        try:
            busy = _engine.busy()
        except Exception:  # better closed than open for good: what is left is finished by the net
            log.exception("could not see whether something is left")
            busy = False
        if not busy or _engine.visiting and time.monotonic() > end:
            _engine._phone.closing()
            return stop()
        time.sleep(3)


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
