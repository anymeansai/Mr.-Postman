"""Draws what lies on top of the pictures: the texts and the artwork.

All sizes are written in units: a frame is 1080 x 1920 of them, however many pixels it has.
Everything is drawn at double size and shrunk, which is what makes the edges smooth.

There is one way to draw each thing, `_draw_text` and `_draw_art`: a window of any size that knows where the middle of the
thing is. The pictures for the editor and the ones in the video both come from it, so they are the same.
"""

import io
import math
import os
import re
import unicodedata
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageCms, ImageColor, ImageDraw, ImageFilter, ImageFont, ImageOps, UnidentifiedImageError

from . import layers
from .ff import FFError

FONTS = Path(__file__).parent / "fonts"
SAFE = (90, 230, 890, 1380)      # the room for the words. They stand in the middle of the picture, so wide ones reach 50 further
COMPACT = 530                    # how tall a hook should get, unless that makes a long one too small to read
BESIDE, FLAT = (90, 0, 890, 302), 150    # the room above and below the artwork, and how tall a text there should get in the same way
WIDE, TALL = 1080, 1920
AIR = 1 / 64                     # how near the edge of the picture the words at the artwork can come, as a share of it
SS = 2                           # drawing scale
MOST = 10e6                      # pixels of one drawing. Only huge things need more, and those get less than double size
Image.MAX_IMAGE_PIXELS = 400_000_000  # labels ask for huge covers; Pillow's default refuses them


@dataclass(frozen=True)
class Style:
    font: str
    biggest: int
    line: float                  # line height, as a share of the text size
    pad_x: float = 0.0           # room around the letters, as a share of the text size
    pad_y: float = 0.0
    upper: bool = False
    stroke: float = 0.0          # the edge around the letters
    spill: tuple = (0.36, 0.24)  # how far the shadow or the glow comes out, sideways and up, all of these as a share of the
                                 # text size. No more than needed: the editor draws its frame there
    hang: float = 0.07           # how far a line hangs into the one below: a g ends about there, and a tall letter begins


STYLES = {
    "outline": Style("ArchivoBlack-Regular.ttf", 108, 1.10, 0.10, 0.10, stroke=0.085),
    "white_box": Style("ArchivoBlack-Regular.ttf", 76, 1.42, 0.38, 0.0, spill=(0.45, 0.45), hang=-0.03),
    "black_box": Style("Poppins-ExtraBoldItalic.ttf", 82, 1.38, 0.38, 0.0, spill=(0.45, 0.45), hang=-0.03),
    "big_center": Style("Anton-Regular.ttf", 330, 1.10, 0.05, 0.05, upper=True, stroke=0.018, spill=(0.28, 0.24)),
    "plain": Style("ArchivoBlack-Regular.ttf", 104, 1.12, 0.06, 0.06, spill=(0.34, 0.24)),
    "neon": Style("Poppins-ExtraBoldItalic.ttf", 104, 1.18, 0.10, 0.06, spill=(0.44, 0.34)),
}
NEON = "#ff2e93"
WHITE, BLACK = (255, 255, 255), (8, 8, 10)
SMALLEST = 30
READABLE = 54
# Only for letters our own fonts do not have (Cyrillic, Japanese, ...).
OTHER_FONTS = (
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf", "/Library/Fonts/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    # On a phone every kind of writing has a file of its own.
    "/system/fonts/Roboto-Regular.ttf", "/system/fonts/NotoSansHebrew-Bold.ttf", "/system/fonts/NotoNaskhArabic-Bold.ttf",
    "/system/fonts/NotoSansCJK-Regular.ttc",
)


@lru_cache(maxsize=256)
def _font(path: str, size: float) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.BASIC)


@lru_cache(maxsize=4096)
def _has(path: str, char: str) -> bool:
    """Does the font have this letter? Missing ones all draw the same "empty box" shape."""
    font = _font(path, 40)
    return font.getmask(char).getbbox() is not None and bytes(font.getmask(char)) != bytes(font.getmask("\U0010fffe"))


def _clean(text: str, style: Style) -> tuple[str, str]:
    """The text without emoji or symbols that can't be drawn, and the font file to draw it with."""
    text = unicodedata.normalize("NFC", text or "")
    text = "".join(c for c in text if c.isspace() or unicodedata.category(c)[0] in "LNPM" or c in "+=<>|~$€£°×÷^`\u200c")
    if style.upper:
        text = text.upper()
    letters = {c for c in text if c.isalnum()}
    options = [str(FONTS / style.font), *(str(FONTS / s.font) for s in STYLES.values()), *(f for f in OTHER_FONTS if Path(f).exists())]
    font = max(options, key=lambda f: sum(_has(f, c) for c in letters))  # the first one wins a tie: the style's own font
    lines = [" ".join("".join(c for c in line if c.isspace() or c == "\u200c" or _has(font, c)).split()) for line in text.splitlines()]
    # The half-space of Persian (200c) is never seen itself, but the letters on both sides of it must not join.
    return _join("\n".join(lines).strip("\n"), font).replace("\u200c", ""), font


# ---------------------------------------------------------------- Hebrew and Arabic

# Pillow only knows how these are written when the Mac has a library called FriBiDi, and a Mac does not come with it.

MIRROR = str.maketrans("()[]{}<>«»‹›", ")(][}{><»«›‹")


@lru_cache(maxsize=1)
def _shapes() -> dict:
    """Arabic letter (or "\u0644" with an alef) -> its shape on its own and at the start, middle and end of a word."""
    shapes = {"\u0640": dict.fromkeys(("isolated", "initial", "medial", "final"), "\u0640")}
    for char in map(chr, (*range(0xFB50, 0xFBFF + 1), *range(0xFE80, 0xFEFC + 1))):
        form, *letters = unicodedata.decomposition(char).split() or [""]
        if form:
            shapes.setdefault("".join(chr(int(x, 16)) for x in letters), {})[form.strip("<>")] = char
    return shapes


def _kind(char: str) -> str:
    """Which way a character runs. L or R: a letter. A: an Arabic one. N, M: a digit, western or Arabic.
    s, c, t: what can belong to a number, like - : %. o: anything else."""
    kinds = {"L": "L", "R": "R", "AL": "A", "EN": "N", "AN": "M", "ES": "s", "CS": "c", "ET": "t"}
    return kinds.get(unicodedata.bidirectional(char), "o")


def _join(text: str, face: str) -> str:
    """Arabic letters in the shape that joins them to their neighbours."""
    if not {"R", "A"} & set(map(_kind, text)):
        return text
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")  # vowel marks: hard to place, and rarely written
    shapes, out = _shapes(), []
    letters = re.findall("\u0644[\u0622\u0623\u0625\u0627]|.", text, re.S)
    for before, letter, after in zip(["", *letters], letters, [*letters[1:], ""]):
        mine = shapes.get(letter, {})
        start = "final" in mine and "initial" in shapes.get(before, {})
        end = "initial" in mine and "final" in shapes.get(after, {})
        shape = mine.get(("isolated", "initial", "final", "medial")[2 * start + end])
        out.append(shape if shape and _has(face, shape) else letter)
    return "".join(out)


def _side(text: str) -> str:
    """R when this is a right-to-left text, else L. Its first letter decides."""
    return next(("L" if k == "L" else "R" for k in map(_kind, text) if k in "LRA"), "L")


def _drawn(line: str, side: str) -> str:
    """The characters of a line in the order they stand from left to right: the Unicode rules (UAX 9) for plain text."""
    run = "".join(map(_kind, line))
    if side == "L" and not {"R", "A", "M"} & set(run):
        return line

    def digits_after(letter: str, digit: str, become: str) -> str:  # the last letter before a digit counts
        return re.sub(f"(?<={letter})[^LRA]+", lambda m: m[0].replace(digit, become), side + run)[1:]

    run = digits_after("A", "N", "M").replace("A", "R")
    run = re.sub("(?<=N)[sc](?=N)", "N", run)
    run = re.sub("(?<=M)c(?=M)", "M", run)
    run = re.sub("t+(?=N)|(?<=N)t+", lambda m: "N" * len(m[0]), run)
    run = re.sub("[sct]", "o", run)
    run = digits_after("L", "N", "L")

    way, way_of, opened, pairs = list(run), {"L": "L", "R": "R", "N": "R", "M": "R"}, [], []
    for i, c in enumerate(line):
        if c in "([{":
            opened.append(i)
        elif c in ")]}" and (match := [o for o in opened if line[o] == c.translate(MIRROR)]):
            pairs.append((match[-1], i))
            opened = [o for o in opened if o < match[-1]]
    for a, z in sorted(pairs):  # both brackets of a pair run the same way
        inside = {way_of[x] for x in way[a + 1:z] if x != "o"}
        if inside:
            before = next((way_of[x] for x in reversed(way[:a]) if x != "o"), side)
            way[a] = way[z] = side if side in inside else before

    def between(m) -> str:  # spaces and signs go with the letters around them
        return m[1] + (way_of[m[1]] if way_of[m[1]] == way_of[m[3]] else side) * len(m[2])
    run = re.sub("([^o])(o+)(?=([^o]))", between, side + "".join(way) + side)[1:-1]

    def turn(text: str, run: str) -> str:  # last piece first; our own words and numbers stay as they are
        pieces = [(p[0][0], text[p.start():p.end()]) for p in re.finditer("R+|[^R]+", run)]
        return "".join(piece[::-1].translate(MIRROR) if kind == "R" else piece for kind, piece in reversed(pieces))
    if side == "R":
        return turn(line, run)
    return "".join(turn(line[p.start():p.end()], p[0]) for p in re.finditer("L+|[^L]+", run))


# ---------------------------------------------------------------- the hook


def _wrap(text: str, font, width: float, split: bool) -> list[str] | None:
    """Breaks text into lines no wider than width. None if a word is too long and may not be split."""
    lines = []
    for part in text.split("\n"):
        line = ""
        for word in part.split(" "):
            if font.getlength(f"{line} {word}".strip()) <= width:
                line = f"{line} {word}".strip()
                continue
            if line:
                lines.append(line)
            if font.getlength(word) > width and not split:
                return None
            while font.getlength(word) > width:
                cut = max(1, next(i for i in range(len(word), -1, -1) if font.getlength(word[:i]) <= width))
                lines.append(word[:cut])
                word = word[cut:]
            line = word
        lines.append(line)  # an empty one is a gap that somebody made
    return lines


def _fit(text: str, face: str, style: Style, box, whole: bool) -> tuple[list[str], int]:
    """The biggest text that fits the box. whole: lines that somebody typed stay whole while that can be read. Words are only
    split, or dropped at the end, when nothing else works."""
    room_w, room_h, typed = box[2] - box[0], box[3] - box[1], whole * text.count("\n")

    def lines_at(size: int, split: bool, most: int) -> list[str] | None:
        lines = _wrap(text, _font(face, size), room_w - 2 * style.pad_x * size, split)
        return lines if lines and len(lines) <= most and (len(lines) * style.line + 2 * style.pad_y) * size <= room_h else None

    while True:
        for split, most, least in ((False, typed and typed + 1, READABLE), (False, 999, SMALLEST), (True, 999, SMALLEST)):
            if not lines_at(least, split, most):
                continue
            size, too_big = least, style.biggest + 1
            while too_big - size > 1:
                mid = (size + too_big) // 2
                size, too_big = (mid, too_big) if lines_at(mid, split, most) else (size, mid)
            lines, font = lines_at(size, split, most), _font(face, size)
            low, high = 0.0, room_w - 2 * style.pad_x * size  # squeeze the lines to even lengths: no lonely last word
            while high - low > 4:
                mid = (low + high) / 2
                tight = _wrap(text, font, mid, split)
                low, high = (low, mid) if tight and len(tight) <= len(lines) else (mid, high)
            return _wrap(text, font, high, split), size
        text = text.rstrip("…")[: int(len(text) * 0.9)].rstrip() + "…"


def _blob(mask: Image.Image, radius: float) -> Image.Image:
    """Rounds every corner of a shape, the inner ones too, so stacked boxes melt into one."""
    soft = mask.filter(ImageFilter.GaussianBlur(radius))
    return soft.point([max(0, min(255, round((v - 127.5) * 8 + 127.5))) for v in range(256)])


def _layer(mask: Image.Image, colour, strength: float = 1.0) -> Image.Image:
    out = Image.new("RGBA", mask.size, (*colour, 0))
    out.putalpha(mask if strength == 1 else mask.point([round(v * strength) for v in range(256)]))
    return out


def _shadow(mask: Image.Image, blur: float, drop: float, strength: float, colour=(0, 0, 0)) -> Image.Image:
    small = mask.resize((mask.width // 8, mask.height // 8), Image.BOX)  # a blur this soft needs no detail
    small = small.filter(ImageFilter.GaussianBlur(blur / 8)).resize(mask.size, Image.BICUBIC)
    fallen = Image.new("L", mask.size, 0)
    fallen.paste(small, (0, round(drop)))
    return _layer(fallen, colour, strength)


def _light(colour) -> float:
    """How bright a colour is for the eye, 0 to 1."""
    r, g, b = ((v / 255) ** 2.2 for v in colour)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


@dataclass(frozen=True)
class _Block:
    """A text at size 1: its lines and how big they are. Scaling only makes this bigger, so no word ever jumps to another line."""
    style: str
    face: str
    lines: tuple                 # as they stand from left to right
    size: int
    widths: tuple
    wide: float                  # all of it, in units, without the shadow
    tall: float
    side: str = "L"              # R: it is read from the right


@lru_cache(maxsize=256)
def _block(text: str, style_name: str, pos: str, box: tuple, whole: bool = True) -> _Block | None:
    style = STYLES[style_name]
    text, face = _clean(text, style)
    if not text:
        return None
    if not whole:
        text = re.sub("\n+", "\n", text)
    lines, size = _fit(text, face, style, (*box[:3], min(box[3], box[1] + (FLAT if pos in layers.ENDING else COMPACT))), whole)
    if (style_name, pos) == ("big_center", "center") or size < READABLE:
        lines, size = _fit(text, face, style, box, whole)
    side = _side(text)
    lines = tuple(_drawn(line, side) for line in lines)
    widths = tuple(_font(face, size * SS).getlength(line) / SS for line in lines)
    return _Block(style_name, face, lines, size, widths, max(widths) + 2 * style.pad_x * size,
                  (len(lines) * style.line + 2 * style.pad_y) * size, side)


def _draw_text(block: _Block, colour: str | None, px: float, at: tuple, canvas: tuple, ss: int = SS) -> Image.Image:
    """A window of `canvas` pixels with the text in it. `at`: where its middle is. px: pixels for a unit, its own size counted in."""
    style, size, f = STYLES[block.style], block.size, _finer(px, canvas, ss)
    u = px * f                                               # what is drawn for one unit
    wide, tall = (math.ceil(n * f / 8) * 8 for n in canvas)  # steps of 8 keep the shadow the same, wherever the window is
    middle, top = round(at[0] * f, 3), round(at[1] * f - block.tall * u / 2, 3)
    step, em = style.line * size * u, size * u
    font = _font(block.face, em)
    cap = -_font(block.face, size * SS).getbbox("H", anchor="ls")[1] * u / SS
    base = [top + style.pad_y * em + step * i + (step + cap) / 2 for i in range(len(block.lines))]
    own = ImageColor.getrgb(colour) if colour else None
    dark = own is not None and _light(own) < 0.05             # dark letters in a black edge are a black patch, so then the edge is white

    def letters(**how) -> Image.Image:
        mask = Image.new("L", (wide, tall), 0)
        pen = ImageDraw.Draw(mask)
        for line, y in zip(block.lines, base):
            pen.text((middle, y), line, fill=255, font=font, anchor="ms", **how)
        return mask

    ink, layers = letters(), []
    if block.style == "plain":
        behind = WHITE if dark else (0, 0, 0)
        layers = [_shadow(ink, em * 0.05, em * 0.03, 0.55, behind), _shadow(ink, em * 0.17, em * 0.05, 0.75, behind), _layer(ink, own or WHITE)]
    elif block.style == "neon":
        own = own or ImageColor.getrgb(NEON)
        pale = tuple(round(v + (255 - v) * 0.86) for v in own)
        core = ink.filter(ImageFilter.GaussianBlur(em * 0.035)).point([max(0, min(255, round((v - 150) * 3.2))) for v in range(256)])
        layers = [_shadow(ink, em * 0.24, em * 0.03, 0.5), _shadow(ink, em * 0.24, 0, 1, own), _shadow(ink, em * 0.09, 0, 1, own),
                  _layer(ink, own), _layer(ImageChops.multiply(core, ink), pale)]
    elif style.stroke:
        around = round(style.stroke * size * SS) * u / SS
        edge = letters(stroke_width=around, stroke_fill=255)
        layers = [_shadow(edge, em * 0.16, em * 0.05, 0.75), _layer(edge, WHITE if dark else (0, 0, 0)), _layer(ink, own or WHITE)]
    else:
        halves = [x * u / 2 + style.pad_x * em if x else 0 for x in block.widths]
        for _ in halves:  # boxes of nearly the same width look like a mistake: make them the same
            for i in range(1, len(halves)):
                if halves[i] and halves[i - 1] and abs(halves[i] - halves[i - 1]) < em * 0.45:
                    halves[i] = halves[i - 1] = max(halves[i], halves[i - 1])
        slab = Image.new("L", (wide, tall), 0)
        pen = ImageDraw.Draw(slab)
        for i, half in enumerate(halves):
            if half:
                pen.rectangle((middle - half, top + step * i, middle + half, top + step * (i + 1)), fill=255)
        slab = _blob(slab, em * 0.17)
        own = own or (BLACK if block.style == "black_box" else WHITE)
        layers = [_shadow(slab, em * 0.3, em * 0.08, 0.35), _layer(slab, own), _layer(ink, BLACK if _light(own) > 0.3 else WHITE)]
    art = layers[0]
    for layer in layers[1:]:
        art.alpha_composite(layer)
    across, up = (n * size * px for n in style.spill)
    return _ended(_shrunk(art, f, canvas), at, block.wide * px / 2 + across, block.tall * px / 2 + up, up * 0.4)


def _finer(px: float, canvas: tuple, ss: int) -> float:
    """How many pixels are drawn for each one that is asked for."""
    f = ss * max(1, 1 / px)
    return f if canvas[0] * canvas[1] * f * f <= MOST else max(1, min(f, math.sqrt(MOST / canvas[0] / canvas[1])))


def _shrunk(img: Image.Image, f: float, canvas: tuple) -> Image.Image:
    return img.resize(canvas, Image.LANCZOS, (0, 0, canvas[0] * f, canvas[1] * f)) if f != 1 else img.crop((0, 0, *canvas))


def _ended(img: Image.Image, at: tuple, half_w: float, half_h: float, soft: float) -> Image.Image:
    """Lets the shadow run out before the edge of the picture, however far it would reach by itself."""
    def share(n, middle, half):
        x = np.arange(n) + 0.5
        return ((half - np.abs(x - middle)) / soft).clip(0, 1)
    fade = np.outer(share(img.height, at[1], half_h), share(img.width, at[0], half_w))
    if fade.min() < 1:
        img.putalpha(Image.fromarray(np.rint(np.asarray(img.getchannel("A")) * fade).astype(np.uint8)))
    return img


# ---------------------------------------------------------------- cover art

@dataclass(frozen=True)
class Card:
    size: int                    # longest side
    middle: tuple                # where its centre goes
    radius: int = 0
    border: int = 0
    tilt: float = 0.0
    hook_box: tuple = SAFE       # room left for the hook, centred over the cover


CARDS = {
    "corner": Card(250, (540, 1235), radius=30, hook_box=(190, 230, 890, 1060)),
    "center": Card(700, (540, 980), radius=36, hook_box=(190, 230, 890, 590)),
    "endcard": Card(780, (540, 980), radius=20, hook_box=(190, 230, 890, 550)),
    "poster": Card(560, (540, 1010), border=22, tilt=4.0, hook_box=(190, 230, 890, 650)),
}


ART_SPILL = 0.085                # how far the shadow of the artwork comes out, as a share of its size


def open_cover(path, side: int, what: str = "cover art", whole: bool = False) -> Image.Image:
    """The cover as plain sRGB, no bigger than needed. Handles CMYK, print and phone colour profiles, and transparency."""
    name = Path(path).name
    if not Path(path).is_file():
        raise FFError(f"The {what} “{name}” is not there any more. Add the {what.split()[0]} again.")
    try:
        img = Image.open(path)
        img.draft("RGB", (side * 2, side * 2))  # lets a giant jpg load small and fast
        profile = img.info.get("icc_profile")
        img = ImageOps.exif_transpose(img)
        if img.mode.startswith("I") or img.mode == "F":  # 16 bit png or tiff
            high = img.convert("F").getextrema()[1]
            white = 1 if img.mode == "F" else 65535 if high > 255 else 255  # not the brightest spot: a dark cover stays dark
            img = img.convert("F").point(lambda v: v * (255 / max(high, white))).convert("L")
        clear = img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info
        alpha = img.convert("RGBA").getchannel("A") if clear else None
        if img.mode in ("P", "PA", "LA", "RGBA", "1"):
            img = img.convert("RGB")
        img.thumbnail((side * 2, side * 2), Image.LANCZOS)
        if profile:
            try:
                srgb = ImageCms.createProfile("sRGB")
                img = ImageCms.profileToProfile(img, ImageCms.ImageCmsProfile(io.BytesIO(profile)), srgb, outputMode="RGB")
            except (ImageCms.PyCMSError, OSError, ValueError):
                pass  # a broken profile: the plain colours are close enough
        img = img.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise FFError(f"The {what} “{name}” can't be opened. Save it as a JPG or PNG and add it again.", repr(e))
    if alpha is not None and alpha.getextrema()[0] < 255:  # put see-through art on whichever background it shows up on
        alpha = alpha.resize(img.size, Image.LANCZOS)
        seen = img.convert("L").resize((64, 64)), alpha.resize((64, 64))
        weight = sum(seen[1].tobytes()) or 1
        light = sum(a * b for a, b in zip(seen[0].tobytes(), seen[1].tobytes())) / weight
        room = max(img.width, img.height // 2), max(img.height, img.width // 2)  # a wide logo is never cut below
        back = Image.new("RGB", room, (245, 245, 245) if light < 90 else (14, 14, 16))
        back.paste(img, ((back.width - img.width) // 2, (back.height - img.height) // 2), alpha)
        img = back
    if max(img.size) > 2 * min(img.size) and not whole:  # a very long banner would be a thin strip: keep its middle
        short = min(img.size)
        img = ImageOps.fit(img, (min(img.width, 2 * short), min(img.height, 2 * short)))
    return img


@lru_cache(maxsize=4)
def _kept_cover(path: str, changed: int, side: int) -> Image.Image:
    return open_cover(path, side)


def _artwork(path, side: int) -> Image.Image:
    """Opening a big picture takes a while, and while somebody scales the artwork it is needed again and again."""
    changed = os.stat(path).st_mtime_ns if os.path.isfile(path) else 0
    return _kept_cover(str(path), changed, side)


def _card_size(card: Card, path) -> tuple[float, float]:
    """How wide and tall the artwork is in its layout, in units, border and tilt and all. A square one when it is gone."""
    try:
        w, h = _artwork(path, card.size * SS).size
    except FFError:
        w = h = 1
    w, h = (n * card.size / max(w, h) + 2 * card.border for n in (w, h))
    cos, sin = math.cos(math.radians(card.tilt)), math.sin(math.radians(card.tilt))
    return w * cos + h * sin, w * sin + h * cos


def _draw_art(path, layout: str, px: float, at: tuple, canvas: tuple, ss: int = SS) -> Image.Image:
    """A window of `canvas` pixels with the artwork in it, like _draw_text."""
    card = CARDS[layout]
    f = max(min(_finer(px, canvas, ss), 1.4 * math.sqrt(MOST) / card.size / px), 1)
    u = px * f
    side = card.size * u
    img = _artwork(path, card.size * SS * 2 ** max(0, math.ceil(math.log2(side / card.size / SS) - 1e-6)))
    scale = side / max(img.size)
    img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
    mask = Image.new("L", img.size, 255)
    if card.radius:
        mask = Image.new("L", img.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, img.width - 1, img.height - 1), card.radius * u, fill=255)
    if card.border:
        img = ImageOps.expand(img, round(card.border * u), (252, 252, 250))
        mask = Image.new("L", img.size, 255)
    piece = img.convert("RGBA")
    piece.putalpha(mask)
    if card.tilt:
        piece = ImageOps.expand(piece, 4, (252, 252, 250, 0)).rotate(card.tilt, Image.BICUBIC, expand=True)

    whole = Image.new("RGBA", tuple(math.ceil(n * f / 8) * 8 for n in canvas), (0, 0, 0, 0))
    whole.paste(piece, (round(at[0] * f - piece.width / 2), round(at[1] * f - piece.height / 2)))
    art = _shadow(whole.getchannel("A"), side * 0.055, side * 0.03, 0.6)
    art.alpha_composite(whole)
    spill, (w, h) = ART_SPILL * card.size * px, _card_size(card, path)
    return _ended(_shrunk(art, f, canvas), at, w * px / 2 + spill, h * px / 2 + spill, spill * 0.6)


# ---------------------------------------------------------------- where things are, and how they lie on the picture

def _shape(thing: dict, kind: str, cover=None, box: tuple | None = None):
    """What there is to draw, where its middle is by itself, and how big it is with its shadow: all in units, at size 1.
    None for the first when there is nothing. box: the room that 1.1 had for the words, and then its lines too."""
    if kind == "art":
        card = CARDS.get(thing.get("layout"))
        if not card or not cover:
            return None, (WIDE / 2, TALL / 2), (0, 0)
        w, h = _card_size(card, cover)
        return thing["layout"], card.middle, tuple(n + 2 * ART_SPILL * card.size for n in (w, h))
    style_name, pos = thing.get("style") if thing.get("style") in STYLES else "outline", thing.get("pos") or "top"
    whole, box = not box, box or (BESIDE if pos in layers.ENDING else SAFE)
    box = (box[0] + 1, box[1] + 1, box[2] - 1, box[3] - 1)  # smoothing the edges can add a pixel
    block = _block(thing.get("text") or "", style_name, pos, box, whole)
    wide, tall = (block.wide, block.tall) if block else (0, STYLES[style_name].biggest)
    top = {"top": box[1], "bottom": box[3] - tall}.get(pos, (box[1] + box[3] - tall) / 2)     # above and below: see stood
    # In the middle, however wide. Up to 1.5 wide ones went to the left, to stay out of the way of buttons that begin further out.
    middle = WIDE / 2 if whole else min(WIDE / 2, box[2] - wide / 2), top + tall / 2
    if not block:
        return None, middle, (0, 0)
    across, up = STYLES[style_name].spill
    return block, middle, (wide + 2 * across * block.size, tall + 2 * up * block.size)


def _place(thing: dict, middle: tuple) -> tuple[float, float]:
    return tuple(m if thing.get(k) is None else thing[k] * n for k, m, n in zip("xy", middle, (WIDE, TALL)))


def stood(thing: dict, plan: dict) -> dict:
    """A text right above or right below the artwork, with its x and y filled in where nobody moved it. It goes where the
    artwork goes, and touches it: there is air of its own around the letters. Anything else stays as it is."""
    if thing.get("pos") not in layers.ENDING:
        return thing
    x, y, half = _next_to_art(thing, plan)
    by_itself = {"x": x, "y": min(max(half, y), 1 - half)}
    return {**thing, **{k: v for k, v in by_itself.items() if thing.get(k) is None}}


def beside(thing: dict, plan: dict) -> dict:
    """For the page, while the artwork is pulled or either of them gets bigger. free: how high the words would be if the picture
    had no end. rise, half: how far the edge of the artwork is from its middle at size 1, and that of the words as they are."""
    if thing.get("pos") not in layers.ENDING:
        return {}
    _, y, half = _next_to_art(thing, plan)
    cover = plan.get("cover") or {}
    layout, _, _ = _shape(cover, "art", plan.get("cover_path"))
    return {"free": y, "half": half - AIR, "rise": _card_size(CARDS[layout], plan["cover_path"])[1] / 2 / TALL if layout else 0}


def _next_to_art(thing: dict, plan: dict) -> tuple[float, float, float]:
    """x and y of a text that stands right at the artwork, and how far its middle has to stay from the edge of the picture. With
    artwork that fills the picture the words lie on it."""
    side = {"above": -1, "below": 1}[thing["pos"]]
    cover, path = plan.get("cover") or {}, plan.get("cover_path")
    layout, middle, _ = _shape(cover, "art", path)
    x, y = _place(cover, middle) if layout else CARDS["endcard"].middle
    high = _card_size(CARDS[layout], path)[1] * (cover.get("size") or 1) if layout else 0
    block = _shape(thing, "text")[0]
    tall = (block.tall if block else FLAT) * (thing.get("size") or 1)
    return x / WIDE, (y + side * (high + tall) / 2) / TALL, tall / 2 / TALL + AIR


def placed(thing: dict, plan: dict, kind: str = "text") -> dict:
    """Where a text or the artwork is: its middle, and how wide and tall its picture is before it is turned."""
    thing = stood(thing, plan)
    _, middle, (w, h) = _shape(thing, kind, plan.get("cover_path"))
    (x, y), size = _place(thing, middle), thing.get("size") or 1
    return {"x": x / WIDE, "y": y / TALL, "w": w * size / WIDE, "h": h * size / TALL}


def meets(text: dict, plan: dict) -> bool:
    """Do these words lie on the artwork? Their shadows and the air above and below the letters may. Nothing counts as turned."""
    text, cover, path = stood(text, plan), plan.get("cover") or {}, plan.get("cover_path")
    (block, at, _), (layout, middle, _) = _shape(text, "text"), _shape(cover, "art", path)
    if not block or not layout:
        return False
    sizes = zip((block.wide, block.tall - .3 * block.size), _card_size(CARDS[layout], path))
    return all(abs(a - b) < (m * (text.get("size") or 1) + n * (cover.get("size") or 1)) / 2
               for a, b, (m, n) in zip(_place(text, at), _place(cover, middle), sizes))


def stood_aside(plan: dict) -> bool:
    """Did 1.2 to 1.5 put words of this video a bit to the left of the middle, because they were wide?"""
    if "x" not in (plan.get("hook") or {}):
        return False  # from before 1.2: those are drawn their own way
    wide = lambda thing: text[0].wide if (text := _shape(thing, "text"))[0] else 0
    return any(thing.get("x") is None and wide(thing) > 2 * (SAFE[2] - 1 - WIDE / 2) for thing in layers.texts(plan))


def without_room(text: dict, box: tuple) -> dict:
    """Up to 1.1 the words had a smaller room next to the artwork. The same words, just as they looked in it, said the way of
    today: how big, where, and with a new line where they had one."""
    (old, (x, y), _), (now, middle, _) = _shape(text, "text", box=box), _shape(text, "text")
    if not old or (old, x, y) == (now, *middle):
        return text
    words, room = text["text"].split(), [len(line.split()) for line in old.lines]
    drawn = [bool(_clean(word, STYLES[old.style])[0]) for word in words]     # an emoji is not
    if old.lines != now.lines and sum(drawn) == sum(room):                   # not when a word was cut in two
        typed = ""
        for word, seen in zip(words, drawn):
            if seen and not room[0]:
                room, typed = room[1:], typed + "\n"
            room[0] -= seen
            typed += word if typed[-1:] in ("", "\n") else " " + word
        text = {**text, "text": typed}
        now = _shape(text, "text")[0]
    return {**text, "size": round(min(old.tall / now.tall, old.wide / now.wide), 4), "x": round(x / WIDE, 4), "y": round(y / TALL, 4)}


def steps(text: dict) -> dict:
    """What comes into sight with each letter, and with each word, while the text is being written: a rectangle of its upright
    picture (text_png) as [top, bottom, left, right], in shares of it and in the order they come. Together they are all of the
    picture: what is first or last reaches out to its edge, over the shadow."""
    (block, _, (wide, tall)), out = _shape(text, "text"), {"letters": [], "words": []}
    if not block:
        return out
    style, font = STYLES[block.style], _font(block.face, block.size * SS)
    rows = [(i, line) for i, line in enumerate(block.lines) if line]     # a gap belongs to the line above it
    first = (tall - block.tall) / 2 + (style.pad_y + style.hang) * block.size
    tops = [0, *((first + i * style.line * block.size) / tall for i, _ in rows[1:]), 1]
    for (i, line), top, bottom in zip(rows, tops, tops[1:]):
        # Where each letter begins and ends. Between two words the edge is in the middle of the space.
        ends = [(font.getlength(line[:k]), font.getlength(line[:k + 1])) for k, letter in enumerate(line) if letter != " "]
        begin = (wide - block.widths[i]) / 2
        edges = [0, *((begin + (a[1] + b[0]) / 2 / SS) / wide for a, b in zip(ends, ends[1:])), 1]
        letters = [[round(n, 4) for n in (top, bottom, *sides)] for sides in zip(edges, edges[1:])]
        words, rest = [], iter(letters)
        for word in line.split():
            mine = [next(rest) for _ in word]
            words.append([*mine[0][:3], mine[-1][3]])
        way = -1 if block.side == "R" else 1
        out["letters"] += letters[::way]
        out["words"] += words[::way]
    return out


def cut(text: dict, parts: list, w: int, h: int, box: tuple) -> Image.Image:
    """White where these parts of the picture of a text (see steps) lie on a frame of w x h pixels. box: the piece of the
    frame that is wanted."""
    at, turn = placed(text, {}), math.radians(text.get("turn") or 0)
    cos, sin = math.cos(turn), math.sin(turn)
    mask = Image.new("L", ((box[2] - box[0]) * SS, (box[3] - box[1]) * SS), 0)
    pen = ImageDraw.Draw(mask)
    for top, bottom, left, right in parts:
        corners = [((x - 0.5) * at["w"] * w, (y - 0.5) * at["h"] * h) for x, y in ((left, top), (right, top), (right, bottom), (left, bottom))]
        pen.polygon([((at["x"] * w + x * cos - y * sin - box[0]) * SS, (at["y"] * h + x * sin + y * cos - box[1]) * SS) for x, y in corners], fill=255)
    block = _shape(text, "text")[0]                      # up to the edge the shadow gets less, or it ends in a straight line
    soft = block.size * (text.get("size") or 1) * w / WIDE * (.06 if text.get("anim") == "words" else .015)
    return mask.reduce(SS).filter(ImageFilter.GaussianBlur(soft)).point([max(0, 2 * v - 255) for v in range(256)])


def _drawn_thing(what, thing: dict, cover, px: float, at: tuple, canvas: tuple, ss: int = SS) -> Image.Image:
    if isinstance(what, _Block):
        return _draw_text(what, thing.get("color"), px, at, canvas, ss)
    return _draw_art(cover, what, px, at, canvas, ss)


def _cut_out(thing: dict, kind: str, k: float, cover=None) -> Image.Image:
    what, _, (w, h) = _shape(thing, kind, cover)
    if not what:
        return Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    px = k * (thing.get("size") or 1)
    px = min(px, math.sqrt(4 * MOST / w / h))              # nobody has a screen for more
    canvas = max(1, round(w * px)), max(1, round(h * px))
    return _drawn_thing(what, thing, cover, px, (canvas[0] / 2, canvas[1] / 2), canvas)


def text_png(text: dict, k: float = 1.0) -> Image.Image:
    """Only the text, cut out, k pixels for a unit of the frame. Its middle is the middle of the picture. Not turned."""
    return _cut_out(text, "text", k)


def art_png(cover_path, art: dict, k: float = 1.0) -> Image.Image:
    """The same for the artwork, in its layout."""
    return _cut_out(art, "art", k, cover_path)


def hook_png(hook: dict, w: int = 1080, h: int = 1920) -> Image.Image:
    """The words as a see-through picture the size of the frame."""
    out, there = Image.new("RGBA", (w, h), (0, 0, 0, 0)), on_frame(stood(hook, {}), "text", w, h)
    if there:
        out.paste(*there)
    return out


def on_frame(thing: dict, kind: str, w: int, h: int, cover=None, box: tuple | None = None, grow: float = 1.0,
             above: int = 0) -> tuple[Image.Image, tuple] | None:
    """The part of a frame of w x h pixels that has the thing on it, exactly as it lies there, and where that part starts.
    None when nothing of it is in sight. grow: a bit bigger or smaller, for a move. above: so many pixels over the frame
    count as in sight too, for one that comes from further down."""
    what, middle, (tw, th) = _shape(thing, kind, cover, box)
    if not what:
        return None
    k, size, turn = w / WIDE, thing.get("size") or 1, math.radians(thing.get("turn") or 0)
    x, y = (n * k for n in _place(thing, middle))
    cos, sin = math.cos(turn), math.sin(turn)
    half = [size * grow * k * n / 2 for n in (tw, th)]
    reach = abs(half[0] * cos) + abs(half[1] * sin), abs(half[0] * sin) + abs(half[1] * cos)
    # Only what can be seen is drawn, with a rim for the shadow of what is just outside. Steps of 8: see _draw_text.
    rim = 64
    x0, y0 = (math.floor(max(m - r, -rim - over) / 8) * 8 for m, r, over in zip((x, y), reach, (0, above)))
    x1, y1 = (math.ceil(min(m + r, n + rim) / 8) * 8 for m, r, n in zip((x, y), reach, (w, h)))
    if x1 <= 0 or y1 <= 0 or x0 >= w or y0 >= h:
        return None
    canvas, px = (x1 - x0, y1 - y0), k * size
    if grow == 1 and not turn:
        img = _drawn_thing(what, thing, cover, px, (x - x0, y - y0), canvas)
    else:
        img = _moved(what, thing, cover, px, (tw, th), (x - x0, y - y0), canvas, (cos / grow, sin / grow))
    seen = max(x0, 0), max(y0, -above), min(x1, w), min(y1, h)
    return img.crop((seen[0] - x0, seen[1] - y0, seen[2] - x0, seen[3] - y0)), seen[:2]


@lru_cache(maxsize=4)
def _upright(what, colour, cover, changed, px: float, canvas: tuple, ss: int) -> Image.Image:
    return _drawn_thing(what, {"color": colour}, cover, px, (canvas[0] / 2, canvas[1] / 2), canvas, ss)


def _moved(what, thing: dict, cover, px: float, size: tuple, at: tuple, canvas: tuple, lean: tuple) -> Image.Image:
    """The thing turned, or a bit bigger or smaller, from an upright picture of it. What stands still is turned at double
    size and shrunk, or its edges would show steps."""
    (cos, sin), changed = lean, os.stat(cover).st_mtime_ns if cover and os.path.isfile(cover) else 0
    far = max(math.dist(at, corner) for corner in ((0, 0), (canvas[0], 0), (0, canvas[1]), canvas)) / 0.75
    s = 2 if abs(math.hypot(cos, sin) - 1) < 1e-9 and 4 * canvas[0] * canvas[1] < MOST else 1
    source = tuple(max(2, 2 * math.ceil(min(n * px / 2, far) * s)) for n in size)
    img = _upright(what, thing.get("color"), cover, changed, px * s, source, SS // s)
    wide, tall = canvas[0] * s, canvas[1] * s
    left, top = source[0] / 2 - (at[0] * cos + at[1] * sin) * s, source[1] / 2 - (at[1] * cos - at[0] * sin) * s
    img = img.transform((wide, tall), Image.AFFINE, (cos, sin, left, -sin, cos, top), Image.BICUBIC)
    return img.reduce(s) if s > 1 else img


# ---------------------------------------------------------------- the cover of the post

def save_jpg(img: Image.Image, out_jpg, limit: int = 1_950_000) -> str:
    """Saves a picture so that it is never half there, and small enough for YouTube, which takes covers up to 2 MB."""
    for quality in (92, 86, 78, 66, 50):
        packed = io.BytesIO()
        img.save(packed, "JPEG", quality=quality)  # not `optimize`: Pillow stops with an error when that gets big
        if packed.tell() <= limit:
            break
    out = Path(out_jpg).absolute()
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(f".{out.stem}.{uuid.uuid4().hex[:8]}.part.jpg")
    try:
        part.write_bytes(packed.getvalue())
        os.replace(part, out)
    finally:
        part.unlink(missing_ok=True)
    return str(out)


def behind(img: Image.Image, w: int, h: int, small: int = 1) -> Image.Image:
    """A picture that fills the frame with a blurred and darkened copy of itself. small: that many times smaller."""
    back = ImageOps.fit(img, (w // 8, h // 8), Image.BILINEAR).filter(ImageFilter.GaussianBlur(w / 8 * 0.045))
    return back.resize((w // small, h // small), Image.BICUBIC).point([round(v * 0.55) for v in range(256)] * 3)


def hung(img: Image.Image, w: int, h: int, share: tuple) -> Image.Image:
    """A whole picture in the middle of a clear frame, no wider and taller than that share of it, with a soft shadow."""
    whole = ImageOps.contain(img, (round(w * share[0]), round(h * share[1])), Image.LANCZOS)
    mask = Image.new("L", (whole.width * SS, whole.height * SS), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1), w * 0.016 * SS, fill=255)
    piece = whole.convert("RGBA")
    piece.putalpha(mask.resize(whole.size, Image.BOX))
    front = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    front.paste(piece, ((w - whole.width) // 2, (h - whole.height) // 2))
    out = _shadow(front.getchannel("A"), w * 0.045, w * 0.02, 0.7)
    out.alpha_composite(front)
    return out


def post_cover(source_picture, out_jpg, w: int = 1080, h: int = 1920) -> str:
    """Somebody's own picture, or the artwork, as the upright picture that people see on the profile."""
    img = open_cover(source_picture, max(w, h), "picture", whole=True)
    kept = min(img.width * h, img.height * w) / max(img.width * h, img.height * w)
    if kept >= 0.7:  # upright, like a photo from a phone: fills the frame, and hardly anything is cut off
        return save_jpg(ImageOps.fit(img, (w, h), Image.LANCZOS), out_jpg)
    # Anything else sits whole in the middle, on a blurred and darkened copy of itself.
    back = behind(img, w, h)
    whole = ImageOps.contain(img, (w, h), Image.LANCZOS)
    at = ((w - whole.width) // 2, (h - whole.height) // 2)
    shape = Image.new("L", (w, h), 0)
    shape.paste(255, (*at, at[0] + whole.width, at[1] + whole.height))
    back = back.convert("RGBA")
    back.alpha_composite(_shadow(shape, w * 0.03, 0, 0.6))
    back.paste(whole, at)
    return save_jpg(back.convert("RGB"), out_jpg)
