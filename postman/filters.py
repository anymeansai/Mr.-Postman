"""The filters. Each one is a small recipe: what happens to brightness and colour, and what lies over it (grain, tape, glow).

They work on the finished pictures in the way a video keeps them: one plane for brightness and two for colour at half the
size. Brightness goes through a table of 256, the colours through a small cube, so a filter costs a few hundredths of a
second for a full picture. Every size counts in shares of the width: the quick film and the full version look alike.
"""

import math
import random
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable

import numpy as np
from PIL import Image, ImageChops, ImageFilter

LUMA = np.array([0.2126, 0.7152, 0.0722])                 # bt709
CUBE = 17


# ---------------------------------------------------------------- the recipes: colours from 0 to 1, in rows of red, green, blue

def _curve(v, *points):
    """A smooth line through these points."""
    x, y = zip(*points)
    line = np.interp(np.linspace(-.1, 1.1, 601), x, y)
    line = np.convolve(np.pad(line, 24, "edge"), np.hanning(51)[1:-1] / np.hanning(51).sum(), "valid")
    return np.interp(v, np.linspace(-.1, 1.1, 601), line)


def _grey(rgb):
    return (rgb @ LUMA)[:, None]


def _strong(rgb, by):
    """Colours further from grey, or closer to it."""
    grey = _grey(rgb)
    return grey + (rgb - grey) * by


def _tinted(rgb, dark, light):
    """Another colour for the shadows and for the lights, as film has it."""
    t = np.clip(_grey(rgb), 0, 1)
    return rgb + np.array(dark) * (1 - t) ** 2 + np.array(light) * t


def _punch(rgb):
    return _strong(_curve(rgb, (0, 0), (.08, .055), (.25, .27), (.5, .60), (.75, .86), (1, 1)), 1.22)


def _warm(rgb):
    rgb = _curve(rgb, (0, .01), (.1, .10), (.3, .34), (.6, .67), (1, .98))
    return _tinted(_strong(rgb, .88), (.050, .012, -.020), (.075, -.005, -.200))


def _cold(rgb):
    rgb = _curve(rgb, (0, 0), (.1, .085), (.3, .31), (.6, .69), (1, 1))
    return _tinted(_strong(rgb, .60), (-.020, .022, .060), (-.120, -.015, .070))


def _mono(rgb):
    return np.repeat(_curve(_grey(rgb), (0, 0), (.09, .045), (.28, .32), (.55, .78), (.85, 1), (1, 1)), 3, 1)


def _gritty(rgb):
    return np.repeat(_curve(_grey(rgb), (0, 0), (.085, .0), (.2, .13), (.36, .66), (.5, .97), (1, 1)), 3, 1)


def _vhs(rgb):
    rgb = _curve(rgb, (0, .075), (.1, .15), (.35, .41), (.7, .78), (1, .94))
    return _tinted(_strong(rgb, 1.25), (.020, -.008, .045), (.02, -.015, .01))


def _night(rgb):
    v = _curve(rgb, (0, 0), (.1, .055), (.3, .22), (.6, .54), (1, 1))
    lamp = (_grey(v) * 1.5 - .35).clip(0, .55)                 # what shines keeps some of its own colour
    return _tinted(_strong(v, .35) * (.58, .84, 1.25) * (1 - lamp) + v * lamp, (-.01, .012, .085), (-.03, .0, .03))


def _red(rgb):
    t = _grey(rgb)
    return np.hstack([_curve(t, (0, 0), (.08, .08), (.3, .66), (.55, .98), (1, 1)), _curve(t, (0, 0), (.38, .0), (.6, .14), (.8, .46), (1, .92)),
                      _curve(t, (0, .01), (.38, .03), (.6, .12), (.8, .36), (1, .84))])


def _faded(rgb):
    rgb = _curve(rgb, (0, .115), (.12, .19), (.4, .46), (.75, .77), (1, .92))
    return _tinted(_strong(rgb, .70), (-.022, .004, .026), (.035, .008, -.055))


@dataclass(frozen=True)
class Filter:
    label: str
    paint: Callable | None = None
    toned: bool = False            # one colour for each brightness, whatever it was before
    colours: tuple = (0.0, 0.0)    # how much blue and red light count as bright. Club light is mostly that, and plain grey makes it mud
    grain: float = 0.0
    glow: float = 0.0
    corners: float = 0.0           # how dark the corners get
    tape: bool = False


FILTERS = {
    "none": Filter("None"),
    "punch": Filter("Punchy", _punch),
    "warm": Filter("Warm", _warm, glow=.25),
    "cold": Filter("Cold", _cold),
    "mono": Filter("Black & white", _mono, True, (.40, .36)),
    "gritty": Filter("Gritty", _gritty, True, (.50, .45), grain=.085, corners=.4),
    "vhs": Filter("VHS", _vhs, grain=.045, tape=True),
    "night": Filter("Night", _night, grain=.012, glow=.4, corners=.25),
    "red": Filter("Red", _red, True, (.40, .40)),
    "faded": Filter("Faded", _faded, grain=.03),
}


# ---------------------------------------------------------------- tables

def _to_rgb(y, u, v):
    y, u, v = (y - 16) / 219, (u - 128) / 224, (v - 128) / 224
    return np.stack([y + 1.5748 * v, y - 0.1873 * u - 0.4681 * v, y + 1.8556 * u], -1)


def _to_yuv(rgb):
    y = rgb @ LUMA
    return 16 + 219 * y, 128 + 224 * (rgb[:, 2] - y) / 1.8556, 128 + 224 * (rgb[:, 0] - y) / 1.5748


@lru_cache(maxsize=None)
def _tables(name: str) -> tuple:
    """What becomes of each brightness: its own, and its blue and red. And a cube for the colours when those count too."""
    paint = FILTERS[name].paint
    grey = np.repeat(((np.arange(256.0) - 16) / 219).clip(0, 1)[:, None], 3, 1)
    tones = [np.rint(plane).astype(np.uint8).tolist() for plane in _to_yuv(paint(grey).clip(0, 1))]
    if FILTERS[name].toned:
        return tones, None
    side = np.linspace(0, 255, CUBE)
    v, u, y = (x.reshape(-1) for x in np.meshgrid(side, side, side, indexing="ij"))
    cube = np.stack(_to_yuv(paint(_to_rgb(y, u, v).clip(0, 1)).clip(0, 1)), -1) / 255
    return tones, ImageFilter.Color3DLUT(CUBE, cube.reshape(-1).tolist())


def _grain(w: int) -> int:
    return max(1, round(w / 540))


@lru_cache(maxsize=8)
def _noise(w: int, h: int, strength: float, across: int) -> np.ndarray:
    """Grey noise around 128, with room to take it from another place for each frame. Its grains are 2 pixels of a full video:
    finer ones do not survive the way to a phone. across: how much wider than high they are."""
    grain = _grain(w)
    shape = (h // grain + 80, w // grain // across + 81)
    raw = np.random.default_rng(174).normal(0, 1, shape).clip(-1.6, 1.6) * strength * 219   # no single white dots
    img = Image.fromarray((128 + raw).clip(0, 255).astype(np.uint8))
    return np.asarray(img.resize((shape[1] * grain * across, shape[0] * grain), Image.BILINEAR))


@lru_cache(maxsize=4)
def _shade(w: int, h: int, strength: float) -> Image.Image:
    """White in the middle, darker towards the corners."""
    x, y = np.meshgrid(np.linspace(-1, 1, w), np.linspace(-1, 1, h))
    far = (np.sqrt(x * x * .8 + y * y) - .45).clip(0, 1)
    return Image.fromarray(np.rint(255 * (1 - strength * far ** 1.4).clip(0, 1)).astype(np.uint8))


@lru_cache(maxsize=4)
def _lines(w: int, h: int) -> Image.Image:
    """The lines of an old television, soft: hard ones turn into a pattern on a phone."""
    rows = 255 * (1 - .10 * (.5 + .5 * np.cos(np.arange(h) * 2 * math.pi * 320 / h)))
    return Image.fromarray(np.repeat(np.rint(rows).astype(np.uint8)[:, None], w, 1))


# ---------------------------------------------------------------- at work

def _soft_across(img: Image.Image, by: float) -> Image.Image:
    w, h = img.size
    return img.resize((max(8, round(w / by)), h), Image.BOX).resize((w, h), Image.BILINEAR)


def _worn(planes: list, n: int) -> list:
    """An old tape: brightness is soft, the colours smear and slip to both sides, and a tear wanders up through the picture."""
    luma, blue, red = planes
    w, h = luma.size
    slip = max(1, round(w * .006))                         # of the colour planes, which are half as wide
    luma = _soft_across(luma, 2.2)
    blue, red = (ImageChops.offset(_soft_across(p, 5), by, 0) for p, by in ((blue, slip), (red, -slip)))
    rng = random.Random(n)
    at = 1 - (n * .0045 + .35) % 1.25                      # where the tear is, 0 is the top
    pixels = np.array(luma)
    for i in range(7):
        top, tall = int((at + i * .006) * h), max(1, int(h * .006))
        if 0 <= top < h:
            pixels[top:top + tall] = np.roll(pixels[top:top + tall], round(w * rng.uniform(-.018, .03)), 1)
            if rng.random() < .35:
                left = rng.randrange(w)
                streak = pixels[top:top + max(1, tall // 4), left:left + int(w * rng.uniform(.05, .3))]
                streak[...] = np.maximum(streak, 190)
    return [Image.fromarray(pixels), blue, red]


def apply(planes, name: str, amount: float, n: int) -> list:
    """The three planes with the filter over them, as pictures. n: which frame, because grain never stands still."""
    recipe, was = FILTERS[name], [Image.fromarray(p) for p in planes]
    luma, blue, red = _worn(was, n) if recipe.tape else was
    w, h = luma.size
    if any(recipe.colours):
        by_blue, by_red = (k * s for k, s in zip(recipe.colours, (1.8556 * 219 / 224, 1.5748 * 219 / 224)))
        more = 128 + (np.asarray(blue, np.float32) - 128) * np.float32(by_blue) + (np.asarray(red, np.float32) - 128) * np.float32(by_red)
        luma = ImageChops.add(luma, Image.fromarray(more.clip(0, 255).astype(np.uint8)).resize((w, h), Image.BILINEAR), 1, -128)
    if recipe.glow:
        light = luma.reduce(max(1, round(w / 135))).point([round(max(0, v - 130) * 1.5 * recipe.glow) for v in range(256)])
        luma = ImageChops.add(luma, light.filter(ImageFilter.GaussianBlur(5)).resize((w, h), Image.BILINEAR))
    if recipe.grain:                                       # before the curve: black and white stay clean, as on film
        noise, rng = _noise(w, h, recipe.grain, 4 if recipe.tape else 1), random.Random(n * 7 + 1)
        y, x = rng.randrange(80) * _grain(w), rng.randrange(80) * _grain(w)
        luma = ImageChops.add(luma, Image.fromarray(np.ascontiguousarray(noise[y:y + h, x:x + w])), 1, -128)
    (curve, *tones), cube = _tables(name)
    half = luma.reduce(2)
    if cube:
        _, blue, red = Image.merge("RGB", (half, blue, red)).filter(cube).split()
    else:
        blue, red = (half.point(tone) for tone in tones)
    luma = luma.point(curve)
    if recipe.corners:
        luma = ImageChops.multiply(luma, _shade(w, h, recipe.corners))
    if recipe.tape:
        luma = ImageChops.multiply(luma, _lines(w, h))
    done = [luma, blue, red]
    return done if amount >= 1 else [Image.blend(a, b, amount) for a, b in zip(was, done)]
