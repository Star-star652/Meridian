import asyncio
from datetime import datetime, timedelta, timezone
import tempfile
from pathlib import Path
import unittest

from ambient_calendar.config import Config
from ambient_calendar.schemas import ItemCreate, ItemPatch, TranscriptInput, iso
from ambient_calendar.service import CalendarService, Problem


class FakeGoogle:
    def __init__(self):
        self.events = {}
        self.calls = []
        self.hook = None
        self.fail = False

    async def sync_item(self, item):
        if self.fail:
            raise RuntimeError("HTTP 503 temporary outage")
        event_id = "ac" + item["id"] + "g" + str(item["calendar_generation"])
        self.calls.append((event_id, item["status"]))
        if self.hook:
            hook, self.hook = self.hook, None
            hook()
        if item["status"] != "active":
            self.events.pop(event_id, None)
        else:
            self.events[event_id] = dict(item)
        return {"event_id": event_id, "event_url": "https://example.invalid/event", "etag": str(item["version"])}


class CoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Config(data_dir=Path(self.tmp.name), background_workers=False)
        self.s = CalendarService(self.config)
        self.now = datetime(2026, 11, 17, 7, 0, tzinfo=timezone.utc)

    async def asyncTearDown(self):
        await self.s.stop()
        self.tmp.cleanup()

    def event(self, title="项目讨论", start=None):
        start = start or self.now + timedelta(minutes=3)
        return self.s.create_item(ItemCreate(title=title, start_at=iso(start), end_at=iso(start + timedelta(minutes=10))))

    def transcript(self, text="小陈，三分钟后讨论项目，持续十分钟。", mode="passive", key="utterance1"):
        return self.s.submit_transcript(TranscriptInput(text=text, mode=mode, recorded_at=iso(self.now), idempotency_key=key))

    def google(self):
        self.s.config.calendar_mode = "google"
        self.s.google = FakeGoogle()
        return self.s.google

    async def test_duplicate_transcript_retry_does_not_create_twice(self):
        first = self.transcript()
        second = self.transcript()
        self.assertEqual(first["id"], second["id"])
        await self.s.process_next()
        self.assertEqual(len(self.s.db.items()), 1)
        self.assertFalse(await self.s.process_next())

    def test_transcript_key_cannot_be_reused_for_different_speech(self):
        self.transcript()
        with self.assertRaises(Problem):
            self.transcript("另一段话")

    def test_exact_event_heard_twice_deduplicates(self):
        self.assertEqual(self.event()["id"], self.event()["id"])
        self.assertEqual(len(self.s.db.items()), 1)

    def test_reschedule_preserves_lead_time_and_event_identity(self):
        first = self.event()
        first = self.s.update_item(first["id"], ItemPatch(expected_version=1, remind_at=iso(self.now + timedelta(minutes=1))))
        moved = self.s.update_item(first["id"], ItemPatch(expected_version=2,
            start_at=iso(self.now + timedelta(minutes=5)), end_at=iso(self.now + timedelta(minutes=15))))
        self.assertEqual(moved["id"], first["id"])
        self.assertEqual(moved["remind_at"], iso(self.now + timedelta(minutes=3)))
        self.assertFalse(self.s.collect_due(self.now + timedelta(minutes=2)))
        self.assertEqual(len(self.s.collect_due(self.now + timedelta(minutes=3))), 1)

    def test_cancel_prevents_future_notification(self):
        item = self.event()
        self.s.end_item(item["id"], 1, "cancelled")
        self.assertEqual(self.s.collect_due(self.now + timedelta(hours=1)), [])

    def test_complete_task_prevents_reminder(self):
        item = self.s.create_item(ItemCreate(kind="task", title="报告", due_at=iso(self.now)))
        self.s.end_item(item["id"], 1, "completed")
        self.assertFalse(self.s.collect_due(self.now + timedelta(hours=1)))

    def test_reminder_fires_only_once_across_repeated_scheduler_ticks(self):
        self.event()
        self.assertEqual(len(self.s.collect_due(self.now + timedelta(minutes=4))), 1)
        self.assertEqual(len(self.s.collect_due(self.now + timedelta(minutes=5))), 0)

    def test_rename_after_reminder_does_not_refire_it(self):
        item = self.event()
        self.s.collect_due(self.now + timedelta(minutes=4))
        self.s.update_item(item["id"], ItemPatch(expected_version=1, title="项目讨论更新标题"))
        self.assertFalse(self.s.collect_due(self.now + timedelta(minutes=5)))

    async def test_restart_recovers_pending_reminder_and_does_not_duplicate_fired(self):
        self.event()
        await self.s.stop()
        self.s = CalendarService(self.config)
        self.assertEqual(len(self.s.collect_due(self.now + timedelta(minutes=4))), 1)
        await self.s.stop()
        self.s = CalendarService(self.config)
        self.assertFalse(self.s.collect_due(self.now + timedelta(minutes=5)))

    def test_edit_conflict_does_not_overwrite_newer_version(self):
        item = self.event()
        self.s.update_item(item["id"], ItemPatch(expected_version=1, title="新标题"))
        with self.assertRaises(Problem) as caught:
            self.s.update_item(item["id"], ItemPatch(expected_version=1, title="旧请求"))
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.s.get_item(item["id"])["title"], "新标题")

    def test_undo_latest_restores_original_but_older_history_is_blocked(self):
        item = self.event()
        first_history = self.s.state()["history"][0]["id"]
        self.s.update_item(item["id"], ItemPatch(expected_version=1, title="更名"))
        with self.assertRaises(Problem):
            self.s.undo(first_history)
        last = self.s.state()["history"][0]
        restored = self.s.undo(last["id"])
        self.assertEqual(restored["title"], "项目讨论")
        self.assertEqual(restored["version"], 3)

    def test_tool_replay_is_atomic_and_conflicting_id_is_rejected(self):
        t = self.transcript()
        args = {"source_transcript_id": t["id"], "request_id": "op1", "kind": "task",
                "title": "提交报告", "due_at": iso(self.now + timedelta(days=1))}
        result = self.s.apply_tool("create_item", args)
        replay = self.s.apply_tool("create_item", args)
        self.assertEqual(result, replay)
        self.assertEqual(len(self.s.state()["history"]), 1)
        with self.assertRaises(Problem):
            self.s.apply_tool("create_item", dict(args, title="不同标题"))

    def test_mutation_tool_requires_existing_source(self):
        with self.assertRaises(Problem):
            self.s.apply_tool("create_item", {"source_transcript_id": "missing", "request_id": "one"})

    async def test_local_mode_never_claims_google_sync(self):
        item = self.event()
        await self.s.sync_once()
        self.assertEqual(self.s.get_item(item["id"])["sync_status"], "local_only")

    async def test_google_reschedule_updates_same_remote_event(self):
        google = self.google()
        item = self.event()
        await self.s.sync_once()
        before_id = self.s.get_item(item["id"])["google_event_id"]
        self.s.update_item(item["id"], ItemPatch(expected_version=1, title="改后的标题"))
        await self.s.sync_once()
        self.assertEqual(len(google.events), 1)
        self.assertEqual(self.s.get_item(item["id"])["google_event_id"], before_id)

    async def test_network_failure_persists_error_then_retries(self):
        google = self.google()
        item = self.event()
        google.fail = True
        await self.s.sync_once()
        self.assertEqual(self.s.get_item(item["id"])["sync_status"], "error")
        google.fail = False
        await self.s.sync_once(force=True)
        self.assertEqual(self.s.get_item(item["id"])["sync_status"], "synced")
        self.assertEqual(len(google.events), 1)

    async def test_change_during_sync_stays_pending_then_converges(self):
        google = self.google()
        item = self.event()
        google.hook = lambda: self.s.update_item(item["id"], ItemPatch(expected_version=1, title="并发新标题"))
        await self.s.sync_once()
        self.assertEqual(self.s.get_item(item["id"])["sync_status"], "pending")
        await self.s.sync_once()
        self.assertEqual(next(iter(google.events.values()))["title"], "并发新标题")

    async def test_cancel_and_undo_before_sync_retires_old_remote_event(self):
        google = self.google()
        item = self.event()
        await self.s.sync_once()
        old_remote = self.s.get_item(item["id"])["google_event_id"]
        self.s.end_item(item["id"], 1, "cancelled")
        self.s.undo(self.s.state()["history"][0]["id"])
        await self.s.sync_once(force=True)
        self.assertNotIn(old_remote, google.events)
        self.assertEqual(len(google.events), 1)
        self.assertEqual(self.s.get_item(item["id"])["status"], "active")

    async def test_task_never_projects_fake_meeting_to_google(self):
        google = self.google()
        self.s.create_item(ItemCreate(kind="task", title="报告", due_at=iso(self.now)))
        await self.s.sync_once()
        self.assertEqual(google.calls, [])

    async def test_downgrade_during_create_still_removes_remote_projection(self):
        google = self.google()
        item = self.event()
        google.hook = lambda: self.s.update_item(item["id"], ItemPatch(expected_version=1, status="needs_clarification"))
        await self.s.sync_once()
        self.assertEqual(self.s.get_item(item["id"])["sync_status"], "pending")
        await self.s.sync_once()
        self.assertFalse(google.events)

    async def test_undo_clarification_after_delete_recreates_without_old_tombstone(self):
        google = self.google()
        item = self.event()
        await self.s.sync_once()
        self.s.update_item(item["id"], ItemPatch(expected_version=1, status="needs_clarification"))
        await self.s.sync_once()
        self.s.undo(self.s.state()["history"][0]["id"])
        await self.s.sync_once(force=True)
        self.assertEqual(len(google.events), 1)
        self.assertEqual(self.s.get_item(item["id"])["calendar_generation"], 1)

    async def test_demo_five_minute_chain_uses_recording_time(self):
        t = self.transcript()
        await self.s.process_next()
        item = self.s.db.items()[0]
        self.assertEqual(item["start_at"], iso(self.now + timedelta(minutes=3)))
        self.transcript("刚才的项目讨论推迟两分钟吧。", key="second")
        await self.s.process_next()
        self.transcript("这次讨论提前两分钟提醒我。", mode="ptt", key="third")
        await self.s.process_next()
        item = self.s.db.items()[0]
        self.assertEqual(item["start_at"], iso(self.now + timedelta(minutes=5)))
        self.assertEqual(item["remind_at"], iso(self.now + timedelta(minutes=3)))
        self.assertEqual(len(self.s.db.items()), 1)
        self.assertEqual(len(self.s.collect_due(self.now + timedelta(minutes=3))), 1)
        self.transcript("刚才的讨论取消了。", key="fourth")
        await self.s.process_next()
        self.assertEqual(self.s.db.items()[0]["status"], "cancelled")

    async def test_passive_i_is_candidate_but_ptt_i_is_explicit(self):
        self.transcript("明晚八点前我要提交小组报告。", key="one")
        await self.s.process_next()
        self.assertEqual(self.s.db.items()[0]["status"], "needs_clarification")
        self.transcript("明晚八点前我要提交小组报告。", mode="ptt", key="two")
        await self.s.process_next()
        active = [i for i in self.s.db.items() if i["status"] == "active"]
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["due_at"], "2026-11-18T12:00:00.000000+00:00")


if __name__ == "__main__":
    unittest.main()
