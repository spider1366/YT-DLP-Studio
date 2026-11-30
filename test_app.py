import os
import unittest
import tempfile
import shutil
import time
import subprocess
import sys
from unittest import mock

# Import functions to test
from ai_helper import (
    parse_subtitles, chunk_transcript, time_to_seconds,
    normalize_caption_text, transliterate_hinglish, distribute_word_timing,
    split_bursts, wrap_plain_text, build_ass_captions, plan_clip_candidates,
    render_clips_markdown, build_video_filter, build_render_command,
    build_section_download_command, qa_check_mp4, make_still_previews,
    check_tools,
)
from app import app, clean_filename, create_app_config, kill_process_tree

class TestYTDLPStudio(unittest.TestCase):

    def test_create_app_config_defaults(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            config = create_app_config()
        self.assertEqual(config.host, "127.0.0.1")
        self.assertEqual(config.port, 5000)
        self.assertTrue(config.default_save_dir.endswith("Downloads"))
        self.assertTrue(config.cache_dir.endswith(".cache"))
        self.assertEqual(config.yt_dlp_bin, "yt-dlp")
        self.assertEqual(config.ffmpeg_bin, "ffmpeg")

    def test_create_app_config_from_environment(self):
        env = {
            "HOST": "0.0.0.0",
            "PORT": "8080",
            "DEFAULT_SAVE_DIR": "/data/downloads",
            "APP_CACHE_DIR": "/data/cache",
            "APP_TEMP_DIR": "/data/tmp",
            "YT_DLP_BIN": "/usr/local/bin/yt-dlp",
            "FFMPEG_BIN": "/usr/bin/ffmpeg",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            config = create_app_config()
        self.assertEqual(config.host, "0.0.0.0")
        self.assertEqual(config.port, 8080)
        self.assertEqual(config.default_save_dir, os.path.abspath("/data/downloads"))
        self.assertEqual(config.cache_dir, os.path.abspath("/data/cache"))
        self.assertEqual(config.temp_dir, os.path.abspath("/data/tmp"))
        self.assertEqual(config.yt_dlp_bin, "/usr/local/bin/yt-dlp")
        self.assertEqual(config.ffmpeg_bin, "/usr/bin/ffmpeg")

    def test_time_to_seconds(self):
        self.assertEqual(time_to_seconds("00:01:23.456"), 83.456)
        self.assertEqual(time_to_seconds("00:01:23,456"), 83.456)
        self.assertEqual(time_to_seconds("02:15.500"), 135.5)
        self.assertEqual(time_to_seconds("10"), 10.0)

    def test_parse_subtitles(self):
        # Create a mock VTT file
        vtt_content = """WEBVTT
Kind: captions
Language: en

00:00:01.000 --> 00:00:04.500
Hello <c.yellow>World</c>!
This is a test.

00:00:04.500 --> 00:00:08.000
Second block of subtitles.
"""
        with tempfile.NamedTemporaryFile(mode='w', suffix='.vtt', delete=False, encoding='utf-8') as f:
            f.write(vtt_content)
            temp_path = f.name

        try:
            entries = parse_subtitles(temp_path)
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[0]['start'], 1.0)
            self.assertEqual(entries[0]['end'], 4.5)
            self.assertEqual(entries[0]['text'], "Hello World! This is a test.")
            self.assertEqual(entries[1]['text'], "Second block of subtitles.")
        finally:
            os.remove(temp_path)

    def test_chunk_transcript(self):
        entries = [
            {'start': 0.0, 'end': 10.0, 'text': 'Intro part.'},
            {'start': 10.0, 'end': 20.0, 'text': 'First point.'},
            {'start': 20.0, 'end': 35.0, 'text': 'Second point.'},
            {'start': 35.0, 'end': 70.0, 'text': 'Longer explanation.'},
        ]
        # Chunk duration = 30 seconds
        chunks = chunk_transcript(entries, chunk_duration=30)
        self.assertEqual(len(chunks), 2)
        self.assertEqual(chunks[0]['start'], 0.0)
        self.assertEqual(chunks[0]['end'], 35.0)
        self.assertEqual(chunks[0]['text'], "Intro part. First point. Second point.")
        self.assertEqual(chunks[1]['start'], 35.0)
        self.assertEqual(chunks[1]['end'], 70.0)
        self.assertEqual(chunks[1]['text'], "Longer explanation.")

    def test_clean_filename(self):
        self.assertEqual(clean_filename("Video: Title? <New> *Nice*"), "Video Title New Nice")

    def test_kill_process_tree(self):
        if sys.platform == 'win32':
            # Spawn a long-running mock process in Windows (e.g. ping localhost -n 100)
            p = subprocess.Popen(
                ["ping", "127.0.0.1", "-n", "100"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE
            )
            # Give it a tiny bit of time to start
            time.sleep(0.5)
            pid = p.pid
            
            # Assert process is running
            self.assertIsNone(p.poll())
            
            # Call kill process tree
            kill_process_tree(pid)
            
            # Assert process is terminated
            time.sleep(0.5)
            self.assertIsNotNone(p.poll())
            p.stdout.close()
            p.stderr.close()
        else:
            # Skip for non-windows platforms in general testing (but app targets Windows)
            pass

    def test_kill_process_tree_posix_uses_process_group(self):
        with mock.patch("app.sys.platform", "linux"), \
             mock.patch("app.os.getpgid", return_value=123, create=True), \
             mock.patch("app.os.killpg", create=True) as mock_killpg:
            kill_process_tree(456)
        mock_killpg.assert_called_once()

    def test_api_defaults_and_errors(self):
        client = app.test_client()

        queue_response = client.get("/api/queue")
        self.assertEqual(queue_response.status_code, 200)
        self.assertEqual(queue_response.json, [])

        stream_response = client.get("/api/stream")
        self.assertEqual(stream_response.status_code, 200)
        self.assertIn("text/event-stream", stream_response.headers["Content-Type"])

        info_response = client.post("/api/info", json={})
        self.assertEqual(info_response.status_code, 400)

        enqueue_response = client.post("/api/enqueue", json={})
        self.assertEqual(enqueue_response.status_code, 400)

        clip_response = client.post("/api/clip", json={})
        self.assertEqual(clip_response.status_code, 400)

        ai_analyze_response = client.post("/api/ai/analyze", json={})
        self.assertEqual(ai_analyze_response.status_code, 400)

        ai_search_response = client.post("/api/ai/search", json={})
        self.assertEqual(ai_search_response.status_code, 400)

    def test_create_app_config_hf_inference(self):
        env = {
            "USE_HF_INFERENCE_API": "true",
            "HF_TOKEN": "mock-token-123"
        }
        with mock.patch.dict(os.environ, env, clear=True):
            config = create_app_config()
        self.assertTrue(config.use_hf_inference_api)
        self.assertEqual(config.hf_token, "mock-token-123")

    @mock.patch("urllib.request.urlopen")
    def test_call_hf_api_success(self, mock_urlopen):
        from ai_helper import call_hf_api
        
        mock_response = mock.Mock()
        mock_response.read.return_value = b'{"result": "success"}'
        mock_urlopen.return_value.__enter__.return_value = mock_response
        
        res = call_hf_api("https://mock-url.com", {"key": "val"}, token="token")
        self.assertEqual(res, {"result": "success"})
        mock_urlopen.assert_called_once()

    @mock.patch("urllib.request.urlopen")
    @mock.patch("time.sleep")
    def test_call_hf_api_retry_on_loading(self, mock_sleep, mock_urlopen):
        from ai_helper import call_hf_api
        import urllib.error
        
        err_response = mock.Mock()
        err_response.read.return_value = b'{"error": "Model currently loading", "estimated_time": 0.5}'
        mock_err = urllib.error.HTTPError(
            url="https://mock-url.com",
            code=503,
            msg="Service Unavailable",
            hdrs={},
            fp=err_response
        )
        
        class MockResponse:
            def read(self):
                return b'{"result": "done"}'
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc_val, exc_tb):
                pass
        
        mock_success_response = MockResponse()
        mock_urlopen.side_effect = [mock_err, mock_success_response]
        
        res = call_hf_api("https://mock-url.com", {"key": "val"})
        self.assertEqual(res, {"result": "done"})
        self.assertEqual(mock_sleep.call_count, 1)
        mock_sleep.assert_called_with(0.5)

    @mock.patch("ai_helper.call_hf_api")
    @mock.patch("ai_helper.APP_CONFIG")
    def test_get_embedding_hf_api(self, mock_config, mock_call_api):
        from ai_helper import get_embedding
        mock_config.use_hf_inference_api = True
        mock_config.hf_token = "tok"
        mock_call_api.return_value = [0.1, 0.2, 0.3]
        
        emb = get_embedding("hello")
        self.assertEqual(emb, [0.1, 0.2, 0.3])
        mock_call_api.assert_called_once_with(
            "https://api-inference.huggingface.co/pipeline/feature-extraction/sentence-transformers/all-MiniLM-L6-v2",
            {"inputs": "hello"},
            "tok"
        )

    @mock.patch("ai_helper.download_subtitles")
    @mock.patch("ai_helper.call_hf_api")
    @mock.patch("ai_helper.APP_CONFIG")
    def test_analyze_video_hf_api(self, mock_config, mock_call_api, mock_download):
        from ai_helper import analyze_video
        
        mock_config.use_hf_inference_api = True
        mock_config.hf_token = "tok"
        mock_config.temp_dir = tempfile.gettempdir()
        
        temp_cache_dir = tempfile.mkdtemp()
        
        mock_download.return_value = [
            {"start": 0.0, "end": 10.0, "text": "Hello world."}
        ]
        
        mock_call_api.side_effect = [
            [0.1, 0.2],
            {"labels": ["highlight insight", "filler chat"], "scores": [0.8, 0.2]},
            [{"summary_text": "A brief summary"}]
        ]
        
        with mock.patch("ai_helper.CACHE_DIR", temp_cache_dir):
            res = analyze_video("https://youtube.com/watch?v=12345678901")
            
        self.assertIn("chunks", res)
        self.assertIn("sections", res)
        self.assertEqual(len(res["sections"]), 1)
        self.assertEqual(res["sections"][0]["label"], "A brief summary")
        
        for f in os.listdir(temp_cache_dir):
            os.remove(os.path.join(temp_cache_dir, f))
        os.rmdir(temp_cache_dir)

    def test_deduplicate_entries(self):
        from ai_helper import deduplicate_entries
        entries = [
            {"start": 0.0, "end": 2.0, "text": "Hello"},
            {"start": 1.0, "end": 3.0, "text": "Hello world"},
            {"start": 2.0, "end": 4.0, "text": "Hello world this"},
            {"start": 5.0, "end": 7.0, "text": "Different sentence"}
        ]
        res = deduplicate_entries(entries)
        self.assertEqual(len(res), 2)
        self.assertEqual(res[0]["text"], "Hello world this")
        self.assertEqual(res[0]["start"], 0.0)
        self.assertEqual(res[0]["end"], 4.0)
        self.assertEqual(res[1]["text"], "Different sentence")
        self.assertEqual(res[1]["start"], 5.0)
        self.assertEqual(res[1]["end"], 7.0)

    @mock.patch("ai_helper.download_subtitles")
    @mock.patch("ai_helper.call_hf_api")
    @mock.patch("ai_helper.APP_CONFIG")
    def test_analyze_video_threshold_fallback(self, mock_config, mock_call_api, mock_download):
        from ai_helper import analyze_video
        
        mock_config.use_hf_inference_api = True
        mock_config.hf_token = "tok"
        mock_config.temp_dir = tempfile.gettempdir()
        
        temp_cache_dir = tempfile.mkdtemp()
        
        mock_download.return_value = [
            {"start": 0.0, "end": 10.0, "text": "Intro segment."},
            {"start": 10.0, "end": 20.0, "text": "Body segment."},
            {"start": 20.0, "end": 30.0, "text": "Outro segment."}
        ]
        
        mock_call_api.side_effect = [
            [0.1, 0.2],
            {"labels": ["highlight insight", "filler chat"], "scores": [0.1, 0.9]},
            [{"summary_text": "Fallback summary"}]
        ]
        
        with mock.patch("ai_helper.CACHE_DIR", temp_cache_dir):
            res = analyze_video("https://youtube.com/watch?v=12345678902")
            
        self.assertIn("chunks", res)
        self.assertIn("sections", res)
        self.assertEqual(len(res["sections"]), 1)
        self.assertEqual(res["sections"][0]["label"], "Fallback summary")
        
        for f in os.listdir(temp_cache_dir):
            os.remove(os.path.join(temp_cache_dir, f))
        os.rmdir(temp_cache_dir)


class TestGTA6ShortsV4(unittest.TestCase):
    """GTA 6 Shorts Generator v4 (script.md) behaviour."""

    def _captions(self, count=24, word="word", dur=2.5):
        return [{"start": i * dur, "dur": dur, "text": f"{word} {word} {word} {i}"} for i in range(count)]

    # Step 1: config contract
    def test_v4_config_defaults(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            config = create_app_config()
        self.assertEqual((config.render_width, config.render_height), (1080, 1920))
        self.assertEqual(config.render_fps, 60)
        self.assertEqual(config.render_crf, 16)
        self.assertEqual(config.download_max_height, 1440)
        self.assertEqual(config.download_pad_seconds, 3.0)
        self.assertEqual((config.clip_min_seconds, config.clip_max_seconds), (30.0, 55.0))
        self.assertEqual((config.caption_y, config.caption_y_burned), (1510, 1470))
        self.assertEqual(config.loudness_lufs, -14.0)
        self.assertEqual(config.true_peak_dbtp, -1.0)
        self.assertTrue(config.scratch_dir.endswith(os.path.join(".cache", "gta6_work")))
        self.assertNotEqual(os.path.normpath(config.scratch_dir), os.path.normpath("/tmp"))

    def test_caption_normalisation_and_hinglish(self):
        self.assertEqual(normalize_caption_text("  kya\nbaat hai "), "kya\nbaat hai")
        # Devanagari is NFC-normalised, wording preserved
        decomposed = "\u0939\u093f\u0902\u0926\u0940"
        self.assertEqual(normalize_caption_text(decomposed), decomposed)
        # English words spoken in English are retained
        self.assertEqual(transliterate_hinglish("yeh kya hai buddy"), "yeh kya hai buddy")

    def test_word_timing_respects_cap(self):
        timed = distribute_word_timing({"start": 10.0, "dur": 6.0, "text": "one two three four"})
        self.assertEqual(len(timed), 4)
        self.assertEqual(timed[0]["start"], 10.0)
        for word in timed:
            self.assertLessEqual(word["end"] - word["start"], 1.05 + 1e-6)
        # Words never start before the segment start
        self.assertTrue(all(w["start"] >= 10.0 for w in timed))

    def test_bursts_are_two_to_three_words_and_split_on_gaps(self):
        timed = [
            {"word": "a", "start": 0.0, "end": 0.4},
            {"word": "b", "start": 0.4, "end": 0.8},
            {"word": "c", "start": 0.8, "end": 1.2},
            {"word": "d", "start": 1.2, "end": 1.6},
            # gap > 0.45s forces a new burst
            {"word": "e", "start": 2.4, "end": 2.8},
        ]
        bursts = split_bursts(timed, max_words=3, gap_split=0.45)
        self.assertEqual([[w["word"] for w in b] for b in bursts], [["a", "b", "c"], ["d"], ["e"]])

    def test_plain_text_wraps_at_21_chars(self):
        wrapped = wrap_plain_text("this is a fairly long caption line", max_chars=21)
        for line in wrapped.split("\\N"):
            self.assertLessEqual(len(line), 21)

    def test_ass_captions_geometry_and_timing(self):
        ass = build_ass_captions([{"start": 1.0, "dur": 2.0, "text": "hello there buddy"}])
        self.assertIn("PlayResX: 1080", ass)
        self.assertIn("PlayResY: 1920", ass)
        self.assertIn("DejaVu Sans", ass)
        # Alignment 2 + MarginV 410 puts the caption block at y=1510 top-down
        self.assertIn(",2,48,48,410,1", ass)
        self.assertIn("Dialogue: 0,0:00:01.00", ass)
        burned = build_ass_captions([{"start": 1.0, "dur": 2.0, "text": "hello there"}], burned_in=True)
        self.assertIn(",2,48,48,450,1", burned)
        offset = build_ass_captions([{"start": 5.0, "dur": 1.0, "text": "later"}], offset=-4.0)
        self.assertIn("Dialogue: 0,0:00:01.00", offset)

    def test_ass_captions_never_overlap_and_drop_pre_roll(self):
        # Two voiceovers 2s apart, shifted so the first one is already mid-way
        # at clip start: the tail is kept at t=0 (not clamped into a stack).
        captions = [
            {"start": -1.0, "dur": 2.0, "text": "line number zero"},
            {"start": 1.0, "dur": 2.0, "text": "line number two"},
        ]
        ass = build_ass_captions(captions)
        rows = [line for line in ass.splitlines() if line.startswith("Dialogue:")]
        self.assertTrue(rows)
        self.assertTrue(rows[0].startswith("Dialogue: 0,0:00:00.00"))

        def secs(stamp):
            h, m, s = stamp.split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)

        windows = []
        for row in rows:
            _, start, end, *_ = row.split(",")
            windows.append((secs(start), secs(end)))
        for (s1, e1), (s2, e2) in zip(windows, windows[1:]):
            self.assertLessEqual(e1, s2 + 1e-6, f"captions overlap: {windows}")
            self.assertGreater(e2, s2)

    # Step 1: clips.md deliverable
    def _rich_captions(self, count=90):
        phrases = [
            "the cops are everywhere right now.",
            "watch this jump over the bridge.",
            "this car physics is unreal.",
            "okay the sun set and the city lit up.",
            "that explosion was way too close.",
        ]
        caps, t = [], 0.0
        for i in range(count):
            caps.append({"start": round(t, 2), "dur": 2.2, "text": phrases[i % len(phrases)]})
            t += 2.3
        return caps

    def test_plan_clip_candidates_are_30_to_55_seconds(self):
        candidates = plan_clip_candidates(self._rich_captions(), max_clips=3)
        self.assertEqual(len(candidates), 3)
        for candidate in candidates:
            self.assertGreaterEqual(candidate["length"], 30.0)
            self.assertLessEqual(candidate["length"], 55.0)
            self.assertIn(candidate["rating"], (1, 2, 3, 4, 5))
            self.assertIn("★", candidate["rating_stars"])
            self.assertIn("profanity", candidate["notes"])
            self.assertIn("visuals", candidate["notes"])
        # never overlapping / competing clips
        windows = sorted((c["start"], c["end"]) for c in candidates)
        for (s1, e1), (s2, e2) in zip(windows, windows[1:]):
            self.assertLessEqual(e1, s2 + 1e-6)

    def test_plan_clip_titles_are_unique_and_specific(self):
        candidates = plan_clip_candidates(self._rich_captions(), max_clips=3)
        titles = [c["title"].lower() for c in candidates]
        self.assertEqual(len(titles), len(set(titles)), titles)
        for candidate in candidates:
            self.assertNotIn(candidate["title"].lower().split()[0], ("okay", "so", "and"))
            self.assertLessEqual(len(candidate["title"]), 80)

    def test_plan_clips_honour_requested_count_and_short_sources(self):
        self.assertEqual(len(plan_clip_candidates(self._rich_captions(200), max_clips=5)), 5)
        self.assertEqual(plan_clip_candidates(self._rich_captions(), max_clips=0), [])
        self.assertEqual(plan_clip_candidates([{"start": 0, "dur": 2, "text": "hi"}]), [])

    def test_clips_markdown_contains_deliverable_columns(self):
        candidates = plan_clip_candidates(self._captions(count=40), max_clips=3)
        md = render_clips_markdown(candidates, video_url="https://youtu.be/abc12345678")
        self.assertIn("| # | In–Out | Length | Title | Moment | Rating | Notes | Made |", md)
        self.assertIn("https://youtu.be/abc12345678", md)
        self.assertIn("Silence is not approval", md)
        for c in candidates:
            self.assertIn(f"{c['start']:.1f}–{c['end']:.1f}s", md)

    # Step 3: partial downloads only
    def test_section_download_command(self):
        cmd = build_section_download_command("https://youtu.be/x", 30.0, 65.0, "/scratch/raw_0")
        joined = " ".join(cmd)
        self.assertIn("height<=1440", joined)
        self.assertIn("--download-sections", cmd)
        self.assertIn("*27.000-68.000", joined)  # 3s padding both ends
        self.assertIn("--force-keyframes-at-cuts", cmd)
        self.assertIn("mkv", cmd)
        # -o must keep an extension template or the mkv merge has no filename
        self.assertEqual(cmd[cmd.index("-o") + 1], "/scratch/raw_0.%(ext)s")
        self.assertNotIn("1080", joined.split("height<=")[1][:6])
        fallback = build_section_download_command("https://youtu.be/x", 30.0, 65.0, "/scratch/raw_0", max_height=1080)
        self.assertIn("height<=1080", " ".join(fallback))
        # never pads before zero
        cmd0 = build_section_download_command("https://youtu.be/x", 1.0, 40.0, "/scratch/raw_0")
        self.assertIn("*0.000-43.000", " ".join(cmd0))

    # Step 4: single render with the script's look and audio rules
    def test_video_filter_has_no_audio_and_correct_geometry(self):
        graph = build_video_filter(facecam=True, duration=42.0, hook_text="GTA 6: it's here")
        self.assertIn("crop=1080:1920", graph)
        self.assertIn("overlay=(W-w)/2:236", graph)
        self.assertIn("320:180", graph)
        self.assertIn("0xFF6EC7", graph)
        self.assertIn("t/42.000", graph)
        # audio must never leak into the video graph
        for audio in ("loudnorm", "alimiter", "volume="):
            self.assertNotIn(audio, graph)
        self.assertIn("\\:", graph)  # drawtext escaping of ':'
        no_face = build_video_filter(facecam=False)
        self.assertNotIn("[face]", no_face)
        # every split output must be consumed, otherwise ffmpeg fails to bind
        self.assertIn("split=2", no_face)
        self.assertNotIn("fc_src", no_face)

    def test_render_command_rules(self):
        cmd = build_render_command("raw.mkv", "out.mp4", 3.0, 42.0, facecam=False,
                                   ass_path="/scratch/cap 1.ass")
        joined = " ".join(cmd)
        self.assertNotIn("-to", cmd)
        self.assertEqual(cmd[cmd.index("-ss") + 1], "3.000")
        self.assertEqual(cmd[cmd.index("-t") + 1], "42.000")
        self.assertEqual(cmd.count("-filter_complex"), 1)
        self.assertIn("loudnorm=I=-14.0:TP=-1.0", joined)
        self.assertIn("-crf 16", joined)
        self.assertIn("-pix_fmt yuv420p", joined)
        self.assertIn("-r 60", joined)
        self.assertIn("-b:a 256k", joined)
        self.assertIn("-ar 48000", joined)
        self.assertIn("-ac 2", joined)
        self.assertIn("+faststart", joined)
        self.assertIn("[vpre]ass=", joined)
        self.assertIn("/scratch/cap 1.ass", joined)
        # audio chain belongs to -af only, not the video graph
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertNotIn("loudnorm", graph)
        self.assertNotIn("alimiter", graph)

    def test_qa_check_missing_file(self):
        result = qa_check_mp4("/nonexistent/clip.mp4")
        self.assertFalse(result["exists"])
        self.assertFalse(result["passed"])

    def test_make_still_previews_missing_source_is_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            previews = make_still_previews("/nonexistent/raw.mkv", tmp, times=(1, 2))
            self.assertEqual(previews, [])

    def test_check_tools_returns_all_four(self):
        tools = check_tools()
        for name in ("ffmpeg", "ffprobe", "yt-dlp", "youtube-transcript-api"):
            self.assertIn(name, tools)
            self.assertIsInstance(tools[name], bool)

    # Route contract: planning must not enqueue any download task
    def test_clips_plan_route_never_enqueues(self):
        client = app.test_client()
        with mock.patch("ai_helper.fetch_transcript_captions", return_value=self._captions(40)), \
             mock.patch("app.task_queue") as mock_queue, \
             mock.patch("app.APP_CONFIG") as mock_config:
            scratch = tempfile.mkdtemp()
            mock_config.scratch_dir = scratch
            res = client.post("/api/clips/plan", json={"url": "https://youtu.be/abc12345678"})
            self.assertEqual(res.status_code, 200)
            body = res.get_json()
            self.assertIn("clips_md", body)
            self.assertTrue(body["candidates"])
            # default is up to three clips, never more
            self.assertLessEqual(len(body["candidates"]), 3)
            mock_queue.put.assert_not_called()
            self.assertTrue(os.path.exists(os.path.join(scratch, "clips.md")))
            shutil.rmtree(scratch, ignore_errors=True)

    def test_clip_route_requires_url_and_regions(self):
        client = app.test_client()
        self.assertEqual(client.post("/api/clip", json={}).status_code, 400)

    def test_tools_check_route(self):
        client = app.test_client()
        res = client.get("/api/tools/check")
        self.assertEqual(res.status_code, 200)
        self.assertIn("yt-dlp", res.get_json())

    def test_index_page_exposes_v4_workflow(self):
        client = app.test_client()
        html = client.get("/").get_data(as_text=True)
        self.assertIn("workflow-bar", html)
        self.assertIn("plan-clips-btn", html)
        self.assertIn("clips-approved", html)
        self.assertIn("tab-clipsmd", html)
        self.assertIn("facecam-toggle", html)

    def test_index_serves_static_assets(self):
        client = app.test_client()
        for asset in ("/app.js", "/style.css"):
            self.assertEqual(client.get(asset).status_code, 200)


if __name__ == '__main__':
    unittest.main()
