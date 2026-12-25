"""Free stock clips from Pixabay, through their official API.

find() says which clips there are for what somebody typed: the screen shows them, and fetch() downloads from the front of
that same list. Their rules, kept here: at most 100 searches a minute, answers are cached for 24 hours, only clips that
get used are downloaded, one at a time, and every clip's maker and page are written to credit.json.

The key travels in the web address, so no address is ever logged or put in an error.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import logging
import os
import random
import re
import shutil
import threading
import time
import uuid
from collections import Counter, deque
from collections.abc import Callable, Collection
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from postman import DEVICE

API_URL = "https://pixabay.com/api/videos/"  # tests point this at a fake server
USER_AGENT = "MrPostman/1.0"
LICENCE = "Pixabay Content License, https://pixabay.com/service/license-summary/"

CACHE_SECONDS = 24 * 3600
PER_PAGE = 100
MAX_BYTES = 60 * 1024 * 1024
MIN_SECONDS = 2       # shorter than a bar or two of drum and bass is no use
PAUSE = 0.5           # between downloads, so we never look like a scraper
RETRY_PAUSE = 1.5
MIN_FREE_DISK = 1024 ** 3

PICKS = 36             # as many as the screen shows, and the most that one batch gets
MOST_WISHES = 12
ROUND = 8              # so many search words are tried before counting what there is
AT_ONCE = 6            # searches side by side
A_MINUTE = 90          # searches, of the 100 they allow
PER_MAKER = 3          # then somebody else gets a turn
PICTURES = 500         # small pictures kept: about 25 MB
PICTURE_BYTES = 3 * 1024 * 1024
PICTURE_SECONDS = 4    # a browser waits for only six answers at once, so a slow picture would hold up the whole page


class PixabayError(Exception):
    """The message is plain words for the person. `kind`: key, blocked, busy, offline, disk, none, other."""

    def __init__(self, message: str, kind: str = "other"):
        super().__init__(message)
        self.kind = kind


BAD_KEY = "Pixabay did not accept that key. Open pixabay.com/api/docs, sign in, copy the key again and paste it under Connections."
NO_KEY = "Add your free Pixabay key first. You get it at pixabay.com/api/docs after signing in."
BLOCKED = ("Pixabay blocked the call from this computer. Your key may be fine. "
           "Use your own clips or clips from Pexels for now, and try Pixabay again later.")
BUSY = "That was too many searches at once for Pixabay. Wait a minute, then try again."
OFFLINE = "Could not reach Pixabay. Check your internet connection, then try again."
DOWN = "Pixabay is having problems right now. Try again in a few minutes, or use your own clips."


class _HideKey(logging.Filter):
    """httpx logs every web address it calls, and ours has the key in it."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "key=" not in record.getMessage()


log = logging.getLogger("postman")
logging.getLogger("httpx").addFilter(_HideKey())


def clean_key(key: str | None) -> str:
    """The key itself, also when someone pastes a bit more, like `key=123-abc&q=...` or quotes."""
    text = str(key or "").strip().strip("\"'`")
    found = re.search(r"[?&]?key=([^&\s]+)", text)
    return re.sub(r"\s", "", found[1] if found else text)


# --- asking the API --------------------------------------------------------------------


_asked: deque[float] = deque()  # when the searches of the last minute were
_asking = threading.Lock()


def _my_turn(patient: bool, go_on: Callable) -> None:
    """Counts the searches of the last minute. When there were enough, a batch waits, and somebody who types is told."""
    while True:
        go_on()
        with _asking:
            now = time.monotonic()
            while _asked and now - _asked[0] >= 60:
                _asked.popleft()
            if len(_asked) < A_MINUTE:
                _asked.append(now)
                return
        if not patient:
            raise PixabayError(BUSY, "busy")
        time.sleep(0.2)


def _ask(key: str, params: dict, patient: bool = True) -> dict:
    """One API call. Raises PixabayError, never anything that holds the web address."""
    key = clean_key(key)
    if not key:
        raise PixabayError(NO_KEY, "key")
    for attempt in (1, 2) if patient else (2,):
        answer = None
        try:
            # No redirects: the key must not follow one to another site.
            answer = httpx.get(API_URL, params={"key": key, **params}, timeout=20 if patient else 8,
                               headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        except (httpx.HTTPError, httpx.InvalidURL):
            pass  # raised below, outside this block, so the address is not attached to our error
        if answer is not None and answer.status_code < 500:
            break
        if attempt == 1:
            time.sleep(RETRY_PAUSE)
    if answer is None:
        raise PixabayError(OFFLINE, "offline")

    code, text = answer.status_code, answer.text
    if code == 200:
        data = _json(text)
        if isinstance(data, dict) and isinstance(data.get("hits"), list):
            return data
        raise PixabayError(BLOCKED if _is_page(answer) else DOWN, "blocked" if _is_page(answer) else "other")
    if code == 429:
        raise PixabayError(BUSY, "busy")
    if code in (400, 401) and (code == 401 or "api key" in text.lower()):
        raise PixabayError(BAD_KEY, "key")
    if code == 400 and "out of valid range" in text.lower():
        return {"hits": []}  # asked for a page after the last one
    if code == 403 or _is_page(answer):
        raise PixabayError(BLOCKED, "blocked")
    if code >= 500:
        raise PixabayError(DOWN, "other")
    raise PixabayError(f"Pixabay could not do that search (it answered {code}). Try another search word.", "other")


def _json(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return None


def _is_page(answer: httpx.Response) -> bool:
    """A web page where data should be: Cloudflare's "are you human" check."""
    return ("cf-mitigated" in answer.headers or "html" in answer.headers.get("content-type", "")
            or answer.text.lstrip()[:1] == "<")


def check(key: str) -> tuple[bool, str]:
    """Does this key work? A real call, never answered from the cache."""
    try:
        _ask(key, {"q": "city", "per_page": 3, "safesearch": "true"})
    except PixabayError as e:
        return False, str(e)
    return True, "Pixabay is connected."


# --- searching -------------------------------------------------------------------------


def search(key: str, term: str, page: int = 1, patient: bool = True, go_on: Callable = lambda: None) -> list[dict]:
    """Clips for a search word: what shows all of it first, and of those the best for a vertical video.

    Pixabay would rather send anything than nothing: a search it has little for comes back with flowers."""
    term = _trim(term, 100)
    nature_is_fine, found = _words(term) & NATURE, {}
    for clip in _cached(key, term, page, patient, go_on):
        clip["fit"] = _fit(clip, term)
        if clip["fit"] == ALL or nature_is_fine or not _words(clip["tags"]) & NATURE:
            found[clip["pid"]] = clip
    # There is no "vertical" filter for video, but many makers put the word in their tags. It must not be all that fits.
    if "vertical" not in term.lower():
        for clip in _cached(key, f"{_trim(term, 91)} vertical".strip(), page, patient, go_on):
            clip["fit"] = _fit(clip, term)
            if clip["fit"] == ALL:
                found.setdefault(clip["pid"], clip)
    return sorted(found.values(), key=lambda c: (c["fit"], _rank(c)))  # stable: Pixabay's own order inside a rank


ALL, NOT = 0, 99  # how many words of a search a clip does not have in its tags. NOT: it has none of them
SMALL = {"a", "an", "the", "in", "on", "at", "of", "to", "with", "and", "or", "for", "from", "by", "into"}


def _words(text: str) -> set[str]:
    """Without endings, so that "boxing" finds "boxer", "flames" finds "flame" and "drummer" finds "drums"."""
    stems = (re.sub(r"(?<=\w{3})(ings?|ers?|es|ed|s|e)$", "", w) for w in re.findall(r"\w+", text.lower()) if w not in SMALL)
    return {re.sub(r"(\w)\1$", r"\1", stem) for stem in stems}


NATURE = _words("""flower blossom bloom nature garden landscape meadow plant leaf leaves butterfly bird rose tulip grass
    spring petal botanical floral field sunset sunrise lake duck bee sky cloud sea ocean beach mountain hill forest tree river
    waterfall snow animal cat dog horse cow sheep fish insect farm countryside""")


def _fit(clip: dict, term: str) -> int:
    wanted, there = _words(term), _words(clip["tags"])
    return len(wanted - there) if wanted & there else NOT


def _trim(term: str, most: int) -> str:
    term = " ".join(str(term or "").split())
    return term if len(term) <= most else term[:most + 1].rsplit(" ", 1)[0][:most]


BLURRY = 3


def _rank(clip: dict) -> int:
    w, h = clip["width"], clip["height"]
    if h > w:
        return 0 if w >= 1080 else 1
    return 2 if h >= 1920 else BLURRY  # a sharp crop needs the tall 4K file


_same_search = [threading.Lock() for _ in range(64)]  # nobody asks for what somebody else is just getting


def _cached(key: str, q: str, page: int, patient: bool, go_on: Callable) -> list[dict]:
    folder = _paths().cache_dir() / "pixabay"
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha1(f"{q.lower()}|{page}|{PER_PAGE}".encode()).hexdigest()
    saved = folder / f"{name}.json"
    hits = _still_good(saved)
    if hits is None:
        _my_turn(patient, go_on)  # before the lock: a batch may wait here for a minute
        lock = _same_search[int(name, 16) % len(_same_search)]
        if not lock.acquire(timeout=60 if patient else 8):
            raise PixabayError(DOWN)
        try:
            hits = _still_good(saved)
            if hits is None:
                hits = _ask(key, {"q": q, "page": max(1, int(page)), "per_page": PER_PAGE,
                                  "safesearch": "true", "video_type": "all"}, patient)["hits"]
                for old in folder.glob("*.json"):
                    if not _fresh(old):
                        old.unlink(missing_ok=True)
                _write(saved, hits)
        finally:
            lock.release()
    return [clip for clip in map(_clip, hits) if clip]


def _still_good(path: Path) -> list | None:
    try:
        hits = _json(path.read_text("utf-8")) if _fresh(path) else None
    except OSError:  # thrown away a moment ago
        return None
    return hits if isinstance(hits, list) else None


def _fresh(path: Path) -> bool:
    try:
        return 0 <= time.time() - path.stat().st_mtime < CACHE_SECONDS
    except OSError:
        return False


def _clip(hit) -> dict | None:
    """One search result in our own shape, or None when it is no use for a video."""
    try:
        pid, seconds = int(hit["id"]), float(hit.get("duration") or 0)
        # TikTok and YouTube want AI pictures labelled, so leave those clips out.
        if seconds < MIN_SECONDS or hit.get("isAiGenerated"):
            return None
        best = _best_size(hit["videos"])
        if not best:
            return None
        previews = [hit["videos"].get(s, {}).get("thumbnail") for s in ("small", "medium", "tiny", "large")]
        return {
            "pid": pid,
            "page_url": str(hit.get("pageURL") or f"https://pixabay.com/videos/id-{pid}/"),
            "user": str(hit.get("user") or ""),
            "duration": seconds,
            "width": best["width"],
            "height": best["height"],
            "download_url": best["url"],
            "size": best["size"],
            "preview_url": next(filter(None, previews), ""),
            "tags": str(hit.get("tags") or ""),
        }
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _best_size(videos: dict) -> dict | None:
    """The smallest file that still fills 1080 x 1920, else the biggest one we may download."""
    sizes = []
    for name in ("large", "medium", "small", "tiny"):
        v = videos.get(name) or {}
        w, h, size = int(v.get("width") or 0), int(v.get("height") or 0), int(v.get("size") or 0)
        if v.get("url") and w and h and size <= MAX_BYTES:  # a missing "large" has an empty url
            sizes.append({"url": str(v["url"]), "width": w, "height": h, "size": size})
    sharp = [s for s in sizes if s["width"] >= 1080 and s["height"] >= 1920]
    if sharp:
        return min(sharp, key=lambda s: s["width"] * s["height"])
    best = max(sizes, key=lambda s: s["width"] * s["height"], default=None)
    return best if best and min(best["width"], best["height"]) >= 540 else None


# --- which ones ------------------------------------------------------------------------


@dataclass
class Found:
    clips: list[dict]             # the best first, each with the search word that found it as "term"
    wishes: list[str]             # as typed
    nothing: list[str]            # those without a single clip
    trouble: PixabayError | None  # why it is not everything

    def note(self) -> str | None:
        """What the person should know about this list, in plain words."""
        if self.trouble:
            return str(self.trouble)
        return self.missing() or (None if self.clips else "You left out everything I found. Try other words.")

    def missing(self) -> str | None:
        if self.nothing:
            names = [f"“{wish}”" for wish in self.nothing]
            names = " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))
            return f"Nothing found for {names}. Try {'another word' if len(self.nothing) == 1 else 'other words'}."
        if len(self.wishes) > MOST_WISHES:
            return f"That is a lot to look for. I only use the first {MOST_WISHES}."
        return None


def find(key: str, text: str | None, *, skip: Collection[int] = (), first: Collection[int] = (), used: Collection[int] = (),
         patient: bool = False, go_on: Callable = lambda: None) -> Found:
    """The clips for what somebody typed, at most PICKS, the wishes taking turns. Nothing typed: a mix.

    The same question has the same answer for as long as the searches are cached. skip: never these. first: these come
    first, in this order. used: these come after everything else that fits. patient: wait when there were too many searches.
    go_on() is called before every search and raises when nobody wants to know any more.
    Raises PixabayError when the key is missing or wrong. Any other trouble is part of the answer."""
    from . import words
    if not clean_key(key):
        raise PixabayError(NO_KEY, "key")
    typed = words.wishes(text)
    looking = dict(list(typed.items())[:MOST_WISHES]) or {mood: words.STOCK_TERMS[mood] for mood in words.MIX}
    results: dict[str, list[dict]] = {}
    tried, trouble, enough = set(), None, -(-PICKS // len(looking))
    while trouble is None or trouble.kind == "other":  # after any other trouble the next word would hit the same wall
        # Only wishes that do not have their share yet need more search words.
        fresh = [{c["pid"] for t in terms for c in results.get(t, ()) if c["fit"] == ALL}.difference(skip, used)
                 for terms in looking.values()]
        need = [terms for terms, clips in zip(looking.values(), fresh) if len(clips) < enough]
        now = [t for t in words.in_turns(need) if t not in tried][:max(ROUND, len(looking))]
        if not now:
            break
        tried.update(now)
        with ThreadPoolExecutor(AT_ONCE) as pool:
            jobs = [pool.submit(search, key, term, 1, patient, go_on) for term in now]
        for term, job in zip(now, jobs):
            try:
                results[term] = [{**clip, "term": term} for clip in job.result()]
            except PixabayError as e:
                if e.kind == "key":
                    raise
                trouble = e if trouble is None or trouble.kind == "other" else trouble
    lists = [_best_first([results.get(t, []) for t in terms]) for terms in looking.values()]
    nothing = [wish for wish, clips in zip(typed, lists) if not clips and results.keys() >= set(typed[wish])]
    clips = _in_turns(lists, set(skip), set(used))
    if trouble and len(clips) < PICKS:
        here = {c["pid"] for c in clips}.union(skip)
        clips += [c for c in _had(words.in_turns(looking.values())) if c["pid"] not in here]
    if len(clips) >= PICKS and all(there for _, there in zip(typed, lists)):
        trouble = None  # nobody will miss anything
    place = {pid: n for n, pid in enumerate(first)}
    clips = sorted(clips, key=lambda c: place.get(c["pid"], len(place)))[:PICKS]
    _previews.update({c["pid"]: c["preview_url"] for c in clips})
    return Found(clips, list(typed), nothing, trouble)


def _best_first(lists: list[list[dict]]) -> list[dict]:
    """The clips of one wish: what shows all of it first, too blurry when cropped last, its search words taking turns."""
    places = []
    for found in lists:
        so_far = Counter()
        for clip in found:
            good = clip["fit"], _rank(clip) == BLURRY
            places.append((*good, so_far[good], clip))
            so_far[good] += 1
    if not any(fit < NOT for fit, *_ in places):
        return []  # Pixabay had nothing, and sent something else
    return [clip for *_, clip in sorted(places, key=lambda place: place[:3])]


def _in_turns(lists: list[list[dict]], skip: set[int], used: set[int]) -> list[dict]:
    """The best of every wish, then the second best of every wish, and not everything from one maker. What was in a video
    before comes after everything that was not, and what does not say in its tags that it fits comes last."""
    out, taken, makers = [], set(skip), Counter()
    for kind in product((False, True), repeat=2):
        turns = [iter([c for c in clips if (c["fit"] == NOT, c["pid"] in used) == kind]) for clips in lists]
        later = []
        while turns:
            for turn in list(turns):
                for clip in turn:
                    if clip["pid"] in taken:
                        continue
                    taken.add(clip["pid"])
                    makers[clip["user"]] += 1
                    if makers[clip["user"]] <= PER_MAKER:
                        out.append(clip)
                        break
                    later.append(clip)
                else:
                    turns.remove(turn)
        out += later
    return out


# --- their small pictures --------------------------------------------------------------

_previews: dict[int, str | Path] = {}  # clip -> where its picture is: at Pixabay, or on this disk for one from earlier
_same_picture = [threading.Lock() for _ in range(64)]
_no_pictures_until = 0.0


def picture(pid: int) -> Path | None:
    """The small picture of a clip that find() gave. Fetched once, only from Pixabay itself, and kept for a while."""
    where, file = _previews.get(pid, ""), _paths().cache_dir() / "stock" / f"{pid}.jpg"
    if isinstance(where, Path):
        return where
    if not file.exists() and _is_theirs(where):
        with _same_picture[pid % len(_same_picture)]:
            if not file.exists():
                _get_picture(where, file)
    return file if file.exists() else None


def _is_theirs(url: str) -> bool:
    """On pixabay.com or a part of it, like cdn.pixabay.com."""
    home, there = urlsplit(API_URL), urlsplit(url)
    return there.scheme == home.scheme and f".{there.hostname}".endswith(f".{home.hostname}")


def _get_picture(url: str, file: Path) -> None:
    global _no_pictures_until
    if time.monotonic() < _no_pictures_until:
        return
    data, end = b"", time.monotonic() + PICTURE_SECONDS
    try:
        with httpx.stream("GET", url, timeout=PICTURE_SECONDS / 2, headers={"User-Agent": USER_AGENT}) as answer:
            for chunk in answer.iter_bytes() if answer.status_code == 200 else ():
                data += chunk
                if len(data) > PICTURE_BYTES or time.monotonic() > end:
                    return
    except (httpx.HTTPError, httpx.InvalidURL):
        _no_pictures_until = time.monotonic() + 5  # the others would only wait as long
        return
    part = file.with_suffix(f".{uuid.uuid4().hex[:8]}")
    try:
        from PIL import Image
        file.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(io.BytesIO(data)) as whole:
            whole.thumbnail((960, 480))
            whole.convert("RGB").save(part, "JPEG", quality=82)
        os.replace(part, file)
        for old in sorted(file.parent.glob("*.jpg"), key=lambda f: f.stat().st_mtime, reverse=True)[PICTURES:]:
            old.unlink(missing_ok=True)
    except Exception:  # not a picture, no space: then it has none
        log.info("no picture for a stock clip", exc_info=True)
        part.unlink(missing_ok=True)


# --- downloading -----------------------------------------------------------------------


def fetch(key: str, text: str | None, how_many: int = 8, on_progress=None, *, skip: Collection[int] = (),
          first: Collection[int] = (), used: Collection[int] = (), shuffle: random.Random | None = None) -> list[dict]:
    """Make sure `how_many` clips for what somebody typed are on disk. Returns them as clips.

    They come from the front of find(), or from anywhere in it with `shuffle`. first: what is on the screen. As long as one
    of those is there, only they are used, also when they are few because the others were left out. on_progress(done, how_many).
    Gives back fewer when that is all there is; note() then says why in plain words.
    Raises PixabayError only when there is not a single clip to use.
    """
    global _note
    _note = None
    tell = on_progress or (lambda *_: None)
    found = find(key, text, skip=skip, first=first, used=used, patient=True, go_on=lambda: tell(0, how_many))
    everything = found.clips
    found.clips = [c for c in everything if c["pid"] in set(first)] or everything
    if shuffle:
        shuffle.shuffle(found.clips)
    trouble = found.trouble

    folder = _paths().clips_dir() / "Pixabay"
    folder.mkdir(parents=True, exist_ok=True)
    credit = _credit(folder)
    got: list[dict] = []
    failed = 0
    tell(0, how_many)
    for clip in found.clips:
        if len(got) >= how_many or failed >= 4:
            break
        path = folder / f"pixabay-{clip['pid']}.mp4"
        try:
            if not path.exists():
                if got or failed:
                    time.sleep(PAUSE)
                _download(clip, path)
            info = _describe(path)
            if info is None:
                path.unlink(missing_ok=True)
                raise PixabayError(DOWN)
        except PixabayError as e:
            trouble, failed = e, failed + 1
            if e.kind in ("disk", "blocked"):
                break
            continue
        failed = 0
        entry = credit.setdefault(str(clip["pid"]), {
            "file": path.name, "maker": clip["user"], "page": clip["page_url"], "tags": clip["tags"],
            "licence": LICENCE, "saved": dt.date.today().isoformat(), "terms": []})
        if clip["term"] not in entry["terms"]:
            entry["terms"].append(clip["term"])
        _write(folder / "credit.json", credit)
        got.append(info)
        tell(len(got), how_many)

    from . import words
    if trouble and len(got) < how_many:  # clips saved earlier for the same words still do the job
        here = {number(c["path"]) for c in got}.union(skip)
        got += [c for c in saved(words.terms_for(text)) if number(c["path"]) not in here][:how_many - len(got)]
    if not got:
        raise trouble or PixabayError(found.note(), "none")
    _note = found.missing()
    if len(got) < how_many:
        _note = str(trouble) if trouble else _note or (None if len(found.clips) < len(everything) else
            f"Pixabay only had {len(got)} usable clip{'s' if len(got) != 1 else ''} for that search.")
    return got


_note: str | None = None


def note() -> str | None:
    """Why the last fetch() came back with fewer clips than asked, or without one of the wishes. Or None."""
    return _note


def number(path: Path | str) -> int | None:
    """Which Pixabay clip a file is."""
    found = re.fullmatch(r"pixabay-(\d+)\.mp4", Path(path).name)
    return int(found[1]) if found else None


def saved(terms: list[str] | None = None) -> list[dict]:
    """Pixabay clips already on disk, only those found with these search words when given."""
    return [info for *_, info in _on_disk(terms)]


def _had(terms: list[str]) -> list[dict]:
    """The same, in the shape of what a search finds."""
    return [{"pid": pid, "user": entry.get("maker", ""), "page_url": entry.get("page", ""), "tags": entry.get("tags", ""),
             "duration": info["duration"], "term": next(t for t in terms if t.lower() in map(str.lower, entry["terms"])),
             "preview_url": Path(info["thumb"]), "download_url": ""} for pid, entry, info in _on_disk(terms)]


def _on_disk(terms: list[str] | None) -> list[tuple[int, dict, dict]]:
    folder = _paths().clips_dir() / "Pixabay"
    wanted = {t.lower() for t in terms or ()}
    out = []
    for pid, entry in _credit(folder).items():
        path = folder / entry["file"]
        if path.exists() and (not wanted or wanted & {t.lower() for t in entry["terms"]}):
            out.append((int(pid), entry, _describe(path)))
    return [found for found in out if found[2]]


def _download(clip: dict, dest: Path) -> None:
    """Save one clip. A half-finished file never gets the real name."""
    if shutil.disk_usage(dest.parent).free < MIN_FREE_DISK:
        raise PixabayError(f"Your {DEVICE} is almost out of space. Free up a few GB, then try again.", "disk")
    part = dest.with_name(f".{dest.stem}-{uuid.uuid4().hex[:8]}.part")
    problem = None
    try:
        with httpx.stream("GET", clip["download_url"], timeout=30, follow_redirects=True,
                          headers={"User-Agent": USER_AGENT}) as answer:
            if answer.status_code == 403 or "html" in answer.headers.get("content-type", ""):
                problem = PixabayError(BLOCKED, "blocked")
            elif answer.status_code != 200:
                problem = PixabayError(DOWN)
            else:
                size = 0
                with open(part, "wb") as f:
                    for chunk in answer.iter_bytes(1 << 16):
                        size += len(chunk)
                        if size > MAX_BYTES:
                            problem = PixabayError("That clip was too big to download.")
                            break
                        f.write(chunk)
        if not problem:
            os.replace(part, dest)
    except (httpx.HTTPError, httpx.InvalidURL):
        problem = PixabayError(OFFLINE, "offline")
    except OSError:
        problem = PixabayError(f"The clip could not be saved. Check that your {DEVICE} has free space.", "disk")
    finally:
        part.unlink(missing_ok=True)
    if problem:
        raise problem


# --- small helpers ---------------------------------------------------------------------


def _paths():
    from . import paths
    return paths


def _describe(path: Path) -> dict | None:
    from . import clips
    return clips.describe(path)


def _credit(folder: Path) -> dict:
    try:
        data = json.loads((folder / "credit.json").read_text("utf-8"))
        return {k: {"terms": [], **v} for k, v in data.items() if v.get("file")}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def _write(path: Path, data) -> None:
    """Written next to it first, so a crash never leaves half a file."""
    part = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}")
    part.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    os.replace(part, path)
