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
        "pulse": [0..1, about 20 a second],       # how much is going on: drums and other hits plus loudness. Not sent to the screen either
        "full": [[from_s, to_s], ...],            # where bass and drums play together, as they do in the drops of this song. Missing in songs from before 1.5. Not sent either
        "by_hand": bool }                         # somebody put the first drop there. None or missing: nobody noted it, see beats.by_hand
    between(analysis, places) -> array            # how much is going on from each of these beats to the next one. The parts of a video come from this
    busy(analysis) -> list[float]                 # 0..1 for each half bar on the grid as it is now; [] without a pulse. Pure and fast: every /api/state asks for it. The engine sends it to the screen as analysis.busy
    builds(analysis) -> [(build, lasts)]          # for each drop: how many bars without its bass and drums are right before it, and how many bars it goes on. One that was put there by hand goes on as long as the song does what it does there
    listen_again(path, analysis) -> dict          # adds what an older version did not note (pulse, full), takes out drops that are none, and keeps everything the person set. The engine does it quietly, one song at a time, and at once for a song that is needed now
    BeatsError                                    # like PlanError, ClipError, PixabayError, FFError: str() is plain words for the screen
    nudge(analysis, beats: float) -> dict         # moves the grid by e.g. 0.25, -0.25, 1, -1 beats; first_downbeat stays in [0, bar) after sound start
    set_downbeat(analysis, at_s, exact=False) -> dict   # person tapped "beat 1 is here": the nearest measured beat. exact: a line was dragged there, every millisecond counts
    set_drop(analysis, at_s) -> dict              # goes on the nearest bar line, becomes drops[0]
    set_bpm(analysis, path, bpm) -> dict          # listens again. Lines the person moved before stay where they are at the drop
    undo(analysis) -> dict                        # exactly what was there before the last of these. The steps are in analysis["past"], which the screen sees too
      The drops stay where they were heard, or pointed at ("heard_drops"), and take the nearest bar line of the grid as it is now, however often it is moved.

### planner.py  (owner: beats)
    FPS = 30
    windows(analysis, seconds) -> list[dict]      # every part of the song a video this long can show, best first. "drop_bar": the bar of the drop in it, or None. Always starts on a bar line, never runs past the end
    plan_batch(song: dict, analysis: dict, clips: list[dict], count: int, seed: int, options: dict) -> list[dict]   # VideoPlans
      song: "song_path" (or "path"), "cover_path" (or "cover"). options: "hooks" (one text per video), "seconds" (5 to 60, else 15), "pace" ("calm|auto|hard"), "transitions" (the allowed ones),
      "art" = {"over": near the end, else true, "mixed": between the clips, else false}, "before" = facts() of the last 12 videos of this song, newest first, so that videos made one at a time differ too,
      "shown" = what every earlier video shows of the clips, of all songs, oldest first: for each a list of shown_in(), one that is open in the editor has two. "tried" = the same for earlier versions of the video that is made, which nobody else saw
      What nobody saw yet always comes first, also for the opening and on the drop, and then what only an earlier version showed. Once there is nothing left: what was shown least and the longest ago, and not the same opening, the same shot on the drop or the same two shots in a row, as long as there is another
      Which clip: every video takes the same share of what each clip has left, so long and short clips are used up on the same day. The long clips give several shots, each of the short ones one, and those that were used the least come first, so the next day has other clips
    replan(plan, song, analysis, clips, change, seed, shown=(), tried=()) -> VideoPlan          # a new one, the old one is left alone. PlanError says in plain words why something can't be done
      change, one or more of:
        {"start_bar"} {"seconds"} {"pace"} {"transitions"} {"flow": name | "other"}      new cuts, the same pictures as far as they fit
        {"sections": [{"beats", "level": 0..4 | null}] | "auto"}      all parts at once, after one was stretched, split or joined. {"section": i, "level"}: only that one. null and "auto" = the way the song wants it
        {"segment": i, "clip_id" (or "artwork"), "src_start"?} {"segment": i, "clip": "other"} {"segment": i, "src_start"} {"segment": i, "into"}      only that picture. "clip": "other" again and again goes round all clips, those with something new first: which ones were there it knows from "tried". {"clips": "other"}: same cuts, other pictures
        {"text": "hook" | "t1" | "new", "set": {any field of TEXT} | null}      null takes it off. {"art": {any field of ART}} {"grade"} {"amount": 0..1}
        {"hook": {"text"?,"style"?,"pos"?,"until": "end|drop"?}}      the first text, the way Review sends it
    words_of(model, plan) -> dict                 # {"hook", "texts"} of the first for the second: words that go when the big artwork comes go when it comes there
    describe(plan, analysis, clips=()) -> dict    # the plan part of EditView, see the HTTP API. clips: only for the length of the clips in a plan from before 1.1
    shown_in(plan) -> dict                        # {"shots": [[clip_id, first frame, frames], ...], "drop": which of them, or None, "frames"}. A stutter and a freeze are one shot. new_footage(clips, shown) says for every clip how many seconds are new, without the second at the end of every gap that no video can count on, and how many were shown
    facts(plan) -> dict                           # what "before" wants to know about one finished plan. main: its transitions, without cut and fade. The engine keeps the same facts of deleted and older versions itself (engine._short_facts)
    FLOWS                                         # {name: short label for the screen}

Cut rules: frame = round(beat_time * 30) from ABSOLUTE beat times, so there is never drift and every cut is within half a frame of its beat, or of the half beat it was meant for (the second kick of drum and bass is on 3.5). Cuts are counted from the bar lines of the drop, in both directions, so they stay on kick and snare wherever the video starts.
The length is in seconds and exact to the frame, because that is how people think of it (15 = TikTok's own default). The end does not have to be on a beat: the last picture gets what is left, at least 6 frames, or the one before it stays.
A video has the parts of its song (`sections`). Each one has whole beats and a level: 0 = one picture for 2 bars, 1 = one per bar, 2 = one per half bar, 3 = one per beat, 4 = wild (Very slow, Slow, Medium, Fast, Wild). They come from beats.between, bar by bar, compared with the rest of this song, so a quiet song has busy parts too. The drop is always an edge, neighbours with the same level are one part, and a stop or a fill in the bar before the drop is a part of its own. "calm" and "hard" move the levels one down or up, and the person can set them by hand (`own`).
When parts are changed, the old and the new level of every beat are compared, and only beats with another level get new cuts. Everything else stays to the frame. A picture that gets longer starts a little earlier when its clip would run out.
A video always builds up and then drops, each one of a batch: 3 to 5 bars of build at 15 seconds, 8 from half a minute on, less when the build is shorter, and at least one level slower than the drop. A drop is where bass and drums come in after 4 bars or more without them, and stay. A stop, a fill or a switch inside a drop is none, and no video starts there. The drop somebody pointed at always counts, whatever it sounds like, and what follows it belongs to it. When there is silence where a video would start, the build is shorter. When every good place was used, the good ones are used again. Another part of the song, or straight on the drop, is only made by hand. When the drop is so near the end of the song that this does not fit, the wait may be longer, as long as about 3 bars of drop are left. A song without a drop starts before the place where it gets busier.
The flow says how: the rhythm, whose clips, what happens before the drop and at the end. It knows how to cut a part of any length. planner.FLOWS has 13, and the one that is chosen fits the window. A batch mixes flows, windows, text styles, artwork layouts and grades, so no two neighbours look alike (YouTube and Meta punish near-identical videos). Never reuse the same clip moment twice in one batch until every moment is used once. Avoid the same clip twice in a row inside one video (unless the flow is about that), and never have it on both sides of the drop when there is another that has something as new. If it has to be the same clip, the two moments are far apart.
Transitions: cut, zoom, flash, glitch, shake, whip, fade. A plain cut is always allowed. Fades only where it is calm, whips and zooms in the middle, flash, glitch and shake for real hits, most cuts in fast parts stay plain. Never more than one flash in a bar and never 3 within a second: some people get seizures from that.
Artwork over the video comes in for about the last quarter, but never before half of the drop was seen. It keeps its place near the end, whatever else changes, until somebody moves it (`own`). Words in the middle end where big artwork comes in. Between the clips the artwork is every 4th to 6th picture for 1 to 2 beats, never the first one and never the one on the drop.

VideoPlan (plain JSON, saved in the db, all a render needs):
    { "song_path", "cover_path"|null, "fps":30, "width":1080, "height":1920,
      "start": s in the song, "seconds", "frames": total, "bpm", "bars": those that were begun, "kind", "drop_frame": int|null,
      "start_bar": bar of the song, "flow", "pace", "transitions": [...],
      "sections": [{"beats","level": 0..4,"auto": 0..4,"own": bool,"name":"Build-up|Drop|"}],     # one after the other. The last one runs to the end
      "segments": [{"clip_id","path","src_start": s,"frames": int,"zoom": 1.0..1.15,"beats","clip_seconds","into": {"type","frames"},"still"?}],   # into = how the picture BEFORE turns into this one. The first has "cut". still: the picture before it stops moving and stands there for all of this one. clip_id "artwork": the whole artwork on a blurred, dark copy of itself
      "hook": {"text", TEXT}, "texts": [{"id":"t1", "text", TEXT}],       # the first text, which is always there, also when it is empty, and up to 3 more
      "cover": {ART, "own"},       # the artwork inside the video, not the cover of the post. own: somebody moved it in time, so it stays there
      "grade": a name in render.GRADES, "amount": 0..1, "old_grade"?: true, "flash": false }
    TEXT and ART are in layers.py, which also knows from when to when a thing is there (span) and what may be changed about it (changed):
    TEXT = {"style":"outline|white_box|black_box|big_center|plain|neon", "color": "#rrggbb"|null (= that of the style), "pos":"top|center|bottom", "x","y","size","turn","from","to"}
    ART  = {"layout":"none|corner|center|endcard|poster", "x","y","size","turn","from","to", "mixed": also between the clips}
      x, y: the middle, as a share of the frame. null = where the style or the layout puts it. size: 1 = as always, 0.2 to 5. turn: degrees, clockwise. from, to: a frame, null = the start or the end, "drop" = the drop, wherever it goes. A video without a drop has nothing to go at, so then the words stay
Older plans stay in the db as they are, and still come out the same: a plan without "into" and "sections" is from 1.0 (hard cuts, and "flash" says how the drop comes in), one without "seconds" from 1.1 (parts of 2 bars, "until" for the words, "from_frame" for the artwork, words beside the artwork). The first change turns it into the new form without moving a cut: the words stay beside the artwork (textart.beside), the parts that nobody changes keep the speeds that version gave them, and the filter keeps the colours it had then (`old_grade`) until somebody touches it.

### textart.py, render.py, filters.py  (owner: render)
    textart.text_png(text: dict, k=1.0) -> PIL RGBA               # one text, cut out, k pixels for a unit of a 1080x1920 frame. Not turned. Its middle is the middle of the picture. Auto-fit and wrapped at size 1, no wider than 800, y 230..1380, and always in the middle of the picture. Up to 1.5 wide ones stood a bit to the left: such a video that is not on the calendar is made again by itself (engine._stands_aside) Bigger sizes are drawn, not blown up, and never break anywhere else
    textart.art_png(cover_path, art: dict, k=1.0) -> PIL RGBA     # the same for the artwork, with its frame and shadow
    textart.placed(thing, plan, kind="text|art") -> {"x","y","w","h"}      # where it is and how big with its shadow, as shares of the frame, before it is turned
    textart.on_frame(thing, kind, w, h, cover=None) -> (picture, where) | None      # the part of a frame that has the thing on it, exactly as it lies there. hook_png(text, w, h): the same on a clear frame
    textart.post_cover(picture, out_jpg, w=1080, h=1920)          # somebody's own picture or the artwork as a 9:16 cover: upright ones fill it, others sit whole on a blurred, darkened copy of themselves. Under 2 MB
    textart.save_jpg(img, out_jpg)                                # never half there, and under 2 MB, which is what YouTube takes for a cover
    render.render(plan, out_path, on_progress=None) -> dict       # {"path","duration","size","thumb"}; if on_progress raises, it stops and cleans up; the real file name only ever holds a finished video; thumb is just after the drop, in thumbs/
    render.film(plan, out_path, on_progress=None) -> dict         # the same video without texts and artwork, 540x960 and as quick as possible: somebody is waiting for it
    render.film_key(plan) -> str                                  # the same for two plans with the same film. Texts and artwork on top are not in it
    render.picture(plan, frame, out_jpg, w=1080, h=1920, top=True) -> path      # that one finished frame. Needs the clips. top=False: without texts and artwork
    render.look(plan, frame, grade, out_jpg, w=180, h=320) -> path              # that moment with one filter at full strength
    render.GRADES, GRADE_NAMES                                    # none, punch, warm, cold, mono, gritty, vhs, night, red, faded, and their names for the screen
    render.SOFT = {"blur","dark"}                                 # the pictures behind big artwork (center, endcard): blurred by that share of the width, and that much of the light taken away
    filters.apply(planes, name, amount, n)                        # the filters work on brightness and colour planes. amount mixes with the picture as it was. Grain is counted in grains, so the film and the full video show the same
      The steps: read the clip, zoom and shake, the change between two clips, filter, softness, things on top. So the full video is always the film + SOFT + the things on top, and the page can build the same picture by itself.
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
      options: "stock" = what pixabay.fetch() just returned, or "stock_term" = the saved ones for what was typed, "clips" = the clips known so far, for a caller that cannot wait until the folder is read
    pixabay.find(key, text, *, skip=(), first=(), used=(), patient=False, go_on=...) -> Found      # the clips for what somebody typed, the best first, without getting them: .clips [{"pid","term","page_url","user","duration",...}], .wishes, .nothing (wishes without a clip), .trouble, .note() in plain words
      skip: never these. first: these come first, in this order. used: these come last. patient: wait when there were too many searches. go_on() is called before every search and raises when nobody wants to know any more
      Every wish gets its turn. Pixabay sends anything rather than nothing, so the tags decide: what has all searched words comes first, nature and flowers only when they fit completely or were asked for, and a wish for which nothing fits gets no clips and is named
    pixabay.fetch(key, text, how_many, on_progress=None, *, skip, first, used, shuffle=None) -> list[dict]   # find(), and then downloads only what is used, one at a time with a small pause, skips files over 60 MB, reuses saved ones, writes credit.json
    pixabay.search(key, term, page=1, patient=False, go_on=...) -> list[dict]      # one search. https://pixabay.com/api/videos/ ; at most 90 a minute of the 100 they allow, 6 side by side, answers cached 24 h ; portrait first
    pixabay.picture(pid) -> path | None                        # the small picture of a clip that find() gave. Only from pixabay.com, without following redirects, made small again before it is kept, and given up after 4 seconds: a browser waits for about six answers at once, so slow ones would hold up the whole page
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
    words.wishes(text) -> {wish as typed: [search terms]}, words.terms_for(text) -> list[str], words.STOCK_TERMS, words.FEELINGS
      "anger, head banging" is two wishes, with or without the comma, and each is searched on its own. For a feeling or a kind of music (FEELINGS) what a camera sees is searched and not the word: nobody labels a clip "heavy" for what a musician means by it

### secrets.py  (owner: publish)
    get(name) set(name, value) delete(name)       # macOS Keychain through keyring, service "Mr Postman", all keys in the one entry "keys" so macOS asks at most once; elsewhere or if the keychain fails, a 0600 file in data(). Values never logged, and no address of the program gives one away. The one way out is the QR code for the phone, in the window of the Mac app (below).
    get_json(name) set_json(name, dict)           # a login of several values
    look_again()                                  # the window of the Mac app is a process of its own: what the program saved since is read again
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
    1.1 added columns: songs.caption, videos.cover (what was chosen, null = the usual moment), videos.pictured (which cover the JPG shows), videos.draft (the unsaved plan), videos.past (short facts of earlier versions, for "before", and since 1.5 what they showed of the clips: the version as it was saved and the last steps in the editor, so that a new version shows something else. A posted video that is deleted keeps it there, one that never went out gives it back). An old database gets them by itself, and null always means "as before".
    1.2 added settings.stock_skip (stock clips that were left out, the last 500), and `stock_first` in what was asked for (the order that was on the screen). `cadence` in last_post is dropped at the first start, and a `vary` of true becomes 15 minutes.
    videos.edited = what the person typed, so that nothing automatic goes over it: a platform's name for the caption there, "title" and "tags" for YouTube's.
    posts.options = what the post was approved with: duration, rev (of the video), account, cover, for YouTube tags, for TikTok its answers. "again" is added by Try again.
    post.status:  draft approved sending scheduled processing posted failed unsure cancelled      (draft is allowed but nothing makes one today: approving goes straight to approved)
`unsure` = it may have gone out, and nobody here can tell. Never retried automatically; the screen asks the person to look and choose "It posted", "Send again" or "Not there, leave it". Also used when Zernio no longer knows a post whose time has passed, when Zernio itself writes "did not confirm" (unconfirmed), and when the login was thrown away before the post was seen out there. After "Send again" for an unconfirmed one, and after "Not there, leave it", the notes say "looked", so that try does not ask the same again.
A post that comes up more than 3 hours late (the Mac was off) is not sent on its own: it becomes `failed` and the person decides. The same for one that Zernio held back (signed out, parked) for more than 3 hours after its time (the one it has over there, see "The platform's time counts"): it is taken back there first, because Zernio sends all of those at once after the next sign-in. So this is looked at every 3 minutes, by the clock on the wall too (the other one stands still while a Mac sleeps), and once more when Connect is pressed, before the sign-in page is asked for. When Zernio does not answer that, there is no page yet: the person presses again. The database itself refuses a second live post of one video on one platform.

Engine: seven workers: listen (songs), plan (clips and cuts of new videos, so a new batch never waits for a video that is being made), make (videos, first the ones with a post that waits for them, then covers), film (what the editor plays), send (posts), tend (accounts, and what became of the posts), look (the Clips folder). On start: posts stuck in `sending` carry on from their notes (`resume`). Every sender writes a note before the step that posts, so no notes = nothing had left yet.

### The editor
The editor plays the film: the video without texts and artwork. The page lays those over it itself, from pictures that the program makes (text.png, art.png), so moving, scaling, turning, typing and timing are there at once. Only what changes the pictures (speed, length, clips, filter, artwork between the clips) makes a new film.
What is changed is a draft (engine.Try): a list of plans, newest last, so Undo is one step back, and there are up to 200. The video itself, its file and its words stay as they are until Save.
- Every change answers at once with the new plan and the key of its film (render.film_key). When that film is there already, nothing is made. The last 12 films are kept, older ones are made again when Undo or another video needs them.
- The film of the newest wish comes first, and the full versions stand still between two frames until no film is waiting: somebody who just pressed Make sees their video within seconds. A film whose place is taken by another one stops. A film that failed is tried again when somebody comes back to it after 5 seconds. Artwork between the clips adds the time of its file to the key, because new artwork can get the name an earlier one had.
- A video can be edited from the moment it has a plan, also while its full version is still being made. The one that is being made is thrown away then (rev).
- The editor always shows today's artwork of the song, and Save keeps that.
- The newest plan of a draft is also in videos.draft, so closing the program, or a power cut, loses no change. Then it is there again, with one Undo back to the saved video.
- Save makes the draft the plan (rev + 1) and it is rendered in full. It does not wait for the film, and pressing it twice is one version. When the film failed it is refused: the video would fail too. Without changes it does nothing.
- A draft ends with Save, DELETE, a remix and the video. "New version" in the editor is a change like any other (another flow and other clips, with Undo). On a card in Review, and on a video that did not work, it is a remix: everything new but the words, and no way back. New words from another place (PATCH hook) and "Copy to all 7 videos" go on top of the draft and save it: nothing that is on a screen gets lost.
- A change is refused while the video is on the calendar or out (409). The other way round, Approve and Try again are refused while there is a draft, with its name and what to press: the person may think that what they see in the editor goes out. The draft lock (engine._draft_lock, before the database) makes sure that only one of the two can come first.
- Two windows: changes come one after the other, each on top of the last. A change that carries "n" is refused when the draft has another number by now, because "picture 5" may be another one.
- The small pictures (filters, moments for the cover) are drawn two at a time, outside the lock, and go 10 minutes after they were last asked for.
- A remix of a video from before 1.2 gets 15 seconds and artwork over the end, because its batch says nothing about these.
- A clip cannot be deleted while a draft shows it.

### The cover of a post
What people see on the profile. videos.cover = {"kind":"frame","frame"} | {"kind":"art"} | {"kind":"picture","key"}, null = just after the drop.
- For each video there is one JPG, 1080x1920, `thumbs/cover-<video>-<key>.jpg`, and the small picture on the screen is made from it. The key says what is on it (a moment of version 2, this artwork), so a file never changes: another cover is another file. The old one goes, unless a post was approved with it.
- A moment comes out of the finished file (ff.thumbnail), so it is exactly what people will see, and it still works when the clips are gone. While there is a draft the cover shows the draft.
- It is made after each render, when it is chosen, when the song gets new artwork, and in quiet moments for videos from before 1.1. If that fails the post goes out without a cover of ours.
- When the artwork or the frame is not there any more, it is the usual moment again. So it is after a remix when a moment was chosen (artwork and an own picture stay); a shorter version takes the last frame it has.
- Approving copies it like the words: options.cover = {"kind","path","ms"}. ms is the middle of the frame. A moment of a video that is still being made has its name already, and its JPG is there once the video is. If the program stopped between the two, the sender makes it.

### Words, and what is remembered
- same_caption (setting, on at the start): one text for all places. Off: each place its own, and Facebook gets the song link in what nobody typed.
- "Use for new videos" stores the text as a pattern with the song ("{song} by {artist}") and in the settings for songs without one of their own. Typed tags that do not follow from the song go to the setting `tags`.
- Remembered by itself: look (pace, transitions, seconds, art) from the last batch; last_post (places, time, vary in minutes, when, and TikTok's answers with the account they were given for) from the last approval that worked (somebody who posted before 1.1: read from their last posts at the first start); the hashtags of the song that was changed last, for new songs.

### Rules for posts
"May be out" = what engine._may_be_out reads in the notes: from just before the step that makes the post until a sender looked and found nothing. Only that sender may take the note back, and only when it is sure. Everything else follows:
- `cancelled`, or `failed` for being too late or without its video file, may only be said while the notes do not say "may be out". Every save() is a place to stop for these two; stop_here() is the same for a moment when nothing is out although the notes say so (just before Zernio's own retry).
- Cancel while it may be out: the post stays `approved` (the screen gets `cancelling`), goes to the front of the line, and the sender looks: there = taken back, not there = `cancelled` (but not in the first minute after Zernio was asked for the post: it may still be coming). Without a cancel the sender waits that minute out and looks again, so every request for a post writes its own time in the note. No answer (no internet, busy server, signed out, before or after the post was found) = it tries again, at most 30 minutes later, for as long as it takes, with a warning on the screen. A "no" (already out) ends it and stays on the screen (`extra.not_cancelled`). An account that is not connected here any more = `unsure`. A cancel survives a restart.
- Tries: a planned post of which nothing is out yet is tried until it would be more than 3 hours late, at most 30 minutes apart, so a day without internet costs nothing. That includes a signed-out account, an unpaid bill and an account that Zernio parked (an error with `url`): the person puts one thing right, and the whole month goes on. A platform that is connected again starts its waiting posts at once, without their old reason, and what it held over there (`attention`) is asked about right away, every 3 minutes until there is an answer (engine._unclear). Until then those cards say "Press Connect again". "Now" and Try again get five tries, except while the Mac does not hand over the keys, and none when signed out, unpaid or parked.
- An error of the program itself is no answer from a platform: the notes decide (`failed`, `unsure`, or a cancel that goes on).
- Without a cancel, a look that fails for now (any `retryable` error) is tried again, and becomes `unsure` after the fifth. Code `unsure` = the answer to the last step itself is missing: that asks at once. Neither happens while the time of the post is still ahead: nobody can see it there yet, so the person can't tell either, and "It posted" or "Not there" would throw it away. Until then the app goes on looking by itself.
- The last step is only repeated within base.SLEPT (20 minutes, by the clock on the wall). Longer means that the Mac was asleep: then the sender stops, and the next try starts with a look and the 3-hour rule.
- A video can be approved as soon as it has its plan (engine._in_work): the editor played the film of exactly that plan. Its posts are `approved` like any other and wait for the file of that version. Until then the sender passes them over, so they hold up no other post, and "now" means as soon as it is finished. The usual 3 hours count here too. If the video could not be made, its posts become `failed` (extra.no_video) and say in one sentence what helps: New version, then schedule it again. There is no Try again for them, and it is said once for the video, not for every place. When a video is made anew or deleted, its failed posts become `cancelled`, because what was approved is gone. One that may be out all the same stays.
- A video that is being made never goes out, whatever the clock says: its file is not there yet, or it is the one from before the change. A late post that is moved in that moment goes back in line.
- The computer (or phone) stays awake from approving until the last of these posts is handed over, also between the video and the upload.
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
    GET  /api/state              { "version", "home", "timezone", "songs":[Song], "clips":{"count","seconds","problems":[{name,why}],"reading":bool,"fresh","shown"}, "videos":[Video], "posts":[Post], "jobs":{"rendering": id|null,"queued": n,"sending": n,"renewing": n,"message": str|null}, "connections":{platform: {"route","ok","name","detail","account": id or null, tiktok: "privacy_options":[...]?}}, "keys":{"pixabay":bool,"zernio":bool,"youtube_client":bool,"facebook":bool}, "settings":Settings, "other": bool, "alerts":[{"id","level":"info|warn|error","text","action"?:{"label","view"}}] }
                                 clips.count and .seconds are what mode "folder" would use. connections stay ok through a passing failure. jobs.renewing: waiting videos to upload again now, also counted in jobs.sending. other: a second device got the logins of this one, or the other way round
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
    GET  /api/stock?q=           what the next videos would get from Pixabay for these words -> {"clips":[{id,term,seconds,user,page}], "wishes":[...], "note": str|null, "old"?: true}      the best first, and the next batch for the same words uses them in this order. The page asks at every pause in typing; old = a newer question came meanwhile, so this one was dropped
    POST /api/stock/{id}         {"skip": bool}      never use this one, or do again. By hand it can still be picked -> {id, skip}          GET /api/stock/{id}/thumb
    GET  /api/text.png?text=&style=&color=&size=&k=            one text as it will be on the video, cut out (textart.text_png). k: pixels for a unit of the 1080x1920 frame
    GET  /api/songs/{id}/art.png?layout=&size=&k=              the same for the artwork of that song
    POST /api/open               {"what": "clips|videos|pexels", "term"?}      opens Finder / the browser
    POST /api/batches            {"song_id","count":1..30,"mode":"folder|pick|stock|mix","clip_ids":[],"stock_term"?,"stock_skip":[]?,"hooks":[]?,"seconds": 5..60?,"pace"?,"transitions":[]?,"art":{"over":bool,"mixed":bool}?}  -> {"video_ids":[...]}     hooks the person typed are always used, new ones first. seconds, pace, transitions and art: else like the last time
    GET  /api/videos/{id}/file (Range) , /api/videos/{id}/thumb
    PATCH /api/videos/{id}       {"hook": str} | {"captions": {platform:{title?,caption?,tags?}, "all":{caption}}, "same": bool?, "keep": bool?}       a hook change re-renders. "all" is for every place that is not approved yet
    POST /api/videos/{id}/remix  new clips and cuts, same song
    DELETE /api/videos/{id}
    GET  /api/videos/{id}/edit   -> EditView       POST: one change for planner.replan, or {"undo": true}, + "n"? -> EditView at once       DELETE: forget the draft
    GET  /api/videos/{id}/edit/film?key=  the film with that key (Range), without a key the newest one. 404 while it is being made
    GET  /api/videos/{id}/edit/look/{grade}.jpg?at=&big=       a small JPG of that frame with that filter at full strength. big=1: as big as the film, for the one that was chosen
    POST /api/videos/{id}/edit/save       -> Video
    GET  /api/videos/{id}/cover  the JPG           PUT {"kind":"frame","frame":n} | {"kind":"art"} -> Video        POST multipart file: an own picture -> Video
    GET  /api/videos/{id}/frame/{n}       a small JPG of that frame, of the draft when there is one
    POST /api/videos/{id}/share  {"video_ids":[...], "what":["words","caption","title","tags","look","art","cover"]} -> {"changed": n, "making": n of those made again, "left": n that could not get it}       the others get what this video has, each thing by itself. Approved ones are left alone. words = the texts on the video, look = the filter, art = the artwork in the video. What is automatic here becomes automatic there. Another song gets its own name in the text, each video its own line in the title, and a cover that is a moment stays a moment of its own
    POST /api/approve            {"video_ids":[...], "platforms":[...], "when":"now"|"schedule", "times":{video_id: "YYYY-MM-DDTHH:MM"}? (each video its own, by the clock on the wall), "vary": minutes 0..180? (0 = exactly then), "tiktok":{"privacy","allow_comment","allow_duet","allow_stitch","commercial":"none|brand_organic|brand_content"}, "previewed": true, "consent": true}  -> {"posts":[...]}
    POST /api/posts/{id}/cancel | /retry | /resolve {"posted": bool, "leave": bool?}      leave: not there, and not wanted any more
    POST /api/posts/{id}/move    {"when": iso}      only while draft/approved/scheduled
    PUT  /api/settings           partial settings
    PUT  /api/keys/{pixabay|zernio}     {"value": str}   -> {"ok","message"}      checks the key before saving
    PUT  /api/keys/youtube       {"client_id","client_secret"}
    POST /api/connect/youtube    -> {"url"}          GET /api/connect/youtube/callback
    PUT  /api/keys/facebook      {"app_id","app_secret","user_token"} -> {"pages":[{"id","name"}]}     POST /api/connect/facebook {"page_id"}
    POST /api/connect/zernio/{platform} -> {"url"}
    DELETE /api/connections/{platform}
    POST /api/logins             always 403. Whoever is signed in to this Mac can open the page and has its token then, so the logins never come from here (see The Mac app)
    POST /api/logins/shown       the page of the Mac app has just shown the code: from now on a phone may have the same logins
    POST /api/logins/scan        on the phone: opens the scanner and waits for it -> {"found": bool, "there": "YouTube and Facebook" or "", "posts": n?}      there: what would be replaced. posts: planned ones that were made with a login that goes. Nothing is saved yet, and the answer has no login in it
    POST /api/logins/keep        {"yes": bool}      saves what was scanned, once. What works is looked up afterwards: until then connections say "checking". No: forgets it
    GET  /api/news               {} | {"version","url"}      when GitHub has a newer Mr. Postman for this device. Asks there once a day at most. "real": true in the copy for trying: the real one is out, and goes beside it
    GET  /api/news/phone         {"url"} of the app for the phone, or a refusal while no release has one
    POST /api/refresh            re-reads statuses from the platforms -> {"done": false} when that takes too long to wait for; it goes on by itself
    POST /api/quit               {"force": bool}?   -> 409 {"error","uploading": n} while posts still have to be handed over or taken back, or waiting videos uploaded again, unless forced. Posts that wait for a sign-in do not count, here and in jobs.sending
    POST /api/trouble            {"what": str, "where": str}   -> {}      the page broke: written to the log, in one line of at most 2000 characters, and no more than 30 of them until the program is opened again
    GET  /api/hello              {"app":"mr-postman","version"}     how a second copy, and the Mac app, find the running one
    GET  /connected              the page Zernio sends the person back to
    GET  /{file}                 other files in postman/ui and the fonts

Song  {id,title,artist,link,hashtags,caption,status,error,has_cover,analysis:{bpm,beat,first_downbeat,duration,drops,bars,energy,busy,waveform,tempo_ok,bar_ok,drop_ok},confirmed,created, progress while analysing}
Clip  {id,name,duration,width,height,hdr,source,thumb,fresh,shown}      fresh: how many seconds of it a new video can count on because no video showed them. shown: how many some video showed. The same in "clips" of the state, for all of them. The page divides fresh by the length of a video, and never promises more than there is
Video {id,song_id,batch_id,status,error,progress,hook,captions:{platform:{title,caption, youtube: tags:[]}},duration,bars,kind,rev,created,cover:{kind,frame?},picture,unsaved}      rev goes up with every new version of the file. picture: another text = another picture at /thumb and /cover. unsaved: there is a draft
EditView {n (0 = as saved), changed, can_undo, film:{key, state: making|ready|failed, progress, error}, start_bar, last_start_bar, seconds, most_seconds, frames, fps, bpm, beat, beats, drop_frame, flow, flows:{name:label}, pace, transitions,
          sections:[{at,frames,beats,level,auto,own,name}], segments:[{at,frames,beats,clip_id,src_start,clip_seconds,into}], texts:[{id,text,TEXT,w,h,at,frames}] (the first is the hook), art:{ART,w,h,at,frames,soft} or null (no artwork), has_art,
          grade, amount, grades:[[name,label]], soft (render.SOFT)}      x and y are always filled in here. w, h: with the shadow, before turning. art.soft: the pictures behind it are soft
Settings {routes:{platform:route}, same_caption, caption, tags:[], look:{pace,transitions:[],seconds,art:{over,mixed}}, stock_skip?:[], last_post?:{platforms,when,time,vary,tiktok:{account,privacy,allow_comment,allow_duet,allow_stitch,commercial}}}
Post  {id,video_id,platform,route,status,when (UTC iso or null),url,detail,created,hook,cancelling,unseen}

## Scheduling facts the engine must respect
- The person picks a day and a time for every video, and the program keeps to the clock on the wall, also when the clocks change. There is no rhythm (every day, every 2 days): people think in days of a calendar.
- Vary is rolled for every post on its own, up to that many minutes earlier or later. It never leaves the picked day, never goes into the past, and never puts two posts of one place on the same minute while another one is free.
- Facebook: more than 10 minutes and at most 29 days ahead; at most 30 Reels in 24 hours. It skips videos that are further away while the other places get them, and the page says how many. It is only refused when it would get none, or when a video would go nowhere.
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
"Use on my phone" is the one thing that goes past the program: the page asks its window (pywebview's `js_api`, `Side._logins`), macOS asks the person with a dialog that no page can press, the window reads the logins itself and hands the text for the QR code to `devices.got()`. In a normal browser there is no such window, and the page says to open the app. The page never saves the text, and the picture goes after 60 seconds. pywebview's own way back into the page (`return`, `evaluate_js`, `expose`) runs code that our policy for the page forbids, so only `run_js` is used.
Closing the window closes the program, but asks first while posts still have to be handed over or taken back. `build.sh` makes the .dmg; `check.sh` installs it like a person would and runs `try_it.py`, which makes a real video with it, and `phone.py`, which shows the code for the phone after the Mac's own question.

## The Android app (`postman/androidapp.py`, `android/`)

The same program in a service, its page in a window. How it is installed, built and released: `android/README.md`.

Swiped away, it finishes what is being made or uploaded and closes by itself (`androidapp.leave`), with a notification meanwhile. So on the phone nothing asks anybody to keep it open. Should the phone end it before that, Android starts the service again, or a job does about a minute later (`Daily.soon`), and it goes on without a window. What needs the person does not keep it open: when nobody looks at the app a notification says once that a video needs them (`_speak_up`) and goes when they look (`Screen.onWindowFocusChanged`), and it tries again at the next wake-up. Who opens the app in the second in which it closes gets a new start of it, not a window that goes away (`Program.again`). That it has ended belongs to the process and not to the service: Android has made another service by then, and a second Python cannot start in the same process.
- Once a day while a post waits (here, at Zernio or at its platform), Android starts it for a moment: `visit()` reads everything again, hands over what is due, uploads waiting videos again, and closes, after 8 minutes at the latest. It tells the phone with `daily(bool)` whether there is a reason to. If it was away for more than 3 days while something waited, the line "Your phone keeps me asleep" shows everywhere but above the editor, with a button to the right page of the phone's settings. It stays until a `visit()` has worked (`_slept`). When the phone does allow it by then, the line "open me once a week" shows in its place until that visit.
- The logins come over in one QR code (`logins.py`, at most 1500 characters): checked strictly, held in memory until the person has said yes, then saved in one write. It asks when another login, another account or another way to post was there. Without a clear answer about them because of the internet, it looks again every minute. Never posts, videos or songs: each is on the calendar of one device only.
- Two copies: `...app` with the key for good, `...dev` for trying, which looks for a free port 100 further on.

## The screen (`postman/ui/index.html`)
One self-contained file with exactly one inline script and one `__TOKEN__`. It asks for `/api/state` every few seconds and only touches what changed. The Mac shows it in Safari's engine, 16 and up: use nothing newer.
The way through: song, beat, clips, make, then the editor opens by itself with the video in it, Next, where and when, post. Every step has a good answer already: somebody who changes nothing presses Next.
- Beat: the wave can be dragged and zoomed, and the "1" has a handle. Let go of it and it snaps to a loud hit close by (Option: no snapping). "Beat 1 is here" puts it at the white line; while the song plays it is the measured beat next to it, or the drum next to it when no measured beat is close. How busy the track is shows behind the wave.
- Make: 1, 7, 14, 30 or any number up to 30, the length (15, 30, 60 or any number from 5 to 60 seconds), the speed (Calm, Follow the track, Busy), album art (over the video near the end, mixed in with the clips, or both) and which transitions. All of it as last time.
- Stock clips are shown before anything is made, and what is on the screen is what gets used. The page asks half a second after the last letter, and an answer that comes too late is thrown away. A picture that is pressed is left out from then on, and comes back when it is pressed again.
- The editor is a page (`#review/edit/<id>`). It plays the film, with the texts and the artwork over it as real things: drag to move, a corner for the size, the knob to turn. Everything that can be dragged can also be done with a button and with keys. What the hand changed stays on the page over the program's view until the program's answer is there, so nothing jumps back. It is sent when the hand lets go, as one change, and that is one step for Undo. A new film is put into the same player at the same place, with a still picture over the gap.
- A text that is added gets a free place under the others and a size that fits there (`editor.berth`), and it finds a new one while its words are typed. When the first text leaves too little room that one gets smaller, and the ones under it come along, but only what no hand has moved. The newest one is the lowest. As soon as a hand moves a text it stays where it was put. The Play mark, "Updating" and the hint about the buttons of TikTok look for a place without words too (`editor.hold`).
- Another filter needs another film. Until that is there a picture of this moment lies over the old one (`editor.paintTint`), not while it plays.
- Going back on a phone closes what is open first: a window, the menu, the tool (`closeTop`). A browser gets an entry in its list of pages for each of them, and the Android app asks `phoneBack()`, which says false when nothing is left.
- It is one screen that does not scroll: the video on the left, Play and the timeline next to it, one row of tools under that (Text, Artwork, Song, Cuts, Clips, Filter, Caption, Cover). Nothing is open at first. A tool opens one panel under the rows. The tool again, Done or Escape closes it. Whoever goes on to the next or the previous video finds the same tool open there, with the line at the start; whoever comes from the grid finds nothing open. Pressing a text, the artwork, a clip or a part of the cuts opens its tool. On a phone the panel takes the place of the rows, and only the row that belongs to it stays. What a tool opens stands in `PANELS`, how high the rows are in `editor.fit()`.
- The timeline: the song, the clips, how fast each part is cut ("Cuts", because speed means slow motion in other programs), and a bar for each text and the artwork. Edges snap to bars (to beats when it is zoomed in, or with Option), to the drop, to the line and to both ends. A press on the song plays from there, a press on the drop plays the drop, and what changes the song or the cuts plays by itself from where it can be heard (`editor.playFrom`, `editor.hear`).
- What was pressed is heard at once: the song itself (`/api/songs/<id>/audio`, `editor.tune`) starts inside the press, because Safari only lets a press start sound, and the line runs with it. When the new film is there it takes over at the same moment of the song, picture and sound together. Films of earlier presses are thrown away. The place that was pressed is `d.start` (and `d.long` for the length) until the program's answers are all there. Only a real refusal goes back to what it was, with its sentence.
- Caption, title, tags and cover are saved while they are typed or picked. Leaving the page saves the draft, so there is no button that seems to do nothing. "Saved", "Saving" or "Not saved yet" with Try again stands next to Undo. What went wrong stands in the open panel or on the row it is about. A caption that is too long for a place is never cut and never sent: it says by how much, and Next stops there.
- An error in the page's own code never leaves it dead: `safely()` around what draws, a quiet bar with Reload, and the first few are written into the program's log (`POST /api/trouble`).
- With more than one video: arrows, and "Copy to all 7 videos" at each thing (caption, text, artwork, filter, cover, title, tags). It copies once and is never a switch: what is typed after that is only about this video.
- Where and when: places, time and minutes as last time. TikTok's answers only come back for the same account, in one line with Change; the first time, or on another account, nothing is ticked, because TikTok wants the person to choose.
- Every video has a day and a time of its own, and the page sends exactly those. The next free days are picked beforehand, one for each video, from tomorrow on (a single video can still get today). A day is free when nothing waits there for one of the chosen places. When the first free day is too far ahead for Facebook, the first video takes the day with the fewest posts in the next four weeks: one day with two posts is better than a day that Facebook refuses.
- The first press in the month starts a fresh choice. After that every press puts one video on that day, also when it has one already: a day pressed twice gets two, some hours apart unless a time was typed. When every video has a day, a press moves the one whose day was picked first, so pressing the days you want always ends with exactly those, and the page says which day went. Undo takes the last press back. One video is never on two days. With one video a press moves it. The days go to the videos in order, unless the person put the rows in another order. A video without a day stays in Review, and the page says how many do. "Today" still works when the usual time has gone by: then it is the next half hour that is at least 20 minutes away. A suggestion can change with the news, a choice made by hand never does.
- Vary has a switch and a number of minutes. The number stays in its box while the switch is off.
- YouTube gets "not made for kids" with every video, because Google wants an answer for each one, and "for kids" would turn the comments off. The page says that in one line.
- Next goes to "Where and when" as soon as every video has its cuts, and the full versions are made meanwhile. One small line says so there. It keeps its place when they are finished, so nothing jumps, and the "I watched" tick stays, for the video is the same (`rev`).
- The picture of a video that is still being made is drawn when the page asks for it (`/frame/`). The page asks for one at a time, only for what can be seen, and for none while a button works. So nothing that is pressed waits behind them, and their places are there from the start.
- "Where and when" is about a fixed set of videos: one that gets its cuts later waits for the next round, and when one fails meanwhile the page says so. The button sends exactly the videos and places on the page, after one more look at the state.
- The "I watched" tick belongs to the videos (with their `rev`), the places, the account names, and the day, time and minutes of every video that goes out. When one of these changes, the tick goes, unless the person made the change on this page and has watched all of them. It comes by itself once each video was played for more than half, in Review or in the editor, and can be taken off again. Other videos or another TikTok account also clear TikTok's answers.
- In "Where and when" a day shows the album art of the songs that are planned there already, once for each song, also on a phone. A song without art shows its first letter.
- The page counts videos, not posts: "9 posts" for three videos in three places looked like all three on each day.
- The two months (Where and when, Calendar) share one grid and one set of keys: one stop for Tab, arrows by day and week, Home and End for the week, Page Up and Page Down for the month. "Where and when" leaves out weeks that are over and always shows at least four.
- A day in the Calendar with nothing on it says so. One that is not over offers the videos that are ready and go nowhere yet, or a new one. Those videos come only after a press: many share a cover, and they looked like the ones of the day before. The page keeps that day only along the way: Make, then the editor and "Where and when" of the videos that were made. Setting up a place or a key in between is allowed. Anywhere else drops it, so an old wish never plans a video later on. For such a day Make starts with one video, and the usual number is there again afterwards.
- A video in the Calendar that also has cancelled posts shows the time of the others. A cancelled post has no link, and it is not shown when the same place was approved again.
- A video that is waiting or out anywhere cannot be scheduled again from the screen, so a cancel only promises that when no other place has it.
- The person's own words for the videos are kept per song, in the browser, and only ever sent for that song.
- Posts on the calendar outlive changes to their song: they keep the words that were approved, and still go out after the song is deleted. The page says so, with how many, when details are saved and before a song is deleted.
- A refusal shows next to the button that was pressed. News about dropped clips shows on whichever step is open, until videos are asked for or the person goes back to pick another song.
- When the Mac's time zone changes the page loads itself again, but never while a window is open, something is typed, playing or uploading, and never on Review (watching, and "Where and when"), which shows the new times by itself. It then happens on leaving.
