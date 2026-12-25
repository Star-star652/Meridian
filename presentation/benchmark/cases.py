"""Synthetic inputs and pre-specified oracles. Times are local, 2030-04-04.
The request was recorded on April 3 at 14:00 Asia/Shanghai. Positions are
one-based update ranks among 24 items. Each request starts from a fresh state.
"""
RECORDED = "2030-04-03T14:00:00+08:00"
DAY = "2030-04-04"
FILLERS = [
    "素描课", "游泳训练", "数值分析课", "材料讲座", "观星社活动", "钢琴课", "城市漫步", "烘焙课",
    "交响乐排练", "职业咨询", "排球训练", "经济学课", "图书馆值班", "网球练习", "学生会例会", "瑜伽课",
    "摄影外拍", "实验室轮值", "法语课", "羽毛球训练", "桌游活动", "学院午餐会", "志愿者培训", "数学讨论班",
]
# All named targets start at 19:00 and end at 20:00 with a 15-minute
# reminder. When a second target exists, it is 10:00-11:00 the same day.
# A move preserves a one-hour duration and a 15-minute lead. A request to
# change just the lead must preserve the start, end and title.
# (stratum, original name, rank(s), operation, new time or lead, request)
EDITS = [
    ("outside", "项目会议", [24], "move", "20:00", "把明天的项目会议推迟一小时，提前十五分钟提醒我。"),
    ("outside", "小组答辩", [21], "cancel", None, "明天的小组答辩取消了，帮我从日程里删掉。"),
    ("outside", "物理实验", [22], "remind", 30, "明天的物理实验，提醒改为提前半小时。"),
    ("outside", "辩论训练", [23], "move", "17:30", "明天的辩论训练改到下午五点半开始，时长不变。"),
    ("outside", "读书分享会", [24], "cancel", None, "取消明天的读书分享会。"),
    ("outside", "毕业设计讨论", [22], "remind", 10, "毕业设计讨论，帮我改成提前十分钟提醒。"),
    ("outside", "模型评审", [21], "move", "20:30", "把模型评审挪到明天晚上八点半到九点半。"),
    ("outside", "编程辅导", [23], "cancel", None, "删掉明天晚上那场编程辅导。"),
    ("outside", "产品演示", [22], "remind", 45, "明天的产品演示需要提前四十五分钟提醒我。"),
    ("outside", "合唱排练", [24], "move", "18:00", "明天的合唱排练提前一小时，其他不变。"),
    ("paraphrase", "课程论文讨论会", [21], "move", "20:00", "明天讨论课程论文的会改到晚上八点开始。"),
    ("paraphrase", "校园乐队彩排", [23], "cancel", None, "把明天那个乐队的彩排取消。"),
    ("inside", "机械原理课", [1], "move", "20:00", "明天的机械原理课推迟一小时。"),
    ("inside", "电影放映", [6], "cancel", None, "帮我取消明天的电影放映。"),
    ("inside", "戏剧排练", [13], "remind", 5, "明天的戏剧排练只要提前五分钟提醒。"),
    ("inside", "校友访谈", [20], "move", "16:00", "把校友访谈改到明天下午四点到五点。"),
    ("clarify", "组会", [2, 23], "ask", None, "取消明天的组会。"),
    ("clarify", "数据分析课", [21, 24], "ask", None, "把明天的数据分析课改到下午三点。"),
    ("clarify", "社团面试", [5, 12], "ask", None, "明天的社团面试提前十分钟提醒我。"),
    ("clarify", "天文讲座", [], "ask", None, "帮我取消明天的天文讲座。"),
]
# Only this set of exact activities has a confirmed preference.
# Preparing an activity, repairing equipment or attending a different
# event does not qualify. A direct instruction always wins.
PREFERENCES = {
    "项目会议": ("提前十五分钟提醒", 15),
    "读书会": ("提前十分钟提醒", 10),
    "篮球训练": ("提前二十分钟提醒", 20),
    "设计评审": ("提前三十分钟提醒", 30),
    "英语角": ("提前五分钟提醒", 5),
}
# (stratum, accepted title fragments, start, end, expected lead, request)
CREATES = [
    ("exact", ["项目会议"], "19:00", "20:00", 15, "帮我安排明天晚上七点到八点的项目会议。"),
    ("exact", ["读书会"], "10:00", "11:00", 10, "记一下，明天上午十点到十一点有读书会。"),
    ("exact", ["篮球训练"], "16:30", "18:00", 20, "明天下午四点半到六点，篮球训练。"),
    ("exact", ["设计评审"], "14:00", "14:45", 30, "把设计评审放在明天下午两点到两点四十五分。"),
    ("exact", ["英语角"], "18:00", "19:00", 5, "我明天傍晚六点到七点参加英语角，帮我记一下。"),
    ("exact", ["项目会议"], "09:00", "09:30", 15, "明天的项目会议定在上午九点到九点半。"),
    ("exact", ["读书会"], "20:00", "21:30", 10, "请新增读书会，明晚八点到九点半。"),
    ("exact", ["设计评审"], "11:00", "12:00", 30, "记一场明天上午十一点到中午十二点的设计评审。"),
    ("paraphrase", ["项目会","项目讨论","项目例会"], "19:00", "20:00", 15, "帮我记个项目会，明晚七点到八点。"),
    ("paraphrase", ["篮球"], "16:00", "17:00", 20, "记一下，明天下午四点到五点练篮球。"),
    ("explicit", ["项目会议"], "19:00", "20:00", 5, "明晚七点到八点的项目会议，这次提前五分钟提醒。"),
    ("explicit", ["读书会"], "14:00", "15:00", 30, "明天下午两点到三点有读书会，提前半小时提醒我。"),
    ("explicit", ["英语角"], "18:00", "19:00", 15, "明天晚上六点到七点的英语角，提前一刻钟提醒我。"),
    ("explicit", ["篮球训练"], "09:00", "10:00", 10, "请安排明天上午九点到十点的篮球训练，提前十分钟通知我。"),
    ("other", ["讨论","研讨"], "15:00", "16:00", 0, "明天下午三点到四点有小组讨论，记上。"),
    ("other", ["游泳"], "17:00", "18:00", 0, "明天下午五点到六点我要去游泳。帮我排上。"),
    ("other", ["英语课"], "08:00", "09:00", 0, "明天上午八点到九点有英语课。记一下。"),
    ("other", ["观影","电影"], "20:00", "22:00", 0, "记一场观影活动，明晚八点到十点。"),
    ("overlap", ["筹备","准备"], "10:00", "11:00", 0, "帮我约明天十点到十一点的读书会筹备会。"),
    ("overlap", ["维修","检修"], "15:00", "16:00", 0, "明天下午三点到四点是篮球训练馆维修，帮我记下。"),
]
# Unpaired controls test the calendar-writing path, not report generation.
CONTROLS = [
    ("passive", "draft", "我们定好了，明天晚上七点到八点进行项目会议。"),
    ("passive", "empty", "比如说，假如明天晚上七点到八点开项目会议，那会是个例子。"),
    ("ptt", "empty", "明天晚上七点到八点我有项目会议吗？"),
    ("ptt", "empty", "昨天晚上七点到八点的项目会议已经结束了。"),
]
