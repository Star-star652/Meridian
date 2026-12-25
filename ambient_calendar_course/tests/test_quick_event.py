"""Exercise the real calendar tools in a temporary store. No real inference."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

from ambient_calendar.config import Config
from ambient_calendar.quick_event import candidate, configured, try_create, MODEL, FAST_MODEL
from ambient_calendar.schemas import TranscriptInput
from ambient_calendar.semantic import OpenClawEngine
from ambient_calendar.service import CalendarService


STAMP = "2026-12-31T15:59:50+00:00"
ZONE = "Asia/Shanghai"
EXAMPLE = "明天下午两点半到三点，安排一次小组讨论"


class QuickEvents(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.s = CalendarService(Config(data_dir=Path(folder.name), engine="openclaw",
            app_token="only-a-synthetic-token-for-tests", openclaw_token="fixture", background_workers=False))
        self.addAsyncCleanup(self.s.stop)
        self.t = self.submit(EXAMPLE)
        self.calls = []

    def submit(self, text, mode="ptt"):
        return self.s.submit_transcript(TranscriptInput(text=text, mode=mode, recorded_at=STAMP,
            idempotency_key="web-node:" + str(uuid4())))

    def transport(self, title="小组讨论"):
        def reply(request):
            self.calls.append(request.url.path)
            if request.url.path == "/api/chat":
                payload = json.loads(request.content)
                self.assertEqual(payload["model"],FAST_MODEL)
                self.assertEqual(payload["options"]["num_ctx"],2048)
                self.assertFalse(payload["think"])
                self.assertNotIn("tools",payload)
                self.assertNotIn("open_items",payload)
                self.assertEqual(payload["messages"][-1]["content"],EXAMPLE)
                if title == "timeout":
                    raise httpx.ReadTimeout("timeout")
                content = json.dumps({"create":bool(title),"title":title})
                return httpx.Response(200,json={"message":{"content":content}})
            return httpx.Response(200,json={"ok":True,"completion":{"status":"ok"}})
        return httpx.MockTransport(reply)

    def test_verified_timing_only(self):
        for interval in ("明晚6点到8点20 我有一节大学物理", "明晚六点到八点二十上课",
                         "明天晚上六点到八点二十分小组讨论"):
            self.assertEqual(candidate(interval,STAMP,ZONE)[1:],
                             ("2027-01-01T10:00:00.000000+00:00","2027-01-01T12:20:00.000000+00:00"))
        self.assertEqual(candidate("明早8点到9点05上课",STAMP,ZONE)[2],"2027-01-01T01:05:00.000000+00:00")
        for q in ("明晚6点到8点20有课吗","明晚6点到8点75上课","明晚6点到8点20取消课程"):
            self.assertIsNone(candidate(q,STAMP,ZONE))
        self.assertEqual(candidate(EXAMPLE,STAMP,ZONE)[1:],
            ("2027-01-01T06:30:00.000000+00:00","2027-01-01T07:00:00.000000+00:00"))
        self.assertEqual(candidate("后天上午十点开会，持续一个小时",STAMP,ZONE)[2],
            "2027-01-02T03:00:00.000000+00:00")
        self.assertEqual(candidate("明天14:00–15:30开会",STAMP,ZONE)[1],
            "2027-01-01T06:00:00.000000+00:00")
        for text in ("明天三点到四点开会", "今天上午九点到十点开会", "明天上午九点到七点开会",
                     "明天下午三点到四点开会吗", "明天早上八点有课", "明天下午两点到三点提醒我开会",
                     "明天14:00到15:30不去上课", "明天14:00到15:30我有空吗", "明天14:00到15:30改成开会",
                     "明天下午三点到四点取消会议", "每周三下午三点到四点开会", "明天早上八点到九点开会然后吃饭",
                     "明天下午两点到三点上课，后天上午八点到九点答辩", "明天晚上十一点到一点开会",
                     "明天14:00到15:00开会，持续60分钟","明天下午三点小组讨论，持续0分钟"):
            with self.subTest(text=text):
                self.assertIsNone(candidate(text,STAMP,ZONE))

    @patch("ambient_calendar.quick_event.configured",return_value=True)
    async def test_spoken_end_after_title(self,_):
        for text in ("明天我早上八點有數據結構課程上到9點40分","明天我早上八点有数据结构课程上到9点40分",
                     "明天早上八点开小组会，一直到九点四十"):
            self.assertEqual(candidate(text,STAMP,ZONE)[1:],
                ("2027-01-01T00:00:00.000000+00:00","2027-01-01T01:40:00.000000+00:00"))
        for text in ("明天我早上八點有課上到九點嗎","明天早上八點沒有課上到九點","明天早上八點有課上到幾點",
                     "明天早上八点小组会到九点然后到十点","明天早上八點有課上到九點，改到十點"):
            self.assertIsNone(candidate(text,STAMP,ZONE))
        raw="明天我早上八點有數據結構課程上到9點40分"
        t=self.submit(raw)
        def model(request):
            self.assertEqual(json.loads(request.content)["messages"][-1]["content"],raw)
            return httpx.Response(200,json={"message":{"content":json.dumps({"create":True,"title":"數據結構"})}})
        self.assertTrue(await try_create(self.s,t,transport=httpx.MockTransport(model)))
        self.assertEqual(self.s.db.items()[0]["source_text"],raw)
        self.assertEqual(len(self.s.transcript_actions(t["id"])),1)

    def test_profile_binding(self):
        self.assertEqual(FAST_MODEL,"qwen3:1.7b")
        self.assertNotEqual(FAST_MODEL,MODEL)
        data={"agents":{"defaults":{"model":{"primary":"ollama/"+MODEL}}},
              "models":{"providers":{"ollama":{"api":"ollama","baseUrl":"http://127.0.0.1:11436"}}}}
        with patch("pathlib.Path.read_text",return_value=json.dumps(data)):
            self.assertTrue(configured("ambient-calendar"))
            self.assertFalse(configured("different-agent"))
        data["models"]["providers"]["ollama"]["baseUrl"]="https://example.org"
        with patch("pathlib.Path.read_text",return_value=json.dumps(data)):
            self.assertFalse(configured("ambient-calendar"))

    @patch("ambient_calendar.quick_event.configured",return_value=True)
    async def test_same_model_one_write_and_original_receipt(self,_):
        result=await OpenClawEngine(self.s,self.transport()).process(self.t)
        self.assertEqual(result["status"],"processed")
        self.assertEqual(self.calls,["/api/chat"])
        self.assertEqual(self.s.transcript_actions(self.t["id"])[0]["action"],"create")
        self.assertEqual(self.s.db.items()[0]["source_text"],EXAMPLE)
        self.assertEqual(len(self.s.db.items()),1)

    @patch("ambient_calendar.quick_event.configured",return_value=True)
    async def test_model_refusal_timeout_or_invented_title_falls_back_before_write(self,_):
        for title in ("","timeout","伪造日程","讨论"):
            self.calls.clear()
            await OpenClawEngine(self.s,self.transport(title)).process(self.t)
            self.assertEqual(self.calls,["/api/chat","/hooks/agent"])
            self.assertFalse(self.s.db.items())

    @patch("ambient_calendar.quick_event.configured",return_value=True)
    async def test_never_dispatch_a_second_write_after_tool_error(self,_):
        with patch.object(self.s,"apply_tool",side_effect=RuntimeError("tool failed")):
            with self.assertRaises(RuntimeError):
                await OpenClawEngine(self.s,self.transport()).process(self.t)
        self.assertEqual(self.calls,["/api/chat"])

    @patch("ambient_calendar.quick_event.configured",return_value=True)
    async def test_mac_retry_and_passive_use_normal_processing(self,_):
        for t in (dict(self.t,idempotency_key="mac"),dict(self.t,retry_count=1),dict(self.t,mode="passive")):
            self.assertFalse(await try_create(self.s,t,transport=self.transport()))
        self.assertFalse(self.calls)
