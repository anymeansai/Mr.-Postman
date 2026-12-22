"""Renders many random plans from plain-colour clips and reports any change of picture that is not on a planned cut."""
import json, os, sys, tempfile, time
from pathlib import Path
os.environ["MRPOSTMAN_DATA"] = tempfile.mkdtemp()
import numpy as np
from postman import beats, ff, planner, render
from test_beats import save, track
from test_whole import COLOURS, SIZES, colour_clip
first, count, out = int(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3]); full = len(sys.argv) > 4
out.mkdir(parents=True, exist_ok=True)
sound, one, drops, bar = track(174., lead=.31, plan=(8, 8, 0, 0))
wav = save(out / f"song{first}.wav", sound)
found = beats.analyse(wav)
clips = [colour_clip(out / f"c{first}-{n}.mp4", rgb, SIZES[n % 4]) for n, rgb in enumerate(COLOURS)]
from PIL import Image
cover = out / f"cover{first}.png"; Image.new("RGB", (900, 900), "#3060c0").save(cover)
clips = [dict(id=str(n), path=str(c), duration=ff.probe(c).duration) for n, c in enumerate(clips)]
bad = 0; began = time.time()
for seed in range(first, first + count):
    plan = planner.plan_batch(dict(path=str(wav), song_path=str(wav), title="A", artist="B", cover_path=str(cover)), found, clips, 1, seed, {})[0]
    if time.time() - began > 150: print("stopped early at", seed); break
    file = out / f"v{seed}.mp4"
    render.render(plan, file, preview=not full)
    k = 1 if full else 2
    raw = out / f"v{seed}.raw"
    ff.run(["-y", "-loglevel", "error", "-i", file, "-an", "-vf", f"crop={1000//k}:{240//k}:{40//k}:{1560//k},scale=2:2:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", raw])
    seen = np.fromfile(raw, np.uint8).reshape(-1, 12).astype(int); raw.unlink()
    changes = (np.flatnonzero(np.abs(np.diff(seen, axis=0)).max(1) > 9) + 1).tolist()
    cuts = np.cumsum([s["frames"] for s in plan["segments"]]).tolist()
    drop = plan.get("drop_frame")
    odd = [c for c in changes if c not in cuts and not (drop is not None and 0 <= c - drop <= 3)]
    if odd:
        bad += 1
        print("seed", seed, "grade", plan.get("grade"), "drop", drop, "odd", odd, "cuts", cuts)
        for c in odd[:3]: print("   frames", c-2, "to", c+2, seen[c-2:c+3].reshape(-1, 4, 3)[:, 0].tolist())
        for i, s in enumerate(plan["segments"]):
            a = ([0] + cuts)[i]
            if a <= odd[0] < cuts[i]: print("   shot", {k: (v if k != "path" else Path(v).name) for k, v in s.items()}, "starts", a)
    else: file.unlink()
print("bad", bad, "seconds", round(time.time() - began))
