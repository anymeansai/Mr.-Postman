"""Pixabay against a fake server that answers the way the real one is documented to."""

import json
import logging
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from postman import clips, pixabay
from test_clips import box  # noqa: F401  (a fixture: the person's folders)

KEY = "12345678-secretsecretsecret"


def hit(pid, w=1080, h=1920, user="maker", seconds=12, large=True, size=5_000_000, **more):
    """One search result. `large` is twice the medium size, or missing the way Pixabay does it."""
    def v(name, scale):
        return {"url": f"BASE/video/{pid}_{name}.mp4", "width": int(w * scale), "height": int(h * scale),
                "size": int(size * scale), "thumbnail": f"BASE/video/{pid}_{name}.jpg"}
    none = {"url": "", "width": 0, "height": 0, "size": 0, "thumbnail": ""}
    return {"id": pid, "pageURL": f"https://pixabay.com/videos/id-{pid}/", "type": "film", "tags": "city, night",
            "duration": seconds, "user": user, "user_id": 1,
            "videos": {"large": v("large", 2) if large else none, "medium": v("medium", 1),
                       "small": v("small", 2 / 3), "tiny": v("tiny", 0.5)}, **more}


@pytest.fixture
def site(box, monkeypatch):  # noqa: F811
    """The fake Pixabay. site.hits[search word] = results; site.answer = (status, type, body) overrides."""
    site = SimpleNamespace(hits={}, answer=None, file_answer=None, searches=[], files=[], agents=set())

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            site.agents.add(self.headers["User-Agent"])
            if url.path == "/api/videos/":
                asked = {k: v[0] for k, v in parse_qs(url.query).items()}
                site.searches.append(asked)
                reply = site.answer or self.search(asked)
            else:
                site.files.append(self.path)
                reply = site.file_answer or (200, "video/mp4", f"VID 1080x1920 12 {url.path}")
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
                              hit(3, 720, 1280, large=False, tags="angry, man, shouting"), hit(4, tags="fist, wall")]
    site.hits["angry man vertical"] = [hit(5, tags="vertical, abstract"), hit(6, tags="man, vertical"),
                                       hit(7, tags="anger, angry, men, man, vertical")]
    assert [c["pid"] for c in pixabay.search(KEY, "angry man")] == [7, 3, 2, 4]
    # Somebody who asks for flowers gets them.
    site.hits["rose garden"] = [hit(8, tags="flower, nature, bloom")]
    assert [c["pid"] for c in pixabay.search(KEY, "rose garden")] == [8]


def test_fetch_gives_every_wish_its_turn(box, site):
    for n, word in enumerate(("anger", "fire", "boxing", "smoke")):
        site.hits[word] = [hit(100 * n + i, tags=word, user=f"{word}{i}") for i in range(1, 40)]
    got = pixabay.fetch(KEY, ["anger", "fire", "boxing", "smoke"], 8, least=4)
    assert sorted(int(c["name"].split("-")[1].split(".")[0]) // 100 for c in got) == [0, 0, 1, 1, 2, 2, 3, 3]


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


# --- fetch ---


def test_fetch_downloads_only_what_is_used_and_reuses_it(box, site):
    site.hits["neon"] = [hit(i, user=f"m{i}") for i in range(1, 9)]
    site.hits["rain"] = [hit(i, user=f"m{i}") for i in range(11, 19)]
    steps = []
    got = pixabay.fetch(KEY, ["neon", "rain"], 4, lambda *a: steps.append(a))
    assert [c["name"] for c in got] == ["pixabay-1.mp4", "pixabay-11.mp4", "pixabay-2.mp4", "pixabay-12.mp4"]
    assert steps == [(0, 4), (1, 4), (2, 4), (3, 4), (4, 4)] and pixabay.note() is None
    assert len(site.files) == 4 and not any("key" in f for f in site.files)
    assert {c["source"] for c in got} == {"pixabay"} and {c["id"] for c in got} == {c["id"] for c in clips.scan()}

    credit = json.loads((box.clips / "Pixabay" / "credit.json").read_text())
    assert credit["1"]["maker"] == "m1" and credit["1"]["page"] == "https://pixabay.com/videos/id-1/"
    assert credit["1"]["terms"] == ["neon"] and "License" in credit["1"]["licence"]

    assert [c["id"] for c in pixabay.fetch(KEY, ["neon", "rain"], 5)][:4] == [c["id"] for c in got]
    assert len(site.files) == 5
    assert [c["name"] for c in clips.choose("stock", [], {}, {"stock_term": "rain"})].count("pixabay-11.mp4") == 1
    assert {c["name"][8:10] for c in clips.choose("stock", [], {}, {"stock_term": "rain"})} == {"11", "12"}


def test_fetch_spreads_over_makers_and_stops_searching_when_it_has_plenty(box, site):
    site.hits["w0"] = [hit(i, user="busy") for i in range(1, 60)] + [hit(100, user="other")]
    got = pixabay.fetch(KEY, [f"w{i}" for i in range(30)], 5)
    assert [c["name"] for c in got][3] == "pixabay-100.mp4"
    assert len({s["q"] for s in site.searches}) == 6  # three words, each also with "vertical"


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
    with pytest.raises(pixabay.PixabayError, match="Try another search word") as e:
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
    site.hits["night"] = [hit(5)]
    with pytest.raises(pixabay.PixabayError, match="out of space"):
        pixabay.fetch(KEY, "night", 1)
