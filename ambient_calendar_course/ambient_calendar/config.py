"""Explicit configuration. Importing this module never opens a microphone."""
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo
import json
import os


def flag(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).lower() in {"true", "1", "yes", "on"}


@dataclass
class Config:
    data_dir: Path = field(default_factory=lambda: Path("data"))
    user_name: str = "小陈"
    timezone: str = "Asia/Shanghai"
    host: str = "127.0.0.1"
    port: int = 8000
    app_token: str = ""
    engine: str = "demo"
    calendar_mode: str = "local"
    openclaw_url: str = "http://127.0.0.1:18789"
    openclaw_token: str = ""
    openclaw_agent: str = "ambient-calendar"
    openclaw_timeout: float = 120
    google_token_file: str = "data/google_token.json"
    google_calendar_id: str = ""
    audio: dict = field(default_factory=lambda: {"enabled": False})
    led_command: list[str] = field(default_factory=list)
    scheduler_seconds: float = 1
    background_workers: bool = True
    web_node: dict = field(default_factory=dict)

    def validate(self) -> "Config":
        ZoneInfo(self.timezone)
        self.data_dir = Path(self.data_dir)
        if self.engine not in {"demo", "openclaw"}:
            raise ValueError("ENGINE 必须为 demo 或 openclaw")
        if self.calendar_mode not in {"local", "google"}:
            raise ValueError("CALENDAR_MODE 必须为 local 或 google")
        if self.audio.get("input", "device") not in {"device", "browser"}:
            raise ValueError("AUDIO_INPUT 必须为 browser 或 device")
        if self.host not in {"127.0.0.1", "::1", "localhost"} and len(self.app_token) < 24:
            raise ValueError("监听局域网地址时，请设置至少 24 字符的 APP_TOKEN")
        if self.engine == "openclaw" and (not self.openclaw_token or len(self.app_token) < 24):
            raise ValueError("OpenClaw 模式需要 OPENCLAW_HOOK_TOKEN 和至少 24 字符的 APP_TOKEN")
        if self.calendar_mode == "google" and not self.google_calendar_id:
            raise ValueError("Google 模式需要专用 GOOGLE_CALENDAR_ID，请先运行授权脚本")
        if not isinstance(self.led_command, list) or any(not isinstance(x, str) for x in self.led_command):
            raise ValueError("LED_COMMAND_JSON 必须是命令参数数组")
        return self

    @classmethod
    def from_env(cls) -> "Config":
        from dotenv import load_dotenv
        load_dotenv(override=False)
        device = os.getenv("AUDIO_DEVICE", "").strip()
        if device.isdecimal():
            device = int(device)
        return cls(
            data_dir=Path(os.getenv("DATA_DIR", "data")),
            user_name=os.getenv("USER_NAME", "小陈"),
            timezone=os.getenv("TIMEZONE", "Asia/Shanghai"),
            host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8000")),
            app_token=os.getenv("APP_TOKEN", ""), engine=os.getenv("ENGINE", "demo"),
            calendar_mode=os.getenv("CALENDAR_MODE", "local"),
            openclaw_url=os.getenv("OPENCLAW_URL", "http://127.0.0.1:18789").rstrip("/"),
            openclaw_token=os.getenv("OPENCLAW_HOOK_TOKEN", ""),
            openclaw_agent=os.getenv("OPENCLAW_AGENT_ID", "ambient-calendar"),
            openclaw_timeout=float(os.getenv("OPENCLAW_TIMEOUT", "120")),
            google_token_file=os.getenv("GOOGLE_TOKEN_FILE", "data/google_token.json"),
            google_calendar_id=os.getenv("GOOGLE_CALENDAR_ID", ""),
            web_node={
                "id": os.getenv("WEB_NODE_ID", "meridian-node"),
                "name": os.getenv("WEB_NODE_NAME", "Meridian Node"),
                "assistant_enabled": flag("WEB_NODE_ASSISTANT_ENABLED"),
                "companion_model_port": int(os.getenv("WEB_NODE_COMPANION_MODEL_PORT", "0")),
                "processors": json.loads(os.getenv("WEB_NODE_PROCESSORS_JSON", "[]")),
                "defaults": json.loads(os.getenv("WEB_NODE_DEFAULTS_JSON", "{}")),
            },
            led_command=json.loads(os.getenv("LED_COMMAND_JSON", "[]")),
            audio={
                "input": os.getenv("AUDIO_INPUT", "device"),
                "enabled": flag("AUDIO_ENABLED"), "device": None if device == "" else device,
                "sample_rate": int(os.getenv("AUDIO_SAMPLE_RATE", "16000")),
                "channels": int(os.getenv("AUDIO_CHANNELS", "1")),
                "channel": int(os.getenv("AUDIO_CHANNEL", "0")),
                "whisper_binary": os.getenv("WHISPER_BINARY", "whisper-cli"),
                "whisper_backend": os.getenv("WHISPER_BACKEND", "server"),
                "whisper_url": os.getenv("WHISPER_URL", "http://127.0.0.1:8081"),
                "whisper_model": os.getenv("WHISPER_MODEL", ""), "language": "zh",
                "whisper_vad_binary": os.getenv("WHISPER_VAD_BINARY", "vad-speech-segments"),
                "whisper_vad_model": os.getenv("WHISPER_VAD_MODEL", ""),
                "ptt_timeout_seconds": float(os.getenv("PTT_TIMEOUT_SECONDS", "60")),
                "silence_seconds": float(os.getenv("AUDIO_SILENCE_SECONDS", "1.0")),
                "segment_seconds": float(os.getenv("AUDIO_SEGMENT_SECONDS", "15")),
                "max_segment_seconds": 30,
                "rms_threshold": float(os.getenv("AUDIO_RMS_THRESHOLD", "0.012")),
            },
        ).validate()
