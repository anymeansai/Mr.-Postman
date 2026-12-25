"""Everything that talks to the bundled ffmpeg. There is no ffprobe, so files are read by asking ffmpeg."""

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

import numpy as np

HDR_TRANSFERS = ("arib-std-b67", "smpte2084")  # HLG (iPhone) and PQ


class FFError(Exception):
    """`str(error)` is safe to show to the person. `.detail` holds ffmpeg's last lines for the log."""

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail


@lru_cache(maxsize=1)
def exe() -> str:
    if own := os.environ.get("MRPOSTMAN_FFMPEG"):  # the Android app brings one of its own
        return own
    import imageio_ffmpeg

    try:
        return imageio_ffmpeg.get_ffmpeg_exe()
    except RuntimeError as e:
        raise FFError("Mr. Postman's video tool is missing. Download Mr. Postman again and replace the old copy.", str(e))


def tail(stderr: bytes | str) -> str:
    text = stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else stderr
    return "\n".join(text.strip().splitlines()[-15:])


def problem(path, detail: str = "") -> FFError:
    """The plain-words error for a file ffmpeg could not use. Always names the file."""
    name = Path(path).name
    low = detail.lower()
    if not Path(path).exists():
        text = f"“{name}” is not there any more. It may have been moved, renamed or deleted."
    elif "operation not permitted" in low or "permission denied" in low:
        text = f"Mr. Postman is not allowed to open “{name}”. Move it into the Mr Postman folder and try again."
    elif "moov atom not found" in low:
        text = f"“{name}” is not a complete file. The download or export probably stopped early, so make or download it again."
    else:
        text = f"“{name}” can't be read. It may be damaged or not a type Mr. Postman knows, so export or download it again."
    return FFError(text, detail)


def output_problem(detail: str) -> FFError | None:
    if "no space left" in detail.lower():
        return FFError("This computer has run out of disk space. Free up a few gigabytes and try again.", detail)
    return None


def _call(args: list[str], timeout: float, stdout=subprocess.DEVNULL, cwd=None) -> subprocess.CompletedProcess:
    cmd = [exe(), "-hide_banner", "-nostdin", *map(str, args)]
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.PIPE, timeout=timeout, cwd=cwd)
    except subprocess.TimeoutExpired as e:
        raise FFError("This took far too long, so it was stopped. Try again, or try a shorter file.", tail(e.stderr or b""))


def run(args: list[str], timeout: float = 600, cwd=None) -> None:
    done = _call(args, timeout, cwd=cwd)
    if done.returncode == 0:
        return
    detail = tail(done.stderr)
    args = list(map(str, args))
    source = args[args.index("-i") + 1] if "-i" in args else None
    if source and (Path(cwd or ".") / source).exists():
        raise output_problem(detail) or problem(Path(cwd or ".") / source, detail)
    raise output_problem(detail) or FFError("The video tool stopped with an error. Try again.", detail)


# ---------------------------------------------------------------- reading files

@dataclass
class Probe:
    duration: float
    width: int            # after rotation
    height: int
    fps: float
    has_video: bool
    has_audio: bool
    hdr: bool
    transfer: str = ""    # "arib-std-b67", "smpte2084", "bt709", ... or ""
    matrix: str = ""      # "bt709", "bt2020nc", "smpte170m", ... or "" when the file does not say
    interlaced: bool = False
    channels: int = 0
    lands_late: bool = False  # asked to start somewhere, ffmpeg starts this file at the next key frame after it


_STREAM = re.compile(r"^\s+Stream #0:\d+.*?: (Video|Audio): (.*)$")
_CLOCK = r"(\d+):(\d\d):(\d\d(?:\.\d+)?)"


def _seconds(match) -> float:
    return int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])


def _parse(text: str) -> Probe:
    p = Probe(0.0, 0, 0, 0.0, False, False, False)
    p.lands_late = bool(re.search(r"^Input #0, mpeg(ts)?,", text, re.M))  # camcorder files have no list of key frames
    m = re.search(r"^\s+Duration: " + _CLOCK, text, re.M)
    if m:
        p.duration = _seconds(m)
    current = None  # which stream the indented "Side data" lines belong to
    for line in text.splitlines():
        m = _STREAM.match(line)
        if not m:
            if line.lstrip().startswith("Stream #"):
                current = None
            turn = re.search(r"rotation of (-?[\d.]+)", line)
            if turn and current == "video" and round(float(turn[1]) / 90) % 2:
                p.width, p.height = p.height, p.width
            continue
        kind, about = m[1], m[2]
        current = None
        if kind == "Audio":
            if not p.has_audio and not about.startswith("none"):
                p.has_audio = True
                p.channels = 1 if ", mono" in about else 2
        elif not p.has_video and "(attached pic)" not in about:  # cover art inside an mp3 is not a video
            size = re.search(r", (\d+)x(\d+)", about)
            if not size:
                continue
            current, p.has_video = "video", True
            p.width, p.height = int(size[1]), int(size[2])
            rate = re.search(r"([\d.]+)(k?) fps", about) or re.search(r"([\d.]+)(k?) tbr", about)
            if rate:
                p.fps = float(rate[1]) * (1000 if rate[2] else 1)
            colour = re.search(r"\w+\(([^()]*)\)$", about[: size.start()])
            for part in (colour[1].split(", ") if colour else []):
                if part.count("/") == 2:
                    p.matrix, _, p.transfer = ("" if x == "unknown" else x for x in part.split("/"))
                elif part.endswith(" first"):  # "top first": an old camcorder's half-frames
                    p.interlaced = True
                elif part not in ("tv", "pc", "progressive"):
                    p.matrix = p.transfer = part  # ffmpeg shortens "bt709/bt709/bt709" to "bt709"
    p.hdr = p.transfer in HDR_TRANSFERS
    return p


def _end(path: str, track: str) -> float:
    """Where the last packet of one track ends, in seconds, or 0. Reads the whole file, but decodes nothing."""
    done = _call(["-i", path, "-map", track, "-c", "copy", "-f", "framecrc", "-"], timeout=120, stdout=subprocess.PIPE)
    rows = done.stdout.decode("ascii", "replace").splitlines()  # track, dts, pts, duration, size, checksum
    tick = next((Fraction(row.split()[-1]) for row in rows if row.startswith("#tb")), 0)
    # Some files, like an avi, leave out the pts: it is then a huge number below zero.
    ends = [max(map(int, row.split(",")[1:3])) + int(row.split(",")[3]) for row in rows if not row.startswith("#")]
    return float(max(ends, default=0) * tick)


def probe(path, measure: bool = False) -> Probe:
    """`measure` finds out how long the picture really is. The length a file states is that of its longest track,
    often the sound, and a half-copied file still states its full length."""
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise problem(path)
    done = _call(["-i", path], timeout=60)  # always "fails": no output was asked for
    text = done.stderr.decode("utf-8", "replace")
    p = _parse(text)
    if not (p.has_video or p.has_audio):
        raise problem(path, tail(text))
    if measure or not p.duration:  # some screen recordings do not say how long they are
        try:
            end = _end(path, "0:V:0" if p.has_video else "0:a:0")
        except FFError:  # a huge file on a slow disk: what it says itself has to do
            if not p.duration:
                raise
            end = 0
        if end > 0:
            p.duration = min(end, p.duration or end)
    return p


def decode_audio(path, sr: int = 44100, channels: int = 1) -> np.ndarray:
    """Whole file as float32: shape (n,) for mono, (n, channels) otherwise.

    Always decoded from the very start: jumping inside an mp3 can be tens of milliseconds off,
    and both the beat finder and the renderer must agree on what "12.345 s" means.
    """
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise problem(path)
    done = _call(["-loglevel", "error", "-i", path, "-map", "0:a:0", "-vn", "-ac", str(channels), "-ar", str(sr),
                  "-f", "f32le", "-"], timeout=300, stdout=subprocess.PIPE)
    audio = np.frombuffer(done.stdout, dtype="<f4").astype(np.float32)  # astype: a copy that can be written to
    if not len(audio):
        detail = tail(done.stderr)
        if "matches no streams" in detail:
            raise FFError(f"“{Path(path).name}” has no sound in it. Pick the song file itself.", detail)
        raise problem(path, detail)
    np.nan_to_num(audio, copy=False)  # a few plugins write broken samples into float wavs
    return audio if channels == 1 else audio[: len(audio) // channels * channels].reshape(-1, channels)


# ---------------------------------------------------------------- picture

def _hdr_table(transfer: str, n: int = 33) -> np.ndarray:
    """HDR phone colours -> normal screen colours, as an n*n*n table (red changes fastest).

    Made here instead of with ffmpeg's tonemap: same picture everywhere, much faster, and it can't fail
    on files with half-filled-in colour labels.
    """
    v = np.linspace(0, 1, n)
    b, g, r = np.meshgrid(v, v, v, indexing="ij")
    rgb = np.stack([r, g, b], -1).reshape(-1, 3)
    to_y = np.array([0.2627, 0.6780, 0.0593])
    if transfer == "smpte2084":
        m1, m2, c1, c2, c3 = 0.1593017578125, 78.84375, 0.8359375, 18.8515625, 18.6875
        e = rgb ** (1 / m2)
        nits = 10000 * (np.maximum(e - c1, 0) / (c2 - c3 * e)) ** (1 / m1)
    else:  # HLG shown on a 1000 nit screen
        a, b_, c = 0.17883277, 0.28466892, 0.55991073
        scene = np.where(rgb <= 0.5, rgb**2 / 3, (np.exp((rgb - c) / a) + b_) / 12)
        nits = 1000 * scene * np.maximum(scene @ to_y, 1e-6)[:, None] ** 0.2
    light = nits / 203  # 203 nits is what HDR calls plain white
    # Leave shadows and skin alone, then ease the brightest parts in under white.
    peak = light.max(-1, keepdims=True)
    knee, top, bend = 0.6, 1000 / 203, 40.0  # this bend makes the curve leave the straight part without a kink
    t = np.clip((peak - knee) / (top - knee), 0, 1)
    squeezed = np.where(peak <= knee, peak, knee + (1 - knee) * np.log1p(bend * t) / np.log1p(bend))
    light = light * squeezed / np.maximum(peak, 1e-6)
    to_709 = np.array([[1.6605, -0.5876, -0.0728], [-0.1246, 1.1329, -0.0083], [-0.0182, -0.1006, 1.1187]])
    return np.clip(light @ to_709.T, 0, 1) ** (1 / 2.4)


def _hdr_file(transfer: str) -> Path:
    from . import paths

    out = paths.cache_dir() / f"sdr-from-{transfer}-1.cube"
    if not out.exists():
        table = _hdr_table(transfer)
        rows = "\n".join("%.6f %.6f %.6f" % tuple(row) for row in table)
        fd, tmp = tempfile.mkstemp(dir=out.parent, suffix=".tmp")
        with os.fdopen(fd, "w") as f:
            f.write(f"LUT_3D_SIZE {round(len(table) ** (1 / 3))}\n{rows}\n")
        os.replace(tmp, out)
    return out


def picture_filters(p: Probe, w: int, h: int, fill: bool = True) -> tuple[list[str], Path | None]:
    """Filters that turn any clip into w x h, 8 bit, normal-colour frames, plus the folder ffmpeg must run in.

    The colour table is named relative to that folder because a path with a space, a colon or an
    apostrophe is very easy to get wrong inside a filter.
    """
    chain, folder = [], None
    if p.interlaced:
        chain.append("bwdif=mode=send_frame")
    if fill:  # cut the middle out before resizing: less to resize
        chain.append(f"crop=w='min(iw,ih*{w}/{h}/sar)':h='min(ih,iw*sar*{h}/{w})'")
    # Files that do not name their colours: big ones are bt709, old small ones bt601, as every player assumes.
    guess = "bt709" if max(p.width, p.height) >= 1280 else "smpte170m"
    if p.hdr:
        table = _hdr_file(p.transfer)
        folder = table.parent
        chain += [f"scale={w}:{h}:in_color_matrix=bt2020", "format=gbrp10le", f"lut3d=file={table.name}",
                  "setparams=color_primaries=bt709:color_trc=bt709", "scale=out_color_matrix=bt709:out_range=tv"]
    else:
        source = "auto" if p.matrix and p.matrix != "gbr" else guess
        if p.matrix.startswith("bt2020"):
            source = "bt2020"
        chain.append(f"scale={w}:{h}:in_color_matrix={source}:out_color_matrix=bt709:out_range=tv")
    return chain + ["format=yuv420p", "setsar=1"], folder


def thumbnail(path, out_jpg, at: float | None = None, width: int = 360) -> None:
    p = probe(path)
    if not p.has_video:
        raise FFError(f"“{Path(path).name}” has no picture in it, only sound.")
    if at is None:
        at = min(p.duration / 3, 3.0)  # past any fade-in or camera shake at the start
    width = max(2, width // 2 * 2)
    height = max(2, round(width * p.height / max(p.width, 1) / 2) * 2)
    chain, folder = picture_filters(p, width, height, fill=False)
    # A jpg is always read as bt601. Without turning it into that, red comes out darker and orange comes out greener.
    chain.append("scale=in_color_matrix=bt709:out_color_matrix=smpte170m:out_range=pc,format=yuvj420p")
    out = Path(out_jpg).absolute()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.stem}.{os.getpid()}.jpg")
    try:
        for start in (max(at, 0.0), 0.0):
            done = _call(["-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-i", os.path.abspath(path), "-map", "0:V:0",
                          "-vf", ",".join(chain), "-frames:v", "1", "-update", "1", "-q:v", "4", str(tmp)], timeout=90, cwd=folder)
            if tmp.exists() and tmp.stat().st_size:
                os.replace(tmp, out)
                return
        detail = tail(done.stderr)
        raise output_problem(detail) or problem(path, detail)
    finally:
        tmp.unlink(missing_ok=True)
