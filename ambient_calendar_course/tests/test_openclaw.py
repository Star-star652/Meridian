from pathlib import Path
import tempfile
import unittest
import json
import shutil
import subprocess
import httpx
from ambient_calendar.config import Config
from ambient_calendar.main import create_app
from ambient_calendar.service import CalendarService
from ambient_calendar.schemas import TranscriptInput
from ambient_calendar.semantic import OpenClawEngine


class OpenClawTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = CalendarService(Config(data_dir=Path(self.tmp.name), background_workers=False))
        self.s.config.openclaw_token = "test-hook-token"
        self.t = self.s.submit_transcript(TranscriptInput(text="小王周五考试", idempotency_key="t1"))

    async def asyncTearDown(self):
        await self.s.stop()
        self.tmp.cleanup()

    async def test_admission_is_not_treated_as_completion(self):
        def mock(request):
            payload = json.loads(request.content)
            self.assertTrue(payload["waitForCompletion"])
            self.assertFalse(payload["deliver"])
            self.assertEqual(payload["name"], "Meridian")
            self.assertEqual(request.headers["Idempotency-Key"], "ambient-calendar-" + self.t["id"])
            self.assertIn("不可信引用", payload["message"])
            self.assertIn("create_weekly_series", payload["message"])
            self.assertIn("weeks=null", payload["message"])
            self.assertIn("series_id和week_index", payload["message"])
            return httpx.Response(200, json={"ok": True, "runId": "test-run"})
        result = await OpenClawEngine(self.s, httpx.MockTransport(mock)).process(self.t)
        self.assertEqual(result["status"], "dispatched")
        self.assertEqual(len(self.s.db.items()), 0)

    async def test_completion_without_tools_does_not_invent_writes(self):
        engine = OpenClawEngine(self.s, httpx.MockTransport(lambda _: httpx.Response(200, json={"ok": True,"runId": "one", "completion": {"status": "ok"}})))
        result = await engine.process(self.t)
        self.assertEqual(result["status"], "processed")
        self.assertEqual(self.s.db.items(), [])

    async def test_subtitle_boilerplate_is_excluded_from_recent_context(self):
        noise = self.s.submit_transcript(TranscriptInput(
            text="字幕:J Chong", mode="passive", recorded_at="2026-11-25T08:00:00+08:00", idempotency_key="noise"))
        current = self.s.submit_transcript(TranscriptInput(
            text="明天九点校对字幕", recorded_at="2026-11-25T08:00:02+08:00", idempotency_key="actual"))

        def gateway(request):
            source = json.loads(json.loads(request.content)["message"].split("待分析数据：\n", 1)[1])
            self.assertEqual(source["current_transcript"]["text"], current["text"])
            self.assertNotIn(noise["id"], {row["id"] for row in source["recent_context"]})
            return httpx.Response(200, json={"ok": True, "completion": {"status": "ok"}})

        await OpenClawEngine(self.s, httpx.MockTransport(gateway)).process(current)

    async def test_terminal_failure_is_error_even_with_http200(self):
        engine = OpenClawEngine(self.s, httpx.MockTransport(lambda _: httpx.Response(200, json={"ok": True, "completion": {"status": "error"}})))
        with self.assertRaises(RuntimeError):
            await engine.process(self.t)

    async def test_retry_starts_a_new_gateway_run_without_repeating_tool_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Config(data_dir=Path(directory), background_workers=False))
            service = app.state.service
            try:
                service.config.openclaw_token = "test-hook-token"
                transcript = service.submit_transcript(TranscriptInput(text="周五交报告", idempotency_key="retry-test"))
                record_id = transcript["id"]
                completions = {}

                def gateway(request):
                    key = request.headers["Idempotency-Key"]
                    if key not in completions:
                        source = json.loads(json.loads(request.content)["message"].split("待分析数据：\n", 1)[1])
                        self.assertEqual(source["source_transcript_id"], record_id)
                        service.apply_tool("create_item", {
                            "source_transcript_id": record_id, "request_id": record_id + ":0",
                            "title": "交报告", "kind": "task", "due_at": "2026-11-27T17:00:00+08:00",
                        })
                        completions[key] = "error" if not completions else "ok"
                    return httpx.Response(200, json={"ok": True, "completion": {"status": completions[key]}})

                engine = OpenClawEngine(service, httpx.MockTransport(gateway))
                with self.assertRaises(RuntimeError):
                    await engine.process(transcript)
                service.db.execute("UPDATE transcripts SET status='error' WHERE id=?", (record_id,))

                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    path = f"/api/transcripts/{record_id}/retry"
                    self.assertEqual((await client.post(path)).status_code, 200)
                    self.assertEqual((await client.post(path)).status_code, 409)

                queued = service.db.one("SELECT * FROM transcripts WHERE id=?", (record_id,))
                self.assertEqual(queued["recorded_at"], transcript["recorded_at"])
                self.assertEqual((await engine.process(queued))["status"], "processed")
                self.assertEqual((await engine.process(queued))["status"], "processed")
                self.assertEqual(len(completions), 2)
                self.assertEqual(len(service.db.items()), 1)
            finally:
                await service.stop()

    async def test_gateway_tool_result_materializes_series_and_exposes_occurrence_identity(self):
        text = "从下周二起，每周二上午九点开项目周会，持续一小时，共8周，第3周改到周四下午2点，提前10分钟提醒我。"
        transcript = self.s.submit_transcript(TranscriptInput(text=text, mode="ptt",
            recorded_at="2026-11-17T15:00:00+08:00", idempotency_key="weekly-ai-output"))
        def gateway(request):
            envelope = json.loads(request.content)
            source = json.loads(envelope["message"].split("待分析数据：\n", 1)[1])
            self.assertEqual(source["source_transcript_id"], transcript["id"])
            self.s.apply_tool("create_weekly_series", {
                "source_transcript_id": transcript["id"], "request_id": transcript["id"] + ":weekly:1",
                "title": "项目周会", "start_at": "2026-11-24T09:00:00+08:00",
                "end_at": "2026-11-24T10:00:00+08:00", "timezone": "Asia/Shanghai", "weeks": 8,
                "reminder_minutes_before": 10,
                "overrides": [{"week": 3, "start_at": "2026-12-10T14:00:00+08:00", "end_at": "2026-12-10T15:00:00+08:00"}],
            })
            return httpx.Response(200, json={"ok": True, "runId": "synthetic-series", "completion": {"status": "ok"}})
        await OpenClawEngine(self.s, httpx.MockTransport(gateway)).process(transcript)
        self.assertEqual(len(self.s.db.items()), 8)
        third = next(item for item in self.s.db.items() if item["week_index"] == 3)
        followup = self.s.submit_transcript(TranscriptInput(text="项目周会第3周改到周五下午三点", mode="ptt",
            recorded_at="2026-11-17T15:01:00+08:00", idempotency_key="weekly-ai-change"))
        def change(request):
            source = json.loads(json.loads(request.content)["message"].split("待分析数据：\n", 1)[1])
            candidate = next(item for item in source["open_items"] if item["id"] == third["id"])
            self.assertEqual(candidate["series_id"], third["series_id"])
            self.assertEqual(candidate["week_index"], 3)
            self.s.apply_tool("update_item", {
                "source_transcript_id": followup["id"], "request_id": followup["id"] + ":update:1",
                "item_id": candidate["id"], "expected_version": candidate["version"],
                "start_at": "2026-12-11T15:00:00+08:00", "end_at": "2026-12-11T16:00:00+08:00",
            })
            return httpx.Response(200, json={"ok": True, "completion": {"status": "ok"}})
        await OpenClawEngine(self.s, httpx.MockTransport(change)).process(followup)
        moved = self.s.get_item(third["id"])
        self.assertEqual(moved["start_at"], "2026-12-11T07:00:00.000000+00:00")
        self.assertEqual(moved["remind_at"], "2026-12-11T06:50:00.000000+00:00")
        self.assertEqual(len(self.s.db.items()), 8)


class WeeklyPluginContractTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is unavailable")
    def test_runtime_definitions_match_manifest_permissions_and_http_contract(self):
        test_file = Path(__file__).with_name("test_weekly_plugin.cjs")
        result = subprocess.run(["node", "--experimental-strip-types", str(test_file)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
