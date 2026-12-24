# Mr. Postman: how it fits together

A Mac program for one musician. It runs a small local web server and opens a screen in the browser.
Song + cover art + clips in, beat-cut vertical videos out, posted to Instagram, TikTok, YouTube Shorts and a Facebook Page.

Ground rules
- The person using it is not a developer. Every error message says what happened and what to press, in plain words, and names a button that is really there. The verb is "press", also for a mouse. No jargon, no stack traces.
- This repo is public. No key, token, song, clip, name or email ever goes in it.
- Nothing is ever posted without the person previewing it and pressing the button. Never post twice.
- Python 3.12, dependencies only from `pyproject.toml`. No librosa, no system ffmpeg, no ffprobe (the bundled ffmpeg has none).
- Works on macOS (arm64 and Intel). Tests run on Linux and macOS. Guard mac-only calls.

## Folders (`postman/paths.py`)
- `home()`  = `$MRPOSTMAN_HOME` or `~/Mr Postman`. Holds `Clips/`, `Songs/`, `Videos/`. The person sees this.
- `data()`  = `$MRPOSTMAN_DATA` or `~/Library/Application Support/MrPostman` (`~/.local/share/MrPostman` off Mac). Holds `postman.db`, `postman.log`, `running.json` (address of the running copy), `cache/`, `thumbs/`.
- `clips_dir() songs_dir() videos_dir() cache_dir() thumbs_dir() db_path()`; each creates its folder.

## Modules

### ff.py  (owner: render)
    exe() -> str
    class FFError(Exception)                      # message is plain words, .detail has ffmpeg's last lines
    run(args: list[str], timeout=600, cwd=None) -> None     # args without the exe
    @dataclass Probe: duration, width, height, fps, has_video, has_audio, hdr, + transfer, matrix, interlaced, channels   # width/height AFTER rotation; hdr = HLG or PQ
    probe(path, measure=False) -> Probe           # parses `ffmpeg -i` stderr; measure=True counts how long the picture really is (clips.scan does)
                                                  # Probe.lands_late: a camcorder file, which ffmpeg starts at the next key frame. render reads those LEAD seconds early
    decode_audio(path, sr=44100, channels=1) -> np.ndarray    # float32; mono, or (n, channels)
    picture_filters(probe, w, h, fill=True)       # the one way every picture is turned, tone-mapped and cropped (videos, thumbs)
    thumbnail(path, out_jpg, at=None, width=360) -> None

### beats.py  (owner: beats)
    analyse(path, bpm=None, on_progress=None) -> dict
      { "bpm": float, "beat": seconds per beat, "first_downbeat": s, "duration": s, "sound_start": s,
        "drops": [s, ...],                        # on bar lines, earliest first, may be []
        "bars": int, "energy": [0..1 per bar], "waveform": [~1500 peaks 0..1],
        "tempo_ok": bool, "bar_ok": bool, "drop_ok": bool,
        "level": [...], "heard_drops": [...],     # the finder's own notes, needed by the functions below; kept in the db, not sent to the screen
        "pulse": [0..1, about 20 a second] }      # how much is going on: drums and other hits plus loudness. Not sent to the screen either
    busy(analysis) -> list[float]                 # 0..1 for each half bar on the grid as it is now; [] without a pulse. Pure and fast: every /api/state asks for it. The engine sends it to the screen as analysis.busy
    listen_again(path, analysis) -> dict          # adds the pulse to an analysis from before 1.1 and keeps everything the person set. The engine does it quietly, one song at a time, and at once for a song that is needed now
    BeatsError                                    # like PlanError, ClipError, PixabayError, FFError: str() is plain words for the screen
    nudge(analysis, beats: float) -> dict         # moves the grid by e.g. 0.25, -0.25, 1, -1 beats; first_downbeat stays in [0, bar) after sound start
    set_downbeat(analysis, at_s, exact=False) -> dict   # person tapped "beat 1 is here": the nearest measured beat. exact: a line was dragged there, every millisecond counts
    set_drop(analysis, at_s) -> dict              # goes on the nearest bar line, becomes drops[0]
    set_bpm(analysis, path, bpm) -> dict          # listens again. Lines the person moved before stay where they are at the drop
    undo(analysis) -> dict                        # exactly what was there before the last of these. The steps are in analysis["past"], which the screen sees too
      The drops stay where they were heard, or pointed at ("heard_drops"), and take the nearest bar line of the grid as it is now, however often it is moved.

### planner.py  (owner: beats)
    FPS = 30
    windows(analysis, bars: int) -> list[dict]    # {"start": s, "bars": n, "kind": "drop|build|loud|quiet", "drop_bar": int|None, "score": float, + "start_bar", "levels"}, best first, start always on a bar line, never runs past the end
    plan_batch(song: dict, analysis: dict, clips: list[dict], count: int, seed: int, options: dict) -> list[dict]   # VideoPlans
      song: "song_path" (or "path"), "cover_path" (or "cover"). options: "hooks" (one text per video), "lengths" (bars), "pace" ("calm|auto|hard"), "transitions" (the allowed ones),
      "before" = [{"start","bars","flow","style","layout","grade","main"}] of the last 12 videos of this song, newest first, so that videos made one at a time differ too
    replan(plan, song, analysis, clips, change, seed) -> VideoPlan          # a new one, the old one is left alone. PlanError says in plain words why something can't be done
      change, one or more of: {"start_bar"} {"bars"} {"pace"} {"transitions"} {"flow": name | "other"} = new cuts, the same pictures as far as they fit; {"section": i, "level": 0..4 | null} = only the cuts of those 2 bars;
      {"segment": i, "clip_id", "src_start"?} {"segment": i, "clip": "other"} {"segment": i, "src_start"} {"segment": i, "into"} = only that picture; {"clips": "other"} = same cuts, other pictures; {"hook": {"text"?,"style"?,"pos"?,"until"?}} {"cover": layout} {"grade"}
    describe(plan, analysis, clips=()) -> dict    # the plan part of EditView, see the HTTP API. clips: only for the length of the clips in a plan from before 1.1
    facts(plan) -> dict                           # what "before" wants to know about one finished plan. main: its transitions, without cut and fade. The engine keeps the same facts of deleted and older versions itself (engine._short_facts)
    FLOWS                                         # {name: short label for the screen}

Cut rules: frame = round(beat_time * 30) from ABSOLUTE beat times, so there is never drift and every cut is within half a frame of its beat, or of the half beat it was meant for (the second kick of drum and bass is on 3.5).
The track says how fast: every 2 bars of a video are a section with a level: 0 = one picture for 2 bars, 1 = one per bar, 2 = one per half bar, 3 = one per beat, 4 = wild (Very slow, Slow, Medium, Fast, Wild). It follows beats.busy, compared with the rest of this song. "calm" and "hard" move it one down or up, and the person can set it by hand (`own`).
A video always builds up and then drops: plan_batch only takes parts of the song with 2 to 8 bars before a drop, however many videos there are. Another part, or straight on the drop, is only made by hand. A song without a drop has to do with its best parts.
The flow says how: the rhythm, whose clips, what happens before the drop and at the end. planner.FLOWS has more than ten, and the one that is chosen fits the window. A batch mixes flows, lengths (8, 12, 16 bars, always under 58 s), windows, hook styles, artwork layouts and grades, so no two neighbours look alike (YouTube and Meta punish near-identical videos). Never reuse the same clip moment twice in one batch until every moment is used once. Avoid the same clip twice in a row inside one video (unless the flow is about that), and never have it on both sides of the drop when there is another.
Transitions: cut, zoom, flash, glitch, shake, whip, fade. A plain cut is always allowed. Fades only where it is calm, whips and zooms in the middle, flash, glitch and shake for real hits, most cuts in fast parts stay plain. Never more than one flash in a bar and never 3 within a second: some people get seizures from that.

VideoPlan (plain JSON, saved in the db, all a render needs):
    { "song_path", "cover_path"|null, "fps":30, "width":1080, "height":1920,
      "start": s in the song, "frames": total, "bpm", "bars", "kind", "drop_frame": int|null,
      "start_bar": bar of the song, "flow", "pace", "transitions": [...], "sections": [{"level": 0..4, "auto": 0..4, "own": bool}],
      "segments": [{"clip_id","path","src_start": s,"frames": int,"zoom": 1.0..1.15,"beats","clip_seconds","into": {"type","frames"},"still"?}],   # into = how the picture BEFORE turns into this one. The first has "cut". still: the picture before it stops moving and stands there for all of this one
      "hook": {"text","style":"outline|white_box|black_box|big_center","pos":"top|center|bottom","until":"end|drop"},       # until drop = the words are gone from the drop frame on. They stay to the end when it is not there, when the video has no drop, or when it starts on it
      "cover": {"layout":"none|corner|center|endcard|poster","from_frame": int},       # the artwork inside the video, not the cover of the post
      "grade": "none|warm|cold|mono|punch", "flash": false }
A plan without "into" and "sections" is from before 1.1: hard cuts, and "flash" (bool) says how the drop comes in. It still renders the same, and replan fills in what is missing without moving a cut.

### textart.py, render.py  (owner: render)
    textart.hook_png(hook: dict, w=1080, h=1920) -> PIL RGBA      # full-frame overlay, auto-fit, wrapped, never clipped, inside safe area: x 90..890, y 230..1380
    textart.cover_png(cover_path, layout, w, h) -> PIL RGBA|None
    textart.post_cover(picture, out_jpg, w=1080, h=1920)          # somebody's own picture or the artwork as a 9:16 cover: upright ones fill it, others sit whole on a blurred, darkened copy of themselves. Under 2 MB
    textart.save_jpg(img, out_jpg)                                # never half there, and under 2 MB, which is what YouTube takes for a cover
    render.render(plan, out_path, on_progress=None, preview=False) -> dict   # {"path","duration","size","thumb"}; if on_progress raises, it stops and cleans up; the real file name only ever holds a finished video; thumb is just after the drop, in thumbs/. preview=True is 540x960 and as quick as possible: somebody is waiting for it
    render.picture(plan, frame, out_jpg, w=1080, h=1920) -> path             # that one finished frame, with words and artwork. Needs the clips
    render.warm(plan, on_progress=None)                                      # reads the clips of a plan the way a preview does and makes nothing, so that the first preview is quick too. Stops when on_progress raises
      Where a transition shows two pictures, the new one takes over exactly on the cut frame. All of it is under the words and the artwork.
      Segments are decoded one by one to raw yuv420p frames (exact frame counts; a short clip loops) and piped into ONE x264 encoder, so cuts land on the exact frame.
      Output: H.264 High yuv420p bt709, 30 fps constant, AAC 48 kHz stereo 256k, +faststart, loudness left musical (peak limited to -1 dBTP, no pumping), 10 ms audio fade in, 150 ms fade out, under 100 MB. Phone HDR clips are tone-mapped to SDR. Rotated phone clips stay upright. Horizontal clips are centre-cropped to fill.
      No watermark, app name, logo, link or promo text is ever added by the app (TikTok rule).
    Fonts are in postman/fonts (Archivo Black, Anton, Poppins ExtraBold Italic). No emoji in overlays.

### clips.py, pixabay.py, words.py  (owner: clips)
    clips.scan() -> list[dict]                    # {"id": sha1 of path+size+mtime, "path","name","duration","width","height","hdr","source":"mine|pexels|pixabay","thumb"}; caches probes; skips broken files and lists them in clips.problems()
    clips.add_file(src_path_or_stream, name) -> dict              clips.describe(path) -> dict | None
    clips.grab_downloads() -> list[dict]          # copies Pexels-named videos from ~/Downloads into Clips/
    clips.pexels_search_url(term) -> str          # portrait video search page, opened in the browser. Never scrape pexels.com
    clips.choose(mode, ids, analysis, options) -> list[dict]   # mode "folder" = the person's own clips (saved Pixabay ones only when there is nothing else), "pick" = only ids, "stock" = pixabay clips, "mix" = both, taking turns
      options: "stock" = what pixabay.fetch() just returned, or "stock_term" = the saved ones for that search
    pixabay.search(key, term, page=1) -> list[dict]            # https://pixabay.com/api/videos/ ; answers cached 24 h ; portrait first ; {"pid","page_url","user","duration","width","height","download_url","size","preview_url","tags"}
      Pixabay sends anything rather than nothing, so what does not have the words in its tags comes last, and flowers only when they were asked for
    pixabay.fetch(key, terms, how_many, on_progress) -> list[dict]   # downloads only what is used, one at a time with a small pause, skips files over 60 MB, reuses saved ones, writes credit.json
    pixabay.note() -> str | None                               # why the last fetch gave fewer than asked for; the engine shows it
    pixabay.saved(terms=None) -> list[dict]                    # clips from earlier, no internet needed
    pixabay.check(key) -> (bool, message)
    # Nothing here makes anything up: every word is the name of the song or was typed by the person.
    words.lines(count, own) -> list[str]          # the person's own lines, taking turns; "" for each video when there are none
    words.needs_drop(line) -> bool                # "wait for the drop" only goes on a video with one to come
    words.caption(platform, song, line, *, same=True) -> {"title","caption"}   # song["caption"] = their own text with {artist} {song} {hashtags} in it, else "Artist - Song", then at most 5 hashtags (theirs, else #drumandbass #dnb). same: exactly that everywhere, else the plain one gets the song link on facebook. YouTube title: "line | Artist - Song", <= 100
    words.template(text, song, line="") / fill(text, song, line="")            # a typed text made ready for other songs, and back. A name of up to 3 letters only counts next to the artist
      A song that is called "Nova - Night Bus" while the artist is Nova is "Night Bus" in captions, titles and tags: nobody wants to read the name twice
    words.tags(song, own) -> list[str]            # YouTube tags: their usual ones, artist, song, "artist song" (once when they are the same, and without a comma, because that ends a tag), drum and bass, dnb, drum and bass music, the hashtags. clean_tags(typed), too_long(tag), tags_size(tags): at most 100 each and 500 together, counted YouTube's way
    words.STOCK_TERMS, words.FEELINGS, words.wishes(text) -> list[list[str]], words.terms_for(text) -> list[str]
      "anger, head banging" is two wishes, with or without the comma, and each is searched on its own: first as typed, then for what it looks like

### secrets.py  (owner: publish)
    get(name) set(name, value) delete(name)       # macOS Keychain through keyring, service "Mr Postman", all keys in the one entry "keys" so macOS asks at most once; elsewhere or if the keychain fails, a 0600 file in data(). Values never logged, never sent to the browser.
    get_json(name) set_json(name, dict)           # a login of several values
    refused() ask_again()                         # did the Mac say no (Deny, locked)? Then a key that seems to be missing may be there: nothing is called "not connected" for it, posts wait (code "locked"), and REFUSED says what to do. It is asked again when a key is saved and after Check again, never by itself.
    Names: pixabay, zernio, youtube_client, youtube_token, facebook. With MRPOSTMAN_DATA set (tests, a second copy) the real keychain is left alone.
    Never read one while answering /api/state: after an update macOS asks for a password per key, and the reader waits for that. The yes/no answers the screen needs are in the settings row "_keys": worked out in the background when missing, written when a key is saved, corrected by every real read (engine._read_key).

### publish/  (owner: publish)
    base.py:
      PLATFORMS = ("instagram","tiktok","youtube","facebook")
      class PublishError(Exception): message (plain words), retryable: bool, maybe_sent: bool, + retry_after: s, reconnect: bool, url (a page that fixes it), code
          # retryable = send() again with the same idem_key and the last saved resume may work and can never post twice
      @dataclass Outgoing: platform, video_path, title, caption, when (aware datetime or None = now), idem_key, options: dict, resume: dict, save: Callable[[dict], None], cancelled: bool, stop_here: Callable[[], None]
          # options that every platform knows: "account", "duration" (s), "cover" {"kind": "frame|art|picture", "path": the JPG, "ms": the moment, for a frame}; YouTube also "tags"
          # `save` persists progress (remote ids) BEFORE the next step, `resume` is what was last saved, so a crash never posts twice
          # cancelled = it was taken back but may be out: say what became of it and send nothing. stop_here and options "account": see "Rules for posts"
      @dataclass Result: state ("scheduled"|"processing"|"posted"|"failed"), remote_id, url, detail, extra: dict
          # extra always has the flags needs_reconnect, attention (waits for the person, detail says what to do), cancelled, gone, broken (the upload went wrong over there: another try needs a new one), unconfirmed ("failed", but the platform does not know itself: the engine makes it `unsure`), cover_waits (see "The cover"). Some add more: media_kept (Zernio: false = it may drop the video after 7 days), scheduled_for (the time it has over there), cover and cover_note (YouTube, Facebook: how far the picture got, and what to say about it). The engine adds elsewhere and not_cancelled. New answers are merged into it, so a flag is always sent, also when it is false
      class Publisher: route, check() -> {"ok","name","detail", + "passing" and mostly "code" when not ok, "account" (id: the Zernio account, YouTube channel or Facebook Page) when ok}, send(Outgoing) -> Result, status(remote_id, extra) -> Result, cancel(remote_id, extra) -> None
          # passing = it failed only for now (no internet, busy server); the engine then keeps showing the account as connected
          move(remote_id, extra, when) -> Result | None (None: cancel it and send again), disconnect()
      Notes in `resume` that the engine reads, to know whether a post may already exist: "posting" (Zernio) and "ending" (YouTube, Facebook) are saved just before the step that makes the post, "post_id" / "remote_id" just after it. Facebook gives its id earlier, for an empty video; those notes also have "page", and "finished" = when the last step was asked.
      The cover: Instagram and TikTok get the moment, or the picture. YouTube and Facebook always get the picture, after the video, and YouTube only when it is done with the video. Then `extra.cover_waits` is true and every status() is another chance, so the engine looks at least every 3 minutes until it is there (not while the platform asked for a longer break: then it is false for that long). A cover that is refused, missing or broken never stops, fails or repeats a post: it only leaves a line in `detail`.
    zernio.py   Zernio API v2 (https://api.zernio.com/v2). accounts() -> [{"id","platform","name"}]; connect_url(platform); check_key(key) -> (ok, message); limits(); refresh_media(remote_id, extra, video_path) -> Result
    youtube.py  Google OAuth desktop loopback flow with PKCE, resumable upload, publishAt. save_client(id, secret); begin(redirect_uri) -> url; finish(query) -> what check() returns
    facebook.py Graph v27.0 Page Reels, video_state=SCHEDULED. list_pages(app_id, app_secret, user_token); choose_page(page_id)
    get(platform, settings) -> Publisher          # settings["routes"][platform] is "zernio" or "direct"; instagram and tiktok are always "zernio"

### store.py, engine.py, server.py, __main__.py  (owner: engine)
SQLite, one writer lock, JSON columns. Tables: songs, batches (what was asked for, so a remix or a restart knows), videos, posts, settings, events.
    A video has its words (hook, captions) from the moment it is asked for. Its plan comes later, after the clips: `planned` in the view. Words typed in between count, and make another rev so that a plan with the old ones is thrown away.
    video.status: queued rendering ready failed
    1.1 added columns: songs.caption, videos.cover (what was chosen, null = the usual moment), videos.pictured (which cover the JPG shows), videos.draft (the unsaved plan), videos.past (short facts of earlier versions, for "before"). An old database gets them by itself, and null always means "as before".
    videos.edited = what the person typed, so that nothing automatic goes over it: a platform's name for the caption there, "title" and "tags" for YouTube's.
    posts.options = what the post was approved with: duration, rev (of the video), account, cover, for YouTube tags, for TikTok its answers. "again" is added by Try again.
    post.status:  draft approved sending scheduled processing posted failed unsure cancelled      (draft is allowed but nothing makes one today: approving goes straight to approved)
`unsure` = it may have gone out, and nobody here can tell. Never retried automatically; the screen asks the person to look and choose "It posted", "Send again" or "Not there, leave it". Also used when Zernio no longer knows a post whose time has passed, when Zernio itself writes "did not confirm" (unconfirmed), and when the login was thrown away before the post was seen out there. After "Send again" for an unconfirmed one, and after "Not there, leave it", the notes say "looked", so that try does not ask the same again.
A post that comes up more than 3 hours late (the Mac was off) is not sent on its own: it becomes `failed` and the person decides. The same for one that Zernio held back (signed out, parked) for more than 3 hours after its time (the one it has over there, see "The platform's time counts"): it is taken back there first, because Zernio sends all of those at once after the next sign-in. So this is looked at every 3 minutes, by the clock on the wall too (the other one stands still while a Mac sleeps), and once more when Connect is pressed, before the sign-in page is asked for. When Zernio does not answer that, there is no page yet: the person presses again. The database itself refuses a second live post of one video on one platform.

Engine: six workers: listen (songs), make (videos, then covers), try (previews), send (posts), tend (accounts, and what became of the posts), look (the Clips folder). On start: posts stuck in `sending` carry on from their notes (`resume`). Every sender writes a note before the step that posts, so no notes = nothing had left yet.

### The editor
What is changed in the editor is a draft (engine.Try): a list of plans, newest last, so Undo is one step back. The video itself, its file and its words stay as they are until Save.
- Every change answers at once with the new plan. The preview is made in the background, always the newest one first; a newer change stops the older preview. While one is made, the render worker stands still between two frames and then goes on: nothing is lost. The last 5 previews are kept, older ones are made again when Undo gets there.
- The newest plan of a draft is also in videos.draft, so closing the program, or a power cut, loses no change. Then it is there again, with one Undo back to the saved video.
- Opening a video in the editor (GET edit, without a draft) lets the preview worker read its clips early (engine._opened, engine._to_warm, render.warm), so that the first change shows up as quickly as the next. A change that is waiting for its preview comes first, and another video that is opened takes its place.
- Save makes the draft the plan (rev + 1) and it is rendered in full. It does not wait for the preview, and pressing it twice is one version. When the preview failed it is refused: the video would fail too. Without changes it does nothing.
- A draft ends with Save, DELETE, a remix and the video. "New version" in the editor is a change like any other (another flow and other clips, with Undo). On a card in Review, and on a video that did not work, it is a remix: everything new but the words, and no way back. New words from another place (PATCH hook) and "Use for all" go on top of the draft and save it: nothing that is on a screen gets lost.
- A change is refused while the video is on the calendar or out (409). The other way round, Approve and Try again are refused while there is a draft, with its name and what to press: the person may think that what they see in the editor goes out. The draft lock (engine._draft_lock, before the database) makes sure that only one of the two can come first.
- Two windows: changes come one after the other, each on top of the last. A change that carries "n" is refused when the draft has another number by now, because "picture 5" may be another one.
- A clip cannot be deleted while a draft shows it.

### The cover of a post
What people see on the profile. videos.cover = {"kind":"frame","frame"} | {"kind":"art"} | {"kind":"picture","key"}, null = just after the drop.
- For each video there is one JPG, 1080x1920, `thumbs/cover-<video>-<key>.jpg`, and the small picture on the screen is made from it. The key says what is on it (a moment of version 2, this artwork), so a file never changes: another cover is another file. The old one goes, unless a post was approved with it.
- A moment comes out of the finished file (ff.thumbnail), so it is exactly what people will see, and it still works when the clips are gone. While there is a draft the cover shows the draft.
- It is made after each render, when it is chosen, when the song gets new artwork, and in quiet moments for videos from before 1.1. If that fails the post goes out without a cover of ours.
- When the artwork or the frame is not there any more, it is the usual moment again. So it is after a remix when a moment was chosen (artwork and an own picture stay); a shorter version takes the last frame it has.
- Approving copies it like the words: options.cover = {"kind","path","ms"}. ms is the middle of the frame.

### Words, and what is remembered
- same_caption (setting, on at the start): one text for all places. Off: each place its own, and Facebook gets the song link in what nobody typed.
- "Keep for next time" stores the text as a pattern with the song ("{song} by {artist}") and in the settings for songs without one of their own. Typed tags that do not follow from the song go to the setting `tags`.
- Remembered by itself: look (pace, transitions) from the last batch; last_post (places, time, vary, rhythm, when, and TikTok's answers with the account they were given for) from the last approval that worked (somebody who posted before 1.1: read from their last posts at the first start); the hashtags of the song that was changed last, for new songs.

### Rules for posts
"May be out" = what engine._may_be_out reads in the notes: from just before the step that makes the post until a sender looked and found nothing. Only that sender may take the note back, and only when it is sure. Everything else follows:
- `cancelled`, or `failed` for being too late or without its video file, may only be said while the notes do not say "may be out". Every save() is a place to stop for these two; stop_here() is the same for a moment when nothing is out although the notes say so (just before Zernio's own retry).
- Cancel while it may be out: the post stays `approved` (the screen gets `cancelling`), goes to the front of the line, and the sender looks: there = taken back, not there = `cancelled` (but not in the first minute after Zernio was asked for the post: it may still be coming). Without a cancel the sender waits that minute out and looks again, so every request for a post writes its own time in the note. No answer (no internet, busy server, signed out, before or after the post was found) = it tries again, at most 30 minutes later, for as long as it takes, with a warning on the screen. A "no" (already out) ends it and stays on the screen (`extra.not_cancelled`). An account that is not connected here any more = `unsure`. A cancel survives a restart.
- Tries: a planned post of which nothing is out yet is tried until it would be more than 3 hours late, at most 30 minutes apart, so a day without internet costs nothing. That includes a signed-out account, an unpaid bill and an account that Zernio parked (an error with `url`): the person puts one thing right, and the whole month goes on. A platform that is connected again starts its waiting posts at once, without their old reason, and what it held over there (`attention`) is asked about right away, every 3 minutes until there is an answer (engine._unclear). Until then those cards say "Press Connect again". "Now" and Try again get five tries, except while the Mac does not hand over the keys, and none when signed out, unpaid or parked.
- An error of the program itself is no answer from a platform: the notes decide (`failed`, `unsure`, or a cancel that goes on).
- Without a cancel, a look that fails for now (any `retryable` error) is tried again, and becomes `unsure` after the fifth. Code `unsure` = the answer to the last step itself is missing: that asks at once. Neither happens while the time of the post is still ahead: nobody can see it there yet, so the person can't tell either, and "It posted" or "Not there" would throw it away. Until then the app goes on looking by itself.
- The last step is only repeated within base.SLEPT (20 minutes, by the clock on the wall). Longer means that the Mac was asleep: then the sender stops, and the next try starts with a look and the 3-hour rule.
- Move while it may be out is refused until the sender has looked. Delete video cancels first, and is refused while that is still going on.
- `unsure` has three ways out: "It posted", "Send again" (which still looks first) and "Not there, leave it". The last one is a cancel like any other, because nobody can see a planned post before its time: look, take it back, and until then it says so. Only when nobody here can look (another account, or the login of YouTube or Facebook is gone) the person's word ends it, 15 minutes after its time. What was said before that was only "not there yet", so then it is asked once more (`left` in the notes = when it was said). Not for a Zernio key that stopped working: Zernio may hold the post and send it after the next sign-in. It can't be cancelled, moved or deleted in another way.
- Try again sends what was approved: same file (`options.rev`), same words, tags and cover, same account (`options.account`). If one changed it is refused: Leave it (cancel), then post it again from Review. So new song details leave the words of a failed post alone while another post of that video is live (the video can't be approved anew then). When its notes say "may be out", the login is checked first and it is refused while signed out: nobody could look. It keeps the key and the notes, and `at` becomes now if that time is over. A post without `at` was approved as "now" and is never too late. Waiting in line after Try again is not late either (`options.again`, engine._keep_in_line), hours with the Mac off are.
- A platform's "come back later" that would end more than 3 hours late fails at once, with the platform's reason.
- Times are checked again after the upload, because that can take longer than the time left.
- A post never goes to another account, channel or Page than the one on the screen when it was approved, also not while that one is signed out. (Posts from before the app wrote that down for YouTube and Facebook go to the login there is.) Error codes that start with `other_` mean the post belongs to an account that is not connected here: a warning (`attention`) until 15 minutes after its time, then `unsure` with `extra.elsewhere`. A login that was thrown away counts the same after that time, one that only ran out does not: it will be renewed. "Send again" looks like always, because the right account may be back; if not, it becomes `failed` (it was answered already) and is not sent.
- Disconnect is refused while posts wait or are on their way out (`processing`, until 15 minutes after their time). For Zernio also when the login is broken, because its scheduled posts go with the account. For YouTube and Facebook it is allowed then, and the question before it says how many scheduled posts are already there and still go out. Also while a post is being taken back: that needs the login.
- The platform's time counts: when `scheduled_for` differs from `at`, `at` follows (not after Try again: over there it keeps its old time). That happens when the answer to a move got lost, so such a post is looked at every 3 minutes until there is one.
- Zernio says yes to a retry at once and does it later. "failed" just after it is the old answer, so the post is `processing`.
- An answer from a platform only counts for the post it was asked about, and for the time it had then: compare `remote_id` and `at` when writing it down.
- A login that turns out to be gone, whatever was tried (sending, cancel, move, uploading a waiting video again), shows under Connections and as a red line at once (only YouTube's weekly sign-out can be quieter, see "The person's own Google key"). A post that failed because of the login only says how things were at its time, and a waiting video that is refused may be for an account from before, so for those two the login itself is asked first. Not for a platform that the person disconnected: nobody misses it.
- Waiting videos (`media_kept` = false) are not uploaded again for an account that is signed out, and not without their file. The first has its red line already, the second gets a line of its own. The "once a week" line is only about the others, and while some of those have to be uploaded again now (engine._to_renew) it says "Keep Mr. Postman open for now" instead: a visit of a minute would leave them out. They count for the question at closing too, also the half hour that one waits after a bad connection. Only one that Zernio refused does not count until its next try: 6 hours later, or as soon as a platform is connected again. Uploading them stops after 3 minutes for a look at the posts that are due, and goes on after that.
- "Keep Mr. Postman open" only counts posts of connected accounts, and so does the question at closing (plus what is being sent or taken back right now). After five tries, or at once for an unpaid bill, a post moves to a line of its own that says the reason.
- A file is only thrown away when no other song or video that is still here uses it, and a new video never takes a name that another one has in its row.

## HTTP API (127.0.0.1 only)
Every request must have Host 127.0.0.1:<port> or localhost:<port>. Every non-GET needs header `X-Postman: <token>`; the token is in the page (`<meta name="postman-token">`, filled in by the server where the file has `__TOKEN__`). JSON in and out. Errors: `{"error": "plain words"}` with 4xx/5xx.

    GET  /                       the screen (postman/ui/index.html)
    GET  /api/state              { "version", "home", "timezone", "songs":[Song], "clips":{"count","seconds","problems":[{name,why}],"reading":bool}, "videos":[Video], "posts":[Post], "jobs":{"rendering": id|null,"queued": n,"sending": n,"renewing": n,"message": str|null}, "connections":{platform: {"route","ok","name","detail","account": id or null, tiktok: "privacy_options":[...]?}}, "keys":{"pixabay":bool,"zernio":bool,"youtube_client":bool,"facebook":bool}, "settings":Settings, "alerts":[{"id","level":"info|warn|error","text","action"?:{"label","view"}}] }
                                 clips.count and .seconds are what mode "folder" would use. connections stay ok through a passing failure. jobs.renewing: waiting videos to upload again now, also counted in jobs.sending
    POST /api/songs              multipart: file, cover?, title?, artist?   -> Song (without title and artist they come from the file name, minus "master", "final", "v3" and the like, but never half a bracket and not the last word of "Dungeon Master"; analysis runs in the background; song.status analysing|ready|failed)
    PATCH /api/songs/{id}        {title, artist, link, hashtags:[...], caption}
    POST /api/songs/{id}/cover   multipart file
    POST /api/songs/{id}/beat    {"nudge": 0.25} | {"downbeat": s, "exact": bool?} | {"drop": s} | {"bpm": n} | {"undo": true} | {"confirm": true}
    DELETE /api/songs/{id}
    GET  /api/songs/{id}/audio , /api/songs/{id}/cover        (Range supported)
    GET  /api/clips              [{Clip}]          GET /api/clips/{id}/thumb   GET /api/clips/{id}/file (Range)
    POST /api/clips              multipart, many files   -> {"added": n, "clips":[Clip], "problems":[{name,why}]}     in GET /api/clips at once
    DELETE /api/clips/{id}
    POST /api/clips/downloads    grab Pexels files from Downloads -> {"added": n}
    POST /api/open               {"what": "clips|videos|pexels", "term"?}      opens Finder / the browser
    POST /api/batches            {"song_id","count":1..30,"mode":"folder|pick|stock|mix","clip_ids":[],"stock_term"?,"hooks":[]?,"pace"?,"transitions":[]?}  -> {"video_ids":[...]}     hooks the person typed are always used, new ones first. pace and transitions: else like the last time
    GET  /api/videos/{id}/file (Range) , /api/videos/{id}/thumb
    PATCH /api/videos/{id}       {"hook": str} | {"captions": {platform:{title?,caption?,tags?}, "all":{caption}}, "same": bool?, "keep": bool?}       a hook change re-renders. "all" is for every place that is not approved yet
    POST /api/videos/{id}/remix  new clips and cuts, same song
    DELETE /api/videos/{id}
    GET  /api/videos/{id}/edit   -> EditView       POST: one change for planner.replan, or {"undo": true}, + "n"? -> EditView at once       DELETE: forget the draft
    GET  /api/videos/{id}/edit/file?n=    the preview with that number (Range), without n the newest; 0 = the saved video
    POST /api/videos/{id}/edit/save       -> Video
    GET  /api/videos/{id}/cover  the JPG           PUT {"kind":"frame","frame":n} | {"kind":"art"} -> Video        POST multipart file: an own picture -> Video
    GET  /api/videos/{id}/frame/{n}       a small JPG of that frame, of the draft when there is one
    POST /api/videos/{id}/share  {"video_ids":[...], "what":["caption","words","look","cover"]} -> {"changed": n, "making": n of those made again, "left": n that could not get it}       the others get what this video has. Approved ones are left alone. Another song gets its own name in the text, each video its own line in the title, and a cover that is a moment stays a moment of its own
    POST /api/approve            {"video_ids":[...], "platforms":[...], "when":"now"|"schedule", "start_date":"YYYY-MM-DD"?, "time":"HH:MM"?, "vary":bool (up to 20 minutes either way), "cadence":{platform:"daily|every2|every3"}, "tiktok":{"privacy","allow_comment","allow_duet","allow_stitch","commercial":"none|brand_organic|brand_content"}, "previewed": true, "consent": true}  -> {"posts":[...]}
    POST /api/posts/{id}/cancel | /retry | /resolve {"posted": bool, "leave": bool?}      leave: not there, and not wanted any more
    POST /api/posts/{id}/move    {"when": iso}      only while draft/approved/scheduled
    PUT  /api/settings           partial settings
    PUT  /api/keys/{pixabay|zernio}     {"value": str}   -> {"ok","message"}      checks the key before saving
    PUT  /api/keys/youtube       {"client_id","client_secret"}
    POST /api/connect/youtube    -> {"url"}          GET /api/connect/youtube/callback
    PUT  /api/keys/facebook      {"app_id","app_secret","user_token"} -> {"pages":[{"id","name"}]}     POST /api/connect/facebook {"page_id"}
    POST /api/connect/zernio/{platform} -> {"url"}
    DELETE /api/connections/{platform}
    POST /api/refresh            re-reads statuses from the platforms -> {"done": false} when that takes too long to wait for; it goes on by itself
    POST /api/quit               {"force": bool}?   -> 409 {"error","uploading": n} while posts still have to be handed over or taken back, or waiting videos uploaded again, unless forced. Posts that wait for a sign-in do not count, here and in jobs.sending
    GET  /api/hello              {"app":"mr-postman","version"}     how a second copy, and the Mac app, find the running one
    GET  /connected              the page Zernio sends the person back to
    GET  /{file}                 other files in postman/ui and the fonts

Song  {id,title,artist,link,hashtags,caption,status,error,has_cover,analysis:{bpm,beat,first_downbeat,duration,drops,bars,energy,busy,waveform,tempo_ok,bar_ok,drop_ok},confirmed,created, progress while analysing}
Clip  {id,name,duration,width,height,hdr,source,thumb}
Video {id,song_id,batch_id,status,error,progress,hook,captions:{platform:{title,caption, youtube: tags:[]}},duration,bars,kind,rev,created,cover:{kind,frame?},picture,unsaved}      rev goes up with every new version of the file. picture: another text = another picture at /thumb and /cover. unsaved: there is a draft
EditView {n (0 = as saved), changed, state: same|making|ready|failed, progress, error, can_undo, start_bar, bars, lengths, last_start_bar, frames, fps, bpm, beat, drop_frame, flow, flows:{name:label}, pace, transitions, sections:[{at,frames,level,auto,own}],
          segments:[{at,frames,beats,clip_id,src_start,clip_seconds,into}], hook:{text,style,pos,until}, cover: layout, has_art, grade}
Settings {routes:{platform:route}, same_caption, caption, tags:[], look:{pace,transitions:[]}, last_post?:{platforms,when,time,vary,cadence,tiktok:{account,privacy,allow_comment,allow_duet,allow_stitch,commercial}}}
Post  {id,video_id,platform,route,status,when (UTC iso or null),url,detail,created,hook,cancelling,unseen}

## Scheduling facts the engine must respect
- Facebook: more than 10 minutes and at most 29 days ahead; at most 30 Reels in 24 hours. The screen makes up to 30 videos at once, so the last ones of a daily month can be too far away for Facebook: those skip it, and the page says how many. The first one has to fit.
- YouTube: private + publishAt; never omit privacyStatus (missing means public). 100 uploads a day.
- YouTube videos from a Google project that Google did not verify were locked to private. Since 2 November 2026 they are not any more, so the person's own key can post in public.
- TikTok (through Zernio): needs the person's privacy choice (no default), comment/duet/stitch off by default, preview and consent true. 15 a day.
- Zernio free plan: 2 accounts, 60 requests a minute. Its pages disagree on whether a video waiting more than 7 days is kept. If the post it returns still points at the temporary upload address, mark extra.media_kept=false; the engine then warns "open Mr. Postman once a week" and re-uploads those videos when the program is open.

## The person's own Google key (YouTube)
The guide has one way for everybody: a new project, External, the person's own email under Test users, a Desktop app client.
- Not Google's quicker "personal use" key (`/auth/overview/personal`). Only the Google account that made it can sign in with it, and a Brand Account, where many channels sit, is another account: "Error 403: client_user_mismatch". Such a project can never be changed to External, so its owner needs a new one.
- Not "Publish app" either. That would end the weekly sign-out, but since the summer of 2026 many people get no such button until Branding has a home page, a privacy policy and a domain. A musician can't be sent through that. A project that is published already works as well.
- So the project stays in testing. Then only emails under Test users get in, everybody else gets "Access blocked". A Brand Account may sign in when a test user manages it, so the email that owns the channel is enough. Google shows "Google hasn't verified this app", and the person presses Continue (in a published project: Advanced, Go to).
- In testing every login ends 7 days after the sign-in. That is normal and must not look like a fault. The videos are on the channel with their `publishAt`, so they go public without us. Connect again is only needed to schedule more, or to move or cancel.
  - Code `signed_out` on YouTube's own route gives a quiet note (`lost-youtube-week`, level info). It is red only while a YouTube post waits to be uploaded or taken back (engine._ran_out, engine._alerts). No internet in between does not change that.
  - A scheduled post whose time goes by meanwhile stays `scheduled`: it is no question and not `failed`. From 15 minutes after its time it is `unseen`: the Calendar says "Should be out", with a link to the video and without Move and Cancel. The first look after the next sign-in puts it right. A new Google key also ends the login, and changes nothing about this.
  - "Right now" asks YouTube first whether the login still works. A planned post doesn't have to: it waits for the next sign-in.
- Google asks for the email first and then shows a list with the channels on Brand Accounts. Picking the email there works at Google but gives a login without a channel (`NO_CHANNEL`). That counts as signed out: waiting posts go on waiting, and the next Connect always shows Google's account page again (`select_account`).
- Google shows most errors, "Access blocked" too, on a page of its own and never sends the person back. So while the screen waits for the sign-in, the YouTube card and the last page of the guide say what to do then: first look whether the email is under Test users, and only then make a new key. When the channel itself is what Google blocks (`NO_CHANNEL`), "Change the Google key" starts at step 1.
- YouTube turned on in the wrong project (`API_OFF`) does come back to us. The same two places then show the link to that page instead.

## The Mac app (`postman/macapp.py`, `packaging/mac/`)
A window (pywebview) around the same screen. It starts the program as a second process (`--serve`), so a stuck window never interrupts an upload, and joins one that is already running.
Closing the window closes the program, but asks first while posts still have to be handed over or taken back. `build.sh` makes the .dmg; `check.sh` installs it like a person would and runs `try_it.py`, which makes a real video with it.

## The screen (`postman/ui/index.html`)
One self-contained file with exactly one inline script and one `__TOKEN__`. It asks for `/api/state` every few seconds and only touches what changed. The Mac shows it in Safari's engine, 16 and up: use nothing newer.
The way through: song, beat, clips, make, then the editor opens by itself with the video in it, Next, where and when, post. Every step has a good answer already: somebody who changes nothing presses Next.
- Beat: the wave can be dragged and zoomed, and the "1" has a handle. Let go of it and it snaps to a loud hit close by (Option: no snapping). "Beat 1 is here" puts it at the white line; while the song plays it is the measured beat next to it, or the drum next to it when no measured beat is close. How busy the track is shows behind the wave.
- Make: 1, 7, 14, 30 or any number up to 30, the speed (Calm, Follow the track, Busy) and which transitions. All of it as last time.
- The editor is a page (`#review/edit/<id>`). Cuts, words on the video and look go through the draft, and show in the preview within seconds. Caption, title, tags and cover are saved while they are typed or picked. Leaving the page saves the draft, so there is no button that seems to do nothing. With more than one video: arrows, and "Use for all" (with the number) for the caption (the title and tags of YouTube go with it), the words, the look or the cover.
- Where and when: everything as last time. TikTok's answers only come back for the same account, in one line with Change; the first time, or on another account, nothing is ticked, because TikTok wants the person to choose.
- YouTube gets "not made for kids" with every video, because Google wants an answer for each one, and "for kids" would turn the comments off. The page says that in one line.
- "Where and when" is about a fixed set of videos: one that gets ready later waits for the next round. The button sends exactly the videos and places on the page, after one more look at the state.
- The "I watched" tick belongs to the videos (with their `rev`), the places, the account names and the times on the page. When one of these changes, the tick goes, unless the person made the change on this page and has watched all of them. It comes by itself once each video was played for more than half, in Review or in the editor, and can be taken off again. Other videos or another TikTok account also clear TikTok's answers.
- Several videos start on the first day from tomorrow on from which every day they need is still free on the chosen places. With Facebook they start early enough for its 29 days, where they share the fewest days with waiting posts; when that would be more than half of them, the day after the waiting posts is offered, and the page says how many of them Facebook gets. The page says when days are shared. A day the person picked stays, until something is scheduled or another set is opened.
- When no chosen place takes every video ("Every 2 days"), only the videos that get a day are counted, shown and ticked. The page says how many stay in Review; the engine leaves out the same ones.
- A video in the Calendar that also has cancelled posts shows the time of the others. A cancelled post has no link, and it is not shown when the same place was approved again.
- A video that is waiting or out anywhere cannot be scheduled again from the screen, so a cancel only promises that when no other place has it.
- The person's own words for the videos are kept per song, in the browser, and only ever sent for that song.
- Posts on the calendar outlive changes to their song: they keep the words that were approved, and still go out after the song is deleted. The page says so, with how many, when details are saved and before a song is deleted.
- A refusal shows next to the button that was pressed. News about dropped clips shows on whichever step is open, until videos are asked for or the person goes back to pick another song.
- When the Mac's time zone changes the page loads itself again, but never while a window is open, something is typed, playing or uploading, and never on Review (watching, and "Where and when"), which shows the new times by itself. It then happens on leaving.
