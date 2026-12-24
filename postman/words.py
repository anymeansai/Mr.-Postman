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

STOCK_TERMS: dict[str, list[str]] = {
    "city at night": ["city night", "neon street", "city traffic night", "rain window night"],
    "night drive": ["car driving night", "highway night", "tunnel driving", "car headlights"],
    "rave": ["laser lights", "concert crowd", "dj party", "strobe light", "dancing club"],
    "dark": ["dark smoke", "lightning storm", "foggy forest", "abandoned building"],
    "nature": ["mountain drone", "ocean waves", "waterfall", "northern lights"],
    "fast": ["skateboard", "motorcycle", "drift car", "train window", "running street"],
    "abstract": ["abstract neon", "ink in water", "glitch", "particles", "liquid metal"],
    "space": ["galaxy stars", "earth space", "nebula", "moon"],
}


# Nobody films "heavy". What a feeling looks like, so that a search for one does not come back with whatever is left.
_LOUD, _FIGHT = ["mosh pit", "rock concert", "metal band", "concert crowd"], ["angry man", "screaming", "boxing", "fire flames"]
FEELINGS: dict[tuple[str, ...], list[str]] = {
    ("anger", "angry", "rage", "fury", "furious", "mad"): [*_FIGHT, "lightning storm"],
    ("hardcore", "hard", "brutal", "aggressive", "aggression"): ["mosh pit", "boxing", "strobe light", "metal band"],
    ("heavy", "power", "powerful", "intense"): ["metal band", "explosion", "dark smoke", "boxing"],
    ("head banging", "headbanging", "headbang", "head bang", "headbanger", "headbangers"): _LOUD,
    ("energy", "energetic", "hype", "hyped", "wild", "crazy"): ["concert crowd", "dancing club", "strobe light", "parkour"],
    ("drum and bass", "drum & bass", "dnb", "drum n bass", "neurofunk", "jump up", "dubstep"): [
        "dj party", "laser lights", "concert crowd", "strobe light"],
    ("sad", "sadness", "lonely", "melancholy", "heartbreak"): ["rain window", "alone street night", "sad woman", "empty road"],
    ("chill", "calm", "relaxed", "relaxing", "liquid"): ["night drive", "ocean waves", "city sunset", "slow smoke"],
    ("scary", "horror", "creepy", "evil", "sinister"): ["horror", "abandoned building", "foggy forest", "dark tunnel"],
    ("happy", "joy", "fun", "euphoric", "euphoria", "summer"): ["friends party", "festival crowd", "dancing", "confetti"],
    ("trippy", "psychedelic", "acid"): ["kaleidoscope", "liquid metal", "abstract neon", "ink in water"],
    ("epic", "cinematic"): ["mountain drone", "storm clouds", "lightning storm", "explosion"],
}


def wishes(text: str | None) -> list[list[str]]:
    """"anger, neon city" is two wishes. For each one its search terms, the best one first."""
    out: dict[str, list[str]] = {}
    for part in re.split(r"[,;\n#/|]+", str(text or "")):
        for wish in _apart(" ".join(part.split())):
            seen = next((terms for names, terms in FEELINGS.items() if wish.lower() in names), [])
            out.setdefault(wish.lower(), STOCK_TERMS.get(wish.lower()) or list(dict.fromkeys([wish, *seen])))
    return list(out.values())


def _apart(text: str) -> list[str]:
    """Without commas: "anger heavy head banging" is three wishes, because each of them is one that is known. "car driving
    in the rain" is one."""
    known = sorted({*STOCK_TERMS, *(name for names in FEELINGS for name in names)}, key=len, reverse=True)
    pieces = re.split(rf"(?<!\w)({'|'.join(map(re.escape, known))})(?!\w)", text, flags=re.I)
    found, rest = pieces[1::2], [p for p in map(str.strip, pieces[::2]) if p]
    if len(found) + len(rest) < 3 or not found:          # "dark forest" and "angry dog" say one thing
        return [text] if text else []
    return [p for p in map(str.strip, pieces) if p]


def in_turns(lists: list[list[str]]) -> list[str]:
    """The first of each, then the second of each, without doubles."""
    return list(dict.fromkeys(t for row in itertools.zip_longest(*lists) for t in row if t))


def terms_for(text: str | None) -> list[str]:
    """Search terms for a mood, for the person's own words, or a mix when it is empty."""
    return in_turns(wishes(text)) or [STOCK_TERMS[mood][0] for mood in ("city at night", "night drive", "rave", "dark")]
