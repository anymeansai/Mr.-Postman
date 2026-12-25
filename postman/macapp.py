"""The Mac app: the same local program, in its own window instead of a browser tab."""
import json
import sys
import threading
import time
import urllib.request


# Never through a proxy: one set in System Settings would be asked for an address only this Mac has.
_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


def _get(url, timeout=3):
    with _open(url, timeout=timeout) as r:
        return json.load(r)


def _wait(url, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        try:
            return _get(url + "api/hello")  # reads no keys, so a Keychain question on screen cannot hold up the window
        except OSError:
            time.sleep(.2)
    return None


class Side:
    """What the page can ask of its own window. Only that page can, through pywebview, and no other program on this Mac: there is no
    address for it. Names with "_" stay off the page: for the others pywebview writes functions there, with the kind of code that
    the page forbids (the policy in server.py)."""

    def __init__(self, url):
        self._url, self._window = url, None

    def _logins(self):
        """The logins as text for the QR code, after a yes to a question of the Mac itself, which no page can press."""
        try:
            answer = self._read() if self._window.create_confirmation_dialog(
                "Show your logins as a code?", "Show your logins as a code?\n\nWhoever scans it can post for you. Only show it to "
                "your own phone.\n\nPress OK to show it.") else {}
        except Exception as problem:
            from postman.engine import plain
            answer = {"error": plain(problem, "That did not work. Try again.")}
        self._window.run_js(f"devices.got({json.dumps(answer)})")
        sys.exit()  # ends this thread. Or pywebview tries to hand over an answer, with that same kind of code

    def _read(self):
        """The same program file as the one that saved them, so the Keychain does not ask for each of the two."""
        from postman import logins, secrets
        secrets.look_again()
        return logins.show(_get(self._url + "api/state", 20))


def main():
    # The app file is also the program itself: the window starts a second copy with --serve,
    # so a stuck window can never interrupt an upload.
    if "--serve" in sys.argv:
        from postman.__main__ import main as serve
        return serve([a for a in sys.argv[1:] if a != "--serve"] + ["--no-browser"])

    import subprocess
    import webview
    from postman import __main__ as program

    url = program.running_url()
    child = None
    if not url:
        cmd = [sys.executable, "--serve"] if getattr(sys, "frozen", False) else [sys.executable, "-m", "postman.macapp", "--serve"]
        log = open(program.log_path(), "a")
        child = subprocess.Popen(cmd, stdout=log, stderr=log)
        for _ in range(300):
            url = program.running_url()
            if url or child.poll() is not None:
                break
            time.sleep(.2)
    ok = bool(url) and _wait(url) is not None

    page = dict(url=url) if ok else dict(html=(
        "<body style='font:20px -apple-system;background:#0d0d11;color:#fff;padding:60px'>"
        "<h2>Mr. Postman could not start.</h2><p>Quit it, then open it again. If it still happens, restart your Mac.</p>"))
    side = Side(url)
    window = side._window = webview.create_window("Mr Postman", width=1280, height=860, min_size=(380, 600), background_color="#0d0d11",
                                                  js_api=side, **page)

    asking, sure = threading.Lock(), threading.Event()

    def ask(waiting):
        """A post can wait hours for its next try, so there must always be a way to close anyway."""
        with asking:
            if window.create_confirmation_dialog(
                    "Still busy", f"{waiting} post{'s are' if waiting > 1 else ' is'} still being uploaded or taken back. "
                    "Press Cancel to keep Mr. Postman open until that is done. Press OK to close it anyway. "
                    "Then it carries on the next time you open it."):
                sure.set()
                window.destroy()

    def closing():
        """Closing the window stops the program, unless videos are still going out."""
        if sure.is_set():
            return True
        try:
            waiting = _get(url + "api/state")["jobs"]["sending"]
        except (OSError, ValueError, KeyError, TypeError):
            program.stop_running()  # without force it stays open by itself while something is uploading
            return True
        # Cmd-Q ends this process without coming back to main(), so the program is stopped here. It refuses if a post
        # has started in the meantime; then the person is asked after all.
        if not waiting and (program.stop_running() or not program.running_url()):
            return True
        waiting = waiting or 1
        # The dialog must not run inside the close event, so answer "not yet" and ask on another thread.
        if not asking.locked():
            threading.Thread(target=ask, args=(waiting,), daemon=True).start()
        return False

    window.events.closing += closing

    def watch():
        """If the person presses Quit on the screen, the program ends; then the window should go too."""
        while child.poll() is None if child else program.running_url():  # no child: it was already running
            time.sleep(1)
        window.destroy()

    if ok:
        threading.Thread(target=watch, daemon=True).start()
    webview.start(private_mode=False, storage_path=str(program.window_storage()))
    if ok:
        program.stop_running(force=sure.is_set())


if __name__ == "__main__":
    main()
