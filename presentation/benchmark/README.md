# 离线评估

`cases.py` 定义 44 条合成指令、日程和判分条件。`evaluate.py` 调用真实日程代码和临时记忆库，比较不同的上下文选择、偏好和修改路径。`responses.json` 保存 60 个去重请求的摘要、模型方案及耗时。`results.json` 保存 84 个判分结果。多条路径可以复用同一份模型回复。

从仓库根目录运行。

```bash
.conda-env/bin/python presentation/benchmark/run.py --check
.conda-env/bin/python presentation/benchmark/run.py
.conda-env/bin/python presentation/benchmark/latency.py
```

第一条检查用例，第二条核对已记录请求和判分，第三条读取已有延迟数据。归档摘要对应采集当时的代码。源码有变动时回放会提示摘要差异，若请求内容或判分不一致，脚本会报错。重放成功说明这批历史回复仍能得到相同判分。它不能衡量今天的模型速度，也不能推断真实用户的总体准确率。

`run.py --live` 会向外部服务提交合成输入并产生费用，离线复核用不到它。`whisper/results.json` 是同一块 Orin NX 上的 CPU/GPU 测量记录。`whisper/measure.py` 和 `whisper/run.py` 用于独立硬件实验，需另备测试音频、Whisper 可执行程序、模型以及已核验的 SSH 目标。仓库不包含录音或权重。
