# GTA 6 Shorts Studio — Deployment Guide

## What changed

- Added env-driven runtime configuration for host, port, save path, cache path, temp path, and binary locations.
- Kept all existing routes, payloads, queue semantics, SSE behavior, AI endpoints, and frontend workflows unchanged.
- Replaced Windows-only process cancellation internals with cross-platform subprocess-group handling.
- Added canonical container deployment files and platform configs for Render, Railway, Koyeb, and Vercel.
- Reduced `requirements.txt` to direct runtime dependencies actually used by this project.

## Why these changes were necessary

- Hosted platforms cannot rely on `C:\Users\...` paths, so save/cache/temp directories must come from environment variables.
- Linux hosts need `ffmpeg`, a portable startup command, and non-Windows process-group handling.
- The in-memory queue and SSE stream require a single app process, so the runtime contract is now explicit.
- Free serverless and scale-to-zero platforms can break long-running downloads, persistent output files, and large AI inference memory usage; platform docs below call out those limits instead of degrading features.

## Build and start commands

- Local Flask dev: `python app.py`
- Local production-like: `sh ./start.sh`
- Docker build: `docker build -t gta6-shorts-studio .`
- Docker run: `docker run --rm -p 8000:8000 --env-file .env -v gta6_data:/data gta6-shorts-studio`

## Environment variables

- `HOST`: bind address. Local default `127.0.0.1`.
- `PORT`: listening port. Local default `5000`.
- `DEFAULT_SAVE_DIR`: persistent output directory shown in UI and used for downloads/clips.
- `APP_CACHE_DIR`: app cache root, including AI transcript cache.
- `APP_TEMP_DIR`: temp working directory for clip assembly.
- `YT_DLP_BIN`: `yt-dlp` executable path.
- `FFMPEG_BIN`: `ffmpeg` executable path.
- `HF_HOME`, `HF_HUB_CACHE`, `TRANSFORMERS_CACHE`: optional model cache overrides.
- `USE_HF_INFERENCE_API`: set to `true` to enable Hugging Face Serverless Inference API fallback (instead of running heavy models locally). Highly recommended for free-tier deployments (512MB RAM) to avoid OOM crashes. Default `false` (runs locally).
- `HF_TOKEN` (or `HF_API_KEY`): optional Hugging Face API token to avoid rate limits when using the Inference API.
- `FFPROBE_BIN`: `ffprobe` executable path (used for cut verification and QA).
- `GTA6_SCRATCH_DIR`: disk-backed scratch for captions, `clips.md`, section downloads, and ASS files. Default `~/.cache/gta6_work`. Never point this at a `tmpfs` `/tmp`.
- `GTA6_OUTPUT_DIR`: default folder for final Shorts (`gta6_shorts`).
- `CLIP_MIN_SECONDS` / `CLIP_MAX_SECONDS` / `HOOK_SECONDS` / `REVEAL_SECONDS`: Step 1 planning limits (30–55s clips, hook ≤2s, reveal ≤6s).
- `DOWNLOAD_MAX_HEIGHT` / `DOWNLOAD_PAD_SECONDS` / `DOWNLOAD_RETRIES`: Step 3 partial-download policy (1440p cap, ~3s padding, bounded retries).
- `RENDER_WIDTH`, `RENDER_HEIGHT`, `RENDER_FPS`, `RENDER_CRF`, `RENDER_PRESET`: Step 4 render (1080×1920/60, CRF 16, `medium`; use `slow` when time allows, `veryfast` only on constrained workers).
- `AUDIO_BITRATE`, `AUDIO_SAMPLE_RATE`, `LOUDNESS_LUFS`, `TRUE_PEAK_DBTP`: audio target (−14 LUFS / −1 dBTP, AAC 256k stereo 48 kHz).
- `GAMEPLAY_WIDTH`, `GAMEPLAY_HEIGHT`, `GAMEPLAY_Y`: centered 3:4 gameplay foreground over the blurred background.
- `FACECAM_WIDTH`, `FACECAM_HEIGHT`, `FACECAM_CROP`: fixed 320×180 PiP with pink border. `FACECAM_CROP` is the `w:h:x:y` region of the source frame; set it per source after checking a still, and only enable the PiP when the source actually has a face-cam.
- `CAPTION_Y`, `CAPTION_Y_BURNED`, `CAPTION_FONT`, `CAPTION_MAX_CHARS`, `CAPTION_WORDS_PER_BURST`, `WORD_HOLD_CAP`, `BURST_GAP_SPLIT`: word-by-word ASS caption geometry/timing.

## GTA 6 Shorts v4 workflow contract

- `GET /api/tools/check` → presence of `ffmpeg`, `ffprobe`, `yt-dlp`, `youtube-transcript-api`.
- `POST /api/clips/plan` `{url, max_clips=3, language}` → captions (`[{start,dur,text}]`), 30–55s candidates, and the `clips.md` text. Downloads nothing; writes `clips.md` into `GTA6_SCRATCH_DIR`.
- Approval is a human gate: nothing is downloaded until the user asks (generate / make it / render / banao or named clip numbers).
- `POST /api/clip` `{url, regions:[{start,end,label,hook}], facecam, burned_in, captions}` → Step 3 section-only download (≤1440p, padded, one ±3s retry, 1080p fallback), Step 4 single render, Step 5 QA, scratch cleanup.
- `POST /api/clips/qa` `{path}` → ffprobe/decode/loudness report for a delivered MP4.

## Platform matrix

- `Railway Free/Trial`: deployable with `railway.json` + `Dockerfile`, but not full-fidelity on free resources because current AI path and persistent output needs exceed practical free-tier RAM/storage guarantees.
- `Render Free`: deployable with `render.yaml`, but not full-fidelity because Free web services spin down and do not support persistent disks.
- `Koyeb Free`: deployable template via `koyeb.yaml`, but not full-fidelity because Free instances have 512MB RAM, 2GB SSD, no volumes, and scale to zero.
- `Vercel`: proxy-only frontend deployment through `vercel.json`; must point `/api/*` to a separate full backend. Vercel alone is not full-fidelity for this app.
- `Docker-compatible hosts`: full-fidelity if they allow one always-on container, persistent mounted storage, and enough RAM for the current AI models.

## Vercel note

- Replace `https://replace-with-full-backend.example.com` in `vercel.json` before deploying.
- This keeps the same browser routes and UI while forwarding API and SSE traffic to the real backend.

## Required runtime shape for full fidelity

- Single replica / single process web service.
- Persistent mounted storage for `DEFAULT_SAVE_DIR`, `APP_CACHE_DIR`, and `APP_TEMP_DIR`.
- `ffmpeg` and `ffprobe` installed in the runtime image, plus `fonts-dejavu-core` so word-by-word ASS captions can render (DejaVu Sans is the fallback font).
- Enough RAM for `torch` + `transformers` pipelines used by `ai_helper.py`. The v4 Shorts path does not use them: it only needs `youtube-transcript-api` (+ `yt-dlp` subtitle fallback) and ffmpeg.
- Scratch (`GTA6_SCRATCH_DIR`) on real disk with room for 1440p sections; do not use container tmpfs.
