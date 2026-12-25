"""Browser WAV ingress tests; no microphone, model or external service is used."""
import asyncio
import io
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4
import wave

from fastapi.testclient import TestClient

from ambient_calendar.audio import AudioService, BROWSER_AUDIO_MAX_BYTES, browser_audio_segment
from ambient_calendar.config import Config
from ambient_calendar.main import create_app


RECORDED_AT = "2026-11-17T15:00:00+08:00"


def wav_bytes(frames=3200, *, channels=1, width=2, rate=16000, value=12):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(width)
        writer.setframerate(rate)
        writer.writeframes(bytes([value]) * frames * channels * width)
    return buffer.getvalue()


async def blocked_asr(segment):
    await asyncio.sleep(3600)
    return "not reached"


class BrowserAudioAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = Config(data_dir=Path(self.temp.name), background_workers=False,
                             audio={"input": "browser", "enabled": True,
                                    "whisper_backend": "server"})
        self.payload = wav_bytes()
        self.request_id = str(uuid4())

    def tearDown(self):
        self.temp.cleanup()

    def upload(self, client, *, data=None, request_id=None, mode="passive",
               recorded_at=RECORDED_AT, headers=None, language=None):
        return client.post("/api/audio/upload", params={
            "mode": mode, "recorded_at": recorded_at,
            "request_id": request_id or self.request_id,
            **({"language": language} if language is not None else {}),
        }, content=self.payload if data is None else data,
            headers={"Content-Type": "audio/wav", **(headers or {})})

    def wait_for_status(self, client, status, request_id=None):
        request_id = request_id or self.request_id
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            state = client.get("/api/state").json()
            receipt = next((r for r in state["audio_uploads"] if r["request_id"] == request_id), None)
            if receipt and receipt["status"] == status:
                return state
            time.sleep(0.005)
        self.fail(f"Upload did not reach {status}: {state}")

    def test_upload_reaches_asr_and_persists_stable_transcript_key(self):
        asr = AsyncMock(return_value="小陈，三分钟后讨论项目，持续十分钟。")
        with patch.object(AudioService, "_transcribe", asr), TestClient(create_app(self.config)) as client:
            response = self.upload(client, mode="ptt")
            self.assertEqual(response.status_code, 202, response.text)
            self.assertTrue(response.json()["accepted"])
            state = self.wait_for_status(client, "transcribed")
            transcript = state["transcripts"][0]
            self.assertEqual(transcript["mode"], "ptt")
            self.assertEqual(transcript["recorded_at"], "2026-11-17T07:00:00.000000+00:00")
            self.assertEqual(transcript["idempotency_key"], "browser-audio:" + self.request_id)
            self.assertEqual(asr.await_args.args[0].pcm, bytes([12]) * 6400)
            self.assertEqual(asr.await_args.args[0].language, "zh")
            self.assertEqual(state["audio"]["asr_status"], "ready")
            self.assertEqual(state["audio"]["languages"], ["zh", "en"])

    def test_english_upload_and_retry_are_scoped_to_each_recording(self):
        asr = AsyncMock(side_effect=["Thanks for watching!", "What is next today?", "下午三点上课"])
        with patch.object(AudioService, "_transcribe_server", asr), TestClient(create_app(self.config)) as client:
            self.assertEqual(self.upload(client, language="en").status_code, 202)
            state = self.wait_for_status(client, "transcribed")
            self.assertEqual(state["transcripts"][0]["relation"], "subtitle_noise")
            self.assertTrue(self.upload(client, language="en").json()["duplicate"])
            self.assertEqual(self.upload(client, language="zh").status_code, 409)
            for language in ("en", None):
                next_id = str(uuid4())
                response = self.upload(client, mode="ptt", language=language, request_id=next_id)
                self.assertEqual(response.status_code, 202)
                self.wait_for_status(client, "transcribed", next_id)
        self.assertEqual([call.args[1] for call in asr.await_args_list], ["en", "en", "zh"])

    def test_retries_while_pending_do_not_queue_twice(self):
        asr = AsyncMock(side_effect=blocked_asr)
        with patch.object(AudioService, "_transcribe", asr), TestClient(create_app(self.config)) as client:
            self.assertEqual(self.upload(client).status_code, 202)
            self.wait_for_status(client, "processing")
            response = self.upload(client)
            self.assertEqual(response.status_code, 202)
            self.assertTrue(response.json()["duplicate"])
            self.assertEqual(len(client.app.state.service.audio._queue), 0)
            self.assertEqual(asr.await_count, 1)

    def test_completed_request_deduplicates_after_restart(self):
        asr = AsyncMock(return_value="明晚八点前我要提交报告。")
        with patch.object(AudioService, "_transcribe", asr):
            with TestClient(create_app(self.config)) as client:
                self.assertEqual(self.upload(client).status_code, 202)
                self.wait_for_status(client, "transcribed")
            with TestClient(create_app(self.config)) as client:
                response = self.upload(client, language="zh")
                self.assertEqual(response.status_code, 202)
                self.assertTrue(response.json()["duplicate"])
                self.assertEqual(len(client.get("/api/state").json()["transcripts"]), 1)
                self.assertEqual(asr.await_count, 1)

    def test_same_id_with_different_audio_language_mode_or_time_is_conflict(self):
        with patch.object(AudioService, "_transcribe", AsyncMock(side_effect=blocked_asr)), TestClient(create_app(self.config)) as client:
            self.assertEqual(self.upload(client).status_code, 202)
            for changes in ({"data": wav_bytes(value=13)}, {"mode": "ptt"}, {"language": "en"},
                            {"recorded_at": "2026-11-17T15:00:01+08:00"}):
                with self.subTest(changes=changes.keys()):
                    self.assertEqual(self.upload(client, **changes).status_code, 409)

    def test_queue_full_rejects_without_evicting_accepted_audio(self):
        self.config.audio["queue_size"] = 1
        with patch.object(AudioService, "_transcribe", AsyncMock(side_effect=blocked_asr)), TestClient(create_app(self.config)) as client:
            self.assertEqual(self.upload(client).status_code, 202)
            self.wait_for_status(client, "processing")
            queued_id, rejected_id = str(uuid4()), str(uuid4())
            self.assertEqual(self.upload(client, request_id=queued_id).status_code, 202)
            self.assertEqual(self.upload(client, request_id=rejected_id, mode="ptt").status_code, 429)
            state = client.get("/api/state").json()
            self.assertEqual({r["request_id"] for r in state["audio_uploads"]}, {self.request_id, queued_id})
            self.assertEqual(len(client.app.state.service.audio._queue), 1)

    def test_failed_asr_is_visible_and_same_request_can_retry(self):
        asr = AsyncMock(side_effect=[RuntimeError("Whisper test server unavailable"), "重试后识别文字"])
        with patch.object(AudioService, "_transcribe", asr), TestClient(create_app(self.config)) as client:
            self.assertEqual(self.upload(client).status_code, 202)
            failed = self.wait_for_status(client, "failed")
            self.assertIn("Whisper test server unavailable", failed["audio_uploads"][0]["error"])
            self.assertEqual(failed["audio"]["asr_status"], "error")
            self.assertEqual(failed["transcripts"], [])
            self.assertEqual(self.upload(client).status_code, 202)
            state = self.wait_for_status(client, "transcribed")
            self.assertEqual(len(state["transcripts"]), 1)
            self.assertEqual(asr.await_count, 2)

    def test_empty_asr_does_not_create_a_transcript_or_repeat_work(self):
        asr = AsyncMock(return_value="")
        with patch.object(AudioService, "_transcribe", asr), TestClient(create_app(self.config)) as client:
            self.assertEqual(self.upload(client).status_code, 202)
            state = self.wait_for_status(client, "empty")
            self.assertEqual(state["transcripts"], [])
            self.assertTrue(state["audio_uploads"][0]["error"])
            self.assertTrue(self.upload(client).json()["duplicate"])
            self.assertEqual(asr.await_count, 1)

    def test_shutdown_marks_interrupted_and_allows_reupload(self):
        with patch.object(AudioService, "_transcribe", AsyncMock(side_effect=blocked_asr)):
            with TestClient(create_app(self.config)) as client:
                self.assertEqual(self.upload(client).status_code, 202)
                self.wait_for_status(client, "processing")
        with patch.object(AudioService, "_transcribe", AsyncMock(return_value="恢复后识别文字")), TestClient(create_app(self.config)) as client:
            self.assertEqual(client.get("/api/state").json()["audio_uploads"][0]["status"], "interrupted")
            self.assertEqual(self.upload(client).status_code, 202)
            self.wait_for_status(client, "transcribed")

    def test_disabled_audio_and_device_input_reject_upload(self):
        for audio in ({"input": "browser", "enabled": False}, {"input": "device", "enabled": True}):
            with self.subTest(audio=audio):
                self.config.audio = audio
                with TestClient(create_app(self.config)) as client:
                    self.assertEqual(self.upload(client).status_code, 503)
                    self.assertEqual(client.get("/api/state").json()["audio_uploads"], [])

    def test_upload_requires_same_auth_and_origin_as_other_apis(self):
        self.config.app_token = "browser-audio-test-token-more-than-24-chars"
        auth = {"Authorization": "Bearer " + self.config.app_token}
        with patch.object(AudioService, "_transcribe", AsyncMock(side_effect=blocked_asr)), TestClient(create_app(self.config)) as client:
            self.assertEqual(self.upload(client).status_code, 401)
            self.assertEqual(self.upload(client, headers={**auth, "Origin": "https://wrong.invalid"}).status_code, 403)
            self.assertEqual(self.upload(client, headers={**auth, "Origin": "http://testserver"}).status_code, 202)

    def test_media_type_metadata_and_wav_format_are_validated(self):
        with TestClient(create_app(self.config)) as client:
            self.assertEqual(self.upload(client, headers={"Content-Type": "audio/webm"}).status_code, 415)
            for changes in ({"request_id": "not-uuid"}, {"mode": "bad"}, {"language": "auto"},
                            {"language": ""}, {"recorded_at": "2026-11-17T15:00:00"},
                            {"data": b"not wav"}, {"data": wav_bytes(rate=48000)}, {"data": wav_bytes(channels=2)},
                            {"data": wav_bytes(width=1)}, {"data": wav_bytes(frames=1599)},
                            {"data": wav_bytes(frames=480001)}, {"data": self.payload[:-2]}):
                with self.subTest(changes=changes.keys()):
                    self.assertEqual(self.upload(client, **changes).status_code, 422)
            self.assertEqual(client.get("/api/state").json()["audio_uploads"], [])

    def test_streaming_body_limit_does_not_trust_content_length(self):
        with TestClient(create_app(self.config)) as client:
            oversized = b"x" * (BROWSER_AUDIO_MAX_BYTES + 1)
            self.assertEqual(self.upload(client, data=oversized).status_code, 413)
            self.assertEqual(self.upload(client, data=oversized, headers={"Content-Length": "1"}).status_code, 413)
            chunks = (b"x" * 65536 for _ in range(17))
            self.assertEqual(self.upload(client, data=chunks).status_code, 413)
            self.assertEqual(client.post("/api/transcripts", content=b"x" * 65537).status_code, 413)
            self.assertEqual(client.get("/api/state").json()["audio_uploads"], [])

    def test_browser_mode_rejects_server_microphone_controls(self):
        with patch.object(AudioService, "_open_capture", AsyncMock()) as opener, TestClient(create_app(self.config)) as client:
            for url, body in (("/api/audio/ambient", {"enabled": True}),
                              ("/api/audio/ptt/start", {}), ("/api/audio/ptt/stop", {})):
                with self.subTest(url=url):
                    self.assertEqual(client.post(url, json=body).status_code, 503)
            opener.assert_not_awaited()


class BrowserAudioServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_browser_input_never_needs_sounddevice_and_keeps_asr_unverified(self):
        service = AudioService({"input": "browser", "enabled": True, "whisper_backend": "server"}, AsyncMock())
        def find_spec(name):
            self.assertEqual(name, "httpx", "Browser input must not inspect sounddevice")
            return object()
        with patch("ambient_calendar.audio.importlib.util.find_spec", side_effect=find_spec), \
                patch("ambient_calendar.audio.importlib.import_module", side_effect=AssertionError("unexpected import")):
            await service.start()
            self.assertTrue(service.status()["available"])
            self.assertEqual(service.status()["asr_status"], "unverified")
            self.assertEqual(service.status()["input"], "browser")
            self.assertEqual(await service.list_devices(), [])
            self.assertIsNone(service._stream)
            await service.stop()

    async def test_browser_ptt_precedes_queued_passive_audio(self):
        service = AudioService({"input": "browser", "enabled": True, "whisper_backend": "server"}, AsyncMock())
        await service.start()
        try:
            passive = browser_audio_segment(wav_bytes(), "passive", RECORDED_AT, str(uuid4()), "en")
            ptt = browser_audio_segment(wav_bytes(), "ptt", RECORDED_AT, str(uuid4()), "zh")
            service.enqueue_browser(passive)
            service.enqueue_browser(ptt)
            self.assertEqual(await service._queue.get(), ptt)
            self.assertEqual(await service._queue.get(), passive)
            self.assertEqual(passive.language, "en")
            self.assertEqual(ptt.language, "zh")
        finally:
            await service.stop()

    async def test_duration_endpoints_are_accepted(self):
        for frames in (1600, 480000):
            segment = browser_audio_segment(wav_bytes(frames=frames), "passive", RECORDED_AT, str(uuid4()))
            self.assertEqual(len(segment.pcm), frames * 2)


class BrowserAudioConfigTests(unittest.TestCase):
    def test_input_defaults_to_device_and_explicit_browser_is_supported(self):
        with patch.dict(os.environ, {}, clear=True), patch("dotenv.load_dotenv"):
            self.assertEqual(Config.from_env().audio["input"], "device")
        with patch.dict(os.environ, {"AUDIO_INPUT": "browser"}, clear=True), patch("dotenv.load_dotenv"):
            self.assertEqual(Config.from_env().audio["input"], "browser")
        with self.assertRaises(ValueError):
            Config(audio={"input": "invalid"}).validate()


if __name__ == "__main__":
    unittest.main()
