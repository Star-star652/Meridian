"""Small, read-only agenda requests and high-confidence English voice intents.

The transcript time, never processing time, determines the day. Personal notes
are resolved on the requesting Mac, outside this service and its transcript log.
"""
from datetime import datetime, timedelta
import json
import re
import unicodedata
from zoneinfo import ZoneInfo

from .schemas import iso


def clean(text):
    s = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    s = re.sub(r"\b([ap])\s*\.\s*m\.?", r"\1m", s)
    return re.sub(r"[\s,?.!，。？！]+", " ", s).strip()


_NEXT = re.compile(
    r"(?:what(?:'s| is) (?:up |coming (?:up )?)?next(?: for me)?(?: on (?:my|the) (?:calendar|agenda|schedule))?"
    r"|what(?:'s| is) my next (?:event|appointment|meeting|class|task)"
    r"|what (?:do i (?:have(?: to do)?|need to do)|am i (?:doing|supposed to do)|should i do) next"
    r"|what(?:'s| is) (?:left |coming up )?(?:on )?my (?:calendar|schedule|agenda)"
    r"|what do i (?:still )?have(?: (?:left|planned|scheduled|to do))?)(?: (?:for )?(?:today|tomorrow))?")
_ZH_NEXT = re.compile(r"(?:我)?(?:今天|明天)?(?:我)?(?:下面|接下来|下一项|下一件事|待会儿?|一会儿?|还有)?"
                      r"(?:还)?(?:有|要|该|需要|应该|将要|是)?(?:去)?(?:干什么|做什么|做啥|干嘛|什么安排|什么日程|哪些安排|哪些日程|什么事)(?:呢|啊|吗)?")

def brief(service, text, recorded_at):
    s = clean(text)
    en = re.sub(r"^(?:(?:hey|hi|hello) )?(?:meridian )?(?:can you tell me |could you tell me )?", "", s)
    zh = re.sub(r"^(?:你好|您好|请问|请告诉我|meridian)*", "", s.replace(" ", ""))
    english = bool(_NEXT.fullmatch(en) or en in ("what's on today", "what's on tomorrow",
        "what should i do today", "what should i do tomorrow", "what's coming up today"))
    if not english and not (_ZH_NEXT.fullmatch(zh) and re.search("今天|明天|下面|接下来|下一|待会|一会", zh)):
        return None
    zone = ZoneInfo(service.config.timezone)
    now = datetime.fromisoformat(recorded_at).astimezone(zone)
    tomorrow = "tomorrow" in en or "明天" in zh
    day = now.date() + timedelta(days=int(tomorrow))
    subset = re.match(r"what(?:'s| is) my next (\w+)", en)
    options = []
    for item in service.db.items():
        if item["status"] != "active":
            continue
        if subset:
            if item["kind"] != ("task" if subset[1] == "task" else "event"):
                continue
            if subset[1] in {"meeting","class"} and not re.search(
                    r"\b" + subset[1] + r"\b", item["title"], re.I):
                continue
        start = item.get("start_at") or item.get("due_at")
        if not start:
            continue
        start = datetime.fromisoformat(start).astimezone(zone)
        end = datetime.fromisoformat(item["end_at"]).astimezone(zone) if item.get("end_at") else None
        ongoing = end is not None and start <= now < end
        if (start.date() == day and start >= now) or (ongoing and not tomorrow):
            options.append((start, item["title"], ongoing, item["kind"]))
    options.sort()
    when = ("tomorrow" if tomorrow else "today") if english else ("明天" if tomorrow else "今天")
    result = {}
    if not options:
        line = f"No upcoming timed items {when}." if english else f"{when}没有后续定时安排。"
    else:
        start, title, current, kind = options[0]
        clock = start.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ") if english else start.strftime("%H:%M")
        if english:
            if current:
                line = f"You're scheduled for {title} right now."
            elif kind == "task":
                line = f"Your next deadline is {title}, {when} at {clock}."
            else:
                line = f"Up next, {title} at {clock} {when}."
        else:
            line = f"当前安排是{title}。" if current else f"{when} {clock}，{title}"+(" 截止。" if kind == "task" else "。")
        tied = [o for o in options if o[0] == start or o[2] and current]
        if len(tied) == 1:
            result["event_title"] = title
        else:
            line = (f"You have {len(tied)} overlapping items. Please check your calendar." if english
                    else f"同时有 {len(tied)} 项安排，请核对日历。")
    return json.dumps(dict(result, summary=line), ensure_ascii=False)


_NUMBERS = "zero one two three four five six seven eight nine ten eleven twelve".split()
_HOUR = r"(?:" + "|".join(_NUMBERS[1:]) + r"|[0-9]{1,2})(?::[0-5][0-9])?"
_PROPOSE = re.compile(
    r"(?:hey |so )?(?:should|shall|could|can) we (?:meet|(?:have|hold|schedule) (?:a |the |our )?"
    r"(?:(?P<topic>[a-z][a-z0-9'-]*(?: [a-z][a-z0-9'-]*){0,3}) )?meeting)"
    r" (?P<day>today|tomorrow|tonight)(?: (?P<period>morning|afternoon|evening|night))?"
    r" (?:from |between )?(?P<a>"+_HOUR+r")\s*(?P<ap>am|pm)?\s*(?:to|until|and|through|[-–])\s*"
    r"(?P<b>"+_HOUR+r")\s*(?P<bp>am|pm)?(?: in the (?P<tail>morning|afternoon|evening))?")

# A continuous recording may contain several speakers, even without punctuation.
# Only extract a self-contained invitation. Leave quotes, competing plans and
# replies that might reject or change it to the normal contextual planner.
_CONTEXT_RISK = re.compile(
    r'["“”‘「」]|\b(?:if|unless|suppose|imagine|hypothetically|example|instance|quote|'
    r"say|said|says|saying|ask|asked|asks|asking|repeat|pretend|instead|"
    r"cancel|reschedule|postpone|move|remind|reminder|schedule|book|"
    r"not|never|don't|cannot|can't|won't|shouldn't|wouldn't)\b|比如|例如|假设|举例|取消|改期")
_ACK = re.compile(
    r"(?:(?:oh|yeah|yes|ok(?:ay)?|sure|right) ){0,2}"
    r"(?:yeah|yes|ok(?:ay)?|sure|great|perfect|right|(?:that )?sounds good|"
    r"(?:that|it|(?P<hour>"+_HOUR+r")) works(?: for me)?)")


def _invitation(text):
    line = clean(text)
    standalone = _PROPOSE.fullmatch(line)
    if standalone:
        return standalone
    # Use the original invitation grammar rather than splitting on periods
    # (e.g. p.m.) or borrowing dates or times from a previous speaker.
    match = _PROPOSE.search(line)
    if not match or (match.start() and line[match.start()-1] not in " —–-"):
        return None
    prefix, suffix = line[:match.start()], line[match.end():]
    if _CONTEXT_RISK.search(prefix) or (suffix and not suffix.startswith(" ")):
        return None
    if suffix:
        ack = _ACK.fullmatch(suffix.strip())
        if not ack:
            return None
        if ack["hour"] and _hour_number(ack["hour"]) != _hour_number(match["a"]):
            return None
    return match


def _hour_number(value):
    hour, _, minute = value.partition(":")
    return (_NUMBERS.index(hour) if hour in _NUMBERS else int(hour)), int(minute or 0)


def hours(value, period):
    hour, minute = _hour_number(value)
    if period:
        if not 1 <= hour <= 12:
            raise ValueError
        hour = hour % 12 + (12 if period == "pm" else 0)
    elif not (13 <= hour <= 23 or hour == 0):
        raise ValueError
    return hour * 60 + minute


def proposal(text, recorded, timezone):
    match = _invitation(text)
    if not match:
        return None
    title = ((match["topic"] or "") + " meeting").strip().capitalize()
    draft = dict(title=title, kind="event", status="needs_clarification")
    daypart = match["period"] or match["tail"] or ("night" if match["day"] == "tonight" else "")
    period = {"morning":"am", "evening":"pm", "night":"pm", "afternoon":"pm"}.get(daypart, "")
    zone = ZoneInfo(timezone)
    stamp = datetime.fromisoformat(recorded).astimezone(zone)
    base = stamp.replace(hour=0,minute=0,second=0,microsecond=0) + timedelta(days=int(match["day"]=="tomorrow"))
    try:
        a = hours(match["a"], match["ap"] or period or match["bp"])
        b = hours(match["b"], match["bp"] or period or match["ap"])
    except ValueError:
        # No a.m./p.m. evidence: keep a reviewable suggestion, never guess seven in the evening.
        return dict(draft, scheduled_date=base.date().isoformat())
    if b <= a or base + timedelta(minutes=b) <= stamp:
        return None
    return dict(draft, start_at=iso(base + timedelta(minutes=a)), end_at=iso(base + timedelta(minutes=b)))


# Limit the shortcut to a fully specified relative edit of an existing event.
# All other active commands keep the selected planner. Never guess an ambiguous target.
_SHIFT = re.compile(
    r"(?:please )?(?:move|shift|push) (?:(?:my|the|our) )?(?P<day>today|tomorrow)(?:'s|s)? "
    r"(?P<title>[a-z0-9][a-z0-9 '\-]{0,70}?)"
    r"(?: at (?P<clock>"+_HOUR+r")\s*(?P<period>am|pm))?"
    r" (?:by )?(?P<amount>an|one|two|three|[123]) hours? (?P<direction>earlier|later)"
    r"(?: (?:and )?remind me (?P<lead>five|ten|fifteen|twenty|thirty|[0-9]{1,3}) minutes? (?:ahead|before|early|in advance)(?: of time)?)?")


def shift(service, text, recorded):
    ask = _SHIFT.fullmatch(clean(text))
    if not ask:
        return None, None
    zone = ZoneInfo(service.config.timezone)
    stamp = datetime.fromisoformat(recorded).astimezone(zone)
    day = stamp.date() + timedelta(days=int(ask["day"] == "tomorrow"))
    matches = []
    for item in service.db.items():
        if item["status"] != "active" or not (item.get("start_at") and item.get("end_at")):
            continue
        start = datetime.fromisoformat(item["start_at"]).astimezone(zone)
        title = clean(item["title"])
        if start.date() == day and (title == ask["title"] or title.endswith(" " + ask["title"])):
            matches.append((start, item))
    if ask["clock"]:
        try:
            minute = hours(ask["clock"], ask["period"])
        except ValueError:
            return "Please repeat the request with the original start time.", None
        matches = [(s,i) for s,i in matches if s.hour*60+s.minute == minute]
    if not matches:
        return "I couldn't find that event. Please check the date and title.", None
    if len(matches) > 1:
        options = ", ".join(s.strftime("%I:%M %p").lstrip("0") for s,_ in sorted(matches,key=lambda pair:pair[0])[:3])
        return f"Which one? I found events at {options}. Repeat the request with the original time.", None
    start, item = matches[0]
    # A partial title can help detect ambiguity, but never authorize a change.
    if clean(item["title"]) != ask["title"]:
        return "Please repeat the request with the full event title.", None
    units = {"one":1, "an":1, "two":2, "three":3}
    delta = timedelta(hours=int(units.get(ask["amount"],ask["amount"])) * (1 if ask["direction"] == "later" else -1))
    target = datetime.fromisoformat(item["start_at"]) + delta
    if target <= stamp or start <= stamp:
        return "That time has already passed. Please check the date.", None
    args = dict(item_id=item["id"], expected_version=item["version"], start_at=iso(target),
                end_at=iso(datetime.fromisoformat(item["end_at"]) + delta))
    if ask["lead"]:
        minutes = {"five":5, "ten":10, "fifteen":15, "twenty":20, "thirty":30}
        alert = target - timedelta(minutes=int(minutes.get(ask["lead"],ask["lead"])))
        if alert <= stamp:
            return "That reminder would be in the past. Please choose another time.", None
        args["remind_at"] = iso(alert)
    return "Meeting time updated.", args
