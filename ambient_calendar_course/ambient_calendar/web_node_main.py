"""Run a separate Web Node without restarting or processing the calendar queue."""
import os
from pathlib import Path

from .config import Config, flag
from .main import create_app


def configuration():
    config = Config.from_env()
    config.data_dir = Path(os.getenv("WEB_NODE_DATA_DIR", "data/web-node"))
    config.port = int(os.getenv("WEB_NODE_PORT", "8002"))
    config.engine = "demo"
    config.background_workers = False
    config.calendar_mode = "local"
    config.led_command = []
    config.audio.update(input="browser", enabled=flag("WEB_NODE_AUDIO_ENABLED", True))
    # A phone joining this standalone node should use the silent output adapter.
    config.web_node["default_output"] = "simulation"
    # Opt in separately on the authenticated relay and on each phone.
    config.web_node["usb_speaker"] = flag("WEB_NODE_USB_SPEAKER")
    config.web_node["base_follow"] = flag("WEB_NODE_BASE_FOLLOW")
    if config.web_node.get("assistant_enabled") and "WEB_NODE_COMPANION_MODEL_PORT" not in os.environ:
        config.web_node["companion_model_port"] = 11436
    return config.validate()


def main():
    import uvicorn
    config = configuration()
    print(f"Meridian Web Node http://{config.host}:{config.port}/web-node")
    print("独立网页节点；不启动日程理解队列。OpenClaw 仅由显式启用的远端请求入口使用。")
    uvicorn.run(create_app(config), host=config.host, port=config.port, log_level="info")


if __name__ == "__main__":
    main()
