"""What decides on GitHub whether a release goes out, and who gets to see the key of the Android app."""
import base64
import itertools
import os
import re
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STATES = "success", "failure", "cancelled", "skipped"  # a job that ran out of time is "cancelled"


def jobs(name) -> dict[str, str]:
    """The jobs of a workflow, each as its text."""
    text = (ROOT / ".github/workflows" / f"{name}.yml").read_text().split("\njobs:\n")[1]
    parts = re.split(r"^  ([a-z]+):\n", "\n".join(line for line in text.splitlines() if not re.match(r"\s*#", line)), flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def goes_out(message, there, **result) -> bool:
    """The "if" of the job "release", worked out as GitHub does it."""
    line = re.search(r"^    if: \$\{\{ (.*?) \}\}", jobs("check")["release"], re.M)[1]
    line = re.sub(r"!(?!=)", " not ", line.replace("&&", " and ").replace("||", " or "))
    line = re.sub(r"needs\.(\w+)\.(result|outputs\.there)", lambda m: repr(there if m[2] != "result" else result[m[1]]), line)
    return eval(line.replace("github.event.head_commit.message", "message"), {  # noqa: S307
        "message": message, "contains": lambda text, part: part in text, "cancelled": lambda: False,  # only true when all of it was stopped
        "failure": lambda: "failure" in result.values()})


def test_a_release_only_when_every_check_passed():
    out = [state for state in itertools.product(STATES, STATES, STATES, ("yes", ""), STATES)
           if goes_out("1.2.3: better [release]", state[3], test=state[0], app=state[1], key=state[2], android=state[4])]
    # With a key for the phone everything has to be there. Without one the job "android" is left out.
    assert ("success", "success", "success", "yes", "success") in out and ("success", "success", "success", "", "skipped") in out
    assert all(state[:3] == ("success",) * 3 and (state[4] == "success" or state[3] == "") for state in out)
    assert not goes_out("1.2.3: better", "yes", test="success", app="success", key="success", android="success")


def give_out(folder, message, readme) -> tuple[int, str, str, list[str]]:
    """Does what the last step of "release" does, with a "gh" that only writes down what it was asked. (code, said, notes, files)"""
    step = jobs("check")["release"].split("PHONE_ONLY: ")[1]
    only = eval(re.match(r"\$\{\{ contains\(github\.event\.head_commit\.message, ('.*?')\) \}\}", step)[1]) in message  # noqa: S307
    script = "\n".join(line[10:] for line in step.split("run: |\n")[1].splitlines())
    for name in ("got", "bin", "postman", "packaging/mac", "android"):
        (folder / name).mkdir(parents=True)
    for name in ("postman/__init__.py", "packaging/mac/notes.md", "android/notes.md"):
        (folder / name).write_text((ROOT / name).read_text())
    (folder / "README.md").write_text(readme)
    for name in ("Mr-Postman.dmg", "Mr-Postman.apk", "ffmpeg-sources.tar.xz"):
        (folder / "got" / name).write_text(name)
    gh = folder / "bin/gh"
    gh.write_text('#!/bin/bash\n[ "$1" = api ] && echo v1.4.0\n[ "$2" = create ] && printf "%s\\n" "$@" > asked.txt\nexit 0\n')
    gh.chmod(0o755)
    done = subprocess.run(["bash", "-e", "-c", script], cwd=folder, capture_output=True, text=True, env={
        **os.environ, "PATH": f"{folder / 'bin'}:{os.environ['PATH']}", "PHONE_ONLY": str(only).lower(), "GITHUB_REPOSITORY": "a/b", "GITHUB_SHA": "1" * 40})
    asked = (folder / "asked.txt").read_text().split() if (folder / "asked.txt").exists() else []
    return done.returncode, done.stdout + done.stderr, (folder / "notes.md").read_text(), [f for f in asked if f.endswith((".dmg", ".apk", ".xz"))]


def test_a_release_for_the_phone_only(tmp_path):
    """Then the Mac app stays as it is: it does not hear of a release without a file for it, and its link goes on giving the newest one there is."""
    code, said, notes, files = give_out(tmp_path / "both", "9.9.9: better [release]", "")
    assert code == 0 and files == ["Mr-Postman.dmg", "Mr-Postman.apk", "ffmpeg-sources.tar.xz"], said
    assert "Mr-Postman.dmg" in notes and "On an Android phone?" in notes and "On a Mac?" not in notes

    link = "https://github.com/a/b/releases/{}/Mr-Postman.dmg"
    code, said, notes, files = give_out(tmp_path / "phone", "9.9.9: better [release] [phone only]", link.format("download/v1.4.0"))
    assert code == 0 and files == ["Mr-Postman.apk", "ffmpeg-sources.tar.xz"], said
    assert "On an Android phone?" in notes and "[1.4.0](https://github.com/a/b/releases/tag/v1.4.0)" in notes and "below.** For Macs" not in notes
    code, said, _, files = give_out(tmp_path / "broken", "9.9.9: better [release] [phone only]", link.format("latest/download"))
    assert code == 1 and "README.md has to point to v1.4.0" in said and not files, "the link for the Mac would give nothing"


def test_the_key_is_only_where_nothing_else_runs():
    every = {(name, job): text for name in ("android", "check") for job, text in jobs(name).items()}
    assert [who for who, text in every.items() if "secrets." in text] == [("android", "key"), ("android", "sign")]
    key = every["android", "key"]
    assert re.findall(r"uses: (\S+)", key) == ["actions/checkout@v4"] and re.findall(r"run: (.*)", key) == ["bash android/sign.sh"] and re.findall(r"secrets\.(\w+)", key) == ["ANDROID_KEY"]
    sign = every["android", "sign"]
    assert re.findall(r"secrets\.(\w+)", sign) == ["ANDROID_KEY"] and "    if: inputs.release || github.event_name == 'workflow_dispatch'\n" in sign
    assert "    needs: [app, try, key]\n" in sign
    assert re.findall(r"uses: (\S+)", sign) == ["actions/checkout@v4", "actions/download-artifact@v4", "actions/upload-artifact@v4"]
    assert "key" not in re.findall(r"asked\(\"(\w+)\"\)", (ROOT / "android/build.gradle.kts").read_text())


def test_a_phone_that_dies_does_not_hold_up_a_release(tmp_path):
    """The emulator with the newest Android crashes by itself. Whatever waits for it has to give up some time."""
    tools, bin_ = tmp_path / "sdk/cmdline-tools/latest/bin", tmp_path / "bin"
    # It answers twice, and then there is no phone any more. "sleep" and "timeout" cost no time here.
    dead = """#!/bin/bash
case "$1" in wait-for-device|root) [ ! -f "$HOME/gone" ];; *) touch "$HOME/gone"; exit 1;; esac
"""
    for where, text in {tools / "sdkmanager": "#!/bin/bash\n", tools / "avdmanager": "#!/bin/bash\nmkdir -p $ANDROID_AVD_HOME/try.avd\n",
                        tmp_path / "sdk/emulator/emulator": "#!/bin/bash\n", bin_ / "adb": dead, bin_ / "sleep": "#!/bin/bash\n",
                        bin_ / "timeout": '#!/bin/bash\nshift; "$@"\n'}.items():
        where.parent.mkdir(parents=True, exist_ok=True)
        where.write_text(text)
        where.chmod(0o755)
    done = subprocess.run(["bash", ROOT / "android/try/emulator.sh", "an image"], capture_output=True, text=True, timeout=60, env={
        "PATH": f"{bin_}:{os.environ['PATH']}", "HOME": str(tmp_path), "ANDROID_HOME": str(tmp_path / "sdk"), "RUNNER_TEMP": str(tmp_path), "BUTTONS": "true"})
    assert done.returncode and (tmp_path / "gone").exists(), done.stderr
    # And when something hangs in another way, the step ends before the job does: a job that ran out of time counts as "cancelled".
    job = jobs("android")["try"]
    whole, *steps = [int(n) for n in re.findall(r"timeout-minutes: (\d+)", job)]
    assert len(steps) == len(re.findall(r"- run: bash android/try/", job)) == 2 and sum(steps) < whole


def test_the_packages_for_the_phone_are_written_down_to_the_last():
    lock = {package["name"]: package for package in tomllib.loads((ROOT / "uv.lock").read_text())["package"]}
    lines = [line for line in (ROOT / "android/requirements.txt").read_text().splitlines() if not line.startswith("#")]
    asked = {line.split("==")[0]: line for line in lines}
    assert all("==" in line for line in lines)
    for name, line in asked.items():
        if name == "pillow":  # built here
            continue
        assert re.search(r" --hash=sha256:[0-9a-f]{64}", line), name
        if name != "numpy":  # an own version for Android
            assert line == f"{name}=={lock[name]['version']} --hash={lock[name]['wheels'][0]['hash']}"
        assert {package["name"] for package in lock[name].get("dependencies", [])} <= asked.keys(), name


FAKE = {  # the two tools of Android, as far as sign.sh needs them
    "zipalign": '#!/bin/bash\n[ "$1" = -c ] || cp "$4" "$5"\n',
    "apksigner": f"""#!{sys.executable}
import os, shutil, subprocess, sys, zipfile
ask = dict(zip(sys.argv[2:-1:2], sys.argv[3::2]))
def openssl(*words):
    return subprocess.run(["openssl", *words], capture_output=True, check=True).stdout
if sys.argv[1] == "sign":
    assert openssl("pkey", "-inform", "DER", "-in", ask["--key"], "-pubout") == openssl("x509", "-in", ask["--cert"], "-noout", "-pubkey")
    shutil.copy(sys.argv[-1], ask["--out"])
    with zipfile.ZipFile(ask["--out"], "a") as apk:
        apk.write(ask["--cert"], "META-INF/APP.EC")
        if "ODD" in os.environ:
            apk.writestr("more", "")
else:
    with zipfile.ZipFile(sys.argv[-1]) as apk:
        apk.extract("META-INF/APP.EC", os.environ["RUNNER_TEMP"] + "/out")
    print("Signer #1 certificate SHA-256 digest: " + openssl("x509", "-in", os.environ["RUNNER_TEMP"] + "/out/META-INF/APP.EC", "-noout", "-fingerprint", "-sha256").decode().split("=")[1].strip().replace(":", "").lower())
    shutil.rmtree(os.environ["RUNNER_TEMP"] + "/out")
"""}


def test_the_public_part_of_the_key_is_the_one_everybody_knows():
    said = subprocess.run(["openssl", "x509", "-in", ROOT / "android/cert.crt", "-noout", "-fingerprint", "-sha256"], capture_output=True, text=True).stdout
    assert said.split("=")[1] == (ROOT / "android/fingerprint.txt").read_text().split("=")[1]
    assert "PRIVATE" not in (ROOT / "android/cert.crt").read_text()


@pytest.mark.skipif(sys.platform != "linux", reason="it signs on Linux")
def test_signing(tmp_path):
    tools, here, out, work = tmp_path / "sdk/build-tools/36.0.0", tmp_path / "android", tmp_path / "out/Mr-Postman.apk", tmp_path / "work"
    for folder in (tools, here, work):
        folder.mkdir(parents=True)
    for name, text in FAKE.items():
        (tools / name).write_text(text)
        (tools / name).chmod(0o755)
    for name in ("sign.sh", "same_key.sh"):
        (here / name).write_text((ROOT / "android" / name).read_text())
    with zipfile.ZipFile(tmp_path / "tried.apk", "w") as apk:
        apk.writestr("classes.dex", "the app")

    def make(home) -> str:
        """A key, with the very lines of the README. What is public of it goes into the folder."""
        steps = re.search(r"^   ```\n(   new=.*?)^   ```", (ROOT / "android/README.md").read_text(), re.M | re.S)[1]
        subprocess.run(["bash", "-e", "-c", steps], cwd=here, check=True, capture_output=True, env={**os.environ, "HOME": str(tmp_path / home)})
        return (tmp_path / home / "mr-postman-key/mr-postman-key.txt").read_text()

    def run(key, *files, **more):
        out.unlink(missing_ok=True)
        done = subprocess.run(["bash", "android/sign.sh", *files], cwd=tmp_path, capture_output=True, text=True, env={
            **os.environ, "ANDROID_HOME": str(tmp_path / "sdk"), "RUNNER_TEMP": str(work), "KEY": key, **more})
        said = done.stdout + done.stderr
        assert not list(work.iterdir()), "the key is still there"
        assert not key.strip() or key.strip() not in said
        assert out.exists() == (done.returncode == 0 and key != "" and files != ()), said
        return done.returncode, said

    def sign(key):
        """What it says about the key right away is what it says when it signs."""
        looked, done = run(key), run(key, "tried.apk", "out/Mr-Postman.apk")
        assert looked == done
        return done

    assert sign("")[0] == 0 and not out.exists()  # nobody has made a key yet
    other = make("before")
    good = make("home")
    assert re.fullmatch("[0-9a-f]{64}", good) and good != other
    assert sign(good) == (0, "It has the key for good.\n") and zipfile.ZipFile(out).read("classes.dex") == b"the app"
    assert sign(f" {good[:20]}\n{good[20:].upper()}\r\n")[0] == 0  # a window broke the line
    assert "not the key of cert.crt" in sign(other)[1] and sign("0" * 64)[0] == sign("f" * 64)[0] == 1
    code, said = sign("")
    assert code == 1 and "the key is not" in said
    assert "It is 60 long, and 0 of them" in sign(good[:60])[1] and "It is 64 long, and 1 of them" in sign(good[:63] + "-")[1]
    assert "not the app that was tried" in run(good, "tried.apk", "out/Mr-Postman.apk", ODD="yes")[1]
    (here / "fingerprint.txt").write_text("sha256 Fingerprint=" + ":".join(["AA"] * 32))
    assert "not the one that fingerprint.txt knows" in sign(good)[1]
    (here / "fingerprint.txt").unlink()
    assert sign(good)[0] == 1
