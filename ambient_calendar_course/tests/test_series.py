"""Weekly series use temporary SQLite and mocked clocks, never user calendars."""
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from pydantic import ValidationError

from ambient_calendar.config import Config
from ambient_calendar.main import create_app
from ambient_calendar.schemas import ItemCreate, ItemPatch, TranscriptInput, WeeklySeriesCreate, iso
from ambient_calendar.service import CalendarService, Problem


class SeriesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Config(data_dir=Path(self.tmp.name), background_workers=False)
        self.service = CalendarService(self.config)
        self.now = datetime(2026, 11, 18, tzinfo=timezone.utc)
        self.clock = patch("ambient_calendar.service.utc_now", return_value=self.now)
        self.clock.start()

    async def asyncTearDown(self):
        await self.service.stop()
        self.clock.stop()
        self.tmp.cleanup()

    def payload(self, **changes):
        return dict(title="每周项目会", start_at="2026-11-23T08:00:00+08:00",
                    end_at="2026-11-23T09:00:00+08:00", timezone="Asia/Shanghai",
                    weeks=16, request_id="first-series", **changes)

    def create(self, **changes):
        values = self.payload()
        values.update(changes)
        return self.service.create_weekly_series(WeeklySeriesCreate(**values))

    def count(self, table):
        return self.service.db.one(f"SELECT COUNT(*) AS n FROM {table}")["n"]

    def test_finite_series_has_stable_independent_items_and_reminders(self):
        result = self.create()
        self.assertEqual(len(result["items"]), 16)
        self.assertEqual(len({item["id"] for item in result["items"]}), 16)
        self.assertEqual(self.count("reminders"), 16)
        self.assertEqual(self.count("history"), 16)
        for index, item in enumerate(result["items"], 1):
            self.assertEqual(item["week_index"], index)
            self.assertEqual(item["series_id"], result["series_id"])
            self.assertEqual(item["series_weeks"], 16)
            self.assertEqual(item["remind_at"], item["start_at"])
            self.assertEqual(item["original_start_at"], item["start_at"])
            self.assertEqual(item["status"], "active")
        self.assertEqual(result["items"][-1]["week_start"], "2027-03-08")

    def test_override_is_same_local_week_and_retains_original_anchor(self):
        result = self.create(overrides=[{"week": 3, "start_at": "2026-12-08T14:00:00+08:00",
                                        "end_at": "2026-12-08T15:00:00+08:00"}],
                             reminder_minutes_before=10)
        third = result["items"][2]
        self.assertEqual(third["start_at"], iso("2026-12-08T14:00:00+08:00"))
        self.assertEqual(third["original_start_at"], iso("2026-12-07T08:00:00+08:00"))
        self.assertEqual(third["week_start"], "2026-12-07")
        self.assertEqual(third["reminder_offset_seconds"], 600)
        self.assertEqual(third["remind_at"], iso("2026-12-08T13:50:00+08:00"))

    def test_sunday_overnight_series_belongs_to_start_week(self):
        result = self.create(weeks=3, start_at="2026-11-29T23:30:00+08:00",
                             end_at="2026-11-30T00:30:00+08:00", reminder_minutes_before=10)
        for index, entry in enumerate(result["items"]):
            start = datetime(2026, 11, 29, 23, 30, tzinfo=ZoneInfo("Asia/Shanghai")) + timedelta(weeks=index)
            self.assertEqual(entry["week_index"], index + 1)
            self.assertEqual(entry["week_start"], (start.date() - timedelta(days=6)).isoformat())
            self.assertEqual(entry["start_at"], iso(start))
            self.assertEqual(entry["end_at"], iso(start + timedelta(hours=1)))
            self.assertEqual(entry["remind_at"], iso(start - timedelta(minutes=10)))

    def test_sunday_overnight_override_retains_original_week(self):
        result = self.create(weeks=3, overrides=[
            {"week": 3, "start_at": "2026-12-13T23:30:00+08:00",
             "end_at": "2026-12-14T00:30:00+08:00"}])
        third = result["items"][2]
        self.assertEqual(third["week_index"], 3)
        self.assertEqual(third["week_start"], "2026-12-07")
        self.assertEqual(third["start_at"], iso("2026-12-13T23:30:00+08:00"))
        self.assertEqual(third["end_at"], iso("2026-12-14T00:30:00+08:00"))
        self.assertEqual(third["original_start_at"], iso("2026-12-07T08:00:00+08:00"))
        self.assertEqual(len(result["items"]), 3)

    def test_overnight_override_start_outside_assigned_week_is_rejected(self):
        for start, end in (("2026-11-29T23:30:00+08:00", "2026-11-30T00:30:00+08:00"),
                           ("2026-12-07T00:00:00+08:00", "2026-12-07T01:00:00+08:00")):
            with self.subTest(start=start):
                with self.assertRaises(Problem) as caught:
                    self.create(weeks=3, overrides=[{"week": 2, "start_at": start, "end_at": end}])
                self.assertEqual(caught.exception.status, 422)
                for table in ("items", "reminders", "history", "weekly_series", "series_requests"):
                    self.assertEqual(self.count(table), 0)

    def test_sunday_interval_still_requires_end_after_start(self):
        for end in ("2026-11-29T23:30:00+08:00", "2026-11-29T23:00:00+08:00"):
            with self.subTest(end=end):
                with self.assertRaises(Problem) as caught:
                    self.create(weeks=1, start_at="2026-11-29T23:30:00+08:00", end_at=end)
                self.assertEqual(caught.exception.status, 422)
                self.assertEqual(self.count("items"), 0)

    def test_reschedule_one_week_preserves_other_items_and_reminder_offset(self):
        original = self.create(weeks=3, reminder_minutes_before=15)
        first, second, third = original["items"]
        moved = self.service.update_item(second["id"], ItemPatch(expected_version=1,
            start_at="2026-12-02T10:00:00+08:00", end_at="2026-12-02T11:00:00+08:00"))
        self.assertEqual(moved["week_index"], 2)
        self.assertEqual(moved["original_start_at"], second["original_start_at"])
        self.assertEqual(moved["remind_at"], iso("2026-12-02T09:45:00+08:00"))
        self.assertEqual(self.service.get_item(first["id"]), first)
        self.assertEqual(self.service.get_item(third["id"]), third)
        self.assertEqual(self.count("reminders"), 4)
        self.assertEqual(len(self.service.db.all("SELECT * FROM reminders WHERE status='pending'")), 3)

    def test_no_reminders_stays_off_after_single_reschedule(self):
        item = self.create(weeks=1, reminder_minutes_before=None)["items"][0]
        changed = self.service.update_item(item["id"], ItemPatch(expected_version=1,
            start_at="2026-11-24T08:00:00+08:00", end_at="2026-11-24T09:00:00+08:00"))
        self.assertIsNone(changed["remind_at"])
        self.assertIsNone(changed["reminder_offset_seconds"])
        self.assertEqual(self.count("reminders"), 0)

    def test_retry_returns_existing_current_items_and_conflict_is_rejected(self):
        first = self.create(weeks=2)
        item = first["items"][0]
        moved = self.service.update_item(item["id"], ItemPatch(expected_version=1, title="新标题"))
        repeated = self.create(weeks=2)
        self.assertEqual(repeated["series_id"], first["series_id"])
        self.assertEqual(repeated["items"][0], moved)
        with self.assertRaises(Problem) as caught:
            self.create(weeks=3)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.count("items"), 2)
        self.assertEqual(self.count("history"), 3)

    def test_identical_definition_deduplicates_across_request_ids_and_provenance(self):
        first = self.create(weeks=2)
        duplicate = self.create(weeks=2, request_id="another", source_text="从语音再次听到")
        self.assertEqual(first["series_id"], duplicate["series_id"])
        self.assertEqual(self.count("items"), 2)
        self.assertEqual(self.count("series_requests"), 2)

    def test_equivalent_utc_inputs_and_explicit_default_reminder_deduplicate(self):
        result = self.create(weeks=2)
        repeated = self.create(weeks=2, reminder_minutes_before=0,
                               start_at="2026-11-23T00:00:00Z", end_at="2026-11-23T01:00:00Z")
        self.assertEqual(result, repeated)

    def test_existing_manual_item_is_not_repurposed_or_modified(self):
        item = self.service.create_item(ItemCreate(title="每周项目会",
            start_at="2026-11-23T08:00:00+08:00", end_at="2026-11-23T09:00:00+08:00"))
        series = self.create(weeks=2)
        self.assertEqual(self.service.get_item(item["id"]), item)
        self.assertNotIn(item["id"], {entry["id"] for entry in series["items"]})
        self.assertEqual(self.count("items"), 3)

    def test_bad_later_override_rejects_entire_series(self):
        with self.assertRaises(Problem) as caught:
            self.create(overrides=[{"week": 8, "start_at": "2027-01-19T14:00:00+08:00",
                                    "end_at": "2027-01-19T15:00:00+08:00"}])
        self.assertEqual(caught.exception.status, 422)
        for table in ("items", "reminders", "history", "weekly_series", "series_requests"):
            self.assertEqual(self.count(table), 0)

    def test_database_failure_rolls_back_all_rows_and_retry_succeeds(self):
        save = self.service.db.save_item
        calls = []
        def fail_second(item):
            calls.append(item)
            if len(calls) == 2:
                raise RuntimeError("simulated disk failure")
            save(item)
        with patch.object(self.service.db, "save_item", side_effect=fail_second):
            with self.assertRaises(RuntimeError):
                self.create(weeks=3)
        for table in ("items", "reminders", "history", "weekly_series", "series_requests"):
            self.assertEqual(self.count(table), 0)
        self.assertEqual(len(self.create(weeks=3)["items"]), 3)

    def test_invalid_schema_inputs_are_rejected(self):
        for changes in ({"weeks": 0}, {"weeks": 53}, {"weeks": True}, {"weeks": 2.5},
                        {"timezone": "Not/AZone"}, {"start_at": "2026-11-23T08:00:00"},
                        {"reminder_minutes_before": True}, {"reminder_minutes_before": float("nan")},
                        {"reminder_minutes_before": -1}, {"reminder_minutes_before": "10"}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValidationError):
                    WeeklySeriesCreate(**(self.payload() | changes))
        override = {"week": 2, "start_at": "2026-11-30T08:00:00Z", "end_at": "2026-11-30T09:00:00Z"}
        for changes in ({"overrides": [override, override]}, {"weeks": 1, "overrides": [override]},
                        {"overrides": [override | {"week": True}]}):
            with self.assertRaises(ValidationError):
                WeeklySeriesCreate(**(self.payload() | changes))

    def test_local_wall_time_is_preserved_across_dst_not_fixed_utc_duration(self):
        result = self.create(timezone="America/New_York", weeks=3,
            start_at="2026-03-02T08:00:00-05:00", end_at="2026-03-02T09:00:00-05:00")
        starts = [datetime.fromisoformat(item["start_at"]) for item in result["items"]]
        self.assertEqual([date.astimezone(ZoneInfo("America/New_York")).hour for date in starts], [8, 8, 8])
        self.assertEqual(starts[1] - starts[0], timedelta(days=7, hours=-1))

    def test_dst_nonexistent_week_is_atomic_and_can_have_explicit_override(self):
        values = dict(timezone="America/New_York", weeks=2,
                      start_at="2026-03-01T02:30:00-05:00", end_at="2026-03-01T03:30:00-05:00")
        with self.assertRaises(Problem):
            self.create(**values)
        self.assertEqual(self.count("items"), 0)
        result = self.create(**values, overrides=[{"week": 2, "start_at": "2026-03-08T03:30:00-04:00",
                                                  "end_at": "2026-03-08T04:30:00-04:00"}])
        self.assertIsNone(result["items"][1]["original_start_at"])
        self.assertEqual(result["items"][1]["original_local_start"], "2026-03-08T02:30:00")

    def test_ambiguous_dst_requires_explicit_fold_and_invalid_offset_is_rejected(self):
        values = dict(timezone="America/New_York", weeks=2,
                      start_at="2026-10-25T01:30:00-04:00", end_at="2026-10-25T02:30:00-04:00")
        with self.assertRaises(Problem):
            self.create(**values)
        result = self.create(**values, overrides=[{"week": 2, "start_at": "2026-11-01T01:30:00-05:00",
                                                  "end_at": "2026-11-01T02:30:00-05:00"}])
        self.assertEqual(result["items"][1]["start_at"], iso("2026-11-01T06:30:00Z"))
        with self.assertRaises(Problem):
            self.create(request_id="invalid-offset", timezone="America/New_York", weeks=1,
                start_at="2026-03-08T02:30:00-05:00", end_at="2026-03-08T03:30:00-04:00")

    def test_ongoing_materializes_window_and_far_future_override(self):
        result = self.create(weeks=None, overrides=[{"week": 52, "start_at": "2027-11-16T14:00:00+08:00",
                                                    "end_at": "2027-11-16T15:00:00+08:00"}])
        self.assertIsNone(result["weeks"])
        self.assertEqual([item["week_index"] for item in result["items"]], [*range(1, 10), 52])
        self.assertEqual(result["items"][-1]["start_at"], iso("2027-11-16T14:00:00+08:00"))
        self.assertEqual(self.service.refresh_series(self.now), 0)

    def test_missing_weeks_defaults_to_ongoing(self):
        values = self.payload()
        values.pop("weeks")
        result = self.service.create_weekly_series(WeeklySeriesCreate(**values))
        self.assertIsNone(result["weeks"])
        self.assertEqual(len(result["items"]), 9)

    def test_later_dst_error_is_visible_and_does_not_block_other_weeks(self):
        january = datetime(2026, 1, 3, tzinfo=timezone.utc)
        with patch("ambient_calendar.service.utc_now", return_value=january):
            result = self.create(weeks=None, timezone="America/New_York",
                start_at="2026-01-04T02:30:00-05:00", end_at="2026-01-04T03:30:00-05:00")
        self.assertEqual(len(result["items"]), 9)
        self.service.refresh_series(january + timedelta(weeks=2))
        refreshed = self.service._series_response(result["series_id"])
        self.assertIn("第 10 周", refreshed["error"])
        weeks = [item["week_index"] for item in refreshed["items"]]
        self.assertNotIn(10, weeks)
        self.assertIn(11, weeks)
        self.assertEqual(self.service.state()["series"][0]["error"], refreshed["error"])

    async def test_schema_migration_preserves_preexisting_items(self):
        old = self.service.create_item(ItemCreate(kind="task", title="迁移前事项", due_at="2026-12-01T10:00:00Z"))
        self.service.db.execute("DROP TABLE series_requests")
        self.service.db.execute("DROP TABLE weekly_series")
        await self.service.stop()
        self.service = CalendarService(self.config)
        self.assertEqual(self.service.get_item(old["id"]), old)
        self.assertEqual(self.count("weekly_series"), 0)
        self.create(weeks=1)
        self.assertEqual(self.service.get_item(old["id"]), old)

    async def test_restart_rolls_forward_without_restoring_moved_or_cancelled_items(self):
        result = self.create(weeks=None)
        first, second = result["items"][:2]
        moved = self.service.update_item(first["id"], ItemPatch(expected_version=1,
            start_at="2027-08-01T10:00:00+08:00", end_at="2027-08-01T11:00:00+08:00"))
        cancelled = self.service.end_item(second["id"], 1, "cancelled")
        await self.service.stop()
        self.service = CalendarService(self.config)
        later = self.now + timedelta(weeks=20)
        with patch("ambient_calendar.service.utc_now", return_value=later):
            await self.service.start()
        self.assertEqual(self.service.get_item(first["id"]), moved)
        self.assertEqual(self.service.get_item(second["id"]), cancelled)
        weeks = [item["week_index"] for item in self.service._series_response(result["series_id"])["items"]]
        self.assertEqual(weeks, [*range(1, 10), *range(20, 29)])
        self.assertEqual(self.service.refresh_series(later), 0)

    async def test_reminder_loop_periodically_extends_ongoing_series(self):
        self.create(weeks=None)
        later = self.now + timedelta(weeks=3)
        self.service.next_series_refresh = self.now
        with patch("ambient_calendar.service.utc_now", return_value=later), \
                patch("ambient_calendar.service.asyncio.sleep", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.service._reminder_loop()
        self.assertEqual(max(item["week_index"] for item in self.service.db.items()), 11)

    async def test_persisted_reminders_fire_once_and_cancel_one_week_only(self):
        result = self.create(weeks=3)
        self.service.end_item(result["items"][1]["id"], 1, "cancelled")
        await self.service.stop()
        self.service = CalendarService(self.config)
        due = datetime.fromisoformat(result["items"][-1]["start_at"]) + timedelta(seconds=1)
        self.assertEqual(len(self.service.collect_due(due)), 2)
        self.assertEqual(self.service.collect_due(due), [])

    def test_end_truncates_rule_and_future_active_items_atomically_and_idempotently(self):
        result = self.create(weeks=None)
        first, second = result["items"][:2]
        self.service.end_item(second["id"], 1, "completed")
        ended = self.service.end_weekly_series(result["series_id"], 2)
        self.assertEqual(ended["ended_from_week"], 2)
        self.assertEqual(ended["items"][0], first)
        self.assertEqual(ended["items"][1]["status"], "completed")
        self.assertTrue(all(item["status"] == "cancelled" for item in ended["items"][2:]))
        history = self.count("history")
        self.assertEqual(self.service.end_weekly_series(result["series_id"], 2), ended)
        self.assertEqual(self.count("history"), history)
        self.assertEqual(self.service.refresh_series(self.now + timedelta(weeks=100)), 0)
        self.assertEqual(self.service.create_weekly_series(WeeklySeriesCreate(**(self.payload() | {"weeks": None})))["ended_from_week"], 2)
        self.assertEqual(len(self.service.db.all("SELECT * FROM reminders WHERE status='pending'")), 1)

    def test_end_failure_rolls_back_rule_and_every_cancellation(self):
        result = self.create(weeks=3)
        save = self.service.db.save_item
        def fail_third(item):
            if item["week_index"] == 1:
                raise RuntimeError("simulated failure")
            save(item)
        with patch.object(self.service.db, "save_item", side_effect=fail_third):
            with self.assertRaises(RuntimeError):
                self.service.end_weekly_series(result["series_id"], 1)
        self.assertEqual(self.service._series_response(result["series_id"]), result)
        self.assertEqual(self.count("history"), 3)

    def test_tool_uses_same_series_service_and_replay_is_atomic(self):
        transcript = self.service.submit_transcript(TranscriptInput(text="每周项目会，共三周", idempotency_key="voice-series"))
        args = self.payload() | {"weeks": 3, "source_transcript_id": transcript["id"]}
        result = self.service.apply_tool("create_weekly_series", args)
        self.assertEqual(self.service.apply_tool("create_weekly_series", args), result)
        self.assertEqual(self.count("items"), 3)
        self.assertTrue(all(item["source_transcript_id"] == transcript["id"] for item in result["items"]))
        with self.assertRaises(Problem) as caught:
            self.service.apply_tool("create_weekly_series", args | {"weeks": 4})
        self.assertEqual(caught.exception.status, 409)


class SeriesAPITests(unittest.TestCase):
    def test_http_auth_creation_validation_end_and_state(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Config(data_dir=Path(directory), background_workers=False, app_token="series-test-token-32-characters-long")
            with TestClient(create_app(config)) as client:
                payload = {"title": "通用周会", "start_at": "2026-11-23T08:00:00+08:00",
                           "end_at": "2026-11-23T09:00:00+08:00", "weeks": 2, "request_id": "http-1"}
                self.assertEqual(client.post("/api/series", json=payload).status_code, 401)
                client.headers["Authorization"] = "Bearer " + config.app_token
                self.assertEqual(client.post("/api/series", json=payload, headers={"Origin": "https://evil.invalid"}).status_code, 403)
                response = client.post("/api/series", json=payload)
                self.assertEqual(response.status_code, 201, response.text)
                result = response.json()
                self.assertEqual(len(result["items"]), 2)
                self.assertEqual(client.post("/api/series", json=payload).json(), result)
                self.assertEqual(client.post("/api/series", json=payload | {"weeks": 3}).status_code, 409)
                self.assertEqual(client.post("/api/series", json=payload | {"weeks": False}).status_code, 422)
                self.assertEqual(client.post("/api/series", json=payload | {"request_id": "invalid", "end_at": payload["start_at"]}).status_code, 422)
                ended = client.post("/api/series/" + result["series_id"] + "/end", json={"from_week": 2})
                self.assertEqual(ended.status_code, 200, ended.text)
                self.assertEqual(ended.json()["items"][1]["status"], "cancelled")
                state = client.get("/api/state").json()
                self.assertEqual(state["series"][0]["ended_from_week"], 2)
                self.assertEqual(client.post("/api/series/missing/end", json={"from_week": 1}).status_code, 404)
                self.assertEqual(client.post("/api/series/" + result["series_id"] + "/end", json={"from_week": True}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
