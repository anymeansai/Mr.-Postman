"""Turns a VideoPlan into a finished mp4.

Every segment is decoded to raw frames, counted, and handed one by one to a single encoder. That is why a
cut can only land on the frame the plan says: no clip is ever joined to another by time, only by frame number.

A fade or a whip shows two clips at once. Then the old one is read a few frames longer and the new one starts a few
frames early, and the cut frame itself is the middle, where the new picture takes over.

There is a full version, with everything on it, and the film: small, quick, and without the texts and the artwork, which the
editor lays over it itself. A video that nobody touched since 1.1 is made exactly the way 1.1 made it (see _as_before).
"""

import contextlib
import hashlib
import io
import json
import math
import os
import queue
import random
import re
import subprocess
import tempfile
import threading
import uuid
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import astuple, dataclass, replace
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from . import dsp, ff, filters, layers, paths, textart
from .ff import FFError

RATE = 48000
AAC_FRAME = 1024
CEILING = 10 ** (-1 / 20)          # -1 dBTP
FLASH = (0.92, 0.55, 0.22)         # how white the drop frame and the two after it are
PUNCH, PUNCH_FRAMES = 0.17, 3.2    # extra zoom on the drop frame, and how fast it lets go
SPIN_UP = 3                        # segments decoded at the same time
SPIN_UP_FILM = 6                   # the pictures are small then, and somebody is waiting
FILM = (540, 960)
HOLD = 5                           # a clip this many frames short stands still: jumping back for a blink looks like a mistake
LEAD = 2                           # seconds a camcorder clip is read early: the longest time between two of its key frames
STUCK = 90                         # seconds without a single frame before a clip counts as broken

GRADES = filters.FILTERS
GRADE_NAMES = {name: about.label for name, about in GRADES.items()}
# How 1.0 and 1.1 did the ones they had. Their videos still look like that.
OLD_GRADES = {
    "none": "",
    "warm": "eq=contrast=1.06:saturation=1.10:gamma_r=1.10:gamma_b=0.88",
    "cold": "eq=contrast=1.10:saturation=0.88:gamma_r=0.90:gamma_b=1.14",
    "mono": "eq=contrast=1.18:saturation=0",
    "punch": "eq=contrast=1.15:saturation=1.35:gamma=1.04",
}
VERSION = 1                        # one more when a film comes out different, or old ones stay on the screen
SOFT = {"blur": 0.034, "dark": 0.42}   # the pictures behind big artwork: blurred by that share of the width, and that much of the light taken away
ARTWORK = "artwork"                # the clip_id of a picture of the artwork

INTO = {"zoom": 0, "flash": 3, "glitch": 4, "shake": 5, "whip": 6, "fade": 12}   # frames, when the plan does not say
# How far the camera is knocked away in each frame: across and down (share of the width), and turned (degrees).
SHAKE = ((-.034, .026, 1.1), (.027, -.030, -.9), (-.019, -.013, .6), (.012, .015, -.35), (-.006, .005, .2), (.003, -.003, 0))


class _Kept:
    """The last things that were made, up to so many bytes. What was not used for the longest time goes first."""

    def __init__(self, room: int):
        self.room, self.size, self.things, self.lock = room, 0, OrderedDict(), threading.Lock()

    def get(self, key) -> bytes | None:
        with self.lock:
            if key in self.things:
                self.things.move_to_end(key)
            return self.things.get(key)

    def put(self, key, thing: bytes) -> None:
        with self.lock:
            self.size += len(thing) - len(self.things.pop(key, b""))
            self.things[key] = thing
            while self.size > self.room:
                self.size -= len(self.things.popitem(last=False)[1])


_sounds = _Kept(8 << 20)
_pictures = _Kept(256 << 20)       # small jpgs of decoded frames: about 3 videos of 16 bars


# ---------------------------------------------------------------- sound

def _true_peak(audio: np.ndarray) -> float:
    """Loudest point between the samples too, which is what clips on a phone."""
    return float(np.abs(dsp.upsample4(audio)).max(initial=0.0))


def _cut_song(path, start: float, seconds: float) -> np.ndarray:
    song = ff.decode_audio(path, sr=RATE, channels=2)
    first, count = round(start * RATE), round(seconds * RATE)
    if first < 0 or first >= len(song):
        raise FFError(f"This video starts after the end of “{Path(path).name}”. Press New version to make it again.")
    piece = song[first:first + count]
    if len(piece) < count:
        piece = np.concatenate([piece, np.zeros((count - len(piece), 2), np.float32)])
    return piece


def _fades(plan: dict) -> tuple[float, float]:
    """How many seconds the music takes to come up, and to go away."""
    fade = {**layers.FADE, **(plan.get("fade") or {})}
    return float(fade["in"]), float(fade["out"])


def _faded(piece: np.ndarray, up: float, down: float) -> np.ndarray:
    """In a straight line, and never all at once: that would be a click."""
    out, a, b = piece.copy(), round(max(up, 0.010) * RATE), round(max(down, 0.150) * RATE)
    out[:a] *= np.linspace(0, 1, a, dtype=np.float32)[:len(out), None]
    out[-b:] *= np.linspace(1, 0, b, dtype=np.float32)[-len(out):, None]
    return out


def _encode_audio(audio: np.ndarray, out: Path) -> None:
    """AAC whose first sample is the first sample of `audio`.

    An AAC encoder adds 1024 silent samples (21 ms) in front, normally hidden with an "edit list". Instagram's
    rules forbid edit lists and players that skip them play the song late, so the padding is taken out for real:
    encode one extra block in front, then drop the two blocks that come before the song.
    """
    raw = out.with_suffix(".f32")
    np.concatenate([np.zeros((AAC_FRAME, 2), np.float32), audio, np.zeros((AAC_FRAME, 2), np.float32)]).astype("<f4").tofile(raw)
    ff.run(["-loglevel", "error", "-y", "-f", "f32le", "-ar", RATE, "-ac", 2, "-i", raw,
            "-c:a", "aac", "-b:a", "256k", "-aac_pns", "0", "-f", "adts", out])  # pns swaps hats for random noise
    data, blocks, at = out.read_bytes(), [], 0
    while at + 7 <= len(data):
        size = (data[at + 3] & 3) << 11 | data[at + 4] << 3 | data[at + 5] >> 5
        blocks.append(data[at:at + size])
        at += max(size, 7)
    out.write_bytes(b"".join(blocks[2:2 + len(audio) // AAC_FRAME]))  # never longer than the picture
    raw.unlink()


def _stamp(path) -> tuple[str, int, int]:
    """Another file under the same name counts as another file."""
    try:
        about = os.stat(path)
    except OSError as e:
        raise ff.problem(path, str(e))
    return os.path.abspath(path), about.st_mtime_ns, about.st_size


def _audio(plan: dict, seconds: float, folder: Path) -> Path:
    """The sound of the video. Most changes in the editor leave it alone, so the last few are kept."""
    out = folder / "song.aac"
    about = (*_stamp(plan["song_path"]), float(plan["start"]), seconds, *_fades(plan))
    sound = _sounds.get(about)
    if sound is None:
        sound = _make_audio(plan, seconds, folder).read_bytes()
        _sounds.put(about, sound)
    out.write_bytes(sound)
    return out


def _make_audio(plan: dict, seconds: float, folder: Path) -> Path:
    song, out = _cut_song(plan["song_path"], float(plan["start"]), seconds), folder / "song.aac"
    piece = _faded(song, 0, 0)     # how loud it gets is worked out without the fades somebody wants: they never make the rest louder
    # One fixed turn-down, not a limiter: the kick and the sub stay exactly as they were mastered.
    level = min(1.0, CEILING / max(_true_peak(piece), 1e-9))
    for _ in range(4):  # AAC can overshoot a hard-mastered peak a little, so measure what really comes out
        _encode_audio(piece * level, out)
        over = _true_peak(ff.decode_audio(out, sr=RATE, channels=2)) / CEILING
        if over <= 1.005:
            break
        level /= over
    if any(_fades(plan)):
        _encode_audio(_faded(song, *_fades(plan)) * level, out)
    return out


# ---------------------------------------------------------------- footage

@dataclass
class _Shot:
    """A run of frames from one clip. A segment is one shot, or two when the background changes inside it."""
    path: str
    src_start: float
    frames: int
    first: int                     # which frame of the segment this shot starts on
    length: int                    # frames in the whole segment
    zoom: float
    drop: int | None               # frame of the segment the picture punches in on
    soft: bool                     # blurred and dark, behind a big cover
    at: int = 0                    # which frame of the video it starts on
    into: str = "cut"              # how the picture before turns into this segment
    move: int = 0                  # how many frames that takes
    lead: int = 0                  # frames already seen before the cut
    tail: int = 0                  # frames still seen after the next cut
    still: bool = False            # one picture that stands still
    art: bool = False              # no clip but the artwork


def _is_old(plan: dict) -> bool:
    """Made before 1.1: only hard cuts, and the drop always punches."""
    return not any("into" in seg for seg in plan["segments"])


def _as_before(plan: dict) -> bool:
    """Nothing in this plan is from 1.2, so everything in it means what it meant in 1.1."""
    new = {"x", "y", "size", "turn", "color", "from", "to"}
    return not (plan.keys() & {"seconds", "texts", "amount"} or (plan.get("hook") or {}).keys() & new or (plan.get("cover") or {}).keys() & new
                or any(seg.get("clip_id") == ARTWORK for seg in plan["segments"]))


def _grade(plan: dict) -> tuple[str, float, bool]:
    """The filter, how strong it is, and whether it is one of 1.1. It stays that when only other things were changed since."""
    name, amount = plan.get("grade") or "none", plan.get("amount")
    amount = 1.0 if amount is None else min(max(float(amount), 0.0), 1.0)
    if name not in GRADES or name == "none" or not amount:
        return "none", 1.0, False
    return name, amount, name in OLD_GRADES and plan.get("old_grade", "amount" not in plan)


def _shots(plan: dict, soft_from: int | None) -> list[_Shot]:
    shots, at, old = [], 0, _is_old(plan)
    for seg in plan["segments"]:
        length = int(seg["frames"])
        if length <= 0:
            continue
        into = seg.get("into") or {}
        kind = into.get("type") if at and into.get("type") in INTO else "cut"  # nothing comes before the first picture
        move = min(int(into.get("frames") or INTO.get(kind, 0)), 30)
        if old:
            drop = plan.get("drop_frame")
            drop = None if drop is None else drop - at
        else:
            drop = 0 if kind in ("zoom", "flash") else None
        # A thousandth early: 0.3667 is just after frame 11, and ffmpeg would begin with frame 12. Old videos stay as they were.
        start = float(seg["src_start"]) - (0 if old else 0.001)
        edge, still = length if soft_from is None else min(max(soft_from - at, 0), length), bool(seg.get("still"))
        art = seg.get("clip_id") == ARTWORK
        for first, frames, soft in ((0, edge, False), (edge, length - edge, True)):
            if frames:
                shots.append(_Shot(seg["path"], start + (0 if still else first / 30), frames, first, length,
                                   1.0 if art else float(seg.get("zoom") or 1.0), drop, soft, at + first, kind, move, still=still, art=art))
        at += length
    if at != plan["frames"]:
        raise FFError("Something went wrong with the cuts of this video. Press New version to make it again.",
                      f"{at} frames, expected {plan['frames']}")
    for before, shot in zip(shots, shots[1:]):
        if shot.into in ("whip", "fade") and not shot.first:
            # Never more than half of a shot on either side: in a very short one, the next change must not meet this one.
            shot.lead = max(0, min(shot.move - 1, before.frames - 1, shot.frames - 1) // 2)
            before.tail = shot.lead + 1 if shot.lead else 0
    return shots


def _before(shot: _Shot) -> int:
    """How many frames the clip has before this shot starts."""
    return int(max(shot.src_start, 0) * 30 + 0.05)


def _zoom_filter(shot: _Shot) -> str:
    parts = []
    n = f"(on-1+{shot.first})"  # frame of the segment; ffmpeg's `on` starts at 1
    if shot.zoom > 1.0005:  # quick at the start and gliding out, so each cut feels like a hit
        parts.append(f"(1+{shot.zoom - 1:.4f}*(1-pow(1-{n}/{shot.length},2)))")
    if shot.drop is not None and shot.first + shot.frames > shot.drop > shot.first - 24:
        parts.append(f"(1+gte({n},{shot.drop})*{PUNCH}*exp(-max({n}-{shot.drop},0)/{PUNCH_FRAMES}))")
    if not parts:
        return ""
    # `perspective` samples between pixels, so a slow push-in does not shiver like zoompan does.
    x, y = (f"{side}*(1-1/({'*'.join(parts)}))/2" for side in "WH")
    corners = {"x0": x, "y0": y, "x1": f"W-{x}", "y1": y, "x2": x, "y2": f"H-{y}", "x3": f"W-{x}", "y3": f"H-{y}"}
    return "perspective=eval=frame:" + ":".join(f"{k}='{v}'" for k, v in corners.items())


@lru_cache(maxsize=256)
def _probe(path: str, changed: int, size: int) -> ff.Probe:
    return ff.probe(path)


class _Ended(Exception):
    """The clip stops before the one picture that was asked for."""


class _Decoder(threading.Thread):
    """Decodes one shot in the background, a few frames ahead of the encoder.

    `baked`: ffmpeg does the colours, the zoom and the blur too, which is how videos from before 1.1 were made and how
    they still are. Otherwise it only gives plain pictures and _Look does the rest: that can shake too, and for a
    film the plain pictures are kept, so that a change in the editor hardly has to decode anything.
    """

    def __init__(self, shot: _Shot, w: int, h: int, grade: str, baked: bool = True, keep: bool = False, alone: bool = False):
        super().__init__(daemon=True)
        self.shot, self.w, self.h, self.grade, self.baked, self.keep, self.alone = shot, w, h, grade, baked, keep, alone
        # A blurred background is worked on small and blown up at the end: same look, a tenth of the work.
        self.small = (w // 8 // 2 * 2, h // 8 // 2 * 2) if shot.soft else (w, h)
        self.look = None if baked else _Look(shot, *self.small, w, h, grade)
        self.ready: queue.Queue = queue.Queue(maxsize=32 if keep else 12)   # small pictures: the next shots go on while a long one is seen
        self.stopped = threading.Event()
        self.process = None
        self.start()

    def _command(self, start: float, need: int, loop: bool) -> tuple[list, Path | None]:
        shot, probe = self.shot, self.probe
        look, folder = ff.picture_filters(probe, *self.small)
        start = max(start, 0)
        lead = min(start, LEAD) if probe.lands_late else 0
        chain = [f"trim=start={lead:.4f}" if lead else "", "fps=30", *look]
        if loop:
            chain.append(f"loop=loop=-1:size={need}:start=0")
        if self.baked:
            chain += [OLD_GRADES[self.grade], _zoom_filter(shot)]
            if shot.soft:
                chain += ["gblur=sigma=4.5", "lutyuv=y=16+(val-16)*0.58:u=128+(val-128)*0.75:v=128+(val-128)*0.75", f"scale={self.w}:{self.h}:flags=bicubic"]
        few = ["-threads", "2"] if self.keep else []  # for a film many run at once
        args = ["-hide_banner", "-nostdin", "-loglevel", "error", *few, "-ss", f"{start - lead:.4f}", "-i", os.path.abspath(shot.path),
                "-map", "0:V:0", "-an", "-sn", "-dn", "-vf", ",".join(c for c in chain if c),
                "-frames:v", str(need), "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "yuv420p", "pipe:1"]
        return args, folder

    def _pump(self, start: float, need: int, loop: bool) -> tuple[int, str]:
        w, h = (self.w, self.h) if self.baked else self.small
        size, got, key = w * h * 3 // 2, 0, None
        if self.keep and not loop:
            nth = round(start * 30)
            key = (*self.stamp, w, h, round((start * 30 - nth) * 20))  # which clip, and where between two frames
            while got < need and (small := _pictures.get((*key, nth + got))) is not None:
                if not small:  # the clip is known to end here
                    return got, ""
                self._emit(np.array(Image.open(io.BytesIO(small))).reshape(-1))
                got += 1
            if got == need:
                return got, ""
        args, folder = self._command(start + got / 30, need - got, loop)
        with tempfile.TemporaryFile() as log:
            self.process = subprocess.Popen([ff.exe(), *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log, cwd=folder)
            ended = False
            try:
                while got < need and not self.stopped.is_set():
                    frame = np.empty(size, np.uint8)
                    if self.process.stdout.readinto(frame.data) != size:
                        with contextlib.suppress(subprocess.TimeoutExpired):  # a busy Mac: all pictures are here, so go on
                            ended = self.process.wait(timeout=5) == 0
                        break
                    if key:
                        _pictures.put((*key, nth + got), _squeezed(frame, w))
                    got += 1
                    self._emit(frame)
            finally:
                self.process.stdout.close()
                self.process.kill()
                self.process.wait()
            if key and ended and not self.stopped.is_set():
                _pictures.put((*key, nth + got), b"")
            log.seek(0)
            return got, ff.tail(log.read())

    def _emit(self, frame: np.ndarray, times: int = 1) -> None:
        """Hands on one picture. As a copy, because what is handed on gets drawn on."""
        times, self.late = times + self.late, 0
        self.last = frame
        for _ in range(times):
            self._put(self.look(frame, self.n) if self.look else frame.copy())
            self.n += 1

    def _put(self, item) -> None:
        while not self.stopped.is_set():
            try:
                return self.ready.put(item, timeout=0.2)
            except queue.Full:
                continue

    def run(self) -> None:
        try:
            shot = self.shot
            if shot.art:
                draw = _artwork(shot.path, *_stamp(shot.path)[1:], self.w, self.h)
                for n in range(shot.first - shot.lead, shot.first + shot.frames + shot.tail):
                    if self.stopped.is_set():
                        break
                    self._put(self.look(draw(n), n))
                return
            self.stamp = _stamp(shot.path)
            self.probe = _probe(*self.stamp)
            if not self.probe.has_video:
                raise FFError(f"“{Path(shot.path).name}” has no picture in it, only sound. Take it out of your clips.")
            early = 0 if shot.still else min(shot.lead, _before(shot))
            self.n, self.late = shot.first - shot.lead, shot.lead - early  # late: its first picture waits that long
            need = early + shot.frames + shot.tail
            got, detail = self._pump(shot.src_start - early / 30, 1 if shot.still else need, loop=False)
            short = need - got
            if self.alone and not got:
                raise _Ended
            if got and (shot.still or short <= HOLD + shot.tail):
                self._emit(self.last, short)
            elif short and not self.stopped.is_set():  # ran out of clip: go round again from its start
                self.shot = replace(shot, first=shot.first - early + got)
                more, detail = self._pump(0, short, loop=True)
                if more < short and not self.stopped.is_set():
                    raise ff.problem(shot.path, detail)
        except Exception as e:  # handed to the main thread, which raises it
            self._put(e)

    def frame(self) -> np.ndarray:
        try:
            item = self.ready.get(timeout=STUCK)
        except queue.Empty:
            raise ff.problem(self.shot.path, "no picture came out for a long time")
        if isinstance(item, Exception):
            raise item
        return item

    def stop(self) -> None:
        self.stopped.set()
        if self.process:
            self.process.kill()


def _squeezed(frame: np.ndarray, w: int) -> bytes:
    """All three planes as one grey jpg, about a fifth of the size: no colours are converted, so they stay what they were."""
    out = io.BytesIO()
    Image.fromarray(frame.reshape(-1, w)).save(out, "JPEG", quality=92)
    return out.getvalue()


@lru_cache(maxsize=16)
def _curves(grade: str, dark: bool) -> tuple | None:
    """OLD_GRADES as three tables of 256 (luma, blue, red), worked out the way ffmpeg's eq does it, and the dimming behind a cover."""
    told = dict(part.split("=") for part in OLD_GRADES[grade][3:].split(":") if part)
    get = lambda name: float(told.get(name, 1))
    x, out = np.arange(256) / 255, []
    gammas = get("gamma"), math.sqrt(get("gamma_b")), math.sqrt(get("gamma_r"))
    for contrast, gamma, dim, middle in zip((get("contrast"), get("saturation"), get("saturation")), gammas, (0.58, 0.75, 0.75), (16, 128, 128)):
        curve = np.arange(256.0)
        if (contrast, gamma) != (1, 1):
            curve = np.floor(256 * np.clip(contrast * (x - 0.5) + 0.5, 0, 1) ** (1 / gamma))
        out.append((middle + (curve - middle) * dim if dark else curve).clip(0, 255).astype(np.uint8).tolist())
    return tuple(out) if told or dark else None


def _pose(shot: _Shot, n: int) -> tuple[float, float, float, float]:
    """Where the camera is in frame n of the segment: how close, how far across and down (share of the width), degrees turned."""
    size = 1 + (shot.zoom - 1) * (1 - (1 - min(max(n / shot.length, 0), 1)) ** 2)  # the same as _zoom_filter
    if shot.drop is not None and n >= shot.drop:
        size *= 1 + PUNCH * math.exp((shot.drop - n) / PUNCH_FRAMES)
    if shot.into != "shake" or not 0 <= n < min(shot.move, len(SHAKE)):
        return (size if size > 1.0005 else 1.0), 0, 0, 0
    x, y, turn = SHAKE[n]
    side = 1 if shot.at % 2 else -1  # not every shake is the same one
    lean = math.sin(math.radians(abs(turn)))
    # Just close enough that the edge of the picture never comes into view.
    size *= max(1 + 2 * abs(x) + lean * 16 / 9, 1 + (2 * abs(y) + lean) * 9 / 16) + 0.005
    return size, x * side, y, turn * side


class _Look:
    """Zoom and shake for one shot, and for videos of 1.1 their colours and the blur behind a big cover too. Runs in the
    shot's own thread."""

    def __init__(self, shot: _Shot, pw: int, ph: int, w: int, h: int, grade: str):
        self.shot, self.pw, self.ph, self.w, self.h = shot, pw, ph, w, h
        self.curves = _curves(grade, shot.soft)
        self.how = Image.BICUBIC if pw > FILM[0] else Image.BILINEAR     # half the work, and nobody sees it that small

    def __call__(self, frame: np.ndarray, n: int) -> np.ndarray:
        pose, out = _pose(self.shot, n), []
        if not self.curves and pose == (1.0, 0, 0, 0):
            return frame.copy()
        for i, plane in enumerate(_planes(frame, self.pw, self.ph)):
            img = Image.fromarray(plane)
            if self.curves:
                img = img.point(self.curves[i])
            img = _moved(img, *pose, self.how)
            if self.shot.soft:
                full = (self.w, self.h) if i == 0 else (self.w // 2, self.h // 2)
                blur = 4.5 * self.pw / 134  # 134 = the width it is worked on for a full video
                img = img.filter(ImageFilter.GaussianBlur(blur)).resize(full, Image.BICUBIC)
            out.append(np.asarray(img).reshape(-1))
        return np.concatenate(out)


def _moved(img: Image.Image, size: float, x: float, y: float, turn: float, how=Image.BICUBIC) -> Image.Image:
    w, h = img.size
    if x == y == turn == 0:
        if size == 1:
            return img
        side, top = w * (1 - 1 / size) / 2, h * (1 - 1 / size) / 2
        return img.resize((w, h), how, (side, top, w - side, h - top))
    cos, sin = math.cos(math.radians(turn)) / size, math.sin(math.radians(turn)) / size
    left, top = w / 2 + x * w, h / 2 + y * w  # `y` counts in widths too, so a turn stays a turn
    return img.transform((w, h), Image.AFFINE, (cos, sin, left - cos * w / 2 - sin * h / 2,
                                                -sin, cos, top + sin * w / 2 - cos * h / 2), how)


def _yuv(rgb: np.ndarray) -> tuple:
    """Colours from 0 to 1 as the three planes of a video."""
    r, g, b = (rgb[..., i] for i in range(3))
    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return 16 + 219 * luma, 128 + 224 * (b - luma) / 1.8556, 128 + 224 * (r - luma) / 1.5748


@lru_cache(maxsize=2)
def _artwork(path: str, changed: int, size: int, w: int, h: int) -> "_Artwork":
    return _Artwork(path, w, h)


class _Artwork:
    """The artwork as a picture between the clips: whole, with a soft shadow, before a blurred and dark copy of itself. It
    comes closer, and faster than what is behind it, so it seems to hang in front."""

    SHARE = (.84, .72)             # of the frame, when it begins

    def __init__(self, path: str, w: int, h: int):
        self.w, self.h = w, h
        img = textart.open_cover(path, max(w, h), whole=True)
        back = textart.behind(img, w, h, small=8)
        self.back = [Image.fromarray(np.rint(p).astype(np.uint8)) for p in _yuv(np.asarray(back, np.float32) / 255)]
        front = textart.hung(img, w, h, self.SHARE)
        rgba = np.asarray(front, np.float32) / 255
        planes = [Image.fromarray(np.rint(p).astype(np.uint8)) for p in _yuv(rgba[..., :3])]
        self.front = [planes[0], *(p.reduce(2) for p in planes[1:])]
        cover = front.getchannel("A")
        self.cover = [cover, cover.reduce(2), cover.reduce(2)]

    def __call__(self, n: int) -> np.ndarray:
        t = max(n, 0) / 30
        near = min(.05 * (1 - math.exp(-1.2 * t)) + .014 * t, .16)      # never past the edges
        out = []
        for back, front, cover in zip(self.back, self.front, self.cover):
            room = [m * (1 - 1 / (1.04 + near * .4)) / 2 for m in back.size]
            under = back.resize(front.size, Image.BICUBIC, (*room, back.width - room[0], back.height - room[1]))
            seen = Image.composite(_moved(front, 1 + near, 0, 0, 0), under, _moved(cover, 1 + near, 0, 0, 0))
            out.append(np.asarray(seen).reshape(-1))
        return np.concatenate(out)


# ---------------------------------------------------------------- from one picture to the next

# These work on the pictures before the filter. `step` counts from the cut frame, which is 0.

def _whip(shot: _Shot, old, new, step: int) -> None:
    """The camera is thrown over to the next picture: both fly past side by side, blurred as far as they move in that frame."""
    def place(t: float) -> float:  # 0 = the old picture, 1 = the new one: faster and faster until the cut, then landing
        t = t / (shot.lead + 1)
        return 0.5 + math.copysign(1 - (1 - min(abs(t), 1)) ** 3, t) / 2

    way = random.Random(shot.at).choice(("left", "right", "left", "right", "up"))
    first, last = place(step - 0.42), place(step + 0.42)  # how long the shutter is open
    for a, b in zip(old, new):
        axis = 0 if way == "up" else 1
        length = b.shape[axis]
        pair, start, stop = (a, b), round(first * length), round(last * length)
        if way == "right":
            pair, start, stop = (b, a), length - stop, length - start
        # Every pixel is the mean of a stretch of the two pictures, found as the difference of two running totals.
        wide, total = stop - start, np.cumsum(np.concatenate(pair, axis), axis, np.uint32)
        cut = (lambda x: total[x:x + length]) if way == "up" else (lambda x: total[:, x:x + length])
        if wide:
            b[...] = (cut(stop) - cut(start) + wide // 2) // wide


_SQUARES = np.maximum(np.arange(256, dtype=np.float32) - 16, 0) ** 2


def _fade(shot: _Shot, old, new, step: int) -> None:
    """Blended as light and not as numbers, like film: bright spots shine through and the middle does not go grey."""
    t = 0.5 + step / (2 * (shot.lead + 1))
    t = np.float32(t * t * (3 - 2 * t))
    was, comes = _SQUARES[old[0]] * (1 - t), _SQUARES[new[0]] * t
    luma = np.sqrt(was + comes)
    # The brighter picture has the most to say about the colour as well, or a face would come in grey.
    share = comes[::2, ::2] / np.maximum(luma[::2, ::2], 1) / np.maximum(new[0][::2, ::2].astype(np.float32) - 16, 1)
    rest = was[::2, ::2] / np.maximum(luma[::2, ::2], 1) / np.maximum(old[0][::2, ::2].astype(np.float32) - 16, 1)
    new[0][...] = luma + 16.5
    for a, b in zip(old[1:], new[1:]):
        b[...] = (128.5 + (a - np.float32(128)) * rest + (b - np.float32(128)) * share).clip(16, 240)


def _glitch(shot: _Shot, planes, step: int) -> None:
    """The signal breaks for a moment: slices jump sideways, and red and blue drift apart."""
    rng = random.Random(shot.at * 100 + step)
    left = 1 - step / shot.move  # how much of it is left
    h, w = planes[0].shape
    for _ in range(rng.randint(5, 9)):
        top, tall = rng.random(), rng.uniform(0.01, 0.12)
        by = rng.choice((-1, 1)) * rng.uniform(0.03, 0.30) * left
        for plane in planes:
            rows = slice(int(top * plane.shape[0]), int((top + tall) * plane.shape[0]))
            plane[rows] = np.roll(plane[rows], round(by * plane.shape[1]), 1)
    luma, blue, red = (p.astype(np.float32) for p in planes)
    apart = max(2, round(w * 0.02 * left / 2) * 2) * (1 if step % 2 else -1)
    to_red, to_blue = 1.5748 * 219 / 224, 1.8556 * 219 / 224  # bt709
    r = luma + to_red * (red - 128).repeat(2, 0).repeat(2, 1)
    b = luma + to_blue * (blue - 128).repeat(2, 0).repeat(2, 1)
    across = np.arange(w)
    r2, b2 = r[:, (across - apart).clip(0, w - 1)], b[:, (across + apart).clip(0, w - 1)]
    y = luma + 0.2126 * (r2 - r) + 0.0722 * (b2 - b)
    planes[0][...] = np.rint(y).clip(16, 235)
    planes[1][...] = np.rint((b2 - y)[::2, ::2] / to_blue + 128).clip(16, 240)
    planes[2][...] = np.rint((r2 - y)[::2, ::2] / to_red + 128).clip(16, 240)


def _joined(shots: list[_Shot], i: int, j: int, get, w: int, h: int) -> np.ndarray:
    """Frame j of shot i as it is seen, together with the shot it comes from or goes to. `get(i, j)` gives plain frames."""
    shot, after = shots[i], shots[i + 1] if i + 1 < len(shots) else None
    frame = get(i, j)
    mix = {"whip": _whip, "fade": _fade}
    if shot.lead and j <= shot.lead:
        mix[shot.into](shot, _planes(get(i - 1, shots[i - 1].frames + j), w, h), _planes(frame, w, h), j)
    elif after and after.lead and j >= shot.frames - after.lead:
        old, frame = frame, get(i + 1, j - shot.frames)
        mix[after.into](after, _planes(old, w, h), _planes(frame, w, h), j - shot.frames)
    elif shot.into == "flash" and shot.first + j < len(FLASH):
        _whiten(_planes(frame, w, h), FLASH[shot.first + j])
    elif shot.into == "glitch" and shot.first + j < shot.move:
        _glitch(shot, _planes(frame, w, h), shot.first + j)
    return frame


class _Footage:
    """Every frame of the video without its words. The first clips are being read from the moment this is made."""

    def __init__(self, shots: list[_Shot], w: int, h: int, grade: str, baked: bool, film: bool):
        self.shots, self.w, self.h, self.grade, self.baked, self.film = shots, w, h, grade, baked, film
        self.running: dict[int, _Decoder] = {}
        self._keep_up(0)

    def _keep_up(self, i: int) -> None:
        room = (SPIN_UP_FILM if self.film else SPIN_UP) - (i - 1 in self.running)
        for k in range(i, min(i + room, len(self.shots))):
            if k not in self.running:
                self.running[k] = _Decoder(self.shots[k], self.w, self.h, self.grade, self.baked, keep=self.film)

    def __iter__(self):
        for i, shot in enumerate(self.shots):
            self._keep_up(i)
            for j in range(shot.frames):
                yield _joined(self.shots, i, j, lambda k, _: self.running[k].frame(), self.w, self.h)
                if j == shot.lead and i - 1 in self.running:
                    self.running.pop(i - 1).stop()  # its last frames were part of this change
                    self._keep_up(i)
            if not shot.tail:
                self.running.pop(i).stop()

    def close(self) -> None:
        for decoder in self.running.values():
            decoder.stop()


def _one(shot: _Shot, j: int, w: int, h: int, grade: str, keep: bool) -> np.ndarray:
    """Frame j of a shot, without reading the ones before it when that can be helped."""
    later = 0 if shot.still else max(j, -_before(shot))
    decoder = _Decoder(replace(shot, src_start=shot.src_start + later / 30, frames=1, first=shot.first + j, lead=0, tail=0),
                       w, h, grade, baked=False, keep=keep, alone=True)
    try:
        return decoder.frame()
    except _Ended:  # this clip is too short and goes round: where it is by then only shows when it is read from the start
        decoder = _Decoder(shot, w, h, grade, baked=False, keep=keep)
        for _ in range(shot.lead + j):
            decoder.frame()
        return decoder.frame()
    finally:
        decoder.stop()


# ---------------------------------------------------------------- what goes on top

class _Sprite:
    """A see-through picture, turned into yuv once so laying it over a frame costs a millisecond. at: where it goes, even numbers."""

    def __init__(self, img: Image.Image, at: tuple = (0, 0)):
        w, h = img.size
        self.parts, self.box = [], (0, 0, 0, 0)
        box = img.getchannel("A").getbbox()
        if not box:
            return
        x0, y0, x1, y1 = box[0] // 2 * 2, box[1] // 2 * 2, min(w, (box[2] + 1) // 2 * 2), min(h, (box[3] + 1) // 2 * 2)
        rgba = np.asarray(img.crop((x0, y0, x1, y1)), np.float32)
        alpha = rgba[..., 3] / 255
        self.box = x0, y0, x1, y1 = x0 + at[0], y0 + at[1], x1 + at[0], y1 + at[1]
        for i, plane in enumerate(_yuv(rgba[..., :3] / 255)):
            a, ink, step = alpha, plane * alpha, 1
            if i:  # colour is stored at half size
                a, ink = (x.reshape(x.shape[0] // 2, 2, -1, 2).mean((1, 3)) for x in (a, ink))
                step = 2
            keep = 256 - np.rint(a * 256).astype(np.uint16)
            add = np.minimum(np.rint(ink * 256), 65535 - keep * 255.0).astype(np.uint16)
            self.parts.append((y0 // step, slice(x0 // step, x1 // step), keep, add))

    def draw(self, planes, seen=None, down: int = 0) -> None:
        """seen: how much of it, 0 to 256, for each plane one number or one for every pixel. None: all of it.
        down: so many pixels below its place, an even number."""
        for i, (plane, (top, cols, keep, add)) in enumerate(zip(planes, self.parts)):
            top += down // 2 if i else down
            here = slice(max(-top, 0), max(len(plane) - top, 0))         # the part that is in the frame
            under = plane[max(top, 0):max(top + len(keep), 0), cols]
            over = (under * keep[here] + add[here]) >> 8
            if seen:
                share = seen[i][here] if seen[i].ndim else seen[i]
                over = (under * (256 - share) + over * share + 128) >> 8
            under[...] = over


@dataclass
class _Thing:
    """A text or the artwork, and from which frame to which it is there."""
    kind: str
    about: dict
    first: int
    last: int                      # the frame after it
    box: tuple | None = None       # the room that 1.1 had for the words


# The page moves things in the same way, with the same numbers: POP and PULSE for the artwork, moves and written for the texts.
POP = ((0.80, 0.35), (0.93, 0.80), (1.02, 1.0), (1.045, 1.0), (1.03, 1.0), (1.012, 1.0))   # the artwork: a quick pop. Size and opacity
PULSE = (1.035, 1.026, 1.018, 1.011, 1.005)                                               # big artwork, every second beat
APPEAR = (0.35, 0.7)                                                                      # a text: only not all at once
ENTERS = {"pop": ((0.50, 0.40), (0.85, 0.80), (1.12, 1.0), (1.06, 1.0), (0.98, 1.0)),
          "slam": ((2.2, 0.25), (1.7, 0.50), (1.3, 0.80), (1.05, 1.0), (0.97, 1.0))}
FADE_IN, FADE_OUT = 12, 9
SLIDE, SLIDE_SEEN, SLIDE_FROM = 9, 5, 0.06      # frames until it is there, and until it is solid, and how far below it starts: a share of the height
BOUNCE = (1.09, 1.065, 1.045, 1.028, 1.014, 1.005)                                        # a text, every beat


def moves(anim: str | None, n: int, left: int, frame: int, beat: float) -> tuple[float, float, float]:
    """A text in the nth frame that it is there (from 0), `left` frames before it goes (1 is its last one): how big, how solid,
    and how far below its place, as a share of the height. frame: which one of the video this is. beat: how long one is, in
    frames. What is there when the video begins simply stands there, unless somebody chose how it comes."""
    size, opacity, down = 1.0, 1.0, 0.0
    if anim in ENTERS and n < len(ENTERS[anim]):
        size, opacity = ENTERS[anim][n]
    elif anim == "fade":
        opacity = min(1.0, (n + 1) / FADE_IN, left / FADE_OUT)
    elif anim == "slide" and n < SLIDE:
        opacity, down = min(1.0, (n + 1) / SLIDE_SEEN), SLIDE_FROM * (1 - (n + 1) / SLIDE) ** 3
    elif anim in ("none", "beat") and n < len(APPEAR) and frame > n:
        opacity = APPEAR[n]
    if anim == "beat":
        last = math.ceil((frame + 0.5) / beat) - 1                # which beat was the last one, and how long ago
        ago = frame - math.floor(last * beat + 0.5)
        size = BOUNCE[ago] if ago < len(BOUNCE) else 1.0
    return size, opacity, down


def written(anim: str, n: int, frames: int, parts: int, beat: float) -> int:
    """How many of its letters ("type") or words ("words") a text has in the nth frame of the `frames` that it is there."""
    if anim == "type":
        takes = max(1, min(2 * parts, 36, math.floor(0.6 * frames + 0.5)))
        return min(parts, math.ceil(parts * (n + 1) / takes))
    return min(parts, math.ceil((n + 0.5) / min(beat, 0.6 * frames / parts)))     # word k comes in frame round(k * step)


def _cover_from(plan: dict) -> int:
    return max(0, int((plan.get("cover") or {}).get("from_frame") or 0))


def _on_top(plan: dict) -> list[_Thing]:
    """Everything that lies over the pictures, what is in front last."""
    if _as_before(plan):
        return _on_top_before(plan)
    total, drop, cover, out = int(plan["frames"]), plan.get("drop_frame"), plan.get("cover") or {}, []
    if plan.get("cover_path") and cover.get("layout") in textart.CARDS:
        first, last = layers.span({"from": _cover_from(plan), **cover}, total, drop)
        out.append(_Thing("art", cover, first, last))
    for text in layers.texts(plan):
        if text.get("until") == "drop" and "to" not in (plan.get("hook") or {}):  # how 1.1 said it
            text["to"] = "drop"
        out.append(_Thing("text", textart.stood(text, plan), *layers.when(text, plan)))
    return out


def _on_top_before(plan: dict) -> list[_Thing]:
    """The same for a video of 1.0 or 1.1. Big artwork owned the middle there, so the words sat above it. Those that were at the
    top anyway kept the same shape from the first frame, so that they never jumped to other lines when the artwork came."""
    total, cover, hook = int(plan["frames"]), plan.get("cover") or {}, {**layers.TEXT, "text": "", **(plan.get("hook") or {}), "anim": None}
    # Words that go at the drop. When the drop is the first frame they would never be there at all, so then they stay.
    last = plan.get("drop_frame") if hook.get("until") == "drop" and plan.get("drop_frame") else total
    layout = cover.get("layout") if plan.get("cover_path") else None
    if layout not in textart.CARDS:
        return [_Thing("text", hook, 0, last, box=textart.SAFE)]
    start, box = _cover_from(plan), textart.CARDS[layout].hook_box
    art = _Thing("art", {**layers.ART, "layout": layout}, start, total)
    if layout == "corner":
        return [art, _Thing("text", hook, 0, last, box=box)]
    above = {**hook, "pos": "top"}
    if start and (hook["pos"] != "top" or hook["style"] == "big_center"):
        return [art, _Thing("text", hook, 0, min(start, last), box=textart.SAFE), _Thing("text", above, start, last, box=box)]
    return [art, _Thing("text", above, 0, last, box=box)]


def softens(layout) -> bool:
    """Was the picture behind the artwork soft and dark in this layout, before anybody could choose that? See layers.softens."""
    return layout in ("center", "endcard")


class _Overlay:
    def __init__(self, plan: dict, w: int, h: int):
        self.w, self.h, self.cover, self.things = w, h, plan.get("cover_path"), _on_top(plan)
        self.sprites, self.cuts, by = {}, {}, {"type": "letters", "words": "words"}
        self.parts = {i: textart.steps(thing.about)[by[anim]] for i, thing in enumerate(self.things) if (anim := thing.about.get("anim")) in by}
        self.beat = beat = 60 / float(plan["bpm"]) * 30
        self.beats = {round(i * 2 * beat) for i in range(int(plan["frames"] / beat / 2) + 1)}

    def _pose(self, thing: _Thing, n: int) -> tuple[float, float, float]:
        """How big and how solid it is in this frame, and how far below its place."""
        if thing.kind == "text":
            return moves(thing.about["anim"], n - thing.first, thing.last - n, n, self.beat)
        if thing.first and n - thing.first < len(POP):  # what is there from frame 0 is simply there
            return *POP[n - thing.first], 0.0
        if thing.about["layout"] != "corner":
            for i, size in enumerate(PULSE):
                if n - i in self.beats and n - i > 0:
                    return size, 1.0, 0.0
        return 1.0, 1.0, 0.0

    def _seen(self, i: int, n: int, opacity: float, box: tuple) -> list | None:
        """What _Sprite.draw wants to know: how much there is of a thing that is still coming in, or being written."""
        if parts := self.parts.get(i):
            thing = self.things[i]
            count = written(thing.about["anim"], n - thing.first, thing.last - thing.first, len(parts), self.beat)
            if count == len(parts):
                return None
            if self.cuts.get(i, (0,))[0] != count:      # only the last one is kept: there may be many, and they are big
                cut = textart.cut(thing.about, parts[:count], self.w, self.h, box)
                luma, colour = (np.asarray(mask, np.uint16) for mask in (cut, cut.reduce(2)))
                self.cuts[i] = count, [mask + (mask >> 7) for mask in (luma, colour, colour)]      # 255 is 256 here
            return self.cuts[i][1]
        return None if opacity == 1 else [np.uint16(round(opacity * 256))] * 3

    def draw(self, n: int, planes) -> None:
        for i, thing in enumerate(self.things):
            if thing.first <= n < thing.last:
                size, opacity, down = self._pose(thing, n)
                if (i, size) not in self.sprites:
                    above = round(SLIDE_FROM * self.h / 2) * 2 if thing.about.get("anim") == "slide" else 0
                    drawn = textart.on_frame(thing.about, thing.kind, self.w, self.h, self.cover, thing.box, size, above)
                    self.sprites[i, size] = _Sprite(*drawn) if drawn else None
                if (sprite := self.sprites[i, size]) and sprite.parts:
                    sprite.draw(planes, self._seen(i, n, opacity, sprite.box), round(down * self.h / 2) * 2)


def _planes(frame: np.ndarray, w: int, h: int):
    y, c = w * h, w * h // 4
    return frame[:y].reshape(h, w), frame[y:y + c].reshape(h // 2, w // 2), frame[y + c:].reshape(h // 2, w // 2)


def _whiten(planes, amount: float) -> None:
    levels = np.arange(256, dtype=np.float32)
    for plane, white in zip(planes, (235, 128, 128)):
        plane[...] = np.rint(levels + (white - levels) * amount).astype(np.uint8)[plane]


def _as_image(frame: np.ndarray, w: int, h: int, size: tuple[int, int]) -> Image.Image:
    y, u, v = (np.asarray(Image.fromarray(p).resize(size, Image.BILINEAR), np.float32) for p in _planes(frame, w, h))
    y, u, v = (y - 16) / 219, (u - 128) / 224, (v - 128) / 224
    rgb = np.stack([y + 1.5748 * v, y - 0.1873 * u - 0.4681 * v, y + 1.8556 * u], -1)
    return Image.fromarray((rgb.clip(0, 1) * 255).round().astype(np.uint8))


# ---------------------------------------------------------------- putting it together

def _encoder(audio: Path, out: Path, w: int, h: int, film: bool, log) -> subprocess.Popen:
    tags = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]
    return subprocess.Popen([
        ff.exe(), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{w}x{h}", "-r", "30", *tags, "-i", "pipe:0", "-i", str(audio),
        "-map", "0:v", "-map", "1:a", "-vf", "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709",
        "-c:v", "libx264", "-preset", "ultrafast" if film else "veryfast", "-crf", "23" if film else "17", "-profile:v", "high",
        # A film gets a key frame every 12, so that it follows a finger on the timeline at once.
        # 12 Mbit/s keeps the longest allowed video (58 s) under 100 MB. No B-frames: they need an edit list too.
        "-maxrate", "12M", "-bufsize", "24M", "-bf", "0", "-g", "12" if film else "60", "-pix_fmt", "yuv420p", *tags,
        "-c:a", "copy", "-map_metadata", "-1", "-use_editlist", "0", "-movflags", "+faststart", "-f", "mp4", str(out),
    ], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log)


def _part(out: Path) -> Path:
    """A hidden name to work under, new every time: when Mr. Postman is killed, its encoder lives on for a moment and
    still writes to the old one. What such a render left behind is thrown away here."""
    old = re.compile(rf"\.{re.escape(out.stem)}(\.[0-9a-f]{{8}})?\.part\.mp4")
    for file in out.parent.iterdir():
        if old.fullmatch(file.name):
            file.unlink(missing_ok=True)
    return out.with_name(f".{out.stem}.{uuid.uuid4().hex[:8]}.part.mp4")


class _Finish:
    """The last step for the pictures, before the words go on: the filter, and the softness behind big artwork."""

    def __init__(self, plan: dict, w: int, h: int, top: bool, grade: tuple | None = None):
        self.w, self.h, self.flash = w, h, _old_flash(plan)
        self.name, self.amount, old = grade or _grade(plan)
        if old:                    # _Look has done it already
            self.name = "none"
        things = [] if not top or _as_before(plan) else _on_top(plan)
        self.soft = next((range(t.first, t.last) for t in things if t.kind == "art" and layers.softens(t.about)), ())

    def __call__(self, frame: np.ndarray, n: int) -> np.ndarray:
        planes = _planes(frame, self.w, self.h)
        if n in self.flash:
            _whiten(planes, self.flash[n])
        if self.name == "none" and n not in self.soft:
            return frame
        if self.name != "none":
            planes = [np.asarray(p) for p in filters.apply(planes, self.name, self.amount, n)]
        if n in self.soft:
            planes = [_softened(p, dark) for p, dark in zip(planes, (16, 128, 128))]
        return np.concatenate([p.reshape(-1) for p in planes])


def _softened(plane: np.ndarray, dark: int) -> np.ndarray:
    """What `filter: blur() brightness()` does on the page, with the numbers in SOFT."""
    img = Image.fromarray(plane)
    small = img.reduce(max(1, round(img.width / 135)))
    table = [round(dark + (v - dark) * (1 - SOFT["dark"])) for v in range(256)]
    return np.asarray(small.filter(ImageFilter.GaussianBlur(SOFT["blur"] * small.width)).point(table).resize(img.size, Image.BICUBIC))


def _in_order(frames, finish: _Finish, helpers: int):
    """Finishes a few pictures at the same time and gives them back one after the other."""
    with ThreadPoolExecutor(helpers) as pool:
        waiting = deque()
        for n, frame in enumerate(frames):
            waiting.append(pool.submit(finish, frame, n))
            if len(waiting) > helpers:
                yield waiting.popleft().result()
        while waiting:
            yield waiting.popleft().result()


def _seen(plan: dict, frame: int, w: int, h: int, top: bool, keep: bool = False, grade: tuple | None = None) -> tuple[int, np.ndarray]:
    """One frame of the video, without reading the ones before it."""
    n = min(max(int(frame), 0), int(plan["frames"]) - 1)
    name, _, old = grade or _grade(plan)
    shots = _shots(plan, _soft_before(plan) if top else None)
    i = next(i for i, shot in enumerate(shots) if n < shot.at + shot.frames)
    seen = _joined(shots, i, n - shots[i].at, lambda k, j: _one(shots[k], j, w, h, name if old else "none", keep), w, h)
    return n, _Finish(plan, w, h, top, grade)(seen, n)


def picture(plan: dict, frame: int, out_jpg, w: int = 1080, h: int = 1920, top: bool = True) -> str:
    """One finished frame of the video as a jpg, without making the video. top: with the words and the artwork over it."""
    n, seen = _seen(plan, frame, w, h, top)
    if top:
        _Overlay(plan, w, h).draw(n, _planes(seen, w, h))
    return textart.save_jpg(_as_image(seen, w, h, (w, h)), out_jpg)


def look(plan: dict, frame: int, grade: str, out_jpg, w: int = 180, h: int = 320) -> str:
    """That moment with that filter at its full strength, and nothing on top. It comes out of what the film has read, so ten
    of them are there at once."""
    _, seen = _seen(plan, frame, *FILM, False, True, (grade if grade in GRADES else "none", 1.0, False))
    return textart.save_jpg(_as_image(seen, *FILM, (w, h)), out_jpg)


def _soft_before(plan: dict) -> int | None:
    """In videos of 1.0 and 1.1: from which frame the clips are only a background for the artwork. That was done to each
    clip by itself, before the changes between them."""
    layout = (plan.get("cover") or {}).get("layout")
    return _cover_from(plan) if _as_before(plan) and plan.get("cover_path") and softens(layout) else None


def _old_flash(plan: dict) -> dict:
    """Plans from before 1.1 have one flash, on the drop. Never on the first frame."""
    drop = plan.get("drop_frame")
    return {drop + i: a for i, a in enumerate(FLASH)} if plan.get("flash") and drop else {}


def film_key(plan: dict) -> str:
    """The same for two plans with the same film. The texts and the artwork on top are not in it."""
    shots = [astuple(shot) for shot in _shots(plan, None)]
    pictures = [(seg.get("clip_id"), _changed(seg["path"]) if seg.get("clip_id") == ARTWORK else 0) for seg in plan["segments"]]
    about = VERSION, str(plan["song_path"]), float(plan["start"]), int(plan["frames"]), _grade(plan), sorted(_old_flash(plan).items()), pictures, shots
    return hashlib.sha1(json.dumps(about).encode()).hexdigest()[:16]


def _changed(path) -> int:
    """The id of a clip changes when its file does. The artwork has no such id."""
    return os.stat(path).st_mtime_ns if os.path.isfile(path) else 0


def film(plan: dict, out_path, on_progress=None) -> dict:
    """The video without its texts and artwork, small and as quick as possible: somebody is waiting for it."""
    return _make(plan, out_path, on_progress, True)


def render(plan: dict, out_path, on_progress=None) -> dict:
    """Makes the video. `on_progress` gets a number from 0 to 1. If it raises, the render stops and cleans up."""
    out = Path(out_path).absolute()
    drop, total = plan.get("drop_frame"), int(plan["frames"])
    thumb = paths.thumbs_dir() / f"{out.stem}.jpg", min(total - 1, drop + 12 if drop is not None else total // 3)
    return {**_make(plan, out, on_progress, False, thumb), "thumb": str(thumb[0])}


def _make(plan: dict, out_path, on_progress, film: bool, thumb: tuple | None = None) -> dict:
    w, h = FILM if film else (int(plan.get("width") or 1080), int(plan.get("height") or 1920))
    total = int(plan["frames"])
    seconds = total / 30
    out = Path(out_path).absolute()
    out.parent.mkdir(parents=True, exist_ok=True)
    part = _part(out)  # the real name only ever holds a finished video
    name, _, old = _grade(plan)

    def tell(done: float) -> None:
        if on_progress:
            on_progress(min(1.0, done))

    encoder = frames = done = None
    with tempfile.TemporaryDirectory(prefix="mrpostman-") as tmp, tempfile.TemporaryFile() as log, ThreadPoolExecutor(1) as helper:
        try:
            tell(0.0)
            shots = _shots(plan, None if film else _soft_before(plan))
            sound = helper.submit(_audio, {**plan, "fade": None} if film else plan, seconds, Path(tmp))   # the page fades a film itself
            frames = _Footage(shots, w, h, name if old else "none", _is_old(plan) and _as_before(plan) and not film, film)
            overlay = None if film else _Overlay(plan, w, h)
            audio = sound.result()
            tell(0.05)
            encoder = _encoder(audio, part, w, h, film, log)
            done = _in_order(frames, _Finish(plan, w, h, not film), 3)
            try:
                for n, frame in enumerate(done):
                    if overlay:
                        overlay.draw(n, _planes(frame, w, h))
                    if thumb and n == thumb[1]:
                        _as_image(frame, w, h, (360, 640)).save(thumb[0], quality=86)
                    encoder.stdin.write(frame.data)
                    if n % 10 == 0:
                        tell(0.05 + 0.92 * n / total)
                encoder.stdin.close()
            except BrokenPipeError:
                pass  # the encoder stopped early; its log says why
            try:
                code = encoder.wait(timeout=120)
            except subprocess.TimeoutExpired:
                raise FFError("Saving the video got stuck. Restart Mr. Postman and try again.")
            if code or not part.exists():
                log.seek(0)
                detail = ff.tail(log.read())
                raise ff.output_problem(detail) or FFError("The video could not be saved. Try again.", detail)
            os.replace(part, out)
        finally:
            if frames:
                frames.close()
            if done:
                done.close()
            if encoder and encoder.poll() is None:
                encoder.kill()
                encoder.wait()
            part.unlink(missing_ok=True)
    tell(1.0)
    return {"path": str(out), "duration": seconds, "size": out.stat().st_size}
