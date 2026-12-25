"""Business rules: model calls propose changes; this service owns state and side effects."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
import hashlib
import json
import logging
import re
from zoneinfo import ZoneInfo
from pathlib import Path
from uuid import UUID, uuid4, uuid5

from .audio import SpeechLanguage, is_subtitle_boilerplate
from .config import Config
from .db import Database, encode
from .schemas import ItemCreate, ItemPatch, TranscriptInput, WeeklySeriesCreate, iso, utc_now
from .series import WeeklyPlan

log = logging.getLogger(__name__)


class Problem(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class CalendarService:
    def __init__(self, config: Config):
        self.config = config.validate()
        self.db = Database(config.data_dir / "calendar.sqlite3")
        self.audio = None
        self.google = None
        self.tasks: list[asyncio.Task] = []
        self.sync_lock = asyncio.Lock()
        self.last_error = ""
        self.led_error = ""
        self.led_task = None
        self.next_series_refresh = utc_now()

    async def start(self):
        from .audio import AudioService
        self.refresh_series()
        self._interrupt_audio_uploads()
        self.audio = AudioService(self.config.audio, self.accept_audio, self.audio_upload_status)
        await self.audio.start()
        if self.config.calendar_mode == "google":
            from .google_calendar import GoogleCalendar
            self.google = GoogleCalendar({
                "token_file": self.config.google_token_file,
                "calendar_id": self.config.google_calendar_id,
                "timezone": self.config.timezone,
            })
        # A process can stop after local commits but before acknowledging a turn.
        # Stable per-transcript tool request IDs make replay harmless.
        self.db.execute("UPDATE transcripts SET status='queued' WHERE status='processing'")
        if self.config.background_workers:
            self.tasks = [
                asyncio.create_task(self._transcript_loop(), name="transcripts"),
                asyncio.create_task(self._reminder_loop(), name="reminders"),
                asyncio.create_task(self._sync_loop(), name="calendar-sync"),
            ]

    async def stop(self):
        if self.audio:
            await self.audio.stop()
        self._interrupt_audio_uploads()
        for task in self.tasks:
            task.cancel()
        if self.led_task and not self.led_task.done():
            self.led_task.cancel()
            self.tasks.append(self.led_task)
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.google and hasattr(self.google, "aclose"):
            await self.google.aclose()
        self.db.close()

    def _interrupt_audio_uploads(self):
        self.db.execute("""UPDATE browser_audio_requests SET status='interrupted',
            error='服务停止，未完成音频需用原 request_id 重传', updated_at=?
            WHERE status IN ('queued','processing')""", (iso(utc_now()),))

    async def audio_upload_status(self, request_id, status, error):
        self._set_audio_upload_status(request_id, status, error)

    def _set_audio_upload_status(self, request_id, status, error):
        self.db.execute("UPDATE browser_audio_requests SET status=?,error=?,updated_at=? WHERE request_id=?",
                        (status, error, iso(utc_now()), request_id))

    async def accept_audio(self, text, mode, recorded_at, request_id=None):
        with self.db.transaction():
            if text:
                key = "browser-audio:" + request_id if request_id else "audio-" + uuid4().hex
                self.submit_transcript(TranscriptInput(text=text, mode=mode, recorded_at=recorded_at,
                                                      idempotency_key=key))
            if request_id:
                self._set_audio_upload_status(request_id, "transcribed" if text else "empty",
                                              "" if text else "未识别到文字，请检查录音或重新录制")

    def submit_browser_audio(self, data, mode, recorded_at, request_id, language: SpeechLanguage = "zh"):
        from .audio import browser_audio_segment
        if not self.audio:
            raise Problem("音频服务未启动", 503)
        try:
            self.audio.require_browser_input()
            request_id = str(UUID(str(request_id)))
            recorded_at = iso(recorded_at)
            segment = browser_audio_segment(data, mode, recorded_at, request_id, language)
        except RuntimeError as exc:
            raise Problem(str(exc), 503) from exc
        except (ValueError, OverflowError) as exc:
            raise Problem(str(exc), 422) from exc
        # Keep pre-upgrade Chinese receipts valid, including interrupted uploads.
        prefix = b"" if language == "zh" else language.encode() + b"\0"
        fingerprint = hashlib.sha256(prefix + mode.encode() + b"\0" + recorded_at.encode() + b"\0" + data).hexdigest()
        with self.db.transaction():
            previous = self.db.one("SELECT * FROM browser_audio_requests WHERE request_id=?", (request_id,))
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise Problem("同一个 request_id 不能对应不同音频、语言、模式或录制时间", 409)
                if previous["status"] in {"transcribed", "empty"} or self.audio.browser_request_pending(request_id):
                    return {"accepted": True, "request_id": request_id,
                            "duplicate": True, "status": previous["status"]}
            now = iso(utc_now())
            self.db.execute("""INSERT INTO browser_audio_requests
                (request_id,fingerprint,mode,recorded_at,status,error,created_at,updated_at)
                VALUES(?,?,?,?,'queued','',?,?) ON CONFLICT(request_id) DO UPDATE SET
                status='queued',error='',updated_at=excluded.updated_at""",
                (request_id, fingerprint, mode, recorded_at, now, now))
            try:
                self.audio.enqueue_browser(segment)
            except asyncio.QueueFull as exc:
                raise Problem(str(exc), 429) from exc
        return {"accepted": True, "request_id": request_id, "status": "queued"}

    def submit_transcript(self, incoming: TranscriptInput):
        with self.db.transaction():
            old = self.db.one("SELECT * FROM transcripts WHERE idempotency_key=?", (incoming.idempotency_key,))
            if old:
                if old["text"] != incoming.text or old["mode"] != incoming.mode:
                    raise Problem("同一个请求编号不能对应不同的语句", 409)
                return old
            now = iso(utc_now())
            recorded = incoming.recorded_at or now
            local_result = ""
            related = None
            relation = None
            if incoming.mode == "passive":
                normalized = re.sub(r"[\s，。！？,.!?]+", "", incoming.text).casefold()
                if is_subtitle_boilerplate(incoming.text):
                    local_result = "疑似字幕署名或视频片尾语，已跳过日程分析"
                    relation = "subtitle_noise"
                elif normalized in {"谢谢", "謝謝", "谢谢大家", "謝謝大家", "嗯", "呃", "哦",
                                    "thanks", "thankyou", "thankyousomuch", "thankyouverymuch",
                                    "thankyoueveryone", "um", "uh"}:
                    local_result = "独立语气词或致谢，已保留原文"
                else:
                    # Compare consecutive ambient clips even if a deliberate PTT correction intervened.
                    prior = self.db.one("""SELECT id,text,recorded_at,related_transcript_id,relation,status FROM transcripts WHERE mode='passive'
                        AND recorded_at<=? ORDER BY recorded_at DESC, rowid DESC LIMIT 1""", (recorded,))
                    if prior and prior["status"] != "error" and normalized and re.sub(r"[\s，。！？,.!?]+", "", prior["text"]).casefold() == normalized:
                        stamp = datetime.fromisoformat(recorded)
                        earlier = datetime.fromisoformat(prior["recorded_at"])
                        zone = ZoneInfo(self.config.timezone)
                        if stamp-earlier <= timedelta(seconds=60) and stamp.astimezone(zone).date() == earlier.astimezone(zone).date():
                            local_result = "与上一段常开转写相同，已保留原文"
                            related = prior["related_transcript_id"] if prior["relation"] == "repeat" else prior["id"]
                            relation = "repeat"
            from . import voice_intent
            draft = change = None
            if incoming.mode == "ptt":
                readout = voice_intent.brief(self, incoming.text, recorded)
                if readout:
                    relation, local_result = "agenda_read", readout
                else:
                    reply, change = voice_intent.shift(self, incoming.text, recorded)
                    if reply:
                        relation, local_result = ("time_shift" if change else "target_check"), reply
            if not local_result and incoming.mode == "passive":
                from .meeting import proposal
                draft = (voice_intent.proposal(incoming.text, recorded, self.config.timezone)
                         or proposal(incoming.text, recorded, self.config.timezone))
                if draft:
                    local_result = "会议提议已放入待明确"
            count = self.db.one("SELECT COUNT(*) AS n FROM transcripts WHERE status IN ('queued','processing')")["n"]
            if count >= 100 and not local_result:
                raise Problem("待处理语句已满，请等待或检查 OpenClaw 连接", 429)
            identifier = uuid4().hex
            self.db.execute("""INSERT INTO transcripts(id,text,mode,recorded_at,status,idempotency_key,created_at,result,finished_at,related_transcript_id,relation)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (identifier, incoming.text, incoming.mode,
                recorded, "processed" if local_result else "queued", incoming.idempotency_key, now,
                local_result, now if local_result else None, related, relation))
            if change:
                self.apply_tool("update_item", dict(change, source_transcript_id=identifier,
                                request_id=identifier + ":0"))
            if draft:
                if draft.get("start_at") and any(
                    item["status"] == "active" and item["start_at"] == draft["start_at"]
                    and item["end_at"] == draft["end_at"]
                    and (item["title"].casefold() == draft["title"].casefold()
                         or ("会" in draft["title"] and "会" in item["title"]))
                    for item in self.db.items()
                ):
                    local_result = "同一时段已有会议，未重复添加"
                else:
                    self.apply_tool("create_item", dict(draft, source_transcript_id=identifier,
                                    request_id=identifier + ":0"), infer_day=False)
                self.db.execute("UPDATE transcripts SET result=? WHERE id=?", (local_result, identifier))
            return self.db.one("SELECT * FROM transcripts WHERE id=?", (identifier,))

    def get_item(self, item_id):
        item = self.db.item(item_id)
        if item is None:
            raise Problem("事项不存在", 404)
        return item

    def _record(self, action, before, after, summary):
        self.db.execute("""INSERT INTO history(id,item_id,action,summary,before_json,after_json,created_at)
                           VALUES(?,?,?,?,?,?,?)""",
                        (uuid4().hex, after["id"], action, summary,
                         encode(before) if before else None, encode(after), iso(utc_now())))

    def _save(self, item, before=None, action="update", summary="修改事项"):
        now = iso(utc_now())
        if before and self.config.calendar_mode == "google" and before["kind"] == "event" and (
            item.get("calendar_generation") != before.get("calendar_generation")
        ):
            retired = dict(before, status="cancelled")
            key = f"{before['id']}:{before.get('calendar_generation', 0)}"
            self.db.execute("INSERT OR IGNORE INTO retired_events(key,item_id,data,retry_at) VALUES(?,?,?,?)",
                            (key, before["id"], encode(retired), now))
        item["version"] = before["version"] + 1 if before else 1
        item["updated_at"] = now
        item["sync_error"] = ""
        item["sync_attempts"] = 0
        item["sync_after"] = now
        item["sync_status"] = "pending" if (
            self.config.calendar_mode == "google" and item["kind"] == "event" and
            (item["status"] != "needs_clarification" or item.get("google_event_id"))
        ) else "local_only"
        old_schedule = (before.get("remind_at"), before["status"]) if before else None
        new_schedule = (item.get("remind_at"), item["status"])
        schedule_changed = not before or new_schedule != old_schedule
        if schedule_changed:
            item["reminder_generation"] = (before.get("reminder_generation", 0) if before else 0) + 1
            self.db.execute("UPDATE reminders SET status='cancelled' WHERE item_id=? AND status='pending'", (item["id"],))
            if item["status"] == "active" and item.get("remind_at"):
                reminder_id = f"{item['id']}:{item['reminder_generation']}"
                self.db.execute("INSERT INTO reminders(id,item_id,generation,due_at,status) VALUES(?,?,?,?,?)",
                                (reminder_id, item["id"], item["reminder_generation"], item["remind_at"], "pending"))
        self.db.save_item(item)
        self._record(action, before, item, summary)
        return item

    def create_item(self, incoming: ItemCreate, *, default_reminder: bool = True):
        data = incoming.model_dump()
        with self.db.transaction():
            # Exact same structured event heard twice must not create a second event.
            for old in self.db.items():
                if old["status"] in {"active", "needs_clarification"} and all(
                    old.get(k) == data.get(k) for k in ("kind", "title", "start_at", "end_at", "due_at", "scheduled_date", "status")
                ):
                    return old
            target = data["start_at"] if data["kind"] == "event" else data["due_at"]
            if default_reminder and target and data["status"] == "active" and not data["remind_at"]:
                data["remind_at"] = target
            offset = 0
            if target and data["remind_at"]:
                offset = (datetime.fromisoformat(target) - datetime.fromisoformat(data["remind_at"])).total_seconds()
            elif not default_reminder and not data["remind_at"]:
                offset = None
            item = dict(data, id=uuid4().hex, created_at=iso(utc_now()),
                        reminder_offset_seconds=offset, reminder_generation=0,
                        calendar_generation=0, google_event_id=None, google_event_url=None, google_etag=None)
            return self._save(item, action="create", summary="新建：" + item["title"])

    def _series_summary(self, row):
        definition = json.loads(row["definition_json"])
        return {"series_id": row["id"], "title": definition["title"],
                "timezone": definition["timezone"], "weeks": definition["weeks"],
                "ended_from_week": row["ended_from_week"], "error": row["last_error"]}

    def _series_response(self, series_id):
        row = self.db.one("SELECT * FROM weekly_series WHERE id=?", (series_id,))
        result = self._series_summary(row)
        result["items"] = sorted((item for item in self.db.items() if item.get("series_id") == series_id),
                                 key=lambda item: item["week_index"])
        return result

    def _create_occurrence(self, series_id, incoming, occurrence):
        identifier = uuid5(UUID(series_id), str(occurrence["week_index"])).hex
        # An already moved, cancelled or completed occurrence must never be
        # reset by a rolling fill, even if it moved outside its original week.
        previous = self.db.item(identifier)
        if previous:
            return previous
        data = ItemCreate(title=incoming.title, start_at=occurrence["start_at"],
            end_at=occurrence["end_at"], remind_at=occurrence["remind_at"],
            source_text=incoming.source_text, source_transcript_id=incoming.source_transcript_id).model_dump()
        item = dict(data, **{k: v for k, v in occurrence.items() if k not in data},
                    id=identifier, series_id=series_id, series_timezone=incoming.timezone,
                    series_weeks=incoming.weeks, created_at=iso(utc_now()),
                    reminder_offset_seconds=(incoming.reminder_minutes_before * 60
                                             if incoming.reminder_minutes_before is not None else None),
                    reminder_generation=0, calendar_generation=0,
                    google_event_id=None, google_event_url=None, google_etag=None)
        return self._save(item, action="create", summary=f"新建每周活动（第 {item['week_index']} 周）：" + item["title"])

    def create_weekly_series(self, incoming: WeeklySeriesCreate, *, request_scope="manual"):
        try:
            plan = WeeklyPlan(incoming)
            definition = plan.definition()
        except (ValueError, OverflowError) as exc:
            raise Problem(str(exc), 422) from exc
        digest = hashlib.sha256(encode(definition).encode()).hexdigest()
        request_hash = hashlib.sha256(encode(dict(definition, source_text=incoming.source_text,
            source_transcript_id=incoming.source_transcript_id)).encode()).hexdigest()
        key = encode([request_scope, incoming.request_id])
        with self.db.transaction():
            prior = self.db.one("SELECT * FROM series_requests WHERE key=?", (key,))
            if prior:
                if prior["request_hash"] != request_hash:
                    raise Problem("请求编号已被用于不同的每周活动", 409)
                return self._series_response(prior["series_id"])
            existing = self.db.one("SELECT id FROM weekly_series WHERE definition_hash=?", (digest,))
            if existing:
                series_id = existing["id"]
            else:
                # Validate the complete finite series / rolling window before
                # the first write. A failure cannot leave partial reminders.
                try:
                    occurrences = [plan.occurrence(week) for week in plan.indices(utc_now())]
                except (ValueError, OverflowError) as exc:
                    raise Problem(str(exc), 422) from exc
                series_id = uuid4().hex
                self.db.execute("""INSERT INTO weekly_series
                    (id,definition_hash,definition_json,created_at) VALUES(?,?,?,?)""",
                    (series_id, digest, encode(incoming.model_dump()), iso(utc_now())))
                for occurrence in occurrences:
                    self._create_occurrence(series_id, incoming, occurrence)
            self.db.execute("INSERT INTO series_requests(key,request_hash,series_id) VALUES(?,?,?)",
                            (key, request_hash, series_id))
            return self._series_response(series_id)

    def refresh_series(self, now=None):
        now = now or utc_now()
        created = 0
        with self.db.transaction():
            for row in self.db.all("SELECT * FROM weekly_series"):
                incoming = WeeklySeriesCreate(**json.loads(row["definition_json"]))
                if incoming.weeks is not None:
                    continue
                errors = []
                plan = WeeklyPlan(incoming)
                for week in plan.indices(now):
                    if row["ended_from_week"] is not None and week >= row["ended_from_week"]:
                        continue
                    identifier = uuid5(UUID(row["id"]), str(week)).hex
                    if self.db.item(identifier):
                        continue
                    try:
                        occurrence = plan.occurrence(week)
                    except (ValueError, OverflowError) as exc:
                        errors.append(str(exc))
                        continue
                    self._create_occurrence(row["id"], incoming, occurrence)
                    created += 1
                self.db.execute("UPDATE weekly_series SET last_error=? WHERE id=?",
                                ("；".join(errors)[:1200], row["id"]))
        self.next_series_refresh = now + timedelta(hours=1)
        return created

    def end_weekly_series(self, series_id, from_week):
        if isinstance(from_week, bool) or not isinstance(from_week, int) or not 1 <= from_week <= 2147483647:
            raise Problem("from_week 必须是 1 到 2147483647 之间的整数", 422)
        with self.db.transaction():
            row = self.db.one("SELECT * FROM weekly_series WHERE id=?", (series_id,))
            if row is None:
                raise Problem("每周活动不存在", 404)
            cutoff = min(from_week, row["ended_from_week"] or from_week)
            # An end operation only truncates; repeating it cannot reopen a rule.
            self.db.execute("UPDATE weekly_series SET ended_from_week=?,last_error='' WHERE id=?", (cutoff, series_id))
            for item in self.db.items():
                if (item.get("series_id") == series_id and item["week_index"] >= cutoff
                        and item["status"] in {"active", "needs_clarification"}):
                    self.end_item(item["id"], item["version"], "cancelled")
            return self._series_response(series_id)

    def update_item(self, item_id, incoming: ItemPatch, *, action="update", source_text=None):
        with self.db.transaction():
            before = self.get_item(item_id)
            if before["version"] != incoming.expected_version:
                raise Problem("事项已被修改，请刷新后重试", 409)
            if before["status"] in {"cancelled", "completed"}:
                raise Problem("已结束的事项请通过最近操作的撤销恢复", 409)
            changes = incoming.model_dump(exclude_unset=True)
            changes.pop("expected_version")
            if changes.get("title", "ok") is None or changes.get("status", "active") is None:
                raise Problem("标题和状态不能设为空")
            item = dict(before, **changes)
            if before["status"] == "needs_clarification" and item["status"] == "active" and before.get("google_event_id"):
                item["calendar_generation"] = before.get("calendar_generation", 0) + 1
                item["google_event_id"] = item["google_event_url"] = item["google_etag"] = None
            if source_text:
                item["source_text"] = source_text
            validation = {k: item.get(k) for k in ItemCreate.model_fields}
            ItemCreate(**validation)
            target = item["start_at"] if item["kind"] == "event" else item["due_at"]
            previous_target = before["start_at"] if before["kind"] == "event" else before["due_at"]
            if "remind_at" in changes:
                item["reminder_offset_seconds"] = (
                    (datetime.fromisoformat(target) - datetime.fromisoformat(item["remind_at"])).total_seconds()
                    if target and item["remind_at"] else None)
            elif target != previous_target or (before["status"] != "active" and item["status"] == "active"):
                offset = item.get("reminder_offset_seconds")
                item["remind_at"] = iso(datetime.fromisoformat(target) - timedelta(seconds=offset or 0)) if target and offset is not None else None
            return self._save(item, before, action, ("调整提醒：" if action == "reminder" else "修改：") + item["title"])

    def end_item(self, item_id, expected_version, status):
        with self.db.transaction():
            before = self.get_item(item_id)
            if expected_version != before["version"]:
                raise Problem("事项已被修改，请刷新后重试", 409)
            if before["status"] == status:
                return before
            item = dict(before, status=status)
            return self._save(item, before, "cancel" if status == "cancelled" else "complete",
                              ("取消：" if status == "cancelled" else "完成：") + item["title"])

    def undo(self, history_id):
        with self.db.transaction():
            history = self.db.one("SELECT * FROM history WHERE id=?", (history_id,))
            if not history:
                raise Problem("操作记录不存在", 404)
            before = self.get_item(history["item_id"])
            after = json.loads(history["after_json"])
            if history["undone"] or history["action"] == "undo" or before["version"] != after["version"]:
                raise Problem("只能撤销尚未被后续操作覆盖的最近一次变更", 409)
            original = json.loads(history["before_json"]) if history["before_json"] else None
            item = deepcopy(original) if original else dict(before, status="cancelled")
            # Preserve current remote revision; a deleted Google event cannot be reused.
            for field in ("google_event_id", "google_etag", "google_event_url", "calendar_generation"):
                item[field] = before.get(field)
            if before["status"] in {"cancelled", "completed", "needs_clarification"} and item["status"] == "active":
                item["calendar_generation"] = before.get("calendar_generation", 0) + 1
                item["google_event_id"] = item["google_event_url"] = item["google_etag"] = None
            item["reminder_generation"] = before["reminder_generation"]
            self.db.execute("UPDATE history SET undone=1 WHERE id=?", (history_id,))
            return self._save(item, before, "undo", "撤销：" + history["summary"])

    def apply_tool(self, name, arguments, *, infer_day=True):
        if name == "list_items":
            status = arguments.get("status")
            return {"items": [i for i in self.db.items() if not status or i["status"] == status]}
        if name not in {"create_item", "create_weekly_series", "update_item", "cancel_item", "set_reminder"}:
            raise Problem("未知业务工具", 404)
        transcript_id = arguments.get("source_transcript_id")
        request_id = arguments.get("request_id")
        if not isinstance(transcript_id, str) or not isinstance(request_id, str) or not request_id or len(request_id) > 200:
            raise Problem("工具变更必须携带 source_transcript_id 和稳定 request_id")
        transcript = self.db.one("SELECT * FROM transcripts WHERE id=?", (transcript_id,))
        if not transcript:
            raise Problem("来源语句不存在，不能执行无依据变更", 404)
        digest = hashlib.sha256(encode({"tool": name, "args": arguments}).encode()).hexdigest()
        key = transcript_id + ":" + request_id
        with self.db.transaction():
            prior = self.db.one("SELECT * FROM requests WHERE key=?", (key,))
            if prior:
                if prior["request_hash"] != digest:
                    raise Problem("请求编号已被用于不同的操作", 409)
                return json.loads(prior["response_json"])
            history_before = self.db.one("SELECT max(rowid) AS latest FROM history")["latest"]
            args = {k: v for k, v in arguments.items() if k not in {"source_transcript_id", "request_id", "source_text"}}
            if name == "create_item":
                if infer_day and not (args.get("start_at") or args.get("due_at") or args.get("scheduled_date")):
                    from .semantic import mentioned_day
                    day = mentioned_day(transcript["text"], transcript["recorded_at"], self.config.timezone)
                    if day:
                        args["scheduled_date"] = day
                        args["status"] = "needs_clarification"
                result = self.create_item(ItemCreate(**args, source_text=transcript["text"], source_transcript_id=transcript_id))
            elif name == "create_weekly_series":
                result = self.create_weekly_series(WeeklySeriesCreate(**args, request_id=request_id,
                    source_text=transcript["text"], source_transcript_id=transcript_id), request_scope=transcript_id)
            else:
                item_id = args.pop("item_id", args.pop("id", None))
                if not item_id:
                    raise Problem("缺少 item_id")
                if name == "cancel_item":
                    result = self.end_item(item_id, args.get("expected_version"), "cancelled")
                elif name == "set_reminder":
                    before = self.get_item(item_id)
                    if "minutes_before" in args and "remind_at" in args:
                        raise Problem("minutes_before 与 remind_at 只能提供一种")
                    if "minutes_before" in args:
                        minutes = args.pop("minutes_before")
                        if not isinstance(minutes, (int, float)) or isinstance(minutes, bool) or not 0 <= minutes <= 525600:
                            raise Problem("minutes_before 必须为 0-525600 的数字")
                        target = before.get("start_at") if before["kind"] == "event" else before.get("due_at")
                        if not target:
                            raise Problem("事项时间尚未确定")
                        args["remind_at"] = iso(datetime.fromisoformat(target) - timedelta(minutes=minutes))
                    if "remind_at" not in args:
                        raise Problem("缺少 remind_at 或 minutes_before")
                    result = self.update_item(item_id, ItemPatch(**args), action="reminder", source_text=transcript["text"])
                else:
                    result = self.update_item(item_id, ItemPatch(**args), source_text=transcript["text"])
            history_after = self.db.one("SELECT max(rowid) AS latest FROM history")["latest"]
            action = {"create_item":"create", "create_weekly_series":"series", "update_item":"update",
                      "set_reminder":"reminder", "cancel_item":"cancel"}[name] if history_after != history_before else "existing"
            self.db.execute("INSERT INTO requests(key,request_hash,response_json,action) VALUES(?,?,?,?)",
                            (key, digest, encode(result), action))
            self.db.execute("UPDATE transcripts SET result=? WHERE id=?", ("已执行 " + name + "：" + result["title"], transcript_id))
            return result

    def collect_due(self, now=None):
        now = iso(now or utc_now())
        emitted = []
        with self.db.transaction():
            for row in self.db.all("SELECT * FROM reminders WHERE status='pending' AND due_at<=? ORDER BY due_at", (now,)):
                item = self.db.item(row["item_id"])
                valid = item and item["status"] == "active" and row["generation"] == item["reminder_generation"]
                self.db.execute("UPDATE reminders SET status=? WHERE id=?", ("fired" if valid else "cancelled", row["id"]))
                if not valid:
                    continue
                late = (datetime.fromisoformat(now) - datetime.fromisoformat(row["due_at"])).total_seconds()
                message = ("服务恢复后补发：" if late > 60 else "到时提醒：") + item["title"]
                identifier = uuid4().hex
                self.db.execute("""INSERT OR IGNORE INTO notifications
                    (id,reminder_id,item_id,title,message,due_at,created_at) VALUES(?,?,?,?,?,?,?)""",
                    (identifier, row["id"], item["id"], item["title"], message, row["due_at"], now))
                emitted.append({"id": identifier, "item_id": item["id"], "title": item["title"], "message": message})
        return emitted

    async def _blink(self):
        if not self.config.led_command:
            return
        process = None
        try:
            process = await asyncio.create_subprocess_exec(*self.config.led_command,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            await asyncio.wait_for(process.wait(), timeout=8)
            if process.returncode:
                self.led_error = f"灯光命令退出码 {process.returncode}"
            else:
                self.led_error = ""
        except (OSError, asyncio.TimeoutError) as exc:
            if process and process.returncode is None:
                process.kill()
                await process.wait()
            self.led_error = "灯光命令失败：" + type(exc).__name__
        finally:
            if process and process.returncode is None:
                process.kill()
                await process.wait()

    async def sync_once(self, force=False):
        if not self.google:
            return {"synced": 0, "mode": "local"}
        synced = 0
        async with self.sync_lock:
            blocked_items = set()
            for retired in self.db.all("SELECT * FROM retired_events ORDER BY retry_at"):
                blocked_items.add(retired["item_id"])
                if not force and retired["retry_at"] > iso(utc_now()):
                    continue
                try:
                    await self.google.sync_item(json.loads(retired["data"]))
                except Exception as exc:
                    self.db.execute("UPDATE retired_events SET error=?,retry_at=? WHERE key=?",
                                    (str(exc)[:300], iso(utc_now() + timedelta(seconds=30)), retired["key"]))
                    with self.db.transaction():
                        current = self.get_item(retired["item_id"])
                        current["sync_status"] = "error"
                        current["sync_error"] = "清理旧版本活动失败：" + str(exc)[:250]
                        self.db.save_item(current)
                else:
                    self.db.execute("DELETE FROM retired_events WHERE key=?", (retired["key"],))
            blocked_items = {r["item_id"] for r in self.db.all("SELECT item_id FROM retired_events")}
            for snapshot in self.db.items():
                if snapshot["id"] in blocked_items:
                    continue
                if snapshot["kind"] != "event" or snapshot["sync_status"] not in {"pending", "error"}:
                    continue
                if not force and snapshot.get("sync_after", "") > iso(utc_now()):
                    continue
                try:
                    result = await self.google.sync_item(snapshot)
                except Exception as exc:
                    with self.db.transaction():
                        item = self.get_item(snapshot["id"])
                        if item["version"] != snapshot["version"]:
                            continue
                        item["sync_status"] = "error"
                        item["sync_error"] = str(exc)[:300]
                        item["sync_attempts"] = item.get("sync_attempts", 0) + 1
                        delay = min(300, 2 ** min(item["sync_attempts"], 8))
                        item["sync_after"] = iso(utc_now() + timedelta(seconds=delay))
                        self.db.save_item(item)
                else:
                    with self.db.transaction():
                        item = self.get_item(snapshot["id"])
                        if item["version"] != snapshot["version"]:
                            # Record a returned etag for the next reconciliation if the
                            # same event generation still applies, without clearing pending.
                            if item["calendar_generation"] == snapshot["calendar_generation"]:
                                item["google_event_id"] = result.get("event_id") or item.get("google_event_id")
                                item["google_etag"] = result.get("etag")
                                item["sync_status"] = "pending"
                                self.db.save_item(item)
                            else:
                                # An undo can advance the generation while a previous
                                # HTTP request is in flight. Its old event must be retired.
                                retired = dict(snapshot, status="cancelled",
                                               google_event_id=result.get("event_id"), google_etag=result.get("etag"))
                                key = f"{snapshot['id']}:{snapshot['calendar_generation']}"
                                self.db.execute("""INSERT INTO retired_events(key,item_id,data,retry_at) VALUES(?,?,?,?)
                                    ON CONFLICT(key) DO UPDATE SET data=excluded.data,retry_at=excluded.retry_at""",
                                    (key, snapshot["id"], encode(retired), iso(utc_now())))
                            continue
                        item.update(sync_status="synced", sync_error="", sync_attempts=0,
                                    google_event_id=result.get("event_id"),
                                    google_event_url=result.get("event_url"), google_etag=result.get("etag"),
                                    synced_at=iso(utc_now()))
                        self.db.save_item(item)
                        synced += 1
        return {"synced": synced, "mode": "google"}

    async def process_next(self):
        transcript = self.db.one("SELECT * FROM transcripts WHERE status='queued' ORDER BY CASE mode WHEN 'ptt' THEN 0 ELSE 1 END,created_at,id LIMIT 1")
        if not transcript:
            return False
        self.db.execute("UPDATE transcripts SET status='processing',started_at=?,finished_at=NULL,error='' WHERE id=?", (iso(utc_now()), transcript["id"]))
        try:
            from .semantic import DemoEngine, OpenClawEngine
            engine = DemoEngine(self) if self.config.engine == "demo" else OpenClawEngine(self)
            result = await engine.process(transcript)
            current = self.db.one("SELECT result FROM transcripts WHERE id=?", (transcript["id"],))
            self.db.execute("UPDATE transcripts SET status=?,result=?,run_id=?,finished_at=? WHERE id=?", (
                result.get("status", "processed"), current["result"] or result.get("summary", "评估完成"),
                result.get("run_id"), iso(utc_now()), transcript["id"]))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.db.execute("UPDATE transcripts SET status='error',error=?,finished_at=? WHERE id=?", (str(exc)[:500], iso(utc_now()), transcript["id"]))
        return True

    async def _transcript_loop(self):
        while True:
            try:
                handled = await self.process_next()
                await asyncio.sleep(0.03 if handled else 0.25)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = "语句处理服务：" + str(exc)[:200]
                await asyncio.sleep(1)

    async def _reminder_loop(self):
        while True:
            try:
                if utc_now() >= self.next_series_refresh:
                    self.refresh_series()
                if self.collect_due() and (not self.led_task or self.led_task.done()):
                    self.led_task = asyncio.create_task(self._blink(), name="reminder-led")
                await asyncio.sleep(self.config.scheduler_seconds)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = "提醒服务：" + str(exc)[:200]
                await asyncio.sleep(1)

    async def _sync_loop(self):
        while True:
            try:
                await self.sync_once()
                await asyncio.sleep(2)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = "日历同步服务：" + str(exc)[:200]
                await asyncio.sleep(2)

    def conversation_rows(self, before=None, limit=100):
        where = ""
        args = []
        if before:
            previous = self.db.one("SELECT created_at,id FROM transcripts WHERE id=?", (before,))
            if not previous:
                raise Problem("输入记录不存在", 404)
            where = "WHERE (created_at,id)<(?,?)"
            args = [previous["created_at"], previous["id"]]
        rows = self.db.all(f"SELECT * FROM transcripts {where} ORDER BY created_at DESC,id DESC LIMIT ?", (*args, limit))
        for row in rows:
            row["actions"] = self.transcript_actions(row["id"])
            if row["related_transcript_id"]:
                anchor = self.transcript_actions(row["related_transcript_id"])
                row["related_titles"] = list(dict.fromkeys(a["title"] for a in anchor if a["title"]))
        return rows

    def transcript_actions(self, transcript_id):
        # The immutable tool response records the version at the time of the action,
        # even when a later sentence changes the same item again.
        return self.db.all("""SELECT coalesce(r.action,h.action) AS action, h.created_at, json_extract(r.response_json,'$.id') AS item_id,
            json_extract(r.response_json,'$.title') AS title, json_extract(r.response_json,'$.status') AS status,
            json_extract(r.response_json,'$.start_at') AS start_at, json_extract(r.response_json,'$.end_at') AS end_at,
            json_extract(r.response_json,'$.due_at') AS due_at, json_extract(r.response_json,'$.scheduled_date') AS scheduled_date,
            json_extract(r.response_json,'$.remind_at') AS remind_at,
            json_array_length(r.response_json,'$.items') AS occurrences
            FROM requests r LEFT JOIN history h ON h.item_id=json_extract(r.response_json,'$.id')
              AND json_extract(h.after_json,'$.version')=json_extract(r.response_json,'$.version')
            WHERE r.key GLOB ? ORDER BY r.rowid""", (transcript_id + ":*",))

    def state(self):
        from .deepseek import session_start
        engine = self.config.engine
        if engine == "openclaw" and session_start() is not None:
            engine = "deepseek"
        items = self.db.items()
        versions = {item["id"]: item["version"] for item in items}
        history = []
        for h in self.db.all("SELECT * FROM history ORDER BY created_at DESC,id DESC LIMIT 100"):
            after = json.loads(h.pop("after_json"))
            h.pop("before_json")
            h["can_undo"] = not h["undone"] and h["action"] != "undo" and versions.get(h["item_id"]) == after["version"]
            history.append(h)
        notifications = self.db.all("SELECT * FROM notifications ORDER BY created_at DESC,id DESC LIMIT 100")
        for n in notifications:
            n["acknowledged"] = bool(n["acknowledged"])
        return {
            "settings": {"user_name": self.config.user_name, "timezone": self.config.timezone,
                         "engine": engine, "calendar_mode": self.config.calendar_mode},
            "audio": self.audio.status() if self.audio else {"available": False, "ambient": False, "ptt": False, "error": "音频服务未启动"},
            "items": items, "history": history, "notifications": notifications,
            "series": [self._series_summary(row) for row in self.db.all("SELECT * FROM weekly_series ORDER BY created_at DESC")],
            "audio_uploads": self.db.all("""SELECT request_id,mode,recorded_at,status,error,created_at,updated_at
                FROM browser_audio_requests ORDER BY updated_at DESC LIMIT 20"""),
            "transcripts": self.conversation_rows(),
            "integration": {"engine": engine, "calendar_mode": self.config.calendar_mode,
                "deepseek_ready": self.config.engine == "openclaw",
                "openclaw_configured": bool(self.config.openclaw_token),
                "google_configured": bool(self.config.google_calendar_id and Path(self.config.google_token_file).exists()),
                "last_error": self.last_error, "led_error": self.led_error,
                "led_configured": bool(self.config.led_command),
                "warning": {"demo": "规则演示，不调用 AI；覆盖演示语句，不能代表模型识别准确率",
                            "deepseek": "日程转写经 Mac 发送至 DeepSeek Flash，修改时可能包含事项摘要",
                            "openclaw": "转写文本将交给 OpenClaw 配置的 AI API"}[engine]},
        }
