# Mr. Postman on Android

The same program as on the Mac, on the phone alone: no computer, no server, no store. The Python code in `postman/` runs in a
service of the app, and its page (`postman/ui/index.html`) is the app's one window.

## Put it on your phone

About 5 minutes. It needs Android 10 or newer and about 200 MB of free space, plus room for your clips and videos.

1. On the phone, open **https://github.com/anymeansai/Mr.-Postman/releases/latest/download/Mr-Postman.apk**. It downloads by itself.
2. Tap the finished download. The first time, the phone says that your browser may not install apps: press **Settings**, switch
   **Allow from this source** on, go back.
3. Press **Install**. If Play Protect says that it has not seen this app before, let it scan the app, then install.
4. Open **Mr. Postman**.

**A newer one:** the app says "New version" under **Connections**. Press **Get it** and install it the same way. Do not delete the
old one first: everything in it stays, your logins, songs and planned posts too.

When the first video is being made it asks whether it may show notifications. Say yes: then you can see that it still works
while you use another app or the screen is off.

## Bring your logins over from the Mac

About 1 minute. Then nothing has to be typed again.

1. On the Mac: **Connections > Use on my phone > Show the code**. The code stays for 60 seconds, then it is gone.
2. On the phone: **Get my logins from my Mac**. Point the camera at the code.
3. The phone checks every login and shows what is connected.

- Whoever has a picture of that code has your logins. Do not take a photo or a screenshot of it, and do not share your screen.
- The code goes from screen to camera, not over the internet. Reading it is done by a part of Google Play services on the phone,
  the same one that many apps use. The first time the phone may have to fetch that part, which takes up to a minute.
- Only the logins come along. Songs, clips, videos and planned posts stay where they are.

## Two settings on a Nothing Phone (2)

About 1 minute, once. Nothing has no page about this that we could find: it is from reports in its own forum.

1. **Settings > Apps > Mr. Postman > App battery usage**: switch **Allow background usage** on, tap those words, choose
   **Unrestricted**. Without it the phone may stop a video halfway, or not wake the app up for posts that wait long.
2. **Settings > Battery > Sleep standby optimisation**: off. It takes the network away from apps while you sleep.

The names can be a little different in your version. If a video is stopped halfway all the same, nothing is lost: it is made
again from the start as soon as you open the app.

## Use it

Everything is as on the Mac, except:

- **Files:** pressing Song, Cover art or Add clips opens the phone's own window for files. You can pick several clips at once.
- **Finished videos** stay inside the app. The arrow under a video saves it to your gallery, in the album *Mr. Postman*.
- **Back** closes what is open, then goes one page back.
- **Closing:** swipe the app away. If something is still being made or sent, it finishes that first.
- **Your logins** are in a file that only this app can read. Deleting the app deletes them, and its songs, clips and videos.

**Posts planned far ahead.** TikTok and Instagram posts wait at Zernio, which surely keeps a video for 7 days. While something
waits, the phone wakes the app up for a moment once a day and uploads the video again when needed. You see nothing of it. It
needs the internet and the first setting above. If you press **Force stop** in the phone's settings, it only starts again after
you have opened the app once. If it could not do it for more than 3 days, the app tells you the next time you open it.

**The Mac and the phone.** Both post to the same accounts, but each has its own videos:

- Move or cancel a post on the one that made it. The other one does not show it.
- Disconnecting something that goes through Zernio on one of them can cancel posts of the other. It says so before.
- Disconnecting YouTube on the Mac ends the login on the phone too. Disconnecting it on the phone leaves the Mac alone.

## How it is built

GitHub does it, in `.github/workflows/android.yml`, on every push that changes the program or this folder. Nothing has to be
installed on a computer. The app is there after about 5 minutes (about 20 when ffmpeg or Pillow has to be built
again), under **Artifacts** of the run. The try on the emulator takes 20 minutes more.

| What | Where |
| --- | --- |
| The window, the service, the moment once a day | `src/main/kotlin` (three files) |
| What is different on a phone | `../postman/androidapp.py` |
| The logins in the code | `../postman/logins.py`, drawn by `qr` in `../postman/ui/index.html`, read by Google's code scanner |
| Python 3.13 and the packages | [Chaquopy](https://chaquo.com/chaquopy/) in `build.gradle.kts`, versions in `requirements.txt` |
| ffmpeg 9.1 with x264 and dav1d | `ffmpeg.sh`, exact sources in `sources.sh` |
| Pillow, until 13.1 is out | `pillow.sh` |
| The try on an emulator | `try/`: `run.sh` starts it, `test_phone.py` uses the app with real touches. There is no Mac to look at, so there it is told what the scanner has read. On Android 16 (memory pages of 4 and of 16 KB) and, as far as its emulator holds out, on Android 17 |

ffmpeg is a program and not a library. It is packed as `libffmpeg.so` because Android only unpacks files with such a name, and
only lets an app start what Android itself unpacked. With x264 in it, it is under the GPL: wherever the APK is offered, the
file made by `bash sources.sh pack` has to be offered next to it. The workflow keeps it as **ffmpeg-sources**.

Look at the pictures of a run: they are in its log between `PICTURE-START` and `PICTURE-END`, and in the artifacts `seen-...`.

## Two copies

| | Mr. Postman | Mr. Postman try |
| --- | --- | --- |
| Name for Android | `io.github.anymeansai.mrpostman.app` | `io.github.anymeansai.mrpostman.dev` |
| Signed with | the one key for good | a key that is thrown away after each build |
| File | `Mr-Postman.apk`, in every release | `Mr-Postman-dev.apk`, under **Artifacts** of every run |
| A newer one | goes over the older one, everything stays | only after deleting the older one, with everything in it |
| First port | 8174 | 8274 |

Both can be on one phone and open at the same time.

`io.github.anymeansai.mrpostman`, without an ending, is used by neither. From 2027 on, step by step, Android wants to know who made
an app from outside a store, also for updates. The free way is [Android's developer
console](https://android.google.com/developerconsole), *limited distribution* (up to 50 phones). A name that no phone has seen needs
only the fingerprint of the key there, a name that is in use needs a signed APK as proof. So `...app` can be registered with its
APK, and the bare name is kept as the second way. It would be a different app to the phone, with nothing in it. Look at
[the page about it](https://developer.android.com/developer-verification) before March 2027.

## The key for good

Without it everything works as before: a release has the Mac app only. **Whoever loses this key can never update the app on
anybody's phone again.** Once, on a computer of your own and outside this folder:

```
read -rs PW; export PW        # a long password, also into your password manager
keytool -genkeypair -keystore mr-postman.p12 -storetype PKCS12 -alias app -keyalg RSA -keysize 4096 -validity 10950 -dname "CN=Mr Postman" -storepass:env PW
base64 < mr-postman.p12 | gh secret set ANDROID_KEYSTORE_B64 --repo anymeansai/Mr.-Postman
printf %s "$PW" | gh secret set ANDROID_KEYSTORE_PW --repo anymeansai/Mr.-Postman
```

Keep the file and the password in two places that are not GitHub: nobody can read a secret back from there.

Then:

1. Push something in `android/`, or start the workflow **android** by hand. Its run now also has **apk-for-good**.
2. Download that and write down the key's fingerprint, which is no secret: `bash same_key.sh Mr-Postman.apk note`. Commit
   `fingerprint.txt`. From then on a build with any other key fails.

## A release

A commit with `[release]` in its message, as for the Mac. When the key is there, `check.yml` also runs all of `android.yml`, with
the try on the emulator, and the release waits for it. It then has `Mr-Postman.dmg`, `Mr-Postman.apk` and
`ffmpeg-sources.tar.xz`, so the link at the top always gives the newest. If the try fails, nothing is released, for the Mac either.

Every build counts higher than the one before (minutes since 1970), or the phone would not take it as an update. The try installs
the released app first and the new one over it, and looks whether everything is still there.
