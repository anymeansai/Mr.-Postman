"""The words: only what the person typed and the name of the song. Nothing is made up."""

import re

from postman import words

SONG = {"artist": "Some Artist", "title": "Night Signal", "link": "open.spotify.com/track/abc",
        "hashtags": ["neurofunk", "#Some Label", "174", "", "NeuroFunk"]}


def test_only_the_persons_own_lines():
    assert words.lines(3) == words.lines(3, ["", "  "]) == ["", "", ""]
    assert words.lines(5, ["one", " two  words ", "one"]) == ["one", "two words", "one", "two words", "one"]
    assert words.lines(1, ["one", "two"]) == ["one"] and words.lines(0, ["one"]) == []


def test_every_word_of_a_post_is_known():
    """The complaint was "it sounds so AI": so not one word may be there that is not the song's or typed."""
    known = set("some artist night signal neurofunk somelabel turn this up https open spotify com track abc".split())
    for platform in ("instagram", "tiktok", "youtube", "facebook"):
        for line in ("", "turn this up"):
            made = words.caption(platform, SONG, line)
            assert set(re.findall(r"[a-z]+", (made["title"] + " " + made["caption"]).lower())) <= known


def test_the_caption_is_the_same_everywhere_and_facebook_gets_the_link():
    texts = {p: words.caption(p, SONG, "turn this up")["caption"] for p in ("instagram", "tiktok", "youtube", "facebook")}
    assert texts["instagram"] == texts["tiktok"] == texts["youtube"] == "Some Artist - Night Signal\n\n#neurofunk #SomeLabel"
    assert texts["facebook"] == "Some Artist - Night Signal\n\nhttps://open.spotify.com/track/abc\n\n#neurofunk #SomeLabel"
    assert "http" not in words.caption("facebook", {**SONG, "link": ""})["caption"]
    assert "://" not in words.caption("facebook", {**SONG, "link": "soon"})["caption"]


def test_hashtags():
    assert words.hashtags({}) == words.hashtags({"hashtags": ["174", "#"]}) == ["drumandbass", "dnb"]
    assert words.hashtags({"hashtags": [f"tag{c}" for c in "abcdefgh"]}) == ["taga", "tagb", "tagc", "tagd", "tage"]


def test_youtube_titles():
    def title(line="", **song):
        return words.caption("youtube", {**SONG, **song}, line)["title"]
    assert title() == "Some Artist - Night Signal" and words.caption("tiktok", SONG)["title"] == ""
    assert title("turn this up") == "turn this up | Some Artist - Night Signal"
    assert title("this is some artist - night signal") == "this is some artist - night signal"  # not twice
    assert title(artist="") == "Night Signal" and title("hi", artist="", title="") == "hi"
    odd = words.caption("youtube", {"artist": "A<b>", "title": "{title} \U0001f525" * 30}, "<3 this?")
    assert not set("<>") & set(odd["title"] + odd["caption"])
    for made in (odd["title"], title("x" * 150), title("word " * 40), title("hi", title="Long name " * 20)):
        assert 0 < len(made.encode("utf-16-le")) // 2 <= 100
    assert title("word " * 40).endswith("\u2026 | Some Artist - Night Signal")


def test_a_line_that_needs_a_drop():
    assert words.needs_drop("Wait for it...") and words.needs_drop("wait for the drop") and words.needs_drop("drop coming")
    assert not words.needs_drop("") and not words.needs_drop("drop out") and not words.needs_drop("wait for me")


def test_terms_for():
    assert words.terms_for("Rave") == words.STOCK_TERMS["rave"]
    assert words.terms_for("  drifting   car ") == ["drifting car"]
    assert len(words.terms_for("")) >= 3
    assert all(0 < len(t) <= 91 for terms in words.STOCK_TERMS.values() for t in terms)
