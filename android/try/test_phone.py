"""The app on an emulator. First by hand: real touches, the phone's own windows for files, a real browser for the login. Then
the whole scenario of tests/test_whole.py, against the app instead of the program on this computer. run.sh starts this."""
import re
import time

import pytest
import test_beats
import test_publish as fakes
import test_whole
from phone import APP, AT_HOME, FILES, Google, Page, Phone, adb, find, key, on_top, picture, pid, press, shell, until
from test_whole import pixabay, world  # noqa: F401  the pretended services

from postman import ff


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

    # Several clips at once.
    page.tap("document.querySelector('#f-clips').closest('label')")
    until(lambda: APP not in on_top(), 30, "the window for films")
    time.sleep(3)
    picture("05 choosing clips")
    for n in range(4):
        press("(Video|Media) taken|\\.mp4", which=n)
    picture("06 four chosen")
    press("^(Add|Done|Select|Open)( \\(4\\))?\\|")
    until(lambda: len(ask("GET", "/api/clips")) == 4, 90, "adding the clips")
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

    # In a pocket: the screen off, no cable, and Android saving battery as hard as it can. Made and sent all the same.
    song = ask("GET", "/api/state")["songs"][0]["id"]
    shell("dumpsys battery unplug; input keyevent KEYCODE_SLEEP")
    time.sleep(2)
    second = ask("POST", "/api/batches", {"song_id": song, "count": 1, "mode": "folder", "hooks": ["in a pocket"]})["video_ids"][0]
    began = time.monotonic()
    print("asleep:", shell("dumpsys deviceidle force-idle; dumpsys deviceidle get deep; dumpsys power | grep -m1 mWakefulness="))
    phone.finished([second])
    print(f"with the screen off it took {time.monotonic() - began:.0f} s;", shell("dumpsys deviceidle get deep"))
    ask("POST", "/api/approve", {"video_ids": [second], "platforms": ["youtube"], "when": "now", "previewed": True, "consent": True})
    posts = phone.settled()
    assert len(world.youtube.live()) == 1, posts
    assert shell("dumpsys deviceidle get deep") == "IDLE"
    shell("dumpsys deviceidle unforce; dumpsys battery reset; input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard")

    # Closed by the phone while nobody looks, opened again: it is all there.
    key("HOME")
    shell(f"am kill {APP}; am force-stop {APP}")
    assert not pid()
    phone.launch()
    phone.open_page()
    page.there()
    assert len(ask("GET", "/api/state")["videos"]) == 2 and page.js("S.connections.youtube.ok")
    # Swiped away: then it ends, and the notification goes.
    key("APP_SWITCH")
    time.sleep(2)
    picture("19 all apps")
    for n in range(8):  # a hint of the phone's own may lie in the way of the first, and a slow emulator misses a quick finger
        if not pid():
            break
        if n and not n % 3:  # what a person does when that list does not listen: leave it and open it again
            key("HOME")
            key("APP_SWITCH")
        if card := find("Mr. Postman.*snapshot"):
            shell(f"input swipe {card[0][1]} {card[0][2] + 200} {card[0][1]} 60 {150 + 70 * n}")
        time.sleep(3)
        print(f"swipe {n + 1}: the app was {'' if card else 'not '}in the list; {'still running' if pid() else 'closed'}")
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
