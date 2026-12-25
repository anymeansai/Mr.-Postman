"""Is there a newer Mr. Postman, and is there one for the phone? Asked at GitHub, and only while somebody looks at the place that
says it, at most once a day.
GitHub is told nothing about this copy or the person. Without internet nobody hears about it.
"""

import re
import threading
from datetime import timedelta

from postman import DEVICE, VERSION
from postman.engine import Refused
from postman.publish import base
from postman.store import iso, parse_iso

LATEST = "https://api.github.com/repos/anymeansai/Mr.-Postman/releases/latest"
APP = "Mr-Postman.apk"
FILE = APP if DEVICE == "phone" else "Mr-Postman.dmg"
GET = "https://github.com/anymeansai/Mr.-Postman/releases/latest/download/"

_one = threading.Lock()


def look(engine) -> dict:
    """{} or the newer version, with the address of the file for this device. The copy for trying cannot become the real one, so
    it says that there is one, whatever its number is."""
    found = _latest(engine)
    if not found or FILE not in found["files"]:  # a release can be for the Mac only
        return {}
    if engine.for_trying:
        return {"version": found["version"], "url": GET + FILE, "real": True}
    return {"version": found["version"], "url": GET + FILE} if _number(found["version"]) > _number(VERSION) else {}


def phone_app(engine) -> dict:
    """The address of the app for the phone, unless it is sure that there is nothing yet."""
    for again in (False, True):  # it may have come out since the last look
        found = _latest(engine, again)
        if not found or not found["version"] or APP in found["files"]:
            return {"url": GET + APP}
    raise Refused("The app for your phone is not out yet. Try again after the next update.")


def _latest(engine, again: bool = False) -> dict | None:
    """The last release: its version and which of our files are in it. None when GitHub could not be asked."""
    with _one:
        noted, now = engine.store.setting("_latest", {}), engine.now()
        if again or not noted or not timedelta() <= now - parse_iso(noted["asked"]) < timedelta(days=1):
            try:
                said = base.call("GET", LATEST, timeout=10, headers={"User-Agent": "Mr. Postman"}).data
            except base.Lost:
                return None  # it was not asked, so the next look may try again
            tag, files = said.get("tag_name"), said.get("assets") if isinstance(said.get("assets"), list) else []
            names = [f.get("name") for f in files if isinstance(f, dict)]
            noted = {"asked": iso(now), "version": tag.removeprefix("v") if isinstance(tag, str) else "",
                     "files": [name for name in (APP, "Mr-Postman.dmg") if name in names]}
            engine.store.set_setting("_latest", noted)
    return noted


def _number(version: str) -> tuple:
    return tuple(map(int, version.split("."))) if re.fullmatch(r"\d{1,4}(\.\d{1,4}){1,3}", version, re.ASCII) else ()
