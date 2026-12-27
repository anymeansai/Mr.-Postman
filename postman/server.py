"""The local web server: checks who is asking, reads what they send, hands it to the engine.

Only this Mac can reach it, and only its own page can change anything: the Host check stops other websites from
pointing their name at us, and the token (known only to our page) stops them from pressing our buttons.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import html
import json
import logging
import mimetypes
import re
from collections.abc import Callable
from pathlib import Path

from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from postman import DEVICE, VERSION
from postman.engine import Engine, Refused, plain
from postman.store import new_id

log = logging.getLogger("postman")

UI = Path(__file__).parent / "ui"
FONTS = Path(__file__).parent / "fonts"
JSON_LIMIT = 1 << 20
FIELD_LIMIT = 64 << 10
TROUBLE = 2000, 30  # an error in the page: how much of it goes into the log, and how many of them before that is enough
BACK = "Close this tab and go back to Mr. Postman."
OOPS = "Something went wrong in here. Try again. If it keeps happening, quit Mr. Postman and open it again."

# Spelled out because Safari is strict and the tables on different Macs differ. A .mov is close enough to
# an .mp4 that calling it one is what makes Chrome play it.
TYPES = {
    ".mp4": "video/mp4", ".mov": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".aif": "audio/aiff", ".aiff": "audio/aiff", ".flac": "audio/flac",
    ".m4a": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg",
    ".jpg": "image/jpeg", ".png": "image/png", ".svg": "image/svg+xml", ".ico": "image/x-icon",
    ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".ttf": "font/ttf", ".woff2": "font/woff2",
}


class Guard:
    """In front of everything, so no route can forget it."""

    def __init__(self, app, port: int, token: str):
        self.app, self.token = app, token.encode()
        self.hosts = {f"127.0.0.1:{port}".encode(), f"localhost:{port}".encode()}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        refusal = None
        if headers.get(b"host", b"").lower() not in self.hosts:
            refusal = "Open Mr. Postman at its own address."
        elif scope["method"] not in ("GET", "HEAD") and not hmac.compare_digest(headers.get(b"x-postman", b""), self.token):
            refusal = "This page is out of date. Reload it and try again."

        async def guarded(message):
            if message["type"] == "http.response.start":
                message["headers"] = [
                    *message["headers"], (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"),
                    (b"cross-origin-resource-policy", b"same-origin"), (b"x-frame-options", b"DENY")]
            await send(message)

        app = JSONResponse({"error": refusal}, 403) if refusal else self.app
        try:
            await app(scope, receive, guarded)
        except Exception:
            pass  # already logged and answered by `broken` below; Starlette passes it on so a server can print it


# ---------------------------------------------------------------- reading what came in


async def read_json(request: Request) -> dict:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > JSON_LIMIT:
            raise Refused("That is too much text.", 413)
    try:
        data = json.loads(body or b"{}")
        json.dumps(data, allow_nan=False)  # a number that is none would be kept, and nobody could be shown it again
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise Refused("I did not understand that. Reload the page and try again.")
    return data


class Upload:
    """A form with files in it, written straight to disk as it comes in, so a 4 GB clip needs no memory."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.fields: dict[str, str] = {}
        self.files: list[tuple[str, str, Path]] = []  # field, name as sent, where it is now
        self._headers: dict[str, bytes] = {}
        self._name = self._value = b""
        self._field = ""
        self._file = None
        self._text = b""
        self._done = False

    async def read(self, request: Request) -> "Upload":
        kind, options = parse_options_header(request.headers.get("content-type", ""))
        if kind != b"multipart/form-data" or b"boundary" not in options:
            raise Refused("No file came in. Choose the file again.")
        parser = MultipartParser(options[b"boundary"], {
            "on_part_begin": self._begin, "on_header_field": self._header_name, "on_header_value": self._header_value,
            "on_header_end": self._header_end, "on_headers_finished": self._open, "on_part_data": self._data,
            "on_part_end": self._close, "on_end": self._end})
        problem = None
        async for chunk in request.stream():
            if problem:
                continue  # hear the browser out, or it reports "network error" instead of our answer
            try:
                parser.write(chunk)
            except (ValueError, OSError, Refused) as trouble:
                problem = trouble
        if isinstance(problem, ValueError) or not (problem or self._done):
            problem = Refused("That upload did not arrive in one piece. Try again.")
        if problem:
            raise problem
        return self

    def clean(self) -> None:
        if self._file:
            self._file.close()
        for _, _, path in self.files:
            path.unlink(missing_ok=True)

    def first(self, field: str) -> tuple[Path, str] | None:
        return next(((path, name) for f, name, path in self.files if f == field and path.stat().st_size), None)

    def _begin(self):
        self._headers, self._text, self._file = {}, b"", None

    def _header_name(self, data, start, end):
        self._name += data[start:end]

    def _header_value(self, data, start, end):
        self._value += data[start:end]

    def _header_end(self):
        self._headers[self._name.lower().decode("latin-1")] = self._value
        self._name = self._value = b""

    def _open(self):
        _, options = parse_options_header(self._headers.get("content-disposition", b""))
        self._field = options.get(b"name", b"").decode("utf-8", "replace")
        if b"filename" in options:
            path = self.folder / new_id()  # their name is never used as a path
            self.files.append((self._field, options[b"filename"].decode("utf-8", "replace"), path))
            self._file = path.open("xb")

    def _data(self, data, start, end):
        if self._file:
            self._file.write(data[start:end])
        elif len(self._text) + end - start > FIELD_LIMIT:
            raise Refused("That is too much text.", 413)
        else:
            self._text += data[start:end]

    def _close(self):
        if self._file:
            self._file.close()
            self._file = None
        else:
            self.fields[self._field] = self._text.decode("utf-8", "replace")

    def _end(self):
        self._done = True


# ---------------------------------------------------------------- answers


def send_file(path: str | Path | None, missing: str, keep: str = "no-cache") -> Response:
    """Understands Range, which Safari insists on. no-cache = always ask whether it changed."""
    if not path or not Path(path).is_file():
        raise Refused(missing, 404)
    kind = TYPES.get(Path(path).suffix.lower()) or mimetypes.guess_type(str(path))[0]
    return FileResponse(path, media_type=kind, headers={"cache-control": keep})


def send_picture(find: Callable[[], str | Path | None], missing: str) -> Response:
    """For the small pictures that are drawn anew now and then. The old file can be gone in the moment between finding it and
    opening it, so it is read here, and when it is gone the new one is asked for."""
    for _ in range(5):
        path = find()
        if not path:
            break
        with contextlib.suppress(FileNotFoundError):
            return Response(Path(path).read_bytes(), media_type="image/jpeg", headers={"cache-control": "no-cache"})
    raise Refused(missing, 404)


def policy(page: str) -> str:
    """Only scripts that were in our own page may run, each known by its fingerprint."""
    scripts = re.findall(r"<script(?![^>]*\ssrc\s*=)[^>]*>(.*?)</script\s*>", page, re.S | re.I)
    prints = "".join(f" 'sha256-{base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()}'" for s in scripts)
    return ("default-src 'none'; connect-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
            f"font-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'{prints}; "
            "manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def small_page(title: str, *lines: str) -> HTMLResponse:
    page = (f"<!doctype html><meta charset=utf-8><title>{html.escape(title)}</title>"
            "<body style='font:20px system-ui;background:#0d0d11;color:#fff;max-width:32em;margin:15vh auto;padding:0 1em'>"
            f"<h1>{html.escape(title)}</h1>" + "".join(f"<p>{html.escape(line)}</p>" for line in lines))
    return HTMLResponse(page, headers={"content-security-policy": policy(page), "cache-control": "no-store"})


def create_app(engine: Engine, port: int, token: str, on_quit: Callable[[], None] = lambda: None) -> Guard:
    routes: list[Route] = []

    def route(method: str, path: str):
        def add(fn):
            async def endpoint(request: Request) -> Response:
                answer = await fn(request)
                if isinstance(answer, Response):
                    return answer
                return JSONResponse(answer, headers={"cache-control": "no-store"})
            routes.append(Route(path, endpoint, methods=[method]))
            return fn
        return add

    def simple(method: str, path: str, act: Callable):
        """For everything that is "JSON in, one engine call, JSON out". The call may take a while, so not on this thread."""
        async def run(request: Request):
            body = [await read_json(request)] if method not in ("GET", "DELETE") else []
            return await run_in_threadpool(act, *request.path_params.values(), *body)
        route(method, path)(run)

    def asked(path: str, act: Callable):
        """The same for a file or a picture whose address says more after the question mark."""
        async def run(request: Request):
            return await run_in_threadpool(act, *request.path_params.values(), dict(request.query_params))
        route("GET", path)(run)

    async def uploaded(request: Request, act: Callable):
        upload = Upload(engine.uploads)
        try:
            await upload.read(request)
            return await run_in_threadpool(act, upload)
        finally:
            upload.clean()

    # the page

    @route("GET", "/")
    async def index(request: Request):
        try:
            page = (UI / "index.html").read_text("utf-8")
        except OSError:
            return small_page("A part is missing",
                              "The screen of Mr. Postman is not where it should be. Install Mr. Postman again.")
        page = page.replace("__TOKEN__", token)
        if DEVICE != "Mac":  # the page is written for a Mac; what makes no sense elsewhere is marked .on-mac
            page = re.sub(r"\bMac\b", DEVICE, page).replace("<html ", f'<html data-on="{DEVICE}" ', 1)
        return HTMLResponse(page, headers={"content-security-policy": policy(page), "cache-control": "no-store"})

    @route("GET", "/api/hello")
    async def hello(request: Request):
        return {"app": "mr-postman", "version": VERSION}

    simple("GET", "/api/state", engine.state)

    told: list[str] = []

    def page_broke(said: dict) -> dict:
        """The page stumbled over itself. That goes where all other errors go, but a page that keeps falling may not fill the disk."""
        long, most = TROUBLE
        words, where = (" ".join(str(said.get(key) or "").split()) for key in ("what", "where"))  # one line, whatever is in it
        if words and len(told) < most:
            told.append(words)
            log.error("The page broke at %s: %s", where[:200] or "?", words[:long])
        return {}

    simple("POST", "/api/trouble", page_broke)

    # songs

    @route("POST", "/api/songs")
    async def add_song(request: Request):
        def act(up: Upload):
            song, cover = up.first("file"), up.first("cover")
            if not song:
                raise Refused("Choose a song first.")
            return engine.add_song(*song, title=up.fields.get("title", ""), artist=up.fields.get("artist", ""),
                                   cover=cover[0] if cover else None)
        return await uploaded(request, act)

    @route("POST", "/api/songs/{id}/cover")
    async def set_cover(request: Request):
        def act(up: Upload):
            cover = up.first("file") or up.first("cover")
            if not cover:
                raise Refused("Choose a picture first.")
            return engine.set_cover(request.path_params["id"], cover[0])
        return await uploaded(request, act)

    simple("PATCH", "/api/songs/{id}", engine.change_song)
    simple("POST", "/api/songs/{id}/beat", engine.change_beat)
    simple("DELETE", "/api/songs/{id}", engine.delete_song)
    simple("GET", "/api/songs/{id}/audio", lambda id: send_file(
        engine.song_file(id, "audio"), "The song file is gone from your Songs folder. Add the song again."))
    simple("GET", "/api/songs/{id}/cover",
           lambda id: send_file(engine.song_file(id, "cover"), "This song has no cover art yet."))
    asked("/api/songs/{id}/art.png", lambda id, wish: Response(
        engine.art_png(id, wish), media_type="image/png", headers={"cache-control": "no-cache"}))  # the artwork may change

    # clips

    simple("GET", "/api/clips", lambda: [engine.clip_view(c) for c in engine.clips()])

    @route("POST", "/api/clips")
    async def add_clips(request: Request):
        def act(up: Upload):
            if not up.files:
                raise Refused("Choose some video files first.")
            return engine.add_clips([(path, name) for _, name, path in up.files])
        return await uploaded(request, act)

    simple("POST", "/api/clips/downloads", lambda body: engine.grab_downloads())
    simple("DELETE", "/api/clips/{id}", engine.delete_clip)
    simple("GET", "/api/clips/{id}/thumb", lambda id: send_file(
        engine.clip(id)["thumb"], "This clip has no picture.", "max-age=86400"))  # a changed clip gets a new id
    simple("GET", "/api/clips/{id}/file", lambda id: send_file(engine.clip(id)["path"], "That clip is gone."))

    @route("GET", "/api/stock")
    async def stock(request: Request):
        return await run_in_threadpool(engine.see_stock, request.query_params.get("q"))

    simple("POST", "/api/stock/{id}", engine.skip_stock)
    simple("GET", "/api/stock/{id}/thumb", lambda id: send_file(
        engine.stock_picture(id), "This clip has no picture right now.", "max-age=86400"))

    # videos and posts

    simple("POST", "/api/batches", engine.make_batch)
    simple("GET", "/api/videos/{id}/file", lambda id: send_file(
        engine.video_file(id, "path"), "The video file is gone from your Videos folder. Press New version to make it again."))
    simple("GET", "/api/videos/{id}/thumb",
           lambda id: send_picture(lambda: engine.video_file(id, "thumb"), "This video has no picture yet."))
    simple("PATCH", "/api/videos/{id}", engine.change_video)
    simple("POST", "/api/videos/{id}/remix", lambda id, body: engine.remix(id))
    simple("POST", "/api/videos/{id}/share", engine.share)
    simple("DELETE", "/api/videos/{id}", engine.delete_video)
    simple("GET", "/api/videos/{id}/edit", engine.see_edit)
    simple("POST", "/api/videos/{id}/edit", engine.edit_video)
    simple("POST", "/api/videos/{id}/edit/save", lambda id, body: engine.save_edit(id))
    simple("DELETE", "/api/videos/{id}/edit", engine.forget_edit)

    asked("/api/videos/{id}/edit/film", lambda id, wish: send_file(engine.film_file(id, wish.get("key")), "This is not ready yet."))
    asked("/api/videos/{id}/edit/look/{grade}.jpg", lambda id, grade, wish: send_picture(
        lambda: engine.look_picture(id, grade, wish), "Try that again."))
    asked("/api/text.png", lambda wish: Response(
        engine.text_png(wish), media_type="image/png", headers={"cache-control": "max-age=600"}))
    simple("GET", "/api/videos/{id}/cover", lambda id: send_picture(lambda: engine.cover_picture(id), "This video has no cover yet."))
    simple("PUT", "/api/videos/{id}/cover", engine.change_cover)
    simple("GET", "/api/videos/{id}/frame/{n}", lambda id, n: send_picture(lambda: engine.frame_picture(id, n), "Try that again."))

    @route("POST", "/api/videos/{id}/cover")
    async def own_cover(request: Request):
        def act(up: Upload):
            picture = up.first("file") or up.first("cover")
            if not picture:
                raise Refused("Choose a picture first.")
            return engine.own_cover(request.path_params["id"], picture[0])
        return await uploaded(request, act)

    simple("POST", "/api/approve", engine.approve)
    simple("POST", "/api/posts/{id}/cancel", lambda id, body: engine.cancel_post(id))
    simple("POST", "/api/posts/{id}/retry", lambda id, body: engine.retry_post(id))
    simple("POST", "/api/posts/{id}/resolve", engine.resolve_post)
    simple("POST", "/api/posts/{id}/move", engine.move_post)

    # settings, keys, connections

    simple("PUT", "/api/settings", engine.change_settings)
    simple("PUT", "/api/keys/youtube", engine.save_youtube_client)
    simple("PUT", "/api/keys/facebook", engine.save_facebook)
    simple("PUT", "/api/keys/{name}", engine.save_key)
    simple("POST", "/api/connect/youtube", lambda body: engine.connect_youtube(
        f"http://127.0.0.1:{port}/api/connect/youtube/callback"))
    simple("POST", "/api/connect/facebook", engine.connect_facebook)
    # No page to visit means it is connected already. The screen has opened a tab by then, so give it something to show.
    simple("POST", "/api/connect/zernio/{platform}", lambda platform, body: {
        "url": engine.connect_zernio(platform)["url"] or f"http://127.0.0.1:{port}/connected"})
    simple("DELETE", "/api/connections/{platform}", engine.disconnect)

    @route("POST", "/api/logins")
    async def logins(request: Request):
        """Never over this address, whoever asks: everybody on this Mac can get the page, and with it the token. See macapp.py."""
        raise Refused("Open the Mr. Postman app for this.", 403)

    simple("POST", "/api/logins/shown", lambda body: engine.logins_shown())
    simple("POST", "/api/logins/scan", lambda body: engine.scan_logins())
    simple("POST", "/api/logins/keep", engine.keep_logins)
    simple("GET", "/api/news", engine.news)
    simple("GET", "/api/news/phone", engine.phone_app)
    simple("POST", "/api/refresh", lambda body: engine.refresh())
    simple("POST", "/api/open", engine.open)

    @route("GET", "/connected")
    async def connected(request: Request):
        return small_page("Connected", BACK)

    @route("GET", "/api/connect/youtube/callback")
    async def youtube_callback(request: Request):
        """Google sends the browser here, so the answer is a page and not JSON."""
        try:
            info = await run_in_threadpool(engine.finish_youtube, dict(request.query_params))
        except Refused as problem:
            return small_page("YouTube is not connected yet", str(problem), BACK)
        if not info.get("ok"):
            return small_page("YouTube is not connected yet", info.get("detail") or "", BACK)
        return small_page("YouTube is connected", f"{info.get('name') or 'Your channel'} is ready.", BACK)

    @route("POST", "/api/quit")
    async def quit(request: Request):
        body = await read_json(request)
        answer = await run_in_threadpool(engine.quit, body.get("force") is True)
        response = JSONResponse(answer)

        async def after():  # once the answer is out
            on_quit()
        response.background = after
        return response

    @route("GET", "/{path:path}")
    async def static(request: Request):
        """Files that belong to the page. Looked up in a list, so no path can climb out of the folder."""
        wanted = request.path_params["path"]
        files = {str(f.relative_to(UI)): f for f in UI.rglob("*") if f.is_file()}
        files |= {f"fonts/{f.name}": f for f in FONTS.glob("*.ttf")}
        if wanted.startswith("api/") or wanted not in files:
            raise Refused("There is nothing here.", 404)
        return send_file(files[wanted], "There is nothing here.")

    async def refused(request: Request, problem: Refused):
        return JSONResponse({**problem.facts, "error": str(problem)}, problem.status)

    async def broken(request: Request, problem: Exception):
        # The path only: an address can carry a login code.
        log.error("%s %s failed", request.method, request.url.path, exc_info=problem)
        return JSONResponse({"error": plain(problem, OOPS)}, 500)

    async def gone(request: Request, problem: ClientDisconnect):
        return Response(status_code=400)

    async def not_here(request: Request, problem):
        return JSONResponse({"error": "There is nothing here."}, problem.status_code)

    return Guard(Starlette(routes=routes, exception_handlers={
        Refused: refused, ClientDisconnect: gone, 404: not_here, 405: not_here, Exception: broken}), port, token)
