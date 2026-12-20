from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BACKEND_DIR / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "127.0.0.1"
    port: int = 8765

    # Primary multimodal AI provider (Gemini OpenAI-compatible by default)
    model_api_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    model_api_key: str = ""
    model_name: str = "gemini-3.8-flash"
    model_timeout_seconds: float = 45.0
    model_max_image_size: int = 1280
    model_retry_attempts: int = 2
    model_retry_backoff_seconds: float = 0.8

    # Optional TinyFish cloud browser intelligence provider (never required for local Windows ops)
    tinyfish_api_key: str = ""
    tinyfish_base_url: str = "https://agent.tinyfish.ai"
    tinyfish_browser_url: str = "https://api.browser.tinyfish.ai"
    tinyfish_timeout_seconds: float = 90.0

    # Screen perception (on-demand + adaptive by default; no continuous preview streaming)
    screen_monitor: int = 1
    screen_fps: float = 10.0
    screen_idle_fps: float = 1.0
    screen_preview_fps: float = 3.0
    screen_preview_enabled: bool = False
    screen_observation_enabled: bool = True
    screen_change_threshold: float = 4.5
    frame_max_age_seconds: float = 4.0
    target_region_change_threshold: float = 0.20

    # Audio & explicit user microphone controls + local TTS
    audio_sample_rate: int = 16000
    audio_channels: int = 1
    audio_block_ms: int = 100
    audio_min_rms: float = 0.020
    audio_transcribe_interval_seconds: float = 1.25
    audio_silence_seconds: float = 0.85
    audio_max_utterance_seconds: int = 8
    mic_enabled_on_startup: bool = False
    wake_word_enabled: bool = False
    wake_word_phrase: str = "hey orbit"
    tts_enabled: bool = True
    whisper_model: str = "base.en"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"

    # Inference + execution safety
    inference_debounce_seconds: float = 0.18
    inference_min_interval_seconds: float = 0.65
    min_action_confidence: float = 0.62
    allow_safe_auto_clicks: bool = False
    approval_timeout_seconds: float = 45.0
    max_type_text_chars: int = 300

    # Multi-step task engine & local metadata persistence
    task_max_steps: int = 8
    task_max_retries: int = 2
    data_dir: str = str(BACKEND_DIR / "data")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
