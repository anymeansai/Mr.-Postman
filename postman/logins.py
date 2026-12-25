"""The logins on their way from the Mac to the phone: one QR code, from screen to camera. No network, no file, no log.

The window of the Mac app reads them and hands them to its page (macapp.py), which draws the code (qr in ui/index.html). The
phone's scanner reads it (androidapp.py). The program that answers on 127.0.0.1 never gives them away: on a Mac every other
program, and every other person signed in to it, can ask there too. In the code is "MRP1" and then JSON, in plain letters. Not packed: a scanner hands over text, and bytes that are none may arrive changed. Written as
letters again, a packed one would be as long as this.

Left out on purpose:
- songs, videos and posts. A post that waits on two devices could go out twice.
- the login of the person's own Facebook profile and the other Pages: only the Page in use is needed for posting.
- when YouTube was last signed in to. A Google project in testing ends that after 7 days, a published one does not, and we
  cannot see which one it is. When it ends, the phone says so by itself, with the button that helps.
"""

import json
import re

from postman import news, secrets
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
CALLED = {"zernio": ["TikTok", "Instagram"], "youtube_client": ["YouTube"], "youtube_token": ["YouTube"], "facebook": ["Facebook"],
          "pixabay": ["Stock clips"]}
NOT_OURS = ('That is not the code from your computer. On your Mac, open Connections, press Use on my phone, then '
            '"I have it, show my logins".')
THE_APP = 'That code is for getting the app. On your Mac, press "I have it, show my logins".'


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


def show(state: dict) -> dict:
    """On the Mac: the text for the code, with the ways to post and the accounts that the page shows. Whoever has it can post, so
    only the window asks for it, after the person has said yes there."""
    kept = {name: _saved(name) for name in LOGINS}
    kept = {name: value for name, value in kept.items() if _fits(name, value)}
    if "youtube_client" not in kept:
        kept.pop("youtube_token", None)
    if secrets.refused():
        raise Refused(secrets.REFUSED)
    if not kept:
        raise Refused("There is nothing to take along yet. Connect something here first.")
    now = state["connections"]
    choices = {"routes": {p: now[p]["route"] for p in CHOICES["routes"]},
               "accounts": {p: c["account"] for p, c in now.items() if c["account"] and c["route"] == "zernio"}}

    def text() -> str:
        return MARK + json.dumps(kept | choices, separators=(",", ":"))

    left = [name for name in ("facebook",) if name in kept and len(text()) > MOST]
    for name in left:
        del kept[name]
    if not kept or len(text()) > MOST:
        raise Refused("Your logins are too long for one code. Connect your phone by hand, under Connections there.")
    return {"code": text(), "left": [called for name in left for called in CALLED[name]]}


def read(text) -> dict:
    """On the phone: what was scanned, checked to the last letter before anything is done with it."""
    if isinstance(text, str) and not text.startswith(MARK) and re.match(r"MRP\d", text):
        raise Refused("Your Mac has a newer Mr. Postman than this phone. Get the new one here too, then scan again.")
    if isinstance(text, str) and text.startswith(news.GET):  # the first of the two codes that the Mac shows
        raise Refused(THE_APP)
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


def replaced(engine: Engine, bundle: dict) -> dict:
    """What the phone has already, and would be another one after this: the names, "" when nothing gets lost, and how many
    planned posts are out of reach then."""
    lost = [k for k in LOGINS if k in bundle and _fits(k, _saved(k)) and _saved(k) != bundle[k]]
    names, now, mine = [name for k in lost for name in CALLED[k]], engine.state()["connections"], engine.zernio_accounts()
    # Another account, or another way to post, counts too. Also for one that is signed out at the moment: it was chosen here.
    names += [NAMES[p] for p, account in bundle.get("accounts", {}).items() if mine.get(p, account) != account]
    names += [NAMES[p] for p, way in bundle.get("routes", {}).items()
              if now[p]["route"] != way and (now[p]["ok"] or now[p]["name"])]
    made_with = {"zernio": {"zernio"}, "youtube": {"youtube_client", "youtube_token"}, "facebook": {"facebook"}}
    posts = sum(not made_with["zernio" if post["route"] == "zernio" else post["platform"]].isdisjoint(lost)
                for post in engine.store.rows("posts", "status = 'scheduled'"))
    return {"there": join(dict.fromkeys(names)) if names else "", **({"posts": posts} if posts else {})}


def keep(engine: Engine, bundle: dict) -> None:
    """Saves all of it in one go. What works is looked up afterwards (start_over)."""
    new = {k: v if isinstance(v, str) else json.dumps(v) for k, v in bundle.items() if k in LOGINS}
    if "youtube_client" in bundle and "youtube_token" not in bundle and _saved("youtube_client") != bundle["youtube_client"]:
        new["youtube_token"] = ""  # a login belongs to the key it was made with
    secrets.put(new)
    engine.store.set_setting("routes", {**engine.settings()["routes"], **bundle.get("routes", {})})
    engine.store.set_setting("_accounts", {**engine.zernio_accounts(), **bundle.get("accounts", {})})
    engine.store.set_setting("_other", True)
    engine.start_over()
