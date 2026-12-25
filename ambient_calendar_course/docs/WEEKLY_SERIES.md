# Meridian 每周活动输入

周会、例会、训练和课程共用每周系列。电脑录音经 Whisper 输出文字后，进入与文字输入相同的转写处理流程；OpenClaw 调用业务工具，后端保存规则、活动明细及提醒。

## 可直接验证的演示句型

> 从下周二起，每周二上午九点开项目周会，持续一小时，共8周，第3周改到周四下午2点，提前10分钟提醒我。

这会创建8次活动，第3周替换为周四14:00–15:00，所有活动提前10分钟提醒。没有“共8周”等截止说明时，`weeks=null`，表示持续每周，后端按窗口滚动补齐，不能把当前返回的明细数量当作总次数。

> 每周五晚上七点进行力量训练，持续半小时，不用提醒。

没有明确首日时，根据转写的 `recorded_at` 找到下一个匹配星期和时刻。支持“从下周几起”和“从2026年11月23日开始”等首日表达，明确首日必须和每周星期一致。结束可以说“共8周”或“截至第八周”。特定周替换支持明确时间段；没有另说时长时继承首堂已明确时长。

> 项目周会第3周改到周五下午三点。

按标题与周次找到原明细，只修改其稳定 ID、开始和结束时间，提醒提前量保持不变。没有唯一匹配时不选择“最近一条”。

本地 demo 是有限中文规则，不是模型识别率。缺少开始时刻、上午/下午、活动名称或持续时长时只保留单条“待明确”；互相矛盾的周数、重复／越界替换周次和无效时段不创建活动。相同时间允许存在不同活动，本实现不自动裁决忙闲冲突。复杂句式应由 OpenClaw 处理，并仍受后端字段、来源和原子事务约束。

## 工具协议

`create_weekly_series` 与 `POST /api/series` 使用同一业务字段；工具额外要求可信 `source_transcript_id` 和稳定 `request_id`：

```json
{
  "title": "项目周会",
  "start_at": "2026-11-24T09:00:00+08:00",
  "end_at": "2026-11-24T10:00:00+08:00",
  "timezone": "Asia/Shanghai",
  "weeks": 8,
  "reminder_minutes_before": 10,
  "overrides": [
    {"week": 3, "start_at": "2026-12-10T14:00:00+08:00", "end_at": "2026-12-10T15:00:00+08:00"}
  ],
  "source_transcript_id": "由后端提供的真实转写编号",
  "request_id": "该转写编号:create-weekly:1"
}
```

第1周为首堂活动所在的本地自然周，从周一开始。周次和替换归属按活动开始时间判断，结束必须晚于开始，允许周日晚跨午夜至下周一；替换不能另加一条原时间活动。`reminder_minutes_before:null` 关闭提醒，0表示开始时提醒。创建失败不保留部分明细；请求重试保持同一编号与参数。后续用 `list_items` 读取 `series_id`、`week_index`、`week_start` 和最新 `version`，再对明确的一次调用 `update_item`／`cancel_item`／`set_reminder`。

## 离线验证

```bash
python -m unittest tests.test_weekly_semantics tests.test_openclaw -v
node --experimental-strip-types tests/test_weekly_plugin.cjs
```

测试通过转写 HTTP 入口模拟 ASR 文字，检查具体周次、替换时间、实际提醒记录和单次改期；插件测试核对真实定义、manifest、允许列表及 HTTP 参数。模型 API、真实麦克风和个人日历不会被调用，这些测试不代替实机语音或已安装 OpenClaw 的联调。
