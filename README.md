# Meridian

Meridian 是一个带有记忆功能的日程应用。交谈中提到的安排可以先进入待确认列表，谈妥后再写入日历。已经确认的偏好可以影响下一次提醒。

例如，先确认「读书会提前十分钟提醒」。下次说「周六下午三点有读书会」时，匹配到这条偏好就可以设为 14:50 提醒。说「这次提前半小时」时，以本次指定的时间为准。

## 在一台电脑上试用

从仓库根目录运行。需要 Conda，首次安装依赖时需要网络。`environment.macos.yml` 记录了 Apple Silicon 环境快照。安装脚本在各平台上使用 `environment.yml`创建仓库内的 `.conda-env`，安装 Python 依赖及插件的 Node 依赖，并从示例创建本地配置。

```bash
./scripts/setup.sh
./scripts/run.sh
```

在 [本地日程界面](http://127.0.0.1:8000/) 输入文字或手动建立事项。初始为 `demo` 引擎、本地 SQLite 和关闭的采音。这个入口可以体验日程操作。完整的语音和记忆演示需要另外接入模型。

在另一个终端运行以下命令，打开 [手机交互模拟器](http://127.0.0.1:8766/simulation/)。它用临时日程、合成语音标记和模拟人脸位置演示唤醒、播报和转向意图。关闭进程后结束本轮模拟。

```bash
.conda-env/bin/python scripts/preview-companion.py
```

macOS 13 及以上安装 Xcode 命令行工具后，可以在本地服务运行时构建原生界面。开发构建位于 `macos/build/Meridian.app`。保持这个目录位置，模型中继会从这里查找项目环境。

```bash
./macos/build.sh
open macos/build/Meridian.app
```

## 设备怎样协作

```mermaid
flowchart LR
  Mac["Mac · SwiftUI"] <-->|SSH| Core
  Phone["手机浏览器 · 人脸检测"] <-->|HTTPS| Web
  subgraph Edge["Orin NX / Linux"]
    Web["Web Node"] <--> Core["日程服务 · SQLite"]
    Web --> ASR["Whisper"]
    Core --> ASR
    Core --> Gateway["OpenClaw"]
    Web -.-> Output["可选 · 语音与底座"]
  end
  Core <-->|SSH 会话| Bridge["Mac · 模型中继"]
  Bridge --> Cloud["DeepSeek"]
  subgraph Server["自有模型服务器"]
    Memory["记忆服务 · SQLite"] --> Model["Ollama"]
  end
  Gateway --> Model
  Mac -->|授权后导入| Memory
  Bridge <-->|已确认的匹配提示| Memory
```

日程服务保存事件和会话状态。规则负责处理可以明确判断的输入，复杂指令交给选定的模型路径。Mac 中继可连接 DeepSeek，也可以选择由 OpenClaw 协调的本地推理。记忆服务在模型主机上异步整理候选，用户确认后才可供检索。两个数据库分开管理。

| 要看什么 | 从哪里读 |
| --- | --- |
| 日程状态、修改、提醒与重复安排 | [服务](ambient_calendar_course/ambient_calendar/service.py) · [语义分流](ambient_calendar_course/ambient_calendar/semantic.py) · [周重复](ambient_calendar_course/docs/WEEKLY_SERIES.md) |
| Mac 端、日历、Obsidian | [SwiftUI 源码](macos/Sources/CalendarMac/) · [记忆中继](macos/memory_link.py) |
| 手机、浏览器检测与跟随 | [网页](ambient_calendar_course/ambient_calendar/static/web-node/) · [接收端](ambient_calendar_course/ambient_calendar/base_follow.py) |
| 记忆提取、确认、召回 | [记忆服务](personal_memory/) |
| 工具调用和部署 | [OpenClaw 插件](ambient_calendar_course/integrations/openclaw/) · [分设备部署](docs/DEPLOYMENT.md) |
| 实验设计和结果 | [离线评估](presentation/benchmark/) · [测试](ambient_calendar_course/docs/TESTING.md) |

## 复现实验

```bash
.conda-env/bin/python presentation/benchmark/run.py
```

默认回放 44 个合成场景，涵盖 84 个对照项。回放读取历史模型结果，核对当前实现得出的判分。它不发起付费调用。实验时的源码摘要保留在原数据里，公开版本出现版本差异提示属于预期。

## 部署与隐私

这套源码可以分设备运行。先完成本地试用，再按 [部署说明](docs/DEPLOYMENT.md) 选择语音、模型、手机、记忆或硬件模块。使用合成数据调试，并在开启录音和同步前取得相关人员的同意。数据库、令牌、个人记录、设备身份及大模型权重由使用者管理。

第三方程序、模型及许可证见 [THIRD_PARTY.md](THIRD_PARTY.md)。
