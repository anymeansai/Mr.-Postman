"""The words: hooks on the video, captions under it, YouTube titles, and clip search terms.

House rules for anything written here:
- It must be true for any song: no numbers, no "first", "unreleased", "took me months".
- It never sells: no "stream now", "out now", "link in bio", "follow", "comment ...".
- No emoji: the overlay fonts have none, and hooks are drawn on the picture.
"""

from __future__ import annotations

import random
import re

# --- hooks -----------------------------------------------------------------------------

HOOKS_BY_TYPE: dict[str, list[str]] = {
    "question": [
        "would you play this in a set?",
        "be honest, would you skip this?",
        "what would you call this subgenre?",
        "car speakers or headphones?",
        "main stage or tiny dark room?",
        "night drive or gym?",
        "would this get a rewind?",
        "is it the drums or the bass for you?",
        "opening tune or last tune of the night?",
        "head nod or full bass face?",
        "who got you into drum and bass?",
        "what time of night is this for?",
        "which DJ should be playing this?",
        "what does this remind you of?",
        "how loud is too loud?",
        "is it ever too early for drum and bass?",
        "what are you doing when this comes on?",
        "summer tune or winter tune?",
        "who else works to drum and bass?",
        "what would you mix this into?",
    ],
    "pov": [
        "POV: you got the aux",
        "POV: the lights just went down",
        "POV: you said one last tune",
        "POV: you're walking home after the rave",
        "POV: empty road, windows down",
        "POV: the passenger asks what this is",
        "POV: you found the spot next to the sub",
        "POV: headphones on, world off",
        "POV: you only came for an hour",
        "POV: your train is late but this is on",
        "POV: you found the room with the good sound",
        "POV: you were meant to be asleep by now",
        "POV: you can hear the club from the street",
    ],
    "statement": [
        "drum and bass fixes most things",
        "some tunes are only for the car",
        "one for the late shift",
        "one for the long way home",
        "one for anyone still awake",
        "one for the people who stay till close",
        "phone speakers won't do this justice",
        "drums first, questions later",
        "sorry to everyone next door",
        "this one wants a bigger speaker",
        "this belongs in a dark room",
        "my idea of background music",
        "I just really like fast drums",
        "the studio is just a very small rave",
        "fast drums, slow evening",
        "sleep can wait for this one",
        "the walk to work just got faster",
        "a normal thing to play on a Tuesday",
        "drum and bass people will get it",
        "some people just haven't found drum and bass yet",
    ],
    "instruction": [
        "turn this up",
        "headphones on for this",
        "try sitting still to this",
        "volume up, then a bit more",
        "play this louder than you should",
        "give it a few bars",
        "listen to what the bass is doing",
        "skip the coffee, play this",
        "close your eyes and picture the room",
        "find the biggest speaker in the house",
        "put this on before you leave the house",
        "careful playing this while driving",
        "just listen to the drums",
        "don't play this near a sleeping baby",
    ],
    "relatable": [
        "me pretending this is a normal volume",
        "me explaining drum and bass to my parents",
        "me, right after saying I'm tired",
        "when the whole car goes quiet for a tune",
        "when they say drum and bass all sounds the same",
        "when the gym playlist finally gets good",
        "when you hear it from the line outside",
        "telling myself it's just one more listen",
        "that feeling when the lights go off",
        "trying to work while this is playing",
        "when someone asks me to turn it down",
        "when you're still thinking about the dancefloor",
        "pretending I'm not going to play it again",
    ],
    "named": [
        "this is {title}",
        "{artist} - {title}",
        "{title}, as loud as it should be",
        "what does {title} make you think of?",
        "where would you play {title}?",
        "{artist} with the fast drums again",
        "a bit of {title} for the road",
        "POV: someone puts {title} on",
    ],
}

HOOKS: list[str] = [h for group in HOOKS_BY_TYPE.values() for h in group]

# These promise a drop, so they are only true when one is still to come in the video.
DROP_HOOKS: list[str] = [
    "wait for the drop",
    "wait for it",
    "hold on, it's coming",
    "you can hear it coming, right?",
    "POV: you know the drop is coming",
    "keep a straight face through the drop",
    "everyone goes quiet right before this part",
    "that second just before the drop",
    "would this drop get a rewind?",
    "the calm before the drums",
]

MAX_HOOK = 70

_EMOJI = re.compile(
    "[\U0001f000-\U0001faff\U0001fc00-\U0001fffd\u2300-\u23ff\u2600-\u27bf\u2b00-\u2bff"
    "\ufe0e\ufe0f\u200d\u20e3\U000e0020-\U000e007f]+"
)


def _clean(text: str | None) -> str:
    """One tidy line without emoji."""
    return " ".join(_EMOJI.sub(" ", str(text or "")).split())


def needs_drop(hook: str) -> bool:
    """True when the hook only makes sense with a drop still to come."""
    return hook in DROP_HOOKS


def _fill(template: str, artist: str, title: str) -> str | None:
    """The hook with its names in, or None when a name is missing or it gets too long."""
    if ("{artist}" in template and not artist) or ("{title}" in template and not title):
        return None
    text = template.replace("{artist}", artist).replace("{title}", title)
    return text if len(text) <= MAX_HOOK else None


def _mixed(groups: dict[str, list[str]], rng: random.Random, last: str | None = None) -> list[tuple[str, str]]:
    """Every hook once, shuffled, with no two of the same type in a row (as far as counts allow)."""
    left = {kind: rng.sample(hooks, len(hooks)) for kind, hooks in groups.items() if hooks}
    out: list[tuple[str, str]] = []
    while left:
        kinds = [k for k in left if k != last] or list(left)
        # Weighting by what is left keeps the big groups from piling up at the end.
        last = rng.choices(kinds, [len(left[k]) for k in kinds])[0]
        out.append((last, left[last].pop()))
        if not left[last]:
            del left[last]
    return out


def hooks(n: int, seed: int = 0, extra: list[str] | tuple = (), artist: str = "", title: str = "",
          *, avoid: list[str] | tuple = (), drops: list[bool] | None = None) -> list[str]:
    """`n` hooks, the person's own (`extra`) first, no repeats until every one is used.

    avoid: hooks used lately; they go to the back of the line.
    drops: one bool per video, True when a drop is still to come in it; only those can get
           a "wait for the drop" kind of hook.
    """
    rng = random.Random(f"hooks {seed}")
    artist, title = _clean(artist), _clean(title)
    own = list(dict.fromkeys(filter(None, map(_clean, extra or ()))))
    stale = {_clean(a).lower() for a in avoid or ()}
    groups = {}
    for kind, templates in HOOKS_BY_TYPE.items():
        filled = (_fill(t, artist, title) for t in templates)
        groups[kind] = [h for h in dict.fromkeys(filled) if h and h not in own]
    fresh = {k: [h for h in found if h.lower() not in stale] for k, found in groups.items()}
    tired = {k: [h for h in found if h.lower() in stale] for k, found in groups.items()}
    drop_hooks = rng.sample(DROP_HOOKS, len(DROP_HOOKS))
    drop_hooks.sort(key=lambda h: h.lower() in stale)
    drops = list(drops or ())

    out: list[str] = []
    queue = [("own", h) for h in own] + _mixed(fresh, rng)
    queue += _mixed(tired, rng, queue[-1][0] if queue else None)
    while len(out) < n:
        i = len(out)
        # Every other video with a drop ahead says so. More often and they all look the same.
        if i >= len(own) and i < len(drops) and drops[i] and drop_hooks and not (out and needs_drop(out[-1])):
            out.append(drop_hooks.pop(0))
            continue
        kind, hook = queue.pop(0)
        out.append(hook)
        if not queue:  # all used: another lap in a new order
            queue = _mixed({**groups, "own": own}, rng, kind)
    return out


# --- captions --------------------------------------------------------------------------

_LINES = [
    "louder is better with this one",
    "best on headphones, better on a big system",
    "tell me where you'd play it",
    "for the people who like their drums quick",
    "good for the drive home",
    "for whoever needs waking up",
    "one for the kitchen rave",
    "play it somewhere it can breathe",
    "made for dark rooms and long roads",
    "this is what I want to hear at a rave",
    "somewhere between the gym and the dancefloor",
    "slow songs can wait",
    "for the ones who never sit down",
    "I like it best with the lights off",
    "do the drums or the bass get you first?",
    "drum and bass all day",
    "the low end is half the fun",
    "goes well with a late night",
    "something fast for your day",
    "who are you playing this to?",
    "for the front row",
    "sounds right with the windows down",
    "tell me what you honestly think",
    "not one for sitting still",
    "curious which part sticks with you",
    "I could loop this all day",
    "keep the volume where it is",
    "all drums, no sleep",
    "for a long run or a longer night",
    "I keep coming back to this part",
    "bass first, everything else after",
    "for your next late one",
    "more of this, please",
    "what do you picture when you hear it?",
    "your speakers can handle it, probably",
    "a small dose of drum and bass",
    "all I want is a good system and a dark room",
]

_TAGS = [
    "drumandbass", "dnb", "dnbmusic", "drumnbass", "bassmusic", "dnbfamily",
    "electronicmusic", "dnbproducer", "raveculture", "dnbcommunity", "musicproducer",
]
_CORE_TAGS = ("drumandbass", "dnb")

# TikTok and Instagram cap a post at five hashtags.
_MOST_TAGS = {"instagram": 5, "tiktok": 5, "youtube": 6, "facebook": 4}

# (text, what goes between it and the hashtags). {name} is "Artist - Title". Nine of these
# share no factor with the 37 lines above, so neighbouring seeds change both.
_LAYOUTS = [
    ("{line}\n\n{name}", "\n\n"),
    ("{name}\n{line}", "\n\n"),
    ("{line}", " "),
    ("{title}. {line}", "\n\n"),
    ("{hook}\n\n{name}", " "),
    ("{line}", "\n"),
    ("{title} by {artist}\n\n{line}", "\n\n"),
    ("{hook}\n{line}", "\n\n"),
    ("{line}\n\n{title}", "\n"),
]

_LINK_LINES = ["full track: {link}", "the whole thing is here: {link}", "{link}", "{title} in full: {link}",
               "hear the rest: {link}"]


def _hashtags(platform: str, song: dict, seed: int) -> str:
    """3 to 6 hashtags. The person's own come first, then ours fill the gaps."""
    own = list(dict.fromkeys(filter(None, map(clean_tag, song.get("hashtags") or []))))
    most = _MOST_TAGS.get(platform, 5)
    want = 3 + seed % (most - 2)
    if len(own) > most:  # more than fit: take turns, so each one gets used over the days
        start = seed * most % len(own)
        own = (own + own)[start:start + most]
    tags = list(own)
    core = _CORE_TAGS[seed % 2]
    turn = seed * 3 % len(_TAGS)
    for tag in [core, *_TAGS[turn:], *_TAGS[:turn]]:
        if len(tags) >= want:
            break
        if tag.lower() not in {t.lower() for t in tags}:
            tags.append(tag)
    return " ".join(f"#{t}" for t in tags)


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


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


# --- YouTube titles --------------------------------------------------------------------

# Nine endings share no factor with the 8 or 4 layouts below, so a month of seeds in a row
# never lands on the same pair, even when one hook is used every day.
_TITLE_ENDS = ["", "| drum and bass", "#dnb", "| dnb", "#drumandbass", "| drum & bass", "#dnbmusic",
               "(drum and bass)", "#drumnbass"]
# For the rare title that is only a hook, where the ending is all that can change.
_LONE_ENDS = _TITLE_ENDS + [
    f"{words} {tag}"
    for tag in ("#dnb", "#drumandbass", "#dnbmusic", "#drumnbass")
    for words in ("| drum and bass", "| dnb", "| drum & bass", "(drum and bass)", "| bass music")
]


def _youtube_title(song: dict, hook: str, seed: int) -> str:
    hook = hook or "drum and bass"
    full = ""
    # When it does not fit in 100, the hook gives way first, then very long names.
    for artist_most, title_most, hook_least in ((100, 100, 20), (28, 36, 12)):
        layouts = _title_layouts(hook, song["artist"], song["title"], artist_most, title_most)
        ends = _TITLE_ENDS if len(layouts) > 1 else _LONE_ENDS
        layout, end = layouts[seed % len(layouts)], ends[seed % len(ends)]
        full = _sentence(f"{layout(hook)} {end}".strip())
        if _size(full) > 100:
            shorter = _short(hook, max(_size(hook) - (_size(full) - 100), hook_least))
            full = _sentence(f"{layout(shorter)} {end}".strip())
        if _size(full) <= 100:
            break
    return _short(full, 100)


def _title_layouts(hook: str, artist: str, title: str, artist_most: int, title_most: int) -> list:
    """Ways to put a hook and the names together; each takes the hook, maybe shortened."""
    # Saying a name twice reads like a robot, so leave out what the hook already says.
    says_title = not title or title.lower() in hook.lower()
    says_artist = not artist or artist.lower() in hook.lower()
    a, t = _short(artist, artist_most), _short(title, title_most)

    def then(name: str):  # no bar needed after a question mark
        return lambda h: f"{h} {name}" if h[-1:] in "?!.\u2026" else f"{h} | {name}"

    def lead(name: str):  # "Song: POV: ..." would have two colons
        return lambda h: f"{name} ({h})" if h.startswith("POV:") else f"{name}: {h}"

    if says_title and says_artist:
        return [lambda h: h]
    if says_title:
        return [lambda h: h, then(a), lambda h: f"{h} ({a})", lead(a)]
    if says_artist:
        return [then(t), lambda h: f"{t} | {h}", lambda h: f"{h} ({t})", lead(t)]
    return [then(f"{a} - {t}"), lambda h: f"{a} - {t} | {h}", lambda h: f"{h} ({t})", lead(t),
            then(f"{t} by {a}"), lambda h: f"{a} - {t} ({h})", then(t), lambda h: f"{t} by {a} | {h}"]


# --- the public door -------------------------------------------------------------------

_ORDER = ("instagram", "tiktok", "youtube", "facebook")


def caption(platform: str, song: dict, hook: str, seed: int = 0, *, used: list[str] | tuple = ()) -> dict:
    """{"title", "caption"} for one post. `title` is only filled in for YouTube.

    Give the videos of a batch seeds that count up by one: neighbours then never share a
    layout or a line, and no YouTube title repeats for well over a month. `used` holds
    titles already taken; those are avoided too.
    """
    seed = abs(int(seed))
    names = {"artist": _plain(song.get("artist")), "title": _plain(song.get("title"))}
    song = {**song, **names}
    hook = _plain(hook)
    title = ""
    if platform == "youtube":
        taken = {str(t).lower() for t in used or ()}
        tries = (_youtube_title(song, hook, seed + i) for i in range(80))
        title = next((t for t in tries if t.lower() not in taken), _youtube_title(song, hook, seed))

    # Each site gets different words for the same video.
    turn = seed + 10 * (_ORDER.index(platform) if platform in _ORDER else 0)
    tags = _hashtags(platform, song, turn)
    text, gap = _body(names, hook, turn)
    link = _link(song.get("link")) if platform == "facebook" else ""
    if link:
        lead = _LINK_LINES[turn % len(_LINK_LINES)] if names["title"] else "{link}"
        lead = lead.replace("{title}", _short(names["title"], 80)).replace("{link}", link)
        text, gap = f"{text}\n\n{lead}", "\n\n"
    return {"title": title, "caption": text + gap + tags}


def _body(names: dict, hook: str, turn: int) -> tuple[str, str]:
    """The part above the hashtags, and what separates it from them."""
    artist, title = _short(names["artist"], 80), _short(names["title"], 80)
    line = _LINES[turn % len(_LINES)]
    layout, gap = _LAYOUTS[turn % len(_LAYOUTS)]
    if "{hook}" in layout and title.lower() in hook.lower():  # no hook, or it names the song
        layout = "{hook}\n{line}"
    if not title or ("{artist}" in layout and not artist) or ("{hook}" in layout and not hook):
        layout = "{line}"
    if layout.startswith("{title}.") or (layout.startswith("{line}") and turn % 3 == 0):
        line = _sentence(line)  # people are not consistent about capitals either
    parts = {"line": line, "title": title, "artist": artist, "hook": hook,
             "name": " - ".join(filter(None, [artist, title]))}
    # One pass, so braces inside someone's song title are left alone.
    return re.sub(r"\{(\w+)\}", lambda m: parts[m[1]], layout), gap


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
