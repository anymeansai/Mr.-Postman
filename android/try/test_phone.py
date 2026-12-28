"""The app on an emulator. First by hand: real touches, the phone's own windows for files, a real browser for the login. Then
the whole scenario of tests/test_whole.py, against the app instead of the program on this computer. run.sh starts this."""
import json
import re
import threading
import time

import pytest
import test_beats
import test_publish as fakes
import test_whole
from phone import APP, AT_HOME, FILES, Google, Page, Phone, adb, find, key, on_top, picture, pid, press, shell, until
from test_whole import pixabay, world  # noqa: F401  the pretended services

from postman import ff, logins


@pytest.fixture(autouse=True)
def on_the_phone(monkeypatch, pixabay):  # noqa: F811
    """The same test and the same services, but the program runs on the phone, which is slower and has a network of its own."""
    begin = fakes.Fake.__init__

    def elsewhere(self, *a):
        begin(self, *a)
        self.url = self.url.replace("127.0.0.1", AT_HOME)
    monkeypatch.setattr(fakes.Fake, "__init__", elsewhere)
    pixabay.url = pixabay.url.replace("127.0.0.1", AT_HOME)
    monkeypatch.setattr(test_whole, "Program", Phone)
    monkeypatch.setattr(test_whole, "until", lambda true, seconds, what: until(true, seconds * 8, what))


def made_up_clips(folder):
    """As different as what is on a phone: its own camera, a download, a newer format. They move, so there is work to do."""
    kinds = {
        "camera 4K": ("mandelbrot=s=3840x2160:r=30:end_scale=.3", ["-c:v", "libx265", "-preset", "ultrafast", "-tag:v", "hvc1", "-b:v", "40M"]),
        "download": ("testsrc2=s=1080x1920:r=30", ["-c:v", "libx264", "-preset", "veryfast", "-b:v", "16M"]),
        "smooth 60": ("gradients=s=1920x1080:r=60:speed=.04:n=5:seed=7", ["-c:v", "libx264", "-preset", "veryfast", "-b:v", "20M"]),
        "newer": ("life=s=270x480:r=30:mold=20:ratio=.2:death_color=#c02040:life_color=#ffd020:seed=3,scale=1080:1920:flags=neighbor",
                  ["-c:v", "libsvtav1", "-preset", "10", "-b:v", "6M"]),
    }
    for name, (source, how) in kinds.items():
        file = folder / f"{name}.mp4"
        ff.run(["-y", "-loglevel", "error", "-f", "lavfi", "-i", source, "-t", "4", *how, "-pix_fmt", "yuv420p", file])
        yield file


def files_on_the_phone(folder):
    sound, _, _, _ = test_beats.track(174., lead=.31, plan=(8, 8, 0, 0))
    song = test_beats.save(folder / "Nova - Night Bus.wav", sound)
    ff.run(["-y", "-loglevel", "error", "-f", "lavfi", "-i", "gradients=s=900x900:c0=#ff2d55:c1=#2030e0:seed=2", "-frames:v", "1", folder / "cover.png"])
    shell("rm -rf /sdcard/Download/* /sdcard/DCIM/Camera/*; mkdir -p /sdcard/DCIM/Camera")
    for file in (song, folder / "cover.png"):
        adb("push", file, "/sdcard/Download/")
    clips = list(made_up_clips(folder))
    for clip in clips:
        adb("push", clip, "/sdcard/DCIM/Camera/")
    shell("content call --method scan_volume --uri content://media --arg external_primary")
    return song, clips


def choose(names, shot):
    """In the phone's own window for files."""
    until(lambda: APP not in on_top(), 30, "the window for files")
    time.sleep(2)
    picture(shot)
    if not find(names[0]):  # only what came through the browser is under "Recent"
        press("Show roots")
        press("^Downloads\\|")
    for name in names:
        press(name)


def card():
    """Our app in the list of all apps, as Android itself has it: the number of its task."""
    task = re.search(rf"Task\{{\S+ #(\d+) [^\n]*:{re.escape(APP)}\b", shell("dumpsys activity recents | grep Task{ || true"))
    return task and task[1]


def swipe_away(shot=None):
    """Out of the list of all apps, with a finger."""
    key("APP_SWITCH")
    time.sleep(2)
    if shot:
        picture(shot)
    for n in range(8):  # a hint of the phone's own may lie in the way of the first, and a slow emulator misses a quick finger
        if not card():
            break
        if n and not n % 3:  # what a person does when that list does not listen: leave it and open it again
            key("HOME")
            key("APP_SWITCH")
        if seen := find("Mr. Postman.*snapshot"):
            shell(f"input swipe {seen[0][1]} {seen[0][2] + 200} {seen[0][1]} 60 {150 + 70 * n}")
        time.sleep(3)
        print(f"swipe {n + 1}: the app was {'' if seen else 'not '}in the list; {'still there' if card() else 'gone'}, {'running' if pid() else 'closed'}")
    if task := card():  # some emulators do not feel the finger in that list. Android itself takes the app off it then, in the way the list does
        print("taken off the list by Android itself:", shell(f"am stack remove {task}"))
    until(lambda: not card(), 20, "leaving the list")


def notes() -> str:
    """What the phone shows of this app at the top."""
    return shell(f"dumpsys notification --noredact | awk '/NotificationRecord\\(/ {{ ours = index($0, \"pkg={APP} \") }} ours && /android.title=/'")


def net() -> str:
    """What Android knows of the job that finishes what was left."""
    return shell(f"dumpsys jobscheduler {APP} | grep -E 'JOB #u0a?[0-9/]*/2:? .*{APP}/[a-zA-Z.]*Daily' || true")


def closed_while_uploading(phone, page, youtube):
    """Swiped away in the middle of an upload: it goes on, says so, and closes by itself when that is handed over. Also when the phone
    ends the program meanwhile, and when somebody ends it for good."""
    ask, take = phone.ask, youtube.receive
    song = ask("GET", "/api/state")["songs"][0]["id"]
    made = ask("POST", "/api/batches", {"song_id": song, "count": 3, "mode": "folder", "hooks": ["on the way out"], "seconds": 5})["video_ids"]
    phone.finished(made)
    for how, video in zip(("left alone", "killed", "ended for good"), made):
        there, line, began = len(youtube.live()), threading.Event(), time.monotonic()
        youtube.receive = lambda r, line=line: (line.wait(180), take(r))[1]
        ask("POST", "/api/approve", {"video_ids": [video], "platforms": ["youtube"], "when": "now", "previewed": True, "consent": True})
        until(lambda: any(p["status"] == "sending" for p in ask("GET", "/api/state")["posts"]), 60, "sending")
        until(net, 10, "the net")
        if how == "left alone":
            page.js("refresh()")
            page.wait("$('alerts').textContent.includes('You can close the app, it keeps going.')")
            picture("18d being uploaded")
        was = pid()
        if how == "ended for good":
            ask("POST", "/api/quit", {"force": True})
            until(lambda: not pid(), 60, "closing")
            assert net(), "nobody would finish it"
            line.set()
            time.sleep(1)
            shell(f"cmd jobscheduler run -f {APP} 2")
            assert not notes(), "nobody looks, so there is nothing to say"
        else:
            swipe_away()
            time.sleep(4)
            assert pid() == was, "it was still being uploaded"
            until(lambda: "Finishing your videos" in notes(), 10, "saying that it finishes")
            if how == "left alone":
                shell("cmd statusbar expand-notifications")
                picture("18e it finishes by itself")
                shell("cmd statusbar collapse")
            else:
                shell(f"kill -9 {was}")
                line.set()
                until(lambda: pid() not in ("", was), 150, "coming back by itself", .2)
                assert APP not in on_top(), "nobody has opened it"
            line.set()
        until(lambda: len(youtube.live()) == there + 1 and not pid(), 150, "finishing and closing by itself")
        youtube.receive = take
        time.sleep(5)
        assert not pid() and not net() and not notes(), (how, "it is not over", net(), notes())
        print(f"{how}: over after {time.monotonic() - began:.0f} s")
        phone.launch()
        phone.open_page()
        page.there()
        assert next(p for p in ask("GET", "/api/state")["posts"] if p["video_id"] == video)["status"] in ("processing", "posted")
    # Opened again just when it closes: then it is open, and stays that.
    for moment in (0, .5, 3):
        shell(f"am stack remove {card()}")
        time.sleep(moment)
        phone.launch()
        time.sleep(12)
        assert pid() and APP in on_top(), f"opened again after {moment} s, it closed under the finger"
        phone.open_page()
        page.there()
    # Something goes wrong while nobody looks: the phone says so, until the app is opened.
    post = ask("GET", "/api/state")["posts"][0]
    key("HOME")
    sql(f"UPDATE posts SET status = 'failed' WHERE id = '{post['id']}'")
    until(lambda: "1 video needs you" in notes(), 40, "saying that a video needs somebody")
    shell("cmd statusbar expand-notifications")
    time.sleep(2)  # it is still coming in
    picture("18f a video needs you")
    shell("cmd statusbar collapse")
    phone.launch()
    until(lambda: "needs you" not in notes(), 20, "the notification going away")
    sql(f"UPDATE posts SET status = '{post['status']}' WHERE id = '{post['id']}'")


def test_by_hand(world, tmp_path):  # noqa: F811
    phone, page = world.program, Page()
    files_on_the_phone(tmp_path)
    google = Google()
    google.youtube = world.youtube
    phone.add_address("publish.youtube:AUTH", google.url)
    shell("settings put secure show_ime_with_hard_keyboard 1; settings put system accelerometer_rotation 0; settings put system user_rotation 0")

    began = time.monotonic()
    phone.launch()
    page.there()
    print(f"the page was there after {time.monotonic() - began:.0f} s")
    phone.open_page()
    ask = phone.ask
    picture("01 first start")

    # Clips for the library, several at once, before there is a song.
    def add_clips(field, which, shot):
        page.tap(f"document.querySelector('{field}').closest('label')")
        until(lambda: APP not in on_top(), 30, "the window for films")
        time.sleep(3)
        for n in which:
            press("(Video|Media) taken|\\.mp4", which=n)
        picture(shot)
        press(f"^(Add|Done|Select|Open)( \\({len(which)}\\))?\\|")
        until(lambda: len(ask("GET", "/api/clips")) == max(which) + 1, 90, "adding the clips")

    add_clips("#f-lib", (0, 1, 2), "01b three clips chosen")
    page.wait("$('m-lib-t').textContent.startsWith('3 clips ready')")
    picture("01c three clips in the library")

    # A song, from the phone's downloads.
    page.tap("#f-song")
    choose(["^Nova - Night Bus"], "02 choosing a song")
    page.wait("!document.querySelector('#m-beat').hidden", 90)
    picture("03 the beat")
    page.tap("#b-play")
    page.wait("beat.playing", 10)
    time.sleep(1)
    assert sounds(), "the song is played, but the phone makes no sound"
    page.tap("#b-play")
    page.tap("#b-yes")
    page.wait("!document.querySelector('#m-clips').hidden")
    picture("04 the clips")

    # One more, where the clips for this video are chosen. The ones from before are there already.
    page.wait("$('t-folder').textContent.startsWith('3 clips ready')")
    add_clips("#f-clips", (3,), "06 one more chosen")
    picture("07 clips added")

    # The words, typed with the phone's keyboard.
    page.js("window.mark = 'still the same page'")
    before = page.js("innerHeight")
    page.tap("#c-hooks")
    until(lambda: page.js("innerHeight") < before * .8, 10, "the keyboard")
    shell("input text 'when%sthe%slast%sbus%snever%scomes'")
    picture("08 the keyboard")
    seen = page.js("(() => { const r = document.activeElement.getBoundingClientRect(); return [r.top, r.bottom, innerHeight] })()")
    assert seen[0] >= 0 and seen[0] < seen[2], f"the field is behind the keyboard: {seen}"
    key("BACK")
    until(lambda: page.js("innerHeight") == before, 10, "the keyboard going away")
    assert "never comes" in page.js("$('c-hooks').value") and APP in on_top()

    # Made while somebody looks. Then the same with the phone asleep in a pocket.
    page.js("go('make')")
    page.js("(() => { const n = $('m-num'); n.value = 1; n.dispatchEvent(new Event('input', { bubbles: true })); n.dispatchEvent(new Event('change', { bubbles: true })) })()")
    page.tap("#go-one")
    began = time.monotonic()
    until(lambda: find("^Allow\\|"), 30, "the question about notifications")
    picture("09 may it tell")
    press("^Allow\\|")
    picture("09 being made")
    shell("cmd statusbar expand-notifications")
    since = time.monotonic()
    try:
        until(lambda: find("Working on it"), 10, "saying that it works")
    except AssertionError:
        print(shell(f"dumpsys notification --noredact | grep -A25 'pkg={APP}' | head -60; logcat -d | grep -E 'NotificationService|NotificationManager' | tail -30"))
        raise
    print(f"the notification was there after {time.monotonic() - since:.0f} s")
    picture("10 the notification")
    shell("cmd statusbar collapse")
    first = ask("GET", "/api/state")["videos"][0]
    phone.finished([first["id"]])
    file = next((phone.home / "Videos").glob("*.mp4"))
    print(f"a video of {ff.probe(file).duration:.0f} s took {time.monotonic() - began:.0f} s on this emulator, from clips in 4K HEVC, H.264, 60 fps and AV1; {file.stat().st_size / 1e6:.1f} MB")
    until(lambda: not find("Working on it"), 20, "the notification going back")

    # The editor, and the film in it with sound.
    page.js(f"go('review/edit/{first['id']}')")
    page.wait("editor.d?.source && $('ed-video').readyState > 1", 90)
    picture("11 the editor")
    assert page.shown("#ed-video").std() > 8, "the film is loaded, but the screen shows nothing"
    page.tap("#tl-play")
    page.wait("$('ed-video').currentTime > 1 && !$('ed-video').paused", 20)
    assert sounds(), "the film plays without sound"
    picture("12 playing")
    page.tap("#tl-play")

    # Turned on its side and back: the same page, nothing lost.
    shell("settings put system user_rotation 1")
    page.wait("innerWidth > innerHeight")
    picture("13 on its side")
    shell("settings put system user_rotation 0")
    page.wait("innerWidth < innerHeight")
    assert page.js("window.mark") == "still the same page"

    # Back: out of the editor, out of the overview, and at the start only out of sight.
    key("BACK")
    page.wait("route().view === 'review' && !route().extra")
    picture("14 the overview")
    page.tap(".vid .play")
    page.wait("playing?.el.currentTime > .5")
    page.tap("[aria-label='Save to my phone']")
    until(lambda: re.search(r"relative_path=Movies/Mr\. Postman/, is_pending=0", shell(
        "content query --uri content://media/external/video/media --projection _display_name:relative_path:is_pending")), 20, "saving to the gallery")
    picture("15 saved")
    key("BACK")
    page.wait("route().view === 'make'")
    page.js("$('menu').showModal()")
    key("BACK")
    page.wait("!$('menu').open")
    for _ in range(4):
        if APP in on_top():
            key("BACK")
    assert APP not in on_top() and pid(), "back at the start should put the app out of sight, and keep it running"
    phone.launch()
    page.there()
    assert page.js("window.mark") == "still the same page"

    # The login at Google, in the phone's browser, and the way back.
    ask("PUT", "/api/keys/youtube", {"client_id": fakes.CLIENT_ID, "client_secret": fakes.CLIENT_SECRET})
    page.js("go('connections')")
    page.wait("S.keys.youtube_client")
    picture("16 connections")
    page.tap("[aria-label='Connect: YouTube']")
    for _ in range(30):  # a browser that was never used has questions of its own first
        if find("Allow it"):
            break
        if find("Use without an account|No thanks"):
            press("Use without an account|No thanks")
        time.sleep(1)
    assert "chrome" in on_top().lower(), on_top()
    picture("17 the login")
    press("Allow it")
    until(lambda: "Screen" in on_top(), 30, "coming back to the app")
    page.wait("S.connections.youtube.ok", 30)
    picture("18 connected")
    assert page.js("window.mark") == "still the same page"

    # While a video is being uploaded, over a slow line, the page follows the finger as always, wherever that is.
    take, line = world.youtube.receive, threading.Event()
    world.youtube.receive = lambda r: (line.wait(180), take(r))[1]
    ask("POST", "/api/approve", {"video_ids": [first["id"]], "platforms": ["youtube"], "when": "now", "previewed": True, "consent": True})
    page.js("refresh().then(() => { C.go(dayKey(new Date())); go('calendar') })")
    page.wait("S.posts.some(p => p.status === 'sending') && $('pn-list').children.length", 60)
    picture("18b being uploaded")
    page.js("""(() => { window.stoodStill = 0; let was = performance.now(); (function look(now) { stoodStill = Math.max(stoodStill, now - was); was = now; requestAnimationFrame(look) })(was) })()""")
    left, top = page.place()
    for _ in range(3):
        page.js("$('pn-list').scrollIntoView({ block: 'center', behavior: 'instant' })")
        before, room, x, y, much = page.js("""(() => { const r = $('pn-list').getBoundingClientRect();
            return [scrollY, document.documentElement.scrollHeight - innerHeight - scrollY, r.x + r.width / 2, r.y + r.height / 2, devicePixelRatio] })()""")
        x, y, way = left + x * much, top + y * much, -450 if room > before else 450
        shell(f"input swipe {x:.0f} {y:.0f} {x:.0f} {y + way:.0f} 300")
        time.sleep(1)
        assert abs(page.js("scrollY") - before) > 40, f"the page stands still at {before}, with {room} to go"
    print(f"while it was being uploaded, the page stood still for {page.js('stoodStill'):.0f} ms at the longest")
    assert page.js("stoodStill") < 1500 and page.js("S.posts.some(p => p.status === 'sending')")
    line.set()
    page.wait("!S.jobs.sending && S.posts.every(p => ['processing', 'posted'].includes(p.status))", 90)
    world.youtube.receive = take

    # In a pocket: the screen off, no cable, and Android saving battery as hard as it can. Made and sent all the same: Next was
    # pressed and the post approved long before the video was finished.
    song = ask("GET", "/api/state")["songs"][0]["id"]
    second = ask("POST", "/api/batches", {"song_id": song, "count": 1, "mode": "folder", "hooks": ["in a pocket"]})["video_ids"][0]
    began = time.monotonic()
    page.js(f"refresh().then(() => go('review/edit/{second}'))")
    page.tap("#ed-go", 60)
    page.wait("route().extra === 'post' && !$('p-still').hidden", 10)
    print(f"Next was pressed and answered after {time.monotonic() - began:.0f} s, with the video", page.js(f"videoOf('{second}').status"))
    picture("18c scheduling while it is being made")
    ask("POST", "/api/approve", {"video_ids": [second], "platforms": ["youtube"], "when": "now", "previewed": True, "consent": True})
    assert next(v for v in ask("GET", "/api/state")["videos"] if v["id"] == second)["status"] in ("queued", "rendering"), "it was finished too soon to prove anything"
    shell("dumpsys battery unplug; input keyevent KEYCODE_SLEEP")
    time.sleep(2)
    print("asleep:", shell("dumpsys deviceidle force-idle; dumpsys deviceidle get deep; dumpsys power | grep -m1 mWakefulness="))
    phone.finished([second])
    print(f"with the screen off it took {time.monotonic() - began:.0f} s;", shell("dumpsys deviceidle get deep"))
    posts = phone.settled()
    assert len(world.youtube.live()) == 2, posts
    assert shell("dumpsys deviceidle get deep") == "IDLE"
    shell("dumpsys deviceidle unforce; dumpsys battery reset; input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard")

    closed_while_uploading(phone, page, world.youtube)

    # Closed by the phone while nobody looks, opened again: it is all there.
    key("HOME")
    shell(f"am kill {APP}; am force-stop {APP}")
    assert not pid()
    phone.launch()
    phone.open_page()
    page.there()
    assert len(ask("GET", "/api/state")["videos"]) == 5 and page.js("S.connections.youtube.ok")
    # Swiped away: then it ends, and the notification goes.
    swipe_away("19 all apps")
    until(lambda: not pid(), 40, "closing")
    time.sleep(6)
    assert not pid(), "Android started it again"
    assert "Traceback" not in (log := adb("shell", f"cat {FILES}/data/postman.log").decode()), log[-3000:]


def sounds():
    """Whether the phone plays something of this app now."""
    uid = re.search(r"uid:(\d+)", shell(f"pm list packages -U {APP}"))[1]
    return until(lambda: re.search(rf"u/pid:{uid}/.*state:started", shell("dumpsys audio | grep AudioPlaybackConfiguration || true")), 10, "a sound")


def test_from_a_song_to_posts(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(Phone, "window", False)
    shell(f"pm grant {APP} android.permission.POST_NOTIFICATIONS")
    test_whole.test_from_a_song_to_posts(world, tmp_path)


class GitHub(fakes.Fake):
    """It has a newer one."""

    def handle(self, r):
        return 200, {"tag_name": "v99.0.0", "assets": [{"name": "Mr-Postman.apk"}]}


def sql(line) -> str:
    return shell(f'sqlite3 {FILES}/data/postman.db "{line}"')


def daily() -> str:
    """What Android knows of the moment once a day."""
    return shell(f"dumpsys jobscheduler {APP} | grep -A25 -E 'JOB #u0a?[0-9/]*/1:? .*{APP}/[a-zA-Z.]*Daily' || true")


def scan(text, folder):
    (folder / "code.txt").write_text(text)
    adb("push", folder / "code.txt", "/data/local/tmp/code.txt")
    shell("chmod 644 /data/local/tmp/code.txt")


def test_the_logins_and_the_moment_once_a_day(world, tmp_path):  # noqa: F811
    phone, page, github = world.program, Page(), GitHub()
    phone.add_address("news:LATEST", github.url + "/latest")
    shell(f"pm grant {APP} android.permission.POST_NOTIFICATIONS")
    code = logins.MARK + json.dumps({
        "zernio": fakes.ZERNIO_KEY, "youtube_client": {"client_id": fakes.CLIENT_ID, "client_secret": fakes.CLIENT_SECRET},
        "youtube_token": {"refresh_token": fakes.REFRESH}, "facebook": {"page_id": "555000111", "name": "Nova Beats", "token": fakes.PAGE_TOKEN},
        "routes": {"youtube": "direct", "facebook": "direct"}, "accounts": {}}, separators=(",", ":"))
    logins.read(code)  # as the Mac would show it
    phone.launch()
    phone.open_page()
    page.there()
    ask = phone.ask
    picture("20 a new phone")

    # Half a code changes nothing, a whole one connects everything.
    def point_at(text, button):
        scan(text, tmp_path)
        page.tap(button)
        page.wait("$('ask').open && $('ask-t').textContent.includes('Use on my phone')")
        page.tap("#ask-yes")

    get = "document.querySelector('#m-song [data-err] .btn')"
    point_at(code[:200], get)
    page.wait("document.querySelector('#m-song .err')?.textContent.includes('not the code')")
    assert not any(ask("GET", "/api/state")["keys"].values())
    point_at(code, get)
    page.wait("route().view === 'connections' && PLATFORMS.every(connected)", 90)
    picture("21 the logins of the Mac")
    page.wait("!document.querySelector('#connections [data-new]').hidden")
    assert page.js("document.querySelector('#connections [data-new] a').href").endswith("/releases/latest/download/Mr-Postman.apk")
    # Other logins only after a question.
    point_at(code.replace(fakes.PAGE_TOKEN, "x" * 60), "document.querySelector('#two .btn')")
    page.wait("$('ask').open && $('ask-t').textContent.includes('Facebook')")
    picture("22 the question")
    page.tap("#ask-no")
    page.wait("!$('ask').open")
    time.sleep(1)
    assert ask("POST", "/api/refresh")["done"] and ask("GET", "/api/state")["connections"]["facebook"]["ok"]
    print(log := adb("shell", f"cat {FILES}/data/postman.log").decode()[-1500:])
    assert not [key for key in (fakes.ZERNIO_KEY, fakes.REFRESH, fakes.PAGE_TOKEN) if key in log + adb("logcat", "-d").decode(errors="replace")]

    # Nothing is planned, so Android has nothing to do. Then a video for in 20 days, which is longer than Zernio keeps it.
    assert not daily()
    clip = tmp_path / "download.mp4"
    ff.run(["-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=1080x1920:r=30", "-t", "8", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", clip])
    sound, _, _, _ = test_beats.track(174., lead=.31, plan=(8, 8, 0, 0))
    song = ask("POST", "/api/songs", files={"file": ("Nova - Night Bus.wav", test_beats.save(tmp_path / "song.wav", sound).read_bytes())})["id"]
    until(lambda: ask("GET", "/api/state")["songs"][0]["status"] == "ready", 120, "listening")
    ask("POST", f"/api/songs/{song}/beat", {"confirm": True})
    ask("POST", "/api/clips", files=[("files", (clip.name, clip.read_bytes()))])
    video = ask("POST", "/api/batches", {"song_id": song, "count": 1, "mode": "folder", "hooks": ["for later"], "seconds": 5})["video_ids"][0]
    phone.finished([video])
    day = time.strftime("%Y-%m-%d", time.localtime(time.time() + 20 * 86400))
    ask("POST", "/api/approve", {"video_ids": [video], "platforms": ["tiktok"], "when": "schedule", "times": {video: f"{day}T18:00"}, "vary": 0,
                                 "tiktok": fakes.TIKTOK, "previewed": True, "consent": True})
    phone.settled()
    assert ask("GET", "/api/state")["posts"][0]["status"] == "scheduled"
    until(daily, 20, "planning the moment once a day")
    print(daily())
    assert "PERIODIC" in daily() and "PERSISTED" in daily() and "open-weekly" not in [a["id"] for a in ask("GET", "/api/state")["alerts"]]

    # Three days later, with the app closed: Android wakes it up, it uploads the video again, and it is gone again. Nobody sees it.
    ask("POST", "/api/quit", {"force": True})
    until(lambda: not pid(), 40, "closing")
    long_ago = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3 * 86400))
    sql(f"UPDATE posts SET uploaded = '{long_ago}'")
    slept, look = "INSERT OR REPLACE INTO settings (key, value) VALUES ('_slept', 'true')", "SELECT value FROM settings WHERE key = '_slept'"
    sql(slept)  # as if the phone had not let it wake up before
    uploads = len(world.zernio.uploads)
    began = time.monotonic()
    print(shell(f"cmd jobscheduler run -f {APP} 1"))
    until(lambda: len(world.zernio.uploads) > uploads, 90, "uploading it again")
    assert APP not in on_top() and f"pkg={APP}" not in shell("dumpsys notification | grep NotificationRecord || true")
    until(lambda: not pid(), 90, "closing by itself")
    print(f"the moment took {time.monotonic() - began:.0f} s")
    assert sql("SELECT uploaded FROM posts") > long_ago and len(world.zernio.live()) == 1
    assert daily(), "and the next day once more"
    time.sleep(6)
    assert not pid(), "Android started it again"
    assert sql(look).strip() == "false", "this time it did"

    # Opened while it is at it: it stays open. Nothing planned any more: then Android forgets about it.
    shell(f"cmd jobscheduler run -f {APP} 1")
    until(pid, 20, "waking up", .05)
    phone.launch()
    phone.open_page()
    page.there()
    time.sleep(15)
    assert pid() and APP in on_top()
    picture("23 opened again")
    # The line about a phone that sleeps leads to the page of this app in its settings. Once it is allowed there, the line goes.
    ask("POST", "/api/quit", {"force": True})
    until(lambda: not pid(), 40, "closing")
    sql(slept)
    phone.launch()
    phone.open_page()
    page.there()
    page.wait("$('alerts').textContent.includes('keeps me asleep')")
    page.tap("document.querySelector('#alerts button.btn')")
    until(lambda: "com.android.settings" in on_top(), 20, "opening the settings")
    picture("24 the settings")
    shell(f"cmd deviceidle whitelist +{APP}")
    key("BACK")
    until(lambda: APP in on_top(), 20, "coming back")
    page.wait("!$('alerts').textContent.includes('keeps me asleep')")
    ask("POST", f"/api/posts/{ask('GET', '/api/state')['posts'][0]['id']}/cancel")
    until(lambda: not daily(), 30, "forgetting the moment once a day")
    github.close()
