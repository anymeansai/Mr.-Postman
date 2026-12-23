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
const chosen = require('playwright')[process.argv[3]], assert = require('assert'), base = process.argv[2];
(async () => {
  const browser = await chosen.launch(chosen.name() === 'chromium' ? { args: ['--autoplay-policy=no-user-gesture-required'] } : {});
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
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}"
            body = json.loads(body) if body[:1] in b"{[" else "a file"
            if self.path in ("/state", "/answers"):  # the test decides what is true from now on
                box[self.path[1:]].update(body)
                return self.answer({})
            box["log"].append({"path": self.path, "token": self.headers.get("X-Postman"), "body": body})
            if self.path in box["answers"]:
                status, answer = box["answers"][self.path]
                return self.answer(answer, status)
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
    for line in in_browser(DRIVE.replace("}, BEAT);", "}, %r);" % BEAT), pretend).splitlines():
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
  const seen = async sel => assert(await page.locator(sel).first().isVisible(), sel + ' is not on the screen');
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
  await page.click('#panel .thumb'); assert.match(await page.innerText('#ed-lock'), /Already out on YouTube/); await page.click('#ed-x');
  await it(s => { s.posts[2].status = 'cancelled'; });
  assert.equal(await ask(all), 'The video stays. You can schedule it again.'); assert.match(await ask(one), /^Instagram keeps this video/);
  const lock = async () => { await page.click('#panel .thumb'); const words = await page.innerText('#ed-lock'); await page.click('#ed-x'); return words; };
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
  assert(await page.evaluate(() => window.same), 'reloaded while a window was open');
  await page.click('#ed-x'); await page.evaluate(() => { refresh(); }).catch(() => {});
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
  await page.click(again); await page.waitForSelector('text=Instagram is not connected yet. Finish in the other tab first.');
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


def test_save_shows_that_it_worked(pretend):
    tell(pretend, r"""
  const top = () => page.evaluate(() => { const t = $('toast').getBoundingClientRect(); return $('toast').contains(document.elementFromPoint(t.x + t.width / 2, t.y + t.height / 2)); });
  await at('review'); await page.evaluate(() => editor.open('v0'));
  await page.evaluate(() => toast('Hello')); assert(await top(), 'the message is behind the window');
  await page.fill('#ed-caps [data-p=tiktok] textarea', 'typed by me'); await page.click('#ed-save');
  await page.waitForFunction(() => !$('edit').open);
  assert.deepEqual(await asked('/api/videos/v0'), [{ captions: { tiktok: { title: '', caption: 'typed by me' } } }]);
  assert.equal(await page.innerText('#toast'), 'Saved'); assert(await top(), 'nobody can see that it was saved');
  await page.evaluate(() => editor.open('v1')); await page.click('#ed-save'); await page.waitForFunction(() => !$('edit').open); // nothing to save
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
