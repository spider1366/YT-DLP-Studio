# GTA 6 Shorts Generator — Simple, Original Workflow (v4)

Use this guide when the user provides a video URL and asks for Shorts. Analyse the transcript and list the clip candidates first; generate only when the user asks. Default to three clips unless they request a different number. Follow the user's requested language and audience; do not assume a region.

## Keep it original and simple

- Choose moments from the real source video. Preserve the creator's original gameplay, speech, meaning, and personality; do not invent scenes, quotes, claims, or voiceovers.
- Make each hook specific to its clip. Avoid repeating the same generic hook or pacing across all clips.
- Keep the Vice City signature style—pink badge/progress bar, large gameplay, and a fixed face-cam inset when the source has one—without adding unnecessary effects.
- Prefer the shortest reliable route: transcript first, partial downloads only, one final render per clip, one bounded download retry, and one QA pass.
- Do not download the full source, default to 4K, or make extra full-length preview renders.

## Five-step workflow

### 1. Get captions and plan the clips

- Check that `ffmpeg`, `ffprobe`, `yt-dlp`, and `youtube-transcript-api` are available. Use existing tools; install only what is missing.
- Fetch the source transcript **before video**. Download nothing in this step — no full video, no sections. Save captions as `[{start, dur, text}]` in scratch.
- Pick self-contained **30–55 second** moments with a hook in the first 2 seconds and a visual reveal within 6 seconds. End on the payoff. Vary the subjects.
- Start and end on transcript-segment boundaries; verify the first and last spoken words.
- Use a disk-backed scratch folder: `~/.cache/gta6_work` (not `/tmp` if it is `tmpfs`).

**Clip list:** write every viable candidate to `clips.md` — time in–out, length, title, moment, rating, notes.

- Title: one per clip, short, specific, truthful, in the requested language. No repeats, no clickbait the clip can't back up.
- This list is the deliverable. It goes to the user for approval; the video is only downloaded after they ask.

- Rate each one out of five:
  - `★★★★★` hook in 2s + reveal in 6s + clean end, best of the set
  - `★★★★` strong, one element missing
  - `★★★` works, with a caveat
  - `★★` niche, talk-heavy, or weak visuals
  - `★` filler
- Note profanity level, music (copyright risk), talk-only, and whether visuals were checked.
- Mark clips already made so they are not repeated. Never propose two clips that compete with each other.
- Keep this list out of this file. Do not pad it to hit a number.

**Caption handling:** preserve the spoken wording and source language. For Devanagari Hindi captions, normalize to NFC. When Roman Hinglish captions are required, transliterate deterministically with a small reviewed override list; retain English words that were spoken in English. Distribute word timing by syllable count within each segment, cap a word hold at 1.05 seconds, and split bursts at gaps over 0.45 seconds. If no transcript exists, use a small-or-better speech model only as a fallback and manually check uncertain words.

### 2. Wait for the command

- Do not download, cut, or render until the user asks.
- "Looks good", a question about the list, or silence is not a command.
- Start step 3 only on: generate / make it / render / banao — or named clip numbers.

### 3. Download only the planned sections

Use 1440p or lower; it is sufficient for the vertical crop and keeps transfers and renders manageable. Pad each planned clip by about 3 seconds on both ends.

```bash
export PATH="$HOME/.local/share/ffmpeg-downloader/ffmpeg/bin:$PATH"
SCRATCH="$HOME/.cache/gta6_work"
mkdir -p "$SCRATCH" ./gta6_shorts

yt-dlp --retries 3 --fragment-retries 3 \
  -f 'bv*[height<=1440][vcodec^=vp9]+ba[ext=m4a]/bv*[height<=1440]+ba/b' \
  --download-sections "*${DL_START}-${DL_END}" \
  --force-keyframes-at-cuts --no-part --merge-output-format mkv \
  -o "$SCRATCH/raw_${i}.%(ext)s" "$URL"
```

Check the cut's duration and streams with `ffprobe`. If it fails, retry once with the requested window shifted by about ±3 seconds; do not repeat the same failed command unchanged. Fall back to 1080p if needed. Record the actual cut start and calculate the trim offset—do not guess it.

### 4. Caption, compose, and render once

**Video look**

- Vertical output: **1080×1920 at 60 fps**, H.264 High profile.
- Use a softly blurred source background and a centered **3:4 gameplay foreground** (normally 1080×1440, around `y=236`). Preview a source frame before choosing the crop so the main action stays in frame.
- If the source contains a face-cam, use a fixed **320×180** picture-in-picture in the upper-right of the gameplay panel, with a thin pink border and a small inset. Keep the size and position constant throughout the clip and across the set. Preserve its aspect ratio and avoid enlarging a low-resolution crop. Do not create a face-cam when none exists.
- Retain the pink Vice City badge and progress bar. Use a one-line, truthful hook that fits within the header; match its language to the source or the user's request.

**Captions**

- Use word-by-word ASS captions, usually 2–3 words per burst. Manually wrap plain text at 21 characters before adding color tags.
- Place captions near `y=1510`; move toward `y≈1470` if the source has burned-in subtitles. Inspect for collisions and keep text clear of Shorts UI.
- Use DejaVu Sans if the preferred font is unavailable.

**Render rules**

- Make still previews at two points per clip (early hook/reveal and later action); do not render a second full preview video.
- Use one video `-filter_complex` and put all audio processing in a simple `-af` chain—never put audio filters in `-filter_complex`.
- Measure the trimmed audio once and target about **−14 LUFS**, true peak at or below **−1 dBTP**.
- Render the final clip once with `-ss` plus `-t` (not `-to`). Use H.264 `yuv420p`, CRF 16, AAC 256 kb/s stereo at 48 kHz, and `+faststart`. Use `medium`; use `slow` when the time budget allows. Use `veryfast` only on constrained workers.

```bash
ffmpeg -y -ss "$TRIM_START" -t "$DURATION" -i "$SCRATCH/raw_${i}.mkv" \
  -filter_complex "$VIDEO_GRAPH" -map '[vout]' -map 0:a \
  -af "volume=${GAIN}dB,alimiter=limit=0.891:level=false" \
  -c:v libx264 -crf 16 -preset medium -pix_fmt yuv420p \
  -c:a aac -b:a 256k -ar 48000 -ac 2 -movflags +faststart -shortest \
  "./gta6_shorts/gta6_short_${i}.mp4"
```

### 5. Check, clean up, and deliver

For each final MP4, do one quick QA pass:

1. `ffprobe`: confirm duration, H.264 1080×1920/60 fps, AAC stereo, and non-zero size.
2. Full decode with `ffmpeg -v error -i file.mp4 -f null -`; no errors should appear.
3. Check loudness is about −14 LUFS.
4. Visually inspect the two preview frames for framing, originality, face-cam consistency, caption accuracy, and subtitle collisions.

After all clips pass, remove scratch and intermediate files; leave only final MP4s in the output folder. Deliver filenames and durations. If requested, also provide a title, pinned comment, and five relevant hashtags in the requested language.

## Common fixes

- **HTTP 403 / section-cut failure:** shift the window ±3 seconds once, then fall back to 1080p.
- **OOM or `moov atom not found`:** keep audio filters in `-af`, use 1440p or lower, and keep scratch off `tmpfs`.
- **Hindi ASR errors:** prefer the caption track; manually check uncertain words.
- **Wrong duration or clipped phrase:** recheck the actual padded-cut start and transcript boundary; use `-ss` + `-t`.
- **Face-cam hides gameplay:** adjust the crop/position in the still preview, then render the final clip once.

---

## How YT-DLP-Studio implements this workflow

| Script step | App surface |
|---|---|
| 0. Tools check | `GET /api/tools/check` (the header shows `ffmpeg / ffprobe / yt-dlp / youtube-transcript-api`) |
| 1. Captions before video | `POST /api/clips/plan` → transcript via `youtube-transcript-api` (yt-dlp subtitle fallback), captions cached in `GTA6_SCRATCH_DIR`; **nothing is downloaded**. If there is no caption track the UI offers the opt-in speech-model fallback (`asr_fallback`, `ASR_MODEL=small`) and the words are flagged for manual checking. |
| 1. Clip list | `clips.md` written to `GTA6_SCRATCH_DIR` and shown in the app's **clips.md** card; also returned as `clips_md` |
| 2. Wait for the command | **Export approved clips** stays locked until “I approve these clips” is ticked; approving never starts a render |
| 3. Partial download | `POST /api/clip` → `yt-dlp --download-sections` with `bv*[height<=1440]`, ±3s padding, `--force-keyframes-at-cuts`, one ±3s retry, 1080p fallback |
| 4. Render once | One `ffmpeg` pass: blurred bg + 1080×1440 gameplay at y=236, pink badge/progress, optional 320×180 face-cam PiP, word-by-word ASS captions (`y=1510`, `y≈1470` for burned-in), `-ss`/`-t`, CRF 16, AAC 256k/48k stereo, `+faststart`, −14 LUFS / −1 dBTP |
| 5. QA and deliver | `qa_check_mp4` (ffprobe + full decode + loudness) and two still previews from the final render; the queue lists filename, duration and QA verdict; scratch is cleaned |

Environment knobs for every constant above are listed in `DEPLOYMENT.md` and `.env.example`.

## App scope

The studio is intentionally narrow: **Shorts only**. It plans from the transcript,
renders the approved sections and reports QA. There is no full-video downloader,
no zero-shot/embedding "AI cuts" endpoint and no model weights to download — the
only optional model is the opt-in speech fallback (`faster-whisper`) for sources
with no caption track.
