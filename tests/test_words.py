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
        for line, same in (("", True), ("turn this up", True), ("turn this up", False)):
            made = words.caption(platform, SONG, line, same=same)
            assert set(re.findall(r"[a-z]+", (made["title"] + " " + made["caption"]).lower())) <= known


PLACES = ("instagram", "tiktok", "youtube", "facebook")
PLAIN = "Some Artist - Night Signal\n\n#neurofunk #SomeLabel"


def test_one_caption_for_all_places():
    assert [words.caption(p, SONG, "turn this up")["caption"] for p in PLACES] == [PLAIN] * 4


def test_facebook_gets_the_link_when_each_place_has_its_own():
    texts = {p: words.caption(p, SONG, "turn this up", same=False)["caption"] for p in PLACES}
    assert texts["instagram"] == texts["tiktok"] == texts["youtube"] == PLAIN
    assert texts["facebook"] == "Some Artist - Night Signal\n\nhttps://open.spotify.com/track/abc\n\n#neurofunk #SomeLabel"
    assert "http" not in words.caption("facebook", {**SONG, "link": ""}, same=False)["caption"]
    assert "://" not in words.caption("facebook", {**SONG, "link": "soon"}, same=False)["caption"]


def test_their_own_caption_for_every_song():
    typed = "Night Signal by Some Artist, out friday. All night long\n\n#neurofunk #SomeLabel #own @nightsignal"
    kept = words.template(typed, SONG)
    assert kept == "{song} by {artist}, out friday. All night long\n\n{hashtags} #own @nightsignal"
    assert words.fill(kept, SONG) == typed
    other = {"artist": "Nova", "title": "Go", "hashtags": ["bass"], "caption": kept}
    for same in (True, False):  # what they typed is what goes out, also on Facebook
        assert words.caption("facebook", other, same=same)["caption"] == (
            "Go by Nova, out friday. All night long\n\n#bass #own @nightsignal")
    assert words.template(words.caption("tiktok", SONG)["caption"], SONG) == "{artist} - {song}\n\n{hashtags}"
    # A short name is more often just a word, but not next to the artist.
    go = {"artist": "Nova", "title": "Go"}
    assert words.template("Go get it. Nova - Go", go) == "Go get it. {artist} - {song}"
    assert words.template("#Nova is not Novation, (Nova)", go) == "#Nova is not Novation, ({artist})"
    assert words.template("wait for it | Nova - Go", go, "wait for it") == "{line} | {artist} - {song}"


def test_what_a_song_does_not_have_leaves_no_hole():
    assert words.fill("{line} | {artist} - {song}", SONG) == "Some Artist - Night Signal"
    assert words.fill("{line} | {artist} - {song}", {"title": "Night Signal"}, "hey") == "hey - Night Signal"
    assert words.fill("{artist} - {song}", {"artist": "Nova"}) == "Nova"
    odd = {"artist": "{song}", "title": r"\1 {artist} (.*"}  # names are names, not commands
    assert words.fill("{artist} - {song}", odd) == r"{song} - \1 {artist} (.*"
    assert words.fill(words.template(r"{song} - \1 {artist} (.*", odd), odd) == r"{song} - \1 {artist} (.*"
    assert words.fill(None, SONG) == words.template("", SONG) == ""
    assert words.caption("tiktok", {**SONG, "caption": "  "})["caption"] == PLAIN


def test_a_caption_that_got_too_long_is_cut():
    made = words.caption("tiktok", {**SONG, "title": "Long " * 30, "caption": "{song}" * 40})["caption"]
    assert 2000 < len(made) <= words.CAPTION


def test_tags():
    made = words.tags(SONG)
    assert made == ["Some Artist", "Night Signal", "Some Artist Night Signal", "drum and bass", "dnb", "drum and bass music",
                    "neurofunk", "SomeLabel"]
    assert words.tags(SONG, ["liquid", "DNB"])[:3] == ["liquid", "DNB", "Some Artist"] and "dnb" not in words.tags(SONG, ["DNB"])
    assert words.clean_tags("one, two  words,,#three\nONE, <four>") == ["one", "two words", "three", "four"]
    assert words.clean_tags(None) == words.clean_tags(["", " # "]) == []
    # YouTube counts the commas, and quotes around everything with a space in it.
    assert words.tags_size(["ab", "c d", "e"]) == 2 + 5 + 1 + 2 and words.tags_size([]) == 0
    full = words.tags(SONG, [f"{i:02d} {'x' * 60}" for i in range(20)] + ["y" * 101])
    assert 430 < words.tags_size(full) <= words.TAGS and not any(words.too_long(t) for t in full)
    assert words.too_long("y" * 101) and not words.too_long("y" * 100)


def test_a_name_that_says_the_artist_already():
    """A file like "Nova \u2013 Night Bus.wav" gives that as the song, and then the person types the artist."""
    plain = {"artist": "Nova", "title": "Night Bus"}
    for typed in ("Nova \u2013 Night Bus", "nova - Night Bus", "Nova  |  Night Bus"):
        twice = {**plain, "title": typed}
        assert words.caption("youtube", twice, "hey") == words.caption("youtube", plain, "hey")
        assert words.tags(twice) == words.tags(plain)
        assert words.template("Nova - Night Bus", twice) == "{artist} - {song}"
    for other in ("Nova", "Novation - Night Bus", "Nova -", "Nova Night"):  # those are really called that
        assert words.caption("tiktok", {**plain, "title": other})["caption"].startswith(f"Nova - {other}\n")


def test_tags_of_odd_names():
    def first(artist, title):
        made = words.tags({"artist": artist, "title": title})
        return made[:made.index("drum and bass")]
    assert first("Nova", "Nova") == ["Nova"] and first("", "Night Bus") == ["Night Bus"] and first("", "") == []
    # A comma ends a tag, and "Pt. 2" on its own is none.
    assert first("Nova, Lyra", "Night Bus, Pt. 2") == ["Nova", "Lyra", "Night Bus Pt. 2", "Nova Lyra Night Bus Pt. 2"]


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
    # A heart stays a heart: as it was typed on the video, and with a sign that YouTube takes in the title.
    assert words.lines(1, ["we <3  jungle"]) == ["we <3 jungle"] and title("we <3 jungle").startswith("we \u20393 jungle | ")
    for made in (odd["title"], title("x" * 150), title("word " * 40), title("hi", title="Long name " * 20)):
        assert 0 < len(made.encode("utf-16-le")) // 2 <= 100
    assert title("word " * 40).endswith("\u2026 | Some Artist - Night Signal")


def test_a_line_that_needs_a_drop():
    assert words.needs_drop("Wait for it...") and words.needs_drop("wait for the drop") and words.needs_drop("drop coming")
    assert not words.needs_drop("") and not words.needs_drop("drop out") and not words.needs_drop("wait for me")


def test_terms_for():
    assert words.terms_for("Rave") == words.STOCK_TERMS["rave"]
    assert words.terms_for("  drifting   car ") == ["drifting car"]
    mix = [words.STOCK_TERMS[mood] for mood in words.MIX]
    assert words.terms_for("")[:len(mix)] == [terms[0] for terms in mix]  # nothing typed: every mood in its turn
    assert "nature" in words.STOCK_TERMS and "nature" not in words.MIX


def test_every_wish_is_a_search_of_its_own():
    """"anger, hardcore, heavy, head banging" went out as one search, and came back with flowers."""
    asked = words.wishes(" anger, hardcore,heavy ,, Head  Banging")
    assert list(asked) == ["anger", "hardcore", "heavy", "Head Banging"]
    assert asked["anger"][0] == "angry man" and asked["hardcore"][0] == "mosh pit" and "concert crowd" in asked["Head Banging"]
    assert words.terms_for("anger, heavy")[:2] == ["angry man", "rock band"]
    for one in ("car driving in the rain", "dark forest", "angry dog", "black and white", "heavy metal", "neon city"):
        assert words.wishes(one) == {one: [one]}  # a scene is searched as it is, also with a feeling in it
    for text, several in (("anger hardcore heavy head banging", ["anger", "hardcore", "heavy", "head banging"]),
                          ("fire and anger", ["fire", "anger"]), ("Drum and Bass & fire", ["Drum and Bass", "fire"]),
                          ("dark rave", ["dark", "rave"]), ("neon city\nrave", ["neon city", "rave"]),
                          ("rage; RAGE, Rage", ["rage"]), ("head-banging #dnb", ["head-banging", "dnb"]), (" , ", []), (None, [])):
        assert list(words.wishes(text)) == several, text


FOR_DRUM_AND_BASS = """anger, rage, fury, hate, hardcore, brutal, aggressive, heavy, power, massive, head banging, headbanging, headbang,
    mosh, moshing, mosh pit, dark, darkness, evil, horror, creepy, neuro, neurofunk, industrial, cyberpunk, jungle, ragga, breaks, dnb,
    drum and bass, drum & bass, d&b, jump up, rollers, liquid, bass, sub bass, the drop, hype, energy, crazy, insane, chaos, riot,
    destruction, night drive, driving at night, midnight, rave, warehouse, party, club, underground, gritty, filthy, speed, adrenaline,
    trippy, epic, sad, chill, euphoria, badass"""


def test_a_feeling_leads_to_things_a_camera_sees():
    """Nobody labels a clip "heavy" for what a musician means by it: that finds rain and lorries."""
    not_to_be_seen = set("""anger rage fury hate hardcore brutal aggressive heavy power massive headbanging moshing evil creepy neuro
        neurofunk jungle ragga breaks dnb rollers bass hype energy crazy insane chaos riot gritty epic chill vibe mood""".split())
    for wish in map(str.strip, FOR_DRUM_AND_BASS.split(",")):
        ((typed, terms),) = words.wishes(wish).items()
        assert typed == wish and len(terms) >= 3, f"{wish} is only searched as it is"
        assert not [t for t in terms if {*t.split()} & not_to_be_seen], (wish, terms)
    names = [name for names in words.FEELINGS for name in names]
    assert len(names) == len(set(names)) and not {*names} & {*words.STOCK_TERMS}, "one would hide the other"
    for terms in (*words.FEELINGS.values(), *words.STOCK_TERMS.values()):
        assert len(terms) == len(set(terms)) >= 3
        assert all(0 < len(t) <= 40 and t == t.lower() and len(t.split()) <= 3 for t in terms)
