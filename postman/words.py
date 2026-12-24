"""The words: the person's own lines on the video, a plain caption, a plain title, and clip search terms.

One rule above all: nothing here makes anything up. Every word in a post is the song's name, or was typed by the person.
"""

from __future__ import annotations

import itertools
import re

MOST_TAGS = 5  # what TikTok and Instagram count
OUR_TAGS = ["drumandbass", "dnb"]  # only until the person has typed their own
CAPTION = 2200  # characters: what the strictest place takes
TAG, TAGS = 100, 500  # what YouTube takes: characters in one tag, and in all of them together


# --- on the video ----------------------------------------------------------------------


def lines(count: int, own: list[str] | tuple = ()) -> list[str]:
    """One line for each video. Fewer than that: they take turns. None at all: no words on the videos."""
    own = [line for line in dict.fromkeys(" ".join(str(text or "").split()) for text in own or ()) if line]
    return [own[i % len(own)] for i in range(count)] if own else [""] * count


def needs_drop(line: str) -> bool:
    """"wait for the drop" is only true when there is one still to come."""
    return bool(re.search(r"\bwait for (it|the drop)\b|\bdrop (is )?coming\b", line or "", re.I))


# --- under the video -------------------------------------------------------------------


def caption(platform: str, song: dict, line: str = "", *, same: bool = True) -> dict:
    """{"title", "caption"} for one post. `title` is only filled in for YouTube.

    The caption is the person's own one for this song, else the artist, the song and the hashtags. same: every place
    gets exactly that. Else Facebook gets the link too, the only place where one in the text can be pressed."""
    name = _name(song)
    text = fill(song.get("caption"), song)
    if not text:
        link = "" if same or platform != "facebook" else _link(song.get("link"))
        text = "\n\n".join(filter(None, (name, link, _tag_line(song))))
    return {"title": youtube_title(name, line) if platform == "youtube" else "", "caption": _short(text, CAPTION)}


def template(text: str, song: dict, line: str = "") -> str:
    """Their own words, ready for the next song: "Nova - Night Bus, out now" -> "{artist} - {song}, out now"."""
    artist, title = _names(song)
    places = {_tag_line(song): "{hashtags}"}
    if artist and title:
        places.setdefault(f"{artist} - {title}", "{artist} - {song}")
    for name, place in ((_plain(line), "{line}"), (title, "{song}"), (artist, "{artist}")):
        if len(name) > 3:  # "Go" on its own is more often just a word
            places.setdefault(name, place)
    names = "|".join(re.escape(name) for name in sorted(filter(None, places), key=len, reverse=True))
    return re.sub(rf"(?<![\w#@])(?:{names})(?!\w)", lambda found: places[found[0]], str(text or ""))


def fill(text: str | None, song: dict, line: str = "") -> str:
    """The other way round. What a song does not have goes, with the dash or bar next to it."""
    artist, title = _names(song)
    words = {"artist": artist, "song": title, "line": _plain(line), "hashtags": _tag_line(song)}
    text = str(text or "")
    for name in (name for name, word in words.items() if not word):
        text = re.sub(rf"[ \t]*[-|:\u2013][ \t]*{{{name}}}|{{{name}}}[ \t]*[-|:\u2013]?[ \t]*", "", text)
    return re.sub(r"{(artist|song|line|hashtags)}", lambda found: words[found[1]], text).strip()


def _names(song: dict) -> tuple[str, str]:
    """The artist and the song. A song that is called "Nova - Night Bus" says its artist only once."""
    artist, title = _plain(song.get("artist")), _plain(song.get("title"))
    return artist, re.sub(rf"^{re.escape(artist)} [-|:\u2013\u2014] ", "", title, flags=re.I) if artist else title


def _name(song: dict) -> str:
    return " - ".join(filter(None, _names(song)))


def _tag_line(song: dict) -> str:
    return " ".join(f"#{tag}" for tag in hashtags(song))


def youtube_title(name: str, line: str = "") -> str:
    """"their line | Artist - Song", or only the name. When it does not fit in 100, the line gives way first."""
    name, line = _short(_plain(name), 100), _plain(line)
    if not line or not name or name.lower() in line.lower():
        return _short(line or name, 100)
    room = 100 - _size(name) - 3
    return f"{_short(line, room)} | {name}" if room >= 12 else name


def hashtags(song: dict) -> list[str]:
    own = {}
    for tag in filter(None, map(clean_tag, song.get("hashtags") or [])):
        own.setdefault(tag.lower(), tag)
    return list(own.values())[:MOST_TAGS] or OUR_TAGS


def tags(song: dict, own: list[str] | tuple = ()) -> list[str]:
    """The tags of a YouTube video: the person's usual ones first, then what follows from the song. As many as fit."""
    artist, title = _names(song)
    both = f"{artist} {title}" if artist.lower() != title.lower() else ""
    # A comma ends a tag: right between two artists, wrong in "Night Bus, Pt. 2".
    names = [artist, title.replace(",", ""), both.replace(",", "")]
    out: list[str] = []
    for tag in clean_tags([*own, *names, "drum and bass", "dnb", "drum and bass music",
                           *(t.replace("_", " ") for t in hashtags(song))]):
        if not too_long(tag) and tags_size([*out, tag]) <= TAGS:
            out.append(tag)
    return out


def clean_tags(typed) -> list[str]:
    """Tags as they were typed, in a list or with commas, without doubles and without what YouTube refuses."""
    out: dict[str, str] = {}
    for text in [typed] if isinstance(typed, str) else typed or ():
        for tag in re.split(r"[,\n]", str(text)):
            tag = _plain(re.sub(r"[<>]", "", tag)).lstrip("# ")
            if tag:
                out.setdefault(tag.lower(), tag)
    return list(out.values())


def tags_size(tags: list[str]) -> int:
    """Counted YouTube's way: a comma between two tags, and quotes around one with a space in it."""
    return sum(_size(tag) + 2 * (" " in tag) for tag in tags) + max(0, len(tags) - 1)


def too_long(tag: str) -> bool:
    return _size(tag) > TAG


def clean_tag(tag: str) -> str:
    """"#Drum & Bass" -> "DrumBass". Sites ignore a hashtag that is only digits, so drop those."""
    word = re.sub(r"[^\w]", "", str(tag or ""))
    return "" if word.replace("_", "").isdigit() else word


def _short(text: str, most: int) -> str:
    """Cut at a word, with an ellipsis, so nothing is longer than `most`."""
    if _size(text) <= most:
        return text
    while text and _size(text) > most - 1:
        text = text[:-1]
    head = text.rsplit(" ", 1)[0] if " " in text[len(text) // 2:] else text
    return head.rstrip(" ,.-:|(") + "\u2026"


def _size(text: str) -> int:
    """Length the way the sites count it: an emoji is two."""
    return len(text.encode("utf-16-le")) // 2


def _plain(text: str | None) -> str:
    """One line. YouTube refuses < and > in titles and descriptions, so a <3 gets a sign that looks the same."""
    return " ".join(str(text or "").replace("<", "\u2039").replace(">", "\u203a").split())


def _link(link: str | None) -> str:
    link = "".join(str(link or "").split())
    if link and "://" not in link:
        link = "https://" + link
    return link if re.match(r"https?://[^/]+\.[^/]+", link) else ""


# --- clip search terms -----------------------------------------------------------------

# Everything searched for is something a camera can see, in one or two plain words, the way stock clips are labelled.
STOCK_TERMS: dict[str, list[str]] = {
    "city at night": ["city night", "neon street", "city traffic night", "rain window night"],
    "night drive": ["car driving night", "highway night", "tunnel driving", "car headlights"],
    "rave": ["laser lights", "concert crowd", "dj party", "strobe light", "dancing club"],
    "dark": ["dark smoke", "abandoned building", "dark tunnel", "lightning storm"],
    "nature": ["mountain drone", "ocean waves", "waterfall", "northern lights"],
    "fast": ["skateboard", "motorcycle", "drift car", "train window", "running street"],
    "abstract": ["abstract neon", "ink in water", "glitch", "particles", "liquid metal"],
    "space": ["galaxy stars", "earth space", "nebula", "moon"],
}
MIX = ("rave", "city at night", "night drive", "dark", "fast", "abstract")  # nothing typed: no nature shots for drum & bass

# Nobody films "heavy": that word finds heavy rain and heavy machines, "energy" finds wind turbines, "wild" finds animals.
# So for a feeling, or a kind of music, what it looks like is searched, and the word itself only where that is what it shows.
FEELINGS: dict[tuple[str, ...], list[str]] = {
    ("anger", "angry", "rage", "raging", "fury", "furious", "mad", "hate", "hatred"): [
        "angry man", "fire flames", "screaming", "boxing", "punching bag", "lightning storm"],
    ("hardcore", "hard", "brutal", "harsh", "savage", "raw", "aggressive", "aggression", "violent", "violence", "ruthless"): [
        "mosh pit", "boxing", "strobe light", "drummer", "martial arts", "explosion"],
    ("heavy", "power", "powerful", "strong", "strength", "intense", "intensity", "massive", "huge", "big"): [
        "rock band", "explosion", "drummer", "dark smoke", "welding sparks", "boxing"],
    ("head banging", "headbanging", "headbang", "head bang", "headbanger", "headbangers", "mosh", "moshing", "mosh pit",
     "moshpit", "mosh pits", "circle pit", "wall of death"): [
        "concert crowd", "rock concert", "mosh pit", "electric guitar", "drummer", "festival crowd"],
    ("hype", "hyped", "energy", "energetic", "wild", "crazy", "insane", "going off", "turnt", "lit"): [
        "festival crowd", "dancing club", "strobe light", "parkour", "motorcycle", "concert crowd"],
    ("chaos", "chaotic", "riot", "mayhem", "madness", "insanity", "panic", "destruction", "destroy", "war", "apocalypse"): [
        "explosion", "glitch", "broken glass", "fire flames", "lightning storm", "crowd running"],
    ("bass", "heavy bass", "sub", "sub bass", "subwoofer", "808", "drop", "the drop", "bass drop"): [
        "speaker music", "stage lights", "explosion", "sound waves", "concert crowd", "dj party"],
    ("drum and bass", "drum & bass", "drum n bass", "drum 'n' bass", "dnb", "d&b", "d'n'b", "jump up", "rollers", "roller",
     "dubstep", "bass music", "techno", "edm"): [
        "dj party", "laser lights", "concert crowd", "strobe light", "stage lights", "dancing club"],
    ("jungle", "junglist", "ragga", "breakbeat", "breaks", "old school", "oldschool", "90s"): [
        "vinyl record", "dj turntable", "graffiti", "dancing club", "speaker music", "laser lights"],
    ("neuro", "neurofunk", "techstep", "cyber", "cyberpunk", "futuristic", "industrial", "mechanical", "robotic", "sci fi"): [
        "glitch", "robot", "neon city", "circuit board", "welding sparks", "laser lights"],
    ("gritty", "grimy", "grime", "dirty", "filthy", "filth", "nasty", "sick", "underground"): [
        "graffiti", "abandoned building", "subway", "dark smoke", "strobe light", "urban street"],
    ("darkness", "darker", "dark vibes", "moody", "gothic", "goth", "mysterious", "mystery", "shadow", "shadows"):
        STOCK_TERMS["dark"],
    ("night", "at night", "late night", "midnight", "nighttime", "night city"): STOCK_TERMS["city at night"],
    ("night ride", "driving at night", "late night drive", "midnight drive", "car at night", "cars at night"):
        STOCK_TERMS["night drive"],
    ("speed", "speeding", "adrenaline", "rush"): ["motorcycle", "race car", "parkour", "drift car", "skateboard", "roller coaster"],
    ("club", "clubbing", "nightclub", "party", "partying", "raving", "warehouse", "warehouse rave"): [
        "dancing club", "dj party", "disco lights", "laser lights", "concert crowd"],
    ("scary", "horror", "creepy", "evil", "sinister", "spooky", "demon", "demonic", "hell", "nightmare", "fear", "paranoia"): [
        "horror", "skull", "abandoned building", "dark tunnel", "fire flames", "dark forest"],
    ("sad", "sadness", "lonely", "loneliness", "melancholy", "heartbreak", "broken heart", "pain", "depressed", "depression"): [
        "rain window", "sad woman", "lonely man", "empty street", "candle dark"],
    ("chill", "calm", "relaxed", "relaxing", "smooth", "liquid", "liquid dnb", "vibes", "vibe", "dreamy"): [
        "city sunset", "highway night", "rain window", "slow smoke", "ink in water", "ocean waves"],
    ("happy", "joy", "fun", "euphoric", "euphoria", "summer", "good vibes", "feel good"): [
        "festival crowd", "friends party", "confetti", "dancing people", "fireworks"],
    ("trippy", "psychedelic", "acid", "weird", "surreal", "strange"): [
        "kaleidoscope", "abstract neon", "ink in water", "fractal", "liquid metal", "smoke colorful"],
    ("epic", "cinematic", "dramatic"): ["storm clouds", "lightning storm", "city aerial", "explosion", "volcano lava"],
    ("badass", "gangster", "gangsta", "swag", "attitude", "rebel", "punk"): [
        "motorcycle", "graffiti", "skateboard", "sports car", "tattoo", "smoke man"],
}
_KNOWN = {name: terms for names, terms in FEELINGS.items() for name in names} | STOCK_TERMS
_SMALL = {"a", "an", "the", "in", "on", "at", "of", "to", "with", "for", "from", "by", "into"}
_AND = r"(?:and|or|&|\+)"


def wishes(text: str | None) -> dict[str, list[str]]:
    """"anger, neon city" is two wishes. Each one as it was typed, with its search terms, the best one first."""
    out: dict[str, list[str]] = {}
    for piece in re.split(r"[,;\n#/|]+", str(text or "")):
        for wish in _apart(" ".join(piece.split())):
            if wish.lower() not in map(str.lower, out):
                out[wish] = list(_KNOWN.get(wish.lower().replace("-", " "), [wish]))
    return out


def _apart(text: str) -> list[str]:
    """Without commas: "anger heavy head banging" is three wishes, because each of them is one that is known. "car driving
    in the rain" is one, and so are "dark forest" and "angry dog"."""
    names = "|".join(re.escape(name).replace(r"\ ", r"[\s-]") for name in sorted(_KNOWN, key=len, reverse=True))
    pieces = [p for p in map(str.strip, re.split(rf"(?<!\w)({names})(?!\w)", text, flags=re.I)) if p]
    known = [p for p in pieces if p.lower().replace("-", " ") in _KNOWN]
    others = [p for p in pieces if p not in known]
    linked = any(re.search(rf"^{_AND}(\s|$)|(^|\s){_AND}$", p, re.I) for p in others)
    scene = _SMALL & {word for p in others for word in p.lower().split()}
    if not known or scene or others and not linked and len(pieces) < 3:
        return [text] if text else []
    return [p for p in (re.sub(rf"^{_AND}(\s+|$)|\s+{_AND}$", "", p, flags=re.I) for p in pieces) if p]


def in_turns(lists) -> list[str]:
    """The first of each, then the second of each, without doubles."""
    return list(dict.fromkeys(t for row in itertools.zip_longest(*lists) for t in row if t))


def terms_for(text: str | None) -> list[str]:
    """Search terms for a mood, for the person's own words, or a mix when it is empty."""
    return in_turns(wishes(text).values() or [STOCK_TERMS[mood] for mood in MIX])
