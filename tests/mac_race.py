"""Kills a render hard part way (like a crash), starts it again at once on the same file, and compares with an undisturbed render."""
import json, os, signal, subprocess, sys, time, hashlib
from pathlib import Path
import numpy as np
from postman import beats, ff, planner, render
from test_beats import save, track
from test_whole import COLOURS, SIZES, colour_clip
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
if len(sys.argv) > 2:  # child: render and say how far it is
    plan = json.loads((out / "plan.json").read_text())
    render.render(plan, out / "v.mp4", lambda p: print(p, flush=True)); sys.exit()
sound, one, drops, bar = track(174., lead=.31, plan=(8, 8, 0, 0)); wav = save(out / "song.wav", sound); found = beats.analyse(wav)
clips = [dict(id=str(n), path=str(colour_clip(out / f"c{n}.mp4", rgb, SIZES[n % 4])), duration=4.0) for n, rgb in enumerate(COLOURS)]
plan = planner.plan_batch(dict(path=str(wav), title="A", artist="B", cover_path=None), found, clips, 1, 5, {})[0]
(out / "plan.json").write_text(json.dumps(plan))
def look(f):
    raw = ff.run(["-loglevel", "error", "-i", f, "-an", "-vf", "scale=8:8:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-y", out / "raw"])
    return np.fromfile(out / "raw", np.uint8).reshape(-1, 192).astype(int)
render.render(plan, out / "good.mp4"); good = look(out / "good.mp4")
began = time.time()
for stop_at in (.5, .3, .7, .15):
    if time.time() - began > 150: break
    child = subprocess.Popen([sys.executable, __file__, str(out), "child"], stdout=subprocess.PIPE, text=True)
    for line in child.stdout:
        if float(line) >= stop_at: break
    child.send_signal(signal.SIGKILL); child.wait()
    left = subprocess.run(["pgrep", "-f", str(out / ".v")], capture_output=True, text=True).stdout.split()
    try: render.render(plan, out / "v.mp4")
    except Exception as e: print(stop_at, "leftover encoders", len(left), "FAILED", repr(e)[:300]); continue
    try: seen = look(out / "v.mp4")
    except Exception as e: print(stop_at, "leftover", len(left), "UNREADABLE", repr(e)[:200]); continue
    n = min(len(seen), len(good)); wrong = np.flatnonzero(np.abs(seen[:n] - good[:n]).max(1) > 6)
    print(stop_at, "leftover encoders", len(left), "frames", len(seen), "of", len(good), "wrong frames", len(wrong), wrong[:12].tolist())
