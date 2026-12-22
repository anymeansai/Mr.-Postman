"""Hooks, captions and titles: true, short, not selling anything, and not all alike."""

import re

import pytest

from postman import words

SONG = {"artist": "Some Artist", "title": "Night Signal", "link": "open.spotify.com/track/abc",
        "hashtags": ["neurofunk", "#Some Label", "174", ""]}
SELLING = re.compile(r"stream(ing)? now|out now|link in bio|comment|follow|subscribe|pre-?save|download|"
                     r"available|buy|new (single|release|music)|tag (a|your)|share this|like and", re.I)


def test_hooks_follow_the_house_rules():
    every = words.HOOKS + words.DROP_HOOKS
    assert len(words.HOOKS) >= 70
    assert len({h.lower() for h in every}) == len(every)
    assert max(map(len, every)) <= 70
    assert sum(len(h) < 45 for h in words.HOOKS) > len(words.HOOKS) * 0.8
    for hook in every:
        assert not SELLING.search(hook), hook
        assert not re.search(r"\d", hook), hook
        assert hook.isascii() and hook == hook.strip(), hook
    # The drop is only promised where the caller can know there is one.
    assert not [h for h in words.HOOKS if re.search(r"\bdrop\b|wait for (it|the)\b|coming", h)]


def test_hooks_do_not_repeat_until_all_are_used():
    total = len(words.HOOKS)
    got = words.hooks(total * 2, 3, artist="Some Artist", title="Night Signal")
    assert len(set(got[:total])) == total
    assert set(got[total:]) == set(got[:total])
    assert all(a != b for a, b in zip(got, got[1:]))
    assert not any("{" in h for h in got)


def test_hooks_are_mixed_and_change_with_the_seed():
    kind = {h: k for k, group in words.HOOKS_BY_TYPE.items() for h in group}
    got = words.hooks(28, 7)
    assert got == words.hooks(28, 7) != words.hooks(28, 8)
    kinds = [kind[h] for h in got]
    assert all(a != b for a, b in zip(kinds, kinds[1:]))
    assert len(set(kinds)) >= 5


def test_hooks_own_first_without_emoji_and_names_only_when_known():
    fire = "\U0001f525"
    got = words.hooks(200, 1, extra=[f"my line {fire}", "my line", "turn this up", ""])
    assert got[:2] == ["my line", "turn this up"]
    assert not any("{" in h or fire in h for h in got)
    lap = 1 + sum("{" not in h for h in words.HOOKS)  # their "turn this up" and ours count as one
    assert len(set(got[:lap])) == lap and set(got) == set(got[:lap])
    long = words.hooks(100, 1, artist="A" * 60, title="B" * 65)
    assert max(map(len, long)) <= 70


def test_hooks_used_lately_wait_their_turn():
    lately = words.hooks(28, 1)
    assert not set(lately) & set(words.hooks(28, 2, avoid=lately))
    assert set(lately) <= set(words.hooks(len(words.HOOKS), 2, avoid=lately))  # but they do come back


def test_drop_hooks_only_where_a_drop_is_coming():
    drops = [i % 3 == 0 for i in range(28)]
    got = words.hooks(28, 4, drops=drops)
    where = [i for i, h in enumerate(got) if words.needs_drop(h)]
    assert where and all(drops[i] for i in where)
    assert not any(map(words.needs_drop, words.hooks(88, 4)))


def test_hooks_with_nothing_asked():
    assert words.hooks(0, 1) == []


@pytest.mark.parametrize("artist,title", [("Some Artist", "Night Signal"), ("", "Night Signal"),
                                          ("Some Artist", ""), ("", ""), ("A" * 90, "Long name " * 20)])
@pytest.mark.parametrize("start", [0, 991, 2**31 - 5])
def test_youtube_titles_all_differ_within_a_month(artist, title, start):
    song = {"artist": artist, "title": title}
    month = range(start, start + 28)
    # The hard case: the same hook under every video, also one that names the song itself.
    for hook in ("turn this up", "would you play this?", "POV: you got the aux", "Some Artist - Night Signal",
                 "this is Night Signal", "x" * 150, ""):
        titles = [words.caption("youtube", song, hook, s)["title"] for s in month]
        assert len(set(titles)) == 28, (hook, titles)
        assert all(0 < len(t) <= 100 and "{" not in t for t in titles)


def test_youtube_title_avoids_used_ones_and_bad_characters():
    first = words.caption("youtube", SONG, "turn this up", 5)["title"]
    assert words.caption("youtube", SONG, "turn this up", 5, used=[first])["title"] != first
    odd = words.caption("youtube", {"artist": "A<b>", "title": "{title} \U0001f525" * 30}, "<3 this?", 1)
    assert not set("<>") & set(odd["title"] + odd["caption"])
    assert len(odd["title"].encode("utf-16-le")) // 2 <= 100


@pytest.mark.parametrize("platform", ["instagram", "tiktok", "youtube", "facebook"])
def test_captions_do_not_look_templated(platform):
    hooks = words.hooks(28, 9, artist=SONG["artist"], title=SONG["title"])
    captions = [words.caption(platform, SONG, h, 50 + i)["caption"] for i, h in enumerate(hooks)]
    texts = [re.sub(r"\s*#\w+", "", c).strip() for c in captions]
    assert len(set(texts)) == 28
    shapes = [re.sub(r"[^\n#]+", "x", c) for c in captions]
    assert len(set(shapes)) >= 6
    assert all(a != b for a, b in zip(shapes, shapes[1:]))
    for c in captions:
        tags = re.findall(r"#\w+", c)
        assert 3 <= len(tags) <= (5 if platform in ("instagram", "tiktok") else 6)
        assert len({t.lower() for t in tags}) == len(tags)
        assert tags[:2] == ["#neurofunk", "#SomeLabel"]  # theirs first; "174" alone is no hashtag
        assert "{" not in c and not SELLING.search(c)


def test_each_platform_gets_its_own_words():
    texts = {p: words.caption(p, SONG, "turn this up", 12)["caption"] for p in words._ORDER}
    assert len(set(texts.values())) == 4


def test_link_only_on_facebook_and_only_if_set():
    for seed in range(20):
        for platform in words._ORDER:
            text = words.caption(platform, SONG, "turn this up", seed)["caption"]
            assert ("https://open.spotify.com/track/abc" in text) == (platform == "facebook")
        assert "http" not in words.caption("facebook", {**SONG, "link": ""}, "x", seed)["caption"]
        assert "://" not in words.caption("facebook", {**SONG, "link": "soon"}, "x", seed)["caption"]


def test_captions_without_names_or_with_many_hashtags():
    bare = [words.caption("instagram", {}, "", s)["caption"] for s in range(28)]
    assert len(set(bare)) == 28 and all(3 <= c.count("#") <= 5 for c in bare)
    mine = [f"tag{chr(97 + i)}" for i in range(12)]
    seen = {t for s in range(28) for t in
            re.findall(r"#(\w+)", words.caption("tiktok", {**SONG, "hashtags": mine}, "x", s)["caption"])}
    assert set(mine) <= seen  # more than fit: they take turns


def test_only_youtube_has_a_title():
    assert words.caption("tiktok", SONG, "turn this up", 1)["title"] == ""
    assert words.caption("youtube", SONG, "turn this up", 1)["title"]


def test_terms_for():
    assert words.terms_for("Rave") == words.STOCK_TERMS["rave"]
    assert words.terms_for("  drifting   car ") == ["drifting car"]
    assert len(words.terms_for("")) >= 3
    assert all(0 < len(t) <= 91 for terms in words.STOCK_TERMS.values() for t in terms)
