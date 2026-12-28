"""The logins from the Mac to the phone (logins.py), the code they travel in, and the line about a newer version (news.py).

Two real programs: one is the Mac, one is the phone. All keys in here are made up.
"""
import asyncio
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import numpy as np
import pytest
from PIL import Image, ImageFilter
from test_ui import SCRIPT, in_browser, pretend, tell  # noqa: F401

from postman import __main__ as desk
from postman import androidapp, engine, logins, macapp, news, publish, secrets
from postman.engine import Refused
from postman.publish import base
from postman.server import create_app

ROOT = Path(__file__).resolve().parents[1]
KEYS = {
    "zernio": "sk_" + "Zx81" * 16, "pixabay": "12345678-" + "ab12cd34" * 4,
    "youtube_client": {"client_id": "123456789012-abc_def.apps.googleusercontent.com", "client_secret": "GOCSPX-" + "Qw7_" * 7},
    "youtube_token": {"refresh_token": "1//0" + "e-R_" * 25},
    "facebook": {"page_id": "555000111", "name": "Nova 'Béats' \U0001f3b9", "token": "EAAB" + "x9Yz" * 45},
}
PRIVATE = [KEYS["zernio"], KEYS["pixabay"], KEYS["youtube_client"]["client_secret"], KEYS["youtube_token"]["refresh_token"], KEYS["facebook"]["token"]]


def show(mac) -> dict:
    """As the window of the Mac app does it (macapp.py)."""
    return logins.show(mac.state())


def save(keys: dict) -> None:
    secrets.put({k: v if isinstance(v, str) else json.dumps(v) for k, v in keys.items()})


class Phone:
    """The app's side: its scanner reads what lies in `sees`."""

    def __init__(self):
        self.sees, self.scans = "", 0

    def scan(self):
        self.scans += 1
        threading.Timer(0.05, androidapp.scanned, (self.sees,)).start()

    def busy(self, now): pass
    def daily(self, on): pass
    def soon(self, on): pass
    def looking(self): return True
    def zone(self): return "Europe/Lisbon"


@pytest.fixture
def pair(monkeypatch, tmp_path):
    """(mac, phone), with a way to stand on one side: only one of them is at work at a time."""
    class Pair:
        def on(self, side):
            monkeypatch.setenv("MRPOSTMAN_DATA", str(tmp_path / side / "data"))
            monkeypatch.setenv("MRPOSTMAN_HOME", str(tmp_path / side / "home"))
            return getattr(self, side, None)

        def scan(self, text, yes=True):
            self.on("phone")
            self.phone._phone.sees = text
            found = self.phone.scan_logins()
            kept = self.phone.keep_logins({"yes": yes}) if found["found"] else None
            if kept and yes:
                assert {c.get("checking") for c in self.phone.state()["connections"].values()} == {True}, "nobody has looked yet"
                self.phone._tend()  # in the background, as soon as they are saved
            return found, kept

    class Publisher:
        def __init__(self, platform, settings):
            self.platform, self.route = platform, settings["routes"][platform]
            self.chosen = settings["zernio_accounts"].get(platform)

        def check(self):
            there = {"zernio": "zernio", "youtube": "youtube_token"}.get(self.route if self.route == "zernio" else self.platform, self.platform)
            if not secrets.get(there):
                return {"ok": False, "name": "", "detail": "Not connected yet."}
            return {"ok": True, "name": "@nova", "detail": "Connected", "account": self.chosen or "first"}

        def limits(self):
            return {"privacy": []}

    pair = Pair()
    monkeypatch.setattr(publish, "get", Publisher)
    pair.on("mac")
    pair.mac = engine.Engine()
    pair.on("phone")
    pair.phone = androidapp.PhoneEngine(Phone())
    monkeypatch.setattr(androidapp, "_engine", pair.phone)
    yield pair


def test_from_the_mac_to_the_phone(pair, caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    mac = pair.on("mac")
    save(KEYS)
    mac.change_settings({"routes": {"facebook": "direct"}})
    mac._connections["instagram"] = {"route": "zernio", "ok": True, "name": "@nova", "detail": "", "account": "acc_7"}
    assert mac.state()["other"] is False
    shown = show(mac)
    assert shown["left"] == [] and mac.state()["other"] is False
    mac.logins_shown()
    assert mac.state()["other"] is True
    assert re.fullmatch(r"MRP1[ -~]+", shown["code"]), "plain letters, or a scanner changes them"

    phone = pair.on("phone")
    assert not any(phone.keys().values())
    found, kept = pair.scan(shown["code"])
    assert found == {"found": True, "there": ""} and kept == {"ok": True}
    assert {name: secrets.get_json(name) if isinstance(KEYS[name], dict) else secrets.get(name) for name in KEYS} == KEYS
    state = phone.state()
    assert all(c["ok"] for c in state["connections"].values()) and all(state["keys"].values()) and state["other"]
    assert state["settings"]["routes"] == {**mac.settings()["routes"], "facebook": "direct"}
    assert state["connections"]["instagram"]["account"] == "acc_7", "the same account as on the Mac"
    # They are in the one file for them, and nowhere else: not in the log, not in the database, not in what the page gets.
    told = caplog.text + json.dumps(state) + json.dumps(found)
    for file in tmp_path.rglob("*"):
        if file.is_file() and file.name != secrets.FILE:
            told += file.read_bytes().decode("latin-1")
    assert not [key for key in PRIVATE if key in told]


def test_a_question_before_anything_is_replaced(pair):
    pair.on("mac")
    save(KEYS)
    code = show(pair.mac)["code"]
    pair.on("phone")
    mine = {"facebook": {"page_id": "42", "name": "Mine", "token": "T" * 40}, "zernio": KEYS["zernio"],
            "youtube_client": {**KEYS["youtube_client"], "client_secret": "GOCSPX-mine-mine"}, "youtube_token": {"refresh_token": "1//0mine-mine"}}
    save(mine)
    found, kept = pair.scan(code, yes=False)
    assert found == {"found": True, "there": "YouTube and Facebook"} and kept == {"ok": False}  # the same Zernio key is no loss
    assert secrets.get_json("facebook") == mine["facebook"] and secrets.get_json("youtube_token") == mine["youtube_token"]
    assert secrets.get("pixabay") is None and pair.phone.state()["other"] is False
    with pytest.raises(Refused, match="Scan the code once more"):  # a no also throws away what was scanned
        pair.phone.keep_logins({"yes": True})
    assert pair.scan(code)[1] == {"ok": True}
    assert secrets.get_json("facebook") == KEYS["facebook"]
    assert pair.scan(code)[0] == {"found": True, "there": ""}, "the same ones again"
    # Another way to post counts too, also when no key gets lost.
    pair.phone.change_settings({"routes": {"youtube": "zernio" if pair.mac.settings()["routes"]["youtube"] == "direct" else "direct"}})
    pair.phone.check_connections()
    assert pair.scan(code)[0]["there"] == "YouTube"


def test_a_login_goes_with_the_key_it_was_made_with(pair):
    pair.on("mac")
    save({k: KEYS[k] for k in ("youtube_client", "pixabay")})
    code = show(pair.mac)["code"]
    pair.on("phone")
    save({"youtube_client": {**KEYS["youtube_client"], "client_secret": "GOCSPX-mine-mine"}, "youtube_token": {"refresh_token": "1//0mine-mine"},
          "facebook": KEYS["facebook"]})
    assert pair.scan(code)[0]["there"] == "YouTube"
    assert secrets.get("youtube_token") is None and secrets.get_json("facebook") == KEYS["facebook"], "what did not come along stays"
    pair.on("mac")
    save({"youtube_client": ""})
    save({"youtube_token": KEYS["youtube_token"]})
    assert "youtube" not in json.loads(show(pair.mac)["code"][4:]), "a login alone is of no use"


def test_another_account_is_not_changed_in_silence(pair):
    """One Zernio key can have several accounts of one place. The code says which one the Mac posts to."""
    mac = pair.on("mac")
    save({"zernio": KEYS["zernio"]})
    mac._connections["tiktok"] = {"route": "zernio", "ok": True, "name": "@nova", "detail": "", "account": "mac_1"}
    code = show(mac)["code"]
    phone = pair.on("phone")
    save({"zernio": KEYS["zernio"]})
    phone.store.set_setting("_accounts", {"tiktok": "phone_1", "instagram": "phone_2"})
    phone.check_connections()
    found, kept = pair.scan(code, yes=False)
    assert found == {"found": True, "there": "TikTok"} and kept == {"ok": False}, "Instagram stays the one it is"
    assert phone.zernio_accounts()["tiktok"] == "phone_1"
    assert pair.scan(code)[1] == {"ok": True}
    assert {p: phone.state()["connections"][p]["account"] for p in ("tiktok", "instagram")} == {"tiktok": "mac_1", "instagram": "phone_2"}
    assert pair.scan(code)[0]["there"] == ""
    # The way to post was chosen here too, also when it has run out or there is no internet at the moment.
    way = "direct" if mac.settings()["routes"]["youtube"] == "zernio" else "zernio"
    phone.store.set_setting("routes", {"youtube": way})
    phone._connections["youtube"] = {"route": way, "ok": False, "name": "Nova", "detail": "Signed out", "lost": True, "code": "signed_out"}
    assert pair.scan(code, yes=False)[0]["there"] == "YouTube"
    phone._connections["youtube"].update(name="", lost=False)
    assert pair.scan(code, yes=False)[0]["there"] == "", "never connected here, so nothing was chosen"


def test_planned_posts_that_nobody_can_stop_any_more(pair):
    pair.on("mac")
    save(KEYS)
    code = show(pair.mac)["code"]
    phone = pair.on("phone")
    save({"zernio": "sk_" + "Mine" * 10, "facebook": KEYS["facebook"]})
    for i, (place, route, status) in enumerate((("tiktok", "zernio", "scheduled"), ("youtube", "zernio", "scheduled"), ("facebook", "direct", "scheduled"),
                                                ("youtube", "direct", "scheduled"), ("instagram", "zernio", "posted"), ("tiktok", "zernio", "draft"))):
        phone.store.insert("posts", id=str(i), video_id=str(i), platform=place, route=route, status=status, options={}, idem_key=str(i), resume={}, tries=0,
                           cancel=False, seq=i, created="2026-05-01T10:00:00+00:00", extra={})
    assert pair.scan(code, yes=False)[0] == {"found": True, "there": "TikTok and Instagram", "posts": 2}, "the Page and its login are the same ones"
    save({"zernio": KEYS["zernio"]})
    assert "posts" not in pair.scan(code, yes=False)[0]


def test_saved_at_once_and_looked_at_afterwards(pair, monkeypatch):
    """Without internet a look at four places takes most of a minute. Nobody waits for that, and it is repeated soon."""
    pair.on("mac")
    save(KEYS)
    code = show(pair.mac)["code"]
    phone, looks = pair.on("phone"), []
    works = publish.get("tiktok", {**phone.settings(), "zernio_accounts": {}}).__class__.check

    def check(self):
        looks.append(self.platform)
        return {"ok": False, "name": "", "detail": "There is no internet.", "passing": True}

    monkeypatch.setattr(publish.get, "check", check)
    phone._tend()
    looks.clear()
    phone._phone.sees = code
    phone.scan_logins()
    assert phone.keep_logins({"yes": True}) == {"ok": True} and looks == []
    state = phone.state()
    assert all(state["keys"].values()) and all(c.get("checking") and not c["ok"] for c in state["connections"].values())
    phone._tend()
    assert len(looks) == 4 and not any(c.get("checking") for c in phone.state()["connections"].values())
    phone._tend()
    assert len(looks) == 4
    clock = engine.time.monotonic
    monkeypatch.setattr(engine.time, "monotonic", lambda: clock() + 61)
    monkeypatch.setattr(publish.get, "check", works)
    phone._tend()
    assert all(c["ok"] for c in phone.state()["connections"].values()), "a minute later, not half an hour"
    monkeypatch.setattr(publish.get, "check", check)
    monkeypatch.setattr(engine.time, "monotonic", lambda: clock() + 130)
    phone._tend()
    assert len(looks) == 4, "what is known to work is only looked at now and then"


def test_what_the_mac_can_not_show(pair, monkeypatch):
    mac = pair.on("mac")
    with pytest.raises(Refused, match="nothing to take along yet"):
        show(mac)
    # In the middle of choosing a Page: there is a login of the person, which stays here, and no Page.
    save({"facebook": {"choices": [{"id": "1", "name": "Nova", "token": "T" * 50}]}})
    with pytest.raises(Refused, match="nothing to take along yet"):
        show(mac)
    save({**KEYS, "facebook": {**KEYS["facebook"], "token": "EAAB" + "x" * 595, "name": "\U0001f3b9" * 75, "choices": [{"token": "never " * 9}]}})
    shown = show(mac)
    assert shown["left"] == ["Facebook"] and len(shown["code"]) <= logins.MOST and "facebook\":{" not in shown["code"]
    monkeypatch.setattr(secrets, "refused", lambda: True)
    with pytest.raises(Refused, match="did not let me read"):
        show(mac)
    monkeypatch.undo()


def test_only_a_whole_code_from_our_mac_counts(pair):
    pair.on("mac")
    save(KEYS)
    code = show(pair.mac)["code"]
    good = json.loads(code[4:])
    assert logins.read(code) == good

    def but(**changes):
        return "MRP1" + json.dumps({k: v for k, v in {**good, **changes}.items() if v is not None})

    bad = [
        "", "MRP1", "MRP", "https://example.com/", "WIFI:S:home;;", code[:-1], code[1:], code + " x", " " + code, code.replace("MRP1", "mrp1"),
        code[:200], "MRP1null", "MRP1[]", "MRP1{}", "MRP1[" * 300, "MRP1" + "[" * 1400, "MRP1" + '{"a":' * 280, 'MRP1{"routes":{"youtube":"direct"}}',
        but(more="x"), but(zernio=5), but(zernio=""), but(zernio="sk_with space in it"), but(zernio="sk_line\nbreak-line"), but(zernio="Zx81" * 16),
        but(zernio="sk_" + "x" * 601), but(zernio=["sk_" + "x" * 20]), but(zernio={"sk_": "x"}), but(facebook="x" * 40),
        but(youtube_client=None), but(youtube_client={"client_id": KEYS["youtube_client"]["client_id"]}),
        but(youtube_client={**KEYS["youtube_client"], "client_id": "example.com"}), but(youtube_token={"refresh_token": None}),
        but(youtube_token={**KEYS["youtube_token"], "token_uri": "https://example.com"}),
        but(facebook={**KEYS["facebook"], "page_id": "../me"}), but(facebook={**KEYS["facebook"], "page_id": 555}),
        but(facebook={**KEYS["facebook"], "page_id": "٣٤٥"}), but(facebook={**KEYS["facebook"], "name": "a\ud83d"}),
        but(facebook={**KEYS["facebook"], "name": "a\x00"}), but(facebook={**KEYS["facebook"], "choices": []}),
        but(routes={"youtube": "http"}), but(routes={"tiktok": "direct"}), but(routes=[]), but(routes=None, accounts={"myspace": "a"}),
        but(accounts={"tiktok": "a/../b"}), but(accounts={"tiktok": 7}), but(pixabay="x" * 1400), None, 5, b"MRP1{}",
    ]
    pair.on("phone")
    before = pair.phone.state()["keys"]
    for text in bad:
        with pytest.raises(Refused, match="not the code from your computer") as no:
            logins.read(text)
        assert not [key for key in PRIVATE if key in str(no.value)]
    dice = random.Random(4)
    for _ in range(3000):  # a letter that was read wrong is refused, or at least is a letter such a login can have
        at = dice.randrange(len(code))
        try:
            got = logins.read(code[:at] + chr(dice.choice([dice.randrange(32, 127), dice.randrange(0x3000)])) + code[at + 1:])
        except Refused:
            continue
        assert got.keys() <= good.keys() and all(logins._fits(k, v) for k, v in got.items())
    with pytest.raises(Refused, match="newer Mr. Postman"):
        logins.read("MRP2" + code[4:])
    with pytest.raises(Refused, match='for getting the app. On your Mac, press "I have it, show my logins"'):  # the first of the two codes there
        logins.read(news.GET + news.APP)
    # Through the scanner nothing changes either, and the next code still works.
    with pytest.raises(Refused, match="not the code"):
        pair.scan(code[:300])
    assert pair.phone.state()["keys"] == before and secrets.get("zernio") is None
    with pytest.raises(Refused, match="once more"):
        pair.phone.keep_logins({"yes": True})
    assert pair.scan(code)[1] == {"ok": True}


def test_the_scanner(pair):
    phone = pair.on("phone")
    assert pair.scan("") == ({"found": False, "there": ""}, None)  # gone back
    with pytest.raises(Refused, match="scanner did not open"):
        pair.scan(None)
    # The page was loaded again while the scanner is open: who asked first goes home, the new one gets the answer.
    came, open_ = [], threading.Semaphore(0)
    phone._phone.scan = open_.release
    waiting = [threading.Thread(target=lambda: came.append(phone.scan_logins()), daemon=True) for _ in range(2)]
    waiting[0].start()
    assert open_.acquire(timeout=5)
    waiting[1].start()
    waiting[0].join(5)
    assert came == [{"found": False, "there": ""}] and open_.acquire(timeout=5) and waiting[1].is_alive()
    androidapp.scanned("")
    waiting[1].join(5)
    assert len(came) == 2


def test_only_our_own_page_gets_them(pair, caplog):
    caplog.set_level(logging.DEBUG)
    pair.on("mac")
    save(KEYS)

    def ask(engine, method, path, own=True, **more):
        async def go():
            site = httpx.ASGITransport(create_app(engine, 8174, "secret-token", lambda: None))
            async with httpx.AsyncClient(transport=site, base_url="http://127.0.0.1:8174") as page:
                return await page.request(method, path, headers={"X-Postman": "secret-token"} if own else {}, **more)

        return asyncio.run(go())

    for method, own in (("POST", True), ("POST", False), ("GET", False), ("GET", True)):
        refused = ask(pair.mac, method, "/api/logins", own, **({"json": {}} if method == "POST" else {}))
        assert refused.status_code >= 400 and "MRP1" not in refused.text
    code = show(pair.mac)["code"]
    assert [ask(pair.mac, "POST", p, json={"yes": True}).status_code for p in ("/api/logins/scan", "/api/logins/keep")] == [404, 404]
    pair.on("phone")
    assert ask(pair.phone, "POST", "/api/logins", json={}).status_code == 403, "the phone gives nothing away"
    pair.phone._phone.sees = code
    assert ask(pair.phone, "POST", "/api/logins/scan", False, json={}).status_code == 403 and not pair.phone._phone.scans
    scanned = ask(pair.phone, "POST", "/api/logins/scan", json={})
    kept = ask(pair.phone, "POST", "/api/logins/keep", json={"yes": True})
    assert (scanned.json(), kept.json()) == ({"found": True, "there": ""}, {"ok": True})
    assert not [key for key in PRIVATE if key in caplog.text + scanned.text + kept.text]


# ---------------------------------------------------------------- the Mac: a real program, and its window


def at(folder, monkeypatch, **more):
    monkeypatch.setenv("MRPOSTMAN_DATA", str(folder / "data"))
    monkeypatch.setenv("MRPOSTMAN_HOME", str(folder / "home"))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(ROOT), os.environ.get("PYTHONPATH", "")]))
    for name in ("HTTPS_PROXY", "https_proxy"):  # these programs are the real ones, and made-up logins stay on this computer
        monkeypatch.setenv(name, "http://127.0.0.1:9")


def test_a_stranger_on_the_same_mac_gets_nothing(tmp_path, monkeypatch):
    """Another person signed in to this Mac, or any program on it, can open the page, and has its token then."""
    at(tmp_path, monkeypatch)
    save(KEYS)
    program = subprocess.Popen([sys.executable, "-m", "postman", "--no-browser", "--port", "8374"], cwd=ROOT)
    try:
        for _ in range(150):
            if url := desk.running_url():
                break
            time.sleep(0.1)
        token = re.search(r'name="postman-token" content="([^"]+)"', httpx.get(url).text)[1]
        told, own = "", {"X-Postman": token}
        for method, path in (("POST", "logins"), ("GET", "logins"), ("POST", "logins/shown"), ("POST", "logins/scan"), ("POST", "logins/keep"), ("GET", "state")):
            answer = httpx.request(method, f"{url}api/{path}", headers=own, **({"json": {"yes": True}} if method == "POST" else {}))
            told += answer.text
            if (method, path) == ("POST", "logins"):
                assert answer.status_code == 403 and answer.json()["error"] == "Open the Mr. Postman app for this."
        assert "MRP1" not in told and not [key for key in PRIVATE if key in told]
    finally:
        desk.stop_running(force=True)
        program.wait(20)


def test_the_window_of_the_mac_app_shows_them(tmp_path, monkeypatch, capfd):
    """macapp.py as it is, with the program it starts, and in place of the window something that says yes or no."""
    at(tmp_path, monkeypatch)
    save({"pixabay": KEYS["pixabay"]})
    asked, handed, says = [], [], [False]

    class Window:
        events = types.SimpleNamespace(closing=[])

        def create_confirmation_dialog(self, title, message):
            asked.append(message)
            return says[0]

        def run_js(self, code):
            handed.append(json.loads(re.fullmatch(r"devices\.got\((.*)\)", code)[1]))

        def destroy(self): pass

    def create_window(title, url=None, js_api=None, **more):
        made.update(url=url, api=js_api)
        return Window()

    def press():  # as pywebview does it, see js_bridge_call there
        def call():
            with pytest.raises(SystemExit):  # nothing comes back, or pywebview would run it as code in the page
                getattr(made["api"], "_logins")()
        thread = threading.Thread(target=call)
        thread.start()
        thread.join(30)
        assert not thread.is_alive()
        return handed[-1]

    def start(**more):
        assert not [name for name in dir(made["api"]) if not name.startswith("_")], "pywebview would write functions into the page"
        assert press() == {}, "a no"
        says[0] = True
        assert logins.read(press()["code"])["pixabay"] == KEYS["pixabay"]
        save({**KEYS, "pixabay": ""})  # by the program, while the window is open
        shown = logins.read(press()["code"])
        assert "pixabay" not in shown and {k: shown[k] for k in KEYS if k != "pixabay"} == {k: v for k, v in KEYS.items() if k != "pixabay"}
        assert httpx.get(made["url"] + "api/state").json()["other"] is False, "the page says when it is on the screen"
        save(dict.fromkeys(KEYS, ""))
        assert "nothing to take along yet" in press()["error"]
        desk.stop_running(force=True)
        for _ in range(100):
            if not desk.running_url():
                break
            time.sleep(0.1)
        assert press() == {"error": "That did not work. Try again."}

    made = {}
    monkeypatch.setitem(sys.modules, "webview", types.SimpleNamespace(create_window=create_window, start=start))
    monkeypatch.setattr(sys, "argv", ["postman"])
    Window.events.closing = type("Event", (), {"__iadd__": lambda self, more: self})()
    macapp.main()
    assert len(asked) == 5 and all("Whoever scans it can post for you. Only show it to your own phone." in message for message in asked)
    told = "".join(capfd.readouterr()) + "".join(f.read_bytes().decode("latin-1") for f in (tmp_path / "data").rglob("*") if f.is_file() and f.name != secrets.FILE)
    assert not [key for key in PRIVATE if key in told]


# ---------------------------------------------------------------- a newer version


def release(tag="v9.0.0", files=("Mr-Postman.dmg", "Mr-Postman.apk")):
    return {"tag_name": tag, "assets": [{"name": f, "browser_download_url": "https://evil.example/x"} for f in files]}


def test_a_newer_version(pair, monkeypatch):
    mac, asked, answer = pair.on("mac"), [], [release()]
    mac.now = lambda: datetime(2026, 5, 1, tzinfo=UTC) + ahead[0]
    ahead = [timedelta()]

    def call(method, url, **kw):
        asked.append((method, url, kw["headers"]))
        if answer[0] is None:
            raise base.Lost(False)
        return base.Reply(200, {}, answer[0])

    def app():
        try:
            return mac.phone_app()["url"].rpartition("/")[2]
        except Refused as no:
            return str(no)

    monkeypatch.setattr(base, "call", call)
    there = {"version": "9.0.0", "url": "https://github.com/anymeansai/Mr.-Postman/releases/latest/download/Mr-Postman.dmg"}
    assert mac.news() == mac.news() == there and len(asked) == 1
    assert asked[0] == ("GET", "https://api.github.com/repos/anymeansai/Mr.-Postman/releases/latest", {"User-Agent": "Mr. Postman"})
    ahead[0] = timedelta(hours=23)
    assert mac.news() == there and len(asked) == 1
    ahead[0], answer[0] = timedelta(hours=25), None  # no internet: silent, and asked again the next time
    assert mac.news() == {} == mac.news() and len(asked) == 3
    for tag, files, new in ((f"v{news.VERSION}", None, False), ("v0.9.9", None, False), ("v9.0.0", ("Mr-Postman.apk",), False), ("next", None, False),
                            ("v9.0", None, True), ("v1.10.0", None, True), (None, None, False), ("v1.2.1; rm", None, False), ("v" + "9" * 5000, None, False)):
        ahead[0] += timedelta(days=2)
        answer[0] = release(tag, *([files] if files else []))
        assert bool(mac.news()) is new, tag
        # A code that leads to nothing helps nobody. Only when that is sure: the address is a good guess.
        assert app() == ("Mr-Postman.apk" if (files is None or "Mr-Postman.apk" in files) else "The app for your phone is not out yet. Try again after the next update.")
    ahead[0] += timedelta(days=2)
    answer[0] = release(files=["Mr-Postman.dmg"])
    assert mac.news()["version"] == "9.0.0" and "not out yet" in app()
    answer[0] = release()
    assert app() == "Mr-Postman.apk", "it came out a moment ago"
    ahead[0], answer[0] = ahead[0] + timedelta(days=2), None
    assert app() == "Mr-Postman.apk"
    # The copy for trying (android/README.md) never becomes the real one, whatever its number is.
    monkeypatch.setattr(news, "FILE", "Mr-Postman.apk")
    ahead[0], answer[0] = ahead[0] + timedelta(days=2), release(f"v{news.VERSION}")
    assert mac.news() == {}
    mac.for_trying = True
    assert mac.news() == {"version": news.VERSION, "url": news.GET + "Mr-Postman.apk", "real": True}
    ahead[0], answer[0] = ahead[0] + timedelta(days=2), release(files=["Mr-Postman.dmg"])
    assert mac.news() == {}
    mac.for_trying = False
    monkeypatch.setattr(news, "FILE", "Mr-Postman.dmg")
    for odd in ({}, {"data": []}, {"tag_name": "v9.0.0", "assets": [None, 5, {}]}, {"tag_name": ["v9.0.0"], "assets": "Mr-Postman.dmg"}, {"message": "rate limit"}):
        ahead[0] += timedelta(days=2)
        answer[0] = odd
        assert mac.news() == {}


# ---------------------------------------------------------------- the code on the screen


@pytest.fixture
def read_code():
    """Another program reads what our page draws, as the phone does."""
    if os.environ.get("MRPOSTMAN_BROWSER"):  # on GitHub it has to be there
        import zxingcpp
    else:
        zxingcpp = pytest.importorskip("zxingcpp")
    return lambda picture: [found.text for found in zxingcpp.read_barcodes(picture)]


def test_every_size_of_the_code_can_be_read(read_code):
    if not shutil.which("node"):
        pytest.skip("needs Node")
    draw = SCRIPT[SCRIPT.index("function qr(text) {"):SCRIPT.index("const PHONE = ")]
    dice, letters = random.Random(2), "".join(map(chr, range(32, 127)))
    # So much fits into each size with error correction M, says the standard.
    fits = [14, 26, 42, 62, 84, 106, 122, 152, 180, 213, 251, 287, 331, 362, 412, 450, 504, 560, 624, 666, 711, 779, 857, 911, 997, 1059,
            1125, 1190, 1264, 1370, 1452, 1538, 1628, 1722, 1809, 1911, 1989, 2099, 2213, 2331]
    texts = ["".join(dice.choice(letters) for _ in range(n + more)) for n in fits for more in (0, 1)]
    done = subprocess.run(["node", "-e", draw + "const all = JSON.parse(require('fs').readFileSync(0)); console.log(JSON.stringify(all.map(t => { "
                           "try { return qr(t).map(r => r.map(Number)); } catch (e) { return e.message; } })));"], input=json.dumps(texts), capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    drawn = json.loads(done.stdout)
    assert drawn.pop() == "That is too long for one code."
    for i, (text, grid) in enumerate(zip(texts, drawn)):
        assert len(grid) == 17 + 4 * ((i + 1) // 2 + 1), len(text)
        assert read_code(np.pad(np.where(grid, 0, 255).astype(np.uint8), 4, constant_values=255).repeat(3, 0).repeat(3, 1)) == [text]


def by_hand(picture, turned, blur, noise, width):
    """What a camera at arm's length makes of a screen: small, turned, not sharp, grey and with noise."""
    picture = picture.convert("L")
    picture = picture.resize((width, round(width * picture.height / picture.width)), Image.BILINEAR).rotate(turned, Image.BICUBIC, True, fillcolor=20)
    seen = np.asarray(picture.filter(ImageFilter.GaussianBlur(blur)), float) * 0.55 + 45
    return np.clip(seen + np.random.default_rng(1).normal(0, noise, seen.shape), 0, 255).astype(np.uint8)


SHOW = r"""
  const shot = n => page.screenshot({ path: `${process.env.SHOTS}/${n}.png` }), code = CODE;
  await it(s => { s.keys.zernio = true; }); await at('connections');
  const start = () => page.click('button:text-is("Use on my phone")'), mine = '#qr button:text-is("I have it, show my logins")';
  await start(); assert.equal(await page.innerText('#qr-h'), 'Use it on your phone'); await shot('start');
  await page.click(mine); await seen('#qr .err:has-text("Open the Mr. Postman app for this.")'); // a tab of a browser
  await answer('GET /api/news/phone', 200, { url: APP }); await page.click('#qr button:text-is("Get the app")'); await page.waitForSelector('#qr-code >> visible=true');
  assert.equal(await page.innerText('#qr-h'), "Scan this with your phone's camera"); assert.equal(await page.innerText('#qr-n'), ''); assert.match(await page.innerText('#qr-t'), /^Tap the link. A file downloads. Open it/); await shot('app');
  // The window of the Mac app: asks by itself, and hands over what came out of it.
  const app = says => page.evaluate(says => { window.askedFor = []; devices.app = () => ({ postMessage: m => { askedFor.push(JSON.parse(m)); setTimeout(() => devices.got(says)); } }); }, says);
  await app({}); await page.click(mine); await page.waitForTimeout(100); assert.equal(await page.innerText('#qr-h'), "Scan this with your phone's camera"); // a no
  assert.deepEqual(await page.evaluate(() => askedFor.map(t => [t.funcName, t.params])), [['_logins', []]]); await page.click('#qr [data-close]');
  assert.deepEqual(await asked('/api/logins/shown'), []); await app({ code, left: [] });
  const open = async () => { await start(); await page.click(mine); await page.waitForSelector('#qr-code >> visible=true'); };
  const white = () => page.$eval('#qr-code', c => c.width); // 0: there is no picture any more
  await open(); assert.match(await page.innerText('#qr-n'), /^Gone in (60|59) seconds$/); await shot('mac');
  assert.equal(await page.innerText('#qr-h'), 'Scan this in Mr. Postman on your phone'); assert.equal(await page.innerText('#qr-t p'), 'Not with the camera app.');
  assert.match(await page.innerText('#qr-t p:nth-child(2)'), /press "Get my logins from my Mac"/); assert.equal((await asked('/api/logins/shown')).length, 1);
  const box = await page.locator('#qr').boundingBox(); assert(box.y >= 0 && box.y + box.height <= 860, 'all of it can be seen');
  const [each, sharp] = await page.$eval('#qr-code', c => [c.getBoundingClientRect().width / c.width * devicePixelRatio, c.width]); assert(Math.abs(each - 1) < 0.01 && sharp > 300);
  assert(!await page.evaluate(code => document.documentElement.outerHTML.includes('sk_') || JSON.stringify(localStorage).includes('sk_'), code), 'only the picture has it');
  const empty = () => page.waitForFunction(() => !$('qr-code').width); await page.keyboard.press('Escape'); await empty(); assert(!await page.isVisible('#qr'));
  await open(); await page.clock.setFixedTime(Date.now() + 40000); await page.waitForFunction(() => /in (20|19|18) seconds/.test($('qr-n').textContent)); assert(await white());
  await page.clock.setFixedTime(Date.now() + 62000); await page.waitForFunction(() => $('qr-h').textContent === 'The code is gone');
  assert.equal((await page.innerText('#qr')).trim().replace(/\s+/g, ' '), 'The code is gone Show it again', 'nothing to scan, so nothing says to'); assert.equal(await white(), 0); assert(!await page.isVisible('#qr-code')); await shot('gone');
  await app({ code, left: ['Facebook'] }); await page.click('#qr button:text-is("Show it again")'); await page.waitForSelector('#qr-code >> visible=true');
  assert.match(await page.innerText('#qr-t'), /Facebook did not fit/); await page.evaluate(() => go('calendar')); await empty();
  await app({ error: 'There is nothing to take along yet.' }); await at('connections');
  await start(); await page.click(mine); await seen('#qr .err:has-text("nothing to take along")'); assert(!await page.isVisible('#qr-code'));
  assert.equal((await asked('/api/logins/shown')).length, 3); assert.deepEqual(await asked('/api/logins'), []);
  await answer('GET /api/news/phone', 400, { error: 'The app for your phone is not out yet.' }); await page.click('#qr-app'); await seen('#qr .err:has-text("not out yet")');
"""


@pytest.mark.parametrize("much", [False, True])
def test_the_code_on_the_mac(pretend, pair, read_code, monkeypatch, tmp_path, much):  # noqa: F811
    monkeypatch.setenv("SHOTS", str(tmp_path))
    pair.on("mac")
    save({**KEYS, "facebook": {**KEYS["facebook"], "token": "EAAB" + "x9Yz" * (140 if much else 45)}})
    code = show(pair.mac)["code"]
    assert (len(code) > 1100) is much
    tell(pretend, SHOW.replace("CODE", json.dumps(code), 1).replace("APP", json.dumps(news.GET + news.APP), 1))
    with Image.open(tmp_path / "app.png") as picture:
        assert read_code(picture.convert("L")) == ["https://github.com/anymeansai/Mr.-Postman/releases/latest/download/Mr-Postman.apk"]
    with Image.open(tmp_path / "mac.png") as picture:
        assert read_code(picture.convert("L")) == [code]
        for turned, blur, noise in ((0, 0.6, 3), (7, 0.6, 4), (-20, 0.6, 3), (91, 0.8, 3)):  # as wide as a phone's camera takes it
            seen = read_code(by_hand(picture, turned, blur, noise, 1700))
            assert seen == [code], (turned, blur, noise)
            assert logins.read(seen[0]) == logins.read(code)
    with Image.open(tmp_path / "gone.png") as picture:
        assert read_code(picture.convert("L")) == []


# ---------------------------------------------------------------- the same page on the phone

ON_PHONE = r"""
  const phone = async () => { await page.setViewportSize({ width: 412, height: 860 }); await page.route(base, async r => { const got = await r.fetch(); await r.fulfill({ response: got, body: (await got.text()).replace(/\bMac\b/g, 'phone').replace('<html ', '<html data-on="phone" ') }); }); await reload(); };
  const fresh = s => { s.songs = []; s.videos = []; s.posts = []; for (const k in s.keys) s.keys[k] = false; for (const p in s.connections) s.connections[p] = { route: 'zernio', ok: false, name: '', detail: 'Not connected yet.' }; };
  const works = s => { for (const k in s.keys) s.keys[k] = true; for (const p in s.connections) s.connections[p] = { route: 'zernio', ok: p !== 'facebook', name: p === 'facebook' ? '' : '@nova', detail: '' }; s.other = true; };
  const get = where => page.locator(`${where} button:has-text("Get my logins from my Mac")`);
  const scan = async where => { await get(where).click(); await seen('#ask-h:has-text("On your Mac first")'); await page.click('#ask button:text-is("Open the camera")'); };
"""


def test_a_new_phone_gets_the_logins(pretend):  # noqa: F811
    tell(pretend, ON_PHONE + r"""
  await phone(); await it(fresh); await at('make');
  await seen('#m-song :text("Already have Mr. Postman on your Mac?")');
  await get('#m-song').click(); assert.equal(await page.innerText('#ask-t'), 'Open Mr. Postman there, then Connections. Press Use on my phone, then "I have it, show my logins".');
  await page.click('#ask button:text-is("Not now")'); assert.deepEqual(await asked('/api/logins/scan'), []); // no camera before that
  await answer('/api/logins/scan', 200, { found: false, there: '' }); await scan('#m-song'); await seen('#ask-h:has-text("On your Mac first")'); // gone back: the same words again
  assert.equal((await asked('/api/logins/scan')).length, 1); await page.click('#ask-no'); await page.waitForTimeout(150);
  assert.deepEqual(await asked('/api/logins/keep'), []); assert(await page.isVisible('#m-song')); assert.equal((await asked('/api/logins/scan')).length, 1);
  await answer('/api/logins/scan', 400, { error: 'That is not the code from your computer.' }); await scan('#m-song'); await seen('#m-song .err:has-text("not the code")');
  // They are saved, and what they can do comes one by one.
  await answer('/api/logins/scan', 200, { found: true, there: '' }); await it(s => { for (const k in s.keys) s.keys[k] = true; for (const p in s.connections) s.connections[p] = { route: 'zernio', ok: false, name: '', detail: 'Checking...', checking: true }; }, false);
  await scan('#m-song'); await page.waitForSelector('#connections >> visible=true'); await page.waitForTimeout(150);
  assert.deepEqual(await page.$$eval('.conn .state', s => s.slice(0, 4).map(x => x.textContent)), Array(4).fill('Checking your login')); assert(!await page.isVisible('#toast')); assert(!await page.isVisible('#conn-tiktok .btn:text-is("Connect")'));
  await it(works); await seen('#toast:text-is("Connected: TikTok, Instagram, YouTube. Not yet: Facebook")');
  assert.deepEqual(await asked('/api/logins/keep'), [{ yes: true }]); assert.equal(await page.locator('.err').count(), 0);
  await seen('#two p:has-text("Your Mac and your phone each have their own videos.")'); assert(!await page.isVisible('button:text-is("Use on my phone")'));
  await at('make'); assert(!await get('#m-song').isVisible(), 'only a phone with nothing on it asks for that here');
""")


def test_a_question_before_the_phone_changes_its_logins(pretend):  # noqa: F811
    tell(pretend, ON_PHONE + r"""
  await phone(); await at('connections'); await answer('/api/logins/scan', 200, { found: true, there: 'YouTube and Facebook' });
  await scan('#two'); await seen('#ask-t:text-is("New logins for YouTube and Facebook.")'); assert.doesNotMatch(await page.innerText('#ask-t'), /planned/);
  await page.click('#ask-no'); await page.waitForTimeout(150); assert.deepEqual(await asked('/api/logins/keep'), [{ yes: false }]);
  await answer('/api/logins/scan', 200, { found: true, there: 'YouTube', posts: 4 });
  await scan('#two'); await seen('#ask-t:text-is("New logins for YouTube. 4 planned posts still go out, but you may not be able to stop them here.")'); await page.click('#ask-yes'); await page.waitForTimeout(300); assert.deepEqual(await asked('/api/logins/keep'), [{ yes: false }, { yes: true }]);
""")


def test_the_line_that_opens_the_settings_of_the_phone(pretend):  # noqa: F811
    tell(pretend, ON_PHONE + r"""
  await phone(); await it(s => { s.alerts = [{ id: 'asleep', level: 'warn', text: 'Your phone keeps me asleep. Posts may not go out.\nBattery: choose Unrestricted.', action: { label: 'Fix it', open: 'settings' } }]; }); await at('make');
  const words = page.locator('#alerts .note > span'), one = await words.evaluate(e => parseFloat(getComputedStyle(e).lineHeight)); assert((await words.innerText()).split('\n').length === 2 && (await words.boundingBox()).height > 1.9 * one);
  await page.click('#alerts button:text-is("Fix it")'); await page.waitForTimeout(150); assert.deepEqual(await asked('/api/open'), [{ what: 'settings' }]); assert(await page.isVisible('#make'));
  await answer('/api/open', 500, { error: 'That did not work.' }); await page.click('#alerts button:text-is("Fix it")'); await seen('#toast:has-text("That did not work.")');
""")


def test_the_lines_above_the_editor_of_the_phone(pretend):  # noqa: F811
    """They took 200 of its 915 dots and more, and the video shrank to a stamp."""
    tell(pretend, ON_PHONE + r"""
  await phone(); const lines = () => page.$$eval('#alerts .note > span', all => all.map(e => e.textContent)), edit = async () => { await page.evaluate(() => editor.open('v0')); await page.waitForSelector('#r-edit >> visible=true'); await page.waitForTimeout(150); };
  const asleep = { id: 'asleep', level: 'warn', text: 'Your phone keeps me asleep.', action: { label: 'Fix it', open: 'settings' } }, bad = n => ({ id: 'stuck-' + n, level: 'error', text: `${n} posts did not go out.`, action: { label: 'Show', view: 'calendar' } });
  const tells = (...all) => it(s => { s.alerts = all; }); await tells(asleep); await at('make'); assert.equal((await lines()).length, 1);
  await edit(); assert.deepEqual(await lines(), [], 'the one about the phone can wait for the next page');
  await tells(bad(2), bad(3), asleep); assert.deepEqual(await lines(), ['2 posts did not go out.']);
  const line = await page.locator('#alerts .note').boundingBox(), x = await page.locator('#alerts .btn.icon').boundingBox(), go_ = await page.locator('#alerts a.btn').boundingBox(); assert(Math.abs(x.y + x.height / 2 - go_.y - go_.height / 2) < 2, 'its X fell onto a row of its own'); assert(line.height < 110, 'it is ' + line.height + ' high');
  await page.click('#alerts .btn.icon'); assert.deepEqual(await lines(), ['3 posts did not go out.']); await at('make'); assert.equal((await lines()).length, 2);
""")


@pytest.mark.parametrize("width", [412, 393, 360])
def test_two_videos_side_by_side_fit_on_the_phone(pretend, width):  # noqa: F811
    """With the arrow that only the phone has, the row under a video was wider than the video: the second one ran off the screen."""
    tell(pretend, ON_PHONE + r"""
  await phone(); await page.setViewportSize({ width: WIDTH, height: 860 }); await it(s => { s.posts = []; }); await at('review');
  const cards = await page.$$eval('#review .vid', all => { const box = e => e.getBoundingClientRect().toJSON(); return all.map(v => ({ card: box(v), film: box(v.querySelector('.stamp')), row: [...v.querySelectorAll('.foot > *')].filter(e => e.offsetWidth).map(box) })); }); assert.equal(cards.length, 3);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), WIDTH, 'the page slides sideways'); assert(cards[1].card.top === cards[0].card.top && cards[1].film.left - cards[0].film.right >= 12, 'they are not side by side, with room between them');
  for (const { card, film, row } of cards) {
    assert(film.right <= card.right + 0.5 && card.right <= WIDTH - 12); assert.equal(row.length, 5);
    for (const [i, a] of row.entries()) { assert(a.left >= card.left - 0.5 && a.right <= card.right + 0.5, 'button ' + i + ' sticks out: ' + JSON.stringify([a, card])); if (i) assert(a.right - a.left >= 30 && a.bottom - a.top >= 43, 'too small for a thumb: ' + JSON.stringify(a)); for (const b of row.slice(i + 1)) assert(a.right <= b.left + 0.5 || a.bottom <= b.top + 0.5, 'one lies on the other'); }
  }
  await page.click('#review .vid:nth-child(2) [aria-label="Save to my phone"]'); await seen('#toast:has-text("Saved.")'); assert.deepEqual(await asked('/api/open'), [{ what: 'save', id: 'v1' }]); assert.equal(await page.evaluate(() => scrollX), 0);
""".replace("WIDTH", str(width)))


def test_a_zernio_key_that_does_not_work(pretend):  # noqa: F811
    """The card said "in Connections" there, and its yellow button only said the same once more."""
    tell(pretend, ON_PHONE + r"""
  await phone(); await it(s => { s.connections.tiktok = { route: 'zernio', ok: false, name: '', detail: 'Zernio did not accept your key. Paste a new one in Connections.' }; }); await at('connections');
  assert.equal(await page.innerText('#conn-tiktok [data-why]'), 'Zernio did not accept your key. Paste a new one.');
  await page.click('#conn-tiktok button:text-is("Connect")'); await seen('#guide h2:text-is("Bring back the key")'); assert(await page.isVisible('#guide input')); assert.deepEqual(await asked('/api/connect/zernio/tiktok'), []);
  await page.click('#guide [data-close]'); await page.click('#conn-instagram button:text-is("Connect")'); await page.waitForTimeout(200); assert.equal((await asked('/api/connect/zernio/instagram')).length, 1, 'with a good key it goes on at Zernio');
""")


def test_what_disconnecting_does_to_the_other_one(pretend):  # noqa: F811
    look = r"""
  const says = async (place, route, words) => {
    await it(s => { s.other = OTHER; s.settings.routes = { ...s.settings.routes, youtube: 'direct', facebook: 'direct', [place]: route }; s.connections[place] = { ...s.connections[place], ok: true, name: '@nova', route }; });
    await at('connections'); await page.click(`#conn-${place} button:text-is("Disconnect")`); const text = await page.innerText('#ask-t'); await page.click('#ask-no');
    assert.equal(/The same login on your (phone|Mac) stops too/.exec(text)?.[1], words, place + ' ' + route + ': ' + text);
  };
"""
    tell(pretend, look.replace("OTHER", "true") + r"""
  await says('tiktok', 'zernio', 'phone'); await says('youtube', 'direct', 'phone'); await says('youtube', 'zernio', 'phone'); await says('facebook', 'direct', undefined);
  assert.match(await page.innerText('#two p'), /^If you also use it on your phone: /); // only the code was shown here""")
    tell(pretend, ON_PHONE + look.replace("OTHER", "true") + r"""
  await phone(); await says('tiktok', 'zernio', 'Mac'); await says('youtube', 'direct', undefined); await says('facebook', 'direct', undefined);""")
    tell(pretend, look.replace("OTHER", "false") + "await says('tiktok', 'zernio', undefined); await says('youtube', 'direct', undefined);")


def test_the_line_about_a_newer_version(pretend):  # noqa: F811
    tell(pretend, r"""
  await at('connections'); assert(!await page.isVisible('#connections [data-new]')); // there is none, or no internet
  const url = 'https://github.com/anymeansai/Mr.-Postman/releases/latest/download/Mr-Postman.apk';
  await answer('GET /api/news', 200, { version: '9.0.0', url }); await at('make'); await at('connections');
  await seen('#connections [data-new]:has-text("New version of Mr. Postman: 9.0.0")');
  assert.equal(await page.getAttribute('#connections [data-new] a', 'href'), url);
  await page.setViewportSize({ width: 412, height: 860 }); await at('make'); await page.click('#burger'); await seen('#menu [data-new]:has-text("New version")');
  assert.equal(await page.getAttribute('#menu [data-new] a', 'href'), url);
  await page.click('#menu [data-close]'); await answer('GET /api/news', 200, { version: '9.0.0', url, real: true }); await at('connections'); // the copy for trying
  await seen('#connections [data-new]:has-text("The real Mr. Postman is out. It starts empty.")'); assert.doesNotMatch(await page.innerText('#connections [data-new]'), /New version/); await at('make');
  await answer('GET /api/news', 200, {}); await at('connections'); await page.waitForTimeout(200); assert(!await page.isVisible('#connections [data-new]'));
""")
