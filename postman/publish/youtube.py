"""YouTube, straight to the person's own channel with their own Google login.

The video only comes to exist when the last byte of an upload arrives. Everything before that can be
thrown away and redone. The upload has an address that is saved first, so after a crash we ask that
address how far it got, or, if it had just finished, which video it became.

The cover picture goes after the video. For a Short YouTube wants it only when it is done with the video itself, which
takes minutes, so send() does not wait for it: a later status() sends it.
"""

import base64
import hashlib
import re
import secrets as random_bits
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from .. import DEVICE, secrets
from . import base
from .base import Lost, Outgoing, Progress, Publisher, PublishError, Reply, Result

AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
REVOKE = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
# The one permission that covers uploading, reading back a private video and deleting one.
SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"

CLIENT, LOGIN = "youtube_client", "youtube_token"  # names in secrets
WHO = "YouTube"
PARTS = "snippet,status,paidProductPlacementDetails"
MUSIC = "10"
# Mostly somebody who picked their email while the channel sits on a Brand Account next to it. A new channel would be the
# last thing they need. A key made on Google's "personal use" page can never open such a channel (docs/DESIGN.md).
NO_CHANNEL = ("Google gave me an account without a YouTube channel. Press Connect again and pick your channel, not your "
              'email. If Google then says "Access blocked", you need a new key: press "Change the Google key". '
              "No channel at all? Make one on youtube.com first.")
# It only says "forbidden". A channel without a confirmed phone number is the reason that YouTube's own help names.
NO_COVERS = ("YouTube did not take your cover pictures. Your videos go out fine without them. It usually wants your phone "
             "number first: open youtube.com/verify. After that, waiting videos get their cover by themselves within a day.")
API_OFF = ("YouTube Data API v3 is not switched on in your Google project. Open its page at Google, check that it shows your "
           "new project at the top, press Enable, wait 2 minutes and try again.")

_lock = threading.Lock()
_pending: dict[str, tuple[str, str, float]] = {}  # state -> (verifier, redirect address, started)
_access: tuple[str, str, float] = ("", "", 0.0)  # (refresh token, access token, good until)


# --- signing in --------------------------------------------------------------------------------


def save_client(client_id: str, client_secret: str) -> None:
    """The "Desktop app" client the person made in Google Cloud."""
    client_id, client_secret = (client_id or "").strip(), (client_secret or "").strip()
    if not re.fullmatch(r"[\w\-]+\.apps\.googleusercontent\.com", client_id, re.ASCII):
        raise PublishError("That client ID does not look right. It ends with .apps.googleusercontent.com.",
                           code="bad_client")
    if not re.fullmatch(r"[\w\-]{10,}", client_secret, re.ASCII):
        raise PublishError("That client secret does not look right. Copy it again from Google.", code="bad_client")
    if secrets.get_json(CLIENT).get("client_id") not in (None, client_id):
        secrets.delete(LOGIN)  # a login belongs to the client it was made with
    secrets.set_json(CLIENT, {"client_id": client_id, "client_secret": client_secret})


def _client() -> dict:
    client = secrets.get_json(CLIENT)
    if not client.get("client_id"):
        raise base.no_key(PublishError("YouTube is not set up yet. Paste your Google client ID and secret in "
                                       "Connections.", reconnect=True, code="no_client"))
    return client


def begin(redirect_uri: str) -> str:
    """The Google page to open. redirect_uri: http://127.0.0.1:<port>/api/connect/youtube/callback"""
    parts = urlsplit(redirect_uri)
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost"):
        raise ValueError("Google sends the answer to this computer only")
    client = _client()
    state, verifier = random_bits.token_urlsafe(24), random_bits.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    with _lock:
        for old in [k for k, v in _pending.items() if time.monotonic() - v[2] > 900]:
            del _pending[old]
        _pending[state] = (verifier, redirect_uri, time.monotonic())
    return AUTH + "?" + urlencode({
        "client_id": client["client_id"], "redirect_uri": redirect_uri, "response_type": "code", "scope": SCOPE,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
        # select_account: always ask which one. Else Google may take the same wrong account again without a word.
        "access_type": "offline", "prompt": "select_account consent",
    })


def finish(query: dict) -> dict:
    """Google sent the person back with this query. Returns what check() returns."""
    with _lock:
        verifier, redirect_uri, started = _pending.pop(str(query.get("state") or ""), ("", "", 0.0))
    if not verifier or time.monotonic() - started > 900:
        raise PublishError("That sign-in is too old. Press Connect next to YouTube again.", code="stale")
    if query.get("error"):
        text = ("You pressed Cancel at Google, so nothing changed." if query["error"] == "access_denied"
                else "Google did not finish the sign-in.")
        raise PublishError(f"{text} Press Connect next to YouTube to try again.", code="denied")
    r = _token({"grant_type": "authorization_code", "code": str(query.get("code") or ""),
                "code_verifier": verifier, "redirect_uri": redirect_uri}, tries=1)
    if SCOPE not in (r.data.get("scope") or SCOPE).split():
        raise PublishError("The YouTube box was not ticked on Google's page. Press Connect again and tick it.",
                           reconnect=True, code="scope")
    if not r.data.get("refresh_token"):
        raise PublishError("Google did not finish the sign-in. Press Connect next to YouTube again.", code="no_login")
    secrets.set_json(LOGIN, {"refresh_token": r.data["refresh_token"]})
    _remember(r.data["refresh_token"], r.data)
    return YouTube().check()


def _token(form: dict, tries: int = 3) -> Reply:
    client = _client()
    # The code from a sign-in works once, so that call is never repeated.
    r = base.ask("POST", TOKEN, "Google", tries=tries, data={**client, **form})
    if r.ok and r.data.get("access_token"):
        return r
    error = str(r.data.get("error") or "")
    if error == "invalid_grant" and "refresh_token" in form:  # with the code from a sign-in only that one try went wrong
        raise _signed_out()
    if error in ("invalid_client", "unauthorized_client", "deleted_client"):
        raise PublishError("Google does not know this client ID and secret. Paste them again in Connections.",
                           reconnect=True, code="bad_client")
    if r.status == 429:
        raise base.busy("Google", retry_after=r.wait())
    raise PublishError("Google did not accept the sign-in. Press Connect next to YouTube again.",
                       reconnect=True, code="sign_in")


def _remember(refresh: str, data: dict) -> str:
    global _access
    _access = (refresh, data["access_token"], time.monotonic() + float(data.get("expires_in") or 3600) - 120)
    return data["access_token"]


def _access_token(fresh: bool = False) -> str:
    refresh = secrets.get_json(LOGIN).get("refresh_token")
    if not refresh:
        raise base.no_key(PublishError("YouTube is not connected yet. Press Connect next to YouTube.", reconnect=True,
                                       code="not_connected"))
    with _lock:
        if not fresh and _access[0] == refresh and time.monotonic() < _access[2]:
            return _access[1]
        return _remember(refresh, _token({"grant_type": "refresh_token", "refresh_token": refresh}).data)


def _signed(send, **headers) -> Reply:
    """Runs send(headers) with the login added, and once more with a new one if Google says it ran out."""
    r = send({"Authorization": f"Bearer {_access_token()}", **headers})
    if r.status == 401:
        r = send({"Authorization": f"Bearer {_access_token(fresh=True)}", **headers})
    return r


def _api(method: str, path: str, *, errors: tuple = (), **kw) -> Reply:
    """Reading, changing the time and deleting: all harmless to repeat."""
    r = _signed(lambda headers: base.ask(method, API + path, WHO, headers=headers, **kw))
    if r.ok or r.status in errors:
        return r
    raise _refusal(r)


# --- posting -----------------------------------------------------------------------------------


class YouTube(Publisher):
    platform = "youtube"

    def __init__(self, settings: dict | None = None):
        self.settings = settings or {}

    def check(self) -> dict:
        try:
            channels = _api("GET", "/channels", params={"part": "snippet", "mine": "true"}).data.get("items") or []
        except PublishError as e:
            return base.not_ok(e)
        if not channels:
            return {"ok": False, "name": "", "detail": NO_CHANNEL}
        return {"ok": True, "name": (channels[0].get("snippet") or {}).get("title") or "", "detail": "Connected",
                "account": channels[0]["id"]}

    def disconnect(self) -> None:
        global _access
        refresh = secrets.get_json(LOGIN).get("refresh_token")
        if refresh and DEVICE == "Mac":  # Google ends the logins of all devices then, so a phone only forgets its own
            try:  # tell Google too; if that fails the login is still gone from this computer
                base.call("POST", REVOKE, data={"token": refresh})
            except Lost:
                pass
        secrets.delete(LOGIN)
        _access = ("", "", 0.0)

    def send(self, o: Outgoing) -> Result:
        result = self._send(o)
        return result if o.cancelled else self._cover(result)

    def _send(self, o: Outgoing) -> Result:
        p = Progress(o)
        if p.get("remote_id"):
            try:
                result = self._now(p["remote_id"], _asked(p))
            except PublishError as e:
                e.maybe_sent = True
                raise
            if not result.extra["gone"] and not result.extra["broken"]:
                return result
            p.restart()  # deleted on YouTube, or never became a video there: only a new upload helps
        self._right_channel(o, p)
        done = self._ask_session(p) if p.get("session") else None
        if isinstance(done, dict):  # it was finished after all, whatever the clock says by now
            return self._keep(p, done)
        size, when = base.file_size(o.video_path), base.check_when(o.when)
        video = _video(o, when)
        mark = hashlib.sha256(repr((video, size)).encode()).hexdigest()[:16]
        if p and (done is None or p.get("mark") != mark):  # nothing there, or the words or the time changed since
            p.restart()
            done = 0
        for _ in range(2):
            if not p.get("session"):
                session = self._open_session(video, size)
                p.put(session=session, size=size, mark=mark, when=video["status"].get("publishAt"),
                      title=video["snippet"]["title"], ai=video["status"]["containsSyntheticMedia"],
                      at=base.stamp(base.now()))
            made = self._push(p, o.video_path, done or 0)
            if made:
                return self._keep(p, made)
            p.restart()
            done = 0
        raise PublishError("YouTube kept dropping the upload. Try again in a few minutes.", retryable=True,
                           code="upload")

    def _right_channel(self, o: Outgoing, p: Progress) -> None:
        """The channel the post was approved for has to be the one connected now."""
        wanted, ending = o.options.get("account"), bool(p.get("ending"))
        try:
            if not wanted or wanted in _my_channels():
                return
        except PublishError as e:
            e.maybe_sent = ending
            raise
        raise PublishError(
            "You changed the YouTube channel while this was being posted. Look at the old channel to see if it went out."
            if ending else "This was for another YouTube channel. Press Leave it, then post the video again.",
            maybe_sent=ending, code="other_channel")

    def _open_session(self, video: dict, size: int) -> str:
        """Asks YouTube for an address to upload to. An address nobody uses never becomes a video."""
        r = _signed(lambda headers: base.ask("POST", UPLOAD, WHO, headers=headers, json=video,
                                             params={"uploadType": "resumable", "part": PARTS}),
                    **{"X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/mp4"})
        if not r.ok:
            raise _refusal(r)
        session = r.headers.get("location") or ""
        host, ours = urlsplit(session).hostname or "", urlsplit(UPLOAD).hostname
        if host != ours and not host.endswith(".googleapis.com"):  # our login goes there next
            raise base.busy(WHO)
        return session

    def _push(self, p: Progress, path: str, start: int) -> dict | None:
        """Sends the file from `start`. Returns the video, or None if the address died before there was one."""
        size, stuck = p["size"], 0

        def last_piece():
            if not p.get("ending"):
                p.put(ending=True)  # from here on the video may exist without us knowing its name

        while True:
            wait = None
            if start < size:
                headers = {"Content-Type": "video/mp4", "Content-Length": str(size - start),
                           **({"Content-Range": f"bytes {start}-{size - 1}/{size}"} if start else {})}
                try:
                    r = _signed(lambda h, start=start: base.call(
                        "PUT", p["session"], timeout=base.UPLOAD_TIMEOUT, headers=h,
                        content=base.blocks(path, start, last_piece)), **headers)
                except Lost:
                    r = None
                if r and r.ok and r.data.get("id"):
                    return r.data
                if r and 400 <= r.status < 500 and r.status not in (404, 408, 410, 429):
                    p.restart()
                    raise _refusal(r)
                wait = r.wait() if r else None
            stuck += 1
            if stuck > 6:
                raise base.unsure(WHO) if p.get("ending") else base.offline(WHO)
            base.sleep(min(wait or 2**stuck, 60))
            got = self._ask_session(p)
            if not isinstance(got, int):
                return got
            if got > start:
                stuck = 0
            start = got

    def _ask_session(self, p: Progress) -> dict | int | None:
        """How far did this upload get? The finished video, the number of bytes, or None if it is gone."""
        def ask(headers):
            return base.ask("PUT", p["session"], WHO, headers=headers)

        try:
            r = _signed(ask, **{"Content-Length": "0", "Content-Range": f"bytes */{p['size']}"})
        except PublishError as e:
            e.maybe_sent = bool(p.get("ending"))
            raise
        if r.status == 308:
            got = re.fullmatch(r"bytes=0-(\d+)", r.headers.get("range") or "")
            got = int(got[1]) + 1 if got else 0
            if got < p["size"] and p.get("ending"):
                p.put(ending=False)  # the last piece never arrived, so there is no video
            return got
        if r.ok and r.data.get("id"):
            return r.data
        if not p.get("ending"):
            return None
        # The address no longer answers, but the last piece had left. The video may be on the channel.
        video = self._look_for(p)
        started = base.parse(p.get("at"))
        if not video and started and base.now() - started < timedelta(hours=1):
            raise base.unsure(WHO)  # too soon to be sure it is not still on its way
        return video

    def _look_for(self, p: Progress) -> dict | None:
        """The channel's own list of uploads, private ones included, compared by title, size and time."""
        try:
            mine = _api("GET", "/channels", params={"part": "contentDetails", "mine": "true"}).data["items"][0]
            uploads = mine["contentDetails"]["relatedPlaylists"]["uploads"]
            rows = _api("GET", "/playlistItems", errors=(404,), params={
                "part": "contentDetails", "playlistId": uploads, "maxResults": 50}).data.get("items") or []
            ids = ",".join(x["contentDetails"]["videoId"] for x in rows)
            videos = _api("GET", "/videos", params={"part": "snippet,status,fileDetails", "id": ids}
                          ).data.get("items") or [] if ids else []
        except (KeyError, IndexError):
            raise base.unsure(WHO) from None
        except PublishError as e:
            e.maybe_sent = True
            raise
        earliest = (base.parse(p.get("at")) or base.now()) - timedelta(minutes=10)
        for v in videos:
            snippet, file_size = v.get("snippet") or {}, (v.get("fileDetails") or {}).get("fileSize")
            made = base.parse(snippet.get("publishedAt"))
            if snippet.get("title") == p.get("title") and made and made >= earliest \
                    and file_size in (None, str(p["size"])):
                return v
        return None

    def _keep(self, p: Progress, video: dict) -> Result:
        p.put(remote_id=video["id"], session=None, channel=(video.get("snippet") or {}).get("channelId"))
        result = self._read(video, _asked(p))
        if result.extra["attention"]:  # not the privacy we asked for: look once more before saying so
            try:
                return self._now(video["id"], _asked(p))
            except PublishError:
                pass
        return result

    # --- afterwards ----------------------------------------------------------------------------

    def status(self, remote_id: str, extra: dict | None = None) -> Result:
        return self._cover(self._now(remote_id, extra))

    def _cover(self, result: Result) -> Result:
        """Sends the cover picture, if there is one to send and YouTube is done with the video."""
        def send(picture: bytes) -> None:
            if result.state != "posted":  # then there is time to do it by the book
                items = _api("GET", "/videos", params={"part": "processingDetails", "id": result.remote_id}).data.get("items")
                if ((items or [{}])[0].get("processingDetails") or {}).get("processingStatus") == "processing":
                    raise PublishError("YouTube is still working on the video.", retryable=True, code="early")
            r = _signed(lambda headers: base.ask("POST", UPLOAD.removesuffix("/videos") + "/thumbnails/set", WHO, tries=2,
                                                 headers=headers, content=picture,
                                                 params={"videoId": result.remote_id, "uploadType": "media"}),
                        **{"Content-Type": "image/jpeg"})
            if not r.ok:
                no = _refusal(r)
                raise PublishError(NO_COVERS, code="cover") if no.code == "forbidden" else no

        return base.add_cover(self.platform, result, bool(result.extra.get("processed")), send)

    def _now(self, remote_id: str, extra: dict | None = None) -> Result:
        items = _api("GET", "/videos", params={"part": "status", "id": remote_id}).data.get("items") or []
        if not items:
            # Really gone, or a private video on a channel that is no longer the connected one?
            channel = (extra or {}).get("channel")
            if channel and channel not in _my_channels():
                raise PublishError("This post is on another YouTube channel than the one connected now. Connect that "
                                   "channel again, or open it in YouTube Studio.", code="other_channel")
            return Result("failed", remote_id, detail="This video is no longer on YouTube.",
                          extra={**(extra or {}), **base.FLAGS, "gone": True})
        return self._read(items[0], extra or {})

    def cancel(self, remote_id: str, extra: dict | None = None) -> None:
        now = self._now(remote_id, extra)
        if now.extra["gone"]:
            return
        if now.extra["privacy"] != "private":
            raise PublishError("It is already on YouTube. Delete it in YouTube Studio.", code="already_out")
        _api("DELETE", "/videos", params={"id": remote_id}, errors=(404,))

    def move(self, remote_id: str, extra: dict | None, when: datetime) -> Result:
        when = base.check_when(when)
        if when is None:
            raise PublishError("Pick a time at least a few minutes from now.", code="too_soon")
        now = self._now(remote_id, extra)
        if now.state != "scheduled":
            raise PublishError("This post is no longer waiting, so its time can't change.", code="not_waiting")
        # YouTube resets every field of `status` that is left out. The words and tags are in `snippet`, which is not
        # named here and so stays as it is, like the cover.
        body = {"id": remote_id, "status": {**_settings(bool((extra or {}).get("ai"))), "privacyStatus": "private",
                                            "publishAt": base.stamp(when)}}
        r = _api("PUT", "/videos", params={"part": "status"}, json=body)
        return self._read(r.data, {**(extra or {}), "when": base.stamp(when)})

    def _read(self, video: dict, extra: dict) -> Result:
        """YouTube's video, in our words. extra["when"] is the time we asked for, None for "now"."""
        s = video.get("status") or {}
        privacy, upload = s.get("privacyStatus"), s.get("uploadStatus")
        at, asked = base.parse(s.get("publishAt")), base.parse(extra.get("when"))
        out = Result("processing", video["id"], f"https://www.youtube.com/shorts/{video['id']}", "", {
            **extra, **base.FLAGS, "privacy": privacy, "broken": upload == "failed", "processed": upload == "processed",
            "scheduled_for": base.stamp(at) if at else None,
        })
        if upload in ("failed", "rejected", "deleted"):
            why = s.get("failureReason") or s.get("rejectionReason") or upload
            out.state, out.detail, out.url = "failed", _WHY.get(why, "YouTube could not use this video."), ""
        elif privacy == "public":
            out.state = "posted" if upload == "processed" else "processing"
            if asked and asked > base.now() + timedelta(minutes=5):
                out.state = "posted"
                out.detail = f"YouTube put this out straight away instead of waiting for {base.say(asked)}."
        elif at and at > base.now() - timedelta(minutes=15):
            out.state = "scheduled" if at > base.now() else "processing"
        else:  # It is on the channel, but nobody can see it. Sending it again would only make a second one.
            out.extra["attention"] = True
            out.detail = ("YouTube took the video but not its time, so it is waiting there as private. "
                          "Set the time in YouTube Studio." if asked and privacy == "private" else
                          f"YouTube set this video to {privacy or 'private'}. Open YouTube Studio and choose Public.")
        return base.tell_cover(out)


def _asked(p: Progress) -> dict:
    return {"when": p.get("when"), "ai": bool(p.get("ai")), "channel": p.get("channel"), "cover": base.waiting_cover(p.o)}


def _my_channels() -> set[str]:
    mine = {x["id"] for x in _api("GET", "/channels", params={"part": "id", "mine": "true"}).data.get("items") or []}
    if not mine:  # not another channel but none at all. Like signed out: what waits for the right one goes on waiting
        raise _no_channel()
    return mine


def _no_channel() -> PublishError:
    return PublishError(NO_CHANNEL, reconnect=True, code="no_channel")


def _signed_out() -> PublishError:
    """Mostly just because a week has gone by (docs/DESIGN.md)."""
    return PublishError("YouTube signed you out. It does that every week. Press Connect again next to YouTube.",
                        reconnect=True, code="signed_out")


def _settings(ai: bool) -> dict:
    return {"selfDeclaredMadeForKids": False, "containsSyntheticMedia": ai, "license": "youtube",
            "embeddable": True, "publicStatsViewable": True}


def _video(o: Outgoing, when: datetime | None) -> dict:
    title = base.title_line(o.title) or base.title_line(o.caption)
    if not title:
        raise PublishError("This video needs a title for YouTube. Type one, then post it again.", code="no_title")
    ai, tags = bool(o.options.get("ai")), base.tag_list(o.options.get("tags"))
    return {
        "snippet": {"title": title, "description": base.for_youtube(o.caption)[:5000], "categoryId": MUSIC,
                    **({"tags": tags} if tags else {})},
        # privacyStatus is always there: YouTube makes a video public when it is missing.
        "status": {**_settings(ai), **({"privacyStatus": "private", "publishAt": base.stamp(when)} if when
                                       else {"privacyStatus": "public"})},
        "paidProductPlacementDetails": {"hasPaidProductPlacement": bool(o.options.get("paid"))},
    }


_WHY = {
    "conversion": "YouTube could not read the video file. Make the video again.",
    "invalidFile": "YouTube could not read the video file. Make the video again.",
    "emptyFile": "YouTube got an empty file. Make the video again.",
    "tooSmall": "YouTube says the video file is too small. Make the video again.",
    "codec": "YouTube could not read the video file. Make the video again.",
    "uploadAborted": "The upload to YouTube stopped halfway. Try again.",
    "claim": "YouTube blocked this video because of a rights claim. Open YouTube Studio to see it.",
    "copyright": "YouTube blocked this video because of a copyright claim. Open YouTube Studio to see it.",
    "duplicate": "YouTube says this video is already on your channel.",
    "inappropriate": "YouTube says this video breaks its rules. Open YouTube Studio to see why.",
    "termsOfUse": "YouTube says this video breaks its rules. Open YouTube Studio to see why.",
    "length": "YouTube says this video is too long for your channel.",
    "uploaderAccountSuspended": "YouTube has suspended this channel. Open YouTube Studio to see why.",
    "uploaderAccountClosed": "This YouTube channel is closed.",
    "deleted": "This video was deleted on YouTube.",
}


def _refusal(r: Reply) -> PublishError:
    error = r.data.get("error") if isinstance(r.data.get("error"), dict) else {}
    reasons = {str(e.get("reason")) for e in [*(error.get("errors") or []), *(error.get("details") or [])]
               if isinstance(e, dict)}
    message = base.clean(error.get("message"))
    if reasons & {"accessNotConfigured", "SERVICE_DISABLED"}:
        return PublishError(API_OFF, code="api_off",
                            url="https://console.cloud.google.com/apis/library/youtube.googleapis.com")
    if reasons & {"youtubeSignupRequired"}:
        return _no_channel()
    if r.status == 401 or reasons & {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}:
        return _signed_out()
    if reasons & {"quotaExceeded", "dailyLimitExceeded"}:
        return PublishError("YouTube takes no more uploads from this program today. It works again tomorrow.",
                            retryable=True, retry_after=_until_reset(), code="quota")
    if reasons & {"uploadLimitExceeded"}:
        return PublishError("Your channel has reached YouTube's upload limit for today. Try again tomorrow.",
                            retryable=True, retry_after=12 * 3600, code="channel_limit")
    if r.status == 429 or reasons & {"rateLimitExceeded", "userRateLimitExceeded", "uploadRateLimitExceeded"}:
        return PublishError("YouTube wants a short break. Try again in a few minutes.", retryable=True,
                            retry_after=r.wait() or 60, code="slow_down")
    if r.status >= 500:
        return base.busy(WHO, retry_after=r.wait())
    known = {
        "invalidTitle": "YouTube did not take the title. Change it, then post it again.",
        "invalidDescription": "YouTube did not take the caption. Change it, then post it again.",
        "invalidTags": "YouTube did not take the tags. Change them, then post it again.",
        "invalidPublishAt": "YouTube did not take the time. Pick another one, then post it again.",
        "forbiddenPrivacySetting": "YouTube does not let this channel post publicly. Open YouTube Studio to see why.",
        "uploadTooLarge": "The video is too big for YouTube.",
    }
    for reason in reasons & known.keys():
        return PublishError(known[reason], code=reason)
    if r.status == 403:
        return PublishError("YouTube does not let this channel upload right now. Open YouTube Studio to see why.",
                            code="forbidden")
    return PublishError(f"YouTube did not take it: {message or 'no reason given'}", code="refused")


def _until_reset() -> float:
    """YouTube counts days in Pacific time."""
    here = base.now().astimezone(ZoneInfo("America/Los_Angeles"))
    midnight = (here + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    return (midnight - here).total_seconds()
