"""Starts Mr. Postman: python -m postman [--no-browser] [--port N]

Only one copy runs at a time, because two copies could post the same video twice. The first one holds a lock and
leaves a note (port and token) that a second one, or the Mac app window, uses to find it.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import http.client
import json
import logging
import logging.handlers
import os
import signal
import socket
import sqlite3
import sys
import threading
import time
import webbrowser
from pathlib import Path

from postman import paths

PORT = 8174
log = logging.getLogger("postman")


def log_path() -> Path:
    return paths.data() / "postman.log"


def window_storage() -> Path:
    """Where the Mac app window keeps its own browser data."""
    folder = paths.data() / "window"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _note_path() -> Path:
    return paths.data() / "running.json"


def _note() -> dict:
    try:
        note = json.loads(_note_path().read_text("utf-8"))
        return note if isinstance(note, dict) else {}
    except (OSError, ValueError):
        return {}


def _ask(method: str, path: str, note: dict, body: str | None = None) -> tuple[int, dict]:
    """Talks to the running copy. Plain http.client, so a proxy set on this Mac cannot get in between."""
    line = http.client.HTTPConnection("127.0.0.1", int(note["port"]), timeout=5)
    try:
        line.request(method, path, body, {"X-Postman": note.get("token", ""), "Content-Type": "application/json"})
        answer = line.getresponse()
        return answer.status, json.loads(answer.read())
    finally:
        line.close()


def running_url() -> str | None:
    """The address of the copy that is already running, or None."""
    note = _note()
    try:
        status, answer = _ask("GET", "/api/hello", note)
        return f"http://127.0.0.1:{note['port']}/" if status == 200 and answer.get("app") == "mr-postman" else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        return None


def stop_running(force: bool = False) -> bool:
    """Asks the running copy to close. It says no while something is uploading, unless forced."""
    try:
        return _ask("POST", "/api/quit", _note(), json.dumps({"force": force}))[0] == 200
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return False


def _take_lock():
    """The open file is the lock: the system lets go of it however this program ends."""
    held = open(paths.data() / "postman.lock", "a")
    try:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        held.close()
        return None
    return held


def _open_port(first: int) -> socket.socket:
    for port in range(first, min(first + 50, 65536)):
        with socket.socket() as probe:  # on a Mac, bind alone can succeed next to a program that has the port
            probe.settimeout(0.5)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                continue
        # TCP by name: without it asyncio leaves small answers waiting 40 ms for more to send.
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            sock.listen(128)  # only this really claims it: two programs starting together can both bind
        except OSError:
            sock.close()
            continue
        return sock
    raise SystemExit("Every door Mr. Postman could use is taken. Restart your Mac and try again.")


def _start_log() -> None:
    keep = logging.handlers.RotatingFileHandler(log_path(), maxBytes=1 << 20, backupCount=1, encoding="utf-8")
    keep.setFormatter(_Quiet("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.WARNING, handlers=[keep])
    log.setLevel(logging.INFO)


class _Quiet(logging.Formatter):
    """Nothing that looks like a key ends up in the log, not even inside someone else's error."""

    def format(self, record):
        from postman.engine import scrub
        return scrub(super().format(record))


def main(argv: list[str] | None = None) -> int:
    options = argparse.ArgumentParser(prog="postman", description="Makes beat-cut videos from your song and posts them.")
    options.add_argument("--no-browser", action="store_true", help="do not open the screen")
    options.add_argument("--port", type=int, default=PORT, help=f"first port to try (normally {PORT})")
    chosen = options.parse_args(argv)
    if not 1024 <= chosen.port <= 65535:
        options.error("--port must be between 1024 and 65535")

    lock = _take_lock()
    for _ in range(75):  # the other copy may still be starting, or closing: that takes up to ten seconds
        if lock or _show_running(not chosen.no_browser):
            break
        time.sleep(0.2)
        lock = _take_lock()
    else:
        print("Mr. Postman is already running but does not answer. Restart your Mac, then open it again.")
        return 1
    if not lock:
        return 0
    with lock:
        return _run(chosen.port, not chosen.no_browser)


def _show_running(browser: bool) -> bool:
    url = running_url()
    if url:
        print(f"Mr. Postman is already open: {url}")
        if browser:
            webbrowser.open(url)
    return bool(url)


def _run(first_port: int, browser: bool) -> int:
    import secrets

    import uvicorn

    from postman.engine import Engine
    from postman.server import create_app

    _start_log()
    try:
        engine = Engine()
    except sqlite3.DatabaseError:
        log.exception("could not open the database")
        print(f"Mr. Postman could not open its own notes. Send this file to whoever helps you: {log_path()}")
        return 1
    token = engine.store.setting("_token")  # kept, so a page left open still works after a restart
    if not token:
        token = secrets.token_urlsafe(32)
        engine.store.set_setting("_token", token)

    sock = _open_port(first_port)
    port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}/"

    def quit() -> None:
        server.should_exit = True

    # No access log: addresses can carry login codes. A video still playing must not hold up closing.
    server = uvicorn.Server(uvicorn.Config(
        create_app(engine, port, token, quit), log_config=None, access_log=False, server_header=False,
        lifespan="off", timeout_graceful_shutdown=2))

    def announce() -> None:
        while not server.started and not server.should_exit:
            time.sleep(0.02)
        if server.should_exit:
            return
        _write_note({"port": port, "token": token, "pid": os.getpid()})
        print(f"Mr. Postman is open: {url}\nKeep this running while videos are being made or uploaded. "
              "Press Ctrl-C to close it.", flush=True)
        if browser:
            webbrowser.open(url)

    for name in ("SIGHUP", "SIGTERM"):  # closing the Terminal window counts as closing the program
        signal.signal(getattr(signal, name), lambda *_: quit())
    engine.start()
    threading.Thread(target=announce, daemon=True).start()
    try:
        server.run(sockets=[sock])
    except KeyboardInterrupt:
        pass
    finally:
        _note_path().unlink(missing_ok=True)
        left = engine.uploading()
        engine.stop()
    with contextlib.suppress(OSError):  # the Terminal window may be gone already
        print("\nMr. Postman is closed." + (f" {left} still to upload or take back: open it again to carry on." if left else ""),
              flush=True)
    return 0


def _write_note(note: dict) -> None:
    path = _note_path()
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(note, f)


if __name__ == "__main__":
    sys.exit(main())
