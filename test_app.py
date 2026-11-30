"""Tests for the GTA 6 Shorts Studio pipeline (captions, planning, render, QA)."""
import dataclasses
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import ai_helper
from ai_helper import (
    build_ass_captions,
    build_render_command,
    build_section_download_command,
    build_video_filter,
    check_tools,
    distribute_word_timing,
    make_still_previews,
    normalize_caption_text,
    parse_subtitles,
    plan_clip_candidates,
    qa_check_mp4,
    render_clips_markdown,
    split_bursts,
    time_to_seconds,
    transliterate_hinglish,
    wrap_plain_text,
)
from app import app, clean_filename, create_app_config, kill_process_tree, parse_ytdlp_progress


class TestHelpers(unittest.TestCase):
    def test_time_to_seconds(self):
        self.assertAlmostEqual(time_to_seconds("01:02:03.5"), 3723.5)
        self.assertAlmostEqual(time_to_seconds("02:03,25"), 123.25)
        self.assertAlmostEqual(time_to_seconds("7.5"), 7.5)

    def test_parse_subtitles(self):
        with tempfile.NamedTemporaryFile("w", suffix=".srt", delete=False, encoding="utf-8") as handle:
            handle.write("1\n00:00:01,000 --> 00:00:03,000\nHello there\n\n"
                         "2\n00:00:04,000 --> 00:00:06,000\nSecond line\n")
            path = handle.name
        try:
            entries = parse_subtitles(path)
        finally:
            os.remove(path)
        self.assertEqual(len(entries), 2)
        self.assertAlmostEqual(entries[0]["start"], 1.0)
        self.assertEqual(entries[0]["text"], "Hello there")

    def test_clean_filename(self):
        self.assertEqual(clean_filename('a/b:c*?"<>|d'), "abcd")

    def test_parse_ytdlp_progress(self):
        percent, speed, eta = parse_ytdlp_progress("[download]  42.5% of 10MiB at 1.2MiB/s ETA 00:09")
        self.assertEqual(percent, 42.5)
        self.assertEqual(speed, "1.2MiB/s")
        self.assertEqual(eta, "00:09")

    def test_config_defaults(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            config = create_app_config()
        self.assertEqual((config.render_width, config.render_height, config.render_fps), (1080, 1920, 60))
        self.assertEqual((config.yt_dlp_bin, config.ffmpeg_bin, config.ffprobe_bin), ("yt-dlp", "ffmpeg", "ffprobe"))

    def test_config_from_environment(self):
        env = {"HOST": "0.0.0.0", "PORT": "8080", "GTA6_SCRATCH_DIR": "/data/work",
               "DOWNLOAD_MAX_HEIGHT": "1080", "LOUDNESS_LUFS": "-16"}
        with mock.patch.dict(os.environ, env, clear=True):
            config = create_app_config()
        self.assertEqual((config.host, config.port), ("0.0.0.0", 8080))
        self.assertEqual(config.scratch_dir, os.path.abspath("/data/work"))
        self.assertEqual(config.download_max_height, 1080)
        self.assertEqual(config.loudness_lufs, -16.0)

    def test_kill_process_tree_posix(self):
        with mock.patch("app.sys.platform", "linux"), \
             mock.patch("app.os.getpgid", return_value=123, create=True), \
             mock.patch("app.os.killpg", create=True) as mock_killpg:
            kill_process_tree(123)
        mock_killpg.assert_called_once()

    def test_kill_process_tree_bad_pid_is_safe(self):
        with mock.patch("app.os.getpgid", side_effect=ProcessLookupError, create=True):
            kill_process_tree(999999)


class TestShortsPipeline(unittest.TestCase):
    """Transcript-first planning, section downloads, render and QA."""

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
        with tempfile.TemporaryDirectory() as tmp:
            hook_file = ai_helper._write_hook_file("GTA 6: it's here, 50% off", tmp)
            graph = build_video_filter(facecam=True, duration=42.0, hook_file=hook_file)
        self.assertIn("crop=1080:1920", graph)
        self.assertIn("overlay=(W-w)/2:236", graph)
        self.assertIn("320:180", graph)
        self.assertIn("0xFF6EC7", graph)
        self.assertIn("t/42.000", graph)
        # audio must never leak into the video graph
        for audio in ("loudnorm", "alimiter", "volume="):
            self.assertNotIn(audio, graph)
        self.assertIn("textfile=", graph)  # hook text never goes through drawtext escaping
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
        scratch = tempfile.mkdtemp()
        temp_config = dataclasses.replace(ai_helper.APP_CONFIG, scratch_dir=scratch)
        original = ai_helper.APP_CONFIG
        ai_helper.APP_CONFIG = temp_config
        self.addCleanup(setattr, ai_helper, "APP_CONFIG", original)
        with mock.patch("ai_helper.fetch_transcript_captions", return_value=self._rich_captions()):
            before = len(client.get("/api/queue").get_json())
            res = client.post("/api/clips/plan", json={"url": "https://youtu.be/abc12345678"})
            after = len(client.get("/api/queue").get_json())
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertIn("clips_md", body)
        self.assertEqual(len(body["candidates"]), 3)  # default three clips
        self.assertEqual(before, after)  # planning must never queue a download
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
        for marker in ("plan-clips-btn", "clips-approved", "clips-md-preview",
                       "export-selected-btn", "facecam-toggle", 'class="step'):
            self.assertIn(marker, html)

    def test_index_serves_static_assets(self):
        client = app.test_client()
        for asset in ("/app.js", "/style.css"):
            self.assertEqual(client.get(asset).status_code, 200)


    def test_qa_passes_on_a_real_render(self):
        """End-to-end guard: the commands we build must produce a passing MP4."""
        ffmpeg = shutil.which("ffmpeg")
        ffprobe = shutil.which("ffprobe")
        if not (ffmpeg and ffprobe):
            self.skipTest("ffmpeg/ffprobe not installed")
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "src.mkv")
            clip = os.path.join(tmp, "clip.mp4")
            subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=60:duration=6",
                            "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-ac", "2", "-shortest", source], check=True)
            hook_file = ai_helper._write_hook_file("It's a test: 1/1, 50% off", tmp)
            cmd = build_render_command(source, clip, 0.0, 3.0, facecam=True, hook_file=hook_file)
            cmd[0] = ffmpeg
            subprocess.run(cmd, check=True, capture_output=True)
            original = ai_helper.APP_CONFIG
            ai_helper.APP_CONFIG = dataclasses.replace(original, ffprobe_bin=ffprobe, ffmpeg_bin=ffmpeg)
            self.addCleanup(setattr, ai_helper, "APP_CONFIG", original)
            report = ai_helper.qa_check_mp4(clip)
        self.assertTrue(report["passed"], report.get("checks"))
        self.assertTrue(report["checks"]["resolution_1080x1920"])
        self.assertTrue(report["checks"]["fps_60"])
        self.assertTrue(report["checks"]["aac_stereo"])
        self.assertTrue(report["checks"]["decode_clean"])

if __name__ == '__main__':
    unittest.main()
