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
import threading
from datetime import UTC, datetime, timedelta

import httpx
import numpy as np
import pytest
from PIL import Image, ImageFilter
from test_ui import SCRIPT, in_browser, pretend, tell  # noqa: F401

from postman import androidapp, engine, logins, news, publish, secrets
from postman.engine import Refused
from postman.publish import base
from postman.server import create_app

KEYS = {
    "zernio": "sk_" + "Zx81" * 16, "pixabay": "12345678-" + "ab12cd34" * 4,
    "youtube_client": {"client_id": "123456789012-abc_def.apps.googleusercontent.com", "client_secret": "GOCSPX-" + "Qw7_" * 7},
    "youtube_token": {"refresh_token": "1//0" + "e-R_" * 25},
    "facebook": {"page_id": "555000111", "name": "Nova 'Béats' \U0001f3b9", "token": "EAAB" + "x9Yz" * 45},
}
PRIVATE = [KEYS["zernio"], KEYS["pixabay"], KEYS["youtube_client"]["client_secret"], KEYS["youtube_token"]["refresh_token"], KEYS["facebook"]["token"]]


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
            return found, self.phone.keep_logins({"yes": yes}) if found["found"] else None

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
    shown = mac.show_logins()
    assert shown["left"] == [] and mac.state()["other"] is True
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
    code = pair.mac.show_logins()["code"]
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
    code = pair.mac.show_logins()["code"]
    pair.on("phone")
    save({"youtube_client": {**KEYS["youtube_client"], "client_secret": "GOCSPX-mine-mine"}, "youtube_token": {"refresh_token": "1//0mine-mine"},
          "facebook": KEYS["facebook"]})
    assert pair.scan(code)[0]["there"] == "YouTube"
    assert secrets.get("youtube_token") is None and secrets.get_json("facebook") == KEYS["facebook"], "what did not come along stays"
    pair.on("mac")
    save({"youtube_client": ""})
    save({"youtube_token": KEYS["youtube_token"]})
    assert "youtube" not in json.loads(pair.mac.show_logins()["code"][4:]), "a login alone is of no use"


def test_what_the_mac_can_not_show(pair, monkeypatch):
    mac = pair.on("mac")
    with pytest.raises(Refused, match="nothing to take along yet"):
        mac.show_logins()
    # In the middle of choosing a Page: there is a login of the person, which stays here, and no Page.
    save({"facebook": {"choices": [{"id": "1", "name": "Nova", "token": "T" * 50}]}})
    with pytest.raises(Refused, match="nothing to take along yet"):
        mac.show_logins()
    save({**KEYS, "facebook": {**KEYS["facebook"], "token": "EAAB" + "x" * 595, "name": "\U0001f3b9" * 75, "choices": [{"token": "never " * 9}]}})
    shown = mac.show_logins()
    assert shown["left"] == ["Facebook"] and len(shown["code"]) <= logins.MOST and "facebook\":{" not in shown["code"]
    monkeypatch.setattr(secrets, "refused", lambda: True)
    with pytest.raises(Refused, match="did not let me read"):
        mac.show_logins()
    monkeypatch.undo()


def test_only_a_whole_code_from_our_mac_counts(pair):
    pair.on("mac")
    save(KEYS)
    code = pair.mac.show_logins()["code"]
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

    answer = ask(pair.mac, "POST", "/api/logins", json={})
    assert answer.status_code == 200 and answer.json()["code"].startswith("MRP1") and "no-store" in answer.headers["cache-control"]
    for method, own in (("POST", False), ("GET", False), ("GET", True)):
        refused = ask(pair.mac, method, "/api/logins", own)
        assert refused.status_code >= 400 and "MRP1" not in refused.text
    assert [ask(pair.mac, "POST", p, json={"yes": True}).status_code for p in ("/api/logins/scan", "/api/logins/keep")] == [404, 404]
    code = answer.json()["code"]
    pair.on("phone")
    assert ask(pair.phone, "POST", "/api/logins", json={}).status_code == 404, "the phone gives nothing away"
    pair.phone._phone.sees = code
    assert ask(pair.phone, "POST", "/api/logins/scan", False, json={}).status_code == 403 and not pair.phone._phone.scans
    scanned = ask(pair.phone, "POST", "/api/logins/scan", json={})
    kept = ask(pair.phone, "POST", "/api/logins/keep", json={"yes": True})
    assert (scanned.json(), kept.json()) == ({"found": True, "there": ""}, {"ok": True})
    assert not [key for key in PRIVATE if key in caplog.text + scanned.text + kept.text]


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
  await page.click('button:text-is("Use on my phone")'); assert.match(await page.innerText('#ask-t'), /can post for you/);
  await page.click('#ask-no'); assert.deepEqual(await asked('/api/logins'), []); // nothing is even fetched before the yes
  await answer('/api/logins', 200, { code, left: [] });
  const open = async () => { await page.click('button:text-is("Use on my phone")'); await page.click('#ask-yes'); await page.waitForSelector('#qr-code >> visible=true'); };
  const white = () => page.$eval('#qr-code', c => c.width); // 0: there is no picture any more
  await open(); assert.match(await page.innerText('#qr-n'), /^Gone in (60|59) seconds$/); await shot('mac');
  const box = await page.locator('#qr').boundingBox(); assert(box.y >= 0 && box.y + box.height <= 860, 'all of it can be seen');
  const [each, sharp] = await page.$eval('#qr-code', c => [c.getBoundingClientRect().width / c.width * devicePixelRatio, c.width]); assert(Math.abs(each - 1) < 0.01 && sharp > 300);
  assert(!await page.evaluate(code => document.documentElement.outerHTML.includes('sk_') || JSON.stringify(localStorage).includes('sk_'), code), 'only the picture has it');
  const empty = () => page.waitForFunction(() => !$('qr-code').width); await page.keyboard.press('Escape'); await empty(); assert(!await page.isVisible('#qr'));
  await open(); await page.clock.setFixedTime(Date.now() + 40000); await page.waitForFunction(() => /in (20|19|18) seconds/.test($('qr-n').textContent)); assert(await white());
  await page.clock.setFixedTime(Date.now() + 62000); await page.waitForFunction(() => $('qr-n').textContent === 'The code is gone.');
  assert.equal(await white(), 0); assert(!await page.isVisible('#qr-code')); await shot('gone');
  await answer('/api/logins', 200, { code, left: ['Facebook'] }); await page.click('#qr-again'); await page.waitForSelector('#qr-code >> visible=true');
  assert.match(await page.innerText('#qr-t'), /Facebook did not fit/); await page.evaluate(() => go('calendar')); await empty();
  await answer('/api/logins', 400, { error: 'There is nothing to take along yet.' }); await at('connections');
  await page.click('button:text-is("Use on my phone")'); await page.click('#ask-yes'); await seen('#two .err:has-text("nothing to take along")'); assert(!await page.isVisible('#qr'));
  assert.equal((await asked('/api/logins')).length, 4);
"""


@pytest.mark.parametrize("much", [False, True])
def test_the_code_on_the_mac(pretend, pair, read_code, monkeypatch, tmp_path, much):  # noqa: F811
    monkeypatch.setenv("SHOTS", str(tmp_path))
    pair.on("mac")
    save({**KEYS, "facebook": {**KEYS["facebook"], "token": "EAAB" + "x9Yz" * (140 if much else 45)}})
    code = pair.mac.show_logins()["code"]
    assert (len(code) > 1100) is much
    tell(pretend, SHOW.replace("CODE", json.dumps(code), 1))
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
"""


def test_a_new_phone_gets_the_logins(pretend):  # noqa: F811
    tell(pretend, ON_PHONE + r"""
  await phone(); await it(fresh); await at('make');
  await seen('#m-song :text("Already have Mr. Postman on your Mac?")');
  await answer('/api/logins/scan', 200, { found: false, there: '' }); await get('#m-song').click(); await page.waitForTimeout(200); // gone back
  assert.deepEqual(await asked('/api/logins/keep'), []); assert(await page.isVisible('#m-song'));
  await answer('/api/logins/scan', 400, { error: 'That is not the code from your computer.' }); await get('#m-song').click(); await seen('#m-song .err:has-text("not the code")');
  await answer('/api/logins/scan', 200, { found: true, there: '' }); await it(works, false); await get('#m-song').click();
  await page.waitForSelector('#connections >> visible=true'); await seen('#toast:has-text("Connected: TikTok, Instagram, YouTube")');
  assert.deepEqual(await asked('/api/logins/keep'), [{ yes: true }]); assert.equal(await page.locator('.err').count(), 0);
  await seen('#two p:has-text("Your Mac and your phone each have their own videos.")'); assert(!await page.isVisible('button:text-is("Use on my phone")'));
  await at('make'); assert(!await get('#m-song').isVisible(), 'only a phone with nothing on it asks for that here');
""")


def test_a_question_before_the_phone_changes_its_logins(pretend):  # noqa: F811
    tell(pretend, ON_PHONE + r"""
  await phone(); await at('connections'); await answer('/api/logins/scan', 200, { found: true, there: 'YouTube and Facebook' });
  await get('#two').click(); await seen('#ask-t:has-text("other logins here for YouTube and Facebook. The ones from your Mac")'); await page.click('#ask-no'); await page.waitForTimeout(150);
  assert.deepEqual(await asked('/api/logins/keep'), [{ yes: false }]);
  await get('#two').click(); await page.click('#ask-yes'); await page.waitForTimeout(300); assert.deepEqual(await asked('/api/logins/keep'), [{ yes: false }, { yes: true }]);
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
  await says('tiktok', 'zernio', 'phone'); await says('youtube', 'direct', 'phone'); await says('youtube', 'zernio', 'phone'); await says('facebook', 'direct', undefined);""")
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
  await page.click('#menu [data-close]'); await answer('GET /api/news', 200, {}); await at('connections'); await page.waitForTimeout(200); assert(!await page.isVisible('#connections [data-new]'));
""")
