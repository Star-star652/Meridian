# 自动检查

在仓库根目录完成 `./scripts/setup.sh` 后，执行 `./scripts/check.sh` 检查 Python 依赖、日程、网页、音频、前端脚本和 OpenClaw 工具协议。日程和网页的节点压缩包也提供这组检查。

完整仓库另外包括以下模块。使用已有的项目环境运行。

```bash
.conda-env/bin/python -m unittest discover -s personal_memory/tests
.conda-env/bin/python -m unittest discover -s macos/Tests
.conda-env/bin/python -m unittest discover -s scripts/tests
.conda-env/bin/python presentation/benchmark/run.py --check
.conda-env/bin/python presentation/benchmark/run.py
```

在 macOS 上可另外执行 `./macos/check.sh` 测试日程、模型切换、语音与临时 Obsidian 笔记库，执行 `./macos/build.sh` 检查原生应用构建。

部分测试创建临时 Unix 套接字。没有 ICU `uconv` 的主机会跳过相应的简繁和读音检查。机械臂单测使用模拟反馈，浏览器脚本通过仿真 DOM 和媒体输入验证。真实相机权限、网络时延、模型权重、OAuth、实物动作和播音需要独立验收。
