import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

from ambient_calendar import deepseek as ds
from ambient_calendar.config import Config
from ambient_calendar.meeting import proposal
from ambient_calendar.schemas import TranscriptInput
from ambient_calendar.service import CalendarService

T = "2030-04-03T19:11:00+08:00"
CREATE = {"tool": "create_item", "args": {"title": "模拟讨论", "start_at": "2030-04-04T14:00:00+08:00",
                                       "end_at": "2030-04-04T16:00:00+08:00"}}


class DeepSeekTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.s = CalendarService(Config(data_dir=Path(self.temp.name), engine="openclaw",
            app_token="x"*32, openclaw_token="test", background_workers=False))

    async def asyncTearDown(self):
        await self.s.stop()
        self.temp.cleanup()

    def submit(self, text, key="a", mode="ptt"):
        return self.s.submit_transcript(TranscriptInput(mode=mode, idempotency_key=key,
            recorded_at=T, text=text))

    async def test_meeting_bypasses_queue_and_does_not_schedule_reminder(self):
        self.submit("排队中的语句")
        for k in ("b", "c"):
            t = self.submit("我们明晚要不要开会？七点开到九点。", k, "passive")
            self.assertEqual(t["status"], "processed")
        item, = self.s.db.items()
        self.assertEqual(item["status"], "needs_clarification")
        self.assertTrue(item["start_at"].startswith("2030-04-04T11"))
        self.assertTrue(item["end_at"].startswith("2030-04-04T13"))
        self.assertEqual(item["sync_status"], "local_only")
        self.assertEqual(self.s.db.all("SELECT * FROM reminders"), [])
        self.assertEqual(len(self.s.transcript_actions(item["source_transcript_id"])), 1)

    async def test_previous_topic_does_not_supply_date(self):
        self.submit("比如说明天下午两点看书。我们晚上要不要开会？比如七点开到九点。",mode="passive")
        item, = self.s.db.items()
        self.assertIsNone(item["scheduled_date"])
        self.assertIsNone(item["start_at"])
        self.assertIn("19:00–21:00", item["title"])

    def test_nonproposals(self):
        for text in ("他们明天要不要开会，七点到九点", "我们今晚七点到九点有会议吗",
                     "比如说我们明晚要不要开会七点到九点", "我们明晚要不要开会七点到九点？算了",
                     "我们要不要取消明晚七点到九点的会议", "我们今晚要不要开会下午两点到三点"):
            self.assertIsNone(proposal(text,T,"Asia/Shanghai"), text)

    def test_api_request_and_failures(self):
        t = self.submit("明天两点讨论")
        data = ds.prepare(self.s,t)
        self.assertEqual(data["open_items"], [])
        self.assertNotIn("recent_context", data)
        def send(request):
            self.assertEqual(str(request.url),ds.ENDPOINT)
            self.assertEqual(request.headers["Authorization"],"Bearer fixture")
            obj = json.loads(request.content)
            self.assertEqual(obj["thinking"]["type"], "disabled")
            self.assertNotIn("fixture",request.content.decode())
            return httpx.Response(401, text="sensitive")
        with httpx.Client(transport=httpx.MockTransport(send)) as c:
            self.assertEqual(ds.completion(c,"fixture",data), {"error":"DeepSeek HTTP 401"})

    def test_rollback_and_retry(self):
        t = self.submit("明天两点讨论")
        p = ds.prepare(self.s,t)
        for bad in ({"tool":"cancel_item","args":{"item_id":"fake","expected_version":1}},
                    {"tool":"create_item","args":{"source_transcript_id":"wrong"}},
                    {"tool":"shell","args":{}}):
            with self.assertRaises(RuntimeError):
                ds.commit(self.s,t,p,{"actions":[CREATE,bad]})
            self.assertFalse(self.s.db.items())
            self.assertFalse(self.s.transcript_actions(t["id"]))
        for _ in range(2):
            ds.commit(self.s,t,p,{"actions":[CREATE]})
        self.assertEqual(len(self.s.db.items()),1)
        self.assertEqual(len(self.s.transcript_actions(t["id"])),1)

    def test_passive_no_activation(self):
        t = self.submit("讨论一下明天的事情", mode="passive")
        ds.commit(self.s,t,ds.prepare(self.s,t),{"actions":[CREATE]})
        self.assertEqual(self.s.db.items()[0]["status"], "needs_clarification")

    async def test_foreground_session(self):
        path = Path(self.temp.name)/"test.sock"
        script = ("from ambient_calendar.deepseek_link import serve;import sys,pathlib;"
                  "serve(pathlib.Path(sys.argv[1]),sys.stdin.buffer,sys.stdout.buffer)")
        with patch.object(ds,"SOCKET",path), subprocess.Popen([sys.executable,"-B","-c",script,str(path)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE) as relay:
            try:
                self.assertEqual(relay.stdout.readline(),b"MERIDIAN_DEEPSEEK_V1\n")
                self.assertEqual(self.s.state()["settings"]["engine"],"deepseek")
                self.submit("明天下午两点到四点模拟讨论")
                task = asyncio.create_task(self.s.process_next())
                payload = await asyncio.wait_for(asyncio.to_thread(relay.stdout.readline),5)
                self.assertEqual(json.loads(payload)["local_today"],"2030-04-03")
                relay.stdin.write(json.dumps({"actions":[CREATE]}).encode()+b"\n")
                relay.stdin.flush()
                await task
                self.assertEqual(len(self.s.db.items()),1)
            finally:
                relay.stdin.close()
                relay.wait(timeout=5)
            self.assertFalse(path.exists())
            self.assertEqual(self.s.state()["settings"]["engine"],"openclaw")
