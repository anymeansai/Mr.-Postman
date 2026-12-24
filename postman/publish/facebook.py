"""Reels on a Facebook Page, straight through Meta's Graph API.

Three calls: start (gives a video id), upload, finish. Only "finish" posts, and its "success" only
means "received", so the video's own status is what counts. The id is saved before anything is sent
to it, and a new id is only asked for once the old one is known to be dead.

The cover picture is a call of its own, after "finish" got through.
"""

import re
import time
from datetime import datetime, timedelta

from .. import secrets
from . import base
from .base import Lost, Outgoing, Progress, Publisher, PublishError, Reply, Result

GRAPH = "https://graph.facebook.com/v27.0"
RUPLOAD = "https://rupload.facebook.com/video-upload/v27.0"

LOGIN = "facebook"  # name in secrets
WHO = "Facebook"
# Facebook wants more than 10 minutes and at most 29 days.
SOONEST, FURTHEST = timedelta(minutes=10, seconds=30), timedelta(days=29)
SHOWS = timedelta(hours=1)  # by then the status of a video surely shows whether "finish" got through
NEEDED = ("pages_show_list", "pages_read_engagement", "pages_manage_posts")
NO_COVERS = ("Facebook does not let me set your cover pictures. Your videos go out fine without them, and you can change a "
             "cover on your Page.")


# --- connecting --------------------------------------------------------------------------------


def list_pages(app_id: str, app_secret: str, user_token: str) -> list[dict]:
    """Swaps the short login from Meta's page for a lasting one and lists the person's Pages."""
    app_id, app_secret, user_token = ((x or "").strip() for x in (app_id, app_secret, user_token))
    if not re.fullmatch(r"\d{5,25}", app_id, re.ASCII):
        raise PublishError("That App ID does not look right. It is only numbers.", code="bad_app")
    if not re.fullmatch(r"[0-9a-zA-Z]{16,64}", app_secret, re.ASCII):
        raise PublishError("That App secret does not look right. Press Show next to it at Meta and copy it again.",
                           code="bad_app")
    if not re.fullmatch(r"[\w|.\-]{20,}", user_token, re.ASCII):
        raise PublishError("That access token does not look right. Copy it again from Meta's page.", code="bad_token")
    r = base.ask("GET", f"{GRAPH}/oauth/access_token", WHO, params={
        "grant_type": "fb_exchange_token", "client_id": app_id, "client_secret": app_secret,
        "fb_exchange_token": user_token})
    long_token = r.data.get("access_token")
    if not r.ok or not long_token:
        if _error(r).get("code") in (1, 2, 4):
            raise _refusal(r)
        raise PublishError("Facebook did not accept these. Make a new access token at Meta (it only works for an "
                           "hour or two), check the App ID and App secret, then paste all three again.",
                           code="bad_token")
    given = {x.get("permission") for x in _api("GET", "me/permissions", long_token).data.get("data") or []
             if x.get("status") == "granted"}
    missing = [x for x in NEEDED if x not in given]
    if missing:
        raise PublishError(f"The access token is missing: {', '.join(missing)}. Tick them at Meta, make a new token "
                           "and paste it here.", code="permissions")
    pages, after = [], None
    for _ in range(20):
        r = _api("GET", "me/accounts", long_token, params={"fields": "id,name,access_token,tasks", "limit": 100,
                                                           **({"after": after} if after else {})})
        pages += [{"id": x["id"], "name": x.get("name") or "", "token": x["access_token"]}
                  for x in r.data.get("data") or []
                  if x.get("access_token") and "CREATE_CONTENT" in (x.get("tasks") or ["CREATE_CONTENT"])]
        paging = r.data.get("paging") or {}
        after = (paging.get("cursors") or {}).get("after") if paging.get("next") else None
        if not after:
            break
    if not pages:
        raise PublishError("Facebook shows no Page you can post to. When you make the token, tick your Page. "
                           "A personal profile does not work, it has to be a Page.", code="no_pages")
    # Kept beside the Page in use, which keeps working until another one is chosen.
    secrets.set_json(LOGIN, {**secrets.get_json(LOGIN), "choices": pages})
    return [{"id": x["id"], "name": x["name"]} for x in pages]


def choose_page(page_id: str) -> dict:
    saved = secrets.get_json(LOGIN)
    page = next((x for x in saved.get("choices") or [] if x["id"] == str(page_id)), None)
    if not page:
        raise PublishError("Paste your Facebook details again, then pick the Page.", code="no_choice")
    # Only the Page's own login is kept. Made this way it does not run out by itself.
    secrets.set_json(LOGIN, {"page_id": page["id"], "name": page["name"], "token": page["token"]})
    return Facebook().check()


def _page() -> dict:
    saved = secrets.get_json(LOGIN)
    if not saved.get("token"):
        raise base.no_key(PublishError("Facebook is not connected yet. Press Connect next to Facebook.", reconnect=True,
                                       code="not_connected"))
    return saved


def _api(method: str, path: str, token: str, *, errors: tuple = (), **kw) -> Reply:
    """Reading and deleting: harmless to repeat. `errors`: Facebook error codes the caller handles."""
    for n in range(3):
        r = base.ask(method, f"{GRAPH}/{path}", WHO, headers={"Authorization": f"OAuth {token}"}, **kw)
        if r.ok or _error(r).get("code") in errors:
            return r
        if _error(r).get("code") not in (1, 2):  # these two mean "try again"
            break
        base.sleep(2 ** (n + 1))
    raise _refusal(r)


# --- posting -----------------------------------------------------------------------------------


class Facebook(Publisher):
    platform = "facebook"

    def __init__(self, settings: dict | None = None):
        self.settings = settings or {}

    def check(self) -> dict:
        try:
            page = _page()
            name = _api("GET", page["page_id"], page["token"], params={"fields": "name"}).data.get("name")
        except PublishError as e:
            return base.not_ok(e)
        return {"ok": True, "name": name or page.get("name") or "", "detail": "Connected", "account": page["page_id"]}

    def disconnect(self) -> None:
        secrets.delete(LOGIN)

    def send(self, o: Outgoing) -> Result:
        result = self._send(o)
        return result if o.cancelled else self._cover(result)

    def _send(self, o: Outgoing) -> Result:
        p = Progress(o)
        try:
            page = _page()
        except PublishError as e:
            e.maybe_sent = bool(p.get("ending"))
            raise
        if p.get("page", page["page_id"]) != page["page_id"]:
            if p.get("ending"):
                raise PublishError("You changed the Facebook Page while this was being posted. Look at the old Page "
                                   "to see if it went out.", maybe_sent=True, code="other_page")
            p.restart()
        if (o.options.get("account") or page["page_id"]) != page["page_id"]:
            raise PublishError("This was for another Facebook Page. Press Leave it, then post the video "
                               "again.", code="other_page")
        if p.get("accepted") and not o.cancelled:
            result = self._wait(p, page)
            if not result.extra["gone"] and result.state != "failed":
                return result
            p.restart()
        asked = False
        if p.get("ending"):
            # The last run stopped right around "finish". Only the video's status knows how that went.
            result = self._settled(p, page, o)
            if result:
                return result
            asked = bool(p.get("remote_id"))  # not if that one turned out to be dead
        # Once "finish" was asked the file is over there, and asking again for the same video can't make a second post.
        size = p["size"] if p.get("ending") else base.file_size(o.video_path)
        when, note = _allowed(base.check_when(o.when), late=bool(p.get("remote_id")))
        if p and p.get("size") != size:
            p.restart()
        for _ in range(3):
            if not p.get("remote_id"):
                size = base.file_size(o.video_path)
                # An id nobody finishes stays invisible, so losing this answer costs nothing.
                r = self._start(page)
                p.put(remote_id=str(r.data["video_id"]), page=page["page_id"], size=size)
            if self._upload(p, page, o.video_path):
                if when:  # the upload may have used up the margin, or all of the time
                    when, note = _allowed(base.still_ahead(o.when), late=True)
                result = self._finish(o, p, page, when, asked)
                asked = False
                if result:
                    if note and result.state in ("scheduled", "processing"):
                        result.detail = note
                    return result
            p.restart()
        raise PublishError("Facebook kept dropping the upload. Try again in a few minutes.", retryable=True,
                           code="upload")

    def _start(self, page: dict) -> Reply:
        for n in range(3):
            r = base.ask("POST", f"{GRAPH}/{page['page_id']}/video_reels", WHO,
                         json={"upload_phase": "start", "access_token": page["token"]})
            if r.ok and r.data.get("video_id"):
                return r
            if _error(r).get("code") not in (1, 2, None):
                break
            base.sleep(2 ** (n + 1))
        raise _refusal(r)

    def _upload(self, p: Progress, page: dict, path: str) -> bool:
        """Sends the file, carrying on where it stopped. False: Facebook dropped this id, get a new one."""
        if p.get("uploaded"):
            return True
        size, stuck = p["size"], 0
        start = self._arrived(p, page) if p.get("begun") else 0
        if not p.get("begun"):
            p.put(begun=True)
        while start is not None and start < size:
            try:
                # Built here rather than taken from the answer: the Page's login goes to this address.
                r = base.call("POST", f"{RUPLOAD}/{p['remote_id']}", timeout=base.UPLOAD_TIMEOUT,
                              content=base.blocks(path, start),
                              headers={"Authorization": f"OAuth {page['token']}", "offset": str(start),
                                       "file_size": str(size), "Content-Length": str(size - start),
                                       "Content-Type": "application/octet-stream"})
            except Lost:
                r = None
            if r and r.ok and r.data.get("success") is not False:
                break
            if r and _error(r).get("code") in (190, 102):
                raise _refusal(r)
            if r and "ProcessingFailed" in str(r.data):
                return False
            stuck += 1
            if stuck > 6:
                raise base.offline(WHO) if r is None else base.busy(WHO)
            base.sleep(min(2**stuck, 60))
            got = self._arrived(p, page)
            if got is not None and got > start:
                stuck = 0
            start = got
        if start is None:
            return False
        p.put(uploaded=True)
        return True

    def _arrived(self, p: Progress, page: dict) -> int | None:
        """How many bytes Facebook has. None: this id is no use any more."""
        s = self._look(p["remote_id"], page)
        phase = s.get("uploading_phase") or {}
        if s.get("video_status") in ("error", "expired", "upload_failed", "gone") or _bad(phase):
            return None
        if _done(phase) or s.get("video_status") == "upload_complete":
            return p["size"]
        # Facebook's own spelling, plus the right one in case they fix it.
        return int(phase.get("bytes_transfered") or phase.get("bytes_transferred") or 0)

    def _finish(self, o: Outgoing, p: Progress, page: dict, when: datetime | None, asked: bool) -> Result | None:
        """The one step that posts. None: Facebook dropped this id, start over."""
        text = (o.caption or o.title)[:5000]
        body = {
            "access_token": page["token"], "upload_phase": "finish", "video_id": p["remote_id"],
            "video_state": "SCHEDULED" if when else "PUBLISHED",
            **({"scheduled_publish_time": int(when.timestamp())} if when else {}),
            **({"description": text} if text else {}), **({"title": o.title[:255]} if o.title else {}),
            **({"is_ai_generated": True} if o.options.get("ai") else {}),
        }
        maybe = asked or bool(p.get("ending"))  # an earlier try got no answer
        p.put(ending=True, when=base.stamp(when) if when else None, finished=base.stamp(base.now()))
        began = base.now()
        for n in range(4):
            if n:
                base.sleep(2 ** (n + 1))
                if base.now() - began > base.SLEPT:
                    raise base.offline(WHO, maybe_sent=True)
            try:
                r = base.call("POST", f"{GRAPH}/{page['page_id']}/video_reels", json=body)
            except Lost as e:
                if not e.sent:
                    continue
                r = None
            if r and r.ok and r.data.get("success") is not False:
                return self._wait(p, page)
            refused = r and 400 <= r.status < 500 and _error(r).get("code") not in (1, 2)
            if refused and not maybe:
                p.put(ending=False)
                raise _refusal(r)
            # No answer, or a "no" that may only mean an earlier try did get through. The video itself knows.
            maybe = True
            base.sleep(3)
            result = self._settled(p, page)
            if result or not p.get("remote_id"):
                return result
            if refused:
                break
        if maybe:
            raise base.unsure(WHO)
        p.put(ending=False)
        raise base.offline(WHO)

    def _settled(self, p: Progress, page: dict, o: Outgoing | None = None) -> Result | None:
        """After a "finish" whose answer is missing: did it get through? None = nothing shows that it did. That is no
        proof, but asking again for the same video can't make a second post. o: at the start of a new run, when
        Facebook has had some time to show it."""
        try:
            s = self._look(p["remote_id"], page)
        except PublishError as e:
            e.maybe_sent = True
            raise
        result = self._read(p["remote_id"], s, _asked(p))
        phase = s.get("publishing_phase") or {}
        overdue = result.state == "processing" and phase.get("publish_status") == "scheduled"
        if overdue or result.state in ("posted", "scheduled") or phase.get("status") == "in_progress" or _done(phase):
            return result
        if o and o.cancelled:
            return result  # not to be asked again: whatever it is, the app takes it away
        if result.state == "failed":
            p.restart()
        elif o:
            waiting = s.get("video_status") in ("uploading", "upload_complete")  # Facebook's words for "not finished"
            if _age(p.get("finished")) > (timedelta(minutes=1) if waiting else SHOWS):
                p.put(ending=False)  # nothing came of it
        return None

    def _wait(self, p: Progress, page: dict) -> Result:
        """Facebook said "received". Give it half a minute to say "scheduled" or "published"."""
        p.put(accepted=True)
        result = Result("processing", p["remote_id"], extra={**_asked(p), **base.FLAGS})
        for _ in range(6):
            try:
                result = self._read(p["remote_id"], self._look(p["remote_id"], page), _asked(p))
            except PublishError:
                pass  # it has the video; the app looks again later
            if result.state != "processing":
                break
            base.sleep(5)
        return result

    # --- afterwards ----------------------------------------------------------------------------

    def _look(self, video_id: str, page: dict) -> dict:
        """The video's status, {"video_status": "gone"} when it no longer exists."""
        r = _api("GET", video_id, page["token"], params={"fields": "status"}, errors=(100,))
        return r.data.get("status") or {} if r.ok else {"video_status": "gone"}

    def status(self, remote_id: str, extra: dict | None = None) -> Result:
        return self._cover(self._now(remote_id, extra))

    def _cover(self, result: Result) -> Result:
        """Sends the cover picture, if there is one to send and Facebook is done with the video. Meta names two permissions
        for this that the posts themselves do not need, so a login may well be refused here and be fine otherwise."""
        def send(picture: bytes) -> None:
            r = base.ask("POST", f"{GRAPH}/{result.remote_id}/thumbnails", WHO, tries=2,
                         headers={"Authorization": f"OAuth {_page()['token']}"}, data={"is_preferred": "true"},
                         files={"source": ("cover.jpg", picture, "image/jpeg")})
            if not r.ok or r.data.get("success") is False:
                no = _refusal(r)
                raise PublishError(NO_COVERS, code="cover") if no.code == "permissions" else no

        return base.add_cover(self.platform, result, result.state == "posted" or bool(result.extra.get("processed")), send)

    def _now(self, remote_id: str, extra: dict | None = None) -> Result:
        page, extra = _page(), extra or {}
        if extra.get("page", page["page_id"]) != page["page_id"]:  # its login can't see the other Page's videos
            raise PublishError("This post is on another Facebook Page than the one connected now. Connect that Page "
                               "again, or open it on facebook.com.", code="other_page")
        return self._read(remote_id, self._look(remote_id, page), extra)

    def cancel(self, remote_id: str, extra: dict | None = None) -> None:
        now = self._now(remote_id, extra)
        if now.state == "posted":
            raise PublishError("It is already on Facebook. Delete it on your Page.", code="already_out")
        if now.extra["gone"]:
            return
        if now.state == "processing" and now.extra["publishing"]:
            raise PublishError("Facebook is posting it right now, so it can't be stopped. Delete it on your Page if "
                               "you don't want it.", code="already_out")
        r = _api("DELETE", remote_id, _page()["token"], errors=(100,))
        if not r.ok and not self._now(remote_id, extra).extra["gone"]:
            raise PublishError("Facebook did not take it back. Open your Page, go to Planner and delete it there.",
                               code="cancel_failed")

    def _read(self, video_id: str, s: dict, extra: dict) -> Result:
        """Facebook's status, in our words. extra["when"] is the time we asked for, None for "now"."""
        overall, phases = s.get("video_status"), [s.get(f"{x}_phase") or {} for x in
                                                  ("uploading", "processing", "publishing")]
        publishing = phases[2]
        verdict, asked = publishing.get("publish_status"), base.parse(extra.get("when"))
        at = _time(publishing.get("publish_time")) or asked
        out = Result("processing", video_id, f"https://www.facebook.com/reel/{video_id}", "", {
            **extra, **base.FLAGS, "scheduled_for": base.stamp(at) if asked and at else None,
            "processed": _done(phases[1]),
            # Posting right now, as opposed to still preparing a video that waits for its time.
            "publishing": publishing.get("status") == "in_progress" and not asked,
        })
        if overall == "gone":
            out.state, out.url, out.extra["gone"] = "failed", "", True
            out.detail = "This video is no longer on Facebook."
        elif verdict == "published" and publishing.get("status") not in ("not_started", "in_progress"):
            out.state = "posted"
        elif overall in ("error", "expired", "upload_failed") or verdict == "error" or any(map(_bad, phases)):
            out.state, out.url = "failed", ""
            out.detail = _why(phases, expired=overall == "expired")
        elif verdict == "scheduled":
            out.state, out.url = "scheduled" if at is None or at > base.now() else "processing", ""
        return base.tell_cover(out)


# --- helpers -----------------------------------------------------------------------------------


def _asked(p: Progress) -> dict:
    return {"when": p.get("when"), "page": p.get("page"), "cover": base.waiting_cover(p.o)}


def _allowed(when: datetime | None, late: bool) -> tuple[datetime | None, str]:
    """Checks Facebook's window. late: it was fine when we began, and the upload used up the margin."""
    if when is None:
        return None, ""
    ahead = when - base.now()
    if ahead > FURTHEST:
        raise PublishError("Facebook takes posts at most 29 days ahead. Pick an earlier time.", code="too_far")
    if ahead >= SOONEST:
        return when, ""
    if not late:
        raise PublishError("Facebook needs at least 10 minutes. Pick a later time, or post it now.", code="too_soon")
    when = base.now() + SOONEST + timedelta(seconds=30)
    return when, f"The upload took a while, so Facebook posts it at {when.astimezone():%H:%M} instead."


def _age(at: str | None) -> timedelta:
    at = base.parse(at)
    return base.now() - at if at else timedelta(days=999)


def _done(phase: dict) -> bool:
    return phase.get("status") in ("complete", "completed")  # their pages use both


def _bad(phase: dict) -> bool:
    return phase.get("status") == "error" or bool(phase.get("error") or phase.get("errors"))


def _time(value) -> datetime | None:
    if isinstance(value, int | float) or str(value or "").isdigit():
        return base.parse(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(value))))
    return base.parse(value)


def _why(phases: list[dict], expired: bool) -> str:
    if expired:
        return "Facebook threw the upload away because it waited too long. Send it again."
    for phase in phases:
        errors = phase.get("error") or phase.get("errors") or []
        for error in errors if isinstance(errors, list) else [errors]:
            text = base.clean(error.get("message") if isinstance(error, dict) else error)
            if text:
                return f"Facebook did not take it: {text}"
    return "Facebook could not use this video. Make it again, then send it."


def _error(r: Reply) -> dict:
    error = r.data.get("error")
    return error if isinstance(error, dict) else {}


def _refusal(r: Reply) -> PublishError:
    error = _error(r)
    code, sub = error.get("code"), error.get("error_subcode")
    text = base.clean(error.get("error_user_msg") or error.get("message"))
    if code in (190, 102) or sub in (458, 459, 460, 463, 464, 467, 492):
        why = {459: "Facebook wants you to check your account first. Sign in on facebook.com, then",
               464: "Facebook wants you to check your account first. Sign in on facebook.com, then",
               460: "Your Facebook password changed, so it signed this program out. To fix it,",
               }.get(sub, "Facebook has signed this program out. To fix it,")
        return PublishError(f"{why} press Connect again next to Facebook.", reconnect=True, code="signed_out")
    if code == 10 or code == 3 or (isinstance(code, int) and 200 <= code <= 299):
        return PublishError("Facebook says this program may not post to your Page. Press Connect again next to "
                            "Facebook and tick every permission.", reconnect=True, code="permissions")
    if code in (4, 17, 32, 341, 613, 80001) or r.status == 429:
        return PublishError("Facebook wants a break because of its limit. Try again later.", retryable=True,
                            retry_after=_regain(r) or 3600, code="slow_down")
    if code == 368:
        return PublishError("Facebook has blocked posting on your Page for now. Open the Page to see why.",
                            code="blocked")
    if code == 506:
        return PublishError("Facebook says you just posted exactly this. Change the text, then post it again.",
                            code="duplicate")
    if code in (1, 2) or r.status >= 500 or r.ok:
        return base.busy(WHO, retry_after=r.wait())
    return PublishError(f"Facebook did not take it: {text or 'no reason given'}", code=str(code or "refused"))


def _regain(r: Reply) -> float | None:
    """Facebook says in a header how many minutes until it takes calls again."""
    minutes = re.findall(r'"estimated_time_to_regain_access":\s*(\d+)', r.headers.get("x-business-use-case-usage", ""))
    wait = max(map(int, minutes), default=0) * 60
    return wait or r.wait()
