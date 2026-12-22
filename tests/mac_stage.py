"""Temporary: finds which step on a Mac turns one frame's colours wrong. Every clip is one plain colour, so all frames of a shot must match."""
import os, subprocess, sys, tempfile, time
from pathlib import Path
os.environ["MRPOSTMAN_DATA"] = tempfile.mkdtemp()
import numpy as np
from postman import beats, ff, planner, render
from test_beats import save, track
from test_whole import COLOURS, SIZES, colour_clip
W, H = 1080, 1920; Y, C = W * H, W * H // 4
what, out, limit = sys.argv[1], Path(sys.argv[2]), float(sys.argv[3]); out.mkdir(parents=True, exist_ok=True); began = time.time()
clips = [colour_clip(out / f"c{n}.mp4", rgb, SIZES[n % 4]) for n, rgb in enumerate(COLOURS)]
def late(): return time.time() - began > limit
def three(f):  # mean of each plane in the strip that has nothing drawn on it
    f = np.frombuffer(f, np.uint8) if not isinstance(f, np.ndarray) else f
    return [f[:Y].reshape(H, W)[1560:1800, 40:1040].mean()] + [f[Y + i * C:Y + (i + 1) * C].reshape(H // 2, W // 2)[780:900, 20:520].mean() for i in (0, 1)]
def where(f, usual):
    u = f[Y:Y + C].reshape(H // 2, W // 2); bad = np.abs(u.astype(int) - round(usual)) > 2
    rows, cols = np.flatnonzero(bad.any(1)), np.flatnonzero(bad.any(0))
    return f"U wrong on {bad.mean():.0%} of the picture, rows {rows.min() if len(rows) else '-'}..{rows.max() if len(rows) else '-'} cols {cols.min() if len(cols) else '-'}..{cols.max() if len(cols) else '-'}, values {np.unique(u[bad])[:12].tolist()}"
def odd(table):
    t = np.array(table); return np.flatnonzero(np.abs(t - np.median(t, 0)).max(1) > 1.5).tolist()
def scan(args, cwd=None, n=110):
    p = subprocess.Popen([ff.exe(), *args, "pipe:1"], stdout=subprocess.PIPE, cwd=cwd); frames, table = {}, []
    for i in range(n):
        f = np.empty(Y + 2 * C, np.uint8)
        if p.stdout.readinto(f.data) != f.size: break
        table.append(three(f)); frames[i] = f if i < 1 else None
        if i > 3 and abs(table[-1][1] - np.median([t[1] for t in table[-9:]])) > 1.5: frames[i] = f
    p.kill(); p.wait(); bad = odd(table)
    return bad, len(table), "; ".join(f"frame {b}: " + where(frames[b], np.median([t[1] for t in table])) for b in bad[:2] if frames.get(b) is not None)
if what == "decode":
    tally = {}
    while not late():
        for n, c in enumerate(clips):
            look, _ = ff.picture_filters(ff.probe(c), W, H)
            for name, before, chain, after in (
                    ("whole chain", [], ["fps=30", *look, render.GRADES["cold"]], []), ("no grade", [], ["fps=30", *look], []),
                    ("one filter thread", ["-filter_threads", "1"], ["fps=30", *look], []), ("no colour change", [], ["fps=30", look[0], f"scale={W}:{H}", "format=yuv420p"], []),
                    ("one decoder thread", ["-threads", "1"], ["fps=30", *look], [])):
                if late(): break
                bad, got, text = scan([*before, "-nostdin", "-loglevel", "error", "-i", str(c), "-an", "-vf", ",".join(chain), "-frames:v", "110", *after, "-f", "rawvideo", "-pix_fmt", "yuv420p"])
                t = tally.setdefault(name, [0, 0, 0]); t[0] += got; t[1] += len(bad); t[2] += 1
                if bad and t[1] < 6: print("DECODE", name, "clip", n, "odd", bad, text, flush=True)
    for k, v in tally.items(): print("TALLY", k, "frames", v[0], "odd", v[1], "runs", v[2])
if what == "measure":  # perfect frames in: is saving or reading back at fault?
    rng, k = np.random.default_rng(1), 0
    while not late():
        k += 1; plain = []
        file = out / "m.mp4"; audio = out / "a.aac"
        if not audio.exists(): ff.run(["-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:d=8", "-c:a", "aac", "-f", "adts", audio])
        with tempfile.TemporaryFile() as log:
            enc = render._encoder(audio, file, W, H, False, log)
            for shot in range(6):
                f = np.empty(Y + 2 * C, np.uint8); f[:Y], f[Y:Y + C], f[Y + C:] = (int(rng.integers(30, 220)) for _ in range(3))
                for _ in range(40): enc.stdin.write(f.data); plain.append(three(f))
            enc.stdin.close(); enc.wait()
        for name, args in (("read plain", ["-i", str(file)]), ("read one thread", ["-threads", "1", "-i", str(file)]), ("read again", ["-i", str(file)])):
            p = subprocess.Popen([ff.exe(), "-loglevel", "error", *args, "-an", "-f", "rawvideo", "-pix_fmt", "yuv420p", "pipe:1"], stdout=subprocess.PIPE); bad = []
            for i, want in enumerate(plain):
                f = np.empty(Y + 2 * C, np.uint8)
                if p.stdout.readinto(f.data) != f.size: break
                if np.abs(np.array(three(f)) - want).max() > 3: bad.append(i); text = where(f, want[1])
            p.wait(); print("MEASURE", k, name, "odd", bad, text if bad else "", flush=True)
        raw = out / "r"
        ff.run(["-y", "-loglevel", "error", "-i", file, "-an", "-vf", "crop=1000:240:40:1560,scale=2:2:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", raw])
        seen = np.fromfile(raw, np.uint8).reshape(-1, 12).astype(int); ch = np.flatnonzero(np.abs(np.diff(seen, axis=0)).max(1) > 9) + 1
        print("MEASURE", k, "the test's own way, odd", [int(c) for c in ch if c % 40], flush=True)
if what == "pipeline":
    sound, one, drops, bar = track(174., lead=.31, plan=(8, 8, 0, 0)); wav = save(out / "song.wav", sound); found = beats.analyse(wav)
    items = [dict(id=str(n), path=str(c), duration=4.0) for n, c in enumerate(clips)]
    real, seed = render._footage, 1000
    while not late():
        plan = planner.plan_batch(dict(path=str(wav), title="A", artist="B", cover_path=None), found, items, 1, seed, {})[0]
        inside = []
        def footage(*a):
            for f in real(*a): inside.append(three(f)); yield f
        render._footage = footage; file = out / f"p{seed}.mp4"; render.render(plan, file)
        cuts = [0, *np.cumsum([s["frames"] for s in plan["segments"]]).tolist()]
        def per_shot(table): return [a + i for a, b in zip(cuts, cuts[1:]) for i in odd(table[a:b])]
        p = subprocess.Popen([ff.exe(), "-loglevel", "error", "-i", str(file), "-an", "-f", "rawvideo", "-pix_fmt", "yuv420p", "pipe:1"], stdout=subprocess.PIPE); after = []
        for _ in range(plan["frames"]):
            f = np.empty(Y + 2 * C, np.uint8); p.stdout.readinto(f.data); after.append(three(f))
        p.wait(); print("PIPELINE", seed, plan["grade"], "odd coming out of the clips", per_shot(inside), "odd in the finished video", per_shot(after), "drop", plan["drop_frame"], flush=True); seed += 1; file.unlink()
print("done", round(time.time() - began))
