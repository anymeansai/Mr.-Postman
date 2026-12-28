"""Uses the screen the way the Mac app shows it (Apple's WebKit, not Chrome), with a real mouse: does video play, does sound
play, does the file chooser open, do links leave for the normal browser? check.sh runs it while the app is open.

Pictures of the screen go into the log, so they can be looked at without downloading anything.
"""
import base64
import json
import os
import subprocess
import sys
import threading
import time

import Quartz
import webview

URL = "http://127.0.0.1:8174/"
DIGITS, ESCAPE, RIGHT = dict(zip("1234567890", (18, 19, 20, 21, 23, 22, 26, 28, 25, 29))), 53, 124
TEXT = "#ed-things > :not([data-gone])"  # the artwork is there as well, but comes later
wrong = []


def picture(name):
    subprocess.run(["screencapture", "-x", "/tmp/look.png"])
    subprocess.run(["sips", "-Z", "1000", "-s", "format", "jpeg", "-s", "formatOptions", "50", "/tmp/look.png", "--out", "/tmp/look.jpg"], capture_output=True)
    text = base64.b64encode(open("/tmp/look.jpg", "rb").read()).decode()
    print(f"PICTURE-START {name}", *(text[i:i + 400] for i in range(0, len(text), 400)), "PICTURE-END", sep="\n", flush=True)


def js(script):
    answer = window.run_js(f"JSON.stringify((() => {{ {script} }})() ?? null)")
    return json.loads(answer) if answer else None


def until(script, seconds, what):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := js(script):
            return found
        time.sleep(.3)
    wrong.append(what)
    return None


def click(selector, from_left=None):
    """A real click, because sound and file choosers only answer to a person."""
    spot = js(f"const e = document.querySelector({json.dumps(selector)}); e.scrollIntoView({{block: 'center'}}); "
              "const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2, innerHeight]")
    left, top = window.x, window.y + window.height - spot[2]  # the title bar is what is left over
    if from_left is not None:
        spot[0] = js(f"return document.querySelector({json.dumps(selector)}).getBoundingClientRect().x") + from_left
    at = (left + spot[0], top + spot[1])
    for kind in (Quartz.kCGEventMouseMoved, Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateMouseEvent(None, kind, at, Quartz.kCGMouseButtonLeft))
        time.sleep(.08)


def drag(selector, right, down):
    """Takes hold of the middle of something and moves it, the way a hand does."""
    x, y, high = js(f"const e = document.querySelector({json.dumps(selector)}), still = e.closest('#ed-media'); if (!still) e.scrollIntoView({{block: 'center'}}); "
                    "const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2, innerHeight]")
    x, y = window.x + x, window.y + window.height - high + y
    steps = [(Quartz.kCGEventMouseMoved, 0), (Quartz.kCGEventLeftMouseDown, 0), *((Quartz.kCGEventLeftMouseDragged, i / 10) for i in range(1, 11)), (Quartz.kCGEventLeftMouseUp, 1)]
    for kind, part in steps:
        at = (x + right * part, y + down * part)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateMouseEvent(None, kind, at, Quartz.kCGMouseButtonLeft))
        time.sleep(.05)


def press(*keys):
    for key in keys:
        for down in (True, False):
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateKeyboardEvent(None, key, down))
        time.sleep(.15)


def check(what, right, seen=None):
    print("LOOK", "ok   " if right else "WRONG", what, "" if seen is None else seen, flush=True)
    if not right:
        wrong.append(what)


EARS = """const was = AudioNode.prototype.connect; AudioNode.prototype.connect = function (to, ...more) { // what goes to the speakers is measured on the way
  if (to instanceof AudioDestinationNode) was.call(this, window.lookEar ||= new AnalyserNode(to.context, { fftSize: 4096 }));
  return was.call(this, to, ...more); };
  window.lookLoud = () => { if (!window.lookEar) return 0; const a = new Float32Array(4096); lookEar.getFloatTimeDomainData(a); return Math.max(...a.map(Math.abs)); };"""
SOUND = "const f = document.querySelector('#ed-video'); return editor.playing && (lookLoud() > .02 ? 'song' : !f.muted && !f.paused && f.readyState > 2 && 'film')"
FILM = "return editor.d.view.film.state === 'ready' && editor.d.source === editor.d.view.film.key && document.querySelector('#ed-video').readyState > 1"


def plays(what, seconds=1.5):
    """After a press: something is heard, soon, and the line goes along."""
    began = time.monotonic()
    heard = until(SOUND, seconds, what + ": it is heard")
    took = time.monotonic() - began
    at = js("return editor.d.at")
    time.sleep(1)
    then = js("return [editor.playing, editor.d.at, new DOMMatrix(getComputedStyle(document.querySelector('#tl-head')).transform).m41 / document.querySelector('#tl-in').clientWidth * editor.seconds(editor.d)]")
    check(what, bool(heard) and then[0] and .5 < then[1] - at < 2 and abs(then[2] - then[1]) < .3, [heard, f"{took:.1f} s", at, then])


def edit():
    """The editor: the film plays, every press on the song is heard, and the texts go where the hand puts them."""
    js(EARS + "location.hash = '#review/edit/' + S.videos[0].id; return 1")
    until("const f = document.querySelector('#ed-video'); return f.offsetParent && f.readyState > 1 && f.duration > 5", 60, "the film is in the editor")
    until(f"return document.querySelector('{TEXT}')?.offsetParent && true", 10, "the text lies on the film")
    time.sleep(1)
    picture("editor")
    where = "const t = editor.d.view.texts[0]; return [t.x, t.y, t.size]"
    first, high = js(where), js("return document.querySelector('#ed-things').getBoundingClientRect().height")
    drag(TEXT, 0, .3 * high)
    time.sleep(2)
    moved = js(where)
    check("a text can be dragged", abs(moved[1] - first[1] - .3) < .03 and moved[2] == first[2], [first, moved])
    drag("#ed-held [data-at=se]", 40, 20)
    time.sleep(2)
    bigger = js(where)
    check("a corner makes it bigger", bigger[2] > 1.1 * first[2] and abs(bigger[1] - moved[1]) < .15, bigger)
    until(FILM, 60, "the film with the text in its place")
    js("""const f = document.querySelector('#ed-video'), say = what => lookPlay.push(`${Math.round(performance.now())} ${what} at ${f.currentTime.toFixed(2)}${f.paused ? ' still' : ''}${f.muted ? ' silent' : ''}`);
        window.lookPlay = []; for (const kind of ['play', 'playing', 'pause', 'waiting', 'seeking', 'seeked', 'loadstart', 'loadeddata', 'ended', 'error']) f.addEventListener(kind, () => say(kind));
        addEventListener('click', e => say('click on ' + (e.target.closest('[id]')?.id || e.target.tagName)), true);
        const play = f.play; f.play = function () { const done = play.call(this); done.catch(e => say('refused: ' + e.name + ' ' + e.message)); return done; }; return 1""")
    was, old = js("return [editor.d.view.sections.map(s => s.beats), editor.d.source]")
    drag("#tl-speed .tl-edge", -60, 0)
    js("editor.seek(0); return 1")
    click("#tl-play")  # at once: the song is heard while the film with the new cuts is made, and then that film goes on in its place
    plays("Play is heard right after a change")
    until("return editor.d.view.sections[0].beats !== %s" % was[0], 20, "the part has another length")
    now = js("return editor.d.view.sections.map(s => s.beats)")
    check("a part of the song can be stretched", now[0] < was[0] and sum(now[:2]) == sum(was[:2]), [was, now])
    until(f"return editor.d.source !== {json.dumps(old)} && (() => {{ {FILM} }})()", 60, "the film with the new cuts")
    time.sleep(1)
    if js("return editor.playing"):
        click("#tl-play")
        time.sleep(1)
        check("the same button stops it", not js("return editor.playing"))
    js("editor.seek(0); return 1")
    click("#tl-play")
    time.sleep(3)
    seen = js("const f = document.querySelector('#ed-video'), line = new DOMMatrix(getComputedStyle(document.querySelector('#tl-head')).transform).m41; "
              "return {at: f.currentTime, line: line / document.querySelector('#tl-in').clientWidth * editor.seconds(editor.d), paused: f.paused, silent: f.muted, loud: lookLoud(), wide: f.videoWidth, error: f.error && f.error.code}")
    check("the film plays in the editor, and the song with it", seen["at"] > 1 and not seen["paused"] and seen["silent"] and seen["loud"] > .02 and seen["wide"] == 540, [seen, js("return lookPlay.slice(-20)")])
    check("the line goes along with it", abs(seen["line"] - seen["at"]) < .3, seen["line"])
    check("the artwork comes later", js("return editor.d.view.art.at") > 90)
    picture("editor changed")

    # What a person tries first: more texts, a part of the song, another place in the song.
    js("editor.stop(); return 1")
    there, line = js("return [editor.d.view.texts.length, editor.d.at]")
    for n in (1, 2):
        click("#tl-add")
        until("return !editor.d.adding && document.activeElement.id === 'ed-hook' && document.activeElement.value === ''", 10, f"new text {n} waits for its words")
        press(DIGITS[str(n)], DIGITS[str(n)])
        until(f"return editor.d.view.texts.length === {there + n} && editor.d.view.texts.at(-1).text === '{n}{n}'", 10, f"new text {n} is there")
    starts = js("return editor.d.view.texts.slice(-2).map(t => t.at / 30)")
    check("new texts come where the line is", line > 1 and all(abs(at - line) < .1 for at in starts), [line, starts])
    time.sleep(1.5)
    piled = js("const all = [...document.querySelectorAll('%s')].filter(e => e.t.id !== 'art' && e.offsetParent).map(e => [e.t.y - e.t.size * .02, e.t.y + e.t.size * .02]); return [all.length, all.some((a, i) => all.some((b, k) => k > i && a[0] < b[1] && b[0] < a[1]))]" % TEXT)
    check("three texts, none on top of another", piled == [3, False], piled)
    picture("three texts")
    click("#tl-speed .tl-part:nth-of-type(2)", from_left=60)
    time.sleep(1)
    check("a press on a part of the song does not play it", js("return [editor.playing, lookLoud() > .02]") == [False, False])
    check("and it stays chosen", js("return [editor.d.tool, editor.d.part]") == ["cuts", 1], js("return [editor.d.tool, editor.d.part]"))
    click("#tl-level label:last-of-type")
    plays("its new speed is heard at once")
    check("the speed stays", until("return editor.d.view.sections[1]?.level === 4", 10, "the program knows the new speed"))
    picture("cuts")
    js("editor.stop(); return 1")
    click("#ed-bar [data-tool=song]")
    time.sleep(1)
    bar, wide = js("return [editor.d.view.start_bar, document.querySelector('#ed-song').getBoundingClientRect().width]")
    click("#ed-song", from_left=.03 * wide)  # the start: this song is so short that the video may be at its end already
    plays("another place in the song is heard at once")
    then = until(f"return editor.d.start == null && editor.d.view.start_bar < {bar} && [editor.d.view.start_bar]", 10, "the video starts there")
    picture("editor other part")
    until(FILM, 60, "the film of that part")
    time.sleep(4)
    end = js("return [editor.d.view.start_bar, editor.playing, editor.on?.film ?? null, lookPlay.slice(-14)]")
    check("and it stays there", [end[0]] == then, end)
    print("LOOK the film has taken over the sound" if end[2] else "LOOK the song still has the sound", end[1:], flush=True)
    js("editor.stop(); return 1")
    check("everything is saved by the way", js("return document.querySelector('#ed-undo').disabled") is False)
    check("nothing on the page broke", js("return document.querySelector('#broke').hidden"))


def walk():
    until("return document.querySelector('#f-clips') && true", 30, "the page opens")
    js("window.lookErrors = []; addEventListener('error', e => lookErrors.push(String(e.message))); "
       "addEventListener('unhandledrejection', e => lookErrors.push(String(e.reason))); return 1")
    js("location.hash = '#review'; return 1")
    until("return document.querySelector('.vid .play') && true", 15, "the video is on the Review page")
    time.sleep(1)
    click(".vid .play")
    time.sleep(3)
    seen = js("const v = document.querySelector('.vid video'); return v && {at: v.currentTime, wide: v.videoWidth, paused: v.paused, error: v.error && v.error.code}")
    check("the video plays after a click", bool(seen) and seen["at"] > 1 and seen["wide"] == 1080 and not seen["paused"], seen)
    picture("review")
    js("stopVideos(); location.hash = '#review/post'; return 1")
    until("const it = document.querySelector('[name=when][value=schedule]'); if (!it?.closest('label').offsetParent) return false; it.click(); return true", 10, "it can be scheduled")
    until("const it = document.querySelector('#p-rows [type=date]'); it?.scrollIntoView({block: 'center'}); return it?.offsetParent && true", 10, "the day can be picked")
    year = time.localtime().tm_year + 1
    click("#p-rows [type=date]", from_left=18)
    time.sleep(1)
    picture("day")
    press(*(RIGHT if key == ">" else DIGITS[key] for key in f"01>15>{year}"))  # Apple's box waits for the arrow key
    time.sleep(1.5)  # the page asks for news in the meantime, which must not undo what was typed
    day = js("return [document.querySelector('#p-rows [type=date]').value, Object.values(P.slots)[0].day, document.querySelector('#p-facts').innerText]")
    check("a day typed on the keyboard stays that day", day[:2] == [f"{year}-01-15"] * 2 and "Jan 15" in day[2], day)
    press(ESCAPE)
    picture("day typed")
    js("P.when = ''; return 1")
    edit()
    js("location.hash = '#make'; return 1")
    until("return document.querySelector('#m-songs .song')?.offsetParent && true", 10, "the song is on the Make page")
    click("#m-songs .song")
    time.sleep(1)
    js("document.querySelector('#s-beat').click(); return 1")
    until("const b = document.querySelector('#b-play'); return b.offsetParent && !b.hasAttribute('aria-busy')", 20, "the beat check opens")
    check("the song can be read for the beat check", js("return beat.sound && beat.sound.duration > 5"))
    click("#b-play")
    time.sleep(1)
    now = "return [beat.playing, beat.ctx && beat.ctx.state, beat.ear(), performance.now() / 1000]"  # with the clock of the page: a busy Mac may take longer to ask
    first = js(now)
    time.sleep(2)
    then = js(now)
    check("the song plays with clicks, in time", first[0] and then[1] == "running" and then[3] - first[3] > 1.8 and abs((then[2] - first[2]) - (then[3] - first[3])) < 0.25, [first, then])
    picture("beat")
    js("beat.stop(); location.hash = '#calendar'; return 1")
    time.sleep(1)
    picture("calendar")
    js("location.hash = '#connections'; return 1")
    time.sleep(1)
    picture("connections")
    link = until("const a = [...document.querySelectorAll('#connections a[target=_blank], main a[target=_blank]')].find(a => a.offsetParent); if (!a) return null; a.id ||= 'look-link'; return a.id", 5, "a link to an outside page")
    if link:
        click("#" + link)
        time.sleep(5)
        browsers = subprocess.run("pgrep -l Safari; pgrep -l Chrome; pgrep -l firefox", shell=True, capture_output=True, text=True).stdout.split()
        check("a link opens in the normal browser", bool(browsers) and js("return location.host") == "127.0.0.1:8174", browsers[1::2][:3])
        subprocess.run("pkill Safari; pkill Chrome; pkill firefox", shell=True)
        time.sleep(2)
    window.show()
    js("location.hash = '#make'; return 1")
    time.sleep(1)
    picked = js("const i = [...document.querySelectorAll('input[type=file]')].map(i => i.closest('label') || i).find(e => e.offsetParent); if (!i) return null; i.id ||= 'look-file'; return i.id")
    if picked:
        click("#" + picked)
        time.sleep(3)
        picture("file chooser")
        press(ESCAPE)
        time.sleep(1)
    errors = js("return lookErrors")
    check("no errors on the page", not errors, errors)


def run():
    try:
        walk()
    except Exception as e:  # say so and still close the window
        wrong.append(repr(e))
    print("LOOK finished", wrong or "all fine", flush=True)
    os._exit(1 if wrong else 0)


window = webview.create_window("Mr Postman check", URL, width=1100, height=720, x=20, y=40, background_color="#0d0d11")
threading.Timer(420, lambda: (print("LOOK took too long", flush=True), os._exit(1))).start()
webview.start(run, private_mode=False)
