"""The words: the person's own lines on the video, a plain caption, a plain title, and clip search terms.

One rule above all: nothing here makes anything up. Every word in a post is the song's name, or was typed by the person.
"""

from __future__ import annotations

import re

MOST_TAGS = 5  # what TikTok and Instagram count
OUR_TAGS = ["drumandbass", "dnb"]  # only until the person has typed their own


# --- on the video ----------------------------------------------------------------------


def lines(count: int, own: list[str] | tuple = ()) -> list[str]:
    """One line for each video. Fewer than that: they take turns. None at all: no words on the videos."""
    own = [line for line in dict.fromkeys(_plain(text) for text in own or ()) if line]
    return [own[i % len(own)] for i in range(count)] if own else [""] * count


def needs_drop(line: str) -> bool:
    """"wait for the drop" is only true when there is one still to come."""
    return bool(re.search(r"\bwait for (it|the drop)\b|\bdrop (is )?coming\b", line or "", re.I))


# --- under the video -------------------------------------------------------------------


def caption(platform: str, song: dict, line: str = "") -> dict:
    """{"title", "caption"} for one post: the artist, the song, the hashtags. `title` is only filled in for YouTube."""
    name = " - ".join(filter(None, (_plain(song.get("artist")), _plain(song.get("title")))))
    parts = [name, " ".join(f"#{tag}" for tag in hashtags(song))]
    if platform == "facebook":  # the only one where a link in the text can be pressed
        parts.insert(1, _link(song.get("link")))
    return {"title": youtube_title(name, line) if platform == "youtube" else "", "caption": "\n\n".join(filter(None, parts))}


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
    """One line, without the two characters YouTube refuses in titles and descriptions."""
    return " ".join(str(text or "").replace("<", "").replace(">", "").split())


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


def terms_for(text: str | None) -> list[str]:
    """Search terms for a mood, the person's own words as they are, or a mix when it is empty."""
    text = " ".join(str(text or "").split())
    if not text:
        return [STOCK_TERMS[mood][0] for mood in ("city at night", "night drive", "rave", "dark")]
    return list(STOCK_TERMS.get(text.lower(), [text]))
