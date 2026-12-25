"""Voice routing against an isolated calendar. No microphone, API or model required."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from ambient_calendar import deepseek
from ambient_calendar.config import Config
from ambient_calendar.schemas import ItemCreate, TranscriptInput, iso
from ambient_calendar.service import CalendarService


# The recorder is still on April 3. The calendar is in Shanghai, April 4 at 11:15.
RECORDED = "2030-04-03T23:15:00-04:00"
MOVE = "Move tomorrow’s project meeting an hour later. Remind me 15 minutes ahead."


def local(clock, day=4):
    return iso(f"2030-04-{day:02d}T{clock}:00+08:00")


class VoiceIntentTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.service = CalendarService(Config(data_dir=Path(directory.name), timezone="Asia/Shanghai",
                                              background_workers=False))
        self.db = self.service.db
        self.addCleanup(self.db.close)
        self.serial = 0

    def say(self, text, mode="ptt", *, key=None):
        self.serial += 1
        return self.service.submit_transcript(TranscriptInput(
            mode=mode, recorded_at=RECORDED, text=text, idempotency_key=key or str(self.serial)))

    def event(self, title, start, end, day=4, **extra):
        return self.service.create_item(ItemCreate(
            title=title, start_at=local(start, day), end_at=local(end, day), **extra))

    def calendar_state(self):
        # A refusal must leave the event versions, reminders and history intact.
        return (self.db.items(), self.db.all("SELECT * FROM reminders ORDER BY id"),
                self.db.all("SELECT id FROM history ORDER BY id"))

    def read(self, text):
        before = self.calendar_state()
        row = self.say(text)
        self.assertEqual(row["relation"], "agenda_read", text)
        self.assertEqual(row["status"], "processed")
        self.assertEqual(self.service.transcript_actions(row["id"]), [])
        self.assertEqual(self.calendar_state(), before)
        return json.loads(row["result"])

    def test_bilingual_next_uses_local_recording_day_and_skips_nonactive_and_past(self):
        self.event("Finished", "09:00", "11:15")
        self.event("Tentative", "11:30", "12:00", status="needs_clarification")
        cancelled = self.event("Cancelled", "12:00", "12:30")
        self.service.end_item(cancelled["id"], cancelled["version"], "cancelled")
        self.event("Meridian presentation", "13:30", "14:00")
        self.event("Lab", "08:00", "09:00", day=5)
        for phrase, clock in (("What's next today?", "1:30 PM"),
                              ("Hey Meridian, what’s next for me today?", "1:30 PM"),
                              ("我今天下面要干什么？", "13:30")):
            with self.subTest(phrase=phrase):
                answer = self.read(phrase)
                self.assertEqual(answer["event_title"], "Meridian presentation")
                self.assertIn(clock, answer["summary"])
        self.assertEqual(self.read("我明天有什么安排？")["event_title"], "Lab")

    def test_ongoing_precedes_future_but_is_not_tomorrows_event(self):
        self.event("Meridian presentation", "11:00", "11:30")
        self.event("Lunch", "12:00", "12:30")
        self.event("Lab", "08:00", "09:00", day=5)
        answer = self.read("What should I do next today?")
        self.assertEqual(answer["event_title"], "Meridian presentation")
        self.assertIn("right now", answer["summary"])
        self.assertEqual(self.read("What's next tomorrow?")["event_title"], "Lab")

    def test_no_next_meeting_exposes_no_memory_lookup_title(self):
        self.assertNotIn("event_title", self.read("What’s next today?"))
        self.assertNotIn("event_title", self.read("我今天下面要干什么？"))
        self.event("Project meeting", "10:00", "11:00")
        self.event("Physics class", "14:00", "15:00")
        answer = self.read("What's my next meeting today?")
        self.assertNotIn("event_title", answer)
        self.assertIn("No upcoming", answer["summary"])

    def test_next_task_does_not_pick_an_earlier_event(self):
        self.event("Physics class", "14:00", "15:00")
        self.service.create_item(ItemCreate(title="Lab report", kind="task", due_at=local("17:00")))
        for question in ("What's my next task today?", "What is my next task today?"):
            with self.subTest(question=question):
                self.assertEqual(self.read(question)["event_title"], "Lab report")

    def test_tied_future_and_overlapping_current_items_do_not_leak_one_title(self):
        self.event("Plan A", "13:00", "14:00")
        self.event("Plan B", "13:00", "14:00")
        self.assertNotIn("event_title", self.read("What’s next today?"))
        self.event("Plan C", "10:30", "11:40")
        self.event("Plan D", "11:00", "12:00")
        for phrase in ("What's next today?", "我今天接下来要做什么？"):
            answer = self.read(phrase)
            self.assertNotIn("event_title", answer)
            self.assertIn("2", answer["summary"])
            self.assertNotIn("Plan", answer["summary"])

    def test_passive_proposal_stays_in_review_without_an_alert(self):
        text = "Should we have a project meeting tomorrow from seven to eight p.m.?"
        row = self.say(text, "passive")
        self.assertEqual(row["status"], "processed")
        self.say(text, "passive")
        item, = self.db.items()
        self.assertEqual(item["title"], "Project meeting")
        self.assertEqual(item["status"], "needs_clarification")
        self.assertEqual((item["start_at"], item["end_at"]), (local("19:00", 5), local("20:00", 5)))
        self.assertIsNone(item["remind_at"])
        self.assertEqual(self.db.all("SELECT * FROM reminders"), [])

    def test_passive_proposal_without_am_pm_does_not_guess(self):
        self.say("Should we meet tomorrow from seven to eight?", "passive")
        item, = self.db.items()
        self.assertEqual(item["scheduled_date"], "2030-04-05")
        self.assertEqual(item["status"], "needs_clarification")
        self.assertIsNone(item["start_at"])
        self.assertIsNone(item["end_at"])

    def test_passive_meeting_inside_conversation_has_one_review_receipt(self):
        text = ("We need to check the layout together, maybe today. When would you like to do it? "
                "Should we have a project meeting tomorrow from 7 to 8 pm? Seven works for me.")
        row = self.say(text, "passive")
        self.assertEqual(row["text"], text)
        self.assertEqual(row["status"], "processed")
        receipt, = self.service.transcript_actions(row["id"])
        self.assertEqual(receipt["status"], "needs_clarification")
        self.assertEqual(receipt["title"], "Project meeting")
        self.assertEqual((receipt["start_at"], receipt["end_at"]), (local("19:00", 5), local("20:00", 5)))
        self.assertIsNone(receipt["remind_at"])
        self.say("Shall we have a project meeting tomorrow from seven to eight p.m.?", "passive")
        self.assertEqual(len(self.db.items()), 1)
        self.assertFalse(self.db.all("SELECT * FROM reminders"))

    def test_passive_invitation_survives_transcription_without_sentence_breaks(self):
        row = self.say("that sounds fine what time should we meet tomorrow 7-8pm", "passive")
        action, = self.service.transcript_actions(row["id"])
        self.assertEqual((action["start_at"], action["end_at"]), (local("19:00", 5), local("20:00", 5)))
        self.assertEqual(action["status"], "needs_clarification")

    def test_passive_context_must_not_hide_rejection_examples_or_other_actions(self):
        question = "Should we have a project meeting tomorrow from 7 to 8 pm?"
        for text in ("For example, " + question, "She asked, " + question, "If he agrees, " + question,
                     "Remind me to call tonight. " + question, question + " No, I can't.",
                     question + " Nine works for me.", question + " Actually make that Friday.",
                     question + " Should we meet tomorrow from 9 to 10 pm?",
                     "What time? Should we meet from 7 to 8 pm?"):
            with self.subTest(text=text):
                self.assertEqual(self.say(text, "passive")["status"], "queued")
                self.assertFalse(self.db.items())

    def test_chinese_proposal_still_bypasses_model(self):
        row = self.say("我们明晚要不要开会？七点开到八点。", "passive")
        self.assertEqual(row["status"], "processed")
        item, = self.db.items()
        self.assertEqual(item["status"], "needs_clarification")
        self.assertEqual(item["start_at"], local("19:00", 5))
        self.assertIsNone(item["remind_at"])

    def test_shift_and_reminder_use_one_version_and_one_pending_alert_even_on_retry(self):
        original = self.event("Project meeting", "19:00", "20:00", day=5)
        row = self.say(MOVE, key="retry")
        self.assertEqual(row["relation"], "time_shift")
        self.assertEqual(self.say(MOVE, key="retry")["id"], row["id"])
        action, = self.service.transcript_actions(row["id"])
        self.assertEqual(action["action"], "update")
        updated, = self.db.items()
        self.assertEqual(updated["id"], original["id"])
        self.assertEqual(updated["version"], original["version"] + 1)
        self.assertEqual((updated["start_at"], updated["end_at"]), (local("20:00", 5), local("21:00", 5)))
        self.assertEqual(updated["remind_at"], local("19:45", 5))
        self.assertEqual(self.db.all("SELECT item_id,due_at FROM reminders WHERE status='pending'"),
                         [{"item_id": original["id"], "due_at": local("19:45", 5)}])

    def test_ambiguous_shift_asks_first_then_accepts_the_original_start_time(self):
        first = self.event("Project meeting", "16:00", "17:00", day=5)
        later = self.event("Project meeting", "19:00", "20:00", day=5)
        before = self.calendar_state()
        row = self.say(MOVE)
        self.assertEqual(row["relation"], "target_check")
        self.assertIn("Which", row["result"])
        self.assertIn("4:00 PM", row["result"])
        self.assertIn("7:00 PM", row["result"])
        self.assertEqual(self.calendar_state(), before)
        row = self.say("Move tomorrow's project meeting at seven p.m. an hour later "
                       "and remind me fifteen minutes ahead.")
        self.assertEqual(row["relation"], "time_shift")
        self.assertEqual(self.db.item(first["id"]), first)
        self.assertEqual(self.db.item(later["id"])["start_at"], local("20:00", 5))
        self.assertEqual(self.db.item(later["id"])["remind_at"], local("19:45", 5))

    def test_shift_refuses_missing_partial_or_past_target(self):
        self.event("Other project meeting", "19:00", "20:00", day=5)
        self.event("Project meeting", "09:00", "10:00")
        before = self.calendar_state()
        for phrase in (MOVE, "Move today's project meeting one hour later.",
                       "Move tomorrow's project meeting at four PM one hour later."):
            with self.subTest(phrase=phrase):
                self.assertEqual(self.say(phrase)["relation"], "target_check")
                self.assertEqual(self.calendar_state(), before)

    def test_passive_edit_cannot_move_an_existing_meeting(self):
        original = self.event("Project meeting", "19:00", "20:00", day=5)
        before = self.calendar_state()
        row = self.say(MOVE, "passive")
        self.assertEqual(self.service.transcript_actions(row["id"]), [])
        payload = deepseek.prepare(self.service, row)
        self.assertEqual(payload["open_items"], [])
        reply = {"actions": [{"tool": "update_item", "args": {
            "item_id": original["id"], "expected_version": original["version"],
            "start_at": local("20:00", 5), "end_at": local("21:00", 5)}}]}
        with self.assertRaises(RuntimeError):
            deepseek.commit(self.service, row, payload, reply)
        self.assertEqual(self.calendar_state(), before)

    def test_deepseek_prefers_relevant_titles_in_both_languages_and_respects_mode(self):
        english = self.event("Project meeting", "13:00", "14:00")
        chinese = self.event("物理实验", "15:00", "16:00")
        for i in range(22):
            self.event(f"Other {i}", "20:00", "21:00")
        for phrase, target in (("Reschedule the PROJECT MEETING for next week.", english),
                               ("把物理实验改到下周。", chinese)):
            row = self.say(phrase)
            self.assertEqual(row["status"], "queued")
            payload = deepseek.prepare(self.service, row)
            self.assertEqual(payload["local_today"], "2030-04-04")
            self.assertEqual(len(payload["open_items"]), 20)
            self.assertEqual(payload["open_items"][0]["id"], target["id"])
            self.assertEqual(deepseek.prepare(self.service, self.say(phrase, "passive"))["open_items"], [])
            before = self.calendar_state()
            reply = deepseek.commit(self.service, row, payload, {"actions": [], "need_target": True})
            self.assertIn("Which" if target == english else "请", reply["summary"])
            self.assertEqual(self.calendar_state(), before)
