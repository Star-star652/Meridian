"""Short, model-confirmed single events for the course Web Node.

Only the current utterance goes to the small Qwen on the same model-host. The
response cannot choose a tool, ID, date, duration or reminder. Ambiguity
leaves the existing OpenClaw turn untouched.
"""
import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import unicodedata
from zoneinfo import ZoneInfo

import httpx

from .schemas import iso

MODEL = "qwen3.6-27b-agent64k:latest"
FAST_MODEL = "qwen3:1.7b"
FAST_CONTEXT = 2048
TUNNEL = "http://127.0.0.1:11436"
SCHEMA = {
    "type": "object", "required": ["create", "title"], "additionalProperties": False,
    "properties": {"create": {"type": "boolean"}, "title": {"type": "string"}},
}
PROMPT = (
    "只判断是否为用户本人明确新增的单次活动。仅肯定陈述或指令且时段完整才可创建。"
    "疑问、条件、否定、举例、他人、重复安排、改期、取消、提醒、多个事项、指代或不确定均返回create=false。"
    "title取原文中活动标题的连续子串，去掉日期、时间和操作词。只返回JSON。"
)


def configured(agent):
    """Never silently select a different provider, profile or endpoint."""
    try:
        config = json.loads((Path.home() / ".openclaw-ambient-course/openclaw.json").read_text())
        agents = config["agents"]
        selected = next((v for v in agents.get("list", []) if v["id"] == agent), {})
        name = selected.get("model") or agents["defaults"]["model"]
        if isinstance(name, dict):
            name = name.get("primary")
        provider = config["models"]["providers"]["ollama"]
        return (agent == "ambient-calendar" and name == "ollama/" + MODEL
                and provider["api"] == "ollama" and provider["baseUrl"].rstrip("/") == TUNNEL)
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return False


# Restrict clock spelling before using the existing calendar time helpers.
_hour = r"(?:[01]?\d|2[0-3]|[一二两三四五六七八九]|十[一二]?)"
_min = r"(?:[0-5]?\d|十[一二三四五六七八九]?|[二三四五]十[一二三四五六七八九]?|[一二三四五六七八九])"
_clock = rf"(?:早上|上午|中午|下午|晚上|凌晨)?(?:{_hour}点(?:半|{_min}分)?|(?:[01]?\d|2[0-3]):[0-5]\d)"
_head = r"(?:请)?(?:帮我|给我|我要|我想|我)?(?:安排|添加|新增|创建|新建|记录|记下|记|在)?(?:一个|一下|一场)?(?:在|从)?"
_start = rf"{_head}(?P<day>今天|明天|后天)(?:的|我)?(?:从)?(?P<start>{_clock})"
_event = re.compile(
    _start +
    rf"(?:(?:到|至|[-—–~])(?P<end>{_clock}))?(?P<topic>.+?)"
    rf"(?P<duration>持续(?:半个?小时|(?:{_min}|60|90|120)个?(?:分钟|小时)))?"
)
_end_after_topic = re.compile(
    _start + rf"(?P<topic>.+?)(?:一直)?(?:上|开|持续)?(?:到|至)(?P<end>{_clock})"
)
_variants = str.maketrans("點時兩從後課節個場開幫請記錄續嗎誰沒別麼遲刪調詢幾會週還", "点时两从后课节个场开帮请记录续吗谁没别么迟删调询几会周还")
_exclude = re.compile(
    r"[?？否吗呢谁哪没不别每改推迟删撤]|取消|调到|调整|如何|什么|可能|如果|假如|比如|例如|"
    r"他|她|据说|重复|提醒|提前|截止|交作业|任务|上次|原来|之前|刚才|那个|这个|"
    r"另[一外]|然后|以及|并且|顺便|结束后|再|或者|闹钟|分钟后|小时后|延后|换到|挪到|周[一二三四五六日天]|"
    r"有空|查询|查看|安排了|已经|原定|冲突|空闲|假设|同学的|室友的|还有|之后|接着|分别|改成|待定"
)


def candidate(text, recorded_at, timezone):
    from .semantic import clock_minutes, local_weekly_time, number, weekly_interval

    if len(text) > 90:
        return None
    clean = re.sub(r"[\s,，、]", "", unicodedata.normalize("NFKC", text)).translate(_variants).rstrip("。.!！")
    if _exclude.search(clean) or re.search("几点|几时|何时|怎么|有无|多久|多长|讲到几点", clean):
        return None
    # Expand spoken contractions in the parser only. Keep the recording and
    # the original statement intact for the model, audit log and retry key.
    clean = re.sub(rf"^({_head})(明晚|今晚|明早|今早)(?={_hour}(?:点|:))",
                   lambda m: m[1] + m[2][0] + "天" + ("晚上" if m[2][1] == "晚" else "早上"), clean)
    # Whisper often omits 分. Do not consume the 一 in e.g. 八点一节课.
    clean = re.sub(r"(点)([0-5]\d|[二三四五]?十[一二三四五六七八九]?)(?![分\d一二三四五六七八九十])",
                   r"\1\2分", clean)
    match = _end_after_topic.fullmatch(clean) or _event.fullmatch(clean)
    if not match or bool(match["end"]) == bool(match.groupdict().get("duration")):
        return None
    topic = match["topic"]
    if not 2 <= len(topic) <= 36 or re.search(r"^\d|^[六七八九]十|今天|明天|后天|持续|[点时分:。;！!]|[0-9]月|上午|下午|晚上", topic):
        return None
    try:
        # Reject mixed or ambiguous period conventions, e.g. 下午15点 or 3点.
        for token in (match["start"], match["end"]):
            if not token:
                continue
            period = re.match(r"早上|上午|中午|下午|晚上|凌晨", token)
            if period:
                raw = token[period.end():]
                hour = re.split("[点:]", raw)[0]
                if not 1 <= number(hour) <= 12:
                    return None
        if match["end"]:
            start, period = clock_minutes(match["start"])
            end, _ = clock_minutes(match["end"], period)
        else:
            start, length, _ = weekly_interval(match["start"] + match["duration"])
            end = start + length
        if not 0 < end - start <= 12 * 60 or end >= 1440:
            return None
        anchor = datetime.fromisoformat(recorded_at).astimezone(ZoneInfo(timezone))
        day = anchor.date() + timedelta(days=("今天", "明天", "后天").index(match["day"]))
        begins = local_weekly_time(day, start, timezone)
        ends = local_weekly_time(day, end, timezone)
        if begins <= anchor or ends <= begins:
            return None
        return topic, iso(begins), iso(ends)
    except (ValueError, OverflowError):
        return None


async def try_create(service, transcript, *, transport=None):
    if (service.config.engine != "openclaw" or transcript["mode"] != "ptt"
            or not transcript.get("idempotency_key", "").startswith("web-node:") or transcript["retry_count"]):
        return False
    text = transcript["text"]
    proposal = candidate(text, transcript["recorded_at"], service.config.timezone)
    if not proposal or not configured(service.config.openclaw_agent):
        return False
    topic, start, end = proposal
    payload = {"model": FAST_MODEL, "stream": False, "think": False, "format": SCHEMA,
               "options": {"temperature": 0, "num_ctx": FAST_CONTEXT, "num_predict": 48},
               "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": text}]}
    try:
        async with asyncio.timeout(9), httpx.AsyncClient(transport=transport, trust_env=False) as client:
            reply = await client.post(TUNNEL + "/api/chat", json=payload, timeout=8.5)
            reply.raise_for_status()
            output = json.loads(reply.json()["message"]["content"])
            if output.get("create") is not True or not isinstance(output.get("title"), str):
                return False
            title = output["title"].strip()
            compact_title = re.sub(r"\s", "", unicodedata.normalize("NFKC", title))
            original = re.sub(r"\s", "", unicodedata.normalize("NFKC", text))
            if not (2 <= len(compact_title) <= 32 and compact_title in original):
                return False
            match = re.fullmatch(r"(.*?)" + re.escape(compact_title.translate(_variants)) + r"(?:课|课程)?[啊呀嗯]?", topic)
            if not match:
                return False
            # The model cannot silently omit a different owner, an exception,
            # an earlier task or an instruction embedded in the proposed title.
            if not re.fullmatch(r"(?:请)?(?:帮我|给我|我们|我)?(?:要|有|需要|想)?(?:安排|添加|新建|记录|记下)?(?:一个|一节|一次|一场|个)?(?:参加|上|开|去|进行)?", match[1]):
                return False
    except (TimeoutError, httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return False
    # A failure after entering the write must NOT trigger a second path.
    key = transcript["id"]
    service.apply_tool("create_item", dict(source_transcript_id=key, request_id=key+":0",
                       kind="event", title=title, start_at=start, end_at=end))
    return True
