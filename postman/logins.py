"""The logins on their way from the Mac to the phone: one QR code, from screen to camera. No network, no file, no log.

The page on the Mac draws it (qr in ui/index.html), the phone's scanner reads it (androidapp.py). In the code is "MRP1" and
then JSON, in plain letters. Not packed: a scanner hands over text, and bytes that are none may arrive changed. Written as
letters again, a packed one would be as long as this.

Left out on purpose:
- songs, videos and posts. A post that waits on two devices could go out twice.
- the login of the person's own Facebook profile and the other Pages: only the Page in use is needed for posting.
- when YouTube was last signed in to. A Google project in testing ends that after 7 days, a published one does not, and we
  cannot see which one it is. When it ends, the phone says so by itself, with the button that helps.
"""

import json
import re

from postman import secrets
from postman.engine import NAMES, PLATFORMS, Engine, Refused, join

MARK = "MRP1"
MOST = 1500  # letters. With more the squares get too small for a camera at arm's length
_KEY = r"[!-~]{8,600}"
_WAY = "zernio|direct"
# What may be in it. The logins have all of their parts, the last two only what there is.
LOGINS = {
    "zernio": "sk_" + _KEY,
    "youtube_client": {"client_id": r"[\w\-]{1,200}\.apps\.googleusercontent\.com", "client_secret": r"[\w\-]{10,200}"},
    "youtube_token": {"refresh_token": _KEY},
    # Half an emoji (the last two) can be neither saved nor shown.
    "facebook": {"page_id": r"\d{1,30}", "name": "[^\x00-\x1f\ud800-\udfff]{0,200}", "token": _KEY},
    "pixabay": _KEY,
}
CHOICES = {"routes": {"youtube": _WAY, "facebook": _WAY}, "accounts": dict.fromkeys(PLATFORMS, r"[\w.\-]{1,100}")}
CALLED = {"zernio": "TikTok and Instagram", "youtube_client": "YouTube", "youtube_token": "YouTube", "facebook": "Facebook",
          "pixabay": "Stock clips"}
NOT_OURS = "That is not the code from your computer. On your Mac, open Connections and press Use on my phone."


def _fits(name: str, value) -> bool:
    shape = LOGINS.get(name) or CHOICES.get(name)
    if not shape or isinstance(shape, str):
        return bool(shape) and _is(value, shape)
    if not isinstance(value, dict) or value.keys() - shape.keys() or name in LOGINS and shape.keys() - value.keys():
        return False
    return all(_is(value[k], shape[k]) for k in value)


def _is(value, shape: str) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(shape, value, re.ASCII))


def _saved(name: str):
    if isinstance(LOGINS[name], str):
        return secrets.get(name)
    everything = secrets.get_json(name)
    return {k: everything.get(k) for k in LOGINS[name]}


def show(engine: Engine) -> dict:
    """On the Mac: the text for the code. Whoever has it can post, so it goes to the window and nowhere else."""
    kept = {name: _saved(name) for name in LOGINS}
    kept = {name: value for name, value in kept.items() if _fits(name, value)}
    if "youtube_client" not in kept:
        kept.pop("youtube_token", None)
    if secrets.refused():
        raise Refused(secrets.REFUSED)
    if not kept:
        raise Refused("There is nothing to take along yet. Connect something here first.")
    routes = engine.settings()["routes"]
    choices = {"routes": {p: routes[p] for p in CHOICES["routes"]}, "accounts": engine.zernio_accounts()}

    def text() -> str:
        return MARK + json.dumps(kept | choices, separators=(",", ":"))

    left = [name for name in ("facebook",) if name in kept and len(text()) > MOST]
    for name in left:
        del kept[name]
    if not kept or len(text()) > MOST:
        raise Refused("Your logins are too long for one code. Connect your phone by hand, under Connections there.")
    engine.store.set_setting("_other", True)
    return {"code": text(), "left": [CALLED[name] for name in left]}


def read(text) -> dict:
    """On the phone: what was scanned, checked to the last letter before anything is done with it."""
    if isinstance(text, str) and not text.startswith(MARK) and re.match(r"MRP\d", text):
        raise Refused("Your Mac has a newer Mr. Postman than this phone. Get the new one here too, then scan again.")
    bundle = None
    if isinstance(text, str) and text.startswith(MARK) and len(text) <= MOST:
        try:
            bundle = json.loads(text.removeprefix(MARK))
        except (ValueError, RecursionError):
            pass
    good = isinstance(bundle, dict) and bundle.keys() & LOGINS.keys() and all(_fits(k, v) for k, v in bundle.items())
    if not good or "youtube_token" in bundle and "youtube_client" not in bundle:
        raise Refused(NOT_OURS)
    return bundle


def replaced(engine: Engine, bundle: dict) -> str:
    """What the phone has already, and would be another one after this. "" when nothing gets lost."""
    names = [CALLED[k] for k in LOGINS if k in bundle and _fits(k, _saved(k)) and _saved(k) != bundle[k]]
    now = engine.state()["connections"]
    names += [NAMES[p] for p, way in bundle.get("routes", {}).items() if now[p]["ok"] and now[p]["route"] != way]
    return join(dict.fromkeys(names)) if names else ""


def keep(engine: Engine, bundle: dict) -> None:
    """Saves all of it in one go, and looks what works."""
    new = {k: v if isinstance(v, str) else json.dumps(v) for k, v in bundle.items() if k in LOGINS}
    if "youtube_client" in bundle and "youtube_token" not in bundle and _saved("youtube_client") != bundle["youtube_client"]:
        new["youtube_token"] = ""  # a login belongs to the key it was made with
    secrets.put(new)
    engine.store.set_setting("routes", {**engine.settings()["routes"], **bundle.get("routes", {})})
    engine.store.set_setting("_accounts", bundle.get("accounts", {}))
    engine.store.set_setting("_other", True)
    engine.start_over()
