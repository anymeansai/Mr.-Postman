"""The person's video clips: what is in the Clips folder, new ones coming in, which ones to use.

Everything sits in one folder they can see. Clips from Pixabay live in Clips/Pixabay, clips
downloaded by hand from Pexels are known by their file name, the rest is theirs.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import threading
import time
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

from postman import DEVICE

VIDEO_TYPES = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".mts", ".m2ts", ".3gp", ".mpg", ".mpeg", ".wmv"}
UNFINISHED = (".crdownload", ".download", ".part", ".partial", ".opdownload", ".tmp")
STOCK_FOLDER = "Pixabay"

# The names Pexels gives its downloads, now and in earlier years:
#   12345678-hd_1080_1920_30fps.mp4   pexels-someone-12345 (2160p).mp4   production_id_12345 (1080p).mp4
_PEXELS = re.compile(r"^(\d{4,}-(sd|hd|uhd|hq|qhd)_\d+_\d+_[\d._]+fps|pexels[-_ ]|production[_ ]id[_ -])", re.I)

NOTES = 2                        # goes up when clips have to be looked at again. 2: the length is that of the picture

UNREADABLE = "This file could not be opened as a video. It may be damaged or not fully copied."
NO_PICTURE = "This file has sound but no picture."


class ClipError(Exception):
    """The message is plain words for the person."""


def _paths():
    from . import paths
    return paths


def _ff():
    from . import ff
    return ff


# --- what is in the folder -------------------------------------------------------------

_lock = threading.RLock()
_known: dict[str, dict] = {}     # clip id -> what we found out about it
_broken: dict[str, str] = {}     # clip id -> why it cannot be used. Never saved, so a restart looks again
_grabbed: set[str] = set()       # fingerprints of files already copied from Downloads
_deleted: dict[str, list] = {}   # fingerprint of a clip that was deleted -> [where it was in the folder, its mtime_ns]
_loaded_from: Path | None = None
_problems: list[dict] = []
_bad_downloads: list[dict] = []
_scanned = False


def scan(on_progress=None) -> list[dict]:
    """Every usable clip in the Clips folder, newest first. Only looks inside files it has not seen."""
    global _problems, _scanned
    with _lock:
        _load()
        files = [(p, st, _id(p, st)) for p, st in _files()]
        new = [f for f in files if f[2] not in _known and f[2] not in _broken]
        if new:
            _ff().exe()  # if the video tool itself is missing, say that instead of blaming every clip
            with ThreadPoolExecutor(min(4, os.cpu_count() or 2)) as pool:
                for done, _ in enumerate(pool.map(lambda f: _look(*f), new), 1):
                    if on_progress:
                        on_progress(done / len(new))
        here = {cid for _, _, cid in files}
        gone = [cid for cid in _known if cid not in here]
        for cid in gone:
            _thumb(cid).unlink(missing_ok=True)
            del _known[cid]
        for cid in _broken.keys() - here:
            del _broken[cid]
        if new or gone:
            _save()

        found, bad = [], []
        for path, st, cid in sorted(files, key=lambda f: (-f[1].st_ctime, f[0].name.lower())):
            if cid in _known:
                found.append(_clip(path, cid))
            else:
                bad.append({"name": path.name, "why": _broken[cid]})
                if time.time() - st.st_mtime < 60:
                    del _broken[cid]  # maybe still being copied, so look again next time
        _problems, _scanned = bad, True
        return found


def problems() -> list[dict]:
    """[{"name", "why"}] for files in the folder that cannot be used."""
    if not _scanned:
        scan()
    return _problems + _bad_downloads


def describe(path: Path | str) -> dict | None:
    """The clip dict for one file in the Clips folder, or None when it is not a usable video."""
    path = Path(path)
    with _lock:
        _load()
        try:
            st = path.stat()
        except OSError:
            return None
        cid = _id(path, st)
        if cid not in _known:
            _look(path, st, cid)
            _save()
        return _clip(path, cid) if cid in _known else None


def _files() -> list[tuple[Path, os.stat_result]]:
    out = []
    for folder, inside, names in os.walk(_paths().clips_dir()):
        inside[:] = [d for d in inside if not d.startswith(".") and not d.lower().endswith(UNFINISHED)]
        for name in names:
            # Dot files include the "._name.mov" twins macOS leaves on USB sticks.
            if name.startswith(".") or Path(name).suffix.lower() not in VIDEO_TYPES:
                continue
            path = Path(folder, name)
            try:
                out.append((path, path.stat()))
            except OSError:
                continue  # deleted while we were looking, or a broken alias
    return out


def _id(path: Path, st: os.stat_result) -> str:
    return hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8", "surrogatepass")).hexdigest()


def _look(path: Path, st: os.stat_result, cid: str) -> None:
    """Open one file and remember what is in it, or why it cannot be used."""
    ff = _ff()
    try:
        if not st.st_size:
            raise ClipError("This file is empty.")
        p = ff.probe(path, measure=True)
        if not p.has_video or not p.width or not p.height:
            raise ClipError(NO_PICTURE if p.has_audio else UNREADABLE)
        if p.duration < 0.3:
            raise ClipError("This clip is too short to use.")
        ff.thumbnail(path, _thumb(cid))  # also proves that the picture itself can be read
    except (ClipError, ff.FFError) as e:
        # The screen already shows the name next to this.
        _broken[cid] = str(e).replace(f"“{path.name}”", "This file") or UNREADABLE
    except OSError:
        _broken[cid] = UNREADABLE
    else:
        _broken.pop(cid, None)
        _known[cid] = {"duration": round(float(p.duration), 3), "width": int(p.width),
                       "height": int(p.height), "hdr": bool(p.hdr)}


def _clip(path: Path, cid: str) -> dict:
    return {"id": cid, "path": str(path), "name": path.name, **_known[cid],
            "source": _source(path), "thumb": str(_thumb(cid))}


def _source(path: Path) -> str:
    if STOCK_FOLDER in path.relative_to(_paths().clips_dir()).parts[:-1]:
        return "pixabay"
    return "pexels" if _PEXELS.match(path.name) else "mine"


def _thumb(cid: str) -> Path:
    return _paths().thumbs_dir() / f"clip-{cid}.jpg"


def _load() -> None:
    """Read what we knew last time, once (again when the data folder is another one)."""
    global _loaded_from, _scanned
    file = _paths().cache_dir() / "clips.json"
    if _loaded_from == file:
        return
    for notes in (_known, _broken, _grabbed, _deleted):
        notes.clear()
    try:
        data = json.loads(file.read_text("utf-8"))
        _grabbed.update(data["grabbed"])
        _deleted.update(data.get("deleted") or {})
        if data.get("version") == NOTES:
            _known.update({cid: c for cid, c in data["clips"].items() if _thumb(cid).exists()})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # no notes yet, or damaged ones: look at every file again
    _loaded_from, _scanned = file, False


def _save() -> None:
    file = _paths().cache_dir() / "clips.json"
    part = file.with_suffix(".new")
    try:
        part.write_text(json.dumps({"version": NOTES, "clips": _known, "grabbed": sorted(_grabbed),
                                    "deleted": _deleted}), "utf-8")
        os.replace(part, file)
    except OSError:
        part.unlink(missing_ok=True)  # only a shortcut; without it the next start is slower


# --- new clips coming in ---------------------------------------------------------------


def add_file(source, name: str | None = None) -> dict:
    """Copy a video (a path or an open file) into the Clips folder and describe it.

    The original is never moved or changed. A clip that is already there is not added twice.
    """
    from_disk = isinstance(source, (str, os.PathLike))
    source = Path(source) if from_disk else getattr(source, "file", source)
    name = _tidy_name(name or (source.name if from_disk else ""))
    if from_disk and not Path(name).suffix:
        name += source.suffix
    if Path(name).suffix.lower() not in VIDEO_TYPES:
        raise ClipError(f"“{name}” is not a video. Add MP4 or MOV files.")

    folder = _paths().clips_dir()
    part = folder / f".adding-{uuid.uuid4().hex}.part"  # hidden, so a scan never sees half a file
    try:
        if from_disk:
            # Not copy2: that also copies Finder's "Locked" mark, and then we could not rename it.
            shutil.copyfile(source, part)
        else:
            with open(part, "wb") as f:
                shutil.copyfileobj(source, f, 1 << 20)
        with _lock:
            _load()
            twin = _twin(part)
            path = twin or _back(part) or _free_name(folder, name)
            if not twin:
                path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(part, path)
            clip = describe(path)
            if not clip:
                why = _broken.pop(_id(path, path.stat()), UNREADABLE)
                if not twin:
                    path.unlink(missing_ok=True)
                raise ClipError(f"“{name}” was not added. {why}")
            return clip
    except OSError as e:
        raise ClipError(_disk_words(e, name)) from e
    finally:
        part.unlink(missing_ok=True)


def going(path: Path | str) -> None:
    """Call this before a clip is deleted. Added again it is the same clip, so what the videos showed of it still counts."""
    path = Path(path)
    with _lock:
        _load()
        try:
            _deleted[_fingerprint(path)] = [str(path.relative_to(_paths().clips_dir())), path.stat().st_mtime_ns]
        except (OSError, ValueError):
            return  # it is gone already
        _save()


def _back(part: Path) -> Path | None:
    """Where this file was before it was deleted. With the time it had it gets its old id there. None when it is a new one."""
    where, when = _deleted.get(_fingerprint(part), (None, 0))
    path = where and _paths().clips_dir() / where
    if not path or path.exists():
        return None
    os.utime(part, ns=(when, when))
    return path


def _disk_words(e: OSError, name: str) -> str:
    if e.errno in (errno.ENOSPC, errno.EDQUOT):
        return f"Your {DEVICE} is out of space. Free up some room, then add the clips again."
    if e.errno in (errno.EPERM, errno.EACCES):
        return f"Your {DEVICE} did not let Mr. Postman read “{name}”. Copy it into your Clips folder yourself."
    if e.errno == errno.ENOENT:
        return f"“{name}” is not there any more. Choose it again."
    return f"“{name}” could not be copied. Try again, or copy it into your Clips folder yourself."


def _tidy_name(name: str) -> str:
    """Just a file name: no folders, no hidden files, nothing Finder dislikes."""
    name = unicodedata.normalize("NFC", str(name)).replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join("-" if c == ":" else c for c in name if c.isprintable()).strip().lstrip(".")
    stem, ext = os.path.splitext(name)
    return (stem.encode()[:180].decode("utf-8", "ignore").strip() or "clip") + ext


def _free_name(folder: Path, name: str) -> Path:
    stem, ext = os.path.splitext(name)
    path, n = folder / name, 2
    while path.exists():
        path, n = folder / f"{stem} {n}{ext}", n + 1
    return path


def _fingerprint(path: Path) -> str:
    """Size plus a hash of both ends: enough to know the same video again under another name."""
    size, end = path.stat().st_size, 1 << 18
    with open(path, "rb") as f:
        h = hashlib.sha1(f.read(end))
        if size > end:
            f.seek(max(end, size - end))
            h.update(f.read(end))
    return f"{size}-{h.hexdigest()}"


def _twin(path: Path) -> Path | None:
    """A clip in the folder with the same content as this file."""
    size, mark = path.stat().st_size, None
    for other, st in _files():
        if st.st_size == size:
            mark = mark or _fingerprint(path)
            if _fingerprint(other) == mark:
                return other
    return None


# --- Pexels ----------------------------------------------------------------------------


def pexels_search_url(term: str) -> str:
    """The Pexels page with upright videos for this word. The person downloads there by hand."""
    term = " ".join(re.sub(r"[/\\?#%]", " ", str(term or "")).split()) or "city night"
    return f"https://www.pexels.com/search/videos/{quote(term, safe='')}/?orientation=portrait"


def downloads_dir() -> Path:
    return Path.home() / "Downloads"


def grab_downloads() -> list[dict]:
    """Copy new Pexels videos from Downloads into the Clips folder. Returns the ones added."""
    folder = downloads_dir()
    try:
        names = sorted(os.listdir(folder))  # on a Mac this is where the "allow access" question appears
    except FileNotFoundError:
        raise ClipError("I could not find your Downloads folder. Drag the videos onto this screen instead.") from None
    except OSError:
        raise ClipError(
            "Your Mac is not letting Mr. Postman look in your Downloads folder. Open System Settings, "
            "Privacy & Security, Files and Folders, and turn on Downloads Folder under Mr Postman. "
            "Then press this button again.") from None

    lower = {n.lower() for n in names}
    added = []
    _bad_downloads.clear()
    with _lock:
        _load()
        if not _files():
            _grabbed.clear()  # an emptied Clips folder means starting over
        for name in names:
            path = folder / name
            if not _PEXELS.match(name) or path.suffix.lower() not in VIDEO_TYPES:
                continue
            if any(name.lower() + end in lower for end in UNFINISHED):
                continue  # Firefox keeps an empty file under the real name until it is done
            try:
                if not path.is_file() or not path.stat().st_size:
                    continue
                mark = _fingerprint(path)
                if mark in _grabbed:
                    continue  # had it before, even if it was deleted from Clips since
                if not _twin(path):
                    added.append(add_file(path, name))
                _grabbed.add(mark)
            except (ClipError, OSError) as e:
                if getattr(e.__cause__ or e, "errno", None) in (errno.ENOSPC, errno.EDQUOT):
                    raise ClipError(_disk_words(e.__cause__ or e, name)) from None
                _bad_downloads.append({"name": name, "why": "This video in Downloads could not be opened. "
                                       "If it is still downloading, wait, then press Add what I downloaded again."})
        _save()
    if _bad_downloads and not added:
        raise ClipError("I found videos from Pexels in Downloads but could not open them. "
                        "Wait until they have finished downloading, then press this button again.")
    return added


# --- choosing --------------------------------------------------------------------------


def choose(mode: str, ids: list[str] | None = None, analysis: dict | None = None,
           options: dict | None = None) -> list[dict]:
    """The clips a batch may use. Which moment goes where is up to the planner.

    folder  everything the person put in the Clips folder
    pick    only `ids`, in the order picked
    stock   Pixabay clips
    mix     both, taking turns

    options: "stock" = the clips pixabay.fetch() returned for this batch. Without it, every
    Pixabay clip on disk counts, or those saved for options["stock_term"] when that is there.
    "clips" = what is in the folder as far as it is known, for when nobody can wait for reading it.
    `analysis` is part of the contract and not needed here.
    """
    options = options or {}
    everything = scan() if options.get("clips") is None else options["clips"]
    if mode == "pick":
        by_id = {c["id"]: c for c in everything}
        chosen = [by_id[i] for i in dict.fromkeys(ids or ()) if i in by_id]
        if not chosen:
            raise ClipError("Pick at least one clip first." if not ids else
                            "The clips you picked are not in your Clips folder any more. Pick some others.")
        return chosen

    own = [c for c in everything if c["source"] != "pixabay"]
    if mode == "folder":
        # Pixabay clips stay out unless they are all there is, so "my folder" means their own.
        chosen = own or everything
        if not chosen:
            raise ClipError("Your Clips folder is empty. Add some videos first, or choose stock clips.")
        return chosen
    if mode not in ("stock", "mix"):
        raise ClipError("Choose where the clips come from: your folder, your own pick, stock clips or a mix.")

    stock = options.get("stock")
    if stock is None:
        stock = [c for c in everything if c["source"] == "pixabay"]
        if "stock_term" in options:  # "" is the mix, and not what other searches brought
            from . import pixabay, words
            fitting = {c["id"] for c in pixabay.saved(words.terms_for(options["stock_term"]))}
            stock = [c for c in stock if c["id"] in fitting] or stock
    if mode == "stock":
        if not stock:
            raise ClipError("There are no Pixabay clips yet. Check your Pixabay key and your internet connection.")
        return list(stock)

    chosen = [c for pair in zip(own, stock) for c in pair]
    chosen += own[len(stock):] + stock[len(own):]
    if not chosen:
        raise ClipError("There are no clips yet. Add some videos to your Clips folder first.")
    return chosen
