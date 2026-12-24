"""The screen: one safe, self-contained file that keeps to the agreed addresses and really works in a browser.

The browser half needs Node with Playwright. Where those are missing it is skipped, the rest always runs.
MRPOSTMAN_BROWSER picks the engine: chromium when it is not set, webkit is what the window of the Mac app uses. A browser
that was asked for by name and is missing is a failure, so nothing is skipped without anybody noticing.
"""

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import wave
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from postman import ff
from postman.textart import hook_png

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
    agreed = {re.sub(r"\{\w+\}", "*", p) for p in re.findall(r"/api/[\w/{}]+", design.replace("{pixabay|zernio}", "{x}"))}
    agreed |= {"/api/posts/*/*"}  # cancel, retry and resolve share a line there
    agreed |= {f"/api/videos/*/{x}" for x in ("edit", "edit/file", "edit/save", "cover", "frame/*", "share")}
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
    await page.evaluate(() => editor.open('v0')); await page.fill('#ed-hook', 'my own words');
    await fetch(base + 'news'); await page.evaluate(() => refresh());
    assert.equal(await page.inputValue('#ed-hook'), 'my own words');
    assert.match(await page.innerText('#ed-say'), /saves by itself/); await page.waitForTimeout(100);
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
})().catch(e => { console.error(e.message); process.exit(1); });
"""


def in_browser(script: str, base: str, engine: str | None = None) -> str:
    asked = os.environ.get("MRPOSTMAN_BROWSER")
    engine = engine or asked or "chromium"
    look = f"require('fs').accessSync(require('playwright')['{engine}'].executablePath())"
    if not shutil.which("node") or subprocess.run(["node", "-e", look], capture_output=True, timeout=30).returncode:
        assert not asked, f"{engine} is not here"
        pytest.skip("needs Node with Playwright")
    done = subprocess.run(["node", "-e", script, "x", base, engine], capture_output=True, text=True, timeout=90)
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.fixture
def pretend():
    """A server that knows one song and three videos, and writes down what the page asks for."""
    box = {"state": example(), "log": [], "answers": {"/api/approve": [409, {"error": "The pretend server says no."}]}}
    sound, studio = tune(), Studio(box)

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
            if "GET " + path in box["answers"]:
                status, answer = box["answers"]["GET " + path]
                return self.answer(answer, status)
            if studio.show(self, path):
                return
            self.answer({"error": "gone"}, 404)

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}"
            body = json.loads(body) if body[:1] in b"{[" else "a file"
            if self.path in ("/state", "/answers"):  # the test decides what is true from now on
                box[self.path[1:]].update(body)
                return self.answer({})
            box["log"].append({"path": self.path, "token": self.headers.get("X-Postman"), "body": body})
            if self.path in box["answers"]:
                status, answer = box["answers"][self.path]
                return self.answer(answer, status)
            if self.path == "/api/batches":
                videos = box["state"]["videos"]
                new = [{**videos[0], "id": f"n{i}", "batch_id": "b9", "status": "waiting", "progress": 0,
                        "created": "2026-02-01T00:00:00Z"} for i in range(body["count"])]
                box["state"]["videos"] = videos + new
                box["state"]["settings"]["look"] = {k: body[k] for k in ("pace", "transitions")}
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
            if studio.change(self, self.command, self.path, body):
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


def test_in_a_browser(pretend):
    for line in in_browser(DRIVE.replace("}, BEAT);", "}, %r);" % BEAT), pretend).splitlines():
        log = json.loads(line)
        assert {x["token"] for x in log} == {"secret"}
        assert [x["path"] for x in log] == ["/api/connect/zernio/instagram", "/api/videos/v0/edit", "/api/videos/v0/edit/save",
                                           "/api/songs/s1/beat", "/api/approve"]
        assert log[1]["body"] == {"hook": {"text": "my own words"}} and log[3]["body"] == {"nudge": 0.25}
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
  page.setDefaultTimeout(8000); page.on('pageerror', e => wrong.push(e.message));
  const put = (where, what) => fetch(base + where, { method: 'POST', body: JSON.stringify(what) });
  const it = async (how, look = true) => { const s = await (await fetch(base + 'api/state')).json(); how(s); await put('state', s); if (look) await page.evaluate(() => refresh()); };
  const answer = (path, status, body) => put('answers', { [path]: [status, body] });
  const asked = async path => (await (await fetch(base + 'log')).json()).filter(x => x.path === path).map(x => x.body);
  const at = async where => { await page.evaluate(n => go(n), where); await page.waitForTimeout(100); };
  const next = async () => { await page.click('#r-next'); await page.waitForSelector('#p-go >> visible=true'); };
  const seen = sel => page.locator(sel).first().waitFor({ timeout: 4000 }).catch(() => { throw new Error(sel + ' is not on the screen'); }); // a busy computer paints late
  const day = n => { const d = new Date(); d.setDate(d.getDate() + n); return d; };
  const key = n => { const d = day(n); return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map(x => String(x).padStart(2, '0')).join('-'); };
  const noon = n => { const d = day(n); d.setHours(12, 0, 0, 0); return d.toISOString(); };
  await page.goto(base); await page.waitForFunction(() => S);
  STEPS
  assert.deepEqual(wrong, []);
  await browser.close();
})().catch(e => { console.error(e.message); process.exit(1); });
"""


def tell(pretend, steps, engine=None):
    in_browser(STORY.replace("STEPS", steps), pretend, engine)


def test_the_tick_belongs_to_what_is_on_the_page(pretend):
    tell(pretend, r"""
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
  await page.fill('#p-date', key(5)); await off('another day');
  await page.uncheck('#p-vary'); await off('other minutes');
  await page.selectOption('#p-plats select >> nth=0', 'every2'); await off('another rhythm');
  await page.click('text=Back to the videos'); await page.selectOption('#r-batch', 'b2'); await next(); await off('another set', true);
  await page.click('text=Back to the videos'); await page.selectOption('#r-batch', 'b1'); await next(); await agree();

  // the news came in, but the page has not looked yet: pressing looks first
  await it(s => { s.connections.tiktok.name = '@me'; }, false); await page.click('#p-go'); await page.waitForSelector('#p-sum .err');
  assert.deepEqual(await asked('/api/approve'), []); await agree();
  await page.click('#p-go'); await page.waitForSelector('text=The pretend server says no.');
  const [sent] = await asked('/api/approve'); assert.deepEqual(sent.video_ids, ['v0', 'v1']); assert.deepEqual(sent.platforms, ['tiktok', 'instagram']);
""")


def test_a_video_that_gets_ready_later_does_not_slip_in(pretend):
    tell(pretend, r"""
  await it(s => { s.videos.push({ ...s.videos[0], id: 'v3', status: 'rendering', progress: 0.5 }); });
  await at('review'); await page.click('text=Carry on with the 2 that are ready'); await page.waitForSelector('#p-go >> visible=true');
  await page.selectOption('#tt-privacy', 'SELF_ONLY'); await page.check('#p-seen');
  await it(s => { s.videos[3].status = 'ready'; });
  assert.equal(await page.innerText('#p-seen-t'), 'I watched these 2 videos'); assert(await page.isChecked('#p-seen'));
  await page.click('#p-go'); await page.waitForSelector('text=The pretend server says no.');
  assert.deepEqual((await asked('/api/approve'))[0].video_ids, ['v0', 'v1']);
  await page.click('text=Back to the videos'); await next(); // now all three
  assert.equal(await page.innerText('#p-seen-t'), 'I watched these 3 videos'); assert(!await page.isChecked('#p-seen'));
""")


def test_more_videos_start_after_the_posts_that_wait(pretend):
    tell(pretend, r"""
  const post = (id, platform, status, n) => ({ id, video_id: 'x' + id, platform, status, when: noon(n), route: 'zernio', url: null, detail: null, hook: '', created: noon(-2) });
  await it(s => {
    s.connections.instagram.ok = true;
    s.posts = [post('a', 'tiktok', 'scheduled', 3), post('b', 'tiktok', 'sending', 4), post('c', 'tiktok', 'cancelled', 8), post('d', 'tiktok', 'failed', 8), post('h', 'tiktok', 'posted', 8), post('e', 'instagram', 'scheduled', 6), post('f', 'youtube', 'scheduled', 9)];
    s.videos.push({ ...s.videos[0], id: 'w0', batch_id: 'b2', created: '2025-01-01T00:00:00Z' });
  });
  await at('review'); await page.selectOption('#r-batch', 'b1'); await next();
  assert.equal(await page.inputValue('#p-date'), key(7)); await seen('#p-last'); assert.match(await page.innerText('#p-last'), /waiting until .*\. This starts the day after\./);
  await page.uncheck('#on-instagram'); assert.equal(await page.inputValue('#p-date'), key(5));
  await page.fill('#p-date', key(2)); await it(s => { s.posts[0].when = noon(5); });
  assert.equal(await page.inputValue('#p-date'), key(2), 'the day the person picked'); assert.doesNotMatch(await page.innerText('#p-last'), /day after/);

  // once this lot is on the calendar, the next lot starts clean and after it
  await page.selectOption('#tt-privacy', 'SELF_ONLY'); await page.check('#p-seen');
  const lot = [post('g', 'tiktok', 'approved', 2), post('i', 'tiktok', 'approved', 3), post('j', 'tiktok', 'approved', 4)];
  await answer('/api/approve', 200, { posts: lot }); await page.click('#p-go'); await page.waitForSelector('#calendar >> visible=true');
  assert.equal((await asked('/api/approve'))[0].start_date, key(2));
  await it(s => { s.posts.push(...lot); });
  await at('review/post'); assert.equal(await page.inputValue('#p-date'), key(6)); assert(!await page.isChecked('#p-seen'));

  await it(s => { s.posts = []; }); assert.equal(await page.inputValue('#p-date'), key(1)); assert(!await page.isVisible('#p-last'));
""")


def test_a_few_waiting_posts_do_not_push_the_month_away(pretend):
    tell(pretend, r"""
  const month = n => it(s => { s.videos = Array.from({ length: n }, (_, i) => ({ ...s.videos[0], id: 'm' + i })); });
  const wait = days => it(s => { s.posts = days.map(n => ({ id: 'w' + n, video_id: 'x' + n, platform: 'tiktok', status: 'scheduled', when: noon(n), route: 'zernio', url: null, detail: null, hook: '', created: noon(-2) })); });
  const facebook = ok => it(s => { s.connections.facebook = { ...s.connections.facebook, ok, name: 'My page' }; });
  const offers = async (n, says) => { assert.equal(await page.inputValue('#p-date'), key(n)); assert(await page.isVisible('#p-last')); assert.match(await page.innerText('#p-last'), says); };
  const upTo = n => Array.from({ length: n }, (_, i) => i + 1), after = /day after\.$/, shared = /Some of these days already have one\.$/, free = /These days are still free\.$/;
  await month(28); await wait([1]); await at('review'); await next(); await offers(2, after);
  await facebook(true); await offers(1, shared); // the 28th day would be too far away for Facebook
  await wait([39]); await offers(1, free);
  await wait([3, 39]); await offers(1, shared); await facebook(false); await offers(4, free);
  await facebook(true); await wait(upTo(28)); await offers(29, after); // never a whole month on top of another one
  await page.uncheck('#on-facebook'); await offers(29, after); await page.check('#on-facebook');
  await month(25); await wait(upTo(3)); await offers(4, after); // the rest of a month that was started earlier
  await month(10); await wait(upTo(28).slice(9)); await offers(1, shared); // only the 10th day is shared
  await wait([]); assert.equal(await page.inputValue('#p-date'), key(1)); assert(!await page.isVisible('#p-last'));
""")


def test_one_video_gets_a_day_of_its_own(pretend):
    tell(pretend, r"""
  const wait = days => it(s => { s.posts = days.map(n => ({ id: 'w' + n, video_id: 'x' + n, platform: 'tiktok', status: 'scheduled', when: noon(n), route: 'zernio', url: null, detail: null, hook: '', created: noon(-2) })); });
  await it(s => { s.videos = [{ ...s.videos[0], id: 'one', batch_id: 'b9' }]; s.settings.last_post = { platforms: ['tiktok', 'youtube'], when: 'schedule', time: '23:59', vary: false }; });
  await wait([]); await at('review/post'); assert.equal(await page.inputValue('#p-date'), key(0)); assert(!await page.isVisible('#p-last')); assert.match(await page.innerText('#p-facts'), /, 11:59/); assert.doesNotMatch(await page.innerText('#p-facts'), / to /);
  await wait([0, 1, 3]); assert.equal(await page.inputValue('#p-date'), key(2)); assert.match(await page.innerText('#p-last'), /This day is still free\.$/); // not on top of another post, at the very same minute
  await wait([0, 1]); assert.equal(await page.inputValue('#p-date'), key(2)); assert.match(await page.innerText('#p-last'), /day after\.$/);
  await page.fill('#p-date', key(1)); assert.match(await page.innerText('#p-last'), /This day already has one\.$/); // the person may still want that
""")


def test_a_day_typed_on_the_keyboard_stays_that_day(pretend):
    tell(pretend, r"""
  await at('review'); await next(); const year = new Date().getFullYear() + 1, P_date = () => page.evaluate(() => P.date);
  const type = async (box, ...parts) => { // Apple's box waits for the arrow key between month, day and year, Chrome's goes on by itself
    await page.focus(box); for (const [i, part] of parts.entries()) { if (i && chosen.name() === 'webkit') await page.keyboard.press('ArrowRight'); await page.keyboard.type(part, { delay: 60 }); }
  };
  await type('#p-date', '01', '15', String(year)); await page.evaluate(() => refresh()); // news in the meantime changes nothing
  assert.equal(await page.inputValue('#p-date'), `${year}-01-15`); assert.equal(await P_date(), `${year}-01-15`);
  assert.match(await page.innerText('#p-facts'), /Jan 15/);
  await page.locator('#p-date').blur(); await type('#p-date', '12', '28'); assert.equal(await page.inputValue('#p-date'), `${year}-12-28`); assert.equal(await P_date(), `${year}-12-28`);
  assert.equal(await page.getAttribute('#p-date', 'min'), key(0));
  await type('#p-time', '07', '30', 'PM'); await page.evaluate(() => refresh()); assert.equal(await page.evaluate(() => P.time), '19:30'); assert.match(await page.innerText('#p-facts'), /7:30/);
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

  // What is heard is what is seen: after dragging the 1, every click sits on the new lines.
  await page.evaluate(() => { starts = []; }); await dragOne(40, 'Alt'); await page.waitForTimeout(600); const now = await view(); assert(now.playing); near(now.first, first + 40 * now.span / box.width, 0.0002, 'the 1');
  const off = await page.evaluate(len => { const [song, ...clicks] = starts.slice(starts.map(c => c.from !== undefined).lastIndexOf(true)); return clicks.map(c => { const x = (song.from + c.t - song.t - beat.a.first_downbeat) / len; return Math.abs(x - Math.round(x)) * len; }); }, len);
  assert(off.length > 2 && Math.max(...off) < 1e-4, 'clicks off by ' + off.join());
  await page.mouse.wheel(50, 0); await page.waitForTimeout(60); assert(!(await view()).playing); await page.waitForTimeout(450); assert((await view()).playing, 'the wheel lets go by itself');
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
  await page.waitForTimeout(200); const same = await wheel(0, 90); assert.equal(same.left, now.left); assert.equal(same.span, 3); assert(await page.evaluate(() => scrollY) > 50, 'the page does not scroll any more');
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
  let body = await last(); assert.deepEqual([body.count, body.pace, body.transitions], [1, 'auto', all7]);

  await at('make'); await page.check('[name=many][value="7"]'); await says(/^Make 7 videos\n/); assert.equal(await page.inputValue('#m-num'), '7');
  for (const [typed, get, words] of [['12', '12', /^Make 12 videos/], ['99', '30', /^Make 30 videos/], ['', '30', /^Make 30 videos/], ['0', '30', /^Make 30 videos/], ['1', '1', /^Make 1 video\n/], ['5', '5', /^Make 5 videos/]]) {
    await page.fill('#m-num', typed); await page.locator('#m-num').blur(); await says(words); assert.equal(await page.inputValue('#m-num'), get, 'typed ' + typed); assert.equal(await page.locator('[name=many]:checked').count(), ['1', '30'].includes(get) ? 1 : 0);
  }
  await page.check('[name=pace][value=calm]'); await page.uncheck('#m-ways [value=hits]'); await page.uncheck('#m-ways [value=whip]');
  await page.reload(); await page.waitForFunction(() => S); await says(/^Make 5 videos/); // all of it is remembered
  await page.click('#go-one'); await page.waitForFunction(() => location.hash === '#review/edit/n0'); body = await last(); assert.deepEqual([body.count, body.pace, body.transitions], [5, 'calm', ['cut', 'zoom', 'fade']]);
  await at('make'); await page.uncheck('#m-ways [value=zoom]'); await page.uncheck('#m-ways [value=fade]'); await seen('text=Only plain cuts.'); await page.click('#go-one'); await page.waitForTimeout(150); assert.deepEqual((await last()).transitions, ['cut']);

  // another browser, or another window: what the last videos were made with
  await page.evaluate(() => localStorage.clear()); await it(s => { s.settings.look = { pace: 'hard', transitions: ['cut', 'whip'] }; }, false); await page.reload(); await page.waitForFunction(() => S); await at('make'); await page.click('#m-songs button');
  assert(await page.isChecked('[name=pace][value=hard]')); assert.deepEqual(await page.$$eval('#m-ways input', all => all.map(b => b.checked)), [false, false, true, false]);
""")


# Somebody who posted before, with four places connected.
AGAIN = r"""
  const last = { platforms: ['tiktok', 'youtube'], tiktok: { account: 'a1', privacy: 'PUBLIC_TO_EVERYONE', allow_comment: true, allow_duet: true, allow_stitch: false, commercial: 'none' }, time: '19:15', vary: false, cadence: { tiktok: 'daily', youtube: 'every2' }, when: 'schedule' };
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
  assert.deepEqual(await page.$$eval('#p-plats select', all => all.filter(b => b.offsetHeight).map(b => b.value)), ['daily', 'every2']);
  assert.equal(await page.inputValue('#p-time'), '19:15'); assert(!await page.isChecked('#p-vary'));
  assert.equal(await page.innerText('#tt-said'), 'Everyone can see it, comments on, duets on, stitches off. Same as last time.'); assert(!await page.isVisible('#tt-privacy'));
  await refuse(/Watch the videos first/); await page.check('#p-seen'); await page.click('#p-go'); await page.waitForSelector('text=The pretend server says no.');
  const [sent] = await asked('/api/approve'), { account, ...answers } = last.tiktok; assert.deepEqual(sent.tiktok, answers); assert.deepEqual([sent.platforms, sent.time, sent.vary, sent.cadence], [last.platforms, '19:15', false, last.cadence]);

  // Change opens the questions with those answers in them.
  await page.click('#tt-change'); await seen('#tt-privacy'); assert(!await page.isVisible('#tt-said')); assert.equal(await page.inputValue('#tt-privacy'), 'PUBLIC_TO_EVERYONE'); assert(await page.isChecked('#tt-duet')); await page.uncheck('#tt-duet');
  await page.evaluate(() => refresh()); await seen('#tt-privacy'); assert(!await page.isChecked('#tt-duet'), 'the change is gone');

  // What is pressed here counts from then on, also after a restart.
  await page.fill('#p-time', '20:00'); await page.check('#on-facebook'); await page.reload(); await page.waitForFunction(() => S); await at('review/post'); assert.equal(await page.inputValue('#p-time'), '20:00'); assert(await page.isChecked('#on-facebook'));
""")


def test_another_tiktok_account_is_asked_again(pretend):
    tell(pretend, AGAIN + r"""
  const blank = async why => { await seen('#tt-privacy'); assert(!await page.isVisible('#tt-said'), why); assert.equal(await page.inputValue('#tt-privacy'), '', why); for (const id of ['#tt-comment', '#tt-duet', '#tt-stitch', '#tt-own', '#tt-paid']) assert(!await page.isChecked(id), why + id); };
  await at('review/post'); await seen('#tt-said');
  await it(s => { Object.assign(s.connections.tiktok, { account: 'a2', name: '@other' }); }); await blank('another account'); await watch(); await refuse(/Choose who can see it/);
  await it(s => { Object.assign(s.connections.tiktok, { account: 'a1', name: 'Nova' }); }); await seen('#tt-said');
  await it(s => { s.connections.tiktok.privacy_options = ['SELF_ONLY']; s.connections.tiktok.name = 'Nova '; }); assert.equal(await page.inputValue('#tt-privacy'), '', 'TikTok does not allow that any more'); await seen('#tt-privacy');
  await it(s => { delete s.settings.last_post; }, false); await page.evaluate(() => localStorage.clear()); await page.reload(); await page.waitForFunction(() => S); await at('review/post'); await blank('the first time');
  assert.deepEqual(await page.$$eval('#p-plats input', all => all.map(b => b.checked)), [true, true, true, true]);
""")


def test_what_was_watched_here_is_ticked(pretend):
    tell(pretend, AGAIN + r"""
  await at('review/post'); assert(!await page.isChecked('#p-seen')); await page.evaluate(() => { R.seen.add(seenKey(S.videos[0])); paint(); }); assert(!await page.isChecked('#p-seen'), 'only one of four');
  await watch(); assert(await page.isChecked('#p-seen'));
  await page.fill('#p-time', '21:00'); await page.check('#on-facebook'); await page.selectOption('#p-plats select >> nth=0', 'every2'); assert(await page.isChecked('#p-seen'), 'my own changes do not take it away');
  await page.uncheck('#p-seen'); await page.evaluate(() => refresh()); await page.fill('#p-time', '21:30'); assert(!await page.isChecked('#p-seen'), 'it can be taken off'); await page.check('#p-seen');
  await it(s => { s.connections.youtube.name = '@other'; }); assert(!await page.isChecked('#p-seen'), 'another account under my eyes'); await refuse(/Something here changed/); await page.check('#p-seen');
  await it(s => { s.videos[2].rev = 2; }); assert(!await page.isChecked('#p-seen'), 'a new version'); await page.click('#p-go'); await page.waitForSelector('#p-sum .err'); assert.deepEqual(await asked('/api/approve'), []);
""")


def test_one_video_does_not_forget_the_rhythm(pretend):
    tell(pretend, AGAIN + r"""
  await it(s => { s.videos = s.videos.slice(0, 1); s.settings.last_post.when = 'now'; }); await at('review/post'); await watch();
  assert.equal(await page.innerText('#p-go'), 'Post it now'); await page.click('#p-go'); await page.waitForSelector('text=The pretend server says no.');
  const [sent] = await asked('/api/approve'); assert.deepEqual([sent.when, sent.time, sent.vary, sent.cadence], ['now', '19:15', false, last.cadence]); assert(!sent.start_date);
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
  await it(s => { s.videos = Array.from({ length: 30 }, (_, i) => ({ ...s.videos[0], id: 'm' + i })); }); await page.evaluate(() => { P.only = null; paint(); }); await watch(); await page.check('#on-facebook');
  await page.fill('#p-date', key(40)); await refuse(/Facebook only takes posts up to 29 days ahead/); // not one of them fits
  // The end of a long month skips it, and the page says how many: 30 videos can not be made fewer here.
  const fit = Array.from({ length: 30 }, (_, i) => new Date(`${key(i + 3)}T19:15`)).filter(d => d - Date.now() <= 29 * 864e5).length;
  await page.fill('#p-date', key(3)); const facts = await page.innerText('#p-facts'); assert(facts.includes(`Facebook (${fit})`) && facts.includes(`29 days ahead, so the last ${30 - fit} skip it`), facts);
  await page.uncheck('#on-facebook'); assert.doesNotMatch(await page.innerText('#p-facts'), /29 days/); await page.check('#on-facebook');
  await page.selectOption('#p-plats select >> nth=3', 'every2'); await page.fill('#p-date', key(1)); assert.match(await page.innerText('#p-facts'), /Facebook \(1[45]\)/);
  await page.check('#p-seen'); await page.click('#p-go'); await page.waitForSelector('text=The pretend server says no.'); assert.equal((await asked('/api/approve'))[0].cadence.facebook, 'every2');
""")


def test_making_is_one_press_away(pretend):
    tell(pretend, r"""
  await it(s => { s.songs[0].confirmed = true; }); await page.setViewportSize({ width: 1280, height: 860 }); await at('make'); await page.click('#m-songs button'); await page.waitForSelector('#go-one >> visible=true'); await page.evaluate(() => scrollTo(0, 0));
  const all = () => page.evaluate(() => { const b = $('go-one').getBoundingClientRect(); return b.top >= 0 && b.bottom <= innerHeight; });
  assert(await all(), 'the button is there without scrolling'); await page.setViewportSize({ width: 390, height: 700 }); assert(await all(), 'in a small window too');
  assert.equal(await page.innerText('#m-many-t'), 'One a day, so 7 is a whole week.'); await page.fill('#m-num', '5'); await page.locator('#m-num').blur(); assert.match(await page.innerText('#m-many-t'), /^One a day, enough for 5 days\.$/); await seen('text=/^Make 5 videos/');
""")


def test_words_for_one_song_stay_with_it(pretend):
    tell(pretend, r"""
  await answer('/api/batches', 409, { error: 'Not now.' });
  await it(s => { s.songs[0].confirmed = true; s.songs.push({ ...s.songs[0], id: 's2', title: 'Another' }); });
  await page.evaluate(() => localStorage.setItem('postman.make', JSON.stringify({ mode: 'folder', hooks: 'from before' }))); await page.reload(); await page.waitForFunction(() => S);
  const pick = async n => { await at('make'); if (!await page.isVisible('#m-songs')) await page.click('#m-bar button >> nth=1'); await page.click(`#m-songs button >> nth=${n}`); };
  const sent = async () => { await page.click('#go-one'); await page.waitForSelector('#m-go .err'); return (await asked('/api/batches')).at(-1); };
  await pick(0); await page.click('#c-more summary'); assert.equal(await page.inputValue('#c-hooks'), ''); await page.fill('#c-hooks', 'my album\nthis friday');
  await pick(1); assert.equal(await page.inputValue('#c-hooks'), ''); let body = await sent(); assert.equal(body.song_id, 's2'); assert(!body.hooks, String(body.hooks));
  await page.reload(); await page.waitForFunction(() => S);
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
  const connect = async () => { const n = (await asked('/api/connect/youtube')).length, tab = page.context().waitForEvent('page'); await page.click('#conn-youtube button:text-is("Connect")'); await (await tab).close(); await page.waitForTimeout(100); assert.equal((await asked('/api/connect/youtube')).length, n + 1, 'Google did not open'); };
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
  const lock = async () => { await page.click('#panel .thumb'); await page.waitForSelector('#ed-lock >> visible=true'); const words = await page.innerText('#ed-lock'); await page.click('#ed-back'); await page.waitForSelector('#panel >> visible=true'); return words; };
  assert.match(await lock(), /Already out on YouTube/);
  await it(s => { s.posts[2].status = 'cancelled'; });
  assert.equal(await ask(all), 'The video stays. You can schedule it again.'); assert.match(await ask(one), /^Instagram keeps this video/);
  assert.match(await lock(), /^On the calendar\. Cancel its posts there to change it\.$/);
  for (const status of ['unsure', 'processing', 'sending']) { // these are out already, or on their way
    await it(s => { s.posts[0].status = status; s.posts[1].status = 'cancelled'; }); assert.match(await lock(), /^On the calendar, so it can't change right now\.$/, status);
    await it(s => { s.posts[1].status = 'scheduled'; }); assert.match(await lock(), /^On the calendar, so it can't change right now\.$/, status + ' next to one that can');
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
  let open; await page.route('**/api/clips', async r => { await new Promise(done => { open = done; }); await r.continue(); });
  const steps = [['song', () => {}], ['beat', () => page.click('#m-songs button')], ['clips', () => it(s => { s.songs[0].confirmed = true; })]];
  for (const [step, get] of steps) {
    await get(); await seen('#m-' + step);
    await answer('/api/clips', 400, { error: 'Those two are broken.' }); await drop(); await page.waitForSelector('text=Adding 2 clips'); open();
    await page.waitForSelector('text=Those two are broken.'); assert(!await page.isVisible('#c-up'));
    await answer('/api/clips', 200, { added: 1, clips: [], problems: [{ name: 'b.mov', why: 'It is empty.' }] }); await drop(); await page.waitForSelector('text=Adding 2 clips'); open();
    await page.waitForSelector('text=1 file left out. b.mov: It is empty.'); assert.equal(await page.innerText('#toast'), '1 clip added, 1 left out');
    assert.equal(await page.locator('.err').count(), 1); assert(!await page.isVisible('#c-up'));
  }

  // it stays until the person has moved on: with the next song, or with the videos
  const gone = async () => { await page.waitForTimeout(100); assert.equal(await page.locator('#make .err').count(), 0); };
  await page.click('#m-bar >> text=Change'); await seen('#m-song'); await gone();
  await drop(); await page.waitForSelector('text=Adding 2 clips'); open(); await page.waitForSelector('text=1 file left out.');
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
  await fly('America/New_York'); await it(s => { s.timezone = 'America/New_York'; s.posts[0].when = when; }, false); await page.reload(); await page.waitForFunction(() => S);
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
  await page.click('#r-grid .foot button'); await page.click('text=Post just this one'); await page.waitForSelector('#p-go >> visible=true');
  await page.selectOption('#tt-privacy', 'SELF_ONLY'); await page.check('#p-seen'); await page.locator('#p-seen').blur(); await page.evaluate(() => refresh()); await still('it was being filled in');
  assert.equal(await page.innerText('#p-title'), '1 video'); assert(await page.isChecked('#p-seen')); assert.equal(await page.inputValue('#tt-privacy'), 'SELF_ONLY');
  await page.evaluate(() => { go('calendar'); }); await page.waitForFunction(() => !window.same && S, null, { timeout: 4000 }); await page.waitForTimeout(200); await shows('#panel', 'America/New_York');
  await page.evaluate(() => { window.same = true; return refresh(); }); await page.waitForTimeout(300); assert(await page.evaluate(() => window.same), 'reloads for ever');
""", engine="chromium")  # only this one can be told that it is somewhere else now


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


def test_try_again_on_an_old_day_goes_to_today(pretend):
    tell(pretend, r"""
  await it(s => { Object.assign(s.posts[0], { status: 'failed', when: noon(-3), detail: 'No internet.' }); }); await at('calendar');
  await page.click('#cal-help button'); await page.click('#panel button:text-is("Try again")'); await page.waitForTimeout(100);
  assert.equal((await asked('/api/posts/p1/retry')).length, 1); assert.equal(await page.evaluate(() => C.day), key(-3), 'nothing changed');
  await answer('/api/posts/p1/retry', 200, { id: 'p1', status: 'approved', when: noon(0) });
  await it(s => { Object.assign(s.posts[0], { status: 'approved', when: noon(0) }); }, false);
  await page.click('#panel button:text-is("Try again")');
  await page.waitForSelector('text=Sending it now. Watch it here.'); assert.equal(await page.evaluate(() => C.day), key(0));
  assert.match(await page.innerText('#panel'), /Waiting/);
""")


def test_what_is_left_of_a_month_is_not_offered_for_right_now(pretend):
    tell(pretend, r"""
  await it(s => { s.videos.push({ ...s.videos[0], id: 'w0', batch_id: 'b2', created: '2025-01-01T00:00:00Z' }); s.posts.push({ ...s.posts[0], id: 'p2', video_id: 'v1' }); });
  const offers = async words => assert.equal(await page.innerText('#p-go'), words);
  await at('review'); await page.selectOption('#r-batch', 'b2'); await next(); await offers('Post it now'); // made on its own
  await page.click('text=Back to the videos'); await page.selectOption('#r-batch', 'b1'); await next(); await offers('Schedule it');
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
  await page.reload(); await page.waitForFunction(() => S); assert.equal(await page.inputValue('#p-time'), '18:00');
""")


def test_a_folder_that_is_still_being_read_is_not_empty(pretend):
    tell(pretend, r"""
  await it(s => { s.songs[0].confirmed = true; s.clips = { count: 0, seconds: 0, problems: [], reading: true }; });
  await at('make'); await page.click('#m-songs button'); assert.equal(await page.innerText('#t-folder'), 'Reading your clips');
  await page.click('#go-one'); await page.waitForSelector('text=I am still reading your clips. Try again in a moment.');
  await it(s => { s.clips.reading = false; }); assert.equal(await page.innerText('#t-folder'), 'Empty right now');
  await page.click('#go-one'); await page.waitForSelector('text=Your clips folder is empty.'); assert.deepEqual(await asked('/api/batches'), []);
  const add = async n => { await answer('/api/clips', 200, { added: n, clips: [], problems: [] }); await it(s => { s.clips.count = n; }, false); await page.setInputFiles('#f-clips', { name: 'a.mp4', mimeType: 'video/mp4', buffer: Buffer.from('x') }); await page.waitForSelector(`text=${n} clips added`); };
  await add(0); await seen('text=Your clips folder is empty.');
  await add(10); assert.equal(await page.locator('.err').count(), 0, 'it still said that the folder is empty');

  // dropped into the folder in Finder: the page notices that by itself
  await it(s => { s.clips.count = 0; }); await page.click('#go-one'); await page.waitForSelector('#m-go >> text=Your clips folder is empty.');
  await it(s => { s.jobs.message = 'News'; }); await seen('#m-go .err'); // still true
  await it(s => { s.clips.count = 12; }); assert.equal(await page.innerText('#t-folder'), '12 clips ready'); assert.equal(await page.locator('.err').count(), 0, 'still red after Finder');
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
  await page.click('#panel button:text-is("Not there, leave it")'); await page.waitForTimeout(100);
  assert.deepEqual(await asked('/api/posts/p1/resolve'), [{ posted: false, leave: true }]);
""")


def test_every_other_day_counts_the_videos_that_get_one(pretend):
    """It said "Schedule 28 videos", and 14 of them went nowhere without a word."""
    tell(pretend, r"""
  await it(s => { s.posts = []; s.connections.instagram.ok = true; s.videos = Array.from({ length: 7 }, (_, i) => ({ ...s.videos[0], id: 'm' + i })); });
  await at('review'); await next(); const often = n => page.locator('#p-plats select').nth(n);
  const says = async (n, rest) => {
    assert.equal(await page.innerText('#p-title'), `${n} videos`); assert.equal(await page.innerText('#p-go'), `Schedule ${n} videos`);
    assert.equal(await page.innerText('#p-seen-t'), `I watched these ${n} videos`); const facts = await page.innerText('#p-facts');
    rest ? assert(facts.includes(rest), facts) : assert.doesNotMatch(facts, /in Review/);
  };
  await says(7); await often(0).selectOption('every2'); await says(7); // the other place still takes them all
  await often(1).selectOption('every2'); await says(4, 'The other 3 stay in Review');
  assert.deepEqual(await page.$$eval('#p-fan img', all => all.map(i => i.src.match(/m\d/)[0])), ['m0', 'm2', 'm4', 'm6']);
  await often(1).selectOption('every3'); await says(5, 'The other 2 stay in Review'); // 0, 2, 3, 4 and 6
  await page.uncheck('#p-plats input >> nth=0'); await says(3, 'The other 4 stay in Review');
  await page.selectOption('#p-plats select >> nth=1', 'daily'); await says(7);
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
    """There is no Save button that can seem to do nothing: the row at the bottom tells what is going on."""
    tell(pretend, r"""
  await page.evaluate(() => editor.open('v0')); await page.waitForFunction(() => editor.d?.view);
  const says = words => page.waitForFunction(w => $('ed-say').textContent === w, words); await says('Happy with it? Press Next.');
  await page.fill('#ed-cap', 'typed by me'); await says('Saving'); await says('Saved');
  const [sent] = await asked('/api/videos/v0'); assert.equal(sent.captions.all.caption, 'typed by me'); assert.equal(sent.same, true);

  // the line above the button is never covered by a message
  await page.evaluate(() => toast('Hello')); const box = sel => page.evaluate(s => { const { top, bottom } = document.querySelector(s).getBoundingClientRect(); return [top, bottom]; }, sel);
  const [, end] = await box('#toast'), [start] = await box('#ed-dock'); assert(end <= start, `the message ends at ${end}, the row starts at ${start}`);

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
  await page.fill('#b-title', 'Night'); await page.click('#b-yes'); await page.waitForTimeout(200);
  assert.deepEqual(await asked('/api/songs/s1'), [{ title: 'Night', artist: 'Someone' }]);
  assert.deepEqual(await asked('/api/songs/s1/beat'), [{ confirm: true }]);
""")


# ---------------------------------------------------------------- the editor

SIZE = (180, 320)
BAR = 4 * BEAT * 30  # frames
CLIPS = [f"c{i}" for i in range(6)]
WAYS = ["cut", "zoom", "flash", "glitch", "shake", "whip", "fade"]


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
    return out.clip(0, 255).astype(np.uint8)


def jpg(pixels: np.ndarray) -> bytes:
    out = io.BytesIO()
    Image.fromarray(pixels).save(out, "JPEG")
    return out.getvalue()


@lru_cache
def words_on(hook: str) -> tuple:
    drawn = np.asarray(hook_png(json.loads(hook), *SIZE)).astype(np.float32)
    return drawn[..., :3] * drawn[..., 3:] / 255, 1 - drawn[..., 3:] / 255


def picture_at(view: dict, frame: int) -> np.ndarray:
    part = next(s for s in reversed(view["segments"]) if s["at"] <= frame)
    slide = round(part["src_start"] * 12 + (frame - part["at"]) / 2) % SIZE[0]
    ink, left = words_on(json.dumps(view["hook"]))
    seen = footage(part["clip_id"])[:, slide:slide + SIZE[0]]
    if view["grade"] == "mono":
        seen = seen.mean(2, keepdims=True).repeat(3, 2)
    return (seen * left + ink).astype(np.uint8)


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
    """The part of the pretend server that knows videos: EditView, drafts with undo, previews, covers, sharing.

    A preview is ready at the second look. So is a video that is made again, or after as many looks as state["slow"] says.
    While state["hold"] is set nothing gets ready, so a test can look at "Updating" for as long as it needs."""

    def __init__(self, box):
        self.box, self.drafts, self.saved, self.made, self.waiting, self.again, self.number = box, {}, {}, {}, {}, {}, 0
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

    def cuts(self, view, only=None):
        """Even cuts for every 2 bars, at the speed of that part. `only`: the other parts stay as they are."""
        out = []
        for n, part in enumerate(view["sections"]):
            end = part["at"] + part["frames"]
            if only is not None and n != only:
                out += [s for s in view["segments"] if part["at"] <= s["at"] < end]
                continue
            beats, at = [8, 4, 2, 1, 0.5][part["level"]], part["at"]
            first = at
            while end - at > 3:
                k = len([s for s in out if s["at"] >= first]) + 1
                stop = min(end, round(first + k * beats * BEAT * 30))
                i = len(out)
                into = "cut" if i % 3 or not i else [w for w in view["transitions"] if w != "cut"][i // 3 % max(1, len(view["transitions"]) - 1)]
                out.append({"at": at, "frames": stop - at, "beats": beats, "clip_id": CLIPS[(i * 5 + view["seed"]) % 6],
                            "src_start": round(i * 0.7 % 5, 2), "clip_seconds": 9.0, "into": into})
                at = stop
        view["segments"] = out

    def plan(self, video):
        """What the program would have made: slow, faster, the drop, a breath, fast again."""
        bars = video["bars"]
        frames = round(bars * BAR)
        levels = [1, 2, 3, 4, 2, 3, 1, 3][:(bars + 1) // 2]
        song = next(s for s in self.box["state"]["songs"] if s["id"] == video["song_id"])["analysis"]
        drop = round((song["drops"][0] - song["first_downbeat"]) / BEAT / 4) if song["drops"] else 0
        start = max(0, drop - 4) if bars > 4 else drop
        view = {"n": 0, "changed": False, "state": "same", "progress": 0, "error": None, "can_undo": False, "seed": 0,
                "start_bar": start, "bars": bars, "lengths": [n for n in (8, 12, 16) if n <= song["bars"]],
                "last_start_bar": song["bars"] - bars, "frames": frames, "fps": 30, "bpm": 174, "beat": BEAT,
                "drop_frame": round(4 * BAR) if bars > 4 else None, "flow": "build", "pace": "auto",
                "flows": {"build": "Build, then the drop", "straight": "Straight in", "answer": "Two clips, back and forth"},
                "transitions": list(WAYS), "hook": {"text": video["hook"], "style": "outline", "pos": "top"}, "cover": "corner",
                "has_art": True, "grade": "none",
                "sections": [{"at": round(i * 2 * BAR), "frames": min(frames, round((i + 1) * 2 * BAR)) - round(i * 2 * BAR),
                              "level": level, "auto": level, "own": False} for i, level in enumerate(levels)]}
        self.cuts(view)
        return view

    def view(self, video):
        """What GET edit answers: the draft when there is one."""
        if video["id"] not in self.saved:
            self.saved[video["id"]] = self.plan(video)
        self.saved[video["id"]]["hook"]["text"] = video["hook"]
        return (self.drafts.get(video["id"]) or [self.saved[video["id"]]])[-1]

    def edit(self, video, change):
        old = self.view(video)
        steps = self.drafts.setdefault(video["id"], [old])
        if change.get("undo"):
            if len(steps) > 1:
                steps.pop()
            new = steps[-1]
        else:
            new = json.loads(json.dumps(old))
            self.apply(new, change)
            steps.append(new)
            self.number += 1
            new["n"] = self.number
        new["changed"], new["can_undo"] = len(steps) > 1, len(steps) > 1
        video["unsaved"] = len(steps) > 1
        new["state"], new["progress"] = ("making", 0.3) if new["changed"] else ("same", 0)
        self.waiting[video["id"]] = 1
        return new

    def apply(self, view, change):
        if "hook" in change:
            view["hook"].update(change["hook"])
        if "section" in change:
            part = view["sections"][change["section"]]
            part["own"] = change["level"] is not None
            part["level"] = part["auto"] if change["level"] is None else change["level"]
            return self.cuts(view, change["section"])
        if "segment" in change:
            part = view["segments"][change["segment"]]
            if "clip" in change:
                part["clip_id"] = CLIPS[(CLIPS.index(part["clip_id"]) + 1) % 6]
            part.update({k: change[k] for k in ("clip_id", "src_start", "into") if k in change})
        for key in ("grade", "cover", "pace", "transitions", "start_bar", "bars"):
            if key in change:
                view[key] = change[key]
        if "flow" in change:
            names = list(view["flows"])
            view["flow"] = names[(names.index(view["flow"]) + 1) % 3] if change["flow"] == "other" else change["flow"]
        if {"flow", "clips", "pace", "transitions", "start_bar", "bars"} & set(change):
            view["seed"] += "clips" in change
            shift = {"calm": -1, "auto": 0, "hard": 1}[view["pace"]] + list(view["flows"]).index(view["flow"]) * 2
            fresh = self.plan({**self.box["state"]["videos"][0], "bars": view["bars"]})
            view.update({k: fresh[k] for k in ("sections", "frames", "drop_frame")})
            for part in view["sections"]:
                part["level"] = part["auto"] = (part["level"] + shift) % 5
            self.cuts(view)

    # ---- the addresses

    @staticmethod
    def told(view):
        """Only what can be seen, so the same video is made once."""
        return json.dumps({k: view[k] for k in ("segments", "hook", "grade", "frames")})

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
        place = path.split("/")[2:]
        if path == "/api/clips":
            web.answer([{"id": c, "name": f"{c}.mp4", "duration": 9, "source": "mine"} for c in CLIPS])
            return True
        if place[:1] == ["clips"] and place[1] in CLIPS:
            if place[2] == "thumb":
                web.answer(jpg(footage(place[1])[:, :SIZE[0]]), kind="image/jpeg")
                return True
            still = {"at": 0, "frames": 60, "clip_id": place[1], "src_start": 0}
            return self.file(web, self.told({"segments": [still], "hook": {"text": ""}, "grade": "none", "frames": 60}))
        video = self.video(place[1]) if place[:1] == ["videos"] else None
        if not video or len(place) < 3 or (place[2] == "edit" and self.box.get("no_edit")):
            return False
        view = self.view(video)
        if place[2:] == ["edit"]:
            if not video["captions"] or video.get("planned") is False:
                web.answer({"error": "I am still choosing the cuts for this video. Try again in a moment."}, 409)
                return True
            if not self.box["state"].get("hold"):
                left = self.waiting.get(video["id"], 0)
                if view["state"] == "making" and left <= 0:
                    view["state"], view["progress"] = "ready", 1
                self.waiting[video["id"]] = left - 1
            web.answer(view)
        elif place[2:] == ["edit", "file"]:
            return self.file(web, self.told(view))
        elif place[2] == "file":
            return self.file(web, self.made.setdefault(video["id"], self.told(self.saved[video["id"]])))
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
        video = self.video(place[1]) if place[:1] == ["videos"] and len(place) > 1 else None
        if not video or method == "DELETE" and len(place) == 2:
            self.box["state"]["videos"] = [v for v in self.box["state"]["videos"] if v is not video]
            return False
        if place[2:] == ["edit"]:
            if body.pop("n", None) not in (None, self.view(video)["n"]):
                web.answer({"error": "This video was just changed in another window. Look again, then try once more."}, 409)
                return True
            web.answer(self.edit(video, body))
        elif place[2:] == ["edit", "save"]:
            self.view(video)
            self.made.setdefault(video["id"], self.told(self.saved[video["id"]]))  # the old file stays until the new one is done
            self.saved[video["id"]] = {**self.view(video), "n": 0, "changed": False, "can_undo": False, "state": "same"}
            self.drafts.pop(video["id"], None)
            video["hook"], video["unsaved"] = self.saved[video["id"]]["hook"]["text"], False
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
                if {"words", "look"} & set(body["what"]):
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


# What every story about the editor starts with. "sent" is every change of the cuts so far, "ready" waits for the new preview.
OPEN = r"""
  const open = async id => { await page.evaluate(v => editor.open(v), id); await page.waitForFunction(v => editor.d?.id === v && editor.d.view, id); };
  const sent = async (id = 'v0') => (await asked(`/api/videos/${id}/edit`)).map(({ n, ...change }) => change), last = async id => (await sent(id)).at(-1);
  const ready = () => page.waitForFunction(() => { const { d } = editor; return !d.sending && d.view.state === 'ready' && d.loaded === d.turn && $('ed-video').readyState > 1; });
  const gets = async body => { for (let n = 0; n < 60 && require('util').inspect(await last()) !== require('util').inspect(body); n++) await page.waitForTimeout(50); assert.deepEqual(await last(), body); await ready(); };
  const comesUp = sel => page.waitForSelector(sel + ' >> visible=true'), freeze = on => put('state', { hold: on });
  const says = words => page.waitForFunction(w => $('ed-say').textContent === w, words);
  const where = () => page.evaluate(() => location.hash), comes = hash => page.waitForFunction(h => location.hash === h && here === h && (h !== '#review/post' || $('r-post').offsetParent && $('p-title').textContent), hash); // Safari tells the page a moment after the address changed, and a busy computer paints late
  const cover = async () => (await asked('/api/videos/v0/cover')).at(-1), patch = async (id = 'v0') => { for (let n = 0; n < 60 && !(await asked('/api/videos/' + id)).length; n++) await page.waitForTimeout(50); return (await asked('/api/videos/' + id)).at(-1); };
"""


def edit(pretend, steps, engine=None):
    tell(pretend, OPEN + steps, engine)


def test_a_video_that_was_just_made_opens_by_itself(pretend):
    """From pressing Make to seeing the caption: nothing to look for, and typing can start before the video is there."""
    edit(pretend, r"""
  await at('make');
  await it(s => { s.slow = 1; for (const i of [0, 1]) s.videos.push({ ...s.videos[0], id: 'n' + i, batch_id: 'new', status: 'queued', progress: 0, hook: '', captions: {}, created: new Date().toISOString() }); });
  await at('review'); await comes('#review/edit/n0'); await seen('text=Video 1 of 2'); await comesUp('#ed-wait'); await says('0 of 2 ready. You can type already.');
  assert(await page.isDisabled('#ed-go')); assert(await page.isHidden('#ed-cuts')); assert(await page.isDisabled('#ed-only'));
  await page.fill('#ed-hook', 'only on friday'); await page.fill('#ed-cap', 'my own caption'); await page.waitForTimeout(1200);
  assert.deepEqual([await sent('n0'), await asked('/api/videos/n0')], [[], []], 'sent before there was anything to change');

  await it(s => { for (const v of s.videos) if (v.batch_id === 'new') { v.captions = s.videos[0].captions; v.status = 'rendering'; } });
  await page.waitForFunction(() => editor.d.view?.hook.text === 'only on friday'); await seen('#ed-cuts');
  for (let n = 0; n < 60 && !await patch('n0'); n++) await page.waitForTimeout(50); // the caption goes out right after the words
  assert.deepEqual(await sent('n0'), [{ hook: { text: 'only on friday' } }]); const c = (await patch('n0')).captions; assert.equal(c.all.caption, 'my own caption');
  assert.equal(await page.inputValue('#ed-hook'), 'only on friday'); assert.equal(await page.inputValue('#ed-cap'), 'my own caption');

  // the way back shows all of them, and it does not open a second time
  await page.click('#ed-back'); await seen('#r-grid'); assert.equal(await where(), '#review'); await at('calendar'); await at('review'); assert.equal(await where(), '#review');
  await page.reload(); await page.waitForFunction(() => S); assert.equal(await where(), '#review'); assert(await page.isVisible('#r-grid'), 'opens a set that is not new');
  await it(s => { s.videos.push({ ...s.videos[0], id: 'm0', batch_id: 'newer', created: new Date().toISOString() }); }); await comes('#review/edit/m0'); // also when Review was open already
""")


def test_the_words_are_there_while_the_clips_come_in(pretend):
    """Stock clips take minutes. The boxes were blank until then, and stayed blank for somebody who had pressed on one."""
    edit(pretend, r"""
  await at('make');
  await it(s => { s.jobs.message = 'Getting stock clips from Pixabay: 1 of 14'; const c = JSON.parse(JSON.stringify(s.videos[0].captions)); c.youtube.title = 'line one | Nova';
    for (const i of [0, 1]) s.videos.push({ ...s.videos[0], id: 'n' + i, batch_id: 'new', status: 'queued', progress: 0, hook: ['line one', 'line two'][i], captions: c, planned: false, created: new Date().toISOString() }); });
  await at('review'); await comes('#review/edit/n0'); await seen('text=Getting stock clips from Pixabay: 1 of 14');
  const box = id => page.inputValue(id), caption = await box('#ed-cap'); assert(caption.length > 5, 'a blank caption');
  assert.equal(await box('#ed-hook'), 'line one'); assert.equal(await box('#ed-title'), 'line one | Nova'); assert(await page.isHidden('#ed-cuts'));
  await page.fill('#ed-hook', 'another line'); await page.fill('#ed-cap', 'my own caption'); await page.waitForFunction(() => videoOf('n0').hook === 'another line' && videoOf('n0').captions.tiktok.caption === 'my own caption');
  assert.deepEqual(await sent('n0'), [], 'there are no pictures to change yet'); assert.equal(await page.locator('#r-edit .err').count(), 0);
  await page.click('#ed-next'); await page.waitForFunction(() => document.querySelector('#ed-hook').value === 'line two');
  await it(s => { s.jobs.message = null; for (const v of s.videos) if (v.batch_id === 'new') { v.planned = true; v.status = 'rendering'; } }); await seen('#ed-cuts');
  await page.click('#ed-prev'); await page.waitForFunction(() => $('ed-hook').value === 'another line' && $('ed-cap').value === 'my own caption'); await seen('#ed-cuts');
""")


def test_nothing_to_change_is_one_press(pretend):
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); await says('Happy with it? Press Next.'); await page.click('#ed-go'); await comes('#review/post'); await seen('#p-go');
  assert.equal(await page.innerText('#p-title'), '3 videos');
  const log = (await (await fetch(base + 'log')).json()).map(x => x.path); assert.deepEqual(log, [], 'something was made again for nothing');
""")


def test_every_picture_can_be_changed(pretend):
    edit(pretend, r"""
  await open('v0'); const pic = i => page.locator('.tl-pic').nth(i), n = await page.locator('.tl-pic').count(); assert(n > 20);
  await pic(3).click(); await seen(`text=Picture 4 of ${n}`); assert.equal(await pic(3).getAttribute('aria-selected'), 'true');
  const at4 = await page.evaluate(() => editor.d.view.segments[3]); await page.waitForFunction(s => Math.abs($('ed-video').currentTime - s.at / 30) < s.frames / 30, at4); // the big picture shows it
  await page.click('#tl-other'); await gets({ segment: 3, clip: 'other' });
  const clip = () => page.evaluate(() => editor.d.view.segments[3].clip_id); assert.notEqual(await clip(), at4.clip_id);
  assert.match(await pic(3).locator('img').getAttribute('src'), new RegExp(await clip())); await seen(`text=Picture 4 of ${n}`); // still the same one, to try another

  await page.click('#tl-choose'); await comesUp('#ed-clips'); assert.equal(await page.locator('#ed-clips [aria-pressed=true]').getAttribute('title'), await clip() + '.mp4');
  await page.click('#ed-clips [title="c5.mp4"]'); await page.waitForFunction(() => !$('ed-clips').open); await gets({ segment: 3, clip_id: 'c5' }); assert.equal(await clip(), 'c5');

  await page.locator('#tl-move').fill('2.5'); await gets({ segment: 3, src_start: 2.5 });
  await page.check('#tl-into [value=whip]', { force: true }); await gets({ segment: 3, into: 'whip' }); assert.match(await pic(3).getAttribute('aria-label'), /comes in with whip/);
  await page.click('#tl-after'); await seen(`text=Picture 5 of ${n}`); await page.keyboard.press('Escape'); await seen('#tl-whole'); assert(await page.isHidden('#tl-pic'));

  const count = (await sent()).length; for (let i = 0; i < 4; i++) { await page.click('#ed-undo'); await page.waitForFunction(() => !editor.d.sending); }
  assert.deepEqual((await sent()).slice(count), Array(4).fill({ undo: true })); assert.equal(await clip(), at4.clip_id); assert(await page.isDisabled('#ed-undo')); await says('Happy with it? Press Next.');
""")


def test_the_speed_of_a_part_follows_the_hand(pretend):
    edit(pretend, r"""
  await open('v0'); const part = page.locator('.tl-part').nth(1), level = () => part.getAttribute('aria-valuenow'), before = Number(await level());
  const cuts = () => page.evaluate(() => editor.d.view.segments.length), were = await cuts(), others = () => page.evaluate(() => JSON.stringify(editor.d.view.segments.filter(s => s.at < 82)));
  const same = await others(); await part.focus(); await page.keyboard.press('ArrowUp'); await gets({ section: 1, level: before + 1 });
  assert(await cuts() > were); assert.equal(await others(), same); await seen('text=Bars 3 and 4: Fast'); assert.notEqual(await part.getAttribute('data-own'), null);
  await page.click('#tl-busier'); await gets({ section: 1, level: 4 }); assert(await page.isDisabled('#tl-busier')); await seen('text=Bars 3 and 4: Wild');
  await page.click('#tl-track'); await gets({ section: 1, level: null }); assert.equal(Number(await level()), before); assert(await page.isHidden('#tl-track'));

  // pulled down with the mouse: it moves at once, and is sent once, when the hand lets go
  const box = await part.locator('.rungs').boundingBox(), count = (await sent()).length; await page.mouse.move(box.x + 20, box.y + 3); await page.mouse.down(); await page.mouse.up(); await comesUp('#tl-busier');
  await page.waitForTimeout(300); assert.equal(Number(await level()), before, 'a press alone changed the speed'); assert.equal((await sent()).length, count);
  await page.mouse.down(); await page.mouse.move(box.x + 20, box.y + box.height - 2, { steps: 4 }); await seen('text=Bars 3 and 4: Very slow'); assert.equal((await sent()).length, count); await page.mouse.up(); await ready();
  assert.deepEqual((await sent()).slice(count), [{ section: 1, level: 0 }]); assert.equal(await page.evaluate(() => editor.d.view.segments.filter(s => s.at >= 82 && s.at < 160).length), 1);
""")


def test_the_whole_video_can_get_another_shape(pretend):
    edit(pretend, r"""
  await it(s => { const a = s.songs[0].analysis; a.bars = 40; a.duration = 56; }); await open('v0');
  await page.check('[name=ed-pace][value=calm]', { force: true }); await gets({ pace: 'calm' });
  await page.selectOption('#ed-flow', 'answer'); await gets({ flow: 'answer' });
  const was = await page.evaluate(() => JSON.stringify(editor.d.view.segments)); await page.click('#ed-new'); await gets({ flow: 'other', clips: 'other' });
  assert.notEqual(await page.evaluate(() => JSON.stringify(editor.d.view.segments)), was); assert.equal(await page.inputValue('#ed-hook'), 'words 0', 'the words are gone');
  await page.uncheck('#ed-trans [value=Whips]', { force: true }); await gets({ transitions: ['cut', 'zoom', 'flash', 'glitch', 'shake', 'fade'] });
  await page.check('[name=ed-grade][value=mono]', { force: true }); await gets({ grade: 'mono' });
  await page.check('[name=ed-art][value=poster]', { force: true }); await gets({ cover: 'poster' });
  await page.check('[name=ed-style][value=black_box]', { force: true }); await gets({ hook: { style: 'black_box' } });
  await page.check('[name=ed-pos][value=bottom]', { force: true }); await gets({ hook: { pos: 'bottom' } });

  await page.check('[name=ed-len][value="8"]', { force: true }); await gets({ bars: 8 }); assert.match(await page.innerText('#ed-time'), /0:11$/);
  // the part of the song: take hold of it and slide it
  const song = await page.locator('#ed-song').boundingBox(), count = (await sent()).length; await page.mouse.move(song.x + 20, song.y + 20); await page.mouse.down(); await page.mouse.move(song.x + song.width / 2 + 20, song.y + 20, { steps: 5 });
  const text = await page.innerText('#ed-part-t'); assert.doesNotMatch(text, /^0:00/, 'the words do not follow the hand'); assert.equal((await sent()).length, count); await page.mouse.up(); await ready();
  const { start_bar } = await last(); assert(start_bar >= 19 && start_bar <= 21, 'bar ' + start_bar); assert.equal((await sent()).length, count + 1);
  await page.focus('#ed-song'); await page.keyboard.press('ArrowRight'); await page.keyboard.press('ArrowRight'); await page.waitForTimeout(600); await ready(); assert.deepEqual((await sent()).slice(count + 1), [{ start_bar: start_bar + 2 }]);
""")


def test_a_new_preview_takes_over_without_a_gap(pretend):
    """It plays on from the same place, and until the new one is here the old one stays and says that it is being updated."""
    edit(pretend, r"""
  await page.route('**/edit/file*', async route => { await new Promise(r => setTimeout(r, 700)); await route.continue(); });
  await open('v0'); await page.waitForFunction(() => $('ed-video').readyState > 1); await page.click('#ed-play'); await page.waitForFunction(() => $('ed-video').currentTime > 0.5);
  assert.equal(await page.getAttribute('#ed-play', 'aria-label'), 'Stop');
  await freeze(true); await page.check('[name=ed-grade][value=mono]', { force: true }); await comesUp('#ed-pill >> text=Updating'); assert(await page.evaluate(() => editor.playing), 'stopped by a change');
  const old = await page.evaluate(() => $('ed-video').src), t = await page.evaluate(() => $('ed-video').currentTime); await freeze(false); await ready();
  await page.waitForFunction(() => editor.playing); assert.match(await page.evaluate(() => $('ed-video').src), /^blob:/); assert.notEqual(await page.evaluate(() => $('ed-video').src), old);
  assert(await page.evaluate(() => $('ed-video').currentTime) >= t, 'started again from the top'); assert(await page.isHidden('#ed-pill')); assert(await page.isHidden('#ed-still'));
  await page.locator('body').press(' '); await page.waitForFunction(() => !editor.playing); // space stops it, like in every video program

  await page.evaluate(() => { const get = window.fetch; window.fetch = async (...a) => { const r = await get(...a); return !/\/edit$/.test(a[0]) || a[1]?.method !== 'GET' ? r : new Response(JSON.stringify({ ...await r.json(), state: 'failed', error: 'That clip is broken. Press Undo.' }), { status: 200 }); }; });
  await page.check('[name=ed-grade][value=warm]', { force: true }); await comesUp('#ed-pill >> text=That clip is broken. Press Undo.'); assert(!await page.isDisabled('#ed-undo')); await seen('#ed-big');
""")


def test_a_change_from_before_is_still_there(pretend):
    """The program keeps what was changed when the page is loaded again: the preview shows it, not the old video."""
    edit(pretend, r"""
  await freeze(true); await put('api/videos/v0/edit', { grade: 'mono' }); await open('v0'); await comesUp('#ed-pill >> text=Updating'); await freeze(false); await ready(); assert.match(await page.evaluate(() => $('ed-video').src), /^blob:/);
  assert(await page.isChecked('[name=ed-grade][value=mono]')); assert(!await page.isDisabled('#ed-undo'));
""")


def test_going_on_saves_and_waits_by_itself(pretend):
    edit(pretend, r"""
  await it(s => { s.posts = []; s.slow = 2; }); await open('v0'); await page.check('[name=ed-grade][value=cold]', { force: true }); await says('Changed. It saves by itself when you go on.'); await ready();
  await freeze(true); await page.click('#ed-go'); await says("Making the full version. I'll go on by myself."); assert.equal((await asked('/api/videos/v0/edit/save')).length, 1); await seen('text=Almost there');
  await comesUp('#ed-pill >> text=Making the full version'); assert(await page.isHidden('#ed-wait'), 'a black hole instead of the video');
  await page.click('#ed-stay'); await seen('#ed-go >> text=Next: where and when'); await freeze(false); await page.waitForFunction(() => videoOf('v0').status === 'ready'); assert.equal(await where(), '#review/edit/v0', 'went on after Stay here');

  await freeze(true); await page.check('[name=ed-grade][value=warm]', { force: true }); await page.waitForFunction(() => !editor.d.sending); await page.click('#ed-go'); await comesUp('#ed-pill >> text=Updating'); // saved before its preview was there, so the picture is still the old one
  await comesUp('text=Carry on with the 2 that are ready'); await freeze(false); await comes('#review/post'); assert.equal(await page.innerText('#p-title'), '3 videos'); assert.equal((await asked('/api/videos/v0/edit/save')).length, 2);

  // just this one
  await open('v1'); await page.click('text=Post just this one'); await comes('#review/post'); await comesUp('#p-title >> text=/^1 video$/'); assert.equal((await asked('/api/videos/v1/edit/save')).length, 0);
""")


def test_the_arrows_keep_what_was_changed(pretend):
    edit(pretend, r"""
  await open('v0'); assert(await page.isDisabled('#ed-prev')); await page.fill('#ed-hook', 'typed and gone'); await page.click('#ed-next'); await comes('#review/edit/v1'); await seen('text=Video 2 of 3');
  await page.waitForFunction(() => videoOf('v0').hook === 'typed and gone'); assert.deepEqual(await sent(), [{ hook: { text: 'typed and gone' } }]); assert.equal((await asked('/api/videos/v0/edit/save')).length, 1);
  assert.equal(await page.inputValue('#ed-hook'), 'words 1');
  await page.fill('#ed-cap', 'only the second'); await at('calendar'); await page.waitForFunction(() => videoOf('v1').captions.tiktok.caption === 'only the second'); assert.equal((await asked('/api/videos/v1/edit/save')).length, 0, 'made again for a caption');
  await open('v1'); assert.equal(await page.inputValue('#ed-cap'), 'only the second'); await page.click('#ed-back'); assert.equal(await where(), '#calendar'); // back to where it was opened from

  // a video that is deleted takes its changes with it, without a word about saving them
  await open('v1'); await page.check('[name=ed-grade][value=mono]', { force: true }); await page.click('#ed-del'); await page.click('#ask-yes'); await comesUp('#toast >> text=Video deleted'); await page.waitForTimeout(300); assert.equal(await page.innerText('#toast'), 'Video deleted');
  assert.equal((await asked('/api/videos/v1/edit/save')).length, 0);

  // when the program says no, it is told and nothing is lost
  await open('v0'); await answer('/api/videos/v0/edit/save', 500, { error: 'The disk is full. Make some room, then press Next.' }); await page.fill('#ed-hook', 'typed again'); await page.click('#ed-go');
  await comesUp('.err >> text=The disk is full.'); assert.equal(await where(), '#review/edit/v0'); assert.equal(await page.inputValue('#ed-hook'), 'typed again');
""")


def test_one_caption_or_one_for_each_place(pretend):
    edit(pretend, r"""
  await open('v0'); assert(await page.isChecked('#ed-same')); assert(await page.isHidden('#ed-tabs')); await page.fill('#ed-cap', 'everywhere'); await page.locator('#ed-cap').blur(); await says('Saved');
  assert.equal((await patch()).captions.all.caption, 'everywhere'); assert.equal((await patch()).same, true);
  await page.uncheck('#ed-same'); await page.check('#ed-tabs [value=instagram]', { force: true }); await page.fill('#ed-cap', 'only for pictures'); await page.locator('#ed-cap').blur(); await says('Saved');
  const { same, captions } = await patch(); assert.equal(same, false); assert.deepEqual(['tiktok', 'instagram', 'youtube', 'facebook'].map(p => captions[p].caption), ['everywhere', 'only for pictures', 'everywhere', 'everywhere']);
  assert.deepEqual(await asked('/api/settings'), [{ same_caption: false }]); await page.check('#ed-tabs [value=tiktok]', { force: true }); assert.equal(await page.inputValue('#ed-cap'), 'everywhere');
  await page.check('#ed-tabs [value=instagram]', { force: true }); await page.check('#ed-same'); await says('Saved'); assert.equal((await patch()).captions.all.caption, 'only for pictures', 'not the one that was on the page'); assert(await page.isHidden('#ed-tabs'));

  await page.click('#ed-keep'); await comesUp('text=Kept for next time'); assert.equal((await patch()).keep, true); await page.fill('#ed-cap', 'x'); await seen('text=Keep for next time');
  // a video that has different ones never says that they are the same
  await it(s => { const c = s.videos[1].captions; s.videos[1].captions = { ...c, facebook: { title: '', caption: 'with the link' } }; }); await open('v1'); assert(!await page.isChecked('#ed-same')); await seen('#ed-tabs');
""")


def test_late_news_does_not_turn_the_switch_back(pretend):
    """The page asks how things are all the time. An answer from just before the switch was pressed must not press it again:
    then what is typed for one place goes to all of them."""
    edit(pretend, r"""
  await open('v0'); let hold = null, patchWait = 0; await page.route('**/api/state', async r => { const res = await r.fetch(); if (hold != null) { const ms = hold; hold = null; await new Promise(ok => setTimeout(ok, ms)); } await r.fulfill({ response: res }); });
  await page.route('**/api/videos/v0', async r => { await new Promise(ok => setTimeout(ok, patchWait)); await r.continue(); });
  for (const [news, answer] of [[100, 400], [500, 0]]) { // the news comes before the answer, and after it
    if (!await page.isChecked('#ed-same')) { await page.check('#ed-same'); await says('Saved'); await it(s => { s.settings.same_caption = true; }); }
    await page.evaluate(() => { lastText = ''; }); hold = news; patchWait = answer; await page.evaluate(() => { late = refresh(); }); await page.waitForTimeout(50);
    await page.uncheck('#ed-same'); await put('state', { settings: { ...(await page.evaluate(() => S.settings)), same_caption: false } });
    await page.evaluate(() => late); await page.waitForFunction(() => !editor.d.saving); await page.waitForTimeout(100); assert(!await page.isChecked('#ed-same'), `news after ${news} ms, answer after ${answer} ms`); await seen('#ed-tabs');
  }
""")


def test_the_cover_is_still_there_after_a_look_at_the_next_video(pretend):
    """While 7 videos are being made: to the next one, that is not ready, and back."""
    edit(pretend, r"""
  await it(s => { Object.assign(s.videos[1], { status: 'queued', progress: 0 }); }); await open('v0'); await comesUp('#cv-img');
  await page.click('#ed-next'); await comes('#review/edit/v1'); assert(await page.isHidden('#cv-img')); await page.click('#ed-prev'); await comes('#review/edit/v0'); await comesUp('#cv-img');
""")


def test_tags_for_youtube(pretend):
    edit(pretend, r"""
  await it(s => { const c = s.videos[0].captions; s.videos[0].captions = { ...c, youtube: { title: 'Nova - Night Bus', caption: 'Night #dnb', tags: ['Nova', 'Night Bus', 'dnb'] } }; }); await open('v0');
  const shown = () => page.$$eval('#ed-tags .tag span', all => all.map(e => e.textContent)), kept = async () => { await says('Saved'); return (await patch()).captions.youtube.tags; }; assert.deepEqual(await shown(), ['Nova', 'Night Bus', 'dnb']);
  await page.click('[aria-label="Take off dnb"]'); await page.fill('#ed-tag', '#night drive'); await page.keyboard.press('Enter'); await page.keyboard.type('One, nova, <two>,'); assert.deepEqual(await shown(), ['Nova', 'Night Bus', 'night drive', 'One', 'two']);
  assert.deepEqual(await kept(), ['Nova', 'Night Bus', 'night drive', 'One', 'two']); assert.equal(await page.evaluate(() => document.activeElement.id), 'ed-tag', 'cannot type on');
  await page.keyboard.type('left in the box'); await page.locator('#ed-tag').blur(); assert.equal((await kept()).at(-1), 'left in the box');
  const paste = text => page.evaluate(t => { const data = new DataTransfer(); data.setData('text/plain', t); $('ed-tag').focus(); $('ed-tag').dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true })); }, text);
  await paste('jump up\r\nneuro; NOVA\n#roller #steppers\n'); assert.deepEqual((await shown()).slice(6), ['jump up', 'neuro', 'roller', 'steppers'], 'a list with one tag in each line'); for (let i = 0; i < 4; i++) await page.locator('#ed-tags .tag button').last().click();

  await page.fill('#ed-tag', 'x'.repeat(101)); await page.keyboard.press('Enter'); await seen('text=That tag is too long.'); assert.equal((await shown()).length, 6);
  await page.fill('#ed-tag', Array.from({ length: 30 }, (_, i) => 'a longer tag nr ' + i).join()); await page.keyboard.press('Enter'); await seen('text=That is more than YouTube takes.'); assert.equal((await shown()).length, 6); await page.fill('#ed-tag', '');

  await page.fill('#ed-title', ''); await seen('text=YouTube needs a title.'); await page.fill('#ed-title', 'Another title'); await says('Saved'); assert.equal((await patch()).captions.youtube.title, 'Another title');
""")


def test_the_same_for_the_other_videos(pretend):
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); const all3 = what => page.locator(`[data-share=${what}]`).first(), shares = () => asked('/api/videos/v0/share'), others = ['v1', 'v2'];
  await page.fill('#ed-cap', 'one for all'); await all3('caption').click(); await comesUp('text=Caption, title and tags are on 2 more videos now'); assert.deepEqual(await shares(), [{ video_ids: others, what: ['caption'] }]);
  const log = (await (await fetch(base + 'log')).json()).map(x => x.path); assert(log.indexOf('/api/videos/v0') < log.indexOf('/api/videos/v0/share'), 'shared before the new words were in'); assert.equal(await all3('caption').innerText(), 'On all 3');
  await page.fill('#ed-cap', 'another one'); assert.equal(await all3('caption').innerText(), 'Use for all 3');

  // other words on the others are not thrown away without asking
  await page.fill('#ed-hook', 'my line'); await all3('words').click(); assert.match(await page.innerText('#ask-t'), /^2 other videos have words of their own/); await page.click('#ask-no'); assert.equal((await shares()).length, 1);
  await all3('words').click(); await page.click('#ask-yes'); await page.waitForFunction(() => videoOf('v2').hook === 'my line'); assert.equal((await asked('/api/videos/v0/edit/save')).length, 1);
  await page.check('[name=ed-grade][value=mono]', { force: true }); await all3('look').click(); await comesUp('text=2 more videos got this look.'); await all3('cover').click(); await comesUp('text=2 more videos got this kind of cover'); assert.deepEqual((await shares()).map(s => s.what[0]), ['caption', 'words', 'look', 'cover']);
  await it(s => { s.videos.splice(1); }); assert(await page.isHidden('[data-share=caption]')); assert(await page.isHidden('#ed-next'));
""")


def test_the_cover_can_be_chosen(pretend):
    edit(pretend, r"""
  await it(s => { s.posts = []; s.songs[0].has_cover = true; }); await open('v0'); await page.waitForFunction(() => $('ed-video').readyState > 1); await page.locator('#cv-at').scrollIntoViewIfNeeded(); await page.waitForFunction(() => $('cv-strip').children.length === 10);
  assert.equal(await page.inputValue('#cv-at'), '172'); // where the program puts it: just after the drop
  await page.focus('#cv-at'); await page.locator('#cv-at').fill('300'); await page.waitForFunction(() => Math.abs($('ed-video').currentTime - 10) < 0.05); await comesUp('#cv-now'); await says('Saved'); assert.deepEqual(await cover(), { kind: 'frame', frame: 300 });
  assert.equal(await page.inputValue('#cv-at'), '300'); await page.waitForFunction(() => $('cv-now').hidden && /frame-300/.test($('cv-img').src));
  await page.check('[name=cv-kind][value=art]', { force: true }); await says('Saved'); assert.deepEqual(await cover(), { kind: 'art' }); assert(await page.isHidden('#cv-strip-l')); assert.match(await page.innerText('#cv-say'), /TikTok shows it for a moment at the start of the video\.$/);
  await page.setInputFiles('#cv-file', { name: 'me.png', mimeType: 'image/png', buffer: Buffer.from('not looked at here') }); await page.waitForFunction(() => videoOf('v0').cover.kind === 'picture'); assert.equal(await cover(), 'a file'); assert.notEqual(await page.getAttribute('.cv-own', 'data-on'), null); assert.match(await page.innerText('#cv-say'), /TikTok/);
  await answer('/api/videos/v0/cover', 400, { error: 'This picture is broken. Try another one.' }); await page.setInputFiles('#cv-file', { name: 'me.png', mimeType: 'image/png', buffer: Buffer.from('x') }); await comesUp('#ed-cover .err >> text=This picture is broken.');
  await page.click('#ed-back'); assert.match(await page.locator('#r-grid img').first().getAttribute('src'), /thumb\?v=1/); assert.equal((await asked('/api/videos/v0/edit/save')).length, 0, 'made again for a cover');
""")


def test_everything_for_the_video_is_on_the_first_screen(pretend):
    """In the window as it opens, and in a full one on a MacBook: picture, words, caption and the whole timeline, without scrolling. And nothing is ever wider than the window."""
    edit(pretend, r"""
  await it(s => { s.videos[0].hook = 'one line'; for (const p of ['tiktok', 'instagram', 'youtube', 'facebook']) s.videos[0].captions[p].caption = 'Nova - Night Bus\n\nout friday\n\n#drumandbass #dnb'; });
  await it(s => { s.songs[0].analysis.bars = 16; });
  for (const [width, height] of [[1280, 860], [1512, 900]]) {
    await page.setViewportSize({ width, height }); await open('v0'); await seen('#ed-until-l');
    const over = () => page.evaluate(() => { const end = $('ed-dock').getBoundingClientRect().top; return ['#ed-video', '#ed-hook', '#ed-until-l', '#ed-cap', '#ed-same-l', '.tl-pic', '.tl-part:last-child', '#ed-pace'].map(q => [q, Math.round(document.querySelector(q).getBoundingClientRect().bottom - end)]).filter(x => x[1] > 0).join(' '); });
    for (let n = 0; n < 40 && await over(); n++) await page.waitForTimeout(50); // the picture and the letters may still be on their way
    assert.equal(await over(), '', `too far down at ${width}: ${await over()}`); assert.equal(await page.evaluate(() => scrollY), 0);
  }
  for (const width of [360, 700, 1000]) { await page.setViewportSize({ width, height: 700 }); assert.equal(await page.evaluate(() => $('ed-len').querySelectorAll('input').length), 3); assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0, 'too wide at ' + width); }
""")


def test_the_cover_has_the_words_of_now(pretend):
    """Only the words changed, nothing is saved yet: the picture people will see has the new ones on it, not the old ones."""
    edit(pretend, r"""
  await open('v0'); await page.locator('#cv-img').scrollIntoViewIfNeeded(); const picture = () => page.evaluate(async () => { const i = $('cv-img'), c = document.createElement('canvas'), g = c.getContext('2d'); await i.decode(); c.width = i.naturalWidth; c.height = i.naturalHeight; g.drawImage(i, 0, 0); return [...g.getImageData(0, 0, c.width, c.height).data].join(); });
  await page.waitForFunction(() => $('cv-img').src && !$('cv-img').hidden); const before = await picture(), src = await page.getAttribute('#cv-img', 'src');
  await page.fill('#ed-hook', 'BRAND NEW WORDS'); await gets({ hook: { text: 'BRAND NEW WORDS' } }); await page.waitForFunction(was => $('cv-img').getAttribute('src') !== was, src); assert.notEqual(await picture(), before);
  await page.click('#ed-undo'); await page.waitForFunction(was => $('cv-img').getAttribute('src') === was, src); assert.equal(await picture(), before);
""")


def test_words_that_are_gone_at_the_drop(pretend):
    edit(pretend, r"""
  await it(s => { s.videos[1].bars = 4; }); await open('v0'); await seen('text=Gone at the drop'); assert(!await page.isChecked('#ed-until'), 'the words stay unless somebody says so');
  await page.check('#ed-until'); await gets({ hook: { until: 'drop' } }); assert(await page.isChecked('#ed-until')); await page.check('[name=ed-style][value=white_box]', { force: true }); await ready(); assert(await page.isChecked('#ed-until'));
  await page.uncheck('#ed-until'); await gets({ hook: { until: 'end' } }); assert(!await page.isChecked('#ed-until'));
  await page.fill('#ed-hook', ''); assert(await page.isHidden('#ed-until-l'), 'there are no words'); await page.fill('#ed-hook', 'some'); await seen('#ed-until-l');
  await open('v1'); assert(await page.isHidden('#ed-until-l'), 'it starts on the drop, or there is none');
""")


def test_every_press_counts(pretend):
    """The program needs a moment for every answer. Whoever presses faster than that gets all of it, in the right order."""
    edit(pretend, r"""
  await page.route('**/api/videos/v0/edit', async route => { if (route.request().method() === 'POST') await new Promise(r => setTimeout(r, 250)); await route.continue(); });
  await open('v0'); await page.locator('.tl-part').nth(0).focus(); await page.keyboard.press('Home'); await ready(); const count = (await sent()).length;
  for (let i = 0; i < 3; i++) { await page.click('#tl-busier'); await seen('text=Bars 1 and 2: ' + ['Slow', 'Medium', 'Fast'][i]); } await ready();
  assert.deepEqual((await sent()).slice(count), [1, 2, 3].map(level => ({ section: 0, level }))); assert.equal(await page.evaluate(() => editor.d.view.sections[0].level), 3);
  for (let i = 0; i < 2; i++) await page.click('#ed-new'); await ready(); assert.deepEqual((await sent()).slice(count + 3), Array(2).fill({ flow: 'other', clips: 'other' }));
  for (let i = 0; i < 9; i++) await page.evaluate(() => $('ed-undo').click()); await page.waitForFunction(() => !editor.d.sending); assert(!await page.evaluate(() => editor.d.view.changed)); assert(await page.isHidden('#r-edit .err'), 'one press more than there was to take back is no mistake');
  await page.fill('#ed-hook', 'one'); await page.locator('#ed-hook').blur(); await page.waitForTimeout(50); await page.fill('#ed-hook', 'words 0'); await page.locator('#ed-hook').blur(); await ready(); assert.equal((await last()).hook.text, 'words 0', 'the words before the last ones stayed');
""")


def test_the_last_touch_goes_along(pretend):
    """A slider is sent when the hand rests. Going on, or to the next video, right after it must not lose it, and it must never land on that other video."""
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); await page.locator('.tl-pic').nth(2).click(); await page.locator('#tl-move').fill('1.5'); await page.click('#ed-next'); await comes('#review/edit/v1');
  await page.waitForFunction(() => videoOf('v0').rev === 2); assert.deepEqual(await sent('v0'), [{ segment: 2, src_start: 1.5 }]); await page.waitForTimeout(600); assert.deepEqual(await sent('v1'), []);
  await page.locator('#cv-at').scrollIntoViewIfNeeded(); await page.locator('#cv-at').fill('33'); await page.click('#ed-prev'); await comes('#review/edit/v0'); await page.waitForFunction(() => videoOf('v1').cover?.frame === 33); assert.deepEqual(await cover(), undefined);
  await page.waitForFunction(() => editor.d.view); await page.focus('#ed-song'); await page.keyboard.press('ArrowRight'); await page.click('#ed-go'); await comes('#review/post'); assert.deepEqual((await sent('v0')).length, 2); assert.equal((await asked('/api/videos/v0/edit/save')).length, 2);
""")


def test_a_second_window_never_changes_the_wrong_picture(pretend):
    edit(pretend, r"""
  await open('v0'); await page.locator('.tl-pic').nth(5).click(); await put('api/videos/v0/edit', { flow: 'other' }); const now = await page.evaluate(async () => (await call('GET', '/api/videos/v0/edit')).segments);
  await page.click('#tl-other'); await comesUp('#ed-cuts .err >> text=changed in another window'); await page.waitForFunction(n => editor.d.view.segments.length === n, now.length); await ready(); // and this window shows it now, with its preview
  assert.match(await page.evaluate(() => $('ed-video').src), /^blob:/); await page.locator('.tl-pic').nth(5).click(); await page.click('#tl-other'); await ready(); assert.notEqual(await page.evaluate(() => editor.d.view.segments[5].clip_id), now[5].clip_id); assert(await page.isHidden('#ed-cuts .err'));
""")


def test_what_was_typed_right_before_closing(pretend):
    """Cmd+W stops the program at once. So what was typed goes out when Cmd goes down, and not after a pause that never comes."""
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await open('v0'); await page.evaluate(() => { const later = setTimeout; window.setTimeout = (f, ms, ...more) => ms === 700 || ms === 900 ? 1 : later(f, ms, ...more); });
  await page.fill('#ed-hook', 'last words'); await page.focus('#ed-cap'); await page.fill('#ed-cap', 'last caption'); await page.keyboard.down('Meta');
  for (let n = 0; n < 60 && !await patch(); n++) await page.waitForTimeout(50);
  assert.equal((await patch())?.captions.all.caption, 'last caption'); assert.deepEqual(await sent(), [{ hook: { text: 'last words' } }]);
  await page.keyboard.up('Meta'); await page.fill('#ed-hook', 'one more'); await page.keyboard.down('Meta'); await gets({ hook: { text: 'one more' } });
""")


def test_what_was_not_saved_when_it_closed(pretend):
    """The program stopped in the middle of a change. Nobody has to find that video again: it is made, like after going on."""
    edit(pretend, r"""
  await it(s => { s.posts = []; }); await put('api/videos/v1/edit', { grade: 'mono' }); await page.goto('about:blank'); await page.goto(base + '#review'); await page.waitForFunction(() => videoOf('v1')?.rev === 2);
  await put('api/videos/v2/edit', { grade: 'mono' }); await page.evaluate(() => refresh()); await open('v0'); await page.click('#ed-go'); await comes('#review/post'); assert.equal((await asked('/api/videos/v2/edit/save')).length, 1); assert.equal(await page.innerText('#p-title'), '3 videos');
""")


def test_what_is_on_the_calendar_can_only_be_looked_at(pretend):
    edit(pretend, r"""
  await open('v2'); await comesUp('text=On the calendar. Cancel its posts there to change it.'); await says("2 more videos aren't on the calendar yet"); await page.waitForFunction(() => $('ed-video').readyState > 1);
  for (const id of ['ed-new', 'ed-undo', 'ed-only', 'ed-keep', 'ed-tag', 'tl-whole']) assert(await page.isHidden('#' + id), id); for (const id of ['ed-hook', 'ed-cap', 'ed-title']) assert(await page.evaluate(i => $(i).readOnly, id), id);
  assert(await page.evaluate(() => [...document.querySelectorAll('#r-edit input:not([type=text]), .tl-part, #ed-song')].filter(e => e.offsetParent).every(e => e.closest('[inert]'))), 'something can still be moved');
  await page.locator('.tl-pic').nth(2).click(); assert(await page.isHidden('#tl-pic')); await page.click('#ed-big'); await page.waitForFunction(() => editor.playing); // watching it is fine
  await at('review'); assert.deepEqual((await (await fetch(base + 'log')).json()), []);
""")


def test_a_video_that_did_not_work_or_can_not_be_cut(pretend):
    edit(pretend, r"""
  await it(s => { s.posts = []; Object.assign(s.videos[0], { status: 'failed', error: 'A clip was gone. Press New version.' }); }); await open('v0'); await comesUp('#ed-wait >> text=A clip was gone. Press New version.'); await says("This one didn't work");
  await Promise.all([page.waitForResponse(r => r.url().endsWith('/remix')), page.click('#ed-again')]); assert.equal((await asked('/api/videos/v0/remix')).length, 1);
  await page.click('#ed-go'); await comes('#review/post'); await comesUp('#p-title >> text=/^2 videos$/'); // the others go on

  await answer('GET /api/videos/v1/edit', 409, { error: 'The clips of this video are gone. Press New version.' }); await page.evaluate(() => editor.open('v1')); await comesUp('#ed-nocuts >> text=The clips of this video are gone.'); // from an older time: words and caption still work
  await page.waitForFunction(() => editor.d?.id === 'v1'); await page.fill('#ed-cap', 'still mine'); await says('Saved'); assert.equal((await patch('v1')).captions.all.caption, 'still mine');
  await page.evaluate(() => editor.open('nobody')); await comes('#review'); await seen('#r-grid');
""")


def test_the_editor_without_a_mouse_and_for_ears(pretend):
    edit(pretend, r"""
  await open('v0'); const nameless = await page.$$eval('#r-edit button, #r-edit a, #r-edit input, #r-edit select, #r-edit textarea, #r-edit [role=slider], #r-edit [role=option]', all => all.filter(e => (e.offsetHeight || e.type === 'radio') && !(e.innerText?.trim() || e.ariaLabel || e.labels?.length && [...e.labels].some(l => l.innerText.trim()))).map(e => e.outerHTML.slice(0, 160)));
  assert.deepEqual(nameless, []); assert.equal(await page.evaluate(() => document.activeElement.id), 'ed-h');
  await page.focus('#tl-wave'); await page.keyboard.press('ArrowRight'); await page.keyboard.press('ArrowRight'); assert.match(await page.innerText('#ed-time'), /^0:00/); await page.keyboard.press('PageUp'); await page.keyboard.press('PageUp'); assert.match(await page.innerText('#ed-time'), /^0:03/); assert.equal(await page.getAttribute('#tl-wave', 'aria-valuetext'), '0:03 of 0:16');
  await page.keyboard.press('Tab'); assert.match(await page.evaluate(() => document.activeElement.ariaLabel), /^Picture 1 of/); await page.keyboard.press('ArrowRight'); assert.match(await page.evaluate(() => document.activeElement.ariaLabel), /^Picture 2 of/); await seen('text=Picture 2 of');
  await page.keyboard.press('Tab'); assert.equal(await page.evaluate(() => document.activeElement.ariaLabel), 'Speed of bars 1 and 2'); await page.keyboard.press('End'); await gets({ section: 0, level: 4 });
  await page.keyboard.press('ControlOrMeta+z'); await page.waitForFunction(() => !editor.d.view.changed); assert.deepEqual(await last(), { undo: true });
  await page.focus('#ed-hook'); await page.keyboard.press(' '); assert(!await page.evaluate(() => editor.playing), 'a space in the words plays the video');

  // zoomed in, the place under the mouse stays where it is
  const spot = () => page.evaluate(() => { const r = $('tl-in').getBoundingClientRect(), b = $('tl-box').getBoundingClientRect(); return (b.left + b.width / 2 - r.left) / r.width; }), was = await spot(); const b = await page.locator('#tl-box').boundingBox(); await page.mouse.move(b.x + b.width / 2, b.y + 30);
  await page.keyboard.down('Control'); await page.mouse.wheel(0, -60); await page.keyboard.up('Control'); await page.waitForFunction(() => editor.d.zoom > 1.5); assert(Math.abs(await spot() - was) < 0.02);
""")
