"""GTA 6 Shorts Studio — transcript-first Shorts generator (see docs/GTA6_SHORTS_V4.md)."""
import glob
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time

from flask import Flask, Response, jsonify, request, send_from_directory

import ai_helper
from config import create_app_config

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def _subprocess_creation_kwargs():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}


def kill_process_tree(pid):
    """Forcefully terminate a subprocess tree on the current platform."""
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=True)
        else:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
    except Exception as exc:
        print(f"Error killing process {pid}: {exc}")


def clean_filename(name):
    return re.sub(r'[\\/*?:"<>|]', "", name).strip()


def parse_ytdlp_progress(line):
    """Parse `[download]  12.3% of ~45MiB at 3.1MiB/s ETA 00:15`."""
    def find(pattern):
        match = re.search(pattern, line)
        return match.group(1) if match else None
    percent = find(r"(\d+(?:\.\d+)?)%")
    return (float(percent) if percent else None), find(r"at\s+(\S+)"), find(r"ETA\s+(\S+)")


def _probe_duration(path):
    try:
        out = subprocess.run(
            [ai_helper.APP_CONFIG.ffprobe_bin, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=30,
        )
        return float(out.stdout.strip())
    except Exception:
        return 0.0


def _probe_cut_start(path, requested_start):
    """
    Find where the downloaded section ACTUALLY starts so the trim offset is
    measured instead of guessed. yt-dlp records the requested section start in
    the container metadata; falling back to the first video packet PTS.
    """
    if not path or not os.path.exists(path):
        return requested_start, "missing"
    try:
        meta = subprocess.run(
            [ai_helper.APP_CONFIG.ffprobe_bin, "-v", "error", "-show_entries",
             "format_tags=start_time,section_start", "-of", "json", path],
            capture_output=True, text=True, timeout=30,
        )
        tags = json.loads(meta.stdout or "{}").get("format", {}).get("tags", {}) or {}
        for key in ("section_start", "start_time"):
            if tags.get(key) is not None:
                try:
                    return float(tags[key]), f"metadata:{key}"
                except ValueError:
                    pass
    except Exception:
        pass
    try:
        out = subprocess.run(
            [ai_helper.APP_CONFIG.ffprobe_bin, "-v", "error", "-read_intervals",
             f"{requested_start:.3f}%+#1", "-select_streams", "v:0",
             "-show_entries", "packet=pts_time", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=30,
        )
        first = (out.stdout or "").strip().splitlines()[0].strip().strip(",")
        if first:
            return float(first), "packet"
    except Exception:
        pass
    return requested_start, "requested"


def _find_downloaded_file(base_without_ext):
    for ext in (".mkv", ".mp4", ".webm"):
        if os.path.exists(base_without_ext + ext):
            return base_without_ext + ext
    matches = glob.glob(base_without_ext + ".*")
    return matches[0] if matches else None


def create_app(config=None):
    """Build the Flask app plus its worker thread, task store and SSE fan-out."""
    ai_helper.use_config(config or create_app_config())

    app = Flask(__name__)
    task_queue, tasks, listeners = queue.Queue(), {}, []
    active = {"task": None}
    lock = threading.Lock()


    def update_task(task_id, **kwargs):
        if task_id in tasks:
            tasks[task_id].update(kwargs)
            notify("task_update", {k: v for k, v in tasks[task_id].items() if k != "process"})

    def notify(event, data):
        for listener in list(listeners):
            try:
                listener.put({"type": event, "data": data})
            except Exception:
                pass

    def run_clip_export(task):
        """Steps 3-5: section-only download, one render, one QA pass, cleanup."""
        cfg = ai_helper.APP_CONFIG
        task_id, url, save_dir = task["id"], task["url"], task["save_dir"]
        facecam = bool(task.get("facecam"))
        burned_in = bool(task.get("burned_in"))
        captions = task.get("captions") or []
        if not captions:
            # Planning normally supplies these; fetch once here so captions are never lost.
            try:
                captions = ai_helper.fetch_transcript_captions(url) or []
            except Exception as exc:
                print(f"[clip] caption fetch failed, rendering without captions: {exc}")

        update_task(task_id, status="downloading", progress=0.0, speed="N/A", eta="downloading sections...")
        temp_dir = os.path.join(cfg.temp_dir, f"temp_clips_{task_id}")
        os.makedirs(temp_dir, exist_ok=True)
        os.makedirs(save_dir, exist_ok=True)

        regions = [r for r in task["regions"] if r.get("enabled", True)]
        if not regions:
            return False, "No enabled regions"

        def cancelled():
            return tasks.get(task_id, {}).get("status") == "cancelled"

        def run(args, capture=subprocess.STDOUT):
            process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=capture,
                                       text=True, bufsize=1, **_subprocess_creation_kwargs())
            update_task(task_id, process=process)
            return process

        try:
            for index, region in enumerate(regions):
                if cancelled():
                    return False, "Cancelled"
                start, end = float(region["start"]), float(region["end"])
                label = clean_filename(region.get("label") or f"segment_{index + 1}")
                planned = max(0.1, end - start)
                raw_base = os.path.join(temp_dir, f"raw_{index}")

                # ---- Step 3: padded section download, one retry, then 1080p ----
                update_task(task_id, eta=f"section {index + 1}/{len(regions)}...", progress=float(index * 20))
                process = run(ai_helper.build_section_download_command(url, start, end, raw_base))
                for line in process.stdout:
                    percent, speed, eta = parse_ytdlp_progress(line)
                    if percent is not None:
                        update_task(task_id, progress=index * 20 + percent * 0.2,
                                    speed=speed or "N/A", eta=eta or "downloading...")
                process.wait()
                raw_path = _find_downloaded_file(raw_base)
                shifted = False

                if process.returncode != 0 or not raw_path:
                    if cancelled():
                        return False, "Cancelled"
                    print(f"[clip] section download failed, retrying shifted +3s for '{label}'")
                    process = run(ai_helper.build_section_download_command(
                        url, start + 3.0, end + 3.0, raw_base))
                    process.wait()
                    raw_path = _find_downloaded_file(raw_base)
                    if process.returncode == 0 and raw_path:
                        start, end, shifted = start + 3.0, end + 3.0, True
                    else:
                        process = run(ai_helper.build_section_download_command(
                            url, start, end, raw_base, max_height=1080))
                        process.wait()
                        raw_path = _find_downloaded_file(raw_base)
                        if process.returncode != 0 or not raw_path:
                            return False, f"Failed to download section '{label}'"

                # Measure the real padded-cut start; never assume start - pad.
                pad = cfg.download_pad_seconds
                requested = max(0.0, start - pad) + (3.0 if shifted else 0.0)
                actual_duration = _probe_duration(raw_path)
                cut_start, cut_source = _probe_cut_start(raw_path, requested)
                trim_start = max(0.0, start - cut_start)
                duration = planned
                if actual_duration > 0:
                    available = actual_duration - trim_start
                    if available > 0:
                        duration = min(planned, available)
                    else:
                        trim_start, duration = 0.0, min(planned, actual_duration)

                # ---- Step 4: captions then ONE render ----
                update_task(task_id, status="clipping", eta="rendering...",
                            progress=float(20 + index * 25))
                ass_path = None
                if captions:
                    base = cut_start + trim_start
                    window = [c for c in captions if cut_start - 1.0 <= c["start"] < end + pad]
                    ass_path = os.path.join(temp_dir, f"captions_{index}.ass")
                    with open(ass_path, "w", encoding="utf-8") as handle:
                        handle.write(ai_helper.build_ass_captions(
                            [{"start": c["start"] - base, "dur": c.get("dur", 0), "text": c["text"]}
                             for c in window],
                            burned_in=burned_in,
                        ))

                filename = f"gta6_short_{index + 1}_{label}.mp4"
                output_path = os.path.join(save_dir, filename)
                hook = (region.get("hook") or region.get("label") or "").strip()
                hook_file = None
                if hook and not hook.lower().startswith("segment_"):
                    hook_file = ai_helper._write_hook_file(hook[:60], temp_dir)
                process = run(ai_helper.build_render_command(
                    raw_path, output_path, trim_start, duration,
                    facecam=facecam, ass_path=ass_path, hook_file=hook_file,
                ), capture=subprocess.PIPE)
                process.wait()
                if process.returncode != 0:
                    if cancelled():
                        return False, "Cancelled"
                    error = (process.stderr.decode(errors="ignore") if process.stderr else "")[-400:]
                    return False, f"FFmpeg render failed for '{label}': {error}"

                # ---- Step 5: one QA pass + two stills from the final render ----
                update_task(task_id, eta="QA check...", progress=float(45 + index * 25))
                qa = ai_helper.qa_check_mp4(output_path)
                preview_dir = os.path.join(temp_dir, f"previews_{index}")
                qa["previews"] = ai_helper.make_still_previews(
                    output_path, preview_dir,
                    times=(2.0, max(3.0, min(duration - 2.0, duration * 0.75))),
                )
                update_task(task_id, qa=qa)
                if not qa.get("passed"):
                    print(f"[clip] QA warnings for {filename}: {qa.get('checks')}")

                for leftover in (raw_path, ass_path):
                    if leftover and os.path.exists(leftover):
                        os.remove(leftover)
                if not cfg.keep_previews:
                    for preview in glob.glob(os.path.join(preview_dir, "*")):
                        os.remove(preview)
                    os.rmdir(preview_dir)

                delivered = tasks[task_id].get("delivered") or []
                delivered.append({"path": output_path, "filename": filename,
                                  "duration": round(float(qa.get("duration") or duration), 2),
                                  "qa_passed": bool(qa.get("passed"))})
                update_task(task_id, delivered=delivered, progress=float(20 + (index + 1) * 25))
            return True, None
        except Exception as exc:
            return False, str(exc)
        finally:
            for leftover in glob.glob(os.path.join(temp_dir, "*")):
                try:
                    os.remove(leftover)
                except Exception:
                    pass
            try:
                os.rmdir(temp_dir)
            except Exception:
                pass

    def worker():
        while True:
            task = task_queue.get()
            if task is None:
                return
            task_id = task["id"]
            with lock:
                active["task"] = task
            if tasks.get(task_id, {}).get("status") != "cancelled":
                update_task(task_id, status="downloading", progress=0.0)
                ok, error = run_clip_export(task)
                with lock:
                    active["task"] = None
                if ok:
                    update_task(task_id, status="completed", progress=100.0, speed="N/A", eta="00:00")
                elif tasks.get(task_id, {}).get("status") != "cancelled":
                    update_task(task_id, status="failed", error=error or "Unknown error")
            task_queue.task_done()

    threading.Thread(target=worker, daemon=True).start()

    # --- routes -------------------------------------------------------------
    @app.get("/")
    def index():
        with open(os.path.join(STATIC_DIR, "index.html"), encoding="utf-8") as handle:
            html = handle.read()
        cfg = ai_helper.APP_CONFIG
        boot = json.dumps({"defaultSaveDir": cfg.default_save_dir, "scratchDir": cfg.scratch_dir})
        return Response(html.replace('"__APP_BOOT_CONFIG__"', boot, 1), mimetype="text/html")

    @app.get("/<path:path>")
    def static_file(path):
        return send_from_directory(STATIC_DIR, path)

    @app.get("/api/tools/check")
    def tools_check():
        return jsonify(ai_helper.check_tools())

    @app.post("/api/clips/plan")
    def clips_plan():
        """Step 1: captions before video, plan clips, return clips.md. Downloads nothing."""
        data = request.get_json(silent=True) or {}
        url = data.get("url")
        if not url:
            return jsonify({"error": "URL is required"}), 400
        language = data.get("language", "en")
        use_asr = bool(data.get("asr_fallback"))
        try:
            captions = ai_helper.fetch_transcript_captions(url, lang=language)
            if not captions and use_asr:
                captions = ai_helper.transcribe_with_asr(url, language=language)
            if not captions:
                return jsonify({"error": "No subtitles found for this video", "captions": [],
                                "candidates": [], "clips_md": "", "asr_attempted": use_asr})
            max_clips = int(data.get("max_clips") or 3)
            candidates = ai_helper.plan_clip_candidates(captions, max_clips=max_clips)
            made = ai_helper.load_made_clips()
            for index, candidate in enumerate(candidates, 1):
                slug = re.sub(r"[^a-z0-9]+", "_", candidate["title"].lower()).strip("_")[:40]
                candidate["already_made"] = bool(slug) and any(
                    slug in name.lower() or name.lower().startswith(f"gta6_short_{index}_")
                    for name in made
                )
            clips_md = ai_helper.render_clips_markdown(candidates, video_url=url, already_made=made)
            with open(os.path.join(ai_helper.APP_CONFIG.scratch_dir, "clips.md"), "w", encoding="utf-8") as handle:
                handle.write(clips_md)
            return jsonify({"captions": captions, "candidates": candidates, "clips_md": clips_md})
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500

    @app.post("/api/clip")
    def enqueue_clip():
        """Step 3: queue an export for the approved regions."""
        data = request.get_json(silent=True) or {}
        if not data.get("url") or not data.get("regions"):
            return jsonify({"error": "URL and regions are required"}), 400
        task_id = f"clip_{int(time.time() * 1000)}"
        task = {
            "id": task_id, "type": "clip", "title": data.get("title") or "GTA 6 Short",
            "url": data["url"], "regions": data["regions"],
            "save_dir": os.path.abspath(os.path.expanduser(
                data.get("save_dir") or ai_helper.APP_CONFIG.default_save_dir)),
            "facecam": bool(data.get("facecam")), "burned_in": bool(data.get("burned_in")),
            "captions": data.get("captions") or [],
            "status": "pending", "progress": 0.0, "speed": "N/A", "eta": "pending...", "error": None,
        }
        tasks[task_id] = task
        task_queue.put(task)
        notify("task_update", {k: v for k, v in task.items() if k != "process"})
        return jsonify({"success": True, "task_id": task_id})

    @app.post("/api/clips/qa")
    def clips_qa():
        """Step 5: QA an existing MP4."""
        path = (request.get_json(silent=True) or {}).get("path")
        if not path:
            return jsonify({"error": "path is required"}), 400
        return jsonify(ai_helper.qa_check_mp4(path))

    @app.get("/api/queue")
    def get_queue():
        return jsonify([{k: v for k, v in task.items() if k != "process"} for task in tasks.values()])

    @app.post("/api/cancel")
    def cancel_task():
        task_id = (request.get_json(silent=True) or {}).get("task_id")
        if not task_id or task_id not in tasks:
            return jsonify({"error": "Invalid task ID"}), 400
        if tasks[task_id]["status"] in ("completed", "failed", "cancelled"):
            return jsonify({"success": True, "message": "Task already finished"})
        update_task(task_id, status="cancelled", speed="N/A", eta="cancelled")
        with lock:
            current = active["task"]
            if current and current["id"] == task_id and current.get("process"):
                kill_process_tree(current["process"].pid)
        return jsonify({"success": True})

    @app.post("/api/remove")
    def remove_task():
        task_id = (request.get_json(silent=True) or {}).get("task_id")
        if not task_id:
            return jsonify({"error": "Task ID is required"}), 400
        if task_id not in tasks:
            return jsonify({"error": "Task not found"}), 404
        if tasks[task_id]["status"] not in ("completed", "cancelled", "failed"):
            return jsonify({"error": "Cannot remove active task"}), 400
        del tasks[task_id]
        notify("task_update", {"id": task_id, "status": "removed"})
        return jsonify({"success": True})

    @app.get("/api/stream")
    def stream():
        def events():
            channel = queue.Queue()
            listeners.append(channel)
            try:
                yield "data: " + json.dumps({"type": "init", "data": [
                    {k: v for k, v in task.items() if k != "process"} for task in tasks.values()
                ]}) + "\n\n"
                while True:
                    try:
                        yield f"data: {json.dumps(channel.get(timeout=15.0))}\n\n"
                    except queue.Empty:
                        yield 'data: {"type": "ping"}\n\n'
            finally:
                listeners.remove(channel)
        return Response(events(), mimetype="text/event-stream")

    return app


app = create_app()


if __name__ == "__main__":
    app.run(host=ai_helper.APP_CONFIG.host, port=ai_helper.APP_CONFIG.port, debug=False)
