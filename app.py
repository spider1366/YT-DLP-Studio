import os
import sys
import json
import time
import re
import queue
import threading
import subprocess
import glob
import tempfile
import signal
from flask import Flask, request, jsonify, Response, send_from_directory
from config import apply_runtime_environment, create_app_config, ensure_runtime_dirs

app = Flask(__name__)

# Constants
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
APP_CONFIG = create_app_config()
DEFAULT_SAVE_DIR = APP_CONFIG.default_save_dir
apply_runtime_environment(APP_CONFIG)
ensure_runtime_dirs(APP_CONFIG)

# State
task_queue = queue.Queue()
tasks = {}      # task_id -> task_dict
listeners = []  # List of queue.Queue objects for SSE
active_task = None
active_task_lock = threading.Lock()

# Import local AI helper after runtime env is configured
import ai_helper


def _subprocess_creation_kwargs():
    kwargs = {}
    if sys.platform == 'win32':
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    return kwargs


def _run_subprocess(args, **kwargs):
    return subprocess.Popen(args, **kwargs, **_subprocess_creation_kwargs())


def _normalize_save_dir(save_dir):
    return os.path.abspath(os.path.expanduser(save_dir or DEFAULT_SAVE_DIR))


def _clip_temp_dir(task_id):
    return os.path.join(APP_CONFIG.temp_dir, f"temp_clips_{task_id}")


def _render_index_with_config():
    index_path = os.path.join(STATIC_DIR, "index.html")
    with open(index_path, "r", encoding="utf-8") as handle:
        html = handle.read()
    boot_config = json.dumps({"defaultSaveDir": DEFAULT_SAVE_DIR})
    return html.replace('"__APP_BOOT_CONFIG__"', boot_config, 1)

def notify_listeners(event_type, data):
    payload = {"type": event_type, "data": data}
    for listener in listeners:
        try:
            listener.put(payload)
        except Exception:
            pass

def update_task(task_id, **kwargs):
    if task_id in tasks:
        tasks[task_id].update(kwargs)
        # Create a copy without the process object for serialization
        task_copy = {k: v for k, v in tasks[task_id].items() if k != 'process'}
        notify_listeners("task_update", task_copy)

def parse_ytdlp_progress(line):
    # Parses line: [download]  12.3% of ~45.20MiB at  3.12MiB/s ETA 00:15
    # Or: [download]  45.0% of 10.20MiB at 10.00MiB/s ETA 00:01
    percent_match = re.search(r'(\d+(?:\.\d+)?)%', line)
    speed_match = re.search(r'at\s+(\S+)', line)
    eta_match = re.search(r'ETA\s+(\S+)', line)
    
    percent = float(percent_match.group(1)) if percent_match else None
    speed = speed_match.group(1) if speed_match else None
    eta = eta_match.group(1) if eta_match else None
    
    return percent, speed, eta

def kill_process_tree(pid):
    """
    Forcefully terminates a subprocess tree on current platform.
    """
    try:
        if sys.platform == 'win32':
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=True)
        else:
            process_group_id = os.getpgid(pid)
            os.killpg(process_group_id, signal.SIGTERM)
    except Exception as e:
        print(f"Error killing process {pid}: {e}")

def run_download_process(task):
    task_id = task['id']
    url = task['url']
    save_dir = task['save_dir']
    fmt = task['format']
    
    os.makedirs(save_dir, exist_ok=True)
    
    # Base yt-dlp arguments
    # Output template: title.ext
    out_tmpl = os.path.join(save_dir, '%(title)s.%(ext)s')
    
    args = [APP_CONFIG.yt_dlp_bin, "--no-playlist"]
    
    if fmt == 'audio':
        args += ["-f", "ba", "-x", "--audio-format", "mp3"]
    elif fmt == 'best':
        args += ["-f", "bv*+ba/b"] # downloads best video and audio merged
    else:
        args += ["-f", fmt]
        
    args += ["-o", out_tmpl, url]
    
    update_task(task_id, status='downloading', progress=0.0)
    
    try:
        # Spawn yt-dlp on Windows with flags to allow group killing if needed
        # We redirect stderr to stdout so we can capture all messages
        p = _run_subprocess(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1
        )
        
        update_task(task_id, process=p)
        
        title_extracted = False
        
        while True:
            line = p.stdout.readline()
            if not line:
                break
            
            line = line.strip()
            print(f"[yt-dlp LOG] {line}") # Debug logging on console
            
            # Extract title if not already done
            if not title_extracted:
                title_match = re.search(r'\[download\] Destination: (.+)', line)
                if not title_match:
                    title_match = re.search(r'\[info\] (\S+): Downloading webpage', line)
                if title_match:
                    # Try to get cleaner title via --get-title later or just use current match
                    pass
            
            if "[download]" in line:
                pct, spd, eta = parse_ytdlp_progress(line)
                update_args = {}
                if pct is not None:
                    update_args['progress'] = pct
                if spd is not None:
                    update_args['speed'] = spd
                if eta is not None:
                    update_args['eta'] = eta
                if update_args:
                    update_task(task_id, **update_args)
                    
        p.wait()
        
        if p.returncode == 0:
            return True, None
        else:
            if tasks.get(task_id, {}).get('status') == 'cancelled':
                return False, "Cancelled"
            return False, f"yt-dlp exited with code {p.returncode}"
            
    except Exception as e:
        return False, str(e)

def _find_downloaded_file(base_without_ext):
    """Find yt-dlp output for a section download (mkv merged)."""
    for ext in (".mkv", ".mp4", ".webm"):
        p = base_without_ext + ext
        if os.path.exists(p):
            return p
    # Fallback: glob
    matches = glob.glob(base_without_ext + ".*")
    return matches[0] if matches else None


def _probe_duration(path):
    try:
        out = subprocess.run(
            [APP_CONFIG.ffprobe_bin, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=30,
        )
        return float(out.stdout.strip())
    except Exception:
        return 0.0


def _probe_cut_start(path, requested_start):
    """
    Step 3: find the section's ACTUAL cut start so the trim offset is measured,
    not guessed. yt-dlp records the requested section start in the container
    metadata; then ffprobe packets tell us where the first frames really land.
    """
    if not path or not os.path.exists(path):
        return requested_start, "missing"
    # 1) yt-dlp stores the requested section start in container metadata.
    try:
        meta = subprocess.run(
            [APP_CONFIG.ffprobe_bin, "-v", "error", "-show_entries",
             "format_tags=start_time,section_start", "-of", "json", path],
            capture_output=True, text=True, timeout=30,
        )
        tags = json.loads(meta.stdout or "{}").get("format", {}).get("tags", {}) or {}
        for key in ("section_start", "start_time"):
            raw = tags.get(key)
            if raw is not None:
                try:
                    return float(raw), f"metadata:{key}"
                except ValueError:
                    pass
    except Exception:
        pass
    # 2) first video packet PTS after ffprobe's own seek.
    try:
        out = subprocess.run(
            [APP_CONFIG.ffprobe_bin, "-v", "error", "-read_intervals",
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


def run_clip_export(task):
    """
    GTA 6 Shorts v4 Steps 3-5 (script.md):
    3. Download ONLY planned sections (1440p max, padded ~3s, --download-sections,
       --force-keyframes-at-cuts, retry once shifted ±3s, fallback 1080p).
    4. Caption/compose/render once: 1080x1920/60 H.264, blurred bg + 3:4 gameplay
       foreground, pink Vice City badge/progress, optional 320x180 face-cam PiP,
       word-by-word ASS captions, -14 LUFS / -1 dBTP, CRF16, AAC 256k/48kHz.
    5. QA (ffprobe + decode + loudness), cleanup scratch, leave only finals.
    Never downloads the full source or defaults to 4K.
    """
    task_id = task['id']
    url = task['url']
    save_dir = task['save_dir']
    regions = task['regions']  # list of {start, end, label, enabled}
    facecam = bool(task.get('facecam', False))
    burned_in = bool(task.get('burned_in', False))
    captions = task.get('captions') or []  # [{start,dur,text}] from step 1, optional
    if not captions:
        # Step 1 normally supplies these; if the user skipped planning, fetch the
        # transcript here (still no extra video download) so captions are never lost.
        try:
            captions = ai_helper.fetch_transcript_captions(url) or []
        except Exception as exc:
            print(f"[clip] caption fetch failed, rendering without captions: {exc}")
            captions = []

    update_task(task_id, status='downloading', progress=0.0, speed="N/A", eta="downloading sections...")

    # Disk-backed scratch (not /tmp tmpfs) per script
    temp_dir = _clip_temp_dir(task_id)
    os.makedirs(temp_dir, exist_ok=True)
    os.makedirs(save_dir, exist_ok=True)

    enabled_regions = [r for r in regions if r.get('enabled', True)]
    if not enabled_regions:
        return False, "No enabled regions"

    # Video title for filenames
    video_title = clean_filename(task.get('title') or "clip")
    try:
        meta_process = subprocess.run(
            [APP_CONFIG.yt_dlp_bin, "--get-title", url],
            capture_output=True, text=True, check=True, **_subprocess_creation_kwargs()
        )
        if meta_process.stdout.strip():
            video_title = clean_filename(meta_process.stdout.strip())
    except Exception:
        pass

    try:
        for i, r in enumerate(enabled_regions):
            if tasks.get(task_id, {}).get('status') == 'cancelled':
                return False, "Cancelled"
            start = float(r['start'])
            end = float(r['end'])
            label = clean_filename(r.get('label') or f"segment_{i+1}")
            planned_duration = max(0.1, end - start)

            # ---- Step 3: section download (padded) ----
            raw_base = os.path.join(temp_dir, f"raw_{i}")
            dl_cmd = ai_helper.build_section_download_command(url, start, end, raw_base)
            update_task(task_id, status='downloading', progress=float(i * 20), speed="N/A", eta=f"section {i+1}/{len(enabled_regions)}...")
            p_dl = _run_subprocess(dl_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
            update_task(task_id, process=p_dl)
            while True:
                line = p_dl.stdout.readline()
                if not line:
                    break
                line = line.strip()
                if "[download]" in line:
                    pct, spd, eta = parse_ytdlp_progress(line)
                    if pct is not None:
                        update_task(task_id, progress=float(i * 20 + pct * 0.2), speed=spd or "N/A", eta=eta or "downloading...")
            p_dl.wait()
            raw_path = _find_downloaded_file(raw_base)

            # Retry once shifted ±3s on failure (HTTP 403 / section-cut failure), then 1080p fallback
            shifted = False
            if p_dl.returncode != 0 or not raw_path:
                if tasks.get(task_id, {}).get('status') == 'cancelled':
                    return False, "Cancelled"
                shifted_start = max(0.0, start + 3.0)
                shifted_end = end + 3.0
                retry_cmd = ai_helper.build_section_download_command(url, shifted_start, shifted_end, raw_base)
                print(f"[clip] section download failed, retrying shifted +3s for '{label}'")
                p_dl2 = _run_subprocess(retry_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
                update_task(task_id, process=p_dl2)
                p_dl2.wait()
                raw_path = _find_downloaded_file(raw_base)
                if p_dl2.returncode != 0 or not raw_path:
                    # 1080p fallback: same window, lower max height
                    fallback_cmd = ai_helper.build_section_download_command(url, start, end, raw_base, max_height=1080)
                    p_dl3 = _run_subprocess(fallback_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
                    update_task(task_id, process=p_dl3)
                    p_dl3.wait()
                    raw_path = _find_downloaded_file(raw_base)
                    if p_dl3.returncode != 0 or not raw_path:
                        return False, f"Failed to download section '{label}' (exit code {p_dl3.returncode})"
                else:
                    start, end = shifted_start, shifted_end
                    shifted = True

            # Record the ACTUAL padded-cut start and derive the trim offset from it
            # (never assume the download began exactly at start - pad).
            pad = APP_CONFIG.download_pad_seconds
            # A shifted retry re-downloaded a DIFFERENT window; recompute the audio
            # offset against that new download (never reuse the old assumption).
            requested_dl_start = max(0.0, start - pad) + (3.0 if shifted else 0.0)
            actual_duration = _probe_duration(raw_path)
            actual_cut_start, cut_source = _probe_cut_start(raw_path, requested_dl_start)
            trim_start = max(0.0, start - actual_cut_start)
            if cut_source != "requested":
                print(f"[clip] '{label}' actual cut start {actual_cut_start:.3f}s "
                      f"(source={cut_source}) -> trim offset {trim_start:.3f}s")
            duration = planned_duration
            if actual_duration > 0:
                # Never render past the material we actually downloaded.
                available = max(0.0, actual_duration - trim_start)
                if available > 0:
                    duration = min(planned_duration, available)
                else:
                    trim_start = 0.0
                    duration = min(planned_duration, actual_duration)

            # ---- Step 4: captions + single render ----
            update_task(task_id, status='clipping', progress=float(20 + i * 25), speed="N/A", eta="rendering...")

            # ASS captions for this clip's window (word-by-word, 2-3 words/burst)
            ass_path = None
            if captions:
                clip_caps = [c for c in captions
                             if actual_cut_start - 1.0 <= c["start"] < end + pad]
                # Rebase onto the rendered timeline using the measured cut start + trim.
                base = actual_cut_start + trim_start
                rebased = [{"start": max(0.0, c["start"] - base), "dur": c.get("dur", 0),
                            "text": c["text"]} for c in clip_caps]
                ass_content = ai_helper.build_ass_captions(rebased, burned_in=burned_in)
                ass_path = os.path.join(temp_dir, f"captions_{i}.ass")
                with open(ass_path, "w", encoding="utf-8") as fh:
                    fh.write(ass_content)

            output_filename = f"gta6_short_{i+1}_{label}.mp4"
            output_path = os.path.join(save_dir, output_filename)
            # One truthful, per-clip hook line in the video header (never repeated verbatim)
            hook_text = (r.get('hook') or '').strip()
            if not hook_text:
                title_line = (r.get('label') or '').strip()
                hook_text = '' if title_line.lower().startswith('segment_') else title_line
            render_cmd = ai_helper.build_render_command(
                raw_path, output_path, trim_start, duration,
                facecam=facecam, ass_path=ass_path, hook_text=hook_text[:60],
            )
            p_ff = _run_subprocess(render_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            update_task(task_id, process=p_ff)
            p_ff.wait()
            if p_ff.returncode != 0:
                if tasks.get(task_id, {}).get('status') == 'cancelled':
                    return False, "Cancelled"
                err = (p_ff.stderr.decode(errors="ignore") if p_ff.stderr else "")[-500:]
                return False, f"FFmpeg render failed for '{label}': {err}"

            # ---- Step 5: one QA pass ----
            update_task(task_id, status='clipping', progress=float(45 + i * 25), speed="N/A", eta="QA check...")
            qa = ai_helper.qa_check_mp4(output_path)
            # Two still previews from the FINAL render: early hook/reveal + later action.
            # These are what the operator inspects for framing, caption accuracy and
            # subtitle collisions (never a second full-length preview render).
            preview_dir = os.path.join(temp_dir, f"previews_{i}")
            times = (2.0, max(3.0, min(duration - 2.0, duration * 0.75)))
            previews = ai_helper.make_still_previews(output_path, preview_dir, times=times)
            qa["previews"] = previews
            update_task(task_id, qa=qa)
            if not qa.get("passed"):
                print(f"[clip] QA warnings for {output_filename}: {qa.get('checks')}")

            # Cleanup per-clip intermediates; leave only final MP4s in the output folder
            for leftover in (raw_path, ass_path):
                try:
                    if leftover and os.path.exists(leftover):
                        os.remove(leftover)
                except Exception:
                    pass
            if not APP_CONFIG.keep_previews:
                try:
                    for f in glob.glob(os.path.join(preview_dir, "*")):
                        os.remove(f)
                    os.rmdir(preview_dir)
                except Exception:
                    pass

            # Report the delivered file so the UI can list filename + duration.
            try:
                delivered = (tasks.get(task_id, {}).get('delivered') or [])
                delivered.append({
                    "path": output_path,
                    "filename": output_filename,
                    "duration": round(float(qa.get("duration") or duration), 2),
                    "qa_passed": bool(qa.get("passed")),
                })
                update_task(task_id, delivered=delivered)
            except Exception:
                pass
            update_task(task_id, progress=float(20 + (i + 1) * 25))

        # Final cleanup of task scratch dir
        try:
            for f in glob.glob(os.path.join(temp_dir, "*")):
                try:
                    os.remove(f)
                except Exception:
                    pass
            os.rmdir(temp_dir)
        except Exception:
            pass
        return True, None

    except Exception as e:
        try:
            for f in glob.glob(os.path.join(temp_dir, "*")):
                try:
                    os.remove(f)
                except Exception:
                    pass
        except Exception:
            pass
        return False, str(e)

def cleanup_temp_files(full_path, temp_dir):
    try:
        if os.path.exists(full_path):
            os.remove(full_path)
    except Exception:
        pass
    try:
        # Clean up any residual .part files
        for f in glob.glob(os.path.join(temp_dir, "*")):
            os.remove(f)
        os.rmdir(temp_dir)
    except Exception:
        pass

def clean_filename(name):
    # Removes illegal characters for filenames
    return re.sub(r'[\\/*?:"<>|]', "", name).strip()

def queue_worker():
    global active_task
    while True:
        task = task_queue.get()
        if task is None:
            break
            
        task_id = task['id']
        
        with active_task_lock:
            active_task = task
            
        if tasks.get(task_id, {}).get('status') == 'cancelled':
            task_queue.task_done()
            with active_task_lock:
                active_task = None
            continue
            
        update_task(task_id, status='downloading', progress=0.0)
        
        success = False
        err_msg = None
        
        if task['type'] == 'download':
            success, err_msg = run_download_process(task)
        elif task['type'] == 'clip':
            success, err_msg = run_clip_export(task)
            
        with active_task_lock:
            active_task = None
            
        if success:
            update_task(task_id, status='completed', progress=100.0, speed="N/A", eta="00:00")
        else:
            current_status = tasks.get(task_id, {}).get('status')
            if current_status != 'cancelled':
                update_task(task_id, status='failed', error=err_msg or "Unknown error")
                
        # Clean up any partial files if task was cancelled or failed
        if not success:
            cleanup_partial_downloads(task)
            
        task_queue.task_done()

def cleanup_partial_downloads(task):
    save_dir = task['save_dir']
    # Scan save_dir for .part or .ytdl files that match title
    try:
        for f in os.listdir(save_dir):
            if f.endswith('.part') or f.endswith('.ytdl'):
                # We can remove it
                os.remove(os.path.join(save_dir, f))
    except Exception:
        pass

# Start Background Worker
threading.Thread(target=queue_worker, daemon=True).start()

# Flask Routes
@app.route('/')
def index():
    return Response(_render_index_with_config(), mimetype="text/html")

@app.route('/<path:path>')
def serve_static(path):
    return send_from_directory(STATIC_DIR, path)

def format_upload_date(date_str):
    # ponytail: stdlib datetime replaces manual 12-month array slice lookup
    if not date_str or len(date_str) != 8:
        return date_str
    try:
        from datetime import datetime
        return datetime.strptime(date_str, "%Y%m%d").strftime("%b %d, %Y")
    except ValueError:
        return date_str

@app.route('/api/info', methods=['POST'])
def get_info():
    data = request.json
    url = data.get('url')
    if not url:
        return jsonify({"error": "URL is required"}), 400
        
    try:
        # Extract metadata
        import yt_dlp
        ydl_opts = {
            'quiet': True,
            'no_warnings': True,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            
        # Parse formats
        formats = []
        seen_resolutions = set()
        
        # Gather video resolutions
        for f in info.get('formats', []):
            if f.get('vcodec') != 'none' and f.get('acodec') == 'none':
                res = f.get('resolution') or f"{f.get('height')}p"
                if res not in seen_resolutions and f.get('height'):
                    seen_resolutions.add(res)
                    formats.append({
                        'id': f['format_id'],
                        'resolution': res,
                        'ext': f.get('ext'),
                        'fps': f.get('fps'),
                        'note': f.get('format_note') or ''
                    })
                    
        # Add basic formats
        formats.sort(key=lambda x: int(re.sub(r'\D', '', x['resolution']) or 0), reverse=True)
        
        # Check if it has subtitles
        subtitles_available = False
        if info.get('subtitles') or info.get('automatic_captions'):
            subtitles_available = True
            
        # Try to get filesize
        filesize = info.get('filesize') or info.get('filesize_approx')
        filesize_str = "N/A"
        if filesize:
            gb = filesize / (1024 * 1024 * 1024)
            if gb >= 1.0:
                filesize_str = f"{gb:.2f} GB"
            else:
                filesize_str = f"{filesize / (1024 * 1024):.2f} MB"
                
        # Get formats codecs
        vcodec = info.get('vcodec') or 'N/A'
        acodec = info.get('acodec') or 'N/A'
        
        result = {
            'title': info.get('title'),
            'duration': info.get('duration'),
            'thumbnail': info.get('thumbnail'),
            'formats': formats,
            'subtitles_available': subtitles_available,
            'default_save_dir': DEFAULT_SAVE_DIR,
            'uploader': info.get('uploader') or info.get('channel') or 'N/A',
            'upload_date': format_upload_date(info.get('upload_date')),
            'resolution': f"{info.get('height')}p" if info.get('height') else "N/A",
            'filesize': filesize_str,
            'vcodec': vcodec,
            'acodec': acodec,
            'fps': info.get('fps') or 'N/A'
        }
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/enqueue', methods=['POST'])
def enqueue_download():
    data = request.json
    url = data.get('url')
    save_dir = _normalize_save_dir(data.get('save_dir'))
    fmt = data.get('format') or 'best'
    title = data.get('title') or "YouTube Video"
    
    if not url:
        return jsonify({"error": "URL is required"}), 400
        
    task_id = f"dl_{int(time.time() * 1000)}"
    task = {
        'id': task_id,
        'title': title,
        'url': url,
        'type': 'download',
        'format': fmt,
        'save_dir': save_dir,
        'status': 'pending',
        'progress': 0.0,
        'speed': 'N/A',
        'eta': 'pending...',
        'error': None,
        'process': None
    }
    
    tasks[task_id] = task
    task_queue.put(task)
    
    # Notify initial task creation
    task_copy = {k: v for k, v in task.items() if k != 'process'}
    notify_listeners("task_update", task_copy)
    
    return jsonify({"success": True, "task_id": task_id})

@app.route('/api/clip', methods=['POST'])
def enqueue_clip():
    data = request.json or {}
    url = data.get('url')
    save_dir = _normalize_save_dir(data.get('save_dir'))
    regions = data.get('regions') # list of {start, end, label, enabled}
    title = data.get('title') or "YouTube Clip"
    # v4: face-cam PiP only when source has one; burned-in subtitle offset; captions from step 1
    facecam = bool(data.get('facecam', False))
    burned_in = bool(data.get('burned_in', False))
    captions = data.get('captions') or []

    if not url or not regions:
        return jsonify({"error": "URL and regions are required"}), 400

    task_id = f"clip_{int(time.time() * 1000)}"
    task = {
        'id': task_id,
        'title': title,
        'url': url,
        'type': 'clip',
        'regions': regions,
        'save_dir': save_dir,
        'facecam': facecam,
        'burned_in': burned_in,
        'captions': captions,
        'status': 'pending',
        'progress': 0.0,
        'speed': 'N/A',
        'eta': 'pending...',
        'error': None,
        'process': None
    }
    
    tasks[task_id] = task
    task_queue.put(task)
    
    task_copy = {k: v for k, v in task.items() if k != 'process'}
    notify_listeners("task_update", task_copy)
    
    return jsonify({"success": True, "task_id": task_id})

@app.route('/api/cancel', methods=['POST'])
def cancel_task():
    data = request.json
    task_id = data.get('task_id')
    
    if not task_id or task_id not in tasks:
        return jsonify({"error": "Invalid task ID"}), 400
        
    task = tasks[task_id]
    
    if task['status'] in ['completed', 'failed', 'cancelled']:
        return jsonify({"success": True, "message": "Task already finished"})
        
    update_task(task_id, status='cancelled', speed="N/A", eta="cancelled")
    
    # Check if task is actively running and kill its process
    with active_task_lock:
        if active_task and active_task['id'] == task_id:
            p = active_task.get('process')
            if p:
                print(f"Cancelling active process for task {task_id} (PID: {p.pid})")
                kill_process_tree(p.pid)
                
    return jsonify({"success": True})

@app.route('/api/queue', methods=['GET'])
def get_queue():
    # Return all tasks, removing 'process' handle
    task_list = []
    for t_id, task in tasks.items():
        t_copy = {k: v for k, v in task.items() if k != 'process'}
        task_list.append(t_copy)
    return jsonify(task_list)

@app.route('/api/ai/analyze', methods=['POST'])
def ai_analyze():
    data = request.json
    url = data.get('url')
    if not url:
        return jsonify({"error": "URL is required"}), 400
        
    try:
        result = ai_helper.analyze_video(url)
        # Convert embedding arrays to none for frontend transmission to save bandwidth
        if "chunks" in result:
            for c in result["chunks"]:
                if "embedding" in c:
                    del c["embedding"]
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/ai/search', methods=['POST'])
def ai_search():
    data = request.json
    url = data.get('url')
    query = data.get('query')
    if not url or not query:
        return jsonify({"error": "URL and Query are required"}), 400

    try:
        results = ai_helper.query_transcript(url, query)
        return jsonify(results)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# --- GTA 6 Shorts v4: transcript-first planning (Step 1-2) ---
@app.route('/api/tools/check', methods=['GET'])
def tools_check():
    """Step 1: check ffmpeg/ffprobe/yt-dlp/youtube-transcript-api availability."""
    return jsonify(ai_helper.check_tools())


@app.route('/api/clips/plan', methods=['POST'])
def clips_plan():
    """
    Step 1: fetch captions BEFORE video, plan 30-55s candidates, return clips.md.
    Downloads nothing — no full video, no sections. This list is the deliverable
    for user approval; rendering starts only on explicit command (Step 2).
    Body: {url, max_clips=3, language='en'}
    """
    data = request.json or {}
    url = data.get('url')
    if not url:
        return jsonify({"error": "URL is required"}), 400
    max_clips = int(data.get('max_clips', 3) or 3)
    language = data.get('language', 'en')
    # Speech-model fallback is opt-in (it is slower and needs manual word checks).
    use_asr = bool(data.get('asr_fallback', False))
    try:
        captions = ai_helper.fetch_transcript_captions(url, lang=language)
        if not captions and use_asr:
            captions = ai_helper.transcribe_with_asr(url, language=language)
        if not captions:
            return jsonify({"error": "No subtitles found for this video", "captions": [],
                            "candidates": [], "clips_md": "",
                            "asr_attempted": use_asr}), 200
        candidates = ai_helper.plan_clip_candidates(captions, max_clips=max_clips)
        # Mark clips already made so the same moments are not proposed twice.
        already_made = [name.lower() for name in ai_helper.load_made_clips()]
        for index, candidate in enumerate(candidates, 1):
            slug = re.sub(r"[^a-z0-9]+", "_", candidate["title"].lower()).strip("_")[:40]
            candidate["already_made"] = bool(slug) and any(
                slug in name or name.startswith(f"gta6_short_{index}_") for name in already_made
            )
        clips_md = ai_helper.render_clips_markdown(candidates, video_url=url, already_made=already_made)
        # Persist clips.md to scratch for the user (deliverable)
        try:
            os.makedirs(APP_CONFIG.scratch_dir, exist_ok=True)
            with open(os.path.join(APP_CONFIG.scratch_dir, "clips.md"), "w", encoding="utf-8") as fh:
                fh.write(clips_md)
        except Exception:
            pass
        return jsonify({"captions": captions, "candidates": candidates, "clips_md": clips_md})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/clips/qa', methods=['POST'])
def clips_qa():
    """Step 5: QA a final MP4 (ffprobe + decode + loudness). Body: {path}"""
    data = request.json or {}
    path = data.get('path')
    if not path:
        return jsonify({"error": "path is required"}), 400
    try:
        return jsonify(ai_helper.qa_check_mp4(path))
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# SSE Streaming Setup
def sse_stream():
    q = queue.Queue()
    listeners.append(q)
    try:
        # Send initial full state
        initial_tasks = []
        for t_id, task in tasks.items():
            t_copy = {k: v for k, v in task.items() if k != 'process'}
            initial_tasks.append(t_copy)
        yield f"data: {json.dumps({'type': 'init', 'data': initial_tasks})}\n\n"
        
        while True:
            try:
                msg = q.get(timeout=15.0)
                yield f"data: {json.dumps(msg)}\n\n"
            except queue.Empty:
                yield "data: {\"type\": \"ping\"}\n\n"
    finally:
        listeners.remove(q)

@app.route('/api/stream')
def get_stream():
    return Response(sse_stream(), mimetype="text/event-stream")

@app.route('/api/remove', methods=['POST'])
def remove_task():
    data = request.json
    task_id = data.get('task_id')
    if not task_id:
        return jsonify({"error": "Task ID is required"}), 400
    if task_id in tasks:
        if tasks[task_id]['status'] in ['completed', 'cancelled', 'failed']:
            del tasks[task_id]
            # Notify listeners of removal
            notify_listeners("task_update", {"id": task_id, "status": "removed"})
            return jsonify({"success": True})
        else:
            return jsonify({"error": "Cannot remove active task"}), 400
    return jsonify({"error": "Task not found"}), 404

if __name__ == '__main__':
    # Make sure static directory exists
    os.makedirs(STATIC_DIR, exist_ok=True)
    # Start flask server
    app.run(host=APP_CONFIG.host, port=APP_CONFIG.port, debug=False)
