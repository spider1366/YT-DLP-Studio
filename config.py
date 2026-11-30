"""Environment-driven runtime configuration for GTA 6 Shorts Studio."""
import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _path(env, name, default):
    return os.path.abspath(os.path.expanduser(env.get(name, default)))


def _typed(env, name, default, cast):
    try:
        return cast(env.get(name, default))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class AppConfig:
    host: str
    port: int
    default_save_dir: str
    temp_dir: str
    yt_dlp_bin: str
    ffmpeg_bin: str
    ffprobe_bin: str
    # GTA 6 Shorts workflow (docs/GTA6_SHORTS_V4.md)
    scratch_dir: str
    shorts_output_dir: str
    render_width: int
    render_height: int
    render_fps: int
    render_crf: int
    render_preset: str
    audio_bitrate: str
    audio_sample_rate: int
    loudness_lufs: float
    true_peak_dbtp: float
    gameplay_width: int
    gameplay_height: int
    gameplay_y: int
    facecam_width: int
    facecam_height: int
    facecam_crop: str
    caption_y: int
    caption_y_burned: int
    caption_font: str
    download_max_height: int
    download_pad_seconds: float
    download_retries: int
    clip_min_seconds: float
    clip_max_seconds: float
    hook_seconds: float
    reveal_seconds: float
    caption_max_chars: int
    caption_words_per_burst: int
    word_hold_cap: float
    burst_gap_split: float
    keep_previews: bool


def create_app_config(env=None):
    env = env if env is not None else os.environ
    home = os.path.expanduser("~")
    return AppConfig(
        host=env.get("HOST", "127.0.0.1"),
        port=_typed(env, "PORT", 5000, int),
        default_save_dir=_path(env, "DEFAULT_SAVE_DIR", os.path.join(home, "Downloads")),
        temp_dir=_path(env, "APP_TEMP_DIR", str(BASE_DIR / ".tmp")),
        yt_dlp_bin=env.get("YT_DLP_BIN", "yt-dlp"),
        ffmpeg_bin=env.get("FFMPEG_BIN", "ffmpeg"),
        ffprobe_bin=env.get("FFPROBE_BIN", "ffprobe"),
        # Disk-backed scratch, never a tmpfs /tmp.
        scratch_dir=_path(env, "GTA6_SCRATCH_DIR", os.path.join(home, ".cache", "gta6_work")),
        shorts_output_dir=_path(env, "GTA6_OUTPUT_DIR", str(BASE_DIR / "gta6_shorts")),
        render_width=_typed(env, "RENDER_WIDTH", 1080, int),
        render_height=_typed(env, "RENDER_HEIGHT", 1920, int),
        render_fps=_typed(env, "RENDER_FPS", 60, int),
        render_crf=_typed(env, "RENDER_CRF", 16, int),
        render_preset=env.get("RENDER_PRESET", "medium"),
        audio_bitrate=env.get("AUDIO_BITRATE", "256k"),
        audio_sample_rate=_typed(env, "AUDIO_SAMPLE_RATE", 48000, int),
        loudness_lufs=_typed(env, "LOUDNESS_LUFS", -14.0, float),
        true_peak_dbtp=_typed(env, "TRUE_PEAK_DBTP", -1.0, float),
        gameplay_width=_typed(env, "GAMEPLAY_WIDTH", 1080, int),
        gameplay_height=_typed(env, "GAMEPLAY_HEIGHT", 1440, int),
        gameplay_y=_typed(env, "GAMEPLAY_Y", 236, int),
        facecam_width=_typed(env, "FACECAM_WIDTH", 320, int),
        facecam_height=_typed(env, "FACECAM_HEIGHT", 180, int),
        facecam_crop=env.get("FACECAM_CROP", "iw*0.22:ih*0.22:iw*0.74:ih*0.03"),
        caption_y=_typed(env, "CAPTION_Y", 1510, int),
        caption_y_burned=_typed(env, "CAPTION_Y_BURNED", 1470, int),
        caption_font=env.get("CAPTION_FONT", "DejaVu Sans"),
        download_max_height=_typed(env, "DOWNLOAD_MAX_HEIGHT", 1440, int),
        download_pad_seconds=_typed(env, "DOWNLOAD_PAD_SECONDS", 3.0, float),
        download_retries=_typed(env, "DOWNLOAD_RETRIES", 3, int),
        clip_min_seconds=_typed(env, "CLIP_MIN_SECONDS", 30.0, float),
        clip_max_seconds=_typed(env, "CLIP_MAX_SECONDS", 55.0, float),
        hook_seconds=_typed(env, "HOOK_SECONDS", 2.0, float),
        reveal_seconds=_typed(env, "REVEAL_SECONDS", 6.0, float),
        caption_max_chars=_typed(env, "CAPTION_MAX_CHARS", 21, int),
        caption_words_per_burst=_typed(env, "CAPTION_WORDS_PER_BURST", 3, int),
        word_hold_cap=_typed(env, "WORD_HOLD_CAP", 1.05, float),
        burst_gap_split=_typed(env, "BURST_GAP_SPLIT", 0.45, float),
        keep_previews=str(env.get("GTA6_KEEP_PREVIEWS", "")).lower() in ("1", "true", "yes", "on"),
    )


def ensure_runtime_dirs(config):
    for directory in (config.default_save_dir, config.temp_dir,
                      config.scratch_dir, config.shorts_output_dir):
        os.makedirs(directory, exist_ok=True)
