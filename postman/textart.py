"""Draws what sits on top of the footage: the hook text and the cover art.

All sizes are written for a 1080 x 1920 frame and scaled to the frame that is asked for.
Everything is drawn at double size and shrunk, which is what makes the edges smooth.
"""

import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageCms, ImageDraw, ImageFilter, ImageFont, ImageOps, UnidentifiedImageError

from .ff import FFError

FONTS = Path(__file__).parent / "fonts"
SAFE = (90, 230, 890, 1380)      # the apps put their own buttons and captions outside this
COMPACT = 530                    # how tall a hook should get, unless that makes a long one too small to read
SS = 2                           # drawing scale
Image.MAX_IMAGE_PIXELS = 400_000_000  # labels ask for huge covers; Pillow's default refuses them


@dataclass(frozen=True)
class Style:
    font: str
    biggest: int
    line: float                  # line height, as a share of the text size
    pad_x: float = 0.0           # room around the letters, as a share of the text size
    pad_y: float = 0.0
    upper: bool = False


STYLES = {
    "outline": Style("ArchivoBlack-Regular.ttf", 108, 1.10, 0.10, 0.10),
    "white_box": Style("ArchivoBlack-Regular.ttf", 76, 1.42, 0.38, 0.0),
    "black_box": Style("Poppins-ExtraBoldItalic.ttf", 82, 1.38, 0.38, 0.0),
    "big_center": Style("Anton-Regular.ttf", 330, 1.10, 0.05, 0.05, upper=True),
}
SMALLEST = 30
READABLE = 54
# Only for letters our own fonts do not have (Cyrillic, Japanese, ...).
OTHER_FONTS = (
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf", "/Library/Fonts/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)


@lru_cache(maxsize=256)
def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.BASIC)


@lru_cache(maxsize=4096)
def _has(path: str, char: str) -> bool:
    """Does the font have this letter? Missing ones all draw the same "empty box" shape."""
    font = _font(path, 40)
    return font.getmask(char).getbbox() is not None and bytes(font.getmask(char)) != bytes(font.getmask("\U0010fffe"))


def _clean(text: str, style: Style) -> tuple[str, str]:
    """The text without emoji or symbols that can't be drawn, and the font file to draw it with."""
    text = unicodedata.normalize("NFC", text or "")
    text = "".join(c for c in text if c.isspace() or unicodedata.category(c)[0] in "LNPM" or c in "+=<>|~$€£°×÷^`")
    if style.upper:
        text = text.upper()
    letters = {c for c in text if c.isalnum()}
    options = [str(FONTS / style.font), *(str(FONTS / s.font) for s in STYLES.values()), *(f for f in OTHER_FONTS if Path(f).exists())]
    font = max(options, key=lambda f: sum(_has(f, c) for c in letters))  # the first one wins a tie: the style's own font
    lines = [" ".join("".join(c for c in line if c.isspace() or _has(font, c)).split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line), font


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
        lines.append(line)
    return [line for line in lines if line]


def _fit(text: str, face: str, style: Style, box) -> tuple[list[str], int]:
    """The biggest text that fits the box. Words are only split, or dropped at the end, when nothing else works."""
    room_w, room_h = box[2] - box[0], box[3] - box[1]

    def lines_at(size: int, split: bool) -> list[str] | None:
        lines = _wrap(text, _font(face, size), room_w - 2 * style.pad_x * size, split)
        return lines if lines and (len(lines) * style.line + 2 * style.pad_y) * size <= room_h else None

    while True:
        for split in (False, True):
            if not lines_at(SMALLEST, split):
                continue
            size, too_big = SMALLEST, style.biggest + 1
            while too_big - size > 1:
                mid = (size + too_big) // 2
                size, too_big = (mid, too_big) if lines_at(mid, split) else (size, mid)
            lines, font = lines_at(size, split), _font(face, size)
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


def _shadow(mask: Image.Image, blur: float, drop: float, strength: float) -> Image.Image:
    small = mask.resize((mask.width // 8, mask.height // 8), Image.BOX)  # a blur this soft needs no detail
    small = small.filter(ImageFilter.GaussianBlur(blur / 8)).resize(mask.size, Image.BICUBIC)
    return _layer(ImageChops.offset(small, 0, round(drop)), (0, 0, 0), strength)


def hook_png(hook: dict, w: int = 1080, h: int = 1920, box: tuple | None = None) -> Image.Image:
    """The hook as a see-through picture the size of the frame. `box` narrows where it may go (1080 x 1920 units)."""
    style_name = hook.get("style") if hook.get("style") in STYLES else "outline"
    style, top = STYLES[style_name], hook.get("pos", "top") == "top"
    text, face = _clean(hook.get("text", ""), style)
    if not text:
        return Image.new("RGBA", (w, h), (0, 0, 0, 0))
    box = box or SAFE
    box = (box[0] + 1, box[1] + 1, box[2] - 1, box[3] - 1)  # smoothing the edges can add a pixel
    lines, size = _fit(text, face, style, (*box[:3], min(box[3], box[1] + COMPACT)))
    if style_name == "big_center" or size < READABLE:
        lines, size = _fit(text, face, style, box)

    font = _font(face, size * SS)
    widths = [font.getlength(line) for line in lines]
    step, pad_x = style.line * size * SS, style.pad_x * size * SS
    block_w, block_h = max(widths) + 2 * pad_x, len(lines) * step + 2 * style.pad_y * size * SS
    # In the middle of the frame when it fits there, otherwise just far enough left to clear the buttons.
    middle = min(540 * SS, box[2] * SS - block_w / 2)
    y0 = box[1] * SS if top else ((box[1] + box[3]) * SS - block_h) / 2
    cap = -font.getbbox("H", anchor="ls")[1]
    spill = size * 1.2 * SS  # room for the shadow
    strip = int(y0 - spill) // 8 * 8  # only this part of the frame is drawn; steps of 8 keep it sharp when shrunk
    y0 -= strip
    base = [y0 + style.pad_y * size * SS + step * i + (step + cap) / 2 for i in range(len(lines))]

    canvas = (1080 * SS, (int(block_h + 2 * spill) // 8 + 2) * 8)
    ink = Image.new("L", canvas, 0)
    pen = ImageDraw.Draw(ink)
    stroke = {"outline": 0.085, "big_center": 0.018}.get(style_name, 0) * size * SS
    for line, y in zip(lines, base):
        pen.text((middle, y), line, fill=255, font=font, anchor="ms")

    art = Image.new("RGBA", canvas, (0, 0, 0, 0))
    if stroke:
        edge = Image.new("L", canvas, 0)
        pen = ImageDraw.Draw(edge)
        for line, y in zip(lines, base):
            pen.text((middle, y), line, fill=255, font=font, anchor="ms", stroke_width=round(stroke), stroke_fill=255)
        art.alpha_composite(_shadow(edge, size * 0.16 * SS, size * 0.05 * SS, 0.75))
        art.alpha_composite(_layer(edge, (0, 0, 0)))
        art.alpha_composite(_layer(ink, (255, 255, 255)))
    else:
        halves = [x / 2 + pad_x for x in widths]
        for _ in halves:  # boxes of nearly the same width look like a mistake: make them the same
            for i in range(1, len(halves)):
                if abs(halves[i] - halves[i - 1]) < size * 0.45 * SS:
                    halves[i] = halves[i - 1] = max(halves[i], halves[i - 1])
        slab = Image.new("L", canvas, 0)
        pen = ImageDraw.Draw(slab)
        for i, half in enumerate(halves):
            pen.rectangle((middle - half, y0 + step * i, middle + half, y0 + step * (i + 1)), fill=255)
        slab = _blob(slab, size * 0.17 * SS)
        dark = style_name == "black_box"
        art.alpha_composite(_shadow(slab, size * 0.3 * SS, size * 0.08 * SS, 0.35))
        art.alpha_composite(_layer(slab, (8, 8, 10) if dark else (255, 255, 255)))
        art.alpha_composite(_layer(ink, (255, 255, 255) if dark else (8, 8, 10)))
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(art.resize((w, max(1, round(canvas[1] * h / (1920 * SS)))), Image.LANCZOS), (0, round(strip * h / (1920 * SS))))
    return out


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


def _open_cover(path, side: int) -> Image.Image:
    """The cover as plain sRGB, no bigger than needed. Handles CMYK, print and phone colour profiles, and transparency."""
    name = Path(path).name
    if not Path(path).is_file():
        raise FFError(f"The cover art “{name}” is not there any more. Add the cover again.")
    try:
        img = Image.open(path)
        img.draft("RGB", (side * 2, side * 2))  # lets a giant jpg load small and fast
        profile = img.info.get("icc_profile")
        img = ImageOps.exif_transpose(img)
        if img.mode.startswith("I") or img.mode == "F":  # 16 bit png or tiff
            low, high = img.convert("F").getextrema()
            img = img.convert("F").point(lambda v: v * (255 / max(high, 1 if img.mode == "F" else 256))).convert("L")
        clear = img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info
        alpha = img.convert("RGBA").getchannel("A") if clear else None
        if img.mode in ("P", "PA", "LA", "RGBA", "1"):
            img = img.convert("RGB")
        img.thumbnail((side * 2, side * 2), Image.LANCZOS)
        if profile:
            try:
                import io
                srgb = ImageCms.createProfile("sRGB")
                img = ImageCms.profileToProfile(img, ImageCms.ImageCmsProfile(io.BytesIO(profile)), srgb, outputMode="RGB")
            except (ImageCms.PyCMSError, OSError, ValueError):
                pass  # a broken profile: the plain colours are close enough
        img = img.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise FFError(f"The cover art “{name}” can't be opened. Save it as a JPG or PNG and add it again.", repr(e))
    if alpha is not None:  # put see-through art on whichever background it shows up on
        alpha = alpha.resize(img.size, Image.LANCZOS)
        seen = img.convert("L").resize((64, 64)), alpha.resize((64, 64))
        weight = sum(seen[1].tobytes()) or 1
        light = sum(a * b for a, b in zip(seen[0].tobytes(), seen[1].tobytes())) / weight
        back = Image.new("RGB", img.size, (245, 245, 245) if light < 90 else (14, 14, 16))
        back.paste(img, (0, 0), alpha)
        img = back
    if max(img.size) > 2 * min(img.size):  # a very long banner would be a thin strip: keep its middle
        short = min(img.size)
        img = ImageOps.fit(img, (min(img.width, 2 * short), min(img.height, 2 * short)))
    return img


def cover_png(cover_path, layout: str, w: int = 1080, h: int = 1920) -> Image.Image | None:
    """The cover art for a layout as a see-through picture the size of the frame. None when there is nothing to show."""
    card = CARDS.get(layout)
    if not card or not cover_path:
        return None
    side = card.size * SS
    img = _open_cover(cover_path, side)
    scale = side / max(img.size)
    img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
    mask = Image.new("L", img.size, 255)
    if card.radius:
        mask = Image.new("L", img.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, img.width - 1, img.height - 1), card.radius * SS, fill=255)
    if card.border:
        edge = card.border * SS
        img = ImageOps.expand(img, edge, (252, 252, 250))
        mask = Image.new("L", img.size, 255)
    piece = img.convert("RGBA")
    piece.putalpha(mask)
    if card.tilt:
        piece = ImageOps.expand(piece, 4, (252, 252, 250, 0)).rotate(card.tilt, Image.BICUBIC, expand=True)

    at = (round(card.middle[0] * SS - piece.width / 2), round(card.middle[1] * SS - piece.height / 2))
    shape = Image.new("L", (1080 * SS, 1920 * SS), 0)
    shape.paste(piece.getchannel("A"), at)
    art = _shadow(shape, card.size * 0.055 * SS, card.size * 0.03 * SS, 0.6)
    art.alpha_composite(piece, at)
    return art.resize((w, h), Image.LANCZOS)
