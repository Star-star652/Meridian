"""Read-only, bounded retrieval. No LLM, network requests or historical scan."""
from __future__ import annotations

from collections import defaultdict
import re

from store import PRIVATE, UNSAFE, decode

EDIT = re.compile(r"删除|删掉|取消|撤销|改到|改为|改成|改期|改名|更改|挪到|推迟|延后|调整|提前到|去掉|移到|重新安排")
QUERY = re.compile(r"有没有|有什么|查一下|汇报一下|安排吗|哪天|几点|[?？]|是否|要不要|能不能|如果|假如|假设|举例|例如|比如|不要|不用|别再|不想|不去|不开")
AS_USUAL = re.compile(r"照常|照旧|老时间|老规矩|照例|按(?:平时|惯例|原来|常规|往常)|和平时一样|按以前")
SPECIFIC = re.compile(r"[零〇一二两三四五六七八九十百\d]+[点时:：]|半小时|分钟|早上|上午|下午|晚上|凌晨|中午|明晚|明早|今晚|改|例外|这次不|不按|不照|另定")
REFERENCE = re.compile(r"上次|之前|那次|上回|当时|以前|上一个|跟.{0,6}一样")
REMINDER = re.compile(r"提醒|闹钟|提前|通知|响铃|默[认認]|静音|不用|不要|别|取消")
PRECEDES = re.compile(r"(?:和|与|跟|找|约|给|请|等|联系|叫|邀请|通知|带|同|接|见|问|是|有|喊|还有|陪|、)$")
FOLLOWS = re.compile(r"^(?:一起|开会|见面|讨论|上课|老师|教授|同学|发言|汇报|说|约|吃饭|吃午饭|吃晚饭|参加|见|来|去|要|负责|的|[，,、])")
NOT_NAME = re.compile(r"叫做|写作|名字|怎么写|不是|写成|姓什么|不要改|同音|名叫|叫啥|拼写|原文")
DIGITS = "零一二三四五六七八九"

# English voice input can have different casing and spacing from the approved
# card. Match whole words, and pass the actual spelling to replacement code.
EN_BLOCK = re.compile(
    r"\b(?:cancel|remove|delete|move|shift|change|edit|reschedule|postpone|delay|"
    r"push back|bring forward|instead|skip|replace|rename|undo|every|weekly|daily|"
    r"monthly|recurring|repeat|what|when|where|which|whether|should|if|suppose|"
    r"imagine|example|maybe|might|never|no|not|don['’]?t|won['’]?t)\b|"
    r"^\s*(?:can|could|would|do|did|is|are|will|have|has)\b", re.I)
EN_REMINDER = re.compile(
    r"\b(?:remind(?:er)?s?|notif(?:y|ication)s?|alerts?|alarms?|mute|silent|"
    r"heads[ -]up|notice|warning|ping|without|default|at the start|in advance|early|ahead|"
    r"(?:hours?|min(?:ute)?s?) before)\b", re.I)
EN_USUAL = re.compile(r"\b(?:as usual|usual (?:time|place|schedule)|as always)\b", re.I)
EN_SPECIFIC = re.compile(
    r"\b(?:at(?! (?:the )?usual)|from|until|morning|noon|afternoon|evening|tonight|midnight|minutes?|hours?)\b"
    r"|\b\d{1,2}(?::\d\d|\s*[ap]\.?m\.?)", re.I)
EN_REFERENCE = re.compile(
    r"\b(?:last time|like (?:the )?last|same as (?:before|last)|previous|as before)\b", re.I)
EN_DIGITS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen "
             "fourteen fifteen sixteen seventeen eighteen nineteen").split()
EN_TENS = {"twenty":20,"thirty":30,"forty":40,"fifty":50,"sixty":60}
EN_LEAD = re.compile(
    r"(?:(?:please |usually |always )?(?:remind me |alert me |notify me |give me (?:a )?|"
    r"(?:a |an )?(?:alert|reminder) ))?(\d{1,4}|[a-z]+(?:[ -][a-z]+)?)[ -]min(?:ute)?s?"
    r"(?: (?:before(?:hand)?|early|ahead|in advance|heads[ -]up|reminder|alert))?[.!]?", re.I)


def normalized(text):
    return " ".join(text.split()).casefold().replace("’", "'")


def match_term(text, label):
    """Return the real matched span, without matching 'presentation' in 'representation'."""
    if not isinstance(label,str) or len(label.strip())<2:
        return None
    left = r"(?<![A-Za-z0-9_])" if label[0].isascii() and label[0].isalnum() else ""
    right = r"(?![A-Za-z0-9_])" if label[-1].isascii() and label[-1].isalnum() else ""
    term = r"\s+".join(re.escape(token) for token in normalized(label).split())
    match = re.search(left + term.replace("'", "['’]") + right, text, re.I)
    return match[0] if match else None


def reminder_override(text):
    return REMINDER.search(text) or EN_REMINDER.search(text) or EN_BLOCK.search(text)


def allows_context(text):
    return not (QUERY.search(text) or EDIT.search(text) or EN_BLOCK.search(text) or
                re.search(r"每周|每个?星期|连续.{1,4}周|每隔",text))


def lead_minutes(detail):
    english = EN_LEAD.fullmatch(normalized(detail))
    if english:
        n=english[1]
        if n.isdecimal():
            minutes=int(n)
        elif n in EN_DIGITS:
            minutes=EN_DIGITS.index(n)
        elif n in EN_TENS:
            minutes=EN_TENS[n]
        else:
            pair=re.split(r"[ -]",n)
            if len(pair)!=2 or pair[0] not in EN_TENS or pair[1] not in EN_DIGITS[1:10]:
                return None
            minutes=EN_TENS[pair[0]]+EN_DIGITS.index(pair[1])
        return minutes if 1<=minutes<=1440 else None
    value = re.fullmatch(r"(?:默认|请|通常)?提前([零一二两三四五六七八九十\d]+)分钟提醒(?:我)?[。！!]?", detail)
    if not value:
        return None
    n = value[1].replace("两","二")
    if n.isdecimal():
        result=int(n)
    elif "十" in n:
        tens,ones=n.split("十",1)
        if len(tens)>1 or len(ones)>1 or (ones and ones not in DIGITS) or (tens and tens not in DIGITS):
            return None
        result=(DIGITS.index(tens) if tens else 1)*10 + (DIGITS.index(ones) if ones else 0)
    elif len(n)==1 and n in DIGITS:
        result=DIGITS.index(n)
    else:
        return None
    return result if 1<=result<=1440 else None


def person_context(text, word):
    if text.casefold().count(word.casefold())!=1 or NOT_NAME.search(text):
        return False
    left, _, right=text.partition(word)
    if word.isascii() and (re.search(r"[a-zA-Z]$",left) or re.match("[a-zA-Z]",right)):
        return False
    # Do not change a two-character prefix of a longer, different name.
    if re.match(r"^[\u3400-\u9fff](?:一起|开会|讨论|同学|老师|教授|见面|的|参加)",right.lstrip()) and not FOLLOWS.search(right.lstrip()):
        return False
    if re.search(r"\b(?:spell|spelling|pronounce|called|name is)\b",text,re.I):
        return False
    return bool(PRECEDES.search(left.rstrip()) or FOLLOWS.search(right.lstrip()) or
                re.search(r"\b(?:with|meet|invite|ask|call|contact|tell|email|join|visit)\s+$",left,re.I))


class Index:
    def __init__(self,store):
        self.store=store
        self.revision=None
        self.by_prefix={}

    def refresh(self):
        ctl=self.store.control()
        if self.revision==ctl["revision"]:
            return
        mapping=defaultdict(list)
        if ctl["enabled"]:
            for row in self.store.db.execute("SELECT * FROM cards WHERE confirmed=1"):
                card=decode(row)
                terms=[card["label"]]+card["aliases"] if card["kind"]=="person" else [card["label"]]
                for word in terms:
                    mapping[normalized(word)[:2]].append((word,card))
        self.by_prefix=mapping
        self.revision=ctl["revision"]

    def lookup(self, text, mode):
        if not isinstance(text,str) or not 2<=len(text)<=512 or mode not in ("ptt","passive"):
            return {}
        if PRIVATE.search(text) or UNSAFE.search(text):
            return {}
        self.refresh()
        matches=defaultdict(list)
        key=normalized(text)
        for pair in sorted({key[i:i+2] for i in range(len(key)-1)}):
            for word, card in self.by_prefix.get(pair,()):
                if normalized(word) in key and (matched:=match_term(text,word)):
                    matches[card["kind"]].append((matched,card))
        result={}
        names=matches["person"]
        fixes=[]
        for word,card in names:
            if word==card["label"] or not person_context(text,word):
                continue
            if normalized(word)!=normalized(card["label"]) and match_term(text,card["label"]):
                continue
            if any(word in other or other in word for other,_ in names if word!=other):
                continue
            fixes.append([word,card["label"]])
        if fixes and len(fixes)<=2:
            result["names"]=fixes
        # Never let a routine, preference or past event authorize a mutation.
        if mode!="ptt" or not allows_context(text):
            return result
        hints=[]
        usual=AS_USUAL.search(text) or EN_USUAL.search(text)
        specific=SPECIFIC.search(text) or EN_SPECIFIC.search(text)
        for kind,title in (("routine","惯例"),("event","往事"),("preference","偏好")):
            options=matches[kind]
            if len(options)!=1:
                continue
            label,card=options[0]
            detail=card["detail"]
            if kind=="routine" and (not usual or specific):
                continue
            if kind=="event" and not (REFERENCE.search(text) or EN_REFERENCE.search(text)):
                continue
            if kind=="preference":
                if reminder_override(text):
                    continue
                minutes=lead_minutes(detail)
                if minutes:
                    result["lead"]=[label,minutes]
                    continue
                if not usual or specific:
                    continue
            hints.append([title,label,detail])
        if hints:
            result["hints"]=hints[:2]
        return result
