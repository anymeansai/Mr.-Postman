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
import os, shutil, sys, zipfile
ask = dict(zip(sys.argv[2:-1:2], sys.argv[3::2]))
if sys.argv[1] == "sign":
    assert ask["--ks-pass"] == "env:PASSWORD" and os.environ["PASSWORD"] == "longone"
    key = open(ask["--ks"]).read()
    shutil.copy(sys.argv[-1], ask["--out"])
    with zipfile.ZipFile(ask["--out"], "a") as apk:
        apk.writestr("META-INF/APP.RSA", key)
        if key.startswith("e"):
            apk.writestr("more", "")
else:
    key = zipfile.ZipFile(sys.argv[-1]).read("META-INF/APP.RSA").decode()
    print("Signer #1 certificate SHA-256 digest: " + key[0] * 64)
""",
    "keytool": f"""#!{sys.executable}
import os, sys
key = open(sys.argv[sys.argv.index("-keystore") + 1]).read()
if os.environ["PASSWORD"] != "longone" or not key.endswith(" key"):
    sys.exit("keytool error: keystore password was incorrect")
print("Alias name: app\\nCertificate fingerprints:\\n\\t SHA1: 00:11\\n\\t SHA256: " + ":".join([key[0].upper() * 2] * 32) + "\\nWarning: SHA256: no")
"""}


@pytest.mark.skipif(sys.platform != "linux", reason="it signs on Linux")
def test_signing(tmp_path):
    tools = tmp_path / "sdk/build-tools/36.0.0"
    tools.mkdir(parents=True)
    for name, text in FAKE.items():
        (tools / name).write_text(text)
        (tools / name).chmod(0o755)
    here = tmp_path / "android"
    here.mkdir()
    for name in ("sign.sh", "same_key.sh"):
        (here / name).write_text((ROOT / "android" / name).read_text())
    with zipfile.ZipFile(tmp_path / "tried.apk", "w") as apk:
        apk.writestr("classes.dex", "the app")
    out, work = tmp_path / "out/Mr-Postman.apk", tmp_path / "work"
    work.mkdir()

    def run(key, password, *files):
        out.unlink(missing_ok=True)
        done = subprocess.run(["bash", "android/sign.sh", *files], cwd=tmp_path, capture_output=True, text=True, env={
            **os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "ANDROID_HOME": str(tmp_path / "sdk"), "RUNNER_TEMP": str(work), "KEY": f"{password}:{key}" if password else key})
        said = done.stdout + done.stderr
        assert not list(work.iterdir()), "the key is still there"
        assert not key or key not in said and "longone" not in said
        assert out.exists() == (done.returncode == 0 and key != "" and files != ()), said
        return done.returncode, said

    def sign(key="", password=""):
        """What it says about the key right away is what it says when it signs."""
        done, looked = run(key, password, "tried.apk", "out/Mr-Postman.apk"), run(key, password)
        assert looked == done or "tried" in done[1], looked
        return run(key, password, "tried.apk", "out/Mr-Postman.apk")

    good, other, odd = (base64.b64encode((letter + " key").encode()).decode() for letter in "abe")
    assert sign()[0] == 0 and not out.exists()  # nobody has made a key yet
    assert "no fingerprint.txt" in sign(good, "longone")[1]
    (here / "fingerprint.txt").write_text("sha256 Fingerprint=" + ":".join(["AA"] * 32) + "\r\n")  # as openssl on a Mac prints it
    assert sign(good, "longone") == (0, "It has the key for good.\n") and zipfile.ZipFile(out).read("classes.dex") == b"the app"
    assert run(f"{good[:3]}\n {good[3:]} \n", "longone")[0] == 0  # a window broke the line
    assert "not the key" in sign(other, "longone")[1]
    code, said = sign()
    assert code == 1 and "the key is not" in said
    assert "in one line" in sign(good)[1]
    assert "not the base64 of a file: 3 characters, 3 of them" in sign("%%%", "longone")[1]
    assert "7 characters, 0 of them" in sign(good[:-1], "longone")[1]
    code, said = run(good[:4], "longone")  # cut off where it can still be read
    assert code == 1 and "does not open" in said
    (here / "fingerprint.txt").write_text("e" * 64)
    assert "not the app that was tried" in sign(odd, "longone")[1]
