"""Shows made-up logins as a code for the phone, in the real window with the Mac's own question. check.sh runs it.

A second copy of the program with a folder of its own: it does not touch the Keychain and asks nobody on the internet.
"""
import base64
import io
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
home = tempfile.TemporaryDirectory()
os.environ |= {"MRPOSTMAN_DATA": home.name + "/data", "MRPOSTMAN_HOME": home.name + "/home", "HTTPS_PROXY": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9",
               "PYTHONPATH": os.pathsep.join([str(ROOT), os.environ.get("PYTHONPATH", "")])}  # the program's other half needs the last one
sys.path.insert(0, str(ROOT))

import webview  # noqa: E402
import zxingcpp  # noqa: E402
from PIL import Image  # noqa: E402

from postman import __main__ as program  # noqa: E402
from postman import logins, macapp, secrets  # noqa: E402

KEY = "sk_" + "Zx81" * 16
wrong = []


def answer(yes):
    """The keyboard, as a person would: Return is OK, Escape is Cancel."""
    import Quartz
    for down in (True, False):
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateKeyboardEvent(None, 36 if yes else 53, down))
        time.sleep(.1)


def picture(name):
    subprocess.run(["screencapture", "-x", "/tmp/phone.png"])
    subprocess.run(["sips", "-Z", "1000", "-s", "format", "jpeg", "-s", "formatOptions", "50", "/tmp/phone.png", "--out", "/tmp/phone.jpg"], capture_output=True)
    text = base64.b64encode(open("/tmp/phone.jpg", "rb").read()).decode()
    print(f"PICTURE-START {name}", *(text[i:i + 400] for i in range(0, len(text), 400)), "PICTURE-END", sep="\n", flush=True)


def check(what, right, seen=""):
    print("PHONE", "ok   " if right else "WRONG", what, seen, flush=True)
    if not right:
        wrong.append(what)


def walk():
    window = webview.windows[0]
    js = lambda code: window.run_js(f"String({code})")  # noqa: E731

    def until(code, seconds=15):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if js(code) == "true":
                return True
            time.sleep(.2)
        return False

    check("the page is there", window.events.loaded.wait(60) and until("typeof devices === 'object' && !!S && !$('two').hidden"))
    js("go('connections')")
    until("route().view === 'connections' && !!document.querySelector('#two button').offsetParent")
    time.sleep(1)
    js("document.querySelector('#two button').click()")
    check("the first step tells how to get the app", until("$('qr').open && !$('qr-app').hidden"))
    js("$('qr-again').click()")
    time.sleep(3)  # the page may not answer while the Mac asks
    picture("may the phone have the logins")
    answer(False)
    check("after a no there is no code", until("!document.querySelector('#qr [aria-busy=true]')") and js("$('qr-code').hidden") == "true")
    js("$('qr-again').click()")
    time.sleep(3)
    answer(True)
    check("after a yes there is one", until("!$('qr-code').hidden && $('qr-n').textContent.startsWith('Gone in')"), js("$('qr-t').textContent"))
    picture("the code for the phone")
    shown = js("$('qr-code').toDataURL()")
    codes = zxingcpp.read_barcodes(Image.open(io.BytesIO(base64.b64decode(shown.split(",")[1])))) if "," in shown else []
    check("a phone can read it, and the logins are in it", len(codes) == 1 and logins.read(codes[0].text)["zernio"] == KEY)
    js("$('qr').close()")
    check("closed is gone", until("$('qr-code').width === 0"))


def drive():
    try:
        walk()
    except Exception as problem:
        check("all of it could be tried", False, repr(problem))
    webview.windows[0].destroy()


def too_long():
    print("PHONE WRONG it hangs", flush=True)
    picture("it hangs")
    program.stop_running(force=True)
    os._exit(1)


if __name__ == "__main__":
    os.chdir(ROOT)
    secrets.put({"pixabay": "12345678-" + "ab12cd34" * 4, "zernio": KEY})
    watch = threading.Timer(150, too_long)
    watch.daemon = True
    watch.start()
    start = webview.start
    webview.start = lambda **more: (threading.Thread(target=drive, daemon=True).start(), start(**more))
    sys.argv = ["postman"]
    macapp.main()
    sys.exit(len(wrong))
