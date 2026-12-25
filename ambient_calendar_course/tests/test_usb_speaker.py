"""Synthetic agendas only. Tests never connect to an amplifier or a robot."""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from ambient_calendar import usb_speaker as audio
from ambient_calendar.companion import CompanionEvent, PRESET, Simulation
from ambient_calendar.config import Config
from ambient_calendar.main import create_app
from ambient_calendar.schemas import ItemCreate


URL = "/api/web-node/companion"
DAY = "2026-12-17"
CARD = dict(title="Project meeting", kind="event", status="active",
            start_at=DAY+"T07:30:00+00:00", end_at=DAY+"T08:00:00+00:00")
AGENDA = dict(date=DAY, timezone="Asia/Shanghai", items=[CARD])


class VoiceAPI(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.app = create_app(Config(data_dir=Path(tmp), app_token="fixture", background_workers=False,
                                     web_node={"usb_speaker": True}))
        self.client = self.enterContext(TestClient(self.app, headers={"Authorization": "Bearer fixture"}))
        self.ids = dict(device_id=str(uuid4()), run_id=str(uuid4()))
        self.seq = 0
        self.app.state.service.create_item(ItemCreate(title=CARD["title"], start_at=CARD["start_at"],
                                                    end_at=CARD["end_at"]))
        self.fake = self.enterContext(patch.object(audio, "play_card", AsyncMock(return_value="done")))

    def send(self, event, code=200, **data):
        self.seq += 1
        r = self.client.post(URL, json=dict(self.ids, event=event, seq=self.seq, **data))
        self.assertEqual(r.status_code, code, r.text[:160])
        return r.json()

    def test_requires_both_opt_ins_and_tokens(self):
        caps = self.client.get("/api/web-node/config").json()["capabilities"]
        self.assertTrue(caps["jetson_speaker"])
        self.assertFalse(caps["arm_control"])
        self.assertEqual(self.client.post(URL, json={}, headers={"Authorization": ""}).status_code, 401)
        self.send("open", camera=False)
        self.send("activate")
        self.send("report", day=DAY)
        self.send("play", 409, card_seq=self.seq)
        self.fake.assert_not_awaited()
        self.app.state.web_node.companion.speaker = None
        self.ids["run_id"] = str(uuid4())
        self.send("open", 409, output="orin")

    def test_only_presented_card_once_no_arbitrary_speech(self):
        self.send("open", output="orin")
        self.send("seen", target={"x":.5, "y":.5, "size":.3})
        self.send("activate")
        self.fake.assert_not_awaited()
        report = self.send("report", day=DAY)
        self.assertEqual(report["mode"], "orin")
        self.assertEqual([c["device"] for c in report["commands"]], ["screen"])
        self.assertTrue(all(c["simulated"] and not c["executed"] and not c["calls"]
                            for c in report["commands"]))
        seq = report["card_seq"]
        self.send("play", 422, card_seq=seq, text="Untrusted")
        self.send("play", 409, card_seq=seq, index=1)
        self.fake.assert_not_awaited()
        self.assertEqual(self.send("play", card_seq=seq)["playback"], "done")
        self.send("play", 409, card_seq=seq)
        self.assertEqual(self.fake.await_count, 1)
        self.assertEqual(self.fake.await_args.args[0]["items"][0]["title"], "Project meeting")
        self.assertNotIn(CARD["title"], self.client.get(URL+"/"+self.ids["device_id"]).text)
        seq = self.send("card", index=0)["card_seq"]
        self.send("multiple")
        self.send("play", 409, card_seq=seq)
        self.assertEqual(self.fake.await_count, 1)


class LocalSpeech(unittest.IsolatedAsyncioTestCase):
    def test_voice_and_time(self):
        self.assertEqual(audio.card_text(AGENDA, 0), ("en", "3:30 PM, Project meeting."))
        cn = dict(AGENDA, items=[dict(CARD, title="小组讨论")])
        self.assertEqual(audio.card_text(cn, 0), ("en", "3:30 PM, Group discussion."))
        self.assertEqual(audio.card_text(dict(AGENDA, items=[]), 0), ("en", "Your calendar is clear for the day."))
        mixed = dict(AGENDA, items=[dict(CARD, title="取消 Project 小组讨论")])
        self.assertEqual(audio.card_text(mixed, 0), ("en", "3:30 PM, Scheduled event."))
        self.assertEqual(mixed["items"][0]["title"], "取消 Project 小组讨论")
        task = dict(AGENDA, items=[dict(CARD, title="第九章课后练习", kind="task")])
        self.assertEqual(audio.card_text(task, 0), ("en", "3:30 PM, Task due."))

    async def test_only_english_piper_with_no_alternate_voice(self):
        cn = dict(AGENDA, items=[dict(CARD, title="小组讨论")])
        with patch.object(audio, "_run", AsyncMock(return_value=b"\x00\x18"*100)) as run:
            await audio.render_card(cn, 0)
            self.assertEqual(run.await_count, 1)
            self.assertIn(audio.VOICE, run.await_args.args)
            self.assertEqual(run.await_args.kwargs["data"], b"3:30 PM, Group discussion.\n")
        with patch.object(audio, "_run", AsyncMock(side_effect=OSError)) as run:
            self.assertEqual(await audio.USBSpeaker().play(object(), cn, 0), "unavailable")
            self.assertEqual(run.await_count, 1)

    async def test_never_route_to_hdmi_muted_or_busy_output(self):
        usb = b"alsa_output.usb-Generic_USB2.0_Device_test-01.analog-stereo"
        for output, status in (([b"hdmi"], "unavailable"), ([usb, b"Mute: yes"], "unavailable"),
                               ([usb, b"Mute: no", b"123"], "busy"), ([usb, b"Mute: no", b"", b""], "done")):
            with patch.object(audio, "render_card", AsyncMock(return_value=(22050, bytes(3000)))), \
                    patch.object(audio, "_run", AsyncMock(side_effect=output)) as run:
                self.assertEqual(await audio.play_card(AGENDA, 0), status)
                self.assertEqual(any(call.args[0]==audio.PAPLAY for call in run.await_args_list), status=="done")

    async def test_no_queue_and_cancel_only_owner(self):
        speaker = audio.USBSpeaker()
        first, other = object(), object()
        started = asyncio.Event()
        async def blocking(*args):
            started.set()
            await asyncio.Event().wait()
        with patch.object(audio, "play_card", blocking):
            playing = asyncio.create_task(speaker.play(first, AGENDA, 0))
            await asyncio.wait_for(started.wait(), 1)
            self.assertEqual(await speaker.play(other, AGENDA, 0), "busy")
            speaker.cancel(other)
            self.assertFalse(playing.done())
            speaker.cancel(first)
            self.assertEqual(await asyncio.wait_for(playing, 1), "cancelled")
            self.assertIsNone(speaker.task)

    async def test_stop_during_switch_cancels_pending_card(self):
        speaker, owner = audio.USBSpeaker(), object()
        started, leaving, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def blocking(*args):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                leaving.set()
                await release.wait()
        with patch.object(audio, "play_card", side_effect=blocking) as play:
            first = asyncio.create_task(speaker.play(owner, AGENDA, 0))
            await asyncio.wait_for(started.wait(), 1)
            second = asyncio.create_task(speaker.play(owner, AGENDA, 0))
            await asyncio.wait_for(leaving.wait(), 1)
            speaker.cancel(owner)
            release.set()
            results = await asyncio.wait_for(asyncio.gather(first, second), 1)
            self.assertEqual(results, ["cancelled", "cancelled"])
            self.assertEqual(play.await_count, 1)

    async def test_loss_of_face_keeps_speech_but_privacy_stop_cancels(self):
        for reason in ("multiple", "finish", "close", "pause", "lost"):
            ids = dict(device_id=uuid4(), run_id=uuid4())
            def event(seq, kind, **kwargs):
                return CompanionEvent(**ids, seq=seq, event=kind, **kwargs)
            speaker = audio.USBSpeaker()
            run = Simulation(event(1, "open", output="orin"), PRESET, "preset", speaker)
            read = AsyncMock(return_value=AGENDA)
            await run.process(event(2, "seen", target={"x":.5, "y":.4, "size":.2}), read)
            await run.process(event(3, "activate"), read)
            await run.process(event(4, "report"), read)
            with patch.object(audio, "play_card", return_value="done") as play:
                started = asyncio.Event()
                async def blocking(*args):
                    started.set()
                    await asyncio.Event().wait()
                play.side_effect = blocking
                task = asyncio.create_task(run.process(event(5, "play", card_seq=4), read))
                await asyncio.wait_for(started.wait(), 1)
                await run.process(event(6, "keepalive"), read)
                self.assertFalse(task.done())
                await run.process(event(7, reason), read)
                self.assertEqual(await asyncio.wait_for(task, 1), "cancelled")
                run.clear("close")
