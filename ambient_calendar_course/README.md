# Meridian 日程服务

`ambient_calendar` 同时提供 FastAPI 日程入口和独立的 Web Node。两者复用 Python 包，使用独立配置和数据目录。在上级项目目录执行 `./scripts/setup.sh` 和 `./scripts/run.sh` 即可从 `http://127.0.0.1:8000/` 开始。默认关闭采音，使用本地日程和演示规则。

- [分设备部署](../docs/DEPLOYMENT.md) 包括手机、模型、记忆和硬件选项。
- [每周安排与例外](docs/WEEKLY_SERIES.md) 解释重复事项如何修改。
- [可选集成](docs/INTEGRATIONS.md) 记录 Google 日历和独立 OpenClaw 插件的配置方式。文中的插件命令以本目录为起点。
- [自动检查](docs/TESTING.md) 列出可在本机复核的测试。
- [第三方组件](../THIRD_PARTY.md) 记录浏览器资源和可选模型的来源。
