"""Posting, tried against small strict copies of Zernio, Facebook and YouTube on this computer.

The copies refuse what the real ones refuse: unknown fields, missing keys, wrong headers, bad times.
The main question of this file: whatever breaks, and wherever, is there never more than one post?
"""

import base64
import hashlib
import json
import logging
import os
import re
import socket
import threading
from datetime import UTC, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import pytest

from postman import publish, secrets
from postman.publish import Outgoing, PublishError, base, facebook, youtube, zernio

VIDEO = os.urandom(1 << 10) * 2600  # 2.6 MB: three pieces on the wire
ZERNIO_KEY = "sk_" + "a1B2c3D4" * 8
PAGE_TOKEN = "EAAPAGE" + "x7Yz" * 12
USER_TOKEN, LONG_TOKEN = "EAAUSER" + "q1W2" * 12, "EAALONG" + "m9N8" * 12
APP_ID, APP_SECRET = "123456789012345", "abcdef0123456789abcdef0123456789"
CLIENT_ID, CLIENT_SECRET = "1234-abcd.apps.googleusercontent.com", "GOCSPX-abcdefghij1234567890"
REFRESH, ACCESS = "1//refresh-" + "k3L4" * 12, "ya29." + "r5T6" * 12
SECRETS = [ZERNIO_KEY, PAGE_TOKEN, USER_TOKEN, LONG_TOKEN, APP_SECRET, CLIENT_SECRET, REFRESH, ACCESS]


class Crash(BaseException):
    """The program stops here, as if the power went."""


# --- the machinery behind the fakes ------------------------------------------------------------


class Drop(Exception):
    """Hang up without an answer."""


class Request:
    def __init__(self, handler, method):
        parts = urlsplit(handler.path)
        self.method, self.path = method, parts.path
        self.query = dict(parse_qsl(parts.query, keep_blank_values=True, strict_parsing=bool(parts.query)))
        self.headers, self.handler = handler.headers, handler
        assert "transfer-encoding" not in handler.headers, "uploads must say how long they are"
        self.left = int(handler.headers.get("content-length") or 0)

    def read(self, most=None):
        n = self.left if most is None else min(most, self.left)
        data = self.handler.rfile.read(n)
        self.left -= len(data)
        self.cut = len(data) < n  # the sender hung up halfway
        return data

    def json(self):
        body = self.read()
        assert self.headers["content-type"].startswith("application/json"), self.headers["content-type"]
        return json.loads(body)


class Fake:
    """A platform on 127.0.0.1. `plan` breaks a chosen request: "before", "after" or (status, body, headers)."""

    def __init__(self):
        self.lock, self.calls, self.plan, self.cut_upload_at = threading.RLock(), [], {}, None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def run(self):
                r = Request(self, self.command)
                try:
                    with fake.lock:
                        status, body, headers = fake.answer(r)
                    r.read()
                except Drop:
                    self.close_connection = True
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    return
                except Exception as e:  # a broken check in a fake must not look like a bad line
                    fake.problems.append(repr(e))
                    status, body, headers = 418, {}, {}
                data = b"" if body is None else json.dumps(body).encode()
                self.send_response(status)
                for k, v in {"Content-Type": "application/json", **headers, "Content-Length": len(data)}.items():
                    self.send_header(k, str(v))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = run

            def log_message(self, *a):
                pass

        self.problems = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.handle_error = lambda *a: None  # a client that hangs up is part of the plan
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def answer(self, r):
        step = f"{r.method} {self.step(r)}"
        n = len(self.calls)
        self.calls.append(step)
        todo = self.plan.pop(n, None) or self.plan.pop(step, None)
        if isinstance(todo, list):
            if len(todo) > 1:
                self.plan[step] = todo[1:]
            todo = todo[0]
        if todo == "before":
            raise Drop
        if isinstance(todo, tuple):
            r.read()
            return (*todo, {})[:3]
        out = self.handle(r)
        if todo == "after":
            raise Drop
        return (*out, {})[:3]

    def wipe(self):
        for name in ("posts", "videos", "uploads", "sessions", "replays"):
            if hasattr(self, name):
                setattr(self, name, {})

    def step(self, r):
        return re.sub(r"(?<=/)([a-z]+_)?\d+(?=/|$)", "ID", r.path)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def only(given: dict, allowed: str):
    unknown = given.keys() - set(allowed.split())
    assert not unknown, f"unknown: {unknown}"


# --- Zernio ------------------------------------------------------------------------------------


class FakeZernio(Fake):
    POST = ("content title mediaItems platforms scheduledFor publishNow isDraft requiresApproval timezone visibility "
            "tags hashtags mentions metadata recycling queuedFromProfile queueId profileId externalId")
    OPTIONS = {
        "tiktok": "privacyLevel allowComment allowDuet allowStitch commercialContentType contentPreviewConfirmed "
                  "expressConsentGiven videoMadeWithAi",
        "instagram": "contentType shareToFeed isAiGenerated",
        "youtube": "title visibility madeForKids containsSyntheticMedia categoryId",
        "facebook": "contentType title isAiGenerated",
    }

    def __init__(self):
        super().__init__()
        self.keys, self.uploads, self.posts, self.replays = {ZERNIO_KEY}, {}, {}, {}
        self.accounts = [self.account(p, f"acc_{i}") for i, p in enumerate(base.PLATFORMS)]
        self.tiktok = {"platform": "tiktok", "canPostMore": True, "creator": {"nickname": "Nova"},
                       "privacyLevels": [{"value": "PUBLIC_TO_EVERYONE", "label": "Everyone"},
                                         {"value": "SELF_ONLY", "label": "Only me"}],
                       "postingLimits": {"maxVideoDurationSec": 600, "interactionSettings": {
                           "comment": True, "duet": True, "stitch": True}}}
        self.keep_media, self.slow_list, self.n = False, False, 0

    def account(self, platform, id):
        return {"id": id, "platform": platform, "username": "nova", "displayName": "Nova", "status": "connected",
                "platformStatus": "active", "isActive": True, "needsReconnection": False, "isEnabled": True}

    def error(self, status, code, headers=None, **details):
        return status, {"error": {"code": code, "type": "x", "message": f"{code} happened", "param": None, "issues": [],
                                  "details": details, "requestId": "r", "retryable": False, "docUrl": "u"}}, headers or {}

    def live(self):
        return [p for p in self.posts.values() if p["status"] not in ("cancelled", "failed")]

    def handle(self, r):
        if r.path.startswith("/storage/"):
            assert "authorization" not in r.headers, "the key must not go to storage"
            assert r.method == "PUT" and r.headers["content-type"] == "video/mp4"
            up = self.uploads[r.path.split("/")[2]]
            if base.now() - up["at"] > timedelta(hours=1):
                return 403, {}
            size = r.left
            data = r.read()
            if r.cut:
                raise Drop
            assert size == up["size"] == len(data)
            up["sha"] = hashlib.sha256(data).hexdigest()
            return 200, None
        if r.headers.get("authorization") not in {f"Bearer {k}" for k in self.keys}:
            return self.error(401, "invalid_credentials")
        path = r.path.removeprefix("/v2")
        key = r.headers.get("idempotency-key")
        route = (r.method, re.sub(r"(?<=/)[a-z]+_\d+(?=/|$)", "ID", path))
        id = next(iter(re.findall(r"/([a-z]+_\d+)", path)), None)
        match route:
            case "GET", "/auth/verify":
                return 200, {"apiKeyId": "k", "key": {"id": "k", "permission": "read-write", "disabledResourceGroups": []},
                             "access": {"readOnly": False, "disabledResourceGroups": [], "readOnlyResourceGroups": []}}
            case "GET", "/accounts":
                only(r.query, "limit cursor platform")
                want = r.query["platform"].split(",")
                found = [a for a in self.accounts if a["platform"] in want]
                start = int(r.query.get("cursor", 0))  # two a page, so paging is really used
                more = start + 2 < len(found)
                return 200, {"data": found[start:start + 2], "pagination": {
                    "hasMore": more, "nextCursor": str(start + 2) if more else None}}
            case "DELETE", "/accounts/ID":
                assert key
                self.accounts = [a for a in self.accounts if a["id"] != id]
                return 202, {"id": "job_1"}
            case "GET", "/accounts/ID/publishing-limits":
                return 200, self.tiktok
            case "GET", "/profiles":
                return 200, {"data": [{"id": "prof_1", "isDefault": False}, {"id": "prof_2", "isDefault": True}]}
            case "POST", "/connections":
                body = r.json()
                only(body, "platform profileId reconnectAccountId scopes redirectUrl")
                assert body["profileId"] == "prof_2" and body["scopes"] == ["posting"]
                self.connection = body
                return 201, {"id": "conn_1", "status": "awaiting_authorization",
                             "authUrl": f"https://auth.example/{body['platform']}"}
            case "POST", "/media/uploads":
                body = r.json()
                only(body, "filename contentType size")
                assert key and body["contentType"] == "video/mp4"
                return self.replay(key, body, lambda: self.new_upload(body))
            case "POST", "/media/uploads/ID/complete":
                assert r.left == 0
                if not self.uploads[id].get("sha"):
                    return self.error(404, "media_not_found")
                self.uploads[id]["done"] = True
                return 200, {"id": id, "url": self.uploads[id]["url"], "status": "completed"}
            case "GET", "/posts":
                only(r.query, "limit cursor externalId includeHidden")
                if self.slow_list:
                    return 200, {"data": [], "pagination": {"hasMore": False}}
                return 200, {"data": [self.show(p) for p in self.posts.values()
                                      if p["externalId"] == r.query["externalId"]], "pagination": {"hasMore": False}}
            case "POST", "/posts":
                assert key
                body = r.json()
                return self.replay(key, body, lambda: self.new_post(body))
        post = self.posts.get(id)
        if not post:
            return self.error(404, "post_not_found")
        match route:
            case "GET", "/posts/ID":
                return 200, self.show(post)
            case "DELETE", "/posts/ID":
                if post["status"] == "published":
                    return self.error(400, "invalid_resource_state")
                del self.posts[id]
                return 200, {"id": id, "deleted": True}
            case "PATCH", "/posts/ID":
                body = r.json()
                only(body, self.POST)
                if post["status"] not in ("scheduled", "failed"):
                    return self.error(400, "invalid_resource_state")
                if "mediaItems" in body:
                    self.check_media(body["mediaItems"])
                post["body"] |= body
                return 200, self.show(post)
            case "POST", "/posts/ID/retries":
                only(r.json(), "platforms")
                if post["status"] != "failed":
                    return self.error(400, "invalid_resource_state")
                post["status"], post["error"] = "published", None
                return 202, {"id": "job_2"}
        raise AssertionError(route)

    def replay(self, key, body, make):
        if key in self.replays:
            old, answer = self.replays[key]
            return answer if old == body else self.error(422, "idempotency_key_reused")
        answer = make()
        if answer[0] < 300:
            self.replays[key] = (body, answer)
        return answer

    def new_upload(self, body):
        self.n += 1
        id = f"file_{self.n}"
        self.uploads[id] = {"size": body["size"], "at": base.now(), "url": f"https://media.zernio.example/temp/{id}.mp4"}
        return 201, {"id": id, "uploadUrl": f"{self.url}/storage/{id}?signature=s3cr3t", "url": self.uploads[id]["url"],
                     "expiresIn": 3600}

    def check_media(self, items):
        assert len(items) == 1 and items[0].keys() == {"type", "url"} and items[0]["type"] == "video"
        up = next(u for u in self.uploads.values() if u["url"] == items[0]["url"])
        assert up.get("done"), "the upload was never confirmed"
        return up["sha"]

    def new_post(self, body):
        unknown = body.keys() - set(self.POST.split())
        if unknown:
            return self.error(400, "unknown_field")
        sha = self.check_media(body["mediaItems"])
        (to,) = body["platforms"]
        only(to, "platform accountId platformOptions")
        account = next((a for a in self.accounts if a["id"] == to["accountId"]), None)
        if not account:
            return self.error(404, "account_not_found")
        assert account["platform"] == to["platform"]
        options = to.get("platformOptions", {})
        only(options, self.OPTIONS[to["platform"]])
        if to["platform"] == "tiktok":
            assert options["contentPreviewConfirmed"] is True and options["expressConsentGiven"] is True
            assert options["privacyLevel"] in [p["value"] for p in self.tiktok["privacyLevels"]]
            assert options["commercialContentType"] in ("none", "brand_organic", "brand_content")
            assert all(isinstance(options[k], bool) for k in ("allowComment", "allowDuet", "allowStitch"))
        assert ("scheduledFor" in body) != ("publishNow" in body)
        if "scheduledFor" in body:
            assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", body["scheduledFor"])
            assert datetime.fromisoformat(body["scheduledFor"]) > base.now()
        for p in self.posts.values():
            if p["status"] != "cancelled" and base.now() - p["made"] < timedelta(hours=24) and (
                    p["sha"], p["body"]["content"], p["account"]) == (sha, body["content"], to["accountId"]):
                return self.error(409, "duplicate_content", existingPostId=p["id"])
        self.n += 1
        id = f"post_{self.n}"
        self.posts[id] = {"id": id, "status": "scheduled" if "scheduledFor" in body else "publishing", "sha": sha,
                          "account": to["accountId"], "externalId": body.get("externalId"), "body": body,
                          "made": base.now()}
        return (201 if "scheduledFor" in body else 202), self.show(self.posts[id])

    def show(self, p):
        to, at = p["body"]["platforms"][0], p["body"].get("scheduledFor")
        url = "https://media.zernio.example/kept/1.mp4" if self.keep_media else p["body"]["mediaItems"][0]["url"]
        leg = {"id": "leg", "platform": to["platform"], "accountId": p["account"], "scheduledFor": at,
               "status": {"scheduled": "pending", "publishing": "processing"}.get(p["status"], p["status"]),
               "platformPostUrl": "https://platform.example/1" if p["status"] == "published" else None,
               "error": p.get("error"), **p.get("leg", {})}
        return {"id": p["id"], "status": p["status"], "externalId": p["externalId"], "scheduledFor": at,
                "mediaItems": [{"id": "m", "type": "video", "url": url}], "platforms": [leg]}


# --- Facebook ----------------------------------------------------------------------------------


class FakeFacebook(Fake):
    def __init__(self):
        super().__init__()
        self.videos, self.n, self.delay = {}, 1000, 0
        self.granted = list(facebook.NEEDED)
        self.pages = [{"id": "555000111", "name": "Nova Beats", "access_token": PAGE_TOKEN,
                       "tasks": ["CREATE_CONTENT", "MANAGE"]},
                      {"id": "555000222", "name": "Only looking", "access_token": "EAALOOK" + "z" * 30, "tasks": ["ANALYZE"]}]

    def error(self, code, subcode=None, status=400, headers=None):
        return status, {"error": {"message": f"(#{code}) happened", "type": "OAuthException", "code": code,
                                  "error_subcode": subcode, "fbtrace_id": "t"}}, headers or {}

    def live(self):
        return [v for v in self.videos.values() if v.get("state")]

    def handle(self, r):
        parts = r.path.strip("/").split("/")
        if parts[0] == "rupload":
            return self.upload(r, self.videos[parts[1]])
        path = "/".join(parts[1:])
        if path == "oauth/access_token":
            only(r.query, "grant_type client_id client_secret fb_exchange_token")
            if (r.query["client_id"], r.query["client_secret"], r.query["fb_exchange_token"]) != (
                    APP_ID, APP_SECRET, USER_TOKEN):
                return self.error(190)
            return 200, {"access_token": LONG_TOKEN, "token_type": "bearer", "expires_in": 5183944}
        if path.startswith("me/"):
            if r.headers["authorization"] != f"OAuth {LONG_TOKEN}":
                return self.error(190)
            if path == "me/permissions":
                return 200, {"data": [{"permission": p, "status": "granted"} for p in self.granted]}
            i = int(r.query.get("after", 0))  # one Page per answer, so paging is really used
            more = {"next": "https://graph.facebook.com/next"} if i + 1 < len(self.pages) else {}
            return 200, {"data": self.pages[i:i + 1], "paging": {"cursors": {"after": str(i + 1)}, **more}}
        body = r.json() if r.method == "POST" else {}
        token = body.pop("access_token", None) or r.headers.get("authorization", "").removeprefix("OAuth ")
        page = next((p for p in self.pages if p["access_token"] == token), None)
        if not page:
            return self.error(190, 463, 401)
        if parts[2:] == ["video_reels"] and r.method == "POST":
            assert parts[1] == page["id"]
            return self.start(body) if body["upload_phase"] == "start" else self.finish(body)
        if parts[1] == page["id"]:
            return 200, {"id": page["id"], "name": page["name"]}
        v = self.videos.get(parts[1])
        if not v:
            return self.error(100, 33)
        if r.method == "DELETE":
            del self.videos[parts[1]]
            return 200, {"success": True}
        assert r.method == "GET" and r.query == {"fields": "status"}
        return 200, {"status": self.status(v), "id": parts[1]}

    def start(self, body):
        only(body, "upload_phase")
        self.n += 1
        self.videos[str(self.n)] = {"id": str(self.n), "got": b"", "size": None, "looks": 0}
        # A wrong address on purpose: the login must only go where we decided it goes.
        return 200, {"video_id": str(self.n), "upload_url": "http://127.0.0.1:9/elsewhere"}

    def upload(self, r, v):
        assert r.headers["authorization"] == f"OAuth {PAGE_TOKEN}"
        assert r.headers["content-type"] == "application/octet-stream"
        offset, v["size"] = int(r.headers["offset"]), int(r.headers["file_size"])
        if offset != len(v["got"]):
            return 400, {"debug_info": {"retriable": False, "type": "OffsetInvalidError", "message": "offset"}}
        assert r.left == v["size"] - offset
        if self.cut_upload_at and self.cut_upload_at[0] > offset:
            v["got"] += r.read(self.cut_upload_at.pop(0) - offset)
            raise Drop
        v["got"] += r.read()
        if r.cut:
            raise Drop
        return 200, {"success": True}

    def finish(self, body):
        only(body, "upload_phase video_id video_state scheduled_publish_time description title is_ai_generated")
        v = self.videos.get(body["video_id"])
        if not v or v["got"] != VIDEO:
            return self.error(6000)
        if v.get("state"):
            return self.error(100)  # already finished
        if body["video_state"] == "SCHEDULED":
            at, now = body["scheduled_publish_time"], base.now().timestamp()
            assert isinstance(at, int)
            if not now + 600 < at <= now + 29 * 86400:
                return self.error(100)
            v["at"] = at
        else:
            assert body["video_state"] == "PUBLISHED" and "scheduled_publish_time" not in body
        v["state"], v["text"] = body["video_state"], body.get("description")
        return 200, {"success": True}

    def status(self, v):
        idle = {"status": "not_started"}
        if v.get("broken"):
            return {"video_status": "processing", "uploading_phase": {"status": "complete"},
                    "processing_phase": {**idle, "error": {"message": "Resolution too low."}}, "publishing_phase": idle}
        if not v.get("state"):
            whole = v["size"] and len(v["got"]) == v["size"]
            return {"video_status": "upload_complete" if whole else "uploading",
                    "uploading_phase": {"status": "complete" if whole else "in_progress",
                                        "bytes_transfered": len(v["got"]), "source_file_size": v["size"]},
                    "processing_phase": idle, "publishing_phase": idle}
        v["looks"] += 1
        done = {"status": "completed"}
        if v["looks"] <= self.delay:
            return {"video_status": "processing", "uploading_phase": done, "processing_phase": {"status": "in_progress"},
                    "publishing_phase": idle}
        out = "scheduled" if v["state"] == "SCHEDULED" and v["at"] > base.now().timestamp() else "published"
        return {"video_status": "ready", "uploading_phase": done, "processing_phase": done, "publishing_phase": {
            "status": "completed", "publish_status": out, "publish_time": v.get("at") or int(base.now().timestamp())}}


# --- YouTube -----------------------------------------------------------------------------------


class FakeYouTube(Fake):
    def __init__(self):
        super().__init__()
        self.sessions, self.videos, self.n, self.token = {}, {}, 0, ACCESS
        self.refresh, self.code, self.scope, self.force_privacy, self.dead_sessions = {REFRESH}, None, None, None, False

    def error(self, status, reason, headers=None):
        return status, {"error": {"code": status, "message": f"{reason} happened", "errors": [
            {"domain": "youtube", "reason": reason, "message": "m"}]}}, headers or {}

    def live(self):
        return list(self.videos.values())

    def handle(self, r):
        if r.path == "/token":
            form = dict(parse_qsl(r.read().decode()))
            assert (form.pop("client_id"), form.pop("client_secret")) == (CLIENT_ID, CLIENT_SECRET)
            if form["grant_type"] == "refresh_token":
                only(form, "grant_type refresh_token")
                if form["refresh_token"] not in self.refresh:
                    return 400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}
                return 200, {"access_token": self.token, "expires_in": 3599, "token_type": "Bearer"}
            only(form, "grant_type code code_verifier redirect_uri")
            code, challenge, redirect = self.code
            made = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).decode().rstrip("=")
            assert (form["code"], made, form["redirect_uri"]) == (code, challenge, redirect)
            self.code = None
            return 200, {"access_token": self.token, "expires_in": 3599, "refresh_token": REFRESH,
                         "scope": self.scope or youtube.SCOPE, "token_type": "Bearer"}
        if r.path == "/revoke":
            self.refresh.discard(dict(parse_qsl(r.read().decode()))["token"])
            return 200, {}
        if r.headers.get("authorization") != f"Bearer {self.token}":
            r.read()
            return self.error(401, "authError")
        if r.path == "/upload":
            return self.open(r) if r.method == "POST" else self.receive(r)
        route = f"{r.method} {r.path}"
        if route == "GET /api/channels":
            assert r.query["mine"] == "true"
            return 200, {"items": [{"id": "UC1", "snippet": {"title": "Nova"}, "contentDetails": {
                "relatedPlaylists": {"uploads": "UU1"}}}]}
        if route == "GET /api/playlistItems":
            assert r.query["playlistId"] == "UU1"
            return 200, {"items": [{"contentDetails": {"videoId": v}} for v in self.videos]}
        if route == "GET /api/videos":
            only(r.query, "part id")
            assert set(r.query["part"].split(",")) <= {"snippet", "status", "fileDetails"}
            return 200, {"items": [self.show(self.videos[v]) for v in r.query["id"].split(",") if v in self.videos]}
        if route == "DELETE /api/videos":
            if r.query["id"] not in self.videos:
                return self.error(404, "videoNotFound")
            del self.videos[r.query["id"]]
            return 204, None
        if route == "PUT /api/videos":
            body = r.json()
            assert r.query == {"part": "status"} and body.keys() == {"id", "status"}
            self.check_status(body["status"])
            self.videos[body["id"]]["body"]["status"] = body["status"]
            return 200, self.show(self.videos[body["id"]])
        raise AssertionError(route)

    def check_status(self, s):
        only(s, "privacyStatus publishAt license embeddable publicStatsViewable selfDeclaredMadeForKids "
                "containsSyntheticMedia")
        assert s["privacyStatus"] in ("public", "private")
        assert s["embeddable"] is True and s["publicStatsViewable"] is True and s["selfDeclaredMadeForKids"] is False
        assert isinstance(s["containsSyntheticMedia"], bool)
        if "publishAt" in s:
            assert s["privacyStatus"] == "private" and datetime.fromisoformat(s["publishAt"]).tzinfo

    def open(self, r):
        assert r.query == {"uploadType": "resumable", "part": "snippet,status,paidProductPlacementDetails"}
        assert r.headers["x-upload-content-type"] == "video/mp4"
        size, body = int(r.headers["x-upload-content-length"]), r.json()
        only(body, "snippet status paidProductPlacementDetails")
        only(body["snippet"], "title description categoryId")
        if not 0 < len(body["snippet"]["title"]) <= 100 or set("<>") & set(body["snippet"]["title"]):
            return self.error(400, "invalidTitle")
        assert not set("<>") & set(body["snippet"]["description"]) and body["snippet"]["categoryId"] == "10"
        assert body["paidProductPlacementDetails"] == {"hasPaidProductPlacement": False}
        self.check_status(body["status"])
        self.n += 1
        self.sessions[str(self.n)] = {"size": size, "got": b"", "body": body, "video": None}
        return 200, None, {"Location": f"{self.url}/upload?upload_id={self.n}"}

    def receive(self, r):
        s = self.sessions.get(r.query["upload_id"])
        if not s or self.dead_sessions:
            r.read()
            return 404, {}
        asked = r.headers.get("content-range")
        if asked == f"bytes */{s['size']}":
            assert r.left == 0 and r.headers["content-length"] == "0"
            if s["video"]:
                return 200, self.show(self.videos[s["video"]])
            return 308, None, {"Range": f"bytes=0-{len(s['got']) - 1}"} if s["got"] else {}
        start = int(re.fullmatch(rf"bytes (\d+)-{s['size'] - 1}/{s['size']}", asked)[1]) if asked else 0
        assert start == len(s["got"]) and r.left == s["size"] - start and r.headers["content-type"] == "video/mp4"
        if self.cut_upload_at and self.cut_upload_at[0] > start:
            s["got"] += r.read(self.cut_upload_at.pop(0) - start)
            raise Drop
        s["got"] += r.read()
        if r.cut:
            raise Drop
        assert s["got"] == VIDEO
        s["video"] = f"vid{r.query['upload_id']}"
        self.videos[s["video"]] = {"id": s["video"], "body": s["body"], "made": base.now(), "upload": "uploaded"}
        return 201, self.show(self.videos[s["video"]])

    def show(self, v):
        s = dict(v["body"]["status"])
        if s.get("publishAt") and datetime.fromisoformat(s["publishAt"]) <= base.now():
            s = {**s, "privacyStatus": "public"}
            s.pop("publishAt")
        if self.force_privacy:
            s["privacyStatus"] = self.force_privacy
        s.pop("containsSyntheticMedia")  # the real one does not give this back either
        return {"id": v["id"], "status": {**s, "uploadStatus": v["upload"], **v.get("why", {})},
                "snippet": {"title": v["body"]["snippet"]["title"], "channelId": "UC1",
                            "publishedAt": base.stamp(v["made"])},
                "fileDetails": {"fileSize": str(len(VIDEO))}}


# --- setting up --------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def quiet_world(monkeypatch, tmp_path):
    """No proxy, no real Keychain, no real waiting: sleeping only moves the clock."""
    for name in list(os.environ):
        if name.lower() in ("http_proxy", "https_proxy", "all_proxy", "ssl_cert_file", "ssl_cert_dir"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("MRPOSTMAN_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(secrets, "_path", lambda: tmp_path / "data" / secrets.FILE)
    clock = Clock()
    monkeypatch.setattr(base, "sleep", clock.sleep)
    monkeypatch.setattr(base, "now", clock.now)
    monkeypatch.setattr(youtube, "_access", ("", "", 0.0))
    return clock


class Clock:
    def __init__(self):
        self.ahead = timedelta()

    def now(self):
        return datetime.now(UTC) + self.ahead

    def sleep(self, seconds):
        assert 0 <= seconds <= 80
        self.ahead += timedelta(seconds=seconds)


@pytest.fixture
def clock(quiet_world):
    return quiet_world


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "reel.mp4"
    path.write_bytes(VIDEO)
    return str(path)


TIKTOK = {"privacy": "PUBLIC_TO_EVERYONE", "allow_comment": True, "allow_duet": False, "allow_stitch": False,
          "commercial": "none", "previewed": True, "consent": True}


class World:
    """One platform with its fake, a video, and a send() that keeps what was saved, like the app does."""

    def __init__(self, platform, fake, video, clock, settings=None):
        self.platform, self.fake, self.video, self.clock = platform, fake, video, clock
        self.publisher = publish.get(platform, settings or {})
        self.saved = {}

    def out(self, when=None, save=None, **changes):
        def keep(state):
            self.saved = json.loads(json.dumps(state))  # it goes into a database, so it must survive that

        return Outgoing(**{"platform": self.platform, "video_path": self.video, "title": "Night drive",
                           "caption": "Night drive\n\n#dnb", "when": when, "idem_key": "post-1",
                           "options": TIKTOK if self.platform == "tiktok" else {}, "resume": dict(self.saved),
                           "save": save or keep, **changes})

    def send(self, when=None, **changes):
        return self.publisher.send(self.out(when, **changes))

    def later(self, **delta):
        return self.clock.now() + timedelta(**(delta or {"days": 3}))


@pytest.fixture
def fakes(monkeypatch):
    made = []

    def make(kind):
        fake = kind()
        made.append(fake)
        if kind is FakeZernio:
            monkeypatch.setattr(zernio, "BASE", fake.url + "/v2")
            secrets.set("zernio", ZERNIO_KEY)
        elif kind is FakeFacebook:
            monkeypatch.setattr(facebook, "GRAPH", fake.url + "/v27.0")
            monkeypatch.setattr(facebook, "RUPLOAD", fake.url + "/rupload")
            secrets.set_json("facebook", {"page_id": "555000111", "name": "Nova Beats", "token": PAGE_TOKEN})
        else:
            for name, path in (("TOKEN", "/token"), ("REVOKE", "/revoke"), ("API", "/api"), ("UPLOAD", "/upload")):
                monkeypatch.setattr(youtube, name, fake.url + path)
            secrets.set_json("youtube_client", {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET})
            secrets.set_json("youtube_token", {"refresh_token": REFRESH})
        return fake

    yield make
    for fake in made:
        fake.close()
        assert not fake.problems, fake.problems


KINDS = {"instagram": FakeZernio, "tiktok": FakeZernio, "youtube": FakeYouTube, "facebook": FakeFacebook}


@pytest.fixture
def world(fakes, video, clock):
    return lambda platform, **settings: World(
        platform, fakes(FakeZernio if settings.get("routes", {}).get(platform) == "zernio" else KINDS[platform]),
        video, clock, settings)


everywhere = pytest.mark.parametrize("platform", base.PLATFORMS)


def assert_one(w, when):
    (post,) = w.fake.live()
    if isinstance(w.fake, FakeZernio):
        assert post["sha"] == hashlib.sha256(VIDEO).hexdigest()
        assert post["body"].get("scheduledFor") == (base.stamp(when) if when else None)


# --- the everyday path -------------------------------------------------------------------------


@everywhere
def test_post_now(world, platform):
    w = world(platform)
    result = w.send()
    assert_one(w, None)
    assert result.state == ("posted" if platform == "facebook" else "processing")
    for v in w.fake.live():
        v["upload" if platform == "youtube" else "status"] = "processed" if platform == "youtube" else "published"
    after = w.publisher.status(result.remote_id, result.extra)
    assert after.state == "posted" and after.url.startswith("https://")


@everywhere
def test_schedule_then_goes_out(world, platform):
    w = world(platform)
    when = w.later(days=3).astimezone(timezone(timedelta(hours=-5)))
    result = w.send(when)
    assert result.state == "scheduled"
    assert_one(w, when)
    assert result.extra["scheduled_for"] == base.stamp(when)
    assert w.publisher.status(result.remote_id, result.extra).state == "scheduled"
    json.dumps(result.extra)
    w.clock.ahead += timedelta(days=3, minutes=1)
    for v in w.fake.live():
        v["upload" if platform == "youtube" else "status"] = "processed" if platform == "youtube" else "published"
    assert w.publisher.status(result.remote_id, result.extra).state == "posted"


@pytest.mark.parametrize("platform", ["youtube", "facebook"])
def test_the_other_route(world, platform):
    w = world(platform, routes={platform: "zernio"})
    assert w.publisher.route == "zernio"
    assert w.send(w.later()).state == "scheduled"
    (post,) = w.fake.live()
    options = post["body"]["platforms"][0]["platformOptions"]
    assert options.get("visibility") == "public" if platform == "youtube" else options["contentType"] == "reel"


def test_routes():
    for platform in ("instagram", "tiktok"):
        assert publish.get(platform, {"routes": {platform: "direct"}}).route == "zernio"
    assert publish.get("youtube", {}).route == "direct"
    with pytest.raises(ValueError):
        publish.get("myspace", {})


# --- nothing is ever posted twice --------------------------------------------------------------


def every_break(monkeypatch, w, when, broken_call):
    """Runs send() again and again; run n breaks at web call n. Afterwards the app starts again and carries on."""
    real, n = base.call, 0
    while True:
        w.saved, count = {}, iter(range(10**6))
        w.fake.wipe()
        monkeypatch.setattr(youtube, "_access", ("", "", 0.0))
        monkeypatch.setattr(base, "call", lambda *a, _n=n, **kw: broken_call(real, next(count) == _n, *a, **kw))
        try:
            w.send(when)
        except Crash:
            pass
        else:
            monkeypatch.setattr(base, "call", real)
            return n
        monkeypatch.setattr(base, "call", real)
        result = w.send(when)
        assert result.state != "failed"
        assert_one(w, when)
        n += 1


@everywhere
@pytest.mark.parametrize("moment", ["before", "after"])
@pytest.mark.parametrize("planned", [False, True])
def test_power_cut_at_every_call(world, monkeypatch, platform, moment, planned):
    w = world(platform)

    def broken(real, now, *a, **kw):
        if now and moment == "before":
            raise Crash
        r = real(*a, **kw)
        if now:
            raise Crash  # it happened over there, and nobody here ever knew
        return r

    assert every_break(monkeypatch, w, w.later() if planned else None, broken) >= 3


@everywhere
@pytest.mark.parametrize("written", [True, False])
def test_stopped_at_every_save(world, platform, written):
    """Cancel, quit or a crash right at a save, with that save on disk or lost."""
    w, n, when = world(platform), 0, None
    while True:
        w.saved, count = {}, iter(range(10**6))
        w.fake.wipe()

        def save(state, n=n):
            now = next(count) == n
            if written or not now:
                w.saved = json.loads(json.dumps(state))
            if now:
                raise Crash

        try:
            w.send(when, save=save)
        except Crash:
            pass
        else:
            break
        assert len(w.fake.live()) <= 1
        assert w.send(when).state != "failed"
        assert_one(w, when)
        n += 1
    assert n >= 3


@everywhere
@pytest.mark.parametrize("moment", ["before", "after"])
def test_line_drops_at_every_call(world, platform, moment):
    """The answer (or the question) gets lost once. send() has to sort it out by itself."""
    w = world(platform)
    w.send()
    for n in range(len(w.fake.calls)):
        w.saved = {}
        w.fake.wipe()
        w.fake.calls.clear()
        w.fake.plan = {n: moment}
        assert w.send().state != "failed"
        assert_one(w, None)


@pytest.mark.parametrize("platform", ["youtube", "facebook"])
def test_upload_carries_on_where_it_stopped(world, platform):
    w = world(platform)
    w.fake.cut_upload_at = [700_000, 1_900_000]
    assert w.send(w.later()).state == "scheduled"
    assert_one(w, None)
    sent = [c for c in w.fake.calls if "upload" in c and c.startswith("PUT" if platform == "youtube" else "POST")]
    assert len(sent) >= 3


@everywhere
def test_offline(world, platform):
    w = world(platform)
    w.fake.close()
    with pytest.raises(PublishError) as e:
        w.send()
    assert e.value.retryable and not e.value.maybe_sent and "internet" in e.value.message


@pytest.mark.parametrize(("platform", "step"), [("instagram", "POST /v2/posts"), ("facebook", "POST /v27.0/ID/video_reels")])
def test_gone_quiet_at_the_moment_of_posting(world, monkeypatch, platform, step):
    """The post is made, the answer is lost, and then nothing answers at all. That is "maybe", never "failed"."""
    w, real, dead = world(platform), base.call, []

    def call(method, url, **kw):
        if dead:
            raise base.Lost(False)
        final = "publishNow" in str(kw.get("json")) or "'finish'" in str(kw.get("json"))
        r = real(method, url, **kw)
        if final:
            dead.append(1)
            raise base.Lost(True)
        return r

    monkeypatch.setattr(base, "call", call)
    with pytest.raises(PublishError) as e:
        w.send()
    assert e.value.maybe_sent
    monkeypatch.setattr(base, "call", real)
    w.clock.ahead += timedelta(hours=5)
    assert w.send().state in ("processing", "posted")  # "Send again" finds it instead of sending again
    assert_one(w, None)


@pytest.mark.parametrize("net", ["key", "our id"])
def test_zernio_has_two_safety_nets(world, monkeypatch, net):
    """The post was made and the program died. Either net has to be enough when the other one has a hole."""
    w, real = world("instagram"), base.call

    def call(method, url, **kw):
        r = real(method, url, **kw)
        if url.endswith("/posts"):
            raise Crash
        return r

    monkeypatch.setattr(base, "call", call)
    with pytest.raises(Crash):
        w.send()
    monkeypatch.setattr(base, "call", real)
    if net == "key":
        w.fake.slow_list = True  # the new post does not show in the list yet
        w.fake.posts["post_2"]["made"] -= timedelta(days=2)  # nor does the duplicate check help
    else:
        w.fake.replays.clear()
        w.clock.ahead += timedelta(days=2)  # keys and the duplicate check only work for a day
    assert w.send().remote_id == "post_2"
    assert_one(w, None)


def test_zernio_never_answers_the_last_call(world):
    """Every try got lost on the way and the list shows nothing. Still not proof that nothing went out."""
    w = world("instagram")
    w.fake.plan = {"POST /v2/posts": ["before"] * 5}
    with pytest.raises(PublishError, match="may already be out") as e:
        w.send()
    assert e.value.maybe_sent
    assert w.send().state == "processing"
    assert_one(w, None)


def test_youtube_finds_the_video_when_the_upload_address_is_gone(world, monkeypatch):
    w, real = world("youtube"), base.call

    def call(method, url, **kw):
        r = real(method, url, **kw)
        if r.data.get("id") and method == "PUT":
            w.fake.dead_sessions = True
            raise Crash
        return r

    monkeypatch.setattr(base, "call", call)
    with pytest.raises(Crash):
        w.send()
    monkeypatch.setattr(base, "call", real)
    assert w.saved["ending"] and not w.saved.get("remote_id")
    assert w.send().remote_id == "vid1"
    assert_one(w, None)


def test_youtube_waits_before_giving_up_on_a_lost_upload(world, monkeypatch):
    """The address is gone, the last piece had left, and the channel does not show the video (yet)."""
    w = world("youtube")

    def stop(state):
        w.saved = state
        if state.get("ending"):
            raise Crash

    with pytest.raises(Crash):
        w.send(save=stop)
    w.fake.dead_sessions = True
    with pytest.raises(PublishError) as e:
        w.send()
    assert e.value.maybe_sent
    w.fake.dead_sessions, w.fake.sessions = False, {}
    w.clock.ahead += timedelta(hours=2)
    assert w.send().state == "processing"
    assert_one(w, None)


def test_changed_words_after_a_crash_are_used(world):
    for platform in ("instagram", "youtube"):
        w = world(platform)

        def stop(state, w=w):
            w.saved = state
            if state.get("posting") or state.get("session"):
                raise Crash

        with pytest.raises(Crash):
            w.send(save=stop)
        w.send(caption="Better words", title="Better words")
        (post,) = w.fake.live()
        assert "Better words" in json.dumps(post["body"])


# --- time --------------------------------------------------------------------------------------


class NoZone(timezone.__mro__[1]):  # a tzinfo that does not know its own offset
    def utcoffset(self, when):
        return None


@everywhere
@pytest.mark.parametrize("when", [datetime(2031, 5, 1, 18, 0), datetime(2031, 5, 1, 18, 0, tzinfo=NoZone())])
def test_time_without_a_zone_is_refused(world, platform, when):
    w = world(platform)
    with pytest.raises(PublishError, match="time zone"):
        w.send(when)
    assert not w.fake.live()


@everywhere
def test_time_that_passed_is_refused(world, platform):
    w = world(platform)
    with pytest.raises(PublishError, match="already passed"):
        w.send(w.later(hours=-1))
    assert not w.fake.live()


def test_a_minute_late_is_now(world):
    w = world("instagram")
    w.send(w.later(seconds=-90))
    assert_one(w, None)


def test_facebook_window(world):
    w = world("facebook")
    with pytest.raises(PublishError, match="29 days"):
        w.send(w.later(days=30))
    with pytest.raises(PublishError, match="10 minutes"):
        w.send(w.later(minutes=6))
    assert not w.fake.calls

    # The upload was cut off, and by the time it carries on the 10 minutes are gone.
    when = w.later(minutes=15)

    def stop(state):
        w.saved = state
        if state.get("uploaded"):
            raise Crash

    with pytest.raises(Crash):
        w.send(when, save=stop)
    w.clock.ahead += timedelta(minutes=9)
    result = w.send(when)
    assert result.state == "scheduled" and "instead" in result.detail
    assert_one(w, when)


# --- limits, logins and refusals ---------------------------------------------------------------


def test_zernio_waits_out_its_limit(world):
    w = world("instagram")
    full = (429, {"error": {"code": "rate_limited", "message": "slow down", "details": {
        "scope": "minute", "limit": 60, "retryAfterSeconds": 41}}}, {"Retry-After": "41"})
    w.fake.plan = {"POST /v2/posts": [full, full], "GET /v2/accounts": full, "POST /v2/media/uploads": full}
    before = w.clock.ahead
    assert w.send().state == "processing"
    assert w.clock.ahead - before >= timedelta(seconds=160)
    assert_one(w, None)


def test_instagram_itself_says_not_now(world):
    w = world("instagram")
    w.fake.plan = {"POST /v2/posts": (429, {"error": {"code": "rate_limited", "message": "x"}}, {"Retry-After": "900"})}
    with pytest.raises(PublishError) as e:
        w.send()
    assert (e.value.retryable, e.value.maybe_sent, e.value.retry_after) == (True, False, 900)
    w.send()
    assert_one(w, None)


@pytest.mark.parametrize(("platform", "step", "answer", "wait"), [
    ("facebook", "POST /v27.0/ID/video_reels", (400, {"error": {"code": 32, "message": "x"}}, {
        "x-business-use-case-usage": '{"1":[{"type":"pages","estimated_time_to_regain_access":19}]}'}), 19 * 60),
    ("youtube", "POST /upload", (429, {"error": {"errors": [{"reason": "rateLimitExceeded"}]}}, {"Retry-After": "30"}), 30),
    ("youtube", "POST /upload", (403, {"error": {"errors": [{"reason": "quotaExceeded"}]}}), None),
    ("youtube", "POST /upload", (400, {"error": {"errors": [{"reason": "uploadLimitExceeded"}]}}), 12 * 3600),
])
def test_limits(world, platform, step, answer, wait):
    w = world(platform)
    w.fake.plan = {step: answer}
    with pytest.raises(PublishError) as e:
        w.send()
    assert e.value.retryable and not e.value.maybe_sent
    assert e.value.retry_after == wait if wait else 0 < e.value.retry_after <= 25 * 3600
    w.send()
    assert_one(w, None)


@everywhere
def test_signed_out(world, platform):
    w = world(platform)
    if platform == "youtube":
        w.fake.refresh.clear()
    elif platform == "facebook":
        w.fake.pages.clear()
    else:
        for a in w.fake.accounts:
            a["needsReconnection"] = True
    for run in (w.send, lambda: w.send(w.later())):
        with pytest.raises(PublishError) as e:
            run()
        assert e.value.reconnect and not e.value.maybe_sent and "Connect" in e.value.message
    assert w.publisher.check()["ok"] is False
    assert not w.fake.live()


def test_youtube_login_runs_out_halfway(world):
    w = world("youtube")
    assert w.publisher.check() == {"ok": True, "name": "Nova", "detail": "Connected"}
    w.fake.token = "ya29.second"  # the first one stops working
    assert w.send().state == "processing"
    assert_one(w, None)


def test_bad_zernio_key(world):
    w = world("instagram")
    assert zernio.check_key(ZERNIO_KEY) == (True, "Zernio is connected.")
    assert zernio.check_key(f"  {ZERNIO_KEY}\n")[0]
    for bad in ("", "hello", "sk_with space", "sk_ünicode", "sk_" + "0" * 64):
        ok, message = zernio.check_key(bad)
        assert not ok and message
    w.fake.keys.clear()
    with pytest.raises(PublishError) as e:
        w.send()
    assert e.value.reconnect and "key" in e.value.message


@pytest.mark.parametrize(("status", "code", "details", "words"), [
    (402, "payment_required", {"paymentReason": "free_tier_exceeded", "freeTierAccountLimit": 2, "currentAccountCount": 3},
     "free plan covers 2 accounts and you have 3"),
    (402, "payment_required", {"paymentReason": "card_verification_required",
                               "dashboardUrl": "https://zernio.com/dashboard/billing"}, "check your card"),
    (403, "reconnect_required", {}, "signed out"),
    (409, "account_parked", {}, "parked"),
    (400, "media_empty_or_corrupt", {}, "could not read the video"),
    (400, "platform_api_error", {}, "did not take it"),
    (422, "something_new", {}, "something_new happened"),
])
def test_zernio_says_no(world, status, code, details, words):
    w = world("instagram")
    w.fake.plan = {"POST /v2/posts": w.fake.error(status, code, **details)}
    with pytest.raises(PublishError) as e:
        w.send()
    assert words in e.value.message and not e.value.maybe_sent and not e.value.retryable
    assert w.saved["posting"] is False
    assert w.send().state == "processing"  # fixed, and tried again from the same place
    assert_one(w, None)
    assert w.fake.calls.count("PUT /storage/ID") == 1, "the upload is used again"


def test_a_payment_link_only_goes_to_zernio(world):
    w = world("instagram")
    w.fake.plan = {"POST /v2/posts": w.fake.error(402, "payment_required", paymentReason="card_verification_required",
                                                  dashboardUrl="https://zernio.com.evil.example/pay")}
    with pytest.raises(PublishError) as e:
        w.send()
    assert e.value.url == "https://zernio.com/dashboard"


def test_the_same_post_twice_is_stopped(world):
    w = world("instagram")
    w.send()
    w.saved = {}
    with pytest.raises(PublishError, match="last 24 hours") as e:
        w.send(idem_key="post-2")
    assert not e.value.retryable and len(w.fake.live()) == 1


def test_a_failed_try_does_not_block_the_next(world):
    w = world("instagram")
    first = w.send()
    w.fake.posts[first.remote_id] |= {"status": "failed", "error": {"category": "platform_error", "message": "oops"}}
    result = w.publisher.status(first.remote_id, first.extra)
    assert result.state == "failed" and "oops" in result.detail
    w.saved = {}
    assert w.send(idem_key="post-2").state == "processing"
    assert_one(w, None)
    # And with the old notes still there, Zernio's own retry is used.
    (post,) = w.fake.live()
    post |= {"status": "failed"}
    assert w.send(idem_key="post-2").state == "posted"
    assert_one(w, None)


def test_zernio_still_busy_with_the_first_try(world):
    w = world("instagram")
    w.fake.plan = {"POST /v2/posts": w.fake.error(409, "idempotency_conflict", headers={"Retry-After": "3"})}
    assert w.send().state == "processing"
    assert_one(w, None)


@pytest.mark.parametrize(("platform", "step", "answer", "words"), [
    ("facebook", "POST /rupload/ID", (400, {"error": {"code": 190, "message": "x"}}), "signed this program out"),
    ("facebook", "POST /v27.0/ID/video_reels", (403, {"error": {"code": 200, "message": "x"}}), "permission"),
    ("facebook", "POST /v27.0/ID/video_reels", (400, {"error": {"code": 368, "message": "x"}}), "blocked"),
    ("youtube", "POST /upload", (403, {"error": {"errors": [{"reason": "accessNotConfigured"}]}}), "Enable"),
    ("youtube", "POST /upload", (401, {"error": {"errors": [{"reason": "youtubeSignupRequired"}]}}), "no YouTube channel"),
    ("youtube", "POST /upload", (400, {"error": {"errors": [{"reason": "invalidPublishAt"}]}}), "time"),
])
def test_refused(world, platform, step, answer, words):
    w = world(platform)
    w.fake.plan = {step: [answer, answer]}
    with pytest.raises(PublishError) as e:
        w.send()
    assert words in e.value.message and not e.value.maybe_sent and not e.value.retryable
    assert not w.fake.live()


def test_facebook_refuses_the_finish(world):
    w = world("facebook")
    real = w.fake.finish
    w.fake.finish = lambda body: w.fake.error(506)
    with pytest.raises(PublishError, match="just posted exactly this") as e:
        w.send()
    assert not e.value.maybe_sent and not w.fake.live()
    w.fake.finish = real
    assert w.send().state == "posted"
    assert_one(w, None)


def test_facebook_says_yes_then_no(world):
    """The "success" of the last call is only a receipt."""
    w = world("facebook")
    real = w.fake.finish

    def finish(body):
        w.fake.videos[body["video_id"]]["broken"] = True
        return real(body)

    w.fake.finish = finish
    result = w.send()
    assert result.state == "failed" and "Resolution too low" in result.detail


def test_facebook_accepted_it_but_nobody_heard(world, monkeypatch):
    """The Reel is on its way, its status does not say so yet, and finishing it again is refused."""
    w, real = world("facebook"), base.call
    w.fake.delay = 50

    def call(method, url, **kw):
        r = real(method, url, **kw)
        if "'finish'" in str(kw.get("json")):
            raise Crash
        return r

    monkeypatch.setattr(base, "call", call)
    with pytest.raises(Crash):
        w.send()
    monkeypatch.setattr(base, "call", real)
    with pytest.raises(PublishError) as e:
        w.send()
    assert e.value.maybe_sent
    w.fake.delay = 0
    assert w.send().state == "posted"
    assert_one(w, None)


def test_facebook_takes_its_time(world):
    w = world("facebook")
    w.fake.delay = 50
    result = w.send()
    assert result.state == "processing" and result.remote_id
    w.fake.delay = 0
    assert w.publisher.status(result.remote_id, result.extra).state == "posted"


@pytest.mark.parametrize(("upload", "why", "words"), [
    ("rejected", {"rejectionReason": "copyright"}, "copyright"), ("failed", {"failureReason": "codec"}, "could not read"),
    ("failed", {}, "could not use")])
def test_youtube_throws_it_out(world, upload, why, words):
    w = world("youtube")
    first = w.send()
    w.fake.videos[first.remote_id] |= {"upload": upload, "why": why}
    result = w.publisher.status(first.remote_id, first.extra)
    assert result.state == "failed" and words in result.detail


@pytest.mark.parametrize("planned", [False, True])
def test_youtube_keeps_it_private(world, planned):
    w = world("youtube")
    w.fake.force_privacy = "private"
    if planned:
        w.fake.check_status = lambda s: s.pop("publishAt")
    result = w.send(w.later() if planned else None)
    assert result.state == "processing" and result.extra["attention"] and "YouTube Studio" in result.detail
    w.publisher.cancel(result.remote_id, result.extra)  # nobody can see it yet, so it can still be taken back
    assert not w.fake.live()


# --- TikTok's rules ----------------------------------------------------------------------------


@pytest.mark.parametrize(("change", "words"), [
    ({"privacy": ""}, "who can see it"), ({"previewed": False}, "watch the video"), ({"consent": None}, "agreement"),
    ({"commercial": "brand_content", "privacy": "SELF_ONLY"}, "private"), ({"commercial": "x"}, "promotion"),
    ({"privacy": "MUTUAL_FOLLOW_FRIENDS"}, "Everyone, Only me"), ({"duration": 700}, "600 seconds")])
def test_tiktok_choices(world, change, words):
    w = world("tiktok")
    with pytest.raises(PublishError, match=words):
        w.send(options={**TIKTOK, **change})
    assert not w.fake.uploads, "nothing leaves before the choices are right"


def test_tiktok_gets_exactly_what_was_chosen(world):
    w = world("tiktok")
    w.fake.tiktok["postingLimits"]["interactionSettings"]["duet"] = False
    result = w.send(options={"tiktok": {**TIKTOK, "allow_duet": True, "commercial": "brand_organic"}, "ai": True})
    assert "duet" in result.detail
    assert w.fake.live()[0]["body"]["platforms"][0]["platformOptions"] == {
        "privacyLevel": "PUBLIC_TO_EVERYONE", "allowComment": True, "allowDuet": False, "allowStitch": False,
        "commercialContentType": "brand_organic", "contentPreviewConfirmed": True, "expressConsentGiven": True,
        "videoMadeWithAi": True}


def test_tiktok_is_full_today(world):
    w = world("tiktok")
    w.fake.tiktok["canPostMore"] = False
    with pytest.raises(PublishError, match="tomorrow") as e:
        w.send()
    assert e.value.retryable and e.value.retry_after
    assert w.send(w.later()).state == "scheduled"  # that is another day
    assert w.publisher.limits()["can_post"] is False


# --- afterwards: cancel, move, keep the video alive --------------------------------------------


@everywhere
def test_cancel(world, platform):
    w = world(platform)
    result = w.send(w.later())
    w.publisher.cancel(result.remote_id, result.extra)
    assert not w.fake.live()
    w.publisher.cancel(result.remote_id, result.extra)  # pressing it twice is fine
    gone = w.publisher.status(result.remote_id, result.extra)
    assert gone.state == "failed" and gone.extra["gone"]
    assert w.send(w.later()).state == "scheduled"
    assert len(w.fake.live()) == 1


@everywhere
def test_too_late_to_cancel(world, platform):
    w = world(platform)
    result = w.send()
    with pytest.raises(PublishError, match="[Dd]elete it"):
        w.publisher.cancel(result.remote_id, result.extra)
    assert len(w.fake.live()) == 1


@pytest.mark.parametrize("platform", ["instagram", "youtube"])
def test_move(world, platform):
    w = world(platform)
    result = w.send(w.later(), options={"ai": True})
    new = w.later(days=5)
    moved = w.publisher.move(result.remote_id, result.extra, new)
    assert moved.state == "scheduled" and moved.extra["scheduled_for"] == base.stamp(new)
    assert len(w.fake.live()) == 1
    if platform == "youtube":
        assert w.fake.live()[0]["body"]["status"]["containsSyntheticMedia"] is True
    with pytest.raises(PublishError):
        w.publisher.move(result.remote_id, result.extra, datetime(2031, 1, 1))


def test_facebook_can_not_move(world):
    w = world("facebook")
    assert w.publisher.move("1", {}, w.later()) is None


def test_media_kept_and_refreshed(world):
    w = world("instagram")
    result = w.send(w.later(days=20))
    assert result.extra["media_kept"] is False
    w.clock.ahead += timedelta(days=5)
    again = w.publisher.refresh_media(result.remote_id, result.extra, w.video)
    assert again.state == "scheduled" and again.remote_id == result.remote_id and again.extra["media_kept"] is False
    assert w.fake.live()[0]["body"]["mediaItems"][0]["url"].endswith("file_3.mp4")
    w.fake.keep_media = True
    assert w.publisher.status(result.remote_id, again.extra).extra["media_kept"] is True


@pytest.mark.parametrize(("leg", "state", "words"), [
    ({"hold": {"reason": "account_inactive"}}, "scheduled", "signed out"),
    ({"hold": {"reason": "account_parked"}}, "scheduled", "parked"),
    ({"deferral": {"reason": "tiktok_daily_cap", "estimatedPublishAt": "2031-01-01T10:00:00Z"}}, "scheduled", "15 posts"),
    ({"status": "failed", "error": {"category": "auth_expired", "message": "x"}}, "failed", "Connect again"),
    ({"status": "failed", "error": {"category": "user_content", "message": "too shouty"}}, "failed", "too shouty"),
    ({"status": "cancelled"}, "failed", "cancelled")])
def test_what_zernio_reports(world, leg, state, words):
    w = world("tiktok")
    result = w.send(w.later())
    w.fake.posts[result.remote_id]["leg"] = leg
    now = w.publisher.status(result.remote_id, result.extra)
    assert now.state == state and words in now.detail


@pytest.mark.parametrize("platform", ["instagram", "youtube", "facebook"])
def test_another_login_does_not_make_posts_look_deleted(world, platform):
    """"Deleted" would invite sending it again, while the old account still posts it."""
    w = world(platform)
    result = w.send(w.later())
    if platform == "facebook":
        secrets.set_json("facebook", {"page_id": "777", "name": "Other", "token": PAGE_TOKEN})
    elif platform == "youtube":
        w.fake.videos.clear()
        result.extra["channel"] = "UC_other"
    else:
        w.fake.posts.clear()
        w.fake.accounts[0]["id"] = "acc_9"
    with pytest.raises(PublishError, match="nother|zernio.com"):
        w.publisher.status(result.remote_id, result.extra)


# --- connecting --------------------------------------------------------------------------------


def test_zernio_accounts(world):
    w = world("instagram")
    z = zernio.Zernio()
    assert [(a["platform"], a["name"]) for a in z.accounts()] == [(p, "@nova") for p in base.PLATFORMS]
    assert w.publisher.check() == {"ok": True, "name": "@nova", "detail": "Connected through Zernio"}
    assert z.connect_url("tiktok") == "https://auth.example/tiktok" and "reconnectAccountId" not in w.fake.connection
    w.fake.accounts[0]["needsReconnection"] = True
    w.publisher.connect_url()
    assert w.fake.connection["reconnectAccountId"] == "acc_0"
    w.publisher.disconnect()
    assert "not connected" in w.publisher.check()["detail"]


def test_zernio_uses_the_chosen_account(world):
    w = world("instagram", zernio_accounts={"instagram": "acc_7"})
    w.fake.accounts.append(w.fake.account("instagram", "acc_7"))
    w.send()
    assert w.fake.live()[0]["account"] == "acc_7"


def test_facebook_setup(fakes):
    fake = fakes(FakeFacebook)
    secrets.delete("facebook")
    assert publish.get("facebook", {}).check()["ok"] is False
    assert facebook.list_pages(APP_ID, APP_SECRET, f" {USER_TOKEN}\n") == [{"id": "555000111", "name": "Nova Beats"}]
    assert facebook.choose_page("555000111") == {"ok": True, "name": "Nova Beats", "detail": "Connected"}
    # Only what posting needs stays behind.
    assert secrets.get_json("facebook") == {"page_id": "555000111", "name": "Nova Beats", "token": PAGE_TOKEN}
    with pytest.raises(PublishError):
        facebook.choose_page("1")
    with pytest.raises(PublishError, match="Make a new access token"):
        facebook.list_pages(APP_ID, "0" * 32, USER_TOKEN)
    fake.granted.remove("pages_manage_posts")
    with pytest.raises(PublishError, match="pages_manage_posts"):
        facebook.list_pages(APP_ID, APP_SECRET, USER_TOKEN)
    fake.granted.append("pages_manage_posts")
    fake.pages.pop(0)
    with pytest.raises(PublishError, match="no Page"):
        facebook.list_pages(APP_ID, APP_SECRET, USER_TOKEN)
    assert secrets.get_json("facebook")["token"] == PAGE_TOKEN, "a failed try leaves the working login alone"
    publish.get("facebook", {}).disconnect()
    assert secrets.get("facebook") is None


BACK = "http://127.0.0.1:8174/api/connect/youtube/callback"


def test_youtube_sign_in(fakes):
    fake = fakes(FakeYouTube)
    secrets.delete("youtube_token")
    with pytest.raises(PublishError):
        youtube.save_client("nope", CLIENT_SECRET)
    youtube.save_client(f" {CLIENT_ID} ", CLIENT_SECRET)
    asked = dict(parse_qsl(urlsplit(youtube.begin(BACK)).query))
    assert asked["scope"] == youtube.SCOPE and asked["access_type"] == "offline"
    assert asked["code_challenge_method"] == "S256" and asked["redirect_uri"] == BACK
    fake.code = ("4/code", asked["code_challenge"], BACK)
    answer = {"code": "4/code", "state": asked["state"], "scope": youtube.SCOPE}
    with pytest.raises(PublishError):
        youtube.finish({**answer, "state": "guess"})
    assert youtube.finish(answer) == {"ok": True, "name": "Nova", "detail": "Connected"}
    with pytest.raises(PublishError, match="too old"):
        youtube.finish(answer)  # an answer works once
    publish.get("youtube", {}).disconnect()
    assert not fake.refresh and secrets.get("youtube_token") is None
    assert publish.get("youtube", {}).check()["ok"] is False


def test_youtube_sign_in_goes_wrong(fakes):
    fake = fakes(FakeYouTube)
    secrets.delete("youtube_token")
    state = dict(parse_qsl(urlsplit(youtube.begin(BACK)).query))["state"]
    with pytest.raises(PublishError, match="pressed Cancel"):
        youtube.finish({"error": "access_denied", "state": state})
    asked = dict(parse_qsl(urlsplit(youtube.begin(BACK)).query))
    fake.code, fake.scope = ("4/code", asked["code_challenge"], BACK), "openid"
    with pytest.raises(PublishError, match="not ticked"):
        youtube.finish({"code": "4/code", "state": asked["state"]})
    assert secrets.get("youtube_token") is None
    with pytest.raises(ValueError):
        youtube.begin("https://example.com/callback")


# --- words and secrets -------------------------------------------------------------------------


@pytest.mark.parametrize(("title", "caption", "want"), [
    ("", "First line <3\nsecond", "First line 3"), ("a" * 150, "", "a" * 100), ("word " * 40, "", ("word " * 20).strip())])
def test_youtube_title(world, title, caption, want):
    w = world("youtube")
    w.send(title=title, caption=caption)
    assert w.fake.live()[0]["body"]["snippet"]["title"] == want


def test_missing_video(world, tmp_path):
    for platform in base.PLATFORMS:
        w = world(platform)
        for path in (tmp_path / "gone.mp4", tmp_path / "empty.mp4"):
            if "empty" in path.name:
                path.touch()
            with pytest.raises(PublishError, match="Make the video again"):
                w.send(video_path=str(path))


@everywhere
def test_no_secret_gets_out(world, caplog, platform):
    """Every way things go wrong, with the platform quoting our own login back at us."""
    caplog.set_level(logging.DEBUG)
    w = world(platform)
    seen = [repr(w.publisher), repr(w.out())]
    leak = " ".join(SECRETS) + " https://x.example/?access_token=" + PAGE_TOKEN
    last = {"youtube": "POST /upload", "facebook": "POST /v27.0/ID/video_reels"}.get(platform, "POST /v2/posts")
    for status in (400, 401, 403, 404, 409, 422, 429, 500):
        body = {"error": {"code": 100 if platform == "facebook" else "odd", "message": leak, "errors": []}}
        w.fake.plan = {last: [(status, body)] * 9}
        w.saved = {}
        try:
            seen.append(repr(w.send()))
        except PublishError as e:
            seen += [str(e), repr(e), e.message, repr(e.__cause__), repr(e.__context__), str(e.url)]
    w.fake.plan = {}
    w.saved = {}
    result = w.send(w.later())
    seen += [repr(result), json.dumps(result.extra), repr(w.out())]
    w.fake.close()
    w.saved = {}
    with pytest.raises(PublishError) as e:
        w.send()
    seen += [str(e.value), repr(e.value), repr(e.value.__cause__), repr(e.value.__context__), str(e.getrepr())]
    text = "\n".join([*seen, caplog.text])
    for secret in SECRETS:
        assert secret not in text
    assert "s3cr3t" not in text and "upload_id" not in text
