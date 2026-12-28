"""The screen: one safe, self-contained file that keeps to the agreed addresses and really works in a browser.

The browser half needs Node with Playwright. Where those are missing it is skipped, the rest always runs.
MRPOSTMAN_BROWSER picks the engine: chromium when it is not set, webkit is what the window of the Mac app uses. A browser
that was asked for by name and is missing is a failure, so nothing is skipped without anybody noticing.
"""

import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pytest
from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont, ImageOps

from postman import ff, layers, textart

from postman import beats

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "postman/ui/index.html").read_text("utf-8")
SCRIPT = re.search(r"<script>(.*?)</script>", PAGE, re.S)[1]
VOID = {"meta", "link", "input", "img", "br", "hr", "path", "use", "rect", "circle", "line"}


class Reader(HTMLParser):
    """Every element with its attributes, its own words and what is around it."""

    def __init__(self):
        super().__init__()
        self.all, self.open = [], []

    def handle_starttag(self, tag, attrs):
        item = {"tag": tag, "text": "", "parents": list(self.open), **{"@" + k: v or "" for k, v in attrs}}
        self.all.append(item)
        if tag not in VOID:
            self.open.append(item)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.open.pop()

    def handle_endtag(self, tag):
        while self.open and self.open.pop()["tag"] != tag:
            pass

    def handle_data(self, data):
        for item in self.open:
            item["text"] += data


reader = Reader()
reader.feed(PAGE)
ELEMENTS = reader.all
IDS = [e["@id"] for e in ELEMENTS if "@id" in e]


def tags(*names):
    return [e for e in ELEMENTS if e["tag"] in names]


# ---------------------------------------------------------------- the file


def test_everything_is_inside_the_one_file():
    assert not [e for e in ELEMENTS if "@src" in e]
    for link in tags("link"):
        assert link["@href"].startswith("data:"), link
    assert not re.search(r"@import|url\(\s*['\"]?(https?:)?//", PAGE)
    assert len(tags("script")) == 1  # the server lets in exactly the scripts it finds here
    assert PAGE.count("__TOKEN__") == 1
    assert "Archivo Black" in PAGE and (ROOT / "postman/fonts/OFL-archivoblack.txt").is_file()


def test_the_head_is_complete():
    meta = {e.get("@name") or e.get("@http-equiv"): e["@content"] for e in tags("meta") if "@content" in e}
    assert tags("html")[0]["@lang"] == "en" and tags("title")[0]["text"].strip()
    assert "width=device-width" in meta["viewport"] and "maximum-scale" not in meta["viewport"]
    assert "noindex" in meta["robots"] and len(meta["description"]) > 30
    assert "default-src 'none'" in meta["Content-Security-Policy"]
    assert len(tags("noscript")[0]["text"].strip()) > 20


def test_ids_match_up():
    assert not [i for i, n in Counter(IDS).items() if n > 1]
    wanted = set(re.findall(r"\$\('([\w-]+)'\)", SCRIPT)) | set(re.findall(r"\bon\('([\w-]+)'", SCRIPT))
    for e in ELEMENTS:
        for key in ("@for", "@aria-labelledby", "@aria-describedby", "@aria-controls"):
            wanted |= set(e.get(key, "").split())
        if e["tag"] == "use":
            wanted.add(e["@href"][1:])
    wanted |= {"i-" + name for name in re.findall(r"\bicon\('([\w-]+)'", SCRIPT)}
    assert not wanted - set(IDS)


def test_everything_you_can_fill_in_has_a_name():
    labels = {e["@for"] for e in tags("label") if "@for" in e}
    for e in tags("input", "select", "textarea"):
        inside = [p for p in e["parents"] if p["tag"] == "label" and p["text"].strip()]
        assert inside or e.get("@aria-label") or e.get("@id") in labels, e
    assert all("@alt" in e for e in tags("img"))


def test_names_and_words_from_outside_never_become_code():
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|srcdoc", SCRIPT)
    assert not [e for e in ELEMENTS for key in e if key.startswith("@on")]
    for target in re.findall(r'<a [^>]*target="_blank"[^>]*>', PAGE):
        assert "noopener" in target


def test_no_code_is_lost_behind_a_comment():
    """A note in the middle of a line switches off everything after it, without any error."""
    for line in SCRIPT.splitlines():
        note = re.search(r"(?<![:'\"/\\])//\s(.*)$", line)
        assert not note or not re.search(r"\w\(.*\).*;", note[1]), line


def test_the_script_can_be_read(tmp_path):
    if not shutil.which("node"):
        pytest.skip("needs Node")
    (tmp_path / "page.js").write_text(SCRIPT, "utf-8")
    done = subprocess.run(["node", "--check", tmp_path / "page.js"], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


# ---------------------------------------------------------------- what was agreed


def test_only_agreed_addresses_are_used():
    design = (ROOT / "docs/DESIGN.md").read_text("utf-8")
    agreed = {re.sub(r"\{\w+\}", "*", p) for p in re.findall(r"/api/[\w/{}]+(?:\.png|\.jpg)?", design.replace("{pixabay|zernio}", "{x}"))}
    agreed |= {"/api/posts/*/*"}  # cancel, retry and resolve share a line there
    used = {re.sub(r"\$\{[^}]*\}", "*", p) for p in re.findall(r"['`](/api/[^'`?]*)", SCRIPT)}
    assert len(used) > 20
    assert not used - agreed


def test_the_song_link_says_where_it_goes():
    hint = re.search(r'id="s-link"[^>]*><span[^>]*>([^<]+)<', PAGE)[1]
    assert f"'{re.search('"(.+)"', hint)[1]}'" in SCRIPT  # it names the button that is there today


def test_plain_words_outside_the_guides():
    jargon = re.compile(r"\b(APIs?|OAuth|render\w*|queued?|endpoints?|tokens?|batch\w*|payload|sync)\b", re.I)
    shown = [e["text"] for e in tags("main", "header", "footer", "dialog", "noscript")]
    outside = SCRIPT[:SCRIPT.index("const GUIDES = {")] + SCRIPT[SCRIPT.index("const guide = {"):]
    # Sentences and labels start with a capital; names used by the code do not.
    shown += re.findall(r"'([A-Z][^'\n]*)'", outside) + re.findall(r"`([A-Z][^`\n]*)`", outside)
    for words in shown:
        words = re.sub(r"\$\{[^}]*\}", "", words)
        assert not jargon.search(words), jargon.search(words)[0] + ": " + words.strip()[:200]


def test_tiktok_rules():
    by_id = {e["@id"]: e for e in ELEMENTS if "@id" in e}
    for name in ("tt-comment", "tt-duet", "tt-stitch", "tt-own", "tt-paid", "p-seen"):
        assert "@checked" not in by_id[name], name
    text = " ".join(PAGE.split())
    assert "By posting, you agree to TikTok's" in text
    assert "Music Usage Confirmation" in text and "Branded Content Policy" in text
    assert "https://www.tiktok.com/legal/page/global/music-usage-confirmation/en" in PAGE


def test_nothing_personal_and_no_emoji():
    assert not re.search(r"[\w.+-]+@[\w-]+\.\w{2,}", PAGE)
    assert not re.search("[\U0001f000-\U0001faff\u2600-\u27bf]", PAGE)
    assert not re.search(r"TODO|FIXME|lorem ipsum|console\.log", PAGE)


# ---------------------------------------------------------------- in a real browser

BEAT, FIRST, RATE = 60 / 174, 0.213, 44100


def tune() -> bytes:
    """Silence with a short tick exactly on every beat."""
    sound = np.zeros(RATE * 20)
    n = 0
    while (at := round((FIRST + n * BEAT) * RATE)) < len(sound) - 200:
        sound[at:at + 200] = 0.8 * np.exp(-np.arange(200) / 40)
        n += 1
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((sound * 32767).astype("<i2").tobytes())
    return out.getvalue()


def example() -> dict:
    soon = datetime.now(timezone.utc) + timedelta(days=1)
    words = {p: {"title": "", "caption": "Night #dnb"} for p in ("tiktok", "instagram", "youtube", "facebook")}
    song = {"id": "s1", "title": "<b>Night</b>", "artist": "Someone", "link": "", "hashtags": ["dnb"], "status": "ready",
            "error": None, "has_cover": False, "confirmed": False, "created": "2026-01-01T00:00:00Z",
            "analysis": {"bpm": 174, "beat": BEAT, "first_downbeat": FIRST, "duration": 20, "drops": [FIRST + 16 * BEAT],
                         "bars": 14, "energy": [0.5] * 14, "waveform": [0.5] * 400, "tempo_ok": True, "bar_ok": True,
                         "drop_ok": True, "sound_start": FIRST, "busy": [0.1] * 8 + [0.9] * 20}}
    videos = [{"id": f"v{i}", "song_id": "s1", "batch_id": "b1", "status": "ready", "error": None, "progress": 1, "rev": 1,
               "hook": f"words {i}", "captions": words, "duration": 20, "bars": 12, "kind": "drop",
               "created": "2026-01-01T00:00:00Z"} for i in range(3)]
    post = {"id": "p1", "video_id": "v2", "platform": "tiktok", "route": "zernio", "status": "scheduled", "url": None,
            "when": soon.isoformat(), "detail": None, "hook": "words 2", "created": "2026-01-01T00:00:00Z"}
    return {"version": "1", "home": "/Users/you/Mr Postman", "timezone": "UTC", "songs": [song], "videos": videos,
            "clips": {"count": 9, "seconds": 90, "problems": []}, "posts": [post], "alerts": [], "settings": {"routes": {}},
            "jobs": {"rendering": None, "queued": 0, "sending": 0, "message": None},
            "connections": {p: {"route": "zernio", "ok": p == "tiktok", "name": "@me" if p == "tiktok" else "", "detail": ""}
                            for p in words},
            "keys": {"pixabay": False, "zernio": True, "youtube_client": False, "facebook": False}}


DRIVE = r"""
const chosen = require('playwright')[process.argv[3]], assert = require('assert'), base = process.argv[2];
(async () => {
  const browser = await chosen.launch(chosen.name() === 'chromium' ? { args: ['--autoplay-policy=no-user-gesture-required'] } : {});
  for (const width of [360, 1280]) {
    const page = await browser.newPage({ viewport: { width, height: 800 } }), wrong = [];
    page.setDefaultTimeout(8000);
    page.on('pageerror', e => wrong.push(e.message));
    page.on('console', m => m.type() === 'error' && !/status of 404/.test(m.text()) && wrong.push(m.text() + ' ' + m.location().url)); // no pictures here
    await page.addInitScript(() => {
      window.starts = []; const start = AudioBufferSourceNode.prototype.start;
      AudioBufferSourceNode.prototype.start = function (t, from) { starts.push({ t, from, now: this.context.currentTime, first: beat.a.first_downbeat }); return start.apply(this, arguments); };
    });
    await page.goto(base); await page.waitForFunction(() => S);
    for (const name of ['make', 'review', 'review/post', 'calendar', 'connections']) {
      await page.evaluate(n => go(n), name); await page.waitForTimeout(80);
      assert(await page.isVisible('#' + name.split('/')[0]), name);
      const wide = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
      assert(wide <= 0, `${name} is ${wide}px too wide at ${width}`);
      const nameless = await page.$$eval('button, a', all => all.filter(e => e.offsetHeight && !(e.innerText.trim() || e.ariaLabel || e.matches('.sr') && e.textContent.trim())).map(e => e.outerHTML));
      assert.deepEqual(nameless, []);
    }
    assert.equal((await page.$$eval('#connections button', all => all.filter(b => b.offsetHeight && b.innerText === 'Disconnect'))).length, 1); // only where something is connected

    // where no tab can be opened (the window of the Mac app) the sign-in page still gets there, through a link
    const away = page.context().waitForEvent('page');
    await page.evaluate(() => { window.open = () => null; }); await page.click('#conn-instagram button:text-is("Connect")');
    assert((await away).url() === 'about:blank' || (await away).url().endsWith('/away')); await (await away).close();
    assert((await page.getAttribute('#conn-instagram .err a', 'href')).endsWith('/away'));

    // typed words stay put while news comes in
    await page.evaluate(() => go('review')); await page.waitForTimeout(80);
    await page.evaluate(() => editor.open('v0')); await page.waitForFunction(() => editor.d?.view); await page.evaluate(() => editor.use('text')); await page.fill('#ed-hook', 'my own words');
    await fetch(base + 'news'); await page.evaluate(() => refresh());
    assert.equal(await page.inputValue('#ed-hook'), 'my own words');
    assert.match(await page.innerText('#ed-saved'), /^Sav(ing|ed)$/); await page.waitForTimeout(100);
    const wide = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth); assert(wide <= 0, `the editor is ${wide}px too wide at ${width}`);

    // the clicks sit exactly on the beat, before and after a nudge
    await page.evaluate(() => go('make')); await page.click('#m-songs button');
    await page.waitForFunction(() => beat.sound); await page.click('#b-play'); await page.waitForTimeout(500);
    await page.click('text=A touch later'); await page.waitForTimeout(400);
    const [off, grids] = await page.evaluate(len => {
      const [song, ...clicks] = starts, far = c => { const x = (song.from + c.t - song.t - c.first) / len; return Math.abs(x - Math.round(x)) * len; };
      return [clicks.map(c => c.t < c.now ? 9 : far(c)), [...new Set(clicks.map(c => c.first / len))]];
    }, BEAT);
    assert(off.length > 4 && Math.max(...off) < 1e-4, 'clicks off by ' + off.join());
    assert(grids.length === 2 && Math.abs(grids[1] - grids[0] - 0.25) < 1e-6, 'the nudge did not reach the clicks: ' + grids);

    // nothing goes out until TikTok's question is answered and the video was watched
    await page.waitForFunction(() => videoOf('v0').status === 'ready'); // made again with the new words
    await page.evaluate(() => { P.only = ['v0']; go('review/post'); }); await page.check('[name=when][value=now]');
    await page.click('#p-go'); await page.waitForSelector('.err >> visible=true');
    await page.selectOption('#tt-privacy', 'PUBLIC_TO_EVERYONE'); await page.click('#p-go'); await page.waitForTimeout(100);
    assert.equal((await (await fetch(base + 'log')).json()).filter(x => x.path === '/api/approve').length, 0);
    await page.check('#p-seen'); await page.click('#p-go');
    await page.waitForSelector('text=The pretend server says no.');
    assert.deepEqual(wrong.filter(m => !/status of 409/.test(m)), []);
    console.log(JSON.stringify(await (await fetch(base + 'log')).json()));
    await fetch(base + 'reset'); await page.close();
  }
  await browser.close();
})().catch(e => { console.error(e.stack); process.exit(1); });
"""


def in_browser(script: str, base: str, engine: str | None = None) -> str:
    asked = os.environ.get("MRPOSTMAN_BROWSER")
    engine = engine or asked or "chromium"
    look = f"require('fs').accessSync(require('playwright')['{engine}'].executablePath())"
    if not shutil.which("node") or subprocess.run(["node", "-e", look], capture_output=True, timeout=30).returncode:
        assert not asked, f"{engine} is not here"
        pytest.skip("needs Node with Playwright")
    done = subprocess.run(["node", "-e", script, "x", base, engine], capture_output=True, text=True, timeout=180)
    lines, steps = script.split("\n"), re.findall(r"\[eval\]:(\d+):(\d+)", done.stderr)  # the stories have long lines: show the pieces at which it stopped
    assert done.returncode == 0, "\n".join([done.stderr.split("\n    at ")[0], *("  at: " + lines[int(n) - 1][int(c) - 1:][:200] for n, c in steps[:3])])
    return done.stdout


@pytest.fixture
def pretend():
    """A server that knows one song and three videos, and writes down what the page asks for."""
    box = {"state": example(), "log": [], "answers": {"/api/approve": [409, {"error": "The pretend server says no."}]}}
    sound, studio, office, counting = tune(), Studio(box), PostOffice(box), threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def answer(self, body, status=200, kind="application/json"):
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except ConnectionError as e:  # the page went on without it
                print("not sent:", self.command, self.path, e)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/":
                return self.answer(PAGE.replace("__TOKEN__", "secret").encode(), kind="text/html; charset=utf-8")
            if path == "/news":
                box["state"]["videos"][0]["hook"] = "changed elsewhere"
            if path == "/reset":
                box.update(state=example(), log=[])
                studio.__init__(box)
            if path in ("/news", "/reset", "/api/state"):
                studio.work()
                return self.answer(box["state"])
            if path == "/away":
                return self.answer(b"<title>sign in</title>", kind="text/html")
            if path == "/log":
                return self.answer(box["log"])
            if path == "/api/songs/s1/audio":
                return self.answer(sound, kind="audio/wav")
            if "/frame/" in path and "drawing" in box["state"]:  # drawn on request, and that takes until the test says so
                with counting:
                    box["at_once"] = box.get("at_once", 0) + 1
                    box["log"].append({"path": "/frame", "body": box["at_once"]})
                end = time.monotonic() + 60
                while box["state"]["drawing"] and time.monotonic() < end:
                    time.sleep(0.01)
                with counting:
                    box["at_once"] -= 1
                return self.answer(b'<svg xmlns="http://www.w3.org/2000/svg" width="9" height="16"/>', kind="image/svg+xml")
            if box["answers"].get("GET " + path):
                status, answer = box["answers"]["GET " + path]
                return self.answer(answer, status)
            if studio.show(self, path) or office.show(self, path):
                return
            self.answer({"error": "gone"}, 404)

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}"
            body = json.loads(body) if body[:1] in b"{[" else "a file"
            if self.path in ("/state", "/answers"):  # the test decides what is true from now on
                box[self.path[1:]].update(body)
                return self.answer({})
            box["log"].append({"path": self.path, "token": self.headers.get("X-Postman"), "body": body})
            wrong = office.wrong(self.path, body)
            if wrong:
                return self.answer({"error": f"Not what was agreed: {wrong}"}, 400)
            if box["answers"].get(self.path):
                status, answer = box["answers"][self.path]
                return self.answer(answer, status)
            if self.path == "/api/batches":
                videos = box["state"]["videos"]
                new = [{**videos[0], "id": f"n{i}", "batch_id": "b9", "status": "waiting", "progress": 0,
                        "created": "2026-02-01T00:00:00Z"} for i in range(body["count"])]
                box["state"]["videos"] = videos + new
                box["state"]["settings"]["look"] = {k: body[k] for k in ("pace", "transitions", "seconds", "art")}
                return self.answer({"batch_id": "b9", "video_ids": [v["id"] for v in new]})
            if self.path.startswith("/api/connect/"):
                return self.answer({"url": f"http://{self.headers['Host']}/away"})
            if self.path == "/api/songs/s1/beat":
                a = box["state"]["songs"][0]["analysis"]  # the real rules, so a line lands where it would in the program
                a = beats.undo(a) if body.get("undo") else a
                a = beats.set_downbeat(a, body["downbeat"], exact=body.get("exact", False)) if "downbeat" in body else a
                for name, change in (("nudge", beats.nudge), ("drop", beats.set_drop)):
                    a = change(a, body[name]) if name in body else a
                box["state"]["songs"][0]["analysis"] = a
                return self.answer(box["state"]["songs"][0])
            if studio.change(self, self.command, self.path, body) or office.change(self, self.path, body):
                return
            self.answer({"ok": True})

        do_PATCH = do_PUT = do_DELETE = do_POST

    class Server(ThreadingHTTPServer):
        request_queue_size = 128  # 5 by itself: a Mac then drops what a page asks for at the same time ("The network connection was lost")

    server = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()
    server.server_close()


class PostOffice:
    """The part of the pretend server that takes posts and looks for stock clips. It answers, and refuses, as agreed."""

    STOCK = {"mosh pit": 5, "fire": 6, "boxing": 4, "flowers": 3, "": 12}  # what there is, and how many

    def __init__(self, box):
        self.box = box

    @staticmethod
    def is_ending(it) -> bool:
        return isinstance(it, dict) and set(it) == {"name", "under"} and type(it["name"]) is bool and type(it["under"]) is str

    def wrong(self, path, body) -> str:
        """What the program would not understand. "" when all is well."""
        if path == "/api/approve":
            must = {"video_ids", "platforms", "when", "vary", "previewed", "consent"}
            timed, stray = body["when"] == "schedule", set(body) - must - {"tiktok", "times"}
            if must - set(body) or stray:
                return f"{must - set(body)} missing, {stray} too much"
            if type(body["vary"]) is not int or not 0 <= body["vary"] <= 180:
                return f"vary {body['vary']}"
            if timed != ("times" in body) or timed and set(body["times"]) != set(body["video_ids"]):
                return "times"
            return "" if all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d", t) for t in body.get("times", {}).values()) else "times"
        if path == "/api/batches":
            seconds, art = body.get("seconds"), body.get("art")
            return "" if type(seconds) is int and 5 <= seconds <= 60 and set(art) == {"over", "mixed"} and type(body.get("one")) is bool and self.is_ending(body.get("ending")) else f"{seconds} {art}"
        return ""

    def approve(self, body) -> list:
        """Without the few minutes more or less, so that a test knows what comes."""
        state, now, posts = self.box["state"], datetime.now(timezone.utc), []
        for video in body["video_ids"]:
            at = datetime.fromisoformat(body["times"][video]).astimezone(timezone.utc) if body["when"] == "schedule" else None
            for platform in body["platforms"]:
                if platform != "facebook" or not at or at - now <= timedelta(days=29):
                    posts.append({"id": f"{video}-{platform}", "video_id": video, "platform": platform, "route": "zernio",
                                  "status": "approved", "when": at and at.isoformat(), "url": None, "detail": None,
                                  "hook": next(v["hook"] for v in state["videos"] if v["id"] == video), "created": now.isoformat()})
        state["posts"] = state["posts"] + posts
        last = {k: body[k] for k in ("platforms", "when", "vary")}
        if body["when"] == "schedule":
            last["time"] = body["times"][body["video_ids"][0]][-5:]
        state["settings"]["last_post"] = {**state["settings"].get("last_post", {}), **last}
        return posts

    def show(self, web, path) -> bool:
        if path == "/api/stock":
            typed = parse_qs(urlsplit(web.path).query, keep_blank_values=True)["q"][0]
            wishes = [w.strip() for w in typed.split(",") if w.strip()] or [""]
            skipped, found = self.box["state"].get("skipped", []), []
            for n in range(max(self.STOCK.values())):  # the wishes take turns
                found += [{"id": list(self.STOCK).index(w) * 100 + n, "term": w or "city night", "seconds": 8 + n, "user": "someone",
                           "page": "https://pixabay.com/videos/1/"} for w in wishes if n < self.STOCK.get(w, 0)]
            nothing = [w for w in wishes if w not in self.STOCK]
            web.answer({"clips": [c for c in found if c["id"] not in skipped][:36], "wishes": [w for w in wishes if w],
                        "note": f"Nothing found for {' and '.join(nothing)}." if nothing else None})
            return True
        if match := re.fullmatch(r"/api/stock/(\d+)/thumb", path):
            n = int(match[1])
            web.answer(jpg(footage(CLIPS[n % 100 % 6])[:, n // 100 * 25:][:, :SIZE[0]]), kind="image/jpeg")
            return True
        return False

    def change(self, web, path, body) -> bool:
        if path == "/api/approve":
            web.answer({"posts": self.approve(body)})
            return True
        if match := re.fullmatch(r"/api/stock/(\d+)", path):
            out = set(self.box["state"].get("skipped", []))
            self.box["state"]["skipped"] = sorted(out | {int(match[1])} if body["skip"] else out - {int(match[1])})
            web.answer({"ok": True})
            return True
        return False


def test_in_a_browser(pretend):
    for line in in_browser(DRIVE.replace("}, BEAT);", "}, %r);" % BEAT), pretend).splitlines():
        log = json.loads(line)
        assert {x["token"] for x in log} == {"secret"}
        assert [x["path"] for x in log] == ["/api/connect/zernio/instagram", "/api/videos/v0/edit", "/api/videos/v0/edit/save",
                                           "/api/songs/s1/beat", "/api/approve"]
        assert log[1]["body"] == {"text": "hook", "set": {"text": "my own words"}} and log[3]["body"] == {"nudge": 0.25}
        sent = log[4]["body"]
        assert sent["video_ids"] == ["v0"] and sent["platforms"] == ["tiktok"] and sent["when"] == "now"
        assert sent["previewed"] is True and sent["consent"] is True
        assert sent["tiktok"] == {"privacy": "PUBLIC_TO_EVERYONE", "allow_comment": False, "allow_duet": False,
                                  "allow_stitch": False, "commercial": "none"}


# One small story in the browser. "it" changes what the server says, "asked" is what the page sent to an address.
STORY = r"""
const chosen = require('playwright')[process.argv[3]], assert = require('assert'), base = process.argv[2];
(async () => {
  const browser = await chosen.launch(), page = await browser.newPage({ viewport: { width: 1280, height: 860 }, locale: 'en-US' }), wrong = [];
  // Safari tells about it when the page needs a second look at its sizes. That is no error, but it has to come to rest: test_every_row_can_be_seen_on_a_low_window
  page.setDefaultTimeout(20000); page.on('pageerror', e => /^ResizeObserver loop/.test(e.message) || wrong.push(e.message)); page.on('request', r => r.url().endsWith('/api/trouble') && wrong.push('the page says that it broke: ' + r.postData()));
  const away = new Set(); page.on('request', r => away.add(r)); for (const e of ['requestfinished', 'requestfailed']) page.on(e, r => away.delete(r));
  const calm = async () => { await page.evaluate(() => { const ask = window.fetch; window.fetch = (where, how) => how?.method && how.method !== 'GET' ? ask(where, how) : new Promise(() => {}); }); for (let n = 0; n < 60 && away.size; n++) await page.waitForTimeout(50); }; // before leaving the page: Safari calls it an error when that cuts off a request. So it asks for nothing new, and what is under way ends first
  const reload = async () => { await calm(); await page.reload(); await page.waitForFunction(() => S); };
  const put = (where, what) => fetch(base + where, { method: 'POST', body: JSON.stringify(what) });
  const it = async (how, look = true) => { const s = await (await fetch(base + 'api/state')).json(); how(s); await put('state', s); if (look) await page.evaluate(() => refresh()); };
  const answer = (path, status, body) => put('answers', { [path]: [status, body] });
  const asked = async path => (await (await fetch(base + 'log')).json()).filter(x => x.path === path).map(x => x.body);
  const until = async (is, why) => { for (let n = 0; !await is(); n++) { assert(n < 100, why); await page.waitForTimeout(50); } }; // what the page does when an answer comes, on a computer that has a lot to do as well
  const at = async where => { await page.evaluate(n => go(n), where); await page.waitForTimeout(100); };
  const next = async () => { await page.click('#r-next'); await page.waitForSelector('#p-go >> visible=true'); };
  const seen = sel => page.locator(sel).first().waitFor({ timeout: 10000 }).catch(() => { throw new Error(sel + ' is not on the screen'); }); // a busy computer paints late
  const day = n => { const d = new Date(); d.setDate(d.getDate() + n); return d; };
  const key = n => { const d = day(n); return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map(x => String(x).padStart(2, '0')).join('-'); };
  const noon = n => { const d = day(n); d.setHours(12, 0, 0, 0); return d.toISOString(); };
  await page.goto(base); await page.waitForFunction(() => S);
  STEPS
  assert.deepEqual(wrong, []);
  await browser.close();
})().catch(e => { console.error(e.stack); process.exit(1); });
"""


def tell(pretend, steps, engine=None):
    in_browser(STORY.replace("STEPS", steps), pretend, engine)


# Picking days: "press" turns the month until that day is there and presses it with the mouse.
DAYS = r"""
  const days = () => page.$$eval('#p-rows [type=date]', all => all.map(b => b.value)), times = () => page.$$eval('#p-rows [type=time]', all => all.map(b => b.value));
  const press = async k => { while (!await page.locator(`#p-days [data-day="${k}"]`).count()) await page.click('#p-next'); await page.click(`#p-days [data-day="${k}"]`); };
  const count = async words => assert.match(await page.innerText('#p-count'), words), facts = () => page.innerText('#p-facts');
  const post = (n, platform = 'tiktok', status = 'scheduled') => ({ id: `w${n}${platform}`, video_id: `x${n}${platform}`, platform, status, when: noon(n), route: 'zernio', url: null, detail: null, hook: '', created: noon(-2) });
  const some = (n, more = () => 0) => it(s => { s.posts = []; s.videos = Array.from({ length: n }, (_, i) => ({ ...s.videos[0], id: 'm' + i })); more(s); });
  const send = async () => { await put('answers', { '/api/approve': null }); await page.check('#p-seen'); await page.click('#p-go'); await page.waitForSelector('#calendar >> visible=true'); return (await asked('/api/approve')).at(-1); };
  const itIs = async (...now) => { await page.clock.setFixedTime(new Date(...now)); await reload(); }; // the month is the one from 0 to 11
"""


def test_the_tick_belongs_to_what_is_on_the_page(pretend):
    tell(pretend, DAYS + r"""
  await it(s => { s.videos.push({ ...s.videos[0], id: 'w0', batch_id: 'b2', created: '2025-01-01T00:00:00Z' }); s.connections.instagram.name = '@pics'; });
  await at('review'); await page.selectOption('#r-batch', 'b1'); await next();
  const agree = async () => { if (!await page.inputValue('#tt-privacy')) await page.selectOption('#tt-privacy', 'PUBLIC_TO_EVERYONE'); await page.check('#p-seen'); };
  const off = async (what, clean) => {
    assert(!await page.isChecked('#p-seen'), 'still ticked after ' + what);
    assert.equal(await page.inputValue('#tt-privacy'), clean ? '' : 'PUBLIC_TO_EVERYONE', what);
    await page.click('#p-go'); await page.waitForSelector('#p-sum .err');
    if (!clean) assert.match(await page.innerText('#p-sum .err'), /Something here changed/, what);
    assert.deepEqual(await asked('/api/approve'), [], 'sent after ' + what);
    await agree();
  };
  await agree(); assert.match(await page.innerText('#p-seen-t'), /these 2 videos/);
  await it(s => { s.jobs.message = 'Something else is going on'; s.connections.facebook.detail = 'News'; });
  assert(await page.isChecked('#p-seen'), 'the tick went away for nothing');

  await it(s => { s.videos[0].rev = 2; }); await off('a remade video', true);
  await it(s => { s.connections.instagram.ok = true; }); await off('a new place');
  await it(s => { s.connections.instagram.name = '@other'; }); await off('another account');
  assert.match(await page.innerText('#p-plats'), /Posting as @other/);
  await it(s => { s.connections.tiktok.name = '@mum'; }); await off('another TikTok account', true);
  assert.match(await page.innerText('#p-plats'), /Posting as @mum/); assert.doesNotMatch(await page.innerText('#p-plats'), /@me/);
  await page.fill('#p-time', '20:15'); await off('another time');
  await page.fill('#p-rows li:nth-child(2) [type=date]', key(9)); await off('another day');
  await page.fill('#p-rows li:nth-child(2) [type=time]', '07:10'); await off('another time for one of them');
  await page.fill('#p-by', '40'); await off('more minutes'); await page.uncheck('#p-vary'); await off('no minutes');
  await page.fill('#p-rows li:nth-child(2) [type=date]', ''); await off('a video without a day'); await press(key(9)); await off('and with one'); await press(key(9)); await off('and with two on one day');
  await page.click('#p-back'); await page.selectOption('#r-batch', 'b2'); await next(); await off('another set', true);
  await page.click('#p-back'); await page.selectOption('#r-batch', 'b1'); await next(); await agree();

  // the news came in, but the page has not looked yet: pressing looks first
  await it(s => { s.connections.tiktok.name = '@me'; }, false); await page.click('#p-go'); await page.waitForSelector('#p-sum .err');
  assert.deepEqual(await asked('/api/approve'), []); await agree();
  await page.click('#p-go'); await page.waitForSelector('text=The pretend server says no.');
  const [sent] = await asked('/api/approve'); assert.deepEqual(sent.video_ids, ['v0', 'v1']); assert.deepEqual(sent.platforms, ['tiktok', 'instagram']);
""")


def test_a_video_that_gets_its_cuts_later_does_not_slip_in(pretend):
    """Nobody could have watched it yet. So Next is not there before all of them can be played, and who comes here another way goes on without it."""
    tell(pretend, r"""
  await it(s => { s.videos.push({ ...s.videos[0], id: 'v3', status: 'queued', planned: false, progress: 0 }); });
  await at('review'); await seen('#r-grid .vid'); assert(await page.isHidden('#r-next')); await at('review/post'); await page.waitForSelector('#p-go >> visible=true');
  await page.selectOption('#tt-privacy', 'SELF_ONLY'); await page.check('#p-seen');
  await it(s => { Object.assign(s.videos[3], { status: 'rendering', planned: true }); });
  assert.equal(await page.innerText('#p-seen-t'), 'I watched these 2 videos'); assert(await page.isChecked('#p-seen'));
  await page.click('#p-go'); await page.waitForSelector('text=The pretend server says no.');
  assert.deepEqual((await asked('/api/approve'))[0].video_ids, ['v0', 'v1']);
  await page.click('#p-back'); await next(); // now all three
  assert.equal(await page.innerText('#p-seen-t'), 'I watched these 3 videos'); assert(!await page.isChecked('#p-seen'));
""")


def test_planning_while_the_videos_are_being_made(pretend):
    """From the overview: everything on "Where and when" works, and nothing falls off or jumps when they get finished."""
    tell(pretend, DAYS + r"""
  const making = n => it(s => { s.videos.forEach((v, i) => Object.assign(v, i < n ? { status: i ? 'queued' : 'rendering', planned: true, cover: { kind: 'frame', frame: 12 } } : { status: 'ready' })); });
  await making(2); await at('review'); assert.equal(await page.innerText('#r-count'), 'Still finishing them'); await next(); assert.equal(await page.innerText('#p-title'), '2 videos, one a day');
  const line = () => page.innerText('#p-still'), pics = async () => { await page.waitForFunction(() => [...document.querySelectorAll('#p-fan img')].every(i => i.src)); return page.$$eval('#p-fan img', all => all.map(i => new URL(i.src).pathname)); }; // they come one by one
  assert.equal(await line(), 'Still finishing your videos. You can schedule them now, they go out by themselves.'); assert.deepEqual(await pics(), ['/api/videos/v0/frame/12', '/api/videos/v1/frame/12'], 'a picture that is not there yet');
  await press(key(4)); await press(key(6)); await page.fill('#p-time', '19:30'); await page.selectOption('#tt-privacy', 'SELF_ONLY'); await page.check('#tt-comment'); await page.check('#p-seen');
  const places = () => page.evaluate(() => ['p-title', 'p-facts', 'p-seen', 'p-go', 'p-rows'].map(id => { const r = $(id).getBoundingClientRect(); return [id, r.top, r.left, r.height]; })), was = await places();
  await making(1); assert(await page.isChecked('#p-seen')); await making(0); assert.equal(await line(), 'Your videos are finished.'); assert.deepEqual(await places(), was, 'it jumps when they are done');
  assert.deepEqual(await pics(), ['/api/videos/v0/thumb', '/api/videos/v1/thumb']); assert(await page.isChecked('#p-seen'), 'the tick went away because they are finished'); assert(await page.isHidden('#p-sum .err')); assert.deepEqual(await days(), [key(4), key(6)]);
  await making(1); assert.deepEqual((await send()).times, { v0: key(4) + 'T19:30', v1: key(6) + 'T19:30' }); assert.equal((await asked('/api/approve'))[0].tiktok.privacy, 'SELF_ONLY');

  // another version is another video, and one that did not work goes nowhere
  await it(s => { s.posts = s.posts.filter(p => p.video_id === 'v2'); }); await making(2); await at('review'); await next(); await page.check('#p-seen'); await it(s => { s.videos[0].rev = 2; }); assert(!await page.isChecked('#p-seen'));
  await it(s => { Object.assign(s.videos[0], { status: 'failed', error: 'No space left.' }); }); assert.equal(await page.innerText('#p-title'), '1 video'); assert.equal(await line(), 'Still finishing your video. You can schedule it now, it goes out by itself.');
  await it(s => { Object.assign(s.videos[1], { status: 'failed', error: 'No space left.' }); }); await page.waitForFunction(() => location.hash === '#review'); await seen('text=No space left.');
""")


def test_nothing_that_is_pressed_waits_behind_small_pictures(pretend):
    """The program draws the picture of an unfinished video on request, and a browser has only six lines to it."""
    tell(pretend, DAYS + r"""
  const making = s => s.videos.forEach(v => Object.assign(v, { status: 'queued', planned: true, cover: { kind: 'frame', frame: 12 } }));
  await some(12, s => { making(s); s.drawing = true; }); await at('review'); await next(); await page.waitForFunction(() => document.querySelectorAll('#r-post img[src]').length === 1);
  const spots = () => page.evaluate(() => ['p-title', 'p-days', 'p-rows', 'p-seen', 'p-go'].map(id => { const r = $(id).getBoundingClientRect(); return [id, r.top + scrollY, r.height]; })), was = await spots();
  await page.selectOption('#tt-privacy', 'SELF_ONLY'); assert.equal((await send()).video_ids.length, 12); assert.equal(Math.max(...await asked('/frame')), 1, 'they take the lines');

  // they come one after the other, and nothing moves
  await some(12, making); await at('review'); await next(); await it(s => { s.drawing = false; }); await page.waitForFunction(() => [...document.querySelectorAll('#p-fan img, #p-rows img, #p-days .got img')].every(i => i.naturalWidth)); assert.deepEqual(await spots(), was, 'it jumps');
""")


def test_nothing_to_finish_nothing_to_say(pretend):
    tell(pretend, r"""
  await at('review'); await next(); assert(await page.isHidden('#p-still')); await it(s => { for (const v of s.videos) v.status = 'rendering'; }); await page.waitForSelector('#p-still >> visible=true');
  await page.click('#p-back'); await it(s => { for (const v of s.videos) v.status = 'ready'; }); await next(); assert(await page.isHidden('#p-still'), 'old news');
""")


def test_a_post_whose_video_is_still_being_made(pretend):
    """In plain words, everywhere it can be seen. And it can still be moved, cancelled and watched."""
    tell(pretend, DAYS + r"""
  await some(1, s => { Object.assign(s.videos[0], { status: 'rendering', progress: 0.4, planned: true, cover: { kind: 'frame', frame: 12 } }); }); await at('review'); assert.equal(await page.innerText('#r-next'), 'Next: post it'); await next();
  assert.match(await facts(), /As soon as it is finished/); assert.equal(await page.innerText('#p-still'), 'Still finishing your video. You can post it now, it goes out by itself.');
  await page.selectOption('#tt-privacy', 'SELF_ONLY'); assert.equal((await send()).when, 'now'); await seen('text=Done. It goes out as soon as it is finished.');
  const row = () => page.innerText('.pr .st'); assert.equal(await row(), 'Being made'); await seen('.pr >> text=It goes out by itself as soon as it is finished.'); assert.match(await page.getAttribute('.day.sel .n', 'aria-label'), /Being made/); assert.match(await page.evaluate(() => document.querySelector('.grp img').src), /m0\/frame\/12/);
  assert.match(await page.innerText('.day.sel .chip .w'), /Being made/); assert(await page.isVisible('.grp >> text=Move')); assert(await page.isVisible('.grp >> text=Cancel'));
  await at('review'); await page.click('#r-done summary'); assert.equal(await page.innerText('#r-grid2 .wait span'), 'Still making it. It goes out by itself.'); assert.equal(await page.innerText('#r-next'), 'See the calendar'); assert.equal(await page.innerText('#r-count'), 'Nothing left to do here');
  await page.click('#foot-quit'); assert.equal(await page.innerText('#ask-t'), '1 post still has to be handed over. That carries on the next time you open it.'); await page.click('#ask-no');

  // planned for a day: it is that day that counts
  await it(s => { s.posts[0].when = noon(2); }); await at('calendar'); await page.click(`#cal-days [data-day="${key(2)}"]`); await seen('.pr >> text=It still goes out at this time, by itself.');
  await it(s => { s.videos[0].status = 'ready'; }); assert.equal(await row(), 'Waiting'); assert(await page.isHidden('.pr p')); assert.match(await page.evaluate(() => document.querySelector('.day.sel .chip img').src), /m0\/thumb/);

  // it could not be made: what helps is a new version, and trying the same again does not
  await it(s => { s.videos[0].status = 'failed'; Object.assign(s.posts[0], { status: 'failed', detail: 'The video could not be made. Press New version.' }); }); await seen('.pr >> text=The video could not be made.'); assert.equal(await page.locator('.pr >> text=Try again').count(), 0);
  await page.click('.pr button >> text=New version'); await page.waitForFunction(() => location.hash === '#review/edit/m0'); assert.equal((await asked('/api/videos/m0/remix')).length, 1);
""")


def test_its_time_goes_by_while_it_is_being_made(pretend):
    tell(pretend, DAYS + r"""
  await itIs(2026, 11, 10, 9); await some(1, s => { Object.assign(s.videos[0], { status: 'rendering', planned: true }); s.posts = [{ ...post(0), video_id: 'm0', status: 'approved', when: new Date(2026, 11, 10, 12).toISOString() }]; });
  await at('calendar'); await seen('.pr >> text=It still goes out at this time, by itself.');
  await page.clock.setFixedTime(new Date(2026, 11, 10, 12, 1)); await it(s => { s.videos[0].progress = 0.7; }); await seen('.pr >> text=It goes out by itself as soon as it is finished.');
""")


def test_a_video_that_fails_while_the_days_are_picked(pretend):
    """It goes from the page, and somebody has to say why."""
    tell(pretend, DAYS + r"""
  await some(3, s => { for (const v of s.videos) Object.assign(v, { status: 'queued', planned: true }); }); await at('review'); await next(); await press(key(4)); await press(key(6)); await press(key(8)); assert(await page.isHidden('#toast'));
  await it(s => { Object.assign(s.videos[1], { status: 'failed', error: 'A clip was gone.' }); }); await seen("#toast >> text=1 video didn't work. You find it in Review."); assert.deepEqual(await days(), [key(4), key(8)]);
  await page.evaluate(() => show($('toast'), false)); await it(s => { s.videos[0].progress = 0.5; }); assert(await page.isHidden('#toast'), 'said again and again');
""")


def test_a_video_that_failed_is_said_once_for_all_places(pretend):
    tell(pretend, DAYS + r"""
  const failed = p => ({ ...post(2, p, 'failed'), video_id: 'm0', detail: 'The video could not be made: press New version, then schedule it again.' });
  await some(1, s => { s.videos[0].status = 'failed'; s.posts = ['tiktok', 'instagram', 'youtube'].map(failed); }); await at('calendar'); await page.click(`#cal-days [data-day="${key(2)}"]`);
  const all = sel => page.locator(sel + ' >> visible=true').count(); assert.deepEqual([await all('.pr .st'), await all('.pr >> text=could not be made'), await all('.pr button >> text=New version'), await all('.pr button >> text=Leave it')], [3, 1, 1, 1]);
  await page.click('.pr button >> text=Leave it'); await page.waitForFunction(() => !document.querySelector('.pr [aria-busy]')); for (const p of ['tiktok', 'instagram', 'youtube']) assert.equal((await asked(`/api/posts/w2${p}/cancel`)).length, 1, p);
""")


def test_more_videos_go_on_the_days_that_are_free(pretend):
    tell(pretend, DAYS + r"""
  await it(s => {
    s.connections.instagram.ok = true;
    s.posts = [post(1), post(2, 'tiktok', 'sending'), post(4, 'tiktok', 'cancelled'), post(4, 'tiktok', 'failed'), post(4, 'tiktok', 'posted'), post(3, 'instagram'), post(5, 'youtube')];
    for (const id of ['w0', 'w1']) s.videos.push({ ...s.videos[0], id, batch_id: 'b2', created: '2025-01-01T00:00:00Z' });
  });
  await at('review'); await page.selectOption('#r-batch', 'b1'); await next();
  assert.deepEqual(await days(), [4, 5, 6].map(key)); await count(/^The next 3 free days\. Press other days if you like\.$/); assert(!await page.isVisible('#p-free'));
  await page.uncheck('#on-instagram'); assert.deepEqual(await days(), [3, 4, 5].map(key));
  await page.fill('#p-rows [type=date] >> nth=0', key(8)); await it(s => { s.posts.push(post(4), post(5)); });
  assert.deepEqual(await days(), [8, 4, 5].map(key), 'the days the person sees'); assert.match(await facts(), /2 of these days already have a video/);
  await page.click('#p-free'); assert.deepEqual(await days(), [3, 6, 7].map(key)); assert.doesNotMatch(await facts(), /already/);

  // once this lot is on the calendar, the next lot starts clean and between it
  await page.fill('#p-rows [type=date] >> nth=2', key(9)); await page.selectOption('#tt-privacy', 'SELF_ONLY');
  assert.deepEqual((await send()).times, { v0: key(3) + 'T18:00', v1: key(6) + 'T18:00', v2: key(9) + 'T18:00' });
  await at('review'); await page.selectOption('#r-batch', 'b2'); await next(); assert.deepEqual(await days(), [7, 8].map(key)); assert(!await page.isChecked('#p-seen'));
  await it(s => { s.posts = s.posts.filter(p => p.video_id[0] === 'v'); }); assert.deepEqual(await days(), [1, 2].map(key));
""")


def test_a_few_waiting_posts_do_not_push_the_month_away(pretend):
    """Facebook takes nothing more than 29 days ahead."""
    tell(pretend, DAYS + r"""
  const wait = days => it(s => { s.posts = days.map(n => post(n)); }), upTo = n => Array.from({ length: n }, (_, i) => i + 1);
  const facebook = ok => it(s => { s.connections.facebook = { ...s.connections.facebook, ok, name: 'My page' }; });
  await some(28); await wait([1, 3, 39]); await at('review'); await next(); assert.deepEqual(await days(), upTo(30).filter(n => ![1, 3].includes(n)).map(key));
  await some(3); await wait(upTo(30)); assert.deepEqual(await days(), [31, 32, 33].map(key), 'after a whole month');
  await facebook(true); assert.deepEqual(await days(), [1, 32, 33].map(key), 'Facebook would get none of them'); assert.match(await facts(), /Facebook \(1\)/); assert.match(await facts(), /One of these days already has a video/);
  await wait([...upTo(30), ...upTo(12)]); assert.equal((await days())[0], key(13), 'the day with the least on it');
  await page.uncheck('#on-facebook'); assert.deepEqual(await days(), [31, 32, 33].map(key));
""")


def test_one_video_gets_a_day_of_its_own(pretend):
    tell(pretend, DAYS + r"""
  const wait = days => it(s => { s.posts = days.map(n => post(n)); });
  await it(s => { s.videos = [{ ...s.videos[0], id: 'one', batch_id: 'b9' }]; s.settings.last_post = { platforms: ['tiktok', 'youtube'], when: 'schedule', time: '23:59', vary: 0 }; });
  await wait([]); await at('review/post'); assert.deepEqual(await days(), [key(0)]); assert.match(await facts(), /, 11:59/); assert.doesNotMatch(await facts(), / to |already/); assert(!await page.isVisible('#p-time'), 'two boxes for one time');
  await wait([0, 1, 3]); assert.deepEqual(await days(), [key(2)]); await count(/^The next free day\. Press another one to change it\.$/); // not on top of another post, at the very same minute
  await press(key(3)); assert.deepEqual(await days(), [key(3)]); assert.match(await facts(), /This day already has a video/); // the person may still want that
  await press(key(5)); assert.deepEqual(await days(), [key(5)]);
  await press(key(5)); assert.deepEqual(await days(), [''], 'its own day once more takes it off'); await count(/^Taken off /); assert.equal(await page.innerText('#p-title'), 'No day picked yet'); await press(key(5)); assert.deepEqual(await days(), [key(5)]);
  await page.fill('#p-rows [type=time]', '07:45'); await page.selectOption('#tt-privacy', 'SELF_ONLY'); const sent = await send(); assert.deepEqual([sent.times, sent.vary], [{ one: key(5) + 'T07:45' }, 0]);
""")


def test_a_day_typed_on_the_keyboard_stays_that_day(pretend):
    tell(pretend, DAYS + r"""
  await at('review'); await next(); const year = new Date().getFullYear() + 1, date = '#p-rows [type=date] >> nth=0', P_day = () => page.evaluate(() => P.slots.v0.day);
  const type = async (box, ...parts) => { // Apple's box waits for the arrow key between month, day and year, Chrome's goes on by itself
    await page.focus(box); for (const [i, part] of parts.entries()) { if (i && chosen.name() === 'webkit') await page.keyboard.press('ArrowRight'); await page.keyboard.type(part, { delay: 60 }); }
  };
  await type(date, '01', '15', String(year)); await page.evaluate(() => refresh()); // news in the meantime changes nothing
  assert.equal(await page.inputValue(date), `${year}-01-15`); assert.equal(await P_day(), `${year}-01-15`);
  assert.match(await facts(), /Jan 15/); assert.equal(await page.innerText('#p-month'), `January ${year}`); assert.equal((await days())[1], key(3), 'the other one stays where it was');
  await page.locator(date).blur(); await type(date, '12', '28'); assert.equal(await page.inputValue(date), `${year}-12-28`); assert.equal(await P_day(), `${year}-12-28`);
  assert.equal(await page.getAttribute(date, 'min'), key(0));
  await page.locator(date).blur(); await type(date, '01', '15', '15' + year); assert.match(await P_day(), /^(\d{4}-\d\d-\d\d)?$/, 'two digits too many'); assert(await page.isHidden('#broke')); // the page fell over that
  await page.locator(date).evaluate(b => { b.max = ''; b.value = '152027-01-15'; b.dispatchEvent(new Event('change')); }); assert.equal(await P_day(), ''); assert(await page.isHidden('#broke'));
  await page.fill(date, `${year}-12-28`);
  await type('#p-time', '07', '30', 'PM'); await page.evaluate(() => refresh()); assert.equal(await page.evaluate(() => P.time), '19:30'); assert.match(await facts(), /7:30/);
""")


def test_the_days_are_pressed_in_the_month(pretend):
    """Over the end of a year. The first press starts a fresh choice, and when every video has a day the first one goes where the press is."""
    tell(pretend, DAYS + r"""
  await itIs(2026, 11, 29, 9); await some(3); await at('review'); await next();
  assert.deepEqual(await days(), ['2026-12-30', '2026-12-31', '2027-01-01']); assert.equal(await page.innerText('#p-month'), 'December 2026');
  assert(await page.isDisabled('#p-prev'), 'the months that are over'); assert.equal(await page.locator('#p-days .sel').count(), 3, 'also those of January are in sight');
  await page.click('#p-next'); assert.equal(await page.innerText('#p-month'), 'January 2027');
  await press('2027-01-08'); assert.deepEqual(await days(), ['2027-01-08', '', '']); await count(/^Pick 2 more days, or leave 2 in Review\.$/); assert.equal(await page.innerText('#p-go'), 'Schedule 1 video');
  assert.deepEqual(await page.$$eval('#p-rows [role=status]', all => all.map(e => e.innerText)), ['', 'Stays in Review', 'Stays in Review']);
  await press('2027-01-15'); await press('2027-01-02'); assert.deepEqual(await days(), ['2027-01-02', '2027-01-08', '2027-01-15'], 'the first video goes first'); await count(/^Every video has a day/);
  await press('2027-02-05'); assert.deepEqual(await days(), ['2027-01-08', '2027-01-15', '2027-02-05']); await count(/^Fri, Feb 5 instead of Sat, Jan 2\.$/); assert.equal(await page.innerText('#p-month'), 'January 2027', 'the month stays');
  await press('2027-02-06'); assert.deepEqual(await days(), ['2027-01-15', '2027-02-05', '2027-02-06']);
  assert.match(await facts(), /Fri, Jan 15 to Sat, Feb 6, around 6:00 PM/); assert.equal(await page.getAttribute('#p-days [data-day="2027-02-06"] button', 'aria-label'), 'Saturday, February 6, video 3');

  // an order that somebody chose stays
  await page.fill('#p-rows [type=date] >> nth=0', '2027-02-20'); assert.deepEqual(await days(), ['2027-02-20', '2027-02-05', '2027-02-06']); await press('2027-02-10'); assert.deepEqual(await days(), ['2027-02-10', '2027-02-05', '2027-02-06'], 'the others changed their days as well');
  await page.click('#p-free'); assert.deepEqual(await days(), ['2026-12-30', '2026-12-31', '2027-01-01']); assert.equal(await page.innerText('#p-month'), 'December 2026');
  await page.click('#p-days [data-day="2026-12-28"]'); await count(/^That day has gone by\. Pick a later one\.$/); assert.deepEqual(await days(), ['2026-12-30', '2026-12-31', '2027-01-01']);
""")


def test_a_day_pressed_twice_gets_two_videos(pretend):
    """Three videos and three days are three posts a place, one a day. "9 posts on the calendar" looked like all three on each of them."""
    tell(pretend, DAYS + r"""
  const three = () => some(3, s => { s.connections.instagram.ok = s.connections.youtube.ok = true; }), title = () => page.innerText('#p-title');
  await three(); await at('review'); await next(); assert.equal(await title(), '3 videos, one a day'); assert.equal(await page.innerText('#p-go'), 'Schedule 3 videos'); assert(await page.isHidden('#p-undo'));
  await press(key(4)); await press(key(4)); assert.deepEqual(await days(), [key(4), key(4), '']); await count(/^Pick 1 more day/); await press(key(9)); assert.equal(await title(), '3 videos, on 2 days');
  assert.deepEqual(await times(), ['18:00', '21:00', '18:00'], 'two at the same minute'); assert.match(await page.getAttribute(`#p-days [data-day="${key(4)}"] button`, 'aria-label'), /, video 1 and 2$/);
  await press(key(9)); assert.deepEqual(await days(), [key(4), key(9), key(9)]); await count(/ has 2 videos now, .* has 1\.$/); await press(key(9)); assert.equal(await title(), '3 videos, all on one day'); assert.deepEqual(await times(), ['15:00', '18:00', '21:00']);
  await count(/^All 3 are on .* Press again to take them off\.$/); assert.deepEqual(await days(), [9, 9, 9].map(key)); await press(key(9)); await count(/^Taken off /); assert.deepEqual(await days(), ['', '', '']);
  for (let i = 0; i < 3; i++) await page.click('#p-undo'); assert.deepEqual(await days(), [4, 4, 9].map(key)); await page.fill('#p-rows [type=time] >> nth=1', '18:00'); assert.deepEqual(await times(), ['21:00', '18:00', '18:00'], 'what is typed counts, and the other one makes room'); assert(await page.isHidden('#p-undo'));
  await page.fill('#p-rows [type=time] >> nth=1', '20:30'); assert.deepEqual(await times(), ['18:00', '20:30', '18:00']); await page.selectOption('#tt-privacy', 'SELF_ONLY'); const sent = await send(); assert.deepEqual([sent.video_ids, sent.times], [['m0', 'm1', 'm2'], { m0: key(4) + 'T18:00', m1: key(4) + 'T20:30', m2: key(9) + 'T18:00' }]);
  await seen('#toast >> text=Done. 3 videos on the calendar.'); await page.setViewportSize({ width: 412, height: 800 });
  assert.equal(await page.locator(`#cal-days [data-day="${key(4)}"] .dots i`).count(), 2, 'a dot for each video'); assert.equal(await page.locator(`#cal-days [data-day="${key(9)}"] .dots i`).count(), 1);
""")


def test_a_day_goes_one_two_three_none(pretend):
    """From the first press on, and wherever the videos were before."""
    tell(pretend, DAYS + r"""
  await some(3); await at('review'); await next(); const on = async n => ((await page.getAttribute(`#p-days [data-day="${key(n)}"] button`, 'aria-label')).match(/, video (.+)$/)?.[1] || 'none');
  const round = async n => { const seen = []; for (let i = 0; i < 5; i++) { await press(key(n)); seen.push(await on(n)); } return seen; }, all = ['1', '1 and 2', '1 and 2 and 3', 'none', '1'];
  assert.equal(await on(2), '2', 'what the program picked'); assert.deepEqual(await round(2), all); await page.click('#p-free'); assert.deepEqual(await round(5), all);
  await press(key(6)); await press(key(7)); assert.deepEqual(await days(), [5, 6, 7].map(key)); const more = []; for (let i = 0; i < 3; i++) { await press(key(6)); more.push((await days()).filter(d => d === key(6)).length); } assert.deepEqual(more, [2, 3, 0], 'one of them was there already');
  assert.equal(await page.innerText('#p-hint p'), 'Press a day to add a video.', 'there is nothing to drag'); await press(key(6)); assert.match(await page.innerText('#p-hint p'), /Hold a video and drag it to another day\.$/);
""")


# A phone with a finger on "Where and when". "held" puts the finger on the middle of something and waits until it is picked up, "pull" moves it, "mid" is the middle of something.
FINGER = DAYS + r"""
  if (chosen.name() !== 'chromium') return await browser.close(); // only there a test has fingers
  const start = async (n, more) => {
    await some(n, more); const p = await browser.newPage({ viewport: { width: 412, height: 915 }, hasTouch: true, isMobile: true, locale: 'en-US' }); p.setDefaultTimeout(20000); p.on('pageerror', e => wrong.push(e.message)); await p.goto(base); await p.waitForFunction(() => S);
    await p.evaluate(() => go('review/post')); await p.waitForSelector('#p-go >> visible=true'); await p.evaluate(() => $('p-days').scrollIntoView({ block: 'center' })); const cdp = await p.context().newCDPSession(p);
    p.finger = (type, ...at) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: at.map(([x, y]) => ({ x, y })) }); p.mid = sel => p.evaluate(s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }, sel);
    p.pull = async (from, to, end = true) => { for (let i = 1; i <= 8; i++) { await p.finger('touchMove', [from[0] + (to[0] - from[0]) * i / 8, from[1] + (to[1] - from[1]) * i / 8]); await p.waitForTimeout(16); } if (end) { await p.finger('touchEnd'); await p.waitForTimeout(100); } };
    p.held = async sel => { const at = await p.mid(sel); await p.finger('touchStart', at); await p.waitForSelector('.lifted'); return at; }; p.days = () => p.$$eval('#p-rows [type=date]', all => all.map(b => b.value)); p.says = () => p.innerText('#p-count'); return p;
  };
  const cell = n => `#p-days [data-day="${key(n)}"]`;
"""


def test_a_video_is_held_and_dragged_to_another_day(pretend):
    """With a finger, from a day and from the list. The others stay where they are."""
    tell(pretend, FINGER + r"""
  const p = await start(3), short = n => p.evaluate(k => asShort(fromKey(k)), key(n)); let from = await p.held(cell(2) + ' .got'), top = await p.evaluate(() => scrollY);
  await p.pull(from, await p.mid(cell(9)), false); assert.equal(await p.getAttribute('#p-days .over', 'data-day'), key(9), 'the day below does not light up'); assert.equal(await p.innerText('.lifted'), '2'); await p.finger('touchEnd'); await p.waitForTimeout(100);
  assert.deepEqual(await p.days(), [1, 9, 3].map(key), 'the others moved too'); assert.equal(await p.says(), `Video 2 is on ${await short(9)} now.`); assert.equal(await p.evaluate(() => scrollY), top, 'the page went along'); assert.equal(await p.locator('.lifted, .over, [data-up], [data-carry]').count(), 0);

  // three on one day, then the third one is taken off it. What was dragged is not put in order later
  for (let i = 0; i < 2; i++) await p.tap(cell(9)); assert.deepEqual(await p.days(), [9, 9, 9].map(key)); await p.pull(await p.held(cell(9) + ' .got:nth-child(3)'), await p.mid(cell(4))); assert.deepEqual(await p.days(), [9, 9, 4].map(key)); await p.tap(cell(6)); assert.deepEqual(await p.days(), [6, 9, 4].map(key));
  await p.tap('#p-undo'); await p.tap('#p-undo'); assert.deepEqual(await p.days(), [9, 9, 9].map(key), 'Undo takes a drag back');

  // beside the days, on a day that is over, or when the phone takes the finger away: back to where it was
  from = await p.held(cell(9) + ' .got'); await p.pull(from, await p.mid('#p-dow')); assert.deepEqual(await p.days(), [9, 9, 9].map(key));
  if (await p.locator('#p-days .past').count()) { from = await p.held(cell(9) + ' .got'); await p.pull(from, await p.mid('#p-days .past')); assert.deepEqual(await p.days(), [9, 9, 9].map(key)); assert.equal(await p.says(), 'That day has gone by. Pick a later one.'); }
  from = await p.held(cell(9) + ' .got'); await p.pull(from, await p.mid(cell(4)), false); await p.finger('touchCancel'); await p.waitForTimeout(100); assert.deepEqual(await p.days(), [9, 9, 9].map(key)); assert.equal(await p.locator('.lifted').count(), 0);

  // from the list, with the days out of sight: near the edge the page moves on
  await p.evaluate(() => scrollTo(0, $('p-rows').getBoundingClientRect().top + scrollY - 200)); assert((await p.mid(cell(4)))[1] < 0); from = await p.held('#p-rows li:nth-child(3) .got'); await p.pull(from, [200, 100], false);
  await p.waitForFunction(k => $('p-days').querySelector(`[data-day="${k}"]`).getBoundingClientRect().top > 170, key(4)); await p.pull([200, 100], await p.mid(cell(4)), false); await p.waitForTimeout(60); await p.pull(await p.mid(cell(4)), await p.mid(cell(4))); assert.deepEqual(await p.days(), [9, 9, 4].map(key)); assert(!await p.isVisible('#watch'), 'and then it played');

  // a day that was typed in the list still has the cursor: the list goes along with the drag all the same
  const typed = p.locator('#p-rows li:nth-child(2) [type=date]'); await typed.fill(key(5)); assert.deepEqual(await p.days(), [9, 5, 4].map(key)); await p.evaluate(() => $('p-days').scrollIntoView({ block: 'center' })); await p.waitForTimeout(100); assert.equal(await p.evaluate(() => document.activeElement.type), 'date');
  await p.pull(await p.held(cell(5) + ' .got'), await p.mid(cell(8))); assert.deepEqual(await p.days(), [9, 8, 4].map(key)); assert.equal(await typed.inputValue(), key(8), 'two days for one video');
""")


def test_a_swipe_and_a_short_press_are_no_dragging(pretend):
    tell(pretend, FINGER + r"""
  const p = await start(3), top = () => p.evaluate(() => scrollY); for (const from of [cell(2) + ' .got', '#p-rows li:nth-child(1) .got']) {
    await p.evaluate(s => document.querySelector(s).scrollIntoView({ block: 'center' }), from); const was = await top(), at = await p.mid(from); await p.finger('touchStart', at); await p.pull(at, [at[0], at[1] - 150]); await p.waitForFunction(y => scrollY > y + 80, was); assert.deepEqual(await p.days(), [1, 2, 3].map(key)); assert(!await p.isVisible('#watch'));
  }
  await p.waitForTimeout(500); await p.evaluate(() => $('p-days').scrollIntoView({ block: 'center' })); await p.tap(cell(2) + ' .got'); assert.deepEqual(await p.days(), [key(2), '', ''], 'on the picture it is a press on the day');

  // a mouse does not wait, and what it lets go of is not pressed
  await page.evaluate(() => { P.only = null; go('review/post'); }); await page.waitForSelector('#p-go >> visible=true'); const spot = async sel => { const b = await page.locator(sel).boundingBox(); return [b.x + b.width / 2, b.y + b.height / 2]; };
  await page.evaluate(() => $('p-days').scrollIntoView({ block: 'center' })); await page.mouse.move(...await spot(cell(3) + ' .got')); await page.mouse.down(); await page.mouse.move(...await spot(cell(8)), { steps: 4 }); await page.mouse.up(); assert.deepEqual(await days(), [1, 2, 8].map(key));
  const [x, y] = await spot(cell(8) + ' .got'); await page.mouse.move(x, y); await page.mouse.down(); await page.mouse.move(x - 12, y); await page.mouse.up(); assert.deepEqual(await days(), [1, 2, 8].map(key), 'let go on its own day');
""")


def test_the_videos_in_the_list_can_be_played(pretend):
    """Which one was video 2? With sound, in a window that a press beside it, Escape and the button for going back close."""
    tell(pretend, DAYS + r"""
  await some(3); await at('review'); await next(); const plays = () => page.evaluate(() => playing && [playing.id, playing.el.src.replace(/.*(m\d\/[a-z/]+).*/, '$1'), playing.el.muted]), over = async why => { await page.waitForFunction(() => !$('watch').open && !playing && !document.querySelector('video:not(#ed-video)'), null, { timeout: 3000 }).catch(() => { throw new Error('goes on after ' + why); }); };
  const play = async n => { await page.click(`#p-rows [aria-label="Play video ${n}"]`); await page.waitForFunction(() => playing); };
  await play(2); assert.deepEqual(await plays(), ['m1', 'm1/file', false]); assert.match(await page.innerText('#watch .headrow'), /^Video 2\s+words 0$/); assert((await page.locator('#watch video').boundingBox()).width > 250, 'too small to see anything'); await page.waitForFunction(() => playing.el.currentTime > 0.1);
  await page.keyboard.press('Space'); await page.waitForFunction(() => playing.el.paused); await page.keyboard.press('Escape'); await over('Escape'); await play(3); assert.equal((await plays())[0], 'm2'); await page.mouse.click(5, 5); await over('a press beside it');
  await play(1); assert(await page.evaluate(() => phoneBack())); await over('going back'); assert.equal(await page.evaluate(() => location.hash), '#review/post'); await play(1); await page.click('#watch [data-close]'); await over('Close'); assert.deepEqual(await days(), [1, 2, 3].map(key));

  // still being made: the film of the editor, and never a broken player. That is not the whole video, so it was not watched
  await it(s => { s.hold = true; for (const v of s.videos) Object.assign(v, { status: 'queued', planned: true, rev: 2 }); }); await page.click('#p-rows [aria-label="Play video 2"]'); await seen('#w-say >> text=Still being finished. It starts in a moment.'); assert.equal(await plays(), null);
  await it(s => { s.hold = false; }); await page.waitForFunction(() => playing?.el.duration); assert.deepEqual((await plays()).slice(0, 2), ['m1', 'm1/edit/film']); await seen('#w-say >> text=Still being finished, so its words are not on it yet.'); await page.evaluate(() => { playing.el.currentTime = playing.el.duration * 0.8; }); await page.waitForFunction(() => !playing); assert.equal(await page.evaluate(() => R.seen.size), 0);
  await page.keyboard.press('Escape'); await answer('GET /api/videos/m2/edit', 409, { error: 'no' }); await page.click('#p-rows [aria-label="Play video 3"]'); await seen('#w-say >> text=Still being finished. Try again in a moment.'); assert.equal(await page.locator('#watch video').count(), 0);
""")


def test_two_on_a_day_never_go_out_together(pretend):
    """Not when one was planned before, or has a typed time, and not late in the evening. And what is offered does not change by itself."""
    tell(pretend, DAYS + r"""
  const on = async (n, k) => { for (let i = 0; i < n; i++) await press(k); return times(); }, start = async (n, more) => { await some(n, more); await page.evaluate(() => { P.only = null; P.slots = {}; P.times = {}; P.mine = false; P.about = ''; }); await at('review'); await next(); };
  await itIs(2027, 0, 4, 14, 39); const wed = s => { s.posts = [{ ...post(0), when: new Date(2027, 0, 6, 18, 7).toISOString() }]; };
  await start(1, wed); await page.check('[name=when][value=schedule]', { force: true }); assert.deepEqual(await on(1, '2027-01-06'), ['21:00'], 'the same time as the one that is there'); await page.fill('#p-rows [type=time]', '18:00'); assert.deepEqual(await times(), ['18:00'], 'what is typed counts');
  await page.evaluate(() => { P.time = '18:00'; }); await start(2); await press('2027-01-06'); await page.fill('#p-rows [type=time] >> nth=0', '21:00'); await press('2027-01-06'); assert.deepEqual(await times(), ['21:00', '18:00']);
  await start(3); const today = await on(3, '2027-01-04'); assert.deepEqual(today, ['18:00', '19:30', '21:00']); await page.clock.setFixedTime(new Date(2027, 0, 4, 15, 20)); await it(s => { s.videos[0].progress = 0.5; }); assert.deepEqual(await times(), today, 'changed by itself');
  await page.evaluate(() => { P.time = '23:50'; }); await start(2); assert.deepEqual(await on(2, '2027-01-06'), ['20:50', '23:50']);
  await page.evaluate(() => { P.time = '18:00'; }); await page.clock.setFixedTime(new Date(2027, 0, 4, 23, 5)); await start(2); const [one, two] = await on(2, '2027-01-04'); assert(one >= '23:25' && two > one && two < '24:00', `${one} ${two}`);
""")


def test_a_day_whose_posts_were_cancelled_has_nothing_on_it(pretend):
    """Taken off Tuesday and planned for Wednesday: Tuesday still showed that video."""
    tell(pretend, DAYS + r"""
  await some(1, s => { s.posts = ['tiktok', 'youtube'].flatMap(p => [{ ...post(2, p, 'cancelled'), video_id: 'm0' }, { ...post(3, p), id: 'n' + p, video_id: 'm0' }]); }); await at('calendar');
  await page.click(`#cal-days [data-day="${key(3)}"]`); assert.equal(await page.locator('#pn-list > *').count(), 1); await page.click(`#cal-days [data-day="${key(2)}"]`); assert.equal(await page.locator('#pn-list > *').count(), 0, 'the video of the next day'); assert(await page.isVisible('#pn-none'));

  // and when something goes wrong it is about videos as well
  await some(3, s => { s.posts = s.videos.flatMap((v, i) => ['tiktok', 'instagram'].map(p => ({ ...post(-1, p, 'failed'), id: v.id + p, video_id: v.id }))); }); assert.equal(await page.innerText('#cal-help span'), "3 videos didn't go out on TikTok and Instagram."); assert.match(await page.innerText('#now'), /3 videos need you/);
""")


def test_the_days_show_the_songs_that_are_there(pretend):
    """The album art of what is planned already, also on a phone, so different songs can be spread over the days."""
    tell(pretend, DAYS + r"""
  const more = s => { const [song] = s.songs, [v] = s.videos; s.songs = [['s1', 'Nova', true], ['s2', 'Night Bus', true], ['s3', 'Ember', false], ...[4, 5, 6].map(n => ['s' + n, 'Song ' + n, true])].map(([id, title, has_cover]) => ({ ...song, id, title, has_cover }));
    const put = (n, id, songs, status) => { s.videos.push({ ...v, id, batch_id: 'b0', song_id: songs, created: '2025-01-01T00:00:00Z' }); for (const p of ['tiktok', 'youtube']) s.posts.push({ ...post(n, p, status), id: id + p, video_id: id }); };
    put(2, 'a', 's2'); put(2, 'b', 's2'); put(3, 'c', 's3'); put(4, 'd', 's1'); put(4, 'e', 's2'); put(5, 'f', 's1', 'cancelled'); put(5, 'h', 's2', 'failed'); [1, 2, 3, 4, 5, 6].forEach(n => put(6, 'g' + n, 's' + n)); s.posts.push({ ...post(7), song_id: 's2' }); };
  const on = n => page.$$eval(`#p-days [data-day="${key(n)}"] .was`, all => all.map(e => e.children[0].hidden ? e.innerText : e.children[0].getAttribute('src').split('?')[0])), art = n => `/api/songs/s${n}/cover`, name = n => page.getAttribute(`#p-days [data-day="${key(n)}"] button`, 'aria-label');
  for (const width of [360, 1280]) {
    await page.setViewportSize({ width, height: 800 }); await some(2, s => { more(s); s.videos.slice(0, 2).forEach(v => { v.hook = 'This Friday it is out everywhere, tell all of your friends about it'; }); }); await page.evaluate(() => { R.batch = 'b1'; }); await at('review'); await next(); if (!await page.locator(`#p-days [data-day="${key(7)}"]`).count()) await page.click('#p-next');
    if (width === 360) assert(await page.isVisible(`#p-days [data-day="${key(7)}"] .was img`), 'not on a phone');
    assert.deepEqual([await on(2), await on(3), await on(4), await on(5), await on(6), await on(7)], [[art(2)], ['E'], [art(1), art(2)], [], [art(1), art(2), 'E', '+3'], [art(2)]], 'one picture for each song');
    assert.match(await name(4), /, Nova and Night Bus planned already$/); assert.match(await name(3), /, Ember planned already$/); const wide = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth); assert(wide <= 0, `${wide}px too wide`);
  }
""")


def test_the_month_stays_put_under_the_hand(pretend):
    """The first press brings up "Next free days", and that pushed all the days down a bit."""
    tell(pretend, DAYS + r"""
  await some(3); await at('review'); await next(); const top = () => page.evaluate(() => $('p-days').getBoundingClientRect().top + scrollY), before = await top();
  await press(key(8)); await seen('#p-free'); assert.equal(await top(), before);
  await page.setViewportSize({ width: 412, height: 860 }); await page.click('#p-free'); const small = await top(); await press(key(8)); assert.equal(await top(), small, 'on a phone'); await press(key(8)); assert.equal(await top(), small, 'on a phone');
""")


def test_days_for_one_and_then_for_all_of_them(pretend):
    """A day was picked for one video, and then the person went back for all of them: the others were left without a day."""
    tell(pretend, DAYS + r"""
  await some(3); await at('review'); await page.evaluate(() => { P.only = ['m1']; go('review/post'); }); await press(key(2)); assert.deepEqual(await days(), [key(2)]);
  await page.click('#p-back'); await next(); assert.deepEqual(await days(), [1, 2, 3].map(key)); await count(/^Every video has a day/);
  await page.fill('#p-rows [type=date] >> nth=0', ''); await count(/^Pick 1 more day/); await page.click('#p-back'); await next(); assert.deepEqual(await days(), ['', ...[2, 3].map(key)], 'what was taken off by hand came back');
""")


def test_the_month_without_a_mouse(pretend):
    tell(pretend, DAYS + r"""
  await itIs(2026, 11, 29, 9); await some(3); await at('review'); await next();
  const stop = () => page.evaluate(() => document.activeElement.parentElement.dataset.day), hit = async (...keys) => { for (const k of keys) await page.keyboard.press(k); return stop(); };
  for (const [id, first] of [['p', '2026-12-30'], ['cal', '2026-12-29']]) {
    if (id === 'cal') await at('calendar');
    assert.equal(await page.locator(`#${id}-days [tabindex="0"]`).count(), 1, 'one stop for the Tab key'); await page.focus(`#${id}-days [tabindex="0"]`); assert.equal(await stop(), first);
    if (id === 'cal') await hit('ArrowRight');
    assert.equal(await hit('ArrowRight'), '2026-12-31'); assert.equal(await hit('ArrowRight'), '2027-01-01'); assert.equal(await page.innerText(id === 'p' ? '#p-month' : '#cal-h'), 'January 2027');
    assert.equal(await hit('ArrowDown'), '2027-01-08'); assert.equal(await hit('Home'), '2027-01-03'); assert.equal(await hit('End'), '2027-01-09'); assert.equal(await hit('PageDown'), '2027-02-09'); assert.equal(await hit('PageUp', 'ArrowUp'), '2027-01-02');
    if (id === 'p') { await hit('Enter'); assert.deepEqual(await days(), ['2027-01-02', '', '']); assert.equal(await stop(), '2027-01-02', 'the focus got lost'); await hit('ArrowRight', 'Space'); assert.deepEqual(await days(), ['2027-01-02', '2027-01-03', '']); }
    else { await hit('Enter'); assert.equal(await page.innerText('#pn-h'), 'Saturday, January 2'); await hit('ArrowLeft', 'ArrowLeft', 'ArrowLeft', 'ArrowLeft', 'ArrowLeft'); assert.equal(await stop(), '2026-12-28', 'what was posted can be looked up'); }
  }
  await at('review/post'); await page.focus('#p-days [data-day="2027-01-02"] button'); assert.equal(await hit('PageUp'), '2026-12-29', 'there is nothing to pick before today');
""")


def test_today_when_the_usual_time_has_gone_by(pretend):
    tell(pretend, DAYS + r"""
  await itIs(2027, 0, 31, 18, 47); await some(2); await at('review'); await next(); assert.deepEqual(await days(), ['2027-02-01', '2027-02-02']);
  await press('2027-01-31'); assert.deepEqual([(await days())[0], (await times())[0]], ['2027-01-31', '19:30']); await press('2027-02-03'); assert.deepEqual(await times(), ['19:30', '18:00']); assert.match(await facts(), /at different times/);
  await page.fill('#p-rows [type=time] >> nth=0', '18:30'); await seen('#p-rows >> text=This time has gone by'); await page.selectOption('#tt-privacy', 'SELF_ONLY'); await page.check('#p-seen');
  await page.click('#p-go'); await page.waitForSelector('text=That time has already passed. Pick a later time, or a later day.'); assert.deepEqual(await asked('/api/approve'), []);
  assert(await page.evaluate(() => document.activeElement === $('p-rows').querySelector('[type=time]')), 'the box to change');
""")


def test_the_page_was_left_open_overnight(pretend):
    """Nothing new came from the program, so the page went on showing yesterday as today, and as the next free day."""
    tell(pretend, DAYS + r"""
  await itIs(2027, 0, 4, 17); await some(1); await at('review'); await next(); await page.evaluate(() => { P.when = 'schedule'; paint(); }); assert.deepEqual(await days(), ['2027-01-04']);
  const morning = async d => { await page.clock.setFixedTime(new Date(2027, 0, d, 10)); await page.evaluate(() => refresh()); };
  await morning(5); assert.deepEqual(await days(), ['2027-01-05']); assert.equal(await page.getAttribute('#p-days .today', 'data-day'), '2027-01-05');
  await at('calendar'); await morning(6); assert.equal(await page.getAttribute('#cal-days .today', 'data-day'), '2027-01-06');
""")


def test_today_late_in_the_evening(pretend):
    """From 23:10 on the next half hour is tomorrow. The page then offered 18:00 for today, and refused it after the press."""
    tell(pretend, DAYS + r"""
  await some(1); await at('review'); await next(); const later = async (h, m) => { await page.clock.setFixedTime(new Date(2027, 0, 4, h, m)); await page.evaluate(() => { P.slots = {}; P.times = {}; P.mine = false; P.said = ''; P.when = 'schedule'; paint(); }); await press('2027-01-04'); };
  await later(22, 50); assert.deepEqual([await days(), await times()], [['2027-01-04'], ['23:30']]);
  await later(23, 12); assert.deepEqual([await days(), await times()], [['2027-01-04'], ['23:35']]);
  await page.selectOption('#tt-privacy', 'SELF_ONLY'); await page.check('#p-seen'); assert(await page.isEnabled('#p-go')); assert(!await page.isVisible('text=/already passed|gone by/'));
  await later(23, 45); await count(/^Today is almost over\. Pick a later day\.$/); assert.deepEqual(await days(), ['2027-01-05']);
  await page.evaluate(() => { P.said = ''; P.wish = { day: '2027-01-04', ids: [...P.only], count: 1 }; P.slots = {}; P.mine = false; paint(); }); assert.deepEqual(await days(), ['2027-01-05'], 'the day from the Calendar has no time left');
""")


def test_every_video_can_go_out_at_its_own_time(pretend):
    tell(pretend, DAYS + r"""
  await some(3); await at('review'); await next(); await page.selectOption('#tt-privacy', 'SELF_ONLY');
  await page.fill('#p-rows [type=time] >> nth=1', '21:15'); assert.deepEqual(await times(), ['18:00', '21:15', '18:00']); assert.match(await facts(), /, at different times/);
  await page.fill('#p-time', '12:30'); assert.deepEqual(await times(), ['12:30', '21:15', '12:30'], 'the one that was set by hand stays');
  await page.fill('#p-rows [type=time] >> nth=0', ''); await page.check('#p-seen'); await page.click('#p-go'); await page.waitForSelector('text=Pick a time.'); await page.fill('#p-rows [type=time] >> nth=0', '12:30');
  await page.fill('#p-rows [type=date] >> nth=2', ''); assert.equal(await page.innerText('#p-go'), 'Schedule 2 videos');
  const sent = await send(); assert.deepEqual(sent.video_ids, ['m0', 'm1']); assert.deepEqual(sent.times, { m0: key(1) + 'T12:30', m1: key(2) + 'T21:15' });
""")


def test_the_time_for_all_is_there_again_the_next_time(pretend):
    """One of two videos went out at 9:15, and after that everything was planned for 9:15."""
    tell(pretend, DAYS + r"""
  await some(2); await at('review'); await next(); await page.selectOption('#tt-privacy', 'SELF_ONLY');
  await page.fill('#p-time', '20:00'); await page.fill('#p-rows [type=time] >> nth=0', '09:15'); assert.deepEqual(Object.values((await send()).times).map(t => t.slice(11)), ['09:15', '20:00']);
  for (const again of [false, true]) { if (again) { await reload(); } await some(2); await at('review'); await next(); assert.deepEqual(await times(), ['20:00', '20:00']); await at('calendar'); }
""")


def test_the_minutes_that_the_time_may_vary(pretend):
    """There was only a switch. How much is a number now, and the switch of 1.1 becomes the number it stood for."""
    tell(pretend, DAYS + r"""
  await it(s => { s.settings.last_post = { platforms: ['tiktok'], when: 'schedule', time: '18:00', vary: true, cadence: { tiktok: 'daily' } }; }); await some(2); await at('review'); await next();
  assert(await page.isChecked('#p-vary')); assert.equal(await page.inputValue('#p-by'), '15');
  for (const [typed, get, on] of [['45', '45', true], ['500', '180', true], ['', '180', true], ['0', '180', true], ['7', '7', true]]) { await page.fill('#p-by', typed); await page.locator('#p-by').blur(); assert.deepEqual([await page.inputValue('#p-by'), await page.isChecked('#p-vary')], [get, on], 'typed ' + typed); }
  assert.match(await facts(), /around 6:00 PM/); await page.uncheck('#p-vary'); assert.match(await facts(), /, 6:00 PM/); assert.equal(await page.evaluate(() => P.vary), 0);
  await page.fill('#p-by', '40'); assert(await page.isChecked('#p-vary'), 'a number turns it on'); await reload(); await at('review/post'); assert.equal(await page.inputValue('#p-by'), '40');
  await page.selectOption('#tt-privacy', 'SELF_ONLY'); assert.equal((await send()).vary, 40);
""")


# The beat page with its song open. "tick" is when a tick of the song sounds, "drawn" where the page paints it.
WAVE = "const len = %r, first = %r, tick = n => first + n * len;" % (BEAT, FIRST) + r"""
  await at('make'); await page.click('#m-songs button'); await page.waitForFunction(() => beat.sound);
  const big = async () => { await page.evaluate(() => scrollTo(0, 0)); return page.locator('#zoom').boundingBox(); };
  const view = () => page.evaluate(() => ({ left: beat.left, span: beat.span, at: beat.at, first: beat.a.first_downbeat, drop: beat.a.drops[0], playing: beat.playing, ones: beat.ones.map(o => o.x) }));
  const near = (a, b, most, what) => assert(Math.abs(a - b) <= most, `${what}: ${a} instead of ${b}`);
  const look = (from, span) => page.evaluate(([from, span]) => { beat.span = span; beat.left = from; beat.at = from + span * 0.02; beat.draw(); }, [from, span]);
  const drawn = () => page.evaluate(() => { // the dots of the screen where the wave jumps up from silence
    const c = $('zoom'), g = c.getContext('2d'), y = c.height / 2 - 30, row = g.getImageData(0, y, c.width, 1).data, on = i => row[i * 4 + 3] > 127 && row[i * 4] > 140 && Math.abs(row[i * 4] - row[i * 4 + 2]) < 9; // a faint edge is not where it starts
    return Array.from({ length: c.width - 1 }, (_, i) => i + 1).filter(i => on(i) && !on(i - 1)).map(i => (i + 0.5) * c.clientWidth / c.width);
  });
  const still = () => page.waitForFunction(() => beat.aim === null && !document.querySelector('[aria-busy=true]'));
  const drag = async (x, y, by, key) => { await page.mouse.move(x, y); if (key) await page.keyboard.down(key); await page.mouse.down(); for (let i = 1; i <= 5; i++) await page.mouse.move(x + by * i / 5, y + i); };
  const drop = async key => { await page.mouse.up(); if (key) await page.keyboard.up(key); await still(); };
  const dragOne = async (by, key) => { const box = await big(), one = (await view()).ones.find(x => x > 150 && x < 700); await drag(box.x + one, box.y + box.height - 16, by, key); await drop(key); };
"""


def test_the_wave_goes_where_the_hand_goes(pretend):
    tell(pretend, WAVE + r"""
  const box = await big(), y = box.y + 90;
  await page.evaluate(by => { beat.a = { ...beat.a, first_downbeat: by, drops: [] }; }, first + len / 2); // so no line is painted over a hit
  for (const span of [0.05, 0.4, 3, 20]) {
    await look(Math.max(0, tick(20) - span * 0.6), span);
    const before = await view(); await drag(Math.round(box.x + 600), y, -130); await page.evaluate(() => new Promise(requestAnimationFrame));
    const held = await view(); near((held.left - before.left) / span * box.width, 130, 0.1, `dragged at ${span} s`); await drop();
    assert.deepEqual(await asked('/api/songs/s1/beat'), [], 'looking around moves no beat');
    // Press where a hit is painted: the white line has to be at the moment where it sounds.
    const x = (await drawn()).find(x => x > 100 && x < box.width - 130); assert(x, `nothing painted at ${span} s`);
    await page.mouse.click(box.x + x, y); const { at: here } = await view(), n = Math.round((here - first) / len);
    near(here, tick(n), span / box.width * 2.5, `the hit in a picture of ${span} s`);
  }
""")


def test_the_one_can_be_dragged_to_a_hit(pretend):
    tell(pretend, WAVE + r"""
  await look(tick(3.3), 3); const box = await big(), dot = 3 / box.width, was = await view();
  await dragOne(47, 'Alt'); let now = await view(), sent = await asked('/api/songs/s1/beat'); // Option: exactly where it is let go, not on the nearest beat
  assert.deepEqual([sent.length, Object.keys(sent[0]), sent[0].exact], [1, ['downbeat', 'exact'], true], 'one move, one request');
  near(now.first, first + 47 * dot, 0.0002, 'the 1 after dragging'); near(now.drop, tick(16), len / 2, 'the drop');
  await dragOne(-41); now = await view(); near(now.first, first, 0.0002, 'pulled onto the hit'); assert.equal(await page.innerText('#toast'), 'Beat 1 moved');
  await dragOne(318); near((await view()).first, tick(3), 0.0002, 'onto another beat'); near((await view()).drop, tick(16), 2.2 * len, 'the drop, three beats on');

  const back = async (to, what) => { await page.click('#b-undo'); await still(); near((await view()).first, to, 0.0006, what); };
  await back(first, 'first undo'); await back(first + 47 * dot, 'second undo'); await back(was.first, 'third undo'); assert.equal((await view()).first, was.first, 'to the last bit'); assert.equal((await view()).drop, was.drop, 'the drop is back');
  assert(await page.isDisabled('#b-undo')); assert.deepEqual((await view()).left, was.left, 'the picture stayed');

  await dragOne(6, 'Alt'); near((await view()).first, was.first + 6 * dot, 0.0002, 'Option, right next to a hit'); await page.click('#b-undo'); await still();
  await answer('/api/songs/s1/beat', 409, { error: 'Not now.' }); await dragOne(60); await page.waitForSelector('#m-beat .err'); near((await view()).first, was.first, 0.001, 'nothing moved');
""")


def test_the_drop_stays_in_its_place(pretend):
    tell(pretend, WAVE + r"""
  await look(tick(3.3), 3);
  for (let i = 0; i < 5; i++) { await dragOne(75, 'Alt'); near((await view()).drop, tick(16), 2.05 * len, `the drop after ${i + 1} times`); }
  for (let i = 0; i < 5; i++) { await page.click('text=One beat later'); await still(); near((await view()).drop, tick(16), 2.05 * len, `the drop after ${i + 1} beats`); }
  await page.evaluate(t => { beat.goTo(t); beat.draw(); }, tick(29)); await page.click('#b-drop'); await still(); near((await view()).drop, tick(29), 2.05 * len, 'my own drop');
  for (let i = 0; i < 5; i++) { await dragOne(75, 'Alt'); near((await view()).drop, tick(29), 2.05 * len, 'my own drop later'); }
""")


def test_undo_takes_back_the_drop_too(pretend):
    tell(pretend, WAVE + r"""
  const mark = async t => { await page.evaluate(t => { beat.goTo(t); beat.draw(); }, t); await page.click('#b-drop'); await still(); }, drops = () => page.evaluate(() => beat.a.drops);
  await it(s => { const a = s.songs[0].analysis; a.drops = [first_drop, first_drop + 24 * len]; }); const was = await drops(); assert.equal(was.length, 2);
  await mark(tick(8)); await mark(tick(32)); assert.equal((await drops()).length, 1); await page.click('#b-undo'); await still(); await page.click('#b-undo'); await still(); assert.deepEqual(await drops(), was, 'both are back');
  assert(await page.isDisabled('#b-undo'));
  await it(s => { s.songs[0].analysis.drops = []; s.songs[0].analysis.heard_drops = []; }); await mark(tick(8)); assert.equal((await drops()).length, 1); await page.click('#b-undo'); await still(); assert.deepEqual(await drops(), [], 'a drop that was never there goes away again');
""".replace("first_drop", "tick(16)"))


def test_beat_1_is_here(pretend):
    tell(pretend, WAVE + r"""
  const box = await big(), line = async t => { await page.evaluate(t => { beat.span = 3; beat.goTo(t); beat.draw(); }, t); await page.click('#b-tap'); await still(); return view(); };
  let now = await line(tick(9) + 0.012); near(now.first, tick(1), 0.0002, 'the hit next to the white line'); near(now.at, tick(9), 0.0002, 'the white line goes along');
  now = await line(tick(8) + 0.11); near(now.first, first + 0.11, 0.0006, 'where there is no hit'); near(now.at, tick(8) + 0.11, 0.0001, 'the white line');
  await page.locator('#zoom').focus(); await page.keyboard.press('Shift+ArrowRight'); await page.keyboard.press('Enter'); await still(); near((await view()).first, tick(1) + 0.11, 0.0006, 'with the keys');

  // While it plays a finger is late, so there the nearest measured beat is meant.
  const whole = async (shift, what) => { const off = ((await view()).first - first - shift) / len; near(off, Math.round(off), 0.002, what); };
  const tap = (late, from = first) => page.evaluate(late => new Promise(ok => { const spin = () => { const x = (beat.ear() - late.first) / late.len; if (Math.abs(x - Math.round(x) - late.by / late.len) < 0.03) { $('b-tap').dispatchEvent(new PointerEvent('pointerdown', { bubbles: true })); $('b-tap').click(); ok(); } else setTimeout(spin, 2); }; spin(); }), { by: late, first: from, len });
  await page.click('#b-play'); await page.waitForTimeout(400); const before = (await asked('/api/songs/s1/beat')).length; await tap(0.05, first + 0.11); await still(); assert((await view()).playing);
  const sent = (await asked('/api/songs/s1/beat')).slice(before); assert.equal(sent.length, 1); assert.deepEqual(Object.keys(sent[0]), ['downbeat']); await whole(0.11, 'whole beats');

  // When the measured beats are half a beat beside the drums, none of them can be meant: then it is the drum next to the finger.
  for (const late of [0.04, -0.03]) {
    await page.evaluate(t => beat.place(t), first + len / 2); await whole(len / 2, 'half a beat beside'); await tap(late); await still(); await whole(0, `the drum, tapped ${late} s beside it`);
    await page.evaluate(t => beat.place(t), first); await tap(late * 2); await still(); await whole(0, 'right lines stay right');
  }
""")


def test_holding_the_wave_holds_the_sound(pretend):
    tell(pretend, WAVE + r"""
  await page.evaluate(() => { window.starts = []; const start = AudioBufferSourceNode.prototype.start; AudioBufferSourceNode.prototype.start = function (t, from) { starts.push({ t, from, now: this.context.currentTime, first: beat.a.first_downbeat }); return start.apply(this, arguments); }; });
  await page.click('#b-play'); await page.waitForTimeout(400); const box = await big();
  await drag(box.x + 300, box.y + 90, 120); const held = await view(); assert(!held.playing); await page.waitForTimeout(150); assert.equal((await view()).at, held.at, 'it ran away under the hand');
  await page.evaluate(() => { starts = []; }); await drop(); await page.waitForTimeout(250); assert((await view()).playing);
  near(await page.evaluate(() => starts[0].from), held.at, 0.001, 'it goes on where it was let go');

  // What is heard is what is seen: after dragging the 1, every click sits on the new lines. The wave stands while the hand reaches for it, or a slow computer comes too late for the 1.
  await page.evaluate(() => { starts = []; }); await page.emulateMedia({ reducedMotion: 'reduce' }); { const box = await big(), one = (await view()).ones.find(x => x > 150 && x < 700); await drag(box.x + one + 8, box.y + box.height - 16, 40, 'Alt'); await drop('Alt'); } await page.emulateMedia({ reducedMotion: null }); await page.waitForTimeout(600); const now = await view(); assert(now.playing); near(now.first, first + 40 * now.span / box.width, 0.0002, 'the 1');
  const off = await page.evaluate(len => { const [song, ...clicks] = starts.slice(starts.map(c => c.from !== undefined).lastIndexOf(true)); return clicks.map(c => { const x = (song.from + c.t - song.t - beat.a.first_downbeat) / len; return Math.abs(x - Math.round(x)) * len; }); }, len);
  assert(off.length > 2 && Math.max(...off) < 1e-4, 'clicks off by ' + off.join());
  await page.evaluate(() => { window.stood = window.rested = null; $('zoom').addEventListener('wheel', () => { stood = !beat.playing; const { letGo } = beat, from = performance.now(); beat.letGo = function () { rested ??= performance.now() - from; return letGo.call(this); }; }, { once: true }); }); await page.mouse.wheel(50, 0); await page.waitForFunction(() => stood !== null); assert(await page.evaluate(() => stood), 'the wheel does not hold it'); await until(async () => (await view()).playing, 'the wheel lets go by itself'); const rested = await page.evaluate(() => rested); assert(rested > 200 && rested < 2500, 'the wheel lets go after ' + rested);
  await page.click('#b-play');
  const small = await page.locator('#over').boundingBox(); // measured now: pressing Play may have scrolled the page
  await drag(small.x + 300, small.y + 30, 200); near((await view()).at, 500 / small.width * 20, 0.1, 'dragging the whole song'); await drop();
""")


def test_zooming_stays_with_the_pointer(pretend):
    tell(pretend, WAVE + r"""
  await page.setViewportSize({ width: 1280, height: 620 }); await look(4, 3); const box = await big(), x = 0.7, where = v => v.left + x * v.span;
  await page.mouse.move(box.x + x * box.width, box.y + 90);
  const wheel = async (dx, dy, key) => { if (key) await page.keyboard.down(key); await page.mouse.wheel(dx, dy); await page.waitForTimeout(60); if (key) await page.keyboard.up(key); return view(); };
  const was = await view(); let now = await wheel(90, 4); near((now.left - was.left) / 3 * box.width, 90, 0.01, 'two fingers sideways'); assert.equal(await page.evaluate(() => scrollY), 0);
  await page.waitForTimeout(200); const same = await wheel(0, 90); assert.equal(same.left, now.left); assert.equal(same.span, 3); await until(async () => await page.evaluate(() => scrollY) > 50, 'the page does not scroll any more');
  await big();
  for (const [dy, key] of [[-30, 'Meta'], [-30, 'Control'], [30, 'Meta']]) { const old = await view(); now = await wheel(0, dy, key); assert(dy < 0 ? now.span < old.span * 0.8 : now.span > old.span * 1.2, 'no zoom'); near(where(now), where(old), 0.002, 'the place under the pointer'); }
  for (let i = 0; i < 50; i++) await wheel(0, -300, 'Meta'); near((await view()).span, 0.04, 0.0001, 'all the way in'); for (let i = 0; i < 50; i++) await wheel(0, 300, 'Meta'); now = await view(); near(now.span, 20, 0.0001, 'the whole song'); near(now.left, 0, 0.0001, 'from its start');
  await page.evaluate(() => { beat.span = 3; beat.goTo(5); beat.draw(); }); const white = v => (v.at - v.left) / v.span, line = white(await view()); await page.click('#b-in'); near((await view()).span, 1.5, 0.001, 'the button'); near(white(await view()), line, 0.001, 'around the white line'); await page.click('#b-out'); near((await view()).span, 3, 0.001, 'and back');

  // The window of the Mac app tells about a pinch in Safari's way.
  const pinch = (type, scale) => page.evaluate(([type, scale, x]) => { const r = $('zoom').getBoundingClientRect(), e = new Event(type, { cancelable: true }); Object.assign(e, { scale, clientX: r.left + x * r.width, clientY: r.top + 50 }); $('zoom').dispatchEvent(e); return e.defaultPrevented; }, [type, scale, x]);
  await look(4, 3); const old = await view(); assert(await pinch('gesturestart', 1)); for (const s of [1.2, 1.6, 2]) await pinch('gesturechange', s); await pinch('gestureend', 2); now = await view(); near(now.span, 1.5, 0.001, 'a pinch'); near(where(now), where(old), 0.002, 'the place between the fingers');
""")


def test_two_fingers_on_a_phone(pretend):
    tell(pretend, r"""
  if (chosen.name() !== 'chromium') return await browser.close(); // only there a test has fingers
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true }); phone.on('pageerror', e => wrong.push(e.message));
  await phone.goto(base); await phone.waitForFunction(() => S); await phone.tap('#m-songs button'); await phone.waitForFunction(() => beat.sound);
  await phone.evaluate(() => { $('zoom').scrollIntoView({ block: 'center' }); beat.goTo(8); beat.draw(); }); await phone.waitForTimeout(500);
  const cdp = await phone.context().newCDPSession(phone), box = await phone.locator('#zoom').boundingBox(), view = () => phone.evaluate(() => ({ left: beat.left, span: beat.span, y: scrollY }));
  const touch = (type, ...p) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: p.map(([x, y], id) => ({ x: box.x + x, y: box.y + y, id })) });
  const move = async (from, to) => { await touch('touchStart', ...from); for (let i = 1; i <= 8; i++) await touch('touchMove', ...from.map(([x, y], n) => [x + (to[n][0] - x) * i / 8, y + (to[n][1] - y) * i / 8])); await phone.waitForTimeout(80); await touch('touchEnd'); await phone.waitForTimeout(250); };
  let was = await view(), now; await move([[100, 60]], [[180, 64]]); now = await view(); assert(Math.abs((was.left - now.left) / was.span * box.width - 80) < 1, 'one finger moves the wave'); assert.equal(now.y, was.y);
  was = now; await move([[100, 60], [200, 60]], [[50, 60], [250, 60]]); now = await view(); assert(Math.abs(was.span / now.span - 2) < 0.02, 'two fingers make it wider: ' + was.span / now.span);
  const mid = v => v.left + 150 / box.width * v.span; assert(Math.abs(mid(was) - mid(now)) < 0.01); assert.equal(now.y, was.y);
  was = now; await move([[100, 90]], [[104, 10]]); now = await view(); assert(now.y > was.y + 20, 'the page is stuck under the finger'); assert(Math.abs(was.left - now.left) < 0.05);
""")


def test_late_news_does_not_bring_the_old_lines_back(pretend):
    tell(pretend, WAVE + r"""
  let hold = true; await page.route('**/api/state', async r => { const res = await r.fetch(); if (hold) { hold = false; await new Promise(ok => setTimeout(ok, 500)); } await r.fulfill({ response: res }); });
  await page.evaluate(() => { late = refresh().then(() => 'here'); }); await page.waitForTimeout(100);
  await page.click('text=A touch later'); await still(); near((await view()).first, first + len / 4, 0.001, 'after the press');
  assert.equal(await page.evaluate(() => late), 'here'); near((await view()).first, first + len / 4, 0.001, 'after the late news');
  await page.waitForTimeout(1100); await page.evaluate(() => refresh()); near((await view()).first, first + len / 4, 0.001, 'later on');
""")


def test_the_glow_shows_where_it_is_busy(pretend):
    tell(pretend, WAVE + r"""
  const glow = t => page.evaluate(t => { const c = $('over'), d = c.getContext('2d').getImageData(Math.round(t / 20 * c.width) + 2, 3, 1, 1).data; return (d[0] - d[2]) * d[3] / 255; }, t);
  await seen('#b-glow'); assert(await glow(12) > 20 && await glow(12) < 90, 'softly: ' + await glow(12)); assert(await glow(3) < 12, 'calm: ' + await glow(3));
  await it(s => { delete s.songs[0].analysis.busy; }); assert(!await page.isVisible('#b-glow')); assert(await glow(12) < 12); // an older song has none yet
""")


def test_how_many_how_fast_and_which_transitions(pretend):
    tell(pretend, r"""
  await it(s => { s.songs[0].confirmed = true; }); await at('make'); await page.click('#m-songs button');
  const says = async words => assert.match(await page.innerText('#go-one'), words), last = async () => (await asked('/api/batches')).at(-1), all7 = ['cut', 'zoom', 'flash', 'glitch', 'shake', 'whip', 'fade'];
  await says(/^Make 1 video\n/); await page.click('#go-one'); await page.waitForFunction(() => location.hash === '#review/edit/n0'); // it opens by itself
  let body = await last(); assert.deepEqual([body.count, body.pace, body.transitions, body.seconds, body.art], [1, 'auto', all7, 15, { over: true, mixed: false }]);

  await at('make'); await page.check('[name=many][value="7"]'); await says(/^Make 7 videos\n/); assert.equal(await page.inputValue('#m-num'), '7');
  for (const [typed, get, words] of [['12', '12', /^Make 12 videos/], ['99', '30', /^Make 30 videos/], ['', '30', /^Make 30 videos/], ['0', '30', /^Make 30 videos/], ['1', '1', /^Make 1 video\n/], ['5', '5', /^Make 5 videos/]]) {
    await page.fill('#m-num', typed); await page.locator('#m-num').blur(); await says(words); assert.equal(await page.inputValue('#m-num'), get, 'typed ' + typed); assert.equal(await page.locator('[name=many]:checked').count(), ['1', '30'].includes(get) ? 1 : 0);
  }
  await page.check('[name=pace][value=calm]'); await page.uncheck('#m-ways [value=hits]'); await page.uncheck('#m-ways [value=whip]');
  await reload(); await says(/^Make 5 videos/); // all of it is remembered
  await page.click('#go-one'); await page.waitForFunction(() => location.hash === '#review/edit/n0'); body = await last(); assert.deepEqual([body.count, body.pace, body.transitions], [5, 'calm', ['cut', 'zoom', 'fade']]);
  await at('make'); await page.uncheck('#m-ways [value=zoom]'); await page.uncheck('#m-ways [value=fade]'); await seen('text=Only plain cuts.'); await page.click('#go-one'); await page.waitForFunction(() => location.hash === '#review/edit/n0'); assert.deepEqual((await last()).transitions, ['cut']);

  // another browser, or another window: what the last videos were made with
  await page.evaluate(() => localStorage.clear()); await it(s => { s.settings.look = { pace: 'hard', transitions: ['cut', 'whip'] }; }, false); await reload(); await at('make'); await page.click('#m-songs button');
  assert(await page.isChecked('[name=pace][value=hard]')); assert.deepEqual(await page.$$eval('#m-ways input', all => all.map(b => b.checked)), [false, false, true, false]);
""")


def test_one_clip_and_the_words_at_the_end(pretend):
    tell(pretend, r"""
  await it(s => { for (const x of s.songs) Object.assign(x, { confirmed: true, has_cover: true }); }); await at('make'); await page.click('#m-songs button >> nth=0'); const last = async () => { await page.click('#go-one'); await page.waitForFunction(() => location.hash.startsWith('#review/edit/')); return (await asked('/api/batches')).at(-1); };
  let body = await last(); assert.deepEqual([body.one, body.ending], [false, { name: true, under: '' }]); await at('make'); assert(await page.isVisible('#m-speed'));
  await page.check('[name=one][value="1"]', { force: true }); assert(await page.isHidden('#m-speed')); assert(await page.isHidden('#m-ways')); await page.uncheck('#m-end-name', { force: true }); await page.fill('#m-end-under', 'Out now'); body = await last(); assert.deepEqual([body.one, body.ending], [true, { name: false, under: 'Out now' }]);
  await reload(); await at('make'); assert(await page.isChecked('[name=one][value="1"]')); assert.equal(await page.inputValue('#m-end-under'), 'Out now'); // remembered
  await page.uncheck('#m-art-on [value=over]', { force: true }); assert(await page.isHidden('#m-end'), 'no artwork at the end, and no words around it'); await page.check('#m-art-on [value=over]', { force: true });
  // a song without artwork gets these words too, so they are to be seen here
  await it(s => { s.songs[0].has_cover = false; }); assert(await page.isVisible('#m-end')); assert.match(await page.innerText('#m-end'), /Song name\s+Under it/); await it(s => { s.songs[0].has_cover = true; }); assert.match(await page.innerText('#m-end'), /Song name above the album art\s+Under the album art/);

  // a new song: "Out now" may be true for it too, a date is not
  for (const [under, next] of [['Out now', 'Out now'], ['January 9', ''], ['next month', 'next month']]) {
    await page.evaluate(() => localStorage.clear()); await it(s => { s.settings.look = { pace: 'auto', transitions: ['cut'], one: false, ending: { name: true, under } }; }, false); await reload(); await at('make'); await page.click('#m-songs button >> nth=0'); assert.equal(await page.inputValue('#m-end-under'), next, under);
  }
  // a song keeps the words that it was made with, also when they came from the one before it
  await it(s => { s.settings.look.ending.under = 'Out now'; }, false); await page.evaluate(() => localStorage.clear()); await reload(); await at('make'); await page.click('#m-songs button >> nth=0'); body = await last(); assert.equal(body.ending.under, 'Out now');
  await it(s => { s.settings.look = { ...s.settings.look, ending: { name: true, under: 'next month' } }; }, false); await reload(); await at('make'); await page.evaluate(() => refresh()); assert.equal(await page.inputValue('#m-end-under'), 'Out now', 'the words of another song');
""")


def test_how_long_and_where_the_album_art_goes(pretend):
    tell(pretend, r"""
  await it(s => { s.songs[0].confirmed = true; s.songs[0].has_cover = true; s.songs[0].analysis.duration = 200; }); await at('make'); await page.click('#m-songs button');
  const last = async () => { await page.click('#go-one'); await page.waitForFunction(() => location.hash.startsWith('#review/edit/')); return (await asked('/api/batches')).at(-1); };
  assert(await page.isChecked('[name=long][value="15"]')); assert.equal(await page.inputValue('#m-secs'), '15');
  for (const [typed, get] of [['22', '22'], ['99', '60'], ['2', '5'], ['', '5'], ['30', '30']]) { await page.fill('#m-secs', typed); await page.locator('#m-secs').blur(); assert.equal(await page.inputValue('#m-secs'), get, 'typed ' + typed); assert.equal(await page.locator('[name=long]:checked').count(), ['30', '60'].includes(get) ? 1 : 0); }
  await page.fill('#m-secs', '22'); assert.deepEqual(await page.$$eval('#m-art-on input', all => all.map(b => b.checked)), [true, false]); assert(!await page.isVisible('#m-art-add'));
  await page.check('#m-art-on [value=mixed]'); await seen('text=Now and then between the clips, and big for the last seconds.'); await page.uncheck('#m-art-on [value=over]'); await seen('text=A picture of it between the clips now and then.');
  await reload(); const sent = await last(); assert.deepEqual([sent.seconds, sent.art], [22, { over: false, mixed: true }]);

  // another window: what the last videos were made with. A song without a cover asks for one, and a short song says that it is short.
  await page.evaluate(() => localStorage.clear()); await it(s => { s.settings.look = { pace: 'auto', transitions: ['cut'], seconds: 45, art: { over: false, mixed: false } }; }, false); await reload(); await at('make'); await page.click('#m-songs button');
  assert.equal(await page.inputValue('#m-secs'), '45'); await seen('text=It stays out of the videos.'); await it(s => { s.songs[0].analysis.duration = 20; s.songs[0].has_cover = false; }); await seen('text=The song is shorter, so you get all of it.');
  assert(!await page.isVisible('#m-art-on')); const pick = page.waitForEvent('filechooser'); await page.click('text=Add album art'); await (await pick).setFiles({ name: 'cover.png', mimeType: 'image/png', buffer: Buffer.from('x') });
  for (let n = 0; n < 40 && !(await asked('/api/songs/s1/cover')).length; n++) await page.waitForTimeout(50); assert.equal((await asked('/api/songs/s1/cover')).length, 1);
""")


def test_stock_clips_are_shown_before_a_video_is_made(pretend):
    """Somebody typed words and got nature and flowers. Now the pictures come while they type, and a press leaves one out."""
    tell(pretend, r"""
  await it(s => { s.songs[0].confirmed = true; s.keys.pixabay = true; }); await at('make'); await page.click('#m-songs button'); await page.check('[name=mode][value=stock]');
  const looked = []; page.on('request', r => { const u = new URL(r.url()); if (u.pathname === '/api/stock') looked.push(u.searchParams.get('q')); });
  const pics = page.locator('#k-pics button'), names = () => pics.evaluateAll(all => all.map(b => b.title)), says = words => page.waitForFunction(w => $('k-say').textContent === w, words), out = () => page.$$eval('#k-pics [aria-pressed=true]', all => all.length);
  await says('Your videos use these. Press one to leave it out.'); assert.equal(await pics.count(), 12, 'what it takes without words');
  await page.locator('#c-term').pressSequentially('mosh pit, fire, unicorn', { delay: 30 }); await says('Nothing found for unicorn. Your videos use these. Press one to leave it out.');
  assert.deepEqual((await names()).slice(0, 4), ['mosh pit', 'fire', 'mosh pit', 'fire']); assert.equal(await pics.count(), 11); assert(looked.length <= 2, 'asked for every letter: ' + looked.join(' | ')); assert.equal(looked.at(-1), 'mosh pit, fire, unicorn');
  await page.waitForFunction(() => [...document.querySelectorAll('#k-pics img')].slice(0, 6).every(i => i.naturalWidth));

  await pics.nth(3).click(); assert.equal(await out(), 1); await says('Nothing found for unicorn. 1 left out.'); await pics.nth(0).click(); await pics.nth(0).focus(); await page.keyboard.press('Enter'); assert.equal(await out(), 1, 'a second press brings it back');
  for (let n = 0; n < 40 && (await asked('/api/stock/101')).length + (await asked('/api/stock/0')).length < 3; n++) await page.waitForTimeout(50); assert.deepEqual([await asked('/api/stock/101'), await asked('/api/stock/0')], [[{ skip: true }], [{ skip: true }, { skip: false }]]);
  await answer('/api/stock/102', 409, { error: 'Not now.' }); await page.click('#k-pics button >> nth=5'); await page.waitForSelector('text=Not now.'); assert.equal(await out(), 1, 'it looks left out, but it is not');
  await page.click('#go-one'); await page.waitForFunction(() => location.hash.startsWith('#review/edit/')); const [sent] = await asked('/api/batches'); assert.deepEqual([sent.mode, sent.stock_term, sent.stock_skip], ['stock', 'mosh pit, fire, unicorn', [101]]);
  await at('make'); await page.waitForFunction(() => $('k-pics').children.length === 10); assert.equal(await page.inputValue('#c-term'), 'mosh pit, fire, unicorn'); // it stays away the next time

  await page.fill('#c-term', 'unicorn'); await says('Nothing found for unicorn.'); assert.equal(await pics.count(), 0);
  await answer('GET /api/stock', 409, { error: 'Pixabay is not answering. Try again in a minute.' }); await page.fill('#c-term', 'fire'); await says('Pixabay is not answering. Try again in a minute.');
  await put('answers', { 'GET /api/stock': null }); await page.click('#k-again'); await page.waitForFunction(() => $('k-pics').children.length === 5); assert(!await page.isVisible('#k-again'));

  // The program found out that Pixabay is away: that is an answer too, and "try again" needs a button there as well.
  await answer('GET /api/stock', 200, { clips: [], wishes: ['boxing'], note: 'Could not reach Pixabay. Check your internet connection, then try again.', again: true }); await page.fill('#c-term', 'boxing'); await page.waitForFunction(() => /Could not reach/.test($('k-say').textContent));
  await put('answers', { 'GET /api/stock': null }); await page.click('#k-again'); await page.waitForFunction(() => $('k-pics').children.length === 4); assert(!await page.isVisible('#k-again'));
""")


def test_who_gets_which_line(pretend):
    tell(pretend, r"""
  await it(s => { s.songs[0].confirmed = true; }); await at('make'); await page.click('#m-songs button');
  const says = async (n, words, hint) => { await page.fill('#m-num', String(n)); await page.fill('#c-hooks', words); assert.equal(await page.innerText('#c-hooks-t'), hint); };
  await says(1, '', 'Leave it empty for no words on the video.'); await says(3, ' \n', 'One line for each video. Leave it empty for no words.'); await says(1, 'night bus', 'Your video gets this line.');
  await says(1, 'a\nb', '1 video, 2 lines. It gets one of them. New lines go first.'); await says(4, 'a', 'All 4 get this line.'); await says(3, 'a\n\nb\nc\n', '3 videos, 3 lines. One each.');
  await says(7, 'a\nb\nb', '7 videos, 2 lines. They take turns.'); await says(2, 'a\nb\nc', '2 videos, 3 lines. One is left over.');
""")


# Somebody who posted before, with four places connected.
AGAIN = r"""
  const last = { platforms: ['tiktok', 'youtube'], tiktok: { account: 'a1', privacy: 'PUBLIC_TO_EVERYONE', allow_comment: true, allow_duet: true, allow_stitch: false, commercial: 'none' }, time: '19:15', vary: 40, when: 'schedule' };
  await it(s => {
    for (const [p, c] of Object.entries(s.connections)) Object.assign(c, { ok: true, name: 'Nova' }); Object.assign(s.connections.tiktok, { account: 'a1', privacy_options: ['PUBLIC_TO_EVERYONE', 'SELF_ONLY'] });
    s.settings.last_post = last; s.videos = ['a', 'b', 'c', 'd'].map(id => ({ ...s.videos[0], id })); s.posts = [];
  });
  const watch = () => page.evaluate(() => { for (const v of S.videos) R.seen.add(seenKey(v)); paint(); });
  const refuse = async words => { await page.click('#p-go'); await page.waitForSelector('#p-sum .err'); assert.match(await page.innerText('#p-sum .err'), words); assert.deepEqual(await asked('/api/approve'), []); };
"""


def test_posting_again_starts_with_the_answers_from_last_time(pretend):
    tell(pretend, AGAIN + r"""
  await at('review/post');
  assert.deepEqual(await page.$$eval('#p-plats input', all => all.map(b => b.checked)), [true, false, true, false]);
  assert.equal(await page.inputValue('#p-time'), '19:15'); assert(await page.isChecked('#p-vary')); assert.equal(await page.inputValue('#p-by'), '40');
  assert.equal(await page.innerText('#tt-said'), 'Everyone can see it, comments on, duets on, stitches off. Same as last time.'); assert(!await page.isVisible('#tt-privacy'));
  await refuse(/Watch the videos first/); await page.check('#p-seen'); await page.click('#p-go'); await page.waitForSelector('text=The pretend server says no.');
  const [sent] = await asked('/api/approve'), { account, ...answers } = last.tiktok; assert.deepEqual(sent.tiktok, answers); assert.deepEqual([sent.platforms, sent.vary, ...new Set(Object.values(sent.times).map(t => t.slice(11)))], [last.platforms, 40, '19:15']);

  // Change opens the questions with those answers in them.
  await page.click('#tt-change'); await seen('#tt-privacy'); assert(!await page.isVisible('#tt-said')); assert.equal(await page.inputValue('#tt-privacy'), 'PUBLIC_TO_EVERYONE'); assert(await page.isChecked('#tt-duet')); await page.uncheck('#tt-duet');
  await page.evaluate(() => refresh()); await seen('#tt-privacy'); assert(!await page.isChecked('#tt-duet'), 'the change is gone');

  // What is pressed here counts from then on, also after a restart.
  await page.fill('#p-time', '20:00'); await page.check('#on-facebook'); await reload(); await at('review/post'); assert.equal(await page.inputValue('#p-time'), '20:00'); assert(await page.isChecked('#on-facebook'));
""")


def test_another_tiktok_account_is_asked_again(pretend):
    tell(pretend, AGAIN + r"""
  const blank = async why => { await seen('#tt-privacy'); assert(!await page.isVisible('#tt-said'), why); assert.equal(await page.inputValue('#tt-privacy'), '', why); for (const id of ['#tt-comment', '#tt-duet', '#tt-stitch', '#tt-own', '#tt-paid']) assert(!await page.isChecked(id), why + id); };
  await at('review/post'); await seen('#tt-said');
  await it(s => { Object.assign(s.connections.tiktok, { account: 'a2', name: '@other' }); }); await blank('another account'); await watch(); await refuse(/Choose who can see it/);
  await it(s => { Object.assign(s.connections.tiktok, { account: 'a1', name: 'Nova' }); }); await seen('#tt-said');
  await it(s => { s.connections.tiktok.privacy_options = ['SELF_ONLY']; s.connections.tiktok.name = 'Nova '; }); assert.equal(await page.inputValue('#tt-privacy'), '', 'TikTok does not allow that any more'); await seen('#tt-privacy');
  await it(s => { delete s.settings.last_post; }, false); await page.evaluate(() => localStorage.clear()); await reload(); await at('review/post'); await blank('the first time');
  assert.deepEqual(await page.$$eval('#p-plats input', all => all.map(b => b.checked)), [true, true, true, true]);
""")


def test_what_was_watched_here_is_ticked(pretend):
    tell(pretend, AGAIN + r"""
  await at('review/post'); assert(!await page.isChecked('#p-seen')); await page.evaluate(() => { R.seen.add(seenKey(S.videos[0])); paint(); }); assert(!await page.isChecked('#p-seen'), 'only one of four');
  await watch(); assert(await page.isChecked('#p-seen'));
  await page.fill('#p-time', '21:00'); await page.check('#on-facebook'); await page.fill('#p-by', '20'); await page.click(`#p-days [data-day="${key(1)}"]`); assert(await page.isChecked('#p-seen'), 'my own changes do not take it away');
  await page.uncheck('#p-seen'); await page.evaluate(() => refresh()); await page.fill('#p-time', '21:30'); assert(!await page.isChecked('#p-seen'), 'it can be taken off'); await page.check('#p-seen');
  await it(s => { s.connections.youtube.name = '@other'; }); assert(!await page.isChecked('#p-seen'), 'another account under my eyes'); await refuse(/Something here changed/); await page.check('#p-seen');
  await it(s => { s.videos[0].rev = 2; }); assert(!await page.isChecked('#p-seen'), 'a new version'); await page.click('#p-go'); await page.waitForSelector('#p-sum .err'); assert.deepEqual(await asked('/api/approve'), []);
""")


def test_one_video_does_not_forget_the_minutes(pretend):
    tell(pretend, AGAIN + r"""
  await it(s => { s.videos = s.videos.slice(0, 1); s.settings.last_post.when = 'now'; }); await at('review/post'); await watch();
  assert.equal(await page.innerText('#p-go'), 'Post it now'); await page.click('#p-go'); await page.waitForSelector('text=The pretend server says no.');
  const [sent] = await asked('/api/approve'); assert.deepEqual([sent.when, sent.vary, sent.times], ['now', 40, undefined]);
  await it(s => { s.videos[0].batch_id = 'b7'; s.settings.last_post.when = 'schedule'; }); await page.evaluate(() => { P.when = null; paint(); }); assert.equal(await page.innerText('#p-go'), 'Schedule it');
""")


def test_a_place_connected_since_then_is_on(pretend):
    tell(pretend, AGAIN + r"""
  await it(s => { s.connections.facebook.ok = false; }); await at('review/post'); assert(!await page.isChecked('#on-instagram'));
  await it(s => { s.connections.facebook.ok = true; }); assert(await page.isChecked('#on-facebook')); assert(!await page.isChecked('#on-instagram'), 'that one was off on purpose');
  await page.uncheck('#on-facebook'); await page.evaluate(() => refresh()); assert(!await page.isChecked('#on-facebook'));
""")


def test_what_youtube_and_facebook_want(pretend):
    tell(pretend, AGAIN + r"""
  await at('review/post'); await seen('#p-kids'); assert.match(await page.innerText('#p-kids'), /marked as not made for kids.*every video.*comments off/); await page.uncheck('#on-youtube'); assert(!await page.isVisible('#p-kids'));
  await it(s => { s.videos = Array.from({ length: 30 }, (_, i) => ({ ...s.videos[0], id: 'm' + i })); });
  await page.evaluate(() => { P.only = ['m0', 'm1']; paint(); }); await watch(); await page.check('#on-facebook'); const facts = () => page.innerText('#p-facts');
  for (const i of [0, 1]) await page.fill(`#p-rows [type=date] >> nth=${i}`, key(40)); await refuse(/Facebook only takes posts up to 29 days ahead/); // not one of them fits
  assert.match(await facts(), /29 days ahead\. Pick an earlier day, or switch it off\.$/); assert.doesNotMatch(await facts(), /skip/, 'nothing is skipped, all of it is refused');
  // The end of a long month skips it, and the page says which ones: 30 videos can not be made fewer here.
  await page.evaluate(() => { P.only = null; P.slots = {}; paint(); }); const fit = Array.from({ length: 30 }, (_, i) => new Date(`${key(i + 1)}T19:15`)).filter(d => d - Date.now() <= 29 * 864e5).length, skip = 30 - fit;
  assert((await facts()).includes(`Facebook (${fit})`), await facts()); assert.match(await facts(), new RegExp(`29 days ahead, so ${skip === 1 ? '1 video skips' : skip + ' videos skip'} it`));
  assert.deepEqual(await page.$$eval('#p-rows [role=status]', all => all.map(e => e.innerText)), Array.from({ length: 30 }, (_, i) => i < fit ? '' : 'Too far ahead for Facebook'));
  await page.uncheck('#on-facebook'); assert.doesNotMatch(await facts(), /29 days/); await page.check('#on-facebook');
  await put('answers', { '/api/approve': null }); await page.check('#p-seen'); await page.click('#p-go'); await page.waitForSelector('#calendar >> visible=true');
  const sent = (await asked('/api/approve'))[0], { posts } = await (await fetch(base + 'api/state')).json(); assert.equal(Object.keys(sent.times).length, 30); assert.equal(posts.filter(p => p.platform === 'facebook').length, fit); assert.equal(posts.filter(p => p.platform === 'tiktok').length, 30);
""")


def test_making_is_one_press_away(pretend):
    tell(pretend, r"""
  await it(s => { s.songs[0].confirmed = true; }); await page.setViewportSize({ width: 1280, height: 860 }); await at('make'); await page.click('#m-songs button'); await page.waitForSelector('#go-one >> visible=true'); await page.evaluate(() => scrollTo(0, 0));
  const all = () => page.evaluate(() => { const b = $('go-one').getBoundingClientRect(); return b.top >= 0 && b.bottom <= innerHeight; });
  assert(await all(), 'the button is there without scrolling'); await page.setViewportSize({ width: 390, height: 700 }); assert(await all(), 'in a small window too');
  assert.equal(await page.innerText('#m-many-t'), 'One a day, so 7 is a whole week.'); await page.fill('#m-num', '5'); await page.locator('#m-num').blur(); assert.match(await page.innerText('#m-many-t'), /^One a day, enough for 5 days\.$/); await seen('text=/^Make 5 videos/');
""")


def test_all_videos_works_right_after_making(pretend):
    """The first press on "All videos", or on Review, went back to the video it came from."""
    tell(pretend, r"""
  await it(s => { s.songs[0].confirmed = true; }); await at('make'); await page.click('#m-songs button'); await page.click('#go-one'); await page.waitForFunction(() => location.hash === '#review/edit/n0' && editor.d);
  await page.click('#ed-back'); await page.waitForTimeout(300); assert.equal(await page.evaluate(() => location.hash), '#review'); await seen('#r-grid .vid');
""")


def test_words_for_one_song_stay_with_it(pretend):
    tell(pretend, r"""
  await answer('/api/batches', 409, { error: 'Not now.' });
  await it(s => { s.songs[0].confirmed = true; s.songs.push({ ...s.songs[0], id: 's2', title: 'Another' }); });
  await page.evaluate(() => localStorage.setItem('postman.make', JSON.stringify({ mode: 'folder', hooks: 'from before' }))); await reload();
  const pick = async n => { await at('make'); if (!await page.isVisible('#m-songs')) await page.click('#m-bar button >> nth=1'); await page.click(`#m-songs button >> nth=${n}`); };
  const sent = async () => { await page.click('#go-one'); await page.waitForSelector('#m-go .err'); return (await asked('/api/batches')).at(-1); };
  await pick(0); await page.click('#c-more summary'); assert.equal(await page.inputValue('#c-hooks'), ''); await page.fill('#c-hooks', 'my album\nthis friday');
  await pick(1); assert.equal(await page.inputValue('#c-hooks'), ''); let body = await sent(); assert.equal(body.song_id, 's2'); assert(!body.hooks, String(body.hooks));
  await reload();
  body = await sent(); assert.equal(body.song_id, 's2'); assert(!body.hooks, String(body.hooks));
  await pick(0); assert.equal(await page.inputValue('#c-hooks'), 'my album\nthis friday'); assert.deepEqual((await sent()).hooks, ['my album', 'this friday']);

  await it(s => { for (const x of s.songs) x.confirmed = false; }); // the tempo box is on the page before this one
  await page.fill('#b-bpm', '87'); await pick(1); assert.equal(await page.inputValue('#b-bpm'), '174');
""")


def test_a_wrong_google_key_can_be_pasted_again(pretend):
    tell(pretend, r"""
  await it(s => { s.keys.youtube_client = true; s.connections.youtube.route = 'direct'; s.settings.routes = { youtube: 'direct' }; });
  await at('connections'); await page.click('text=Change the Google key'); await seen('#guide');
  await page.fill('#g-body input >> nth=0', 'right.apps.googleusercontent.com'); await page.fill('#g-body input >> nth=1', 'right-secret'); await page.click('#g-next');
  await page.waitForSelector('text=Turn on YouTube');
  assert.deepEqual(await asked('/api/keys/youtube'), [{ client_id: 'right.apps.googleusercontent.com', client_secret: 'right-secret' }]);
  await page.click('#guide [data-close]');
  await it(s => { s.connections.youtube.ok = true; }); assert(!await page.isVisible('text=Change the Google key'));
""")


OWN_KEY = r"""
  const own = async (there, detail = '') => { await it(s => { s.keys.youtube_client = there; s.settings.routes = { youtube: 'direct' }; s.connections.youtube = { route: 'direct', ok: false, name: '', detail }; }); };
  const step = () => page.innerText('#g-n'), press = () => page.click('#g-next'), stuck = where => page.locator(where + ' >> text=Google says "Access blocked"?').isVisible();
"""


def test_the_google_key_works_for_every_channel(pretend):
    """The "personal use" key can't be used with a channel on a Brand Account, so nobody is sent there any more."""
    assert "/auth/overview/personal" not in PAGE
    tell(pretend, OWN_KEY + r"""
  await own(false); await page.setViewportSize({ width: 1100, height: 720 }); await at('connections'); await page.click('#conn-youtube button:text-is("Connect")');
  const google = 'https://console.cloud.google.com/', pages = [
    ['Make a new Google project', 'projectcreate', ['Create']], ['Open its sign-in settings', 'auth/overview', ['Get started']],
    ["Answer Google's questions", null, ['Next', 'External', 'Next', 'Next', 'Continue', 'Create']], ['Add yourself as a test user', 'auth/audience', ['Test users', 'Add users', 'Save']],
    ['Make your key', 'auth/clients', ['Create client', 'Desktop app', 'Create']], ['Paste what Google shows you', null, []],
    ['Turn on YouTube', 'apis/library/youtube.googleapis.com', ['Enable']], ['Connect your channel', null, ['channel', 'Continue', 'Advanced', 'Go to']]];
  for (const [i, [title, where, buttons]] of pages.entries()) {
    assert.equal(await step(), `Step ${i + 1} of ${pages.length}`); assert.equal(await page.innerText('#g-h'), title);
    assert.deepEqual(await page.$$eval('#g-body a', all => all.filter(a => a.offsetParent).map(a => a.href)), where ? [google + where] : []);
    assert.deepEqual(await page.$$eval('#g-body b', all => all.map(b => b.innerText)), buttons);
    const words = await page.innerText('#g-body'); assert.doesNotMatch(words, /[\u2013\u2014]| - |undefined|false/); assert(await page.locator('#g-body li').count() <= 5);
    assert.doesNotMatch(words, /Start at step 1|Made one|old project|Access blocked/, 'only for somebody with an old key');
    assert.doesNotMatch(words, /Publish/, 'Google shows no such button to somebody without a website');
    assert(await page.$eval('#guide', d => d.scrollHeight <= d.clientHeight), title + ' does not fit');
    if (/project|sign-in|YouTube/.test(title) && i) assert.match(words, /At the top, check that it shows your new project/);
    if (title.startsWith('Add')) assert.match(words, /Type the email that owns your channel[^]*Google signs you out every 7 days\. What is scheduled by then still goes out/);
    if (title.startsWith('Paste')) { await page.fill('#g-body input >> nth=0', 'new.apps.googleusercontent.com'); await page.fill('#g-body input >> nth=1', 'new-secret'); await it(s => { s.keys.youtube_client = true; }, false); }
    if (i < pages.length - 1) { await press(); await page.waitForFunction(n => document.getElementById('g-n').innerText.startsWith(`Step ${n} `), i + 2); }
    if (title.startsWith('Paste')) await it(s => { s.keys.youtube_client = false; }); // the hints below are for an older key
  }
  assert.match(await page.innerText('#g-body'), /pick your channel there, not your email/); assert.match(await page.innerText('#g-body'), /press Continue, or Advanced and then Go to\n[^]*"Google hasn't verified this app" is fine/);
  await press(); await page.waitForSelector('#guide >> text=Google says "Access blocked"?'); assert.equal((await asked('/api/connect/youtube')).length, 1);
  await page.click('#guide >> text=Make a new key'); assert.equal(await step(), 'Step 1 of 8');
""")


def test_from_the_old_google_key_to_a_new_one(pretend):
    from postman.publish.youtube import NO_CHANNEL
    tell(pretend, OWN_KEY + "const none = %s;" % json.dumps(NO_CHANNEL) + r"""
  await own(true, none); await at('connections'); await seen('#conn-youtube >> text=pick your channel, not your email');
  const change = () => page.click('#conn-youtube button:text-is("Change the Google key")'), shut = () => page.click('#guide [data-close]');
  await change(); assert.equal(await step(), 'Step 1 of 8', 'the card says that a new key is needed'); await shut();
  await own(true, 'YouTube is not connected yet.'); await change(); assert.equal(await page.innerText('#g-h'), 'Paste what Google shows you');
  await page.click('#guide >> text=Start at step 1'); assert.equal(await step(), 'Step 1 of 8'); assert(!await page.isVisible('#g-back')); await own(true, none);
  await seen('#guide >> text=Made one for personal use before? Make a new one'); await press(); await seen('#guide >> text=Then it still shows the old project.');
  await press(); await shut(); await change(); assert.equal(await step(), 'Step 3 of 8', 'closed halfway, so it goes on there');
  for (let i = 0; i < 3; i++) await press(); assert.equal(await page.innerText('#g-h'), 'Paste what Google shows you');
  await page.fill('#g-body input >> nth=0', 'new.apps.googleusercontent.com'); await page.fill('#g-body input >> nth=1', 'new-secret'); await press();
  await page.waitForSelector('text=Turn on YouTube'); await own(true, 'YouTube is not connected yet.'); await shut(); await change(); assert.equal(await page.innerText('#g-h'), 'Paste what Google shows you');
  await shut(); await change(); assert.equal(await page.innerText('#g-h'), 'Paste what Google shows you'); await shut();
  await own(true, none); await page.evaluate(() => { guide.at.youtube = 7; }); await change(); assert.equal(await step(), 'Step 1 of 8', 'that key did not work either');
""")


def test_a_sign_in_that_google_blocks_has_a_way_out(pretend):
    """Google's "Access blocked" page never sends the person back, so all this page can do is to wait. And to say what helps."""
    from postman.publish.youtube import NO_CHANNEL
    tell(pretend, OWN_KEY + "const none = %s;" % json.dumps(NO_CHANNEL) + r"""
  const connect = async () => { const n = (await asked('/api/connect/youtube')).length, tab = page.context().waitForEvent('page'); await page.click('#conn-youtube button:text-is("Connect")'); await (await tab).close(); await until(async () => (await asked('/api/connect/youtube')).length > n, 'Google did not open'); await page.waitForTimeout(100); assert.equal((await asked('/api/connect/youtube')).length, n + 1, 'it opened twice'); await page.waitForFunction(() => !document.querySelector('#conn-youtube [aria-busy=true]')); };
  await own(true, 'YouTube is not connected yet.'); await at('connections'); assert(!await stuck('#connections'), 'nobody pressed Connect yet');
  await connect(); assert(await stuck('#conn-youtube')); assert.equal(await page.locator('#connections >> text=Access blocked >> visible=true').count(), 1);
  assert.equal(await page.innerText('#conn-youtube [data-blocked]'), 'Google says "Access blocked"? Add your email under Test users, then connect again. Still blocked? Make a new key', 'the usual reason comes first');
  assert.equal(await page.getAttribute('#conn-youtube [data-blocked] a', 'href'), 'https://console.cloud.google.com/auth/audience');
  await it(s => { s.settings.routes = { youtube: 'zernio' }; }); assert(!await stuck('#conn-youtube'), 'Zernio has its own page');
  await own(true, none); assert(!await stuck('#conn-youtube'), 'the answer says it already'); await seen('#conn-youtube button:text-is("Change the Google key")');
  await connect(); await seen('#conn-youtube >> text=pick your channel, not your email'); // no dead end: it opens Google again

  await own(true, 'YouTube is not connected yet.'); await page.click('#conn-youtube >> text=Make a new key'); assert.equal(await step(), 'Step 1 of 8');
  for (let i = 0; i < 5; i++) await press();
  await page.fill('#g-body input >> nth=0', 'new.apps.googleusercontent.com'); await page.fill('#g-body input >> nth=1', 'new-secret'); await press();
  await page.waitForSelector('text=Turn on YouTube'); await press(); assert.equal(await step(), 'Step 8 of 8'); assert(!await stuck('#guide'), 'that was with the old key');
  await page.click('#guide [data-close]'); assert(!await stuck('#conn-youtube'));
  await connect(); await page.click('#conn-youtube >> text=Make a new key'); assert.equal(await step(), 'Step 1 of 8'); await page.click('#guide [data-close]');
  await it(s => { s.connections.youtube.ok = true; }); assert(!await stuck('#connections'));
""")


def test_youtube_turned_on_in_the_wrong_project_has_a_link(pretend):
    from postman.publish.youtube import API_OFF
    tell(pretend, OWN_KEY + "const off = %s;" % json.dumps(API_OFF) + r"""
  const library = 'https://console.cloud.google.com/apis/library/youtube.googleapis.com', links = where => page.$$eval(where + ' a', all => all.filter(a => a.offsetParent).map(a => a.href));
  await page.setViewportSize({ width: 1100, height: 720 }); await own(true, 'YouTube is not connected yet.'); await at('connections'); assert.deepEqual(await links('#conn-youtube'), []);
  await page.evaluate(() => { guide.at.youtube = 7; guide.open('youtube', 'youtube'); }); assert.equal(await step(), 'Step 8 of 8'); assert.deepEqual(await links('#g-body'), []);
  await press(); await page.waitForSelector('#guide >> text=Google says "Access blocked"?');
  await own(true, off); assert(!await stuck('#guide'), 'Google let the person in'); assert.deepEqual(await links('#g-body'), [library]);
  assert((await page.innerText('#g-body')).includes(off)); assert.match(off, /check that it shows your new project at the top/);
  assert(await page.$eval('#guide', d => d.scrollHeight <= d.clientHeight), 'does not fit');
  await page.click('#guide [data-close]'); assert.deepEqual(await links('#conn-youtube'), [library]); assert(!await stuck('#conn-youtube')); await seen('#conn-youtube >> text=check that it shows your new project at the top');
  await page.click('#conn-youtube button:text-is("Change the Google key")'); assert.equal(await page.innerText('#g-h'), 'Paste what Google shows you', 'nothing is wrong with the key'); await page.click('#guide [data-close]');
  await it(s => { s.settings.routes = { youtube: 'zernio' }; }); assert.deepEqual(await links('#conn-youtube'), []);
  await own(true, off); await it(s => { s.connections.youtube.ok = true; }); assert.deepEqual(await links('#conn-youtube'), []);
""")


def test_the_weekly_sign_out_is_a_quiet_note(pretend):
    from postman.engine import WEEKLY, WHAT_FOR
    tell(pretend, "const words = %s;" % json.dumps(f"{WEEKLY} {WHAT_FOR}") + r"""
  const says = (id, level) => it(s => { s.settings.routes = { youtube: 'direct' }; s.connections.youtube = { route: 'direct', ok: false, name: 'Nova', detail: words }; s.alerts = [{ id, level, text: words, action: { label: 'Connect', view: 'connections' } }]; });
  const badge = () => page.locator('nav a[data-v=connections] .badge >> visible=true').count(), notes = () => page.$$eval('#alerts .note', all => all.map(n => n.dataset.level));
  await says('lost-youtube-week', 'info'); await at('make'); assert.deepEqual(await notes(), ['info']); assert.equal(await badge(), 0, 'nothing is wrong');
  await at('connections'); assert.deepEqual(await notes(), [], 'the card says it'); await seen('#conn-youtube >> text=Posts already at YouTube still go out.'); await seen('#conn-youtube button:text-is("Connect again")');
  await at('make'); await page.click('#alerts [aria-label="Hide this message"]'); assert.deepEqual(await notes(), []);
  await says('lost-youtube', 'error'); assert.deepEqual(await notes(), ['error'], 'now a post waits for it'); assert.equal(await badge(), 1);
""")


def test_a_post_that_went_out_while_signed_out(pretend):
    """It went public by itself at YouTube. "Scheduled" on a day that has gone by looks as if it did not."""
    tell(pretend, r"""
  const url = 'https://www.youtube.com/shorts/x', texts = sel => page.$$eval(sel, all => all.filter(e => e.offsetParent).map(e => e.innerText)), told = 'Press Connect again under Connections, then I can check.';
  await it(s => { const p = { ...s.posts[0], platform: 'youtube', route: 'direct', url, when: noon(0), unseen: false }; s.posts = [p, { ...p, id: 'p2', video_id: 'v1', hook: 'words 1' }, { ...p, id: 'p3', video_id: 'v1', hook: 'words 1', platform: 'facebook', route: 'zernio', url: null }]; });
  await at('calendar'); assert.deepEqual(await texts('#panel .st'), ['Scheduled', 'Scheduled', 'Scheduled']); assert.deepEqual(await texts('.day.sel .chip .w'), ['Scheduled', 'Scheduled']);
  await it(s => { for (const p of s.posts.slice(0, 2)) p.unseen = true; });
  const [one, both] = [page.locator('#panel .grp >> nth=0'), page.locator('#panel .grp >> nth=1')];
  assert.equal(await one.locator('.st').innerText(), 'Should be out'); assert.equal(await one.locator('.pr p').innerText(), told); assert.equal(await one.locator('a').getAttribute('href'), url);
  assert.equal(await one.locator('button >> text=/^(Move|Cancel)/ >> visible=true').count(), 0, 'nothing is left to move or cancel');
  assert.deepEqual(await texts('.day.sel .chip .w'), ['Should be out', 'Scheduled']); assert.equal(await page.locator('.day.sel .chip[draggable=true]').count(), 1);
  assert.deepEqual((await both.locator('.st').allInnerTexts()).sort(), ['Scheduled', 'Should be out']); await both.locator('button >> text=Move >> visible=true').click(); // for the one at Zernio
  await it(s => { s.posts[2].status = 'posted'; }); assert.deepEqual(await texts('.day.sel .chip .w'), ['Should be out', 'Should be out']); assert(!await both.locator('form').isVisible());
  await it(s => { s.posts[0].detail = 'I could not cancel this.'; }); assert.equal(await one.locator('.pr p').innerText(), 'I could not cancel this.', 'that says more');
  await it(s => { for (const p of s.posts) Object.assign(p, { status: 'posted', unseen: false, detail: null }); }); assert.deepEqual(await texts('#panel .st'), ['Posted', 'Posted', 'Posted']);
""")


def test_only_promises_what_is_true_when_a_post_is_cancelled(pretend):
    tell(pretend, r"""
  await it(s => { const p = s.posts[0]; p.when = noon(1); s.posts.push({ ...p, id: 'p2', platform: 'instagram' }, { ...p, id: 'p3', platform: 'youtube', status: 'posted' }); });
  await at('calendar'); const ask = async sel => { await page.click(sel); const words = await page.innerText('#ask-t'); await page.click('#ask-no'); return words; };
  const all = '#panel [data-acts] .quiet', one = '#panel [aria-label="Cancel only TikTok"]';
  assert.equal(await ask(all), "YouTube keeps this video, so you can't schedule it again. You can always make a new one.");
  assert.match(await ask(one), /^Instagram and YouTube keep this video/);
  const lock = async () => { await page.click('#panel .thumb'); await page.waitForSelector('#ed-lock >> visible=true'); const words = await page.innerText('#ed-lock > span'); await page.click('#ed-back'); await page.waitForSelector('#panel >> visible=true'); return words; };
  assert.match(await lock(), /Already out on YouTube/);
  await it(s => { s.posts[2].status = 'cancelled'; });
  assert.equal(await ask(all), 'The video stays. You can schedule it again.'); assert.match(await ask(one), /^Instagram keeps this video/);
  assert.match(await lock(), /^It's on the calendar\. To change it, cancel its posts first\.$/);
  for (const status of ['unsure', 'processing', 'sending']) { // these are out already, or on their way
    await it(s => { s.posts[0].status = status; s.posts[1].status = 'cancelled'; }); assert.match(await lock(), /^It's on the calendar, so it can't change right now\.$/, status);
    await it(s => { s.posts[1].status = 'scheduled'; }); assert.match(await lock(), /^It's on the calendar, so it can't change right now\.$/, status + ' next to one that can');
  }
""")


def test_a_cancel_that_still_has_to_look_does_not_say_cancelled(pretend):
    tell(pretend, r"""
  await it(s => { s.posts[0].when = noon(1); s.posts[0].status = 'approved'; }); await at('calendar');
  const id = await page.evaluate(() => S.posts[0].id), cancel = async () => { await page.click('#panel [data-acts] .quiet'); await page.click('#ask-yes'); };
  await answer(`/api/posts/${id}/cancel`, 200, { id, status: 'approved', cancelling: true }); await it(s => { s.posts[0].cancelling = true; }, false);
  await cancel(); await page.waitForSelector('text=Stopping. First I check that it is not out already.');
  assert.equal(await page.locator('text=Cancelled').count(), 0); assert.match(await page.innerText('#panel .pr'), /Stopping/);
  assert(!await page.locator('#panel [data-acts]').isVisible(), 'nothing more to press while it looks');
  await answer(`/api/posts/${id}/cancel`, 200, { id, status: 'cancelled', cancelling: false }); await it(s => { s.posts[0].cancelling = false; });
  await cancel(); await page.waitForSelector('text=Cancelled');
""")


def test_dropped_clips_are_told_about_on_every_step(pretend):
    tell(pretend, r"""
  const drop = () => page.evaluate(() => { const d = new DataTransfer(); for (const n of ['a.mp4', 'b.mov']) d.items.add(new File(['x'], n, { type: 'video/mp4' })); document.body.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: d })); });
  let open; await page.route('**/api/clips', async r => { await new Promise(done => { open = done; }); await r.continue(); }); const letGo = async () => { await until(() => open, 'nothing was sent'); const go = open; open = null; go(); };
  const steps = [['song', () => {}], ['beat', () => page.click('#m-songs button')], ['clips', () => it(s => { s.songs[0].confirmed = true; })]];
  for (const [step, get] of steps) {
    await get(); await seen('#m-' + step);
    await answer('/api/clips', 400, { error: 'Those two are broken.' }); await drop(); await page.waitForSelector('text=Adding 2 clips'); await letGo();
    await page.waitForSelector('text=Those two are broken.'); assert(!await page.isVisible('#c-up'));
    await answer('/api/clips', 200, { added: 1, clips: [], problems: [{ name: 'b.mov', why: 'It is empty.' }] }); await drop(); await page.waitForSelector('text=Adding 2 clips'); await letGo();
    await page.waitForSelector('text=1 file left out. b.mov: It is empty.'); assert.equal(await page.innerText('#toast'), '1 clip added, 1 left out');
    assert.equal(await page.locator('.err').count(), 1); assert(!await page.isVisible('#c-up'));
  }

  // it stays until the person has moved on: with the next song, or with the videos
  const gone = async () => { await page.waitForTimeout(100); assert.equal(await page.locator('#make .err').count(), 0); };
  await page.click('#m-bar >> text=Change'); await seen('#m-song'); await gone();
  await drop(); await page.waitForSelector('text=Adding 2 clips'); await letGo(); await page.waitForSelector('text=1 file left out.');
  await page.click('#m-songs button'); await seen('#m-clips'); await seen('text=1 file left out.');
  await answer('/api/batches', 409, { error: 'Not now.' }); await page.click('#go-one'); await page.waitForSelector('text=Not now.'); await seen('text=1 file left out.');
  await answer('/api/batches', 200, { video_ids: ['v0'] }); await page.click('#go-one'); await page.waitForSelector('#review >> visible=true'); await at('make'); await gone();
""")


def test_a_refused_disconnect_says_so_where_you_pressed(pretend):
    tell(pretend, r"""
  await answer('/api/connections/tiktok', 409, { error: '3 posts are still waiting there. Press Connect again to keep them.' });
  for (const width of [390, 1280]) {
    await page.setViewportSize({ width, height: 844 }); await at('connections'); await page.click('#conn-tiktok button:text-is("Disconnect")'); await page.click('#ask-yes');
    const line = page.locator('#conn-tiktok .err'); await line.waitFor(); await it(s => { s.jobs.message = 'News ' + width; });
    const box = await line.boundingBox(); assert.match(await line.innerText(), /3 posts are still waiting/); assert(box.y > 0 && box.y + box.height < 844, 'out of sight at ' + width);
  }
""")


def test_the_times_follow_the_mac_to_another_time_zone(pretend):
    tell(pretend, r"""
  const mac = await page.context().newCDPSession(page), fly = zone => mac.send('Emulation.setTimezoneOverride', { timezoneId: zone });
  const when = noon(1), clock = zone => new Date(when).toLocaleTimeString('en-US', { timeZone: zone, hour: 'numeric', minute: '2-digit' });
  const shows = async (sel, zone) => { const plain = s => s.replace(/\s+/g, ' '), text = plain(await page.innerText(sel)); assert(text.includes(plain(clock(zone))), `${text} should say ${clock(zone)}`); };
  await fly('America/New_York'); await it(s => { s.timezone = 'America/New_York'; s.posts[0].when = when; }, false); await reload();
  await at('calendar'); await shows('#panel', 'America/New_York');
  await page.click('#panel .thumb'); await page.evaluate(() => { window.same = true; });
  await fly('America/Los_Angeles'); await it(s => { s.timezone = 'America/Los_Angeles'; }); await page.waitForTimeout(300);
  assert(await page.evaluate(() => window.same), 'reloaded while a video was open');
  await page.click('#ed-back');
  await page.waitForFunction(() => !window.same && S); await page.waitForTimeout(200);
  await shows('#panel', 'America/Los_Angeles'); await shows('#now', 'America/Los_Angeles');

  // a video that plays goes on, and what was filled in for one video stays
  await page.route('**/api/videos/*/file*', () => {}); await at('review'); await page.click('#r-grid .play'); await seen('#r-grid [data-on] video');
  await page.evaluate(() => { window.same = true; }); const still = async what => { await page.waitForTimeout(300); assert(await page.evaluate(() => window.same), 'reloaded while ' + what); };
  await fly('America/New_York'); await it(s => { s.timezone = 'America/New_York'; }); await still('a video was playing'); await seen('#r-grid [data-on] video'); await shows('#now', 'America/New_York');
  await page.click('#r-grid .foot button'); await page.click('#ed-more'); await page.click('text=Post just this one'); await page.waitForSelector('#p-go >> visible=true');
  await page.selectOption('#tt-privacy', 'SELF_ONLY'); await page.check('#p-seen'); await page.locator('#p-seen').blur(); await page.evaluate(() => refresh()); await still('it was being filled in');
  assert.equal(await page.innerText('#p-title'), '1 video'); assert(await page.isChecked('#p-seen')); assert.equal(await page.inputValue('#tt-privacy'), 'SELF_ONLY');
  await page.evaluate(() => { go('calendar'); }); await page.waitForFunction(() => !window.same && S, null, { timeout: 4000 }); await page.waitForTimeout(200); await shows('#panel', 'America/New_York');
  await page.evaluate(() => { window.same = true; return refresh(); }); await page.waitForTimeout(300); assert(await page.evaluate(() => window.same), 'reloads for ever');
""", engine="chromium")  # only this one can be told that it is somewhere else now


def test_moving_a_video_says_which_post_stayed_behind(pretend):
    """Right after scheduling, one of the places is still being sent. The others moved, and the page only said "Moved": that one went out on the old day."""
    tell(pretend, r"""
  await it(s => { const p = s.posts[0]; Object.assign(p, { when: noon(1), status: 'scheduled', platform: 'youtube' }); s.posts.push({ ...p, id: 'p2', platform: 'tiktok', status: 'sending' }); });
  await at('calendar'); await page.click(`#cal-days [data-day="${key(1)}"] .n`); await answer('/api/posts/p1/move', 200, { id: 'p1' });
  await page.click('#panel [data-acts] >> text=Move'); await page.fill('#panel [type=date]', key(3)); await page.click('#panel >> text=Move it');
  await page.waitForSelector('#panel .err >> text=/^Still sending to TikTok\. You can move that when it is done\. The rest moved to /'); assert.equal(await page.evaluate(() => C.day), key(1), 'the one that is left is on this day');
  assert.deepEqual((await (await fetch(base + 'log')).json()).map(x => x.path), ['/api/posts/p1/move']);
  await answer('/api/posts/p2/move', 200, { id: 'p2' }); await it(s => { s.posts = [{ ...s.posts[1], status: 'scheduled' }]; }); await page.click('#panel >> text=Move it');
  await page.waitForSelector('#toast >> text=/^Moved to /'); assert.equal(await page.evaluate(() => C.day), key(3));
""")


def test_a_post_that_is_being_uploaded_can_be_cancelled_too(pretend):
    """The most urgent one of all. And one place that says no does not keep the others from being taken back."""
    tell(pretend, r"""
  await it(s => { const p = s.posts[0]; Object.assign(p, { when: noon(1), status: 'approved', platform: 'facebook' }); s.posts.push({ ...p, id: 'p2', platform: 'youtube' }, { ...p, id: 'p3', platform: 'tiktok', status: 'sending' }); });
  await at('calendar'); const all = page.locator('#panel [data-acts] .quiet'), move = page.locator('#panel [data-acts] button >> nth=0'), words = async () => page.innerText('#ask-t');
  assert.equal(await all.innerText(), 'Cancel all'); assert(await move.isVisible());
  await page.click('#panel [aria-label="Cancel only TikTok"]'); assert.match(await words(), /keep this video/); await page.click('#ask-no');
  await answer('/api/posts/p2/cancel', 409, { error: 'YouTube did not let me cancel this.' });
  await answer('/api/posts/p3/cancel', 200, { id: 'p3', status: 'sending', cancelling: true });
  await all.click(); assert.equal(await page.innerText('#ask-h'), 'Cancel these 3 posts?'); await page.click('#ask-yes');
  await page.waitForSelector('#panel .err >> text=YouTube did not let me cancel this.');
  assert.deepEqual((await (await fetch(base + 'log')).json()).map(x => x.path), ['/api/posts/p3/cancel', '/api/posts/p2/cancel', '/api/posts/p1/cancel']);
  await it(s => { s.posts = [s.posts[2]]; }); assert.equal(await all.innerText(), 'Cancel'); assert(!await move.isVisible(), 'an upload can not be moved');
  await it(s => { s.posts[0].cancelling = true; }); assert(!await page.locator('#panel [data-acts]').isVisible());
""")


def test_check_again_tells_when_it_is_not_done(pretend):
    """Uploading waiting videos again can take minutes, and until then nothing was checked."""
    tell(pretend, r"""
  const says = async words => { await page.waitForFunction(w => document.getElementById('toast').innerText === w, words); await page.evaluate(() => toast('')); };
  await answer('/api/refresh', 200, { ok: true, done: false });
  await at('calendar'); await page.click('#cal-check'); await says('Still checking. Give it a minute.');
  await page.evaluate(() => { waitingFor = 'instagram'; go('connections'); }); const again = '#conn-instagram [data-again]';
  await page.click(again); await says('Still checking. Give it a minute.'); assert.equal(await page.locator('#conn-instagram .err').count(), 0);
  await answer('/api/refresh', 200, { ok: true, done: true });
  await page.click(again); await page.waitForSelector('text=Instagram is not connected yet. Finish in your browser first.');
  await at('calendar'); await page.click('#cal-check'); await says('Up to date');
""")


def test_moved_posts_stay_on_the_day_that_was_picked(pretend):
    """With "vary the time" the places are some minutes apart. Moved to late in the evening, some landed on the next day."""
    tell(pretend, DAYS + r"""
  await itIs(2027, 0, 4, 9); const on = (d, h, m) => new Date(2027, 0, d, h, m).toISOString();
  await it(s => { const p = s.posts[0]; s.posts = [['tiktok', 0], ['instagram', 20], ['youtube', 50]].map(([platform, m]) => ({ ...p, id: platform, platform, when: on(8, 18, m) })); });
  await at('calendar'); await page.evaluate(() => { C.go('2027-01-08'); paint(); }); await page.click('#panel button:text-is("Move")'); assert.equal(await page.inputValue('#panel [type=time]'), '18:00');
  const moved = async (day, time) => { await page.fill('#panel [type=date]', day); await page.fill('#panel [type=time]', time); await page.click('#panel button:text-is("Move it")'); await page.waitForFunction(() => /^Moved to/.test($('toast').textContent)); const got = []; for (const p of ['tiktok', 'instagram', 'youtube']) got.push((await asked(`/api/posts/${p}/move`)).at(-1).when); return got; };
  assert.deepEqual(await moved('2027-01-12', '23:30'), [on(12, 23, 30), on(12, 23, 50), on(12, 23, 59)]);
""")


def test_try_again_on_an_old_day_goes_to_today(pretend):
    tell(pretend, r"""
  await it(s => { Object.assign(s.posts[0], { status: 'failed', when: noon(-3), detail: 'No internet.' }); }); await at('calendar');
  await page.click('#cal-help button'); await page.click('#panel button:text-is("Try again")'); await until(async () => (await asked('/api/posts/p1/retry')).length, 'it does not try'); await page.waitForTimeout(100); await page.waitForSelector('#panel button:text-is("Try again"):not([aria-busy])');
  assert.equal((await asked('/api/posts/p1/retry')).length, 1); assert.equal(await page.evaluate(() => C.day), key(-3), 'nothing changed');
  await answer('/api/posts/p1/retry', 200, { id: 'p1', status: 'approved', when: noon(0) });
  await page.route('**/api/posts/p1/retry', async r => { await it(s => { Object.assign(s.posts[0], { status: 'approved', when: noon(0) }); }, false); await r.continue(); }); // as in the program: with the press, and not a moment before it
  await page.click('#panel button:text-is("Try again")');
  await page.waitForSelector('text=Sending it now. Watch it here.'); assert.equal(await page.evaluate(() => C.day), key(0));
  assert.match(await page.innerText('#panel'), /Waiting/);
""")


def test_what_is_left_of_a_month_is_not_offered_for_right_now(pretend):
    tell(pretend, r"""
  await it(s => { s.videos.push({ ...s.videos[0], id: 'w0', batch_id: 'b2', created: '2025-01-01T00:00:00Z' }); s.posts.push({ ...s.posts[0], id: 'p2', video_id: 'v1' }); });
  const offers = async words => assert.equal(await page.innerText('#p-go'), words);
  await at('review'); await page.selectOption('#r-batch', 'b2'); await next(); await offers('Post it now'); // made on its own
  await page.click('#p-back'); await page.selectOption('#r-batch', 'b1'); await next(); await offers('Schedule it');
  await page.check('[name=when][value=now]'); await offers('Post it now'); await page.evaluate(() => refresh()); await offers('Post it now');
""")


def test_what_was_missing_is_not_asked_for_any_more(pretend):
    tell(pretend, r"""
  await it(s => { s.connections.tiktok.ok = false; }); await at('review/post');
  await page.click('#p-go'); await page.waitForSelector('text=Connect at least one place first.');
  await it(s => { s.jobs.message = 'News'; }); await seen('#p-sum .err'); // still true
  await it(s => { s.connections.tiktok.ok = true; }); assert.equal(await page.locator('#p-sum .err').count(), 0);
""")


def test_an_empty_time_does_not_come_back(pretend):
    tell(pretend, r"""
  await at('review/post'); await page.fill('#p-time', '19:15'); await page.fill('#p-time', ''); assert.equal(await page.inputValue('#p-time'), '');
  await reload(); assert.equal(await page.inputValue('#p-time'), '18:00');
""")


def test_a_folder_that_is_still_being_read_is_not_empty(pretend):
    tell(pretend, r"""
  await it(s => { s.songs[0].confirmed = true; s.clips = { count: 0, seconds: 0, problems: [], reading: true }; });
  await at('make'); await page.click('#m-songs button'); assert.equal(await page.innerText('#t-folder'), 'Reading your clips');
  await page.click('#go-one'); await page.waitForSelector('text=I am still reading your clips. Try again in a moment.');
  await it(s => { s.clips.reading = false; }); assert.equal(await page.innerText('#t-folder'), 'Empty right now');
  await page.click('#go-one'); await page.waitForSelector('text=Your clips folder is empty.'); assert.deepEqual(await asked('/api/batches'), []);
  await it(s => { s.clips.count = 3; }, false); await page.click('#go-one'); await page.waitForFunction(() => location.hash.startsWith('#review')); assert.equal((await asked('/api/batches')).length, 1, 'clips that came a moment ago do not count'); // put there with the Finder
  await it(s => { s.clips.count = 0; }); await page.goBack(); await page.waitForSelector('#go-one >> visible=true'); await page.click('#go-one'); await page.waitForSelector('text=Your clips folder is empty.');
  const add = async n => { await answer('/api/clips', 200, { added: n, clips: [], problems: [] }); await it(s => { s.clips.count = n; }, false); await page.setInputFiles('#f-clips', { name: 'a.mp4', mimeType: 'video/mp4', buffer: Buffer.from('x') }); await page.waitForSelector(`text=${n} clips added`); };
  await add(0); await seen('text=Your clips folder is empty.');
  await add(10); assert.equal(await page.locator('.err').count(), 0, 'it still said that the folder is empty');

  // dropped into the folder in Finder: the page notices that by itself
  await it(s => { s.clips.count = 0; }); await page.click('#go-one'); await page.waitForSelector('#m-go >> text=Your clips folder is empty.');
  await it(s => { s.jobs.message = 'News'; }); await seen('#m-go .err'); // still true
  await it(s => { s.clips.count = 12; }); assert.equal(await page.innerText('#t-folder'), '12 clips ready'); assert.equal(await page.locator('.err').count(), 0, 'still red after Finder');
""")


def test_clips_can_be_added_without_a_song(pretend):
    """The library grows whenever there is something new to put in, and nothing else has to be decided then."""
    tell(pretend, r"""
  const lib = () => page.innerText('#m-lib-t'), file = { name: 'a.mp4', mimeType: 'video/mp4', buffer: Buffer.from('x') };
  await it(s => { s.clips = { count: 0, seconds: 0, problems: [], reading: false }; }); await at('make'); assert.equal(await page.innerText('#make-h'), 'Drop your song');
  assert.equal(await lib(), 'None yet. Add them any time, without a song.');
  await it(s => { s.clips.reading = true; }); assert.equal(await lib(), 'Reading your clips');
  await it(s => { s.clips.reading = false; }); await answer('/api/clips', 200, { added: 2, clips: [], problems: [] }); await it(s => { s.clips.count = 2; }, false);
  await page.setInputFiles('#f-lib', [file, { ...file, name: 'b.mp4' }]); await page.waitForSelector('text=2 clips added');
  assert.equal((await asked('/api/clips')).length, 1); assert.equal(await lib(), '2 clips ready'); assert.equal(await page.innerText('#make-h'), 'Drop your song', 'it went somewhere else');
  await answer('/api/clips', 200, { added: 0, clips: [], problems: [{ name: 'c.mp4', why: 'It has no picture.' }] }); await page.setInputFiles('#f-lib', { ...file, name: 'c.mp4' });
  await seen('text=1 file left out. c.mp4: It has no picture.'); // what is wrong is told on this step
  await page.setViewportSize({ width: 360, height: 780 }); assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'wider than the phone');
  const b = await page.locator('#m-lib .btn').boundingBox(); assert(b.height >= 44, 'too small for a thumb');
""")


def test_how_far_the_clips_go(pretend):
    """Next to how many there are: for how many videos of this length they have moments that nobody saw yet."""
    tell(pretend, r"""
  await it(s => { s.songs[0].confirmed = true; s.clips = { count: 8, seconds: 96, problems: [], fresh: 95.5, shown: 0 }; });
  await at('make'); await page.click('#m-songs button'); const says = async words => assert.equal(await page.innerText('#t-folder'), words);
  await says('8 clips ready, enough new footage for about 6 videos'); // 15 seconds each
  await page.fill('#m-secs', '45'); await says('8 clips ready, enough new footage for about 2 videos');
  await page.fill('#m-secs', '60'); await says('8 clips ready, enough new footage for about 1 video');
  await page.fill('#m-secs', '15'); await it(s => { s.clips.fresh = 9; s.clips.shown = 86.5; });
  await says('8 clips ready. Not enough new footage for a whole video. Add clips to keep it fresh.');
  await it(s => { s.clips.fresh = 0.4; s.clips.shown = 95.1; }); await says('8 clips ready. Every part was used before. Add clips to keep it fresh.');
  for (const width of [360, 412, 1280]) {
    await page.setViewportSize({ width, height: 800 }); const [wide, box, row] = await page.evaluate(() => [document.documentElement.scrollWidth, ...['#t-folder', '#t-folder'].map((q, i) => { const e = document.querySelector(q), b = (i ? e.closest('label') || e.parentElement : e).getBoundingClientRect(); return [b.left, b.right, b.bottom]; })]);
    assert(wide <= width && box[0] >= row[0] && box[1] <= row[1] + 1 && box[2] <= row[2] + 1, `it does not fit at ${width}: ${[wide, box, row]}`);
  }
  await it(s => { s.clips.fresh = 1; s.clips.shown = 0; s.clips.count = 1; }); await says('1 clip ready'); // one short clip that no video used: nothing was used before
  await it(s => { s.clips.fresh = 9000; s.clips.count = 500; }); await says('500 clips ready'); // for months
  await it(s => { delete s.clips.fresh; delete s.clips.shown; }); await says('500 clips ready');
""")


def test_it_asks_before_it_repeats_anything(pretend):
    """Platforms don't like the same thing twice. So no video shows what is in another one before the person said so."""
    tell(pretend, r"""
  const made = async () => (await asked('/api/batches')).length, box = () => page.innerText('#ask .in'), shut = () => page.waitForSelector('#ask', { state: 'hidden' });
  await answer('/api/batches', 200, { video_ids: ['v1'] }); const make = async () => { await at('make'); await page.click('#m-songs button'); await page.click('#go-one'); };
  await it(s => { s.songs[0].confirmed = true; s.clips = { count: 4, seconds: 60, problems: [], fresh: 9, shown: 50 }; });
  await make(); await page.waitForSelector('#ask[open]');
  assert.match(await box(), /^Not enough new footage\s+This video would show parts of your clips that are in another video already\. Add more clips first to keep every video different\.\s+Go back\s+Make it anyway$/);
  await page.click('#ask-no'); await shut(); assert.equal(await made(), 0, 'it was made all the same');
  await page.click('#go-one'); await page.waitForSelector('#ask[open]'); await page.click('#ask-yes'); await page.waitForSelector('#r-edit'); assert.equal(await made(), 1);
  // Enough for some of them
  await it(s => { s.clips.fresh = 31; }); await at('make'); await page.evaluate(() => { howMany().count = 5; paint(); });
  await page.click('#go-one'); await page.waitForSelector('#ask[open]'); assert.match(await box(), /^New footage for only 2 videos\s+The other 3 would show parts/); await page.click('#ask-no'); await shut();
  await page.evaluate(() => { howMany().count = 2; paint(); }); await page.click('#go-one'); await page.waitForFunction(() => location.hash.startsWith('#review')); assert.equal(await made(), 2, 'there was nothing to ask');
  // The very first video of a small library repeats nothing
  await it(s => { s.clips.fresh = 9; s.clips.shown = 0; }); await at('make'); await page.evaluate(() => { howMany().count = 1; paint(); });
  await page.click('#go-one'); await page.waitForFunction(() => location.hash.startsWith('#review')); assert.equal(await made(), 3);
  // Picked ones count by themselves, however much there is in the others
  await it(s => { s.clips.fresh = 500; s.clips.shown = 50; }); await answer('GET /api/clips', 200, [30, 3].map((fresh, i) => ({ id: 'c' + i, name: `c${i}.mp4`, duration: 30.1, source: 'mine', fresh, shown: 30 - fresh })));
  await at('make'); await page.check('[name=mode][value=pick]'); await page.click('#c-choose'); await page.locator('#pk-grid .sel').nth(1).click(); await page.click('#pk-use');
  await page.click('#go-one'); await page.waitForSelector('#ask[open]'); assert.match(await box(), /^Not enough new footage/); assert.equal(await made(), 3); await page.click('#ask-no'); await shut();
  // One clip in each video: then the clips count, and a short one is enough for a video
  await answer('GET /api/clips', 200, [[8, 0], [8, 0], [34, 0], [2, 28]].map(([fresh, shown], i) => ({ id: 'c' + i, name: `c${i}.mp4`, duration: fresh + shown, source: 'mine', fresh, shown }))); await page.check('[name=mode][value=folder]'); await page.check('[name=one][value="1"]', { force: true });
  await page.evaluate(() => { howMany().count = 5; paint(); }); await page.click('#go-one'); await page.waitForSelector('#ask[open]'); assert.match(await box(), /^New footage for only 4 videos/); await page.click('#ask-no'); await shut();
  await page.evaluate(() => { howMany().count = 4; paint(); }); await page.click('#go-one'); await page.waitForFunction(() => location.hash.startsWith('#review')); assert.equal(await made(), 4);
""")


def test_how_far_the_picked_clips_go(pretend):
    tell(pretend, r"""
  await it(s => { s.songs[0].confirmed = true; s.clips = { count: 6, seconds: 180, problems: [], fresh: 130, shown: 50 }; });
  await answer('GET /api/clips', 200, [30, 30, 0.2].map((fresh, i) => ({ id: 'c' + i, name: `c${i}.mp4`, duration: 30.1, source: 'mine', fresh, shown: 30.1 - fresh })));
  await at('make'); await page.click('#m-songs button'); await page.check('[name=mode][value=pick]'); await page.click('#c-choose'); await page.waitForSelector('#pk-grid .sel');
  const says = async words => assert.equal(await page.innerText('#pk-n'), words), pick = i => page.locator('#pk-grid .sel').nth(i).click();
  await says('None picked yet'); await pick(0); await says('1 picked, enough new footage for about 2 videos');
  await pick(1); await says('2 picked, enough new footage for about 4 videos');
  const fits = async () => { // on a phone the number of videos was cut off
    for (const width of [360, 412, 1280]) {
      await page.setViewportSize({ width, height: 800 }); const [text, dock, button] = await page.evaluate(() => { const p = document.querySelector('#pk-n'), r = document.createRange(); r.selectNodeContents(p); return [r, p.parentElement, document.querySelector('#pk-use')].map(e => { const b = e.getBoundingClientRect(); return [b.left, b.right, b.top, b.bottom]; }); });
      for (const [what, b] of [['the line', text], ['the button', button]]) assert(b[0] >= dock[0] && b[1] <= Math.min(dock[1], width) && b[2] >= dock[2] && b[3] <= Math.min(dock[3], 800), `${what} does not fit at ${width}: ${[b, dock]}`);
    }
  };
  await fits(); await page.click('#pk-none'); await pick(2); await says('1 picked. Every part was used before. Add clips to keep it fresh.'); await fits();
""")


def test_the_whole_song_name_can_be_read(pretend):
    """It goes into every post, so what is wrong with it must not hide behind three dots."""
    tell(pretend, r"""
  const name = 'Night Drive Through The Old City Of Rotterdam_untitled_bounce_from_tuesday_evening_2';
  await it(s => { s.songs[0].title = name; }); await at('make'); await page.click('#m-songs button');
  for (const width of [360, 1280]) {
    await page.setViewportSize({ width, height: 800 }); const b = page.locator('#m-bar b'); assert.equal(await b.innerText(), name);
    assert(await b.evaluate(e => e.scrollWidth <= e.clientWidth && getComputedStyle(e).whiteSpace !== 'nowrap'), 'cut off at ' + width);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'too wide at ' + width);
  }
""")


def test_closing_tells_what_is_left(pretend):
    tell(pretend, r"""
  const left = async () => { await page.click('#foot-quit'); const words = await page.innerText('#ask-t'); await page.click('#ask-no'); return words; };
  assert.equal(await left(), 'Posts marked Scheduled still go out while it is closed.');
  await it(s => { Object.assign(s.posts[0], { status: 'approved', cancelling: true }); });
  assert.equal(await left(), '1 post still has to be taken back. That carries on the next time you open it.');
  await it(s => { for (const id of ['p2', 'p3']) s.posts.push({ ...s.posts[0], id, status: 'sending', cancelling: false }); });
  assert.equal(await left(), '2 posts still have to be handed over. 1 post still has to be taken back. That carries on the next time you open it.');
""")


def test_closing_tells_about_waiting_videos_too(pretend):
    tell(pretend, r"""
  const left = async () => { await page.click('#foot-quit'); const words = await page.innerText('#ask-t'); await page.click('#ask-no'); return words; };
  await it(s => { s.jobs.sending = s.jobs.renewing = 1; });
  assert.equal(await left(), '1 waiting video still has to be uploaded again. That carries on the next time you open it.');
  await it(s => { s.jobs.renewing = 40; s.jobs.sending = 41; s.posts[0].status = 'approved'; });
  assert.equal(await left(), '1 post still has to be handed over. 40 waiting videos still have to be uploaded again. That carries on the next time you open it.');
""")


SONG_WITH_POSTS = r"""
  await it(s => {
    const p = s.posts[0]; s.songs[0].confirmed = true; s.songs.push({ ...s.songs[0], id: 's2', title: 'Another' }); s.videos.push({ ...s.videos[0], id: 'x', song_id: 's2' });
    s.posts = ['scheduled', 'approved', 'posted', 'failed', 'cancelled'].map((status, i) => ({ ...p, id: 'p' + i, status })); s.posts.push({ ...p, id: 'other', video_id: 'x' });
  });
  await at('make'); await page.click('#m-songs button >> nth=0');
"""


def test_deleting_a_song_tells_about_its_posts(pretend):
    """Deleting a video cancels its posts, so everybody thinks that this does too."""
    tell(pretend, SONG_WITH_POSTS + r"""
  const says = async () => { await page.click('#m-bar >> text=Details'); await page.click('#s-del'); const words = await page.innerText('#ask-t'); await page.click('#ask-no'); await page.click('#info [data-close]'); return words; };
  assert.equal(await says(), '"<b>Night</b>" and its cover art leave Mr. Postman. 2 posts of it on the calendar still go out. If you do not want that, cancel them in the Calendar first.');
  await it(s => { s.posts[1].status = 'posted'; });
  assert.match(await says(), /leave Mr\. Postman\. 1 post of it on the calendar still goes out\. If you do not want that, cancel it in the Calendar first\.$/);
  await it(s => { s.posts[0].status = 'posted'; });
  assert.equal(await says(), '"<b>Night</b>" and its cover art leave Mr. Postman.');
""")


def test_new_song_details_do_not_reach_the_calendar(pretend):
    """It said "Saved", and then a month went out without the artist."""
    tell(pretend, SONG_WITH_POSTS + r"""
  const save = async artist => { await answer('/api/songs/s1', 200, { ...await page.evaluate(() => S.songs[0]), artist }); await page.click('#m-bar >> text=Details'); await page.fill('#s-artist', artist); await page.click('#info .hot'); await page.waitForSelector('#info', { state: 'hidden' }); };
  await save('KILO'); await page.waitForSelector('text=Saved for new videos');
  assert.equal(await page.innerText('#ask-t'), '2 posts on the calendar keep the old words. To change them, cancel the posts of a video in the Calendar, save the details again, then schedule that video again.');
  await page.click('#ask-no'); await seen('#make'); await it(s => { s.songs[0].artist = 'KILO'; });
  const quiet = async () => { await page.waitForTimeout(200); assert(!await page.isVisible('#ask')); await seen('#toast'); };
  await save('KILO'); await quiet(); // nothing changed
  await save('KILO 2'); await page.click('#ask-yes'); await page.waitForSelector('#calendar >> visible=true'); await at('make');
  await it(s => { for (const p of s.posts) if (p.id !== 'other') p.status = 'posted'; });
  await save('KILO 3'); await quiet(); // nothing of this song is waiting
""")


def test_the_question_gives_no_reason_that_may_be_untrue(pretend):
    """A lost connection is only one of the ways not to know."""
    tell(pretend, r"""
  await it(s => { s.posts[0].status = 'unsure'; }); await at('calendar');
  assert.match(await page.innerText('#panel .pr'), /Did this post go out\? Look on TikTok, then tell me\./);
""")


def test_there_is_a_way_out_when_it_is_not_there_and_not_wanted(pretend):
    tell(pretend, r"""
  await it(s => { Object.assign(s.posts[0], { status: 'unsure', platform: 'instagram' }); }); await at('calendar');
  for (const width of [360, 1280]) {
    await page.setViewportSize({ width, height: 860 });
    assert.deepEqual(await page.$$eval('#panel .pr .acts button', all => all.map(b => b.innerText)), ['It posted', 'Send again', 'Not there, leave it']);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'too wide at ' + width);
  }
  await page.click('#panel button:text-is("Not there, leave it")'); await until(async () => (await asked('/api/posts/p1/resolve')).length, 'nothing was sent'); await page.waitForTimeout(100);
  assert.deepEqual(await asked('/api/posts/p1/resolve'), [{ posted: false, leave: true }]);
""")


def test_fewer_days_than_videos_leaves_the_rest_in_review(pretend):
    tell(pretend, DAYS + r"""
  await some(7); await at('review'); await next();
  const says = async (n, rest) => {
    assert.equal(await page.innerText('#p-title'), n === 1 ? '1 video' : `${n} videos, one a day`); assert.equal(await page.innerText('#p-go'), `Schedule ${n === 1 ? '1 video' : `${n} videos`}`);
    assert.equal(await page.innerText('#p-seen-t'), n === 1 ? 'I watched this video' : `I watched these ${n} videos`);
    rest ? assert((await facts()).includes(rest), await facts()) : assert.doesNotMatch(await facts(), /in Review/);
  };
  await says(7); await press(key(20)); await says(1, 'The other 6 stay in Review'); await press(key(10)); await press(key(15)); await says(3, 'The other 4 stay in Review');
  assert.deepEqual(await page.$$eval('#p-fan img', all => all.map(i => i.src.match(/m\d/)[0])), ['m0', 'm1', 'm2']);
  for (const n of [0, 1, 2]) await page.fill(`#p-rows [type=date] >> nth=${n}`, ''); await count(/^Pick 7 days\.$/); assert.equal(await page.innerText('#p-title'), 'No day picked yet'); await page.click('#p-go'); await page.waitForSelector('text=Pick a day in the calendar.');
  for (const n of [20, 10, 15]) await press(key(n)); await page.selectOption('#tt-privacy', 'SELF_ONLY'); assert.deepEqual((await send()).times, { m0: key(10) + 'T18:00', m1: key(15) + 'T18:00', m2: key(20) + 'T18:00' });
  await at('review/post'); await says(4); assert.deepEqual(await days(), [1, 2, 3, 4].map(key));
""")


def test_a_press_on_a_day_puts_a_video_there(pretend):
    """The Calendar only showed what was there. Now a day takes a video: one that can be watched, or a new one."""
    tell(pretend, DAYS + r"""
  await itIs(2026, 11, 30, 9); await some(3, s => { s.settings.last_post = { platforms: ['tiktok'], when: 'now', time: '18:00', vary: 15 }; Object.assign(s.videos[2], { status: 'queued', planned: false }); s.posts = [{ ...post(0), when: new Date(2027, 0, 5, 18).toISOString() }]; }); await at('calendar');
  const open = async k => { await page.click('#cal-today'); while (!await page.locator(`#cal-days [data-day="${k}"]`).count()) await page.click('#cal-next'); await page.click(`#cal-days [data-day="${k}"]`); };
  await open('2026-12-29'); assert.equal(await page.innerText('#panel'), 'Tuesday, December 29\n\nNothing scheduled.');
  await open('2027-01-05'); assert.equal(await page.locator('#pn-list > *').count(), 1); assert.equal(await page.innerText('#pn-h'), 'Tuesday, January 5'); assert(await page.isHidden('#pn-none'));
  await open('2027-01-08'); assert.match(await page.innerText('#panel'), /^Friday, January 8\s+Nothing scheduled\.\s+Add a video to this day\s+Make a new one for this day$/); assert.equal(await page.locator('#panel img >> visible=true').count(), 0, 'the ones without a day looked as if they were on this one');
  await page.click('#pn-put'); assert.match(await page.innerText('#pn-add p'), /^2 videos without a day\. Press the one that goes out on Friday, January 8\.$/); assert.deepEqual(await page.$$eval('#pn-pics button', all => all.map(b => b.getAttribute('aria-label'))), ['Post "words 0" on Friday, January 8', 'Post "words 0" on Friday, January 8']);
  await page.click('#pn-pics button >> nth=1'); await page.waitForSelector('#p-go >> visible=true'); assert.equal(await page.innerText('#p-title'), '1 video'); assert.equal(await page.innerText('#p-go'), 'Schedule it', 'the day was picked, so it is not for right now');
  assert.deepEqual(await days(), ['2027-01-08']); await count(/^Fri, Jan 8, as you picked\. Press another day to change it\.$/); assert.equal(await page.innerText('#p-back'), 'Calendar');
  await page.click('#p-back'); await seen('#pn-add'); assert.equal(await page.evaluate(() => C.day), '2027-01-08');
  await page.click('#pn-pics button >> nth=1'); await page.selectOption('#tt-privacy', 'SELF_ONLY'); assert.deepEqual((await send()).times, { m1: '2027-01-08T18:00' }); assert.equal(await page.evaluate(() => C.day), '2027-01-08'); assert.equal(await page.locator('#pn-pics button').count(), 1, 'that one has its day');

  // somewhere else in between: the day is forgotten
  await open('2027-01-20'); assert(await page.isHidden('#pn-pics')); await page.click('#pn-put'); await page.click('#pn-pics button'); await page.waitForSelector('#p-go >> visible=true'); assert.deepEqual(await days(), ['2027-01-20']); await at('make'); await at('review'); await page.evaluate(() => { P.only = ['m0']; go('review/post'); });
  assert.notDeepEqual(await days(), ['2027-01-20']);
""")


def test_a_day_with_no_video_to_choose_from(pretend):
    """It said "Every video has its day already", also to somebody who had none, or whose videos were still being made."""
    tell(pretend, DAYS + r"""
  const says = async () => { await at('calendar'); assert.equal(await page.innerText('#pn-add p'), 'No video is waiting for a day.'); assert.equal(await page.locator('#pn-pics button').count(), 0); assert(await page.isVisible('#pn-make')); };
  await some(2, s => { for (const v of s.videos) Object.assign(v, { status: 'queued', planned: false }); }); await says(); // nothing to watch yet
  await some(2, s => { for (const v of s.videos) Object.assign(v, { status: 'rendering', planned: true }); }); assert.equal(await page.locator('#pn-pics button').count(), 2, 'they have their cuts, so they can get a day');
  await page.click('#pn-put'); await page.click('#pn-pics button >> nth=1'); await page.waitForSelector('#p-go >> visible=true'); assert.equal(await page.innerText('#p-title'), '1 video'); await some(0); await says();
""")


def test_after_the_last_one_of_a_set_review_shows_another_set(pretend):
    """An older video was put on a day from the Calendar. Review then said "Nothing left to do here" about that old set, with new videos waiting."""
    tell(pretend, DAYS + r"""
  const now = new Date(); await itIs(now.getFullYear(), now.getMonth(), now.getDate(), 9); // late in the evening there is no time left today
  await some(2, s => { s.videos.push({ ...s.videos[0], id: 'old', batch_id: 'b0', created: '2025-01-01T00:00:00Z' }); }); await at('calendar');
  await page.click('#pn-put'); await page.click('#pn-pics button >> nth=2'); await page.selectOption('#tt-privacy', 'SELF_ONLY'); assert.deepEqual((await send()).video_ids, ['old']);
  await page.click('nav.main [data-v=review]'); await seen('#r-grid .vid'); assert.equal(await page.inputValue('#r-batch'), 'b1'); assert.match(await page.innerText('#r-count'), /^2 ready/);
""")


def test_a_new_video_for_a_day(pretend):
    """The day comes along from the Calendar over Make and the editor to "Where and when", and nowhere else."""
    tell(pretend, DAYS + r"""
  await itIs(2026, 11, 30, 9); await it(s => { s.videos = s.videos.slice(0, 1); s.posts = [{ ...post(0), video_id: 'v0' }]; s.songs[0].confirmed = true; }); await at('make'); await page.click('#m-songs button'); await page.fill('#m-num', '7');
  const from = async () => { await at('calendar'); await page.evaluate(() => { C.go('2027-01-08'); paint(); }); await page.click('#pn-make'); await page.waitForSelector('#go-one >> visible=true'); }, made = () => page.evaluate(() => S.videos.at(-1).id);
  await from(); assert.equal(await page.innerText('#m-for span'), 'This one is for Friday, January 8.'); await seen('text=/^Make 1 video/');
  await page.click('text=Any day is fine'); assert(!await page.isVisible('#m-for')); await seen('text=/^Make 7 videos/');
  await from(); await at('review'); await at('make'); assert(!await page.isVisible('#m-for'), 'it stayed after a look somewhere else');

  await from(); await page.click('#go-one'); await page.waitForFunction(() => location.hash === '#review/edit/n0'); await it(s => { s.videos.at(-1).status = 'ready'; }); assert.equal((await asked('/api/batches'))[0].count, 1);
  await page.click('text=Next: where and when'); await page.waitForSelector('#p-go >> visible=true'); assert.deepEqual(await days(), ['2027-01-08']); assert.equal(await page.innerText('#p-go'), 'Schedule it'); assert.equal(await page.innerText('#p-back'), 'Videos');
  await page.selectOption('#tt-privacy', 'SELF_ONLY'); assert.deepEqual((await send()).times, { n0: '2027-01-08T18:00' });
  await at('make'); await seen('text=/^Make 7 videos/'); assert(!await page.isVisible('#m-for'));

  // two for that day: the second one goes on the day after it
  await it(s => { s.videos = [0, 1].map(i => ({ ...s.videos[0], id: 'm' + i, batch_id: 'b5' })); s.posts = []; }); await page.evaluate(() => { P.wish = { day: '2027-01-08', ids: ['m0', 'm1'], count: 2 }; go('review/post'); });
  assert.deepEqual(await days(), ['2027-01-08', '2027-01-09']); await count(/^Fri, Jan 8, as you picked, and free days for the rest\. Press other days if you like\.$/);
""")


def test_what_goes_on_without_a_login_is_told_before_it_is_thrown_away(pretend):
    tell(pretend, r"""
  await it(s => {
    s.settings.routes.youtube = 'direct'; Object.assign(s.connections.youtube, { route: 'direct', ok: false, name: 'Nova', detail: 'YouTube signed you out.' });
    s.posts = [1, 2].map(n => ({ ...s.posts[0], id: 'y' + n, video_id: 'v' + n, platform: 'youtube', route: 'direct', when: noon(n) }));
  });
  await at('connections'); const says = async p => { await page.click(`#conn-${p} button:text-is("Disconnect")`); const words = await page.innerText('#ask-t'); await page.click('#ask-no'); return words; };
  assert.equal(await says('youtube'), '2 posts are already at YouTube and still go out. To stop them, press Connect again first, then cancel them in the Calendar.');
  await it(s => { s.posts.pop(); });
  assert.equal(await says('youtube'), '1 post is already at YouTube and still goes out. To stop it, press Connect again first, then cancel it in the Calendar.');
  assert.equal(await says('tiktok'), 'Mr. Postman stops posting there until you connect it again.');
""")


def test_what_was_cancelled_does_not_look_alive(pretend):
    tell(pretend, r"""
  const at2 = h => { const d = new Date(noon(1)); d.setHours(h); return d.toISOString(); }, url = 'https://platform.example/1';
  await it(s => { const p = s.posts[0]; s.posts = [
    { ...p, id: 'a', status: 'cancelled', when: at2(9), created: at2(1), url }, { ...p, id: 'b', when: at2(18), created: at2(2) },
    { ...p, id: 'c', platform: 'instagram', status: 'cancelled', when: at2(8), created: at2(1), url }]; });
  await at('calendar'); const text = sel => page.innerText(sel);
  assert.match(await text('.day.sel .chip b'), /^6:00/, 'the time of the post that is still there');
  assert.equal(await page.locator('#panel .pr').count(), 2, 'not the one that was approved anew');
  assert.equal(await page.locator('#panel a[href^="https://platform"]').count(), 0, 'a link to what is not there');
  assert.equal(await page.locator('#panel .mark').count(), 0);
  await it(s => { Object.assign(s.posts[1], { status: 'posted', url }); });
  assert.equal(await page.locator('#panel .mark').count(), 1, 'everything that was meant to go out is out');
  assert.equal(await page.locator('#panel a[href^="https://platform"]').count(), 1);
""")


def test_what_is_typed_saves_itself_and_says_so(pretend):
    """There is no Save button that can seem to do nothing: the word next to Undo tells what is going on."""
    tell(pretend, r"""
  await page.evaluate(() => editor.open('v0')); await page.waitForFunction(() => editor.d?.view); await page.click('#ed-bar [data-tool=caption]');
  const says = words => page.waitForFunction(w => $('ed-saved').textContent === w, words); await says('');
  await page.fill('#ed-cap', 'typed by me'); await says('Saving'); await says('Saved');
  const [sent] = await asked('/api/videos/v0'); assert.equal(sent.captions.all.caption, 'typed by me'); assert.equal(sent.same, true);

  // a message that comes and goes covers nothing of the editor
  await page.evaluate(() => toast('Hello')); await seen('#toast >> text=Hello');
  assert.deepEqual(await page.evaluate(() => { const t = $('toast').getBoundingClientRect(); return all('#r-edit button, #r-edit input, #r-edit textarea, #ed-video, #ed-saved, #ed-say').filter(el => { const r = el.getBoundingClientRect(); return r.width && r.left < t.right && r.right > t.left && r.top < t.bottom && r.bottom > t.top; }).map(el => el.id || el.outerHTML.slice(0, 80)); }), [], 'the message lies on it');

  await answer('/api/videos/v0', 500, { error: 'The disk is full. Make some room, then type it again.' });
  await page.fill('#ed-cap', 'typed by me again'); await page.waitForSelector('#ed-caption .err'); await says('Not saved yet'); await seen('text=The disk is full.');
  assert.equal(await page.inputValue('#ed-cap'), 'typed by me again', 'what was typed is gone');
""")


def test_the_song_name_is_asked_before_it_is_used(pretend):
    tell(pretend, r"""
  await at('make'); await page.click('#m-songs button'); await page.waitForFunction(() => beat.sound);
  assert.equal(await page.inputValue('#b-title'), '<b>Night</b>');
  await page.fill('#b-title', ' '); await page.click('#b-yes'); await page.waitForSelector('#m-beat .err');
  assert.match(await page.innerText('#m-beat .err'), /name of the song/); assert.deepEqual(await asked('/api/songs/s1/beat'), []);
  await page.fill('#b-title', 'Night'); await page.click('#b-yes'); await until(async () => (await asked('/api/songs/s1/beat')).length, 'the beat is not kept'); await page.waitForTimeout(200);
  assert.deepEqual(await asked('/api/songs/s1'), [{ title: 'Night', artist: 'Someone' }]);
  assert.deepEqual(await asked('/api/songs/s1/beat'), [{ confirm: true }]);
""")


# ---------------------------------------------------------------- the editor

SIZE = (180, 320)
CLIPS = [f"c{i}" for i in range(6)]
WAYS = ["cut", "zoom", "flash", "glitch", "shake", "whip", "fade"]
GRADES = {"none": "None", "punch": "Punchy", "warm": "Warm", "cold": "Cold", "mono": "Black & white", "gritty": "Gritty",
          "vhs": "VHS", "night": "Night", "red": "Red", "faded": "Faded"}
PARTS = [(8, 1, ""), (4, 2, ""), (4, 4, "Build-up"), (8, 3, "Drop"), (4, 2, ""), (999, 3, "")]  # beats, level, name


@lru_cache
def footage(clip: str) -> np.ndarray:
    """A picture for a clip: a night sky in its own colour with a few lights, wide enough to slide past."""
    n = CLIPS.index(clip) if clip in CLIPS else 0
    draw, (w, h) = np.random.default_rng(n), SIZE
    y, x = np.mgrid[0:h, 0:w * 2] / h
    base = np.array([[70, 30, 120], [15, 80, 130], [140, 50, 30], [20, 100, 70], [110, 20, 70], [40, 45, 60]][n])
    out = base * (0.25 + 0.75 * y[..., None])
    for _ in range(26):
        cx, cy, r = draw.random() * 1.1, draw.random(), draw.uniform(0.01, 0.09)
        out += draw.uniform(60, 220, 3) * np.clip(1 - np.hypot(x - cx, y - cy) / r, 0, 1)[..., None] ** 0.6
    if clip == "artwork":
        return np.tile(np.asarray(artwork(w)).repeat(2, 0)[:h], (1, 2, 1))
    return out.clip(0, 255).astype(np.uint8)


def jpg(pixels: np.ndarray) -> bytes:
    out = io.BytesIO()
    Image.fromarray(pixels).save(out, "JPEG")
    return out.getvalue()


def png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


@lru_cache
def artwork(side: int) -> Image.Image:
    """The cover of the pretend song: a red moon over a dark road."""
    y, x = np.mgrid[0:side, 0:side] / side
    moon = np.clip((0.3 - np.hypot(x - 0.5, y - 0.42)) * 40, 0, 1)[..., None]
    out = np.stack([25 + 40 * y, 20 + 10 * y, 60 + 50 * y], -1) * (1 - moon) + np.array([235, 70, 50]) * moon
    out[(y > 0.72) & (abs(x - 0.5) < (y - 0.6) * 0.8)] = (12, 12, 20)
    return Image.fromarray(out.astype(np.uint8))


@lru_cache(maxsize=400)
def text_png(text: str, style: str, color: str | None, size: float, k: float) -> Image.Image:
    """A text cut out, like the program draws it: near enough to see every style, colour and line."""
    if not text.strip():
        return Image.new("RGBA", (1, 1))
    name, high = {"black_box": ("Poppins-ExtraBoldItalic", 76), "white_box": ("ArchivoBlack-Regular", 72),
                  "big_center": ("Anton-Regular", 250)}.get(style, ("ArchivoBlack-Regular", 96))
    unit = size * k
    font = ImageFont.truetype(str(ROOT / f"postman/fonts/{name}.ttf"), max(6, round(high * unit)))
    lines = []
    for line in (text.upper() if style == "big_center" else text).split("\n"):
        words = line.split(" ")
        while words:  # as many words as fit on a line
            n = next((n for n in range(len(words), 1, -1) if font.getlength(" ".join(words[:n])) <= 760 * unit), 1)
            lines.append(" ".join(words[:n]))
            words = words[n:]
    step, pad = round(high * 1.3 * unit), round(26 * unit)
    wide = round(max(font.getlength(line) for line in lines)) + 2 * pad
    out = Image.new("RGBA", (wide, step * len(lines) + pad))
    pen, box = ImageDraw.Draw(out), style.endswith("_box")
    paint = color or {"white_box": "#ffffff", "black_box": "#101014", "neon": "#ff4fa3"}.get(style, "#ffffff")
    light = sum(ImageColor.getrgb(paint)[:3]) > 380
    for i, line in enumerate(lines):
        middle, y = wide / 2, pad / 2 + (i + 0.5) * step
        half = font.getlength(line) / 2
        if box:
            pen.rounded_rectangle((middle - half - pad, y - step / 2, middle + half + pad, y + step / 2 + 1), pad * 0.7, paint)
        pen.text((middle, y), line, font=font, anchor="mm", fill=("#101014" if light else "#ffffff") if box else paint,
                 stroke_width=0 if box else round((9 if style == "outline" else 4) * unit),
                 stroke_fill={"neon": "#7a1f55", "plain": "#00000088"}.get(style, "#101014"))
    return out


@lru_cache(maxsize=100)
def art_png(layout: str, size: float, k: float) -> Image.Image:
    """The artwork of a layout with the room for its shadow around it, like the program draws it."""
    side, border, tilt = {"corner": (250, 0, 0), "center": (700, 0, 0), "endcard": (780, 0, 0), "poster": (560, 22, 4)}[layout]
    unit = size * k
    piece = artwork(max(2, round(side * unit))).convert("RGBA")
    piece = ImageOps.expand(piece, round(border * unit), "#fcfcfa").rotate(tilt, Image.BICUBIC, expand=True)
    out = Image.new("RGBA", [n + 2 * round(40 * unit) for n in piece.size])
    out.paste((0, 0, 0, 150), (0, 0) + out.size, ImageOps.expand(piece.getchannel("A"), round(40 * unit)).filter(ImageFilter.GaussianBlur(14 * unit)))
    out.alpha_composite(piece, (round(40 * unit),) * 2)
    return out


def placed(thing: dict, art: dict | None = None) -> dict:
    """Where a thing stands and how big it is, as shares of the picture. art: where the artwork is, for the words around it."""
    if "layout" in thing:
        w, h = 0, 0
        if thing["layout"] != "none":
            w, h = (n / 0.5 - 80 for n in art_png(thing["layout"], 1.0, 0.5).size)
        x, y = 0.5, {"corner": 1235, "poster": 1010}.get(thing["layout"], 980) / 1920
    else:
        w, h = (n / 0.5 for n in text_png(thing["text"], thing["style"], thing["color"], 1.0, 0.5).size)
        x, y = (0.5, 0.5) if thing["style"] == "big_center" else (490 / 1080, (230 + h / 2) / 1920)
        if thing["pos"] in layers.ENDING:
            w, h = w * .3, h * .3  # the program's own are lower too: one line
            side = -1 if thing["pos"] == "above" else 1
            x, y = (art["x"], art["y"] + side * (art["h"] + h * thing["size"] / 1920) / 2) if art and art["h"] else (0.5, 0.5 + side * 0.25)
    there = {"free": y, "half": h * thing["size"] / 3840, "rise": art["h"] / art["size"] / 2 if art else 0} if thing.get("pos") in layers.ENDING else {}
    return {"x": x if thing["x"] is None else thing["x"], "y": y if thing["y"] is None else thing["y"], **there,
            "w": round(w * thing["size"] / 1080, 4), "h": round(h * thing["size"] / 1920, 4)}


def graded(seen: np.ndarray, grade: str, amount: float) -> np.ndarray:
    grey, flat = seen.mean(2, keepdims=True).repeat(3, 2), seen.astype(np.float32)
    new = {"punch": (flat - 90) * 1.5 + 90, "warm": flat * [1.2, 1, 0.7], "cold": flat * [0.7, 1, 1.3], "mono": grey,
           "gritty": (grey - 80) * 2.2 + 90, "vhs": np.roll(flat, 4, 1) * [1, 0, 0] + flat * [0, 1, 0] + np.roll(flat, -4, 1) * [0, 0, 1.1],
           "night": grey * [0.25, 0.4, 0.95], "red": grey * [1.5, 0.15, 0.15], "faded": flat * 0.6 + 70}.get(grade, flat)
    return (flat + (new - flat) * amount).clip(0, 255).astype(np.uint8)


def picture_at(view: dict, frame: int) -> np.ndarray:
    """One moment. A film has no texts and no artwork in its view, so there is nothing on top."""
    part = next(s for s in reversed(view["segments"]) if s["at"] <= frame)
    slide = round(part["src_start"] * 12 + (frame - part["at"]) / 2) % SIZE[0]
    seen = Image.fromarray(graded(footage(part["clip_id"])[:, slide:slide + SIZE[0]], view["grade"], view["amount"]))
    for t in [view.get("art"), *view.get("texts", [])]:
        if t and t.get("layout") != "none" and t["at"] <= frame < t["at"] + t["frames"]:
            k = SIZE[0] / 1080
            top = art_png(t["layout"], t["size"], k) if "layout" in t else text_png(t["text"], t["style"], t["color"], t["size"], k)
            top = top.rotate(-t["turn"], Image.BICUBIC, expand=True)
            seen.paste(top, (round(t["x"] * SIZE[0] - top.width / 2), round(t["y"] * SIZE[1] - top.height / 2)), top)
    return np.asarray(seen)


@lru_cache(maxsize=40)
def movie(told: str) -> bytes:
    """A real little video of such a plan, with a tick on every beat. 10 pictures a second are enough here."""
    view = json.loads(told)
    frames = b"".join(picture_at(view, f).tobytes() for f in range(0, view["frames"], 3))
    with tempfile.TemporaryDirectory() as folder:
        out, sound = Path(folder) / "it.mp4", Path(folder) / "it.wav"
        sound.write_bytes(tune())
        subprocess.run([ff.exe(), "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % SIZE, "-r", "10",
                        "-i", "-", "-ss", str(FIRST), "-i", str(sound), "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt",
                        "yuv420p", "-r", "30", "-g", "15", "-c:a", "aac", "-t", str(view["frames"] / 30), "-movflags", "+faststart",
                        str(out)], input=frames, check=True, timeout=60)
        return out.read_bytes()


class Studio:
    """The part of the pretend server that knows videos: EditView, drafts with undo, films, texts, artwork, covers, sharing.

    A film is ready at the second look. So is a video that is made again, or after as many looks as state["slow"] says.
    While state["hold"] is set nothing gets ready, so a test can look at "Updating" for as long as it needs."""

    def __init__(self, box):
        self.box, self.drafts, self.saved, self.made, self.films, self.again, self.number = box, {}, {}, {}, {}, {}, 0
        self.camera = threading.Lock()  # a browser asks for the same file more than once at a time

    def work(self):
        """The page looks how far it is: that is the clock here."""
        hold = self.box["state"].get("hold", False)
        for video in self.box["state"]["videos"]:
            left = self.again.pop(video["id"], None) if video["status"] in ("queued", "rendering") else None
            if left == 0 and not hold:
                self.made.pop(video["id"], None)  # the new file is in its place
            if left is not None:
                video.update({"status": "rendering", "progress": 0.5} if left > 0 or hold else {"status": "ready", "progress": 1})
            if left or hold and left is not None:
                self.again[video["id"]] = left - (not hold)
        self.box["state"]["jobs"]["queued"] = len(self.again)

    def make(self, video):
        video.update(status="queued", rev=video["rev"] + 1, progress=0)
        self.again[video["id"]] = self.box["state"].get("slow", 1)
        self.box["state"]["jobs"]["queued"] = len(self.again)

    # ---- a plan

    def video(self, video):
        return next((v for v in self.box["state"]["videos"] if v["id"] == video), None)

    def song(self, video):
        return next(s for s in self.box["state"]["songs"] if s["id"] == video["song_id"])

    @staticmethod
    def parts(plan):
        """Where each part of the speed is, in frames."""
        out, beat, whole = [], 0, plan["frames"] / 30 / BEAT
        for part in plan["sections"]:
            if beat < whole - 0.1:
                at, end = (min(plan["frames"], round(b * BEAT * 30)) for b in (beat, beat + part["beats"]))
                out.append({**part, "at": at, "frames": end - at, "beats": min(part["beats"], math.ceil(whole) - beat)})
            beat += part["beats"]
        out[-1]["frames"] = plan["frames"] - out[-1]["at"]
        return out

    def cuts(self, plan, old=()):
        """Even cuts for every part, at its speed. The parts that are in `old` too keep the pictures they have."""
        same, out = [(p["at"], p["frames"], p["level"]) for p in old], []
        for part in self.parts(plan):
            end = part["at"] + part["frames"]
            if (part["at"], part["frames"], part["level"]) in same:
                out += [s for s in plan["segments"] if part["at"] <= s["at"] < end]
                continue
            beats, at = [8, 4, 2, 1, 0.5][part["level"]], part["at"]
            first = at
            while end - at > 3:
                k = len([s for s in out if s["at"] >= first]) + 1
                stop = min(end, round(first + k * beats * BEAT * 30))
                i, ways = len(out), [w for w in plan["transitions"] if w != "cut"]
                out.append({"at": at, "frames": stop - at, "beats": beats, "clip_id": CLIPS[(i * 5 + plan["seed"]) % 6],
                            "src_start": round(i * 0.7 % 5, 2), "clip_seconds": 9.0,
                            "into": ways[i // 3 % len(ways)] if i and i % 3 == 0 and ways else "cut"})
                at = stop
        plan["segments"] = out

    def plan(self, video):
        """What the program would have made: slow, faster, a build-up, the drop, a breath, fast again."""
        plan = {"n": 0, "seed": 0, "start_bar": 0, "seconds": 15.0, "frames": 450, "flow": "build", "pace": "auto", "grade": "none",
                "amount": 1.0, "transitions": list(WAYS), "segments": [], "art": {**layers.ART, **(self.box["state"].get("over") or {})},
                "drop_bar": 4, "fade": dict(layers.FADE),
                "texts": [{**layers.TEXT, "id": "hook", "text": video["hook"]}],
                "sections": [{"beats": b, "level": level, "auto": level, "own": False, "name": name} for b, level, name in PARTS]}
        plan["start_bar"] = self.box["state"].get("begin", 0)  # so many bars into the song. The drop comes four bars later
        plan["drop_bar"] += plan["start_bar"]
        self.cuts(plan)
        return plan

    def now(self, video):
        """The plan that counts: the draft when there is one."""
        if video["id"] not in self.saved:
            self.saved[video["id"]] = self.plan(video)
        self.saved[video["id"]]["texts"][0]["text"] = video["hook"]
        return (self.drafts.get(video["id"]) or [self.saved[video["id"]]])[-1]

    @staticmethod
    def drop(plan):
        at = round(4 * (plan["drop_bar"] - plan["start_bar"]) * BEAT * 30)
        return at if 0 < at < plan["frames"] else None

    def seen(self, video, plan):
        """A plan with everything the page needs to know, as GET edit answers it."""
        a, drop, steps = self.song(video)["analysis"], self.drop(plan), self.drafts.get(video["id"]) or [plan]

        def when(thing, art=None):
            first, end = layers.span(thing, plan["frames"], drop, art and art["at"])
            pieces = {"type": len(thing.get("text", "").replace(" ", "")), "words": len(thing.get("text", "").split())}.get(thing.get("anim"))
            return {**thing, **placed(thing, art), "moved": thing["x"] is not None or thing["y"] is not None, "at": first, "frames": end - first,
                    **({} if pieces is None else {"steps": [[0, 1, 0, round((i + 1) / pieces, 4)] for i in range(pieces)]})}

        art = when(plan["art"]) if self.song(video)["has_cover"] else None
        if art:
            art["soft"] = layers.softens(art)
        view = {k: plan[k] for k in ("n", "start_bar", "seconds", "frames", "flow", "pace", "grade", "amount", "transitions", "segments", "fade")}
        view |= {"one": plan["flow"] == "one", "slide": [1 - (drop or 0) // round(4 * BEAT * 30), min(plan["start_bar"], (plan["frames"] - (drop or 0)) // round(4 * BEAT * 30) - 1)] if drop else [0, 0]}
        view |= {"start": a["first_downbeat"] + plan["start_bar"] * 4 * BEAT, "changed": len(steps) > 1, "can_undo": len(steps) > 1, "most_seconds": min(60, int(a["duration"] - a["first_downbeat"])),
                 "beats": plan["frames"] / 30 / BEAT, "last_start_bar": max(0, int((a["duration"] - a["first_downbeat"] - plan["seconds"]) / BEAT / 4)),
                 "fps": 30, "bpm": 174, "beat": BEAT, "drop_frame": drop, "has_art": bool(art), "sections": self.parts(plan),
                 "flows": {"build": "Build, then the drop", "straight": "Straight in", "answer": "Two clips, back and forth"},
                 "texts": [when(t, art) for t in plan["texts"]], "art": art, "grades": [[k, v] for k, v in GRADES.items()], "soft": {"blur": 0.034, "dark": 0.42}}
        key = self.key(view)
        ready = self.films.get(key, 1) <= 0
        if view["one"]:
            view["flows"]["one"] = "One clip"
        view["film"] = {"key": key, "state": "ready" if ready else "making", "progress": 1 if ready else 0.3, "error": None}
        return view

    def edit(self, video, change):
        steps = self.drafts.setdefault(video["id"], [self.now(video)])
        if change.get("undo"):
            if len(steps) > 1:
                steps.pop()
        else:
            new = json.loads(json.dumps(steps[-1]))
            self.apply(video, new, change)
            steps.append(new)
            self.number += 1
            new["n"] = self.number
        video["unsaved"] = len(steps) > 1
        return self.seen(video, steps[-1])

    def slide(self, plan, by):
        """The drop comes so many bars later, and everything with it. New pictures are only where nothing would be."""
        far, frames, new = round(4 * by * BEAT * 30), plan["frames"], {"beats": 4, "clip_id": CLIPS[(plan["seed"] + 3) % 6], "src_start": 4.0, "clip_seconds": 9.0, "into": "cut"}
        plan["start_bar"] -= by
        for thing in (plan["art"], *plan["texts"]):
            thing.update({k: min(max(0, thing[k] + far), frames - 45) for k in ("from", "to") if type(thing[k]) is int})
        there = [{**s, "at": max(0, s["at"] + far), "frames": min(frames, s["at"] + far + s["frames"]) - max(0, s["at"] + far)} for s in plan["segments"]]
        empty = {**new, "at": 0, "frames": far} if by > 0 else {**new, "at": frames + far, "frames": -far}
        plan["segments"] = sorted([*(s for s in there if s["frames"] > 0), empty], key=lambda s: s["at"])
        plan["sections"][0]["beats"] += 4 * by
        while plan["sections"][0]["beats"] <= 0:
            plan["sections"][1]["beats"] += plan["sections"].pop(0)["beats"]

    def apply(self, video, plan, change):
        old = self.parts(plan)
        if "slide" in change:
            return self.slide(plan, change["slide"])
        plan["fade"].update(change.get("fade") or {})
        for place, text in (change.get("ending") or {}).items():
            its = next((t for t in plan["texts"] if t["pos"] == place), None)
            if not its:
                self.number += 1
                its = {**layers.TEXT, "id": f"t{self.number}", "style": "big_center", "pos": place, "from": "art"}
                plan["texts"].append(its)
            its["text"] = text
        if "text" in change:
            mine = next((t for t in plan["texts"] if t["id"] == change["text"]), None)
            if change["text"] == "new":
                mine = {**layers.TEXT, "id": f"t{self.number + 1}", "text": ""}
                plan["texts"].append(mine)
            if change["set"]:
                mine.update(layers.changed(mine, change["set"]))
            elif mine["id"] == "hook":
                mine["text"] = ""
            else:
                plan["texts"].remove(mine)
        if "art" in change:
            plan["art"] = layers.changed(plan["art"], change["art"])
            if "mixed" in change["art"]:
                for i, s in enumerate(plan["segments"][5::6]):
                    s["clip_id"] = "artwork" if change["art"]["mixed"] else CLIPS[i % 6]
        if "section" in change:
            part = plan["sections"][change["section"]]
            part["own"] = change["level"] is not None
            part["level"] = part["auto"] if change["level"] is None else change["level"]
        if change.get("sections") == "auto":
            plan["sections"] = self.plan(video)["sections"]
        elif "sections" in change:
            beat, new = 0, []
            for part in change["sections"]:
                there = next(p for p in reversed(old) if p["at"] <= round(beat * BEAT * 30) + 1)
                new.append({"beats": part["beats"], "level": there["auto"] if part["level"] is None else part["level"], "auto": there["auto"],
                            "own": part["level"] is not None, "name": "Drop" if beat == 16 else "Build-up" if beat + part["beats"] == 16 else ""})
                beat += part["beats"]
            plan["sections"] = new
        if "segment" in change:
            part = plan["segments"][change["segment"]]
            if "clip" in change:
                part["clip_id"] = CLIPS[(CLIPS.index(part["clip_id"]) + 1) % 6]
            part.update({k: change[k] for k in ("clip_id", "src_start", "into") if k in change})
        plan.update({k: change[k] for k in ("grade", "amount", "pace", "transitions", "start_bar", "seconds") if k in change})
        plan["frames"] = round(plan["seconds"] * 30)
        if "seconds" in change:  # it starts earlier when the song would be over before the video
            plan["start_bar"] = min(plan["start_bar"], self.seen(video, plan)["last_start_bar"])
        if "flow" in change:
            names = ["build", "straight", "answer"]
            plan["flow"] = names[(names.index(plan["flow"]) + 1) % 3 if plan["flow"] in names else 0] if change["flow"] == "other" else change["flow"]
        if plan["flow"] == "one":  # one clip from start to end
            its = change.get("clip_id") or plan["segments"][0]["clip_id"]
            its = CLIPS[(CLIPS.index(its) + 1) % 6] if "clips" in change or "clip" in change else its
            plan["segments"] = [{"at": 0, "frames": plan["frames"], "beats": plan["frames"] / 30 / BEAT, "clip_id": its, "src_start": change.get("src_start", 0), "clip_seconds": 9.0, "into": "cut"}]
            return
        if {"flow", "clips", "pace", "transitions", "start_bar"} & set(change):
            plan["seed"] += "clips" in change
            shift, plan["sections"] = {"calm": -1, "auto": 0, "hard": 1}[plan["pace"]] + ["build", "straight", "answer"].index(plan["flow"]) * 2, self.plan(video)["sections"]
            for part in plan["sections"]:
                part["level"] = part["auto"] = (part["level"] + shift) % 5
            old = []
        self.cuts(plan, old)

    # ---- the addresses

    @staticmethod
    def told(view, *top):
        """Only what can be seen, so the same picture is made once."""
        return json.dumps({k: view[k] for k in ("segments", "grade", "amount", "frames", *top)})

    def key(self, view):  # another start in the song is another film, also when it looks the same
        return hashlib.sha1(self.told(view, "start_bar").encode()).hexdigest()[:12]

    def file(self, web, told):
        """Like the real one, which lets a browser jump inside a video."""
        with self.camera:
            data = movie(told)
        asked = re.match(r"bytes=(\d+)-(\d*)", web.headers.get("Range") or "")
        first, last = (int(asked[1]), min(int(asked[2] or len(data)), len(data) - 1)) if asked else (0, len(data) - 1)
        if first > last:
            web.answer(b"", 416)
            return True
        web.send_response(206 if asked else 200)
        if asked:
            web.send_header("Content-Range", f"bytes {first}-{last}/{len(data)}")
        web.send_header("Accept-Ranges", "bytes")
        web.send_header("Content-Type", "video/mp4")
        web.send_header("Content-Length", str(last + 1 - first))
        web.end_headers()
        try:
            web.wfile.write(data[first:last + 1])
        except ConnectionError as e:  # the page changed its mind
            print("not sent:", web.path, asked and asked[0], e)
        return True

    def show(self, web, path):
        place, asked = path.split("/")[2:], {k: v[0] for k, v in parse_qs(urlsplit(web.path).query).items()}
        if path == "/api/clips":
            web.answer([{"id": c, "name": f"{c}.mp4", "duration": 9, "source": "mine"} for c in CLIPS])
            return True
        if path == "/api/text.png":
            image = text_png(asked["text"] if asked.get("text") else "", asked["style"], asked.get("color"), float(asked["size"]), float(asked["k"]))
            web.answer(png(image), kind="image/png")
            return True
        if place[:1] == ["songs"] and place[2:] in (["cover"], ["art.png"]) and self.song({"song_id": place[1]})["has_cover"]:
            image = artwork(300) if place[2] == "cover" else art_png(asked["layout"], float(asked["size"]), float(asked["k"]))
            web.answer(png(image), kind="image/png")
            return True
        if place[:1] == ["clips"] and place[1] in CLIPS:
            if place[2] == "thumb":
                web.answer(jpg(footage(place[1])[:, :SIZE[0]]), kind="image/jpeg")
                return True
            still = {"at": 0, "frames": 60, "clip_id": place[1], "src_start": 0}
            return self.file(web, self.told({"segments": [still], "grade": "none", "amount": 1, "frames": 60}))
        video = self.video(place[1]) if place[:1] == ["videos"] else None
        if not video or len(place) < 3 or (place[2] == "edit" and self.box.get("no_edit")):
            return False
        view = self.seen(video, self.now(video))
        if place[2:] == ["edit"]:
            if not video["captions"] or video.get("planned") is False:
                web.answer({"error": "I am still choosing the cuts for this video. Try again in a moment."}, 409)
                return True
            if not self.box["state"].get("hold"):
                self.films[view["film"]["key"]] = self.films.get(view["film"]["key"], 1) - 1
            web.answer(view)
        elif place[2:] == ["edit", "film"]:
            if asked["key"] != view["film"]["key"]:
                web.answer({"error": "This preview is not there any more."}, 404)
                return True
            return self.file(web, self.told(view))
        elif place[2:4] == ["edit", "look"]:
            web.answer(jpg(picture_at({"segments": view["segments"], "grade": place[4][:-4], "amount": 1}, int(asked["at"]))), kind="image/jpeg")
        elif place[2] == "file":
            return self.file(web, self.made.setdefault(video["id"], self.told(self.seen(video, self.saved[video["id"]]), "texts", "art")))
        elif place[2] == "frame":
            web.answer(jpg(picture_at(view, int(place[3]))), kind="image/jpeg")
        elif place[2] in ("thumb", "cover"):
            cover = video.get("cover") or {"kind": "frame", "frame": (view["drop_frame"] or 0) + 6}
            seen = picture_at(view, cover["frame"]) if cover["kind"] == "frame" else footage(CLIPS[2])[:, :SIZE[0]]
            web.answer(jpg(seen), kind="image/jpeg")
        else:
            return False
        return True

    def change(self, web, method, path, body):
        place = path.split("/")[2:]
        if place[:1] == ["songs"] and place[2:] == ["cover"] and method == "POST":
            self.song({"song_id": place[1]})["has_cover"] = True
            web.answer(self.song({"song_id": place[1]}))
            return True
        video = self.video(place[1]) if place[:1] == ["videos"] and len(place) > 1 else None
        if not video or method == "DELETE" and len(place) == 2:
            self.box["state"]["videos"] = [v for v in self.box["state"]["videos"] if v is not video]
            return False
        if place[2:] == ["edit"]:
            if body.pop("n", None) not in (None, self.now(video)["n"]):
                web.answer({"error": "This video was just changed in another window. Look again, then try once more."}, 409)
                return True
            web.answer(self.edit(video, body))
        elif place[2:] == ["edit", "save"]:
            self.now(video)
            self.made.setdefault(video["id"], self.told(self.seen(video, self.saved[video["id"]]), "texts", "art"))  # the old file stays until the new one is done
            self.saved[video["id"]] = {**self.now(video), "n": 0}
            self.drafts.pop(video["id"], None)
            video["hook"], video["unsaved"] = self.saved[video["id"]]["texts"][0]["text"], False
            self.make(video)
            web.answer(video)
        elif place[2:] == ["cover"]:
            video["cover"] = body if isinstance(body, dict) else {"kind": "picture"}
            video["picture"] = "-".join(map(str, video["cover"].values()))
            web.answer(video)
        elif place[2:] == ["share"]:
            others = [self.video(v) for v in body["video_ids"]]
            for other in others:
                if "caption" in body["what"]:
                    other["captions"] = video["captions"]
                if "cover" in body["what"]:
                    other["cover"] = video.get("cover")
                if {"words", "look", "art"} & set(body["what"]):
                    self.make(other)
                    other["hook"] = video["hook"] if "words" in body["what"] else other["hook"]
            web.answer({"changed": len(others)})
        elif method == "PATCH" and len(place) == 2:
            new, everywhere = json.loads(json.dumps(video["captions"])), (body.get("captions") or {}).get("all")
            for p in new:
                new[p].update(everywhere or {}, **(body.get("captions") or {}).get(p, {}))
            video["captions"] = new
            if "hook" in body and video.get("planned") is False:
                video["hook"] = body["hook"]
            web.answer(video)
        else:
            return False
        return True


# What every story about the editor starts with. "sent" is every change of the video so far, "ready" waits for the new film.
OPEN = r"""
  const open = async id => { await page.evaluate(v => editor.open(v), id); await page.waitForFunction(v => editor.d?.id === v && editor.d.view, id); };
  const sent = async (id = 'v0') => (await asked(`/api/videos/${id}/edit`)).map(({ n, ...change }) => change), last = async id => (await sent(id)).at(-1);
  const ready = () => page.waitForFunction(() => { const { d } = editor; return !d.sending && d.source === d.view.film.key && $('ed-video').readyState > 1 && !$('ed-video').seeking && [...$('ed-things').children].every(el => (el.img.getAttribute('src') || '') === (el.want || '')); }); // a text without words has no picture
  const settled = async () => { await page.waitForFunction(() => { const { d } = editor; return !d.adding && !d.lodging && !d.finding && !d.sending && !Object.keys(d.soon).length && !Object.keys(d.mine).length; }); await ready(); }; // all that was typed is at the program and has its place, however long that took
  const gets = async body => { const same = async () => require('util').isDeepStrictEqual(await last(), body); for (let n = 0; n < 80 && !await same(); n++) await page.waitForTimeout(50); assert.deepEqual(await last(), body); await ready(); };
  const rests = async () => { for (let n = 0, was; n < 15; n++) { const is = await page.evaluate(() => $('ed-video').paused && !$('ed-video').seeking ? $('ed-video').currentTime : null); if (is != null && is === was) return is; was = is; await page.waitForTimeout(150); } throw new Error('the film goes on'); }; // Safari's film needs a moment until it stands. It has to come to that by itself, and in time
  const comesUp = sel => page.waitForSelector(sel + ' >> visible=true'), freeze = on => put('state', { hold: on });
  const says = words => page.waitForFunction(w => $('ed-say').textContent === w, words), stands = words => page.waitForFunction(w => $('ed-saved').textContent === w, words); // in the head, and next to Undo
  const where = () => page.evaluate(() => location.hash), comes = hash => page.waitForFunction(h => location.hash === h && here === h && (h !== '#review/post' || $('r-post').offsetParent && $('p-title').textContent), hash); // Safari tells the page a moment after the address changed, and a busy computer paints late
  const cover = async () => (await asked('/api/videos/v0/cover')).at(-1), patch = async (id = 'v0') => { for (let n = 0; n < 60 && !(await asked('/api/videos/' + id)).length; n++) await page.waitForTimeout(50); return (await asked('/api/videos/' + id)).at(-1); };
  const every = [[null], ['text'], ['art'], ['song'], ['cuts', 'part'], ['cuts', 'whole'], ['clips', 'clip'], ['clips', 'all'], ['filter'], ['caption', 'words'], ['caption', 'youtube'], ['cover']]; // all that can be open
  const tool = async (name, half) => { if (await page.evaluate(() => editor.d.tool) === name) ; else if (name === 'text') await page.evaluate(() => editor.use('text')); /* the button would put a new text there */ else await page.click(name ? `#ed-bar [data-tool=${name}]` : ':is(#ed-done, #tl-done) >> visible=true'); if (half) await page.check(`[name=sub-${name}][value=${half}]`, { force: true }); }; // pressed like a person does it, only when it is not open yet
  const art = (more = {}) => it(s => { s.posts = []; s.songs[0].has_cover = true; Object.assign(s, more); }), thing = (id = 'hook') => page.evaluate(i => { const { x, y, size, turn, at, frames } = editor.thing(editor.d, i); return { x, y, size, turn, at, frames }; }, id);
  const spot = async (id = 'hook') => { const b = await page.evaluate(i => { const r = $('ed-media').getBoundingClientRect(), { box } = editor.onTop(i); return { x: r.left + box.x * r.width, y: r.top + box.y * r.height, w: box.w * r.width, h: box.h * r.height, W: r.width, H: r.height, top: r.top }; }, id); return b; };
  const pull = async (from, to, { steps = 8, up = true } = {}) => { await page.mouse.move(from.x, from.y); await page.mouse.down(); await page.mouse.move(to.x, to.y, { steps }); if (up) await page.mouse.up(); };
  const near = (a, b, far, why) => assert(Math.abs(a - b) <= far, `${why || 'not there'}: ${a}, not ${b}`), howMany = async () => (await sent()).length, seek = async frame => { await page.evaluate(n => editor.seek(n / 30 + 0.001), frame); await page.waitForFunction(() => !$('ed-video').seeking); };
"""


def edit(pretend, steps, engine=None, cover=False):
    """cover: the song has album art, and it comes in late in every video. More goes on in the page then."""
    tell(pretend, OPEN + ("await art({ over: { layout: 'center', from: 331 } });" if cover else "") + steps, engine)


with_and_without_art = pytest.mark.parametrize("cover", [False, True], ids=["no_art", "art"])


def test_a_video_that_was_just_made_opens_by_itself(pretend):
    """From pressing Make to seeing the caption: nothing to look for, and typing can start before the video is there."""
    edit(pretend, r"""
  await at('make');
  await it(s => { s.slow = 1; for (const i of [0, 1]) s.videos.push({ ...s.videos[0], id: 'n' + i, batch_id: 'new', status: 'queued', progress: 0, hook: '', captions: {}, created: new Date().toISOString() }); });
  await at('review'); await comes('#review/edit/n0'); await seen('text=Video 1 of 2'); await comesUp('#ed-wait'); await says('Write your text while you wait');
  assert(await page.isDisabled('#ed-go')); assert.equal(await page.innerText('#tl-play'), 'Making it'); assert(await page.isDisabled('#tl-play')); assert.equal(await page.locator('.tl-pic, .tl-part, .tl-bar').count(), 0);
  assert.deepEqual(await page.locator('#ed-bar button:enabled').allTextContents(), ['Text', 'Caption'], 'the others have nothing to work on yet'); await page.click('#ed-more'); await comesUp('#ed-only'); assert(await page.isDisabled('#ed-only')); await page.keyboard.press('Escape'); assert(await page.isHidden('#ed-menu'));
  await tool('text'); await page.fill('#ed-hook', 'only on friday'); await tool('caption'); await page.fill('#ed-cap', 'my own caption'); await page.waitForTimeout(1200);
  assert.deepEqual([await sent('n0'), await asked('/api/videos/n0')], [[], []], 'sent before there was anything to change');

  await it(s => { for (const v of s.videos) if (v.batch_id === 'new') { v.captions = s.videos[0].captions; v.status = 'rendering'; } });
  await page.waitForFunction(() => editor.d.view?.texts[0].text === 'only on friday'); await comesUp('.tl-pic'); await comesUp('.thing'); await page.waitForFunction(() => all('#ed-bar button').every(b => !b.disabled));
  for (let n = 0; n < 60 && !await patch('n0'); n++) await page.waitForTimeout(50); // the caption goes out right after the words
  assert.deepEqual(await sent('n0'), [{ text: 'hook', set: { text: 'only on friday' } }]); const c = (await patch('n0')).captions; assert.equal(c.all.caption, 'my own caption');
  assert.equal(await page.inputValue('#ed-hook'), 'only on friday'); assert.equal(await page.inputValue('#ed-cap'), 'my own caption');

  // the way back shows all of them, and it does not open a second time
  await page.click('#ed-back'); await seen('#r-grid'); assert.equal(await where(), '#review'); await at('calendar'); await at('review'); assert.equal(await where(), '#review');
  await reload(); assert.equal(await where(), '#review'); assert(await page.isVisible('#r-grid'), 'opens a set that is not new');
  await it(s => { s.videos.push({ ...s.videos[0], id: 'm0', batch_id: 'newer', created: new Date().toISOString() }); }); await comes('#review/edit/m0'); // also when Review was open already
""")


def test_the_words_are_there_while_the_clips_come_in(pretend):
    """Stock clips take minutes. The boxes were blank until then, and stayed blank for somebody who had pressed on one."""
    edit(pretend, r"""
  await at('make');
  await it(s => { s.jobs.message = 'Getting stock clips from Pixabay: 1 of 14'; const c = JSON.parse(JSON.stringify(s.videos[0].captions)); c.youtube.title = 'line one | Nova';
    for (const i of [0, 1]) s.videos.push({ ...s.videos[0], id: 'n' + i, batch_id: 'new', status: 'queued', progress: 0, hook: ['line one', 'line two'][i], captions: c, planned: false, created: new Date().toISOString() }); });
  await at('review'); await comes('#review/edit/n0'); await seen('text=Getting stock clips from Pixabay: 1 of 14');
  const box = id => page.inputValue(id); await tool('text'); assert.equal(await box('#ed-hook'), 'line one'); await tool('caption', 'words'); const caption = await box('#ed-cap'); assert(caption.length > 5, 'a blank caption');
  await tool('caption', 'youtube'); assert.equal(await box('#ed-title'), 'line one | Nova'); assert.equal(await page.locator('.tl-pic').count(), 0);
  await tool('text'); await page.fill('#ed-hook', 'another line'); await tool('caption', 'words'); await page.fill('#ed-cap', 'my own caption'); await page.waitForFunction(() => videoOf('n0').hook === 'another line' && videoOf('n0').captions.tiktok.caption === 'my own caption');
  assert.deepEqual(await sent('n0'), [], 'there are no pictures to change yet'); assert.equal(await page.locator('#r-edit .err').count(), 0);
  await page.click('#ed-next'); await comes('#review/edit/n1'); await tool('text'); await page.waitForFunction(() => $('ed-hook').value === 'line two');
  await it(s => { s.jobs.message = null; for (const v of s.videos) if (v.batch_id === 'new') { v.planned = true; v.status = 'rendering'; } }); await comesUp('.tl-pic');
  await page.click('#ed-prev'); await comes('#review/edit/n0'); await tool('caption'); await page.waitForFunction(() => $('ed-hook').value === 'another line' && $('ed-cap').value === 'my own caption'); await comesUp('.tl-pic');
""")


def test_nothing_to_change_is_one_press(pretend):
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); await says(''); await stands(''); assert.equal((await page.innerText('#ed-go')).replace(/\s+/g, ' '), 'Next: where and when all 3 videos'); await page.click('#ed-go'); await comes('#review/post'); await seen('#p-go');
  assert.equal(await page.innerText('#p-title'), '3 videos, one a day');
  const log = (await (await fetch(base + 'log')).json()).map(x => x.path); assert.deepEqual(log, [], 'something was made again for nothing');
""")


# ---- the hand on the video


def test_a_text_goes_where_the_hand_goes(pretend):
    """Take hold of it and drag: it follows, clicks into the middle with a line, and is sent once, when the hand lets go. Its tool opens then, and not before: nothing moves under the hand."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); const was = await thing(); let b = await spot(); assert(await page.isHidden('#ed-held'));
  const films = []; page.on('request', r => /edit\/film/.test(r.url()) && films.push(r.url()));
  await pull({ x: b.x, y: b.y }, { x: b.x + 40, y: b.y + 120 }, { up: false }); await comesUp('#ed-held'); await comesUp('#ed-safe'); assert.equal(await howMany(), 0, 'sent while it moves'); assert.equal(await page.evaluate(() => editor.d.tool), null);
  let now = await spot(); near(now.x, b.x + 40, 1.5); near(now.y, b.y + 120, 1.5); await page.mouse.up(); await page.waitForFunction(() => !editor.d.sending); assert.equal(await howMany(), 1);
  let set = (await last()).set; assert.deepEqual(Object.keys(set), ['x', 'y']); near(set.x, was.x + 40 / b.W, 0.005); near(set.y, was.y + 120 / b.H, 0.005); assert(await page.isHidden('#ed-safe')); assert(await page.isVisible('#ed-held'), 'not selected any more'); await comesUp('#ed-words'); assert.equal(await page.inputValue('#ed-hook'), 'words 0');

  // close to the middle it goes to the middle, and a yellow line says so. With Alt it goes exactly where the hand is
  b = await spot(); const middle = { x: b.x + (0.5 - set.x) * b.W + 3, y: b.y + (0.5 - set.y) * b.H - 4 };
  await pull({ x: b.x, y: b.y }, middle, { up: false }); await comesUp('#ln-x'); await comesUp('#ln-y'); await page.keyboard.down('Alt'); await page.mouse.move(middle.x + 1, middle.y, { steps: 2 }); await page.waitForFunction(() => $('ln-x').hidden); assert.notEqual((await thing()).x, 0.5); await page.keyboard.up('Alt');
  await page.mouse.move(middle.x, middle.y, { steps: 2 }); await page.mouse.up(); await gets({ text: 'hook', set: { x: 0.5, y: 0.5 } }); assert(await page.isHidden('#ln-x')); assert(await page.isHidden('#ln-y'));
  // it stops at the edge of what the apps leave free, and outside of that there is a word about it
  b = await spot(); await pull({ x: b.x, y: b.y }, { x: b.x - b.x + b.x - (0.5 - 90 / 1080) * b.W + b.w / 2 + 3, y: b.y + 60 }, { up: false }); await comesUp('#ln-x'); near((await spot()).x - b.w / 2, b.x - (0.5 - 90 / 1080) * b.W, 0.6, 'not on the edge'); assert(await page.isHidden('#ed-covered'));
  await page.mouse.move(b.x + 60, b.y + b.H * 0.4, { steps: 4 }); await comesUp("text=TikTok's words go here."); await page.mouse.up(); await ready();

  for (let i = 0; i < 3; i++) { await page.click('#ed-undo'); await page.waitForFunction(() => !editor.d.sending); } now = await thing(); near(now.x, was.x, 1e-6); near(now.y, was.y, 1e-6); await stands(''); assert(await page.isDisabled('#ed-undo'));
  assert.deepEqual(films, [], 'a new film for a text that only moved');
""")


def test_what_is_put_there_by_itself_is_not_covered(pretend):
    """The word about TikTok's buttons is for letters that lie under them, not for the soft shadow around a text that stands where the program puts it."""
    texts = [{**layers.TEXT, "text": text, "style": style, "pos": pos} for style in textart.STYLES for pos in ("top", "middle", "bottom")
             for text in ("line", "my first line", "OUT FRIDAY", "the second one is quite a bit longer than that and goes on")]
    boxes = [[t["style"], {**textart.placed(t, {}), "turn": 0}] for t in texts]
    edit(pretend, "const boxes = " + json.dumps(boxes) + r""";
  await open('v0'); const covered = by => page.evaluate(([boxes, by]) => boxes.filter(([style, box]) => editor.covered({ t: { id: 'hook', style, size: 1 }, box: { ...box, x: box.x + by, y: box.y + by } })).length, [boxes, by]);
  assert.equal(await covered(0), 0); assert.equal(await covered(0.45), boxes.length);
""")


def test_nothing_jumps_back_while_it_is_on_its_way(pretend):
    """The program needs a moment to answer, and the page asks how things are every few seconds. The text stays where the hand left it, and an old answer in between does not move it."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await page.route('**/api/videos/v0/edit', async r => { if (r.request().method() === 'POST') await new Promise(ok => setTimeout(ok, 500)); await r.continue(); });
  await page.evaluate(() => { window.places = []; const look = () => { const el = editor.onTop('hook'); if (el && !hand) places.push(el.style.left + el.style.top); if (places.length < 4000) requestAnimationFrame(look); }; look(); });
  let b = await spot(); await page.evaluate(() => { places.length = 0; }); await pull({ x: b.x, y: b.y }, { x: b.x + 30, y: b.y + 90 }); await page.evaluate(() => { places.length = 0; refresh(); });
  await page.waitForTimeout(100); b = await spot(); await pull({ x: b.x, y: b.y }, { x: b.x + 25, y: b.y + 90 }); const there = await page.evaluate(() => { places.length = 0; refresh(); const { style } = editor.onTop('hook'); return style.left + style.top; }); // moved again before the first answer was here
  await page.waitForFunction(() => editor.d.sending); await page.waitForFunction(() => !editor.d.sending); await page.evaluate(() => refresh()); await page.waitForTimeout(200);
  assert.deepEqual([...new Set(await page.evaluate(() => places))], [there], 'it jumped'); assert.equal(await howMany(), 2);

  // Esc while the hand still holds it: back to where it was, and nothing is sent
  b = await spot(); await pull({ x: b.x, y: b.y }, { x: b.x + 40, y: b.y + 40 }, { up: false }); await page.keyboard.press('Escape'); await page.mouse.up(); near((await spot()).x, b.x, 0.01); near((await spot()).y, b.y, 0.01);
  const bar = await page.locator('.tl-bar').boundingBox(); await pull({ x: bar.x + 5, y: bar.y + 10 }, { x: bar.x + 200, y: bar.y + 10 }, { up: false }); await comesUp('#tl-tip'); await page.keyboard.press('Escape'); await page.mouse.up(); assert.equal((await thing()).at, 0); assert(await page.isHidden('#tl-tip')); await page.waitForTimeout(600); assert.equal(await howMany(), 2);

  // when the program says no, it goes back to where it really is, and says why
  await answer('/api/videos/v0/edit', 400, { error: 'That does not fit. Try it again.' }); const was = await thing(); b = await spot(); await pull({ x: b.x, y: b.y }, { x: b.x, y: b.y + 50 }); await comesUp('.ed-view .err >> text=That does not fit.'); await page.waitForFunction(y => editor.thing(editor.d, 'hook').y === y, was.y);
""")


def test_pull_at_a_corner_and_turn_the_knob(pretend):
    """Bigger, smaller and turned: the middle stays where it is. Straight again is easy to find."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await page.click('.thing'); await comesUp('#ed-held'); const corner = async g => { const r = await page.locator(`.grip[data-at=${g}]`).boundingBox(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; };
  for (const g of ['se', 'nw']) { // every corner does the same
    const was = await thing(), b = await spot(), c = await corner(g), to = { x: b.x + (c.x - b.x) * 1.6, y: b.y + (c.y - b.y) * 1.6 }; await pull(c, to, { up: false }); const now = await spot(); near(now.w / b.w, 1.6, 0.03); near(now.h / b.h, 1.6, 0.03); near(now.x, b.x, 0.5, 'the middle moved'); near(now.y, b.y, 0.5, 'the middle moved');
    await page.mouse.up(); await ready(); const { text, set } = await last(); assert.equal(text, 'hook'); assert.deepEqual(Object.keys(set), ['size']); near(set.size, was.size * 1.6, 0.05); await page.waitForFunction(s => editor.onTop('hook').img.src.includes('size=' + s), set.size); // drawn again, so it is sharp
    assert.match(await page.innerText('#th-size'), /^\d+%$/);
  }
  await page.click('#th-back'); await gets({ text: 'hook', set: { x: null, y: null, size: 1, turn: 0 } }); assert.equal((await thing()).size, 1);

  let b = await spot(), k = await corner('turn'); const far = b.y - k.y; await pull(k, { x: b.x + far, y: b.y + 3 }, { up: false }); await comesUp('#ln-x'); assert.equal((await thing()).turn, 90, 'does not click into straight'); await page.mouse.move(b.x + far * 0.6, b.y - far * 0.8, { steps: 4 }); near((await thing()).turn, 36.9, 1.5);
  await page.keyboard.down('Shift'); await page.mouse.move(b.x + far * 0.62, b.y - far * 0.8, { steps: 2 }); await page.waitForFunction(() => editor.thing(editor.d, 'hook').turn === 45 || editor.thing(editor.d, 'hook').turn === 30); await page.mouse.up(); await page.keyboard.up('Shift'); await ready(); assert.deepEqual(Object.keys((await last()).set), ['turn']); assert.equal((await last()).set.turn % 15, 0);
  // turned, a corner still makes it bigger the way the hand goes
  b = await spot(); const c = await corner('se'); await pull(c, { x: b.x + (c.x - b.x) * 1.5, y: b.y + (c.y - b.y) * 1.5 }); await ready(); near((await last()).set.size, 1.5, 0.05);
""")


def test_something_huge_can_still_be_pulled(pretend):
    """Bigger than the picture, turned, or half outside: there is always a corner to pull at and a knob, and the frame does not lie over the cards."""
    edit(pretend, r"""
  await art(); await put('api/videos/v0/edit', { text: 'hook', set: { size: 4, y: 0.4 } }); await open('v0'); await ready(); await page.click('.thing'); await comesUp('#ed-held');
  // the middle of a grip is 6 px outside the corner that it belongs to, and that corner is on the picture
  const grips = () => page.evaluate(() => { const r = $('ed-media').getBoundingClientRect(); return all('#ed-held .grip').map(g => { const b = g.getBoundingClientRect(), x = b.x + b.width / 2, y = b.y + b.height / 2; return { at: g.dataset.at, x, y, there: x > r.left - 7 && x < r.right + 7 && y > r.top - 7 && y < r.bottom + 7 && document.elementFromPoint(x, y)?.closest('.grip') === g }; }).filter(g => g.there); });
  for (const set of [{}, { turn: 35 }, { x: 0.05, y: 0.95, turn: -45 }, { turn: 90, size: 5 }]) {
    await page.evaluate(set => { editor.put(editor.d, 'hook', set); editor.paint(); }, set); const now = await grips(), told = JSON.stringify(set); assert(now.some(g => g.at !== 'turn'), 'no corner to pull at: ' + told); assert(now.some(g => g.at === 'turn') || set.x, 'no knob: ' + told);
    assert(!await page.evaluate(() => { const r = $('ed-media').getBoundingClientRect(); for (let y = r.top; y < r.bottom; y += 5) for (let x = r.right + 24; x < r.right + 500; x += 40) if (document.elementFromPoint(x, y)?.closest('#ed-held')) return true; }), 'it lies over the cards: ' + told);
  }
  await page.evaluate(() => { editor.put(editor.d, 'hook', { size: 4, x: 0.5, y: 0.4, turn: 0 }); editor.paint(); }); const all4 = await grips(), c = all4.find(g => g.at === 'se'), b = await spot(); assert(c, 'the corner is not there: ' + JSON.stringify([all4, b])); await pull(c, { x: b.x + (c.x - b.x) / 2, y: b.y + (c.y - b.y) / 2 }); await ready(); near((await last()).set.size, 2, 0.1);
""")


def test_what_lies_under_something_else(pretend):
    """Press takes what is on top. Press once more and it is the one under it, and that one can be dragged although something lies on it."""
    edit(pretend, r"""
  await art(); for (const text of ['below', 'above']) await put('api/videos/v0/edit', { text: 'new', set: { text, x: 0.5, y: 0.5 } }); await open('v0'); await ready(); const b = await page.evaluate(() => { const r = $('ed-media').getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; });
  const chosen_ = words => page.waitForFunction(w => editor.d.tool === 'text' && editor.thing(editor.d, editor.d.words).text === w && $('ed-hook').value === w, words);
  await page.mouse.click(b.x, b.y); await chosen_('above'); await page.waitForTimeout(450); await page.mouse.click(b.x, b.y); await chosen_('below'); await page.waitForTimeout(450);
  await pull({ x: b.x, y: b.y }, { x: b.x, y: b.y + 100 }); await ready(); const ids = await page.evaluate(() => editor.d.view.texts.map(t => t.id)); assert.equal((await last()).text, ids[1], 'moved the other one'); assert.equal((await thing(ids[2])).y, 0.5);
  // next to it: a press on the picture plays, also while a text is held
  await page.mouse.click(b.x - 150, b.y - 60); await page.waitForFunction(() => editor.playing); assert(await page.isHidden('#ed-held'), 'the frame stays on it while it plays');
  // while it plays, a press on a text stops it and takes that text
  await page.mouse.click(b.x, b.y); await chosen_('above'); assert(!await page.evaluate(() => editor.playing));
  // twice in a row: type
  await page.keyboard.press('Escape'); await page.mouse.dblclick(b.x, b.y); await page.waitForFunction(() => document.activeElement === $('ed-hook') && $('ed-hook').value === 'above'); await page.keyboard.type('!'); await page.waitForFunction(() => editor.d.view.texts[2].text === 'above!');
""")


def test_the_video_shows_what_is_typed_at_once(pretend):
    """The text on the video follows the typing. The old picture stays until the new one is there, and no new film is made for it."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await tool('text'); await page.waitForFunction(() => all('#ed-style img').length === 6 && all('#ed-style img').every(i => i.naturalWidth)); const asks = []; page.on('request', r => /edit\/film|text\.png/.test(r.url()) && asks.push(r.url()));
  let go; const typed = new Promise(ok => { go = ok; }); await page.route('**/api/text.png?*', async r => { await typed; await r.continue(); }); /* until the typing is done, however long that takes */ const top = async () => { const b = await spot(); return b.y - b.h / 2 - b.top; }, before = await top(), old = await page.evaluate(() => editor.onTop('hook').img.src);
  await page.evaluate(() => { window.holes = 0; const look = () => { const img = editor.onTop('hook')?.img; if (!img?.isConnected || !img.naturalWidth) holes++; if (!window.done) requestAnimationFrame(look); }; look(); });
  await page.click('#ed-hook'); await page.keyboard.press('End'); await page.keyboard.type(' again', { delay: 30 }); await page.waitForTimeout(250); assert.equal(await page.evaluate(() => editor.onTop('hook').img.src), old, 'gone before the new one was there'); go();
  await page.waitForFunction(() => /text=words\+0\+again&/.test(editor.onTop('hook').img.src)); assert(asks.length <= 4, 'a picture for every letter: ' + asks.length); const one = await spot();
  await page.keyboard.press('Enter'); await page.keyboard.type('and a second line'); await page.waitForFunction(() => /second\+line&/.test(editor.onTop('hook').img.src)); const two = await spot(); assert(two.h > one.h * 1.5, 'no second line'); near(await top(), before, 2, 'the first line moved');
  await gets({ text: 'hook', set: { text: 'words 0 again\nand a second line' } }); near(await top(), before, 2, 'it moved when the answer came'); near((await spot()).h, two.h, 2); assert.deepEqual([await page.evaluate(() => { done = true; return holes; }), asks.filter(a => /film/.test(a))], [0, []]);
  assert.equal(await page.evaluate(() => document.activeElement.id), 'ed-hook'); await page.keyboard.press('Escape'); await page.waitForFunction(() => document.activeElement !== $('ed-hook') && !editor.d.tool); assert(await page.isHidden('#ed-panel')); await tool('text');

  // looks and colours: seen at once, and the little pictures get the colour too
  await page.check('[name=ed-style][value=black_box]', { force: true }); await gets({ text: 'hook', set: { style: 'black_box' } }); await page.check('[name=ed-ink][value="#ffd02e"]', { force: true }); await gets({ text: 'hook', set: { color: '#ffd02e' } }); assert.match(await page.evaluate(() => editor.onTop('hook').img.src), /style=black_box&color=%23ffd02e&pos=top&/, 'the very big words are bigger in the middle: the picture has to know where'); assert.match(await page.getAttribute('#ed-style img', 'src'), /color=%23ffd02e/);
  await page.check('[name=ed-ink][value=""]', { force: true }); await gets({ text: 'hook', set: { color: null } });
  await page.fill('#ed-hook', ''); await gets({ text: 'hook', set: { text: '' } }); await page.waitForFunction(() => /text=Your\+text&/.test(editor.onTop('hook').img.src)); await page.evaluate(() => editor.done()); await page.waitForFunction(() => !editor.onTop('hook')?.isConnected); // something to see and to move while it is open, and nothing on the video
""")


def test_no_empty_box_while_a_text_is_being_drawn(pretend):
    """A picture that is not there yet is nothing. Browsers draw a thin box for it, right on the video."""
    edit(pretend, r"""
  let go; const wait = new Promise(ok => { go = ok; }); await page.route('**/api/text.png?*', async r => { await wait; await r.continue(); }); await open('v0'); await comesUp('#ed-things');
  const boxes = () => page.evaluate(() => all('#r-edit img').filter(i => i.offsetParent && !i.getAttribute('src') && getComputedStyle(i).visibility === 'visible').length); assert(await page.evaluate(() => !editor.onTop('hook').img.getAttribute('src'))); assert.equal(await boxes(), 0);
  go(); await page.waitForFunction(() => { const { img } = editor.onTop('hook'); return img.naturalWidth && getComputedStyle(img).visibility === 'visible'; });
""")


def test_more_than_one_text(pretend):
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await seek(200); await tool('text'); await page.click('#ed-add'); await page.waitForFunction(() => document.activeElement === $('ed-hook') && !editor.d.adding && editor.d.words !== 'hook' && $('ed-hook').value === ''); // ready to type
  const made = (await sent())[0]; assert.equal(made.text, 'new'); assert.equal(made.set.x, 0.5, 'not in the middle'); assert.equal(made.set.from, 200, 'not where the line is'); await page.keyboard.type('out friday'); await page.waitForFunction(() => /out\+friday/.test($('ed-things').lastChild.img.src)); const id = await page.evaluate(() => editor.d.words); await gets({ text: id, set: { text: 'out friday' } });
  assert.equal(await page.locator('.tl-lane:not(.of-art)').count(), 2); await page.click('.thing[aria-label="Text: words 0"]'); assert.equal(await page.inputValue('#ed-hook'), 'words 0', 'the card does not follow'); await page.locator('.tl-bar').nth(1).click(); assert.equal(await page.inputValue('#ed-hook'), 'out friday');
  // one that is left empty is not kept, and the key takes one off too. Undo brings it back
  await page.fill('#ed-hook', ''); await page.check('[name=ed-style][value=neon]', { force: true }); await page.waitForFunction(() => !editor.d.sending); assert.equal(await page.evaluate(() => editor.d.view.texts.length), 2, 'gone while its look was picked'); await page.click('.thing[aria-label="Text: words 0"]'); await page.waitForFunction(() => editor.d.view.texts.length === 1); assert.deepEqual(await last(), { text: id, set: null }); for (let i = 0; i < 3; i++) await page.click('#ed-undo'); await page.waitForFunction(() => editor.d.view.texts[1]?.text === 'out friday');
  await page.locator('.tl-bar').nth(1).click(); await page.focus('.thing[aria-label="Text: out friday"]'); await page.keyboard.press('Delete'); await page.waitForFunction(() => editor.d.view.texts.length === 1); assert(await page.isHidden('#ed-tools'));
  await tool('text'); for (let n = 2; n < 5; n++) { await page[n > 2 ? 'click' : 'dblclick']('#ed-add'); await page.waitForFunction(n => editor.d.view.texts.length >= n && !editor.d.adding, n); await page.keyboard.type('text ' + n); await ready(); assert.equal(await page.evaluate(() => editor.d.view.texts.length), n, 'pressed twice, and there are two on top of each other'); assert.equal(await page.locator('#ed-list button').count(), n); } const y = await page.evaluate(() => editor.d.view.texts.slice(1).map(t => t.y)); assert.equal(new Set(y).size, 3, 'all on top of each other');
""")


def test_a_new_text_comes_where_the_line_is(pretend):
    """The button at the bottom does not open the text that is there already. That one is opened by pressing it."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await seek(90); const button = '#ed-bar [data-tool=text]', texts = n => page.waitForFunction(n => editor.d.view.texts.length === n && !editor.d.adding && !editor.d.sending, n), open_ = () => page.evaluate(() => editor.d.words);
  await page.click(button); assert.equal(await page.evaluate(() => document.activeElement.id), 'ed-hook', 'a phone only shows its keyboard in the press'); await texts(2); const id = await open_(), [made] = await sent(); assert.notEqual(id, 'hook');
  assert.deepEqual([made.text, made.set.text, made.set.from, made.set.to, made.set.x], ['new', '', 90, 180, 0.5]); assert.equal(await page.inputValue('#ed-hook'), ''); assert(!await page.evaluate(() => editor.playing)); near(await page.evaluate(() => editor.d.at * 30), 90, 0.1, 'the line moved'); await ready(); assert.match(await page.evaluate(id => editor.onTop(id).img.src, id), /Your\+text/);
  await page.keyboard.type('right here'); await gets({ text: id, set: { text: 'right here' } }); assert.equal(await page.evaluate(() => editor.d.view.texts[0].text), 'words 0');
  // one that stays empty goes again, with the same button. Pressed in the timeline, a text is opened to change it
  await seek(166); await page.click(button); await texts(3); assert.equal((await last()).set.from, 'drop'); await page.click(button); await texts(2); assert.equal(await page.evaluate(() => editor.d.tool), null); await page.locator('.tl-bar').first().click(); assert.equal(await open_(), 'hook'); assert.equal(await page.inputValue('#ed-hook'), 'words 0');
  // near the end there is a second left of it, and six are enough
  await tool(null); await seek(449); for (let n = 3; n <= 6; n++) { await page.click(button); await texts(n); await page.keyboard.type('text ' + n); await settled(); } const near_ = await thing(await open_()); assert.deepEqual([near_.at, near_.at + near_.frames], [420, 450]); await page.click(button); await seen('text=A video can have 6 texts. Delete one first.'); await texts(6);
""")


def test_the_ending_makes_itself(pretend):
    edit(pretend, r"""
  await art({ over: { layout: 'endcard', from: 331 } }); await open('v0'); await ready(); await tool('art'); await page.fill('#end-over', 'Night Bus'); await gets({ ending: { above: 'Night Bus' } }); await page.fill('#end-under', 'Out now'); await gets({ ending: { below: 'Out now' } });
  const [, over, under] = await page.evaluate(() => editor.d.view.texts), a = await thing('art'); for (const t of [over, under]) { assert.equal((await thing(t.id)).at, a.at); assert.equal(t.style, 'big_center'); } const [top, card, low] = [await spot(over.id), await spot('art'), await spot(under.id)]; assert(top.y < card.y && low.y > card.y);
  await page.fill('#end-under', 'next month'); await gets({ text: under.id, set: { text: 'next month' } }); // the same text, not one more
  assert(await page.evaluate(() => editor.d.touched.has('art')), 'the button says that the others have it already');
  // it goes where the artwork goes, also in time
  await pull({ x: card.x, y: card.y }, { x: card.x, y: card.y - 40 }, { up: false }); const up = await spot(over.id); near(up.y, top.y - 40, 2, 'left behind'); await page.mouse.up(); await ready(); near((await spot(over.id)).y, top.y - 40, 2, 'and back'); await page.check('[name=ed-start][value=drop]', { force: true }); await ready(); assert.equal((await thing(over.id)).at, 166);
  await page.fill('#end-over', ''); await gets({ text: over.id, set: { text: '' } }); await tool('text'); assert(!await page.evaluate(id => editor.onTop(id)?.img.getAttribute('src'), over.id), 'empty words are on the video');

  // the background is soft behind it, or not
  await tool('art'); await seek(400); await page.waitForFunction(() => $('ed-film').style.filter); assert(await page.isChecked('#ed-soft')); await page.uncheck('#ed-soft', { force: true }); await gets({ art: { soft: false } }); await page.waitForFunction(() => !$('ed-film').style.filter); await page.check('[name=ed-layout][value=corner]', { force: true }); await ready(); assert(await page.isHidden('#ed-soft-l'), 'nothing is soft behind a small one');
""")


def test_a_text_can_come_in_in_many_ways(pretend):
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); await ready(); await tool('text'); assert.equal(await page.locator('#ed-anim input').count(), 8); assert(await page.isChecked('[name=ed-anim][value=none]'));
  const seen_ = () => page.evaluate(() => { const { img } = editor.onTop('hook'); return [img.style.scale, img.style.opacity, img.style.clipPath].join(' '); });
  for (const [anim, looks] of [['slam', /^(2\.|1\.\d)/], ['type', /polygon|path/], ['fade', / 0\.\d+ /]]) { // shown once as soon as it is picked, and then it stands there again
    await page.evaluate(() => { window.looks = []; const { img } = editor.onTop('hook'); window.watch = setInterval(() => looks.push([img.style.scale, img.style.opacity, img.style.clipPath].join(' ')), 8); });
    await page.check(`[name=ed-anim][value=${anim}]`, { force: true }); await gets({ text: 'hook', set: { anim } }); await page.waitForFunction(() => editor.demo); await page.waitForFunction(() => !editor.demo); const looks_ = await page.evaluate(() => { clearInterval(watch); return looks; }); assert(looks_.some(l => looks.test(l)), `${anim}: ${[...new Set(looks_)].slice(0, 9).join(' | ')}`); assert(!looks.test(await seen_()), 'it stays like that: ' + await seen_());
  }
  assert(!await page.evaluate(() => editor.playing)); await page.check('[name=ed-anim][value=none]', { force: true }); await gets({ text: 'hook', set: { anim: 'none' } });
""")


def test_one_clip_from_start_to_end(pretend):
    edit(pretend, r"""
  await art({ over: { layout: 'center', from: 331 } }); await open('v0'); await ready(); await tool('clips', 'clip'); await page.locator('.tl-pic').nth(3).click(); const its = await page.evaluate(() => editor.d.view.segments[3].clip_id); await page.click('#tl-one'); await gets({ flow: 'one', clip_id: its });
  assert.deepEqual(await page.evaluate(() => [editor.d.view.one, editor.d.view.segments.length, editor.d.view.art.layout]), [true, 1, 'center']); await page.waitForFunction(() => $('tl-one').innerText.trim() === 'Many clips instead'); assert(await page.isHidden('#tl-clips-seg')); await tool(null);
  assert(await page.isDisabled('#ed-bar [data-tool=cuts]')); await page.click('#tl-speed >> text=One clip, no cuts'); assert.equal(await page.evaluate(() => editor.d.tool), 'clips'); await page.click('#ed-new'); await gets({ clips: 'other' }); assert.notEqual(await page.evaluate(() => editor.d.view.segments[0].clip_id), its);
  await page.click('#tl-one'); await gets({ flow: 'other' }); assert(await page.evaluate(() => editor.d.view.segments.length > 9)); await comesUp('#tl-clips-seg');
""")


def test_a_text_is_only_there_in_its_time(pretend):
    """While the film plays, a text comes and goes with the picture that is on the screen."""
    edit(pretend, r"""
  await art(); await put('api/videos/v0/edit', { text: 'hook', set: { from: 30, to: 60 } }); await open('v0'); await ready(); const there = () => page.evaluate(() => !editor.onTop('hook').gone); assert(!await there());
  for (const [frame, on] of [[29, false], [30, true], [59, true], [60, false]]) { await seek(frame); assert.equal(await there(), on, 'frame ' + frame); }
  await seek(0); await page.evaluate(() => { window.saw = []; const look = () => { if (editor.playing) saw.push([$('ed-video').currentTime, !editor.onTop('hook').gone]); requestAnimationFrame(look); }; look(); }); await page.click('#tl-play'); await page.waitForFunction(() => $('ed-video').currentTime > 2.6); await page.click('#tl-play');
  const saw = await page.evaluate(() => saw), on = saw.filter(s => s[1]).map(s => s[0]); assert(on.length > 5, 'never there'); assert(Math.min(...on) > 0.7 && Math.max(...on) < 2.3, `from ${Math.min(...on)} to ${Math.max(...on)}`); assert(saw.some(([t, x]) => t > 1.3 && t < 1.7 && x)); assert(!saw.some(([t, x]) => t > 1.3 && t < 1.7 && !x), 'it blinks');
  // pressed in the timeline while the line is somewhere else: the line goes to where the text can be seen
  await seek(300); await page.locator('.tl-bar').first().click(); await page.waitForFunction(() => !editor.onTop('hook').gone); await comesUp('#ed-held');
""")


def test_artwork_over_the_video(pretend):
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await tool('art'); assert(await page.evaluate(() => $('ed-from').inert), 'when it comes in, and it is not there'); await page.check('[name=ed-layout][value=center]', { force: true });
  await page.waitForFunction(() => editor.d.view.art.layout === 'center'); const { art: put1 } = await last(); assert.equal(put1.layout, 'center'); assert(put1.from >= 311 && put1.from < 400, 'over the whole video at once: ' + put1.from); near(Math.abs((put1.from / (4 * BEAT_ * 30) + 0.5) % 1 - 0.5), 0, 0.02, 'not on a bar'); // the last part of it, on a bar
  await page.waitForFunction(() => !editor.onTop('art')?.gone); await comesUp('#ed-held'); assert(await page.isChecked('[name=ed-start][value=end]'));
  // the film behind it is soft and dark, without a new film
  assert.match(await page.evaluate(() => $('ed-film').style.filter), /^blur\(\d+(\.\d+)?px\) brightness\(0\.58\)$/); await seek(100); await page.waitForFunction(() => !$('ed-film').style.filter); await seek(400); await page.waitForFunction(() => $('ed-film').style.filter);
  await page.check('[name=ed-start][value=drop]', { force: true }); await gets({ art: { from: 'drop', to: null } }); assert.equal((await thing('art')).at, 166); await page.check('[name=ed-start][value=start]', { force: true }); await gets({ art: { from: null, to: null } });
  await page.check('#ed-mixed'); await gets({ art: { mixed: true } }); assert(await page.locator('.tl-pic[aria-label*="the artwork"]').count() > 2); const b = await spot('art'); await pull({ x: b.x, y: b.y }, { x: b.x + 30, y: b.y - 60 }); await ready(); assert.deepEqual(Object.keys((await last()).art), ['x', 'y']);
  await page.check('[name=ed-layout][value=corner]', { force: true }); await gets({ art: { layout: 'corner' } }); assert.equal(await page.evaluate(() => $('ed-film').style.filter), '', 'a small one leaves the video as it is');
  await page.check('[name=ed-layout][value=none]', { force: true }); await gets({ art: { layout: 'none' } }); assert(await page.isHidden('#ed-held')); assert.equal(await page.locator('.tl-bar.of-art').count(), 0);

  // a song without artwork: it can be added right here, and then it is on the video
  await it(s => { s.songs[0].has_cover = false; }); await page.evaluate(() => editor.load(editor.d)); await comesUp('text=This song has no album art yet.'); assert(await page.isHidden('#ed-layout')); assert(await page.isHidden('#ed-start'));
  await answer('/api/songs/s1/cover', 400, { error: 'This picture is broken. Try another one.' }); const file = { name: 'art.png', mimeType: 'image/png', buffer: Buffer.from('not looked at here') }; await page.setInputFiles('#ed-artfile', file); await comesUp('#ed-artwork .err >> text=This picture is broken.');
""".replace("BEAT_", repr(BEAT)))


def test_everything_works_while_it_plays_and_the_artwork_comes_later(pretend):
    """1.2.0: the line stood still and every press was thrown away, as soon as a video with artwork near its end was played."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await page.evaluate(() => editor.change(editor.d, { art: { layout: 'center', from: 200, to: null } })); await ready(); assert.equal((await thing('art')).at, 200); assert.equal(await page.evaluate(() => editor.layers(editor.d).length), 2);
  const line = () => page.evaluate(() => new DOMMatrix(getComputedStyle($('tl-head')).transform).m41 / $('tl-in').clientWidth * editor.seconds(editor.d)), playing = on => page.waitForFunction(p => editor.playing === p, on);
  const runs = async why => { await playing(true); const a = await line(); await page.waitForFunction(a => new DOMMatrix(getComputedStyle($('tl-head')).transform).m41 / $('tl-in').clientWidth * editor.seconds(editor.d) > a + 0.4, a); const [there, heard] = await page.evaluate(() => new Promise(ok => requestAnimationFrame(() => ok([new DOMMatrix(getComputedStyle($('tl-head')).transform).m41 / $('tl-in').clientWidth * editor.seconds(editor.d), $('ed-video').currentTime])))); near(there, heard, 0.25, why); }; // both in the same moment
  assert.equal(await page.getAttribute('#tl-play', 'aria-label'), 'Play');
  for (const button of ['#tl-play', '#ed-big']) { await seek(3); await page.click(button); await runs(button); assert.deepEqual(await page.$$eval('#tl-play, #ed-big', all => all.map(b => b.getAttribute('aria-label'))), ['Stop', 'Stop']); assert.equal(await page.innerText('#tl-play'), 'Stop'); await page.click(button); await playing(false); assert.equal(await page.innerText('#tl-play'), 'Play'); }
  // while it plays: a second text, a part of the song that was pressed, and another speed for it
  await seek(3); await page.click('#tl-play'); await playing(true); await page.click('#tl-add'); await page.waitForFunction(() => editor.d.view.texts.length === 2);
  await seek(3); if (!await page.evaluate(() => editor.playing)) await page.click('#tl-play'); await playing(true); await page.locator('.tl-part').nth(1).click(); assert.equal(await page.locator('.tl-part[data-sel]').getAttribute('data-i'), '1');
  await page.check('[name=tl-level][value="4"]', { force: true }); await page.waitForFunction(() => editor.d.view.sections[1].level === 4 && !editor.d.sending);
  await page.click('#ed-done'); await page.evaluate(() => editor.stop()); await page.click('#tl-play'); await playing(true); const was = await page.evaluate(() => editor.d.view.start_bar); await tool('song'); const box = await page.locator('#ed-song').boundingBox();
  await page.mouse.click(box.x + box.width * 0.8, box.y + 10); await page.waitForFunction(b => editor.d.view.start_bar > b && !editor.d.sending, was);
""")


def test_artwork_that_is_added_here(pretend):
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); await ready(); await tool('art'); await comesUp('#ed-noart'); await page.setInputFiles('#ed-artfile', { name: 'art.png', mimeType: 'image/png', buffer: Buffer.from('not looked at here') });
  await page.waitForFunction(() => editor.d.view.art?.layout === 'center' && editor.onTop('art')); assert(await page.isHidden('#ed-noart')); await comesUp('#ed-layout'); assert(await page.isChecked('[name=ed-layout][value=center]')); assert(await page.evaluate(() => editor.d.view.art.at) > 300);
""")


def test_every_page_follows_the_finger(pretend):
    """On a phone, right after scheduling, nothing moved any more when the finger was on the list of the day: that kept the swipe to itself, though
    it had nothing to scroll. Browsers do that since the end of 2025."""
    tell(pretend, r"""
  if (chosen.name() !== 'chromium') return await browser.close(); // only there a test has fingers
  await it(s => { s.posts = ['tiktok', 'instagram', 'youtube'].map((platform, i) => ({ id: 'n' + i, video_id: 'v0', platform, status: i ? 'approved' : 'sending', when: null, created: new Date().toISOString(), route: 'zernio', url: null, detail: null, hook: '' })); s.jobs.sending = 3; });
  const p = await browser.newPage({ viewport: { width: 412, height: 780 }, hasTouch: true, isMobile: true, locale: 'en-US' }), cdp = await p.context().newCDPSession(p); p.on('pageerror', e => wrong.push(e.message));
  await p.goto(base); await p.waitForFunction(() => S);
  const finger = (type, ...at) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: at.map(([x, y], i) => ({ x, y, id: i })) }), top = () => p.evaluate(() => scrollY), stuck = [];
  const rests = () => p.evaluate(async () => { for (let same = 0, was; same < 5;) { await new Promise(requestAnimationFrame); same = scrollY === was ? same + 1 : 0; was = scrollY; } }); // it still glides after a swipe
  for (const view of ['make', 'review', 'review/post', 'calendar', 'connections']) {
    await p.evaluate(v => go(v), view); await p.waitForFunction(v => location.hash === '#' + v && !document.getElementById(v.split('/')[0]).hidden, view);
    const tall = await p.evaluate(() => document.documentElement.scrollHeight - innerHeight); if (view === 'calendar') assert(tall > 400, 'nothing to scroll there');
    for (let at = 0; at < tall; at += 300) for (const y of [250, 450, 650]) {
      await p.evaluate(t => scrollTo(0, t), at); await rests(); const from = await top(), by = from < tall / 2 ? -150 : 150, on = await p.evaluate(y => document.elementFromPoint(206, y)?.closest('[id]')?.id, y);
      await finger('touchStart', [206, y]); for (let i = 1; i <= 6; i++) await finger('touchMove', [206, y + by * i / 6]);
      const moved = await p.waitForFunction(from => Math.abs(scrollY - from) > 20, from, { timeout: 1500 }).catch(() => 0); await finger('touchEnd');
      if (!moved) stuck.push(`${view}, ${on}`);
    }
  }
  assert.deepEqual(stuck, []);
""")


def test_two_fingers_on_a_text(pretend):
    edit(pretend, r"""
  if (chosen.name() !== 'chromium') return await browser.close(); // only there a test has fingers
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true }); phone.on('pageerror', e => wrong.push(e.message)); await phone.goto(base); await phone.waitForFunction(() => S); await phone.evaluate(() => editor.open('v0')); await phone.waitForFunction(() => editor.d?.view && editor.d.source === editor.d.view.film.key && editor.onTop('hook')?.pic); await phone.waitForTimeout(400);
  const cdp = await phone.context().newCDPSession(phone), now = () => phone.evaluate(() => { const { x, y, size, turn } = editor.thing(editor.d, 'hook'); return { x, y, size, turn }; }), middle = () => phone.evaluate(() => { const r = editor.onTop('hook').getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; }); let mid = await middle();
  const touch = (type, ...p) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: p.map(([x, y], id) => ({ x: mid.x + x, y: mid.y + y, id })) }), move = async (from, to) => { await touch('touchStart', from[0]); if (from[1]) await touch('touchStart', ...from); for (let i = 1; i <= 8; i++) await touch('touchMove', ...from.map(([x, y], n) => [x + (to[n][0] - x) * i / 8, y + (to[n][1] - y) * i / 8])); await phone.waitForTimeout(50); await touch('touchEnd'); await phone.waitForFunction(() => !editor.d.sending && !hand); };
  let was = await now(); await move([[0, 0]], [[0, 90]]); let is = await now(); assert(is.y > was.y + 0.1, 'one finger moves it'); assert.equal(await phone.evaluate(() => scrollY), 0, 'the page moved too'); await phone.waitForTimeout(400);
  assert.equal(await phone.evaluate(() => editor.d.tool), 'text'); mid = await middle(); was = is; await move([[-20, 0], [20, 0]], [[-40, 0], [40, 0]]); // its tool is open now, and the video a little smaller
  is = await now(); assert(Math.abs(is.size / was.size - 2) < 0.1, 'two fingers make it bigger: ' + is.size); assert.equal((await sent()).length, 2);
""")


def test_everything_on_the_video_without_dragging(pretend):
    """Keys, or the buttons under the picture: the same moves in small steps, sent together when they stop."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await page.focus('.thing'); const was = await thing(); for (let i = 0; i < 3; i++) await page.keyboard.press('ArrowRight'); await page.keyboard.press('Shift+ArrowDown'); await comesUp('#ed-held');
  await page.waitForFunction(() => editor.d.sending || editor.d.view.changed); await ready(); assert.equal(await howMany(), 1, 'sent for every press'); let { set } = await last(); near(set.x, was.x + 0.03, 0.001); near(set.y, was.y + 0.05, 0.001);
  await page.keyboard.press('+'); await page.keyboard.press('+'); await page.keyboard.press('.'); await page.keyboard.press('.'); await page.keyboard.press(','); await page.waitForFunction(() => editor.d.view.texts[0].turn === 1); set = (await last()).set; near(set.size, 1.1025, 0.002); assert.equal(set.turn, 1); await page.keyboard.press('-'); await page.keyboard.press('Shift+<'); await page.waitForFunction(() => editor.d.view.texts[0].turn === -14);
  await page.keyboard.press('Enter'); await page.waitForFunction(() => document.activeElement === $('ed-hook')); await page.keyboard.press('Delete'); assert.equal(await page.inputValue('#ed-hook'), 'words 0', 'the key took off the whole text while typing'); await page.keyboard.press('Escape'); assert(await page.isHidden('#ed-held'));

  await page.click('.thing'); const wide = async () => page.innerText('#th-size'), a = await wide(); await page.click('#th-more'); assert.notEqual(await wide(), a); await page.click('#th-right'); await page.waitForFunction(() => editor.d.view.texts[0].turn === -9); await page.click('#th-less'); await page.click('#th-left'); await page.waitForFunction(() => editor.d.view.texts[0].turn === -14); assert.equal(await wide(), a);
  await page.click('#th-off'); await gets({ text: 'hook', set: null }); assert.equal(await page.inputValue('#ed-hook'), ''); await page.click('#ed-undo'); await comesUp('.thing');
  // the wheel with Cmd or Ctrl, which is also what two fingers on a trackpad send
  const b = await spot(), size = (await thing()).size; await page.mouse.move(b.x, b.y); await page.keyboard.down('Control'); await page.mouse.wheel(0, -40); await page.keyboard.up('Control'); await page.waitForFunction(s => editor.d.view.texts[0].size > s * 1.1, size); await page.keyboard.press('ControlOrMeta+z'); await page.waitForFunction(s => editor.d.view.texts[0].size === s, size);
""")


# ---- the timeline


def test_every_picture_can_be_changed(pretend):
    edit(pretend, r"""
  await open('v0'); const pic = i => page.locator('.tl-pic').nth(i), n = await page.locator('.tl-pic').count(); assert(n > 20);
  await pic(3).click(); await seen(`#tl-pic-t >> text=Clip 4 of ${n}`); assert.equal(await pic(3).getAttribute('aria-selected'), 'true');
  const at4 = await page.evaluate(() => editor.d.view.segments[3]); await page.waitForFunction(s => Math.abs($('ed-video').currentTime - s.at / 30) < s.frames / 30, at4); // the big picture shows it
  await page.click('#tl-other'); await gets({ segment: 3, clip: 'other' });
  const clip = () => page.evaluate(() => editor.d.view.segments[3].clip_id); assert.notEqual(await clip(), at4.clip_id);
  assert.match(await pic(3).locator('img').getAttribute('src'), new RegExp(await clip())); await seen(`#tl-pic-t >> text=Clip 4 of ${n}`); // still the same one, to try another

  await page.click('#tl-choose'); await comesUp('#ed-clips'); assert.equal(await page.locator('#ed-clips [aria-pressed=true]').getAttribute('title'), await clip() + '.mp4'); assert.equal(await page.locator('#ed-clips [title="The artwork"]').count(), 0, 'this song has none');
  await page.click('#ed-clips [title="c5.mp4"]'); await page.waitForFunction(() => !$('ed-clips').open); await gets({ segment: 3, clip_id: 'c5' }); assert.equal(await clip(), 'c5');

  await page.locator('#tl-move').fill('2.5'); await gets({ segment: 3, src_start: 2.5 });
  await page.check('#tl-into [value=whip]', { force: true }); await gets({ segment: 3, into: 'whip' }); assert.match(await pic(3).getAttribute('aria-label'), /comes in with whip/);
  await page.click('#tl-after'); await seen(`#tl-pic-t >> text=Clip 5 of ${n}`); await page.keyboard.press('Escape'); assert(await page.isHidden('#tl-pic')); assert.equal(await page.locator('.tl-pic[aria-selected=true]').count(), 0);

  const count = (await sent()).length; for (let i = 0; i < 4; i++) { await page.click('#ed-undo'); await page.waitForFunction(() => !editor.d.sending); }
  assert.deepEqual((await sent()).slice(count), Array(4).fill({ undo: true })); assert.equal(await clip(), at4.clip_id); assert(await page.isDisabled('#ed-undo')); await stands('');

  // the artwork can be a picture between the clips too
  await art(); await page.evaluate(() => editor.load(editor.d)); await page.waitForFunction(() => editor.d.view.art); await pic(4).click(); await page.click('#tl-choose'); await page.click('#ed-clips [title="The artwork"]'); await gets({ segment: 4, clip_id: 'artwork' }); assert.match(await pic(4).locator('img').getAttribute('src'), /songs\/s1\/cover/); assert(await page.isHidden('#tl-move-l'));
""")


def test_the_speed_of_a_part(pretend):
    """Press a part, pick a speed. Its name and how busy it looks follow, and the other parts keep their pictures."""
    edit(pretend, r"""
  await open('v0'); const part = i => page.locator('.tl-part').nth(i), cuts = () => page.evaluate(() => editor.d.view.segments.length), were = await cuts(), others = () => page.evaluate(() => JSON.stringify(editor.d.view.segments.filter(s => s.at < 82)));
  assert.deepEqual(await page.locator('.tl-part b').allTextContents(), ['Slow cuts', 'Medium cuts', 'Wild cuts', 'Fast cuts', 'Medium cuts', 'Fast cuts']); assert.deepEqual(await page.locator('.tl-part small').allTextContents(), ['', '', 'Build-up', 'Drop', '', '']);
  const same = await others(); await part(1).click(); await comesUp('#tl-level'); assert(await page.isChecked('[name=tl-level][value="2"]')); assert.equal(await howMany(), 0); await page.check('[name=tl-level][value="4"]', { force: true }); assert.equal(await part(1).getAttribute('data-level'), '4', 'not shown at once'); await gets({ section: 1, level: 4 });
  assert(await cuts() > were); assert.equal(await others(), same); await part(1).focus(); await page.keyboard.press('ArrowDown'); await gets({ section: 1, level: 3 }); await page.keyboard.press('ArrowLeft'); assert.notEqual(await part(0).getAttribute('data-sel'), null); await seen('#tl-part-t >> text=Bars 1 to 2'); assert(await page.isChecked('[name=tl-level][value="1"]'));
  await page.keyboard.press('Escape'); assert.equal(await page.locator('.tl-part[data-sel]').count(), 0); await tool('cuts'); await page.click('text=Match the song'); await gets({ sections: 'auto' }); assert.equal(await part(1).getAttribute('data-level'), '2'); assert(await page.isHidden('#tl-match'), 'everything matches already'); assert.equal(await cuts(), were);
""")


def test_a_part_can_be_stretched(pretend):
    """The edge between two parts: one gets longer, the other shorter. It stops on the bars, sent once, and Undo takes it back."""
    edit(pretend, r"""
  await open('v0'); await ready(); const one = BEAT_ * 30, x = async beat => { const r = await page.locator('#tl-in').boundingBox(); return r.x + beat * one / 450 * r.width; }, edge = i => page.locator('.tl-edge').nth(i), y = async () => { const r = await page.locator('#tl-speed').boundingBox(); return r.y + r.height / 2; };
  const parts = () => page.evaluate(() => editor.parts(editor.d).map(p => [p.beats, p.level, p.name])), was = await parts(); assert.deepEqual(was.map(p => p[0]), [8, 4, 4, 8, 4, 16]);
  await pull({ x: await x(8), y: await y() }, { x: await x(4) + 5, y: await y() }, { up: false }); await comesUp('#tl-tip >> text=Bar 2'); assert.deepEqual((await parts()).slice(0, 3).map(p => p[0]), [4, 8, 4], 'the parts do not follow the hand'); assert.equal(await howMany(), 0); await page.mouse.up();
  await gets({ sections: [{ beats: 4, level: 1 }, { beats: 8, level: 2 }, { beats: 4, level: null }, { beats: 8, level: null }, { beats: 4, level: null }, { beats: 16, level: null }] }); assert(await page.isHidden('#tl-tip')); assert.deepEqual((await parts()).slice(0, 3).map(p => p[0]), [4, 8, 4]);
  await page.click('#ed-undo'); await page.waitForFunction(() => !editor.d.sending); assert.deepEqual(await parts(), was);
  // never over the next one, and the drop is found from a few dots away
  await pull({ x: await x(12), y: await y() }, { x: await x(30), y: await y() }, { up: false }); assert.deepEqual((await parts())[2].slice(0, 1), [1]); await page.mouse.up(); await ready(); await page.click('#ed-undo'); await page.waitForFunction(() => !editor.d.sending && !editor.d.view.changed);
  await pull({ x: await x(24), y: await y() }, { x: await x(20), y: await y() }); await ready(); await pull({ x: await x(16), y: await y() }, { x: await x(13), y: await y() }, { up: false }); await page.keyboard.down('Alt'); await page.mouse.move(await x(13), await y()); await comesUp('#tl-tip >> text=Bar 4, beat 2'); await page.mouse.move(await x(16) + 4, await y(), { steps: 3 }); await comesUp('#tl-tip >> text=Drop'); await page.keyboard.up('Alt'); await page.mouse.up(); await ready(); assert.equal((await parts())[3][2], 'Drop');
  // the same with the keys
  await edge(0).focus(); await page.keyboard.press('ArrowLeft'); await page.keyboard.press('Shift+ArrowLeft'); const n = await howMany(); await page.waitForFunction(() => editor.d.view.sections[0].beats === 3); assert.equal(await howMany(), n + 1);
  // and another speed right after it: the edge stays where it was moved to
  await ready(); await page.evaluate(() => { document.querySelector('.tl-edge').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })); editor.level(0, 4); }); await gets({ section: 0, level: 4 }); assert.deepEqual((await parts())[0].slice(0, 2), [4, 4]); assert.equal(await howMany(), n + 3);
""".replace("BEAT_", repr(BEAT)))


def test_split_and_join(pretend):
    edit(pretend, r"""
  await open('v0'); await ready(); await page.locator('.tl-part').nth(3).click({ position: { x: 60, y: 10 } }); await comesUp('#tl-split'); const hush = () => page.evaluate(() => editor.stop()), now = () => page.evaluate(() => editor.parts(editor.d).map(p => p.beats)); await page.waitForFunction(() => !$('tl-split').disabled);
  await hush(); await seek(207); await page.click('#tl-split'); await page.waitForFunction(() => editor.d.view.sections.length === 7); assert.deepEqual(await now(), [8, 4, 4, 4, 4, 4, 16]); assert.deepEqual((await last()).sections[3], { beats: 4, level: 3 }); // on the beat that is closest to the line
  assert.equal(await page.locator('.tl-part[data-sel]').getAttribute('data-i'), '4'); await page.check('[name=tl-level][value="0"]', { force: true }); await gets({ section: 4, level: 0 });
  await page.locator('.tl-part').nth(3).click(); await page.click('#tl-join'); await page.waitForFunction(() => editor.d.view.sections.length === 6); assert.deepEqual(await now(), [8, 4, 4, 8, 4, 16]); assert.equal(await page.evaluate(() => editor.d.view.sections[3].level), 3);
  await page.locator('.tl-part').nth(5).click(); assert(await page.isDisabled('#tl-join'), 'there is no next one');
  await hush(); await seek(0); await page.click('#tl-split'); await page.waitForFunction(() => editor.d.view.sections.length === 7); assert.deepEqual(await now(), [8, 4, 4, 8, 4, 8, 8], 'the line is somewhere else: then in the middle, on a bar'); assert.equal(await page.locator('.tl-part[data-sel]').getAttribute('data-i'), '6');
""")


def test_texts_and_artwork_in_time(pretend):
    """Drag the whole block, or one of its ends. The start, the end and the drop are kept as that, so it still fits when the video changes."""
    edit(pretend, r"""
  await art(); await put('api/videos/v0/edit', { art: { layout: 'poster', from: 331 } }); await open('v0'); await ready(); const bar = i => page.locator('.tl-bar').nth(i), px = async frame => { const r = await page.locator('#tl-in').boundingBox(); return r.x + frame / 450 * r.width; }, mid = async i => { const r = await bar(i).boundingBox(); return r.y + r.height / 2; };
  assert.deepEqual(await page.locator('.tl-bar span').allInnerTexts(), ['words 0', 'Artwork']); let y = await mid(0);
  await pull({ x: await px(450) - 6, y }, { x: await px(166) - 6 + 4, y }, { up: false }); await comesUp('#tl-tip >> text=Drop'); const n = await howMany(); await page.mouse.up(); await gets({ text: 'hook', set: { to: 'drop' } }); assert.equal(await howMany(), n + 1); assert.equal(await page.textContent('#tl-when-t'), 'Shows from the start to the drop'); assert.equal(await page.getAttribute('#tw-drop', 'aria-pressed'), 'true'); assert.equal((await thing()).frames, 166);
  y = await mid(0); await pull({ x: await px(0) + 5, y }, { x: await px(60) + 5, y }); // its tool is open now, so the rows are lower
  await page.waitForFunction(() => editor.d.view.texts[0].at > 50); near((await last()).set.from, 62, 2, 'not on a beat or a bar'); // 1 bar is 41 frames, so at this zoom it stays where the hand is
  y = await mid(1); await pull({ x: await px(400), y }, { x: await px(300), y }); await page.waitForFunction(() => !editor.d.sending); const { art: a } = await last(); assert.deepEqual(Object.keys(a), ['from', 'to']); near(a.to - a.from, 119, 1, 'it got longer'); near(a.from, 231, 8);
  y = await mid(1); await pull({ x: await px(a.from + 60), y }, { x: await px(449), y }); await page.waitForFunction(() => !editor.d.sending); assert.equal((await last()).art.to, null, 'the end is not the end'); near((await thing('art')).frames, 119, 1);
  // buttons for the same
  await seek(100); await bar(0).click({ position: { x: 40, y: 10 } }); await page.click('#tw-to'); await gets({ text: 'hook', set: { to: 100 } }); await page.click('#tw-all'); await gets({ text: 'hook', set: { from: null, to: null } }); assert.equal(await page.getAttribute('#tw-all', 'aria-pressed'), 'true'); await page.click('#tw-from'); await gets({ text: 'hook', set: { from: 100 } }); await page.click('#tw-drop'); await gets({ text: 'hook', set: { to: 'drop', from: null } }); await page.click('#tw-late'); await gets({ text: 'hook', set: { from: 'drop', to: null } }); assert.equal((await thing()).at, 166); await page.click('#tw-drop'); await gets({ text: 'hook', set: { to: 'drop', from: null } });
  await bar(1).click(); await comesUp('#ed-artwork'); assert(await page.isHidden('#ed-words'), 'the panel does not follow'); await page.check('[name=ed-start][value=drop]', { force: true }); await gets({ art: { from: 'drop', to: null } });
  await bar(0).focus(); await page.keyboard.press('Shift+ArrowRight'); await page.waitForFunction(() => editor.d.view.texts[0].at === 41); await page.locator('.tl-bar').first().dblclick({ position: { x: 60, y: 10 } }); await page.waitForFunction(() => document.activeElement === $('ed-hook'));
""")


def test_how_long_it_is(pretend):
    """15, 30 or 60 seconds, or any number. Only what the song has."""
    edit(pretend, r"""
  await it(s => { const a = s.songs[0].analysis; a.bars = 25; a.duration = 36; }); await open('v0'); await tool('song'); assert(await page.isHidden('#ed-secs')); assert(await page.isChecked('[name=ed-len][value="15"]')); assert(await page.isDisabled('[name=ed-len][value="60"]'), 'the song is shorter');
  await page.check('[name=ed-len][value="30"]', { force: true }); await gets({ seconds: 30 }); assert.match(await page.innerText('#ed-time'), /0:30$/); assert.equal(await page.inputValue('#ed-secs'), '30');
  await page.check('[name=ed-len][value=other]', { force: true }); await page.waitForFunction(() => document.activeElement === $('ed-secs')); await page.fill('#ed-secs', '22'); await page.keyboard.press('Enter'); await gets({ seconds: 22 }); assert(await page.isChecked('[name=ed-len][value=other]')); assert.match(await page.innerText('#ed-time'), /0:22$/);
  await page.fill('#ed-secs', '2'); await page.locator('#ed-secs').blur(); await gets({ seconds: 5 }); await page.fill('#ed-secs', '900'); await page.locator('#ed-secs').blur(); await gets({ seconds: 35 }); const n = await howMany(); await page.fill('#ed-secs', ''); await page.locator('#ed-secs').blur(); assert.equal(await page.inputValue('#ed-secs'), '35'); assert.equal(await howMany(), n);
""")


def test_shorter_than_the_place_it_was_at(pretend):
    """The line stood at 12 seconds, and then the video is made 8 seconds long: the time does not say 0:12 of 0:08."""
    edit(pretend, r"""
  await freeze(true); await open('v0'); await seek(360); assert.equal(await page.innerText('#ed-time'), '0:12 / 0:15');
  await tool('song'); await page.check('[name=ed-len][value=other]', { force: true }); await page.fill('#ed-secs', '8'); await page.keyboard.press('Tab'); await page.waitForFunction(() => editor.d.view.seconds === 8); assert.equal(await page.innerText('#ed-time'), '0:08 / 0:08'); assert(!await page.evaluate(() => editor.playing), 'only Enter plays it');
""")


def test_the_whole_video_can_get_another_shape(pretend):
    edit(pretend, r"""
  await it(s => { const a = s.songs[0].analysis; a.bars = 40; a.duration = 56; }); await open('v0'); await tool('cuts'); assert(await page.isHidden('#tl-whole')); await tool('cuts', 'whole');
  await page.check('[name=ed-pace][value=calm]', { force: true }); await gets({ pace: 'calm' });
  await page.selectOption('#ed-flow', 'answer'); await gets({ flow: 'answer' });
  const was = await page.evaluate(() => JSON.stringify(editor.d.view.segments)); await page.click('#ed-new'); await gets({ flow: 'other', clips: 'other' });
  assert.notEqual(await page.evaluate(() => JSON.stringify(editor.d.view.segments)), was); assert.equal(await page.inputValue('#ed-hook'), 'words 0', 'the words are gone');
  await tool('clips'); assert(await page.isHidden('#tl-ways')); await tool('clips', 'all'); await page.uncheck('#ed-trans [value="Whip past"]', { force: true }); await gets({ transitions: ['cut', 'zoom', 'flash', 'glitch', 'shake', 'fade'] });

  // the part of the song: take hold of it and slide it
  await tool('song'); await seen('text=The drop comes after 6 s'); const song = await page.locator('#ed-song').boundingBox(), count = (await sent()).length; await page.mouse.move(song.x + 20, song.y + 20); await page.mouse.down(); await page.mouse.move(song.x + song.width / 2 + 20, song.y + 20, { steps: 5 });
  const text = await page.innerText('#ed-part-t'); assert.doesNotMatch(text, /^0:00/, 'the words do not follow the hand'); assert.equal((await sent()).length, count); await page.mouse.up(); await ready();
  const { start_bar } = await last(); assert(start_bar >= 19 && start_bar <= 21, 'bar ' + start_bar); assert.equal((await sent()).length, count + 1);
  await page.focus('#ed-song'); await page.keyboard.press('ArrowRight'); await page.keyboard.press('ArrowRight'); await page.waitForTimeout(600); await ready(); assert.deepEqual((await sent()).slice(count + 1), [{ start_bar: start_bar + 2 }]);
""")


# ---- the film


def test_filters_on_their_own_video(pretend):
    """Closed at first. Open: ten little pictures of this video at the line, press one and it is on, and a slider for how strong."""
    edit(pretend, r"""
  const looks = []; page.on('request', r => /edit\/look/.test(r.url()) && looks.push(r.url())); await open('v0'); await ready(); assert(await page.isHidden('#ed-look')); await page.waitForTimeout(400); assert.equal(looks.length, 0, 'pictures that nobody sees');
  await seek(90); await tool('filter'); await page.waitForFunction(() => all('#ed-grades img').length === 10 && all('#ed-grades img').every(i => i.naturalWidth && /at=90&/.test(i.src))); await seek(200); await page.waitForFunction(() => all('#ed-grades img').every(i => /at=200&/.test(i.src)));
  assert(await page.isHidden('#ed-strong')); await page.check('[name=ed-grade][value=gritty]', { force: true }); await gets({ grade: 'gritty', amount: 1 }); assert.equal(await page.innerText('#ed-grade-t'), 'Gritty'); await comesUp('#ed-strong');
  await page.locator('#ed-amount').fill('40'); assert.equal(await page.innerText('#ed-amount-t'), '40%'); await gets({ grade: 'gritty', amount: 0.4 }); assert.equal(await page.innerText('#ed-grade-t'), 'Gritty'); assert.equal(await howMany(), 2);
  await reload(); await page.waitForFunction(() => editor.d?.view); assert(await page.isHidden('#ed-panel'), 'the page opens calm'); await tool('filter'); await page.waitForFunction(() => $('ed-amount-t').textContent === '40%'); assert(await page.isChecked('[name=ed-grade][value=gritty]')); await tool('caption'); assert(await page.isHidden('#ed-look')); // one tool at a time
""")


def test_a_new_film_takes_over_without_a_gap(pretend):
    """It plays on from the same place, and until the new one is here the old one stays and says that it is being updated."""
    edit(pretend, r"""
  await page.route('**/edit/film*', async route => { await new Promise(r => setTimeout(r, 700)); await route.continue(); }); const look = async name => { await tool('filter'); await page.check(`[name=ed-grade][value=${name}]`, { force: true }); };
  await open('v0'); await comesUp('#ed-soon'); await comesUp('#ed-pill >> text=Getting your video ready'); await comesUp('.thing'); await ready(); assert(await page.isHidden('#ed-soon')); await page.click('#tl-play'); await page.waitForFunction(() => $('ed-video').currentTime > 0.5);
  assert.equal(await page.getAttribute('#tl-play', 'aria-label'), 'Stop'); await page.evaluate(() => { $('ed-video').volume = 0.6; });
  await freeze(true); await look('mono'); await comesUp('#ed-pill >> text=Updating'); assert(await page.evaluate(() => editor.playing), 'stopped by a change');
  const old = await page.evaluate(() => $('ed-video').src), t = await page.evaluate(() => $('ed-video').currentTime); await freeze(false); await ready();
  await page.waitForFunction(() => editor.playing); assert.match(await page.evaluate(() => $('ed-video').src), /^blob:/); assert.notEqual(await page.evaluate(() => $('ed-video').src), old);
  assert(await page.evaluate(() => $('ed-video').currentTime) >= t, 'started again from the top'); await page.waitForFunction(() => editor.tune && !$('ed-video').paused); assert.deepEqual(await page.evaluate(() => [$('ed-video').muted, $('ed-video').volume]), [true, 0.6]); assert(await page.isHidden('#ed-pill')); await page.waitForFunction(() => $('ed-still').hidden);
  await page.click('#ed-undo'); await page.waitForFunction(o => $('ed-video').src === o && editor.playing, old); // the one from before is still here
  await page.locator('body').press(' '); await page.waitForFunction(() => !editor.playing); // space stops it, like in every video program

  await page.evaluate(() => { const get = window.fetch; window.fetch = async (...a) => { const r = await get(...a); if (!/\/edit$/.test(a[0]) || a[1]?.method !== 'GET') return r; const view = await r.json(); return new Response(JSON.stringify({ ...view, film: { ...view.film, state: 'failed', error: 'That clip is broken. Press Undo.' } }), { status: 200 }); }; });
  await look('warm'); await comesUp('#ed-pill >> text=That clip is broken. Press Undo.'); assert(!await page.isDisabled('#ed-undo')); await seen('#ed-big');
""")


# In this song every sample says at which second it is (in steps of 2 ms), so what the page plays can be asked where it is.
# window.takes: every stretch of the song that the page starts, with the press that it was started in. window.diary: what is heard and shown, picture by picture.
# The sound is always the song's. The film only shows the pictures, and comes when it is there: it has a level of its own.
HEARD = r"""
  const FIRST = 0.213, BAR = 4 * 60 / 174, HZ = 44100, STEP = 88, song = (() => { const n = HZ * 60, b = Buffer.alloc(44 + 2 * n); b.write('RIFF', 0); b.writeUInt32LE(36 + 2 * n, 4); b.write('WAVEfmt ', 8); b.writeUInt32LE(16, 16); b.writeUInt16LE(1, 20); b.writeUInt16LE(1, 22); b.writeUInt32LE(HZ, 24); b.writeUInt32LE(2 * HZ, 28); b.writeUInt16LE(2, 32); b.writeUInt16LE(16, 34); b.write('data', 36); b.writeUInt32LE(2 * n, 40); for (let i = 0; i < n; i++) b.writeInt16LE(Math.floor(i / STEP), 44 + 2 * i); return b; })();
  await page.route('**/api/songs/s1/audio', r => r.fulfill({ status: 200, contentType: 'audio/wav', body: song }));
  await it(s => { Object.assign(s.songs[0].analysis, { duration: 60, bars: 43 }); });
  await page.evaluate(([HZ, STEP]) => {
    window.takes = []; const { start } = AudioBufferSourceNode.prototype, { stop } = AudioScheduledSourceNode.prototype;
    AudioBufferSourceNode.prototype.start = function (at = 0, from = 0) { const c = this.context, side = this.buffer.getChannelData(0); takes.push(this.take = { c, at: Math.max(at, c.currentTime), end: Infinity, song: side[Math.round(from * this.buffer.sampleRate)] * 32768 * STEP / HZ, press: window.event?.type, late: at - c.currentTime }); return start.apply(this, arguments); };
    AudioScheduledSourceNode.prototype.stop = function (at = 0) { if (this.take) this.take.end = Math.max(at, this.context.currentTime); return stop.apply(this, arguments); };
    const { get, set } = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'muted'); Object.defineProperty(HTMLMediaElement.prototype, 'muted', { get, set(on) { if (this.id === 'ed-video' && !on && !this.paused) window.aloud = 1; set.call(this, on); }, configurable: true }); // was the film turned on?
    window.ended = []; const { finished } = editor; editor.finished = function () { ended.push([this.clock(), this.d.at]); return finished.call(this); };
    window.starts = {}; window.heard = () => { const f = $('ed-video'), d = editor.d, c = beat.ctx?.currentTime ?? 0, ear = c - (beat.ctx?.outputLatency || beat.ctx?.baseLatency || 0); if (d?.view && !d.sending) starts[d.view.film.key] = d.view.start;
      return { songs: takes.filter(t => t.c.state === 'running' && t.end > c).map(t => t.song + Math.max(0, ear - t.at)), film: !f.paused && !f.muted && !f.ended && f.readyState > 1 ? (starts[d?.source] ?? 0) + f.currentTime : null, at: d?.at, bar: d?.view && editor.slice(d).bar, c, pic: !f.paused && !f.ended && f.readyState > 1 ? (starts[d?.source] ?? 0) + f.currentTime : null, pill: $('ed-pill').hidden ? '' : $('ed-pill').textContent, still: f.paused }; };
    window.diary = []; const look = () => { diary.push(heard()); requestAnimationFrame(look); }; look();
  }, [HZ, STEP]);
  const heard = () => page.evaluate(() => new Promise(ok => requestAnimationFrame(() => ok(heard())))), level = () => page.evaluate(async () => { const all = []; while (all.length < 9) { await new Promise(requestAnimationFrame); const h = heard(); all.push((h.songs[0] ?? h.film) - h.at); } return all.sort((a, b) => a - b)[4]; }), takes = () => page.evaluate(() => takes.map(({ c, ...t }) => t)), forget = () => page.evaluate(() => { takes.length = diary.length = 0; }), second = bar => FIRST + bar * BAR;
  const plays = async (at, why) => { let is; for (let k = 0; k < 8; k++) { is = await level(); if (Math.abs(is - at) <= 0.15) return; } near(is, at, 0.15, why); }; // on a slow computer the line is a picture late now and then: not for 72 pictures
  const has = () => page.waitForFunction(() => editor.song?.sides), film = () => page.waitForFunction(() => { const h = heard(); return h.pic != null && h.songs.length === 1 && editor.d.source === editor.d.view.film.key; }), sings = () => page.waitForFunction(() => { const h = heard(); return h.songs.length === 1 && h.film == null && h.at > 0.15; });
  const quiet = async why => { await page.waitForFunction(() => !heard().songs.length && heard().film == null).catch(() => { throw new Error('still heard: ' + why); }); await page.waitForTimeout(250); const h = await heard(); assert(!h.songs.length && h.film == null, 'heard again: ' + why); };
  const inSong = async f => { await tool('song'); const r = await page.locator('#ed-song').boundingBox(); await page.mouse.click(r.x + r.width * f, r.y + r.height * 0.6); };
  const pressed = async (from, by, why, far = 0.006) => { const all = await takes(), t = all.at(-1); assert(t, 'nothing is played: ' + why); near(t.song, from, far, why); assert.equal(t.press, by, why + ': not in the press itself'); assert(t.late < 0.05, why + ': late'); }; // the last stretch that was started
  const over = async why => { // the film came in while the song was heard. That one goes on: no gap, nothing twice, and the pictures are where it is
    const odd = await page.evaluate(() => { const i = diary.findIndex(x => x.songs.length); return diary.slice(i).filter(x => x.songs.length !== 1 || x.film != null).length; }); assert(odd < 2, `${why}: a gap, or two sounds at once, in ${odd} pictures`);
    await page.waitForFunction(() => { const last = diary.slice(-12); return last.length === 12 && last.every(x => x.pic != null && Math.abs(x.pic - x.songs[0]) < 0.12); }).catch(async () => assert.fail(`${why}: another moment of the song: ${await page.evaluate(() => diary.slice(-12).map(x => (x.pic - x.songs[0]).toFixed(2)))}`)); };
  const alone = () => page.waitForFunction(() => { const h = heard(); return h.film != null && !h.songs.length; }) /* the song cannot be read: then the film is heard */, onwards = async why => assert.deepEqual(await page.evaluate(() => diary.filter((x, i) => i && x.at < diary[i - 1].at - 0.001).map(x => x.at)), [], why || 'the line went back');
"""


def hear(pretend, steps, engine=None, cover=False):
    edit(pretend, HEARD + "{" + steps + "}", engine, cover)


@with_and_without_art
def test_another_part_of_the_song_is_heard_in_the_press(pretend, cover):
    """The film for it takes a while. The song does not: it plays from the new start at once, and the film takes over at the same moment of the song."""
    hear(pretend, r"""
  await open('v0'); await ready(); await has(); await freeze(true); await forget(); await inSong(0.4); const bar = await page.evaluate(() => editor.slice(editor.d).bar); assert(bar > 5);
  await pressed(second(bar), 'pointerup', 'another start'); await sings(); await gone(bar); assert.equal((await heard()).pill, 'Updating'); assert.equal(await page.getAttribute('#tl-play', 'aria-label'), 'Stop');
  async function gone(bar) { await page.waitForFunction(() => !editor.d.sending); assert.deepEqual(await last(), { start_bar: bar }); }
  near(await level(), second(bar), 0.15, 'the line is not where the song is'); await page.waitForTimeout(400); assert.equal((await takes()).length, 1); await onwards(); assert(await page.evaluate(() => diary.every(x => x.film == null)), 'the old film is heard');
  await freeze(false); await film(); await over('the new film'); await onwards('the line went back when the film took over'); await page.waitForFunction(at => editor.d.at > at + 0.5, (await heard()).at); assert.equal((await takes()).length, 1); assert.equal((await heard()).pill, '');

  // with the arrows as well, and while it plays
  await freeze(true); await page.focus('#ed-song'); await page.keyboard.press('ArrowRight'); await pressed(second(bar + 1), 'keydown', 'with the arrow'); await page.waitForFunction(() => heard().film == null); await sings(); await freeze(false); await film();

  // where the bright piece ends lies the handle for the length. Only pressed, and not pulled, it is a place like any other
  await inSong(0.1); await film(); await page.evaluate(() => editor.stop()); await freeze(true); await forget(); const b = await page.locator('#sg-grip').boundingBox(), r = await page.locator('#ed-song').boundingBox(), far = b.x + b.width / 2; await page.mouse.click(far, b.y + b.height / 2);
  const there = await page.evaluate(() => editor.slice(editor.d).bar); near(second(there), (far - r.x) / r.width * 60, 0.75, 'not where it was pressed'); await pressed(second(there), 'pointerup', 'on the handle'); await sings(); await gone(there);
""", cover=cover)


def test_every_change_of_the_cuts_is_heard_in_the_press(pretend):
    """Length, how fast it changes, and the transitions play it at once. The filter does not start anything, and does not stop anything."""
    hear(pretend, r"""
  await open('v0'); await ready(); await has(); await freeze(true); await tool('song');
  for (const [name, by, press] of [['30 seconds', 'change', () => page.check('[name=ed-len][value="30"]', { force: true })], ['20 seconds', 'change', async () => { await page.check('[name=ed-len][value=other]', { force: true }); await page.fill('#ed-secs', '20'); await page.keyboard.press('Enter'); }]]) {
    await page.evaluate(() => editor.stop()); await forget(); await press(); await pressed(FIRST, by, name); await sings(); const { end } = (await takes()).at(-1); near(end - (await takes()).at(-1).at, parseInt(name), 0.02, 'it ends with the video'); }
  await page.evaluate(() => editor.stop()); await page.focus('#ed-song'); await page.keyboard.press('End'); await gone({ start_bar: 28 }); await page.evaluate(() => editor.stop()); await forget(); await page.check('[name=ed-len][value="30"]', { force: true }); await pressed(second(21), 'change', 'longer than the song goes on: it starts earlier'); await gone({ seconds: 30 }); await sings(); assert.equal((await heard()).bar, 21); assert.equal((await takes()).length, 1);
  await page.evaluate(() => editor.stop()); await page.focus('#ed-song'); await page.keyboard.press('Home'); await page.evaluate(() => editor.stop()); await page.check('[name=ed-len][value=other]', { force: true }); await page.locator('#ed-secs').fill('15'); await page.keyboard.press('Tab'); await gone({ seconds: 15 }); await quiet('only left the field'); async function gone(body) { for (let n = 0; n < 60 && !require('util').isDeepStrictEqual(await last(), body); n++) await page.waitForTimeout(50); assert.deepEqual(await last(), body); }
  for (const [name, where, half, sel] of [['the pace', 'cuts', 'whole', '[name=ed-pace][value=hard]'], ['a transition', 'clips', 'all', '#ed-trans input >> nth=1']]) { await tool(where, half); await page.evaluate(() => { editor.stop(); editor.seek(4); }); await forget(); await page.click(sel, { force: true }); near((await takes()).at(-1).song, FIRST + 4, 0.006, name); await sings(); }
  await page.evaluate(() => editor.stop()); await freeze(false); await ready(); await quiet('stopped for the filter'); await tool('filter'); await page.check('[name=ed-grade][value=mono]', { force: true }); await ready(); await quiet('the filter'); await page.click('#tl-play'); await film(); await page.waitForFunction(() => editor.d.at > 0.5); await page.evaluate(() => { diary.length = 0; }); await page.check('[name=ed-grade][value=warm]', { force: true }); await page.waitForFunction(() => !editor.d.sending && editor.d.source === editor.d.view.film.key); await film(); await onwards('the filter'); await page.waitForTimeout(200);
  assert(await page.evaluate(() => diary.every(x => x.songs.length || x.film != null)), 'silence while the films change');
""")


@with_and_without_art
def test_ten_quick_presses_and_only_the_last_one_counts(pretend, cover):
    """Ten other starts in three seconds, answers and films that come late. What is heard and what is shown is always the last press."""
    hear(pretend, r"""
  let free, first = new Promise(ok => { free = ok; }); await page.route('**/api/videos/v0/edit', async r => { const post = r.request().method() === 'POST', gate = post && first; if (post) first = null; const res = await r.fetch(); await (gate || new Promise(ok => setTimeout(ok, post ? 260 : 90))); await r.fulfill({ response: res }).catch(() => {}); });
  await page.route('**/edit/film*', async r => { await new Promise(ok => setTimeout(ok, 350)); await r.continue().catch(() => {}); });
  await open('v0'); await ready(); await has(); await forget(); const want = [];
  for (const f of [0.5, 0.001, 0.62, 0.3, 0.001, 0.45, 0.2, 0.6, 0.001, 0.35]) { // three times back to where it began, once while the first press is still under way
    await inSong(f); const bar = await page.evaluate(() => editor.slice(editor.d).bar); want.push(bar); await pressed(second(bar), 'pointerup', 'press ' + want.length); if (want.length === 1) { await page.waitForFunction(() => editor.d.at > 0.15); assert(await page.evaluate(() => editor.d.sending)); continue; } if (want.length === 2) free(); await page.waitForTimeout(250); await page.waitForFunction(() => editor.d.at > 0.15); await until(async () => { const h = await heard(); return h.songs.length + (h.film != null) === 1; }, 'two sounds at once'); near(await level(), second(bar), 0.15, 'the sound of another press'); assert.equal((await heard()).bar, bar, 'back to an earlier press'); }
  assert.equal(want[1], 0); await film(); await page.waitForTimeout(400); const h = await heard(), end = want.at(-1); assert(h.film == null && h.songs.length === 1, 'not only the song is heard'); assert.equal(await page.evaluate(() => editor.d.view.start_bar), end); near(await level(), second(end), 0.12, 'the film of another press');
  const both = await page.evaluate(() => { let most = 0, from = null; for (const x of diary) { if (x.songs.length + (x.film != null) === 1) from = null; else most = Math.max(most, x.c - (from ??= x.c)); } return most; }); assert(both < 0.25, 'silence, or two sounds at once: ' + both);
  const seen = await page.evaluate(() => diary.map(x => x.bar).filter((b, i, all) => b !== all[i - 1])); assert.deepEqual(seen.slice(seen[0] === want[0] ? 0 : 1), want.filter((b, i) => b !== want[i - 1]), 'something went back');
""", cover=cover)


def test_stop_stops_what_is_still_to_come_as_well(pretend):
    hear(pretend, r"""
  await open('v0'); await ready(); await has(); await freeze(true); for (const [name, stop] of [['the button', () => page.click('#tl-play')], ['space', () => page.locator('body').press(' ')], ['the picture', () => page.click('#ed-big')]]) {
    await page.evaluate(() => editor.stop()); await inSong(0.2 + 0.1 * name.length % 0.4); await sings(); await stop(); await quiet(name); }
  const at = await page.evaluate(() => editor.d.at); assert(at > 0.1, 'the line stays where it was'); await freeze(false); await ready(); await quiet('the film came later'); assert(await page.evaluate(() => $('ed-video').paused && !editor.playing)); near(await page.evaluate(() => editor.d.at), at, 0.01, 'the line'); near(await rests(), at, 0.05, 'the picture');
  await forget(); await page.click('#tl-play'); await film(); near(await page.evaluate(() => diary.find(x => x.songs.length).at), at, 0.3, 'it goes on from there'); await page.click('#tl-play'); await quiet('the film');
""")


@with_and_without_art
def test_another_speed_plays_only_that_part(pretend, cover):
    """A press on a part only opens it, and the line goes to its start. Another speed is heard at once, up to the end of the part."""
    hear(pretend, r"""
  await open('v0'); await ready(); await has(); await freeze(true); const beat = 60 / 174, from = 8 * beat, to = 12 * beat; await forget(); await page.locator('.tl-part').nth(1).click({ position: { x: 40, y: 10 } }); await page.waitForFunction(() => editor.d.tool === 'cuts' && editor.d.part === 1);
  await quiet('only opened'); assert.deepEqual(await takes(), []); near(await page.evaluate(() => editor.d.at), from, 0.03, 'its start, not where it was pressed');
  await page.check('[name=tl-level][value="4"]', { force: true }); await pressed(FIRST + from, 'change', 'another speed'); const [take] = await takes(); near(take.end - take.at, to - from, 0.03, 'only this part'); await page.waitForFunction(() => !editor.playing); await quiet('the part in another speed'); near(await page.evaluate(() => editor.d.at), from, 0.03, 'back again');
  const [end, line] = await page.evaluate(() => [ended.at(-1)[0], Math.max(...diary.map(x => x.at))]); assert(end > to - 0.06 && line < to + 0.02, /* the ear is a little behind */ `not the end of the part: it stopped at ${end}, the line went to ${line}, not ${to}`);
  // the film comes in the middle of the part: it stops at the same place
  await forget(); await page.check('[name=tl-level][value="0"]', { force: true }); await freeze(false); await page.waitForFunction(() => !editor.playing); await quiet('the film came in the part'); assert(await page.evaluate(to => Math.max(...diary.map(x => x.at)) < to + 0.05, to), 'the film went on after the part');
  // a press on the wave leaves the part, and the music goes on from there
  await ready(); await page.check('[name=tl-level][value="3"]', { force: true }); await sings(); const r = await page.locator('#tl-wave').boundingBox(); await page.mouse.click(r.x + r.width * 0.5, r.y + r.height - 4); await page.waitForFunction(() => editor.d.at > 7.9); assert(await page.evaluate(() => editor.playing));
""", cover=cover)


@with_and_without_art
def test_moving_the_line_never_starts_the_music(pretend, cover):
    """Neither a press nor sliding, on the wave, on the flag or on a part. While it plays, it goes on from the new place: the same song, just as loud."""
    hear(pretend, r"""
  await open('v0'); await ready(); await has(); const line = () => page.evaluate(() => editor.d.at); let r, low; const x = t => r.x + r.width * t / 15, wave = async () => { r = await page.locator('#tl-wave').boundingBox(); low = r.y + r.height - 4; };
  await forget(); await wave(); await page.mouse.click(x(9), low); near(await line(), 9, 0.03, 'the wave'); await page.mouse.move(x(3), low); await page.mouse.down(); await page.mouse.move(x(6), low, { steps: 6 }); await page.mouse.up(); near(await line(), 6, 0.05, 'the line goes along');
  await page.click('#tl-drop'); near(await line(), await page.evaluate(() => editor.d.view.drop_frame / 30), 0.01, 'exactly the drop'); await page.locator('.tl-pic').nth(2).click(); await tool(null); await quiet('nobody pressed Play'); assert.deepEqual(await takes(), []);

  await page.click('#tl-play'); await sings(); await wave(); const bar = await page.evaluate(() => editor.d.view.start_bar), loud = [];
  for (const t of [2, 9.5, 5, 13, 1]) {
    await page.mouse.click(x(t), low); await page.waitForFunction(at => Math.abs(takes.at(-1).song - at) < 0.12, second(bar) + t).catch(() => { throw new Error('it does not go on from ' + t); }); await sings(); loud.push(await page.evaluate(() => editor.tune.loud));
  }
  assert.equal(new Set(loud).size, 1, 'not always as loud: ' + loud); const [both, film] = await page.evaluate(() => [Math.max(...diary.map(x => x.songs.length)), diary.filter(x => x.film != null).length]); assert.deepEqual([both, film], [1, 0], 'two sounds at once, or the film with a level of its own'); await page.click('#tl-play'); await quiet('stopped');
""", cover=cover)


def test_the_drop_is_tried_first_and_then_everything_goes_with_it(pretend):
    hear(pretend, r"""
  await art({ begin: 3, over: { layout: 'center', from: 331 } }); await open('v0'); await ready(); await has(); assert.deepEqual(await page.evaluate(() => editor.d.view.slide), [-3, 3]);
  const box = await page.locator('#tl-in').boundingBox(), one = BAR * 30 / 450 * box.width, flag = async () => { const b = await page.locator('#tl-drop').boundingBox(); return { x: b.x + 14, y: b.y + b.height / 2 }; }, drop = () => page.evaluate(() => $('tl-drop').t), by = () => page.evaluate(() => editor.d.trial?.by ?? null);
  const drag = async bars => { const at = await flag(); await pull(at, { x: at.x + bars * one, y: at.y }); }, was = await drop(), first = await flag();
  await drag(2); await comesUp('#ed-ask'); assert.equal(await by(), 2); near(await drop(), was + 2 * BAR, 0.03, 'whole bars'); assert.match(await page.innerText('#dr-say'), /^The drop comes 2 bars later\s+New clips fill the start$/); assert(await page.isHidden('#ed-bar')); assert.equal(await howMany(), 0, 'nobody said yes');
  // heard before anything is made: the build-up, and then the drop where it would be
  await forget(); await page.click('#dr-play'); await sings(); const from = was + 2 * BAR - 3 * BAR; await pressed(second(3 - 2) + from, 'click', 'before the drop', 0.03); await page.click('#dr-play'); await quiet('stopped');
  await seek(20); await comesUp('#ed-gap >> text=New clips go here'); await seek(200); await page.waitForSelector('#ed-gap', { state: 'hidden' }); await page.waitForFunction(b => Math.abs($('ed-video').currentTime - (200 / 30 - 2 * b)) < 0.05, BAR); // the pictures go along
  await page.click('#dr-back'); assert.equal(await by(), null); near((await flag()).x, first.x, 1, 'not back'); await comesUp('#ed-bar'); assert.equal(await howMany(), 0);

  await drag(1); await page.click('#dr-late'); await page.click('#dr-early'); await page.click('#dr-late'); assert.equal(await by(), 2); await page.click('#dr-use'); await page.waitForFunction(() => !editor.d.trial && editor.d.view.start_bar === 1); await gets({ slide: 2 }); near(await drop(), was + 2 * BAR, 0.04, 'not where it was accepted');
  assert.equal((await thing('art')).at, 405, 'the artwork stays behind'); /* it goes along, but not out of the video */ await comesUp('#ed-bar'); await page.click('#ed-undo'); await page.waitForFunction(() => editor.d.view.start_bar === 3); near(await drop(), was, 0.02, 'Undo');
  // Back on a phone closes the question, and not the editor
  await drag(1); assert.equal(await by(), 1); assert.equal(await page.evaluate(() => phoneBack()), true); assert.equal(await by(), null); near(await drop(), was, 0.02, 'Back'); assert.match(await page.evaluate(() => location.hash), /edit\/v0/);
  // with a tool open that shows the rows from close by: as far as the finger goes, and the same way
  for (const go of [1, -1]) { await tool('clips', 'clip'); await page.evaluate(() => editor.use('clips', editor.clipAt(editor.d))); await page.waitForFunction(() => editor.d.zoom > 2); const at = await flag(); await pull(at, { x: at.x + go * one, y: at.y }); assert.equal(await by(), go, 'another way than the finger'); await page.click('#dr-back'); }
  // too far: as far as there is song and build-up. With the keys too, and Escape puts it back
  await drag(-6); assert.equal(await by(), -3); assert(await page.isDisabled('#dr-early')); await page.keyboard.press('Escape'); assert.equal(await by(), null); await page.focus('#tl-drop'); await page.keyboard.press('ArrowRight'); await comesUp('#ed-ask'); assert.equal(await by(), 1); await page.click('#ed-undo'); assert.equal(await by(), null, 'Undo puts it back too');
  // going on is a yes
  await drag(1); await page.click('#ed-go'); await comes('#review/post'); assert.deepEqual((await sent()).at(-1), { slide: 1 });
""")


def test_the_music_comes_up_and_goes_away(pretend):
    hear(pretend, r"""
  await open('v0'); await ready(); await has(); await tool('song'); assert.deepEqual(await page.$$eval('.ed-fades output', all => all.map(o => o.textContent)), ['Off', 'Off']);
  await page.fill('#fd-in', '2'); assert.equal(await page.innerText('#fd-in-t'), '2 s'); await gets({ fade: { in: 2 } }); await page.fill('#fd-out', '3.5'); await gets({ fade: { out: 3.5 } }); assert.deepEqual(await page.evaluate(() => editor.d.view.fade), { in: 2, out: 3.5 });
  const loud = t => page.evaluate(async t => { editor.playFrom(t); await new Promise(ok => setTimeout(ok, 250)); const T = editor.tune, at = editor.clock(), is = T.fades.reduce((all, g) => all * g.gain.value, 1); editor.stop(); return [at, is]; }, t);
  for (const [t, want] of [[0.6, at => at / 2], [6, () => 1], [13, at => (15 - at) / 3.5]]) { const [at, is] = await loud(t); near(is, want(at), 0.06, `at ${at}`); }
  await page.click('#ed-undo'); await page.waitForFunction(() => editor.d.view.fade.out === 0); assert.equal(await page.innerText('#fd-out-t'), 'Off');
  // taken back while it plays: what is heard goes along
  await page.fill('#fd-out', '5'); await gets({ fade: { out: 5 } }); await page.evaluate(() => editor.playFrom(9)); await sings(); await page.click('#ed-undo'); await page.waitForFunction(() => editor.d.view.fade.out === 0 && !editor.d.sending); await page.waitForFunction(() => editor.clock() > 11.5);
  near(await page.evaluate(() => editor.tune.fades.reduce((all, g) => all * g.gain.value, 1)), 1, 0.01, 'it still gets quieter'); await page.evaluate(() => editor.stop());
""")


def test_nothing_is_heard_after_leaving(pretend):
    """Back, another video, posting, and another sound on the page. Not the song, and not a film that comes later."""
    hear(pretend, r"""
  let round = 0; const play = async () => { await page.evaluate(() => scrollTo(0, 0)); await freeze(true); await inSong([0.3, 0.55, 0.15, 0.42][round++]); await sings(); };
  await open('v0'); await ready(); await has(); await play(); await page.click('#ed-back'); await quiet('Back'); await freeze(false); await quiet('Back, and the film is ready'); assert(await page.evaluate(() => !editor.playing));
  await open('v0'); await ready(); await has(); await play(); await page.evaluate(() => editor.open('v1')); await quiet('another video'); await freeze(false); await page.waitForFunction(() => editor.d?.id === 'v1' && editor.d.view); await ready(); await quiet('the other one is ready');
  await open('v0'); await ready(); await has(); await play(); await page.evaluate(() => { location.hash = '#review/post'; }); await quiet('posting'); await freeze(false);
  await open('v0'); await ready(); await has(); await play(); await page.evaluate(() => stopVideos()); await quiet('another sound on the page'); await freeze(false); await ready(); await quiet('and its film is ready');
""")


def test_a_refusal_goes_back_to_what_is_there(pretend):
    """The program says no: its sentence, the old start, and the song goes on in the old part."""
    hear(pretend, r"""
  await open('v0'); await ready(); await has(); await answer('/api/videos/v0/edit', 409, { error: 'That part of the song is too short.' }); await forget(); await inSong(0.5); assert((await takes())[0].song > 10, 'the press plays the new part'); await seen('text=That part of the song is too short.'); await page.waitForFunction(() => { const h = heard(), now = h.songs[0] ?? h.film; return h.bar === 0 && h.songs.length + (h.film != null) === 1 && Math.abs(now - h.at - 0.213) < 0.15; }); assert(await page.evaluate(() => editor.playing));
  const wrong = await page.evaluate(() => { const no = diary.filter(x => x.bar === 0 && x.songs.some(s => s - x.at > 5)); return no.length ? no.at(-1).c - no[0].c : 0; }); assert(wrong < 0.12, 'the part that was refused goes on: ' + wrong);
""")


def test_a_refusal_without_the_song_goes_back_to_the_film(pretend):
    """The song cannot be read, so only the film is heard. The program says no to another part: the old film goes on, Play is not left on in silence."""
    hear(pretend, r"""
  await page.unroute('**/api/songs/s1/audio'); await page.route('**/api/songs/s1/audio', r => r.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"gone"}' })); await open('v0'); await page.waitForFunction(() => editor.song?.lost); await ready(); await page.click('#tl-play'); await alone();
  await answer('/api/videos/v0/edit', 409, { error: 'That part of the song is too short.' }); await inSong(0.5); await seen('text=That part of the song is too short.'); await forget(); await alone(); assert.equal((await heard()).bar, 0); near(await level(), second(0), 0.15, 'the film and the line'); assert(await page.evaluate(() => editor.playing)); await page.click('#tl-play'); await quiet('stopped');
""")


def test_the_song_goes_on_when_the_film_fails(pretend):
    hear(pretend, r"""
  await open('v0'); await ready(); await has(); await page.evaluate(() => { const get = window.fetch; window.fetch = async (...a) => { const r = await get(...a); if (!/\/edit$/.test(a[0])) return r; const view = await r.json(); return new Response(JSON.stringify({ ...view, film: { ...view.film, state: 'failed', error: 'That clip is broken. Press Undo.' } }), { status: 200 }); }; });
  await forget(); await inSong(0.4); await comesUp('#ed-pill >> text=That clip is broken. Press Undo.'); await sings(); assert.equal((await takes()).length, 1); const { at } = await heard(); await page.waitForFunction(at => editor.d.at > at + 0.5, at); await onwards(); await page.click('#tl-play'); await quiet('stopped');
""")


def test_the_song_goes_on_when_the_film_cannot_be_read(pretend):
    hear(pretend, r"""
  await open('v0'); await ready(); await has(); await page.route('**/edit/film*', r => r.fulfill({ status: 200, contentType: 'video/mp4', body: 'no film' })); await forget(); await inSong(0.4); await seen("text=This video won't play here. Press New version to make it again."); await sings(); const { at } = await heard(); await page.waitForFunction(at => editor.d.at > at + 0.5, at); await onwards(); assert.equal((await takes()).length, 1);
  await page.click('#tl-play'); await quiet('stopped');
""")


def test_browsers_with_their_own_ideas_about_sound(pretend):
    """Seen in WebKit: a clock of the sound card that is seconds away, a film that turns its own sound on, that starts late, and another speed that does not help."""
    hear(pretend, r"""
  await page.evaluate(() => { const { getOutputTimestamp } = AudioContext.prototype; AudioContext.prototype.getOutputTimestamp = function () { const t = getOutputTimestamp.call(this); return { contextTime: t.contextTime, performanceTime: 2 * performance.now() + 4000 }; }; });
  await open('v0'); await ready(); await has(); await freeze(true); await inSong(0.4); await sings(); const now = await heard(); await page.waitForFunction(at => editor.d.at > at + 0.4, now.at); await freeze(false); await film(); await over('another clock'); await onwards(); await page.click('#tl-play');
  await page.evaluate(() => { const f = $('ed-video'), { set, get } = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'playbackRate'); Object.defineProperty(f, 'playbackRate', { get() { return get.call(f); }, set() { set.call(f, 1); }, configurable: true }); const { play, pause } = HTMLMediaElement.prototype; let timer = 0, going; f.play = () => { if (!timer) going = new Promise(ok => { timer = setTimeout(() => { timer = 0; ok(play.call(f)); }, 250); }); return going; }; f.pause = () => { clearTimeout(timer); timer = 0; pause.call(f); }; const still = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'paused').get; Object.defineProperty(f, 'paused', { get() { return !timer && still.call(f); } }); window.loud = 0; f.addEventListener('playing', () => { if (editor.tune && !loud++) f.muted = false; }); });
  await page.check('[name=ed-len][value="30"]', { force: true }); await page.evaluate(() => { editor.stop(); loud = 0; }); await freeze(true); await inSong(0.2); await page.waitForFunction(() => loud); await page.waitForTimeout(500); assert(await page.evaluate(() => $('ed-video').muted), 'both are heard'); await sings(); await page.evaluate(() => { diary.length = 0; }); await freeze(false); await film(); await over('without another speed');
""")


def test_a_film_that_starts_late_does_not_pull_the_sound_back(pretend):
    """play() is one thing, the first picture that moves another: up to half a second later. The pictures get to where the song is, and stay there. The film and the clock are made up here, so it does not matter how fast this computer is."""
    edit(pretend, r"""
  const all = await page.evaluate(() => {
    const el = $('ed-video'), { setTimeout: later } = window, found = []; let now = 0, timers = [], cur, speed, stands, there, moves; // in seconds
    window.setTimeout = (f, ms) => timers.push([now + ms / 1000, f]); performance.now = () => now * 1000;
    for (const [name, is] of Object.entries({ duration: { get: () => 30 }, readyState: { get: () => 4 }, muted: { value: true, writable: true }, seeking: { get: () => now < there }, paused: { get: () => stands }, currentTime: { get: () => cur, set(t) { cur = t; there = now + 0.03; } }, playbackRate: { get: () => speed, set(x) { if (el.obeys) speed = x; } } })) Object.defineProperty(el, name, { ...is, configurable: true });
    el.play = () => { if (stands) { stands = false; moves = now + el.needs; } return Promise.resolve(); }; el.pause = () => { stands = true; };
    for (const obeys of [true, false]) for (const needs of [0.05, 0.2, 0.3, 0.4, 0.5]) for (const pictures of [120, 60, 30]) {
      now = there = moves = 0; timers = []; speed = 1; stands = true; Object.assign(el, { obeys, needs, muted: true }); let off = 0;
      const it = Object.assign(Object.create(editor), { late: 0.03, fits: () => true, on: { film: false }, tune: { since: 0, look: 0, sum: 0, steady: 0, lead: 0.13 } }); el.currentTime = 0.13;
      for (let n = 1; now < 12; n++) { now = n / 960; if (!stands && now >= moves && now >= there) cur += speed / 960; const due = timers.filter(t => t[0] <= now); timers = timers.filter(t => t[0] > now); for (const [, f] of due) f(); if (n % (960 / pictures) === 0) it.march({ source: 'a film' }, now); if (now > 10) off = Math.max(off, Math.abs(cur - now)); }
      found.push({ obeys, needs, pictures, off });
    }
    window.setTimeout = later; delete performance.now; for (const name of ['duration', 'readyState', 'muted', 'seeking', 'paused', 'currentTime', 'playbackRate', 'play', 'pause']) delete el[name]; return found;
  });
  assert.equal(all.length, 30); for (const x of all) assert(x.off < 0.085, 'the pictures are not where the song is: ' + JSON.stringify(x));
""")


def test_the_film_is_never_heard(pretend):
    """It has a level of its own, so the sound went up and down with every jump, and Safari stops a video that turns its sound on outside a press."""
    hear(pretend, r"""
  await open('v0'); await ready(); await has(); await page.evaluate(() => { window.aloud = 0; });
  for (const f of [0.4, 0.2]) { await forget(); await freeze(true); await inSong(f); await sings(); await freeze(false); await film(); await over('the new film'); assert.equal((await takes()).length, 1, 'the song began again'); await plays(second((await heard()).bar), 'another moment of the song'); await page.click('#tl-play'); await quiet('stopped'); }
  await page.click('#tl-play'); await film(); assert.equal(await page.evaluate(() => aloud), 0);
""")


def test_a_song_that_is_not_there_yet_and_one_that_never_comes(pretend):
    """Pressed while the song is still being read: it is heard as soon as it is there. Without the song, the film plays when it is ready, and Stop still stops that."""
    hear(pretend, r"""
  let sing; const held = new Promise(ok => { sing = ok; }); await page.route('**/api/songs/s1/audio', async r => { await held; await r.fallback(); }); await open('v0'); await ready(); await freeze(true); await inSong(0.4); assert(await page.evaluate(() => editor.playing && !editor.song?.sides)); assert.equal((await takes()).length, 0); assert((await heard()).film == null, 'the old film is heard'); sing(); await sings(); const bar = await page.evaluate(() => editor.d.view.start_bar); near((await takes())[0].song, second(bar), 0.01, 'from the start'); await page.click('#tl-play'); await freeze(false); await quiet('stopped');
  await page.unroute('**/api/songs/s1/audio'); await page.route('**/api/songs/s1/audio', r => r.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"gone"}' })); await page.evaluate(() => { editor.song = null; editor.paint(); }); await page.waitForFunction(() => editor.song?.lost); await forget();
  await freeze(true); await inSong(0.6); await page.waitForTimeout(300); assert(await page.evaluate(() => editor.playing), 'it gave up'); await until(async () => (await heard()).pill === 'Updating', 'nothing says that it is on its way'); assert.equal((await heard()).at, 0, 'the line waits'); await freeze(false); await alone(); await page.waitForFunction(() => diary.some(x => x.film != null)); near(await page.evaluate(() => diary.find(x => x.film != null).at), 0, 0.4, 'the film from its start'); await page.click('#tl-play'); await quiet('stopped');
  await freeze(true); await inSong(0.2); await page.waitForTimeout(100); await page.click('#tl-play'); await freeze(false); await ready(); await quiet('stopped while it waited'); assert.equal((await takes()).length, 0);
  // the film of the part before has its first picture when another part was pressed already: that is not the one to play
  await page.evaluate(() => { window.come = null; addEventListener('loadeddata', e => { if (come || !e.isTrusted || e.target.id !== 'ed-video') return; e.stopImmediatePropagation(); come = () => e.target.dispatchEvent(new Event('loadeddata')); }, true); }); await inSong(0.35); await page.waitForFunction(() => come); await freeze(true); await forget(); await inSong(0.5); await page.evaluate(() => come()); await page.waitForTimeout(300);
  assert(await page.evaluate(() => editor.playing && diary.every(x => x.film == null && x.at === 0)), 'the film of the part before is heard'); await freeze(false); await alone(); assert(await page.evaluate(() => editor.fits(editor.d)), 'another film'); await plays(second((await heard()).bar), 'another moment of the song'); await page.click('#tl-play'); await quiet('stopped');
""")


def test_watched_is_only_what_was_really_played(pretend):
    """One part five times, or the old film under a new part of the song, is not the whole video. The right film to its end is."""
    hear(pretend, r"""
  await open('v0'); await ready(); await has(); await tool('cuts', 'part'); const counted = () => page.evaluate(() => (editor.d.played?.size || 0) / 4);
  for (let n = 0; n < 2; n++) { await page.evaluate(() => editor.playPart(0)); await film(); await page.waitForFunction(() => !editor.playing); } assert(await counted() < 3.6, 'the same part twice: ' + await counted()); assert(await counted() > 1.5, 'the part does not count at all');
  await page.click('#ed-done'); await freeze(true); await inSong(0.4); await sings(); await page.waitForTimeout(900); assert.equal(await counted(), 0, 'the old film counts'); assert(!await page.evaluate(() => editor.d.watched === editor.d.turn)); await freeze(false); await film(); await page.waitForFunction(() => (editor.d.played?.size || 0) / 4 > 0.7);
""")


def test_the_place_on_the_line_is_the_last_one_that_was_pressed(pretend):
    """Pressed while the film was not there yet. The next jump goes where it should, and not back to that old place."""
    edit(pretend, r"""
  await freeze(true); await page.evaluate(() => editor.open('v0')); await page.waitForFunction(() => editor.d?.view); await page.focus('#tl-wave'); await page.keyboard.press('PageUp'); await page.keyboard.press('Home'); await freeze(false); await ready();
  await page.focus('#tl-wave'); await page.evaluate(() => { window.jumps = 0; $('ed-video').addEventListener('seeked', () => jumps++); }); await page.keyboard.press('PageUp'); await page.waitForFunction(() => jumps && !$('ed-video').seeking); await page.waitForTimeout(100); near(await rests(), 4 * 60 / 174, 0.05, 'jumped back'); assert(await page.evaluate(() => $('ed-video').currentTime) > 1);
  // a new film while it plays: the first picture of it does not flash up before the place is found
  await page.evaluate(() => { window.starts = []; $('ed-video').addEventListener('play', () => $('ed-video').paused || starts.push($('ed-video').seeking && $('ed-still').hidden)); }); await page.click('#tl-play'); await page.waitForFunction(() => $('ed-video').currentTime > 2); await tool('filter'); await page.check('[name=ed-grade][value=mono]', { force: true });
  await page.waitForFunction(() => starts.length > 1 && editor.playing); assert(!await page.evaluate(() => starts.some(Boolean)), 'a flash'); await page.waitForFunction(() => $('ed-still').hidden);
""")


def test_a_change_from_before_is_still_there(pretend):
    """The program keeps what was changed when the page is loaded again: the film shows it, not the old video."""
    edit(pretend, r"""
  await freeze(true); await put('api/videos/v0/edit', { grade: 'mono', amount: 1 }); await open('v0'); await comesUp('#ed-pill >> text=Getting your video ready'); await freeze(false); await ready(); assert.match(await page.evaluate(() => $('ed-video').src), /^blob:/);
  await tool('filter'); assert(await page.isChecked('[name=ed-grade][value=mono]')); assert(!await page.isDisabled('#ed-undo'));
""")


def test_going_on_saves_and_does_not_wait(pretend):
    """Next goes to "Where and when" right away. The finished videos are made meanwhile."""
    edit(pretend, r"""
  await it(s => { s.posts = []; s.slow = 2; }); await open('v0'); await tool('filter'); await page.check('[name=ed-grade][value=cold]', { force: true }); await stands('Saved'); await ready();
  await freeze(true); await page.click('#ed-go'); await comes('#review/post'); assert(await page.evaluate(() => making(videoOf('v0')))); assert.equal((await asked('/api/videos/v0/edit/save')).length, 1);
  assert.equal(await page.innerText('#p-title'), '3 videos, one a day'); await comesUp('#p-still >> text=Still finishing your videos.'); await freeze(false); await comesUp('#p-still >> text=Your videos are finished.'); assert.equal(await where(), '#review/post');

  // saved before its film was there: the video is made all the same, and who comes back meanwhile stays
  await open('v0'); await tool('filter'); await freeze(true); await page.check('[name=ed-grade][value=warm]', { force: true }); await page.waitForFunction(() => !editor.d.sending); await page.click('#ed-go'); await comes('#review/post'); await comesUp('#p-still >> text=Still finishing');
  await open('v0'); await says(''); assert(!await page.isDisabled('#ed-go')); await comesUp('#ed-pill >> text=Getting your video ready'); await freeze(false); await ready(); await page.waitForFunction(() => videoOf('v0').status === 'ready'); await page.evaluate(() => refresh()); assert.equal(await where(), '#review/edit/v0', 'it went on by itself');

  // not before every one of them has its cuts, for until then there is nothing to watch
  await it(s => { Object.assign(s.videos[1], { status: 'queued', planned: false }); }); assert(await page.isDisabled('#ed-go')); await it(s => { Object.assign(s.videos[1], { status: 'rendering', planned: true }); }); assert(!await page.isDisabled('#ed-go'));
  await it(s => { Object.assign(s.videos[2], { status: 'failed', error: 'A clip was gone.' }); }); await page.click('#ed-go'); await comes('#review/post'); await comesUp("text=1 video didn't work. You find it in Review."); assert.equal(await page.innerText('#p-title'), '2 videos, one a day'); await it(s => { for (const v of s.videos) v.status = 'ready'; });

  // just this one
  await open('v1'); await page.click('#ed-more'); await page.click('text=Post just this one'); await comes('#review/post'); await comesUp('#p-title >> text=/^1 video$/'); assert.equal((await asked('/api/videos/v1/edit/save')).length, 0);
""")


def test_no_picture_of_the_video_before(pretend):
    """On to the next video while its film is still being made: the little pictures of the filters wait, and do not show the other one."""
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); await ready(); await tool('filter'); const shown = () => page.evaluate(() => all('#ed-grades img').filter(i => i.offsetParent && getComputedStyle(i).visibility === 'visible').map(i => i.getAttribute('src')));
  await page.waitForFunction(() => all('#ed-grades img').length === 10 && all('#ed-grades img').every(i => i.naturalWidth)); assert.equal((await shown()).length, 10);
  await freeze(true); await page.click('#ed-next'); await comes('#review/edit/v1'); await page.waitForFunction(() => editor.d.view); await tool('filter'); assert.deepEqual((await shown()).filter(src => !/videos\/v1\//.test(src)), []);
  await freeze(false); await ready(); await page.waitForFunction(() => all('#ed-grades img').every(i => /videos\/v1\//.test(i.src) && i.naturalWidth)); assert.equal((await shown()).length, 10);
""")


def test_an_older_video_is_made_again_once_it_is_off_the_calendar(pretend):
    """Its words are not in the middle. On the calendar it stays as it is, and cancelled to be planned anew it went out the same again."""
    edit(pretend, r"""
  await it(s => { s.videos[0].unsaved = false; s.videos[2].unsaved = true; }); await at('calendar'); await page.waitForTimeout(300); assert.equal((await asked('/api/videos/v2/edit/save')).length, 0, 'while its posts wait');
  await it(s => { for (const p of s.posts) if (p.video_id === 'v2') p.status = 'cancelled'; }); await page.waitForFunction(() => !videoOf('v2').unsaved);
  await page.evaluate(() => refresh()); await at('review'); await page.waitForTimeout(300); assert.equal((await asked('/api/videos/v2/edit/save')).length, 1, 'once');
""")


def test_the_arrows_keep_what_was_changed(pretend):
    edit(pretend, r"""
  await open('v0'); assert(await page.isDisabled('#ed-prev')); await tool('text'); await page.fill('#ed-hook', 'typed and gone'); await page.click('#ed-next'); await comes('#review/edit/v1'); await seen('text=Video 2 of 3');
  await page.waitForFunction(() => videoOf('v0').hook === 'typed and gone'); assert.deepEqual(await sent(), [{ text: 'hook', set: { text: 'typed and gone' } }]); assert.equal((await asked('/api/videos/v0/edit/save')).length, 1);
  assert.equal(await page.inputValue('#ed-hook'), 'words 1');
  await tool('caption'); await page.fill('#ed-cap', 'only the second'); await at('calendar'); await page.waitForFunction(() => videoOf('v1').captions.tiktok.caption === 'only the second'); assert.equal((await asked('/api/videos/v1/edit/save')).length, 0, 'made again for a caption');
  await open('v1'); await tool('caption'); assert.equal(await page.inputValue('#ed-cap'), 'only the second'); await page.click('#ed-back'); assert.equal(await where(), '#calendar'); // back to where it was opened from

  // a video that is deleted takes its changes with it, without a word about saving them
  await open('v1'); await tool('filter'); await page.check('[name=ed-grade][value=mono]', { force: true }); await page.click('#ed-more'); await page.click('#ed-del'); await page.click('#ask-yes'); await comesUp('#toast >> text=Video deleted'); await page.waitForTimeout(300); assert.equal(await page.innerText('#toast'), 'Video deleted');
  assert.equal((await asked('/api/videos/v1/edit/save')).length, 0);

  // when the program says no, it is told and nothing is lost
  await open('v0'); await answer('/api/videos/v0/edit/save', 500, { error: 'The disk is full. Make some room, then press Next.' }); await tool('text'); await page.fill('#ed-hook', 'typed again'); await page.click('#ed-go');
  await comesUp('.err >> text=The disk is full.'); assert.equal(await where(), '#review/edit/v0'); assert.equal(await page.inputValue('#ed-hook'), 'typed again');
""")


# ---- caption, tags, the others, the cover


def test_one_caption_or_one_for_each_place(pretend):
    """One caption for every app, and a tick to take off for whoever wants different ones."""
    edit(pretend, r"""
  await open('v0'); await tool('caption'); await seen('text=Same for every app'); assert(await page.isChecked('#ed-same')); assert(await page.isHidden('#ed-tabs')); await page.fill('#ed-cap', 'everywhere'); await page.locator('#ed-cap').blur(); await stands('Saved');
  assert.equal((await patch()).captions.all.caption, 'everywhere'); assert.equal((await patch()).same, true);
  await page.uncheck('#ed-same', { force: true }); await page.check('#ed-tabs [value=instagram]', { force: true }); await page.fill('#ed-cap', 'only for pictures'); await page.locator('#ed-cap').blur(); await stands('Saved');
  const { same, captions } = await patch(); assert.equal(same, false); assert.deepEqual(['tiktok', 'instagram', 'youtube', 'facebook'].map(p => captions[p].caption), ['everywhere', 'only for pictures', 'everywhere', 'everywhere']);
  assert.deepEqual(await asked('/api/settings'), [{ same_caption: false }]); await page.check('#ed-tabs [value=tiktok]', { force: true }); assert.equal(await page.inputValue('#ed-cap'), 'everywhere');
  await page.check('#ed-tabs [value=instagram]', { force: true }); await page.click('text=Same for every app'); await page.waitForFunction(() => videoOf('v0').captions.facebook.caption === 'only for pictures', null, { timeout: 4000 }).catch(() => assert.fail('not the one that was on the page')); assert(await page.isHidden('#ed-tabs'));

  await page.click('#ed-keep'); await comesUp('text=New videos start with this'); assert.equal((await patch()).keep, true); await page.fill('#ed-cap', 'x'); await seen('text=Use for new videos');
  // a video that has different ones never says that they are the same
  await it(s => { const c = s.videos[1].captions; s.videos[1].captions = { ...c, facebook: { title: '', caption: 'with the link' } }; }); await open('v1'); await tool('caption'); assert(!await page.isChecked('#ed-same')); await seen('#ed-tabs');
""")


def test_late_news_does_not_put_the_captions_together_again(pretend):
    """The page asks how things are all the time. An answer from just before the tick was taken off must not put it back:
    then what is typed for one place goes to all of them."""
    edit(pretend, r"""
  await open('v0'); await tool('caption'); let hold = null, patchWait = 0; await page.route('**/api/state', async r => { const res = await r.fetch(); if (hold != null) { const ms = hold; hold = null; await new Promise(ok => setTimeout(ok, ms)); } await r.fulfill({ response: res }); });
  await page.route('**/api/videos/v0', async r => { await new Promise(ok => setTimeout(ok, patchWait)); await r.continue(); }); const apart = async () => !await page.isChecked('#ed-same');
  for (const [news, answer] of [[100, 400], [500, 0]]) { // the news comes before the answer, and after it
    if (await apart()) { await page.check('#ed-same', { force: true }); await stands('Saved'); await it(s => { s.settings.same_caption = true; }); }
    await page.evaluate(() => { lastText = ''; }); hold = news; patchWait = answer; await page.evaluate(() => { news = refresh(); }); await page.waitForTimeout(50);
    await page.uncheck('#ed-same', { force: true }); await put('state', { settings: { ...(await page.evaluate(() => S.settings)), same_caption: false } });
    await page.evaluate(() => news); await page.waitForFunction(() => !editor.d.saving); await page.waitForTimeout(100); assert(await apart(), `news after ${news} ms, answer after ${answer} ms`); await seen('#ed-tabs');
  }
""")


def test_the_cover_is_still_there_after_a_look_at_the_next_video(pretend):
    """While 7 videos are being made: to the next one, that is not ready, and back."""
    edit(pretend, r"""
  await it(s => { Object.assign(s.videos[1], { status: 'queued', progress: 0 }); }); await open('v0'); await tool('cover'); await comesUp('#cv-img');
  await page.click('#ed-next'); await comes('#review/edit/v1'); assert(await page.isHidden('#cv-img')); await page.click('#ed-prev'); await comes('#review/edit/v0'); await page.waitForFunction(() => editor.d.view); await tool('cover'); await comesUp('#cv-img');
""")


def test_tags_for_youtube(pretend):
    edit(pretend, r"""
  await it(s => { const c = s.videos[0].captions; s.videos[0].captions = { ...c, youtube: { title: 'Nova - Night Bus', caption: 'Night #dnb', tags: ['Nova', 'Night Bus', 'dnb'] } }; }); await open('v0'); await tool('caption', 'youtube'); assert.equal(await page.inputValue('#ed-title'), 'Nova - Night Bus'); await seen('#ed-post >> text=Nova - Night Bus'); // under the video, like people see it
  const shown = () => page.$$eval('#ed-tags .tag span', all => all.map(e => e.textContent)), kept = async () => { await stands('Saved'); return (await patch()).captions.youtube.tags; }; assert.deepEqual(await shown(), ['Nova', 'Night Bus', 'dnb']);
  await page.click('[aria-label="Take off dnb"]'); await page.fill('#ed-tag', '#night drive'); await page.keyboard.press('Enter'); await page.keyboard.type('One, nova, <two>,'); assert.deepEqual(await shown(), ['Nova', 'Night Bus', 'night drive', 'One', 'two']);
  assert.deepEqual(await kept(), ['Nova', 'Night Bus', 'night drive', 'One', 'two']); assert.equal(await page.evaluate(() => document.activeElement.id), 'ed-tag', 'cannot type on');
  await page.keyboard.type('left in the box'); await page.locator('#ed-tag').blur(); assert.equal((await kept()).at(-1), 'left in the box');
  const paste = text => page.evaluate(t => { const data = new DataTransfer(); data.setData('text/plain', t); $('ed-tag').focus(); $('ed-tag').dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true })); }, text);
  await paste('jump up\r\nneuro; NOVA\n#roller #steppers\n'); assert.deepEqual((await shown()).slice(6), ['jump up', 'neuro', 'roller', 'steppers'], 'a list with one tag in each line'); for (let i = 0; i < 4; i++) await page.locator('#ed-tags .tag button').last().click();

  await page.fill('#ed-tag', 'x'.repeat(101)); await page.keyboard.press('Enter'); await seen('text=That tag is too long.'); assert.equal((await shown()).length, 6);
  await page.fill('#ed-tag', Array.from({ length: 30 }, (_, i) => 'a longer tag nr ' + i).join()); await page.keyboard.press('Enter'); await seen('text=That is more than YouTube takes.'); assert.equal((await shown()).length, 6); await page.fill('#ed-tag', '');

  await page.fill('#ed-title', ''); await seen('text=YouTube needs a title.'); await page.fill('#ed-title', 'Another title'); await stands('Saved'); assert.equal((await patch()).captions.youtube.title, 'Another title');
""")


def test_the_same_for_the_other_videos(pretend):
    """Each thing has a button of its own, so the tags can go to all of them while every video keeps its title."""
    edit(pretend, r"""
  await art(); await open('v0'); const all3 = what => page.locator(`[data-share=${what}] >> visible=true`), shares = () => asked('/api/videos/v0/share'), others = ['v1', 'v2'], reads = async what => (await all3(what).innerText()).replace(/\s+/g, ' ').trim(); await tool('caption', 'words');
  await page.fill('#ed-cap', 'one for all'); assert.equal(await reads('caption'), 'Copy to all 3 videos'); await all3('caption').click(); await comesUp('text=The caption is on 2 more videos now'); assert.deepEqual(await shares(), [{ video_ids: others, what: ['caption'] }]);
  const log = (await (await fetch(base + 'log')).json()).map(x => x.path); assert(log.indexOf('/api/videos/v0') < log.indexOf('/api/videos/v0/share'), 'shared before the new words were in'); assert.equal(await reads('caption'), 'On all 3 videos');
  await page.fill('#ed-cap', 'another one'); assert.equal(await reads('caption'), 'Copy to all 3 videos'); await tool('caption', 'youtube'); assert(await page.isHidden('[data-share=caption]')); await all3('tags').click(); await comesUp('text=The tags are on 2 more videos now'); assert.deepEqual((await shares()).at(-1).what, ['tags'], 'the title went along'); await all3('title').click(); await comesUp('text=The title is on 2 more videos now');

  // other words on the others are not thrown away without asking
  await tool('text'); await page.fill('#ed-hook', 'my line'); await all3('words').click(); assert.equal(await page.innerText('#ask-h'), 'The same text on all 3?'); await page.click('#ask-no'); assert.equal((await shares()).length, 3);
  await all3('words').click(); await page.click('#ask-yes'); await page.waitForFunction(() => videoOf('v2').hook === 'my line'); assert.equal((await asked('/api/videos/v0/edit/save')).length, 1);
  await tool('filter'); await page.check('[name=ed-grade][value=mono]', { force: true }); await all3('look').click(); await comesUp('text=2 more videos got this filter.'); await tool('cover'); await all3('cover').click(); await comesUp('text=2 more videos got this kind of cover');
  assert.equal(await page.locator('[data-share] >> visible=true').count(), 1); await tool('art'); assert.equal(await page.locator('[data-share] >> visible=true').count(), 1, 'also those of another tool'); await all3('art').click(); await comesUp('text=2 more videos got the artwork like this.'); assert.deepEqual((await shares()).map(s => s.what[0]), ['caption', 'tags', 'title', 'words', 'look', 'cover', 'art']);
  await it(s => { s.videos.splice(1); }); assert.equal(await page.locator('[data-share] >> visible=true').count(), 0); assert(await page.isHidden('#ed-next'));
""")


def test_the_cover_can_be_chosen(pretend):
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); assert(await page.isHidden('#ed-cover'), 'open by itself'); await tool('cover'); await page.waitForFunction(() => $('cv-strip').children.length === 10); assert.equal(await page.getAttribute('#cv-at', 'aria-valuetext'), '5.7 seconds in'); await page.waitForFunction(() => Math.abs($('ed-video').currentTime - 172 / 30) < 0.05); // the big picture shows it
  assert.equal(await page.inputValue('#cv-at'), '172'); // where the program puts it: just after the drop
  await page.focus('#cv-at'); await page.locator('#cv-at').fill('300'); await page.waitForFunction(() => Math.abs($('ed-video').currentTime - 10) < 0.05); /* the hand stays on it until the picture is there */ await page.waitForFunction(() => { const now = Math.abs($('ed-video').currentTime - 10) < 0.05 && !$('cv-now').hidden; if (!now && performance.now() > (window.moved || 0) + 100) { moved = performance.now(); $('cv-at').dispatchEvent(new Event('input', { bubbles: true })); } return now; }); await stands('Saved'); assert.deepEqual(await cover(), { kind: 'frame', frame: 300 });
  assert.equal(await page.inputValue('#cv-at'), '300'); await page.waitForFunction(() => $('cv-now').hidden && /frame-300/.test($('cv-img').src)); assert.equal(await page.getAttribute('#cv-at', 'aria-valuetext'), '10.0 seconds in');
  await page.check('[name=cv-kind][value=art]', { force: true }); await page.waitForFunction(() => videoOf('v0').cover.kind === 'art'); await stands('Saved'); assert.deepEqual(await cover(), { kind: 'art' }); await comesUp('#cv-big'); assert.match(await page.getAttribute('#cv-big', 'src'), /videos\/v0\/cover/); assert(await page.isHidden('#cv-strip-l')); assert.match(await page.innerText('#cv-say'), /TikTok shows it for a moment at the start of the video\.$/);
  await page.setInputFiles('#cv-file', { name: 'me.png', mimeType: 'image/png', buffer: Buffer.from('not looked at here') }); await page.waitForFunction(() => videoOf('v0').cover.kind === 'picture'); assert.equal(await cover(), 'a file'); assert.notEqual(await page.getAttribute('.cv-own', 'data-on'), null); assert.match(await page.innerText('#cv-say'), /TikTok/);
  await answer('/api/videos/v0/cover', 400, { error: 'This picture is broken. Try another one.' }); await page.setInputFiles('#cv-file', { name: 'me.png', mimeType: 'image/png', buffer: Buffer.from('x') }); await comesUp('#ed-cover .err >> text=This picture is broken.');
  await page.click('#ed-back'); assert.match(await page.locator('#r-grid img').first().getAttribute('src'), /thumb\?v=1/); assert.equal((await asked('/api/videos/v0/edit/save')).length, 0, 'made again for a cover');
""")


def test_everything_for_the_video_is_on_the_first_screen(pretend):
    """In the window as it opens, and in a full one on a MacBook: picture, Play, the whole timeline and the tools, and what a tool opens as well, without scrolling. And nothing is ever wider than the window."""
    edit(pretend, r"""
  await it(s => { s.videos[0].hook = 'one line'; for (const p of ['tiktok', 'instagram', 'youtube', 'facebook']) s.videos[0].captions[p].caption = 'Nova - Night Bus\n\nout friday\n\n#drumandbass #dnb'; });
  for (const [width, height] of [[1280, 860], [1512, 900]]) {
    await page.setViewportSize({ width, height }); await open('v0'); await comesUp('.thing');
    const over = more => page.evaluate(more => ['#ed-video', '#tl-play', '.tl-pic', '.tl-part:last-of-type', '.tl-bar', '#ed-bar', ...more].map(q => [q, document.querySelector(q).getBoundingClientRect()]).filter(([, r]) => !r.width || r.bottom > innerHeight + 0.5).map(([q, r]) => `${q} ${Math.round(r.bottom - innerHeight)}`).join(', '), more);
    for (const [name, ...more] of [[null], ['text', '#ed-hook', '#ed-add', '#ed-style', '#ed-ink', '#tw-to'], ['song', '#ed-song', '#ed-len', '#sg-late'], ['cuts', '#tl-level', '#tl-split'], ['clips', '#tl-choose', '#tl-move'], ['caption', '#ed-cap', '#ed-same']]) {
      if (name) await tool(name); for (let n = 0; n < 40 && await over(more); n++) await page.waitForTimeout(50); // the picture and the letters may still be on their way
      assert.equal(await over(more), '', `too far down at ${width} with ${name}: ${await over(more)}`); assert.equal(await page.evaluate(() => scrollY), 0);
    }
  }
  await tool('text'); for (const width of [360, 700, 1000]) { await page.setViewportSize({ width, height: 700 }); await page.waitForTimeout(50); const out = await page.evaluate(() => all('#r-edit button, #r-edit input, #r-edit a').filter(e => e.offsetParent && !e.closest('.tl-box, .ed-hold') && (e.getBoundingClientRect().right > innerWidth + 1 || e.getBoundingClientRect().left < -1)).map(e => e.id || e.className)); assert.deepEqual(out, [], 'outside at ' + width); assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0, 'too wide at ' + width); }
""")


def test_the_cover_has_the_words_of_now(pretend):
    """Only the words changed, nothing is saved yet: the picture people will see has the new ones on it, not the old ones."""
    edit(pretend, r"""
  await open('v0'); await tool('cover'); const picture = () => page.evaluate(async () => { const i = $('cv-img'), c = document.createElement('canvas'), g = c.getContext('2d'); await i.decode(); c.width = i.naturalWidth; c.height = i.naturalHeight; g.drawImage(i, 0, 0); return [...g.getImageData(0, 0, c.width, c.height).data].join(); });
  await page.waitForFunction(() => $('cv-img').src && !$('cv-img').hidden); const before = await picture(), src = await page.getAttribute('#cv-img', 'src');
  await tool('text'); await page.fill('#ed-hook', 'BRAND NEW WORDS'); await gets({ text: 'hook', set: { text: 'BRAND NEW WORDS' } }); await tool('cover'); await page.waitForFunction(was => $('cv-img').getAttribute('src') !== was, src); assert.notEqual(await picture(), before);
  await page.click('#ed-undo'); await page.waitForFunction(was => $('cv-img').getAttribute('src') === was, src); assert.equal(await picture(), before);
""")


# ---- in the right order, and nothing lost


def test_every_press_counts(pretend):
    """The program needs a moment for every answer. Whoever presses faster than that gets all of it, in the right order."""
    edit(pretend, r"""
  await page.route('**/api/videos/v0/edit', async route => { if (route.request().method() === 'POST') await new Promise(r => setTimeout(r, 250)); await route.continue(); });
  await open('v0'); await ready(); await page.locator('.tl-part').first().click(); for (const level of [0, 2, 4]) { await page.check(`[name=tl-level][value="${level}"]`, { force: true }); assert.equal(await page.locator('.tl-part').first().getAttribute('data-level'), String(level)); } await ready();
  assert.deepEqual(await sent(), [0, 2, 4].map(level => ({ section: 0, level }))); assert.equal(await page.evaluate(() => editor.d.view.sections[0].level), 4);
  for (let i = 0; i < 2; i++) await page.click('#ed-new'); await ready(); assert.deepEqual((await sent()).slice(3), Array(2).fill({ flow: 'other', clips: 'other' }));
  // moved and taken back right away: the move was a step of its own
  await page.focus('.thing'); const was = await thing(); await page.keyboard.press('ArrowDown'); await page.click('#ed-undo'); await page.waitForFunction(() => !editor.d.sending && !Object.keys(editor.d.mine).length); assert.deepEqual((await sent()).slice(5).map(c => Object.keys(c)[0]), ['text', 'undo']); assert.deepEqual(await thing(), was);
  for (let i = 0; i < 9; i++) await page.evaluate(() => $('ed-undo').click()); await page.waitForFunction(() => !editor.d.sending); assert(!await page.evaluate(() => editor.d.view.changed)); assert.equal(await page.locator('#r-edit .err').count(), 0, 'one press more than there was to take back is no mistake');
  await tool('text'); await page.fill('#ed-hook', 'one'); await page.locator('#ed-hook').blur(); await page.waitForTimeout(50); await page.fill('#ed-hook', 'words 0'); await page.locator('#ed-hook').blur(); await ready(); assert.equal((await last()).set.text, 'words 0', 'the words before the last ones stayed');
""")


def test_the_last_touch_goes_along(pretend):
    """A slider is sent when the hand rests. Going on, or to the next video, right after it must not lose it, and it must never land on that other video."""
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); await page.locator('.tl-pic').nth(2).click(); await page.locator('#tl-move').fill('1.5'); await page.click('#ed-next'); await comes('#review/edit/v1');
  await page.waitForFunction(() => videoOf('v0').rev === 2); assert.deepEqual(await sent('v0'), [{ segment: 2, src_start: 1.5 }]); await page.waitForTimeout(600); assert.deepEqual(await sent('v1'), []);
  await page.waitForFunction(() => editor.d.view); await tool('cover'); await page.locator('#cv-at').fill('33'); await page.click('#ed-prev'); await comes('#review/edit/v0'); await page.waitForFunction(() => videoOf('v1').cover?.frame === 33); assert.deepEqual(await cover(), undefined);
  await page.waitForFunction(() => editor.d.view && editor.onTop('hook')); await page.focus('.thing'); await page.keyboard.press('ArrowDown'); await page.click('#ed-next'); await comes('#review/edit/v1'); await page.waitForFunction(() => videoOf('v0').rev === 3); assert.deepEqual(Object.keys((await last('v0')).set), ['y']); await page.click('#ed-prev'); await comes('#review/edit/v0');
  await page.waitForFunction(() => editor.d.view); await tool('song'); await page.focus('#ed-song'); await page.keyboard.press('ArrowRight'); await page.click('#ed-go'); await comes('#review/post'); assert.deepEqual((await sent('v0')).length, 3); assert.equal((await asked('/api/videos/v0/edit/save')).length, 3);
""")


def test_a_second_window_never_changes_the_wrong_picture(pretend):
    edit(pretend, r"""
  await open('v0'); await ready(); await page.locator('.tl-pic').nth(5).click(); await put('api/videos/v0/edit', { flow: 'other' }); const now = await page.evaluate(async () => (await call('GET', '/api/videos/v0/edit')).segments);
  await page.click('#tl-other'); await comesUp('#ed-clip .err >> text=changed in another window'); await page.waitForFunction(n => editor.d.view.segments.length === n, now.length); await ready(); // and this window shows it now, with its film
  assert.match(await page.evaluate(() => $('ed-video').src), /^blob:/); await page.locator('.tl-pic').nth(5).click(); await page.click('#tl-other'); await ready(); assert.notEqual(await page.evaluate(() => editor.d.view.segments[5].clip_id), now[5].clip_id); assert(await page.isHidden('#ed-clip .err'));
""")


def test_what_was_typed_right_before_closing(pretend):
    """Cmd+W stops the program at once. So what was typed goes out when Cmd goes down, and not after a pause that never comes."""
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); await page.evaluate(() => { const later = setTimeout; window.setTimeout = (f, ms, ...more) => ms === 700 ? 1 : later(f, ms, ...more); });
  await tool('text'); await page.fill('#ed-hook', 'last words'); await tool('caption'); await page.fill('#ed-cap', 'last caption'); await page.keyboard.down('Meta');
  for (let n = 0; n < 60 && !await patch(); n++) await page.waitForTimeout(50);
  assert.equal((await patch())?.captions.all.caption, 'last caption'); assert.deepEqual(await sent(), [{ text: 'hook', set: { text: 'last words' } }]);
  await page.keyboard.up('Meta'); await tool('text'); await page.fill('#ed-hook', 'one more'); await page.keyboard.down('Meta'); await gets({ text: 'hook', set: { text: 'one more' } });
""")


def test_what_was_watched_stays_watched_when_the_file_is_there(pretend):
    """The editor played the film of exactly this video, also of a change that was just made. Another one that nobody played is not ticked."""
    edit(pretend, r"""
  await it(s => { s.posts = []; s.videos = s.videos.slice(0, 2); }); const play = () => page.evaluate(() => { const film = $('ed-video'), d = editor.d; d.played = new Set(Array.from({ length: Math.ceil(film.duration * 4) }, (_, i) => i)); editor.last_t = film.currentTime; });
  const watch = async () => { await ready(); await page.click('#ed-big'); await page.waitForFunction(() => editor.playing && !$('ed-video').paused); await play(); await page.waitForFunction(() => editor.d.watched === editor.d.turn); await page.evaluate(() => editor.stop()); };
  await open('v0'); await tool('filter'); await page.check('[name=ed-grade][value=cold]', { force: true }); await page.waitForFunction(() => !editor.d.sending); await watch(); await freeze(true);
  await page.click('#ed-more'); await page.click('text=Post just this one'); await comes('#review/post'); assert(await page.evaluate(() => making(videoOf('v0')))); assert(await page.isChecked('#p-seen'), 'watched, but not ticked');
  await freeze(false); await comesUp('#p-still >> text=Your video is finished.'); assert(await page.isChecked('#p-seen')); assert.equal(await page.evaluate(() => P.changed), false);
  await page.click('#p-back'); await page.click('#r-next'); await comes('#review/post'); assert.equal(await page.innerText('#p-title'), '2 videos, one a day'); assert(!await page.isChecked('#p-seen'), 'nobody has watched the other one');

  // changed after that: then it is another video
  await open('v0'); await freeze(true); await tool('filter'); await page.check('[name=ed-grade][value=mono]', { force: true }); await page.waitForFunction(() => !editor.d.sending); await page.click('#ed-more'); await page.click('text=Post just this one'); await comes('#review/post'); assert(!await page.isChecked('#p-seen'), 'ticked for the video before the change');
""")


def test_watching_a_video_on_the_calendar_before_it_is_finished(pretend):
    """Its film is there, so nobody looks at an empty page. Changing it is not possible any more."""
    edit(pretend, r"""
  await it(s => { Object.assign(s.videos[2], { status: 'rendering', planned: true, progress: 0.3 }); s.posts[0].status = 'approved'; }); await open('v2'); await comesUp("text=It's on the calendar and still being made. To change it, cancel its posts first."); await ready(); assert.match(await page.evaluate(() => $('ed-video').src), /^blob:/); assert.equal(await page.locator('.thing').count(), 1);
  assert.deepEqual(await page.locator('#ed-bar button:enabled').allTextContents(), ['Caption', 'Cover']); assert(await page.isHidden('#ed-pill')); await page.click('#ed-big'); await page.waitForFunction(() => editor.playing); await page.evaluate(() => editor.stop());
  await it(s => { s.videos[2].status = 'ready'; }); await page.waitForFunction(() => /videos\/v2\/file/.test($('ed-video').src)); assert.equal(await page.locator('.thing').count(), 0); await comesUp("text=It's on the calendar. To change it, cancel its posts first.");
""")


def test_what_was_not_saved_when_it_closed(pretend):
    """The program stopped in the middle of a change. Nobody has to find that video again: it is made, like after going on."""
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await put('api/videos/v1/edit', { grade: 'mono' }); await calm(); await page.goto('about:blank'); await page.goto(base + '#review'); await page.waitForFunction(() => S && videoOf('v1')?.rev === 2);
  await put('api/videos/v2/edit', { grade: 'mono' }); await page.evaluate(() => refresh()); await open('v0'); await page.click('#ed-go'); await comes('#review/post'); assert.equal((await asked('/api/videos/v2/edit/save')).length, 1); assert.equal(await page.innerText('#p-title'), '3 videos, one a day');
""")


def test_what_is_on_the_calendar_can_only_be_looked_at(pretend):
    edit(pretend, r"""
  await it(s => { s.songs[0].has_cover = true; }); await open('v2'); await comesUp("text=It's on the calendar. To change it, cancel its posts first."); await says("2 more videos aren't on the calendar yet"); await page.waitForFunction(() => $('ed-video').readyState > 1); assert.match(await page.evaluate(() => $('ed-video').src), /videos\/v2\/file/); assert.equal(await page.locator('.thing').count(), 0, 'the text is in this video already');
  assert.deepEqual(await page.locator('#ed-bar button:enabled').allTextContents(), ['Caption', 'Cover'], 'only what there is to look at'); await page.click('#ed-more'); await comesUp('#ed-del'); for (const id of ['ed-new', 'ed-new2', 'ed-only', 'ed-undo']) assert(await page.isHidden('#' + id), id); await page.keyboard.press('Escape');
  await tool('caption', 'words'); for (const id of ['ed-keep', 'ed-same', 'ed-retry']) assert(await page.isHidden('#' + id), id); await stands(''); for (const id of ['ed-hook', 'ed-cap', 'ed-title']) assert(await page.evaluate(i => $(i).readOnly, id), id); assert.equal(await page.locator('[data-share] >> visible=true').count(), 0);
  const moves = () => page.evaluate(() => [...document.querySelectorAll('#r-edit input:not([type=text]):not([name^=sub-]), .tl-part, .tl-edge, .tl-bar, #ed-song')].filter(e => e.offsetParent && !e.closest('[inert]')).map(e => e.outerHTML)); assert.deepEqual(await moves(), [], 'something can still be moved');
  await tool('caption', 'youtube'); assert(await page.isHidden('#ed-tag')); assert.deepEqual(await moves(), []); await tool('cover'); assert.deepEqual(await moves(), []); assert.equal(await page.locator('[data-share] >> visible=true').count(), 0);
  await page.locator('.tl-pic').nth(2).click(); assert(await page.isHidden('#tl-pic')); await page.keyboard.press('Escape'); assert(await page.isHidden('#ed-panel')); await page.click('#ed-big'); await page.waitForFunction(() => editor.playing); // watching it is fine
  await at('review'); assert.deepEqual((await (await fetch(base + 'log')).json()), []);
""")


def test_a_video_that_did_not_work_or_can_not_be_cut(pretend):
    edit(pretend, r"""
  await it(s => { s.posts = []; Object.assign(s.videos[0], { status: 'failed', error: 'A clip was gone. Press New version.' }); }); await open('v0'); await comesUp('#ed-wait >> text=A clip was gone. Press New version.'); await says(''); assert(await page.isDisabled('#tl-play'));
  await Promise.all([page.waitForResponse(r => r.url().endsWith('/remix')), page.click('#ed-again')]); assert.equal((await asked('/api/videos/v0/remix')).length, 1);
  await page.click('#ed-go'); await comes('#review/post'); await comesUp('#p-title >> text=/^2 videos, one a day$/'); // the others go on

  await answer('GET /api/videos/v1/edit', 409, { error: 'The clips of this video are gone. Press New version.' }); await page.evaluate(() => editor.open('v1')); await comesUp('#ed-nocuts >> text=The clips of this video are gone.'); // from an older time: the video, words and caption still work
  await page.waitForFunction(() => editor.d?.id === 'v1' && /v1\/file/.test($('ed-video').src)); await tool('caption'); await page.fill('#ed-cap', 'still mine'); await stands('Saved'); assert.equal((await patch('v1')).captions.all.caption, 'still mine');
  await page.evaluate(() => editor.open('nobody')); await comes('#review'); await seen('#r-grid');
""")


def test_the_editor_without_a_mouse_and_for_ears(pretend):
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); const nameless = () => page.$$eval('#r-edit button, #r-edit a, #r-edit input, #r-edit select, #r-edit textarea, #r-edit [role=slider], #r-edit [role=option], #r-edit [role=button], #r-edit [role=group]', all => all.filter(e => (e.offsetHeight || e.type === 'radio') && !(e.innerText?.trim() || e.ariaLabel || e.getAttribute('aria-labelledby') || e.labels?.length && [...e.labels].some(l => l.textContent.trim()))).map(e => e.outerHTML.slice(0, 160)));
  for (const [name, half] of [[null], ['text'], ['art'], ['song'], ['cuts', 'part'], ['cuts', 'whole'], ['clips', 'clip'], ['clips', 'all'], ['filter'], ['caption', 'words'], ['caption', 'youtube'], ['cover']]) { if (name) await tool(name, half); assert.deepEqual(await nameless(), [], `no name, with ${name} ${half}`); }
  await page.keyboard.press('Escape'); await at('review'); await open('v0'); await page.waitForFunction(() => document.activeElement.id === 'ed-h'); await ready();
  await page.focus('#tl-wave'); await page.keyboard.press('ArrowRight'); await page.keyboard.press('ArrowRight'); assert.match(await page.innerText('#ed-time'), /^0:00/); await page.keyboard.press('PageUp'); await page.keyboard.press('PageUp'); assert.match(await page.innerText('#ed-time'), /^0:03/); assert.equal(await page.getAttribute('#tl-wave', 'aria-valuetext'), '0:03 of 0:15');
  const ear = () => page.evaluate(() => document.activeElement.ariaLabel); await page.keyboard.press('Tab'); assert.equal(await ear(), 'The drop'); await page.keyboard.press('Tab'); assert.match(await ear(), /^Clip 1 of/); await page.keyboard.press('ArrowRight'); assert.match(await ear(), /^Clip 2 of/); await seen('#tl-pic-t >> text=Clip 2 of');
  await page.keyboard.press('Tab'); assert.equal(await ear(), 'bars 1 to 2: Slow cuts'); await page.keyboard.press('ArrowUp'); assert(await page.evaluate(() => editor.playing), 'another speed is heard'); await gets({ section: 0, level: 2 }); assert.equal(await ear(), 'bars 1 to 2: Medium cuts');
  await page.keyboard.press('ControlOrMeta+z'); await page.waitForFunction(() => !editor.d.view.changed); assert.deepEqual(await last(), { undo: true });
  await page.evaluate(() => editor.stop()); await tool('text'); await page.focus('#ed-hook'); await page.keyboard.press(' '); assert(!await page.evaluate(() => editor.playing), 'a space in the words plays the video');

  // zoomed in, the place under the mouse stays where it is
  await page.keyboard.press('Escape'); const place = () => page.evaluate(() => { const r = $('tl-in').getBoundingClientRect(), b = $('tl-box').getBoundingClientRect(); return (b.left + b.width / 2 - r.left) / r.width; }), was = await place(); const b = await page.locator('#tl-box').boundingBox(); await page.mouse.move(b.x + b.width / 2, b.y + 30);
  await page.keyboard.down('Control'); await page.mouse.wheel(0, -60); await page.keyboard.up('Control'); await page.waitForFunction(() => editor.d.zoom > 1.5); assert(Math.abs(await place() - was) < 0.02);
  await page.emulateMedia({ reducedMotion: 'reduce' }); await put('api/videos/v0/edit', { art: { layout: 'center', from: 0 } }); await page.evaluate(() => editor.load(editor.d)); await page.waitForFunction(() => editor.onTop('art')?.pic); await seek(0); await page.evaluate(() => { window.sizes = new Set(); const look = () => { if (editor.playing) sizes.add(editor.onTop('art').img.style.scale); requestAnimationFrame(look); }; look(); }); await page.click('#tl-play'); await page.waitForFunction(() => $('ed-video').currentTime > 1); assert.deepEqual(await page.evaluate(() => [...sizes]), ['1'], 'it moves for somebody who asked for quiet');
""")


def test_words_go_there_by_themselves_when_the_program_answers_again(pretend):
    """It was closed for a moment and nothing else is going on in it: no press on Try again is needed, and the red line goes too."""
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); await ready(); await tool('text');
  await page.route('**/api/videos/v0/edit', r => r.request().method() === 'POST' ? r.abort() : r.continue()); await page.fill('#ed-hook', 'typed while it was closed'); await comesUp('#ed-saved >> text=Not saved yet'); await comesUp("text=Mr. Postman isn't answering.");
  await page.unroute('**/api/videos/v0/edit'); await page.waitForFunction(() => $('ed-saved').textContent === 'Saved', null, { timeout: 15000 }); await gets({ text: 'hook', set: { text: 'typed while it was closed' } }); await page.waitForFunction(() => !document.querySelector('#r-edit .err')); assert.equal(await page.inputValue('#ed-hook'), 'typed while it was closed');
""")


def test_whoever_types_at_once_loses_no_letter(pretend):
    """The new text is there after the program answered. Hands are faster than that."""
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); await ready();
  await page.route('**/api/videos/v0/edit', async r => { if (r.request().method() === 'POST') await new Promise(go => setTimeout(go, 500)); await r.continue(); });
  await page.click('#tl-add'); await page.keyboard.type('low words', { delay: 90 }); await page.waitForFunction(() => $('ed-hook').value === 'low words' && editor.d.view.texts.length === 2 && editor.d.view.texts[1].text === 'low words');
""")


@with_and_without_art
def test_play_in_the_timeline_moves_the_line_and_the_film(pretend, cover):
    """The line, the clock and the picture go on together, whatever is open, also past the moment at which the artwork comes in. Stop, and all of them stay where they are."""
    edit(pretend, r"""
  await open('v0'); await ready(); const line = () => page.evaluate(() => (editor.head(), ($('tl-head').getBoundingClientRect().left + 1 - $('tl-in').getBoundingClientRect().left) / $('tl-in').clientWidth * 15));
  const now = () => page.evaluate(() => ({ line: $('tl-head').getBoundingClientRect().left, film: $('ed-video').currentTime, at: editor.d.at })), clock = () => page.evaluate(() => $('ed-time').firstElementChild.textContent);
  const goesOn = async (from, why) => page.waitForFunction(f => $('tl-head').getBoundingClientRect().left > f.line + 8 && $('ed-video').currentTime > f.film + 0.3 && editor.d.at > f.at + 0.3 && !$('ed-video').paused, from).catch(async () => { throw new Error(`${why}: it stands still, ${JSON.stringify([from, await now()])}`); });
  for (const [name, half] of every) {
    await tool(name, half); const late = ['art', 'text'].includes(name); await page.evaluate(at => editor.seek(at), late ? 10.9 : 2); const from = await now(); await page.click('#tl-play'); await goesOn(from, name); if (!late) await goesOn(await now(), name + ', a moment later'); assert.equal(await page.innerText('#tl-play'), 'Stop');
    await page.click('#tl-play'); await page.waitForFunction(() => $('ed-video').paused && !editor.playing); const still = await now(), film = await rests(), then = await now(); assert.deepEqual([then.line, then.at], [still.line, still.at], name + ': it goes on'); near(film, still.at, 0.06, name + ': the picture is not where the line is'); near(await line(), still.at, 0.06, name + ': the line'); assert.equal(await clock(), '0:' + String(Math.floor(still.at)).padStart(2, '0')); assert.equal(await page.evaluate(() => editor.d.tool), name);
  }
""", cover=cover)


@with_and_without_art
def test_six_texts_and_no_seventh(pretend, cover):
    """From the row, from the panel, and from the row when it is empty. Each one can be typed at once, lies on the video, in the rows and in the list, and changes nothing about the others."""
    edit(pretend, r"""
  await it(s => { s.posts = []; s.videos[2].hook = ''; }); const ways = { row: () => page.click('#tl-add'), panel: async () => { await tool('text'); await page.click('#ed-add'); }, empty: () => page.click('.tl-lane:not(.of-art) >> text=Add text'), bar: async () => { await tool('cuts', 'part'); await page.click('#ed-bar [data-tool=text]'); } }, texts = () => page.evaluate(() => editor.d.view.texts.map(t => t.text));
  for (const [id, first, ...how] of [['v0', 'words 0', 'row', 'row', 'row', 'row', 'row'], ['v2', 'the first', 'empty', 'row', 'panel', 'bar', 'panel', 'bar']]) {
    await open(id); await ready(); const want = how[0] === 'empty' ? [] : [first];
    for (const way of how) {
      await ways[way](); const n = want.length + 1, words = way === 'empty' ? first : `text ${n}`; await page.waitForFunction(n => editor.d.view.texts.length === n && document.activeElement === $('ed-hook'), n); await page.waitForFunction(() => !editor.d.adding && $('ed-hook').value === '').catch(async () => assert.equal(await page.inputValue('#ed-hook'), '', `${way}: not a new one`));
      await page.keyboard.type(words); want.push(words); await page.waitForFunction(want => JSON.stringify(editor.d.view.texts.map(t => t.text)) === want, JSON.stringify(want)).catch(async () => assert.deepEqual(await texts(), want, way)); await ready();
      assert.deepEqual(await page.locator('.tl-lane:not(.of-art) .tl-bar').allInnerTexts(), want); if (n > 1) assert.deepEqual(await page.locator('#ed-list button').evaluateAll(all => all.map(b => b.lastChild.textContent)), want); assert.equal(await page.inputValue('#ed-hook'), words);
      const boxes = await page.evaluate(() => editor.d.view.texts.map(t => { const r = editor.onTop(t.id).getBoundingClientRect(), v = $('ed-media').getBoundingClientRect(); return { top: r.top, end: r.bottom, there: r.width > 20 && r.left >= v.left && r.right <= v.right && r.top >= v.top && r.bottom <= v.bottom }; }).sort((a, b) => a.top - b.top));
      assert(boxes.every((b, i) => b.there && (!i || b.top >= boxes[i - 1].end - 1)), `${way} ${n}: not on the video, or on top of each other ${JSON.stringify(boxes)}`);
    }
    // no seventh: it says why, from here and from there. One less, and there is room again
    const before = await sent(id); for (const from of ['#tl-add', '#ed-bar [data-tool=text]']) { await tool('cuts', 'part'); await page.click(from); await comesUp('text=A video can have 6 texts. Delete one first.'); await page.waitForTimeout(150); assert.deepEqual(await texts(), want); assert.deepEqual(await sent(id), before); }
    await page.click('#th-off'); await page.waitForFunction(() => editor.d.view.texts.length === 5); assert.equal((await texts()).length, 5);
  }
""", cover=cover)


@with_and_without_art
def test_what_is_open_stays_open(pretend, cover):
    """Answers of the program, a change, Undo and the next video: none of them closes a tool, or chooses something else. Only a hand does. And whoever comes from the grid finds a calm page."""
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); await ready(); assert.equal(await page.evaluate(() => editor.d.tool), null); assert(await page.isHidden('#ed-panel'));
  await page.click('#tl-add'); await page.waitForFunction(() => editor.d.view.texts.length === 2 && document.activeElement === $('ed-hook')); await page.keyboard.type('second'); await page.waitForFunction(() => editor.d.view.texts[1].text === 'second'); await ready();
  const panels = { text: 'ed-words', art: 'ed-artwork', song: 'ed-where', cuts: 'ed-speed', clips: 'ed-clip', filter: 'ed-look', caption: 'ed-caption', cover: 'ed-cover' }, open1 = () => page.evaluate(() => [...document.querySelectorAll('#ed-panel > *')].filter(p => p.offsetParent && /^ed-(words|artwork|where|speed|clip|look|caption|cover)$/.test(p.id)).map(p => p.id));
  const state = () => page.evaluate(() => { const { tool, words, part, clip } = editor.d; return JSON.stringify([tool, words, part, clip, editor.sub]); }), same = async (was, name, why) => { assert.equal(await state(), was, `${name}: ${why}`); assert.deepEqual(await open1(), [panels[name]], `${name}: ${why}`); assert.equal(await page.getAttribute(`#ed-bar [data-tool=${name}]`, 'aria-expanded'), 'true'); };
  await page.locator('.tl-part').nth(2).click(); await page.evaluate(() => editor.stop()); await page.locator('.tl-pic').nth(4).click(); let id = 'v0';
  for (const [name, half] of every.slice(1)) {
    await tool(name, half); let was = await state(); await page.evaluate(() => refresh()); await it(s => { s.jobs.message = 'Looking at the clips'; s.songs[0].title = 'Another name'; }); await it(s => { s.jobs.message = ''; }); await same(was, name, 'news');
    await page.evaluate(n => editor.change(editor.d, { amount: 0.5 + n / 100 }), was.length); await ready(); await same(was, name, 'a change'); await page.click('#ed-undo'); await ready(); await same(was, name, 'Undo');
    id = await page.evaluate(() => editor.d.id) === 'v1' ? 'v2' : 'v1'; await page.click(id === 'v2' ? '#ed-next' : await page.evaluate(() => editor.d.id) === 'v2' ? '#ed-prev' : '#ed-next'); await page.waitForFunction(id => editor.d?.id === id && editor.d.view && !editor.d.along, id); assert.equal(await page.evaluate(() => editor.d.tool), name, 'the next video'); if (half) assert(await page.isChecked(`[name=sub-${name}][value=${half}]`)); assert.deepEqual(await open1(), [panels[name]]); if (name !== 'cover') near(await page.evaluate(() => editor.d.at), 0, 0.001, 'a video starts at its start'); await ready();
  }

  // while the next one is still coming there is nothing to press. Then it is about the new one
  await tool('cuts', 'part'); const other = id === 'v2' ? 'v1' : 'v2'; await page.evaluate(id => editor.desks.delete(id), other); let go; const wait = new Promise(ok => { go = ok; }); await page.route(`**/api/videos/${other}/edit`, async r => { await wait; await r.continue(); }); await page.click(other === 'v1' ? '#ed-prev' : '#ed-next'); await page.waitForFunction(id => editor.d?.id === id, other);
  if (!await page.evaluate(() => editor.d.view)) { assert.deepEqual(await open1(), ['ed-speed']); assert(await page.evaluate(() => $('ed-panel').inert), 'the parts of the video before can be pressed'); } go(); await page.waitForFunction(() => editor.d.view && !$('ed-panel').inert); await page.check('[name=tl-level][value="4"]', { force: true }); await page.waitForFunction(() => editor.d.view.sections[0].level === 4); assert.equal(await page.evaluate(() => editor.d.tool), 'cuts');

  // pressed again, Done, Escape. And from the grid nothing is open, also when something was
  await page.click('#ed-bar [data-tool=cuts]'); assert(await page.isHidden('#ed-panel')); await tool('filter'); await page.click('#ed-done'); assert(await page.isHidden('#ed-panel')); await tool('song'); await page.keyboard.press('Escape'); assert(await page.isHidden('#ed-panel'));
  await tool('clips'); await page.click('#ed-back'); await comes('#review'); await open(other); assert.equal(await page.evaluate(() => editor.d.tool), null); assert(await page.isHidden('#ed-panel'));
""", cover=cover)


@with_and_without_art
def test_play_stays_where_it_is_and_nothing_sticks_out(pretend, cover):
    """Every tool, one to four texts, at the sizes that a Mac window and a phone have. On a Mac Play is always at the same place. Nothing is cut off or lies under something else, and no page scrolls."""
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); await ready(); await page.evaluate(() => {
    window.wrong = small => { const bad = [], page = document.scrollingElement, name = el => el.id || el.getAttribute('aria-label') || el.textContent.trim().slice(0, 30) || `${el.name} ${el.value}`; if (page.scrollHeight > innerHeight || page.scrollWidth > innerWidth || scrollX || scrollY) bad.push(`the page scrolls: ${page.scrollWidth}x${page.scrollHeight}`);
      const rows = $('tl-rows'), R = rows.getBoundingClientRect(); if (rows.offsetParent && (rows.scrollHeight > rows.clientHeight && getComputedStyle(rows).overflowY !== 'hidden' || all('.tl-song, .tl-pics, .tl-speed, .tl-lane, .tl-names > *', rows).some(e => e.offsetParent && (e.getBoundingClientRect().bottom > R.bottom + 1 || e.getBoundingClientRect().top < R.top - 1)))) bad.push('a row is cut off, or slides away under a finger'); if ($('ed-panel').scrollHeight > $('ed-panel').clientHeight + 1) bad.push(`the panel is too full: ${$('ed-panel').scrollHeight} in ${$('ed-panel').clientHeight}`);
      const at = $('ed-panel').offsetParent && $('ed-panel').getBoundingClientRect(), bar = $('ed-bar').getBoundingClientRect(); if (at && at.bottom > bar.top + 1) bad.push('the panel lies on the tools');
      for (const it of all('#r-edit button, #r-edit a, #r-edit input, #r-edit textarea, #r-edit canvas, #ed-media, #ed-saved, #ed-time')) { const el = it.matches('input[type=radio], input[type=checkbox]') ? it.closest('label') || it : it, r = el.getBoundingClientRect(); if (!el.offsetParent || !r.width || getComputedStyle(el).visibility === 'hidden') continue;
        const aside = el.closest('#tl-in, #ed-things, #ed-held, #ed-grades, #ed-list, .tags') || el === $('ed-big'); // these can be moved sideways, or lie on the video on purpose
        if (!aside && (r.left < -0.5 || r.right > innerWidth + 0.5) || r.top < -0.5 || r.bottom > innerHeight + 0.5) { bad.push(`${name(el)} is outside: ${[r.left, r.top, r.right, r.bottom].map(Math.round)}`); continue; }
        if (aside) continue; if (el.matches('button, label') && el.textContent.trim() && (el.scrollWidth > el.clientWidth + 1 || [...el.children].some(c => c.offsetParent && c.matches('span, b') && getComputedStyle(c).overflowX !== 'visible' && c.scrollWidth > c.clientWidth + 1))) bad.push(`the words of ${name(el)} do not fit`);
        if (el.matches('button, a, label, textarea, canvas') && !el.disabled && !el.closest('[inert]')) { const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); if (!top || !el.contains(top) && !top.contains(el) && top.closest('label') !== el && !(el.id === 'tl-wave' && top.closest('#tl-in'))) bad.push(`${top?.id || top?.className || 'nothing'} lies on ${name(el)}`); } }
      return bad; }; });
  const fits = async why => { await page.waitForFunction(() => !wrong().length, null, { timeout: bad.length ? 500 : 4000 }).catch(async () => { for (const what of await page.evaluate(() => wrong())) bad.push(`${why}: ${what}`); }); }, bad = [], places = {};
  for (let n = 1; n <= 4; n++) {
    if (n > 1) { await page.setViewportSize({ width: 1280, height: 860 }); await tool('text'); await page.click('#tl-add'); await page.waitForFunction(n => editor.d.view.texts.length === n && document.activeElement === $('ed-hook'), n); await page.keyboard.type('only on friday, ' + n); await page.waitForFunction(n => editor.d.view.texts[n - 1].text === 'only on friday, ' + n, n); await ready(); }
    for (const [width, height] of [[1280, 860], [1100, 692], [961, 700], [412, 860], [412, 732], [360, 740]]) { if (width < 962 && (n === 2 || n === 3)) continue; await page.setViewportSize({ width, height });
      for (const [name, half] of every) { const why = `${width}x${height}, ${n} texts, ${name} ${half || ''}`; await tool(name, half); await fits(why); const { x, y, width: w, height: h } = await page.locator('#tl-play').boundingBox(), place = [x, y, w, h].map(Math.round).join(' ');
        if (width > 960) assert.equal(place, places[width] ||= place, why + ': Play is somewhere else'); else assert(w >= 95 && h >= 44 && x >= 0 && y > 0 && y + h < height - 60, `${why}: Play is at ${place}`); }
      await tool(null); }
  }
  assert.equal(bad.length, 0, bad.join('\n'));
  // from clip to clip: what is pressed again and again stays under the finger
  await page.setViewportSize({ width: 412, height: 732 }); await tool('clips', 'clip'); await page.locator('.tl-pic').first().click(); const on = () => page.locator('#tl-after').boundingBox(), was = await on(); for (let n = 2; n < 5; n++) { await page.mouse.click(was.x + was.width / 2, was.y + was.height / 2); await seen(`#tl-pic-t >> text=Clip ${n} of`); assert.deepEqual(await on(), was); }
""", cover=cover)


def test_when_something_on_the_page_breaks(pretend):
    """It says so once, the program writes it down, and everything else goes on: a page that stands still and says nothing is the worst there is."""
    edit(pretend, r"""
  await open('v0'); await ready(); const said = async n => { for (let i = 0; i < 60 && (await asked('/api/trouble')).length < n; i++) await page.waitForTimeout(50); const all = await asked('/api/trouble'); assert.equal(all.length, n, JSON.stringify(all)); return all.at(-1); };
  await page.evaluate(() => { editor.paintGrades = function paintGrades() { throw new Error('the filters broke'); }; }); assert(await page.isHidden('#broke')); await tool('filter'); await seen('#broke >> text=Something on this page broke. Reload it, your changes are saved.'); const told = await said(1); assert.match(told.what, /^Error: the filters broke/); assert.match(told.what, /paintGrades/); assert.equal(told.where, '#review/edit/v0');
  await tool('text'); await page.fill('#ed-hook', 'it goes on'); await gets({ text: 'hook', set: { text: 'it goes on' } }); await page.click('#tl-play'); await page.waitForFunction(() => editor.d.at > 0.3 && !$('ed-video').paused); await page.click('#tl-play'); await tool('cuts', 'part'); await page.check('[name=tl-level][value="3"]', { force: true }); await page.waitForFunction(() => editor.d.view.sections[0].level === 3); await said(1);
  const bar = await page.locator('#broke').boundingBox(); for (const id of ['tl-play', 'ed-go', 'ed-panel', 'ed-bar']) { const b = await page.locator('#' + id).boundingBox(); assert(b.y + b.height <= bar.y + 1, 'it lies on ' + id); }
  await page.click('#broke-x'); assert(await page.isHidden('#broke')); await tool('caption'); await said(1); assert(await page.isHidden('#broke'), 'the same one again');
  // nobody caught it, or nobody waited for it
  await page.evaluate(() => { setTimeout(() => { throw new TypeError('out of nowhere'); }); }); await comesUp('#broke'); assert.match((await said(2)).what, /out of nowhere/); await page.click('#broke-x'); await page.evaluate(() => { Promise.reject(new RangeError('nobody waits for this')); }); await comesUp('#broke'); assert.match((await said(3)).what, /nobody waits for this/);
  // a plain no of the program, and a press that came too early for the sound, are not that
  await page.click('#broke-x'); await page.evaluate(() => { Promise.reject(Object.assign(new Error('That song is gone.'), { status: 404 })); Promise.reject(new DOMException('play() was interrupted', 'AbortError')); }); await page.waitForTimeout(200); await said(3); assert(await page.isHidden('#broke'));
  for (const [width, height] of [[1100, 692], [412, 732], [360, 740]]) { await page.setViewportSize({ width, height }); await page.evaluate(() => { $('broke').hidden = false; }); await page.waitForFunction(() => $('ed-bar').getBoundingClientRect().bottom <= $('broke').getBoundingClientRect().top + 1 && $('broke').getBoundingClientRect().bottom <= innerHeight).catch(() => { throw new Error(`it lies on the tools at ${width}`); }); }
  await page.evaluate(() => { window.before = true; }); await page.click('#broke-go'); await page.waitForLoadState(); await page.waitForFunction(() => typeof S !== 'undefined' && S && !window.before && editor.d?.view); assert(await page.isHidden('#broke')); await tool('text'); assert.equal(await page.inputValue('#ed-hook'), 'it goes on');
  assert.equal(wrong.filter(w => /^the page says that it broke/.test(w)).length, 3, 'the other stories would not hear of it'); wrong.length = 0; // these were on purpose
""")


def test_every_row_can_be_seen_on_a_low_window(pretend):
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await tool('text');
  for (let n = 1; n <= 4; n++) {
    if (n > 1) { await page.click('#tl-add'); await page.waitForFunction(n => editor.d.view.texts.length === n && !editor.d.adding, n); await page.keyboard.type('text ' + n); await page.waitForFunction(n => editor.d.view.texts[n - 1].text === 'text ' + n, n); }
    for (const [width, height] of [[1280, 860], [1280, 720], [1100, 692]]) { await page.setViewportSize({ width, height }); await page.waitForFunction(() => $('tl-rows').scrollHeight <= $('tl-rows').clientHeight, null, { timeout: 3000 }).catch(() => assert.fail(`${n} texts at ${width}x${height}: a row is cut off`)); }
  }
  // the letters of a Mac are a little wider than the ones here
  await page.setViewportSize({ width: 961, height: 700 }); await page.addStyleTag({ content: '.ed * { letter-spacing: .3px; }' }); await page.waitForTimeout(100); assert.deepEqual(await page.evaluate(() => [$('ed-panel').scrollHeight <= $('ed-panel').clientHeight + 1, new Set(all('#ed-words .ed-chips button').map(b => b.getBoundingClientRect().top)).size, all('#ed-words .ed-chips button').every(b => b.scrollWidth <= b.clientWidth)]), [true, 1, true], 'the buttons for when it shows do not fit');
  await ready(); await page.evaluate(() => refresh()); assert.equal(await page.evaluate(async () => { const nap = ms => new Promise(ok => setTimeout(ok, ms)); await nap(300); let times = 0; const fit = editor.fit; editor.fit = function (d) { times++; return fit.call(this, d); }; $('r-edit').style.paddingRight = '40px'; await nap(300); const some = times; await nap(400); delete editor.fit; editor.fit = fit; return some > 0 && times === some; }), true, 'the sizes never come to rest');
""")


def test_the_cards_of_review(pretend):
    """A text with more lines is read out as one."""
    edit(pretend, r"""
  await it(s => { s.posts = []; s.videos[0].hook = 'one\ntwo'; }); await at('review'); await seen('[aria-label="Play video 1: one two"]'); await page.click('[aria-label="Edit video 1"]'); await comes('#review/edit/v0'); await page.waitForFunction(() => $('ed-hook').value === 'one\ntwo');
""")


# ---- what a close look at everything found


# The same page on a phone. "finger" is one or more fingers on the glass.
PHONE = r"""
  const phoneWith = async (width = 412, height = 860, id = 'v0') => {
    const p = await browser.newPage({ viewport: { width, height }, hasTouch: true, isMobile: true, locale: 'en-US' }); p.setDefaultTimeout(20000); p.on('pageerror', e => wrong.push(e.message)); p.on('request', r => r.url().endsWith('/api/trouble') && wrong.push('the page says that it broke: ' + r.postData()));
    await p.goto(base); await p.waitForFunction(() => S); await p.evaluate(v => editor.open(v), id); await p.waitForFunction(() => editor.d?.view && editor.d.source === editor.d.view.film.key && editor.onTop('hook')?.pic); await p.waitForTimeout(150);
    const cdp = await p.context().newCDPSession(p); p.finger = (type, ...at) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: at.map(([x, y], i) => ({ x, y, id: i })) });
    p.middle = sel => p.evaluate(s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }, sel); p.where = () => p.evaluate(() => location.hash); return p;
  };
"""


@pytest.mark.parametrize(("style", "pause"), [("big_center", 0), ("outline", 0), ("big_center", 110)])  # pause: between two keys. By hand the words are drawn after each of them
def test_texts_that_are_added_never_lie_on_each_other(pretend, style, pause):
    """The very big words fill the screen, and three texts on top of them were a pile that nobody could read."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await tool('text'); await page.fill('#ed-hook', 'one two three'); await settled(); if ('STYLE' !== 'outline') await page.check('[name=ed-style][value=STYLE]', { force: true }); await ready();
  const texts = () => page.evaluate(() => editor.layers(editor.d).filter(t => t.id !== 'art').map(t => { const { x, y, w, h: high } = editor.onTop(t.id).box, [side, up] = GLOW[t.style]; return { id: t.id, text: t.text, size: t.size, style: t.style, left: x - w / 2 + side * t.size / 1080, right: x + w / 2 - side * t.size / 1080, top: y - high / 2 + up * t.size / 1920, end: y + high / 2 - up * t.size / 1920 }; }));
  const apart = async why => { await settled(); const all = await texts(); for (const a of all) for (const b of all) if (a !== b) assert(a.end <= b.top + 0.004 || b.end <= a.top + 0.004, `${why}: "${a.text}" lies on "${b.text}" ${JSON.stringify([a, b])}`); for (const t of all) { assert(t.top > 0.1 && t.end < 0.75, `${why}: "${t.text}" is where the buttons are ${JSON.stringify(all)}`); assert(t.end - t.top > 0.02, `"${t.text}" is too small to read ${JSON.stringify(t)}`); } return all; };
  assert.equal((await texts())[0].size, 1); const words = ['out friday', 'link in bio now', 'one more'];
  for (const [i, more] of words.entries()) { await page.click(i ? '#ed-add' : '#tl-add'); await page.waitForFunction(() => document.activeElement === $('ed-hook') && !editor.d.adding && editor.d.words !== 'hook' && $('ed-hook').value === ''); await apart('just added'); await page.keyboard.type(more, { delay: PAUSE }); await page.waitForFunction(w => editor.thing(editor.d, editor.d.words).text === w && !editor.d.lodging, more); await settled(); assert.deepEqual((await apart('typed')).map(t => t.text), ['one two three', ...words.slice(0, i + 1)]); }
  const typed = await sent(), one = typed.at(-1); assert(one.text !== 'new' && one.set.text === 'one more', 'the words and the place go together, or it takes more presses to undo them: ' + JSON.stringify(one));

  // the first one made room. Typed on it stays there, and does not become as small as the others
  const big = (await texts())[0]; await page.evaluate(() => editor.type('hook')); await page.waitForFunction(() => $('ed-hook').value === 'one two three'); if (PAUSE) { await page.fill('#ed-hook', ''); await page.keyboard.type('one two four', { delay: PAUSE }); } else await page.fill('#ed-hook', 'one two four'); await settled(); const [again] = await apart('the first one again'); near(again.end - again.top, big.end - big.top, 0.02, 'the first one has another size'); await page.evaluate(() => editor.type(editor.d.view.texts.at(-1).id));

  // another look has other room to take, and more lines too
  await page.check('[name=ed-style][value=white_box]', { force: true }); await settled(); await apart('another style'); await page.fill('#ed-hook', 'one\nmore\nline'); await settled(); await apart('three lines');
  // moved by hand it stays where it was put, also when it is typed on
  await page.evaluate(() => $('ed-hook').blur()); const id = (await texts()).at(-1).id, now = await spot(id); await pull(now, { x: now.x + 30, y: now.y + 50 }); await ready(); const put_ = await thing(id); await page.fill('#ed-hook', 'one\nmore\nline\nor two'); await settled(); near((await thing(id)).y, put_.y, 0.001, 'it left the place where the hand put it'); assert.equal((await thing(id)).size, put_.size);
""".replace("STYLE", style).replace("PAUSE", str(pause)))


def test_a_text_that_is_added_is_in_the_middle(pretend):
    """It stood a little to the left of the first one. And wide words went to the left, to clear the buttons of the apps: that only looked like a mistake."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await tool('text'); await page.click('#ed-add'); await page.waitForFunction(() => document.activeElement === $('ed-hook') && !editor.d.adding && editor.d.words !== 'hook' && $('ed-hook').value === ''); assert.equal((await sent()).at(-1).set.x, 0.5);
  const id = await page.evaluate(() => editor.d.words), type = async words => { await page.fill('#ed-hook', words); await page.waitForFunction(w => editor.thing(editor.d, editor.d.words).text === w && !editor.d.lodging, words); await settled(); };
  for (const words of ['out now', 'see you friday', 'the second one is quite a bit longer than that and goes on', 'now']) { await type(words); assert.equal((await thing(id)).x, 0.5, words); }
""")


@pytest.mark.parametrize("pause", [0, 60, 130, 250])
def test_the_last_text_that_is_added_is_the_lowest_one(pretend, pause):
    """The first text got smaller once more for the third one, and the free place was between the first and the second: they were read in the wrong order.
    And whoever types so slowly that the words are drawn between two keys got a text that was twice as high as its room: its new size was taken for the size of the words before."""
    edit(pretend, r"""
  await page.route('**/edit', async r => { const a = await r.fetch(), v = await a.json(); for (const t of v.texts || []) if (t.id === 'hook' && !t.moved) t.y = 0.12 + t.h / 2; await r.fulfill({ response: a, json: v }); }); // as in the program: the big words begin at the top
  await art(); await open('v0'); await ready(); await tool('text'); await page.check('[name=ed-style][value=big_center]', { force: true }); await ready(); await page.fill('#ed-hook', 'one\ntwo\nthree\nfour'); await settled(); assert((await page.evaluate(() => editor.onTop('hook').box.h)) > 0.5, 'it does not fill the screen');
  for (const more of ['out friday', 'link in bio']) { await page.click('#ed-add'); await page.waitForFunction(() => document.activeElement === $('ed-hook') && !editor.d.adding && editor.d.words !== 'hook' && $('ed-hook').value === ''); await page.keyboard.type(more, { delay: PAUSE }); await settled();
    const all = await page.evaluate(() => editor.layers(editor.d).filter(t => t.id !== 'art').map(t => { const { y, h: high } = editor.onTop(t.id).box, rim = GLOW[t.style][1] * t.size / 1920; return [t.text, y - high / 2 + rim, y + high / 2 - rim]; })); assert.equal(all.at(-1)[0], more); for (let i = 1; i < all.length; i++) assert(all[i][1] > all[i - 1][2] - 0.004, 'not one under the other: ' + JSON.stringify(all)); assert(all.at(-1)[2] < 0.75 && all.at(-1)[2] - all.at(-1)[1] > 0.05, 'under the buttons, or too small to read: ' + JSON.stringify(all)); }
""".replace("PAUSE", str(pause)))


def test_add_text_while_something_else_is_on_its_way(pretend):
    """The keys of somebody quick went into the first text, because the new one was not there yet."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); const first = (await page.evaluate(() => editor.wordsOf(editor.d, 'hook'))); let slow = 700; await page.route('**/edit', async r => { if (r.request().method() === 'POST') await new Promise(ok => setTimeout(ok, slow)); await r.continue(); });
  await tool('cuts', 'part'); await page.check('[name=tl-level][value="3"]', { force: true }); // this one is still on its way
  await page.click('#tl-add'); await page.waitForTimeout(150); await page.evaluate(() => { editor.change(editor.d, { grade: 'warm' }); }); /* and one more after it, so the answer about the text is not the last one */ await page.keyboard.type('nevv', { delay: 25 }); await page.keyboard.press('Backspace'); await page.keyboard.press('Backspace'); await page.keyboard.type('w', { delay: 25 }); await page.keyboard.press('ArrowLeft'); await page.keyboard.press('Delete'); await page.keyboard.type(' song', { delay: 25 });
  await page.waitForFunction(() => editor.d.view.texts.length === 2 && $('ed-hook').value === 'ne song', null, { timeout: 15000 }); await page.keyboard.type(' now'); await page.waitForFunction(() => !editor.d.sending && editor.d.view.texts[1]?.text === 'ne song now', null, { timeout: 15000 });
  assert.deepEqual(await page.evaluate(() => editor.d.view.texts.map(t => t.text)), [first, 'ne song now'], 'the first text got the keys');
  // also when the first one was only empty
  slow = 0; await page.evaluate(async () => { const { d } = editor; await editor.change(d, { text: d.view.texts[1].id, set: null }); await editor.change(d, { text: 'hook', set: null }); }); await page.waitForFunction(() => editor.d.view.texts.length === 1 && !editor.d.view.texts[0].text); slow = 500;
  await tool('cuts', 'part'); await page.check('[name=tl-level][value="1"]', { force: true }); await page.click('#tl-add'); await page.waitForTimeout(100); await page.evaluate(() => { editor.change(editor.d, { grade: 'cold' }); }); await page.keyboard.type('hello', { delay: 25 }); await page.waitForFunction(() => !editor.d.sending && editor.d.view.texts[0].text === 'hello', null, { timeout: 15000 });
""")


def test_words_are_never_lost_on_a_slow_phone(pretend):
    """The answers of a phone that is making videos come late. What was typed meanwhile stays, and goes where it belongs."""
    edit(pretend, r"""
  await art({ over: { layout: 'endcard', from: 331 } }); await open('v0'); await ready(); let slow = 500; await page.route('**/edit', async r => { if (r.request().method() === 'POST') await new Promise(ok => setTimeout(ok, slow)); await r.continue(); });
  const texts = () => page.evaluate(() => editor.d.view.texts.map(t => t.text)), [first] = await texts(), atRest = () => page.waitForFunction(() => !editor.d.sending && !editor.d.adding && !Object.keys(editor.d.soon).length && !editor.unsent(editor.d).length);
  // under the artwork, with a pause in the middle
  await tool('art'); await page.click('#end-under'); await page.keyboard.type('Out now', { delay: 20 }); await page.waitForTimeout(780); await page.keyboard.type(' on all platforms', { delay: 60 }); assert.equal(await page.inputValue('#end-under'), 'Out now on all platforms'); await page.waitForTimeout(750); await atRest(); assert.deepEqual(await texts(), [first, 'Out now on all platforms']);
  // the tool is closed before the new text is there: with words it stays, without any it goes
  await tool(null); slow = 900; await page.click('#ed-bar [data-tool=text]'); await page.keyboard.type('hello', { delay: 20 }); await page.evaluate(() => { phoneBack(); }); await atRest(); assert.deepEqual((await texts()).sort(), [first, 'Out now on all platforms', 'hello'].sort());
  await page.click('#ed-bar [data-tool=text]'); await page.waitForTimeout(100); await page.evaluate(() => { phoneBack(); }); await atRest(); assert.equal((await texts()).length, 3, 'an empty one stays behind');
  // the bin is about the new one, and not about the one before
  await page.click('#ed-bar [data-tool=text]'); await page.waitForTimeout(100); await page.click('#th-off'); await atRest(); assert.equal((await texts()).length, 3); assert.equal((await texts())[0], first, 'the first text is gone');
  // and off to another video
  await page.click('#ed-bar [data-tool=text]'); await page.keyboard.type('bye', { delay: 20 }); await page.evaluate(() => { window.was = editor.d; editor.open('v1'); }); await page.waitForFunction(() => was.view.texts.some(t => t.text === 'bye'), null, { timeout: 8000 });
""")


def test_text_while_the_cover_is_open(pretend):
    """The cover shows another moment. The text comes where the line was before that."""
    edit(pretend, r"""
  await open('v0'); await ready(); await seek(30); await tool('cover'); await page.waitForFunction(() => Math.abs(editor.d.at - 1) > 1); await page.click('#ed-bar [data-tool=text]'); await page.waitForFunction(() => editor.d.view.texts.length === 2 && !editor.d.adding);
  near(await page.evaluate(() => editor.d.view.texts[1].at), 30, 1, 'the text is somewhere else'); near(await page.evaluate(() => editor.d.at * 30), 30, 1, 'the line'); await page.keyboard.type('hello'); await page.waitForFunction(() => { const el = editor.onTop(editor.d.view.texts[1].id); return el && !el.gone && /hello/.test(el.img.src); });
""")


def test_escape_lets_go_of_everything_that_is_held(pretend):
    """In the whole song the hand kept holding it, and letting go changed the video."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await tool('song'); const none = async (what, open) => { await page.mouse.move(900, 700, { steps: 4 }); await page.mouse.up(); await page.waitForTimeout(250); assert.deepEqual(await sent(), [], what); assert.equal(await page.evaluate(() => editor.d.tool), open, what + ': the tool is closed'); assert.equal(await page.locator('.drag, [data-on].sg-grip').count(), 0, what); };
  const was = await page.innerText('#tl-top time, #tl-len >> nth=0').catch(() => ''), song = await page.locator('#ed-song').boundingBox(); await page.mouse.move(song.x + song.width * 0.5, song.y + 60); await page.mouse.down(); await page.mouse.move(song.x + song.width * 0.7, song.y + 60, { steps: 6 }); await page.keyboard.press('Escape'); await none('another start', 'song');
  const grip = await page.locator('#sg-grip').boundingBox(); await page.mouse.move(grip.x + grip.width / 2, grip.y + 50); await page.mouse.down(); await page.mouse.move(grip.x + 200, grip.y + 50, { steps: 6 }); await page.keyboard.press('Escape'); await none('another length', 'song');
  // a bar and an edge in the rows: what is let go later is no press either
  await tool('art'); const bar = await page.locator('.tl-bar[data-id=hook]').boundingBox(); await page.mouse.move(bar.x + bar.width / 2, bar.y + bar.height / 2); await page.mouse.down(); await page.mouse.move(bar.x + bar.width / 2 + 90, bar.y + bar.height / 2, { steps: 6 }); await page.keyboard.press('Escape'); await page.mouse.up(); await page.waitForTimeout(200); assert.deepEqual(await sent(), []); assert.equal(await page.evaluate(() => editor.d.tool), 'art', 'it opened what was let go');
  // what was typed as a length does not count
  await tool('song'); await page.evaluate(() => { document.querySelector('[name=ed-len][value=other]')?.click(); }); if (await page.isVisible('#ed-secs')) { await page.fill('#ed-secs', '22'); await page.keyboard.press('Escape'); await page.waitForTimeout(300); assert.deepEqual(await sent(), [], 'Escape changed the length'); assert.equal(await page.evaluate(() => editor.d.tool), null); }
""")


def test_going_back_on_a_phone_closes_what_is_open(pretend):
    """The back button is the button of a phone for "away with this". It left the page with the tool still open."""
    edit(pretend, PHONE + r"""
  const p = await phoneWith(), tool_ = () => p.evaluate(() => editor.d?.tool ?? null), shut = () => p.waitForFunction(() => !editor.d?.tool), home = await p.where();
  await p.tap('#ed-bar [data-tool=text]'); assert.equal(await tool_(), 'text'); await p.goBack(); await shut(); assert.equal(await p.where(), home, 'it left the page');
  await p.tap('#ed-more'); await p.waitForSelector('#ed-menu >> visible=true'); await p.goBack(); await p.waitForSelector('#ed-menu', { state: 'hidden' }); assert.equal(await p.where(), home);
  // closed by hand: the next one back goes where it always went, in one press
  await p.tap('#ed-bar [data-tool=filter]'); await p.tap('#tl-done'); await shut(); const pages = await p.evaluate(() => { location.hash = '#calendar'; return history.length; }); await p.waitForFunction(() => here === '#calendar'); await p.goBack(); await p.waitForFunction(h => here === h, home);
  await p.waitForFunction(() => editor.d?.view); await p.tap('#ed-bar [data-tool=clips]'); await p.evaluate(() => editor.use('clips', 2)); await p.tap('#tl-choose'); await p.waitForSelector('dialog[open]'); await p.goBack(); await p.waitForFunction(() => !document.querySelector('dialog[open]')); assert.equal(await tool_(), 'clips', 'only the window was closed'); await p.goBack(); await shut(); assert.equal(await p.where(), home);

  // the app for Android asks the page. "false" means that nothing is left, and only then the app goes away
  const back = () => p.evaluate(() => phoneBack()); await p.tap('#ed-bar [data-tool=cuts]'); assert.equal(await back(), true); assert.equal(await tool_(), null); assert.equal(await p.where(), home); assert.equal(await back(), true); await p.waitForFunction(() => here === '#review'); assert.equal(await back(), true); await p.waitForFunction(() => here === '#make'); while (await p.evaluate(() => !!M.song)) assert.equal(await back(), true); assert.equal(await back(), false);
  await p.close(); // with a mouse the list of pages stays as it is
  await open('v0'); await ready(); const many = await page.evaluate(() => history.length); await tool('text'); await tool(null); assert.equal(await page.evaluate(() => history.length), many);
""", "chromium")  # the engine of the phone, and the only one that takes more than one finger


def test_fingers_on_the_phone(pretend):
    edit(pretend, PHONE + r"""
  await art(); const p = await phoneWith(), now = () => p.evaluate(() => { const { x, y, size } = editor.thing(editor.d, 'hook'); return { x, y, size }; }), still = () => p.waitForFunction(() => !editor.d.sending && !hand); let was, is, m;
  // somebody who types and moves the text keeps the keyboard of the phone
  await p.evaluate(() => editor.use('text')); await p.tap('#ed-hook'); assert.equal(await p.evaluate(() => document.activeElement.id), 'ed-hook'); await p.waitForTimeout(250); m = await p.evaluate(() => { const r = editor.onTop('hook').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; });
  was = await now(); await p.finger('touchStart', m); for (let i = 1; i <= 8; i++) await p.finger('touchMove', [m[0], m[1] + i * 8]); await p.finger('touchEnd'); await still(); is = await now(); assert(is.y > was.y + 0.05, 'it did not move'); assert.equal(await p.evaluate(() => document.activeElement.id), 'ed-hook', 'the keyboard went away');
  await p.evaluate(() => $('ed-hook').blur()); await p.waitForTimeout(300);

  // two fingers next to a small text are for the text all the same
  const box = await p.evaluate(() => { const r = $('ed-media').getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height }; }), a = [box.x + box.w * 0.3, box.y + box.h * 0.85], b = [box.x + box.w * 0.7, box.y + box.h * 0.85];
  was = await now(); await p.finger('touchStart', a); await p.finger('touchStart', a, b); for (let i = 1; i <= 8; i++) await p.finger('touchMove', [a[0] - i * 3, a[1]], [b[0] + i * 3, b[1]]); await p.finger('touchEnd'); await still(); is = await now(); assert(is.size > was.size * 1.3, 'two fingers next to it did nothing: ' + is.size);

  // two fingers on the rows make them wider, and one on them while it plays is not pulled back
  await p.evaluate(() => editor.done()); await p.waitForTimeout(200); const [rx, ry] = await p.middle('#tl-wave'); assert.equal(await p.evaluate(() => editor.d.zoom), 1);
  await p.finger('touchStart', [rx - 30, ry]); await p.finger('touchStart', [rx - 30, ry], [rx + 30, ry]); for (let i = 1; i <= 8; i++) await p.finger('touchMove', [rx - 30 - i * 8, ry], [rx + 30 + i * 8, ry]); await p.finger('touchEnd'); const zoom = await p.evaluate(() => editor.d.zoom); assert(zoom > 2, 'two fingers on the rows: ' + zoom); assert.equal(await p.evaluate(() => visualViewport.scale), 1, 'the whole page got bigger');
  await p.evaluate(() => { $('tl-box').scrollLeft = 0; editor.seek(0.1); }); await p.tap('#tl-play'); await p.waitForFunction(() => editor.playing && editor.d.at > 0.4); const [cx, cy] = await p.middle('#tl-box'); await p.finger('touchStart', [cx + 60, cy]); for (let i = 1; i <= 10; i++) { await p.finger('touchMove', [cx + 60 - i * 18, cy]); await p.waitForTimeout(16); } await p.finger('touchEnd'); await p.waitForTimeout(500);
  const left = await p.evaluate(() => $('tl-box').scrollLeft); assert(left > 60, 'the rows went back to the line at once: ' + left); assert(await p.evaluate(() => editor.playing), 'it stopped'); await p.tap('#tl-play');
""", "chromium")  # the engine of the phone, and the only one that takes more than one finger


def test_the_text_tool_on_a_phone(pretend):
    edit(pretend, PHONE + r"""
  await art(); for (const [w, high] of [[412, 860], [360, 740]]) {
    const p = await phoneWith(w, high), box = s => p.evaluate(s => { const e = document.querySelector(s), r = e.getBoundingClientRect(); return e.offsetParent && r.width ? { x: r.left, y: r.top, right: r.right, end: r.bottom } : null; }, s); await p.evaluate(() => editor.use('text')); await p.waitForTimeout(250);
    const copy = p.locator('#ed-words .ed-sub [data-share=words]'); assert(await copy.isVisible(), 'no way to copy the text to the others'); if (w === 412) assert.equal((await copy.innerText()).replace(/\s+/g, ' '), 'Copy to all 3'); assert((await copy.boundingBox()).height >= 44);
    const places = {}; for (const part of ['look', 'time', 'size']) { await p.check(`[name=sub-text][value=${part}]`, { force: true }); await p.waitForTimeout(120); places[part] = [await box('.stamp, #ed-view'), await box('.ed-sub'), await box('#ed-hook')]; } assert.deepEqual(places.time, places.look, 'the video moves from one to the other'); assert.deepEqual(places.size, places.look, 'the video moves from one to the other');
    // a handle is as wide as a thumb needs it
    await p.evaluate(() => editor.done()); await p.waitForTimeout(150); const wide = await p.evaluate(() => { const e = document.querySelector('.tl-edge'), r = e.getBoundingClientRect(), y = r.top + r.height / 2; let n = 0; for (let x = r.left - 30; x < r.right + 30; x++) n += document.elementFromPoint(x, y) === e; return n; }); assert(wide >= 20, 'the edge between two speeds is ' + wide + ' wide');
    // the box for a new tag is there without looking for it, also when there are a lot of them
    await p.tap('#ed-bar [data-tool=caption]'); await p.check('[name=sub-caption][value=youtube]', { force: true }); await p.evaluate(() => { editor.d.tags = Array.from({ length: 18 }, (_, i) => 'some tag ' + i); editor.paint(); }); await p.waitForTimeout(150); assert(await p.evaluate(() => { const r = $('ed-tag').getBoundingClientRect(), t = $('ed-tags').getBoundingClientRect(); return r.width > 90 && r.top >= t.top && r.bottom <= t.bottom && document.elementFromPoint(r.left + 20, r.top + r.height / 2) === $('ed-tag'); }), 'the box for a new tag is out of sight'); await calmOf(p);
  }
""".replace("await calmOf(p)", "await p.close()"), "chromium")  # the engine of the phone, and the only one that takes more than one finger


def test_a_new_video_can_be_heard_before_its_film_is_there(pretend):
    """Right after Make the song is there and the cuts are, so Play plays. The bar on Play says how far the video really is."""
    edit(pretend, HEARD + r"""
  await at('make'); await it(s => { s.hold = true; s.videos.push({ ...s.videos[0], id: 'n0', batch_id: 'new', status: 'rendering', progress: 0.4, hook: 'line one', captions: {}, planned: false, created: new Date().toISOString() }); }); await at('review'); await comes('#review/edit/n0'); await page.waitForFunction(() => $('tl-play').textContent.trim() === 'Making it');
  assert(await page.isDisabled('#tl-play')); assert.equal(await page.evaluate(() => $('tl-made').style.width), '40%', 'the bar tells something else than the program'); await page.waitForFunction(() => $('ed-told').textContent.length > 5); assert(await page.isHidden('#ed-big'));
  await it(s => { const v = s.videos.find(v => v.id === 'n0'); v.captions = s.videos[0].captions; v.planned = true; v.progress = 0.5; }); await comesUp('.tl-pic'); await page.waitForFunction(() => !$('tl-play').disabled && $('tl-play').textContent.trim() === 'Play'); assert(await page.isVisible('#ed-big'), 'no Play on the video itself'); assert(await page.isHidden('#tl-made'));
  const first = await page.getAttribute('#ed-soon', 'src'); await page.click('#ed-big'); await page.waitForFunction(() => editor.playing && editor.d.at > 0.3, null, { timeout: 15000 }); await page.evaluate(() => { editor.paintPicture = () => {}; }); /* not only when there is news */ assert.equal(await page.innerText('#tl-play'), 'Stop'); await page.waitForFunction(src => $('ed-soon').getAttribute('src') !== src, first); // the picture goes along with the song
  await page.click('#tl-play'); await page.waitForFunction(() => !editor.playing);
""")


def test_what_the_apps_put_over_the_video_is_said_with_what_to_do(pretend):
    edit(pretend, r"""
  await art({ over: { layout: 'corner', from: 0 } }); await open('v0'); await ready(); await tool('text'); const tip = async () => await page.isVisible('#ed-covered') ? page.innerText('#ed-covered') : '', to = async set => { await page.evaluate(s => { const { d } = editor; editor.put(d, 'hook', s); editor.hold(); }, set); await page.waitForTimeout(80); return tip(); };
  const free = { x: 490 / 1080, y: 0.4, size: 0.6 }; assert.equal(await to(free), ''); assert.equal(await to({ ...free, y: 0.86 }), "TikTok's words go here.\nMove this text up"); assert.equal(await to({ ...free, y: 0.04 }), "TikTok's buttons go here.\nMove this text down"); assert.equal(await to({ ...free, x: 0.8 }), "TikTok's buttons go here.\nMove this text to the left");
  assert.equal(await to({ ...free, x: 0.1 }), 'This is too close to the edge.\nMove this text to the right'); assert.equal(await to({ ...free, size: 2.4 }), "TikTok's buttons go here.\nMake this text smaller");
  // it stands right next to the text and on nothing
  for (const y of [0.86, 0.04, 0.78]) { await to({ ...free, y }); const [t, w, k] = await page.evaluate(() => ['#ed-covered', '#ed-held', '#ed-held [data-at=turn]'].map(s => document.querySelector(s)?.getBoundingClientRect()).map(r => r && [r.top, r.bottom])); assert(t[1] <= w[0] + 1 || t[0] >= w[1] - 1, `the words lie on the text at ${y}: ${JSON.stringify([t, w])}`); assert(t[1] <= k[0] + 1 || t[0] >= k[1] - 1, 'the words lie on the knob at ' + y); assert(Math.min(Math.abs(t[1] - w[0]), Math.abs(t[0] - w[1])) < 80, 'far from what it is about'); }
""")


def test_the_marks_on_the_video_leave_the_texts_alone(pretend):
    """The big Play mark, "Updating" and the knob that turns: none of them lies on words, and not on each other."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await tool('text'); const rects = () => page.evaluate(() => { const at = e => { const r = e.getBoundingClientRect(); return [r.top, r.bottom, r.left, r.right].map(Math.round); }, on = e => e.offsetParent && getComputedStyle(e).visibility !== 'hidden' && e.getBoundingClientRect().width > 0; return { texts: editor.layers(editor.d).map(t => editor.onTop(t.id)).filter(e => !e.gone && e.box).map(at), mark: on($('ed-mark')) && at($('ed-mark')), pill: on($('ed-pill')) && at($('ed-pill')), knob: on(document.querySelector('#ed-held [data-at=turn]')) && at(document.querySelector('#ed-held [data-at=turn]')) }; });
  const over = (a, b) => a && b && a[0] < b[1] - 3 && b[0] < a[1] - 3 && a[2] < b[3] - 3 && b[2] < a[3] - 3, clean = async why => { const { texts, mark, pill, knob } = await rects(); for (const t of texts) { assert(!over(mark, t), why + ': Play lies on a text'); assert(!over(pill, t), why + ': Updating lies on a text'); } assert(!over(mark, knob), why + ': Play lies on the knob'); assert(!over(mark, pill), why + ': Play lies on Updating'); return { mark, pill, knob }; };
  for (const y of [0.2, 0.35, 0.5, 0.62, 0.8, 0.92]) { await page.evaluate(y => { editor.put(editor.d, 'hook', { x: 0.45, y, size: 1 }); editor.hold(); }, y); const { mark, knob } = await clean('text at ' + y); assert(mark && knob, 'gone at ' + y); }
  await page.evaluate(() => { editor.put(editor.d, 'hook', { x: 0.45, y: 0.9, size: 1 }); editor.now(editor.d, 'hook', 'ed-hook'); }); await page.waitForFunction(() => !editor.d.sending); await freeze(true); await tool('cuts', 'whole'); await page.check('[name=ed-pace][value=hard]', { force: true }); await page.waitForFunction(() => !editor.d.sending); await page.evaluate(() => editor.stop()); await comesUp('#ed-pill'); const { pill } = await clean('Updating'); assert(pill, 'nothing says that it is being made'); await freeze(false); await ready();
  // no room at all: no mark, and Play next to the video is still there
  await tool('text'); await page.check('[name=ed-style][value=big_center]', { force: true }); await ready(); await page.evaluate(() => { editor.put(editor.d, 'hook', { x: 0.5, y: 0.5, size: 2.6, turn: 0 }); editor.hold(); }); await clean('no room'); assert(await page.isEnabled('#tl-play'));
""")


def test_a_filter_is_on_the_video_at_once(pretend):
    """The film with the new filter takes seconds. A picture of this moment lies over the old one until then."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await tool('filter'); await page.waitForFunction(() => all('#ed-grades img').length > 3 && all('#ed-grades img').every(i => i.complete && i.naturalWidth)); const big = []; page.on('request', r => /look\/.*big=1/.test(r.url()) && big.push(r.url())); assert(await page.isHidden('#ed-tint'));
  const colour = () => page.evaluate(() => { const c = $('ed-tint'); if (c.hidden) return null; const { data } = c.getContext('2d').getImageData(0, 0, c.width, c.height), sum = [0, 0, 0]; for (let i = 0; i < data.length; i += 4000) for (const k of [0, 1, 2]) sum[k] += data[i + k]; return sum; });
  await freeze(true); await page.check('#ed-grades [value=red]', { force: true }); await page.waitForFunction(() => !$('ed-tint').hidden, null, { timeout: 1500 }); let c = await colour(); assert(c[0] > c[1] * 3, 'not red: ' + c); await page.waitForFunction(() => editor.tints?.red?.complete && editor.tints.red.naturalWidth); assert(big.some(u => /red/.test(u)), 'only the small picture');
  await page.evaluate(() => { const e = $('ed-amount'); e.value = e.max / 4; e.dispatchEvent(new Event('input', { bubbles: true })); e.dispatchEvent(new Event('change', { bubbles: true })); }); await page.waitForFunction(() => !$('ed-tint').hidden && editor.look(editor.d)[1] < 0.5 && editor.tints.none?.complete); await page.waitForTimeout(100); const less = await colour(); assert(less[1] > c[1] * 1.5, 'how strong it is makes no difference: ' + less + ' and ' + c);
  await freeze(false); await ready(); await page.waitForFunction(() => $('ed-tint').hidden, null, { timeout: 5000 }); await page.waitForFunction(() => $('ed-still').hidden); assert.deepEqual(await page.evaluate(() => editor.d.graded.split(',')[0]), 'red');
""")


def test_a_caption_that_is_too_long_is_never_cut(pretend):
    """Pasted words that were too long lost their end without a word. Now they stay, and it says how much is too much."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await tool('caption', 'words'); const long = 'word '.repeat(460).trim(), most = 2200, too = long.length - most; const cdp = await page.context().newCDPSession(page).catch(() => null); await page.click('#ed-cap'); await page.keyboard.press('ControlOrMeta+A'); await page.keyboard.insertText(long);
  assert.equal(await page.inputValue('#ed-cap'), long, 'the end is gone'); assert.equal(await page.innerText('#ed-count'), `${too} characters too long for TikTok and Instagram`); await page.waitForTimeout(1200); assert.deepEqual(await asked('/api/videos/v0'), [], 'it was sent all the same'); assert(await page.isDisabled('#ed-keep')); assert(await page.isHidden('#ed-retry')); assert.equal(await page.locator('#r-edit .err').count(), 0);
  await page.click('#ed-go'); await page.waitForTimeout(400); assert.equal(await where(), '#review/edit/v0', 'it went on without the caption'); assert.match(await page.innerText('#r-edit .err'), /too long/);
  await page.fill('#ed-cap', 'short enough'); assert.equal((await patch()).captions.all.caption, 'short enough'); await stands('Saved'); assert(await page.isHidden('#ed-count')); await page.waitForFunction(() => !document.querySelector('#r-edit .err'));
""")


def test_a_video_on_the_calendar_says_where_to_go(pretend):
    edit(pretend, r"""
  await it(s => { s.posts = [{ id: 'q1', video_id: 'v0', platform: 'tiktok', status: 'scheduled', when: noon(3), route: 'zernio', url: null, detail: null, hook: '', created: noon(-1) }]; }); await open('v0'); await comesUp('#ed-lock'); assert.match(await page.innerText('#ed-lock'), /It's on the calendar\. To change it, cancel its posts first\./);
  await page.click('#ed-day'); await comes('#calendar'); await page.waitForFunction(k => [document.activeElement, ...all('#calendar [data-day], #calendar [data-key]')].some(e => (e.dataset?.day || e.dataset?.key) === k) || C.day === k, key(3));
  // one from an older version has no cuts to change. The way on is one press
  await it(s => { s.posts = []; }); await page.route('**/edit', r => r.request().method() === 'GET' ? r.fulfill({ status: 409, json: { error: 'This video was made before the cuts could be changed.' } }) : r.continue()); await page.evaluate(() => { editor.desks.clear(); editor.d = null; }); await at('review'); await page.evaluate(() => { location.hash = '#review/edit/v1'; }); await comesUp('#ed-nocuts').catch(() => { throw new Error('nothing says why it can not be changed'); }); await page.click('#ed-remake'); await comes('#make'); assert.equal(await page.evaluate(() => M.song), 's1');
""")


def test_a_lost_answer_is_asked_for_again(pretend):
    """One request that got lost left a page without cuts and without a way on. The same for the song: it stayed silent."""
    edit(pretend, HEARD + r"""
  await art(); let lose = 1; await page.route('**/v1/edit', r => r.request().method() === 'GET' && lose-- > 0 ? r.abort() : r.continue()); await page.evaluate(() => editor.open('v1')); await page.waitForFunction(() => editor.d?.id === 'v1' && editor.d.view, null, { timeout: 6000 }); await comesUp('.tl-pic');
  let songs = 0; await page.route('**/api/songs/s1/audio', r => songs++ ? r.fallback() : r.abort()); await page.evaluate(() => { tune.sound = null; }).catch(() => {}); await reload(); await open('v0'); await ready(); await page.click('#tl-play'); await page.waitForTimeout(3400); await page.evaluate(() => editor.stop()); await page.click('#tl-play'); await until(() => songs > 1, 'the song was asked for only once'); await page.evaluate(() => editor.stop());
""")


def test_what_is_pressed_in_the_meantime_counts(pretend):
    """Slow answers that come when somebody is on to something else change nothing there."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await seek(200); const line = () => page.evaluate(() => editor.frame(editor.d));
  // from the cover to a clip: the line is where that clip is, not where it was before the cover
  await tool('cover'); await page.waitForTimeout(300); await page.evaluate(() => editor.choose(1)); await page.waitForTimeout(200); near(await line(), await page.evaluate(() => editor.d.view.segments[1].at), 2, 'the line jumped back');

  // "Choose" answers late: by then the next video is open, and it keeps its clip
  let letGo; const late = new Promise(ok => { letGo = ok; }); await page.route('**/api/clips', async r => { await late; await r.continue(); }); await tool('clips', 'clip'); await page.click('#tl-choose'); await page.click('#ed-next'); await comes('#review/edit/v1'); letGo(); await page.waitForTimeout(1000); assert.equal(await page.locator('dialog[open]').count(), 0, 'a window for the video before'); assert.deepEqual([await sent('v0'), await sent('v1')], [[], []]);

  // Next goes on as soon as everything is saved. What was typed on while the answer was slow is part of the video too
  await page.unroute('**/api/clips'); await open('v0'); await ready(); await tool('text'); await page.fill('#ed-hook', 'other words'); await page.waitForFunction(() => !editor.d.sending && editor.d.view.texts[0].text === 'other words');
  let go; const slow = new Promise(ok => { go = ok; }); await page.route('**/api/videos/v0/edit/save', async r => { await slow; await r.continue(); }); await page.click('#ed-go'); await page.waitForFunction(() => $('ed-go').getAttribute('aria-busy') === 'true'); assert.equal(await where(), '#review/edit/v0');
  await page.click('#ed-hook'); await page.keyboard.press('End'); await page.keyboard.type(' and more'); go(); await comes('#review/post'); await page.waitForFunction(() => videoOf('v0').hook === 'other words and more' && !videoOf('v0').unsaved && videoOf('v0').status === 'ready'); assert.equal(await where(), '#review/post');
""")


def test_small_things_that_hands_do(pretend):
    edit(pretend, r"""
  await page.addInitScript(() => Object.defineProperty(navigator, 'platform', { get: () => 'MacIntel' })); await reload(); assert(await page.evaluate(() => isMac)); // on every computer that tests this
  await art(); await open('v0'); await ready(); const wave = await page.locator('#tl-wave').boundingBox(), y = wave.y + wave.height / 2, plays = () => page.evaluate(() => editor.playing);
  // a press that shakes a little is still a press
  await page.mouse.move(wave.x + 200, y); await page.mouse.down(); await page.mouse.move(wave.x + 205, y + 2, { steps: 3 }); await page.mouse.up(); near(await page.evaluate(() => editor.d.at), 200 / wave.width * 15, 0.12, 'five pixels made a drag of it');
  // Ctrl and a press is the other button of a Mac
  await page.evaluate(() => editor.seek(0)); await page.keyboard.down('Control'); await page.mouse.click(wave.x + 300, y); await page.keyboard.up('Control'); await page.waitForTimeout(150); assert(!await plays(), 'the other button plays');
  // the button came up outside the window: coming back without it moves nothing
  const bar = await page.locator('.tl-bar[data-id=hook]').boundingBox(); await page.mouse.move(bar.x + 100, bar.y + bar.height / 2); await page.mouse.down(); await page.mouse.move(bar.x + 140, bar.y + bar.height / 2, { steps: 3 }); await page.evaluate(() => { dispatchEvent(new PointerEvent('pointermove', { pointerId: 1, pointerType: 'mouse', buttons: 0, clientX: 900, clientY: 300, bubbles: true })); }); assert.equal(await page.evaluate(() => !!pull), false, 'it still hangs on the mouse'); await page.mouse.up(); await page.waitForTimeout(200); assert.deepEqual(await sent(), []);
  // Space that is held down does not make it stutter
  await page.evaluate(() => document.activeElement.blur()); const was = await plays(); await page.keyboard.down(' '); for (let i = 0; i < 5; i++) await page.keyboard.down(' '); await page.keyboard.up(' '); assert.equal(await plays(), !was, 'every repeat counted'); await page.evaluate(() => editor.stop());
  // the handle for the length lies on top of the flag of a drop
  await tool('song'); assert(await page.evaluate(() => Number(getComputedStyle($('sg-grip')).zIndex) > (Number(getComputedStyle(document.querySelector('#sg-drops button')).zIndex) || 0)));
  // Stop looks like Stop
  await page.click('#tl-play'); await page.waitForFunction(() => editor.playing); assert.equal(await page.getAttribute('#tl-play use', 'href'), '#i-stop'); await page.click('#tl-play'); assert.equal(await page.getAttribute('#tl-play use', 'href'), '#i-play');
""")


def test_the_keys_stay_where_somebody_works(pretend):
    """A button that goes grey or away gives the keys to its neighbour, not to the top of the page."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); const on = () => page.evaluate(() => document.activeElement.id || document.activeElement.tagName); await tool('clips', 'clip'); await page.evaluate(() => editor.use('clips', 1)); await page.focus('#tl-before'); await page.keyboard.press('Enter'); await page.waitForFunction(() => $('tl-before').disabled); await page.waitForTimeout(80); assert.equal(await on(), 'tl-after');
  await tool('text'); await page.click('#ed-add'); await page.waitForFunction(() => editor.d.view.texts.length === 2 && document.activeElement === $('ed-hook')); await ready(); await page.focus('#th-off'); await page.keyboard.press('Enter'); await page.waitForFunction(() => editor.d.view.texts.length === 1); await page.waitForTimeout(100); assert(await page.evaluate(() => $('r-edit').contains(document.activeElement)), 'the keys are at the top of the page: ' + await on());

  // "Reset" is there when there is something to put back
  await ready(); const off = () => page.evaluate(() => getComputedStyle($('th-back')).visibility === 'hidden'); assert(await off()); await page.click('#th-more'); await page.waitForTimeout(60); assert(!await off(), 'no way back'); await ready(); await page.click('#th-back'); await ready(); assert(await off()); assert.equal((await thing()).size, 1);
""")


def test_a_red_line_goes_when_it_is_over(pretend):
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); await tool('text'); await page.route('**/v0/edit', r => r.request().method() === 'POST' ? r.abort() : r.continue()); await page.fill('#ed-hook', 'not saved'); await comesUp('#r-edit .err'); await comesUp('#ed-retry'); assert.match(await page.evaluate(() => $('ed-told') && $('ed-saved').textContent), /not saved|Not saved/i);
  await page.unroute('**/v0/edit'); await page.click('#ed-retry'); await page.waitForFunction(() => editor.d.view.texts[0].text === 'not saved'); await page.waitForFunction(() => !document.querySelector('#r-edit .err'), null, { timeout: 4000 }); await page.waitForFunction(() => $('ed-retry').hidden);
""")


def test_a_deleted_video_gives_its_films_back(pretend):
    """Every film of an open video is in memory. They went when the page moved on, but not when the video was deleted."""
    edit(pretend, r"""
  await art(); await open('v0'); await ready(); const films = await page.evaluate(() => { window.gone = []; const free = URL.revokeObjectURL; URL.revokeObjectURL = u => { gone.push(u); return free.call(URL, u); }; return [...editor.d.films.values()].filter(u => typeof u === 'string'); }); assert(films.length, 'no film to begin with');
  await page.click('#ed-more'); await page.click('#ed-del'); await page.locator('dialog[open] .btn').filter({ hasText: /Delete/ }).last().click(); await page.waitForFunction(() => editor.d?.id !== 'v0'); await page.waitForFunction(all => all.every(u => gone.includes(u)), films, { timeout: 5000 });
""")


def test_the_box_for_a_new_tag_is_the_first_thing_there(pretend):
    """With 16 tags it was below all of them, and the last row was cut in two."""
    edit(pretend, r"""
  await art(); await it(s => { s.videos[0].captions.youtube.tags = Array.from({ length: 16 }, (_, i) => 'some tag ' + i); }); await open('v0'); await ready(); await tool('caption', 'youtube');
  for (const [width, height] of [[1280, 860], [1100, 692], [961, 700], [412, 860]]) { await page.setViewportSize({ width, height }); await page.waitForTimeout(150); const why = `${width}x${height}: `, { box, input, tags, on } = await page.evaluate(() => { const at = e => { const r = e.getBoundingClientRect(); return [r.top, r.bottom, r.left, r.width]; }, i = at($('ed-tag')); return { box: at($('ed-tags')), input: i, tags: all('#ed-tags-l > *').map(at), on: document.elementFromPoint(i[2] + 20, (i[0] + i[1]) / 2) === $('ed-tag') }; });
    assert(on && input[3] >= 90 && input[0] >= box[0] && input[1] <= box[1], why + 'the box for a new tag is out of sight'); assert.equal(tags.length, 16); for (const [top, end] of tags) assert(end <= box[1] + 0.5 || top >= box[1] - 4, why + 'a row is cut in two'); const n = page.locator(':is(#ed-tags-n, #ed-tags-s) >> visible=true'); assert.match(await n.first().innerText(), /^16/); }
  await page.setViewportSize({ width: 1100, height: 692 }); await page.fill('#ed-tag', 'night'); await page.keyboard.press('Enter'); assert.equal((await patch()).captions.youtube.tags.length, 17); assert.equal(await page.inputValue('#ed-tag'), ''); assert.equal(await page.evaluate(() => document.activeElement.id), 'ed-tag', 'the next one has to be looked for');
""")
