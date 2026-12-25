"""Is there a newer Mr. Postman? Asked at GitHub, at most once a day, and only while somebody looks at the place that says it.
GitHub is told nothing about this copy or the person. Without internet nobody hears about it.
"""

import re
import threading
from datetime import timedelta

from postman import DEVICE, VERSION
from postman.publish import base
from postman.store import iso, parse_iso

LATEST = "https://api.github.com/repos/anymeansai/Mr.-Postman/releases/latest"
FILE = "Mr-Postman.apk" if DEVICE == "phone" else "Mr-Postman.dmg"
GET = f"https://github.com/anymeansai/Mr.-Postman/releases/latest/download/{FILE}"

_one = threading.Lock()


def look(engine) -> dict:
    """{} or the newer version, with the address of the file for this device."""
    with _one:
        noted, now = engine.store.setting("_news", {}), engine.now()
        if not noted or not timedelta() <= now - parse_iso(noted["asked"]) < timedelta(days=1):
            try:
                said = base.call("GET", LATEST, timeout=10, headers={"User-Agent": "Mr. Postman"}).data
            except base.Lost:
                return {}  # it was not asked, so the next look may try again
            files = said.get("assets") if isinstance(said.get("assets"), list) else []
            there = any(isinstance(f, dict) and f.get("name") == FILE for f in files)  # a release can be for the Mac only
            noted = {"asked": iso(now), "version": str(said.get("tag_name")).removeprefix("v") if there else ""}
            engine.store.set_setting("_news", noted)
    return {"version": noted["version"], "url": GET} if _number(noted["version"]) > _number(VERSION) else {}


def _number(version: str) -> tuple:
    return tuple(map(int, version.split("."))) if re.fullmatch(r"\d{1,4}(\.\d{1,4}){1,3}", version, re.ASCII) else ()
