"""Turns a VideoPlan into a finished mp4.

Every segment is decoded to raw frames, counted, and handed one by one to a single encoder. That is why a
cut can only land on the frame the plan says: no clip is ever joined to another by time, only by frame number.
"""

import os
import queue
import re
import subprocess
import tempfile
import threading
import uuid
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from . import ff, paths, textart
from .ff import FFError

RATE = 48000
AAC_FRAME = 1024
CEILING = 10 ** (-1 / 20)          # -1 dBTP
FLASH = (0.92, 0.55, 0.22)         # how white the drop frame and the two after it are
PUNCH, PUNCH_FRAMES = 0.17, 3.2    # extra zoom on the drop frame, and how fast it lets go
SPIN_UP = 3                        # segments decoded ahead of time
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


# ---------------------------------------------------------------- sound

def _true_peak(audio: np.ndarray) -> float:
    """Loudest point between the samples too, which is what clips on a phone."""
    from scipy.signal import resample_poly

    return float(np.abs(resample_poly(audio, 4, 1, axis=0)).max(initial=0.0))


def _cut_song(path, start: float, seconds: float) -> np.ndarray:
    song = ff.decode_audio(path, sr=RATE, channels=2)
    first, count = round(start * RATE), round(seconds * RATE)
    if first < 0 or first >= len(song):
        raise FFError(f"This video starts after the end of “{Path(path).name}”. Press New clips to make it again.")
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


def _audio(plan: dict, seconds: float, folder: Path) -> Path:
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
    drop: int | None               # frame of the segment the drop lands on
    soft: bool                     # blurred and dark, behind a big cover


def _shots(plan: dict, soft_from: int | None) -> list[_Shot]:
    shots, at = [], 0
    for seg in plan["segments"]:
        length = int(seg["frames"])
        if length <= 0:
            continue
        drop = plan.get("drop_frame")
        drop = None if drop is None else drop - at
        edge = length if soft_from is None else min(max(soft_from - at, 0), length)
        for first, frames, soft in ((0, edge, False), (edge, length - edge, True)):
            if frames:
                shots.append(_Shot(seg["path"], float(seg["src_start"]) + first / 30, frames, first, length,
                                   float(seg.get("zoom") or 1.0), drop, soft))
        at += length
    if at != plan["frames"]:
        raise FFError("This video's plan does not add up. Press New clips to make it again.", f"{at} frames, expected {plan['frames']}")
    return shots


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


class _Decoder(threading.Thread):
    """Decodes one shot in the background, a few frames ahead of the encoder."""

    def __init__(self, shot: _Shot, w: int, h: int, grade: str):
        super().__init__(daemon=True)
        self.shot, self.w, self.h, self.grade = shot, w, h, grade
        self.ready: queue.Queue = queue.Queue(maxsize=12)
        self.stopped = threading.Event()
        self.process = None
        self.start()

    def _command(self, start: float, need: int, loop: bool) -> tuple[list, Path | None]:
        shot, probe = self.shot, self.probe
        # A blurred background is worked on small and blown up at the end: same look, a tenth of the work.
        w, h = (self.w // 8 // 2 * 2, self.h // 8 // 2 * 2) if shot.soft else (self.w, self.h)
        look, folder = ff.picture_filters(probe, w, h)
        start = max(start, 0)
        lead = min(start, LEAD) if probe.lands_late else 0
        chain = [f"trim=start={lead:.4f}" if lead else "", "fps=30", *look]
        if loop:
            chain.append(f"loop=loop=-1:size={need}:start=0")
        chain += [GRADES.get(self.grade, ""), _zoom_filter(shot)]
        if shot.soft:
            chain += ["gblur=sigma=4.5", "lutyuv=y=16+(val-16)*0.58:u=128+(val-128)*0.75:v=128+(val-128)*0.75", f"scale={self.w}:{self.h}:flags=bicubic"]
        args = ["-hide_banner", "-nostdin", "-loglevel", "error", "-ss", f"{start - lead:.4f}", "-i", os.path.abspath(shot.path),
                "-map", "0:V:0", "-an", "-sn", "-dn", "-vf", ",".join(c for c in chain if c),
                "-frames:v", str(need), "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "yuv420p", "pipe:1"]
        return args, folder

    def _pump(self, start: float, need: int, loop: bool) -> tuple[int, str]:
        size, got = self.w * self.h * 3 // 2, 0
        args, folder = self._command(start, need, loop)
        with tempfile.TemporaryFile() as log:
            self.process = subprocess.Popen([ff.exe(), *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log, cwd=folder)
            try:
                while got < need and not self.stopped.is_set():
                    frame = np.empty(size, np.uint8)
                    if self.process.stdout.readinto(frame.data) != size:
                        break
                    got += 1
                    if 0 < need - got <= HOLD:
                        self.last = frame.copy()  # the frame itself gets drawn on
                    self._put(frame)
            finally:
                self.process.stdout.close()
                self.process.kill()
                self.process.wait()
            log.seek(0)
            return got, ff.tail(log.read())

    def _put(self, item) -> None:
        while not self.stopped.is_set():
            try:
                return self.ready.put(item, timeout=0.2)
            except queue.Full:
                continue

    def run(self) -> None:
        try:
            shot = self.shot
            self.probe = ff.probe(shot.path)
            if not self.probe.has_video:
                raise FFError(f"“{Path(shot.path).name}” has no picture in it, only sound. Take it out of your clips.")
            got, detail = self._pump(shot.src_start, shot.frames, loop=False)
            short = shot.frames - got
            if got and short <= HOLD:
                for _ in range(short):
                    self._put(self.last.copy())
            elif short and not self.stopped.is_set():  # ran out of clip: go round again from its start
                self.shot = _Shot(**{**vars(shot), "first": shot.first + got})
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


def _footage(shots: list[_Shot], w: int, h: int, grade: str):
    waiting, running = deque(shots), deque()
    try:
        while waiting or running:
            while waiting and len(running) < SPIN_UP:
                running.append(_Decoder(waiting.popleft(), w, h, grade))
            for _ in range(running[0].shot.frames):
                yield running[0].frame()
            running.popleft().stop()
    finally:
        for decoder in running:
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


class _Overlay:
    ENTER = ((0.80, 0.35), (0.93, 0.80), (1.02, 1.0), (1.045, 1.0), (1.03, 1.0), (1.012, 1.0))  # size, opacity: a quick pop
    PULSE = (1.035, 1.026, 1.018, 1.011, 1.005)                                               # every second beat

    def __init__(self, plan: dict, w: int, h: int):
        cover, hook = plan.get("cover") or {}, plan.get("hook") or {}
        layout = cover.get("layout", "none")
        self.cover = textart.cover_png(plan.get("cover_path"), layout, w, h)
        self.card = textart.CARDS[layout] if self.cover else None
        self.start = max(0, int(cover.get("from_frame") or 0)) if self.cover else None
        self.big = self.card is not None and layout != "corner"
        self.soft_from = self.start if layout in ("center", "endcard") and self.cover else None
        self.sprites = {}
        beat = 60 / float(plan["bpm"]) * 30
        self.beats = {round(i * 2 * beat) for i in range(int(plan["frames"] / beat / 2) + 1)} if self.big else set()

        # A big cover owns the middle, so the hook sits above it. One that is at the top anyway keeps the same
        # shape from the first frame, so its words never jump to other lines when the cover arrives.
        box = self.card.hook_box if self.card else None
        self.hook = self.hook_with_cover = _Sprite(textart.hook_png({**hook, "pos": "top"} if self.big else hook, w, h, box))
        if self.big and self.start and (hook.get("pos") == "center" or hook.get("style") == "big_center"):
            self.hook = _Sprite(textart.hook_png(hook, w, h))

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
        (self.hook_with_cover if showing else self.hook).draw(planes)


def _planes(frame: np.ndarray, w: int, h: int):
    y, c = w * h, w * h // 4
    return frame[:y].reshape(h, w), frame[y:y + c].reshape(h // 2, w // 2), frame[y + c:].reshape(h // 2, w // 2)


def _whiten(planes, amount: float) -> None:
    levels = np.arange(256, dtype=np.float32)
    for plane, white in zip(planes, (235, 128, 128)):
        plane[...] = np.rint(levels + (white - levels) * amount).astype(np.uint8)[plane]


def _save_thumb(frame: np.ndarray, w: int, h: int, out: Path) -> None:
    y, u, v = (np.asarray(Image.fromarray(p).resize((360, 640), Image.BILINEAR), np.float32) for p in _planes(frame, w, h))
    y, u, v = (y - 16) / 219, (u - 128) / 224, (v - 128) / 224
    rgb = np.stack([y + 1.5748 * v, y - 0.1873 * u - 0.4681 * v, y + 1.8556 * u], -1)
    Image.fromarray((rgb.clip(0, 1) * 255).round().astype(np.uint8)).save(out, quality=86)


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
    flash = {drop + i: a for i, a in enumerate(FLASH)} if plan.get("flash") and drop else {}  # not on the first frame
    thumb_at = min(total - 1, drop + 12 if drop is not None else total // 3)

    def tell(done: float) -> None:
        if on_progress:
            on_progress(min(1.0, done))

    encoder = None
    with tempfile.TemporaryDirectory(prefix="mrpostman-") as tmp, tempfile.TemporaryFile() as log:
        try:
            tell(0.0)
            overlay = _Overlay(plan, w, h)
            shots = _shots(plan, overlay.soft_from)
            audio = _audio(plan, seconds, Path(tmp))
            tell(0.05)
            encoder = _encoder(audio, part, w, h, preview, log)
            frames = _footage(shots, w, h, plan.get("grade") or "none")
            try:
                for n, frame in enumerate(frames):
                    planes = _planes(frame, w, h)
                    if n in flash:
                        _whiten(planes, flash[n])  # under the text, so the hook never blinks away
                    overlay.draw(n, planes)
                    if n == thumb_at:
                        _save_thumb(frame, w, h, thumb)
                    encoder.stdin.write(frame.data)
                    if n % 10 == 0:
                        tell(0.05 + 0.92 * n / total)
                encoder.stdin.close()
            except BrokenPipeError:
                pass  # the encoder stopped early; its log says why
            finally:
                frames.close()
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
            if encoder and encoder.poll() is None:
                encoder.kill()
                encoder.wait()
            part.unlink(missing_ok=True)
    tell(1.0)
    return {"path": str(out), "duration": seconds, "size": out.stat().st_size, "thumb": str(thumb)}
