"""What all three senders share: the contract types, one way to make a web call, and the time rules.

The rule behind every step: a lost connection means either "it never left" (safe to do again) or
"it may have arrived" (find out before doing it again). `Lost.sent` carries that answer up.
"""

import functools
import io
import json
import logging
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from .. import secrets

PLATFORMS = ("instagram", "tiktok", "youtube", "facebook")
NAMES = {"instagram": "Instagram", "tiktok": "TikTok", "youtube": "YouTube", "facebook": "Facebook"}

TIMEOUT = httpx.Timeout(60, connect=15)
# A slow home line can take long over one block; the platform can take long to answer after the last.
UPLOAD_TIMEOUT = httpx.Timeout(300, connect=15, write=120)
BLOCK = 1 << 20
# The tries of the last step together take less. More means that the Mac was asleep in between: then the key of the first
# try may be forgotten over there, or the time may have gone by. So start again with a look.
SLEPT = timedelta(minutes=20)

sleep = time.sleep  # tests replace this
log = logging.getLogger(__name__)

# httpx logs full addresses, and some of ours carry a login.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)


class PublishError(Exception):
    """message is plain words for the screen.

    retryable   calling send() again with the same idem_key and the last saved resume may work, and is
                always safe: it can never post twice.
    maybe_sent  it may already be out. send() again (same idem_key and resume) finds out; anything
                else must ask the person.
    retry_after seconds to wait first, when the platform said so
    reconnect   the person has to sign in again
    url         a page that fixes it, when there is one
    code        short word for the program, never shown
    """

    def __init__(self, message: str, retryable: bool = False, maybe_sent: bool = False, *,
                 retry_after: float | None = None, reconnect: bool = False,
                 url: str | None = None, code: str = ""):
        super().__init__(message)
        self.message = message
        self.retryable = retryable
        self.maybe_sent = maybe_sent
        self.retry_after = retry_after
        self.reconnect = reconnect
        self.url = url
        self.code = code


@dataclass
class Outgoing:
    """options that every platform knows: "account", "ai", "duration" (seconds), "cover" {"kind": "frame|art|picture", "path":
    a JPG, "ms": the moment in the video, for a frame} and for YouTube "tags". TikTok has more, see zernio._tiktok."""

    platform: str
    video_path: str
    title: str = ""
    caption: str = ""
    when: datetime | None = None  # with a time zone, or None for now
    idem_key: str = ""
    options: dict = field(default_factory=dict)
    cancelled: bool = False  # taken back, but it may be out: say what became of it, send nothing
    resume: dict = field(default_factory=dict, repr=False)  # may hold upload addresses
    save: Callable[[dict], None] = field(default=lambda state: None, repr=False)
    # Ends it, if that is wanted. For a moment when nothing is out although the notes say there may be.
    stop_here: Callable[[], None] = field(default=lambda: None, repr=False)


@dataclass
class Result:
    state: str  # scheduled | processing | posted | failed
    remote_id: str = ""
    url: str = ""
    detail: str = ""
    extra: dict = field(default_factory=dict)


# Always all in Result.extra, so that an old True never lingers when the app merges a new answer in.
FLAGS = {
    "needs_reconnect": False,  # it is stuck until the person signs in again
    "attention": False,  # it waits for the person; detail says what to do
    "cancelled": False,  # someone took it back on the platform's side
    "gone": False,  # the platform no longer has it
    "broken": False,  # the upload itself went wrong over there, so sending it again needs a new one
    "unconfirmed": False,  # it says failed, but may be out all the same: only the person can look
    "cover_waits": False,  # the cover picture still has to go there: every status() is a chance, so look again soon
}


class Publisher:
    route = "direct"
    platform = ""

    def check(self) -> dict:
        """{"ok", "name", "detail", "passing", "code"}. Never raises. passing: it failed, but only for now.

        When it works also "account", the id behind the name. send() wants it back in o.options["account"]: a post never
        goes to another account than the one it was approved for.
        """
        raise NotImplementedError

    def send(self, o: Outgoing) -> Result:
        """Makes the post happen, from wherever o.resume says it got to.

        The notes say "may be out" from just before the step that posts. A sender that looked and found nothing takes
        that back, because the app only stops (cancelled, or hours too late) where the notes say nothing is out.
        """
        raise NotImplementedError

    def status(self, remote_id: str, extra: dict | None = None) -> Result:
        raise NotImplementedError

    def cancel(self, remote_id: str, extra: dict | None = None) -> None:
        """Stops a post that is not out yet. Raises PublishError if it already is."""
        raise NotImplementedError

    def move(self, remote_id: str, extra: dict | None, when: datetime) -> Result | None:
        """Changes the time of a scheduled post. None: not possible here, cancel and send again."""
        return None

    def disconnect(self) -> None:
        raise NotImplementedError

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.platform}>"


def not_ok(e: PublishError) -> dict:
    """check()'s answer when it did not work. No internet or a busy server is not the same as signed out."""
    return {"ok": False, "name": "", "detail": e.message, "passing": e.retryable, "code": e.code}


class Progress(dict):
    """How far a post got. Every change is saved before the next step starts."""

    def __init__(self, o: Outgoing):
        super().__init__(o.resume or {})
        self.o = o

    def put(self, **changes) -> None:
        self.update(changes)
        self.o.resume = dict(self)
        self.o.save(dict(self))

    def restart(self, **keep) -> None:
        """Forgets the old try (it is known to be dead) and starts a new one."""
        self.clear()
        self.put(**keep)


# --- web calls ---------------------------------------------------------------------------------


class Lost(Exception):
    """No answer came back. sent: False = it never left, True = it may have arrived."""

    def __init__(self, sent: bool):
        super().__init__("no answer")
        self.sent = sent


@dataclass
class Reply:
    status: int
    headers: httpx.Headers = field(repr=False)
    data: dict = field(repr=False)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def wait(self) -> float | None:
        """Retry-After, in seconds."""
        try:
            return max(0.0, float(self.headers.get("retry-after", "")))
        except ValueError:
            return None


@functools.lru_cache(maxsize=1)
def _tls():
    return httpx.create_ssl_context()


def call(method: str, url: str, *, timeout: httpx.Timeout = TIMEOUT, **kw) -> Reply:
    """One request on a fresh connection. A kept-open one that died quietly looks like "maybe sent".

    httpx errors can quote addresses and headers, so they stop here: Lost is raised outside the
    except block and carries nothing along.
    """
    sent = None
    try:
        with httpx.Client(timeout=timeout, verify=_tls()) as client:
            r = client.request(method, url, **kw)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError,
            httpx.UnsupportedProtocol, httpx.LocalProtocolError, httpx.InvalidURL, UnicodeError):
        sent = False
    except httpx.HTTPError:
        sent = True
    if sent is not None:
        raise Lost(sent)
    try:
        # Half an emoji, from a text the platform cut off, can be neither saved nor shown: it becomes a "?".
        data = json.loads(json.dumps(r.json(), ensure_ascii=False).encode("utf-8", "replace"))
    except ValueError:
        data = {}
    return Reply(r.status_code, r.headers, data if isinstance(data, dict) else {"data": data})


def ask(method: str, url: str, who: str, tries: int = 4, **kw) -> Reply:
    """For calls that are harmless to repeat. Tries again when the line drops or the server hiccups."""
    reply = None
    for n in range(tries):
        if n:
            sleep(min(2**n, 15))
        try:
            reply = call(method, url, **kw)
        except Lost:
            reply = None
            continue
        if reply.status < 500:
            return reply
    raise offline(who) if reply is None else busy(who)


def offline(who: str, maybe_sent: bool = False) -> PublishError:
    return PublishError(f"Couldn't reach {who}. Check your internet connection and try again.",
                        retryable=True, maybe_sent=maybe_sent, code="offline")


def busy(who: str, maybe_sent: bool = False, retry_after: float | None = None) -> PublishError:
    return PublishError(f"{who} is having trouble right now. Try again in a few minutes.",
                        retryable=True, maybe_sent=maybe_sent, retry_after=retry_after, code="busy")


def unsure(who: str) -> PublishError:
    return PublishError(f"The connection to {who} dropped at the moment of posting, so it may already be out.",
                        retryable=True, maybe_sent=True, code="unsure")


def no_key(problem: PublishError) -> PublishError:
    """For a key or login that is not there. Really gone, or did the Mac only not hand it over?"""
    return PublishError(secrets.REFUSED, retryable=True, code="locked") if secrets.refused() else problem


# --- files -------------------------------------------------------------------------------------


def file_size(path: str) -> int:
    try:
        size = Path(path).stat().st_size
    except OSError:
        size = -1
    if size <= 0:
        why = "is empty" if size == 0 else "is gone"
        raise PublishError(f"The video file {why}. Make the video again, then post it.", code="no_file")
    return size


def blocks(path: str, start: int = 0, before_last: Callable[[], None] | None = None) -> Iterator[bytes]:
    """The file from `start`, a piece at a time. before_last runs just before the final piece leaves."""
    left = Path(path).stat().st_size - start
    with open(path, "rb") as f:
        f.seek(start)
        while piece := f.read(BLOCK):
            left -= len(piece)
            if left <= 0 and before_last:
                before_last()
            yield piece


# --- the cover picture -------------------------------------------------------------------------

# When to try again. YouTube takes only so many covers a day, and every try counts against the day's limit of the key. A
# channel that may not have covers yet is worth another try too: somebody may put that right before the video is out.
COVER_SOON, COVER_LATER = timedelta(minutes=15), timedelta(hours=12)
FULL = ("slow_down", "quota", "channel_limit")
_THEN = {
    "youtube": "You can set it in YouTube Studio.",
    "facebook": "You can change it on your Page.",
    "instagram": "You can change it in the Instagram app.",
    "tiktok": "TikTok picks one from the video.",
}


def cover_note(platform: str, why: str) -> str:
    """For a post that goes out without its cover. why: refused | lost | broken"""
    what = {"refused": f"{NAMES[platform]} did not take the cover picture.",
            "lost": f"The cover picture did not get to {NAMES[platform]}.",
            "broken": "The file of the cover picture is gone or damaged."}[why]
    return f"{what} {_THEN[platform]}"


def cover_path(o: Outgoing) -> str:
    cover = o.options.get("cover")
    path = cover.get("path") if isinstance(cover, dict) else None
    return path if isinstance(path, str) else ""


def read_cover(path: str) -> bytes | None:
    """The JPG, or None when it is gone or damaged. Looked at before it leaves, because a platform may refuse the whole
    post for a broken one."""
    from PIL import Image

    try:
        data = Path(path).read_bytes()
        with Image.open(io.BytesIO(data)) as picture:
            picture.load()
            return data if picture.format == "JPEG" else None
    except Exception:  # Pillow has many ways to say that it can't read something
        return None


def waiting_cover(o: Outgoing) -> dict | None:
    """Where extra["cover"] starts, for platforms that take the picture after the video. "state": waits | sent | no"""
    path = cover_path(o)
    return {"path": path, "state": "waits"} if path else None


def add_cover(platform: str, result: Result, ready: bool, send: Callable[[bytes], object]) -> Result:
    """Gives a video that is over there already its cover picture. ready: the platform is done with the video.

    The post is fine without it, so whatever goes wrong in here stays in here. Doing it twice only puts the same picture
    there again. While it waits every status() is another chance, and the last one is when the video is out: nobody looks
    at a finished post any more. send() raises the code "cover" when it is not about this picture: the account may not have
    covers."""
    extra, out = result.extra, result.state == "posted"
    cover, said = dict(extra.get("cover") or {}), extra.get("cover_note")
    after = parse(cover.get("after"))
    too_early = not ready or (after and after > now() and not out)
    if cover.get("state") != "waits" or too_early or result.state == "failed":
        return tell_cover(result)
    picture, problem = read_cover(cover["path"]), None
    if picture:
        try:
            send(picture)
        except PublishError as e:
            problem = e
        except Exception as e:  # a surprise in here must not look like trouble with the post
            problem = PublishError(type(e).__name__, code="refused")
    if problem:
        log.info("%s, cover picture: %s [%s]", platform, problem.message, problem.code)
        passing, why = problem.retryable, "lost" if problem.retryable else "refused"
        cover["state"] = "no" if out or problem.code == "refused" else "waits"
        cover["after"] = stamp(now() + (COVER_LATER if problem.code in FULL or not passing else COVER_SOON))
        note = "" if passing and not out else cover_note(platform, why)
    else:
        cover["state"], note = ("sent", "") if picture else ("no", cover_note(platform, "broken"))
    if problem and problem.code == "cover":  # so said once for the whole account, and not under every post
        extra.update(cover=cover, cover_note="", no_covers=problem.message)
    else:
        extra.update(cover=cover, cover_note=note, no_covers="")
    if result.detail == said:
        result.detail = ""
    return tell_cover(result)


def tell_cover(result: Result) -> Result:
    """For the app: is there a cover still to come soon, and what is there to say about one that did not make it?"""
    extra, going_on = result.extra, result.state != "failed"
    cover = extra.get("cover") or {}
    after = parse(cover.get("after"))
    soon = not after or after - now() < timedelta(hours=1)
    extra["cover_waits"] = going_on and soon and cover.get("state") == "waits"
    if going_on and not result.detail and not extra.get("not_cancelled"):  # the app has something bigger to say then
        result.detail = extra.get("cover_note") or ""
    return result


# --- time --------------------------------------------------------------------------------------


def now() -> datetime:
    return datetime.now(UTC)


def check_when(when: datetime | None) -> datetime | None:
    """The time in UTC, or None for "now". Refuses a time without a zone, and one that has passed."""
    if when is None:
        return None
    if when.utcoffset() is None:
        raise PublishError("The posting time has no time zone, so it was not sent. Pick the time again.",
                           code="bad_time")
    when = when.astimezone(UTC)
    late = now() - when
    if late > timedelta(minutes=10):
        raise PublishError(f"The time you picked ({say(when)}) has already passed. "
                           "Pick a new time, or post it now.", code="past")
    # A minute or two is only the time it took to get here.
    return None if late > timedelta(seconds=-60) else when


def still_ahead(when: datetime | None) -> datetime | None:
    """For after an upload: the time, or None (= now) if it went by meanwhile."""
    return when if when and when - now() > timedelta(minutes=1) else None


def stamp(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(text) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def say(when: datetime) -> str:
    local = when.astimezone()
    return f"{local:%a} {local.day} {local:%b}, {local:%H:%M}"


# --- words -------------------------------------------------------------------------------------


def for_youtube(text: str) -> str:
    """YouTube refuses < and >. Without them a <3 is only a 3, so they become signs that look the same."""
    return (text or "").replace("<", "\u2039").replace(">", "\u203a")


def title_line(text: str) -> str:
    """A YouTube title: one line, at most 100 characters, without the two signs YouTube refuses."""
    line = next((x for x in for_youtube(text).splitlines() if x.strip()), "")
    line = " ".join(line.split())
    return line if len(line) <= 100 else line[:101].rsplit(" ", 1)[0][:100]


def tag_list(tags) -> list[str]:
    """YouTube's tags. It refuses the whole video for more than 500 characters, counted its way: 1 between two tags, and 2
    more for one with a space in it."""
    out, room = {}, 500
    for tag in tags if isinstance(tags, list | tuple) else ():
        tag = " ".join(re.sub(r"[<>]", "", str(tag)).replace(",", " ").split()).lstrip("# ")
        size = len(tag) + 2 * (" " in tag) + bool(out)
        if tag and len(tag) <= 100 and tag.lower() not in out and size <= room:
            out[tag.lower()], room = tag, room - size
    return list(out.values())


def clean(text, limit: int = 220) -> str:
    """A platform's own error text, made safe to show: no addresses, nothing that could be a key."""
    text = re.sub(r"https?://\S+", "", str(text or ""))
    text = re.sub(r"[\w\-|.+/=~%]{24,}", "...", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0] + "..."
    return text
