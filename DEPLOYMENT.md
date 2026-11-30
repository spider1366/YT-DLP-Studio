# GTA 6 Shorts Studio — Deployment

A single-purpose Flask app: transcript-first Shorts planning, section-only downloads,
one render per clip, one QA pass. No model weights, no GPU, no database.

## Run

- Local dev: `python app.py`
- Container/server: `sh ./start.sh` (gunicorn, 1 worker, threads)
- Docker: `docker build -t gta6-shorts-studio .`
  `docker run --rm -p 8000:8000 --env-file .env -v gta6_data:/data gta6-shorts-studio`

## Runtime dependencies

- `ffmpeg` + `ffprobe` on `PATH` (Docker image installs them)
- `fonts-dejavu-core` for the ASS caption fallback font
- Python packages: Flask, gunicorn, yt-dlp, youtube-transcript-api — 4.6 MB of
  pure-python wheels, no torch/transformers/numpy. Boot-time model downloads: none.
- Optional: `pip install faster-whisper` enables the speech-model fallback for
  sources with no caption track (`asr_fallback` in `/api/clips/plan`, `ASR_MODEL`, default `small`)

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `HOST` / `PORT` | `127.0.0.1` / `5000` | bind address |
| `DEFAULT_SAVE_DIR` | `~/Downloads` | where final MP4s go |
| `APP_TEMP_DIR` | `./.tmp` | per-task working dirs (scratch sections, ASS, stills) |
| `GTA6_SCRATCH_DIR` | `~/.cache/gta6_work` | disk-backed scratch for `clips.md` and ASR audio — never a tmpfs |
| `GTA6_OUTPUT_DIR` | `./gta6_shorts` | default Shorts folder used to mark clips already made |
| `YT_DLP_BIN`, `FFMPEG_BIN`, `FFPROBE_BIN` | `yt-dlp`, `ffmpeg`, `ffprobe` | binary paths |
| `CLIP_MIN_SECONDS`, `CLIP_MAX_SECONDS` | `30`, `55` | clip length window |
| `HOOK_SECONDS`, `REVEAL_SECONDS` | `2`, `6` | hook/reveal heuristics |
| `DOWNLOAD_MAX_HEIGHT`, `DOWNLOAD_PAD_SECONDS`, `DOWNLOAD_RETRIES` | `1440`, `3`, `3` | section download policy |
| `RENDER_WIDTH`, `RENDER_HEIGHT`, `RENDER_FPS`, `RENDER_CRF`, `RENDER_PRESET` | `1080`, `1920`, `60`, `16`, `medium` | render |
| `AUDIO_BITRATE`, `AUDIO_SAMPLE_RATE`, `LOUDNESS_LUFS`, `TRUE_PEAK_DBTP` | `256k`, `48000`, `-14`, `-1` | audio target |
| `GAMEPLAY_WIDTH`, `GAMEPLAY_HEIGHT`, `GAMEPLAY_Y` | `1080`, `1440`, `236` | 3:4 gameplay panel over the blurred background |
| `FACECAM_WIDTH`, `FACECAM_HEIGHT`, `FACECAM_CROP` | `320`, `180`, `iw*0.22:ih*0.22:iw*0.74:ih*0.03` | fixed face-cam inset; crop is `w:h:x:y` of the source frame |
| `CAPTION_Y`, `CAPTION_Y_BURNED`, `CAPTION_FONT` | `1510`, `1470`, `DejaVu Sans` | caption placement |
| `CAPTION_MAX_CHARS`, `CAPTION_WORDS_PER_BURST`, `WORD_HOLD_CAP`, `BURST_GAP_SPLIT` | `21`, `3`, `1.05`, `0.45` | caption timing |
| `GTA6_KEEP_PREVIEWS` | `false` | keep the two QA stills |

## HTTP API

| Route | Purpose |
|---|---|
| `GET /api/tools/check` | ffmpeg / ffprobe / yt-dlp / youtube-transcript-api availability |
| `POST /api/clips/plan` | `{url, max_clips=3, language, asr_fallback}` → `{captions, candidates, clips_md}`; writes `clips.md`; **downloads nothing** |
| `POST /api/clip` | `{url, regions[], save_dir, facecam, burned_in, captions}` → queues steps 3–5 |
| `GET /api/queue` | task list (status, progress, `delivered[]`, `qa`) |
| `GET /api/stream` | SSE: `init` + `task_update` |
| `POST /api/cancel` / `POST /api/remove` | stop a running task / drop a finished one |
| `POST /api/clips/qa` | `{path}` → ffprobe + decode + loudness report |

## Hosting shape

- One replica, one process (the queue, task store and SSE fan-out are in memory).
- Persistent volume for `DEFAULT_SAVE_DIR` and `GTA6_SCRATCH_DIR`.
- Disk-backed scratch with room for 1440p sections; container tmpfs is not enough.
- No scale-to-zero: renders take minutes.
