# Google Calendar 与 OpenClaw 接入

本说明对应课程原型，官方接口文档核对日期为 **2026-11-17**。代码已通过不使用真实账号的 HTTP 边界测试；真实 Google OAuth、OpenClaw Gateway 装载及所选模型的端到端表现需在你的电脑完成下述验收。没有把模拟测试写成真实接入成功。

## 1. 先使用本地模式

先按项目 README 启动后端，使用 `ENGINE=demo`、`CALENDAR_MODE=local` 完成创建、改期、取消和提醒演示。两个外部接入可分别启用：OpenClaw 负责理解转写；Google Calendar 负责显示活动。它们不互相保管对方凭据。

Google 只投影已确定开始、结束时间的 `event`。截止任务、候选和证据保存在本地账本；不为任务编造会议时段。

## 2. Google Calendar

### 一次性授权

1. 在 Google Cloud 项目启用 **Google Calendar API**，配置 OAuth 同意屏幕；测试阶段把自己的 Google 账号加入允许的测试用户。
2. 创建 **Desktop app** 类型 OAuth client，下载 JSON 到自己的电脑，例如项目的 `secrets/google_client.json`。不要提交或上传该目录。
3. 从项目根目录执行：

```bash
python -m pip install -e ".[google]"
python scripts/google_authorize.py --client-secrets secrets/google_client.json --token-file data/google_token.json --timezone Asia/Shanghai
```

脚本在电脑浏览器中完成授权，申请单一 scope：

```text
https://www.googleapis.com/auth/calendar.app.created
```

它创建一个名为「Meridian」的**专用次级日历**，将凭据保存在本地，并仅输出 `token_file`、`calendar_id`、`timezone` 配置。scope 支持创建次级日历并管理本应用创建的日历上的活动；不申请整个账号日历的读写权限。[Google scope 定义](https://developers.google.com/workspace/calendar/api/auth)；[创建次级日历的授权范围](https://developers.google.com/workspace/calendar/api/v3/reference/calendars/insert)。

将输出值填入项目 `.env`：

```dotenv
CALENDAR_MODE=google
GOOGLE_TOKEN_FILE=data/google_token.json
GOOGLE_CALENDAR_ID=这里填脚本返回的完整次级日历ID
TIMEZONE=Asia/Shanghai
```

Windows 绝对路径可使用 `C:/.../google_token.json`。原型拒绝 `primary`、个人邮箱 ID 和不符合次级日历格式的 ID。日常后端不会创建日历。

同一 token 文件再次运行授权脚本会复用已经记录的日历。刷新失败时加 `--reauthorize`；已经存在的日历可加 `--calendar-id` 显式复用。若创建请求断网，脚本留下未确认标记，要求先在 Google Calendar 检查，避免反复创建多个空日历。

### 同步的实际语义

- 每个活动 ID 为 `ac` + 本地32位hex ID + `g` + generation。超时后重试仍使用同一个 ID；重复创建的409转为读取及条件更新。
- 用 `google_etag` 与 `If-Match` 检查并发。Google 上人工修改产生冲突时不会覆盖；界面应保留错误/待处理状态。若上次更新成功但响应丢失，重试发现目标字段已一致即可回收成功结果。[Google etag机制](https://developers.google.com/workspace/calendar/api/guides/version-resources)。
- `cancelled`、`completed`、`needs_clarification` 都撤销远端活动投影；本地历史仍保存。已经不存在的活动返回404/410视为撤销完成。取消后恢复使用新的 generation，避免复用 Google 的删除墓碑。
- 不创建 attendees，不发送会议邀请；发现受管活动被手动加了参与者时停止修改。原始转写不放入 Calendar description。
- Google 默认提醒被关闭，由本地提醒服务处理，避免两套提醒重复。只有接口成功返回，后端才将本次同步记为完成；仅本地保存、请求已发出、进入重试都不是 Google 已同步。
- 当前是本地账本向专用日历的投影，**不是所有日历的双向管理器**。没有定期拉取 Google 手工编辑；它们会在下一次相关写入时通过 etag 被发现。需要完整双向同步时再增加 syncToken 拉取与冲突界面。

### 最短真实验收

在本地界面新建一个明确时间的测试活动，等待同步状态成功并打开 Google 活动链接；改期，确认仍是一项；取消，确认远端消失。再断网创建，确认界面保持待同步/错误；联网重试，确认只出现一项。任务和候选不能伪装成已同步活动。

## 3. OpenClaw 六工具插件

### 接入范围

插件位于 `integrations/openclaw`，使用官方的 `definePluginEntry`、`api.registerTool` 和 `api.pluginConfig`；manifest 声明 `contracts.tools` 和对应 optional tool 元数据。工具的运行逻辑真实 POST 到本地后端，不包含模拟成功分支。[插件编写接口](https://docs.openclaw.ai/plugins/building-plugins)；[manifest](https://docs.openclaw.ai/plugins/manifest)。

| 工具 | 后端路径 | 作用 |
|---|---|---|
| `list_items` | `/api/tools/list_items` | 读取当前事项、版本与同步状态 |
| `create_item` | `/api/tools/create_item` | 创建活动、截止任务或候选 |
| `create_weekly_series` | `/api/tools/create_weekly_series` | 原子创建每周活动规则和稳定明细，支持持续重复、指定周数、特定周替换及提前提醒 |
| `update_item` | `/api/tools/update_item` | 修改已有事项 |
| `cancel_item` | `/api/tools/cancel_item` | 取消单项 |
| `set_reminder` | `/api/tools/set_reminder` | 调整或清除本地提醒 |

五个变更工具都必须带 `source_transcript_id`、稳定 `request_id`；修改既有事项还要 `item_id`、`expected_version`。后端核对来源记录、业务字段和版本，再落库。同一次网络重试保持 ID 与参数不变。

每周活动不限课程，也用于周会、例会和训练。`weeks:null` 表示持续每周；指定周数为1至52；`overrides` 替换某一周原时间。后续某次改期仍使用 `update_item` 的稳定 `item_id`，不要重复创建系列。完整字段与转写例句见 [每周活动输入说明](WEEKLY_SERIES.md)。

### 安装到专用 profile

参考发布版本为 **OpenClaw 2026.11.4**，Node 要满足该版本要求；本插件声明 Node 24.22.1 及以上。SDK 为实验接口，升级后重新验证。此项目没有替你安装或启动 OpenClaw。[官方版本页](https://docs.openclaw.ai/releases/2026.11.4)。

先在自己的电脑安装该版本、完成模型配置，建立专用 profile：

```bash
npm install -g openclaw@2026.11.4
openclaw --profile ambient-course onboard
openclaw --profile ambient-course agents add ambient-calendar
```

新 agent 的交互设置中使用工作区 `~/.openclaw-ambient-course/ambient-calendar-workspace`，并配置可用的模型与凭据。该创建向导要求该 profile 的 Gateway 已停止；只操作自己的课程 profile，不停止其他个人助手。可使用已配置的本地模型；若使用云端模型，转写会按该模型配置发送，不能宣称全文始终只在本机处理。[agent创建与认证](https://docs.openclaw.ai/cli/agents)。

在项目 `.env` 中配置三个不同用途的随机值：

```dotenv
APP_TOKEN=至少24字符的随机值
OPENCLAW_HOOK_TOKEN=另一个长随机值
OPENCLAW_GATEWAY_TOKEN=第三个长随机值
OPENCLAW_URL=http://127.0.0.1:18989
OPENCLAW_AGENT_ID=ambient-calendar
```

后端与插件的 `APP_TOKEN` 必须一致；后端发 webhook 使用 `OPENCLAW_HOOK_TOKEN`；网关管理认证使用独立的 `OPENCLAW_GATEWAY_TOKEN`。不要把任意一个填入转写或提交给模型。

OpenClaw 可读取启动目录的 `.env`，所以后续从项目根目录运行 Gateway。若改为系统服务，需单独配置服务环境；CLI 的环境不等于后台服务环境。[环境变量规则](https://docs.openclaw.ai/gateway/config-secrets-env)。

安装插件依赖与链接插件（均从项目根目录）：

```bash
npm install --prefix integrations/openclaw --ignore-scripts
openclaw --profile ambient-course plugins install --link ./integrations/openclaw --force
openclaw --profile ambient-course plugins enable ambient-calendar
openclaw --profile ambient-course config file
```

将 `integrations/openclaw/openclaw.dedicated.example.json` 的配置合并到上一步打印的**课程profile配置文件**，保留 onboarding 已建立的模型、provider、plugin load路径及认证信息。将 `agent_workspace/AGENTS.md` 复制到该 agent 的工作区。若该工作区已有待完成的引导，先完成引导再接收真实转写。

示例限制整个专用 Gateway 的模型工具集合，因此不要直接覆盖日常个人助手的主配置。`tools.allow` 只含六个确切工具，agent 也拒绝 shell、文件、网页、消息与管理工具；`deliver:false` 本身并不能禁止模型使用发消息工具。[工具策略](https://docs.openclaw.ai/gateway/config-tools/tool-policy)。

```bash
openclaw --profile ambient-course config validate
openclaw --profile ambient-course gateway run
```

在另一个项目根目录终端检查实际运行中的插件：

```bash
openclaw --profile ambient-course plugins inspect ambient-calendar --runtime --json
```

确认课程代理只启用了六个预期工具。实机上的课程 Gateway 使用 18989，板上原有的 Gateway 使用 18789。其他机器可在专用配置中选择空闲端口，并同步更新 `.env` 的 `OPENCLAW_URL`。

### 启用与验收

将项目 `.env` 中 `ENGINE=openclaw`，重启后端；先保持 `CALENDAR_MODE=local` 验证工具链，再启用 Google。通过应用的文字转写入口提交一条**含明确起止时间**的本人约定。检查后端记录中是否真的出现工具变更及相应事项，不以模型说“完成”代替检查。

后端向 `/hooks/agent` 发送 `agentId: "ambient-calendar"`、`deliver: false`、独立的 Bearer hook token 和 `Idempotency-Key`。HTTP200携带 `runId` 仅表示请求获接纳，不表示模型或工具完成；实际结果以本地事项和同步记录为准。当前官方接口也有 `waitForCompletion`，其 completion 仍不能替代业务工具的写入事实。[Webhook契约](https://docs.openclaw.ai/automation/cron-jobs/webhooks)。

插件后端 URL 默认loopback；跨机器需要 HTTPS 或本地隧道，拒绝非loopback明文HTTP。请求不跟随重定向；token不会通过参数或工具输出返回。模型只看到事项与工具结果，不接触 Google OAuth 文件。

## 4. 已实现的自动检查

从项目根目录：

```bash
python -m unittest discover -s tests -p test_integrations.py -v
node --experimental-strip-types --check integrations/openclaw/index.ts
```

测试使用 `httpx.MockTransport` 和假token，覆盖创建、409重试、删墓碑、版本冲突、401刷新、原始转写不上传、无邀请、网络失败不报成功；Node客户端测试验证 Bearer/参数传递、202不算完成和重试语义。它们不会访问或修改真实 Google Calendar，也没有调用收费模型。

尚需真实环境验证：Google OAuth与项目审核配置、所选OpenClaw版本的完整插件装载、实际模型工具调用正确性、电脑休眠后的提醒恢复。相关错误应呈现为未完成，不能降级成虚假的成功记录。
