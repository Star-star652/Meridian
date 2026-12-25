"""Run with the project's Python. No SSH, microphone or model access."""
import sys
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import memory_link
from recall import Index
from store import Store


class MemoryLinkTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name))
        self.addCleanup(self.store.close)
        self.store.settings({"enabled": True})
        self.store.save({"kind": "preference", "label": "Project Meeting",
                         "detail": "Remind me 15 minutes before."})
        self.store.save({"kind": "event", "label": "Presentation",
                         "detail": "Room 101. Open Slides.pptx."})
        index = Index(self.store)
        self.channel = Mock()
        self.channel.lookup.side_effect = lambda ctx: index.lookup(ctx["text"],ctx["mode"])

    def request(self,text="Schedule a project meeting tomorrow from 7 to 8 PM.",
                title="Project meeting",mode="ptt",tool="create_item",**args):
        current={"mode":mode,"recorded_at":"2031-01-09T09:00:00+08:00","text":text}
        payload={"current_transcript":current,"open_items":[]}
        data=dict(title=title,start_at="2031-01-10T19:00:00+08:00",**args)
        provider=Mock(return_value={"actions":[{"tool":tool,"args":data}]})
        plan=memory_link.complete(None,None,payload,self.channel,send=provider)
        provider.assert_called_once()
        self.assertEqual(current["text"],text)
        return provider.call_args.args[2],plan["actions"][0]["args"]

    def test_preference_applied_after_model_and_never_in_cloud_request(self):
        sent,args=self.request(title="The PROJECT Meeting")
        self.assertEqual(args["remind_at"],"2031-01-10T18:45:00+08:00")
        self.assertEqual(set(sent),{"current_transcript","open_items"})
        self.assertNotIn("Remind me",str(sent))
        self.assertNotIn("Slides.pptx",str(sent))
        self.store.settings({"enabled":False})
        other,unmodified=self.request()
        self.assertEqual(other,sent)
        self.assertNotIn("remind_at",unmodified)

    def test_explicit_overrides_and_nonmatching_plans_win(self):
        for kw in [{"mode":"passive"},{"tool":"update_item"},{"title":"Project meeting planning"},
                   {"status":"needs_clarification"},{"text":"Schedule a project meeting without alerts."}]:
            _,args=self.request(**kw)
            self.assertNotIn("remind_at",args)
        explicit="2031-01-10T18:55:00+08:00"
        _,args=self.request(remind_at=explicit)
        self.assertEqual(args["remind_at"],explicit)

    def test_routine_requires_date_and_short_hints(self):
        self.store.save({"kind":"routine","label":"Team Lunch","detail":"At noon."})
        sent,args=self.request(text="Schedule team lunch tomorrow as usual.",title="Team Lunch")
        self.assertEqual(sent["参考"],[["惯例","team lunch","At noon."]])
        self.assertLessEqual(memory_link.size({"参考":sent["参考"]})+len(memory_link.RULE.encode()),
                             memory_link.MAX_EXTRA)
        self.assertTrue(args["start_at"])
        _,args=self.request(text="Schedule team lunch as usual.",title="Team Lunch")
        self.assertEqual(args["status"],"needs_clarification")
        self.assertIsNone(args["start_at"])

    def test_late_lead_overlaps_provider_and_stays_private(self):
        channel=Mock(spec=memory_link.Lookup)
        pending=channel.start_lookup.return_value=Future()
        current={"mode":"ptt","text":"Schedule book club tomorrow from 10 to 11 a.m.",
                 "recorded_at":"2031-01-09T09:00:00+08:00"}
        args=dict(title="Book club",start_at="2031-01-10T10:00:00+08:00")
        def send(client,key,payload,context_rule):
            self.assertEqual(payload,{"current_transcript":current})
            self.assertEqual(context_rule,"")
            pending.set_result({"lead":["book club",10],"names":[["Book","Other"]],
                                "hints":[["偏好","book club","ignored"]]})
            return {"actions":[{"tool":"create_item","args":args}]}
        provider=Mock(side_effect=send)
        report=Mock()
        with patch.object(memory_link,"BUDGET",0):
            memory_link.complete(None,None,{"current_transcript":current},channel,provider,report)
        channel.start_lookup.assert_called_once_with(current)
        provider.assert_called_once()
        report.assert_called_once_with("RECALL 提醒偏好")
        self.assertEqual(args,dict(title="Book club",start_at="2031-01-10T10:00:00+08:00",
                                   remind_at="2031-01-10T09:50:00+08:00"))

    def test_late_lead_is_scoped_to_this_request_and_never_replaces_explicit_intent(self):
        channel=Mock(spec=memory_link.Lookup)
        report=Mock()
        for text,title,mode,tool,alert in [
                ("Book club tomorrow.","Book club planning meeting","ptt","create_item",None),
                ("Boot club tomorrow.","Book club","ptt","create_item",None),
                ("Book club tomorrow without reminders.","Book club","ptt","create_item",None),
                ("Book club tomorrow.","Book club","passive","create_item",None),
                ("Book club tomorrow.","Book club","ptt","update_item",None),
                ("Book club tomorrow.","Book club","ptt","create_item","2031-01-10T09:55:00+08:00")]:
            with self.subTest(text=text,title=title,mode=mode,tool=tool,alert=alert):
                pending=channel.start_lookup.return_value=Future()
                current=dict(mode=mode,text=text,recorded_at="2031-01-09T09:00:00+08:00")
                args=dict(title=title,start_at="2031-01-10T10:00:00+08:00",remind_at=alert)
                def send(*a,**kw):
                    pending.set_result({"lead":["book club",10]})
                    return {"actions":[{"tool":tool,"args":args}]}
                with patch.object(memory_link,"BUDGET",0):
                    memory_link.complete(None,None,{"current_transcript":current},channel,send,report)
                self.assertEqual(args["remind_at"],alert)
        report.assert_not_called()

    def test_missing_reply_cannot_reach_next_request(self):
        pending=Future()
        self.channel=Mock(spec=memory_link.Lookup)
        self.channel.start_lookup.side_effect=[pending,None]
        with patch.object(memory_link,"BUDGET",0),patch.object(memory_link,"REMINDER_GRACE",0):
            _,args=self.request()
            self.assertNotIn("remind_at",args)
            self.assertTrue(pending.cancelled())
            _,args=self.request()
            self.assertNotIn("remind_at",args)


if __name__=="__main__":
    unittest.main()
