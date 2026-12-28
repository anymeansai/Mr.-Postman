"""The part that does the work: listening to songs, making videos, approving, sending, checking.

Everything that matters is written to the database before the next step, so closing the program at any moment
loses nothing. Three rules sit above all others: nothing is sent that was not approved, nothing is sent twice,
and when we cannot know whether something went out, we ask.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import importlib
import io
import itertools
import logging
import os
import random
import re
import secrets as random_bits
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
import webbrowser
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime, time as clock_time, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from postman import DEVICE, VERSION, layers
from postman.store import Store, iso, new_id, parse_iso

log = logging.getLogger("postman")

PLATFORMS = ("instagram", "tiktok", "youtube", "facebook")
NAMES = {"instagram": "Instagram", "tiktok": "TikTok", "youtube": "YouTube", "facebook": "Facebook"}
ROUTES = {"instagram": "zernio", "tiktok": "zernio", "youtube": "direct", "facebook": "direct"}
MODES = ("folder", "pick", "stock", "mix")
SONG_TYPES = {".wav", ".mp3", ".aif", ".aiff", ".flac", ".m4a", ".aac", ".ogg"}
WORD_LIMITS = {"instagram": 2200, "tiktok": 2200, "youtube": 5000, "facebook": 5000}
YOUTUBE_TITLE = 100
PACES = ("calm", "auto", "hard")
TRANSITIONS = ("cut", "zoom", "flash", "glitch", "shake", "whip", "fade")
STYLES = ("outline", "white_box", "black_box", "big_center", "plain", "neon")
LAYOUTS = ("corner", "center", "endcard", "poster")
SECONDS = (5, 60)
LOOK = {"pace": "auto", "transitions": list(TRANSITIONS), "seconds": 15, "one": False, "art": {"over": True, "mixed": False},
        "ending": {"name": True, "under": ""}}  # over the artwork at the end the name of the song, and under it their own words
OF_THE_ART, OF_THE_ENDING = ("layout", "x", "y", "size", "turn", "soft"), ("style", "color", "x", "y", "size", "turn", "anim")
MOST_WORDS = 200  # characters in one text on a video
FPS = 30
MOST_VIDEOS = 30  # in one go: a month
NOTED = ("pulse", "full")  # what is noted about every song now. An older one is listened to again when one of them is missing
DROPS = ("drops", "heard_drops", "drop_ok", "by_hand", "past")  # what may be another then
REMEMBERED = 12  # how many earlier videos of a song a new one has to look different from
UNDO = 200  # changes in the editor that can be taken back
FILMS = 12  # how many quick films stay, so that Undo, or the next video and back, shows one at once
AWAY = 2  # seconds: a page that waits for a film asks far more often, so this is somebody who comes back to a video
OPENED_AGAIN = 5  # seconds: a page that waits asks more often, so this is somebody who comes back to a film that failed
KEEP_PICTURES = 600  # seconds a small picture for the editor stays after it was asked for last

MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)
MOST_VARY = 180  # minutes
FURTHEST = 366 * DAY  # a day further away is a typing mistake
# Facebook says "more than 10 minutes"; the extra five are for the upload itself.
NOTICE = {"facebook": 15 * MINUTE}
FACEBOOK_FURTHEST = 29 * DAY
PER_DAY = {"facebook": 30, "tiktok": 15, "youtube": 100}
# Closer than this, a platform may refuse the time as "in the past" once the upload is done: hold it here instead.
TOO_CLOSE = {"facebook": 11 * MINUTE}
RETRY_WAITS = (30, 120, 600, 1800)  # seconds; the fifth try is the last
LATE = timedelta(hours=3)
LOOK_AGAIN = 4  # seconds between looks at the Clips folder while the screen is open
MEDIA_LIFE = 7 * DAY  # how long Zernio surely keeps a waiting video
RENEW_AFTER = 2 * DAY
KEYS = ("pixabay", "zernio", "youtube_client", "facebook")
OTHER = "phone" if DEVICE == "Mac" else "Mac"
STOCK_WORDS = 300  # characters of what the stock clips should show
MOST_SKIPPED = 500  # stock clips that were left out, remembered
NO_STOCK_KEY = "Stock clips need your free Pixabay key. Open Connections and paste it in, or choose your own clips."
GONE_BY = "That time has already gone by. Pick a later time, or a later day."
TOO_FAR = "Facebook only takes posts up to 29 days ahead. Pick an earlier day."
TOO_LATE = "Its time went by before it could be uploaded. Press Try again to post it now."
HELD_TOO_LONG = "It could not go out at its time, so I took it back. Press Try again to post it now."
# Google ends the login of the person's own key every 7 days (docs/DESIGN.md). Nothing is broken then.
WEEKLY = "YouTube signed you out. It does that every week. Posts already at YouTube still go out."
WHAT_FOR = "Press Connect again to schedule more, or to move or cancel."
CLIP_GONE = "That clip is not in your Clips folder any more."
NOT_SAVED = ("has changes that are not saved yet. Open it in the editor, then press Next to keep them, or Undo to take them "
             "back.")
PUT_BACK = "Put it back, then press Try again. Or press Leave it."  # New version is not there while other places have the video


class Refused(Exception):
    """Something the person can fix. The text is shown to them exactly as written."""

    def __init__(self, text: str, status: int = 400, **facts):
        super().__init__(text)
        self.status, self.facts = status, facts


class Stopped(BaseException):
    """Raised inside a render or an upload to end it. Not an Exception, so nobody catches it by accident."""


def part(name: str):
    """Other modules are loaded when first needed, so the screen opens fast."""
    return importlib.import_module(f"postman.{name}")


# ---------------------------------------------------------------- small helpers


_SECRET = re.compile(
    r"(?i)(bearer\s+|(?:access_token|refresh_token|client_secret|app_secret|upload_id|token|code|key|secret)[\"']?\s*[=:]\s*[\"']?)"
    r"[^\s\"'&,}]{6,}"
)


def scrub(text: str) -> str:
    """Last line of defence: nothing that looks like a key reaches the screen or the log."""
    return _SECRET.sub(r"\1***", str(text))


def plain(problem: BaseException, otherwise: str) -> str:
    """Our own modules raise plain words. Anything else gets a sentence we wrote."""
    full = getattr(problem, "errno", None) == errno.ENOSPC or getattr(problem, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL
    if full:
        return f"Your {DEVICE} is out of space. Delete some files, then try again."
    ours = any(kind.__module__.startswith("postman.") for kind in type(problem).__mro__)
    return scrub(problem) if ours and str(problem) else otherwise


def clean_name(name: str, otherwise: str = "file") -> str:
    """A file name and nothing but a file name: no folders, no hidden files, no odd characters."""
    name = unicodedata.normalize("NFC", name or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if c.isprintable() and c not in '<>:"|?*').strip(" .")
    stem, dot, end = name.rpartition(".")
    if not dot or len(end) > 5:
        stem, end = name, ""
    stem = stem.strip(" .").encode()[:150].decode(errors="ignore") or otherwise
    return f"{stem}.{end}" if end else stem


def place(source: str | Path, folder: Path, name: str, taken=()) -> Path:
    """Moves a file into a folder without ever replacing another one: "Song.wav", "Song 2.wav", ...

    taken: paths to stay away from although no file is there now, in small letters, because a Mac ignores capitals."""
    stem, end = os.path.splitext(name)
    for n in range(1, 10_000):
        target = folder / (name if n == 1 else f"{stem} {n}{end}")
        if str(target).casefold() in taken:
            continue
        try:
            target.open("x").close()  # claims the name, even if two uploads arrive at once
        except FileExistsError:
            continue
        try:
            shutil.move(source, target)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return target
    raise Refused("That folder has too many files with the same name. Rename the file and add it again.")


def bin_file(path: str | Path | None) -> None:
    """Into the Trash on a Mac, so a wrong click can be undone. Elsewhere it is simply deleted."""
    if not path or not Path(path).exists():
        return
    path, trash = Path(path), Path.home() / ".Trash"
    if sys.platform == "darwin" and trash.is_dir():
        try:
            place(path, trash, path.name)
            return
        except OSError:
            pass
    path.unlink(missing_ok=True)


# "Grand Final" and "Dungeon Master" stay: written like a name, with only a space in front, it may be part of the name.
_LEFTOVER = re.compile(r"[\s_\-(\[]+(?!(?<=\w )(?-i:Final|Master)$)(((final )?master(ed)?|mix ?down|pre-?master)([ _-]?\d{1,2})?( copy)?|"
                       r"(bounce|export)[ _-]?\d{1,2}|final|wip|v\d+|\d{1,2}(\.\d)? ?(db|lufs)|"
                       r"\d{2} ?bit|(44[.,]1|48|88[.,]2|96) ?(k|khz)|44[.,]1|\d{2,3} ?bpm)[)\]]*$", re.I)
# "01 - ", "07. " or "03_": where it is on a record. "99 Problems" and "24 - 7" are names.
_TRACK = re.compile(r"^(?:0\d(?:\s*[.\-_)]\s*|\s+)|\d\d(?:\.\s+|_\s*))(?=[^\W\d_])")


# "(ABC Master 2)": a whole bracket about how the file was made. One that names a version of the song stays.
_STUDIO = re.compile(r"\s*[(\[](?![^()\[\]]*\b(?:re?mix|edit|vip|mix|feat|ft|version|bootleg|dub)\b)"
                     r"[^()\[\]]*\b(?:pre-?master|master(?:ed)?|mix ?down|bounce|export|render|wip|24 ?bit|16 ?bit)\b"
                     r"[^()\[\]]*[)\]]\s*$|(?<=\S)\s*\(\d{1,2}\)$", re.I)


def song_name(stem: str) -> str:
    """A file name like "Night Drive (ABC Master 2)" without what only matters in the studio: this goes into the posts."""
    stem = _TRACK.sub("", stem if " " in stem else stem.replace("_", " "))  # "Nova_-_Night_Bus"
    stem = re.sub(r"\s+[–—]\s+", " - ", stem).strip()  # so that artist and song are found
    name, before, whole = stem, None, stem
    while name != before:
        name, before = _STUDIO.sub("", name), name  # whole brackets first, or half of one is left
        if name == before:
            name = _LEFTOVER.sub("", name)
        if name.strip() and all(name.count(a) == name.count(b) for a, b in ("()", "[]")):
            whole = name  # never half a bracket: "Night Drive (VIP v2)" stays as it is
    return whole


def join(names) -> str:
    names = list(names)
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def many(n: int, one: str, more: str | None = None) -> str:
    return f"{n} {one if n == 1 else more or one + 's'}"


class Awake:
    """Keeps a Mac from going to sleep while something is being made or uploaded."""

    def __init__(self):
        self._lock, self._users, self._process = threading.Lock(), 0, None

    def __enter__(self):
        with self._lock:
            self._users += 1
            exe = shutil.which("caffeinate") if sys.platform == "darwin" else None
            if exe and self._process is None:
                # -w: lets go by itself if this program disappears.
                self._process = subprocess.Popen([exe, "-i", "-w", str(os.getpid())])

    def __exit__(self, *_):
        with self._lock:
            self._users -= 1
            if self._users == 0 and self._process is not None:
                self._process.terminate()
                self._process.wait()
                self._process = None


# ---------------------------------------------------------------- when things go out


def plan_times(wall: datetime, platforms, vary: int, tz, now: datetime, rng: random.Random,
               taken: set | None = None) -> list[tuple[str, datetime]]:
    """When the posts of one video go out, one for each place that takes it. wall: the day and time as on a clock on the
    wall. An hour that a clock change leaves out is an hour later, one that comes twice is the first of the two.
    vary: every post some minutes earlier or later. taken: the minutes that other videos have, by place."""
    out, taken, wanted = [], set() if taken is None else taken, wall.replace(tzinfo=tz).astimezone(timezone.utc)
    for platform in platforms:
        if platform == "facebook" and wanted > now + FACEBOOK_FURTHEST:
            continue  # it goes to the other places, and the screen says so
        check_time(platform, wanted, now)
        at = _pick_time(platform, wanted, wall.date(), vary, tz, now, rng, taken) if vary else wanted
        taken.add((platform, at))
        out.append((platform, at))
    return out


def _pick_time(platform, wanted, day, vary, tz, now, rng, taken) -> datetime:
    """Any minute close by that is on the chosen day, in the future, inside what the platform takes, and still free."""
    begins, ends = (datetime.combine(d, clock_time(), tzinfo=tz).astimezone(timezone.utc) for d in (day, day + DAY))
    first = max(begins, now + NOTICE.get(platform, 5 * MINUTE))
    last = min(ends - MINUTE, now + FACEBOOK_FURTHEST) if platform == "facebook" else ends - MINUTE
    around = [t for t in (wanted + n * MINUTE for n in range(-vary, vary + 1)) if first <= t <= last]
    return rng.choice([t for t in around if (platform, t) not in taken] or around or [wanted])


def check_time(platform: str, when: datetime, now: datetime) -> None:
    if when <= now:
        raise Refused(GONE_BY)
    if platform != "facebook":
        return
    if when < now + NOTICE["facebook"]:
        raise Refused("Facebook needs at least 15 minutes' notice. Pick a later time.")
    if when > now + FACEBOOK_FURTHEST:
        raise Refused(TOO_FAR)


def busiest_day(times: list[datetime]) -> int:
    """The most posts that fall inside any 24 hours."""
    times, most, first = sorted(times), 0, 0
    for i, t in enumerate(times):
        while t - times[first] >= DAY:
            first += 1
        most = max(most, i - first + 1)
    return most


# ---------------------------------------------------------------- the engine


@dataclass(eq=False)
class Try:
    """One change in the editor: the plan as it is after it."""
    n: int
    plan: dict


@dataclass(eq=False)
class Film:
    """The pictures and the sound of a plan, small and quick. The page lays the texts and the artwork over it itself, so
    all plans that only differ in those have the same film."""
    key: str
    plan: dict
    state: str = "making"  # making ready failed
    progress: float = 0.0
    error: str | None = None
    file: Path | None = None
    asked: float = 0.0  # when somebody last wanted to see it


class Engine:
    def __init__(self, store: Store | None = None, *, tz=None, now: Callable[[], datetime] | None = None,
                 rng: random.Random | None = None):
        self.paths = part("paths")
        self.store = store or Store(self.paths.db_path())
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.rng = rng or random.SystemRandom()
        self.awake = Awake()
        self._tz = tz
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._wake = {name: threading.Event() for name in ("listen", "plan", "make", "film", "send", "tend", "look")}
        self._progress: dict[str, float] = {}
        self._message: str | None = None
        self._abandoned: set[tuple[str, int]] = set()  # (video, rev) being made that nobody wants any more
        # What is open in the editor: video -> its changes, the newest last. Whoever changes a plan, or approves one, holds
        # this lock, so that nothing changes behind the back of the other. Taken before the database, never after it.
        self._drafts: dict[str, list[Try]] = {}
        self._draft_lock = threading.RLock()
        self._numbers = itertools.count(int(time.time() * 1000))  # so no page from before a restart knows the next one
        # These two are never changed, only replaced by a new one, so they can be read without the lock.
        self._films: dict[str, Film] = {}  # by their key, the one asked for last at the end
        self._wanted: dict[str, Film] = {}  # video -> the film on its screen, the newest wish at the end
        self._film_first = threading.Event()  # somebody is waiting for a film: the full versions stand still
        self._text_png, self._art_png = lru_cache(100)(self._text_png), lru_cache(20)(self._art_png)
        self._cover_lock = threading.Lock()  # one cover at a time. Before the database too, and never inside the one above
        self._no_cover: set[tuple[str, str]] = set()  # did not work, so only tried again when somebody asks
        self._two_looks = threading.Semaphore(2)  # single pictures being made at once
        self._beat_lock = threading.Lock()
        self._hear_lock, self._hear_turn = threading.Lock(), threading.Lock()
        self._heard_again: set[str] = set()
        self._post_lock = threading.Lock()  # one person-made change to posts at a time
        self._soon = self._staying_up = False  # a post is waiting for its video or its minute, see _due and _stay_up
        self._clip_lock = threading.Lock()
        self._clips: list[dict] = []
        self._clips_new: dict[str, dict] = {}  # added while the folder was being read, so that reading may have missed them
        self._clips_edit = threading.Lock()
        self._clip_problems: list[dict] = []
        self._clips_read = 0.0
        self._clips_began: float | None = None
        self._looks: dict[str, tuple] = {}  # video -> (which version of it, what that one shows of the clips)
        self._new_left: tuple = (None, {})  # which clips and videos there were, and what that means for the screen
        self._stock_note: str | None = None
        self._stock_asked = 0  # how often somebody asked what there is: only the newest question gets a full answer
        self._stock_shown: tuple[str, list[int]] = ("", [])  # the last one, and the clips the screen shows for it
        self._signing_in: dict[str, float] = {}  # platform -> until when to keep looking for the new login
        # Posts to look at until there is an answer: the one to a move got lost, or their account is connected again.
        self._unclear: set[str] = set()
        self._refresh_wanted = threading.Event()
        self._refresh_done = threading.Event()
        # post -> until when not to upload its video again: Zernio said no, or it was only a bad connection
        self._no_renew: dict[str, datetime] = {}
        self._renew_later: dict[str, datetime] = {}
        self._keys_refused: set[str] = set()  # platforms whose key the Mac did not hand over
        # One check per platform at a time, so an old answer never lands on top of a new one.
        self._checking = {platform: threading.RLock() for platform in PLATFORMS}
        self._connections: dict[str, dict] = self.store.setting("_connections", {})
        self.uploads = self.paths.cache_dir() / "uploads"
        self.uploads.mkdir(parents=True, exist_ok=True)
        self.trying = self.paths.cache_dir() / "trying"
        self.trying.mkdir(parents=True, exist_ok=True)

    # start and stop

    def start(self) -> None:
        self._recover()
        jobs = {"listen": (self._listen, 30), "plan": (self._plan_next, 30), "make": (self._make, 30),
                "film": (self._make_film, 30), "send": (self._send, 5), "tend": (self._tend, 5), "look": (self._look, 30)}
        for name, (step, idle) in jobs.items():
            thread = threading.Thread(target=self._loop, args=(name, step, idle), name=f"postman-{name}", daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self, timeout: float = 8) -> None:
        """An upload in progress is left marked as "sending" and carries on from there next time."""
        self._stop.set()
        for wake in self._wake.values():
            wake.set()
        end = time.monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0.1, end - time.monotonic()))
        self._stay_up(False)
        self._threads.clear()

    def _loop(self, name: str, step: Callable[[], bool], idle: float) -> None:
        wake = self._wake[name]
        while not self._stop.is_set():
            try:
                if step():
                    continue
            except Stopped:
                continue
            except Exception:
                log.exception("the %s worker hit a problem", name)
            wake.wait(idle)
            wake.clear()

    def _recover(self) -> None:
        """What was going on when the program last closed."""
        if not self.store.setting("last_post"):
            self._remember_from_before()
        self._last_post_in_minutes()
        half = self.paths.cache_dir().glob("*making-*")  # what a render was writing. Its video may be deleted before it goes on
        for leftover in (*self.uploads.iterdir(), *self.trying.iterdir(), *half):
            leftover.unlink(missing_ok=True)
        for video in self.store.rows("videos", "deleted = 0 AND draft IS NOT NULL"):
            if self._live_posts(video["id"]):  # approved in 1.0, which knows no drafts: the video stays what it is
                self.store.update("videos", video["id"], draft=None)
                continue
            self._drafts[video["id"]] = [Try(next(self._numbers), video["draft"])]
        for video in self.store.rows("videos", "status = 'rendering'"):
            self.store.update("videos", video["id"], status="queued")
        # A cancel that came too late to stop the upload may still have been waiting for the platform to take it back.
        # No notes at all means that nothing had left yet.
        for post in self.store.rows("posts", "status = 'sending' OR (cancel = 1 AND status IN ('scheduled', "
                                             "'processing'))"):
            if post["cancel"] and not _may_be_out(post["resume"]):
                self._set_post(post, "cancelled", cancel=False, detail="Cancelled before it went out.")
            else:
                self._set_post(post, "approved", next_try=None, detail=(
                    _taking_back(NAMES[post["platform"]]) if post["cancel"] else "Carrying on where it stopped."))
        if not self.store.setting("_plain_words"):
            self._drop_made_up_words()
        self._add_tags()

    def _drop_made_up_words(self) -> None:
        """Up to 1.0.1 the captions were made up, and a song could be called "Night Drive (ABC Master 2)". Once: plain
        words for every video whose words nobody typed or approved."""
        with self.store.tx():
            songs = self.store.rows("songs", "deleted = 0")
            for song in songs:
                song["title"] = song_name(song["title"] or "") or song["title"]
                self.store.update("songs", song["id"], title=song["title"])
            self._add_tags()  # before any new words, because it finds out which YouTube titles were typed
            for song in songs:
                for video in self.store.rows("videos", "song_id = ? AND deleted = 0 AND plan IS NOT NULL", (song["id"],)):
                    self._reword(video, song)
            self.store.set_setting("_plain_words", True)

    def _add_tags(self) -> None:
        """Videos made before 1.1 have no YouTube tags yet, and there a typed title and a typed caption were one thing."""
        with self.store.tx():
            for video in self.store.rows("videos", "deleted = 0"):
                words, edited = (video["captions"] or {}).get("youtube"), set(video["edited"] or [])
                if words and "tags" not in words:
                    words["tags"] = self._tags(self.store.get("songs", video["song_id"]))
                    self.store.update("videos", video["id"], captions=video["captions"],
                                      edited=sorted(edited | ({"title"} if "youtube" in edited else set())))

    # time and settings

    @property
    def tz(self):
        if self._tz is not None:
            return self._tz
        import tzlocal
        return tzlocal.reload_localzone()  # not cached: a laptop travels

    def settings(self) -> dict:
        """What the person chose. Names that start with "_" are the program's own notes and stay here."""
        kept = {k: v for k, v in self.store.settings().items() if not k.startswith("_")}
        return {"same_caption": True, "caption": "", "tags": [], **kept,
                "look": {**LOOK, **kept.get("look", {})},
                "routes": {**ROUTES, **kept.get("routes", {})}}

    def change_settings(self, changes: dict) -> dict:
        if any(k.startswith("_") for k in changes):
            raise Refused("That setting cannot be changed.")
        changes = dict(changes)
        if "look" in changes:
            changes["look"] = self._look_wanted(_dict(changes["look"]))
        if "tags" in changes:
            changes["tags"] = part("words").clean_tags(changes["tags"])
        if "stock_skip" in changes:
            changes["stock_skip"] = _list_of_clips(changes["stock_skip"])[-MOST_SKIPPED:]
        if "caption" in changes:
            changes["caption"] = _text(changes["caption"], WORD_LIMITS["instagram"])
        if "same_caption" in changes:
            changes["same_caption"] = changes["same_caption"] is not False
        routes = changes.get("routes")
        if routes is not None:
            for platform, route in _dict(routes).items():
                if platform not in PLATFORMS or route not in ("zernio", "direct"):
                    raise Refused("Choose Zernio or your own account for each platform.")
                if platform in ("instagram", "tiktok") and route != "zernio":
                    raise Refused(f"{NAMES[platform]} only works through Zernio.")
        with self.store.tx():
            before = self.settings()
            for key, value in changes.items():
                # {"routes": {"youtube": "zernio"}} changes one platform and leaves the others alone.
                if isinstance(value, dict) and isinstance(before.get(key), dict):
                    value = {**before[key], **value}
                self.store.set_setting(key, value)
        if routes is not None:
            for platform in routes:
                self._forget_connection(platform)
            self.check_connections(tuple(routes))
        return self.settings()

    def _look_wanted(self, given: dict) -> dict:
        """How fast, which transitions, how long, and the artwork. What is not said stays as it was the last time."""
        before = self.settings()["look"]
        pace, transitions = given.get("pace") or before["pace"], given.get("transitions")
        if pace not in PACES:
            raise Refused("Choose Calm, Follow the track or Busy.")
        transitions = before["transitions"] if transitions is None else transitions
        if not isinstance(transitions, list) or [t for t in transitions if t not in TRANSITIONS]:
            raise Refused("I do not know that transition. Choose from the ones on the screen.")
        seconds, art, ending = given.get("seconds"), _dict(given.get("art")), _dict(given.get("ending"))
        return {"pace": pace, "transitions": [t for t in TRANSITIONS if t == "cut" or t in transitions],
                "seconds": before["seconds"] if seconds is None else _seconds(seconds),
                "one": given["one"] if isinstance(given.get("one"), bool) else before["one"],
                "ending": {"name": ending["name"] if isinstance(ending.get("name"), bool) else before["ending"]["name"],
                           "under": _text(ending["under"], MOST_WORDS) if "under" in ending else before["ending"]["under"]},
                "art": {k: art[k] if isinstance(art.get(k), bool) else before["art"][k] for k in LOOK["art"]}}

    # ------------------------------------------------------------ songs

    def add_song(self, audio: Path, name: str, title: str = "", artist: str = "", cover: Path | None = None) -> dict:
        name = clean_name(name, "Song")
        if Path(name).suffix.lower() not in SONG_TYPES:
            raise Refused("That is not a song file I can read. Use WAV, MP3, AIFF, FLAC or M4A.")
        picture = self._read_cover(cover) if cover else None  # a bad picture stops here, before anything is kept
        stem = song_name(Path(name).stem)
        guess_artist, dash, guess_title = stem.partition(" - ")
        kept = place(audio, self.paths.songs_dir(), name)
        song = self.store.insert(
            "songs", id=new_id(), title=title.strip() or (guess_title if dash else stem).strip(),
            artist=artist.strip() or (guess_artist.strip() if dash else self.settings().get("artist") or ""),
            link="", hashtags=self._last_hashtags(), caption="", status="analysing", audio=str(kept), analysis=None,
            confirmed=False, created=iso(self.now()),
        )
        if picture:
            self._keep_cover(song["id"], picture)
        self._wake["listen"].set()
        return self.song_view(self._song(song["id"]))

    def _last_hashtags(self) -> list[str]:
        """Those of the song that was changed last: most people use the same ones every time."""
        last = self.store.setting("_hashtags")
        if last is None:  # nothing was changed since 1.0
            last = next((s["hashtags"] for s in self.store.rows("songs", order="rowid DESC") if s["hashtags"]), [])
        return last

    def _song(self, song_id: str) -> dict:
        song = self.store.get("songs", song_id)
        if not song or song["deleted"]:
            raise Refused("That song is not here any more.", 404)
        return song

    def song_file(self, song_id: str, kind: str) -> str | None:
        song = self._song(song_id)
        return song["cover"] if kind == "cover" else song["playback"] or song["audio"]

    def _read_cover(self, path: Path):
        """The cover as a plain picture of at most 3000 pixels: what is kept is a JPG, which cannot be see-through."""
        try:
            return part("textart").open_cover(path, 1500)
        except Exception:
            raise Refused("I could not read that picture. Use a JPG or PNG for the cover art.") from None

    def _keep_cover(self, song_id: str, picture) -> None:
        song = self._song(song_id)
        draft = self.uploads / f"{new_id()}.jpg"
        picture.save(draft, "JPEG", quality=95)
        kept = place(draft, self.paths.songs_dir(), f"{Path(song['audio']).stem} cover.jpg")
        self.store.update("songs", song_id, cover=str(kept))
        # Videos still waiting to be made keep pointing at the old picture, so only throw it away if none do.
        old = song["cover"]
        if old and not any((v["plan"] or {}).get("cover_path") == old for v in self._unfinished(song_id)):
            self._throw_away(old)

    def set_cover(self, song_id: str, picture: Path) -> dict:
        self._song(song_id)
        self._keep_cover(song_id, self._read_cover(picture))
        self._wake["make"].set()  # videos may have it as their cover
        return self.song_view(self._song(song_id))

    def change_song(self, song_id: str, changes: dict) -> dict:
        song, new = self._song(song_id), {}
        if "title" in changes:
            new["title"] = _text(changes["title"], 200)
            if not new["title"]:
                raise Refused("The song needs a title.")
        if "artist" in changes:
            new["artist"] = _text(changes["artist"], 200)
        if "link" in changes:
            new["link"] = _text(changes["link"], 500)
            if new["link"] and not re.match(r"https?://[^\s/]+\.[^\s]+$", new["link"]):
                raise Refused("That link does not look right. Copy the whole address, starting with https://")
        if "hashtags" in changes:
            tags = changes["hashtags"]
            tags = re.split(r"[\s,]+", tags) if isinstance(tags, str) else tags if isinstance(tags, list) else []
            tags = [re.sub(r"[\s#]+", "", str(t)) for t in tags]
            new["hashtags"] = list(dict.fromkeys(t for t in tags if t))[:30]
        if "caption" in changes:
            new["caption"] = part("words").template(_text(changes["caption"], WORD_LIMITS["instagram"]), {**song, **new})
        if new:
            self.store.update("songs", song_id, **new)
            song.update(new)
            self.store.set_setting("_hashtags", song["hashtags"] or [])
            for video in self.store.rows("videos", "song_id = ? AND deleted = 0 AND plan IS NOT NULL", (song_id,)):
                self._reword(video, song)
        return self.song_view(song)

    def change_beat(self, song_id: str, change: dict) -> dict:
        beats = part("beats")
        with self._beat_lock:  # quick taps on "nudge" must add up, not overwrite each other
            song = self._song(song_id)
            if not song["analysis"]:
                raise Refused(_not_ready(song), 409)
            analysis, confirmed = song["analysis"], change.get("confirm") is True
            if "bpm" in change:
                bpm = _number(change["bpm"])
                if not 40 <= bpm <= 300:
                    raise Refused("Type a tempo between 40 and 300.")
                analysis = beats.set_bpm(analysis, song["audio"], bpm)
            if change.get("undo") is True:
                analysis = beats.undo(analysis)
            exact = {"exact": True} if change.get("exact") is True else {}  # dragged there, not tapped along
            for key, act, how in (("nudge", beats.nudge, {}), ("downbeat", beats.set_downbeat, exact), ("drop", beats.set_drop, {})):
                if key in change:
                    analysis = act(analysis, _number(change[key]), **how)
            if analysis is song["analysis"] and not confirmed:
                raise Refused("Nothing to change there.")
            self.store.update("songs", song_id, analysis=analysis, confirmed=confirmed)
        return self.song_view(self._song(song_id))

    def delete_song(self, song_id: str) -> dict:
        song = self._song(song_id)
        busy = self._unfinished(song_id)
        if busy:
            raise Refused(f"{many(len(busy), 'video')} for this song {'is' if len(busy) == 1 else 'are'} still being "
                          "made. Wait for that, or delete them first.", 409)
        # The row stays: finished videos and sent posts still belong to it.
        self.store.update("songs", song_id, deleted=True, playback=None, cover=None)
        self._throw_away(song["audio"])
        self._throw_away(song["cover"])
        if song["playback"]:
            Path(song["playback"]).unlink(missing_ok=True)
        return {"ok": True}

    def _throw_away(self, path: str | None) -> None:
        """Unless a song or video that is still here uses it too. That happens after the first file was moved away in
        Finder and the next one got its name."""
        used = [s[k] for s in self.store.rows("songs", "deleted = 0") for k in ("audio", "cover")]
        used += [v["path"] for v in self.store.rows("videos", "deleted = 0")]
        if path and path.casefold() not in {p.casefold() for p in used if p}:
            bin_file(path)

    def _unfinished(self, song_id: str) -> list[dict]:
        return self.store.rows("videos", "song_id = ? AND deleted = 0 AND status IN ('queued', 'rendering')", (song_id,))

    def _listen(self) -> bool:
        waiting = self.store.rows("songs", "status = 'analysing' AND deleted = 0", order="created, rowid")
        if not waiting:
            return self._hear_the_next_again()
        song = waiting[0]

        def progress(*news):
            self._progress[song["id"]] = _fraction(news, self._progress.get(song["id"], 0.0))
            if self._stop.is_set():
                raise Stopped

        try:
            analysis = part("beats").analyse(song["audio"], on_progress=progress)
            playback = self._playable(song)
        except Exception as problem:
            log.exception("could not analyse a song")
            self.store.update("songs", song["id"], status="failed", error=plain(
                problem, "I could not read this song. Export it again as WAV or MP3 and add that file."))
        else:
            self.store.update("songs", song["id"], status="ready", error=None, analysis=analysis, playback=playback)
        finally:
            self._progress.pop(song["id"], None)
        return True

    def _hear_the_next_again(self) -> bool:
        for song in self.store.rows("songs", "status = 'ready' AND deleted = 0", order="created DESC, rowid DESC"):
            if not _all_noted(song) and song["id"] not in self._heard_again:
                self._with_pulse(song)
                return True
        return False

    def _with_pulse(self, song: dict) -> dict:
        """How busy each part of the track is was not noted before 1.1, and where bass and drums play together not before
        1.5, so a stop inside a drop looked like the next one. Quietly: without it the videos still work."""
        done = lambda song: _all_noted(song) or song["id"] in self._heard_again
        song = self.store.get("songs", song["id"])
        if done(song):  # and no waiting for another one
            return song
        with self._hear_turn:  # so that nobody waits for all the other songs, only for the one that is being heard now
            self._hear_lock.acquire()
        try:
            song = self.store.get("songs", song["id"])
            while not done(song):
                before = song["analysis"]
                heard = part("beats").listen_again(song["audio"], before)
                with self._beat_lock:
                    song = self.store.get("songs", song["id"])
                    if song["analysis"] == before:  # else the beat was moved meanwhile: once more, with that one
                        self._heard_again.add(song["id"])
                        song["analysis"] = {**before, **{k: heard[k] for k in (*NOTED, *DROPS) if k in heard}}
                        self.store.update("songs", song["id"], analysis=song["analysis"])
        except Exception:
            self._heard_again.add(song["id"])
            log.warning("could not listen to a song again", exc_info=True)
        finally:
            self._hear_lock.release()
        return song

    def _heard_for(self, song: dict, change: dict) -> dict:
        """The song for this change of a video. Only another part of the song has to wait until its drops are the right ones: a
        video keeps its own when it gets longer, other words or another clip."""
        return song if song["analysis"].get("pulse") and "start_bar" not in change else self._with_pulse(song)

    def _playable(self, song: dict) -> str | None:
        """Chrome does not play AIFF, which is what music programs like to export. WAV has the same timing."""
        if Path(song["audio"]).suffix.lower() not in (".aif", ".aiff"):
            return None
        copy = self.paths.cache_dir() / f"play-{song['id']}.wav"
        part("ff").run(["-y", "-i", song["audio"], "-vn", "-c:a", "pcm_s16le", str(copy)])
        return str(copy)

    # ------------------------------------------------------------ clips

    def clips(self, wait: bool = True) -> list[dict]:
        """Looks at the Clips folder again. If that is already happening, hands back what is known."""
        if self._clip_lock.acquire(blocking=wait and not self._clips_read):
            try:
                clips, self._clips_began = part("clips"), time.monotonic()
                with self._clips_edit:
                    self._clips_new = {}
                found = clips.scan()
                with self._clips_edit:
                    self._clips = _with_new(found, self._clips_new.values())
                self._clip_problems = clips.problems()
                self._clips_read = time.monotonic()
            finally:
                self._clips_began = None
                self._clip_lock.release()
        return self._clips

    def _clips_changed(self, added: list[dict], gone: str = "") -> None:
        """The screen may ask for the list right away; reading the whole folder again can take a while."""
        with self._clips_edit:
            self._clips_new |= {c["id"]: c for c in added}
            self._clips = _with_new([c for c in self._clips if c["id"] != gone], added)
        self._wake["look"].set()

    def _look(self) -> bool:
        self.clips()
        return False

    def clip(self, clip_id: str) -> dict:
        for known in (self._clips, None):
            for clip in self.clips() if known is None else known:
                if clip["id"] == clip_id and Path(clip["path"]).exists():
                    return clip
        raise Refused(CLIP_GONE, 404)

    def add_clips(self, files: list[tuple[Path, str]]) -> dict:
        added, problems = [], []
        for path, name in files:
            name = clean_name(name, "Clip")
            try:
                added.append(part("clips").add_file(path, name))
            except Exception as problem:
                log.warning("could not add a clip", exc_info=True)
                problems.append({"name": name, "why": plain(problem, "I could not read this video.")})
        self._clips_changed(added)
        if files and not added:
            first = problems[0]["why"]
            raise Refused(first if len(problems) == 1 else f"None of those {len(problems)} files could be added. {first}")
        return {"added": len(added), "clips": self.clip_views(added), "problems": problems}

    def grab_downloads(self) -> dict:
        added = part("clips").grab_downloads()
        self._clips_changed(added)
        return {"added": len(added)}

    def delete_clip(self, clip_id: str) -> dict:
        clip = self.clip(clip_id)
        for video in self.store.rows("videos", "deleted = 0 AND plan IS NOT NULL"):
            for plan in (video["plan"] if video["status"] in ("queued", "rendering") else None, video["draft"]):
                if plan and any(s["clip_id"] == clip_id for s in plan["segments"]):
                    raise Refused("This clip is in a video that is still being made or changed. Finish that video first.", 409)
        part("clips").going(clip["path"])
        bin_file(clip["path"])
        self._clips_changed([], gone=clip_id)
        return {"ok": True}

    # ------------------------------------------------------------ making videos

    def make_batch(self, request: dict) -> dict:
        song = self._song(str(request.get("song_id")))
        if song["status"] != "ready":
            raise Refused(_not_ready(song), 409)
        count, mode = request.get("count", 1), request.get("mode", "folder")
        if type(count) is not int or not 1 <= count <= MOST_VIDEOS:
            raise Refused(f"Choose between 1 and {MOST_VIDEOS} videos.")
        if mode not in MODES:
            raise Refused("Choose where the clips come from: your folder, your own pick, stock clips, or a mix.")
        wanted = {
            "mode": mode, "clip_ids": [str(c) for c in request.get("clip_ids") or []],
            "stock_term": _text(request.get("stock_term"), STOCK_WORDS),
            "hooks": [h for h in (_text(h, 200) for h in request.get("hooks") or []) if h],
            **self._look_wanted(request),
        }
        self._check_clips(wanted)
        self._skip_stock(_list_of_clips(request.get("stock_skip")))
        typed, shown = self._stock_shown
        if mode in ("stock", "mix") and shown and typed == wanted["stock_term"]:
            skip = self._skipped()
            shown = [n for n in shown if n not in skip]
            if not shown and mode == "stock":  # a mix goes on with their own clips
                raise Refused("You left out all the stock clips. Press one to bring it back, or try other words.")
            wanted["stock_first"] = shown  # what is on the screen is what gets used
            n = _how_much_stock(mode, count)
            self._stock_shown = typed, shown[n:] + shown[:n]  # one more batch without looking again starts with the next ones
        batch, seed, created = new_id(), random_bits.randbits(31), iso(self.now())
        videos = [new_id() for _ in range(count)]
        with self.store.tx():
            self.store.insert("batches", id=batch, song_id=song["id"], request=wanted, seed=seed, created=created)
            self.store.set_setting("look", {k: wanted[k] for k in LOOK})
            before = self.store.count("videos", "song_id = ?", (song["id"],))
            # The words are there from the start: the editor opens now, and getting stock clips can take minutes.
            for n, (video, hook) in enumerate(zip(videos, self._hooks(song, wanted, count), strict=True), before + 1):
                captions = self._captions(song, {"hook": hook, "captions": {}, "edited": []})
                self.store.insert("videos", id=video, song_id=song["id"], batch_id=batch, n=n, status="queued", hook=hook,
                                  captions=captions, edited=[], seed=seed, rev=1, created=created)
        self._wake["plan"].set()
        return {"video_ids": videos}

    def _hooks(self, song: dict, request: dict, count: int) -> list[str]:
        """What the person typed, starting with what this song has not used yet."""
        used = {v["hook"] for v in self.store.rows("videos", "song_id = ? AND hook != ''", (song["id"],))}
        return part("words").lines(count, sorted(dict.fromkeys(request["hooks"]), key=lambda h: h in used))

    def _check_clips(self, wanted: dict) -> None:
        """Say what is missing now, not after a minute of waiting."""
        mode = wanted["mode"]
        if mode in ("stock", "mix") and not self._read_key("pixabay"):
            raise Refused(self._missing(NO_STOCK_KEY))
        if mode in ("folder", "pick"):
            here = {c["id"] for c in self.clips()}
            if not here:
                raise Refused("Your Clips folder is empty. Add some video clips first, or choose stock clips.")
            if mode == "pick" and not here & set(wanted["clip_ids"]):
                raise Refused("Pick at least one clip.")

    def _plan_next(self) -> bool:
        """Choosing the clips and the cuts. The editor is open and waits for them, so this never waits for a video that is
        being made. The other way round, stock clips that come in slowly hold up nothing."""
        waiting = self.store.rows("videos", "status = 'queued' AND deleted = 0 AND plan IS NULL",
                                  order="rev > 1 DESC, created, n")
        if not waiting:
            self._message = None
            return False
        same = ("batch_id", "seed", "rev")
        with self.awake:
            self._plan([v for v in waiting if all(v[k] == waiting[0][k] for k in same)])
        self._wake["make"].set()
        return True

    def _make(self) -> bool:
        waiting = self.store.rows("videos", "status = 'queued' AND deleted = 0 AND plan IS NOT NULL",
                                  order="rev > 1 DESC, created, n")
        if not waiting:
            return self._draw_next_cover()
        turn: dict[str, int] = {}  # those with a post first, in the order in which they go out
        for post in self.store.rows("posts", "status = 'approved'", order="COALESCE(at, ''), seq"):
            turn.setdefault(post["video_id"], len(turn))
        with self.awake:
            self._render(min(waiting, key=lambda v: turn.get(v["id"], len(turn))))
        self._wake["send"].set()  # its posts have waited for this
        return True

    def _plan(self, videos: list[dict]) -> None:
        batch = self.store.get("batches", videos[0]["batch_id"])
        try:
            plans = self._write_plans(batch, videos)
        except Exception as problem:
            log.exception("could not plan videos")
            why = plain(problem, "Something went wrong while choosing the cuts. Press New version to try again.")
            plans = []
        else:
            why = "There were not enough clips for this many videos. Add more clips, then press New version."
        with self.store.tx():
            for i, video in enumerate(videos):
                new = plans[i] if i < len(plans) else {"status": "failed", "error": why}
                if "plan" in new:  # the caption may have been typed while the clips were coming in
                    now = self.store.get("videos", video["id"])
                    new["captions"] = self._captions(self.store.get("songs", now["song_id"]), {**now, "hook": new["hook"]})
                self.store.swap("videos", video["id"], {"status": "queued", "rev": video["rev"]}, **new)
        self._message = None
        with self._draft_lock:
            first = self.store.get("videos", videos[0]["id"])
            if first["plan"] and not first["path"] and not first["deleted"]:  # new: the editor is about to open with it
                self._film_for(first["id"], first["plan"], next_in_line=False)

    def _write_plans(self, batch: dict, videos: list[dict]) -> list[dict]:
        song = self.store.get("songs", batch["song_id"])
        if song["deleted"] or not Path(song["audio"]).exists():
            raise Refused("The song file is gone from your Songs folder. Add the song again.")
        song = self._with_pulse(song)
        seed, count, request = videos[0]["seed"], len(videos), batch["request"]
        rng = random.Random(seed)
        clips = self._choose_clips(request, song, count, rng if videos[0]["past"] else None)
        self._message = "Choosing the cuts"
        # A video has its words from the start, except one that was waiting when 1.1.0 was closed.
        hooks = [v["hook"] for v in videos if v["hook"] is not None] or self._hooks(song, request, count)
        # A new version has to differ from the earlier ones of this video. Other videos do not have to, as nobody gets to see those.
        tried = [looks for v in videos for looks in self._versions(v)]
        look = {k: request.get(k) or usual for k, usual in LOOK.items()}  # a remix of an older one knows less
        ending, by_hand = look["ending"], self.store.setting("_by_hand") or {}
        plans = part("planner").plan_batch(self._song_facts(song), song["analysis"], clips, count, seed, {
            "hooks": hooks, **look, "ending": {"above": song["title"] if ending["name"] else "", "below": ending["under"]},
            "art_look": by_hand.get("art"), "ending_look": by_hand.get("ending"), "fade": by_hand.get("fade"),
            "before": self._before(song["id"], videos), "shown": self._shown([v["id"] for v in videos]), "tried": tried})
        out = []
        for video, plan, hook in zip(videos, plans, hooks, strict=False):
            plan["hook"]["text"] = hook
            out.append({"error": None, **self._planned(plan, video, song)})
        return out

    def _planned(self, plan: dict, video: dict, song: dict) -> dict:
        """What a video's row says about its plan. centred: it is made by the rules of today, see textart.stood_aside."""
        hook = plan["hook"]["text"]
        return {"plan": {**plan, "centred": True}, "hook": hook, "bars": plan["bars"], "kind": plan["kind"],
                "duration": plan["frames"] / plan["fps"], "captions": self._captions(song, {**video, "hook": hook})}

    def _before(self, song_id: str, new: list[dict]) -> list[dict]:
        """What the last videos of this song look like, newest first: the next one has to look different. The earlier
        versions of a video that is made anew come first, and deleted videos count too, for they were seen as well."""
        found, ids = [], {v["id"] for v in new}
        for video in new:
            found += video["past"] or []
        for video in self.store.rows("videos", "song_id = ?", (song_id,), order="created DESC, n DESC"):
            if video["id"] not in ids and len(found) < REMEMBERED:
                found += [_short_facts(video["plan"])] if video["plan"] else (video["past"] or [])[:1]
        return [{k: v for k, v in facts.items() if k != "shown"} for facts in found[:REMEMBERED]]

    def _seen_videos(self) -> list[tuple]:
        """(video, its version) of all videos that somebody may see or has seen, the oldest first: those that are here, and
        those that were posted before they were deleted. One that never went out gives back what it showed."""
        posted = {post["video_id"] for post in self.store.rows("posts", "status = 'posted'", only=("video_id",))}
        videos = self.store.rows("videos", "plan IS NOT NULL OR deleted = 1", order="created, n", only=("id", "rev", "deleted"))
        return [(v["id"], (v["rev"], v["deleted"], getattr(self._top(v["id"]), "n", 0)))
                for v in videos if not v["deleted"] or v["id"] in posted]

    def _look_of(self, video_id: str, version: tuple) -> list[dict]:
        """What a video shows of which clip, as it was saved and as it is open in the editor."""
        known, looks = self._looks.get(video_id, (None, []))
        if known != version:
            video, top = self.store.get("videos", video_id), self._top(video_id)
            if video["deleted"]:
                looks = next(iter(video["past"] or []), {}).get("shown") or []  # one deleted before 1.5 did not keep it
            else:
                looks = [part("planner").shown_in(plan) for plan in (video["plan"], top and top.plan) if plan]
            self._looks[video_id] = version, looks
        return looks

    def _shown(self, but: Collection[str] = ()) -> list[list[dict]]:
        """What the videos show of the clips, over all songs and days, the oldest first: a new one has to show something else."""
        return [*filter(None, (self._look_of(*seen) for seen in self._seen_videos() if seen[0] not in but))]

    def _tries(self, video: dict) -> list[dict]:
        """What this video showed so far, first as it was saved and then in every step in the editor since. Most steps are about
        something else, a text for example, and show the same as the one before."""
        looks: list[dict] = []
        for plan in [video["plan"], *(step.plan for step in self._drafts.get(video["id"], []))]:
            look = plan and part("planner").shown_in(plan)
            if look and look not in looks[-1:]:
                looks.append(look)
        return looks

    def _versions(self, video: dict) -> list[list[dict]]:
        """All that this video showed so far, before it was made anew too, the oldest first. 1.4 did not keep it."""
        return [*filter(None, (*(facts.get("shown") for facts in reversed(video["past"] or [])), self._tries(video)))]

    def _new_footage(self, clips: list[dict]) -> dict:
        """How many seconds of these clips are new and how many were shown. The screen asks every second, so it is only worked
        out again when something changed."""
        now = [(c["id"], c["duration"]) for c in clips], self._seen_videos()
        if self._new_left[0] != now:
            each = part("planner").new_footage(clips, self._shown()).values()
            self._new_left = now, {"fresh": round(sum(f for f, _ in each), 1), "shown": round(sum(s for _, s in each), 1)}
        return self._new_left[1]

    def _choose_clips(self, request: dict, song: dict, count: int, shuffle: random.Random | None) -> list[dict]:
        """shuffle: for a new version of a video, which should not get the same stock clips again."""
        mode, options = request["mode"], {}
        if mode in ("stock", "mix"):
            options["stock"] = self._fetch_stock(request, count, shuffle)
        self._message = "Choosing clips"
        self.clips()
        chosen = self._choose(request, song, options)
        if not chosen:
            raise Refused("I found no clips to use. Add some video clips, then press New version.")
        return chosen

    def _choose(self, request: dict, song: dict, options: dict) -> list[dict]:
        found = part("clips").choose(request["mode"], request["clip_ids"], song["analysis"], options)
        return found if request["mode"] == "pick" else self._without_skipped(found)

    def _without_skipped(self, clips: list[dict]) -> list[dict]:
        skip, number = set(self._skipped()), part("pixabay").number
        return [c for c in clips if number(c["path"]) not in skip] if skip else clips

    def _fetch_stock(self, request: dict, count: int, shuffle: random.Random | None) -> list[dict]:
        pixabay, mode = part("pixabay"), request["mode"]
        how_many = _how_much_stock(mode, count)
        self._message, self._stock_note = "Getting stock clips from Pixabay", None

        def progress(done, total):
            self._message = f"Getting stock clips from Pixabay: {done} of {total}"
            if self._stop.is_set():
                raise Stopped

        try:
            found = pixabay.fetch(self._read_key("pixabay"), request["stock_term"], how_many, progress, skip=self._skipped(),
                                  first=request.get("stock_first") or [], used=self._used_stock(), shuffle=shuffle)
            self._stock_note = pixabay.note()  # why there are fewer than asked for, if there are
            return found
        except Exception as problem:
            why = plain(problem, "I could not get clips from Pixabay. Check your internet, then press New version.")
            if mode == "mix" and any(c["source"] != "pixabay" for c in self.clips()):
                log.warning("stock clips failed, using the folder", exc_info=True)
                self._stock_note = f"These videos only use your own clips. {why}"
                return []
            raise Refused(why) from problem

    # which stock clips there are

    def see_stock(self, typed: str | None) -> dict:
        """What the next videos would get from Pixabay for these words, the best first. The page asks at every pause in
        typing, so a question that is not the newest any more is dropped, and says so with "old". again: asking the same
        once more may help."""
        typed = _text(typed, STOCK_WORDS)
        self._stock_asked = mine = self._stock_asked + 1
        pixabay, key = part("pixabay"), self._read_key("pixabay")
        view = {"clips": [], "wishes": list(part("words").wishes(typed)), "note": None, "again": False}
        if not key:
            return {**view, "note": self._missing(NO_STOCK_KEY)}

        def go_on():
            if self._stop.is_set() or mine != self._stock_asked:
                raise Stopped

        try:
            found = pixabay.find(key, typed, skip=self._skipped(), used=self._used_stock(), go_on=go_on)
        except Stopped:
            return {**view, "old": True}
        except Exception as problem:
            log.warning("could not look for stock clips", exc_info=True)
            return {**view, "note": plain(problem, "I could not look for clips. Check your internet, then try again."),
                    "again": getattr(problem, "kind", "") != "key"}
        if mine == self._stock_asked:  # with trouble it is not all there is, so a batch looks once more
            self._stock_shown = typed, [] if found.trouble else [c["pid"] for c in found.clips]
        return {**view, "note": found.note(), "again": found.trouble is not None, "clips": [
            {"id": c["pid"], "term": c["term"], "seconds": c["duration"], "user": c["user"], "page": c["page_url"]}
            for c in found.clips]}

    def stock_picture(self, clip: str) -> Path | None:
        ids = _list_of_clips([clip])
        return part("pixabay").picture(ids[0]) if ids else None

    def skip_stock(self, clip: str, wish: dict) -> dict:
        """Never use this one again, or do."""
        ids = _list_of_clips([clip])
        if not ids or type(wish.get("skip")) is not bool:
            raise Refused("Press the picture again.")
        self._skip_stock(ids, wish["skip"])
        return {"id": ids[0], "skip": wish["skip"]}

    def _skip_stock(self, ids: list[int], skip: bool = True) -> None:
        if ids:
            with self.store.tx():
                others = [n for n in self._skipped() if n not in ids]
                self.store.set_setting("stock_skip", (others + ids * skip)[-MOST_SKIPPED:])

    def _skipped(self) -> list[int]:
        return self.store.setting("stock_skip") or []

    def _used_stock(self) -> set[int]:
        """Those that are in a video already, or were in one that went out: the next videos get other ones first."""
        number = part("pixabay").number
        videos = self.store.rows("videos", "plan IS NOT NULL", only=("plan",))
        seen = {shot[0] for looks in self._shown() for look in looks for shot in look["shots"]}
        paths = [shot.get("path") or "" for v in videos for shot in v["plan"]["segments"]]
        return {number(path) for path in [*paths, *(c["path"] for c in self._clips if c["id"] in seen)]} - {None}

    def _song_facts(self, song: dict) -> dict:
        """The same facts under the names the other modules may look for."""
        return {**{k: song[k] for k in ("id", "title", "artist", "link", "hashtags", "analysis")},
                "caption": song["caption"] or self.settings()["caption"],
                "path": song["audio"], "song_path": song["audio"], "cover": song["cover"], "cover_path": song["cover"]}

    def _tags(self, song: dict, own: bool = True) -> list[str]:
        return part("words").tags(self._song_facts(song), self.settings()["tags"] if own else [])

    def _captions(self, song: dict, video: dict) -> dict:
        """The words for every platform, except what the person typed: "instagram" in `edited` stands for the caption
        there, "title" and "tags" for those of YouTube."""
        facts, same, edited, out = self._song_facts(song), self.settings()["same_caption"], video["edited"] or [], {}
        for platform in PLATFORMS:
            old = (video["captions"] or {}).get(platform) or {}
            made = part("words").caption(platform, facts, video["hook"], same=same)
            if platform == "youtube":
                made = {**made, "tags": self._tags(song)}
            out[platform] = {**made, **{k: v for k, v in old.items() if _typed(platform, k) in edited}}
        return out

    def _reword(self, video: dict, song: dict) -> None:
        captions, posts = self._captions(song, video), self.store.rows(
            "posts", "video_id = ? AND status != 'cancelled'", (video["id"],))
        # Approved words stay as they were approved. While one post holds on to the video, those of a failed one too: it
        # can only be sent with the words it was approved with, and the screen offers no way to approve it anew.
        locked = any(p["status"] != "failed" for p in posts)
        for post in posts if locked else ():
            captions[post["platform"]] = video["captions"][post["platform"]]
        self.store.update("videos", video["id"], captions=captions)

    def _render(self, video: dict) -> None:
        video_id, mine = video["id"], (video["id"], video["rev"])
        if not self.store.swap("videos", video_id, {"status": "queued", "rev": video["rev"]}, status="rendering"):
            return
        self._progress[video_id] = 0.0
        draft = self.paths.cache_dir() / f"making-{video_id}.mp4"

        def progress(*news):
            self._progress[video_id] = _fraction(news, self._progress.get(video_id, 0.0))
            while self._film_first.is_set() and not (self._stop.is_set() or mine in self._abandoned):
                time.sleep(0.03)  # nothing is lost: it goes on from this very frame
            if self._stop.is_set() or mine in self._abandoned:
                raise Stopped

        try:
            made = part("render").render(video["plan"], str(draft), on_progress=progress)
            self._keep_video(video, Path(made["path"]), made)
            if not self.store.get("videos", video_id)["pictured"]:
                self._picture_cover(video_id)
        except Stopped:
            self.store.swap("videos", video_id, {"status": "rendering", "rev": video["rev"]}, status="queued")
        except Exception as problem:
            if self._stop.wait(.5):  # the Mac is shutting down, and that ended the encoder a moment before it reached us
                self.store.swap("videos", video_id, {"status": "rendering", "rev": video["rev"]}, status="queued")
                return
            log.exception("could not make a video")
            why = plain(problem, "Something went wrong while making this video. Press New version to try again.")
            self.store.swap("videos", video_id, {"status": "rendering", "rev": video["rev"]}, status="failed", error=why)
        finally:
            self._abandoned.discard(mine)
            self._progress.pop(video_id, None)
            for leftover in (draft, self.paths.thumbs_dir() / f"{draft.stem}.jpg"):
                leftover.unlink(missing_ok=True)

    def _keep_video(self, video: dict, made: Path, facts: dict) -> None:
        """Only a finished file ever shows up in the Videos folder."""
        song = self.store.get("songs", video["song_id"])
        thumb = self.paths.thumbs_dir() / f"video-{video['id']}.jpg"
        with self.store.tx():
            now = self.store.get("videos", video["id"])
            if now["deleted"] or now["rev"] != video["rev"] or now["status"] != "rendering":
                return
            # A name whose file is gone still belongs to that video, or this one would go out in its place.
            others = self.store.rows("videos", "deleted = 0 AND path IS NOT NULL AND id != ?", (video["id"],))
            taken = {v["path"].casefold() for v in others}
            if video["path"] and video["path"].casefold() not in taken:
                os.makedirs(os.path.dirname(video["path"]), exist_ok=True)
                kept = Path(shutil.move(made, video["path"]))
            else:
                label = " - ".join(filter(None, (song["artist"], song["title"])))
                kept = place(made, self.paths.videos_dir(),
                             clean_name(f"{label.replace('/', '-')} {video['n']:02d}.mp4"), taken)
            # The artwork or an own picture was drawn when its post was approved, and stays what it was then.
            drawn = (now["pictured"] or "frame-").split("-")[0] != "frame" and self._on_its_way(video["id"])
            if not drawn and facts.get("thumb") and Path(facts["thumb"]) != thumb and Path(facts["thumb"]).exists():
                shutil.move(facts["thumb"], thumb)
            self.store.update("videos", video["id"], status="ready", error=None, path=str(kept),
                              thumb=str(thumb) if thumb.exists() else None, pictured=now["pictured"] if drawn else None,
                              duration=facts.get("duration") or video["duration"])

    # the cover: what people see on the profile

    def _cover_now(self, video: dict) -> tuple[str, int | None, str]:
        """(kind, frame, key) of the cover as it has to be. The key is part of the file's name, so a file never changes:
        a post that was approved keeps its own. Without its artwork or picture it is the usual moment again."""
        chosen, plan = video["cover"] or {}, video["plan"] or {}
        if chosen.get("kind") == "art":
            art = self.store.get("songs", video["song_id"])["cover"]
            if art and Path(art).exists():
                return "art", None, "art-" + hashlib.sha1(art.encode()).hexdigest()[:12]
            if (video["pictured"] or "").startswith("art-"):  # the song was deleted, its cover here was not
                return "art", None, video["pictured"]
        if chosen.get("kind") == "picture" and self._cover_file(video["id"], chosen["key"]).exists():
            return "picture", None, chosen["key"]
        frame = min(chosen["frame"], plan.get("frames", 1) - 1) if chosen.get("kind") == "frame" else _usual_moment(plan)
        return "frame", frame, f"frame-{video['rev']}-{frame}"

    def _cover_file(self, video_id: str, key: str) -> Path:
        return self.paths.thumbs_dir() / f"cover-{video_id}-{key}.jpg"

    def _picture_cover(self, video_id: str) -> Path | None:
        """The JPG of the cover, made now if it is not there yet, and the small one on the screen with it. None when that
        does not work: a cover never holds anything up."""
        with self._cover_lock:
            video = self.store.get("videos", video_id)
            if not video or video["deleted"] or not video["plan"]:
                return None
            kind, frame, key = self._cover_now(video)
            file, thumb = self._cover_file(video_id, key), self.paths.thumbs_dir() / f"video-{video_id}.jpg"
            if file.exists() and video["pictured"] == key:
                return file
            draft = self.uploads / f"{new_id()}.jpg"
            try:
                if not file.exists():
                    if kind == "art":
                        art = self.store.get("songs", video["song_id"])["cover"]
                        part("textart").post_cover(art, str(draft))
                    else:
                        self._draw_frame(video, None, frame, draft, 1080)
                    os.replace(draft, file)
                _shrink(file, thumb, draft)
            except Exception:
                log.warning("could not make a cover", exc_info=True)
                self._no_cover.add((video_id, key))
                return None
            finally:
                draft.unlink(missing_ok=True)
            # Made again meanwhile? Then everybody who asks sees that this is an old one, and it is drawn anew.
            self.store.update("videos", video_id, pictured=key, thumb=str(thumb))
            self._no_cover.discard((video_id, key))
            self._drop_covers(video_id, keep=file)
            return file

    def _drop_covers(self, video_id: str, keep: Path | None) -> None:
        """Earlier covers of this video, except those that belong to a post. keep: None when the video is deleted, for then
        nothing of it is still to go out."""
        used = {(p["options"].get("cover") or {}).get("path") for p in self.store.rows("posts", "video_id = ?", (video_id,))}
        for file in self.paths.thumbs_dir().glob(f"cover-{video_id}-*.jpg"):
            if keep is None or (file != keep and str(file) not in used):
                file.unlink(missing_ok=True)

    def _draw_next_cover(self) -> bool:
        """For videos from before 1.1, and after a song got new artwork."""
        for video in self.store.rows("videos", "status = 'ready' AND deleted = 0 AND plan IS NOT NULL"):
            key = self._cover_now(video)[2]
            if video["pictured"] != key and (video["id"], key) not in self._no_cover and _has_file(video) and not (
                    self._on_its_way(video["id"])):
                self._picture_cover(video["id"])
                return True
        return False

    def _draw_frame(self, video: dict, top: Try | None, frame: int, out: Path, width: int) -> None:
        """One picture of the video, or of the change that is open in the editor. Out of the finished file when there is
        one: that is quick, exactly what people will see, and works without the clips."""
        if not top and video["status"] == "ready" and _has_file(video):
            part("ff").thumbnail(video["path"], str(out), at=max(0.0, (frame - .25) / FPS), width=width)
        else:
            plan = self._on_screen(video, top)
            part("render").picture(plan, frame, str(out), w=width, h=width * 16 // 9)

    def frame_picture(self, video_id: str, frame, width: int = 360) -> Path:
        """One moment of what is on the screen in the editor, for choosing the cover."""
        with self._draft_lock:
            video, top = self._video(video_id), self._top(video_id)
        frame = _moment(frame, top.plan if top else self._plan_of(video))
        name = f"moment-{video_id}-{video['rev']}.{top.n if top else 0}-{frame}-{width}.jpg"
        return self._kept_picture(name, lambda out: self._draw_frame(video, top, frame, out, width))

    def look_picture(self, video_id: str, grade: str, wish: dict) -> Path:
        """One moment with another filter and nothing on top, so that somebody can choose it on their own video."""
        render = part("render")
        if grade not in render.GRADE_NAMES:
            raise Refused("I do not know that filter. Reload the page and try again.", 404)
        with self._draft_lock:
            video, top = self._video(video_id), self._top(video_id)
        plan = {**self._on_screen(video, top), "amount": 1.0}  # each at its strongest, whatever is chosen now
        frame = _moment(wish.get("at") or _usual_moment(plan), plan)
        bare = hashlib.sha1(_film_key({**plan, "grade": "none"}).encode()).hexdigest()  # other words, same picture
        size, name = (render.FILM, "-big") if wish.get("big") else ((), "")  # big: for the one that was chosen, until its film is there
        return self._kept_picture(f"look-{bare}-{frame}-{grade}{name}.jpg", lambda out: render.look(plan, frame, grade, str(out), *size))

    def _kept_picture(self, name: str, draw: Callable[[Path], object]) -> Path:
        """A small picture for the editor. Made once, two at a time, and kept until nobody asked for it for a while."""
        file = self.trying / name
        with self._two_looks:
            with contextlib.suppress(FileNotFoundError):
                os.utime(file)
                return file
            draft = self.trying / f"{new_id()}.jpg"
            try:
                draw(draft)
                os.replace(draft, file)
            except Exception as problem:
                log.warning("could not make a picture of a video", exc_info=True)
                raise Refused(plain(problem, "I could not get that picture out of the video. Try another moment."),
                              409) from problem
            finally:
                draft.unlink(missing_ok=True)
            for old in self.trying.glob("*-*.jpg"):
                with contextlib.suppress(FileNotFoundError):
                    if time.time() - old.stat().st_mtime > KEEP_PICTURES:
                        old.unlink()
        return file

    def cover_picture(self, video_id: str) -> Path | None:
        """The cover, as it will be once the changes in the editor are saved."""
        video, top = self._video(video_id), self._top(video_id)
        if top:
            kind, frame, _ = self._cover_now({**video, "plan": top.plan})
            if kind == "frame":
                return self.frame_picture(video_id, frame, 1080)
        return self._picture_cover(video_id)

    def change_cover(self, video_id: str, wish: dict) -> dict:
        video, top = self._video(video_id), self._top(video_id)
        plan = top.plan if top else self._plan_of(video)
        kind, frame = wish.get("kind"), wish.get("frame")
        if kind == "art":
            if not self.store.get("songs", video["song_id"])["cover"]:
                raise Refused("This song has no cover art yet. Add it to the song first, or use a picture of your own.")
            return self._set_cover(video_id, {"kind": "art"})
        if kind != "frame" or type(frame) is not int or frame < 0:
            raise Refused("Choose a moment of the video, the artwork or a picture of your own.")
        return self._set_cover(video_id, {"kind": "frame", "frame": min(frame, plan["frames"] - 1)})

    def own_cover(self, video_id: str, picture: Path) -> dict:
        self._not_waiting(self._video(video_id), "change")
        ready = self.uploads / f"{new_id()}.jpg"
        try:
            try:
                part("textart").post_cover(str(picture), str(ready))
            except Exception as problem:
                log.warning("could not read a picture", exc_info=True)
                raise Refused("I could not read that picture. Use a JPG or PNG.") from problem
            return self._set_cover(video_id, {"kind": "picture"}, ready)
        finally:
            ready.unlink(missing_ok=True)

    def _set_cover(self, video_id: str, cover: dict | None, picture: Path | None = None) -> dict:
        with self._cover_lock, self.store.tx():
            video = self._video(video_id)
            self._not_waiting(video, "change")
            self._plan_of(video)
            if picture:
                cover = {"kind": "picture", "key": f"own-{new_id()}"}
                shutil.copyfile(picture, self._cover_file(video_id, cover["key"]))
            self.store.update("videos", video_id, cover=cover)
        if not self._picture_cover(video_id):
            self._video(video_id)
            raise Refused("I could not make a cover out of that. Try another moment, or a picture of your own.", 409)
        return self.video_view(self._video(video_id))

    # changing and deleting videos

    def video_file(self, video_id: str, kind: str) -> str | None:
        """The picture outlives the video, because the history of posts still shows it."""
        video = self.store.get("videos", video_id) if kind == "thumb" else self._video(video_id)
        return video and video[kind]

    def _video(self, video_id: str) -> dict:
        video = self.store.get("videos", video_id)
        if not video or video["deleted"]:
            raise Refused("That video is not here any more.", 404)
        return video

    def _plan_of(self, video: dict) -> dict:
        if video["plan"] is None:
            raise Refused("I am still choosing the cuts for this video. Try again in a moment.", 409)
        return video["plan"]

    def _song_of(self, video: dict) -> dict:
        song = self.store.get("songs", video["song_id"])
        if _is_gone(song):
            raise Refused("The song was deleted, so this video cannot be made again.", 409)
        return song

    def _live_posts(self, video_id: str) -> list[dict]:
        return self.store.rows("posts", "video_id = ? AND status NOT IN ('cancelled', 'failed')", (video_id,))

    def _on_its_way(self, video_id: str) -> list[str]:
        return [NAMES[p["platform"]] for p in self._live_posts(video_id) if p["status"] != "posted"]

    def _not_waiting(self, video: dict, verb: str) -> None:
        waiting = self._on_its_way(video["id"])
        if waiting:
            raise Refused(f"This video is on its way to {join(waiting)}. Cancel that post first, then {verb} it.", 409)

    def _must_be_free(self, video: dict, verb: str) -> None:
        """The video a person approved is the video that goes out, so it cannot change after that."""
        self._not_waiting(video, verb)
        live = self._live_posts(video["id"])
        if live and verb != "delete":
            raise Refused(f"This video is already on {join(NAMES[p['platform']] for p in live)}. "
                          "Make a new video instead.", 409)

    def change_video(self, video_id: str, changes: dict) -> dict:
        with self._draft_lock:
            again = False
            with self.store.tx():
                video = self._video(video_id)
                song = self.store.get("songs", video["song_id"])
                self._change_captions(video, song, changes)
                if "hook" in changes:
                    # On top of what is open in the editor, or that would be lost.
                    top, hook = self._top(video_id), _video_text(changes["hook"])  # empty = no words on the video
                    plan = top.plan if top else video["plan"]
                    if plan is None and hook != video["hook"]:
                        # No pictures yet, so the words are all there is. Another rev: what is being planned right now
                        # still has the old ones.
                        words = {"hook": hook, "rev": video["rev"] + 1}
                        self.store.update("videos", video_id, **words, captions=self._captions(song, {**video, **words}))
                    elif plan and hook != plan["hook"]["text"]:
                        self._must_be_free(video, "change")
                        song = self._song_of(video)
                        plan = {**plan, "hook": {**plan["hook"], "text": hook}}
                        self._again(video, **self._planned(_with_art(plan, song), video, song))
                        again = True
            if again:
                self._drafts.pop(video_id, None)
        for worker in ("plan", "make"):  # without pictures the words are part of what is being planned
            self._wake[worker].set()
        return self.video_view(self._video(video_id))

    def _change_captions(self, video: dict, song: dict, changes: dict) -> None:
        """same: "all" is the one text for every place that is not approved yet. keep: for the next videos too."""
        words, given = part("words"), dict(_dict(changes.get("captions")))
        captions, edited = dict(video["captions"] or {}), set(video["edited"] or [])
        live = {p["platform"] for p in self._live_posts(video["id"])}
        everywhere = _dict(given.pop("all", None)).get("caption")
        if set(given) - set(PLATFORMS):
            raise Refused("I do not know that platform.")
        given = {p: dict(_dict(given[p])) for p in PLATFORMS if p in given}
        if isinstance(everywhere, str):
            for platform in [p for p in PLATFORMS if p not in live] or PLATFORMS:
                given[platform] = {**given.get(platform, {}), "caption": everywhere}
        for platform, new in given.items():
            old = {"title": "", "caption": "", **captions.get(platform, {})}
            now = {**old, **{k: _text(new.get(k, old[k]), 10_000) for k in ("title", "caption")}}
            if platform == "youtube" and "tags" in new:
                now["tags"] = new["tags"] = words.clean_tags(new["tags"])
            changed = {k for k in now if now[k] != old.get(k)}
            if not changed:
                continue
            name = NAMES[platform]
            if platform in live:
                raise Refused(f"This video already has a post on {name}. Cancel that first, then change the words.",
                              409)
            if platform == "youtube" and not 0 < len(now["title"]) <= YOUTUBE_TITLE:
                raise Refused(f"A YouTube title needs 1 to {YOUTUBE_TITLE} characters. This one has {len(now['title'])}.")
            if "tags" in changed:
                self._check_tags(now["tags"])
            # Counted the way the platforms count: an emoji is two.
            size = len(now["caption"].encode("utf-16-le")) // 2
            if size > WORD_LIMITS[platform]:
                raise Refused(f"{name} takes up to {WORD_LIMITS[platform]} characters. This one has {size}.")
            captions[platform] = now
            edited |= {_typed(platform, k) for k in changed}
        video["captions"], video["edited"] = captions, sorted(edited)
        self.store.update("videos", video["id"], captions=captions, edited=video["edited"])
        if isinstance(changes.get("same"), bool) and changes["same"] is not self.settings()["same_caption"]:
            self.store.set_setting("same_caption", changes["same"])
            if video["plan"]:
                self._reword(video, song)  # what nobody typed: with or without the link on Facebook
        if changes.get("keep") is True:
            text = everywhere if isinstance(everywhere, str) else next(
                (new["caption"] for new in given.values() if isinstance(new.get("caption"), str)), None)
            if text is not None:
                text, facts = _text(text, 10_000), self._song_facts(song)
                plain_one = words.caption("tiktok", {**facts, "caption": ""})["caption"]
                song["caption"] = "" if text == plain_one else words.template(text, facts)
                self.store.update("songs", song["id"], caption=song["caption"])
                self.store.set_setting("caption", song["caption"])
            if "tags" in given.get("youtube", {}):
                automatic = {t.lower() for t in self._tags(song, own=False)}
                self.store.set_setting("tags", [t for t in given["youtube"]["tags"] if t.lower() not in automatic])

    @staticmethod
    def _check_tags(tags: list[str]) -> None:
        words = part("words")
        long = next((t for t in tags if words.too_long(t)), None)
        if long:
            raise Refused(f"YouTube takes tags of up to {words.TAG} characters. Make this one shorter: {long[:40]}...")
        size = words.tags_size(tags)
        if size > words.TAGS:
            raise Refused(f"YouTube takes up to {words.TAGS} characters of tags, and these have {size}. Take some away.")

    def _again(self, video: dict, **new) -> None:
        """What was tried out in the editor is saved now, or it does not fit any more. Take it out of _drafts once this is
        written. What the video does not show any more is remembered, so that the next version shows something else again."""
        if video["status"] == "rendering":
            self._abandoned.add((video["id"], video["rev"]))
        self._forget_failed(video["id"])
        stays = new["plan"] and part("planner").shown_in(new["plan"])
        gone = [look for look in self._tries(video) if look != stays]
        past = _with_past(video, gone) if gone else video["past"]
        self.store.update("videos", video["id"], status="queued", error=None, rev=video["rev"] + 1, draft=None, past=past, **new)

    def _forget_failed(self, video_id: str) -> None:
        """Failed posts of a video that is made anew, or deleted. What was approved is gone, so Try again can't help any more,
        and nobody has to hear about them. One that may be out all the same stays."""
        for post in self.store.rows("posts", "video_id = ? AND status = 'failed'", (video_id,)):
            if not _may_be_out(post["resume"]):
                self._set_post(post, "cancelled", detail="Its video was made anew or deleted.")

    def remix(self, video_id: str) -> dict:
        with self._draft_lock:
            with self.store.tx():
                video = self._video(video_id)
                self._must_be_free(video, "remake")
                self._song_of(video)  # without it there would be no video any more
                cover = video["cover"] if (video["cover"] or {}).get("kind") != "frame" else None  # that moment is gone
                self._again(video, plan=None, seed=random_bits.randbits(31), cover=cover)
            self._drafts.pop(video_id, None)
            self._unwanted(video_id)
        self._wake["plan"].set()
        return self.video_view(self._video(video_id))

    def delete_video(self, video_id: str) -> dict:
        """Posts that have not gone out will not go out. What is already out stays out, and stays in the history."""
        self._video(video_id)
        for post in self._live_posts(video_id):
            name = NAMES[post["platform"]]
            if post["status"] == "unsure":
                raise Refused(f"First tell me whether this one went out on {name}. You find it in the Calendar.", 409)
            if post["status"] != "posted" and self.cancel_post(post["id"])["status"] in ("sending", "approved"):
                raise Refused(f"This video is being sent to {name} right now. I am stopping that. Delete it again in a "
                              "moment.", 409)
        with self._draft_lock:
            with self.store.tx():
                video = self._video(video_id)
                self._must_be_free(video, "delete")
                self._forget_failed(video_id)
                past = _with_past(video, self._tries(video)[:1])  # as it was saved: that is what went out, if it did
                self.store.update("videos", video_id, deleted=True, plan=None, draft=None, past=past)
                if video["status"] == "rendering":
                    self._abandoned.add((video_id, video["rev"]))
            self._drafts.pop(video_id, None)
            self._unwanted(video_id)
        self._throw_away(video["path"])
        with self._cover_lock:
            self._drop_covers(video_id, keep=None)
        return {"ok": True}

    # ------------------------------------------------------------ the editor: nothing changes until Save

    def _top(self, video_id: str) -> Try | None:
        """What is on the screen in the editor, when it is not the video as it was saved."""
        newest = self._drafts.get(video_id, [])[-1:]  # in one go: this is also asked without the lock
        return newest[0] if newest else None

    def _on_screen(self, video: dict, top: Try | None) -> dict:
        """The plan the editor shows. The artwork from back then may have been replaced: today's is what a change would get.
        A video that is still being made for its post keeps the one it was approved with."""
        if _in_work(video) and self._live_posts(video["id"]):
            return video["plan"]
        return _with_art(top.plan if top else self._plan_of(video), self.store.get("songs", video["song_id"]))

    def _looks_old(self, video: dict) -> bool:
        """The song got other artwork after this video was made, or its words were not in the middle. The editor shows it the
        way it is today, so Next has to make it."""
        plan, song = video["plan"], self.store.get("songs", video["song_id"])
        if self._stands_aside(video):
            return True
        if not plan or not song["cover"] or plan["cover_path"] == song["cover"] or _is_gone(song) or self._live_posts(video["id"]):
            return False
        return _shows_art(plan) or any(shot["clip_id"] == "artwork" for shot in plan["segments"])

    def _stands_aside(self, video: dict) -> bool:
        """Made by 1.2 to 1.5, with wide words a bit to the left. It is made again by itself, unless it is on the calendar, or
        something it needs is gone: then the finished video is better than none."""
        plan = video["plan"]
        return bool(plan) and video["status"] == "ready" and not plan.get("centred") and part("textart").stood_aside(plan) and (
            not _is_gone(self.store.get("songs", video["song_id"])) and not self._live_posts(video["id"])
            and all(Path(shot["path"]).is_file() for shot in plan["segments"]))

    def see_edit(self, video_id: str) -> dict:
        with self._draft_lock:  # not the old plan and the new film, or the other way round
            video, top = self._video(video_id), self._top(video_id)
            plan = self._on_screen(video, top)
            film = self._film_for(video_id, plan)
        song, render = self.store.get("songs", video["song_id"]), part("render")
        view = part("planner").describe(plan, song["analysis"], self._clips)
        seconds = {c["id"]: c["duration"] for c in self._clips}
        for shot in view["segments"]:
            shot["clip_seconds"] = seconds.get(shot["clip_id"], shot.get("clip_seconds"))
        art = song["cover"] and {**_placed(view["art"], plan, "art"), "soft": layers.softens(view["art"])}
        return {**view, "texts": [_placed(text, plan, "text") for text in view["texts"]], "art": art or None,
                "has_art": bool(art), "grades": [[name, label] for name, label in render.GRADE_NAMES.items()],
                "soft": render.SOFT, "n": top.n if top else 0, "changed": bool(top) or self._looks_old(video), "can_undo": bool(top),
                "film": {"key": film.key, "state": film.state, "progress": round(film.progress, 3),
                         "error": film.error and _what_to_press(film.error, top, video, song)}}

    def edit_video(self, video_id: str, change: dict) -> dict:
        """One change, or {"undo": true}. "n" may come with it: the number of what the person was looking at, so that a
        change meant for another version (a second window) does not hit the wrong picture."""
        song = self._heard_for(self.store.get("songs", self._video(video_id)["song_id"]), change)
        if _needs_clips(change) and not self._clips_read:  # the program was just opened
            self.clips()
        with self._draft_lock:
            video, top = self._video(video_id), self._top(video_id)
            self._must_be_free(video, "change")
            plan = top.plan if top else self._plan_of(video)
            if change.get("n") not in (None, top.n if top else 0):
                raise Refused("This video was just changed in another window. Look again, then try once more.", 409)
            if change.get("undo") is True:
                if not top:
                    raise Refused("There is nothing to take back.", 409)
                self._drafts[video_id].pop()
                if not self._drafts[video_id]:
                    del self._drafts[video_id]
            else:
                song = {**self._song_of(video), "analysis": song["analysis"]}
                new = Try(next(self._numbers), self._replan(video, song, plan, change))
                tries = self._drafts.setdefault(video_id, [])
                tries.append(new)
                del tries[:-UNDO]
            top = self._top(video_id)
            self.store.update("videos", video_id, draft=top and top.plan)  # so that closing the program loses nothing
        return self.see_edit(video_id)

    def _replan(self, video: dict, song: dict, plan: dict, change: dict) -> dict:
        known = ("start_bar", "slide", "seconds", "pace", "transitions", "flow", "section", "level", "sections", "segment", "clip_id",
                 "clip", "src_start", "into", "clips", "text", "set", "ending", "art", "fade", "hook", "grade", "amount")
        change = {k: change[k] for k in known if k in change}
        if not change:
            raise Refused("There is nothing to change there.")
        if ("art" in change or change.get("clip_id") == "artwork") and not song["cover"]:
            raise Refused("This song has no cover art yet. Add it to the song first, then choose where it goes.")
        if "seconds" in change:
            change["seconds"] = _seconds(change["seconds"])
        if "hook" in change:
            change["hook"] = {k: v for k, v in _dict(change["hook"]).items()
                              if k in ("text", "style", "pos", "until") and isinstance(v, str)}
        for words in (change.get("hook"), change.get("set")):
            if isinstance(words, dict) and "text" in words:
                words["text"] = _video_text(words["text"])
        if "ending" in change:  # it looks the way they like it from the start
            words = {k: _video_text(v or "") for k, v in _dict(change["ending"]).items() if k in layers.ENDING}
            change["ending"] = {**words, "look": (self.store.setting("_by_hand") or {}).get("ending") or {}}
        clips, shown, tried = self._clips, [], []
        if _needs_clips(change):
            clips, shown = self._clips_for(video, plan, song, change), self._shown([video["id"]])
        if "clips" in change or "segment" in change:  # another version, or another picture: nothing that was there before
            tried = self._versions(video)
        try:
            return part("planner").replan(_with_art(plan, song), self._song_facts(song), song["analysis"], clips, change,
                                          random_bits.randbits(31), shown, tried)
        except Exception as problem:
            log.warning("could not change a plan", exc_info=True)
            raise Refused(plain(problem, "That did not work. Try something else, or press Undo.")) from problem

    def _clips_for(self, video: dict, plan: dict, song: dict, change: dict) -> list[dict]:
        """The clips this video was made from, those it shows now, and one that was picked by hand. Out of what is known of
        the folder: reading what is new in it can take minutes, and every open video would stand still that long."""
        here, asked = [c for c in self._clips if Path(c["path"]).exists()], change.get("clip_id")
        if asked not in [None, "artwork", *(c["id"] for c in here)]:
            raise Refused(CLIP_GONE, 404)
        request = self.store.get("batches", video["batch_id"])["request"]
        try:
            found = self._choose(request, song, {"stock_term": request["stock_term"], "clips": here})
        except Exception:  # those are all gone from the folder
            log.info("choosing clips again", exc_info=True)
            found = []
        shown = {s["clip_id"] for s in plan["segments"]} | {asked}
        return _with_new(found, [c for c in here if c["id"] in shown]) or here

    # the films

    def _film_for(self, video_id: str, plan: dict, next_in_line: bool = True) -> Film:
        """The film of what is on the screen for this video, which is made if it is not there. With the draft lock."""
        key, now = _film_key(plan), time.monotonic()
        film = self._films.get(key)
        if not film or film.state == "failed" and now - film.asked > OPENED_AGAIN:  # its clip may be back
            film = Film(key, plan)
        if self._wanted.get(video_id) is not film:
            self._unwanted(video_id)
            mine = {video_id: film}
            self._wanted = {**self._wanted, **mine} if next_in_line else {**mine, **self._wanted}
        elif next_in_line and now - film.asked > AWAY:
            self._wanted = {**{video: f for video, f in self._wanted.items() if video != video_id}, video_id: film}
        if next_in_line:
            film.asked = now
        others = [old for old in self._films.values() if old.key != key]
        self._films = {f.key: f for f in (*others[1 - FILMS:], film)}
        for old in others[:1 - FILMS]:
            if old.file:
                old.file.unlink(missing_ok=True)
        if film.state == "making":
            self._film_first.set()
            self._wake["film"].set()
        return film

    def _unwanted(self, video_id: str) -> None:
        """Another film took its place, or its video is gone. One that is not finished yet is not finished any more."""
        film = self._wanted.get(video_id)
        self._wanted = {video: f for video, f in self._wanted.items() if video != video_id}
        if film and film.state != "ready" and film not in self._wanted.values() and self._films.get(film.key) is film:
            self._films = {key: f for key, f in self._films.items() if f is not film}

    def _next_film(self) -> Film | None:
        """The newest wish first, then the others that somebody looked at."""
        return next((film for film in reversed(self._wanted.values())
                     if film.state == "making" and self._films.get(film.key) is film), None)

    def _make_film(self) -> bool:
        """The person is waiting for it, so the full versions stand still meanwhile."""
        with self._draft_lock:
            film = self._next_film()
            if not film:
                self._film_first.clear()
                return False
        file = self.trying / f"film-{next(self._numbers)}.mp4"  # one that did not get done never becomes another one

        def progress(*news):
            film.progress = _fraction(news, film.progress)
            if self._stop.is_set() or self._next_film() is not film:
                raise Stopped

        done, why = False, None
        try:
            with self.awake:
                part("render").film(film.plan, str(file), on_progress=progress)
            done = True
        except Stopped:
            film.progress = 0.0
        except Exception as problem:
            log.exception("could not make a film")
            why = plain(problem, "I could not show this.")
        with self._draft_lock:
            if why:
                film.state, film.error = "failed", why
            elif done and self._films.get(film.key) is film:
                film.state, film.progress, film.file = "ready", 1.0, file
            else:
                file.unlink(missing_ok=True)
        return True

    def film_file(self, video_id: str, key: str | None) -> Path | None:
        """The film with that key, so that the page can play one while the next is made. Without a key: the newest."""
        self._video(video_id)
        film = self._films.get(key) if key else self._wanted.get(video_id)
        return film and film.file

    # single things that lie on top

    def text_png(self, wish: dict) -> bytes:
        """One text as it will be on the video, cut out. The page asks for it while somebody types."""
        words = str(wish.get("text") or "")
        if len(words) > MOST_WORDS:
            raise Refused(f"That is too much text for a video. Keep it under {MOST_WORDS} characters.")
        look = {k: wish[k] for k in ("style", "color", "pos") if wish.get(k)}  # pos: the very big words are bigger in the middle
        text = _thing({**layers.TEXT, "text": _video_text(words)}, look, wish, styles=STYLES)
        return self._text_png(tuple(text.items()), _sharpness(wish, text["size"]))

    def _text_png(self, text: tuple, k: float) -> bytes:
        return _png(part("textart").text_png(dict(text), k))

    def art_png(self, song_id: str, wish: dict) -> bytes:
        """The artwork of a song as it will lie over the pictures, cut out."""
        cover = self._song(song_id)["cover"]
        if not cover or not Path(cover).exists():
            raise Refused("This song has no cover art yet.", 404)
        art = _thing(layers.ART, {"layout": wish.get("layout")}, wish, layouts=LAYOUTS)
        return self._art_png(cover, Path(cover).stat().st_mtime_ns, tuple(art.items()), _sharpness(wish, art["size"]))

    def _art_png(self, cover: str, _changed: int, art: tuple, k: float) -> bytes:
        try:
            return _png(part("textart").art_png(cover, dict(art), k))
        except Exception as problem:
            log.warning("could not draw the artwork", exc_info=True)
            raise Refused(plain(problem, "I could not read the artwork. Add it to the song again."), 409) from problem

    def save_edit(self, video_id: str) -> dict:
        with self._draft_lock:
            top, old = self._top(video_id), self._looks_old(self._video(video_id))
            if top or old:
                with self.store.tx():
                    video = self._video(video_id)
                    there = video["status"] in ("queued", "rendering") or video["status"] == "ready" and _has_file(video)
                    if not old and there and top.plan == video["plan"]:  # three filters tried, and back to the first one
                        self.store.update("videos", video_id, draft=None)
                    else:
                        plan, song = self._on_screen(video, top), self._song_of(video)
                        film = self._films.get(_film_key(plan))
                        if film and film.state == "failed":  # the video would fail too
                            raise Refused(_what_to_press(film.error, top, video, song), 409)
                        self._must_be_free(video, "change")
                        self._remember_look(video["plan"], plan)
                        self._again(video, **self._planned(plan, video, song))
                self._drafts.pop(video_id, None)
        self._wake["make"].set()
        return self.video_view(self._video(video_id))

    def _remember_look(self, old: dict, new: dict) -> None:
        """What somebody made of the artwork, of the words at the end and of the fades: the next videos come that way. Only what
        was changed here, for by itself a video has another layout every time."""
        def chosen(thing, keys):
            return {k: thing.get(k) for k in keys}

        kept = self.store.setting("_by_hand") or {}
        before = {t["pos"]: t for t in old.get("texts") or []}
        ending = {t["pos"]: chosen(t, OF_THE_ENDING) for t in new.get("texts") or [] if t["pos"] in layers.ENDING}
        ending = {k: look for k, look in ending.items() if look != chosen(before.get(k, {}), OF_THE_ENDING)}
        art = chosen(new["cover"], OF_THE_ART)
        if art != chosen({**layers.ART, **old["cover"]}, OF_THE_ART) and art["layout"] != "none":
            kept = {**kept, "art": art}
        if new.get("fade", layers.FADE) != old.get("fade", layers.FADE):
            kept = {**kept, "fade": new["fade"]}
        self.store.set_setting("_by_hand", {**kept, "ending": {**kept.get("ending", {}), **ending}})

    def forget_edit(self, video_id: str) -> dict:
        with self._draft_lock:
            self._video(video_id)
            self.store.update("videos", video_id, draft=None)
            self._drafts.pop(video_id, None)
        return {"ok": True}

    def share(self, video_id: str, wish: dict) -> dict:
        """The other videos get what this one has. What is open in the editor counts, here and there: it is what the
        person sees. Videos that are approved stay as they are. changed: how many are different now, making: how many of
        those are made again, left: how many could not get it."""
        what, others = set(_list(wish.get("what"))), [v for v in dict.fromkeys(_list(wish.get("video_ids"))) if v != video_id]
        if not what or what - {"words", "caption", "title", "tags", "look", "art", "cover"}:
            raise Refused("Choose what the other videos should get.")
        free, left, changed, making = [], set(), set(), 0
        if "art" in what and not self._clips_read:  # the program was just opened
            self.clips()
        with self._draft_lock:
            source = self._video(video_id)
            source["plan"] = self._on_screen(source, self._top(video_id))
            videos = [v for v in (self.store.get("videos", other) for other in others) if v and not v["deleted"]]
            for video in videos:
                if video["status"] != "failed":
                    self._plan_of(video)  # say so before anything is changed
            for video in videos:
                top, new = self._top(video["id"]), None
                plan = top.plan if top else video["plan"]
                try:
                    if plan and not self._live_posts(video["id"]):
                        new = self._shared_plan(source, video, plan, what)
                    else:
                        plan = None
                except Refused:  # its song was deleted, for example
                    plan = None
                if not plan:
                    left.add(video["id"])
                    continue
                free.append(video["id"])
                if "art" in what and _shows_art(source["plan"]) and not self.store.get("songs", video["song_id"])["cover"]:
                    left.add(video["id"])  # there is none to show
                with self.store.tx():
                    before, posted = video["captions"], what & {"caption", "title", "tags"}
                    if posted:
                        self._share_post_words(source, video, (new or plan)["hook"]["text"], posted)
                    if new:
                        self._again(video, **self._planned(new, video, self.store.get("songs", video["song_id"])))
                    elif posted:
                        self._reword(video, self.store.get("songs", video["song_id"]))
                    if new or self._video(video["id"])["captions"] != before:
                        changed.add(video["id"])
                if new:
                    self._drafts.pop(video["id"], None)
                    making += 1
        if "cover" in what:
            changed |= {other for other in free if self._share_cover(source, other)}
        self._wake["make"].set()
        return {"changed": len(changed), "making": making, "left": len(left)}

    def _shared_plan(self, source: dict, video: dict, plan: dict, what: set[str]) -> dict | None:
        """None when this video does not have to be made again."""
        song, model, change = self.store.get("songs", video["song_id"]), source["plan"], {}
        if "look" in what:
            look, now = ({"grade": p.get("grade") or "none", "amount": p.get("amount", 1.0)} for p in (model, plan))
            if look != now:
                change |= look
        if "art" in what and song["cover"]:
            art, now = {k: model["cover"][k] for k in layers.ART if k in model["cover"]}, {**layers.ART, **plan["cover"]}
            if type(art.get("from")) is int and art.get("to") is None:  # near the end, also when this video is shorter
                art["from"] = max(0, art["from"] + plan["frames"] - model["frames"])
            else:
                art = layers.in_time(art, model["frames"], plan["frames"])
            if any(now[k] != art[k] for k in art):
                change["art"] = art
        def words_for(p):
            new = {**p, **(part("planner").words_of if "words" in what else part("planner").ending_of)(model, p)}
            here = self.store.get("songs", source["song_id"])["title"]
            for text in new["texts"]:  # another song has another name
                if text["pos"] == "above" and text["text"] == here:
                    text["text"] = song["title"]
            return new
        ending = "art" in what and song["cover"] and "from" in plan["cover"] and "from" in model["cover"] and any(
            text["pos"] in layers.ENDING for p in (model, plan) for text in p.get("texts") or [])  # they stand right at it
        same_words = "words" not in what and not ending or _on_top(words_for(plan)) == _on_top(plan)
        if same_words and not change:
            return None
        song = self._song_of(video)
        new = self._replan(video, self._heard_for(song, change), plan, change) if change else _with_art(plan, song)
        return new if same_words else words_for(new)

    def _share_post_words(self, source: dict, video: dict, hook: str, what: set[str]) -> None:
        """What was typed goes along, with the name of the other song and the other line in the right places. What was
        automatic there becomes automatic here too."""
        words, captions = part("words"), {platform: dict(texts) for platform, texts in video["captions"].items()}
        here, there = (self._song_facts(self.store.get("songs", v["song_id"])) for v in (source, video))
        typed, youtube = set(source["edited"] or []), source["captions"]["youtube"]
        edited = set(video["edited"] or []) - what - (set(PLATFORMS) if "caption" in what else set())
        if "caption" in what:
            for platform in typed & set(PLATFORMS):
                text = source["captions"][platform]["caption"]
                if source["song_id"] != video["song_id"]:
                    text = words.fill(words.template(text, here), there)
                captions[platform]["caption"] = text
                edited.add(platform)
        if "title" in what & typed:
            pattern = words.template(youtube["title"], here, source["plan"]["hook"]["text"])
            captions["youtube"]["title"] = words.youtube_title(words.fill(pattern, there, hook))
            edited.add("title")
        if "tags" in what & typed:
            captions["youtube"]["tags"] = youtube["tags"]
            edited.add("tags")
        video["captions"], video["edited"] = captions, sorted(edited)
        self.store.update("videos", video["id"], captions=captions, edited=video["edited"])

    def _share_cover(self, source: dict, other: str) -> bool:
        """The kind of cover. Each video keeps a moment of its own, for the same one says nothing about another video."""
        kind, _, key = self._cover_now(source)
        try:
            video, new = self._video(other), {"kind": "art"} if kind == "art" else None
            was = self._cover_now(video)
            if kind == "frame" == was[0] or kind != "picture" and self._cover_now({**video, "cover": new}) == was:
                return False
            self._set_cover(other, new, self._cover_file(source["id"], key) if kind == "picture" else None)
            return True
        except (Refused, OSError):
            log.warning("could not pass a cover on", exc_info=True)  # deleted or approved a blink ago
            return False

    # ------------------------------------------------------------ approving

    def approve(self, request: dict) -> dict:
        """The only way a post is ever created. All of it goes through, or none of it. A video may still be in the making: the
        editor has played it, and its post waits for the finished file, see _due."""
        if request.get("previewed") is not True:
            raise Refused("Watch the videos first, then tick the box that says you have watched them.")
        if request.get("consent") is not True:
            raise Refused("Tick the box that says you have watched them, then press the button again.")
        platforms = [p for p in PLATFORMS if p in _list(request.get("platforms"))]
        if not platforms or len(platforms) != len(set(_list(request["platforms"]))):
            raise Refused("Pick at least one place to post.")
        videos = [self._ready_video(v, soon=True) for v in dict.fromkeys(_list(request.get("video_ids")))]
        if not videos:
            raise Refused("Pick at least one video.")
        self._all_saved(videos)
        options = {"tiktok": self._tiktok_choices(request.get("tiktok"))} if "tiktok" in platforms else {}
        when = request.get("when")
        for platform in platforms:
            # YouTube's week may be over since the last look. A planned post can wait for a sign-in, this one would fail.
            self._must_be_connected(platform, f"Open Connections to fix that, or switch {NAMES[platform]} off.",
                                    look=(platform, when) == ("youtube", "now"))
        if when == "schedule":
            slots = self._slots(request, videos, platforms)
        elif when == "now":
            slots = [(i, p, None) for i in range(len(videos)) for p in platforms]
        else:
            raise Refused("Choose Right now, or pick a day and time.")
        for video in videos:
            if not (_in_work(video) and self._cover_now(video)[0] == "frame"):
                self._picture_cover(video["id"])  # nearly always there already
        routes, now, made = self.settings()["routes"], self.now(), []
        with self._draft_lock, self.store.tx():
            # Checked again in here, so two clicks at the same moment cannot both get through.
            self._not_twice(videos, platforms)
            videos = [self._ready_video(v["id"], soon=True) for v in videos]
            self._all_saved(videos)
            covers = [self._approved_cover(v) for v in videos]
            for platform in platforms:
                self._not_too_many(platform, [t for _, p, t in slots if p == platform], now)
            first = self.store.count("posts")
            for seq, (i, platform, at) in enumerate(slots, first):
                video, post = videos[i], new_id()
                words = video["captions"].get(platform) or {}
                extra = {**options.get(platform, {}), **covers[i],
                         **({"tags": words["tags"]} if platform == "youtube" and words.get("tags") else {})}
                made.append(post)
                self.store.insert(
                    "posts", id=post, video_id=video["id"], platform=platform, route=routes[platform],
                    status="approved", at=iso(at) if at else None, title=words.get("title") or "",
                    caption=words.get("caption") or "", idem_key=f"{post}-1",
                    options={"duration": video["duration"], "rev": video["rev"],
                             "account": self._connections[platform].get("account"), **extra},
                    resume={}, extra={}, tries=0, cancel=False, seq=seq, created=iso(now))
                self.store.event("approved", post, f"{NAMES[platform]}, {iso(at) if at else 'now'}")
            self._remember_post(request, videos, platforms, options)
        self._wake["send"].set()
        return {"posts": [self.post_view(self._post(p)) for p in made]}

    def _remember_from_before(self) -> None:
        """Somebody who posted before 1.1: what they chose for their last posts is still written on those."""
        posts = self.store.rows("posts", order="created DESC, seq DESC")
        if not posts:
            return
        together = [p for p in posts if p["created"] == posts[0]["created"]]  # approved with one press
        last = {"platforms": [p for p in PLATFORMS if any(x["platform"] == p for x in together)],
                "when": "schedule" if together[0]["at"] else "now"}
        tiktok = next((p["options"] for p in posts if p["platform"] == "tiktok" and p["options"].get("privacy")), None)
        if tiktok:
            kept = ("privacy", "allow_comment", "allow_duet", "allow_stitch", "commercial")
            last["tiktok"] = {"account": tiktok.get("account"), **{k: tiktok.get(k) for k in kept}}
        self.store.set_setting("last_post", last)

    def _last_post_in_minutes(self) -> None:
        """1.1 only knew "vary the time a little", and how often each place got a video. Now it is minutes and a calendar."""
        last = self.store.setting("last_post") or {}
        if "cadence" in last or type(last.get("vary")) is bool:
            last.pop("cadence", None)
            self.store.set_setting("last_post", {**last, "vary": 15 if last.get("vary") else 0})

    def _remember_post(self, request: dict, videos: list[dict], platforms: list[str], options: dict) -> None:
        """The next time starts with the same answers. What did not come up this time stays as it was before."""
        last = {**(self.store.setting("last_post") or {}), "platforms": platforms, "when": request["when"]}
        if request["when"] == "schedule":
            times = Counter(_on_the_wall(request["times"][v["id"]]).strftime("%H:%M") for v in videos)
            last |= {"time": times.most_common(1)[0][0], "vary": request.get("vary", 0)}
        if "tiktok" in options:
            kept = ("privacy", "allow_comment", "allow_duet", "allow_stitch", "commercial")
            known = self._connections["tiktok"]
            last["tiktok"] = {"account": known.get("account") or known.get("name"),
                              **{k: options["tiktok"][k] for k in kept}}
        self.store.set_setting("last_post", last)

    @staticmethod
    def _all_saved(videos: list[dict]) -> None:
        """What is open in the editor is not what would go out, so that has to be settled first."""
        for video in videos:
            if video["draft"]:
                raise Refused(f"{_named(video)} {NOT_SAVED}", 409)

    def _approved_cover(self, video: dict) -> dict:
        """The cover goes along like the words: a later one does not change it. Without one the platform takes its own."""
        kind, frame, key = self._cover_now(video)
        file = self._cover_file(video["id"], key)
        # A moment comes out of the finished file, so with that one, see _render and _send.
        soon = kind == "frame" and (_in_work(video) or not video["pictured"] and (video["id"], key) not in self._no_cover)
        # The artwork or an own picture is what it was, also when the video was finished just now and pictured is empty.
        there = file.exists() and (video["pictured"] == key or kind != "frame")
        if not soon and not there:
            if (video["id"], key) in self._no_cover or not video["plan"]:
                return {}
            raise Refused(f"The cover of {_named(video)} was changed just now. Press the button again.", 409)
        # The middle of the frame: at its edge a player may show the one before it, which can be another picture.
        moment = {"ms": int((frame + .5) * 1000 / FPS)} if kind == "frame" else {}
        return {"cover": {"kind": kind, "path": str(file), **moment}}

    def _ready_video(self, video_id, no_file: str = "Press New version on it, or delete it.", soon: bool = False) -> dict:
        """soon: also one that has its cuts and only has to be finished."""
        video = self._video(str(video_id))
        if soon and _in_work(video):
            return video
        if video["status"] == "failed":
            raise Refused(f"{_named(video)} could not be made. Press New version on it, or delete it.", 409)
        if video["status"] != "ready":
            raise Refused(f"{_named(video)} is still being made. Wait until it is ready, then press the button again.", 409)
        if not Path(video["path"]).exists():
            raise Refused(f"The file for {_named(video)} is gone from your Videos folder. {no_file}", 409)
        return video

    def _tiktok_choices(self, given) -> dict:
        given = _dict(given)
        privacy, commercial = given.get("privacy"), given.get("commercial") or "none"
        if not isinstance(privacy, str) or not re.fullmatch(r"[A-Z_]{3,40}", privacy):
            raise Refused("Choose who can see your videos on TikTok. TikTok wants you to pick this yourself.")
        if commercial not in ("none", "brand_organic", "brand_content"):
            raise Refused("Choose whether the TikTok video promotes something.")
        if commercial == "brand_content" and privacy == "SELF_ONLY":
            raise Refused("TikTok does not allow paid promotion on a video only you can see. Choose who can see it again.")
        return {"privacy": privacy, "commercial": commercial, "previewed": True, "consent": True,
                **{k: given.get(k) is True for k in ("allow_comment", "allow_duet", "allow_stitch")}}

    def _slots(self, request: dict, videos: list[dict], platforms: list[str]) -> list[tuple[int, str, datetime]]:
        """When every post goes out: at the time the person picked for its video, or up to `vary` minutes from there."""
        vary, now, wanted = request.get("vary", 0), self.now(), _dict(request.get("times"))
        if type(vary) is not int or not 0 <= vary <= MOST_VARY:
            raise Refused(f"Vary the time by 0 to {MOST_VARY} minutes.")
        today, slots, taken = now.astimezone(self.tz).replace(tzinfo=None), [], set()
        for i, video in enumerate(videos):
            wall = _on_the_wall(wanted.get(video["id"]))
            if not wall:
                raise Refused(f"Pick a day and a time for {_named(video)}.", video_id=video["id"])
            try:
                if abs(wall - today) > FURTHEST:  # also where the calendar of the computer ends
                    raise Refused("That is more than a year away. Pick an earlier day." if wall > today else GONE_BY)
                mine = plan_times(wall, platforms, vary, self.tz, now, self.rng, taken)
                if not mine:
                    raise Refused(TOO_FAR)
            except Refused as problem:
                which = f"{_named(video)}, {wall:%A} {wall.day} {wall:%B} at {wall:%H:%M}: " if len(videos) > 1 else ""
                raise Refused(f"{which}{problem}", video_id=video["id"]) from None
            slots += [(i, platform, at) for platform, at in mine]
        if "facebook" in platforms and "facebook" not in [platform for _, platform, _ in slots]:
            raise Refused("Facebook only takes posts up to 29 days ahead. Pick an earlier day, or switch Facebook off.")
        return slots

    def _not_twice(self, videos: list[dict], platforms: list[str]) -> None:
        for video in videos:
            again = [NAMES[p["platform"]] for p in self._live_posts(video["id"]) if p["platform"] in platforms]
            if again:
                raise Refused(f"{_named(video)} already has a post on {join(again)}, so nothing was added. "
                              "Press the button again to post the rest.", 409)

    def _not_too_many(self, platform: str, slots: list[datetime | None], now: datetime) -> None:
        most = PER_DAY.get(platform)
        if not most:
            return
        others = self.store.rows("posts", "platform = ? AND status NOT IN ('cancelled', 'failed') AND "
                                          "(created > ? OR at > ?)", (platform, iso(now - DAY), iso(now - DAY)))
        going_out = [parse_iso(p["at"] or p["created"]) for p in others] + [t or now for t in slots]
        approved = [parse_iso(p["created"]) for p in others] + [now] * len(slots)
        # Facebook and YouTube also count the uploads themselves, whatever day the video is for.
        n = max(busiest_day(going_out), busiest_day(approved) if platform != "tiktok" else 0)
        if n > most:
            way_out = "Put some on another day" if any(slots) and busiest_day(going_out) > most else "Wait a day"
            raise Refused(f"{NAMES[platform]} takes at most {most} videos a day from a program, and this would make "
                          f"{n}. {way_out}, or switch {NAMES[platform]} off.")

    def _must_be_connected(self, platform: str, way_out: str, look: bool = False) -> None:
        if look or not self._connections.get(platform, {}).get("ok"):
            self.check_connections((platform,))
        now = self._connections.get(platform, {})
        if not now.get("ok"):
            why = now.get("detail") or f"{NAMES[platform]} is not connected."
            raise Refused(why if platform in self._keys_refused else f"{why} {way_out}", 409)

    # ------------------------------------------------------------ sending

    def _publisher(self, platform: str, route: str | None = None):
        settings = self.settings()
        if route:  # a post stays with the route it was approved on, even if the setting changed since
            settings["routes"] = {**settings["routes"], platform: route}
        settings["zernio_accounts"] = self.zernio_accounts()
        return part("publish").get(platform, settings)

    def zernio_accounts(self) -> dict:
        """The accounts whose names are on the screen, not whichever ones happen to work. Before there is a name: the ones
        that came along from the Mac."""
        return {**self.store.setting("_accounts", {}),
                **{p: c["account"] for p, c in self._connections.items() if c.get("account") and c["route"] == "zernio"}}

    def _post(self, post_id: str) -> dict:
        post = self.store.get("posts", post_id)
        if not post:
            raise Refused("That post is not here any more.", 404)
        return post

    def _set_post(self, post: dict, status: str, **new) -> bool:
        """Moves a post on, unless something else moved it first."""
        done = self.store.swap("posts", post["id"], {"status": post["status"]}, status=status, **new)
        if done:
            self.store.event(status, post["id"], f"{NAMES[post['platform']]}. {new.get('detail') or ''}".strip())
        return done

    def _due(self) -> dict | None:
        """The next post to hand over. Scheduled ones go up right away too: the platform keeps them until their
        time, so the Mac can be off by then. One whose video is still being made lets the others go first."""
        now, posts = self.now(), self.store.rows("posts", "status = 'approved'", order="cancel DESC, COALESCE(at, ''), seq")
        making = {v["id"] for v in self.store.rows("videos", "status IN ('queued', 'rendering')")} if posts else set()
        self._soon = False
        for post in posts:
            at, next_try = parse_iso(post["at"]), parse_iso(post["next_try"])
            if next_try and next_try > now:
                continue
            if post["cancel"]:  # taking one back can't wait
                return post
            close = at and now < at < now + TOO_CLOSE.get(post["platform"], 3 * MINUTE)
            if close or post["video_id"] in making and not (at and now - at > LATE):
                self._soon = True
                continue
            return post
        return None

    def _stay_up(self, wanted: bool) -> None:
        """From the moment a post waits for its video until it is handed over, in one go: a phone in a pocket dozes off in the
        smallest gap between the two, and then nothing sends the post."""
        if wanted is not self._staying_up:
            self._staying_up = wanted
            self.awake.__enter__() if wanted else self.awake.__exit__(None, None, None)

    def _send(self) -> bool:
        self._keep_in_line()
        post = self._due()
        self._stay_up(bool(post) or self._soon)
        if not post:
            return False
        if not self.store.swap("posts", post["id"], {"status": "approved"}, status="sending", detail=None,
                               tries=post["tries"] + 1, next_try=None):
            return True
        post = self._post(post["id"])  # as it is now: a moment ago it could still be moved or cancelled
        name, at, now = NAMES[post["platform"]], parse_iso(post["at"]), self.now()
        video = self.store.get("videos", post["video_id"])
        before = dict(post["resume"] or {})
        if not _may_be_out(before):  # else the sender has to look first
            if video and video["status"] == "failed":  # then there may still be a file, but of the version before
                self._set_post(post, "failed", extra={**(post["extra"] or {}), "no_video": True},
                               detail=f"The video {_what_helps(video)}")
                return True
            making = bool(video) and video["status"] in ("queued", "rendering")
            if not making and not _has_file(video):
                self._set_post(post, "failed", detail=f"The video file is gone from your Videos folder. {PUT_BACK}")
                return True
            if at and now - at > LATE:  # a pile of late posts all at once is not what was approved
                self._set_post(post, "failed", detail=TOO_LATE)
                return True
            if making:  # it was too late a moment ago, and was moved since. Its file is not there yet, or is the one from before
                if not self.store.swap("posts", post["id"], {"status": "sending", "cancel": False}, status="approved",
                                       tries=post["tries"] - 1):
                    self._set_post(post, "cancelled", cancel=False, detail="Cancelled before it went out.")
                return True

        def stop_here() -> None:
            if self._stop.is_set() or (at and self.now() - at > LATE) or self._post(post["id"])["cancel"]:
                raise Stopped

        def save(state: dict) -> None:
            nonlocal before
            self.store.update("posts", post["id"], resume=state)
            # The step these notes are about has not been taken yet, so this is a safe place to stop. But if the post
            # may have been out before it, and still may, nobody has looked: the answer has to come first.
            if self._stop.is_set() or not (_may_be_out(before) and _may_be_out(state)):
                stop_here()
            before = state

        cover = (post["options"].get("cover") or {}).get("path")
        if cover and not Path(cover).exists():  # approved before the video was finished, and closed right after that
            self._picture_cover(video["id"])
        out = part("publish").Outgoing(
            platform=post["platform"], video_path=video["path"], title=post["title"], caption=post["caption"],
            when=at if at and at > now else None, idem_key=post["idem_key"], options=post["options"],
            cancelled=post["cancel"], resume=dict(before), save=save, stop_here=stop_here)
        try:
            with self.awake:
                result = self._publisher(post["platform"], post["route"]).send(out)
        except Stopped:
            if self._stop.is_set():
                pass  # stays "sending"
            elif self._post(post["id"])["cancel"]:
                self._set_post(post, "cancelled", cancel=False, detail="Cancelled before it went out.")
            else:
                self._set_post(post, "failed", detail=TOO_LATE)
        except Exception as problem:
            self._send_failed(post, problem, name)
        else:
            self._sent(post, result)
        return True

    def _keep_in_line(self) -> None:
        """After Try again, waiting for its turn does not make a post late. Hours with the Mac off do."""
        now = self.now()
        with self.store.tx():
            for post in self.store.rows("posts", "status = 'approved' AND cancel = 0 AND at IS NOT NULL"):
                if post["options"].get("again") == post["at"] and MINUTE < now - parse_iso(post["at"]) <= LATE:
                    self.store.update("posts", post["id"], at=iso(now), options={**post["options"], "again": iso(now)})

    def _send_failed(self, post: dict, problem: Exception, name: str) -> None:
        told = isinstance(problem, part("publish").PublishError)
        if not told:
            log.exception("sending hit a problem nobody expected")
        else:
            log.warning("%s, try %s: %s [%s]", name, post["tries"], scrub(str(problem)), getattr(problem, "code", ""))
        now, at, code = self._post(post["id"]), parse_iso(post["at"]), getattr(problem, "code", "")
        # The notes know how far it got, also when it was the program itself that broke.
        maybe, retryable = (problem.maybe_sent, problem.retryable) if told else (_may_be_out(now["resume"]), False)
        signed_out, to_fix = getattr(problem, "reconnect", False), bool(getattr(problem, "url", None))
        # Asked before, and the person said it is not there. Without that account there is nothing more to find out.
        answered = _elsewhere(problem) and (now["extra"] or {}).get("elsewhere")
        left, too_early = now["cancel"] and (now["resume"] or {}).get("left"), False
        if left:
            # "Not there, leave it". Nobody can see a planned one before its time, so until then that is no answer, and if
            # it was said before then, it is asked once more. Zernio may hold it even longer, until somebody signs in again.
            over = self._its_time_is_over(now) and (_elsewhere(problem) or (signed_out and now["route"] == "direct"))
            answered = over and self._its_time_is_over(now, parse_iso(left))
            too_early = over and not answered
        maybe = maybe and not answered
        again = None
        # A post with a time of its own has until then, however long the internet, the Mac's yes to the keys, a new
        # sign-in or a payment takes. "Now" and Try again are for somebody who is waiting to hear how it went.
        patient = code == "locked" or (not maybe and at and post["options"].get("again") != post["at"])
        # Nobody can see it there before its time, so until then asking the person is no use: go on looking.
        ahead = at and at > self.now()
        if (retryable and (ahead or post["tries"] <= len(RETRY_WAITS))) or (
                patient and (retryable or signed_out or to_fix)):
            asked = 0 if maybe else getattr(problem, "retry_after", None) or 0  # looking can't wait that long
            again = self.now() + timedelta(seconds=max(_wait(post["tries"]), asked))
        only_the_look = again and (ahead or code not in ("", "unsure"))  # no answer to that one
        if maybe and now["cancel"] and not too_early and (left or not _elsewhere(problem)):
            self._take_back_later(post, problem)
        elif maybe and not only_the_look:
            self._set_post(post, "unsure", cancel=False, extra={**(now["extra"] or {}), "elsewhere": _elsewhere(problem)},
                           detail=plain(problem, f"Something broke while sending this to {name}. "
                                                 f"Look on {name}: is it there?"))
        elif now["cancel"]:
            self._set_post(post, "cancelled", cancel=False, detail="Cancelled before it went out.")
        elif again and (maybe or not (at and again - at > LATE)):  # too late by then: say what is wrong right away
            self._set_post(post, "approved", next_try=iso(again), extra={**(now["extra"] or {}), "attention": to_fix},
                           detail=f"{_only_why(problem)} I will try again {self._say(again)}.")
        else:
            # A flat no may be about the uploaded copy itself, so "Try again" must upload a fresh one. But only when the
            # notes agree that nothing is out: they are what keeps a second try from posting twice.
            stale = not retryable and not signed_out and not _may_be_out(now["resume"])
            why = (f"This was for another {name} account than the one connected now. Press Leave it, then post the "
                   "video again.") if answered else plain(problem, f"Something broke while sending this to {name}. Press "
                                                                   "Try again.")
            self._set_post(post, "failed", detail=why, **({"resume": {}} if stale else {}))
        self._notice_login(post, problem)

    def _sent(self, post: dict, result) -> None:
        # A post that was found again keeps the day its video really went up: Zernio only keeps that for a week.
        uploaded = parse_iso(((result.extra or {}).get("upload") or {}).get("at")) or self.now()
        self._set_post(post, _status(result), remote_id=result.remote_id or None, url=result.url or None,
                       detail=scrub(result.detail or "") or None, extra=result.extra or {}, uploaded=iso(uploaded))
        now = self._post(post["id"])
        if now["cancel"] and now["status"] in ("scheduled", "processing", "posted"):
            self._undo(now)
        elif now["cancel"] and now["status"] == "failed":
            self._set_post(now, "cancelled", cancel=False, detail="Cancelled before it went out.")
        elif now["cancel"] and now["status"] == "unsure":  # there is a question to answer first
            self.store.update("posts", post["id"], cancel=False)

    def _take_back_later(self, post: dict, problem: Exception) -> None:
        """No answer is not a no: a cancelled post is looked for until there is one."""
        again = self.now() + timedelta(seconds=_wait(post["tries"]))
        self._set_post(post, "approved", next_try=iso(again), detail=(
            f"I could not take this back yet. {_only_why(problem)} I will try again {self._say(again)}."))

    def _undo(self, post: dict) -> None:
        """Cancel was pressed too late to stop the upload. Take the post back, if that is still possible."""
        name = NAMES[post["platform"]]
        if post["status"] == "posted":
            why = "It went out before I could take it back."
        else:
            try:
                self._publisher(post["platform"], post["route"]).cancel(post["remote_id"], post["extra"] or {})
            except part("publish").PublishError as problem:
                self._notice_login(post, problem)
                if problem.retryable or problem.reconnect:
                    return self._take_back_later(post, problem)
                why = f"I could not cancel this. {plain(problem, '')}"
            else:
                self._set_post(post, "cancelled", cancel=False, detail="Cancelled before it went out.")
                return
        why += f" Look on {name}, and delete it there if you do not want it."
        self.store.update("posts", post["id"], cancel=False, detail=why,
                          extra={**(post["extra"] or {}), "not_cancelled": why})  # so that no later look wipes it

    def _say(self, when: datetime) -> str:
        here, today = when.astimezone(self.tz), self.now().astimezone(self.tz).date()
        return f"at {here:%H:%M}" if here.date() == today else f"on {here:%A} at {here:%H:%M}"

    # what the person can do with a post

    def cancel_post(self, post_id: str) -> dict:
        with self._post_lock:
            post = self._post(post_id)
            name = NAMES[post["platform"]]
            if post["status"] == "unsure":
                raise Refused(f"First tell me whether this one went out on {name}.", 409)
            if post["status"] == "approved" and _may_be_out(post["resume"]) and self.store.swap(
                    "posts", post_id, {"status": "approved"}, cancel=True, tries=0, next_try=None,
                    detail=_taking_back(name)):
                self._wake["send"].set()
                return self.post_view(self._post(post_id))
            if post["status"] in ("draft", "approved", "failed") and self._set_post(
                    post, "cancelled", detail="Cancelled."):
                return self.post_view(self._post(post_id))
            post = self._post(post_id)  # it may have started sending a moment ago
            if post["status"] == "sending":
                self.store.swap("posts", post_id, {"status": "sending"}, cancel=True, detail="Stopping the upload.")
            elif post["status"] == "posted":
                raise Refused(f"This one is already out. Delete it on {name} if you do not want it.", 409)
            elif post["status"] in ("scheduled", "processing"):
                try:
                    self._publisher(post["platform"], post["route"]).cancel(post["remote_id"], post["extra"] or {})
                except part("publish").PublishError as problem:
                    self._notice_login(post, problem)
                    raise Refused(f"{name} did not let me cancel this. {plain(problem, '')}", 409) from problem
                self.store.swap("posts", post_id, {"status": ("scheduled", "processing")}, status="cancelled",
                                detail="Cancelled.")
                self.store.event("cancelled", post_id, name)
        return self.post_view(self._post(post_id))

    def retry_post(self, post_id: str) -> dict:
        post = self._post(post_id)
        if post["status"] == "failed" and _may_be_out(post["resume"]):
            self.check_connections((post["platform"],))  # signed out, nobody could see what became of the last try
        with self._post_lock, self._draft_lock:
            post = self._post(post_id)
            if post["status"] == "approved":  # waiting for its next try: do that now
                self.store.swap("posts", post_id, {"status": "approved"}, next_try=None)
            elif post["status"] == "unsure":
                raise Refused("First look whether it went out, then choose It posted or Send again.", 409)
            elif post["status"] != "failed":
                raise Refused("This post does not need another try.", 409)
            else:
                video = self._ready_video(post["video_id"], PUT_BACK, soon=True)
                self._all_saved([video])
                if self._changed_since(post, video):
                    raise Refused("This post has an older version of the video or its words. Press Leave it, "
                                  "then watch the video and post it again.", 409)
                self._must_be_connected(post["platform"], "Open Connections to fix that first.")
                self._send_again(post)
        self._wake["send"].set()
        return self.post_view(self._post(post_id))

    def _changed_since(self, post: dict, video: dict) -> bool:
        words, options = video["captions"].get(post["platform"]) or {}, post["options"]
        cover = self._cover_file(video["id"], self._cover_now(video)[2])
        return (options.get("rev", video["rev"]) != video["rev"]
                or (post["title"], post["caption"]) != (words.get("title") or "", words.get("caption") or "")
                # Not there in posts from before 1.1, and none to compare then.
                or options.get("tags", words.get("tags")) != words.get("tags")
                or "cover" in options and options["cover"]["path"] != str(cover))

    def resolve_post(self, post_id: str, answer: dict) -> dict:
        with self._post_lock:
            post = self._post(post_id)
            if post["status"] != "unsure":
                raise Refused("This post is not waiting for an answer any more.", 409)
            if answer.get("posted") is True:
                self._set_post(post, "posted", detail="You said it is out.")
            elif answer.get("posted") is False:
                leave = answer.get("leave") is True
                notes = post["resume"] = {**(post["resume"] or {}), "left": leave and iso(self.now())}
                if leave or (post["extra"] or {}).get("unconfirmed"):
                    notes["looked"] = True  # so that the sender does not come back with that question
                if leave:  # a planned one can't be seen yet either, so like after any other cancel: look, and take it back
                    self._set_post(post, "approved", cancel=True, tries=0, next_try=None, resume=notes,
                                   detail=_taking_back(NAMES[post["platform"]]))
                else:
                    self._send_again(post)
                self._wake["send"].set()
            else:
                raise Refused("Choose It posted, Send again, or Not there, leave it.")
        return self.post_view(self._post(post_id))

    def _send_again(self, post: dict) -> None:
        """Keeps the key and the notes of the last try: if that one did get through after all, the sender finds out
        and does not post it a second time."""
        at, options = post["at"], post["options"]
        if at and parse_iso(at) <= self.now() + NOTICE.get(post["platform"], MINUTE):
            at = iso(self.now())  # not the old day: the calendar shows a post where it went out
            options = {**options, "again": at}  # see _keep_in_line
        try:
            self._set_post(post, "approved", at=at, options=options, resume=post["resume"], tries=0, next_try=None,
                           cancel=False, detail=None)
        except sqlite3.IntegrityError:
            raise Refused(f"This video already has a new post on {NAMES[post['platform']]}.", 409) from None

    def move_post(self, post_id: str, change: dict) -> dict:
        try:
            when = datetime.fromisoformat(str(change.get("when")))
        except ValueError:
            raise Refused("Pick a date and a time.") from None
        when = (when if when.tzinfo else when.replace(tzinfo=self.tz)).astimezone(timezone.utc)
        with self._post_lock:
            post = self._post(post_id)
            check_time(post["platform"], when, self.now())
            if post["status"] == "approved" and _may_be_out(post["resume"]):  # it may be there with its old time
                self.store.swap("posts", post_id, {"status": "approved"}, next_try=None)
                self._wake["send"].set()
                raise Refused(f"I am still finding out whether this one is on {NAMES[post['platform']]} already. "
                              "Try again in a few minutes.", 409)
            if post["status"] in ("draft", "approved"):
                moved = self._set_post(post, post["status"], at=iso(when), next_try=None, detail=None)
            elif post["status"] == "scheduled":
                moved = self._move_remote(post, when)
            else:
                moved = False
            if not moved:
                raise Refused("This post can no longer be moved.", 409)
        self._wake["send"].set()
        return self.post_view(self._post(post_id))

    def _move_remote(self, post: dict, when: datetime) -> bool:
        publisher, extra = self._publisher(post["platform"], post["route"]), post["extra"] or {}
        try:
            result = publisher.move(post["remote_id"], extra, when)
            if result is None:  # not possible over there: take it back, then send it with the new time
                self._ready_video(post["video_id"], "Put it back, then move the post again.")
                publisher.cancel(post["remote_id"], extra)
                return self._set_post(post, "approved", at=iso(when), resume={}, idem_key=_next_key(post),
                                      remote_id=None, extra={}, tries=0, next_try=None, detail=None)
        except part("publish").PublishError as problem:
            self._notice_login(post, problem)
            if problem.retryable:
                self._unclear.add(post["id"])
            raise Refused(f"{NAMES[post['platform']]} did not let me move this. {plain(problem, '')}", 409) from problem
        return self._set_post(post, _status(result), at=iso(when), remote_id=result.remote_id or post["remote_id"],
                              url=result.url or post["url"], detail=result.detail or None,
                              extra={**extra, **(result.extra or {}), "not_cancelled": None})

    # ------------------------------------------------------------ keeping an eye on things

    _next_posts = _next_connections = _next_far = 0.0
    _new_logins = False  # for everything, and nobody has looked yet what they can do
    _posts_by: datetime | None = None

    def _tend(self) -> bool:
        clock, wanted = time.monotonic(), self._refresh_wanted.is_set()
        self._refresh_wanted.clear()
        if wanted and part("secrets").refused():
            self._ask_for_keys()
        if wanted or not self._next_connections:  # a "no" may only be a Keychain that was locked, so look again
            for name in [n for n, there in self.keys().items() if not there]:
                self._read_key(name)
        self._look_for_logins(clock)
        if wanted or clock >= self._next_connections:
            self._next_connections = clock + 1800
            if self._new_logins:
                for platform in PLATFORMS:
                    self._forget_connection(platform)
                self._new_logins = False
            self.check_connections()
            # Never a clear answer yet, because of the internet: do not leave somebody with "Not connected" for half an hour.
            if any(known.get("passing") for known in list(self._connections.values())):
                self._next_connections = clock + 60
        # Also by the clock on the wall: the other one stands still while the Mac sleeps, and what Zernio held meanwhile has
        # to be looked at before somebody signs in.
        if wanted or clock >= self._next_posts or self.now() >= self._posts_by:
            wait = 20 if self._going_out() else 180
            self._next_posts, self._posts_by = clock + wait, self.now() + timedelta(seconds=wait)
            everything = wanted or clock >= self._next_far
            if everything:  # posts whose time is still far away only need a look now and then
                self._next_far = clock + 6 * 3600
            self._check_posts(everything)
            self._renew_media()
        if wanted:
            self._refresh_done.set()
        return False

    def _going_out(self) -> bool:
        """Somebody is waiting to see a post appear: look often in the first quarter of an hour."""
        now, posts = self.now(), self.store.rows("posts", "status IN ('processing', 'scheduled')")
        return any(now - 15 * MINUTE < parse_iso(p["at"] or p["uploaded"] or p["created"]) <= now for p in posts)

    def _ask_for_keys(self) -> None:
        """The Mac was told not to hand over the keys. Check again brings its question back."""
        secrets = part("secrets")
        secrets.ask_again()
        for name in KEYS:
            self._read_key(name)
        if not secrets.refused():
            for post in self.store.rows("posts", "status = 'approved'"):
                if secrets.REFUSED in (post["detail"] or ""):  # it only waited for this
                    self.store.swap("posts", post["id"], {"status": "approved"}, next_try=None)
            self._wake["send"].set()

    def _look_for_logins(self, clock: float) -> None:
        """Somebody is signing in on another page right now. Notice it here by itself."""
        for platform, until in list(self._signing_in.items()):
            if clock < until:
                self.check_connections((platform,))
            if clock >= until or self._connections.get(platform, {}).get("ok"):
                self._signing_in.pop(platform, None)

    def refresh(self) -> dict:
        """Waits a little for the answers; a long list simply carries on in the background."""
        self._refresh_done.clear()
        self._refresh_wanted.set()
        self._wake["tend"].set()
        self._wake["look"].set()
        return {"ok": True, "done": self._refresh_done.wait(10)}

    def _check_posts(self, everything: bool, signing_in: str | None = None) -> None:
        """signing_in: only what Zernio has for this platform, and when it does not answer, that is an error."""
        soon = self.now() + 2 * MINUTE
        posts = [p for p in self.store.rows("posts", "status IN ('processing', 'scheduled')", order="at, seq")
                 if p["remote_id"] and (everything or p["status"] == "processing" or not p["at"]
                                        or parse_iso(p["at"]) <= soon or p["id"] in self._unclear
                                        or (p["extra"] or {}).get("cover_waits"))  # it goes there while we look
                 and (not signing_in or (p["platform"], p["route"]) == (signing_in, "zernio"))]
        for i, post in enumerate(posts):
            if i >= 20 and self._stop.wait(1.1):  # Zernio takes 60 questions a minute
                return
            try:
                result = self._publisher(post["platform"], post["route"]).status(post["remote_id"], post["extra"] or {})
            except part("publish").PublishError as problem:
                log.info("could not check a post: %s", scrub(problem))
                known = self._connections.get(post["platform"], {})
                missed = known.get("lost") and known["route"] == post["route"]
                if signing_in and problem.retryable:
                    raise
                if _elsewhere(problem):
                    self._unclear.discard(post["id"])  # an answer too, and in three minutes it is still the same
                    self._out_of_sight(post, plain(problem, ""))
                elif getattr(problem, "code", "") in ("not_connected", "no_client") and self._its_time_is_over(
                        post) and not missed:  # after a new Google key there is a sign-in to come, and then the answer
                    name = NAMES[post["platform"]]  # its login was thrown away, and nobody has to make a new one
                    self._out_of_sight(post, f"{name} is not connected any more, so I can't see what became of this. "
                                             f"Look on {name}: is it there?")
                continue
            self._unclear.discard(post["id"])
            status, extra = _status(result), {**(post["extra"] or {}), **(result.extra or {})}
            if extra.get("needs_reconnect") and self._connections.get(post["platform"], {}).get("ok"):
                if result.state == "failed":  # that was at its time, and somebody may have signed in again since
                    self.check_connections((post["platform"],))
                else:
                    self._lost(post["platform"], scrub(result.detail or ""))
            new = {"url": result.url or post["url"], "extra": extra,
                   "detail": scrub(result.detail or "") or extra.get("not_cancelled")}
            due, there = parse_iso(post["at"]), parse_iso(extra.get("scheduled_for"))
            again = post["options"].get("again") == post["at"]  # then over there it still has its old time
            meant = due if again or not there else there  # it may have been moved, see below
            if status == "scheduled" and extra.get("attention") and meant and self.now() - meant > LATE:
                self._take_back_held(post, extra, bool(signing_in))
                continue
            if status in ("scheduled", "posted") and due and there and abs(there - due) > MINUTE and not again:
                new["at"] = iso(there)  # it was moved, and the answer never got here
            if status == "failed" and extra.get("gone") and post["route"] == "zernio" and not (due and due > self.now()):
                status = "unsure"  # gone from Zernio says nothing about the app itself, and its time has come
            same = {k: post[k] for k in ("status", "remote_id", "at") if post[k]}  # not moved meanwhile
            with self._post_lock:  # gone because it is being taken back right now? Then that is written down first
                if status != post["status"]:
                    if self.store.swap("posts", post["id"], same, status=status, **new):
                        self.store.event(status, post["id"], f"{NAMES[post['platform']]}. {new['detail'] or ''}".strip())
                elif any(new[k] != post[k] for k in new):
                    self.store.swap("posts", post["id"], same, **new)

    def _take_back_held(self, post: dict, extra: dict, signing_in: bool) -> None:
        """Zernio holds the posts of a signed-out account and sends them all the moment somebody signs in again. Days
        late and all at once is not what was approved, so whatever is too late is taken back."""
        with self._post_lock:
            now = self._post(post["id"])
            if any(now[k] != post[k] for k in ("status", "remote_id", "at")):
                return  # moved or cancelled while Zernio was being asked
            try:
                self._publisher(post["platform"], post["route"]).cancel(post["remote_id"], extra)
            except part("publish").PublishError as problem:
                log.info("could not take a held post back: %s", scrub(problem))
                if signing_in and problem.retryable:
                    raise
                return  # it is looked at again in a few minutes
            self._set_post(post, "failed", detail=HELD_TOO_LONG, resume={}, idem_key=_next_key(post), remote_id=None,
                           extra={})

    def _its_time_is_over(self, post: dict, when: datetime | None = None) -> bool:
        """And it had a while to show up there. when: was it over at that moment?"""
        return parse_iso(post["at"] or post["created"]) < (when or self.now()) - 15 * MINUTE

    def _out_of_sight(self, post: dict, why: str) -> None:
        """It went to an account that is no longer connected here, so only the person can see what becomes of it."""
        same, old = {"status": post["status"], "remote_id": post["remote_id"]}, post["extra"] or {}
        if self._its_time_is_over(post):
            if self.store.swap("posts", post["id"], same, status="unsure", detail=why, extra={**old, "elsewhere": True}):
                self.store.event("unsure", post["id"], f"{NAMES[post['platform']]}. {why}")
        elif post["detail"] != why:
            self.store.swap("posts", post["id"], same, detail=why, extra={**old, "attention": True})

    def _fading(self) -> list[tuple[datetime, dict]]:
        """Scheduled posts whose video Zernio may throw away before they go out, with the day that happens."""
        out = []
        for post in self.store.rows("posts", "status = 'scheduled' AND at IS NOT NULL AND uploaded IS NOT NULL"):
            until = parse_iso(post["uploaded"]) + MEDIA_LIFE
            if (post["extra"] or {}).get("media_kept") is False and parse_iso(post["at"]) > until:
                out.append((until, post))
        return sorted(out, key=lambda pair: pair[0])

    def _to_renew(self) -> list[dict]:
        """The ones whose video has to be uploaded again now. Not for a signed-out account: Zernio would refuse it. One
        that waits half an hour after a bad connection counts too: closing the app now would leave it out."""
        now = self.now()
        return [post for until, post in self._fading()
                if until - now <= MEDIA_LIFE - RENEW_AFTER and self._no_renew.get(post["id"], now) <= now
                and not self._signed_out(post) and _has_file(self.store.get("videos", post["video_id"]))]

    def _renew_media(self) -> None:
        began = self.now()
        while not self._stop.is_set():
            ready = [p for p in self._to_renew() if self._renew_later.get(p["id"], began) <= self.now()]
            if not ready:
                return
            post = ready[0]
            publisher, video = self._publisher(post["platform"], post["route"]), self.store.get("videos", post["video_id"])
            try:
                with self.awake:
                    result = publisher.refresh_media(post["remote_id"], post["extra"], video["path"])
            except part("publish").PublishError as problem:
                log.info("could not upload a waiting video again: %s", scrub(problem))
                if problem.retryable:  # the others need their turn too
                    self._renew_later[post["id"]] = self.now() + 30 * MINUTE
                    return
                self._no_renew[post["id"]] = self.now() + 360 * MINUTE
                if problem.reconnect:  # when it is signed out, the red line comes now, and the others wait for that too
                    self.check_connections((post["platform"],))
            else:
                self.store.swap("posts", post["id"], {"status": "scheduled", "remote_id": post["remote_id"]},
                                uploaded=iso(self.now()), remote_id=result.remote_id or post["remote_id"],
                                extra={**post["extra"], **(result.extra or {})})
            # A month of videos takes a while. Somebody who signs in or presses Check again meanwhile does not wait for it.
            # And the posts that are due are looked at in between, above all when the Mac slept halfway.
            self._look_for_logins(time.monotonic())
            if self._refresh_wanted.is_set() or self.now() - began > 3 * MINUTE:
                return

    # ------------------------------------------------------------ keys and connections

    def keys(self) -> dict:
        """Which keys are there, never what they are. Only what was noted: the screen asks every second or two, and to
        look for real can make the Mac ask the person for a password, with everything waiting for the answer."""
        noted = self.store.setting("_keys", {})
        return {name: noted.get(name, False) for name in KEYS}

    def _read_key(self, name: str) -> str | None:
        """Looks for real, and corrects the note."""
        value = part("secrets").get(name)
        if value or not part("secrets").refused():  # after a no, "not there" means nothing
            self._note_key(name, bool(value))
        return value

    @staticmethod
    def _missing(why: str) -> str:
        """For a key that is not there, unless it is only the Mac that did not hand it over."""
        return part("secrets").REFUSED if part("secrets").refused() else why

    def _note_key(self, name: str, there: bool) -> None:
        with self.store.tx():
            noted = self.store.setting("_keys", {})
            if noted.get(name) is not there:
                self.store.set_setting("_keys", {**noted, name: there})

    def save_key(self, name: str, body: dict) -> dict:
        value = _text(body.get("value"), 500)
        if name not in ("pixabay", "zernio"):
            raise Refused("I do not know that key.", 404)
        if not value:
            raise Refused("Paste the key first.")
        ok, message = part("pixabay").check(value) if name == "pixabay" else part("publish.zernio").check_key(value)
        if ok:
            part("secrets").set(name, value)
            self._note_key(name, True)
            if name == "zernio":
                self.check_connections()
        return {"ok": bool(ok), "message": scrub(message).replace(value, "***")}

    def save_youtube_client(self, body: dict) -> dict:
        client, secret = _text(body.get("client_id"), 300), _text(body.get("client_secret"), 300)
        if not client or not secret:
            raise Refused("Paste both the client ID and the client secret.")
        self._ask(part("publish.youtube").save_client, client, secret)
        self._read_key("youtube_client")
        self.check_connections(("youtube",))  # a new key ends the old login, and what was wrong with that one
        return {"ok": True, "message": "Saved. Now press Connect."}

    def connect_youtube(self, redirect_uri: str) -> dict:
        return {"url": self._ask(part("publish.youtube").begin, redirect_uri)}

    def finish_youtube(self, query: dict) -> dict:
        info = self._ask(part("publish.youtube").finish, query)
        self.check_connections(("youtube",))
        return info

    def save_facebook(self, body: dict) -> dict:
        given = [_text(body.get(k), 1000) for k in ("app_id", "app_secret", "user_token")]
        if not all(given):
            raise Refused("Paste all three: the app ID, the app secret and the token.")
        pages = self._ask(part("publish.facebook").list_pages, *given)
        self._read_key("facebook")
        return {"pages": [{"id": p["id"], "name": p["name"]} for p in pages]}

    def connect_facebook(self, body: dict) -> dict:
        info = self._ask(part("publish.facebook").choose_page, _text(body.get("page_id"), 100))
        self.check_connections(("facebook",))
        return info

    def connect_zernio(self, platform: str) -> dict:
        if platform not in PLATFORMS:
            raise Refused("I do not know that platform.", 404)
        if not self._read_key("zernio"):
            raise Refused(self._missing("Paste your Zernio key first. The place for it is under Connections."))
        # The sign-in makes Zernio send all it holds at once, so what is too late by now is taken back first.
        self._ask(self._check_posts, False, platform)
        url = self._ask(self._publisher(platform, "zernio").connect_url, platform)
        if not url:  # Zernio could connect it without asking the person anything
            self.check_connections((platform,))
        else:
            self._signing_in[platform] = time.monotonic() + 900
        return {"url": url}

    def disconnect(self, platform: str) -> dict:
        if platform not in PLATFORMS:
            raise Refused("I do not know that platform.", 404)
        route, working = self.settings()["routes"][platform], bool(self._connections.get(platform, {}).get("ok"))
        waiting = 0
        for post in self.store.rows("posts", "platform = ? AND status IN ('approved', 'sending', 'scheduled', "
                                             "'processing')", (platform,)):
            if post["status"] == "processing" and self._its_time_is_over(post):
                continue  # it hangs over there, and waiting does not change that
            # Throwing a broken login away leaves the posts that are over there where they are. Not at Zernio: there the
            # whole account goes, and its posts with it.
            waiting += post["status"] in ("approved", "sending") or working or post["route"] == route == "zernio"
        stopping = self.store.count("posts", "platform = ? AND status = 'approved' AND cancel = 1", (platform,))
        if stopping and not working:
            raise Refused(f"I still have to take back {many(stopping, 'post')} for {NAMES[platform]}. Press Connect again, "
                          "so I can finish that.", 409)
        if waiting:
            one = waiting == 1
            raise Refused(f"{many(waiting, 'post')} for {NAMES[platform]} still {'has' if one else 'have'} to go out. " + (
                "Cancel or wait for that first." if working else
                f"Press Connect again to keep {'it' if one else 'them'}, or cancel {'it' if one else 'them'} first."), 409)
        publisher = self._publisher(platform)
        if route == "zernio" and self.store.setting("_other"):  # it goes for both devices, with what the other one has planned
            ours = {post["remote_id"] for post in self.store.rows("posts", "remote_id IS NOT NULL")}
            theirs = len(set(self._ask(publisher.waiting)) - ours)
            if theirs:
                raise Refused(f"{many(theirs, 'post')} for {NAMES[platform]} that {'was' if theirs == 1 else 'were'} not made "
                              f"here still {'has' if theirs == 1 else 'have'} to go out. First cancel {'it' if theirs == 1 else 'them'} "
                              f"on your {OTHER}, or at zernio.com.", 409)
        self._ask(publisher.disconnect)
        self._forget_connection(platform)
        self.check_connections((platform,))
        return {"ok": True}

    @staticmethod
    def _ask(call: Callable, *args):
        """Runs something from publish/ and turns its plain-word errors into an answer for the screen."""
        try:
            return call(*args)
        except part("publish").PublishError as problem:
            raise Refused(plain(problem, "That did not work. Try again."), 502 if problem.retryable else 400) from problem

    def check_connections(self, platforms: tuple = PLATFORMS) -> None:
        for platform in platforms:
            with self._checking[platform]:
                self._check_connection(platform)
        self.store.set_setting("_connections", self._connections)

    def _check_connection(self, platform: str) -> None:
        route = self.settings()["routes"][platform]
        try:
            info = self._publisher(platform, route).check()
        except Exception:
            log.exception("could not check %s", platform)
            info = {"ok": False, "name": "", "detail": "I could not check this. Try again in a few minutes."}
        key = "zernio" if route == "zernio" else {"youtube": "youtube_client"}.get(platform, platform)
        if not info.get("passing") and bool(info["ok"]) is not self.keys()[key]:
            self._read_key(key)  # working without a key, or not working with one: is the note still right?
        refused = not info["ok"] and part("secrets").refused() and info.get("detail") == part("secrets").REFUSED
        if refused and not self.keys()[key]:  # none was ever saved, so there is nothing to read
            refused, info = False, {**info, "detail": f"{NAMES[platform]} is not connected yet."}
        (self._keys_refused.add if refused else self._keys_refused.discard)(platform)
        before = self._connections.get(platform, {})
        if not info["ok"] and info.get("passing") and before.get("route") == route and (
                before.get("ok") or self._ran_out(platform)):
            return  # no internet for a moment is not the same as signed out, and nothing new about one that ran out
        lost = not info["ok"] and bool(before.get("ok") or before.get("lost"))
        now = {"route": route, "ok": bool(info["ok"]), "lost": lost,
               "detail": scrub(info.get("detail") or ""),
               "name": info.get("name") or (before.get("name") if lost else "") or "",
               "account": info.get("account") or (before.get("account") if lost else None)}
        if info.get("code"):
            now["code"] = info["code"]
        if info.get("passing"):
            now["passing"] = True
        if platform == "tiktok" and now["ok"]:
            now["privacy_options"] = self._privacy_options() or before.get("privacy_options")
        self._connections[platform] = now
        if now["ok"] and not before.get("ok"):  # what waited for this goes on right away, and no longer says "Connect again"
            for post in self.store.rows("posts", "status = 'approved' AND platform = ?", (platform,)):
                self.store.swap("posts", post["id"], {"status": "approved"}, next_try=None,
                                **({} if post["cancel"] else {"detail": None}))
            # Those at Zernio say it too, and one whose time is far away would only be looked at in a few hours.
            self._unclear |= {p["id"] for p in self.store.rows("posts", "status = 'scheduled' AND platform = ?", (platform,))
                              if (p["extra"] or {}).get("attention")}
            self._no_renew.clear()  # it was refused because of the login, and may have only hours left
            self._next_posts = 0.0
            self._wake["send"].set()
            self._wake["tend"].set()

    def _privacy_options(self) -> list[str] | None:
        """TikTok wants the screen to offer what this account may choose, and nothing else."""
        try:
            return [p["value"] for p in self._publisher("tiktok").limits()["privacy"]] or None
        except part("publish").PublishError:
            return None

    def _signed_out(self, post: dict) -> bool:
        """Only known for the way the platform is connected now."""
        return post["route"] == self.settings()["routes"][post["platform"]] and not self._connections.get(
            post["platform"], {}).get("ok")

    def _notice_login(self, post: dict, problem: Exception) -> None:
        """A login that turns out to be gone shows under Connections at once, with the button that helps."""
        if getattr(problem, "reconnect", False) and post["route"] == self.settings()["routes"][post["platform"]]:
            self._lost(post["platform"], plain(problem, ""), getattr(problem, "code", ""))

    def _lost(self, platform: str, why: str, code: str = "") -> None:
        before = self._connections.get(platform, {"route": self.settings()["routes"][platform], "name": "", "lost": True})
        if not (before.get("ok") or before.get("lost")):
            return  # the person disconnected it, so nobody misses it
        self._connections[platform] = {**before, "ok": False, "detail": why, "code": code, "lost": True}
        self.store.set_setting("_connections", self._connections)

    def _ran_out(self, platform: str) -> bool:
        """The weekly end of YouTube's own login, see WEEKLY."""
        known = self._connections.get(platform, {})
        return (platform, known.get("route"), known.get("code")) == ("youtube", "direct", "signed_out")

    def _forget_connection(self, platform: str) -> None:
        with self._checking[platform]:  # a check that is under way still answers for the old one
            self._connections.pop(platform, None)

    # the same logins on the phone, see logins.py

    def logins_shown(self) -> dict:
        """The window has just shown them (macapp.py), so from now on a phone may have them too."""
        self.store.set_setting("_other", True)
        return {"ok": True}

    def scan_logins(self) -> dict:
        raise Refused("Only a phone can scan the code.", 404)

    def keep_logins(self, body: dict) -> dict:
        raise Refused("Only a phone can scan the code.", 404)

    def start_over(self) -> None:
        """There are new logins for everything. Which of them work is looked up in the background (_tend): without internet that
        takes a minute, and nobody should have to wait for it."""
        for name in KEYS:
            self._read_key(name)
        self._new_logins = True
        self._refresh_wanted.set()
        self._wake["tend"].set()

    for_trying = False  # the second copy on a phone, see android/README.md

    def news(self) -> dict:
        return part("news").look(self)

    def phone_app(self) -> dict:
        return part("news").phone_app(self)

    # ------------------------------------------------------------ opening things, and closing

    def open(self, body: dict) -> dict:
        what = body.get("what")
        if what == "pexels":
            url = part("clips").pexels_search_url(_text(body.get("term"), 100) or "city night")
            webbrowser.open(url)
            return {"ok": True, "url": url}
        folders = {"clips": self.paths.clips_dir, "videos": self.paths.videos_dir}
        if what not in folders:
            raise Refused("I do not know what to open.")
        folder = str(folders[what]())
        opener = shutil.which("open" if sys.platform == "darwin" else "xdg-open")
        if not opener or subprocess.run([opener, folder], capture_output=True, timeout=15).returncode:
            raise Refused(f"I could not open the folder. You can find it here: {folder}", 500)
        return {"ok": True}

    def uploading(self) -> int:
        """Posts this Mac still has to hand over or to take back, or whose video it has to upload again. Staying open does
        not help one that waits for a sign-in."""
        return len(self._to_renew()) + len(self._on_the_way())

    def _on_the_way(self) -> list[dict]:
        return [p for p in self.store.rows("posts", "status IN ('sending', 'approved')")
                if p["status"] == "sending" or p["cancel"] or not self._signed_out(p)]

    def _stay_open(self, videos: int, making: int) -> str:
        """What to do while videos are on their way. making: how many of them are not finished yet."""
        what = "uploading finishes" if not making else "your video is finished and uploaded" if making == 1 else (
            "your videos are finished and uploaded")
        return f"Keep Mr. Postman open until {what}: {many(videos, 'video')} to go."

    def quit(self, force: bool) -> dict:
        n = self.uploading()
        back = self.store.count("posts", "status IN ('sending', 'approved') AND cancel = 1")
        if n and not force:
            has = lambda count: f"{many(count, 'post')} still {'has' if count == 1 else 'have'}"
            left = [f"{has(n - back)} to be uploaded."] * (n > back) + [f"{has(back)} to be taken back."] * (back > 0)
            raise Refused(f"{' '.join(left)} Keep Mr. Postman open until that is done, or close it anyway and it will carry "
                          "on next time.", 409, uploading=n)
        return {"ok": True}

    # ------------------------------------------------------------ what the screen sees

    def song_view(self, song: dict) -> dict:
        kept = ("id", "title", "artist", "link", "hashtags", "status", "error", "confirmed", "created")
        # The screen asks for this every second or two, so the finder's own notes (thousands of numbers) stay here.
        heard = song.get("analysis") and {k: v for k, v in song["analysis"].items()
                                          if k not in ("level", "heard_drops", *NOTED)}
        if heard:
            heard["busy"] = part("beats").busy(song["analysis"])
        view = {**{k: song.get(k) for k in kept}, "caption": song.get("caption") or "", "has_cover": bool(song.get("cover")),
                "analysis": heard}
        if song["status"] == "analysing":
            view["progress"] = round(self._progress.get(song["id"], 0.0), 3)
        return view

    def clip_views(self, clips: list[dict]) -> list[dict]:
        """fresh, shown: how many seconds of it are new, and how many some video showed."""
        kept, new = ("id", "name", "duration", "width", "height", "hdr", "source"), part("planner").new_footage(clips, self._shown())
        return [{**{k: clip.get(k) for k in kept}, "thumb": f"/api/clips/{clip['id']}/thumb",
                 "fresh": round(new[clip["id"]][0], 2), "shown": round(new[clip["id"]][1], 2)} for clip in clips]

    def video_view(self, video: dict) -> dict:
        kept = ("id", "song_id", "batch_id", "status", "error", "hook", "captions", "duration", "bars", "kind", "rev",
                "created")
        done = 1.0 if video["status"] == "ready" else 0.0
        kind, frame, _ = self._cover_now({**video, "plan": video["draft"] or video["plan"]})  # as the editor shows it
        return {**{k: video.get(k) for k in kept}, "progress": round(self._progress.get(video["id"], done), 3),
                "cover": {"kind": kind, **({"frame": frame} if kind == "frame" else {})},
                # Another text here = another picture at /thumb and /cover.
                "picture": video.get("pictured"), "unsaved": bool(video.get("draft")) or self._stands_aside(video),
                "planned": video.get("plan") is not None}  # before that there are words, and no pictures to change

    def post_view(self, post: dict, video: dict | None = None) -> dict:
        """hook is there so the history still reads well after a video was deleted."""
        video = video or self.store.get("videos", post["video_id"]) or {}
        kept = ("id", "video_id", "platform", "route", "status", "url", "detail", "created")
        return {**{k: post.get(k) for k in kept}, "when": post["at"], "hook": video.get("hook"), "song_id": video.get("song_id"),
                "cancelling": post["cancel"] and post["status"] in ("approved", "sending"),
                # YouTube puts it out by itself, also while nobody is signed in here to see it. Zernio would hold it.
                "unseen": (post["platform"], post["route"], post["status"]) == ("youtube", "direct", "scheduled")
                and self._its_time_is_over(post) and self._signed_out(post)}

    def state(self) -> dict:
        if time.monotonic() - self._clips_read > LOOK_AGAIN:
            self._wake["look"].set()  # files dropped into the folder show up by themselves
        videos = self.store.rows("videos", order="created, n")
        posts = self.store.rows("posts", order="seq")
        by_id = {v["id"]: v for v in videos}
        here = [v for v in videos if not v["deleted"]]
        # What "Auto from my folder" would use: stock clips only when there is nothing else (see clips.choose).
        clips = [c for c in self._clips if c["source"] != "pixabay"] or self._without_skipped(self._clips)
        began = self._clips_began
        reading = began is not None and time.monotonic() - began > 1
        return {
            "version": VERSION, "home": str(self.paths.home()), "timezone": str(self.tz),
            "songs": [self.song_view(s) for s in self.store.rows("songs", "deleted = 0", order="created, rowid")],
            "clips": {"count": len(clips), "seconds": round(sum(c["duration"] or 0 for c in clips), 1),
                      "problems": self._clip_problems, "reading": reading, **self._new_footage(clips)},
            "videos": [self.video_view(v) for v in here],
            "posts": [self.post_view(p, by_id.get(p["video_id"])) for p in posts],
            "jobs": {"rendering": next((v["id"] for v in here if v["status"] == "rendering"), None),
                     "queued": sum(v["status"] == "queued" for v in here),
                     "sending": self.uploading(), "renewing": len(self._to_renew()),
                     "message": self._message or ("Looking at your new clips" if reading else None)},
            "connections": {p: self._connection_view(p) for p in PLATFORMS},
            "keys": self.keys(), "settings": self.settings(), "alerts": self._alerts(posts, by_id),
            "other": self.store.setting("_other", False),  # a second device has the same logins
        }

    def _connection_view(self, platform: str) -> dict:
        known = not self._new_logins and self._connections.get(platform) or {
            "ok": False, "name": "", "detail": "Checking...", "checking": True}
        return {"route": self.settings()["routes"][platform], "ok": known["ok"], "name": known["name"],
                **({"checking": True} if known.get("checking") else {}),
                "detail": f"{WEEKLY} {WHAT_FOR}" if self._ran_out(platform) else known["detail"],
                "account": known.get("account"),
                **({"privacy_options": known["privacy_options"]} if known.get("privacy_options") else {})}

    def _alerts(self, posts: list[dict], videos: dict[str, dict]) -> list[dict]:
        out = []

        def alert(key, level, text, label=None, view=None):
            action = {"action": {"label": label, "view": view}} if label else {}
            out.append({"id": key, "level": level, "text": text, **action})

        for post in posts:
            if post["status"] == "unsure":
                alert(f"unsure-{post['id']}", "error", f"{_named(videos.get(post['video_id']))} may or may not be on "
                      f"{NAMES[post['platform']]}. Look there, then tell me.", "Answer", "calendar")
        failed: dict[tuple, list] = {}
        for post in posts:
            if post["status"] == "failed" and (post["extra"] or {}).get("no_video"):
                video = videos[post["video_id"]]
                key = f"failed-video-{video['id']}-{video['rev']}"
                if not any(a["id"] == key for a in out):  # once for the video, not for every place
                    alert(key, "error", f"{_named(video)} {_what_helps(video)}", "Show", "calendar")
            elif post["status"] == "failed":
                failed.setdefault((post["platform"], post["detail"] or ""), []).append(post)
        for (platform, why), group in failed.items():  # one line per cause, not one per post
            alert(f"failed-{group[0]['id']}-{len(group)}", "error",
                  f"{many(len(group), NAMES[platform] + ' post')} did not go out. {why}".strip(), "Show", "calendar")
        for platform, known in self._connections.items():
            if known.get("lost") and not self._ran_out(platform):
                # That code says "not connected yet", and this one was.
                why = "Press Connect again." if known.get("code") == "not_connected" else known["detail"]
                alert(f"lost-{platform}", "error", f"{NAMES[platform]} is no longer connected. {why}".strip(), "Connect",
                      "connections")
            elif known.get("lost"):  # only urgent for a post that is not at YouTube yet, or has to come back from there
                n = sum((p["platform"], p["route"]) == (platform, "direct") and p["status"] in ("approved", "sending")
                        for p in posts)
                if n:
                    alert(f"lost-{platform}", "error", f"{many(n, 'YouTube post')} {'is' if n == 1 else 'are'} waiting until "
                          f"you press Connect again. {WEEKLY}", "Connect", "connections")
                else:  # with an id of its own: whoever hides this one still has to see the red one
                    alert(f"lost-{platform}-week", "info", f"{WEEKLY} {WHAT_FOR}", "Connect", "connections")
        if self._keys_refused:
            alert("keys", "error", part("secrets").REFUSED, "Show", "calendar")
        # Keeping it open does not help when something else is wrong. Signed out and "no keys" have their own line above.
        busy = [p for p in posts if p["status"] in ("sending", "approved") and not p["cancel"] and not self._signed_out(p)]
        stuck = [p for p in busy if p["status"] == "approved" and p["detail"] and (
            p["tries"] > len(RETRY_WAITS) or (p["extra"] or {}).get("attention"))
            and part("secrets").REFUSED not in p["detail"]]
        going = len({p["video_id"] for p in busy if p not in stuck})  # videos: "9 posts" for three of them looked like nine
        if stuck:
            alert("stuck", "warn", f"{many(len({p['video_id'] for p in stuck}), 'video')} not uploaded yet. {stuck[0]['detail']}", "Show", "calendar")
        if going:
            making = {p["video_id"] for p in busy if _in_work(videos.get(p["video_id"]))}
            alert("uploading", "info", self._stay_open(going, len(making)))
        held: dict[tuple, int] = {}
        for post in posts:
            extra = post["extra"] or {}
            if (extra.get("attention") or extra.get("not_cancelled")) and post["status"] in ("scheduled", "processing"):
                held[post["platform"], post["detail"]] = held.get((post["platform"], post["detail"]), 0) + 1
        for (platform, why), n in held.items():
            alert(f"held-{platform}-{n}", "warn",
                  f"{many(n, NAMES[platform] + ' post')} waiting for you. {why or ''}".strip(),
                  "Show", "calendar")
        for post in posts:
            if post["cancel"] and post["status"] == "approved" and post["next_try"]:
                alert(f"back-{post['id']}", "warn", f"{_named(videos.get(post['video_id']))} is not cancelled on "
                      f"{NAMES[post['platform']]} yet. {post['detail']}", "Show", "calendar")
        if self._stock_note:
            alert("stock", "warn", self._stock_note)
        # Those posts go out fine, so it is said once and calmly, and not under every one of them.
        bare = {p["platform"]: p["extra"]["no_covers"] for p in posts if (p["extra"] or {}).get("no_covers") and (
            p["status"] in ("scheduled", "processing")
            or p["status"] == "posted" and parse_iso(p["at"] or p["created"]) > self.now() - DAY)}
        for platform, why in bare.items():
            alert(f"covers-{platform}", "info", why)
        waiting = self._fading()
        gone = [post for _, post in waiting if not _has_file(videos.get(post["video_id"]))]
        if gone:
            which = {post["video_id"]: videos.get(post["video_id"]) for post in gone}
            n, places = len(which), join(NAMES[p] for p in PLATFORMS if any(post["platform"] == p for post in gone))
            one = f"The file for {_named(next(iter(which.values())))} is gone from your Videos folder. Put it back, or its"
            alert(f"files-{n}", "warn", (one if n == 1 else f"{n} videos are gone from your Videos folder. Put them back, or "
                  "their") + f" {places} {'post' if len(gone) == 1 else 'posts'} may not go out.", "Show", "calendar")
        # Those of a signed-out account wait for the person to sign in, not for this day.
        fading = [until for until, post in waiting if until > self.now() and post not in gone and not self._signed_out(post)]
        again = len(self._to_renew())
        if again:
            alert("renewing", "warn", "Keep Mr. Postman open for now. I am uploading the " + (
                "video of 1 waiting post again, because Zernio may drop it" if again == 1 else
                f"videos of {again} waiting posts again, because Zernio may drop them") + " after 7 days.")
        elif fading:
            by = fading[0].astimezone(self.tz)
            alert("open-weekly", "warn", f"Open Mr. Postman once a week, next time before {by:%A} {by.day} {by:%B}. "
                  f"Zernio may drop waiting videos after 7 days, and I upload them again when I am open.")
        if self._clip_problems:
            first = self._clip_problems[0]
            more = len(self._clip_problems) - 1
            alert(f"clips-{len(self._clip_problems)}", "warn",
                  f"{first['name']} could not be used: {first['why']}" + (f" ({more} more like it)" if more else ""),
                  "Show", "make")
        return sorted(out, key=lambda a: ("error", "warn", "info").index(a["level"]))


# ---------------------------------------------------------------- about a plan, and its words


def _typed(platform: str, part_of_it: str) -> str:
    """How a video's `edited` list says that the person typed this."""
    return part_of_it if platform == "youtube" and part_of_it != "caption" else platform


def _usual_moment(plan: dict) -> int:
    """Just after the drop, when the picture has settled: the cover as long as nobody chose another one."""
    total, drop = plan.get("frames", 1), plan.get("drop_frame")
    return max(0, min(total - 1, drop + 12 if drop is not None else total // 3))


def _with_art(plan: dict, song: dict) -> dict:
    """With the artwork the song has now: the file from back then is gone once there is another one."""
    art = song["cover"]
    if not art:
        return plan
    return {**plan, "cover_path": art,
            "segments": [{**shot, "path": art} if shot["clip_id"] == "artwork" else shot for shot in plan["segments"]]}


def _film_key(plan: dict) -> str:
    key, art = part("render").film_key(plan), {shot["path"] for shot in plan["segments"] if shot["clip_id"] == "artwork"}
    for file in art:  # new artwork can have the name that an earlier one had
        key += f"-{Path(file).stat().st_mtime_ns if Path(file).exists() else 0:x}"
    return key


def _needs_clips(change: dict) -> bool:
    """What lies on top of the pictures, and the filter, have nothing to do with the clips."""
    return bool(set(change) - {"text", "set", "ending", "hook", "art", "fade", "grade", "amount", "n", "undo"}) or "mixed" in _dict(change.get("art"))


def _shows_art(plan: dict) -> bool:
    return plan["cover"]["layout"] != "none" or bool(plan["cover"].get("mixed"))


def _on_top(plan: dict) -> list[dict]:
    """The texts, so that two plans can be compared. One from before 1.1 does not say how long its words stay."""
    return [{"until": "end", **text} for text in layers.texts(plan)]


def _placed(thing: dict, plan: dict, kind: str) -> dict:
    """A text or the artwork, with where it is and when. steps: what the page has to show one after the other, see textart."""
    at, end = layers.when(thing, plan)
    moved = thing.get("x") is not None or thing.get("y") is not None  # by a hand. Otherwise its style or layout says where it is
    steps = {"type": "letters", "words": "words"}.get(thing.get("anim"))
    return {**thing, "at": at, "frames": end - at, "moved": moved, **part("textart").placed(thing, plan, kind),
            **({"steps": part("textart").steps(thing)[steps]} if steps else {}), **({} if moved else part("textart").beside(thing, plan))}


def _moment(frame, plan: dict) -> int:
    if not re.fullmatch(r"[0-9]{1,6}", str(frame)):
        raise Refused("There is no such moment in this video.", 404)
    return min(int(frame), plan["frames"] - 1)


def _is_gone(song: dict) -> bool:
    return song["deleted"] or not Path(song["audio"]).exists()


def _what_to_press(why: str, top: Try | None, video: dict, song: dict) -> str:
    """Why there is no film. Many reasons say themselves what helps. A finished video is as good as before, so nobody is
    told to throw it away, and without its song New version would not work either."""
    if _is_gone(song):
        return ("The song was deleted, so I can't make this change. Press Undo to take it back." if top else
                "The song was deleted, so this video can't change any more. You can still post it.")
    if re.search(r"\bpress\b", why, re.I):
        return why
    if top:
        return f"{why} Press Undo to take back the last change."
    finished = video["status"] == "ready" and _has_file(video)
    return f"{why} {'The finished video is still good. You can post it as it is.' if finished else 'Press New version to make it again.'}"


def _all_noted(song: dict) -> bool:
    return all(song["analysis"].get(k) is not None for k in NOTED)


def _short_facts(plan: dict) -> dict:
    return {**{k: plan.get(k) for k in ("start", "bars", "flow", "grade")},
            "style": plan.get("hook", {}).get("style"), "layout": plan.get("cover", {}).get("layout"),
            "main": sorted({s["into"]["type"] for s in plan.get("segments", []) if s.get("into")} - {"cut", "fade"})}


def _with_past(video: dict, looks: list[dict]) -> list[dict]:
    """The versions of a video that are over now, the newest first: how they looked, and what they showed of the clips. Of all
    the steps in the editor only the last ones, as every row keeps this for good. The one that was saved comes first in there."""
    looks = looks[:1] + looks[1:][1 - REMEMBERED:]
    return ([{**_short_facts(video["plan"]), "shown": looks}] if video["plan"] else []) + (video["past"] or [])[:5]


def _shrink(picture: Path, out: Path, draft: Path) -> None:
    from PIL import Image

    with Image.open(picture) as whole:
        whole.draft("RGB", (540, 960))  # read it small right away: four times as quick
        whole.convert("RGB").resize((360, 640), Image.LANCZOS).save(draft, "JPEG", quality=86)
    os.replace(draft, out)


# ---------------------------------------------------------------- reading what came in


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value) -> list:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _how_much_stock(mode: str, count: int) -> int:
    """Enough that one video does not repeat itself; a month of videos does not need a clip for every cut."""
    return min(part("pixabay").PICKS, 8 + 2 * count) // (2 if mode == "mix" else 1)


def _list_of_clips(value) -> list[int]:
    """The numbers of Pixabay clips, which may come as text."""
    return [int(v) for v in value if str(v).isdecimal() and len(str(v)) < 16] if isinstance(value, list) else []


def _on_the_wall(value) -> datetime | None:
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M")
    except ValueError:
        return None


def _text(value, most: int) -> str:
    """Without half an emoji: neither the database nor the screen can take one."""
    return re.sub("[\x00\ud800-\udfff]", "", value).strip()[:most] if isinstance(value, str) else ""


def _video_text(value) -> str:
    """A text that lies on the video. It may have several lines."""
    return re.sub(r"\r\n?", "\n", _text(value, MOST_WORDS))


def _thing(plain_one: dict, look: dict, wish: dict, **names) -> dict:
    """A text or the artwork out of an address."""
    try:
        return layers.changed(plain_one, {**look, "size": float(wish.get("size") or 1)}, **names)
    except ValueError:
        raise Refused("I can't draw that. Reload the page and try again.") from None


def _sharpness(wish: dict, size: float) -> float:
    """How many pixels for each of the 1080 across a frame. Not more than a very big screen shows."""
    try:
        k = float(wish.get("k") or 1)
    except ValueError:
        k = 0
    if not .05 <= k <= 4:
        raise Refused("I can't draw that so big or so small. Reload the page and try again.")
    return min(k, 5 / size)


def _png(picture) -> bytes:
    file = io.BytesIO()
    picture.save(file, "PNG", compress_level=1)  # it only goes to the next window, and somebody waits
    return file.getvalue()


def _seconds(value) -> float:
    """How long a video is. A tenth of a second is three whole frames."""
    if type(value) not in (int, float) or not SECONDS[0] <= value <= SECONDS[1]:
        raise Refused(f"Choose a length from {SECONDS[0]} to {SECONDS[1]} seconds.")
    return round(value, 1)


def _number(value) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value != value or abs(value) > 1e6:
        raise Refused("That is not a number I can use.")
    return float(value)


def _fraction(news: tuple, before: float) -> float:
    """How far along, from whatever a module reports (0..1). Never runs backwards."""
    found = next((float(n) for n in news if isinstance(n, int | float)), before)
    return min(1.0, max(before, found))


def _not_ready(song: dict) -> str:
    return song["error"] or "I am still listening to this song. Try again in a moment."


def _named(video: dict | None) -> str:
    name = video and (video.get("hook") or (video.get("path") and Path(video["path"]).stem))
    return f"“{' '.join(name.split())}”" if name else "This video"


def _in_work(video: dict | None) -> bool:
    """It has its cuts, so the editor can play it. Only the finished file is not there yet."""
    return bool(video and video["status"] in ("queued", "rendering") and video["plan"])


def _what_helps(video: dict) -> str:
    """For a video that could not be made: the end of a sentence that begins with its name."""
    space = "free up some space, " if re.search("out of (disk )?space", video["error"] or "") else ""
    return f"could not be made: {space}press New version, then schedule it again."


def _has_file(video: dict | None) -> bool:
    return bool(video and video["path"] and Path(video["path"]).exists())


def _status(result) -> str:
    if result.state == "failed" and (result.extra or {}).get("unconfirmed"):
        return "unsure"
    return result.state if result.state in ("scheduled", "processing", "posted", "failed") else "processing"


def _with_new(clips: list[dict], new) -> list[dict]:
    known = {c["id"] for c in clips}
    return clips + [c for c in new if c["id"] not in known and Path(c["path"]).exists()]


def _may_be_out(notes: dict | None) -> bool:
    """Reads the notes the senders keep: could the post already exist on the other side?

    "posting" (Zernio) and "ending" (YouTube, Facebook) are written just before the one step that makes the post,
    an id just after it. Only Facebook hands out its id earlier, for an empty video; its notes also name the page.
    A sender that looked and found nothing takes its note back.
    """
    notes = notes or {}
    made = notes.get("post_id") or (notes.get("remote_id") and not notes.get("page"))
    return bool(made or notes.get("posting") or notes.get("ending"))


def _elsewhere(problem: Exception) -> bool:
    """The post belongs to another account than the one connected now, so nobody can look or send from here."""
    return str(getattr(problem, "code", "")).startswith("other_")


def _wait(tries: int) -> int:
    return RETRY_WAITS[min(tries, len(RETRY_WAITS)) - 1]


def _only_why(problem: Exception) -> str:
    """Without "Try again tomorrow" at the end, for where the program says itself when it will try again. And without
    "it may already be out": that one is still being looked for."""
    return re.sub(r"\s*Try again[^.]*\.$|, (then try again|so it may already be out)(?=\.$)", "",
                  plain(problem, "Something broke on my side."))


def _taking_back(name: str) -> str:
    return f"Looking whether it is on {name} already, to take it back."


def _next_key(post: dict) -> str:
    base, _, n = post["idem_key"].rpartition("-")
    return f"{base}-{int(n) + 1}"
