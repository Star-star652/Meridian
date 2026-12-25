# 分设备部署

一份源码可以按不同角色运行。单机体验只需本地日程服务。多端版本先运行日程，再接入需要的模块。以下路径对应示例配置，均需使用自己的主机、账号和密钥。

| 位置 | 入口 | 连接 | 持久数据 |
| --- | --- | --- | --- |
| Mac | `macos/build.sh`，`macos/memory_link.py` | 本地服务或 SSH 转发，通常使用本机 18000 | 应用偏好、授权的日历和笔记 |
| Linux / Orin | `ambient_calendar` | 本地 8000 | `DATA_DIR/calendar.sqlite3` |
| 同一边缘设备 | `ambient_calendar.web_node_main` | 本地 8002，经受控 HTTPS 提供给浏览器 | 独立的 `WEB_NODE_DATA_DIR` |
| 同一边缘设备，可选 | Whisper、OpenClaw、SSH 模型隧道 | 8081、18989、11436，仅回环监听 | 本地模型、课程专用 profile |
| 自有模型主机，可选 | Ollama 和 `personal_memory/node.py` | Ollama 11434，其余通过 SSH 标准输入输出 | `~/.local/share/meridian-memory/data/memory.sqlite3` |
| 手机 | `/web-node/` | 相机和麦克风由浏览器授权 | 站点偏好与登录状态 |

## 1　独立日程服务

将源码置于 Linux 用户的 `~/meridian`。在该目录运行 `./scripts/setup.sh`，它使用 Conda 和 npm，按锁定版本安装依赖。也可以只在开发主机上构建节点源码包，见本文末尾。

以 `deploy/board.env.example` 为模板，编辑 `ambient_calendar_course/.env`。保留已有配置的私有备份。核对 `HOST=127.0.0.1`、`PORT=8000`。设置独立的随机 `APP_TOKEN`，建议在本机生成至少 32 字节的随机值，文件权限设为 600。用真实的绝对路径填写 `DATA_DIR`。初次文字验证请用 `ENGINE=demo`、`AUDIO_ENABLED=false`。在前台运行 `./scripts/run.sh`，确认能创建、修改并重读一条测试事项。

`deploy/meridian-calendar.service` 为可选用户级 systemd 示例。先结束同端口的前台程序。只将需要的示例放入对应账号的 `~/.config/systemd/user/`，检查路径与权限后再由该账号加载。不要一并复制模型主机的系统服务。由不同机器承担的端口无需暴露在公网。

## 2　手机网页

Web Node 和日程服务共享代码，网页需要独立的配置与数据库。示例在 `~/meridian-web-node/ambient_calendar_course` 读取自己的 `.env`，复用 `~/meridian/.conda-env`。从干净的节点源码副本建立该目录，禁止从已运行的目录复制凭据或数据库。

1. 用 `deploy/web-node.env.example` 创建网页节点的 `.env`。为 `APP_TOKEN` 生成与日程不同的随机口令。网页节点内的 `MERIDIAN_CALENDAR_TOKEN` 对应日程服务的 `APP_TOKEN`。手机只输入网页口令。
2. 查看 `WEB_NODE_PROCESSORS_JSON` 和 `WEB_NODE_DEFAULTS_JSON`。示例将语音识别交给本机，日程请求转到本机 8000。尚未部署语音时将 `WEB_NODE_AUDIO_ENABLED` 设为 `false`。
3. 在网页副本的 `ambient_calendar_course` 目录使用 `~/meridian/.conda-env/bin/python -m ambient_calendar.web_node_main`，或核对 `deploy/meridian-web-node.service`。用已有的受控 HTTPS 反向代理转发整个站点到 `127.0.0.1:8002`。路径包括 `/api/`、`/static/`、`/web-node/`。不要将空口令实例交给反向代理。
4. 在手机浏览器打开该私有站点的 `/web-node/`，先选「节点」并检查连接。浏览器手册位于 `/static/web-node/guide.html`。底座、USB 扬声器和可选助手在服务器示例中默认关闭。摄像头只检测人脸存在和位置，不判断身份。使用共享空间前要考虑旁人可能看到或听到日程。

默认使用 pico.js。可在阅读 [第三方说明](../THIRD_PARTY.md) 后，于实际网页副本根目录运行以下二选一命令恢复可选模型。已有模型时可完全离线操作。脚本校验 SHA-256，遇到未知文件会停止。

```bash
python3 scripts/fetch-face-model.py --from-file /path/to/blaze_face_short_range.tflite
# 或使用固定的上游下载地址
python3 scripts/fetch-face-model.py --download
```

`scripts/open-viewfinder.py` 需要在 Mac 设置 `MERIDIAN_WEB_URL` 为自己信任的 HTTPS 源，并在 `secrets/meridian-web-node-access.txt` 单独保存网页口令。取景开启后相机画面会经过节点到达取景窗。结束会话并关闭取景即可停止分享。

## 3　语音与模型

- **语音**　示例 `deploy/meridian-whisper.service` 使用 whisper.cpp 1.8.2 的 `whisper-server` 和多语言 small 模型，监听本机 8081。自行准备二进制与模型并按实际路径修改模板。配好 `WHISPER_URL` 后再启用采音。可选静音过滤由 `WHISPER_VAD_BINARY` 和 `WHISPER_VAD_MODEL` 指定。未安装这组资源时留空模型路径。
- **模型选择**　日程服务配置项 `ENGINE` 接受 `demo` 和 `openclaw`。在完整配置下，Mac 的模型服务选择器可以在本地推理和 DeepSeek 中继间切换。日程服务使用 `ENGINE=openclaw` 时需要配置独立的网关和 hook 令牌。OpenClaw 插件只开放六项日程工具，见 [集成说明](../ambient_calendar_course/docs/INTEGRATIONS.md) 和 `deploy/meridian-gateway.service`。用独立 profile，避免覆盖个人助手。
- **本地推理**　模型主机的 Ollama 地址为 `127.0.0.1:11434`。边缘端工具经 SSH 隧道访问 `127.0.0.1:11436`。示例期望本地模型别名 `qwen3.6-27b-agent64k:latest`，可选快速核对使用 `qwen3:1.7b`。别名需对应自己的实际模型和配置。切换时核对 `quick_event.py`、`personal_memory/miner.py` 和网关模型配置。只有满足条件的一部分指令进入快速核对。
- **DeepSeek**　使用者自行在 Mac 仓库下创建权限 600 的 `secrets/deepseek.env`，只填写 `DEEPSEEK_API_KEY`。Mac 中继提交当前指令与所需的日程上下文，启用记忆后还可能附加已确认的匹配提示。真实请求可能计费。API 密钥不需要复制到 Orin 或手机。

## 4　Mac 和记忆服务

公开版 Mac 使用开发包标识 `org.example.meridian.CalendarMac`，默认连接本机 8000。连接多设备时，先在 Mac 的 SSH 配置里设置两个别名，分别验证主机指纹和自己的公钥权限。示例域名、地址和账号均需自定。

```sshconfig
Host meridian-edge
    HostName edge.example.invalid
    User nvidia
    IdentitiesOnly yes
    IdentityFile ~/.ssh/your_edge_key

Host meridian-model
    HostName model.example.invalid
    User meridianuser
    IdentitiesOnly yes
    IdentityFile ~/.ssh/your_model_key
```

Mac 设置中的示例板端目标是 `nvidia@meridian-edge`。采用不同 Linux 用户时同步修改应用和脚本中对此目标的判断。Mac 到模型主机的记忆管理通道需要可执行受信命令的独立 SSH 登录。板端模型转发使用另一把只允许定向转发的密钥。`deploy/meridian-model-ssh.service` 与 `.conf` 是供管理员审阅的可选专用入口模板，需在模型主机上分别核对来源地址、用户、密钥文件和转发目标。`deploy/meridian-ollama-tunnel.service` 是对应的板端模板。模板中的 `192.0.2.10`、`192.0.2.20` 仅为文档示例，切勿替换系统原 SSH 入口。

模型服务器只需取得 `personal_memory/` 中的程序与服务文件。将 `node.py`、`store.py`、`miner.py`、`recall.py` 放入 `~/.local/share/meridian-memory/app/`，私有根目录权限 700。核对系统 Python 3.11、Ollama 和可选的 `uconv`。`personal_memory/meridian-memory.service` 是该用户的 worker 单元。`manage` 和 `lookup` 通过 SSH 子进程运行，无需为记忆库开放 HTTP 端口。

首次创建的公开版记忆库关闭「后台整理」和「使用已确认记忆」。开启后台整理后，Mac 会同步包括历史记录在内的合格转写到自己的记忆主机，供本地模型整理。已有库沿用自己的开关。在 Mac 审核候选并主动打开取用后，DeepSeek 路径才会读取匹配提示。删除某一台机器上的日程不会自动清空另一台的记忆或备份。

## 5　硬件边界

单机模拟器和离线单元测试不需要实物。项目的真实输出适配器依赖特定 Linux 环境，公开副本默认关闭网页端的实物输出。语音适配器依赖本机 Piper、英文语音模型及 PulseAudio 工具，详见 `usb_speaker.py`。

PiPER 接收端在 `scripts/piper_base_follow.py`，共享反馈读取在 `scripts/piper_base_demo.py`，人工节奏的备选演示在 `scripts/piper_manual_demo.py`。Mac 启动器通过 `MERIDIAN_HARDWARE_OPT_IN` 单独控制实物入口，默认未开启。底层 Python 程序仍含真实控制能力。原型使用固定的 CAN 接口、用户目录和机械环境，需由现场负责人按设备规格独立审查，不能把实验室的路径与参数直接用于其他装置。仓库不提供上电自启或自动部署动作。

## 6　按设备发布

在完整仓库根目录执行以下命令生成两个源码子包，文件位于 `dist/`。两个服务共用一套后端，子包内容相同，名称分别对应两个安装目录。使用时把各自解压出的顶层目录改为 `meridian` 和 `meridian-web-node`。只运行所需的入口。

```bash
.conda-env/bin/python scripts/package-node.py
.conda-env/bin/python scripts/package-node.py --web-node
```

打包脚本使用明确文件列表，新增模块后要同步更新。它不复制运行时数据库、下载权重、Mac 端或硬件运行脚本。单独的 Mac 开发构建仍依赖仓库内的 Python 中继，公开分发时保留完整源码更方便。
