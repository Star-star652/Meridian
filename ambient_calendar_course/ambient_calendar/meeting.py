"""Capture a concrete but unconfirmed group proposal before the model queue."""
from datetime import date, datetime
import re
import unicodedata

from .schemas import iso
from .semantic import CLOCK, clock_minutes, local_weekly_time, mentioned_day

_RANGE = re.compile(rf"(?P<begin>{CLOCK})(?:一直)?(?:开会?|持续)?(?:到|至|[-—~～])(?P<end>{CLOCK})")
_GROUP = re.compile(r"我们|咱们|大家")
_MEETING = re.compile(r"开(?:一?个|一?次|一?场)?(?:例|组|周|项目)?会|碰个头")
_SKIP = re.compile(
    r"取消|改到|推迟|不[开去用]|不开了|别开|算了|不行|没空|不参加|不要记|不用记|"
    r"昨天|上周|之前|已经|原来|本来|每周|每星期|如果|假[如设]|他们|她们|他说|她说|"
    r"另外|再加|提醒|确定了|说定了|就这么定|[「“\"]"
)


def proposal(text, recorded_at, timezone):
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).translate(
        str.maketrans("開會點時兩們嗎議個後週組從說還別", "开会点时两们吗议个后周组从说还别"))
    if len(text) > 600 or _SKIP.search(text):
        return None
    group = _GROUP.search(text)
    if not group:
        return None
    prefix, clause = text[:group.start()], text[group.start():]
    if re.search(r"(?:比如说?|例如|举例|假设|他说|她说)[,。:]*$", prefix):
        return None
    if re.search(r"举例|举个例子|假定|假设|打个比方|举例说明", text):
        return None
    if re.search(r"开完会|散会后|再去|然后|之后|顺便|此外|接着|还要|提醒", clause):
        return None
    meeting = list(_MEETING.finditer(clause))
    if len(meeting) != 1 or not re.search(r"要不要|要不然?|不如|可不可以|开.{0,6}会[吗吧]|好不好", clause):
        return None
    ranges = list(_RANGE.finditer(clause))
    if len(ranges) != 1:
        return None
    span = ranges[0]
    if max(meeting[0].start()-span.end(), span.start()-meeting[0].end()) > 16:
        return None
    if re.search(CLOCK, clause[:span.start()] + clause[span.end():]):
        return None
    # A date immediately before the group belongs to this invitation. Do not
    # import a date from another topic earlier in an ambient recording.
    lead = re.search(r"(?:大?后天|[今明][天晚早]|(?:下下?|本|这)?(?:周|星期)[一二三四五六日天])(?:上午|下午|晚上|早上)?[,]?$", prefix)
    context = (lead.group() if lead else "") + clause
    periods = re.findall(r"凌晨|早上|上午|中午|下午|晚上|晚|早", (lead.group() if lead else "") + clause[:span.start()])
    try:
        first, period = clock_minutes(span["begin"], periods[-1] if periods else "")
        last, _ = clock_minutes(span["end"], period)
        if last <= first:
            return None
        day = mentioned_day(context, recorded_at, timezone)
        draft = dict(title="会议", kind="event", status="needs_clarification")
        if not day:
            draft["title"] += f"（{first//60:02}:{first%60:02}–{last//60:02}:{last%60:02}，日期待定）"
            return draft
        start = local_weekly_time(date.fromisoformat(day), first, timezone)
        end = local_weekly_time(date.fromisoformat(day), last, timezone)
        if end <= datetime.fromisoformat(recorded_at):
            return None
        return dict(draft, start_at=iso(start), end_at=iso(end))
    except (ValueError, OverflowError):
        return None
