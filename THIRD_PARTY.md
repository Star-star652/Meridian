# 依赖和资源来源

第三方组件保留各自的许可及通知。以下链接指向源码中的原始记录。

| 组件 | 包内内容 | 来源与许可 |
| --- | --- | --- |
| pico.js | JavaScript 检测器及上游说明 | [picojs](https://github.com/nenadmarkus/picojs) 的 [上游说明](ambient_calendar_course/ambient_calendar/static/web-node/vendor/picojs-readme.md) 标注 MIT。源文件保留原注释。 |
| pico | `facefinder` 级联分类器 | [MIT 文本](ambient_calendar_course/ambient_calendar/static/web-node/vendor/pico-LICENSE) · [固定提交和文件摘要](ambient_calendar_course/ambient_calendar/static/web-node/vendor/SOURCES.md) |
| MediaPipe Tasks Vision 1.5.0 | 浏览器脚本和 gzip 压缩的 WASM 运行文件 | [Apache 2.0](ambient_calendar_course/ambient_calendar/static/web-node/vendor/mediapipe-1.5.0/LICENSE) · [完整 NOTICE](ambient_calendar_course/ambient_calendar/static/web-node/vendor/mediapipe-1.5.0/NOTICE) · [来源、转换和摘要](ambient_calendar_course/ambient_calendar/static/web-node/vendor/mediapipe-1.5.0/SOURCES.md) |
| BlazeFace short-range float16 v1 | 只提供校验及恢复程序 | [Google AI Edge 模型说明](https://ai.google.dev/edge/mediapipe/solutions/vision/face_detector) · [上游地址与校验值](ambient_calendar_course/ambient_calendar/static/web-node/vendor/mediapipe-1.5.0/SOURCES.md) |

MediaPipe 的上游 NOTICE 说明人脸输入在设备上处理，运行库可能报告使用与性能指标。启用前请阅读原通知并完成所需告知和授权。可选的 Mac 取景功能会单独共享预览帧。

Python 和 Node 依赖见 `requirements.lock.txt`、`ambient_calendar_course/pyproject.toml`、`ambient_calendar_course/integrations/openclaw/package-lock.json`。仓库提供 OpenClaw 插件源码，不附带网关程序。Whisper、Ollama、Qwen、Piper 语音程序和声音模型、PiPER SDK、DeepSeek 服务、macOS 系统框架及第三方账户均由部署者另行取得。重新分发这些程序、模型或其他资源时需分别核对相应条款。

`presentation/benchmark/` 中的样本为合成场景，归档包含测试模型的结构化响应和测量数据。
