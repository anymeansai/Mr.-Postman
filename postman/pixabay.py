"""Free stock clips from Pixabay, through their official API.

Their rules, kept here: answers are cached for 24 hours, only clips that get used are
downloaded, one at a time, and every clip's maker and page are written to credit.json.

The key travels in the web address, so no address is ever logged or put in an error.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
import shutil
import time
import uuid
from pathlib import Path

import httpx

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


class PixabayError(Exception):
    """The message is plain words for the person. `kind`: key, blocked, busy, offline, disk, none, other."""

    def __init__(self, message: str, kind: str = "other"):
        super().__init__(message)
        self.kind = kind


BAD_KEY = "Pixabay did not accept that key. Open pixabay.com/api/docs, sign in, copy the key again and paste it here."
NO_KEY = "Add your free Pixabay key first. You get it at pixabay.com/api/docs after signing in."
BLOCKED = ("Pixabay blocked the call from this computer. Your key may be fine. "
           "Use your own clips or clips from Pexels for now, and try Pixabay again later.")
BUSY = "Pixabay says that was too many searches at once. Wait a minute, then try again."
OFFLINE = "Could not reach Pixabay. Check your internet connection, then try again."
DOWN = "Pixabay is having problems right now. Try again in a few minutes, or use your own clips."


class _HideKey(logging.Filter):
    """httpx logs every web address it calls, and ours has the key in it."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "key=" not in record.getMessage()


logging.getLogger("httpx").addFilter(_HideKey())


def clean_key(key: str | None) -> str:
    """The key itself, also when someone pastes a bit more, like `key=123-abc&q=...` or quotes."""
    text = str(key or "").strip().strip("\"'`")
    found = re.search(r"[?&]?key=([^&\s]+)", text)
    return re.sub(r"\s", "", found[1] if found else text)


# --- asking the API --------------------------------------------------------------------


def _ask(key: str, params: dict) -> dict:
    """One API call. Raises PixabayError, never anything that holds the web address."""
    key = clean_key(key)
    if not key:
        raise PixabayError(NO_KEY, "key")
    for attempt in (1, 2):
        answer = None
        try:
            # No redirects: the key must not follow one to another site.
            answer = httpx.get(API_URL, params={"key": key, **params}, timeout=20,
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


def search(key: str, term: str, page: int = 1) -> list[dict]:
    """Clips for a search word: what shows it first, and of those the best for a vertical video.

    Pixabay would rather send anything than nothing: a search it has little for comes back with flowers."""
    term = _trim(term, 100)
    found = {}
    for clip in _cached(key, term, page):
        clip["fit"] = _fit(clip, term)
        if clip["fit"] < NOT or not _pretty(clip) or _pretty({"tags": term}):
            found[clip["pid"]] = clip
    # There is no "vertical" filter for video, but many makers put the word in their tags. It must not be all that fits.
    if "vertical" not in term.lower():
        for clip in _cached(key, f"{_trim(term, 91)} vertical".strip(), page):
            clip["fit"] = _fit(clip, term)
            if clip["fit"] == ALL:
                found.setdefault(clip["pid"], clip)
    return sorted(found.values(), key=_order)  # stable, so Pixabay's own order is kept inside a rank


ALL, SOME, NOT = 0, 1, 2  # how many of the words of a search are in the tags of a clip
PRETTY = {"flower", "blossom", "bloom", "nature", "garden", "landscape", "meadow", "plant", "leaf", "butterfly", "bird", "rose",
          "tulip", "grass", "spring", "petal", "botanical", "floral", "field", "sunset", "sunrise", "lake", "duck", "bee"}


def _words(text: str) -> set[str]:
    """Without endings, so that "boxing" finds "boxer" and "flames" finds "flame"."""
    return {re.sub(r"(?<=\w{3})(ings?|ers?|es|ed|s|e)$", "", w) for w in re.findall(r"\w+", text.lower())}


def _fit(clip: dict, term: str) -> int:
    wanted = _words(term)
    there = wanted & _words(clip["tags"])
    return ALL if there == wanted else SOME if there else NOT


def _pretty(clip: dict) -> bool:
    return bool(_words(clip["tags"]) & _words(" ".join(PRETTY)))


def _order(clip: dict) -> tuple[int, int]:
    return clip["fit"], _rank(clip)


def _trim(term: str, most: int) -> str:
    term = " ".join(str(term or "").split())
    return term if len(term) <= most else term[:most + 1].rsplit(" ", 1)[0][:most]


def _rank(clip: dict) -> int:
    w, h = clip["width"], clip["height"]
    if h > w:
        return 0 if w >= 1080 else 1
    return 2 if h >= 1920 else 3  # a sharp crop needs the tall 4K file


def _cached(key: str, q: str, page: int) -> list[dict]:
    folder = _paths().cache_dir() / "pixabay"
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha1(f"{q.lower()}|{page}|{PER_PAGE}".encode()).hexdigest()
    saved = folder / f"{name}.json"
    hits = None
    if _fresh(saved):
        hits = _json(saved.read_text("utf-8"))
    if not isinstance(hits, list):
        hits = _ask(key, {"q": q, "page": max(1, int(page)), "per_page": PER_PAGE,
                          "safesearch": "true", "video_type": "all"})["hits"]
        for old in folder.glob("*.json"):
            if not _fresh(old):
                old.unlink(missing_ok=True)
        _write(saved, hits)
    return [clip for clip in map(_clip, hits) if clip]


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


# --- downloading -----------------------------------------------------------------------


def fetch(key: str, terms: list[str] | str | None, how_many: int = 8, on_progress=None, least: int = 0) -> list[dict]:
    """Make sure `how_many` clips for these search words are on disk. Returns them as clips.

    terms: search words, or what somebody typed. on_progress(done, how_many). least: so many of the terms are searched
    whatever happens, because they are different wishes.
    Gives back fewer when that is all there is; note() then says why in plain words.
    Raises PixabayError only when there is not a single clip to use.
    """
    global _note
    _note = None
    from . import words
    terms = words.terms_for(terms) if isinstance(terms, str) or not terms else [t for t in terms if t.strip()]
    if not clean_key(key):
        raise PixabayError(NO_KEY, "key")

    results, trouble = [], None
    for n, term in enumerate(terms):
        # Given a long list, search only as many words as it takes: enough clips, enough variety.
        if n >= max(3, least, how_many // 4) and sum(map(len, results)) >= 3 * how_many:
            break
        try:
            results.append([{**c, "term": term} for c in search(key, term)])
        except PixabayError as e:
            trouble = e
            if e.kind != "other":  # the next word would hit the same wall
                break
    if trouble and trouble.kind == "key":
        raise trouble

    folder = _paths().clips_dir() / "Pixabay"
    folder.mkdir(parents=True, exist_ok=True)
    credit = _credit(folder)
    got: list[dict] = []
    failed = 0
    if on_progress:
        on_progress(0, how_many)
    for clip in _best_mix(results):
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
        if on_progress:
            on_progress(len(got), how_many)

    # Offline or blocked: clips saved earlier for the same words still do the job.
    if trouble and len(got) < how_many:
        have = {c["id"] for c in got}
        got += [c for c in saved(terms) if c["id"] not in have][:how_many - len(got)]
    if not got:
        raise trouble or PixabayError(
            f"Pixabay has no usable clips for “{', '.join(terms)}”. Try another search word.", "none")
    if len(got) < how_many:
        _note = str(trouble) if trouble else (
            f"Pixabay only had {len(got)} usable clip{'s' if len(got) != 1 else ''} for that search.")
    return got


_note: str | None = None


def note() -> str | None:
    """Why the last fetch() came back with fewer clips than asked, or None."""
    return _note


def saved(terms: list[str] | None = None) -> list[dict]:
    """Pixabay clips already on disk, only those found with these search words when given."""
    folder = _paths().clips_dir() / "Pixabay"
    wanted = {t.lower() for t in terms or ()}
    out = []
    for entry in _credit(folder).values():
        path = folder / entry["file"]
        if path.exists() and (not wanted or wanted & {t.lower() for t in entry["terms"]}):
            out.append(_describe(path))
    return [c for c in out if c]


def _best_mix(results: list[list[dict]]) -> list[dict]:
    """Take turns between search words, best rank first, and not everything from one maker."""
    ranks: dict[tuple[int, int], list[dict]] = {}
    seen: set[int] = set()
    for i in range(max(map(len, results), default=0)):
        for found in results:
            if i < len(found) and found[i]["pid"] not in seen:
                seen.add(found[i]["pid"])
                ranks.setdefault(_order(found[i]), []).append(found[i])
    first, later, per_maker = [], [], {}
    for rank in sorted(ranks):
        for clip in ranks[rank]:
            per_maker[clip["user"]] = per_maker.get(clip["user"], 0) + 1
            (first if per_maker[clip["user"]] <= 3 else later).append(clip)
    return first + later


def _download(clip: dict, dest: Path) -> None:
    """Save one clip. A half-finished file never gets the real name."""
    if shutil.disk_usage(dest.parent).free < MIN_FREE_DISK:
        raise PixabayError("Your Mac is almost out of space. Free up a few GB, then try again.", "disk")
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
        problem = PixabayError("The clip could not be saved. Check that your Mac has free space.", "disk")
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
