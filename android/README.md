# Mr. Postman on Android

The same program as on the Mac, on the phone alone: no computer, no server, no store. The Python code in `postman/` runs in a
service of the app, and its page (`postman/ui/index.html`) is the app's one window.

## Put it on a phone

It needs Android 10 or newer and about 200 MB of free space, plus room for your clips and videos.

**For now this is a trial copy.** It is called `...mrpostman.dev`, it is signed with a key that is thrown away after each build,
and a newer one can only be installed after deleting the older one, with everything in it. Do not keep work in it.

1. On the phone, open the link to `Mr-Postman-dev.apk` and download it. (From a run of the workflow: on a computer, open the
   run, download **apk** at the bottom, and send the one file in that zip to the phone.)
2. Tap the finished download. The first time, the phone says that your browser may not install apps: press **Settings**, switch
   **Allow from this source** on, go back.
3. Press **Install**. If Play Protect says that it has not seen this app before, let it scan the app, then install.
4. Open **Mr. Postman**.

When the first video is being made it asks whether it may show notifications. Say yes: then you can see that it still works
while you use another app or the screen is off.

### On a Nothing Phone (2)

Android 16 (Nothing OS 4) is the newest Android this phone gets. The app is tried on an emulator with that Android and this
phone's screen (1080 x 2412).

Android leaves an app with a notification alone, and Mr. Postman has one as long as it is open. People report that Nothing OS
still stops apps in the background now and then. Nothing has no page about it that we could find, so this is from reports in
its own forum, not from Nothing. Do these once, about a minute:

1. **Settings > Apps > Mr. Postman > App battery usage**: switch **Allow background usage** on, tap those words, choose
   **Unrestricted**.
2. Only if something you sent at night stays unsent until the morning: **Settings > Battery > Sleep standby optimisation**: off.
   It takes the network away from apps while you sleep.

The names can be a little different in your version. If a video is stopped halfway all the same, nothing is lost: it is made
again from the start as soon as you open the app.

## Use it

Everything is as on the Mac, except:

- **Files:** pressing Song, Cover art or Add clips opens the phone's own window for files. You can pick several clips at once.
- **Finished videos** stay inside the app. The arrow under a video saves it to your gallery, in the album *Mr. Postman*.
- **Logins** open in your browser and come back to the app by themselves.
- **Back** closes what is open, then goes one page back.
- **Closing:** swipe the app away. If something is still being made or sent, it finishes that first.
- **Keys** are stored in a file that only this app can read. Deleting the app deletes them, and its songs, clips and videos.
- The phone and the Mac do not know of each other. Set up the connections on both, and plan each video on one of them only.
  Disconnecting YouTube on the phone does not log out the Mac.

## How it is built

GitHub does it, in `.github/workflows/android.yml`, on every push that changes the program or this folder. Nothing has to be
installed on a computer. The app is there after about 5 minutes (about 20 when ffmpeg or Pillow has to be built
again), under **Artifacts** of the run. The try on the emulator takes 20 minutes more.

| What | Where |
| --- | --- |
| The window, the service | `src/main/kotlin` (two files) |
| What is different on a phone | `../postman/androidapp.py` |
| Python 3.13 and the packages | [Chaquopy](https://chaquo.com/chaquopy/) in `build.gradle.kts`, versions in `requirements.txt` |
| ffmpeg 9.1 with x264 and dav1d | `ffmpeg.sh`, exact sources in `sources.sh` |
| Pillow, until 13.1 is out | `pillow.sh` |
| The try on an emulator | `try/`: `run.sh` starts it, `test_phone.py` uses the app with real touches. On Android 16 (memory pages of 4 and of 16 KB) and, as far as its emulator holds out, on Android 17 |

ffmpeg is a program and not a library. It is packed as `libffmpeg.so` because Android only unpacks files with such a name, and
only lets an app start what Android itself unpacked. With x264 in it, it is under the GPL: wherever the APK is offered, the
file made by `bash sources.sh pack` has to be offered next to it. The workflow keeps it as **ffmpeg-sources**.

Look at the pictures of a run: they are in its log between `PICTURE-START` and `PICTURE-END`, and in the artifacts `seen-...`.

## Before the first real release

The order matters, and it cannot be repeated:

1. Decide on the final name, `io.github.anymeansai.mrpostman`, and make one signing key for good (the command is in the
   workflow, with a real password and `-validity 10950`). Keep the file and the password in two places. An app signed with
   another key is a different app to the phone.
2. From 2027 on, Android also asks where an app from outside a store comes from. The free way: register the name and the key at
   [Android's developer console](https://android.google.com/developerconsole) as *limited distribution* (up to 50 phones), and
   approve the phone there. It only takes names that no phone has seen yet. That is why everything here ends in `.dev`.
3. Then take `applicationIdSuffix` out of `build.gradle.kts`, and hand the key to the build (`-Pkey=...`,
   `ANDROID_KEYSTORE_PW`). `-Pnumber` has to rise with every release.
