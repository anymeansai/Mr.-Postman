"""Turns a VideoPlan into a finished mp4.

Every segment is decoded to raw frames, counted, and handed one by one to a single encoder. That is why a
cut can only land on the frame the plan says: no clip is ever joined to another by time, only by frame number.

A fade or a whip shows two clips at once. Then the old one is read a few frames longer and the new one starts a few
frames early, and the cut frame itself is the middle, where the new picture takes over.
"""

import io
import math
import os
import queue
import random
import re
import subprocess
import tempfile
import threading
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from . import ff, paths, textart
from .ff import FFError

RATE = 48000
AAC_FRAME = 1024
CEILING = 10 ** (-1 / 20)          # -1 dBTP
FLASH = (0.92, 0.55, 0.22)         # how white the drop frame and the two after it are
PUNCH, PUNCH_FRAMES = 0.17, 3.2    # extra zoom on the drop frame, and how fast it lets go
SPIN_UP = 3                        # segments decoded at the same time
SPIN_UP_PREVIEW = 6                # the pictures are small then, and somebody is waiting
HOLD = 5                           # a clip this many frames short stands still: jumping back for a blink looks like a mistake
LEAD = 2                           # seconds a camcorder clip is read early: the longest time between two of its key frames
STUCK = 90                         # seconds without a single frame before a clip counts as broken

GRADES = {
    "none": "",
    "warm": "eq=contrast=1.06:saturation=1.10:gamma_r=1.10:gamma_b=0.88",
    "cold": "eq=contrast=1.10:saturation=0.88:gamma_r=0.90:gamma_b=1.14",
    "mono": "eq=contrast=1.18:saturation=0",
    "punch": "eq=contrast=1.15:saturation=1.35:gamma=1.04",
}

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
    from scipy.signal import resample_poly

    return float(np.abs(resample_poly(audio, 4, 1, axis=0)).max(initial=0.0))


def _cut_song(path, start: float, seconds: float) -> np.ndarray:
    song = ff.decode_audio(path, sr=RATE, channels=2)
    first, count = round(start * RATE), round(seconds * RATE)
    if first < 0 or first >= len(song):
        raise FFError(f"This video starts after the end of “{Path(path).name}”. Press New version to make it again.")
    piece = song[first:first + count]
    if len(piece) < count:
        piece = np.concatenate([piece, np.zeros((count - len(piece), 2), np.float32)])
    piece = piece.copy()
    fade_in, fade_out = round(0.010 * RATE), round(0.150 * RATE)
    piece[:fade_in] *= np.linspace(0, 1, fade_in, dtype=np.float32)[:, None]
    piece[-fade_out:] *= np.linspace(1, 0, fade_out, dtype=np.float32)[:, None]
    return piece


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
    about = (*_stamp(plan["song_path"]), float(plan["start"]), seconds)
    sound = _sounds.get(about)
    if sound is None:
        sound = _make_audio(plan, seconds, folder).read_bytes()
        _sounds.put(about, sound)
    out.write_bytes(sound)
    return out


def _make_audio(plan: dict, seconds: float, folder: Path) -> Path:
    piece = _cut_song(plan["song_path"], float(plan["start"]), seconds)
    # One fixed turn-down, not a limiter: the kick and the sub stay exactly as they were mastered.
    piece *= min(1.0, CEILING / max(_true_peak(piece), 1e-9))
    out = folder / "song.aac"
    for _ in range(4):  # AAC can overshoot a hard-mastered peak a little, so measure what really comes out
        _encode_audio(piece, out)
        over = _true_peak(ff.decode_audio(out, sr=RATE, channels=2)) / CEILING
        if over <= 1.005:
            break
        piece /= over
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


def _is_old(plan: dict) -> bool:
    """Made before 1.1: only hard cuts, and the drop always punches."""
    return not any("into" in seg for seg in plan["segments"])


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
        for first, frames, soft in ((0, edge, False), (edge, length - edge, True)):
            if frames:
                shots.append(_Shot(seg["path"], start + (0 if still else first / 30), frames, first, length,
                                   float(seg.get("zoom") or 1.0), drop, soft, at + first, kind, move, still=still))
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
    preview the plain pictures are kept, so that a change in the editor hardly has to decode anything.
    """

    def __init__(self, shot: _Shot, w: int, h: int, grade: str, baked: bool = True, keep: bool = False, alone: bool = False):
        super().__init__(daemon=True)
        self.shot, self.w, self.h, self.grade, self.baked, self.keep, self.alone = shot, w, h, grade, baked, keep, alone
        # A blurred background is worked on small and blown up at the end: same look, a tenth of the work.
        self.small = (w // 8 // 2 * 2, h // 8 // 2 * 2) if shot.soft else (w, h)
        self.look = None if baked else _Look(shot, *self.small, w, h, grade)
        self.ready: queue.Queue = queue.Queue(maxsize=12)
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
            chain += [GRADES.get(self.grade, ""), _zoom_filter(shot)]
            if shot.soft:
                chain += ["gblur=sigma=4.5", "lutyuv=y=16+(val-16)*0.58:u=128+(val-128)*0.75:v=128+(val-128)*0.75", f"scale={self.w}:{self.h}:flags=bicubic"]
        few = ["-threads", "2"] if self.keep else []  # for a preview many run at once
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
    """GRADES as three tables of 256 (luma, blue, red), worked out the way ffmpeg's eq does it, and the dimming behind a cover."""
    told = dict(part.split("=") for part in GRADES.get(grade, "")[3:].split(":") if part)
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
    """Colours, zoom, shake and the blur behind a big cover, for one shot. Runs in the shot's own thread."""

    def __init__(self, shot: _Shot, pw: int, ph: int, w: int, h: int, grade: str):
        self.shot, self.pw, self.ph, self.w, self.h = shot, pw, ph, w, h
        self.curves = _curves(grade if grade in GRADES else "none", shot.soft)

    def __call__(self, frame: np.ndarray, n: int) -> np.ndarray:
        pose, out = _pose(self.shot, n), []
        if not self.curves and pose == (1.0, 0, 0, 0):
            return frame.copy()
        for i, plane in enumerate(_planes(frame, self.pw, self.ph)):
            img = Image.fromarray(plane)
            if self.curves:
                img = img.point(self.curves[i])
            img = _moved(img, *pose)
            if self.shot.soft:
                full = (self.w, self.h) if i == 0 else (self.w // 2, self.h // 2)
                blur = 4.5 * self.pw / 134  # 134 = the width it is worked on for a full video
                img = img.filter(ImageFilter.GaussianBlur(blur)).resize(full, Image.BICUBIC)
            out.append(np.asarray(img).reshape(-1))
        return np.concatenate(out)


def _moved(img: Image.Image, size: float, x: float, y: float, turn: float) -> Image.Image:
    w, h = img.size
    if x == y == turn == 0:
        if size == 1:
            return img
        side, top = w * (1 - 1 / size) / 2, h * (1 - 1 / size) / 2
        return img.resize((w, h), Image.BICUBIC, (side, top, w - side, h - top))
    cos, sin = math.cos(math.radians(turn)) / size, math.sin(math.radians(turn)) / size
    left, top = w / 2 + x * w, h / 2 + y * w  # `y` counts in widths too, so a turn stays a turn
    return img.transform((w, h), Image.AFFINE, (cos, sin, left - cos * w / 2 - sin * h / 2,
                                                -sin, cos, top + sin * w / 2 - cos * h / 2), Image.BICUBIC)


# ---------------------------------------------------------------- from one picture to the next

# These work on the finished pictures, just under the words and the artwork. `step` counts from the cut frame, which is 0.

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

    def __init__(self, shots: list[_Shot], w: int, h: int, grade: str, baked: bool, preview: bool):
        self.shots, self.w, self.h, self.grade, self.baked, self.preview = shots, w, h, grade, baked, preview
        self.running: dict[int, _Decoder] = {}
        self._keep_up(0)

    def _keep_up(self, i: int) -> None:
        room = (SPIN_UP_PREVIEW if self.preview else SPIN_UP) - (i - 1 in self.running)
        for k in range(i, min(i + room, len(self.shots))):
            if k not in self.running:
                self.running[k] = _Decoder(self.shots[k], self.w, self.h, self.grade, self.baked, keep=self.preview)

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


def _one(shot: _Shot, j: int, w: int, h: int, grade: str) -> np.ndarray:
    """Frame j of a shot, without reading the ones before it when that can be helped."""
    later = 0 if shot.still else max(j, -_before(shot))
    decoder = _Decoder(replace(shot, src_start=shot.src_start + later / 30, frames=1, first=shot.first + j, lead=0, tail=0),
                       w, h, grade, baked=False, alone=True)
    try:
        return decoder.frame()
    except _Ended:  # this clip is too short and goes round: where it is by then only shows when it is read from the start
        decoder = _Decoder(shot, w, h, grade, baked=False)
        for _ in range(shot.lead + j):
            decoder.frame()
        return decoder.frame()
    finally:
        decoder.stop()


# ---------------------------------------------------------------- what goes on top

class _Sprite:
    """A see-through picture, turned into yuv once so laying it over a frame costs a millisecond."""

    def __init__(self, img: Image.Image, opacity: float = 1.0):
        w, h = img.size
        self.parts = []
        box = img.getchannel("A").getbbox()
        if not box or opacity <= 0:
            return
        x0, y0, x1, y1 = box[0] // 2 * 2, box[1] // 2 * 2, min(w, (box[2] + 1) // 2 * 2), min(h, (box[3] + 1) // 2 * 2)
        rgba = np.asarray(img.crop((x0, y0, x1, y1)), np.float32)
        alpha = rgba[..., 3] / 255 * opacity
        r, g, b = (rgba[..., i] / 255 for i in range(3))
        luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
        planes = (16 + 219 * luma, 128 + 224 * (b - luma) / 1.8556, 128 + 224 * (r - luma) / 1.5748)
        for i, plane in enumerate(planes):
            a, ink, step = alpha, plane * alpha, 1
            if i:  # colour is stored at half size
                a, ink = (x.reshape(x.shape[0] // 2, 2, -1, 2).mean((1, 3)) for x in (a, ink))
                step = 2
            keep = 256 - np.rint(a * 256).astype(np.uint16)
            add = np.minimum(np.rint(ink * 256), 65535 - keep * 255.0).astype(np.uint16)
            self.parts.append((slice(y0 // step, y1 // step), slice(x0 // step, x1 // step), keep, add))

    def draw(self, planes) -> None:
        for plane, (rows, cols, keep, add) in zip(planes, self.parts):
            under = plane[rows, cols]
            under[...] = (under * keep + add) >> 8


def _resized(img: Image.Image, scale: float) -> Image.Image:
    """The same picture, grown or shrunk around the middle of what is on it."""
    box = img.getchannel("A").getbbox()
    if scale == 1 or not box:
        return img
    piece = img.crop(box)
    piece = piece.resize((round(piece.width * scale), round(piece.height * scale)), Image.BICUBIC)
    out = Image.new("RGBA", img.size, (0, 0, 0, 0))
    out.paste(piece, (round((box[0] + box[2] - piece.width) / 2), round((box[1] + box[3] - piece.height) / 2)))
    return out


@lru_cache(maxsize=8)
def _words(text: str, style: str, pos: str, w: int, h: int, box: tuple | None = None) -> Image.Image:
    return textart.hook_png({"text": text, "style": style, "pos": pos}, w, h, box)


@lru_cache(maxsize=4)
def _known_cover(stamp: tuple, layout: str, w: int, h: int) -> Image.Image | None:
    return textart.cover_png(stamp[0], layout, w, h)


def _cover(path, layout: str, w: int, h: int) -> Image.Image | None:
    """The artwork takes a third of a second to draw and hardly ever changes."""
    known = path and layout in textart.CARDS and os.path.isfile(path)
    return _known_cover(_stamp(path), layout, w, h) if known else textart.cover_png(path, layout, w, h)


def _cover_from(plan: dict) -> int:
    return max(0, int((plan.get("cover") or {}).get("from_frame") or 0))


def _soft_from(plan: dict) -> int | None:
    """From which frame the footage is only a background for the cover art."""
    layout = (plan.get("cover") or {}).get("layout")
    return _cover_from(plan) if plan.get("cover_path") and layout in ("center", "endcard") else None


class _Overlay:
    ENTER = ((0.80, 0.35), (0.93, 0.80), (1.02, 1.0), (1.045, 1.0), (1.03, 1.0), (1.012, 1.0))  # size, opacity: a quick pop
    PULSE = (1.035, 1.026, 1.018, 1.011, 1.005)                                               # every second beat

    def __init__(self, plan: dict, w: int, h: int):
        cover, hook = plan.get("cover") or {}, plan.get("hook") or {}
        layout = cover.get("layout", "none")
        self.cover = _cover(plan.get("cover_path"), layout, w, h)
        self.card = textart.CARDS[layout] if self.cover else None
        self.start = _cover_from(plan) if self.cover else None
        # Words that go at the drop. When the drop is the first frame they would never be there at all, so then they stay.
        self.gone = plan.get("drop_frame") if hook.get("until") == "drop" else None
        self.big = self.card is not None and layout != "corner"
        self.sprites = {}
        beat = 60 / float(plan["bpm"]) * 30
        self.beats = {round(i * 2 * beat) for i in range(int(plan["frames"] / beat / 2) + 1)} if self.big else set()

        # A big cover owns the middle, so the hook sits above it. One that is at the top anyway keeps the same
        # shape from the first frame, so its words never jump to other lines when the cover arrives.
        box = self.card.hook_box if self.card else None
        look = hook.get("text") or "", hook.get("style"), hook.get("pos") or "top"
        self.hook = self.hook_with_cover = _Sprite(_words(look[0], look[1], "top" if self.big else look[2], w, h, box))
        if self.big and self.start and (hook.get("pos", "top") != "top" or hook.get("style") == "big_center"):
            self.hook = _Sprite(_words(*look, w, h))

    def _pose(self, n: int) -> tuple[float, float]:
        age = n - self.start
        if self.start and age < len(self.ENTER):  # a cover that is there from frame 0 is simply there
            return self.ENTER[age]
        for i, scale in enumerate(self.PULSE):
            if n - i in self.beats and n - i > 0:
                return scale, 1.0
        return 1.0, 1.0

    def draw(self, n: int, planes) -> None:
        showing = self.cover is not None and n >= self.start
        if showing:
            pose = self._pose(n)
            if pose not in self.sprites:
                self.sprites[pose] = _Sprite(_resized(self.cover, pose[0]), pose[1])
            self.sprites[pose].draw(planes)
        if not self.gone or n < self.gone:
            (self.hook_with_cover if showing else self.hook).draw(planes)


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

def _encoder(audio: Path, out: Path, w: int, h: int, preview: bool, log) -> subprocess.Popen:
    tags = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]
    return subprocess.Popen([
        ff.exe(), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{w}x{h}", "-r", "30", *tags, "-i", "pipe:0", "-i", str(audio),
        "-map", "0:v", "-map", "1:a", "-vf", "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709",
        "-c:v", "libx264", "-preset", "ultrafast" if preview else "veryfast", "-crf", "24" if preview else "17", "-profile:v", "high",
        # 12 Mbit/s keeps the longest allowed video (58 s) under 100 MB. No B-frames: they need an edit list too.
        "-maxrate", "12M", "-bufsize", "24M", "-bf", "0", "-g", "60", "-pix_fmt", "yuv420p", *tags,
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


def picture(plan: dict, frame: int, out_jpg, w: int = 1080, h: int = 1920) -> str:
    """One finished frame of the video as a jpg, words and artwork and all, without making the video."""
    n = min(max(int(frame), 0), int(plan["frames"]) - 1)
    shots, grade = _shots(plan, _soft_from(plan)), plan.get("grade") or "none"
    i = next(i for i, shot in enumerate(shots) if n < shot.at + shot.frames)
    seen = _joined(shots, i, n - shots[i].at, lambda k, j: _one(shots[k], j, w, h, grade), w, h)
    planes = _planes(seen, w, h)
    if n in (flash := _old_flash(plan)):
        _whiten(planes, flash[n])
    _Overlay(plan, w, h).draw(n, planes)
    return textart.save_jpg(_as_image(seen, w, h, (w, h)), out_jpg)


def warm(plan: dict, on_progress=None) -> None:
    """Reads the clips and the sound of this plan for its previews, so that the first change in the editor is quick too.
    Nothing is made. Stops when `on_progress` raises, like render()."""
    with tempfile.TemporaryDirectory(prefix="mrpostman-") as tmp, ThreadPoolExecutor(1) as helper:
        sound = helper.submit(_audio, plan, int(plan["frames"]) / 30, Path(tmp))
        frames = _Footage(_shots(plan, _soft_from(plan)), 540, 960, plan.get("grade") or "none", False, True)
        try:
            for n, _ in enumerate(frames):
                if on_progress and n % 10 == 0:
                    on_progress(n / plan["frames"])
        finally:
            frames.close()
        sound.result()


def _old_flash(plan: dict) -> dict:
    """Plans from before 1.1 have one flash, on the drop. Never on the first frame."""
    drop = plan.get("drop_frame")
    return {drop + i: a for i, a in enumerate(FLASH)} if plan.get("flash") and drop else {}


def render(plan: dict, out_path, on_progress=None, preview: bool = False) -> dict:
    """Makes the video. `on_progress` gets a number from 0 to 1. If it raises, the render stops and cleans up."""
    w, h = (540, 960) if preview else (int(plan.get("width") or 1080), int(plan.get("height") or 1920))
    total = int(plan["frames"])
    seconds = total / 30
    out = Path(out_path).absolute()
    out.parent.mkdir(parents=True, exist_ok=True)
    part = _part(out)  # the real name only ever holds a finished video
    thumb = paths.thumbs_dir() / f"{out.stem}.jpg"
    drop = plan.get("drop_frame")
    flash, grade = _old_flash(plan), plan.get("grade") or "none"
    thumb_at = min(total - 1, drop + 12 if drop is not None else total // 3)

    def tell(done: float) -> None:
        if on_progress:
            on_progress(min(1.0, done))

    encoder = frames = None
    with tempfile.TemporaryDirectory(prefix="mrpostman-") as tmp, tempfile.TemporaryFile() as log, ThreadPoolExecutor(1) as helper:
        try:
            tell(0.0)
            shots = _shots(plan, _soft_from(plan))
            sound = helper.submit(_audio, plan, seconds, Path(tmp))
            frames = _Footage(shots, w, h, grade, _is_old(plan) and not preview, preview)
            overlay = _Overlay(plan, w, h)
            audio = sound.result()
            tell(0.05)
            encoder = _encoder(audio, part, w, h, preview, log)
            try:
                for n, frame in enumerate(frames):
                    planes = _planes(frame, w, h)
                    if n in flash:
                        _whiten(planes, flash[n])  # under the text, so the hook never blinks away
                    overlay.draw(n, planes)
                    if n == thumb_at:
                        _as_image(frame, w, h, (360, 640)).save(thumb, quality=86)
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
            if encoder and encoder.poll() is None:
                encoder.kill()
                encoder.wait()
            part.unlink(missing_ok=True)
    tell(1.0)
    return {"path": str(out), "duration": seconds, "size": out.stat().st_size, "thumb": str(thumb)}
