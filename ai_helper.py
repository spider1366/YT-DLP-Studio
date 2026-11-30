import os
import re
import json
import glob
import tempfile
import gc
import urllib.request
import urllib.error
from config import apply_runtime_environment, create_app_config, ensure_runtime_dirs

# Global caching for models
_embeddings_tokenizer = None
_embeddings_model = None
_classifier = None
_summarizer = None

APP_CONFIG = create_app_config()
apply_runtime_environment(APP_CONFIG)
ensure_runtime_dirs(APP_CONFIG)
CACHE_DIR = APP_CONFIG.cache_dir


def call_hf_api(url, payload, token=None, retries=5, delay=5):
    import time
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=90) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                err_body = e.read().decode("utf-8")
                err_data = json.loads(err_body)
                if "estimated_time" in err_data or "currently loading" in err_data.get("error", ""):
                    wait_time = min(float(err_data.get("estimated_time", 20.0)), 20.0)
                    print(f"[HF API] Model loading. Waiting {wait_time}s (attempt {attempt + 1}/{retries})...")
                    time.sleep(wait_time)
                    continue
                if e.code == 429:
                    print(f"[HF API] Rate limited. Waiting {delay}s...")
                    time.sleep(delay)
                    continue
            except Exception:
                pass
            if attempt == retries - 1:
                raise e
            time.sleep(delay)
        except urllib.error.URLError as e:
            if attempt == retries - 1:
                raise RuntimeError(
                    "Failed to connect to Hugging Face Serverless API. Please verify your internet connection or check if the domain is blocked."
                ) from e
            time.sleep(delay)
        except Exception as e:
            if attempt == retries - 1:
                raise e
            time.sleep(delay)
    raise Exception("API call failed after max retries")


def get_embeddings_model():
    global _embeddings_tokenizer, _embeddings_model
    if _embeddings_model is None:
        from transformers import AutoTokenizer, AutoModel
        model_name = "sentence-transformers/all-MiniLM-L6-v2"
        _embeddings_tokenizer = AutoTokenizer.from_pretrained(model_name)
        _embeddings_model = AutoModel.from_pretrained(model_name)
    return _embeddings_tokenizer, _embeddings_model

def get_classifier():
    global _classifier
    if _classifier is None:
        from transformers import pipeline
        model_name = "facebook/bart-large-mnli"
        _classifier = pipeline("zero-shot-classification", model=model_name, device=-1)
    return _classifier

def get_summarizer():
    global _summarizer
    if _summarizer is None:
        from transformers import pipeline
        model_name = "facebook/bart-large-cnn"
        _summarizer = pipeline("summarization", model=model_name, device=-1)
    return _summarizer

def unload_models():
    global _embeddings_tokenizer, _embeddings_model, _classifier, _summarizer
    if _embeddings_model is not None or _classifier is not None or _summarizer is not None:
        _embeddings_tokenizer = None
        _embeddings_model = None
        _classifier = None
        _summarizer = None
        try:
            gc.collect()
        except Exception:
            pass

def time_to_seconds(t_str):
    t_str = t_str.replace(',', '.')
    parts = t_str.split(':')
    if len(parts) == 3:
        h, m, s = parts
        return float(h) * 3600 + float(m) * 60 + float(s)
    elif len(parts) == 2:
        m, s = parts
        return float(m) * 60 + float(s)
    else:
        return float(parts[0])

def clean_text_for_comparison(text):
    text = text.lower()
    text = re.sub(r'[^\w\s]', '', text)
    return " ".join(text.split())

def deduplicate_entries(entries):
    if not entries:
        return []
    
    cleaned = []
    for entry in entries:
        text = entry['text'].strip()
        if not text:
            continue
            
        if not cleaned:
            cleaned.append(entry)
            continue
            
        prev = cleaned[-1]
        prev_text = prev['text'].strip()
        
        norm_text = clean_text_for_comparison(text)
        norm_prev = clean_text_for_comparison(prev_text)
        
        if norm_text.startswith(norm_prev):
            prev['text'] = text
            prev['end'] = entry['end']
        elif norm_prev.startswith(norm_text):
            prev['end'] = max(prev['end'], entry['end'])
        else:
            cleaned.append(entry)
            
    return cleaned

def parse_subtitles(file_path):
    """
    Parses VTT or SRT files into timestamped caption blocks.
    Returns: [{'start': float, 'end': float, 'text': str}]
    """
    with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
        lines = f.readlines()
    
    entries = []
    current_start = None
    current_end = None
    current_text = []
    
    time_pattern = re.compile(r'(\d{1,2}:\d{2}:\d{2}[\.,]\d{3}|\d{2}:\d{2}[\.,]\d{3})\s+-->\s+(\d{1,2}:\d{2}:\d{2}[\.,]\d{3}|\d{2}:\d{2}[\.,]\d{3})')
    
    for line in lines:
        line = line.strip()
        match = time_pattern.search(line)
        if match:
            if current_start is not None and current_text:
                full_text = " ".join(current_text).strip()
                full_text = re.sub(r'<[^>]+>', '', full_text)
                if full_text:
                    entries.append({
                        'start': current_start,
                        'end': current_end,
                        'text': full_text
                    })
            current_start = time_to_seconds(match.group(1))
            current_end = time_to_seconds(match.group(2))
            current_text = []
        elif line:
            if line.isdigit() and len(current_text) == 0:
                continue
            if line == "WEBVTT" or line.startswith("Kind:") or line.startswith("Language:"):
                continue
            current_text.append(line)
            
    if current_start is not None and current_text:
        full_text = " ".join(current_text).strip()
        full_text = re.sub(r'<[^>]+>', '', full_text)
        if full_text:
            entries.append({
                'start': current_start,
                'end': current_end,
                'text': full_text
            })
            
    return deduplicate_entries(entries)

def download_subtitles(video_url):
    """
    Downloads manual/auto subtitles for a video and returns parsed entries.
    """
    import yt_dlp
    
    # We will download in a temporary directory
    temp_dir = tempfile.mkdtemp(dir=APP_CONFIG.temp_dir)
    out_tmpl = os.path.join(temp_dir, 'subtitle')
    
    ydl_opts = {
        'writesubtitles': True,
        'writeautomaticsub': True,
        'subtitleslangs': ['en', 'en-.*', 'en-US', 'en-GB', 'en-CA'],
        'skip_download': True,
        'outtmpl': out_tmpl,
        'quiet': True,
        'no_warnings': True,
    }
    
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([video_url])
            
        # Search for subtitles files in the temp directory
        subtitle_files = glob.glob(out_tmpl + ".*")
        if not subtitle_files:
            return []
            
        # Select the best subtitle file (prefer manual over auto, srt/vtt)
        subtitle_files.sort(key=lambda x: (not x.endswith('.vtt'), x))
        sub_file = subtitle_files[0]
        entries = parse_subtitles(sub_file)
        
        # Clean up files
        for f in subtitle_files:
            try:
                os.remove(f)
            except Exception:
                pass
        try:
            os.rmdir(temp_dir)
        except Exception:
            pass
            
        return entries
    except Exception as e:
        print(f"Error downloading subtitles: {e}")
        return []

def extract_video_id(url):
    # ponytail: clean regex match with md5 fallback for non-standard URLs
    match = re.search(r'(?:v=|\/embed\/|\/101\/|\/v\/|youtu\.be\/|\/shorts\/)([a-zA-Z0-9_-]{11})', url)
    if match:
        return match.group(1)
    import hashlib
    return hashlib.md5(url.encode('utf-8')).hexdigest()

def chunk_transcript(entries, chunk_duration=60):
    chunks = []
    current_chunk = []
    chunk_start = None
    
    for entry in entries:
        if chunk_start is None:
            chunk_start = entry['start']
            
        current_chunk.append(entry)
        
        if entry['end'] - chunk_start >= chunk_duration:
            text = " ".join([e['text'] for e in current_chunk]).strip()
            chunks.append({
                'start': chunk_start,
                'end': entry['end'],
                'text': text
            })
            current_chunk = []
            chunk_start = None
            
    if current_chunk:
        text = " ".join([e['text'] for e in current_chunk]).strip()
        chunks.append({
            'start': chunk_start,
            'end': current_chunk[-1]['end'],
            'text': text
        })
        
    return chunks

def get_embedding(text, tokenizer=None, model=None):
    if APP_CONFIG.use_hf_inference_api:
        url = "https://api-inference.huggingface.co/pipeline/feature-extraction/sentence-transformers/all-MiniLM-L6-v2"
        res = call_hf_api(url, {"inputs": text}, APP_CONFIG.hf_token)
        if isinstance(res, list):
            if len(res) > 0 and isinstance(res[0], list):
                return res[0]
            return res
        raise ValueError(f"Unexpected response format from HF API: {res}")
    
    import torch
    inputs = tokenizer(text, padding=True, truncation=True, return_tensors="pt")
    with torch.no_grad():
        outputs = model(**inputs)
    attention_mask = inputs['attention_mask']
    token_embeddings = outputs[0]
    input_mask_expanded = attention_mask.unsqueeze(-1).expand(token_embeddings.size()).float()
    sum_embeddings = torch.sum(token_embeddings * input_mask_expanded, 1)
    sum_mask = torch.clamp(input_mask_expanded.sum(1), min=1e-9)
    embedding = sum_embeddings / sum_mask
    embedding = torch.nn.functional.normalize(embedding, p=2, dim=1)
    return embedding[0].tolist()

def analyze_video(video_url):
    """
    Downloads subtitles, chunks them, generates embeddings, scores importance,
    groups important segments into sections, and caches the result.
    """
    video_id = extract_video_id(video_url)
    cache_file = os.path.join(CACHE_DIR, f"{video_id}.json")
    
    if os.path.exists(cache_file):
        try:
            with open(cache_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
            
    # Step 1: Download subtitles
    entries = download_subtitles(video_url)
    if not entries:
        return {"chunks": [], "sections": [], "error": "No subtitles found for this video"}
        
    # Step 2: Create chunks of ~60 seconds
    chunks = chunk_transcript(entries, chunk_duration=60)
    
    # Step 3: Load models and analyze chunks
    if APP_CONFIG.use_hf_inference_api:
        tok, model = None, None
        classifier = None
        summarizer = None
    else:
        tok, model = get_embeddings_model()
        classifier = get_classifier()
        summarizer = get_summarizer()
    
    # Generate embeddings and scores for each chunk
    candidate_labels = ["highlight insight", "filler chat", "tutorial process"]
    
    important_chunks = []
    for i, chunk in enumerate(chunks):
        # Generate embedding
        chunk['embedding'] = get_embedding(chunk['text'], tok, model)
        
        # Run classifier
        try:
            if APP_CONFIG.use_hf_inference_api:
                url = "https://api-inference.huggingface.co/models/facebook/bart-large-mnli"
                res = call_hf_api(url, {"inputs": chunk['text'], "parameters": {"candidate_labels": candidate_labels}}, APP_CONFIG.hf_token)
            else:
                res = classifier(chunk['text'], candidate_labels=candidate_labels)
            scores = dict(zip(res['labels'], res['scores']))
            importance = scores.get("highlight insight", 0) + scores.get("tutorial process", 0)
        except Exception as e:
            print(f"Classifier error: {e}")
            importance = 0.5
            
        chunk['importance'] = importance
        chunk['id'] = i
        
        # High importance threshold
        if importance >= 0.4:
            important_chunks.append(chunk)
            
    # Fallback: if no chunks exceed the threshold, select the top-scoring chunks with highest importance
    if not important_chunks and chunks:
        sorted_chunks = sorted(chunks, key=lambda x: x['importance'], reverse=True)
        fallback_count = max(1, min(3, len(chunks) // 5))
        for c in sorted_chunks[:fallback_count]:
            important_chunks.append(c)
        important_chunks.sort(key=lambda x: x['id'])
            
    # Step 4: Create sections by merging adjacent important chunks
    sections = []
    if important_chunks:
        current_section_chunks = [important_chunks[0]]
        
        for c in important_chunks[1:]:
            last_c = current_section_chunks[-1]
            # Merge if adjacent (gap of at most 1 chunk in indices)
            if c['id'] - last_c['id'] <= 2 and (c['end'] - current_section_chunks[0]['start'] <= 300):
                current_section_chunks.append(c)
            else:
                # Close section
                sec_text = " ".join([ch['text'] for ch in current_section_chunks]).strip()
                sec_start = current_section_chunks[0]['start']
                sec_end = current_section_chunks[-1]['end']
                
                # Summarize section
                try:
                    if APP_CONFIG.use_hf_inference_api:
                        url = "https://api-inference.huggingface.co/models/facebook/bart-large-cnn"
                        res = call_hf_api(url, {"inputs": sec_text, "parameters": {"max_length": 60, "min_length": 20, "do_sample": False}}, APP_CONFIG.hf_token)
                        summary = res[0]['summary_text']
                    else:
                        summary = summarizer(sec_text, max_length=60, min_length=20, do_sample=False)[0]['summary_text']
                except Exception as e:
                    print(f"Summarizer error: {e}")
                    summary = sec_text[:100] + "..."
                    
                sections.append({
                    'start': sec_start,
                    'end': sec_end,
                    'label': summary
                })
                current_section_chunks = [c]
                
        # Handle last section
        if current_section_chunks:
            sec_text = " ".join([ch['text'] for ch in current_section_chunks]).strip()
            sec_start = current_section_chunks[0]['start']
            sec_end = current_section_chunks[-1]['end']
            try:
                if APP_CONFIG.use_hf_inference_api:
                    url = "https://api-inference.huggingface.co/models/facebook/bart-large-cnn"
                    res = call_hf_api(url, {"inputs": sec_text, "parameters": {"max_length": 60, "min_length": 20, "do_sample": False}}, APP_CONFIG.hf_token)
                    summary = res[0]['summary_text']
                else:
                    summary = summarizer(sec_text, max_length=60, min_length=20, do_sample=False)[0]['summary_text']
            except Exception as e:
                print(f"Summarizer error: {e}")
                summary = sec_text[:100] + "..."
            sections.append({
                'start': sec_start,
                'end': sec_end,
                'label': summary
            })
            
    # Unload models to free memory on the host machine
    unload_models()
    
    result = {
        "video_url": video_url,
        "video_id": video_id,
        "chunks": chunks,
        "sections": sections
    }
    
    # Save cache
    try:
        with open(cache_file, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
        
    return result

def query_transcript(video_url, query_text):
    """
    Computes embedding for query, and ranks chunks by cosine similarity.
    Returns ranked list of chunks.
    """
    video_id = extract_video_id(video_url)
    cache_file = os.path.join(CACHE_DIR, f"{video_id}.json")
    
    if not os.path.exists(cache_file):
        # Trigger full analysis if cache doesn't exist
        data = analyze_video(video_url)
    else:
        with open(cache_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
            
    chunks = data.get("chunks", [])
    if not chunks:
        return []
        
    tok, model = None, None
    if not APP_CONFIG.use_hf_inference_api:
        tok, model = get_embeddings_model()
    query_emb = get_embedding(query_text, tok, model)
    unload_models()
    
    results = []
    for chunk in chunks:
        emb = chunk.get("embedding")
        if not emb:
            continue
        # Cosine similarity is dot product of normalized vectors
        sim = sum(q * e for q, e in zip(query_emb, emb))
        results.append({
            'start': chunk['start'],
            'end': chunk['end'],
            'text': chunk['text'],
            'similarity': sim
        })
        
    # Sort by similarity descending
    results.sort(key=lambda x: x['similarity'], reverse=True)
    return results


# ============================================================================
# GTA 6 Shorts Generator v4 — transcript-first workflow (script.md)
# Step 1: captions before video, plan 30-55s clips, clips.md deliverable.
# Step 4: word-by-word ASS captions, vertical 1080x1920/60 render graph.
# Step 5: ffprobe + decode + loudness QA.
# Existing heavy-model helpers above are kept for backward compatibility;
# the v4 path below is the preferred route (no full download, no 4K).
# ============================================================================

import unicodedata
import subprocess as _subprocess
import shutil as _shutil

# Small reviewed override list for deterministic Roman Hinglish transliteration.
# English words spoken in English are retained as-is.
HINGLISH_OVERRIDES = {
    "yeh": "yeh", "woh": "woh", "kya": "kya", "hai": "hai",
    "nahi": "nahi", "bahut": "bahut", "accha": "accha",
}

STAR_RATINGS = {5: "★★★★★", 4: "★★★★", 3: "★★★", 2: "★★", 1: "★"}


def check_tools():
    """Step 1: verify ffmpeg/ffprobe/yt-dlp/youtube-transcript-api availability."""
    tools = {}
    for name, binary in (("ffmpeg", APP_CONFIG.ffmpeg_bin), ("ffprobe", APP_CONFIG.ffprobe_bin), ("yt-dlp", APP_CONFIG.yt_dlp_bin)):
        tools[name] = _shutil.which(binary) is not None or _shutil.which(name) is not None
    try:
        import youtube_transcript_api  # noqa: F401
        tools["youtube-transcript-api"] = True
    except Exception:
        tools["youtube-transcript-api"] = False
    return tools


def normalize_caption_text(text):
    """Preserve spoken wording/language; NFC-normalize Devanagari Hindi."""
    if not text:
        return ""
    # NFC for Devanagari (and generally safe for all scripts)
    return unicodedata.normalize("NFC", text).strip()


def transliterate_hinglish(text):
    """Deterministic Roman Hinglish: apply reviewed overrides, keep English words."""
    if not text:
        return ""
    words = text.split()
    out = []
    for w in words:
        key = w.lower().strip(".,!?;:\"'()")
        out.append(HINGLISH_OVERRIDES.get(key, w))
    return " ".join(out)


def fetch_transcript_captions(video_url, lang="en"):
    """
    Step 1: fetch captions BEFORE video. Returns [{start, dur, text}].
    Prefers youtube-transcript-api; falls back to yt-dlp subtitle download.
    Downloads nothing else — no full video, no sections.
    """
    video_id = extract_video_id(video_url)
    # Try youtube-transcript-api first (lightweight, no video download)
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        # Newer API returns list of dicts with start/duration/text
        try:
            api = YouTubeTranscriptApi()
            fetched = api.fetch(video_id, languages=[lang, "en"])
            raw = fetched.to_raw_data() if hasattr(fetched, "to_raw_data") else list(fetched)
        except TypeError:
            raw = YouTubeTranscriptApi.get_transcript(video_id, languages=[lang, "en"])
        captions = []
        for item in raw:
            start = float(item.get("start", 0.0))
            dur = float(item.get("duration", item.get("dur", 0.0)))
            text = normalize_caption_text(item.get("text", ""))
            if text:
                captions.append({"start": start, "dur": dur, "text": text})
        if captions:
            return captions
    except Exception as e:
        print(f"[transcript] youtube-transcript-api fallback: {e}")
    # Fallback: yt-dlp subtitles (existing helper) -> convert to {start,dur,text}
    entries = download_subtitles(video_url)
    captions = []
    for e in entries:
        start = float(e.get("start", 0.0))
        end = float(e.get("end", start))
        captions.append({"start": start, "dur": max(0.0, end - start), "text": normalize_caption_text(e.get("text", ""))})
    return [c for c in captions if c["text"]]


def transcribe_with_asr(video_url, language=None, max_seconds=None):
    """
    Fallback ONLY when no caption track exists: transcribe a small section with
    a small-or-better speech model, then have the words checked by hand. This
    is deliberately opt-in (needs faster-whisper/torch) and is never the default
    path, because caption tracks are more accurate and free.
    Returns [{start, dur, text}] or [] if the model is unavailable.
    """
    try:
        from faster_whisper import WhisperModel
    except Exception as exc:
        print(f"[asr] faster-whisper unavailable, cannot transcribe: {exc}")
        return []
    model_name = os.environ.get("ASR_MODEL", "small")
    scratch = tempfile.mkdtemp(dir=APP_CONFIG.scratch_dir, prefix="asr_")
    audio_path = os.path.join(scratch, "audio.m4a")
    try:
        start = 0.0
        end = float(max_seconds) if max_seconds else 1800.0
        cmd = [
            APP_CONFIG.yt_dlp_bin, "--no-part", "-f", "ba/b",
            "--download-sections", f"*{start:.3f}-{end:.3f}",
            "-x", "--audio-format", "m4a", "-o", os.path.join(scratch, "audio.%(ext)s"),
            video_url,
        ]
        _subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if not os.path.exists(audio_path):
            candidates = glob.glob(os.path.join(scratch, "audio.*"))
            if not candidates:
                return []
            audio_path = candidates[0]
        model = WhisperModel(model_name, device="cpu", compute_type="int8")
        segments, _info = model.transcribe(audio_path, language=language, vad_filter=True)
        captions = []
        for segment in segments:
            text = normalize_caption_text(segment.text)
            if text:
                captions.append({"start": float(segment.start),
                                 "dur": max(0.0, float(segment.end) - float(segment.start)),
                                 "text": text})
        return captions
    except Exception as exc:
        print(f"[asr] transcription failed: {exc}")
        return []
    finally:
        for path in glob.glob(os.path.join(scratch, "*")):
            try:
                os.remove(path)
            except Exception:
                pass
        try:
            os.rmdir(scratch)
        except Exception:
            pass


def _syllable_count(word):
    """Rough syllable estimate for word-timing distribution (vowel groups)."""
    w = re.sub(r"[^a-zA-Z]", "", word.lower())
    if not w:
        return 1
    groups = re.findall(r"[aeiouy]+", w)
    return max(1, len(groups))


def distribute_word_timing(segment, word_hold_cap=None, burst_gap_split=None):
    """
    Distribute word timing by syllable count within a segment.
    Cap a word hold at 1.05s; split bursts at gaps over 0.45s.
    Returns list of {word, start, end}.
    """
    word_hold_cap = word_hold_cap if word_hold_cap is not None else APP_CONFIG.word_hold_cap
    burst_gap_split = burst_gap_split if burst_gap_split is not None else APP_CONFIG.burst_gap_split
    start = float(segment.get("start", 0.0))
    dur = float(segment.get("dur", segment.get("duration", 0.0)))
    if dur <= 0:
        dur = 1.0
    words = segment.get("text", "").split()
    if not words:
        return []
    weights = [_syllable_count(w) for w in words]
    total = sum(weights) or len(words)
    timed = []
    cursor = start
    for w, wt in zip(words, weights):
        hold = min(dur * (wt / total), word_hold_cap)
        # If gap to next segment exceeds split threshold, caller splits bursts;
        # here we just cap holds so long pauses don't stretch words.
        timed.append({"word": w, "start": round(cursor, 3), "end": round(cursor + hold, 3)})
        cursor += hold
    return timed


def split_bursts(timed_words, max_words=3, gap_split=0.45):
    """Group timed words into 2-3 word bursts; split at gaps > 0.45s."""
    bursts = []
    current = []
    prev_end = None
    for tw in timed_words:
        if prev_end is not None and (tw["start"] - prev_end) > gap_split:
            if current:
                bursts.append(current)
            current = []
        current.append(tw)
        if len(current) >= max_words:
            bursts.append(current)
            current = []
        prev_end = tw["end"]
    if current:
        bursts.append(current)
    return bursts


def wrap_plain_text(text, max_chars=21):
    """Manually wrap plain text at 21 chars before adding ASS color tags."""
    max_chars = max_chars or APP_CONFIG.caption_max_chars
    words = text.split()
    lines, cur = [], ""
    for w in words:
        if not cur:
            cur = w
        elif len(cur) + 1 + len(w) <= max_chars:
            cur += " " + w
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return "\\N".join(lines) if lines else text


def _ass_time(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def build_ass_captions(captions, caption_y=None, burned_in=False, offset=0.0):
    """
    Word-by-word ASS captions, usually 2-3 words per burst.
    Caption top edge lands near y=1510 (y≈1470 if the source has burned-in
    subtitles). `offset` shifts every timestamp into the rendered clip timeline.
    Returns ASS file content (str); DejaVu Sans is the font fallback.
    """
    caption_y = caption_y if caption_y is not None else (APP_CONFIG.caption_y_burned if burned_in else APP_CONFIG.caption_y)
    W, H = APP_CONFIG.render_width, APP_CONFIG.render_height
    # ASS Alignment=2 is bottom-center and MarginV is measured from the BOTTOM,
    # while caption_y is a top-down pixel position -> convert so y=1510 lands at 1510.
    margin_v = max(0, int(H - caption_y))
    font = APP_CONFIG.caption_font or "DejaVu Sans"
    fontsize = 64
    header = (
        f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\n"
        "WrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: ViceCity,{font},{fontsize},&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,"
        f"-1,0,0,0,100,100,0,0,1,4,2,2,48,48,{margin_v},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    # Word bursts, then de-overlap so only one caption is on screen at a time.
    planned = []
    for seg in captions:
        start = float(seg.get("start", 0.0)) + float(offset or 0.0)
        dur = float(seg.get("dur", seg.get("duration", 0.0)) or 0.0)
        text = seg.get("text", "")
        if not text:
            continue
        if start + max(dur, 0.0) <= 0:
            continue  # wholly before this clip's first frame
        if start < 0:
            # Trim the part that fell before the clip start, keep the spoken tail.
            dur = max(0.2, dur + start)
            start = 0.0
        timed = distribute_word_timing({"start": start, "dur": dur, "text": text})
        bursts = split_bursts(timed, max_words=APP_CONFIG.caption_words_per_burst, gap_split=APP_CONFIG.burst_gap_split)
        for burst in bursts:
            if not burst:
                continue
            b_start = burst[0]["start"]
            b_end = burst[-1]["end"]
            planned.append([b_start, b_end, burst])
    events = []
    planned.sort(key=lambda item: (item[0], item[1]))
    for idx, (b_start, b_end, burst) in enumerate(planned):
        # Never let two captions overlap: cap the end at the next burst's start.
        if idx + 1 < len(planned):
            b_end = min(b_end, max(b_start + 0.15, planned[idx + 1][0]))
        if b_end <= b_start:
            b_end = b_start + 0.15
        # Highlight the last word in the pink Vice City accent, wrap at 21 chars
        # BEFORE adding color tags.
        if len(burst) > 1:
            head = wrap_plain_text(" ".join(b["word"] for b in burst[:-1]))
            last = burst[-1]["word"]
            text = f"{head} {{\\c&H00B5C6FF&}}{last}{{\\c&H00FFFFFF&}}"
        else:
            text = f"{{\\c&H00B5C6FF&}}{wrap_plain_text(burst[0]['word'])}{{\\c&H00FFFFFF&}}"
        events.append(f"Dialogue: 0,{_ass_time(b_start)},{_ass_time(b_end)},ViceCity,,0,0,0,,{text}")
    return header + "\n".join(events) + "\n"


_SENTENCE_END = re.compile(r"[.!?]\s*$")
# Rough spoken-words-per-second used only for hook/reveal density heuristics.
_SPEAKING_WPS = 2.6
_PAYOFF_HINTS = (
    "and that is", "that's how", "that is how", "so yeah", "there you go",
    "unbelievable", "insane", "crazy", "no way", "look at that", "watch this",
)


def _segment_end(captions, index):
    seg = captions[index]
    return float(seg["start"]) + float(seg.get("dur", seg.get("duration", 0)) or 0.0)


def _pick_window(captions, start_index, min_dur, max_dur):
    """
    Extend from a transcript-segment start to a natural END on a later segment
    boundary: prefer a sentence-final line inside 30-55s, otherwise the closest
    segment boundary inside the window. Returns (start, end, end_index) or None.
    """
    n = len(captions)
    start = float(captions[start_index]["start"])
    best = None
    for j in range(start_index, n):
        length = _segment_end(captions, j) - start
        if length < min_dur:
            continue
        if length > max_dur:
            break
        score = abs(length - (min_dur + max_dur) / 2.0)
        if _SENTENCE_END.search(captions[j]["text"].strip()):
            score -= 12.0  # a spoken sentence that closes is a clean cut
        if any(h in captions[j]["text"].lower() for h in _PAYOFF_HINTS):
            score -= 6.0   # ends on the payoff
        if best is None or score < best[0]:
            best = (score, length, j)
    if best is None:
        return None
    _, length, j = best
    return start, start + length, j


def _clip_title(captions, start_index, end_index, existing_titles):
    """Short, specific, truthful title from the clip's own words; never repeated."""
    first = captions[start_index]["text"].strip()
    base = re.split(r"[.!?|]", first)[0].strip()
    # Drop filler openers so the title is about the moment, not the mumble.
    filler = ("okay so", "ok so", "okay", "alright so", "alright", "so", "and", "uh", "um", "yeah")
    words = base.split()
    while words and words[0].lower().strip(",") in filler:
        words.pop(0)
    base = " ".join(words).strip(" ,")
    if not base:
        base = f"Clip at {float(captions[start_index]['start']):.0f}s"
    # Never cut a word in half.
    if len(base) > 58:
        base = base[:58].rsplit(" ", 1)[0].rstrip(",;:-")
    title = base[:1].upper() + base[1:]
    # Disambiguate against titles already proposed with this clip's own details.
    if title.lower() in existing_titles:
        tail = captions[end_index]["text"].strip().rstrip(".!?")
        suffix = " ".join(tail.split()[-3:])
        if suffix and suffix.lower() not in base.lower():
            title = f"{base[:40]} — {suffix}"[:60]
        else:
            title = f"{base[:48]} ({int(float(captions[start_index]['start']))}s)"
        title = title[:1].upper() + title[1:]
    return title[:80]


def plan_clip_candidates(captions, max_clips=3, min_dur=None, max_dur=None):
    """
    Step 1: pick self-contained 30-55s moments.

    Windows start and end on transcript-segment boundaries, prefer a spoken
    sentence that closes (hook in the first ~2s, reveal inside ~6s), and never
    repeat a subject/title. Returns the clips.md rows; nothing is downloaded.
    """
    min_dur = min_dur if min_dur is not None else APP_CONFIG.clip_min_seconds
    max_dur = max_dur if max_dur is not None else APP_CONFIG.clip_max_seconds
    if not captions or max_clips <= 0:
        return []

    n = len(captions)
    hook_seconds = float(APP_CONFIG.hook_seconds)
    reveal_seconds = float(APP_CONFIG.reveal_seconds)
    scored = []
    for i in range(n):
        window = _pick_window(captions, i, min_dur, max_dur)
        if not window:
            continue
        start, end, j = window
        length = end - start
        # Hook density: words spoken inside the first hook_seconds of the clip.
        hook_words = sum(
            len(captions[k]["text"].split())
            for k in range(i, j + 1)
            if float(captions[k]["start"]) < start + hook_seconds
        )
        reveal_words = sum(
            len(captions[k]["text"].split())
            for k in range(i, j + 1)
            if start + hook_seconds <= float(captions[k]["start"]) < start + reveal_seconds
        )
        ends_clean = bool(_SENTENCE_END.search(captions[j]["text"].strip()))
        score = 0.0
        # Thresholds scale with the assumed speaking rate so they hold for
        # slow narration and fast commentary alike.
        min_hook = max(2, int(_SPEAKING_WPS * hook_seconds * 0.5))
        min_reveal = max(2, int(_SPEAKING_WPS * max(reveal_seconds - hook_seconds, 1.0) * 0.35))
        score += 2.0 if hook_words >= min_hook * 2 else 1.0 if hook_words >= min_hook else -1.0
        score += 1.0 if reveal_words >= min_reveal else 0.0
        score += 1.5 if ends_clean else 0.0
        score += 0.5 if min_dur + 5 <= length <= max_dur - 3 else 0.0
        scored.append({"start": start, "end": end, "length": length, "index": (i, j),
                       "score": score, "hook_words": hook_words, "ends_clean": ends_clean})

    if not scored:
        return []

    # Best-first selection: no overlapping/competing windows, no repeated subject.
    scored.sort(key=lambda c: (-c["score"], c["start"]))
    chosen = []
    titles = set()
    for candidate in scored:
        if len(chosen) >= max_clips:
            break
        if any(not (candidate["end"] <= other["start"] or candidate["start"] >= other["end"])
               for other, _, _, _ in chosen):
            continue
        i, j = candidate["index"]
        title = _clip_title(captions, i, j, titles)
        subject = " ".join(title.lower().split()[:4])
        if subject in titles:
            continue
        titles.add(title.lower())
        titles.add(subject)
        chosen.append((candidate, i, j, title))

    chosen.sort(key=lambda item: item[0]["start"])

    results = []
    for candidate, i, j, title in chosen:
        start, end, length = candidate["start"], candidate["end"], candidate["length"]
        hook_words = candidate["hook_words"]
        if candidate["score"] >= 5.0:
            rating = 5
        elif candidate["score"] >= 3.5:
            rating = 4
        elif candidate["score"] >= 2.0:
            rating = 3
        elif hook_words >= 2:
            rating = 2
        else:
            rating = 1
        moment = " ".join(c["text"] for c in captions[i:j + 1])[:160]
        lower = moment.lower()
        profanity_words = ("damn", "hell", "shit", "fuck", "bitch")
        notes = (
            f"profanity: {'present — check' if any(w in lower for w in profanity_words) else 'low'}; "
            f"music: unknown (check copyright); "
            f"talk-only: {'possible' if hook_words < 3 else 'no'}; "
            f"visuals: not checked (transcript-only)"
        )
        results.append({
            "start": round(start, 2), "end": round(end, 2), "length": round(length, 2),
            "title": title, "moment": moment, "rating": rating,
            "rating_stars": STAR_RATINGS.get(rating, "★"), "notes": notes,
            "hook_words": hook_words, "ends_clean": candidate["ends_clean"],
            "already_made": False,
        })
    return results


def render_clips_markdown(candidates, video_url="", already_made=None):
    """Render clips.md — the step-1 deliverable for user approval."""
    already_made = already_made or []
    lines = ["# Clip candidates (transcript-first, no video downloaded yet)", ""]
    if video_url:
        lines += [f"Source: {video_url}", ""]
    lines += ["| # | In–Out | Length | Title | Moment | Rating | Notes | Made |", "|---|---|---|---|---|---|---|---|"]
    for idx, c in enumerate(candidates, 1):
        made = "yes" if (c.get("already_made") or c.get("start") in already_made) else ""
        lines.append(
            f"| {idx} | {c['start']:.1f}–{c['end']:.1f}s | {c['length']:.1f}s | {c['title']} | "
            f"{c['moment'][:80]} | {c['rating_stars']} | {c['notes']} | {made} |"
        )
    lines += ["", "Approve with: generate / make it / render / banao — or name clip numbers. Silence is not approval."]
    return "\n".join(lines) + "\n"


def load_made_clips(output_dir=None):
    """Step 1: list clips already made so they are not proposed again."""
    output_dir = output_dir or APP_CONFIG.shorts_output_dir
    made = []
    try:
        for path in sorted(glob.glob(os.path.join(output_dir, "*.mp4"))):
            made.append(os.path.basename(path))
    except Exception:
        pass
    return made


def build_video_filter(facecam=False, burned_in=False, duration=30, hook_text=""):
    """
    Step 4 video look: 1080x1920/60, softly blurred source bg + centered 3:4
    gameplay foreground (1080x1440 @ y=236), pink Vice City badge + progress,
    optional fixed 320x180 face-cam PiP upper-right with a thin pink border.
    Returns ONE -filter_complex video graph (never contains audio filters).
    """
    W, H = APP_CONFIG.render_width, APP_CONFIG.render_height
    GW, GH, GY = APP_CONFIG.gameplay_width, APP_CONFIG.gameplay_height, APP_CONFIG.gameplay_y
    FW, FH = APP_CONFIG.facecam_width, APP_CONFIG.facecam_height
    dur = max(float(duration or 0), 0.1)

    # Blurred background (same source), sharp 3:4 foreground centered on the
    # gameplay panel. Both are scaled/cropped from input 0 so the look is fixed.
    split = "split=3[bg_src][fg_src][fc_src]" if facecam else "split=2[bg_src][fg_src]"
    graph = (
        f"[0:v]fps={APP_CONFIG.render_fps},{split};"
        f"[bg_src]scale={W}:{H}:force_original_aspect_ratio=increase,"
        f"crop={W}:{H},boxblur=20:2,eq=brightness=-0.12[bg];"
        f"[fg_src]scale={GW}:{GH}:force_original_aspect_ratio=increase,"
        f"crop={GW}:{GH},setsar=1[fg];"
        f"[bg][fg]overlay=(W-w)/2:{GY}[base]"
    )
    base = "base"
    if facecam:
        # Fixed PiP upper-right *of the gameplay panel*. The source face-cam is
        # cropped from the top-right region of the source frame (FACECAM_CROP),
        # aspect preserved, never upscaled, with a thin pink border.
        graph += (
            f";[fc_src]crop={APP_CONFIG.facecam_crop},"
            f"scale={FW}:{FH}:force_original_aspect_ratio=decrease,"
            f"pad={FW}:{FH}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,"
            f"drawbox=x=0:y=0:w=iw:h=3:color=0xFF6EC7:thickness=fill,"
            f"drawbox=x=0:y=ih-3:w=iw:h=3:color=0xFF6EC7:thickness=fill,"
            f"drawbox=x=0:y=0:w=3:h=ih:color=0xFF6EC7:thickness=fill,"
            f"drawbox=x=iw-3:y=0:w=3:h=ih:color=0xFF6EC7:thickness=fill[face];"
            f"[base][face]overlay=W-w-24:{GY + 24}[withface]"
        )
        base = "withface"

    # Progress bar: grey track first, pink fill scaled by t within this clip.
    graph += (
        f";[{base}]drawbox=x=0:y={GY + GH}:w=iw:h=6:color=0x333333:thickness=fill,"
        f"drawbox=x=0:y={GY + GH}:w=iw*t/{dur:.3f}:h=6:"
        f"color=0xFF6EC7:thickness=fill[vbadge]"
    )
    if hook_text:
        # One truthful hook line inside the header, clear of the Shorts UI.
        safe = _escape_drawtext(hook_text)
        graph += (
            f";[vbadge]drawtext=text='{safe}':fontsize=44:fontcolor=white:"
            f"borderw=3:bordercolor=0x1A0310:x=(w-text_w)/2:y={max(GY - 96, 24)}:"
            f"box=1:boxcolor=0xFF6EC7@0.85:boxborderw=12[vhook]"
        )
        base = "vhook"
    else:
        base = "vbadge"

    graph += (
        f";[{base}]drawtext=text='VICE CITY':fontsize=40:fontcolor=0xFF6EC7:"
        f"borderw=2:bordercolor=black:x=40:y=40[vout]"
    )
    return graph


def _escape_drawtext(text):
    """Escape user text for drawtext (quotes, colons, commas, %)."""
    safe = str(text or "")
    for ch in ("\\", "'", ":", ",", "%", "[", "]"):
        safe = safe.replace(ch, "\\" + ch)
    return safe


def build_render_command(raw_path, output_path, trim_start, duration, facecam=False,
                         ass_path=None, preset=None, hook_text="", font_dir=None):
    """
    Step 4 render ONCE: -ss + -t (not -to), a single -filter_complex for video,
    all audio processing in -af. H.264 yuv420p CRF16, AAC 256k/48kHz stereo,
    +faststart. Loudness target ~-14 LUFS / -1 dBTP.
    """
    preset = preset or APP_CONFIG.render_preset
    graph = build_video_filter(facecam=facecam, duration=duration, hook_text=hook_text)
    if ass_path:
        # Burn word-by-word ASS captions as the last video stage
        # (rename the graph's final label, then append the ass stage).
        graph = graph.replace("[vout]", "[vpre]")
        graph += f";[vpre]ass='{_escape_ass_path(ass_path)}'[vout]"
    cmd = [
        APP_CONFIG.ffmpeg_bin, "-y", "-hide_banner",
        "-ss", f"{max(0.0, float(trim_start)):.3f}", "-t", f"{max(0.1, float(duration)):.3f}",
        "-i", raw_path,
    ]
    if font_dir:
        cmd += ["-fontsdir", font_dir]
    cmd += ["-filter_complex", graph, "-map", "[vout]", "-map", "0:a:0?"]
    cmd += ["-af", f"loudnorm=I={APP_CONFIG.loudness_lufs}:TP={APP_CONFIG.true_peak_dbtp}:LRA=11,"
                   f"alimiter=limit=0.891:level=false"]
    cmd += [
        "-c:v", "libx264", "-profile:v", "high", "-crf", str(APP_CONFIG.render_crf),
        "-preset", preset, "-pix_fmt", "yuv420p", "-r", str(APP_CONFIG.render_fps),
        "-c:a", "aac", "-b:a", APP_CONFIG.audio_bitrate,
        "-ar", str(APP_CONFIG.audio_sample_rate), "-ac", "2",
        "-movflags", "+faststart", "-shortest", output_path,
    ]
    return cmd


def _escape_ass_path(path):
    """Escape a path for use inside an ffmpeg filter argument (ass=...)."""
    return str(path).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


def build_section_download_command(url, start, end, output_base, max_height=None, pad=None):
    """
    Step 3: download ONLY the planned section, 1440p or lower, padded ~3s.
    --download-sections + --force-keyframes-at-cuts, merge to mkv.
    """
    max_height = max_height if max_height is not None else APP_CONFIG.download_max_height
    pad = pad if pad is not None else APP_CONFIG.download_pad_seconds
    dl_start = max(0.0, start - pad)
    dl_end = end + pad
    fmt = f"bv*[height<={max_height}][vcodec^=vp9]+ba[ext=m4a]/bv*[height<={max_height}]+ba/b"
    return [
        APP_CONFIG.yt_dlp_bin, "--retries", str(APP_CONFIG.download_retries),
        "--fragment-retries", str(APP_CONFIG.download_retries),
        "-f", fmt,
        "--download-sections", f"*{dl_start:.3f}-{dl_end:.3f}",
        "--force-keyframes-at-cuts", "--no-part", "--merge-output-format", "mkv",
        # -o must keep the extension template, otherwise the mkv merge has no filename
        "-o", output_base + ".%(ext)s", url,
    ]


def qa_check_mp4(path):
    """
    Step 5 QA: ffprobe (duration, H.264 1080x1920/60, AAC stereo, non-zero),
    full decode (no errors), loudness ~-14 LUFS. Returns dict of checks.
    """
    result = {"path": path, "exists": os.path.exists(path), "size_bytes": 0, "checks": {}, "passed": False}
    if not result["exists"]:
        return result
    result["size_bytes"] = os.path.getsize(path)
    result["checks"]["non_zero_size"] = result["size_bytes"] > 0
    # ffprobe
    try:
        probe = _subprocess.run(
            [APP_CONFIG.ffprobe_bin, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name,width,height,r_frame_rate,avg_frame_rate",
             "-show_entries", "format=duration", "-of", "json", path],
            capture_output=True, text=True, timeout=30,
        )
        info = json.loads(probe.stdout or "{}")
        streams = info.get("streams", [])
        if streams:
            s = streams[0]
            result["checks"]["h264"] = s.get("codec_name") == "h264"
            result["checks"]["resolution_1080x1920"] = (s.get("width") == 1080 and s.get("height") == 1920)
            fps_str = s.get("avg_frame_rate") or s.get("r_frame_rate") or "60/1"
            try:
                num, den = fps_str.split("/")
                fps = float(num) / float(den) if float(den) else 0
            except Exception:
                fps = 0
            result["checks"]["fps_60"] = abs(fps - 60) < 1.0
            result["duration"] = float(info.get("format", {}).get("duration", 0) or 0)
        # Audio check
        probe_a = _subprocess.run(
            [APP_CONFIG.ffprobe_bin, "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_name,channels,sample_rate", "-of", "json", path],
            capture_output=True, text=True, timeout=30,
        )
        ainfo = json.loads(probe_a.stdout or "{}")
        astreams = ainfo.get("streams", [])
        if astreams:
            a = astreams[0]
            result["checks"]["aac_stereo"] = (a.get("codec_name") == "aac" and a.get("channels") == 2)
    except Exception as e:
        result["checks"]["ffprobe_error"] = str(e)
    # Full decode
    try:
        dec = _subprocess.run(
            [APP_CONFIG.ffmpeg_bin, "-v", "error", "-i", path, "-f", "null", "-"],
            capture_output=True, text=True, timeout=120,
        )
        result["checks"]["decode_clean"] = (dec.returncode == 0 and not dec.stderr.strip())
        result["decode_stderr"] = dec.stderr.strip()[:500]
    except Exception as e:
        result["checks"]["decode_clean"] = False
        result["decode_stderr"] = str(e)
    # Loudness (ffmpeg loudnorm stats pass — quick check)
    try:
        loud = _subprocess.run(
            [APP_CONFIG.ffmpeg_bin, "-i", path, "-af", "loudnorm=print_format=json", "-f", "null", "-"],
            capture_output=True, text=True, timeout=120,
        )
        # Parse input_i from stderr JSON-ish output
        m = re.search(r'"input_i"\s*:\s*"(-?[\d.]+)"', loud.stderr or "")
        if m:
            result["loudness_lufs"] = float(m.group(1))
            result["checks"]["loudness_near_-14"] = abs(result["loudness_lufs"] - (-14.0)) <= 2.0
    except Exception:
        pass
    result["passed"] = all(result["checks"].get(k) for k in ("non_zero_size", "h264", "resolution_1080x1920", "fps_60", "aac_stereo", "decode_clean") if k in result["checks"])
    return result


def make_still_previews(raw_path, output_dir, times=(2, 20)):
    """Step 4: still previews at two points per clip (early hook/reveal + later action)."""
    os.makedirs(output_dir, exist_ok=True)
    previews = []
    for t in times:
        out = os.path.join(output_dir, f"preview_{int(t)}s.jpg")
        try:
            _subprocess.run(
                [APP_CONFIG.ffmpeg_bin, "-y", "-ss", str(t), "-i", raw_path, "-frames:v", "1", "-q:v", "2", out],
                capture_output=True, timeout=30, check=True,
            )
            previews.append(out)
        except Exception as e:
            print(f"[preview] failed at {t}s: {e}")
    return previews
