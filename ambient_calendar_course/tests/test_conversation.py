from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from ambient_calendar.config import Config
from ambient_calendar.schemas import TranscriptInput
from ambient_calendar.semantic import mentioned_day
from ambient_calendar.service import CalendarService


class ConversationTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.service = CalendarService(Config(data_dir=Path(self.directory.name), background_workers=False))
        self.n = 0

    async def asyncTearDown(self):
        await self.service.stop()
        self.directory.cleanup()

    def say(self, text, mode="passive", minute=0):
        self.n += 1
        return self.service.submit_transcript(TranscriptInput(text=text, mode=mode,
            recorded_at=f"2026-11-25T15:{minute:02d}:00+08:00", idempotency_key=str(self.n)))

    async def test_repeat_chain_and_courtesy_keep_all_inputs_and_prioritize_ptt(self):
        first = self.say("明天上午九点去讨论")
        repeated = self.say("明天上午九点去讨论。")
        thanks = self.say("謝謝！")
        ptt = self.say("查一下我的日程", "ptt")
        self.assertEqual(repeated["related_transcript_id"], first["id"])
        self.assertEqual(thanks["status"], "processed")
        await self.service.process_next()
        rows = {r["id"]: r for r in self.service.conversation_rows()}
        self.assertEqual(rows[ptt["id"]]["status"], "processed")
        self.assertEqual(rows[first["id"]]["status"], "queued")
        self.assertEqual(len(rows), 4)

    def test_standalone_subtitle_boilerplate_is_kept_without_being_queued(self):
        for text in ("(字幕製作:貝爾)", "字幕:J Chong", "謝謝觀看！", "（字幕：J Chong）",
                     "Thanks for watching!", "Thank you for listening.",
                     "Thanks for watching. Please like and subscribe!",
                     "Subtitles by the Amara.org community", "Please like and subscribe!"):
            row = self.say(text)
            self.assertEqual(row["text"], text)
            self.assertEqual(row["status"], "processed")
            self.assertEqual(row["relation"], "subtitle_noise")
            self.assertIn("跳过日程分析", row["result"])

        for text in ("明天九点校对字幕。", "明天九点讨论，谢谢观看。", "（字幕：明天交）",
                     "Thanks for watching. Move our meeting to 8 PM.",
                     "Review the subtitles at 5 PM.", "Thanks for watching the kids tonight."):
            with self.subTest(text=text):
                self.assertEqual(self.say(text)["status"], "queued")
        self.assertEqual(self.say("謝謝觀看", mode="ptt")["status"], "queued")
        self.assertEqual(self.say("Thanks for watching!", mode="ptt")["status"], "queued")

    def test_passive_english_courtesy_and_case_only_repeats_skip_analysis(self):
        self.assertEqual(self.say("Thank you!")["status"], "processed")
        first = self.say("Discuss our project at seven tomorrow.")
        repeat = self.say("discuss our project at seven tomorrow")
        self.assertEqual(repeat["related_transcript_id"], first["id"])
        self.assertEqual(repeat["relation"], "repeat")

    def test_date_only_keeps_separate_days_and_original_local_time(self):
        ids = []
        for phrase, day in [("明天要上大学物理","2026-11-26"),("后天要上大学物理","2026-11-27")]:
            tx = self.say(phrase, "ptt")
            item = self.service.apply_tool("create_item", {"source_transcript_id": tx["id"], "request_id":"create",
                "kind":"event", "title":"大学物理", "status":"needs_clarification"})
            self.assertEqual(item["scheduled_date"], day)
            self.assertIsNone(item["start_at"])
            ids.append(item["id"])
        self.assertNotEqual(*ids)
        self.assertEqual(mentioned_day("明天上课","2026-11-25T18:00:00+00:00","Asia/Shanghai"),"2026-11-27")
        self.assertIsNone(mentioned_day("明天或后天","2026-11-25T18:00:00+00:00","Asia/Shanghai"))

    def test_historical_actions_follow_original_id_after_changes(self):
        first = self.say("新建项目会", "ptt")
        item = self.service.apply_tool("create_item", {"source_transcript_id":first["id"],"request_id":"one",
            "kind":"event","title":"项目会","status":"needs_clarification"})
        second = self.say("改成研讨会，再取消", "ptt", 1)
        args = {"source_transcript_id":second["id"],"item_id":item["id"],"expected_version":1}
        self.service.apply_tool("update_item",dict(args,request_id="two",title="研讨会"))
        self.service.apply_tool("cancel_item",dict(args,request_id="three",expected_version=2))
        actions = self.service.transcript_actions(second["id"])
        self.assertEqual([a["action"] for a in actions], ["update","cancel"])
        self.assertTrue(all(a["item_id"] == item["id"] for a in actions))
        self.assertEqual(self.service.transcript_actions(first["id"])[0]["title"],"项目会")
        page = self.service.conversation_rows(limit=1)
        self.assertEqual(self.service.conversation_rows(before=page[-1]["id"])[0]["id"],first["id"])
