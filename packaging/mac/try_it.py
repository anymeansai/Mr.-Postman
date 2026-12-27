"""Uses the installed app the way a person does, over its own web address: song in, finished video out.

check.sh runs this while the app is open. The song and the clips are made up here; everything they add is removed again.
"""
import os
import re
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from test_beats import save, track  # noqa: E402

from postman import ff  # noqa: E402

KEEP = "--keep" in sys.argv  # leave the song, clips and video there, for look.py
URL = next((a for a in sys.argv[1:] if a.startswith("http")), "http://127.0.0.1:8174")


def until(true, seconds, what):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := true():
            return found
        time.sleep(.5)
    sys.exit(f"{what} did not happen within {seconds} seconds")


ours = {"Cookie": os.environ["COOKIE"]} if "COOKIE" in os.environ else {}  # the Android app only opens for its own window
token = re.search(r'<meta name="postman-token" content="([^"]+)"', httpx.get(URL, headers=ours, trust_env=False).text)[1]
app = httpx.Client(base_url=URL, headers={"X-Postman": token, **ours}, trust_env=False, timeout=60)


def ask(method, path, **how):
    answer = app.request(method, path, **how)
    if answer.status_code != 200:
        sys.exit(f"{method} {path} said {answer.status_code}: {answer.text}")
    return answer.json()


with tempfile.TemporaryDirectory() as folder:
    folder = Path(folder)
    audio, one, drops, _ = track(174., plan=(8, 8, 0, 0))
    song = save(folder / "Test - Check.wav", audio)
    clips = []
    for n, rgb in enumerate(("e02020", "20c030", "2030e0", "e0d020")):
        clips.append(folder / f"check {n}.mp4")
        ff.run(["-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=0x{rgb}:s=360x640:r=30:d=4", "-c:v", "libx264",
                "-pix_fmt", "yuv420p", clips[-1]])
    here = {c["id"] for c in ask("GET", "/api/clips")}
    song_id = ask("POST", "/api/songs", files={"file": (song.name, song.read_bytes())})["id"]
    ask("POST", "/api/clips", files=[("files", (c.name, c.read_bytes())) for c in clips])
    # The same ones from a run with --keep, before an update, do not get in twice.
    added = [c["id"] for c in ask("GET", "/api/clips") if c["id"] not in here or c["name"] in [clip.name for clip in clips]]

    def heard():
        found = next(s for s in ask("GET", "/api/state")["songs"] if s["id"] == song_id)
        return found["status"] != "analysing" and found
    found = until(heard, 60, "finding the beat")
    if found["status"] != "ready" or round(found["analysis"]["bpm"]) != 174 or abs(found["analysis"]["first_downbeat"] - one) > .01:
        sys.exit(f"the beat is wrong: {found['status']} {found['error']} {found['analysis'] and found['analysis']['bpm']}")
    print("beat found: 174, beat 1 is right")

    art = folder / "check.png"  # most songs have a cover, and then it comes up near the end
    ff.run(["-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=600x600", "-frames:v", "1", art])
    ask("POST", f"/api/songs/{song_id}/cover", files={"file": (art.name, art.read_bytes())})
    ask("POST", f"/api/songs/{song_id}/beat", json={"confirm": True})
    (video_id,) = ask("POST", "/api/batches", json={"song_id": song_id, "count": 1, "mode": "pick", "clip_ids": added,
                                                      "hooks": ["check this"]})["video_ids"]
    began = time.monotonic()

    def made():
        video = next(v for v in ask("GET", "/api/state")["videos"] if v["id"] == video_id)
        return video["status"] in ("ready", "failed") and video
    video = until(made, 180, "making the video")
    if video["status"] != "ready":
        sys.exit(f"the video failed: {video['error']}")
    file = folder / "made.mp4"
    file.write_bytes(app.get(f"/api/videos/{video_id}/file").content)
    got = ff.probe(file)
    if (got.width, got.height, round(got.fps), got.has_audio) != (1080, 1920, 30, True) or abs(got.duration - video["duration"]) > .1:
        sys.exit(f"the video is not right: {got}")
    print(f"made a {got.duration:.1f} second video in {time.monotonic() - began:.0f} seconds")

    if KEEP:  # on a computer that is thrown away afterwards: also save a made-up login, to see where it lands
        ask("PUT", "/api/keys/youtube", json={"client_id": "1234-abcd.apps.googleusercontent.com", "client_secret": "GOCSPX-" + "a1B2" * 7})
        sys.exit()
    ask("DELETE", f"/api/videos/{video_id}")
    ask("DELETE", f"/api/songs/{song_id}")
    for clip_id in added:
        ask("DELETE", f"/api/clips/{clip_id}")
