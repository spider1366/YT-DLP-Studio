import os
from dataclasses import dataclass
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent


def _expand_path(value):
    return os.path.abspath(os.path.expandvars(os.path.expanduser(value)))


def _path_from_env(env, name, default):
    return _expand_path(env.get(name, default))


def _int_from_env(env, name, default):
    raw_value = env.get(name)
    if raw_value is None:
        return default
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return default


def _bool_from_env(env, name, default):
    val = env.get(name)
    if val is None:
        return default
    return val.lower() in ("true", "1", "yes", "on")


def _float_from_env(env, name, default):
    raw_value = env.get(name)
    if raw_value is None:
        return default
    try:
        return float(raw_value)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class AppConfig:
    host: str
    port: int
    default_save_dir: str
    cache_dir: str
    temp_dir: str
    yt_dlp_bin: str
    ffmpeg_bin: str
    hf_home: str
    hf_hub_cache: str
    transformers_cache: str
    use_hf_inference_api: bool
    hf_token: str
    # --- GTA 6 Shorts Generator v4 (script.md) ---
    scratch_dir: str
    shorts_output_dir: str
    ffprobe_bin: str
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
    keep_previews: bool
    word_hold_cap: float
    burst_gap_split: float


def create_app_config(env=None):
    env = env or os.environ
    default_cache_dir = str(BASE_DIR / ".cache")
    default_temp_dir = str(BASE_DIR / ".tmp")
    hf_home = _path_from_env(env, "HF_HOME", os.path.join(default_cache_dir, "huggingface"))
    # Script v4: disk-backed scratch (not /tmp tmpfs), shorts output folder
    default_scratch = os.path.join(os.path.expanduser("~"), ".cache", "gta6_work")
    default_shorts_out = str(BASE_DIR / "gta6_shorts")

    return AppConfig(
        host=env.get("HOST", "127.0.0.1"),
        port=_int_from_env(env, "PORT", 5000),
        default_save_dir=_path_from_env(
            env,
            "DEFAULT_SAVE_DIR",
            os.path.join(os.path.expanduser("~"), "Downloads"),
        ),
        cache_dir=_path_from_env(env, "APP_CACHE_DIR", default_cache_dir),
        temp_dir=_path_from_env(env, "APP_TEMP_DIR", default_temp_dir),
        yt_dlp_bin=env.get("YT_DLP_BIN", "yt-dlp"),
        ffmpeg_bin=env.get("FFMPEG_BIN", "ffmpeg"),
        hf_home=hf_home,
        hf_hub_cache=_path_from_env(env, "HF_HUB_CACHE", os.path.join(hf_home, "hub")),
        transformers_cache=_path_from_env(
            env,
            "TRANSFORMERS_CACHE",
            os.path.join(hf_home, "transformers"),
        ),
        use_hf_inference_api=_bool_from_env(env, "USE_HF_INFERENCE_API", False),
        hf_token=env.get("HF_TOKEN") or env.get("HF_API_KEY") or "",
        scratch_dir=_path_from_env(env, "GTA6_SCRATCH_DIR", _path_from_env(env, "APP_SCRATCH_DIR", default_scratch)),
        shorts_output_dir=_path_from_env(env, "GTA6_OUTPUT_DIR", default_shorts_out),
        ffprobe_bin=env.get("FFPROBE_BIN", "ffprobe"),
        render_width=_int_from_env(env, "RENDER_WIDTH", 1080),
        render_height=_int_from_env(env, "RENDER_HEIGHT", 1920),
        render_fps=_int_from_env(env, "RENDER_FPS", 60),
        render_crf=_int_from_env(env, "RENDER_CRF", 16),
        render_preset=env.get("RENDER_PRESET", "medium"),
        audio_bitrate=env.get("AUDIO_BITRATE", "256k"),
        audio_sample_rate=_int_from_env(env, "AUDIO_SAMPLE_RATE", 48000),
        loudness_lufs=_float_from_env(env, "LOUDNESS_LUFS", -14.0),
        true_peak_dbtp=_float_from_env(env, "TRUE_PEAK_DBTP", -1.0),
        gameplay_width=_int_from_env(env, "GAMEPLAY_WIDTH", 1080),
        gameplay_height=_int_from_env(env, "GAMEPLAY_HEIGHT", 1440),
        gameplay_y=_int_from_env(env, "GAMEPLAY_Y", 236),
        facecam_width=_int_from_env(env, "FACECAM_WIDTH", 320),
        facecam_height=_int_from_env(env, "FACECAM_HEIGHT", 180),
        facecam_crop=env.get("FACECAM_CROP", "iw*0.22:ih*0.22:iw*0.74:ih*0.03"),
        caption_y=_int_from_env(env, "CAPTION_Y", 1510),
        caption_y_burned=_int_from_env(env, "CAPTION_Y_BURNED", 1470),
        caption_font=env.get("CAPTION_FONT", "DejaVu Sans"),
        download_max_height=_int_from_env(env, "DOWNLOAD_MAX_HEIGHT", 1440),
        download_pad_seconds=_float_from_env(env, "DOWNLOAD_PAD_SECONDS", 3.0),
        download_retries=_int_from_env(env, "DOWNLOAD_RETRIES", 3),
        clip_min_seconds=_float_from_env(env, "CLIP_MIN_SECONDS", 30.0),
        clip_max_seconds=_float_from_env(env, "CLIP_MAX_SECONDS", 55.0),
        hook_seconds=_float_from_env(env, "HOOK_SECONDS", 2.0),
        reveal_seconds=_float_from_env(env, "REVEAL_SECONDS", 6.0),
        caption_max_chars=_int_from_env(env, "CAPTION_MAX_CHARS", 21),
        caption_words_per_burst=_int_from_env(env, "CAPTION_WORDS_PER_BURST", 3),
        keep_previews=_bool_from_env(env, "GTA6_KEEP_PREVIEWS", False),
        word_hold_cap=_float_from_env(env, "WORD_HOLD_CAP", 1.05),
        burst_gap_split=_float_from_env(env, "BURST_GAP_SPLIT", 0.45),
    )


def ensure_runtime_dirs(config):
    for directory in (
        config.default_save_dir,
        config.cache_dir,
        config.temp_dir,
        config.hf_home,
        config.hf_hub_cache,
        config.transformers_cache,
        config.scratch_dir,
        config.shorts_output_dir,
    ):
        os.makedirs(directory, exist_ok=True)


def apply_runtime_environment(config):
    os.environ.setdefault("HF_HOME", config.hf_home)
    os.environ.setdefault("HF_HUB_CACHE", config.hf_hub_cache)
    os.environ.setdefault("TRANSFORMERS_CACHE", config.transformers_cache)
