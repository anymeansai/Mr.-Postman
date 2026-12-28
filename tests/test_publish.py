"""Posting, tried against small strict copies of Zernio, Facebook and YouTube on this computer.

The copies refuse what the real ones refuse: unknown fields, missing keys, wrong headers, bad times.
The main question of this file: whatever breaks, and wherever, is there never more than one post?
"""

import asyncio
import base64
import hashlib
import html
import json
import logging
import os
import random
import re
import socket
import sys
import threading
import types
from datetime import UTC, datetime, timedelta, timezone
from email import message_from_bytes
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest
from PIL import Image

from postman import engine, publish, secrets, server
from postman.publish import Outgoing, PublishError, base, facebook, youtube, zernio
from postman.store import iso, parse_iso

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
        self.calls, self.plan, self.cut_upload_at = [], {}, None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def run(self):
                r = Request(self, self.command)
                try:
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
        self.server = HTTPServer(("127.0.0.1", 0), Handler)  # one after the other, also after somebody hung up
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
                  "expressConsentGiven videoMadeWithAi videoCoverTimestampMs thumbnailUrl",
        "instagram": "contentType shareToFeed isAiGenerated thumbOffset thumbnailUrl",
        "youtube": "title visibility madeForKids containsSyntheticMedia categoryId tags thumbnailUrl",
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
        self.no_covers = None  # the answer to every post that has one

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
            up = self.uploads[r.path.split("/")[2]]
            assert r.method == "PUT" and r.headers["content-type"] == up["kind"]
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
                assert key and (body["filename"], body["contentType"]) in (("reel.mp4", "video/mp4"), ("cover.jpg", "image/jpeg"))
                return self.replay(key, body, lambda: self.new_upload(body))
            case "POST", "/media/uploads/ID/complete":
                assert r.left == 0
                if not self.uploads[id].get("sha"):
                    return self.error(404, "media_not_found")
                self.uploads[id]["done"] = True
                return 200, {"id": id, "url": self.uploads[id]["url"], "status": "completed"}
            case "GET", "/posts":
                only(r.query, "limit cursor externalId includeHidden status accountId")
                assert int(r.query.get("limit", 50)) <= 100
                if "status" in r.query:  # one a page, so paging is really used
                    found = [p for p in self.posts.values() if (p["status"], p["account"]) == (r.query["status"], r.query["accountId"])]
                    at = int(r.query.get("cursor", 0))
                    return 200, {"data": [self.show(p) for p in found[at:at + 1]], "pagination": {
                        "hasMore": at + 1 < len(found), "nextCursor": str(at + 1) if at + 1 < len(found) else None}}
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
                if "platforms" in body:  # not a part of it: what is left out is gone
                    (to,), (old,) = body["platforms"], post["body"]["platforms"]
                    assert (to["platform"], to["accountId"]) == (old["platform"], old["accountId"])
                    self.check_options(to)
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
        self.uploads[id] = {"size": body["size"], "at": base.now(), "kind": body["contentType"],
                            "url": f"https://media.zernio.example/temp/{id}.{body['filename'][-3:]}"}
        return 201, {"id": id, "uploadUrl": f"{self.url}/storage/{id}?signature=s3cr3t", "url": self.uploads[id]["url"],
                     "expiresIn": 3600}

    def check_media(self, items):
        assert len(items) == 1 and items[0].keys() - {"thumbnail"} == {"type", "url"} and items[0]["type"] == "video"
        if "thumbnail" in items[0]:
            self.uploaded(items[0]["thumbnail"], "image/jpeg")
        return self.uploaded(items[0]["url"], "video/mp4")

    def uploaded(self, url, kind):
        up = next(u for u in self.uploads.values() if u["url"] == url)
        assert up.get("done"), "the upload was never confirmed"
        assert up["kind"] == kind
        return up["sha"]

    def check_options(self, to):
        options = to.get("platformOptions", {})
        only(options, self.OPTIONS[to["platform"]])
        if "thumbnailUrl" in options:
            self.uploaded(options["thumbnailUrl"], "image/jpeg")
        assert all(type(options[k]) is int and options[k] >= 0 for k in zernio.MOMENT.values() if k in options)
        assert "tags" not in options or (options["tags"] and all(isinstance(x, str) for x in options["tags"]))
        if to["platform"] == "tiktok":
            assert options["contentPreviewConfirmed"] is True and options["expressConsentGiven"] is True
            assert options["privacyLevel"] in [p["value"] for p in self.tiktok["privacyLevels"]]
            assert options["commercialContentType"] in ("none", "brand_organic", "brand_content")
            assert all(isinstance(options[k], bool) for k in ("allowComment", "allowDuet", "allowStitch"))

    def cover(self, post):
        """What the post in here has for a cover: the picture that was uploaded, a moment in ms, or None."""
        options, (media,) = post["body"]["platforms"][0].get("platformOptions", {}), post["body"]["mediaItems"]
        url = options.get("thumbnailUrl") or media.get("thumbnail")
        if url:
            return next(u["sha"] for u in self.uploads.values() if u["url"] == url)
        return next((options[k] for k in zernio.MOMENT.values() if k in options), None)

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
        self.check_options(to)
        if self.no_covers and self.cover({"body": body}) is not None:
            return self.no_covers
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
        media, options = dict(p["body"]["mediaItems"][0]), dict(to.get("platformOptions", {}))
        if self.keep_media:
            media["url"] = "https://media.zernio.example/kept/1.mp4"
        leg = {"id": "leg", "platform": to["platform"], "accountId": p["account"], "scheduledFor": at,
               "status": {"scheduled": "pending", "publishing": "processing"}.get(p["status"], p["status"]),
               "platformPostUrl": "https://platform.example/1" if p["status"] == "published" else None,
               "error": p.get("error"), "platformOptions": options, **p.get("leg", {})}
        return {"id": p["id"], "status": p["status"], "externalId": p["externalId"], "scheduledFor": at,
                "mediaItems": [{"id": "m", "thumbnail": None, **media}], "platforms": [leg]}


# --- Facebook ----------------------------------------------------------------------------------


class FakeFacebook(Fake):
    def __init__(self):
        super().__init__()
        self.videos, self.n, self.delay, self.no_covers = {}, 1000, 0, None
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
        body = r.json() if r.method == "POST" and parts[2:] != ["thumbnails"] else {}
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
        if parts[2:] == ["thumbnails"]:
            form = message_from_bytes(b"Content-Type: " + r.headers["content-type"].encode() + b"\n\n" + r.read())
            fields = {x.get_param("name", header="content-disposition"): x for x in form.get_payload()}
            assert fields.keys() == {"is_preferred", "source"} and fields["is_preferred"].get_payload(decode=True) == b"true"
            assert fields["source"].get_filename() and fields["source"].get_content_type() == "image/jpeg"
            assert v.get("state"), "a cover before the Reel is there"
            if self.no_covers:
                return self.no_covers
            v["covers"] = v.get("covers", 0) + 1
            v["cover"] = hashlib.sha256(fields["source"].get_payload(decode=True)).hexdigest()
            return 200, {"success": True}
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
        self.no_channel = False  # the person picked their email, and the channel is on a Brand Account
        self.no_covers, self.still_working = None, False  # the answer to every cover; not done with the videos yet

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
        if r.path == "/upload/thumbnails/set":
            assert r.method == "POST" and r.query.keys() == {"videoId", "uploadType"} and r.query["uploadType"] == "media"
            assert r.headers["content-type"] == "image/jpeg"
            picture, v = r.read(), self.videos.get(r.query["videoId"])
            if not v:
                return self.error(404, "videoNotFound")
            if self.no_covers:
                return self.no_covers
            assert v["upload"] == "processed", "for a Short this is too early"
            v["covers"], v["cover"] = v.get("covers", 0) + 1, hashlib.sha256(picture).hexdigest()
            return 200, {"kind": "youtube#thumbnailSetResponse", "items": [{}]}
        if r.path == "/upload":
            return self.open(r) if r.method == "POST" else self.receive(r)
        route = f"{r.method} {r.path}"
        if route == "GET /api/channels":
            assert r.query["mine"] == "true"
            if self.no_channel:
                return 200, {"pageInfo": {"totalResults": 0}}
            return 200, {"items": [{"id": "UC1", "snippet": {"title": "Nova"}, "contentDetails": {
                "relatedPlaylists": {"uploads": "UU1"}}}]}
        if route == "GET /api/playlistItems":
            assert r.query["playlistId"] == "UU1"
            return 200, {"items": [{"contentDetails": {"videoId": v}} for v in self.videos]}
        if route == "GET /api/videos":
            only(r.query, "part id")
            assert set(r.query["part"].split(",")) <= {"snippet", "status", "fileDetails", "processingDetails"}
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
        only(body["snippet"], "title description categoryId tags")
        if not 0 < len(body["snippet"]["title"]) <= 100 or set("<>") & set(body["snippet"]["title"]):
            return self.error(400, "invalidTitle")
        assert not set("<>") & set(body["snippet"]["description"]) and body["snippet"]["categoryId"] == "10"
        tags = body["snippet"].get("tags", ["x"])
        if not tags or len(",".join(f'"{x}"' if " " in x else x for x in tags)) > 500 or set("<>") & set("".join(tags)):
            return self.error(400, "invalidTags")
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
                "processingDetails": {"processingStatus": "processing" if self.still_working or v["upload"] == "uploaded"
                                      else "succeeded"},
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
        self.saved, self.options = {}, TIKTOK if platform == "tiktok" else {}

    def out(self, when=None, save=None, **changes):
        def keep(state):
            self.saved = json.loads(json.dumps(state))  # it goes into a database, so it must survive that

        return Outgoing(**{"platform": self.platform, "video_path": self.video, "title": "Night drive",
                           "caption": "Night drive\n\n#dnb", "when": when, "idem_key": "post-1",
                           "options": self.options, "resume": dict(self.saved),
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
    assert w.publisher.check() == {"ok": True, "name": "Nova", "detail": "Connected", "account": "UC1"}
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
    (403, "account_not_enabled_for_posting", {}, "Press Connect again"),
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
    assert bool(e.value.url) == (status == 402 or code == "account_parked")  # what the person can put right over there
    assert e.value.reconnect == ("Press Connect" in e.value.message)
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
    ("youtube", "POST /upload", (401, {"error": {"errors": [{"reason": "youtubeSignupRequired"}]}}), "without a YouTube channel"),
    ("youtube", "POST /upload", (400, {"error": {"errors": [{"reason": "invalidPublishAt"}]}}), "time"),
    ("youtube", "POST /upload", (400, {"error": {"errors": [{"reason": "invalidTags"}]}}), "tags"),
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
    ({"privacy": ""}, "who can see it"), ({"previewed": False}, "watch the video"), ({"consent": None}, "tick the box"),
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


# --- the cover of the post, and tags -----------------------------------------------------------


@pytest.fixture
def cover(tmp_path):
    path = tmp_path / "cover.jpg"
    Image.effect_noise((270, 480), 90).convert("RGB").save(path, quality=90)
    return path


@pytest.fixture
def covered(world, cover):
    """Like world(), and every post has this cover, and tags."""
    def make(platform, route="direct", kind="picture", **more):
        w = world(platform, routes={platform: route})
        w.options = {**w.options, "duration": 11.0, "tags": ["Nova", "Night Bus"],
                     "cover": {"kind": kind, "path": str(cover), "ms": None, **more}}
        w.sha = hashlib.sha256(cover.read_bytes()).hexdigest()
        return w

    return make


ways = pytest.mark.parametrize(("platform", "route"), [
    ("instagram", "zernio"), ("tiktok", "zernio"), ("youtube", "direct"), ("facebook", "direct"), ("youtube", "zernio"),
    ("facebook", "zernio")])
own_ways = pytest.mark.parametrize("platform", ["youtube", "facebook"])


def cover_there(w):
    (post,) = w.fake.live()
    return w.fake.cover(post) if isinstance(w.fake, FakeZernio) else post.get("cover")


def finish_there(w):
    """The platform is done with the video. What was for now is out."""
    for v in w.fake.live():
        if isinstance(w.fake, FakeYouTube):
            v["upload"] = "processed"
        elif isinstance(w.fake, FakeZernio) and "publishNow" in v["body"]:
            v["status"] = "published"


def break_covers(monkeypatch, trouble):
    """Only the requests that carry the cover picture go wrong, all of them."""
    real = base.call

    def call(method, url, **kw):
        if "image/jpeg" in f"{kw.get('headers')} {kw.get('files')}":
            if isinstance(trouble, Exception):
                raise trouble
            return base.Reply(trouble[0], httpx.Headers(), trouble[1])
        return real(method, url, **kw)

    monkeypatch.setattr(base, "call", call)
    return lambda: monkeypatch.setattr(base, "call", real)


@ways
@pytest.mark.parametrize("planned", [False, True])
def test_a_picture_as_the_cover(covered, platform, route, planned):
    w = covered(platform, route)
    first = w.send(w.later() if planned else None)
    json.dumps(first.extra)
    if (platform, route) == ("youtube", "direct"):  # too early, and nobody is kept waiting for it
        assert cover_there(w) is None and first.extra["cover_waits"] is True
        assert first.state == ("scheduled" if planned else "processing")
    else:
        assert cover_there(w) == w.sha and first.extra["cover_waits"] is False
    finish_there(w)
    second = w.publisher.status(first.remote_id, first.extra)
    assert cover_there(w) == w.sha
    assert (second.state, second.detail, second.extra["cover_waits"]) == ("scheduled" if planned else "posted", "", False)
    third = w.publisher.status(first.remote_id, second.extra)
    assert third.extra["cover_waits"] is False and w.fake.live()[0].get("covers", 1) == 1, "once is enough"
    assert_one(w, datetime.fromisoformat(first.extra["scheduled_for"]) if planned else None)


@pytest.mark.parametrize(("platform", "name"), [("tiktok", "videoCoverTimestampMs"), ("instagram", "thumbOffset")])
def test_a_moment_of_the_video_as_the_cover(covered, platform, name):
    for ms, there in ((0, 0), (7233.3, 7233), (99999, 10900)):
        w = covered(platform, "zernio", "frame", ms=ms)
        w.send()
        assert cover_there(w) == there and type(there) is int
        assert w.fake.live()[0]["body"]["platforms"][0]["platformOptions"][name] == there
        assert len(w.fake.uploads) == 1, "only the video"
    w = covered(platform, "zernio", "frame")  # no moment came along: then the picture of it
    w.send()
    assert cover_there(w) == w.sha


@pytest.mark.parametrize("route", ["direct", "zernio"])
@own_ways
def test_a_moment_goes_as_a_picture_where_there_is_no_other_way(covered, platform, route):
    w = covered(platform, route, "frame", ms=7000)
    result = w.send()
    finish_there(w)
    w.publisher.status(result.remote_id, result.extra)
    assert cover_there(w) == w.sha


@ways
@pytest.mark.parametrize("moment", ["before", "after"])
def test_power_cut_at_every_call_with_a_cover(covered, monkeypatch, platform, route, moment):
    w, when = covered(platform, route), None
    real_wipe = w.fake.wipe

    def check():  # the post of the round before has its cover, or gets it now
        if w.fake.live():
            (post,), extra = w.fake.live(), w.last.extra
            finish_there(w)
            assert w.publisher.status(post["id"], extra).state == "posted" and cover_there(w) == w.sha
        real_wipe()

    def broken(real, now, *a, **kw):
        if now and moment == "before":
            raise Crash
        r = real(*a, **kw)
        if now:
            raise Crash
        return r

    real_send = w.publisher.send

    def send(o):
        w.last = real_send(o)
        return w.last

    monkeypatch.setattr(w.publisher, "send", send)
    monkeypatch.setattr(w.fake, "wipe", check)
    assert every_break(monkeypatch, w, when, broken) >= (5 if route == "zernio" else 3)
    check()


@ways
def test_stopped_at_every_save_with_a_cover(covered, platform, route):
    test_stopped_at_every_save(lambda _: covered(platform, route), platform, True)


@own_ways
@pytest.mark.parametrize("moment", ["before", "after"])
def test_power_cut_while_the_cover_goes_up(covered, monkeypatch, platform, moment):
    """What the look found out is lost with it, so the next one does it all again."""
    w, real, n = covered(platform), base.call, 0
    w.fake.delay = 99  # Facebook is not done yet either
    result = w.send(w.later())
    assert result.extra["cover_waits"] and cover_there(w) is None
    w.fake.delay = 0
    finish_there(w)
    while True:
        count = iter(range(10**6))

        def call(*a, _n=n, **kw):
            now = next(count) == _n  # noqa: B023
            if now and moment == "before":
                raise Crash
            answer = real(*a, **kw)
            if now:
                raise Crash
            return answer

        monkeypatch.setattr(base, "call", call)
        try:
            now = w.publisher.status(result.remote_id, result.extra)
            break
        except Crash:
            n += 1
    assert n >= 2 and now.state == "scheduled" and not now.extra["cover_waits"]
    assert cover_there(w) == w.sha and len(w.fake.live()) == 1


TROUBLE = [base.Lost(False), base.Lost(True), (503, {}), (400, {"error": {"code": 100, "errors": [{"reason": "invalidImage"}]}}),
           (403, {"error": {"code": 200, "errors": [{"reason": "forbidden"}]}}),
           (429, {"error": {"code": 4, "errors": [{"reason": "uploadRateLimitExceeded"}]}}), (200, {"success": False})]


@ways
@pytest.mark.parametrize("trouble", TROUBLE[:-1], ids=str)
def test_the_post_goes_out_without_its_cover(covered, monkeypatch, platform, route, trouble):
    w = covered(platform, route)
    heal = break_covers(monkeypatch, trouble)
    result = w.send()
    assert_one(w, None)
    finish_there(w)
    result = w.publisher.status(result.remote_id, result.extra)
    assert result.state == "posted" and result.extra["cover_waits"] is False
    account = trouble == TROUBLE[4] and route == "direct"  # not about this one post, so the app says it once
    said = result.extra["no_covers"] if account else result.detail
    assert "cover picture" in said and base.NAMES[platform] in said and bool(result.detail) is not account
    assert not any(result.extra[x] for x in ("needs_reconnect", "attention", "unconfirmed", "broken"))
    heal()
    calls = len(w.fake.calls)
    assert w.publisher.status(result.remote_id, result.extra).detail == result.detail, "still says so at the next look"
    assert cover_there(w) is None and len(w.fake.calls) == calls + 1, "a finished post is left alone"


@own_ways
@pytest.mark.parametrize("trouble", TROUBLE, ids=str)
def test_a_planned_post_gets_its_cover_later(covered, monkeypatch, platform, trouble):
    w = covered(platform)
    heal = break_covers(monkeypatch, trouble)
    result = w.send(w.later(days=5))
    finish_there(w)
    result = w.publisher.status(result.remote_id, result.extra)
    never = platform == "youtube" and trouble == TROUBLE[3]  # it does not like this picture, and never will
    if platform == "youtube" and trouble == TROUBLE[-1]:  # there a yes is a yes
        return
    if trouble == TROUBLE[4]:  # about the account, so it is for the app to say once
        assert not result.detail
        assert ("youtube.com/verify" if platform == "youtube" else "on your Page") in result.extra["no_covers"]
    elif trouble != TROUBLE[3]:
        assert not result.detail and not result.extra["no_covers"], "nothing is lost yet"
    long = trouble in TROUBLE[3:6]
    assert result.state == "scheduled" and result.extra["cover_waits"] is not long
    calls = len(w.fake.calls)
    result = w.publisher.status(result.remote_id, result.extra)
    assert len(w.fake.calls) == calls + 1, "not again every few minutes"
    heal()
    w.clock.ahead += timedelta(hours=12) if long else timedelta(minutes=15)
    result = w.publisher.status(result.remote_id, result.extra)
    assert cover_there(w) == (None if never else w.sha)
    assert ("did not take the cover" in result.detail) is never and result.extra["cover_waits"] is False
    assert not result.extra["no_covers"]


def test_the_last_chance_for_a_cover(covered):
    """It ran into the limit of the day, and the video is out before the next try."""
    w = covered("youtube")
    result = w.send(w.later(hours=5))
    finish_there(w)
    w.fake.no_covers = w.fake.error(429, "uploadRateLimitExceeded")
    result = w.publisher.status(result.remote_id, result.extra)
    w.fake.no_covers = None
    w.clock.ahead += timedelta(hours=5, minutes=1)
    result = w.publisher.status(result.remote_id, result.extra)
    assert (result.state, result.detail, cover_there(w)) == ("posted", "", w.sha)


def test_youtube_is_not_done_with_the_short_yet(covered):
    w = covered("youtube")
    result = w.send(w.later())
    finish_there(w)
    w.fake.still_working = True
    result = w.publisher.status(result.remote_id, result.extra)
    assert cover_there(w) is None and result.extra["cover_waits"] and not result.detail
    w.fake.still_working = False
    w.clock.ahead += timedelta(minutes=15)
    w.publisher.status(result.remote_id, result.extra)
    assert cover_there(w) == w.sha


@ways
@pytest.mark.parametrize("damage", ["gone", "empty", "half", "png", "no path"])
def test_a_broken_cover_stays_here(covered, cover, platform, route, damage):
    w = covered(platform, route)
    data = cover.read_bytes()
    if damage == "gone":
        cover.unlink()
    elif damage == "no path":
        w.options["cover"] = {"kind": "art", "path": None}
    elif damage == "png":
        Image.new("RGB", (9, 16)).save(cover, "PNG")
    else:
        cover.write_bytes(data[:len(data) // 2] if damage == "half" else b"")
    result = w.send()
    finish_there(w)
    result = w.publisher.status(result.remote_id, result.extra)
    assert result.state == "posted" and cover_there(w) is None
    assert_one(w, None)
    assert "image/jpeg" not in str(getattr(w.fake, "uploads", ""))
    assert "gone or damaged" in result.detail or (damage == "no path" and route == "direct")


@pytest.mark.parametrize("platform", ["instagram", "tiktok", "youtube", "facebook"])
@pytest.mark.parametrize("message", ["Invalid thumbnail", "Can't open https://media.zernio.example/temp/file_2.jpg", "Bad cover.",
                                     "The image is too large.", ""])
def test_zernio_refuses_a_post_for_its_cover(covered, platform, message):
    """Whatever it calls it: a post that does not go out is worse than one without its cover."""
    w = covered(platform, "zernio")
    w.fake.no_covers = (400, {"error": {"code": "invalid_request", "message": message}})
    result = w.send(w.later())
    assert_one(w, datetime.fromisoformat(result.extra["scheduled_for"]))
    assert result.state == "scheduled" and cover_there(w) is None and "did not take the cover" in result.detail
    assert w.publisher.status(result.remote_id, result.extra).detail == result.detail
    w.saved = {}
    w.fake.wipe()
    w.fake.no_covers = None
    w.fake.plan = {"POST /v2/posts": [(400, {"error": {"code": "invalid_request", "message": "The caption is too long."}})] * 2}
    with pytest.raises(PublishError, match="caption is too long"):  # that one has nothing to do with it
        w.send(w.later())
    assert not w.fake.plan and not w.fake.live()
    result = w.send(w.later())  # Try again starts with the cover again
    assert not result.detail and cover_there(w) == w.sha


def test_a_moment_that_is_refused(covered):
    w = covered("instagram", "zernio", "frame", ms=5000)
    w.fake.no_covers = (400, {"error": {"code": "invalid_request", "message": "bad value", "param": "thumbOffset"}})
    assert "did not take the cover" in w.send().detail
    assert_one(w, None)


@pytest.mark.parametrize("moment", ["before", "after"])
@pytest.mark.parametrize("kind", ["picture", "frame"])
def test_power_cut_while_zernio_refuses_the_cover(covered, monkeypatch, moment, kind):
    """The second request is the one without it. After a crash that very one has to be repeated, not the first."""
    w = covered("tiktok", "zernio", kind, ms=5000)
    keys = set()
    w.fake.no_covers = (400, {"error": {"code": "invalid_request", "message": "Invalid thumbnail"}})
    real_replay = w.fake.replay

    def replay(key, body, make):
        if "content" in body and w.fake.cover({"body": body}) is None:
            keys.add(key)
        return real_replay(key, body, make)

    def wipe():
        assert len(keys) <= 1, "that could have been two posts"
        keys.clear()
        real_wipe()

    def broken(real, now, *a, **kw):
        if now and moment == "before":
            raise Crash
        r = real(*a, **kw)
        if now:
            raise Crash
        return r

    real_wipe = w.fake.wipe
    monkeypatch.setattr(w.fake, "replay", replay)
    monkeypatch.setattr(w.fake, "wipe", wipe)
    assert every_break(monkeypatch, w, None, broken) >= 5
    assert cover_there(w) is None


def test_a_cover_that_was_lost_stays_out_of_a_post_that_may_be_there(covered, monkeypatch):
    """The answer to the post got lost. With the cover in it, the next try would be another post for Zernio."""
    w = covered("instagram", "zernio")
    heal = break_covers(monkeypatch, base.Lost(False))
    w.fake.plan = {"POST /v2/posts": ["before"] * 5}
    with pytest.raises(PublishError) as e:
        w.send()
    assert e.value.maybe_sent
    heal()
    key = w.saved["key"]
    result = w.send()
    assert_one(w, None)
    assert key and key in w.fake.replays, "the same request again"
    assert cover_there(w) is None and "did not get to Instagram" in result.detail


@pytest.mark.parametrize("kind", ["picture", "frame"])
def test_a_post_that_failed_for_its_cover(covered, kind):
    """It was taken, and only at its time Instagram did not want the picture. Try again must not run into that for ever."""
    w = covered("instagram", "zernio", kind, ms=5000)
    first = w.send()
    (post,) = w.fake.live()
    post |= {"status": "failed", "error": {"category": "user_content", "message": "The cover image could not be used."}}
    assert w.publisher.status(first.remote_id, first.extra).state == "failed"
    result = w.send()
    assert result.state == "posted" and cover_there(w) is None and "did not take the cover" in result.detail
    assert_one(w, None)
    post |= {"status": "failed", "error": {"category": "platform_error", "message": "oops"}}
    assert w.send().state == "posted"


@pytest.mark.parametrize("platform", ["youtube", "instagram"])
def test_a_moved_post_keeps_its_cover_and_tags(covered, platform):
    w = covered(platform)
    result = w.send(w.later())
    if platform == "youtube":  # moved before the cover is there: it still comes
        result = w.publisher.move(result.remote_id, result.extra, w.later(days=4))
        assert result.extra["cover_waits"]
    finish_there(w)
    result = w.publisher.status(result.remote_id, result.extra)
    calls = len(w.fake.calls)
    result = w.publisher.move(result.remote_id, result.extra, w.later(days=5))
    assert result.state == "scheduled" and cover_there(w) == w.sha and len(w.fake.calls) == calls + 2
    if platform == "youtube":
        assert w.fake.live()[0]["body"]["snippet"]["tags"] == ["Nova", "Night Bus"]


@own_ways
def test_no_cover_for_a_post_that_is_taken_back(covered, platform):
    w = covered(platform)
    w.fake.delay = 99
    result = w.send(w.later())
    w.fake.delay = 0
    finish_there(w)
    assert w.send(w.later(), cancelled=True).remote_id == result.remote_id
    w.publisher.cancel(result.remote_id, result.extra)
    assert not w.fake.live() and not [x for x in w.fake.calls if "thumbnails" in x]


@pytest.mark.parametrize("platform", ["instagram", "tiktok", "youtube", "facebook"])
def test_the_cover_is_uploaded_again_with_the_video(covered, cover, platform):
    w = covered(platform, "zernio")
    result = w.send(w.later(days=20))
    (post,) = w.fake.live()
    old = json.loads(json.dumps(post["body"]))
    w.fake.keep_media = True  # the video is safe, its cover still sits in the storage that is emptied
    assert w.publisher.status(result.remote_id, result.extra).extra["media_kept"] is False
    w.clock.ahead += timedelta(days=5)
    result = w.publisher.refresh_media(result.remote_id, json.loads(json.dumps(result.extra)), w.video)
    new = post["body"]
    files = re.compile(r"/temp/file_\d+")
    before, after = (files.findall(json.dumps(x)) for x in (old, new))
    assert cover_there(w) == w.sha and len(before) == len(after) == 2
    assert not set(before) & set(after), "the old copies may be gone tomorrow"
    assert files.sub("", json.dumps(new, sort_keys=True)) == files.sub("", json.dumps(old, sort_keys=True)), "nothing else changed"
    # And when the picture is gone here: better none than one that will be missing.
    cover.unlink()
    w.clock.ahead += timedelta(days=5)
    result = w.publisher.refresh_media(result.remote_id, result.extra, w.video)
    assert cover_there(w) is None and "gone or damaged" in result.detail and result.extra["media_kept"] is True
    assert_one(w, datetime.fromisoformat(result.extra["scheduled_for"]))


def test_a_late_try_again_takes_a_fresh_cover_along(covered):
    w = covered("instagram", "zernio")
    w.send()
    (post,) = w.fake.live()
    old = post["body"]["platforms"][0]["platformOptions"]["thumbnailUrl"]
    post |= {"status": "failed", "error": {"category": "platform_error", "message": "oops"}}
    w.clock.ahead += timedelta(days=2)
    assert w.send().state == "posted" and cover_there(w) == w.sha
    assert post["body"]["platforms"][0]["platformOptions"]["thumbnailUrl"] != old


def test_only_the_video_when_zernio_does_not_want_both(covered):
    w = covered("tiktok")
    result = w.send(w.later(days=20))
    old = w.fake.live()[0]["body"].copy()
    w.fake.plan = {"PATCH /v2/posts/ID": w.fake.error(400, "invalid_request")}
    result = w.publisher.refresh_media(result.remote_id, result.extra, w.video)
    body = w.fake.live()[0]["body"]
    assert body["mediaItems"] != old["mediaItems"] and body["platforms"] == old["platforms"]
    assert result.state == "scheduled" and result.extra["media_kept"] is False


def test_two_things_to_say_about_one_post(covered, cover):
    w = covered("tiktok")
    w.fake.tiktok["postingLimits"]["interactionSettings"]["comment"] = False
    cover.unlink()
    detail = w.send().detail
    assert "Turned off in your TikTok app" in detail and "cover picture is gone" in detail


@pytest.fixture
def covered_app(app, cover):
    """The real engine, and posts that are approved with this cover and these tags."""
    def approve(platform, video="v1", **ahead):
        post = app.approve(platform, video, **ahead)
        app.store.update("posts", post, options={**app.post(post)["options"], "tags": ["Nova"],
                                                 "cover": {"kind": "art", "path": str(cover), "ms": None}})
        return post

    app.approve_covered = approve
    app.sha = hashlib.sha256(cover.read_bytes()).hexdigest()
    return app


@pytest.mark.parametrize("ahead", [{"days": 0}, {"days": 2}], ids=str)
@everywhere
def test_the_app_brings_the_cover_along(covered_app, platform, ahead):
    app = covered_app
    post = app.approve_covered(platform, **ahead)
    app.send()
    if platform == "youtube":
        assert app.post(post)["extra"]["cover_waits"] is True
        app.reopen()  # the note about it is in the database, not in memory
    for x in app.live(platform):
        x["upload"] = "processed"
        if platform in ("instagram", "tiktok") and ahead == {"days": 0}:
            x["status"] = "published"
    app.look()
    app.look()
    there = [app.fakes[platform].cover(x) if platform in ("instagram", "tiktok") else x.get("cover") for x in app.live(platform)]
    now = app.post(post)
    assert there == [app.sha] and now["extra"]["cover_waits"] is False
    assert (now["status"], now["detail"] or "") == ("posted" if ahead == {"days": 0} else "scheduled", "")


@own_ways
def test_an_account_without_covers_is_told_once(covered_app, platform):
    """A YouTube channel without a phone number, or a Facebook login that may only post: every cover is refused. Thirty
    lines in the calendar about posts that are fine would look like thirty things that went wrong."""
    app, fake = covered_app, covered_app.fakes[platform]
    posts = [app.approve_covered(platform, days=0)]
    for n in range(2, 5):
        posts.append(app.approve_covered(platform, video=app.video(f"v{n}", n), days=n))
    fake.no_covers = fake.error(403, "forbidden") if platform == "youtube" else fake.error(200)
    app.send(5)
    for x in app.live(platform):
        x["upload"] = "processed"
    app.look()
    assert [(app.post(p)["status"], app.post(p)["detail"] or "") for p in posts] == [("posted", "")] + [("scheduled", "")] * 3
    (said,) = [a for a in app.engine.state()["alerts"] if a["level"] == "info" and "cover" in a["text"]]
    assert "Your videos go out fine without them" in said["text"] and len(app.engine.state()["alerts"]) == 1
    fake.no_covers = None  # it is allowed now, and the ones that still wait get theirs
    app.clock.ahead += timedelta(hours=13)
    app.look()
    assert [x.get("cover") for x in app.live(platform)] == [None] + [app.sha] * 3
    app.clock.ahead += timedelta(hours=12)
    assert not app.alerts(), "what is out for a day is old news"


def test_a_missing_cover_does_not_hide_a_post_that_could_not_be_cancelled(covered_app):
    app = covered_app
    post = app.approve_covered("youtube")
    app.send()
    app.live("youtube")[0]["upload"] = "processed"
    app.fakes["youtube"].no_covers = app.fakes["youtube"].error(403, "forbidden")
    app.look()
    assert "youtube.com/verify" in app.post(post)["extra"]["no_covers"]
    app.store.update("posts", post, extra={**app.post(post)["extra"], "not_cancelled": "This could not be taken back."})
    app.look()
    assert app.post(post)["detail"] == "This could not be taken back."


@pytest.mark.parametrize("route", ["direct", "zernio"])
def test_tags_only_go_to_youtube(world, route):
    for platform in base.PLATFORMS if route == "zernio" else ("youtube", "facebook"):
        w = world(platform, routes={platform: route})
        w.options = {**w.options, "tags": ["Nova", "Night Bus", "nova", " night  bus ", "<dnb>", "#Neuro", "C# minor", "#", "", "x" * 101]}
        w.send()
        there = json.dumps(w.fake.sessions["1"]["body"] if route == "direct" and platform == "youtube" else
                           w.fake.live()[0], default=str)
        assert ('"tags": ["Nova", "Night Bus", "dnb", "Neuro", "C# minor"]' in there) == (platform == "youtube")
        assert ("Night Bus" in there) == (platform == "youtube")


@pytest.mark.parametrize("route", ["direct", "zernio"])
def test_too_many_tags(world, route):
    """YouTube refuses the video for one character too many, counted its way."""
    w = world("youtube", routes={"youtube": route})
    w.options = {"tags": [f"two words {n:03}" for n in range(99)]}
    w.send()
    post = w.fake.live()[0]["body"]
    tags = post["snippet"]["tags"] if route == "direct" else post["platforms"][0]["platformOptions"]["tags"]
    assert tags == w.options["tags"][:31] and len(",".join(f'"{x}"' for x in tags)) == 495
    assert base.tag_list([c * 100 for c in "abcde"] + ["fits"]) == [c * 100 for c in "abcd"] + ["fits"]


@pytest.mark.parametrize("nothing", [{}, {"tags": [], "cover": None}, {"tags": None, "cover": {}}, {"tags": "x", "cover": "x"}])
@everywhere
def test_a_post_from_before_carries_on(world, platform, nothing):
    """Approved with 1.0 and half sent: the same request as then, or it would be a new one."""
    w = world(platform)
    w.send()
    old, w.saved = json.dumps(w.fake.live()[0], default=str), {}
    w.fake.wipe()
    w.options = {**w.options, **nothing}
    result = w.send()
    new = json.dumps(w.fake.live()[0], default=str)
    keep = re.compile(r'"(id|made|url|externalId|publish_time)": "[^"]*"')
    assert keep.sub("", new).replace("file_3", "file_1") == keep.sub("", old)
    assert result.extra["cover_waits"] is False and not result.detail


# --- connecting --------------------------------------------------------------------------------


def test_zernio_accounts(world):
    w = world("instagram")
    z = zernio.Zernio()
    assert [(a["platform"], a["name"]) for a in z.accounts()] == [(p, "@nova") for p in base.PLATFORMS]
    assert w.publisher.check() == {"ok": True, "name": "@nova", "detail": "Connected through Zernio", "account": "acc_0"}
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
    assert facebook.choose_page("555000111") == {"ok": True, "name": "Nova Beats", "detail": "Connected",
                                                 "account": "555000111"}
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
    assert set(asked["prompt"].split()) == {"select_account", "consent"}  # so a wrong pick can be put right
    assert asked["code_challenge_method"] == "S256" and asked["redirect_uri"] == BACK
    fake.code = ("4/code", asked["code_challenge"], BACK)
    answer = {"code": "4/code", "state": asked["state"], "scope": youtube.SCOPE}
    with pytest.raises(PublishError):
        youtube.finish({**answer, "state": "guess"})
    assert youtube.finish(answer) == {"ok": True, "name": "Nova", "detail": "Connected", "account": "UC1"}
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
    state = dict(parse_qsl(urlsplit(youtube.begin(BACK)).query))["state"]
    fake.plan = {"POST /token": (400, {"error": "invalid_grant"})}  # Google waited too long for us. Nobody was signed out
    with pytest.raises(PublishError, match="Google did not accept the sign-in. Press Connect next to YouTube again."):
        youtube.finish({"code": "4/late", "state": state})
    assert secrets.get("youtube_token") is None
    with pytest.raises(ValueError):
        youtube.begin("https://example.com/callback")


def test_youtube_sign_in_without_a_channel(fakes):
    """The email was picked, or there is no channel. Making a new one is the last advice, never the first."""
    fake = fakes(FakeYouTube)
    secrets.delete("youtube_token")

    def sign_in():
        asked = dict(parse_qsl(urlsplit(youtube.begin(BACK)).query))
        fake.code = ("4/code", asked["code_challenge"], BACK)
        return youtube.finish({"code": "4/code", "state": asked["state"]})

    fake.no_channel = True
    said = sign_in()
    assert said == {"ok": False, "name": "", "detail": youtube.NO_CHANNEL}
    tips = ["pick your channel, not your email", "Access blocked", "Change the Google key", "youtube.com"]
    assert [t for t in sorted(tips, key=said["detail"].find) if t in said["detail"]] == tips
    assert len(said["detail"]) < 260 and not re.search(r"[\u2013\u2014]| - ", said["detail"])
    assert publish.get("youtube", {}).check()["detail"] == said["detail"]  # and it still says so tomorrow
    fake.no_channel = False
    assert sign_in()["name"] == "Nova"  # the useless login is not in the way


def test_youtube_is_off_in_the_new_project(world):
    """Mostly it was turned on in another project, so the first thing to look at is which one the page shows."""
    w = world("youtube")
    w.fake.plan = {"GET /api/channels": w.fake.error(403, "accessNotConfigured")}
    said = w.publisher.check()
    assert not said["ok"] and said["detail"] == youtube.API_OFF
    tips = ["not switched on", "check that it shows your new project at the top", "press Enable", "wait 2 minutes"]
    assert [t for t in sorted(tips, key=said["detail"].find) if t in said["detail"]] == tips


# --- words and secrets -------------------------------------------------------------------------


@pytest.mark.parametrize(("title", "caption", "want"), [
    ("", "First line <3\nsecond", "First line \u20393"), ("a" * 150, "", "a" * 100), ("word " * 40, "", ("word " * 20).strip())])
def test_youtube_title(world, title, caption, want):
    w = world("youtube")
    w.send(title=title, caption=caption)
    assert w.fake.live()[0]["body"]["snippet"]["title"] == want
    assert w.fake.live()[0]["body"]["snippet"]["description"] == caption.replace("<3", "\u20393")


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


# --- the app on top: cancel, move, try again, too late -----------------------------------------


class App:
    """The real engine, the real senders and the strict copies. The test turns the handle itself: send() and look()."""

    def __init__(self, fakes, clock, monkeypatch, folder):
        monkeypatch.setenv("HOME", str(folder))  # on a Mac, deleted files must not land in the real Trash
        monkeypatch.setenv("MRPOSTMAN_HOME", str(folder / "home"))
        z, self.clock, self.patch, self.real = fakes(FakeZernio), clock, monkeypatch, base.call
        self.fakes = {"instagram": z, "tiktok": z, "youtube": fakes(FakeYouTube), "facebook": fakes(FakeFacebook)}
        self.open()
        self.store.insert("songs", id="song", title="Night drive", artist="Nova", link="", hashtags=[], status="ready",
                          audio="song.wav", analysis={}, confirmed=True, created=iso(clock.now()))
        self.engine.check_connections()

    def open(self):
        self.engine = engine.Engine(tz=UTC, now=self.clock.now, rng=random.Random(1))
        self.store = self.engine.store
        self.engine._recover()

    def reopen(self):
        self.engine.store.close()
        self.online()
        self.patch.setattr(youtube, "_access", ("", "", 0.0))
        self.open()

    def video(self, id="v1", n=1, data=VIDEO):
        path = self.engine.paths.videos_dir() / f"{id}.mp4"
        path.write_bytes(data)
        self.store.insert("videos", id=id, song_id="song", batch_id="b", n=n, status="ready", hook=id, path=str(path),
                          captions={p: {"title": f"Night {id}", "caption": f"{id} {p}"} for p in base.PLATFORMS},
                          edited=[], rev=1, duration=11.0, plan={"hook": {"text": id}, "segments": []}, seed=1,
                          created=iso(self.clock.now()))
        return id

    def approve(self, platform, video="v1", **ahead):
        """In two days, unless it says otherwise. days=0: right now."""
        when = {"when": "now"}
        if ahead != {"days": 0}:
            at = self.clock.now() + timedelta(**(ahead or {"days": 2}))
            when = {"when": "schedule", "times": {video: f"{at:%Y-%m-%dT%H:%M}"}}
        made = self.engine.approve({"video_ids": [video], "platforms": [platform], "previewed": True, "consent": True,
                                    "tiktok": TIKTOK, **when})
        return made["posts"][0]["id"]

    def post(self, id):
        return self.store.get("posts", id)

    def send(self, times=1):
        for _ in range(times):
            self.engine._send()

    def look(self):
        self.engine._check_posts(True)

    def live(self, platform):
        return [x for x in self.fakes[platform].live() if platform not in ("instagram", "tiktok")
                or x["body"]["platforms"][0]["platform"] == platform]

    def alerts(self):
        return " ".join(a["text"] for a in self.engine.state()["alerts"])

    # trouble

    def offline(self):
        def dead(*a, **kw):
            raise base.Lost(False)

        self.patch.setattr(base, "call", dead)

    def online(self):
        self.patch.setattr(base, "call", self.real)

    def on_upload(self, act):
        """act() runs once, when the video starts to leave this computer."""
        def call(method, url, **kw):
            if kw.get("content") is not None:
                self.online()
                act()
            return self.real(method, url, **kw)

        self.patch.setattr(base, "call", call)

    def break_last_step(self, platform, moment):
        """Around the one request that makes the post: "before" it leaves, "after" it did its work over there but before
        the answer came, or "heard": the answer is written down too, and then the program is closed."""
        fake = self.fakes[platform]

        def call(method, url, **kw):
            last = {"youtube": kw.get("content") is not None, "facebook": "'finish'" in str(kw.get("json"))}.get(
                platform, (method, url[-6:]) == ("POST", "/posts"))
            if last and moment == "before":
                for _ in kw.get("content") or ():  # it got as far as the last piece
                    pass
                raise Crash
            if fake.live() and moment == "heard":  # Facebook waits another half minute here, and saves nothing more
                raise Crash
            answer = self.real(method, url, **kw)
            if last and moment == "after":
                raise Crash
            if fake.live() and platform != "facebook":
                self.engine._stop.set()
            return answer

        self.patch.setattr(base, "call", call)
        try:
            self.send()
        except Crash:
            pass
        assert len(self.live(platform)) == (moment != "before")

    def sign_out(self, platform, out=True):
        self.patch.setattr(youtube, "_access", ("", "", 0.0))
        if platform == "youtube":
            self.fakes[platform].refresh = set() if out else {REFRESH}
        elif platform == "facebook":
            self.fakes[platform].pages[0]["access_token"] = "EAAOTHER" if out else PAGE_TOKEN
        else:
            self.fakes[platform].keys = set() if out else {ZERNIO_KEY}


@pytest.fixture
def app(fakes, clock, monkeypatch, tmp_path):
    app = App(fakes, clock, monkeypatch, tmp_path)
    app.video()
    yield app
    app.online()
    app.store.close()


moments = pytest.mark.parametrize("moment", ["before", "after", "heard"])
STOPPED = "Cancelled before it went out."
LOST = lambda platform: {"youtube": engine.WEEKLY}.get(platform, "no longer connected")  # noqa: E731


@everywhere
@moments
def test_cancel_after_it_stopped_in_the_last_step(app, platform, moment):
    """"Cancelled" may only be said once somebody looked: otherwise the video is approved again and posted twice."""
    post = app.approve(platform)
    app.break_last_step(platform, moment)
    app.reopen()
    app.offline()
    assert app.engine.cancel_post(post)["cancelling"]
    app.send()
    assert app.post(post)["status"] == "approved" and "could not take this back yet" in app.post(post)["detail"]
    with pytest.raises(engine.Refused, match="already has a post"):
        app.approve(platform)
    app.online()
    app.clock.ahead += timedelta(minutes=1)
    app.send()
    assert (app.post(post)["status"], app.post(post)["detail"]) == ("cancelled", STOPPED)
    assert not app.live(platform)
    again = app.approve(platform)
    app.send()
    assert app.post(again)["status"] == "scheduled" and len(app.live(platform)) == 1


@everywhere
@moments
def test_it_carries_on_after_it_stopped_in_the_last_step(app, platform, moment):
    post = app.approve(platform)
    app.break_last_step(platform, moment)
    app.reopen()
    app.send()
    assert app.post(post)["status"] == "scheduled" and len(app.live(platform)) == 1


@pytest.mark.parametrize("trouble", ["offline", "signed out"])
@everywhere
@moments
def test_a_cancel_only_ends_with_an_answer(app, platform, moment, trouble):
    """However long nobody can look. It never becomes a question: "Send again" would post what was cancelled."""
    post = app.approve(platform)
    app.break_last_step(platform, moment)
    app.reopen()
    app.offline() if trouble == "offline" else app.sign_out(platform)
    app.engine.cancel_post(post)
    for _ in range(7):
        app.send()
        app.look()
        assert app.post(post)["status"] == "approved" and app.engine.state()["posts"][0]["cancelling"]
        assert f"“v1” is not cancelled on {base.NAMES[platform]} yet. I could not take this back" in app.alerts()
        assert "uploading" not in app.alerts() and (LOST(platform) in app.alerts()) == (trouble != "offline")
        app.clock.ahead += timedelta(minutes=31)
    app.online()
    app.sign_out(platform, False)
    app.send()
    assert app.post(post)["status"] == "cancelled" and not app.live(platform) and "not cancelled" not in app.alerts()


def test_disconnect_while_one_is_being_taken_back(app):
    """It says what helps. "Cancel that first" would be no way out: that was done already."""
    post = app.approve("youtube")
    app.break_last_step("youtube", "heard")
    app.reopen()
    app.sign_out("youtube")
    app.engine.cancel_post(post)
    app.send()
    with pytest.raises(engine.Refused, match="still have to take back 1 post for YouTube. Press Connect again"):
        app.engine.disconnect("youtube")
    app.sign_out("youtube", False)
    app.clock.ahead += timedelta(minutes=1)
    app.send()
    app.engine.disconnect("youtube")


def test_disconnect_with_posts_of_the_other_device(app):
    """The Mac and the phone share one account at Zernio, and disconnecting takes it away there, with all that waits on it."""
    fake = app.fakes["instagram"]
    app.approve("instagram"), app.approve("instagram", app.video("v2", 2, VIDEO + b"2"), days=3), app.approve("tiktok")
    app.send(3)
    assert len(app.live("instagram")) == 2
    for post in app.store.rows("posts", "platform = 'instagram'"):  # nothing here knows about them any more
        app.store.update("posts", post["id"], status="cancelled", remote_id=None)
    app.store.set_setting("_other", True)
    with pytest.raises(engine.Refused, match="^2 posts for Instagram that were not made here still have to go out. First cancel them on your phone, or"):
        app.engine.disconnect("instagram")
    assert len(app.live("instagram")) == 2 and app.engine.state()["connections"]["instagram"]["ok"]
    next(p for p in fake.live() if p in app.live("instagram"))["status"] = "published"
    with pytest.raises(engine.Refused, match="^1 post for Instagram that was not made here still has to go out. First cancel it"):
        app.engine.disconnect("instagram")
    app.live("instagram")[1]["status"] = "cancelled"
    app.engine.disconnect("instagram")
    assert not app.engine.state()["connections"]["instagram"]["ok"] and app.engine.state()["connections"]["tiktok"]["ok"]
    app.store.set_setting("_other", False)  # nobody took the logins along: it does not even ask
    app.engine.cancel_post(app.store.rows("posts", "platform = 'tiktok'")[0]["id"])
    app.send()
    before = len(fake.calls)
    app.engine.disconnect("tiktok")
    assert "GET /v2/posts" not in fake.calls[before:]


@pytest.mark.parametrize(("platform", "moment"), [
    (p, m) for p in base.PLATFORMS for m in ("after", "heard")
    if (p, m) != ("facebook", "heard")])  # Facebook had already said yes, so there is no question
def test_nobody_can_look_after_it_stopped(app, platform, moment):
    """Signed out, so nobody knows. It must ask, and the answer "Send again" must still not post it twice."""
    post = app.approve(platform)
    app.break_last_step(platform, moment)
    app.reopen()
    app.sign_out(platform)
    app.send()
    assert app.post(post)["status"] == "unsure"
    assert "may or may not be on" in app.alerts() and LOST(platform) in app.alerts()
    for act, on in ((app.engine.cancel_post, post), (app.approve, platform), (app.engine.delete_video, "v1")):
        with pytest.raises(engine.Refused):
            act(on)
    app.sign_out(platform, False)
    app.engine.resolve_post(post, {"posted": False})
    app.send()
    assert app.post(post)["status"] == "scheduled" and len(app.live(platform)) == 1


@pytest.mark.parametrize("planned", [True, False])
@everywhere
def test_offline_for_long_after_it_stopped(app, platform, planned):
    post = app.approve(platform, days=2 if planned else 0)
    app.break_last_step(platform, "heard")
    app.reopen()
    app.offline()
    for _ in range(5):
        app.send()
        app.clock.ahead += timedelta(minutes=31)
    if planned and platform != "facebook":
        # Nobody can see it there before its time, so until then the person is not asked.
        assert app.post(post)["status"] == "approved" and "1 video not uploaded yet. Couldn't reach" in app.alerts()
        app.clock.ahead += timedelta(days=2)
        app.send()
    # Facebook had already said yes, so that one only needs another look.
    assert app.post(post)["status"] == ("processing" if platform == "facebook" else "unsure")
    app.online()
    assert len(app.live(platform)) == 1


@pytest.mark.parametrize("minutes", [10, 300])
@pytest.mark.parametrize("platform", ["instagram", "youtube", "facebook"])
def test_trouble_at_the_last_step_of_planned_posts(app, platform, minutes):
    """Each of them turned into its own "Is it there?" at once. For a post of next week nobody can answer that, and both
    "It posted" and "Not there, leave it" would have thrown it away."""
    posts = [app.approve(platform, app.video(f"m{n}", n), days=n + 7) for n in range(3)]
    end = app.clock.now() + timedelta(minutes=minutes)

    def call(method, url, **kw):
        last = {"youtube": kw.get("content") is not None, "facebook": "'finish'" in str(kw.get("json"))}.get(
            platform, (method, url[-6:]) == ("POST", "/posts"))
        if last and app.clock.now() < end:
            for _ in kw.get("content") or ():
                pass
            return base.Reply(503, base.httpx.Headers(), {})
        return app.real(method, url, **kw)

    app.patch.setattr(base, "call", call)
    app.send(3)
    while app.clock.now() < end:
        assert {app.post(p)["status"] for p in posts} == {"approved"} and "may or may not be" not in app.alerts()
        app.clock.ahead += timedelta(minutes=31)
        said = app.alerts()
        app.send(3)
    if minutes > 60:
        assert re.search(r"3 videos not uploaded yet\. The connection to \w+ dropped at the moment of posting\. I will", said)
    app.clock.ahead += timedelta(hours=1)
    app.send(3)
    assert {app.post(p)["status"] for p in posts} == {"scheduled"} and len(app.live(platform)) == 3


@pytest.mark.parametrize("platform", ["instagram", "youtube", "facebook"])
def test_move_waits_for_the_answer(app, platform):
    post = app.approve(platform)
    app.break_last_step(platform, "heard")
    app.reopen()
    new = app.clock.now() + timedelta(days=4)
    with pytest.raises(engine.Refused, match="still finding out"):
        app.engine.move_post(post, {"when": new.isoformat()})
    app.send()
    app.engine.move_post(post, {"when": new.isoformat()})
    app.send()
    (there,) = app.live(platform)
    at = {"instagram": lambda: there["body"]["scheduledFor"], "youtube": lambda: there["body"]["status"]["publishAt"],
          "facebook": lambda: base.stamp(datetime.fromtimestamp(there["at"], UTC))}[platform]()
    assert at == base.stamp(new) and app.post(post)["status"] == "scheduled"


@everywhere
def test_delete_video_after_it_stopped(app, platform):
    post = app.approve(platform)
    app.break_last_step(platform, "heard")
    app.reopen()
    with pytest.raises(engine.Refused, match="Delete it again in a moment"):
        app.engine.delete_video("v1")
    assert app.engine.state()["posts"][0]["cancelling"]
    app.send()
    assert app.engine.delete_video("v1") == {"ok": True}
    assert app.post(post)["status"] == "cancelled" and not app.live(platform)


@pytest.mark.parametrize("early", [True, False])
def test_facebook_heard_the_last_step_but_does_not_show_it_yet(app, early):
    """No sign of it is no proof. A cancelled Reel is deleted, not called cancelled while it goes out."""
    app.fakes["facebook"].delay = 10**6
    post = app.approve("facebook")
    app.break_last_step("facebook", "after")
    app.reopen()

    def call(*a, **kw):
        app.online()
        app.engine.cancel_post(post)
        return app.real(*a, **kw)

    app.engine.cancel_post(post) if early else app.patch.setattr(base, "call", call)
    app.send()
    if not early:
        assert app.post(post)["status"] == "approved" and "could not take this back yet" in app.post(post)["detail"]
        app.clock.ahead += timedelta(minutes=3)
        app.send()
    assert app.post(post)["status"] == "cancelled" and not app.live("facebook")


@pytest.mark.parametrize(("platform", "plan"), [
    ("instagram", {"GET /v2/posts": (200, {"data": []}), "POST /v2/posts": (422, {"error": {"code": "x"}})}),
    ("facebook", {"GET /v27.0/ID": (200, {"status": {"video_status": "upload_complete"}})})])
def test_the_first_look_was_behind(app, platform, plan):
    """It says nothing is there, and then the platform refuses to make it a second time. So look once more."""
    post = app.approve(platform)
    app.break_last_step(platform, "after")
    app.clock.ahead += timedelta(minutes=2)
    app.reopen()
    app.fakes[platform].plan = plan
    app.send()
    assert app.post(post)["status"] == "scheduled" and len(app.live(platform)) == 1 and not app.fakes[platform].plan


@everywhere
def test_the_login_is_gone_after_it_stopped(app, platform):
    post = app.approve(platform)
    app.break_last_step(platform, "after")
    app.reopen()
    for name in ("zernio", "youtube_token", "facebook"):
        secrets.delete(name)
    app.send()
    assert app.post(post)["status"] == "unsure"


def test_the_question_after_another_page_was_chosen(app):
    """The new Page can't show the old one's Reels, and nobody approved it for the new one. So asking has to end."""
    post = app.approve("facebook")
    app.break_last_step("facebook", "after")
    app.reopen()
    secrets.set_json("facebook", {"page_id": "555000999", "name": "Other", "token": PAGE_TOKEN})
    app.send()
    assert app.post(post)["status"] == "unsure"
    app.engine.resolve_post(post, {"posted": False})
    app.send()
    assert app.post(post)["status"] == "failed" and "another Facebook account" in app.post(post)["detail"]
    assert app.engine.cancel_post(post)["status"] == "cancelled"


@pytest.mark.parametrize("platform", ["instagram", "youtube", "facebook"])
def test_the_right_login_is_back(app, platform):
    """Another one was connected for a while, and the post came due. "Send again" looks, instead of sending the person
    off to approve a video that is already out."""
    fake, post = app.fakes[platform], app.approve(platform)
    app.send()
    page, mine, kept = secrets.get_json("facebook"), fake.__dict__.get("accounts"), fake.__dict__.get("posts")
    if platform == "facebook":
        secrets.set_json("facebook", {"page_id": "555000999", "name": "Other", "token": PAGE_TOKEN})
    elif platform == "youtube":
        app.patch.setattr(youtube, "_my_channels", lambda: {"UC2"})
        fake.videos, kept = {}, fake.videos
    else:
        fake.posts, fake.accounts = {}, [fake.account("instagram", "acc_9")]
    app.clock.ahead += timedelta(days=2, minutes=20)
    app.look()
    assert app.post(post)["status"] == "unsure"
    if platform == "facebook":
        secrets.set_json("facebook", page)
    elif platform == "youtube":
        app.patch.setattr(youtube, "_my_channels", lambda: {"UC1"})
        fake.videos = kept
    else:
        fake.posts, fake.accounts = kept, mine
    app.engine.resolve_post(post, {"posted": False})
    app.send()
    assert app.post(post)["status"] in ("posted", "processing") and len(app.live(platform)) == 1


def test_taking_one_back_comes_first(app):
    """It can't wait for other uploads, for its own time to go by, or for as long as a busy platform would like."""
    post = app.approve("instagram", hours=1)
    app.break_last_step("instagram", "after")
    app.clock.ahead += timedelta(minutes=57)
    app.reopen()
    app.approve("instagram", app.video("v2"), days=0)
    app.engine.cancel_post(post)
    app.fakes["instagram"].plan = {"GET /v2/posts": app.fakes["instagram"].error(429, "x", {"Retry-After": "3600"})}
    app.send()
    assert app.post(post)["status"] == "approved" and "could not take this back yet" in app.post(post)["detail"]
    app.clock.ahead += timedelta(seconds=31)
    app.send()
    assert app.post(post)["status"] == "cancelled" and not app.live("instagram")


def test_facebook_is_overdue(app):
    """Facebook has it, and its time went by a minute ago. That is not "nothing came of it"."""
    fake, post = app.fakes["facebook"], app.approve("facebook", hours=1)
    app.break_last_step("facebook", "after")
    fake.status = lambda v: {"video_status": "ready", "publishing_phase": {
        "status": "not_started", "publish_status": "scheduled", "publish_time": v["at"]}}
    app.clock.ahead += timedelta(hours=1, minutes=1)
    app.reopen()
    fake.calls.clear()
    app.send()
    assert app.post(post)["status"] == "processing" and "POST /v27.0/ID/video_reels" not in fake.calls


@everywhere
def test_cancel_while_it_looks(app, platform):
    """Nothing is over there. The look has to end in "cancelled", not in making the post after all."""
    post = app.approve(platform, days=0)
    app.break_last_step(platform, "before")
    app.clock.ahead += timedelta(minutes=2)
    app.reopen()

    def call(*a, **kw):
        app.online()
        app.engine.cancel_post(post)
        return app.real(*a, **kw)

    app.patch.setattr(base, "call", call)
    app.send()
    assert app.post(post)["status"] == "cancelled" and not app.live(platform)


@everywhere
def test_closed_while_it_was_being_taken_back(app, platform):
    """Cancel came just too late to stop the upload, and the program closed before it was deleted over there."""
    post = app.approve(platform)

    def call(*a, **kw):
        answer = app.real(*a, **kw)
        if app.live(platform):
            app.engine.cancel_post(post)
        return answer

    def crash(*a):
        raise Crash

    app.patch.setattr(base, "call", call)
    app.patch.setattr(app.engine, "_undo", crash)
    with pytest.raises(Crash):
        app.send()
    app.reopen()
    assert app.post(post)["status"] == "approved" and app.post(post)["cancel"]
    app.send()
    assert app.post(post)["status"] == "cancelled" and not app.live(platform)


@pytest.mark.parametrize("no", ["offline", "busy", "signed out"])
@everywhere
def test_taking_it_back_fails_at_first(app, platform, no):
    """The post was found, and only the last request did not work. It would go out at its time, and nobody would know."""
    post, publisher = app.approve(platform), type(app.engine._publisher(platform))
    real = publisher.cancel

    def call(*a, **kw):
        answer = app.real(*a, **kw)
        if app.live(platform):
            app.engine.cancel_post(post)
        return answer

    def fail(*a):
        app.patch.setattr(publisher, "cancel", real)
        raise {"offline": base.offline("X"), "busy": base.busy("X")}.get(no) or PublishError("No.", reconnect=True)

    app.patch.setattr(base, "call", call)
    app.patch.setattr(publisher, "cancel", fail)
    app.send()
    app.online()
    app.look()
    assert app.engine.state()["posts"][0]["cancelling"] and "is not cancelled" in app.alerts()
    app.clock.ahead += timedelta(minutes=1)
    app.send()
    assert app.post(post)["status"] == "cancelled" and not app.live(platform)


def test_a_no_to_a_cancel_is_not_wiped(app):
    """Nothing more can be done here, so it stays on the screen: the post goes out in two days."""
    fake, post = app.fakes["facebook"], app.approve("facebook")
    app.break_last_step("facebook", "heard")
    app.reopen()
    app.engine.cancel_post(post)
    fake.plan = {"DELETE /v27.0/ID": fake.error(100)}
    app.send()
    app.look()
    assert app.post(post)["status"] == "scheduled" and "could not cancel this" in app.post(post)["detail"]
    assert "go to Planner and delete it there" in app.alerts()
    app.clock.ahead += timedelta(days=3)
    app.look()
    assert app.post(post)["status"] == "posted" and "could not cancel this" in app.post(post)["detail"]


@pytest.mark.parametrize("cancel", [True, False])
@everywhere
def test_closed_in_the_first_seconds(app, platform, cancel):
    """Before the first note was written down, so nothing can be out and there is nothing to ask."""
    post = app.approve(platform)

    def call(*a, **kw):
        if cancel:
            app.engine.cancel_post(post)
        raise Crash

    app.patch.setattr(base, "call", call)
    with pytest.raises(Crash):
        app.send()
    app.reopen()
    app.send()
    assert app.post(post)["status"] == ("cancelled" if cancel else "scheduled")
    assert len(app.live(platform)) == (not cancel)


def test_cancel_a_moment_after_it_stopped(app):
    """Zernio was still busy with it, so the first look finds nothing. That is no "Cancelled" yet."""
    post = app.approve("instagram")
    app.break_last_step("instagram", "after")
    app.reopen()
    app.fakes["instagram"].plan = {"GET /v2/posts": (200, {"data": []})}
    app.engine.cancel_post(post)
    app.send()
    assert app.post(post)["status"] == "approved"
    app.clock.ahead += timedelta(minutes=1)
    app.send()
    assert app.post(post)["status"] == "cancelled" and not app.live("instagram")


def lid_closed(app, arrived, sent=True, hours=25):
    """The Mac goes to sleep while the one request that posts is on its way. The keys are forgotten after a day."""
    def call(method, url, **kw):
        if "'finish'" not in str(kw.get("json")) and (method, url[-6:]) != ("POST", "/posts"):
            return app.real(method, url, **kw)
        app.online()
        if arrived:
            app.real(method, url, **kw)
        app.clock.ahead += timedelta(hours=hours)
        app.fakes["instagram"].replays.clear()
        raise base.Lost(sent)

    app.patch.setattr(base, "call", call)


@pytest.mark.parametrize("arrived", [True, False])
@pytest.mark.parametrize("platform", ["instagram", "tiktok", "facebook"])
def test_asleep_in_the_last_step(app, platform, arrived):
    """Asking again a day later would make a second one. So it looks, and only then asks again."""
    post = app.approve(platform)
    lid_closed(app, arrived)
    app.send()
    assert len(app.live(platform)) == arrived and app.post(post)["status"] in ("approved", "scheduled")
    app.clock.ahead += timedelta(minutes=1)
    app.send()
    assert app.post(post)["status"] == "scheduled" and len(app.live(platform)) == 1


@pytest.mark.parametrize("sent", [True, False])
@pytest.mark.parametrize("platform", ["instagram", "tiktok", "facebook"])
def test_asleep_in_the_last_step_and_then_too_late(app, platform, sent):
    """It did not get through, and now it is a day late. Nobody approved that."""
    post = app.approve(platform, minutes=17)
    app.clock.ahead += timedelta(minutes=18)
    lid_closed(app, arrived=False, sent=sent)
    app.send()
    app.clock.ahead += timedelta(minutes=1)
    app.send()
    assert app.post(post)["status"] == "failed" and "Its time went by" in app.post(post)["detail"]
    assert not app.live(platform)
    app.engine.retry_post(post)
    app.send()
    assert app.post(post)["status"] in ("posted", "processing") and len(app.live(platform)) == 1


@everywhere
def test_too_late_after_it_stopped_in_the_last_step(app, platform):
    """Opened again days later, with nothing over there: it asks first, and Try again posts it."""
    post = app.approve(platform)
    app.break_last_step(platform, "before")
    app.clock.ahead += timedelta(days=4)
    app.reopen()
    app.send()
    assert app.post(post)["status"] == "failed" and "Its time went by" in app.post(post)["detail"]
    assert not app.live(platform)
    app.engine.retry_post(post)
    app.send()
    assert app.post(post)["status"] in ("posted", "processing") and len(app.live(platform)) == 1


@everywhere
def test_but_not_too_late_when_it_is_there(app, platform):
    post = app.approve(platform)
    app.break_last_step(platform, "after")
    app.clock.ahead += timedelta(days=4)
    for there in app.live(platform):
        there["upload" if platform == "youtube" else "status"] = "processed" if platform == "youtube" else "published"
    app.reopen()
    app.send()
    assert app.post(post)["status"] == "posted" and len(app.live(platform)) == 1


@everywhere
def test_asleep_during_the_upload(app, platform):
    post = app.approve(platform, hours=1)
    app.on_upload(lambda: setattr(app.clock, "ahead", app.clock.ahead + timedelta(hours=25)))
    app.send()
    assert app.post(post)["status"] == "failed" and "Its time went by" in app.post(post)["detail"]
    assert not app.live(platform)
    app.engine.retry_post(post)
    app.send()
    assert app.post(post)["status"] in ("posted", "processing") and len(app.live(platform)) == 1


@everywhere
def test_the_upload_takes_longer_than_the_time_left(app, platform):
    """Then it goes out right away. The services refuse a time that has passed."""
    post = app.approve(platform, minutes=20)
    app.on_upload(lambda: setattr(app.clock, "ahead", app.clock.ahead + timedelta(minutes=40)))
    app.send()
    assert app.post(post)["status"] in ("posted", "processing"), app.post(post)["detail"]
    assert len(app.live(platform)) == 1


def test_facebook_margin_is_used_up_by_the_upload(app):
    post = app.approve("facebook", minutes=17)
    app.on_upload(lambda: setattr(app.clock, "ahead", app.clock.ahead + timedelta(minutes=9)))
    app.send()
    assert app.post(post)["status"] == "scheduled" and "The upload took a while" in app.post(post)["detail"]


# a post Zernio could not get out


def broken(app, platform="instagram", **ahead):
    """Zernio has it, but calls it failed."""
    post = app.approve(platform, **ahead)
    app.send()
    app.live(platform)[0].update(status="failed", error={"category": "platform_error", "message": "Something"})
    app.look()
    assert app.post(post)["status"] == "failed"
    return post


def test_cancel_of_a_failed_post_does_not_push_it_out(app):
    """Try again, and then Cancel before the retry left."""
    post = broken(app)
    app.clock.ahead += timedelta(days=1, minutes=1)
    app.engine.retry_post(post)
    app.engine.cancel_post(post)
    app.fakes["instagram"].calls.clear()
    app.send()
    assert app.post(post)["status"] == "cancelled" and app.fakes["instagram"].calls == ["GET /v2/posts/ID"]
    app.engine.store.update("posts", post, status="failed")  # the same, but pressed during the upload of a fresh copy
    app.engine.retry_post(post)
    app.on_upload(lambda: app.engine.cancel_post(post))
    app.send()
    assert app.post(post)["status"] == "cancelled" and not app.live("instagram")


def test_a_refused_retry_can_still_be_left(app):
    """Zernio itself says it is not out, so this is no "may or may not be"."""
    post = broken(app)
    app.fakes["instagram"].plan = {"POST /v2/posts/ID/retries": app.fakes["instagram"].error(422, "platform_api_error")}
    app.engine.retry_post(post)
    app.send()
    assert app.post(post)["status"] == "failed"
    assert app.engine.cancel_post(post)["status"] == "cancelled"


def test_zernio_takes_a_moment_for_a_retry(app):
    """It says yes and does the work later. "Did not go out" would lead to Leave it, a new yes and a second post."""
    fake, post = app.fakes["instagram"], broken(app)
    fake.plan = {"POST /v2/posts/ID/retries": (202, {"id": "job_2"})}
    app.engine.retry_post(post)
    app.send()
    assert app.post(post)["status"] == "processing"
    (there,) = fake.posts.values()
    app.look()
    assert app.post(post)["status"] == "failed"  # it really stays that way
    fake.plan = {"POST /v2/posts/ID/retries": (202, {"id": "job_2"})}
    app.engine.retry_post(post)
    app.send()
    there |= {"status": "published", "error": None}
    app.look()
    assert app.post(post)["status"] == "posted" and len(fake.posts) == 1


def test_zernio_is_busy_with_it_already(app):
    """After a fresh copy of the video Zernio may take it up again by itself, and then there is no failed one to retry any
    more. "Did not go out" about a post that is going out would lead to a new yes and a second post."""
    fake, post = app.fakes["instagram"], broken(app)
    app.clock.ahead += timedelta(days=1, minutes=1)  # so the video goes there again first
    (there,) = fake.posts.values()

    def call(method, url, **kw):
        answer = app.real(method, url, **kw)
        if method == "PATCH":
            there.update(status="publishing", error=None)
        return answer

    app.patch.setattr(base, "call", call)
    app.engine.retry_post(post)
    app.send()
    assert "POST /v2/posts/ID/retries" in fake.calls and app.post(post)["status"] == "processing"
    there["status"] = "published"
    app.look()
    assert app.post(post)["status"] == "posted" and len(fake.posts) == 1


@pytest.mark.parametrize("trouble", ["offline", "busy", "slow", "full"])
@pytest.mark.parametrize("platform", ["instagram", "youtube"])
def test_try_again_while_nobody_can_look(app, platform, trouble):
    """Nothing was sent, so there is nothing to ask yet, and it can still be left."""
    fake, post = app.fakes[platform], app.approve(platform)
    app.send()
    app.live(platform)[0].update({"instagram": {"status": "failed", "error": {"category": "platform_error"}},
                                  "youtube": {"upload": "failed", "why": {"failureReason": "codec"}}}[platform])
    app.look()
    app.engine.retry_post(post)
    if trouble == "offline":
        app.offline()
    else:
        no = {"busy": lambda: [(503, {})] * 4, "full": lambda: fake.error(429, "quotaExceeded"),
              "slow": lambda: fake.error(429, "rateLimitExceeded", {"Retry-After": "100"}, **(
                  {"scope": "x"} if platform == "instagram" else {}))}[trouble]()
        fake.plan = {{"instagram": "GET /v2/posts/ID", "youtube": "GET /api/videos"}[platform]: no}
    app.send()
    assert app.post(post)["status"] == "approved" and "I will try again" in app.post(post)["detail"]
    app.online()
    app.clock.ahead += timedelta(minutes=1)
    app.engine.cancel_post(post)
    app.send()
    assert app.post(post)["status"] == "cancelled"


def test_the_answer_to_a_retry_is_lost(app):
    """It got through although the answer was an error, and meanwhile Cancel was pressed. It is out, so say that."""
    post = broken(app)
    app.engine.retry_post(post)

    def call(method, url, **kw):
        answer = app.real(method, url, **kw)
        if not url.endswith("/retries"):
            return answer
        app.engine.cancel_post(post)
        return base.Reply(502, answer.headers, {})

    app.patch.setattr(base, "call", call)
    app.send()
    assert app.post(post)["status"] == "posted" and "It went out before I could take it back" in app.post(post)["detail"]


@pytest.mark.parametrize("change", ["words", "video"])
def test_try_again_only_sends_what_was_approved(app, change):
    post = broken(app)
    if change == "words":
        app.engine.change_video("v1", {"captions": {"instagram": {"caption": "New words"}}})
    else:
        app.store.update("videos", "v1", rev=2)
    with pytest.raises(engine.Refused, match="This post has an older version of the video or its words. Press Leave it, then "
                                             "watch the video and post it again"):
        app.engine.retry_post(post)
    app.send()
    assert not app.live("instagram")
    app.engine.cancel_post(post)
    app.fakes["instagram"].posts.clear()
    again = app.approve("instagram")
    app.send()
    assert app.post(again)["status"] == "scheduled"


@pytest.mark.parametrize("platform", ["youtube", "facebook"])
def test_try_again_after_the_upload_broke_over_there(app, platform):
    """Looking at the same broken upload again would say "failed" for ever."""
    fake, post = app.fakes[platform], app.approve(platform)
    app.send()
    old = app.post(post)["remote_id"]
    fake.videos[old] |= {"broken": True, "upload": "failed", "why": {"failureReason": "codec"}}
    app.look()
    assert app.post(post)["status"] == "failed"
    app.engine.retry_post(post)
    app.send()
    assert app.post(post)["status"] == "scheduled" and app.post(post)["remote_id"] != old


def test_youtube_said_no_to_the_video_itself(app):
    """A rights claim does not go away by sending the same video again and again."""
    fake, post = app.fakes["youtube"], app.approve("youtube")
    app.send()
    fake.videos[app.post(post)["remote_id"]] |= {"upload": "rejected", "why": {"rejectionReason": "copyright"}}
    app.look()
    app.engine.retry_post(post)
    app.send()
    assert app.post(post)["status"] == "failed" and "copyright" in app.post(post)["detail"] and len(fake.videos) == 1


@pytest.mark.parametrize("change", ["late", "move"])
def test_half_an_upload_and_then_another_time(app, change):
    """YouTube makes a new address for the new time, and there the file has to start from the beginning."""
    fake, post = app.fakes["youtube"], app.approve("youtube", minutes=30)
    fake.cut_upload_at = [1_500_000]

    def call(*a, **kw):
        try:
            return app.real(*a, **kw)
        except base.Lost:
            raise Crash from None

    app.patch.setattr(base, "call", call)
    with pytest.raises(Crash):
        app.send()
    app.store.update("posts", post, resume={**app.post(post)["resume"], "ending": False})  # the last piece had not left
    app.reopen()
    if change == "late":
        app.clock.ahead += timedelta(hours=1)
    else:
        app.engine.move_post(post, {"when": (app.clock.now() + timedelta(days=3)).isoformat()})
    app.send()
    assert app.post(post)["status"] == ("processing" if change == "late" else "scheduled") and len(fake.live()) == 1


def test_try_again_shows_the_day_it_goes_out(app):
    post = app.approve("youtube")
    app.clock.ahead += timedelta(days=4)
    app.send()
    app.engine.retry_post(post)
    assert app.clock.now() - parse_iso(app.engine.state()["posts"][0]["when"]) < timedelta(minutes=1)
    app.send()
    assert app.post(post)["status"] == "processing" and app.live("youtube")[0]["body"]["status"]["privacyStatus"] == "public"


@pytest.mark.parametrize("asleep", [False, True])
def test_try_again_on_a_pile(app, asleep):
    """On a slow line the last ones wait for hours. That is not late, a Mac that was asleep is."""
    posts = [app.approve("instagram", app.video(f"p{n}")) for n in range(6)]
    app.clock.ahead += timedelta(days=4)
    app.send(6)
    for post in posts:
        assert app.post(post)["status"] == "failed"
        app.engine.retry_post(post)

    def call(method, url, **kw):
        if kw.get("content") is not None:
            app.clock.ahead += timedelta(minutes=50)
        return app.real(method, url, **kw)

    app.patch.setattr(base, "call", call)
    app.send(2)
    if asleep:
        app.clock.ahead += timedelta(hours=4)
    app.send(4)
    assert [app.post(p)["status"] for p in posts] == ["processing"] * 2 + ["failed" if asleep else "processing"] * 4


def test_a_long_wait_that_ends_too_late(app):
    """TikTok is full until tonight. By then it would be too late, so it says so now instead of waiting for nothing."""
    app.fakes["tiktok"].tiktok["canPostMore"] = False
    post = app.approve("tiktok", minutes=30)
    app.clock.ahead += timedelta(minutes=31)
    app.send()
    assert app.post(post)["status"] == "failed" and "not taking more posts" in app.post(post)["detail"]
    app.engine.cancel_post(post)
    now = app.approve("tiktok", days=0)  # no time to miss, so this one waits
    app.send()
    assert app.post(now)["status"] == "approved" and "I will try again" in app.post(now)["detail"]


@everywhere
def test_the_video_file_is_gone_but_the_post_may_be_out(app, platform):
    """The file does not matter any more. What is over there does."""
    post = app.approve(platform)
    app.fakes["facebook"].delay = 1  # so "finish" is asked again
    app.break_last_step(platform, "after")
    (app.engine.paths.videos_dir() / "v1.mp4").unlink()
    app.reopen()
    app.send()
    assert app.post(post)["status"] == "scheduled"


@pytest.mark.parametrize("seen", ["at once", "later"])
def test_the_video_file_is_gone_and_so_is_the_upload(app, seen):
    fake, post = app.fakes["facebook"], app.approve("facebook")
    app.break_last_step("facebook", "before")
    (app.engine.paths.videos_dir() / "v1.mp4").unlink()
    fake.videos["1001"]["broken"] = True
    if seen == "later":
        fake.plan = {"GET /v27.0/ID": (200, {"status": {"video_status": "processing"}}),
                     "POST /v27.0/ID/video_reels": fake.error(6000)}
    app.reopen()
    app.send()
    assert app.post(post)["status"] == "failed" and "video file" in app.post(post)["detail"]


# more accounts


@pytest.mark.parametrize(("platform", "step", "no"), [
    ("instagram", "POST /v2/posts", lambda fake: fake.error(409, "duplicate_content")),
    ("youtube", "POST /upload", lambda fake: fake.error(400, "invalidTitle")),
    ("facebook", "POST /v27.0/ID/video_reels", lambda fake: [None, fake.error(506)])])
def test_new_words_need_a_new_yes(app, platform, step, no):
    """So "change the text and try again" would lead to a button that says no."""
    fake, post = app.fakes[platform], app.approve(platform)
    fake.plan = {step: no(fake)}
    app.send()
    assert app.post(post)["status"] == "failed" and "post it again" in app.post(post)["detail"]
    app.engine.change_video("v1", {"captions": {platform: {"title": "Other", "caption": "Other words"}}})
    with pytest.raises(engine.Refused, match="post it again"):
        app.engine.retry_post(post)
    app.engine.cancel_post(post)
    again = app.approve(platform)
    app.send()
    assert app.post(again)["status"] == "scheduled" and len(app.live(platform)) == 1


def test_a_signed_out_account_is_not_swapped_for_another(app):
    fake = app.fakes["instagram"]
    mine, other = fake.accounts[0], {**fake.account("instagram", "acc_9"), "username": "private_me"}
    fake.accounts.append(other)
    app.video("v2")
    app.approve("instagram"), app.approve("instagram", "v2")
    app.send()
    mine["needsReconnection"] = True
    app.engine.check_connections()
    here = app.engine.state()["connections"]["instagram"]
    assert (here["ok"], here["name"]) == (False, "@nova") and "no longer connected" in app.alerts()
    app.send()
    assert [p["account"] for p in fake.posts.values()] == ["acc_0"]
    mine["needsReconnection"] = False
    app.engine.check_connections()
    for post in app.store.rows("posts", "status = 'failed'"):
        app.engine.retry_post(post["id"])
    app.send()
    assert [p["account"] for p in fake.posts.values()] == ["acc_0", "acc_0"]


def test_signed_in_with_another_account(app):
    """The old one stays on the screen, so "Connect again" for ever is no answer. Say what is."""
    fake = app.fakes["instagram"]
    fake.accounts[0]["needsReconnection"] = True
    fake.accounts.append({**fake.account("instagram", "acc_9"), "username": "new_me"})
    app.engine.check_connections()
    assert "To use @new_me instead of @nova, press Disconnect." in app.engine.state()["connections"]["instagram"]["detail"]
    app.engine.disconnect("instagram")
    here = app.engine.state()["connections"]["instagram"]
    assert (here["ok"], here["name"]) == (True, "@new_me")


def test_a_post_for_an_account_that_is_gone(app):
    """The new one was never approved, so nothing goes there by itself, and there is a way out."""
    fake, post = app.fakes["instagram"], app.approve("instagram")
    fake.accounts[0] = {**fake.account("instagram", "acc_9"), "username": "private_me"}
    app.engine.check_connections()
    app.send()
    assert app.post(post)["status"] == "failed" and "another Instagram account" in app.post(post)["detail"]
    assert "Leave it" in app.post(post)["detail"] and not app.live("instagram")
    app.engine.cancel_post(post)
    app.approve("instagram")
    app.send()
    assert app.live("instagram")[0]["account"] == "acc_9"


@pytest.mark.parametrize("again", [True, False])
def test_a_post_that_failed_because_it_was_signed_out(app, again):
    """Signed in again on zernio.com since then, it still said for half an hour that Instagram is not connected."""
    fake = app.fakes["instagram"]
    missed, later = (app.approve("instagram", app.video(f"m{n}", n), days=n) for n in (1, 5))
    app.send(2)
    app.clock.ahead += timedelta(days=1, hours=2)
    there = fake.posts[app.post(missed)["remote_id"]]
    there["status"], there["error"] = "failed", {"category": "auth_expired", "message": "token expired"}
    app.reopen()
    app.engine.check_connections()
    fake.accounts[0]["needsReconnection"] = not again
    app.look()
    assert app.engine.state()["connections"]["instagram"]["ok"] == again
    assert ("Instagram is no longer connected" in app.alerts()) == (not again)
    assert (app.post(missed)["status"], app.post(later)["status"]) == ("failed", "scheduled")
    assert "1 Instagram post did not go out. Instagram signed Zernio out." in app.alerts() and len(app.live("instagram")) == 1


def test_disconnect_does_not_throw_scheduled_posts_away(app):
    post = app.approve("instagram")
    app.send()
    app.fakes["instagram"].accounts[0]["needsReconnection"] = True
    app.engine.check_connections()
    with pytest.raises(engine.Refused, match="1 post for Instagram still has to go out. Press Connect again to keep it"):
        app.engine.disconnect("instagram")
    assert len(app.fakes["instagram"].accounts) == 4
    app.engine.cancel_post(post)  # possible while it is signed out
    app.engine.disconnect("instagram")
    assert not app.engine.state()["connections"]["instagram"]["ok"]


def test_scheduled_posts_of_an_account_that_was_removed(app):
    """Nobody here can see them any more. First a warning, then the question, and Send again does not go elsewhere."""
    fake, post = app.fakes["instagram"], app.approve("instagram")
    app.send()
    fake.posts.clear()  # somebody took the account out on zernio.com
    fake.accounts[0] = fake.account("instagram", "acc_9")
    app.engine.check_connections()
    app.look()
    assert app.post(post)["status"] == "scheduled" and "made with another Zernio connection" in app.alerts()
    app.clock.ahead += timedelta(days=3)
    app.look()
    assert app.post(post)["status"] == "unsure"
    app.engine.resolve_post(post, {"posted": False})
    app.send()
    assert app.post(post)["status"] == "failed" and "another Instagram account" in app.post(post)["detail"]
    assert not app.live("instagram")
    app.engine.cancel_post(post)
    app.approve("instagram")


# notes about what is over there


@pytest.mark.parametrize("platform", ["instagram", "youtube"])
def test_the_answer_to_a_move_is_lost(app, platform):
    """The calendar has to show the day it really goes out."""
    post = app.approve(platform)
    app.send()
    new = app.clock.now() + timedelta(days=8)

    def call(method, *a, **kw):
        answer = app.real(method, *a, **kw)
        if method != "GET":
            app.offline()
            raise base.Lost(True)
        return answer

    app.patch.setattr(base, "call", call)
    with pytest.raises(engine.Refused, match="did not let me move this"):
        app.engine.move_post(post, {"when": new.isoformat()})
    app.engine._check_posts(False)  # still no internet
    app.online()
    app.engine._check_posts(False)
    assert app.post(post)["status"] == "scheduled"
    assert abs(parse_iso(app.engine.state()["posts"][0]["when"]) - new) < timedelta(minutes=1)


def test_moved_once_more_during_the_look_for_the_first_time(app):
    """That look brings the day of the first try, and the calendar kept it for hours."""
    post = app.approve("instagram", days=3)
    app.send()
    first, second = (app.clock.now() + timedelta(days=n) for n in (5, 9))
    real = zernio.Zernio.status

    def lost(method, url, **kw):
        answer = app.real(method, url, **kw)
        if method == "PATCH":
            raise base.Lost(True)
        return answer

    def slow(self, remote_id, extra=None):
        app.patch.setattr(zernio.Zernio, "status", real)
        answer = real(self, remote_id, extra)
        app.engine.move_post(post, {"when": second.isoformat()})
        return answer

    app.patch.setattr(base, "call", lost)
    with pytest.raises(engine.Refused, match="did not let me move this"):
        app.engine.move_post(post, {"when": first.isoformat()})
    app.online()
    app.patch.setattr(zernio.Zernio, "status", slow)
    app.engine._check_posts(False)
    assert app.live("instagram")[0]["body"]["scheduledFor"] == base.stamp(second) and app.post(post)["at"] == iso(second)


def test_moved_just_as_it_starts(app):
    """Between picking the post and marking it. The sender has to use the new time."""
    post, swap = app.approve("instagram"), app.store.swap
    new = app.clock.now() + timedelta(days=8)

    def slow(*a, **kw):
        app.patch.setattr(app.store, "swap", swap)
        app.engine.move_post(post, {"when": new.isoformat()})
        return swap(*a, **kw)

    app.patch.setattr(app.store, "swap", slow)
    app.send()
    assert app.live("instagram")[0]["body"]["scheduledFor"] == base.stamp(new)
    assert app.post(post)["status"] == "scheduled" and app.post(post)["at"] == iso(new)


def test_a_look_that_ends_after_the_post_was_replaced(app):
    """Facebook can't move a post, so it is made anew. An answer about the old one says nothing about the new one."""
    post = app.approve("facebook")
    app.send()
    real = facebook.Facebook.status

    def slow(self, remote_id, extra=None):
        app.patch.setattr(facebook.Facebook, "status", real)
        app.engine.move_post(post, {"when": (app.clock.now() + timedelta(days=5)).isoformat()})
        app.send()
        return real(self, remote_id, extra)

    app.patch.setattr(facebook.Facebook, "status", slow)
    app.look()
    assert app.post(post)["status"] == "scheduled" and len(app.live("facebook")) == 1


def test_a_scheduled_post_without_a_time_does_not_stop_the_looking(app):
    """TikTok puts a "now" post off when its day is full. The posts behind it still have to be looked at."""
    late, post = app.approve("tiktok", days=0), app.approve("instagram", hours=1)
    app.send(2)
    app.live("tiktok")[0].update(status="scheduled", leg={"deferral": {"reason": "tiktok_daily_cap"}})
    app.look()
    assert app.post(late)["status"] == "scheduled"
    app.live("instagram")[0]["status"] = "published"
    app.clock.ahead += timedelta(hours=1, minutes=1)
    app.engine._check_posts(False)
    assert app.post(late)["status"] == "scheduled" and app.post(post)["status"] == "posted"


def test_the_day_the_video_went_up_is_kept(app):
    """Zernio keeps a waiting video for 7 days from the upload, not from when the program found it again."""
    post = app.approve("instagram", days=20)
    app.break_last_step("instagram", "after")
    up = app.clock.now()
    app.clock.ahead += timedelta(days=5)
    app.reopen()
    app.send()
    assert abs(parse_iso(app.post(post)["uploaded"]) - up) < timedelta(minutes=5)


# files with the same name


def test_a_remade_video_does_not_take_the_file_of_another(app):
    """Two songs with one name, the first video moved away in Finder: both rows point at one file."""
    made = app.engine.paths.cache_dir() / "made.mp4"

    def keep(video, data):
        made.write_bytes(data)
        app.store.update("videos", video, status="rendering")
        app.engine._keep_video(app.store.get("videos", video), made, {"duration": 11.0})
        return app.store.get("videos", video)["path"]

    for video in ("a", "b"):
        app.video(video)
        app.store.update("videos", video, path=None)
    first = keep("a", b"first")
    os.unlink(first)
    second = keep("b", VIDEO)
    assert second != first and keep("a", b"first again") == first
    app.store.update("videos", "a", path=second.replace("Night", "NIGHT"))  # an older version did share them
    assert keep("a", b"first once more").casefold() != second.casefold(), "one file on a Mac"
    assert open(second, "rb").read() == VIDEO


@pytest.mark.parametrize("what", ["song", "video", "cover"])
def test_deleting_leaves_a_file_that_is_still_used(app, what):
    songs = app.engine.paths.songs_dir()
    shared = songs / "Night.wav"
    shared.write_bytes(b"RIFF")
    if what == "video":
        app.video("v2")
        app.store.update("videos", "v2", path=str(shared))
        app.store.update("videos", "v1", path=str(shared))
        app.engine.delete_video("v1")
    else:
        app.store.update("songs", "song", audio=str(songs / "gone.wav"), cover=str(shared))
        app.store.insert("songs", id="new", title="Night", artist="Nova", status="ready", hashtags=[],
                         created=iso(app.clock.now()), **{"cover" if what == "cover" else "audio": str(shared)})
        if what == "cover":
            picture = songs / "new.png"
            Image.new("RGB", (8, 8)).save(picture)
            app.engine.set_cover("song", picture)
        app.engine.delete_song("song")
    assert shared.exists()
    app.engine.delete_video("v2") if what == "video" else app.engine.delete_song("new")
    assert not shared.exists(), "nobody needs it any more"


def test_half_an_emoji_in_an_answer(app):
    """A text that was cut off in the middle of one can't be saved. That must not stop the look at everything else."""
    cut, posts = "cut \ud83d", [app.approve(p) for p in base.PLATFORMS]
    app.send(4)
    app.fakes["instagram"].accounts[0]["username"] = app.fakes["facebook"].pages[0]["name"] = cut
    app.fakes["youtube"].plan = {"GET /api/channels": (200, {"items": [{"id": "UC1", "snippet": {"title": cut}}]})}
    app.engine.check_connections()
    for there in app.fakes["instagram"].posts.values():
        there |= {"status": "failed", "error": {"category": "user_content", "message": cut}}
    app.fakes["facebook"].status = lambda v: {"video_status": "error", "processing_phase": {"error": {"message": cut}}}
    app.look()
    assert [app.post(p)["status"] for p in posts] == ["failed", "failed", "scheduled", "failed"]
    assert all("cut ?" in app.post(p)["detail"] for i, p in enumerate(posts) if i != 2)
    assert "cut ?" in json.dumps(app.engine.state(), ensure_ascii=False).encode().decode()


# Zernio does not know it either


NO_ANSWER = {"category": "platform_error",
             "message": "Instagram did not confirm that this post was published. Check the account before retrying."}


def test_zernio_never_heard_whether_it_is_out(app):
    """It calls that "failed". Trying again would put the same Reel out twice, so a person has to look first."""
    fake, post = app.fakes["instagram"], app.approve("instagram", days=0)
    app.send()
    fake.live()[0].update(status="failed", error=NO_ANSWER)
    with pytest.raises(engine.Refused, match="did not say whether it took this"):
        app.engine.cancel_post(post)  # it can't be called cancelled either
    app.look()
    assert app.post(post)["status"] == "unsure"
    assert app.post(post)["detail"] == "Instagram did not say whether it took this. Look on Instagram: is it there?"
    with pytest.raises(engine.Refused, match="First look"):
        app.engine.retry_post(post)
    assert "POST /v2/posts/ID/retries" not in fake.calls and "DELETE /v2/posts/ID" not in fake.calls
    app.engine.resolve_post(post, {"posted": False})  # the person looked: not there
    app.send()
    assert app.post(post)["status"] == "posted" and fake.calls.count("POST /v2/posts/ID/retries") == 1


def test_the_second_try_may_be_out_too(app):
    """Try again got through, the line dropped before the outcome was known, and then Zernio was not sure."""
    fake, post = app.fakes["instagram"], broken(app)

    def call(method, url, **kw):
        answer = app.real(method, url, **kw)
        if url.endswith("/retries"):
            next(iter(fake.posts.values())).update(status="failed", error=NO_ANSWER)
            app.offline()
        return answer

    app.patch.setattr(base, "call", call)
    app.engine.retry_post(post)
    app.send()
    assert app.post(post)["status"] == "approved"
    app.online()
    app.clock.ahead += timedelta(minutes=1)
    app.send()
    assert app.post(post)["status"] == "unsure" and fake.calls.count("POST /v2/posts/ID/retries") == 1


def test_cancelled_while_nobody_knows_whether_it_is_out(app):
    fake, post = app.fakes["instagram"], app.approve("instagram")
    app.break_last_step("instagram", "after")
    fake.live()[0].update(status="failed", error=NO_ANSWER)
    app.reopen()
    app.engine.cancel_post(post)
    app.send()
    assert app.post(post)["status"] == "unsure" and not app.post(post)["cancel"]


# signed out for days


def held(app, days):
    """Planned at Zernio, and then Instagram signs it out: it holds the posts, and sends them all after a new sign-in."""
    posts = [app.approve("instagram", app.video(f"h{n}", n), days=n) for n in days]
    app.send(len(posts))
    app.fakes["instagram"].accounts[0]["needsReconnection"] = True
    for there in app.fakes["instagram"].posts.values():
        there["leg"] = {"hold": {"reason": "account_inactive"}}
    app.engine.check_connections()
    return posts


def test_posts_that_were_held_for_days_do_not_all_go_out_at_once(app):
    fake, (first, second, later) = app.fakes["instagram"], held(app, (1, 2, 8))
    app.clock.ahead += timedelta(days=1, hours=2)
    app.look()
    assert app.post(first)["status"] == "scheduled", "a little late is fine"
    app.clock.ahead += timedelta(days=1, hours=4)
    fake.plan = {"DELETE /v2/posts/ID": [fake.error(503, "down")] * 4}
    app.look()
    assert app.post(first)["status"] == "scheduled", "not taken back, so not called that"
    app.look()
    assert [app.post(p)["status"] for p in (first, second, later)] == ["failed", "failed", "scheduled"]
    assert len(fake.posts) == 1 and "2 Instagram posts did not go out. It could not go out at its time" in app.alerts()
    with pytest.raises(engine.Refused, match="Press Connect again next to Instagram. Open Connections to fix that first"):
        app.engine.retry_post(first)
    fake.accounts[0]["needsReconnection"] = False
    app.engine.retry_post(first)
    app.send()
    assert app.post(first)["status"] == "processing" and len(fake.posts) == 2
    assert parse_iso(app.post(first)["at"]).date() == app.clock.now().date()


def test_the_lid_was_closed_for_days(app):
    """The clock the 3 minutes were counted by stood still meanwhile, so the next look came long after the sign-in."""
    fake, (first, second, later) = app.fakes["instagram"], held(app, (1, 2, 8))
    app.engine._tend()
    app.clock.ahead += timedelta(days=2, hours=4)
    app.engine._tend()
    assert [app.post(p)["status"] for p in (first, second, later)] == ["failed", "failed", "scheduled"] and len(fake.posts) == 1
    fake.calls.clear()
    app.engine._tend()
    assert not fake.calls, "and then every 3 minutes again"


def test_what_is_too_late_is_taken_back_before_the_sign_in(app):
    """Zernio sends all it holds as soon as the sign-in is done, so there is no page for that before."""
    fake, (first, second, later) = app.fakes["instagram"], held(app, (1, 2, 8))
    tiktok = app.approve("tiktok", days=1)
    app.send()
    app.clock.ahead += timedelta(days=1, hours=22)
    fake.plan, fake.connection = {"DELETE /v2/posts/ID": [fake.error(503, "down")] * 4}, None
    with pytest.raises(engine.Refused, match="Zernio is having trouble right now. Try again in a few minutes"):
        app.engine.connect_zernio("instagram")
    assert app.post(first)["status"] == "scheduled" and not fake.connection
    fake.calls.clear()
    assert app.engine.connect_zernio("instagram")["url"] and fake.connection["reconnectAccountId"] == "acc_0"
    assert [app.post(p)["status"] for p in (first, second, later)] == ["failed", "scheduled", "scheduled"]
    assert app.post(tiktok)["status"] == "scheduled" and fake.calls.count("GET /v2/posts/ID") == 2, "nobody signs in there"


def test_signed_in_again_the_posts_at_zernio_do_not_ask_for_that_any_more(app):
    """For six hours every card said "Press Connect again", and by then the only button there was Disconnect."""
    fake, posts = app.fakes["instagram"], held(app, (3, 4, 5))
    app.approve("tiktok", days=3)
    app.send()
    app.reopen()
    app.engine._tend()
    assert "3 Instagram posts waiting for you. Instagram is signed out, so this post is waiting." in app.alerts()
    fake.accounts[0]["needsReconnection"] = False
    for there in fake.posts.values():
        there["leg"] = {}
    fake.plan = {"GET /v2/posts/ID": [fake.error(503, "down")] * 4}  # busy just then: it asks once more
    app.engine.check_connections()
    fake.calls.clear()
    app.engine._tend()
    assert fake.calls.count("GET /v2/posts/ID") == 6 and "1 Instagram post waiting for you" in app.alerts(), "not TikTok"
    app.clock.ahead += timedelta(minutes=3)
    app.engine._tend()
    assert "waiting for you" not in app.alerts() and {app.post(p)["detail"] for p in posts} == {None}
    assert {app.post(p)["status"] for p in posts} == {"scheduled"} and len(app.live("instagram")) == 3
    app.clock.ahead += timedelta(minutes=3)
    fake.calls.clear()
    app.engine._tend()
    assert "GET /v2/posts/ID" not in fake.calls


def test_signed_in_with_another_zernio_account(app):
    """That one will never know these posts, so once is enough. They are looked at again every few hours."""
    fake, (post,) = app.fakes["instagram"], held(app, (5,))
    fake.posts.clear()
    fake.accounts[0].update(id="acc_new", needsReconnection=False)
    app.look()
    assert "another Zernio connection" in app.post(post)["detail"]
    app.engine._tend()
    for asked in (True, False):
        fake.calls.clear()
        if asked:
            app.engine._lost("instagram", "signed out")
            app.engine.check_connections()
        app.clock.ahead += timedelta(minutes=3)
        app.engine._tend()
        assert ("GET /v2/posts/ID" in fake.calls) == asked
    assert app.post(post)["status"] == "scheduled" and "another Zernio connection" in app.alerts()


def test_no_internet_after_the_lid_was_opened(app):
    first, *_ = held(app, (1, 2))
    app.clock.ahead += timedelta(days=3)
    app.offline()
    with pytest.raises(engine.Refused, match="Couldn't reach Zernio. Check your internet connection and try again"):
        app.engine.connect_zernio("instagram")
    app.online()
    assert app.post(first)["status"] == "scheduled"


@pytest.mark.parametrize("by", ["cancel", "too late"])
def test_a_look_while_a_post_is_being_taken_back(app, by):
    """It is gone from Zernio already, and that is not written down yet: "Look at your Instagram to see if it went out"."""
    (post,), looks = held(app, (1,)), []
    app.clock.ahead += timedelta(hours=25 if by == "cancel" else 30)

    def call(method, url, **kw):
        answer = app.real(method, url, **kw)
        if method == "DELETE":
            app.online()
            looks.append(threading.Thread(target=app.look))
            looks[0].start()
            looks[0].join(1)
        return answer

    app.patch.setattr(base, "call", call)
    app.engine.cancel_post(post) if by == "cancel" else app.engine.connect_zernio("instagram")
    looks[0].join(20)
    assert app.post(post)["status"] == ("cancelled" if by == "cancel" else "failed")
    assert "no longer in Zernio" not in app.post(post)["detail"]


# hours without internet


def test_no_internet_for_hours_costs_a_planned_post_nothing(app):
    """Everything planned stays planned, and goes up when the internet is back."""
    posts = [app.approve(p) for p in base.PLATFORMS]
    app.offline()
    for _ in range(9):
        app.send(5)
        app.clock.ahead += timedelta(minutes=31)
    assert {app.post(p)["status"] for p in posts} == {"approved"} and "did not go out" not in app.alerts()
    assert app.post(posts[0])["tries"] > 5
    app.online()
    app.send(4)
    assert {app.post(p)["status"] for p in posts} == {"scheduled"}
    assert all(len(app.live(p)) == 1 for p in base.PLATFORMS)


@pytest.mark.parametrize("ahead", [{"hours": 1}, {"days": 0}])
def test_no_internet_ends_some_time(app, ahead):
    """A planned post three hours after its time, one for right now after the fifth try."""
    post = app.approve("instagram", **ahead)
    app.offline()
    for _ in range(9):
        app.send()
        app.clock.ahead += timedelta(minutes=31)
    assert app.post(post)["status"] == "failed" and "Couldn't reach Zernio" in app.post(post)["detail"]


@pytest.mark.parametrize("days", [0, 2])
def test_it_does_not_say_tomorrow_and_today(app, days):
    """TikTok's own words end with "Try again tomorrow", and the program tries again by itself."""
    post = app.approve("tiktok", days=days)
    if days:
        app.fakes["tiktok"].plan = {"POST /v2/posts": (429, {"error": {"code": "platform_limit", "message": "full"}},
                                                       {"retry-after": "3600"})}
    app.fakes["tiktok"].tiktok["canPostMore"] = bool(days)
    app.send()
    assert app.post(post)["status"] == "approved"
    assert re.fullmatch(r"TikTok is not taking more posts( from this account)? right now\. I will try again (at|on) .+",
                        app.post(post)["detail"])


# uploading waiting videos again


def test_one_video_that_can_not_be_renewed_does_not_hold_up_the_rest(app):
    fake = app.fakes["instagram"]
    posts = [app.approve("instagram", app.video(f"w{n}", n), days=20 + n) for n in range(3)]
    app.send(3)
    app.clock.ahead += timedelta(days=3)
    fake.plan = {"PATCH /v2/posts/ID": fake.error(400, "invalid_resource_state")}
    before = [app.post(p)["uploaded"] for p in posts]
    app.engine._renew_media()
    assert [app.post(p)["uploaded"] != old for p, old in zip(posts, before, strict=True)] == [False, True, True]
    fake.calls.clear()
    app.engine._renew_media()
    assert not fake.calls, "not the whole video again every three minutes"
    app.clock.ahead += timedelta(hours=7)
    app.engine._renew_media()
    assert app.post(posts[0])["uploaded"] != before[0]


@pytest.mark.parametrize("many", [1, 3])
def test_one_that_waits_after_a_bad_connection_still_counts(app, many):
    """Zernio was busy for a moment, and the line went away with a video left that it may drop the next morning."""
    fake = app.fakes["instagram"]
    posts = [app.approve("instagram", app.video(f"w{n}", n), days=20 + n) for n in range(many)]
    app.send(many)
    app.clock.ahead += timedelta(days=6, hours=12)
    before = [app.post(p)["uploaded"] for p in posts]
    fake.plan = {"PATCH /v2/posts/ID": [fake.error(503, "down")] * 4}
    app.engine._renew_media()
    app.engine._renew_media()
    assert [app.post(p)["uploaded"] != old for p, old in zip(posts, before, strict=True)] == [False, True, True][:many]
    assert "Keep Mr. Postman open for now. I am uploading the video of 1 waiting post again" in app.alerts()
    jobs = app.engine.state()["jobs"]
    assert (jobs["sending"], jobs["renewing"]) == (1, 1)
    with pytest.raises(engine.Refused, match=r"^1 post still has to be uploaded\."):
        app.engine.quit(False)
    fake.calls.clear()
    app.engine._renew_media()
    assert not fake.calls, "not the whole video again every three minutes"
    app.clock.ahead += timedelta(minutes=30)
    app.engine._renew_media()
    assert app.post(posts[0])["uploaded"] != before[0] and app.engine.quit(False) == {"ok": True}
    assert "Keep Mr. Postman open" not in app.alerts() and "Open Mr. Postman once a week" in app.alerts()


def test_somebody_signs_in_while_videos_are_uploaded_again(app):
    """That takes minutes, and "not connected yet" would be wrong all that time."""
    fake = app.fakes["tiktok"]
    tiktok, fake.accounts = fake.accounts[1], [a for a in fake.accounts if a["platform"] != "tiktok"]
    app.engine.check_connections()
    for n in range(3):
        app.approve("instagram", app.video(f"w{n}", n), days=20 + n)
    app.send(3)
    app.clock.ahead += timedelta(days=3)
    app.engine.connect_zernio("tiktok")
    app.on_upload(lambda: fake.accounts.append(tiktok))
    fake.calls.clear()
    app.engine._renew_media()
    assert app.engine.state()["connections"]["tiktok"]["ok"] and fake.calls.count("PATCH /v2/posts/ID") == 3
    app.clock.ahead += timedelta(days=3)
    app.on_upload(app.engine._refresh_wanted.set)  # Check again
    fake.calls.clear()
    app.engine._renew_media()
    assert fake.calls.count("PATCH /v2/posts/ID") == 1, "the rest can wait until that is answered"


def test_the_lid_closes_while_videos_are_uploaded_again(app):
    """The rest of a month takes a quarter of an hour, and all that time nobody looked at what Zernio held meanwhile."""
    fake, first = app.fakes["instagram"], app.approve("instagram", app.video("first"), days=4)
    waiting = [app.approve("instagram", app.video(f"w{n}", n), days=20 + n) for n in range(3)]
    app.send(4)
    app.clock.ahead += timedelta(days=3)

    def sleep():
        app.clock.ahead += timedelta(days=2)
        fake.posts[app.post(first)["remote_id"]]["leg"] = {"hold": {"reason": "account_parked"}}

    app.on_upload(sleep)
    app.engine._tend()
    assert fake.calls.count("PATCH /v2/posts/ID") == 1 and app.post(first)["status"] == "scheduled"
    app.engine._tend()
    assert app.post(first)["status"] == "failed" and fake.calls.count("PATCH /v2/posts/ID") == 3
    assert {app.post(p)["status"] for p in waiting} == {"scheduled"}


def test_it_asks_to_stay_open_while_videos_are_uploaded_again(app):
    """A visit of a minute was enough, it seemed, and then Zernio dropped the videos."""
    fake = app.fakes["instagram"]
    for n in range(3):
        app.approve("instagram", app.video(f"w{n}", n), days=20 + n)
    app.send(3)
    assert "Open Mr. Postman once a week, next time before" in app.alerts() and app.engine.quit(False) == {"ok": True}
    app.clock.ahead += timedelta(days=6)
    assert ("Keep Mr. Postman open for now. I am uploading the videos of 3 waiting posts again, because Zernio may drop them "
            "after 7 days.") in app.alerts() and "once a week" not in app.alerts()
    jobs = app.engine.state()["jobs"]
    assert (jobs["sending"], jobs["renewing"]) == (3, 3)
    with pytest.raises(engine.Refused, match=r"^3 posts still have to be uploaded\. Keep Mr\. Postman open"):
        app.engine.quit(False)

    fake.plan = {"PATCH /v2/posts/ID": fake.error(400, "invalid_resource_state")}
    app.engine._renew_media()  # one that Zernio refuses is tried again in six hours, and nobody has to wait for that
    assert app.engine.state()["jobs"]["renewing"] == 0 and app.engine.quit(False) == {"ok": True}
    assert "Keep Mr. Postman open" not in app.alerts()
    app.clock.ahead += timedelta(days=1, hours=1)
    assert "I am uploading the video of 1 waiting post again" in app.alerts()
    fake.plan = {"PATCH /v2/posts/ID": fake.error(400, "invalid_resource_state")}
    app.engine._renew_media()
    day = parse_iso(app.post(app.store.rows("posts", order="seq")[1]["id"])["uploaded"]) + timedelta(days=7)
    assert f"next time before {day:%A} {day.day} {day:%B}" in app.alerts(), "never a day that has gone by"


# logins and accounts


def test_disconnect_waits_for_a_post_that_is_almost_out(app):
    """Without the login nobody would ever hear how it ended."""
    post = app.approve("youtube", days=0)
    app.send()
    assert app.post(post)["status"] == "processing"
    with pytest.raises(engine.Refused, match="1 post for YouTube still has to go out"):
        app.engine.disconnect("youtube")
    app.clock.ahead += timedelta(minutes=16)  # it hangs over there
    app.engine.disconnect("youtube")
    app.look()
    assert app.post(post)["status"] == "unsure" and "YouTube is not connected any more" in app.post(post)["detail"]


def test_a_sign_in_without_a_channel_costs_no_posts(app):
    """Signed out with posts waiting, and then the email was picked instead of the channel. That is not another channel."""
    fake = app.fakes["youtube"]
    there, waiting = app.approve("youtube"), app.approve("youtube", app.video("v2", 2), days=3)
    app.store.swap("posts", waiting, {"status": "approved"}, next_try=iso(app.clock.now() + timedelta(minutes=1)))
    app.send()
    assert (app.post(there)["status"], app.post(waiting)["status"]) == ("scheduled", "approved")
    video, fake.videos, fake.no_channel = fake.videos, {}, True  # nobody else can see a private video
    app.clock.ahead += timedelta(minutes=2)
    app.send()
    app.look()
    assert app.post(waiting)["status"] == "approved" and "pick your channel" in app.post(waiting)["detail"]
    assert app.post(there)["status"] == "scheduled" and not (app.post(there)["extra"] or {}).get("elsewhere")
    assert "YouTube is no longer connected. Google gave me an account without" in app.alerts()
    fake.videos, fake.no_channel = video, False
    app.engine.check_connections()
    app.send()
    assert app.post(waiting)["status"] == "scheduled" and len(app.live("youtube")) == 2


def signed_out_note(app):
    """The lines about the login of YouTube, with how loud they are."""
    return [(a["level"], a["text"]) for a in app.engine.state()["alerts"] if a["id"].startswith("lost-youtube")]


QUIET = [("info", f"{engine.WEEKLY} {engine.WHAT_FOR}")]


def test_youtube_signs_everybody_out_after_a_week(app):
    """That is how Google does it with a person's own key, so it is no fault. What YouTube has by then goes out anyway."""
    fake = app.fakes["youtube"]
    first, second = app.approve("youtube", days=9), app.approve("youtube", app.video("v2", 2), days=20)
    app.send(2)
    unseen = lambda: [p["unseen"] for p in app.engine.state()["posts"]]  # noqa: E731
    app.clock.ahead += timedelta(days=7, hours=1)
    app.sign_out("youtube")
    app.engine.check_connections()
    card = app.engine.state()["connections"]["youtube"]
    assert (card["ok"], card["name"], card["detail"]) == (False, "Nova", QUIET[0][1])
    assert signed_out_note(app) == QUIET and len(app.engine.state()["alerts"]) == 1
    assert not re.search(r"Publish app|[\u2013\u2014]| - ", card["detail"])

    app.offline()  # that says nothing new about a login that ran out
    app.engine.check_connections()
    app.look()
    app.reopen()
    assert signed_out_note(app) == QUIET and unseen() == [False, False]

    app.clock.ahead += timedelta(days=5)  # the first one went out by itself, three days ago
    for there in fake.live():
        there["upload"] = "processed"
    for _ in range(3):
        app.look()
        app.clock.ahead += timedelta(minutes=31)
    assert [(app.post(p)["status"], app.post(p)["detail"]) for p in (first, second)] == [("scheduled", None)] * 2
    assert signed_out_note(app) == QUIET and len(app.engine.state()["alerts"]) == 1
    assert unseen() == [True, False], "it should be out, but nobody here can see it"

    app.engine._tend()
    app.sign_out("youtube", False)
    app.engine.check_connections(("youtube",))  # like at the end of a sign-in
    assert app.post(first)["status"] == "scheduled" and unseen() == [False, False], "now somebody can look"
    app.engine._tend()
    assert app.post(first)["status"] == "posted" and app.post(first)["url"].endswith("/vid1")
    assert app.post(second)["status"] == "scheduled" and app.alerts() == "" and len(fake.live()) == 2
    assert unseen() == [False, False]


def test_what_zernio_holds_is_not_called_out(app):
    """That one really waits for the sign-in."""
    app.approve("instagram")
    app.send()
    app.sign_out("instagram")
    app.engine.check_connections()
    app.clock.ahead += timedelta(days=3)
    (post,) = app.engine.state()["posts"]
    assert (post["status"], post["unseen"]) == ("scheduled", False)


def test_a_new_google_key_while_posts_went_out(app):
    """The new key throws the old login away, like Disconnect does. But here a sign-in is still to come, so nobody is asked."""
    posts = [app.approve("youtube", app.video(f"w{n}", n), days=n) for n in (2, 3)]
    app.send(2)
    app.sign_out("youtube")
    app.engine.check_connections()
    app.clock.ahead += timedelta(days=8)
    for there in app.fakes["youtube"].live():
        there["upload"] = "processed"
    secrets.set_json("youtube_client", {"client_id": f"old-{CLIENT_ID}", "client_secret": CLIENT_SECRET})
    app.engine.save_youtube_client({"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET})
    app.look()
    assert signed_out_note(app) == [("error", "YouTube is no longer connected. Press Connect again.")]
    assert {(p["status"], p["unseen"]) for p in app.engine.state()["posts"]} == {("scheduled", True)}
    assert len(app.engine.state()["alerts"]) == 1
    secrets.set_json("youtube_token", {"refresh_token": REFRESH})
    app.sign_out("youtube", False)
    app.engine.check_connections(("youtube",))
    app.look()
    assert {app.post(p)["status"] for p in posts} == {"posted"} and app.alerts() == ""


def test_post_now_when_nobody_noticed_the_sign_out(app):
    """It could not wait for the sign-in like a planned one, so it says so before there is a post."""
    app.sign_out("youtube")
    assert app.engine.state()["connections"]["youtube"]["ok"], "the last look was before that"
    with pytest.raises(engine.Refused, match="YouTube signed you out. It does that every week. Press Connect again next to"):
        app.approve("youtube", days=0)
    assert app.store.count("posts") == 0 and signed_out_note(app) == QUIET
    app.sign_out("youtube", False)
    app.offline()  # that is not signed out: the post waits for the internet
    app.engine.check_connections()
    app.online()
    post = app.approve("youtube", days=0)
    app.send()
    assert app.post(post)["status"] == "processing" and len(app.live("youtube")) == 1


@pytest.mark.parametrize("moment", ["not there yet", "to be taken back"])
def test_signed_out_by_youtube_with_a_post_that_waits(app, moment):
    """Then it does matter, so it is red. And quiet again as soon as nothing waits any more."""
    post = app.approve("youtube")
    if moment == "to be taken back":
        app.break_last_step("youtube", "heard")
        app.reopen()
        app.engine.cancel_post(post)
    app.sign_out("youtube")
    app.send()
    assert app.post(post)["status"] == "approved"
    assert signed_out_note(app) == [("error", f"1 YouTube post is waiting until you press Connect again. {engine.WEEKLY}")]
    why = "YouTube signed you out. It does that every week. Press Connect again next to YouTube. I will try again "
    assert why in app.post(post)["detail"] and "Publish app" not in app.post(post)["detail"]
    if moment == "not there yet":
        app.engine.cancel_post(post)
        assert signed_out_note(app) == QUIET
    app.sign_out("youtube", False)
    app.clock.ahead += timedelta(minutes=1)
    app.engine.check_connections()
    app.send()
    assert app.post(post)["status"] == "cancelled" and signed_out_note(app) == [] and not app.live("youtube")


@pytest.mark.parametrize("trouble", ["another reason", "Facebook", "through Zernio"])
def test_only_the_weekly_sign_out_of_youtube_is_quiet(app, trouble):
    platform = "facebook" if trouble == "Facebook" else "youtube"
    if trouble == "another reason":
        app.fakes["youtube"].no_channel = True
    elif trouble == "Facebook":
        app.sign_out("facebook")
    else:
        app.engine.change_settings({"routes": {"youtube": "zernio"}})
        app.fakes["instagram"].accounts[2]["needsReconnection"] = True
    app.engine.check_connections((platform,))
    (line,) = app.engine.state()["alerts"]
    assert (line["id"], line["level"]) == (f"lost-{platform}", "error")
    assert line["text"].startswith(f"{base.NAMES[platform]} is no longer connected. ") and "every week" not in line["text"]


@pytest.mark.parametrize(("answer", "words"), [
    ({"error": "server_error"}, "Google did not finish the sign-in. Press Connect next to YouTube to try again."),
    ({"error": "access_denied"}, "You pressed Cancel at Google, so nothing changed. Press Connect next to YouTube to try again."),
    ({"code": "4/code"}, youtube.NO_CHANNEL),
])
def test_the_page_google_sends_the_person_back_to(app, answer, words):
    """It says what to press, once. The rest happens in the program, so that is where it sends the person."""
    async def come_back(query):
        door = httpx.ASGITransport(server.create_app(app.engine, 8174, "token"))
        async with httpx.AsyncClient(transport=door) as browser:
            return html.unescape((await browser.get(BACK, params=query)).text)

    asked = dict(parse_qsl(urlsplit(app.engine.connect_youtube(BACK)["url"]).query))
    fake = app.fakes["youtube"]
    fake.code, fake.no_channel = ("4/code", asked["code_challenge"], BACK), "code" in answer
    page = asyncio.run(come_back({**answer, "state": asked["state"]}))
    assert page.endswith(f"<h1>YouTube is not connected yet</h1><p>{words}</p><p>Close this tab and go back to Mr. Postman.</p>")
    assert (app.engine.state()["connections"]["youtube"]["detail"] == words) == ("code" in answer)


def test_a_new_google_key_forgets_what_was_wrong_with_the_old_one(app):
    app.fakes["youtube"].no_channel = True
    app.engine.check_connections()
    card = lambda: app.engine.state()["connections"]["youtube"]  # noqa: E731
    assert card()["detail"] == youtube.NO_CHANNEL and not card()["ok"]
    app.engine.save_youtube_client({"client_id": f"new-{CLIENT_ID}", "client_secret": CLIENT_SECRET})
    assert card()["detail"] == "YouTube is not connected yet. Press Connect next to YouTube."


@pytest.mark.parametrize("platform", ["youtube", "facebook"])
def test_a_planned_post_whose_login_was_thrown_away(app, platform):
    """It goes out by itself over there. After its time somebody has to say so, or it stays planned for ever."""
    post = app.approve(platform)
    app.send()
    app.sign_out(platform)
    app.engine.check_connections()
    app.engine.disconnect(platform)
    app.look()
    assert app.post(post)["status"] == "scheduled" and "waiting for you" not in app.alerts()
    app.clock.ahead += timedelta(days=2, minutes=20)
    app.look()
    assert app.post(post)["status"] == "unsure"
    app.engine.resolve_post(post, {"posted": True})


def test_not_asked_in_the_very_second(app):
    """Posting takes a few minutes, so right at its time nobody could find it there yet."""
    post = app.approve("youtube")
    app.send()
    app.patch.setattr(youtube, "_my_channels", lambda: {"UC2"})
    app.fakes["youtube"].videos = {}
    app.clock.ahead += timedelta(days=2, minutes=5)
    app.look()
    assert app.post(post)["status"] == "scheduled"
    app.clock.ahead += timedelta(minutes=11)
    app.look()
    assert app.post(post)["status"] == "unsure"


def test_an_old_answer_does_not_land_on_a_new_one(app):
    """The switch to Zernio is pressed while the look at the old login is still under way."""
    asked, answered, real = threading.Event(), threading.Event(), youtube.YouTube.check

    def slow(self):
        info = real(self)
        asked.set()
        answered.wait(10)
        return info

    app.patch.setattr(youtube.YouTube, "check", slow)
    look = threading.Thread(target=app.engine.check_connections, args=(("youtube",),))
    switch = threading.Thread(target=app.engine.change_settings, args=({"routes": {"youtube": "zernio"}},))
    look.start()
    assert asked.wait(10)
    switch.start()
    switch.join(1)
    answered.set()
    look.join(10), switch.join(10)
    assert app.engine._connections["youtube"] | {"detail": ""} == {
        "route": "zernio", "ok": True, "lost": False, "detail": "", "name": "@nova", "account": "acc_2"}


@pytest.fixture
def other_login(app):
    """Another Page or channel is connected, or the first one again."""
    page = secrets.get_json("facebook")

    def connect(platform, other=True):
        if platform == "facebook":
            secrets.set_json("facebook", {"page_id": "555000999", "name": "Other", "token": PAGE_TOKEN} if other else page)
        else:
            app.patch.setattr(youtube, "_my_channels", lambda: {"UC2" if other else "UC1"})

    return connect


@pytest.mark.parametrize("platform", ["youtube", "facebook"])
def test_a_post_only_goes_to_the_login_it_was_approved_for(app, other_login, platform):
    post = app.approve(platform)
    other_login(platform)
    app.send()
    assert app.post(post)["status"] == "failed" and "This was for another" in app.post(post)["detail"]
    assert "Leave it" in app.post(post)["detail"] and not app.live(platform)
    other_login(platform, False)
    app.engine.retry_post(post)
    app.send()
    assert app.post(post)["status"] == "scheduled" and len(app.live(platform)) == 1


def test_another_channel_after_the_last_piece(app, other_login):
    """The first channel may have it, and the second one can't tell."""
    post = app.approve("youtube")
    app.break_last_step("youtube", "after")
    app.reopen()
    other_login("youtube")
    app.send()
    assert app.post(post)["status"] == "unsure" and "Look at the old channel" in app.post(post)["detail"]
    assert len(app.live("youtube")) == 1


@everywhere
def test_try_again_while_signed_out(app, platform):
    """Signing in comes first. Without it nobody can look, and the question "is it there?" would be no help."""
    post = app.approve(platform)
    app.send()
    if platform == "youtube":
        app.live(platform)[0]["upload"] = "failed"
    elif platform == "facebook":
        app.live(platform)[0]["broken"] = True
    else:
        app.live(platform)[0].update(status="failed", error={"category": "platform_error", "message": "Something"})
    app.look()
    assert app.post(post)["status"] == "failed"
    app.sign_out(platform)
    with pytest.raises(engine.Refused, match="Connections"):
        app.engine.retry_post(post)
    assert app.post(post)["status"] == "failed"


# a post on a day that has gone by


def test_after_try_again_the_calendar_shows_today(app):
    """Zernio keeps the old time of a post it sends again."""
    post = broken(app, hours=1)
    app.clock.ahead += timedelta(hours=20)
    app.engine.retry_post(post)
    app.send()
    app.store.update("posts", post, status="processing")  # over there it takes a few minutes
    app.look()
    assert app.post(post)["status"] == "posted"
    assert app.clock.now() - parse_iso(app.post(post)["at"]) < timedelta(minutes=5)


# the Mac's own question about the keys


@pytest.fixture
def keychain(app):
    """All keys are in the Mac's Keychain, and somebody pressed Deny when it asked."""
    kept, box = secrets._read(), types.SimpleNamespace(deny=True, asked=0)

    def get_password(*_):
        box.asked += 1
        if box.deny:
            raise RuntimeError("denied")
        return json.dumps(kept)

    app.patch.setitem(sys.modules, "keyring", types.SimpleNamespace(get_password=get_password))
    app.patch.setattr(secrets, "_on_mac", lambda: True)
    app.patch.setattr(secrets, "_held", None)
    app.patch.setattr(youtube, "_access", ("", "", 0.0))
    secrets._write({})
    return box


@pytest.mark.parametrize("ahead", [{"days": 2}, {"days": 0}])
def test_one_deny_loses_nothing(app, keychain, ahead):
    app.engine._read_key("zernio")
    posts = [app.approve(p, **ahead) for p in base.PLATFORMS]
    for _ in range(7):
        app.send(5)
        app.engine.check_connections()
        app.clock.ahead += timedelta(minutes=31)
    assert {app.post(p)["status"] for p in posts} == {"approved"} and keychain.asked == 1
    here = app.engine.state()
    assert all(c["ok"] for c in here["connections"].values()) and all(here["keys"][k] for k in ("zernio", "facebook"))
    assert app.alerts().count(secrets.REFUSED) == 1 and "no longer connected" not in app.alerts()
    with pytest.raises(engine.Refused, match="did not let me read your keys"):
        app.engine.connect_zernio("tiktok")
    keychain.deny = False
    app.engine._refresh_wanted.set()  # Check again
    app.engine._tend()
    assert keychain.asked == 2 and secrets.REFUSED not in app.alerts()
    app.send(4)
    assert {app.post(p)["status"] for p in posts} <= {"scheduled", "processing", "posted"}
    assert all(len(app.live(p)) == 1 for p in base.PLATFORMS)


# the program itself breaks


def test_a_fault_of_our_own_before_anything_left(app):
    """The notes say that nothing is out, so there is nothing to ask."""
    app.patch.setattr(zernio.Zernio, "_upload", lambda *a: 1 / 0)
    post = app.approve("instagram")
    app.send()
    assert app.post(post)["status"] == "failed"
    assert app.post(post)["detail"] == "Something broke while sending this to Instagram. Press Try again."

    def cancelled(*a):
        app.engine.cancel_post(post)
        return 1 / 0

    app.patch.setattr(zernio.Zernio, "_upload", cancelled)
    app.engine.retry_post(post)
    app.send()
    assert (app.post(post)["status"], app.post(post)["detail"]) == ("cancelled", STOPPED)


@pytest.mark.parametrize("cancel", [True, False])
def test_a_fault_of_our_own_right_after_it_left(app, cancel):
    """A cancel is not forgotten over that."""
    post, keep = app.approve("instagram"), zernio.Zernio._keep

    def fault(*a):
        if cancel:
            app.engine.cancel_post(post)
        return 1 / 0

    app.patch.setattr(zernio.Zernio, "_keep", fault)
    app.send()
    app.patch.setattr(zernio.Zernio, "_keep", keep)
    if not cancel:
        assert app.post(post)["status"] == "unsure" and "Look on Instagram" in app.post(post)["detail"]
        return
    assert app.engine.state()["posts"][0]["cancelling"] and "could not take this back yet" in app.post(post)["detail"]
    app.clock.ahead += timedelta(minutes=1)
    app.send()
    assert app.post(post)["status"] == "cancelled" and not app.live("instagram")


def test_quit_tells_what_is_left(app):
    post = app.approve("youtube")
    app.break_last_step("youtube", "after")
    app.reopen()
    app.engine.cancel_post(post)
    with pytest.raises(engine.Refused, match=r"^1 post still has to be taken back\. Keep Mr\. Postman open"):
        app.engine.quit(False)
    app.approve("instagram"), app.approve("facebook")
    with pytest.raises(engine.Refused, match=r"^2 posts still have to be uploaded\. 1 post still has to be taken back\. "):
        app.engine.quit(False)


def test_quit_does_not_wait_for_a_sign_in(app):
    """"Keep Mr. Postman open until that is done", at every close, while only Connect again helps."""
    posts = [app.approve("instagram", app.video(f"m{n}", n), days=n + 1) for n in range(3)]
    app.fakes["instagram"].accounts[0]["needsReconnection"] = True
    app.send(3)
    assert app.engine.state()["jobs"]["sending"] == 0 and app.engine.quit(False) == {"ok": True}
    app.store.update("posts", posts[0], status="sending")  # one that is on its way right now does end
    with pytest.raises(engine.Refused, match=r"^1 post still has to be uploaded\. Keep"):
        app.engine.quit(False)
    app.store.update("posts", posts[0], status="approved")
    app.approve("youtube")
    assert app.engine.state()["jobs"]["sending"] == 1
    with pytest.raises(engine.Refused, match=r"^1 post still has to be uploaded\. Keep"):
        app.engine.quit(False)


# Zernio's list is a little behind


@pytest.mark.parametrize("tries", [1, 2])
def test_a_look_that_comes_too_early(app, tries):
    """Closed right after the last request, and opened again at once: the post is there, but not in the list yet. Taken
    for "nothing is there", it was made a second time when the Mac came back two days later."""
    fake, post, left = app.fakes["instagram"], app.approve("instagram"), [tries]

    def last_step(method, url, **kw):
        if (method, url[-6:]) != ("POST", "/posts"):
            return app.real(method, url, **kw)
        left[0] -= 1
        if left[0]:  # a minute without an answer, and it never got there
            app.clock.ahead += timedelta(seconds=50)
            raise base.Lost(True)
        app.real(method, url, **kw)
        raise Crash

    app.patch.setattr(base, "call", last_step)
    with pytest.raises(Crash):
        app.send()
    app.reopen()

    def behind(method, url, **kw):
        if "/accounts" in url:
            raise base.Lost(False)
        answer = app.real(method, url, **kw)
        if (method, url[-6:]) == ("GET", "/posts") and app.clock.now() < fake.live()[0]["made"] + timedelta(seconds=30):
            answer.data["data"] = []
        return answer

    app.patch.setattr(base, "call", behind)
    app.send()
    app.online()
    app.clock.ahead += timedelta(hours=25)
    fake.replays.clear()  # Zernio knows a key for a day
    app.send()
    assert app.post(post)["status"] == "scheduled" and len(app.live("instagram")) == 1


def test_a_lost_answer_and_then_a_no(app):
    """The no is about the second try. The first one is there, only not in the list yet, so Cancel has to reach it."""
    fake, post = app.fakes["instagram"], app.approve("instagram")
    fake.plan = {"GET /v2/posts": (200, {"data": []}),
                 "POST /v2/posts": [None, (429, {}, {"retry-after": "3600"})]}

    def call(method, url, **kw):
        answer = app.real(method, url, **kw)
        if (method, url[-6:]) == ("POST", "/posts") and answer.ok:
            raise base.Lost(True)
        return answer

    app.patch.setattr(base, "call", call)
    app.send()
    assert not fake.plan and len(app.live("instagram")) == 1
    app.engine.cancel_post(post)
    app.send()
    assert app.post(post)["status"] == "cancelled" and not app.live("instagram")


# "Not there, leave it"


NOT_THERE = {"posted": False, "leave": True}


@pytest.mark.parametrize("platform", ["youtube", "facebook"])
def test_not_there_and_not_wanted(app, platform):
    """Its login was thrown away, so nobody here can look, and "Send again" only came back with the same question."""
    post = app.approve(platform)
    app.send()
    app.sign_out(platform)
    app.engine.check_connections()
    app.engine.disconnect(platform)
    app.clock.ahead += timedelta(days=2, minutes=20)
    app.look()
    app.engine.resolve_post(post, {"posted": False})
    app.send()
    assert app.post(post)["status"] == "unsure" and "no longer connected" not in app.alerts(), "nobody misses it"
    app.clock.ahead += timedelta(minutes=16)
    assert app.engine.resolve_post(post, NOT_THERE)["cancelling"]
    app.send()
    assert app.post(post)["status"] == "cancelled" and app.alerts() == ""
    assert app.engine.delete_video("v1") == {"ok": True}


def test_cancelled_and_nobody_knows_whether_it_is_out(app):
    """The person looks: it is not there. Sending it was the only way on."""
    fake, post = app.fakes["instagram"], app.approve("instagram", days=0)
    app.send()
    fake.live()[0].update(status="failed", error=NO_ANSWER)
    app.look()
    assert app.post(post)["status"] == "unsure"
    app.engine.resolve_post(post, NOT_THERE)
    app.send()
    assert app.post(post)["status"] == "cancelled" and not app.live("instagram")
    assert "POST /v2/posts/ID/retries" not in fake.calls and fake.calls.count("POST /v2/posts") == 1


@pytest.mark.parametrize("answer", ["signed in", "its time is over"])
@everywhere
def test_not_there_yet_is_not_never(app, platform, answer):
    """Nobody can see a planned post before its time. So it is looked for and taken back like after any other cancel."""
    post = app.approve(platform)
    app.break_last_step(platform, "after")
    app.reopen()
    app.sign_out(platform)
    app.send()
    assert app.post(post)["status"] == "unsure" and len(app.live(platform)) == 1
    app.engine.resolve_post(post, NOT_THERE)
    app.send()
    assert app.post(post)["status"] == "approved" and "is not cancelled on" in app.alerts()
    if answer == "its time is over":
        app.clock.ahead += timedelta(days=2, minutes=20)
        app.send()
        if platform in ("youtube", "facebook"):  # now it can be seen, so what was said before that is asked once more
            assert app.post(post)["status"] == "unsure" and "may or may not be on" in app.alerts()
            app.engine.resolve_post(post, NOT_THERE)
            app.send()
            assert app.post(post)["status"] == "cancelled" and app.engine.delete_video("v1") == {"ok": True}
            return
        app.live(platform)[0]["leg"] = {"hold": {"reason": "account_inactive"}}  # and sends it after the next sign-in
        assert app.post(post)["status"] == "approved"
    app.sign_out(platform, False)
    app.clock.ahead += timedelta(minutes=31)
    app.send()
    assert app.post(post)["status"] == "cancelled" and "is not cancelled on" not in app.alerts()
    assert not app.live(platform)


def test_not_there_yet_on_another_channel(app):
    """"Cancelled before it went out", said the app, and the video was public on the old channel."""
    post = app.approve("youtube")
    app.break_last_step("youtube", "after")
    app.reopen()
    app.patch.setattr(youtube, "_my_channels", lambda: {"UC2"})
    app.send()
    assert app.post(post)["status"] == "unsure"
    app.engine.resolve_post(post, NOT_THERE)
    app.send()
    app.clock.ahead += timedelta(days=2, minutes=20)
    app.send()
    assert app.live("youtube") and app.post(post)["status"] == "unsure" and not app.post(post)["cancel"]
    app.engine.resolve_post(post, {"posted": True})
    assert app.post(post)["status"] == "posted" and app.alerts() == ""


# a whole month to upload, and something is wrong


CARD = (402, {"error": {"code": "payment_required", "details": {"paymentReason": "card_verification_required"}}})


@pytest.mark.parametrize("trouble", ["signed out", "card", "parked"])
def test_a_month_waits_until_it_is_put_right(app, trouble):
    """All of them turned red within a minute, each with its own Try again."""
    fake = app.fakes["instagram"]
    posts = [app.approve("instagram", app.video(f"m{n}", n), days=n + 1) for n in range(4)]
    app.send()
    if trouble == "card":
        fake.plan = {"POST /v2/posts": [CARD] * 6}
    elif trouble == "parked":
        fake.accounts[0]["status"] = "parked"
    else:
        fake.accounts[0]["needsReconnection"] = True
    app.send(3)
    assert [app.post(p)["status"] for p in posts] == ["scheduled", "approved", "approved", "approved"]
    said = app.alerts()
    assert "did not go out" not in said and "Keep Mr. Postman open" not in said
    if trouble != "signed out":
        assert ("3 videos not uploaded yet. " + ("Zernio wants to check your card" if trouble == "card" else
                "Your Instagram account is parked in Zernio. Turn it back on at zernio.com. I will try again")) in said
        app.clock.ahead += timedelta(hours=1)
        app.send(3)
    else:
        assert "Instagram is no longer connected" in said and "not uploaded yet" not in said
        fake.accounts[0]["needsReconnection"] = False
        app.engine.check_connections()  # and they go on right away
    fake.plan, fake.accounts[0]["status"] = {}, "connected"
    app.clock.ahead += timedelta(hours=0 if trouble == "signed out" else 1)
    app.send(3)
    assert {app.post(p)["status"] for p in posts} == {"scheduled"} and len(app.live("instagram")) == 4


@pytest.mark.parametrize("trouble", ["signed out", "parked"])
def test_connected_again_it_does_not_ask_for_that_any_more(app, trouble):
    """Until the last one was uploaded it said "Press Connect again", to somebody who just did."""
    account = app.fakes["instagram"].accounts[0]
    posts = [app.approve("instagram", app.video(f"m{n}", n), days=n + 5) for n in range(3)]
    account.update({"needsReconnection": True} if trouble == "signed out" else {"status": "parked"})
    for _ in range(5):
        app.send(3)
        app.clock.ahead += timedelta(minutes=31)
    app.engine.check_connections()
    account.update(status="connected", needsReconnection=False)
    app.engine.check_connections()
    assert app.alerts() == "Keep Mr. Postman open until uploading finishes: 3 videos to go."
    app.send(3)
    assert {app.post(p)["status"] for p in posts} == {"scheduled"} and len(app.live("instagram")) == 3


def test_connected_again_while_one_is_being_taken_back(app):
    post = app.approve("instagram")
    app.break_last_step("instagram", "after")
    app.reopen()
    app.fakes["instagram"].accounts[0]["needsReconnection"] = True
    app.engine.check_connections()
    app.engine.cancel_post(post)
    said = app.post(post)["detail"]
    app.fakes["instagram"].accounts[0]["needsReconnection"] = False
    app.engine.check_connections()
    assert app.post(post)["cancel"] and app.post(post)["detail"] == said == "Looking whether it is on Instagram already, to take it back."
    app.send()
    assert app.post(post)["status"] == "cancelled" and not app.live("instagram")


def test_signed_out_until_it_is_too_late(app):
    post = app.approve("instagram", hours=1)
    app.fakes["instagram"].accounts[0]["needsReconnection"] = True
    for _ in range(9):
        app.send()
        app.clock.ahead += timedelta(minutes=31)
    assert app.post(post)["status"] == "failed" and "Press Connect again" in app.post(post)["detail"]
    assert not app.live("instagram")


def test_a_broken_login_with_posts_still_to_upload(app):
    """"Cancel or wait for that first" was no help: waiting changes nothing."""
    app.approve("youtube")
    app.sign_out("youtube")
    app.send()
    with pytest.raises(engine.Refused, match="still has to go out. Press Connect again to keep it, or cancel it first"):
        app.engine.disconnect("youtube")


def test_it_says_why_nothing_goes_up(app):
    """"Keep Mr. Postman open until uploading finishes" helps nobody when Zernio is down for a day."""
    app.approve("instagram")
    app.offline()
    for _ in range(5):
        assert "Keep Mr. Postman open until uploading finishes: 1 video to go." in app.alerts()
        app.send()
        app.clock.ahead += timedelta(minutes=31)
    assert "1 video not uploaded yet. Couldn't reach Zernio." in app.alerts() and "Keep Mr." not in app.alerts()


def test_one_that_is_stuck_does_not_speak_for_the_others(app):
    """"6 videos not uploaded yet. Facebook wants a break", while five of them were going up to Instagram."""
    fake = app.fakes["facebook"]
    app.approve("facebook", days=1)
    fake.plan = {"POST /v27.0/ID/video_reels": [fake.error(4)] * 40}
    for _ in range(5):
        app.send()
        app.clock.ahead += timedelta(minutes=90)
    for n in range(5):
        app.approve("instagram", app.video(f"m{n}", n), days=n + 5)
    assert "1 video not uploaded yet. Facebook" in app.alerts()
    assert "Keep Mr. Postman open until uploading finishes: 5 videos to go." in app.alerts()


# waiting videos that can't be uploaded again


def test_no_uploads_for_an_account_that_is_signed_out(app):
    """Zernio refuses the new copy afterwards, so it was uploaded again and again for nothing."""
    fake = app.fakes["instagram"]
    held(app, (12, 13))
    app.clock.ahead += timedelta(days=3)
    fake.calls.clear()
    app.engine._renew_media()
    assert not fake.calls and "Open Mr. Postman once a week" not in app.alerts()
    fake.accounts[0]["needsReconnection"] = False
    app.engine.check_connections()
    app.engine._renew_media()
    assert fake.calls.count("PATCH /v2/posts/ID") == 2 and "Open Mr. Postman once a week" in app.alerts()


@pytest.mark.parametrize("asleep", [0, 9])
def test_signed_out_while_waiting_videos_are_uploaded_again(app, asleep):
    """All of them went up for nothing. And after the sign-in nothing happened for six hours, "keep open" was gone, and
    Zernio dropped the videos."""
    fake = app.fakes["instagram"]
    posts = [app.approve("instagram", app.video(f"w{n}", n), days=8 + n) for n in range(4)]
    app.send(4)
    app.clock.ahead += timedelta(days=6, hours=15)
    before = [app.post(p)["uploaded"] for p in posts]

    def sign_out():
        app.clock.ahead += timedelta(hours=asleep)
        fake.accounts[0]["needsReconnection"] = True

    app.on_upload(sign_out)
    fake.plan = {"PATCH /v2/posts/ID": [fake.error(409, "account_reconnect_required")] * 5}
    app.engine._tend()
    assert "Instagram is no longer connected. Instagram signed Zernio out. Press Connect again" in app.alerts()
    app.engine._tend()
    assert fake.calls.count("PATCH /v2/posts/ID") == 1 and app.engine.quit(False) == {"ok": True}

    fake.plan = {}
    assert app.engine.connect_zernio("instagram")["url"]
    fake.accounts[0]["needsReconnection"] = False
    app.engine.check_connections()
    assert "Keep Mr. Postman open for now. I am uploading the videos of 4 waiting posts again" in app.alerts()
    with pytest.raises(engine.Refused, match=r"^4 posts still have to be uploaded\."):
        app.engine.quit(False)
    app.engine._tend()
    assert all(app.post(p)["uploaded"] != old for p, old in zip(posts, before, strict=True))
    assert {app.post(p)["status"] for p in posts} == {"scheduled"} and len(app.live("instagram")) == 4
    assert "Keep Mr. Postman open" not in app.alerts() and "no longer connected" not in app.alerts()


def test_a_waiting_video_for_an_account_from_before(app):
    """Zernio refuses it because that one is signed out. The one on the screen works, and its posts go on."""
    fake, old = app.fakes["instagram"], app.approve("instagram", days=20)
    app.send()
    fake.accounts[0] = {**fake.account("instagram", "acc_9"), "username": "new_me"}
    app.engine.check_connections()
    new = app.approve("instagram", app.video("v2"), days=9)
    app.clock.ahead += timedelta(days=6)
    fake.plan = {"PATCH /v2/posts/ID": [fake.error(409, "account_reconnect_required")] * 5}
    app.engine._renew_media()
    app.engine._renew_media()
    assert fake.calls.count("PATCH /v2/posts/ID") == 1, "and not again and again"
    assert app.engine.state()["connections"]["instagram"]["ok"] and "no longer connected" not in app.alerts()
    app.send()
    assert (app.post(old)["status"], app.post(new)["status"]) == ("scheduled", "scheduled")
    assert app.live("instagram")[-1]["account"] == "acc_9"


def test_a_waiting_video_whose_file_is_gone(app):
    """It can't be uploaded again, and opening the app once a week does not help."""
    for platform in ("tiktok", "instagram"):
        app.approve(platform, days=9)
    app.approve("instagram", app.video("v2"), days=9)
    app.send(3)
    file = app.engine.paths.videos_dir() / "v1.mp4"
    data = file.read_bytes()
    file.unlink()
    assert ("The file for “v1” is gone from your Videos folder. Put it back, or its Instagram and TikTok posts may not go "
            "out.") in app.alerts() and "Open Mr. Postman once a week" in app.alerts()
    (app.engine.paths.videos_dir() / "v2.mp4").unlink()
    assert "2 videos are gone from your Videos folder. Put them back, or their" in app.alerts()
    assert "Open Mr. Postman once a week" not in app.alerts()
    file.write_bytes(data)
    assert "The file for “v2”" in app.alerts() and "its Instagram post may not go out" in app.alerts()


def test_the_way_out_when_the_file_is_gone(app):
    """"Press New version on it" is no way out while the same video is planned somewhere else."""
    post, planned = broken(app), app.approve("youtube")
    app.send()
    (app.engine.paths.videos_dir() / "v1.mp4").unlink()
    with pytest.raises(engine.Refused, match="Put it back, then press Try again. Or press Leave it."):
        app.engine.retry_post(post)
    assert app.post(planned)["status"] == "scheduled"
    app.approve("facebook", app.video("v2"))
    (app.engine.paths.videos_dir() / "v2.mp4").unlink()
    app.send()
    assert "Put it back, then press Try again. Or press Leave it." in app.alerts()


# a move whose answer got lost, and a login that is gone


def test_moved_then_signed_out(app):
    """Zernio has the new day, the calendar still the old one. It is not late, so it is not taken back."""
    fake, post = app.fakes["instagram"], app.approve("instagram", hours=5)
    app.send()

    def call(method, url, **kw):
        answer = app.real(method, url, **kw)
        if method == "PATCH":
            raise base.Lost(True)
        return answer

    app.patch.setattr(base, "call", call)
    with pytest.raises(engine.Refused, match="did not let me move this"):
        app.engine.move_post(post, {"when": (app.clock.now() + timedelta(days=6)).isoformat()})
    app.online()
    fake.accounts[0]["needsReconnection"] = True
    fake.live()[0]["leg"] = {"hold": {"reason": "account_inactive"}}
    app.clock.ahead += timedelta(hours=20)
    app.look()
    assert app.post(post)["status"] == "scheduled" and len(fake.live()) == 1
    assert parse_iso(app.post(post)["at"]) > app.clock.now() + timedelta(days=5)


@pytest.mark.parametrize("act", ["cancel", "move"])
@pytest.mark.parametrize("platform", ["youtube", "facebook"])
def test_a_button_that_finds_the_login_gone(app, platform, act):
    """It said to press Connect again, but Connections still showed the platform as connected, without that button."""
    post = app.approve(platform)
    app.send()
    app.sign_out(platform)
    with pytest.raises(engine.Refused, match="did not let me"):
        if act == "cancel":
            app.engine.cancel_post(post)
        else:
            app.engine.move_post(post, {"when": (app.clock.now() + timedelta(days=4)).isoformat()})
    assert not app.engine.state()["connections"][platform]["ok"] and LOST(platform) in app.alerts()


def test_the_mac_said_no_and_nothing_was_there(app, keychain):
    """The Zernio key went into the file and works. YouTube and Facebook were never set up, so no key is missing."""
    app.store.set_setting("_keys", {})
    app.engine._connections.clear()
    app.engine._read_key("zernio")
    app.engine.save_key("zernio", {"value": ZERNIO_KEY})
    app.engine.check_connections()
    here = app.engine.state()
    assert here["connections"]["instagram"]["ok"] and here["alerts"] == []
    assert here["connections"]["youtube"]["detail"] == "YouTube is not connected yet."
