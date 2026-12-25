import argparse
import logging
from .config import Config


def main():
    parser = argparse.ArgumentParser(description="Meridian · 日程服务")
    parser.add_argument("--host", help="默认仅监听127.0.0.1；局域网监听需要APP_TOKEN")
    parser.add_argument("--port", type=int)
    parser.add_argument("--list-audio-devices", action="store_true")
    args = parser.parse_args()
    if args.list_audio_devices:
        try:
            import sounddevice as sd
            print(sd.query_devices())
        except (ImportError, OSError) as exc:
            parser.error("请先安装音频依赖及 PortAudio：" + str(exc))
        return
    config = Config.from_env()
    if args.host:
        config.host = args.host
    if args.port:
        config.port = args.port
    config.validate()
    import uvicorn
    from .main import create_app
    logging.basicConfig(level=logging.INFO)
    print(f"Meridian http://{config.host}:{config.port}  |  engine={config.engine}  calendar={config.calendar_mode}")
    print("麦克风默认关闭，可在 Meridian 或调试网页中开启。Ctrl+C 停止。")
    uvicorn.run(create_app(config), host=config.host, port=config.port, log_level="info")


if __name__ == "__main__":
    main()
