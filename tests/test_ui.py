"""The screen: one safe, self-contained file that keeps to the agreed addresses and really works in a browser.

The browser half needs Node with Playwright. Where those are missing it is skipped, the rest always runs.
"""

import io
import json
import re
import shutil
import subprocess
import threading
import wave
from collections import Counter
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest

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
    agreed = {re.sub(r"\{\w+\}", "*", p) for p in re.findall(r"/api/[\w/{}]+", design.replace("{pixabay|zernio}", "{x}"))}
    agreed |= {"/api/posts/*/*"}  # cancel, retry and resolve share a line there
    used = {re.sub(r"\$\{[^}]*\}", "*", p) for p in re.findall(r"['`](/api/[^'`?]*)", SCRIPT)}
    assert len(used) > 20
    assert not used - agreed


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
                         "drop_ok": True}}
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
const { chromium } = require('playwright'), assert = require('assert'), base = process.argv[2];
(async () => {
  const browser = await chromium.launch({ args: ['--autoplay-policy=no-user-gesture-required'] });
  for (const width of [360, 1280]) {
    const page = await browser.newPage({ viewport: { width, height: 800 } }), wrong = [];
    page.setDefaultTimeout(8000);
    page.on('pageerror', e => wrong.push(e.message));
    page.on('console', m => m.type() === 'error' && !/status of 404/.test(m.text()) && wrong.push(m.text())); // no pictures here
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
      const nameless = await page.$$eval('button, a', all => all.filter(e => e.offsetHeight && !(e.innerText.trim() || e.ariaLabel)).map(e => e.outerHTML));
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
    await page.evaluate(() => editor.open('v0')); await page.fill('#ed-hook', 'my own words');
    await fetch(base + 'news'); await page.evaluate(() => refresh());
    assert.equal(await page.inputValue('#ed-hook'), 'my own words');
    await page.click('#ed-save'); await page.waitForTimeout(150);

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
    await page.evaluate(() => { P.only = 'v0'; P.when = 'now'; go('review/post'); });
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
})().catch(e => { console.error(e.message); process.exit(1); });
"""


def has_playwright() -> bool:
    if not shutil.which("node"):
        return False
    look = "require('fs').accessSync(require('playwright').chromium.executablePath())"
    return subprocess.run(["node", "-e", look], capture_output=True, timeout=30).returncode == 0


@pytest.fixture
def pretend():
    """A server that knows one song and three videos, and writes down what the page asks for."""
    box = {"state": example(), "log": []}
    sound = tune()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def answer(self, body, status=200, kind="application/json"):
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/":
                return self.answer(PAGE.replace("__TOKEN__", "secret").encode(), kind="text/html; charset=utf-8")
            if path == "/news":
                box["state"]["videos"][0]["hook"] = "changed elsewhere"
            if path == "/reset":
                box.update(state=example(), log=[])
            if path in ("/news", "/reset", "/api/state"):
                return self.answer(box["state"])
            if path == "/away":
                return self.answer(b"<title>sign in</title>", kind="text/html")
            if path == "/log":
                return self.answer(box["log"])
            if path == "/api/songs/s1/audio":
                return self.answer(sound, kind="audio/wav")
            self.answer({"error": "gone"}, 404)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            box["log"].append({"path": self.path, "token": self.headers.get("X-Postman"), "body": body})
            if self.path == "/api/approve":
                return self.answer({"error": "The pretend server says no."}, 409)
            if self.path.startswith("/api/connect/"):
                return self.answer({"url": f"http://{self.headers['Host']}/away"})
            if self.path == "/api/songs/s1/beat":
                a = box["state"]["songs"][0]["analysis"]
                a["first_downbeat"] += body.get("nudge", 0) * BEAT
                return self.answer(box["state"]["songs"][0])
            self.answer({"ok": True})

        do_PATCH = do_PUT = do_DELETE = do_POST

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()
    server.server_close()


def test_in_a_browser(pretend):
    if not has_playwright():
        pytest.skip("needs Node with Playwright")
    script = DRIVE.replace("}, BEAT);", "}, %r);" % BEAT)
    done = subprocess.run(["node", "-e", script, "x", pretend], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    for line in done.stdout.splitlines():
        log = json.loads(line)
        assert {x["token"] for x in log} == {"secret"}
        assert [x["path"] for x in log] == ["/api/connect/zernio/instagram", "/api/videos/v0", "/api/songs/s1/beat",
                                           "/api/approve"]
        assert log[1]["body"] == {"hook": "my own words"} and log[2]["body"] == {"nudge": 0.25}
        sent = log[3]["body"]
        assert sent["video_ids"] == ["v0"] and sent["platforms"] == ["tiktok"] and sent["when"] == "now"
        assert sent["previewed"] is True and sent["consent"] is True
        assert sent["tiktok"] == {"privacy": "PUBLIC_TO_EVERYONE", "allow_comment": False, "allow_duet": False,
                                  "allow_stitch": False, "commercial": "none"}
