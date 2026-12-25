"""Text/ASR-output ingress tests; no microphone, model API, or external calendar."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from ambient_calendar.config import Config
from ambient_calendar.main import create_app
from ambient_calendar.semantic import parse_weekly_series


RECORDED_AT = "2026-11-17T15:00:00+08:00"
MEETING = "从下周二起，每周二上午九点开项目周会，持续一小时，共8周，第3周改到周四下午2点，提前10分钟提醒我。"
ONGOING_MEETING = "每周二上午九点开例会，持续一小时，提前十分钟提醒我。"


class WeeklyTranscriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.client = TestClient(create_app(Config(data_dir=Path(self.temp.name), background_workers=False)))
        self.client.__enter__()
        self.service = self.client.app.state.service
        self.counter = 0

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def say(self, text, *, mode="ptt", key=None):
        self.counter += 1
        response = self.client.post("/api/transcripts", json={
            "text": text, "mode": mode, "recorded_at": RECORDED_AT,
            "idempotency_key": key or f"synthetic-asr-{self.counter}",
        })
        self.assertEqual(response.status_code, 202, response.text)
        self.client.portal.call(self.service.process_next)
        transcript = self.service.db.one("SELECT * FROM transcripts WHERE id=?", (response.json()["id"],))
        self.assertEqual(transcript["status"], "processed", transcript.get("error"))
        return transcript

    def items(self):
        return self.client.get("/api/state").json()["items"]

    def test_weekly_meeting_replaces_specific_week_and_sets_each_reminder(self):
        transcript = self.say(MEETING, key="same-asr-output")
        items = sorted(self.items(), key=lambda item: item["week_index"])
        self.assertEqual(len(items), 8)
        self.assertEqual(len({item["series_id"] for item in items}), 1)
        self.assertEqual([item["week_index"] for item in items], list(range(1, 9)))
        self.assertTrue(all(item["title"] == "项目周会" for item in items))
        self.assertEqual(items[0]["start_at"], "2026-11-24T01:00:00.000000+00:00")
        self.assertEqual(items[2]["start_at"], "2026-12-10T06:00:00.000000+00:00")
        self.assertEqual(items[2]["end_at"], "2026-12-10T07:00:00.000000+00:00")
        self.assertEqual(items[2]["original_start_at"], "2026-12-08T01:00:00.000000+00:00")
        for item in items:
            self.assertEqual(datetime.fromisoformat(item["start_at"]) - datetime.fromisoformat(item["remind_at"]), timedelta(minutes=10))
            self.assertEqual(item["source_transcript_id"], transcript["id"])
        replay = self.say(MEETING, key="same-asr-output")
        self.assertEqual(replay["id"], transcript["id"])
        self.assertEqual({item["id"] for item in self.items()}, {item["id"] for item in items})
        plan = parse_weekly_series(MEETING, RECORDED_AT, "Asia/Shanghai")
        replayed_tool = self.service.apply_tool("create_weekly_series", {
            **plan, "source_transcript_id": transcript["id"], "request_id": transcript["id"] + ":0",
        })
        self.assertEqual({item["id"] for item in replayed_tool["items"]}, {item["id"] for item in items})

    def test_single_occurrence_reschedule_keeps_identity_and_reminder_lead(self):
        self.say(MEETING)
        before = {item["week_index"]: item for item in self.items()}
        self.say("项目周会第3周改到周五下午三点。")
        after = {item["week_index"]: item for item in self.items()}
        self.assertEqual(len(after), 8)
        self.assertEqual(after[3]["id"], before[3]["id"])
        self.assertEqual(after[3]["version"], before[3]["version"] + 1)
        self.assertEqual(after[3]["start_at"], "2026-12-11T07:00:00.000000+00:00")
        self.assertEqual(after[3]["end_at"], "2026-12-11T08:00:00.000000+00:00")
        self.assertEqual(after[3]["remind_at"], "2026-12-11T06:50:00.000000+00:00")
        for week in set(before) - {3}:
            self.assertEqual(after[week], before[week])

    def test_replacement_reminder_fires_at_the_replaced_time_only_once(self):
        self.say(MEETING)
        third = next(item for item in self.items() if item["week_index"] == 3)
        early = self.service.collect_due(datetime.fromisoformat(third["original_start_at"]))
        self.assertNotIn(third["id"], [notice["item_id"] for notice in early])
        due = datetime.fromisoformat(third["remind_at"])
        self.assertEqual(self.service.collect_due(due - timedelta(seconds=1)), [])
        notices = self.service.collect_due(due)
        self.assertEqual([notice["item_id"] for notice in notices], [third["id"]])
        self.assertEqual(self.service.collect_due(due + timedelta(seconds=1)), [])

    def test_missing_duration_saves_one_clarification_not_an_active_series(self):
        self.say("从下周二起，每周二上午九点开项目周会，共8周，提前十分钟提醒我。")
        items = self.items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["status"], "needs_clarification")
        self.assertFalse(items[0].get("series_id"))
        self.assertIsNone(items[0]["end_at"])

    def test_duplicate_or_out_of_range_override_never_partially_creates(self):
        for extra in ("第3周改到周五下午三点", "第9周改到周五下午三点"):
            with self.subTest(extra=extra):
                transcript = self.say(MEETING + extra)
                self.assertEqual(self.items(), [])
                self.assertIn("未创建", transcript["result"])

    def test_conflicting_end_weeks_and_invalid_intervals_do_not_create(self):
        for text in (
            "从下周二起，每周二上午九点开项目周会，持续一小时，共8周，截至第16周。",
            "从下周二起，每周二上午九点到八点开项目周会，共8周。",
            "从2026年11月23日开始，每周二上午九点到十点开项目周会，共8周。",
        ):
            with self.subTest(text=text):
                self.say(text)
                self.assertEqual(self.items(), [])

    def test_no_end_count_means_ongoing_and_first_occurrence_uses_recording_time(self):
        # Process after the first Tuesday, but still within its calendar week.
        with patch("ambient_calendar.service.utc_now", return_value=datetime(2026, 11, 25, tzinfo=timezone.utc)):
            self.say(ONGOING_MEETING)
        items = sorted(self.items(), key=lambda item: item["week_index"])
        self.assertEqual([item["week_index"] for item in items], list(range(1, 10)))
        self.assertIsNone(items[0]["series_weeks"])
        self.assertEqual(items[0]["start_at"], "2026-11-24T01:00:00.000000+00:00")
        self.assertTrue(all(item["title"] == "例会" for item in items))

    def test_delayed_ongoing_meeting_keeps_original_week_numbers(self):
        # The same recording processed in week 4 should generate weeks 4–12.
        with patch("ambient_calendar.service.utc_now", return_value=datetime(2026, 12, 16, tzinfo=timezone.utc)):
            self.say(ONGOING_MEETING)
        items = sorted(self.items(), key=lambda item: item["week_index"])
        self.assertEqual([item["week_index"] for item in items], list(range(4, 13)))
        self.assertEqual(items[0]["start_at"], "2026-12-15T01:00:00.000000+00:00")

    def test_weekly_creation_with_reminder_does_not_modify_old_item(self):
        existing = self.client.post("/api/items", json={
            "title": "项目周会", "start_at": "2026-11-18T09:00:00+08:00",
            "end_at": "2026-11-18T10:00:00+08:00",
        }).json()
        self.say(MEETING)
        current = next(item for item in self.items() if item["id"] == existing["id"])
        self.assertEqual(current, existing)
        self.assertEqual(len(self.items()), 9)

    def test_explicit_finite_class_and_training_use_same_generic_series_tool(self):
        self.say("从2026年11月23日开始，每周一上午八点到九点上高等数学课，截至第十六周，第八周改为周二下午两点到三点，提前十分钟提醒我。")
        self.say("从下周五起，每周五晚上七点进行力量训练，持续半小时，共四周，不用提醒。")
        classes = [item for item in self.items() if item["title"] == "高等数学课"]
        training = [item for item in self.items() if item["title"] == "力量训练"]
        self.assertEqual(len(classes), 16)
        self.assertEqual(len(training), 4)
        self.assertTrue(all(item["remind_at"] is None for item in training))

    def test_other_person_and_ambiguous_passive_ownership_do_not_activate(self):
        self.say("小王每周二上午九点开周会，持续一小时，共8周。", mode="passive")
        self.assertEqual(self.items(), [])
        self.say("我需要每周二上午九点开周会，持续一小时，共8周。", mode="passive")
        self.assertEqual(len(self.items()), 1)
        self.assertEqual(self.items()[0]["status"], "needs_clarification")

    def test_generic_anaphora_never_selects_arbitrary_week(self):
        self.say(MEETING)
        before = self.items()
        self.say("刚才的项目周会推迟两分钟。")
        self.assertEqual(self.items(), before)


if __name__ == "__main__":
    unittest.main()
