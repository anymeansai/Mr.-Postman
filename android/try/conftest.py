"""When something fails on the emulator, the log says what became of the app: Android writes down why every process ended."""
import time

import pytest


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.when == "call" and report.failed:
        from phone import APP, FILES, pid, shell
        print(f"\nthe app is {pid() or 'not running'} now, at", time.strftime("%H:%M:%S", time.gmtime()))
        for line in (f"dumpsys activity exit-info {APP}", "logcat -b crash -d -t 80", f"tail -40 {FILES}/data/postman.log",
                     "logcat -d -t 4000 | grep -E 'lowmemorykiller|am_kill|am_proc_died|Killing|has died|obituary|libc *:|Fatal|python|chromium' | tail -50"):
            print("---", line.split(" |")[0], shell(line + " || true")[-6000:], sep="\n")
    return report
