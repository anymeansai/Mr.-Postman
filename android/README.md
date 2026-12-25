# Mr. Postman on Android

The same program as on the Mac, on the phone alone: no computer, no server, no store. The Python code in `postman/` runs in a
service of the app, and its page (`postman/ui/index.html`) is the app's one window.

## Put it on your phone

About 5 minutes. It needs Android 10 or newer and about 200 MB of free space, plus room for your clips and videos.

1. On the phone, open **https://github.com/anymeansai/Mr.-Postman/releases/latest/download/Mr-Postman.apk**. It downloads by itself.
   If Chrome says that the file might be harmful, choose to download it anyway.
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

1. On the Mac: **Connections > Use on my phone > I have it, show my logins**. Your Mac asks if you are sure: press **OK**. The code
   stays for 60 seconds, then it is gone.
2. On the phone, in Mr. Postman and not in the camera app: **Get my logins from my Mac > Open the camera**. Point it at the code.
3. The phone checks every login and shows what is connected.

- Whoever has a picture of that code has your logins. Do not take a photo or a screenshot of it, and do not share your screen.
- The code goes from screen to camera, not over the internet. Reading it is done by a part of Google Play services on the phone,
  the same one that many apps use. If the phone does not have that part yet, the app gets it the first time you open it.
- Only the window of the Mac app shows the code, after its own question. Nothing else on the Mac can ask the app for it.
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
you have opened the app once. If it could not do it for more than 3 days, the app says so when you open it. **Fix it** there opens
the right page of the settings.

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
| Python 3.13 and the packages | [Chaquopy](https://chaquo.com/chaquopy/) in `build.gradle.kts`. The exact files are in `requirements.txt`, `packages.sh` gets them |
| ffmpeg 9.1 with x264 and dav1d | `ffmpeg.sh`, exact sources in `sources.sh` |
| Pillow, until 13.1 is out | `pillow.sh` |
| The signature | `sign.sh`, in a job where nothing else runs |
| The try on an emulator | `try/`: `run.sh` starts it, `test_phone.py` uses the app with real touches. There is no Mac to look at, so there it is told what the scanner has read. On Android 16 (memory pages of 4 and of 16 KB) and, as far as its emulator holds out, on Android 17 |

ffmpeg is a program and not a library. It is packed as `libffmpeg.so` because Android only unpacks files with such a name, and
only lets an app start what Android itself unpacked. With x264 in it, it is under the GPL: wherever the APK is offered, the
file made by `bash sources.sh pack` has to be offered next to it. The workflow keeps it as **ffmpeg-sources**.

When `uv.lock` has a newer version of a package, `requirements.txt` needs the same one: `tests/test_release.py` says which.

Look at the pictures of a run: they are in its log between `PICTURE-START` and `PICTURE-END`, and in the artifacts `seen-...`.
Never put anything from the artifact **not-for-a-phone** on your phone: the real app could not go over it later.

## Two copies

| | Mr. Postman | Mr. Postman try |
| --- | --- | --- |
| Name for Android | `io.github.anymeansai.mrpostman.app` | `io.github.anymeansai.mrpostman.dev` |
| Signed with | the one key for good | a key that is thrown away after each build |
| File | `Mr-Postman.apk`, in every release | `Mr-Postman-dev.apk`, under **Artifacts** of every run |
| A newer one | goes over the older one, everything stays | only after deleting the older one, with everything in it. It says when the real one is out |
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
anybody's phone again.**

About 10 minutes, once, on your Mac. Nothing has to be installed.

1. **Make the key.** Open **Terminal**, paste this and press Return. It asks for a new password twice. You see nothing while you
   type. Take a long one and save it in your password manager.

   ```
   mkdir -p ~/mr-postman-key && cd ~/mr-postman-key
   openssl req -x509 -newkey rsa:4096 -nodes -sha256 -days 10950 -subj "/CN=Mr Postman" -keyout key.pem -out cert.pem
   openssl pkcs12 -export -name app -inkey key.pem -in cert.pem -out mr-postman.p12
   ```

2. **Make a safe place for it on GitHub.** Open [the environments of this
   repo](https://github.com/anymeansai/Mr.-Postman/settings/environments), press **New environment**, name it `signing`. Under
   **Deployment branches and tags** choose **Selected branches and tags** and add the branch that releases come from. Now that is
   `claude/keen-goodall-4drj0v`.

3. **Put the key there.** Paste this into Terminal. It copies the key.

   ```
   test -s mr-postman.p12 && rm -f key.pem && base64 < mr-postman.p12 | pbcopy
   ```

   On the page of `signing` press **Add environment secret**. The name is `ANDROID_KEYSTORE_B64`, the value is what you copied.

4. **Put the password there too**, the same way. The name is `ANDROID_KEYSTORE_PW`.

5. **Say which key it is.** This copies its fingerprint, which is no secret:

   ```
   openssl x509 -in cert.pem -noout -fingerprint -sha256 | pbcopy
   ```

   Open [a new file](https://github.com/anymeansai/Mr.-Postman/new/claude/keen-goodall-4drj0v?filename=android/fingerprint.txt),
   paste it and press **Commit changes**. From now on every release has the app for the phone too, and only with this key.

6. **Keep the folder `mr-postman-key` in two places that are not GitHub**, a USB stick for example. Nobody can read the key back
   from there.

To see that it works before a release: [start the workflow
**android**](https://github.com/anymeansai/Mr.-Postman/actions/workflows/android.yml) with **Run workflow**. After about half an
hour its run has **apk-for-good**.

Only the job `sign` ever sees the key. It runs after the try, for a release or when somebody starts the workflow by hand, and does
nothing but sign. The app is built without it.

## A release

A commit with `[release]` in its message, as for the Mac. When `fingerprint.txt` is there, `check.yml` also runs all of
`android.yml`, with the try on the emulator, and the release waits for it. It then has `Mr-Postman.dmg`, `Mr-Postman.apk` and
`ffmpeg-sources.tar.xz`, so the link at the top always gives the newest. If the try fails, nothing is released, for the Mac either.

Every build counts higher than the one before (minutes since 1970), or the phone would not take it as an update. The try installs
the released app first and the new one over it, and looks whether everything is still there. For that both get the key of that run.
