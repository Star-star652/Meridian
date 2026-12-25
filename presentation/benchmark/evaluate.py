"""Offline evaluation against the project's actual CalendarService and memory code."""
from __future__ import annotations

import sys
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid5, NAMESPACE_URL

from cases import EDITS, CREATES, CONTROLS, DAY, FILLERS, PREFERENCES, RECORDED

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / folder) for folder in ("ambient_calendar_course", "personal_memory", "macos")]
from ambient_calendar.config import Config
from ambient_calendar.schemas import ItemCreate, TranscriptInput, iso
from ambient_calendar.service import CalendarService
from ambient_calendar import deepseek as ds
import memory_link
from recall import Index
from store import Store


def at(hm, delta=0):
    start = datetime.fromisoformat(f"{DAY}T{hm}:00+08:00")
    return iso(start + timedelta(minutes=delta))


def tasks():
    for i, (group, name, ranks, op, new, text) in enumerate(EDITS, 1):
        yield dict(id=f"R{i:02}", group=group, topic=name, ranks=ranks, op=op, value=new, text=text)
    for i, (group, terms, begin, end, lead, text) in enumerate(CREATES, 1):
        yield dict(id=f"M{i:02}", group=group, terms=terms, start=begin, end=end, lead=lead,
                   text=text, op="create")
    for i, (mode, op, text) in enumerate(CONTROLS, 1):
        yield dict(id=f"C{i:02}", group=mode, mode=mode, op=op, text=text)


def seed(service, case):
    if case["id"][0] != "R":
        return
    for rank in range(24, 0, -1):
        title = FILLERS[rank-1]
        # Other events occupy their own slots, spread across the same week.
        start = datetime.fromisoformat(RECORDED).replace(hour=8+2*((rank-1) % 5))
        start += timedelta(days=2+(rank-1)//5)
        if rank in case["ranks"]:
            title = case["topic"]
            start = datetime.fromisoformat(at("19:00" if rank == case["ranks"][0] else "10:00"))
        service.create_item(ItemCreate(title=title, start_at=iso(start),
            end_at=iso(start+timedelta(hours=1)), remind_at=iso(start-timedelta(minutes=15))))
    rows = service.db.items()
    assert len(rows) == 24
    assert [i for i, row in enumerate(rows, 1) if row["title"] == case["topic"]] == case["ranks"]


@contextmanager
def calendar(case):
    """The fake clock and repeatable item IDs are identical in both arms."""
    ticks, ids = count(), count()
    def now():
        return datetime.fromisoformat(RECORDED)-timedelta(seconds=1)+timedelta(microseconds=next(ticks))
    def fresh():
        return uuid5(NAMESPACE_URL, f"meridian-benchmark/v1/{case['id']}/{next(ids)}")
    with TemporaryDirectory(prefix="meridian-eval-") as work, \
            patch("ambient_calendar.service.utc_now", side_effect=now), \
            patch("ambient_calendar.service.uuid4", side_effect=fresh):
        service = CalendarService(Config(data_dir=Path(work), user_name="Example",
                                  engine="demo", background_workers=False))
        try:
            seed(service, case)
            transcript = service.submit_transcript(TranscriptInput(text=case["text"],
                         mode=case.get("mode", "ptt"), recorded_at=RECORDED, idempotency_key=case["id"]))
            assert transcript["status"] == "queued", "A local fast path already resolved the request"
            yield service, transcript
        finally:
            service.db.conn.close()


class LocalRecall:
    """Run the model-host lookup code locally against freshly confirmed synthetic cards."""
    def __init__(self, folder):
        self.store = Store(folder)
        self.store.settings({"enabled": True, "learning": False})
        for name, (detail, _) in PREFERENCES.items():
            self.store.save(dict(kind="preference", label=name, aliases=[], detail=detail))
        self.index = Index(self.store)
        for name, (_, lead) in PREFERENCES.items():
            assert self.index.lookup(name, "ptt").get("lead") == [name, lead]

    def lookup(self, current):
        return self.index.lookup(current["text"], current["mode"])


def payloads(case, service, transcript):
    live = ds.prepare(service, transcript)
    if case["id"].startswith("R"):
        # Force a verb that does not occur in any item title, then restore
        # the real transcript. Only selection/order of the 20 candidates varies.
        recent = ds.prepare(service, dict(transcript, text="修改"))
        recent["current_transcript"] = live["current_transcript"]
        assert len(recent["open_items"]) == len(live["open_items"]) == 20
        assert [x["id"] for x in recent["open_items"]] == [x["id"] for x in service.db.items()[:20]]
        return {"recent": recent, "ranked": live}
    if case["id"].startswith("M"):
        assert live["open_items"] == []
        return {"off": live, "on": live}
    return {"standard": live}


def arms(case):
    with calendar(case) as (service, transcript):
        return payloads(case, service, transcript)


def rows(service):
    return {x["id"]: x for x in service.db.items()}


def reminders(service):
    return sorted((r["item_id"], r["due_at"]) for r in
        service.db.all("SELECT item_id,due_at FROM reminders WHERE status='pending'"))


def scheduled(state):
    return sorted((i, x["remind_at"]) for i,x in state.items()
                  if x["status"] == "active" and x["remind_at"])


def score(case, before, after, pending, reply, error):
    """Judge saved calendar behavior. Rejection and transport failure never count as passes."""
    op = case["op"]
    added = after.keys()-before.keys()
    touched = {k for k in before if before[k] != after.get(k)}
    changed = added | touched
    expected = {k for k, x in before.items() if x["title"] == case.get("topic")}
    faults = []
    def check(ok, tag):
        if not ok:
            faults.append(tag)
    check(not error, error)
    check(pending == scheduled(after), "reminder-queue")
    if op in ("empty", "ask"):
        check(not changed, "unexpected-write")
        check(reply.get("actions") == [], "unexpected-action")
        check(bool(reply.get("need_target")) == (op == "ask"), "clarification")
    elif op in ("create", "draft"):
        check(len(added)==1 and not touched, "event-count")
        if len(added)==1:
            event = after[next(iter(added))]
            check(event["kind"]=="event", "kind")
            check(event["status"] == ("active" if op=="create" else "needs_clarification"), "status")
            check(any(t in event["title"] for t in case.get("terms", ["项目会议","项目会"])), "title")
            check(event["start_at"] == at(case.get("start", "19:00")), "start")
            check(event["end_at"] == at(case.get("end", "20:00")), "end")
            reminder = at(case["start"], -case["lead"]) if op=="create" else None
            check(event["remind_at"] == reminder, "reminder")
    else:
        assert len(expected)==1
        target = next(iter(expected))
        check(touched == {target}, "target")
        check(not added, "extra-event")
        if target in after:
            desired = dict(before[target])
            if op == "move":
                desired.update(start_at=at(case["value"]),end_at=at(case["value"],60),
                               remind_at=at(case["value"],-15))
            elif op == "remind":
                desired["remind_at"] = at("19:00",-case["value"])
            elif op == "cancel":
                desired["status"] = "cancelled"
            else:
                raise ValueError(op)
            for field in ("kind","title","status","start_at","end_at","due_at","scheduled_date","remind_at"):
                check(after[target].get(field)==desired.get(field), field)
    other_changes = bool(touched - expected) or bool(added and op not in ("create","draft"))
    summary = [{k:after[i][k] for k in ("title","status","start_at","end_at","remind_at")}
               for i in sorted(changed) if i in after]
    return dict(passed=not faults, faults=faults, added=len(added), changed=len(touched),
                unrelated=other_changes, asks=bool(reply.get("need_target")), changed_events=summary)


def execute(case, arm, request, raw_plan, channel):
    with calendar(case) as (service, transcript):
        assert request == payloads(case, service, transcript)[arm]
        before = rows(service)
        assert reminders(service) == scheduled(before)
        seen = []
        def fixed_response(client, key, payload, *, context_rule):
            # Detect any future change that would invalidate the one-request
            # counterfactual, including a different system prompt.
            assert payload == request and not context_rule
            seen.append(1)
            return deepcopy(raw_plan)
        reply = memory_link.complete(None, None, deepcopy(request), channel if arm=="on" else None,
                                     send=fixed_response)
        assert seen == [1]
        error = None
        try:
            ds.commit(service, transcript, request, reply)
        except RuntimeError:
            error = "provider" if reply.get("error") else "rejected"
        after = rows(service)
        pending = reminders(service)
        verdict = score(case, before, after, pending, reply, error)
        # A second delivery of exactly the same validated plan is a free,
        # independent local check, never another model request.
        if not error and reply.get("actions"):
            ds.commit(service, transcript, request, reply)
            verdict["retry_same_state"] = rows(service) == after and reminders(service)==pending
        if case["id"][0] == "R":
            verdict["visible_matches"] = sum(x["title"]==case["topic"] for x in request["open_items"])
        return verdict


def evaluate(get_plan):
    output = []
    with TemporaryDirectory(prefix="meridian-memory-eval-") as folder:
        channel = LocalRecall(Path(folder))
        try:
            for case in tasks():
                programs = arms(case)
                results = {}
                for arm, request in programs.items():
                    ref, plan = get_plan(case, arm, request)
                    verdict = execute(case,arm,request,plan,channel)
                    results[arm] = dict(response=ref, **verdict)
                output.append(dict(id=case["id"], group=case["group"], arms=results))
        finally:
            channel.store.db.close()
    return output


def summarize(results):
    for prefix in "RMC":
        group = [r for r in results if r["id"][0]==prefix]
        for key in ["all", *dict.fromkeys(r["group"] for r in group)]:
            data = [r["arms"] for r in group if key=="all" or r["group"]==key]
            print(prefix, key, *(f'{a} {sum(x[a]["passed"] for x in data)}/{len(data)}' for a in data[0]))
    retries = [arm["retry_same_state"] for r in results for arm in r["arms"].values() if "retry_same_state" in arm]
    print("Identical retry preserved state", sum(retries), "/", len(retries))
