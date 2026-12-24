"""Pixabay against a fake server that answers the way the real one is documented to."""

import io
import json
import logging
import os
import random
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image

from postman import clips, pixabay, words
from test_clips import box  # noqa: F401  (a fixture: the person's folders)

KEY = "12345678-secretsecretsecret"


def hit(pid, w=1080, h=1920, user="maker", seconds=12, large=True, size=5_000_000, **more):
    """One search result. `large` is twice the medium size, or missing the way Pixabay does it."""
    def v(name, scale):
        return {"url": f"BASE/video/{pid}_{name}.mp4", "width": int(w * scale), "height": int(h * scale),
                "size": int(size * scale), "thumbnail": f"BASE/video/{pid}_{name}.jpg"}
    none = {"url": "", "width": 0, "height": 0, "size": 0, "thumbnail": ""}
    return {"id": pid, "pageURL": f"https://pixabay.com/videos/id-{pid}/", "type": "film", "tags": "neon, street, city, night",
            "duration": seconds, "user": user, "user_id": 1,
            "videos": {"large": v("large", 2) if large else none, "medium": v("medium", 1),
                       "small": v("small", 2 / 3), "tiny": v("tiny", 0.5)}, **more}


def jpg(w, h):
    out = io.BytesIO()
    Image.new("RGB", (w, h), "#206040").save(out, "JPEG")
    return out.getvalue()


PICTURE = jpg(1280, 720)


@pytest.fixture
def site(box, monkeypatch):  # noqa: F811
    """The fake Pixabay. site.hits[search word] = results; site.answer = (status, type, body) overrides."""
    site = SimpleNamespace(hits={}, answer=None, file_answer=None, searches=[], files=[], agents=set(), slow=0, busy=0, most=0)
    counting = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            site.agents.add(self.headers["User-Agent"])
            if url.path == "/api/videos/":
                asked = {k: v[0] for k, v in parse_qs(url.query).items()}
                site.searches.append(asked)
                with counting:
                    site.busy += 1
                    site.most = max(site.most, site.busy)
                time.sleep(site.slow)
                reply = site.answer or self.search(asked)
                with counting:
                    site.busy -= 1
            else:
                site.files.append(self.path)
                picture = (200, "image/jpeg", PICTURE) if url.path.endswith(".jpg") else None
                reply = site.file_answer or picture or (200, "video/mp4", f"VID 1080x1920 12 {url.path}")
            status, kind, body = reply
            body = body if isinstance(body, bytes) else body.encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            if status in (301, 302):
                self.send_header("Location", f"{site.base}/elsewhere")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def search(self, asked):
            if asked.get("key") != KEY:
                return 400, "text/plain", "[ERROR 400] Invalid or missing API key (https://pixabay.com/api/docs/)."
            if int(asked.get("page", 1)) > 1:
                return 400, "text/plain", '[ERROR 400] "page" is out of valid range.'
            assert len(asked["q"]) <= 100 and 3 <= int(asked["per_page"]) <= 200 and asked["safesearch"] == "true"
            found = site.hits.get(asked["q"], [])
            body = json.dumps({"total": len(found), "totalHits": len(found), "hits": found})
            return 200, "application/json", body.replace("BASE", site.base)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    site.base = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(pixabay, "API_URL", f"{site.base}/api/videos/")
    for pause in ("PAUSE", "RETRY_PAUSE"):
        monkeypatch.setattr(pixabay, pause, 0)
    monkeypatch.setattr(pixabay, "MIN_FREE_DISK", 0)
    monkeypatch.setattr(pixabay, "_paths", lambda: clips._paths())  # the fake folders from `box`
    monkeypatch.setattr(pixabay, "_no_pictures_until", 0)
    pixabay._asked.clear()
    pixabay._previews.clear()
    yield site
    server.shutdown()
    server.server_close()


# --- search ---


def test_search_puts_upright_clips_first_and_picks_the_right_size(box, site):
    def neon(*what, **more):
        return hit(*what, tags="neon, city", **more)

    site.hits["neon"] = [
        neon(1, 1920, 1080),                      # wide, 4K: a crop of the large file stays sharp
        neon(2, 1920, 1080, large=False),         # wide, only 1080p: last resort
        neon(3, 720, 1280, large=False),          # upright but small
        neon(4),                                  # upright, medium is already 1080 x 1920
        neon(5, 1920, 1080, size=40_000_000),     # its 4K file is over 60 MB, so 1080p
        neon(6, seconds=1), neon(7, isAiGenerated=True), {"id": 8}, "rubbish",
    ]
    site.hits["neon vertical"] = [neon(4), neon(9)]
    got = pixabay.search(KEY, "  neon ")
    assert [c["pid"] for c in got] == [4, 9, 3, 1, 2, 5]
    by = {c["pid"]: c for c in got}
    assert by[4]["download_url"].endswith("4_medium.mp4") and by[1]["download_url"].endswith("1_large.mp4")
    assert by[5]["download_url"].endswith("5_medium.mp4") and by[3]["width"] == 720
    assert set(by[4]) == {"pid", "page_url", "user", "duration", "width", "height", "download_url", "size",
                          "preview_url", "tags", "fit"}
    assert site.agents == {"MrPostman/1.0"}


def test_search_leaves_out_what_does_not_show_it(box, site):
    """Somebody asked for anger and head banging, and got flowers."""
    site.hits["angry man"] = [hit(1, tags="flower, nature, bloom"), hit(2, tags="man, park, walking"),
                              hit(3, 720, 1280, large=False, tags="angry, man, shouting"), hit(4, tags="fist, wall"),
                              hit(9, tags="man, hiking, mountains")]
    site.hits["angry man vertical"] = [hit(5, tags="vertical, abstract"), hit(6, tags="man, vertical"),
                                       hit(7, tags="anger, angry, men, man, vertical")]
    assert [c["pid"] for c in pixabay.search(KEY, "angry man")] == [7, 3, 2, 4]
    # Somebody who asks for flowers gets them.
    site.hits["rose garden"] = [hit(8, tags="flower, nature, bloom")]
    assert [c["pid"] for c in pixabay.search(KEY, "rose garden")] == [8]


def test_small_words_and_endings_do_not_count(box, site):
    site.hits["car driving in the rain"] = [hit(1, tags="cars, drive, sunset"), hit(2, tags="car, driver, rainy, rain"),
                                            hit(3, tags="in, the, office")]
    assert [(c["pid"], c["fit"]) for c in pixabay.search(KEY, "car driving in the rain")] == [
        (2, pixabay.ALL), (3, pixabay.NOT)]  # the first one is a sunset, and nobody asked for that
    site.hits["drummer"] = [hit(4, tags="drums"), hit(5, tags="stage, music")]
    assert [c["fit"] for c in pixabay.search(KEY, "drummer")] == [pixabay.ALL, pixabay.NOT]


def test_search_is_cached_for_a_day(box, site, monkeypatch):
    site.hits["neon"] = [hit(1)]
    first = pixabay.search(KEY, "neon")
    assert pixabay.search(KEY, "neon") == first and len(site.searches) == 2
    saved = list((box.cache / "pixabay").iterdir())
    assert saved and not any(KEY in f.read_text() for f in saved)
    now = time.time()
    monkeypatch.setattr(pixabay.time, "time", lambda: now + 25 * 3600)
    pixabay.search(KEY, "neon")
    assert len(site.searches) == 4


def test_search_past_the_last_page_and_long_words(box, site):
    assert pixabay.search(KEY, "neon", page=9) == []
    pixabay.search(KEY, "city lights " * 20)
    assert site.searches[-1]["q"].endswith(" vertical")


# --- what goes wrong ---

CHALLENGE = (403, "text/html; charset=UTF-8", "<!DOCTYPE html><title>Just a moment...</title>")


@pytest.mark.parametrize("answer,kind,words", [
    ((400, "text/plain", "[ERROR 400] Invalid or missing API key (https://pixabay.com/api/docs/)."), "key", "did not accept"),
    (CHALLENGE, "blocked", "Pixabay blocked"),
    ((200, "text/html", "<html>Just a moment...</html>"), "blocked", "own clips"),
    ((429, "text/plain", "API rate limit exceeded"), "busy", "Wait a minute"),
    ((503, "text/plain", "down"), "other", "having problems"),
    ((302, "text/plain", ""), "other", "302"),
    ((200, "application/json", "[]"), "other", "having problems"),
])
def test_errors_are_plain_and_never_show_the_key(box, site, caplog, answer, kind, words):
    caplog.set_level(logging.DEBUG)
    site.answer = answer
    with pytest.raises(pixabay.PixabayError, match=words) as e:
        pixabay.search(KEY, "neon")
    assert e.value.kind == kind
    ok, message = pixabay.check(KEY)
    assert not ok and words in message
    shown = "".join(traceback.format_exception(e.value)) + caplog.text + message
    assert KEY not in shown and e.value.__context__ is None and e.value.__cause__ is None


def test_offline(box, site, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(pixabay, "API_URL", "http://127.0.0.1:1/api/videos/")
    with pytest.raises(pixabay.PixabayError, match="internet") as e:
        pixabay.search(KEY, "neon")
    assert KEY not in "".join(traceback.format_exception(e.value)) + caplog.text and e.value.__context__ is None


def test_the_key_is_not_logged_when_all_is_well(box, site, caplog):
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, "httpx")  # puts the old level back afterwards, which other tests count on
    assert pixabay.check(KEY)[0]
    assert KEY not in caplog.text


def test_check(box, site):
    assert pixabay.check(f"  {KEY}\n") == (True, "Pixabay is connected.")
    assert pixabay.check(f"https://pixabay.com/api/?key={KEY}&q=x")[0]
    assert pixabay.check("wrong") == (False, pixabay.BAD_KEY)
    n = len(site.searches)
    assert pixabay.check("") == (False, pixabay.NO_KEY) and len(site.searches) == n


# --- which ones ---


def shelf(site, *terms, n=12, start=100, tags=None):
    """Pixabay has n clips for each of these words."""
    for k, term in enumerate(terms, 1):
        site.hits[term] = [hit(start * k + i, tags=tags or term.replace(" ", ", "), user=f"{term}{i}") for i in range(n)]


def test_the_wish_that_came_back_with_flowers(box, site):
    """Everything they have for these four is on the shelf, and for the words themselves only what they send then."""
    for word in ("anger", "hardcore", "heavy", "head banging"):
        site.hits[word] = [hit(hash(word) % 1000 + 9000 + i, tags="flower, nature, sky") for i in range(9)]
    asked = words.wishes("anger, hardcore, heavy, head banging")
    terms = words.in_turns(asked.values())
    shelf(site, *terms)
    found = pixabay.find(KEY, "anger, hardcore, heavy, head banging")
    assert len(found.clips) == pixabay.PICKS and found.note() is None
    assert found.wishes == ["anger", "hardcore", "heavy", "head banging"]
    # Every wish in its turn, and none of them only one thing.
    for n, terms in enumerate(asked.values()):
        mine = [c["term"] for c in found.clips[n::4]]
        assert set(mine) <= set(terms) and len(set(mine)) >= 2, (n, mine)
    assert not [c for c in found.clips if "flower" in c["tags"]]


def test_what_is_shown_is_what_is_used(box, site):
    shelf(site, "neon", "fire")
    shown = [c["pid"] for c in pixabay.find(KEY, "neon, fire").clips]
    assert shown[:4] == [100, 200, 101, 201] and len(shown) == 24
    asked = len(site.searches)
    used = lambda got: [pixabay.number(c["path"]) for c in got]
    assert used(pixabay.fetch(KEY, "neon, fire", 10)) == shown[:10]
    assert len(site.searches) == asked  # from the cache
    # Left out: the next one takes its place, also when the clip is on the disk already.
    skip = [100, 201]
    without = [c["pid"] for c in pixabay.find(KEY, "neon, fire", skip=skip).clips]
    assert without[:4] == [101, 200, 102, 202] and not {*skip} & {*without}
    assert used(pixabay.fetch(KEY, "neon, fire", 10, skip=skip)) == without[:10]
    # What was in a video comes after what was not.
    later = [c["pid"] for c in pixabay.find(KEY, "neon, fire", used=shown[:10]).clips]
    assert later == shown[10:] + shown[:10]
    # Unless it is on the screen just now. Then it is those, in that order.
    assert used(pixabay.fetch(KEY, "neon, fire", 6, first=shown, used=shown[:10])) == shown[:6]
    # A new version of a video gets others.
    assert used(pixabay.fetch(KEY, "neon, fire", 6, shuffle=random.Random(3))) != shown[:6]


def test_what_was_not_on_the_screen_does_not_slip_in(box, site):
    """Somebody leaves out 30 of the 36 pictures: the videos get the other six, not eight that nobody has seen."""
    shelf(site, "neon", "fire", n=30)
    used = lambda got: [pixabay.number(c["path"]) for c in got]
    left = [c["pid"] for c in pixabay.find(KEY, "neon, fire").clips][30:]
    skip = [c["pid"] for c in pixabay.find(KEY, "neon, fire").clips][:30]
    assert used(pixabay.fetch(KEY, "neon, fire", 14, skip=skip, first=left)) == left
    assert pixabay.note() is None  # Pixabay has more, so it is not to blame
    assert set(used(pixabay.fetch(KEY, "neon, fire", 14, skip=skip, first=left, shuffle=random.Random(3)))) == set(left)
    # None of them can be had any more, months later: then others are better than no video.
    assert len(used(pixabay.fetch(KEY, "neon, fire", 14, skip=skip, first=[1, 2]))) == 14


def test_a_wish_that_is_not_there_is_named(box, site):
    shelf(site, "neon")
    site.hits["kickflip"] = [hit(1, tags="city, people"), hit(2, tags="flower, nature")]
    found = pixabay.find(KEY, "neon, kickflip, blorp")
    assert {c["term"] for c in found.clips} == {"neon"} and found.nothing == ["kickflip", "blorp"]
    assert found.note() == "Nothing found for “kickflip” and “blorp”. Try other words."
    assert pixabay.find(KEY, "neon, blorp").note() == "Nothing found for “blorp”. Try another word."
    pixabay.fetch(KEY, "neon, blorp", 4)
    assert pixabay.note() == "Nothing found for “blorp”. Try another word."
    everything = [c["pid"] for c in found.clips]
    assert pixabay.find(KEY, "neon", skip=everything).note() == "You left out everything I found. Try other words."
    many = [f"light {n}" for n in range(20)]
    shelf(site, *many, n=1)
    assert pixabay.find(KEY, ", ".join(many)).note() == "That is a lot to look for. I only use the first 12."


def test_what_fits_comes_before_what_nearly_fits(box, site):
    site.hits["boxing ring"] = [hit(1, tags="ring, wedding"), hit(2, tags="boxing, ring"), hit(3, tags="gym, people"),
                                hit(4, 1920, 1080, large=False, tags="boxer, ring")]
    assert [c["pid"] for c in pixabay.find(KEY, "boxing ring").clips] == [2, 4, 1, 3]


def test_nothing_typed_is_a_mix_without_nature(box, site):
    shelf(site, *(t for terms in words.STOCK_TERMS.values() for t in terms))
    found = pixabay.find(KEY, "  ")
    assert found.wishes == [] and len(found.clips) == pixabay.PICKS and found.note() is None
    moods = [next(m for m, terms in words.STOCK_TERMS.items() if c["term"] in terms) for c in found.clips]
    assert tuple(moods[:6]) == words.MIX and "nature" not in moods


def test_searches_go_side_by_side(box, site):
    shelf(site, "a1", "b2", "c3", "d4", "e5", "f6")
    site.slow = .15
    assert len(pixabay.find(KEY, "a1, b2, c3, d4, e5, f6").clips) == 36
    assert 2 <= site.most <= pixabay.AT_ONCE and len(site.searches) == 12
    # Two at once, for the same: nobody asks twice.
    site.searches.clear()
    several = [threading.Thread(target=pixabay.find, args=(KEY, "g7, h8")) for _ in range(3)]
    [t.start() for t in several], [t.join() for t in several]
    assert sorted(s["q"] for s in site.searches) == ["g7", "g7 vertical", "h8", "h8 vertical"]


def test_never_more_searches_than_they_allow(box, site, monkeypatch):
    monkeypatch.setattr(pixabay, "A_MINUTE", 4)
    shelf(site, "neon", "fire", "rain")
    found = pixabay.find(KEY, "neon, fire, rain")
    assert len(site.searches) == 4 and found.trouble.kind == "busy" and "Wait a minute" in found.note()
    assert found.clips and not found.nothing  # nobody looked for all of them, so nothing is said to be missing
    # Also when the others fill the whole screen: one wish without a clip has to have a reason.
    monkeypatch.setattr(pixabay, "PICKS", 5)
    assert len(pixabay.find(KEY, "neon, fire, rain").clips) == 5 and "Wait a minute" in pixabay.find(KEY, "neon, fire, rain").note()
    # A batch waits until there is room, and can be stopped while it does.
    waits = []

    def told(*_):
        waits.append(1)
        if len(waits) > 6:
            with pixabay._asking:
                pixabay._asked.clear()
    monkeypatch.setattr(pixabay.time, "sleep", lambda s: None)
    assert len(pixabay.fetch(KEY, "neon, fire, rain", 5, told)) == 5 and len(site.searches) == 6 and pixabay.note() is None
    monkeypatch.setattr(pixabay, "A_MINUTE", 0)

    class Stop(BaseException):
        pass

    def stop(*_):
        raise Stop
    with pytest.raises(Stop):
        pixabay.fetch(KEY, "something new", 3, stop)


def test_a_question_nobody_waits_for_stops(box, site):
    class Old(BaseException):
        pass

    def go_on():
        if len(site.searches) >= 2:
            raise Old
    shelf(site, "neon", "fire", "rain", "smoke")
    site.slow = .05
    with pytest.raises(Old):
        pixabay.find(KEY, "neon, fire, rain, smoke", go_on=go_on)
    assert len(site.searches) < 8


def test_when_pixabay_is_away_there_are_the_clips_from_before(box, site):
    shelf(site, "neon", n=3)
    pixabay.fetch(KEY, "neon", 3)
    for old in (box.cache / "pixabay").iterdir():
        old.unlink()
    site.answer = (503, "text/plain", "down")
    found = pixabay.find(KEY, "neon", skip=[101])
    assert [c["pid"] for c in found.clips] == [100, 102] and "having problems" in found.note()
    assert set(found.clips[0]) >= {"pid", "term", "duration", "user", "page_url"} and found.clips[0]["user"] == "neon0"
    assert pixabay.picture(100).exists()  # its own, for theirs can't be had
    assert [pixabay.number(c["path"]) for c in pixabay.fetch(KEY, "neon", 3, skip=[101])] == [100, 102]
    with pytest.raises(pixabay.PixabayError) as e:
        pixabay.find("", "neon")
    assert e.value.kind == "key"


# --- their small pictures ---


def test_the_small_picture_is_fetched_once(box, site):
    shelf(site, "neon", n=2)
    pixabay.find(KEY, "neon")
    several = [threading.Thread(target=pixabay.picture, args=(100,)) for _ in range(4)]
    [t.start() for t in several], [t.join() for t in several]
    picture = pixabay.picture(100)
    assert site.files == ["/video/100_small.jpg"] and picture.parent == box.cache / "stock"
    with Image.open(picture) as seen:
        assert seen.format == "JPEG" and seen.height == 480
    pixabay._previews.clear()  # the program was closed
    assert pixabay.picture(100) == picture and pixabay.picture(101) is None and len(site.files) == 1


def test_only_pictures_from_pixabay_itself(box, site, monkeypatch):
    monkeypatch.setattr(pixabay, "API_URL", "https://pixabay.com/api/videos/")
    for good in ("https://cdn.pixabay.com/video/1_small.jpg", "https://pixabay.com/a.jpg"):
        assert pixabay._is_theirs(good)
    for bad in ("http://cdn.pixabay.com/a.jpg", "https://pixabay.com.evil.example/a.jpg", "https://notpixabay.com/a.jpg",
                "file:///etc/passwd", "/etc/passwd", "//127.0.0.1/a.jpg", "https://127.0.0.1/a.jpg", ""):
        assert not pixabay._is_theirs(bad)
        pixabay._previews[5] = bad
        assert pixabay.picture(5) is None
    assert site.files == []


def test_pictures_that_do_not_come(box, site, monkeypatch):
    shelf(site, "neon", n=6)
    pixabay.find(KEY, "neon")
    for answer in ((404, "text/plain", "gone"), (200, "text/html", "<html>are you human"), (200, "image/jpeg", PICTURE[:99])):
        site.file_answer = answer
        assert pixabay.picture(100) is None
    monkeypatch.setattr(pixabay, "PICTURE_BYTES", 100)
    site.file_answer = None
    assert pixabay.picture(100) is None and list((box.cache / "stock").glob("*")) == []
    monkeypatch.setattr(pixabay, "PICTURE_BYTES", 1 << 20)
    assert pixabay.picture(100).exists()
    # No answer at all: the others are not tried one after the other, or the page would wait for each of them.
    pixabay._previews[101] = "http://127.0.0.1:1/a.jpg"
    n = len(site.files)
    assert pixabay.picture(101) is None and pixabay.picture(102) is None and len(site.files) == n
    monkeypatch.setattr(pixabay, "_no_pictures_until", 0)
    assert pixabay.picture(102).exists()


def test_only_so_many_pictures_are_kept(box, site, monkeypatch):
    monkeypatch.setattr(pixabay, "PICTURES", 3)
    shelf(site, "neon", n=5)
    pixabay.find(KEY, "neon")
    for n in range(5):
        old = pixabay.picture(100 + n)
        os.utime(old, (n, n))
    assert sorted(f.name for f in (box.cache / "stock").iterdir()) == ["102.jpg", "103.jpg", "104.jpg"]


# --- fetch ---


def test_fetch_downloads_only_what_is_used_and_reuses_it(box, site):
    site.hits["neon"] = [hit(i, user=f"m{i}") for i in range(1, 9)]
    site.hits["rain"] = [hit(i, user=f"m{i}", tags="rain") for i in range(11, 19)]
    steps = []
    got = pixabay.fetch(KEY, "neon, rain", 4, lambda *a: steps.append(a))
    assert [c["name"] for c in got] == ["pixabay-1.mp4", "pixabay-11.mp4", "pixabay-2.mp4", "pixabay-12.mp4"]
    assert list(dict.fromkeys(steps)) == [(0, 4), (1, 4), (2, 4), (3, 4), (4, 4)] and pixabay.note() is None
    assert len(site.files) == 4 and not any("key" in f for f in site.files)
    assert {c["source"] for c in got} == {"pixabay"} and {c["id"] for c in got} == {c["id"] for c in clips.scan()}

    credit = json.loads((box.clips / "Pixabay" / "credit.json").read_text())
    assert credit["1"]["maker"] == "m1" and credit["1"]["page"] == "https://pixabay.com/videos/id-1/"
    assert credit["1"]["terms"] == ["neon"] and "License" in credit["1"]["licence"]

    assert [c["id"] for c in pixabay.fetch(KEY, "neon, rain", 5)][:4] == [c["id"] for c in got]
    assert len(site.files) == 5
    assert [c["name"] for c in clips.choose("stock", [], {}, {"stock_term": "rain"})].count("pixabay-11.mp4") == 1
    assert {c["name"][8:10] for c in clips.choose("stock", [], {}, {"stock_term": "rain"})} == {"11", "12"}


def test_with_no_words_the_clips_of_other_searches_stay_out(box, site):
    """A video made with an empty box got the cats of an earlier batch as soon as it was made longer in the editor."""
    site.hits["cat"] = [hit(i, tags="cat") for i in range(1, 5)]
    first = words.terms_for("")[0]
    site.hits[first] = [hit(i, tags=first.replace(" ", ", ")) for i in range(11, 15)]
    pixabay.fetch(KEY, "cat", 4)
    mix = pixabay.fetch(KEY, "", 4)
    assert {c["name"] for c in clips.choose("stock", [], {}, {"stock_term": ""})} == {c["name"] for c in mix}
    assert len(clips.choose("stock")) == 8


def test_fetch_spreads_over_makers_and_stops_searching_when_it_has_plenty(box, site):
    anger, more = words.wishes("anger, heavy").values()
    for n, term in enumerate(dict.fromkeys([*anger, *more])):
        site.hits[term] = [hit(1000 * n + i, user="busy", tags=term) for i in range(1, 60)]
    site.hits[anger[0]].append(hit(7, user="other", tags=anger[0]))
    got = pixabay.fetch(KEY, "anger, heavy", 5)
    assert [c["name"] for c in got][3] == "pixabay-7.mp4"
    asked = {s["q"] for s in site.searches}
    assert len(asked) == 2 * pixabay.ROUND and pixabay.ROUND < len({*anger, *more})  # each also with "vertical"


def test_fetch_skips_files_that_do_not_arrive(box, site):
    site.hits["neon"] = [hit(1), hit(2)]
    site.file_answer = (404, "text/plain", "gone")
    with pytest.raises(pixabay.PixabayError, match="having problems"):
        pixabay.fetch(KEY, "neon", 2)
    site.file_answer = (200, "video/mp4", "not a video at all")
    with pytest.raises(pixabay.PixabayError):
        pixabay.fetch(KEY, "neon", 2)
    assert [p.name for p in (box.clips / "Pixabay").iterdir()] == []


def test_fetch_stops_a_file_that_is_too_big(box, site, monkeypatch):
    monkeypatch.setattr(pixabay, "MAX_BYTES", 1000)
    site.hits["neon"] = [hit(1, size=100)]
    site.file_answer = (200, "video/mp4", "VID 1080x1920 9 " + "x" * 5000)
    with pytest.raises(pixabay.PixabayError, match="too big"):
        pixabay.fetch(KEY, "neon", 1)
    assert list((box.clips / "Pixabay").iterdir()) == []


def test_fetch_says_when_there_is_little_or_nothing(box, site):
    with pytest.raises(pixabay.PixabayError, match="Nothing found for “qwertyuiop”. Try another word") as e:
        pixabay.fetch(KEY, "qwertyuiop", 3)
    assert e.value.kind == "none"
    site.hits["neon"] = [hit(1)]
    assert len(pixabay.fetch(KEY, "neon", 3)) == 1
    assert pixabay.note() == "Pixabay only had 1 usable clip for that search."


def test_fetch_falls_back_to_saved_clips_when_blocked(box, site):
    site.hits["neon"] = [hit(1), hit(2)]
    pixabay.fetch(KEY, "neon", 2)
    for old in (box.cache / "pixabay").iterdir():
        old.unlink()
    site.answer = CHALLENGE
    assert len(pixabay.fetch(KEY, "neon", 3)) == 2 and "blocked" in pixabay.note()
    with pytest.raises(pixabay.PixabayError, match="blocked"):
        pixabay.fetch(KEY, "rain", 3)
    site.answer = None
    with pytest.raises(pixabay.PixabayError, match="did not accept"):
        pixabay.fetch("wrong", "neon", 2)


def test_fetch_stops_on_a_full_disk_and_when_told_to(box, site, monkeypatch):
    site.hits["neon"] = [hit(1), hit(2)]

    class Stop(BaseException):
        pass

    def stop(done, _):
        if done:
            raise Stop
    with pytest.raises(Stop):
        pixabay.fetch(KEY, "neon", 2, stop)
    assert Path(box.clips / "Pixabay" / "pixabay-1.mp4").exists()
    monkeypatch.setattr(pixabay, "MIN_FREE_DISK", 1 << 62)
    site.hits["laser"] = [hit(5, tags="laser")]
    with pytest.raises(pixabay.PixabayError, match="out of space"):
        pixabay.fetch(KEY, "laser", 1)
