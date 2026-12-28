"""What lies on top of the pictures: the texts and the artwork. How big, where, and from when to when.

x and y are the centre of a thing, as a share of the frame. Nothing given means: where its style or layout puts it.
"from" and "to" are a frame, nothing for the start and the end, "drop", or for a text "art": the moment the artwork comes in.
pos "above" and "below" are for the ending: right over the artwork, and right under it. Such a text goes where the artwork goes.
"""

import re

TEXT = {"style": "outline", "color": None, "pos": "top", "x": None, "y": None, "size": 1.0, "turn": 0.0, "from": None, "to": None,
        "anim": "none"}
# soft: are the pictures behind the artwork blurred and dark? None: as its layout has it, see softens.
ART = {"layout": "none", "x": None, "y": None, "size": 1.0, "turn": 0.0, "from": None, "to": None, "mixed": False, "soft": None}
FADE = {"in": 0.0, "out": 0.0}       # seconds: the music comes up at the start of the video, and goes away at its end
PLACES = ("top", "center", "bottom", "above", "below")
ENDING = ("above", "below")
ANIMS = ("none", "type", "words", "pop", "slam", "slide", "fade", "beat")     # how a text comes in, and beat: it bounces along
SOFT = ("center", "endcard")         # the layouts with soft pictures behind them, when nobody says anything
MOST_TEXTS = 5                       # besides the first one
SHORTEST = 6                         # frames: anything shorter is only a flicker
LIMITS = {"x": (0, 1), "y": (0, 1), "size": (.2, 5), "turn": (-180, 180)}


def span(thing: dict, frames: int, drop: int | None, art: int | None = None) -> tuple[int, int]:
    """The first frame it is there, and the frame after the last. What does not fit in the video (it may have become
    shorter since) is moved as little as possible, never to nothing. art: the frame the artwork comes in on."""
    def frame(at, other):
        if at in ("drop", "art"):
            return (drop if at == "drop" else art) or other               # on frame 0, or not there: as if nothing was said
        return other if at is None else at

    first = min(max(frame(thing.get("from"), 0), 0), max(0, frames - SHORTEST))
    last = min(max(frame(thing.get("to"), frames), first + SHORTEST), frames)
    return first, last


def art_from(plan: dict) -> int | None:
    """The frame the artwork comes in on, or would come in on if it was not switched off. None in a video from before 1.2."""
    cover = plan.get("cover") or {}
    return span(cover, plan["frames"], plan.get("drop_frame"))[0] if "from" in cover else None


def when(thing: dict, plan: dict) -> tuple[int, int]:
    """`span` for something in this plan."""
    return span(thing, plan["frames"], plan.get("drop_frame"), art_from(plan))


def softens(cover: dict) -> bool:
    """Are the pictures behind this artwork soft and dark?"""
    return cover.get("layout") in SOFT if cover.get("soft") is None else cover["soft"]


def texts(plan: dict) -> list[dict]:
    """All texts, the first one first. That one is always there, also when it is empty."""
    hook = {"text": "", **TEXT, **(plan.get("hook") or {}), "id": "hook"}
    if hook.pop("until", None) == "drop":                # how videos from before 1.2 say it
        hook["to"] = "drop"
    return [hook, *({**TEXT, **thing} for thing in plan.get("texts") or [])]


def changed(thing: dict, new: dict, styles=(), layouts=()) -> dict:
    """The thing after a change by hand. ValueError when that makes no sense."""
    known = TEXT.keys() | {"text"} if "layout" not in thing else ART.keys()
    if not isinstance(new, dict) or not new or set(new) - known:
        raise ValueError("nothing to change there")
    for name, value in new.items():
        if name in LIMITS:
            low, high = LIMITS[name]
            fine = value is None and name in "xy" or type(value) in (int, float) and low <= value <= high
        elif name in ("from", "to"):
            fine = value in (None, "drop", *(["art"] if "layout" not in thing else [])) or type(value) is int and value >= 0
        elif name == "color":
            fine = value is None or isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value)
        elif name == "mixed":
            fine = isinstance(value, bool)
        elif name == "soft":
            fine = value is None or isinstance(value, bool)
        elif name in ("pos", "anim"):
            fine = value in (PLACES if name == "pos" else ANIMS)
        else:
            fine = isinstance(value, str) and value in {"style": styles or (value,), "layout": layouts or (value,)}.get(name, (value,))
        if not fine:
            raise ValueError(f"{name}: {value!r}")
    return {**thing, **new}


def in_time(thing: dict, frames: int, others: int, stays: int | None = None) -> dict:
    """For another video, with that many frames. What would come when that one is over, or only flash up in its last
    second, comes as long before its end as it does here. stays: an end that is right there already."""
    at, end, by = thing.get("from"), thing.get("to"), others - frames
    if type(at) is not int or at <= others - 30:
        return thing
    return {**thing, "from": max(0, at + by), "to": max(0, end + by) if type(end) is int and end != stays else end}
