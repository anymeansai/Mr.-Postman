"""Zernio API v2: the way in for Instagram and TikTok (and YouTube or Facebook if the person prefers it).

A post is: start an upload, send the file, confirm it, create the post. Only the last step can post
anything. It carries a key and the exact body saved beforehand, so asking again replays the first
answer; and our own id (externalId) finds the post if the answer never came back.

The cover goes along with the post: a moment in the video, or a picture that is uploaded like the video. In v2 the
picture is platformOptions.thumbnailUrl (v1 had other names, and v2 refuses a post with a name it does not know).
"""

import re
import uuid
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from .. import secrets
from . import base
from .base import NAMES, Lost, Outgoing, Progress, Publisher, PublishError, Reply, Result

BASE = "https://api.zernio.com/v2"
SECRET = "zernio"
WHO = "Zernio"
DASHBOARD = "https://zernio.com/dashboard"

# Zernio's temporary storage is emptied after 7 days, so an older upload is not trusted.
UPLOAD_LIFE = timedelta(days=5)
# The address to send the file to works for an hour.
UPLOAD_URL_LIFE = timedelta(minutes=50)
# The free plan allows 60 (weighted) calls a minute, so a batch runs into the limit in normal use.
LONGEST_WAIT = 75
# A post that was asked for just now may not be in Zernio's list yet.
STILL_COMING = timedelta(minutes=1)
# The two that can take a moment of the video as the cover, in milliseconds.
MOMENT = {"tiktok": "videoCoverTimestampMs", "instagram": "thumbOffset"}


def check_key(key: str) -> tuple[bool, str]:
    """Tries a key the person pasted, before it is saved."""
    try:
        key = _tidy(key)
        data = _api("GET", "/auth/verify", key=key).data
    except PublishError as e:
        return False, e.message
    access, details = data.get("access") or {}, data.get("key") or {}
    blocked = {*(access.get("disabledResourceGroups") or []), *(access.get("readOnlyResourceGroups") or []),
               *(details.get("disabledResourceGroups") or [])}
    if details.get("permission") == "read" or access.get("readOnly") or blocked & {"publishing", "accounts"}:
        return False, "This key can only look, not post. In Zernio, make a new key with full access."
    return True, "Zernio is connected."


class Zernio(Publisher):
    route = "zernio"

    def __init__(self, platform: str = "", settings: dict | None = None):
        self.platform = platform
        self.settings = settings or {}

    @property
    def name(self) -> str:
        return NAMES.get(self.platform, "the account")

    # --- accounts ------------------------------------------------------------------------------

    def accounts(self) -> list[dict]:
        """Everything connected in Zernio that this app can post to."""
        return [{"id": a["id"], "platform": a["platform"], "name": _account_name(a), "ok": not _account_problem(a)}
                for a in self._accounts(",".join(base.PLATFORMS))]

    def _accounts(self, platforms: str) -> list[dict]:
        found, cursor = [], None
        for _ in range(20):
            page = _api("GET", "/accounts", params={"platform": platforms, "limit": 100,
                                                    **({"cursor": cursor} if cursor else {})}).data
            found += page.get("data") or []
            cursor = (page.get("pagination") or {}).get("nextCursor")
            if not cursor:
                break
        return found

    def _pick(self) -> dict | None:
        """The account to post to: the one named in settings["zernio_accounts"], even while it is signed out, because
        that is the name on the screen. Else a working one."""
        picked = (self.settings.get("zernio_accounts") or {}).get(self.platform)
        mine = sorted(self._accounts(self.platform), key=lambda a: (a["id"] != picked, bool(_account_problem(a))))
        return mine[0] if mine else None

    def _account(self, wanted: str | None = None) -> dict:
        """wanted: the account a post was approved for. It never goes to another one."""
        if wanted:
            account = next((a for a in self._accounts(self.platform) if a["id"] == wanted), None)
            if not account:  # signing in again would not bring it back, so this does not ask for that
                raise PublishError(f"This was for another {self.name} account. Press Leave it, then post "
                                   "the video again.", code="other_account")
        else:
            account = self._pick()
        if not account:
            raise PublishError(f"{self.name} is not connected yet. Press Connect next to {self.name}.",
                               reconnect=True, code="not_connected")
        problem = _account_problem(account)
        if problem:
            text = problem.format(name=self.name)
            other = None if wanted else next((a for a in self._accounts(self.platform) if not _account_problem(a)), None)
            if other:  # signed in with that one on purpose, or by accident?
                text += f" To use {_account_name(other)} instead of {_account_name(account)}, press Disconnect."
            raise PublishError(text, reconnect="Connect again" in problem, code="account",
                               url=DASHBOARD if "zernio.com" in problem else None)
        return account

    def check(self) -> dict:
        try:
            account = self._account()
            return {"ok": True, "name": _account_name(account), "detail": "Connected through Zernio",
                    "account": account["id"]}
        except PublishError as e:
            return base.not_ok(e)

    def connect_url(self, platform: str | None = None) -> str:
        """The page where the person signs in to Instagram or TikTok. "" = it connected without one."""
        platform = platform or self.platform
        body = {"platform": platform, "profileId": self._profile(), "scopes": ["posting"]}
        # Signing in to the same account again keeps its id, and with it the posts already scheduled.
        for a in self._accounts(platform):
            if a.get("needsReconnection") or a.get("status") == "disconnected":
                body["reconnectAccountId"] = a["id"]
        r = _api("POST", "/connections", json=body)
        url = r.data.get("authUrl") or ""
        if not url and r.data.get("status") == "connected":
            return ""
        if urlsplit(url).scheme != "https":
            raise PublishError(f"Zernio did not give a sign-in page for {NAMES.get(platform, platform)}. Try again.",
                               retryable=True, code="no_url")
        return url

    def _profile(self) -> str:
        profiles = _api("GET", "/profiles", params={"limit": 100}).data.get("data") or []
        if profiles:
            return max(profiles, key=lambda p: bool(p.get("isDefault")))["id"]
        return _api("POST", "/profiles", json={"name": "My music"},
                    headers={"Idempotency-Key": str(uuid.uuid4())}).data["id"]

    def disconnect(self) -> None:
        """Takes the account out of Zernio, which frees a place on the free plan. Its waiting posts go too."""
        account = self._pick()
        if account:
            _api("DELETE", f"/accounts/{account['id']}", headers={"Idempotency-Key": str(uuid.uuid4())}, errors=(404,))

    def waiting(self) -> list[str]:
        """What still has to go out on the account that is in use here, also when it was planned on another device."""
        account, found, cursor = self._pick(), [], None
        for _ in range(20 if account else 0):
            page = _api("GET", "/posts", params={"status": "scheduled", "accountId": account["id"], "limit": 100,
                                                 **({"cursor": cursor} if cursor else {})}).data
            found += [p["id"] for p in page.get("data") or [] if p.get("status") == "scheduled"
                      and account["id"] in [leg.get("accountId") for leg in p.get("platforms") or []]]
            cursor = (page.get("pagination") or {}).get("nextCursor")
            if not cursor:
                break
        return found

    def limits(self, account_id: str | None = None) -> dict:
        """What TikTok allows on this account right now."""
        account_id = account_id or self._account()["id"]
        try:
            d = _api("GET", f"/accounts/{account_id}/publishing-limits").data
        except PublishError as e:
            if e.code != "platform_limit":
                raise
            d = {"canPostMore": False}  # how TikTok says "that was today's last one"
        posting = d.get("postingLimits") or {}
        switches = posting.get("interactionSettings") or {}
        return {
            "name": (d.get("creator") or {}).get("nickname") or "",
            "can_post": d.get("canPostMore") is not False,
            "privacy": [{"value": p["value"], "label": p.get("label") or p["value"]}
                        for p in d.get("privacyLevels") or [] if p.get("value")],
            "max_seconds": posting.get("maxVideoDurationSec"),
            # Only a clear "no" counts: these are the creator's own switches inside TikTok.
            "comment_off": switches.get("comment") is False,
            "duet_off": switches.get("duet") is False,
            "stitch_off": switches.get("stitch") is False,
        }

    # --- posting -------------------------------------------------------------------------------

    def send(self, o: Outgoing) -> Result:
        if not o.idem_key:
            raise ValueError("idem_key is needed")
        p = Progress(o)
        if p.get("remote_id"):
            result = self._again(o, p)
            if result:
                return result
        asked = False
        if p.get("posting"):
            # The last run stopped right around the create call. Look before doing anything else.
            tried = base.parse(p["posting"])
            found = self._find(p, None if o.cancelled else tried)
            if found:
                return self._keep(p, found)
            if o.cancelled and tried and base.now() - tried < STILL_COMING:
                raise base.unsure(WHO)
            asked = True
            p.put(posting=False)  # looked, and nothing is there
        if self.platform == "tiktok":
            _check_tiktok(_tiktok(o))
        when = base.check_when(o.when)
        base.file_size(o.video_path)
        if not p.get("external_id"):
            p.put(external_id=o.idem_key)
        account = self._account(o.options.get("account"))
        options, note = self._options(o, account["id"], when)
        media = {"type": "video", "url": self._upload(p, o.video_path)}
        # A request that may have got through has to be the same again, so its cover is not up for another decision.
        settled = asked and p.get("body") and not isinstance(_cover_in(p["body"]), str)
        cover, left_out = (_cover_in(p["body"]), p.get("cover_note", "")) if settled else self._cover(o, p)
        if left_out != p.get("cover_note", ""):
            p.put(cover_note=left_out)
        when = base.still_ahead(when)
        body = {
            "content": o.caption or o.title,
            "mediaItems": [media],
            "platforms": [{"platform": self.platform, "accountId": account["id"],
                           **({"platformOptions": options} if options else {})}],
            "externalId": p["external_id"],
            **({"scheduledFor": base.stamp(when)} if when else {"publishNow": True}),
        }
        result = self._create(p, self._with_cover(body, cover), asked)
        if note and result.detail in ("", p.get("cover_note")):
            result.detail = f"{note} {result.detail}".strip()
        return result

    def _options(self, o: Outgoing, account_id: str, when: datetime | None) -> tuple[dict, str]:
        ai = bool(o.options.get("ai"))
        if self.platform == "youtube":
            tags = base.tag_list(o.options.get("tags"))
            return {"title": base.title_line(o.title or o.caption), "visibility": "public", "madeForKids": False,
                    "containsSyntheticMedia": ai, "categoryId": "10", **({"tags": tags} if tags else {})}, ""
        if self.platform == "facebook":
            return {"contentType": "reel", **({"title": o.title[:255]} if o.title else {}),
                    **({"isAiGenerated": True} if ai else {})}, ""
        if self.platform == "instagram":  # one vertical video becomes a Reel by itself
            return ({"isAiGenerated": True} if ai else {}), ""

        want, limits, note = _tiktok(o), self.limits(account_id), ""
        # Tomorrow's post does not care that today is full.
        if not limits["can_post"] and when is None:
            raise PublishError("TikTok is not taking more posts from this account right now. Try again tomorrow.",
                               retryable=True, retry_after=6 * 3600, code="tiktok_full")
        allowed = {p["value"]: p["label"] for p in limits["privacy"]}
        if allowed and want["privacy"] not in allowed:
            raise PublishError("TikTok does not allow that privacy choice on this account. "
                               f"Pick one of these: {', '.join(allowed.values())}.", code="tiktok_privacy")
        seconds = o.options.get("duration")
        if seconds and limits["max_seconds"] and seconds > limits["max_seconds"]:
            raise PublishError(f"TikTok only takes videos up to {limits['max_seconds']} seconds on this account.",
                               code="too_long")
        off = [w for w in ("comment", "duet", "stitch") if want[f"allow_{w}"] and limits[f"{w}_off"]]
        if off:
            note = f"Turned off in your TikTok app, so off here too: {', '.join(off)}."
        return {
            "privacyLevel": want["privacy"],
            **{f"allow{w.capitalize()}": want[f"allow_{w}"] and w not in off for w in ("comment", "duet", "stitch")},
            "commercialContentType": want["commercial"],
            "contentPreviewConfirmed": True,
            "expressConsentGiven": True,
            "videoMadeWithAi": ai,
        }, note

    def _cover(self, o: Outgoing, p: Progress) -> tuple[int | str | None, str]:
        """The cover that was approved: a moment of the video in ms, or the address of the picture. Without one also why, in
        words for the person: the post goes out all the same."""
        cover, path = o.options.get("cover"), base.cover_path(o)
        if not isinstance(cover, dict) or not cover:
            return None, ""
        ms = cover.get("ms")
        if cover.get("kind") == "frame" and self.platform in MOMENT and type(ms) in (int, float) and ms >= 0:
            seconds = o.options.get("duration")
            return int(min(ms, max(seconds * 1000 - 100, 0)) if seconds else ms), ""
        return self._upload_cover(p, path)

    def _upload_cover(self, p: Progress, path: str) -> tuple[str | None, str]:
        up = p.get("cover") or {}
        if up.get("done") and _age(up) < UPLOAD_LIFE:  # the same post always has the same cover
            return up["url"], ""
        if not base.read_cover(path):
            return None, base.cover_note(self.platform, "broken")
        try:
            return self._upload(p, path, "cover", "cover.jpg", "image/jpeg", tries=2), ""
        except PublishError as e:
            base.log.info("%s, cover picture: %s [%s]", self.platform, e.message, e.code)
            return None, base.cover_note(self.platform, "lost")

    def _with_cover(self, body: dict, cover: int | str | None) -> dict:
        """The same post with this cover, or with none."""
        (media,), (leg,) = body["mediaItems"], body["platforms"]
        media = {k: v for k, v in media.items() if k != "thumbnail"}
        options = {k: v for k, v in leg.get("platformOptions", {}).items() if k not in ("thumbnailUrl", *MOMENT.values())}
        if isinstance(cover, int):
            options[MOMENT[self.platform]] = cover
        elif cover and self.platform == "facebook":
            media["thumbnail"] = cover
        elif cover:
            options["thumbnailUrl"] = cover
        leg = {k: v for k, v in leg.items() if k != "platformOptions"} | ({"platformOptions": options} if options else {})
        return {**body, "mediaItems": [media], "platforms": [leg]}

    def _upload(self, p: Progress, path: str, note: str = "upload", name: str = "reel.mp4", kind: str = "video/mp4",
                tries: int = 6) -> str:
        """Puts the file in Zernio's storage and returns its address. Posts nothing. note: where it writes how far it is."""
        size = base.file_size(path)
        up = p.get(note) or {}
        if up.get("done") and up.get("size") == size and _age(up) < UPLOAD_LIFE:
            return up["url"]
        if up.get("done") or up.get("size") != size or _age(up) > UPLOAD_URL_LIFE:
            up = {}
        for n in range(tries):
            if n:
                base.sleep(min(2**n, 15))
            if not up.get("put"):
                # The key is saved first: after a crash the same key gives the same upload back.
                if not up.get("key"):
                    up = {"key": str(uuid.uuid4()), "size": size, "at": base.stamp(base.now())}
                    p.put(**{note: up})
                r = _api("POST", "/media/uploads", headers={"Idempotency-Key": up["key"]},
                         json={"filename": name, "contentType": kind, "size": size})
                if not all(r.data.get(k) for k in ("id", "uploadUrl", "url")):
                    raise base.busy(WHO)
                up = {**up, "id": r.data["id"], "put": r.data["uploadUrl"], "url": r.data["url"]}
                p.put(**{note: up})
            try:
                # Storage, not Zernio: the address is signed, so the key must not go along.
                r = base.call("PUT", up["put"], timeout=base.UPLOAD_TIMEOUT, content=base.blocks(path),
                              headers={"Content-Type": kind, "Content-Length": str(size)})
            except Lost:
                continue  # sending the same file to the same place again is harmless
            if r.status >= 500 or r.status == 429:
                continue
            if not r.ok:  # the address ran out
                up = {}
                continue
            if self._confirm(up["id"]):
                p.put(**{note: {"url": up["url"], "size": size, "at": base.stamp(base.now()), "done": True}})
                return up["url"]
        raise PublishError("The video didn't make it to Zernio. Check your internet connection and try again.",
                           retryable=True, code="upload")

    def _confirm(self, upload_id: str) -> bool:
        for n in range(3):
            r = _api("POST", f"/media/uploads/{upload_id}/complete", errors=(404,))
            if r.ok:
                return True
            base.sleep(2**n)  # 404 = storage has not noticed the file yet
        return False

    def _create(self, p: Progress, body: dict, asked: bool = False) -> Result:
        """The one step that posts. Every way out either knows what happened or says it does not."""
        if not p.get("key") or p.get("body") != body:
            p.put(key=str(uuid.uuid4()), body=body)
        maybe, lost = asked, None  # did an earlier try get no answer, and when was the last one of this run?
        why, began = base.offline(WHO), base.now()
        for n in range(5):
            if n:
                base.sleep(min(2**n, 15))
                if base.now() - began > base.SLEPT:
                    raise base.offline(WHO, maybe_sent=True)
            # Every try is noted: the next run has to know how long ago the last one was. The note is there from the
            # first try on, so the app does not stop here for a cancel when one may have got through.
            p.put(posting=base.stamp(base.now()))
            try:
                r = _call("POST", "/posts", json=body, headers={"Idempotency-Key": p["key"]})
            except Lost as e:
                if e.sent:
                    maybe, lost = True, base.now()
                continue
            if r.ok and r.data.get("id"):  # 201 = waiting for its time, 202 = going out now
                return self._keep(p, r.data)
            error = _error(r)
            code, details = error.get("code"), error.get("details") or {}
            if r.ok or r.status >= 500:
                maybe, lost = True, base.now()
                continue
            if code == "idempotency_conflict":  # our first try is still being worked on
                maybe, lost = True, base.now()
                base.sleep(min(_pause(r), 30))
                continue
            if r.status == 429 and details.get("scope") and _pause(r) <= LONGEST_WAIT:
                why = _refusal(r)
                base.sleep(_pause(r))  # refused at the door: nothing was done
                continue
            if maybe or code in ("duplicate_content", "idempotency_key_reused") or r.status == 429:
                found = self._find(p, lost)
                if found:
                    return self._keep(p, found)
            if code == "idempotency_key_reused" or (
                    code == "duplicate_content" and self._clear_dead(details.get("existingPostId"))):
                p.put(key=str(uuid.uuid4()))  # nothing came of the first one, so this is a new request
                maybe = False
                continue
            p.put(posting=False, key=None)  # a clear no: nothing was made
            # Not every no says that it is about the cover, so any of these is tried once more without it. A post that does
            # not go out is worse.
            if r.status in (400, 413, 415, 422) and _cover_in(body) is not None:
                body = self._with_cover(body, None)
                p.put(key=str(uuid.uuid4()), body=body, cover_note=base.cover_note(self.platform, "refused"))
                maybe = False
                continue
            if code == "duplicate_content":
                raise PublishError(
                    f"This same video and text already went to {self.name} in the last 24 hours, so it was not "
                    f"sent again. Look at your {self.name} first. If it isn't there, change the text and post it "
                    "again.",
                    code="duplicate")
            raise _refusal(r, self.name)
        if maybe:
            found = self._find(p, lost)
            if found:
                return self._keep(p, found)
            raise base.unsure(WHO)
        p.put(posting=False)
        raise why

    def _find(self, p: Progress, tried: datetime | None = None) -> dict | None:
        """The post carrying our id, if Zernio has it. Asked only when one may have been made. tried: when that was, if
        it was just now. Then "not there" may only mean "not there yet", so it waits a little and looks once more."""
        try:
            # Hidden = posted, then removed from Zernio's own list. That counts as sent too.
            posts = _api("GET", "/posts", params={"externalId": p["external_id"], "limit": 10,
                                                  "includeHidden": "true"}).data.get("data") or []
        except PublishError as e:
            e.maybe_sent = True
            raise
        found = next((x for x in posts if x.get("externalId") == p["external_id"] and x.get("status") != "cancelled"),
                     None)
        early = STILL_COMING - (base.now() - tried) if tried else timedelta()
        if found or early <= timedelta():
            return found
        base.sleep(min(early, STILL_COMING).total_seconds())
        return self._find(p)

    def _clear_dead(self, post_id: str | None) -> bool:
        """Is the "duplicate" only our own failed try? Then remove it, so it stops blocking the new one."""
        r = _api("GET", f"/posts/{post_id}", errors=(403, 404)) if post_id else None
        # Posts made by this app carry an id of ours; anything else in there is none of our business.
        if not r or not r.ok or not r.data.get("externalId"):
            return False
        old = self._read(r.data)
        if old.state != "failed" or old.extra["unconfirmed"]:
            return False
        return _api("DELETE", f"/posts/{post_id}", errors=(400, 403, 404, 409)).ok

    def _keep(self, p: Progress, post: dict) -> Result:
        cover = _cover_in(p.get("body"))
        if cover is not None:  # for the day it has to be uploaded again, or taken off
            p["cover_sent"] = {"path": base.cover_path(p.o), "cover": cover, "leg": p["body"]["platforms"][0]}
        result = self._read(post, p.get("upload"), _about_cover(p))
        p.put(remote_id=post["id"], account=result.extra["account_id"], posting=False, key=None, body=None)
        return result

    def _again(self, o: Outgoing, p: Progress) -> Result | None:
        """send() for a post Zernio already has: report it, or push a failed one again. None = start over."""
        try:
            r = _api("GET", f"/posts/{p['remote_id']}", errors=(404,))
            if not r.ok:
                self._really_gone(p.get("account"))
        except PublishError as e:
            e.maybe_sent = True
            raise
        result = self._read(r.data, p.get("upload"), _about_cover(p)) if r.ok else None
        if result and p.get("looked"):
            result.extra["unconfirmed"] = False  # the person looked, and it is not there
        if result is None or result.extra.get("cancelled"):
            # Taken back before it went out, or the person looked and says it is not there.
            p.restart(external_id=str(uuid.uuid4()), upload=p.get("upload"), cover=p.get("cover"))
            return None
        if result.state != "failed" or result.extra["unconfirmed"] or o.cancelled:
            return result
        post_id = p["remote_id"]
        blamed = _blames_cover(result.detail, (p.get("cover_sent") or {}).get("cover"))
        if blamed or _age(p.get("upload") or {}) > timedelta(days=1):
            swapped = self._swap_media(p, post_id, o.video_path, _about_cover(p), without_cover=blamed)
            p.put(**_about_cover(swapped.extra))
        o.stop_here()  # our notes say it is there, but it failed, so nothing is out
        if p.get("looked"):
            p.put(looked=False)  # that was about the last try, not about this one
        # Zernio's own retry is the safe one: it skips anything that did get out.
        try:
            r = _call("POST", f"/posts/{post_id}/retries", json={})
        except Lost:
            r = None  # the status below tells whether it got there
        refused = _refusal(r, self.name) if r and 400 <= r.status < 500 else None
        if refused and r.status not in (400, 409):
            raise refused
        # It says yes at once and does the work a little later. Until then "failed" is the old answer. And a no can mean
        # that it is busy with this post already, so nobody is told that it did not go out before one look.
        for _ in range(6):
            base.sleep(5)
            try:
                result = self.status(post_id, {"upload": p.get("upload"), **_about_cover(p)})
            except PublishError as e:
                e.maybe_sent = True
                raise
            if result.state != "failed":
                return result
            if refused:
                raise refused
        result.state, result.detail = "processing", ""  # the app keeps looking, and says so if it stays failed
        return result

    def _really_gone(self, account_id: str | None) -> None:
        """Zernio does not know a post. Deleted, or only out of sight because the key was changed?"""
        if account_id and account_id not in {a["id"] for a in self._accounts(self.platform)}:
            raise PublishError(f"This post was made with another Zernio connection. Look on zernio.com or on "
                               f"{self.name} to see where it is.", code="other_account")

    def refresh_media(self, remote_id: str, extra: dict | None, video_path: str) -> Result:
        """Gives a waiting post a fresh copy of its video and its cover. The post and its time stay as they are."""
        return self._swap_media(Progress(Outgoing(self.platform, video_path)), remote_id, video_path, extra or {})

    def _swap_media(self, p: Progress, post_id: str, path: str, extra: dict, without_cover: bool = False) -> Result:
        p.put(upload=None, cover=None)
        video = {"mediaItems": [{"type": "video", "url": self._upload(p, path)}]}
        sent = extra.get("cover_sent")
        if sent and (without_cover or isinstance(sent["cover"], str)):
            url, left_out = (None, base.cover_note(self.platform, "refused")) if without_cover else (
                self._upload_cover(p, sent["path"]))
            both = self._with_cover({**video, "platforms": [sent["leg"]]}, url)
            leg = both["platforms"][0]
            if self.platform == "facebook":  # there it is part of the video, so the rest can stay out of it
                del both["platforms"]
            r = _api("PATCH", f"/posts/{post_id}", json=both, errors=(400, 422))
            if r.ok:
                new = {"path": sent["path"], "cover": url, "leg": leg} if url else None
                return self._read(r.data, p["upload"], {**extra, "cover_sent": new, "cover_note": left_out})
        r = _api("PATCH", f"/posts/{post_id}", json=video)
        return self._read(r.data, p["upload"], extra)

    # --- afterwards ----------------------------------------------------------------------------

    def status(self, remote_id: str, extra: dict | None = None) -> Result:
        r = _api("GET", f"/posts/{remote_id}", errors=(404,))
        if not r.ok:
            extra = extra or {}
            self._really_gone(extra.get("account_id"))
            due = base.parse(extra.get("scheduled_for"))
            detail = "This post is no longer in Zernio. Someone deleted it there." if due and due > base.now() else (
                f"This post is no longer in Zernio. Look at your {self.name} to see if it went out before you send it "
                "again.")
            return Result("failed", remote_id, detail=detail, extra={**extra, **base.FLAGS, "gone": True})
        return self._read(r.data, (extra or {}).get("upload"), extra)

    def cancel(self, remote_id: str, extra: dict | None = None) -> None:
        now = self.status(remote_id, extra)
        if now.extra.get("gone") or now.extra.get("cancelled"):
            return
        if now.state == "posted":
            raise PublishError(f"It is already on {self.name}. Delete it in the {self.name} app.", code="already_out")
        if now.state == "processing":
            raise PublishError(f"{self.name} is posting it right now, so it can't be stopped. "
                               f"Delete it in the {self.name} app if you don't want it.", code="already_out")
        if now.extra["unconfirmed"]:
            raise PublishError(now.detail, code="unconfirmed")
        r = _api("DELETE", f"/posts/{remote_id}", errors=(400, 403, 404, 409))
        if not r.ok and r.status != 404:
            raise PublishError(f"It just went out, so it can't be stopped. Delete it in the {self.name} app.",
                               code="already_out")

    def move(self, remote_id: str, extra: dict | None, when: datetime) -> Result:
        when = base.check_when(when)
        if when is None:
            raise PublishError("Pick a time at least a few minutes from now.", code="too_soon")
        now = self.status(remote_id, extra)
        if now.state != "scheduled":
            raise PublishError("This post is no longer waiting, so its time can't change.", code="not_waiting")
        r = _api("PATCH", f"/posts/{remote_id}", json={"scheduledFor": base.stamp(when)})
        return self._read(r.data, (extra or {}).get("upload"), extra)

    def _read(self, post: dict, upload: dict | None = None, extra: dict | None = None) -> Result:
        """Zernio's post, in our words."""
        leg = next((x for x in post.get("platforms") or [] if x.get("platform") == self.platform), {})
        at = base.parse(leg.get("scheduledFor") or post.get("scheduledFor"))
        upload = {k: v for k, v in (upload or {}).items() if k in ("url", "at", "size")}  # not the signed address
        out = Result("processing", post["id"], leg.get("platformPostUrl") or "", "", {
            **(extra or {}), "account_id": leg.get("accountId"), "upload": upload,
            "media_kept": _media_kept(post, leg, upload.get("url"), ((extra or {}).get("cover_sent") or {}).get("cover")),
            "scheduled_for": base.stamp(at) if at else None, **base.FLAGS,
        })
        whole, part = post.get("status"), leg.get("status")

        if part == "published" or whole == "published":
            out.state = "posted"
            if leg.get("removedFromPlatformAt"):
                out.detail = f"It was posted, but it is no longer on {self.name}."
        elif part == "failed" or whole == "failed":
            error = leg.get("error") or {}
            out.state = "failed"
            # Zernio says "Instagram did not confirm ..." when it does not know itself whether the post is out.
            out.extra["unconfirmed"] = "did not confirm" in str(error.get("message") or "").lower()
            out.detail = (f"{self.name} did not say whether it took this. Look on {self.name}: is it there?"
                          if out.extra["unconfirmed"] else self._why(error, leg.get("platformError") or {}))
            out.extra["needs_reconnect"] = error.get("category") == "auth_expired"
        elif part == "cancelled" or whole == "cancelled":
            out.state, out.detail, out.extra["cancelled"] = "failed", "This post was cancelled in Zernio.", True
        elif whole in ("draft", "pending_approval"):
            out.state, out.extra["attention"] = "scheduled", True
            out.detail = "Zernio is holding this post until you approve it on zernio.com."
        elif part in ("processing", "uploading"):
            out.state = "processing"
        elif leg.get("hold"):
            out.state, out.extra["attention"] = "scheduled", True
            if leg["hold"].get("reason") == "account_parked":
                out.detail = f"Zernio has parked your {self.name} account. Turn it back on at zernio.com."
            else:
                out.extra["needs_reconnect"] = True
                out.detail = (f"{self.name} is signed out, so this post is waiting. "
                              f"Press Connect again next to {self.name}.")
        elif leg.get("deferral"):
            due = base.parse(leg["deferral"].get("estimatedPublishAt"))
            out.state = "scheduled"
            out.detail = "TikTok only takes 15 posts a day, so this one is waiting its turn" + (
                f" (about {base.say(due)})." if due else ".")
        elif at and at > base.now():
            out.state = "scheduled"
        elif at and base.now() - at > timedelta(days=7):
            out.state = "failed"
            out.detail = "Its time passed more than a week ago and it never went out. Send it again."
        return base.tell_cover(out)

    def _why(self, error: dict, platform_error: dict) -> str:
        category = error.get("category")
        if category == "auth_expired":
            return f"{self.name} signed Zernio out. Press Connect again next to {self.name}, then send it again."
        text = base.clean(platform_error.get("message") or error.get("message"))
        if category in ("platform_error", "system_error"):
            return f"{self.name} had a problem and it did not go out. Send it again. {text}".strip()
        return f"{self.name} did not take it: {text}" if text else f"{self.name} did not take it."


# --- helpers -----------------------------------------------------------------------------------


def _tiktok(o: Outgoing) -> dict:
    """The person's TikTok choices. Nothing is assumed: privacy has no default, the rest is off."""
    given = {**o.options, **(o.options.get("tiktok") or {})}
    return {
        "privacy": given.get("privacy") or "",
        "allow_comment": given.get("allow_comment") is True,
        "allow_duet": given.get("allow_duet") is True,
        "allow_stitch": given.get("allow_stitch") is True,
        "commercial": given.get("commercial") or "none",
        "previewed": given.get("previewed") is True,
        "consent": given.get("consent") is True,
    }


def _check_tiktok(want: dict) -> None:
    """TikTok's rules, before a single byte of the video leaves this computer."""
    if not want["previewed"] or not want["consent"]:
        raise PublishError("TikTok needs you to watch the video first, then tick the box.", code="consent")
    if not want["privacy"]:
        raise PublishError("Choose who can see it on TikTok.", code="tiktok_privacy")
    if want["commercial"] not in ("none", "brand_organic", "brand_content"):
        raise PublishError("Choose what kind of promotion this is on TikTok.", code="tiktok_commercial")
    if want["commercial"] == "brand_content" and want["privacy"] == "SELF_ONLY":
        raise PublishError("TikTok does not allow a paid partnership video to be private. Choose another audience.",
                           code="tiktok_privacy")


def _account_name(a: dict) -> str:
    return f"@{a['username'].lstrip('@')}" if a.get("username") else a.get("displayName") or ""


def _account_problem(a: dict) -> str:
    if a.get("platformStatus") == "restricted":
        return "{name} has restricted this account. Open the {name} app to see why."
    if a.get("status") == "parked":
        return "Your {name} account is parked in Zernio. Turn it back on at zernio.com."
    if a.get("status") == "disconnected" or a.get("needsReconnection"):
        return "{name} signed Zernio out. Press Connect again next to {name}."
    if a.get("isEnabled") is False:
        return "{name} is not set up for posting in Zernio. Press Connect again next to {name}."
    return ""


def _media_kept(post: dict, leg: dict, uploaded_url: str | None, cover: int | str | None = None) -> bool:
    """False while the post still points at the temporary upload, which Zernio may empty after 7 days. The cover counts too:
    nobody knows what becomes of a post whose cover is gone by then."""
    items = leg.get("customMedia") or post.get("mediaItems") or []
    urls = [m.get("url") for m in items]
    if isinstance(cover, str) and items:
        urls.append((leg.get("platformOptions") or {}).get("thumbnailUrl") or items[0].get("thumbnail"))
    if not urls or not all(urls):
        return False
    return not any(u in (uploaded_url, cover) or "/temp/" in urlsplit(u).path for u in urls)


def _cover_in(body: dict | None) -> int | str | None:
    """The cover of a post, as _with_cover put it in."""
    media, leg = ((body or {}).get(k) or [{}] for k in ("mediaItems", "platforms"))
    options = leg[0].get("platformOptions") or {}
    return media[0].get("thumbnail") or options.get("thumbnailUrl") or next(
        (options[k] for k in MOMENT.values() if k in options), None)


def _blames_cover(text: str, cover: int | str | None) -> bool:
    """Did a post fail because of its cover? Then it is better off without it."""
    if cover is None:
        return False
    return (isinstance(cover, str) and cover in text) or bool(re.search(r"thumb|videocover|\bcover\b", text, re.IGNORECASE))


def _about_cover(notes: dict) -> dict:
    return {k: notes[k] for k in ("cover_sent", "cover_note") if k in notes}


def _age(upload: dict) -> timedelta:
    at = base.parse(upload.get("at"))
    return base.now() - at if at else timedelta(days=999)


def _tidy(key: str | None) -> str:
    key = (key or "").strip()
    if not key:
        raise base.no_key(PublishError("Zernio is not set up yet. Paste your Zernio key in Connections.",
                                       reconnect=True, code="no_key"))
    if not key.startswith("sk_") or not key.isascii() or len(key.split()) != 1:
        raise PublishError("That is not a Zernio key. It starts with sk_ and has no spaces.", code="bad_key")
    return key


def _call(method: str, path: str, *, key: str | None = None, headers: dict | None = None, **kw) -> Reply:
    key = _tidy(key or secrets.get(SECRET))
    return base.call(method, BASE + path, headers={"Authorization": f"Bearer {key}", **(headers or {})}, **kw)


def _api(method: str, path: str, *, errors: tuple = (), **kw) -> Reply:
    """For every call except the one that posts: all of these are harmless to repeat.

    Returns good answers and the statuses named in `errors`; anything else becomes a PublishError.
    """
    drops, waited = 0, 0.0
    while True:
        try:
            r = _call(method, path, **kw)
        except Lost:
            r = None
        if r and (r.ok or r.status in errors):
            return r
        error = _error(r) if r else {}
        if r and (error.get("code") == "idempotency_conflict" or (error.get("details") or {}).get("scope")):
            wait = _pause(r)
            waited += wait
            if waited <= 3 * LONGEST_WAIT and wait <= LONGEST_WAIT:
                base.sleep(wait)
                continue
        elif r is None or r.status >= 500:
            drops += 1
            if drops < 4:
                base.sleep(2**drops)
                continue
        raise _refusal(r) if r else base.offline(WHO)


def _error(r: Reply) -> dict:
    error = r.data.get("error")
    return error if isinstance(error, dict) else {}


def _pause(r: Reply) -> float:
    """How long Zernio wants us to wait, in seconds."""
    told = r.wait() or (_error(r).get("details") or {}).get("retryAfterSeconds")
    return float(told) if isinstance(told, int | float) and told > 0 else 5.0


def _refusal(r: Reply, name: str = "") -> PublishError:
    """Zernio's "no", as something the person can act on."""
    error = _error(r)
    code, details = error.get("code") or "", error.get("details") or {}
    message = base.clean(error.get("message"))
    name = name or "This account"
    if code in ("invalid_credentials", "missing_credentials") or (r.status == 401 and not code):
        return PublishError("Zernio did not accept your key. Paste a new one in Connections.",
                            reconnect=True, code="bad_key")
    if code in ("reconnect_required", "account_reconnect_required", "account_scope_missing", "missing_scope"):
        return PublishError(f"{name} is signed out in Zernio. Press Connect again.",
                            reconnect=True, code="reconnect")
    if r.status == 402:
        return _billing(code, details)
    if r.status == 429 and not details.get("scope"):
        return PublishError(f"{name} is not taking more posts right now. Try again later.",
                            retryable=True, retry_after=r.wait() or 3600, code="platform_limit")
    if r.status == 429:
        return PublishError("Zernio is taking a short break because of its limit. It will work again in a few minutes.",
                            retryable=True, retry_after=_pause(r), code="slow_down")
    if r.status >= 500:
        return base.busy(WHO, retry_after=r.wait())
    known = {
        "account_not_found": "That account is no longer in Zernio. Press Connect to add it again.",
        "account_parked": "This account is parked in Zernio. Turn it back on at zernio.com.",
        "account_restricted": f"{name} has restricted this account. Open its app to see why.",
        "account_not_enabled_for_posting": "This account is not set up for posting in Zernio. Press Connect again.",
        "insufficient_permissions": "This Zernio key is not allowed to post. Make a new key with full access.",
        "media_empty_or_corrupt": "Zernio could not read the video. Make the video again, then post it.",
        "payload_too_large": "The video is too big for Zernio. Make it again.",
        "profile_limit_exceeded": "Your Zernio plan has no room for another profile.",
        "workspace_deletion_scheduled": "Your Zernio account is being deleted. Sign in at zernio.com to stop that.",
    }
    if code in known:
        return PublishError(known[code], reconnect="Press Connect" in known[code], code=code,
                            url=DASHBOARD if "zernio.com" in known[code] else None)
    if code == "platform_api_error":
        return PublishError(f"{name} did not take it: {message or 'no reason given'}", code=code)
    return PublishError(f"Zernio did not take it: {message or 'no reason given'}", code=code or "refused")


def _billing(code: str, details: dict) -> PublishError:
    url = str(details.get("dashboardUrl") or "")
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or not (host == "zernio.com" or host.endswith(".zernio.com")):
        url = DASHBOARD
    reason = details.get("paymentReason") or code
    if reason == "free_tier_exceeded":
        have = f" and you have {details['currentAccountCount']}" if details.get("currentAccountCount") else ""
        text = (f"Zernio's free plan covers {details.get('freeTierAccountLimit') or 2} accounts{have}. "
                "Remove one on zernio.com, or add a card there.")
    elif reason == "card_verification_required":
        text = "Zernio wants to check your card before it goes on. Do that on zernio.com, then try again."
    elif reason == "usage_limit_reached":
        text = "Your Zernio plan has no posts left for this month."
    else:
        text = "Zernio has paused your account because of a payment. Sort it out on zernio.com, then try again."
    return PublishError(text, url=url, code=reason or "billing")
