"""Offline audio tests.  No microphone, model, network or optional packages needed."""

import asyncio
import math
import shutil
import subprocess
import tempfile
import unittest
import wave
from array import array
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ambient_calendar.audio import (
    AudioSegment,
    AudioService,
    EnergySegmenter,
    _SegmentQueue,
    _decode_pcm16,
    _encode_pcm16,
    local_whisper_endpoint,
    parse_whisper_text,
    resample_pcm16,
    select_channel,
    simplify_speech,
    write_whisper_wav,
)


def pcm(value, count):
    return _encode_pcm16(array("h", [value] * count))


class ConversionTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("uconv"), "ICU CLI is optional outside the Jetson deployment")
    def test_real_simplified_chinese(self):
        text = "週五 19:30 在 A棟開會，討論數據結構與大學物理 📝"
        expected = "周五 19:30 在 A栋开会，讨论数据结构与大学物理 📝"
        self.assertEqual(simplify_speech(text, "zh"), expected)
        self.assertEqual(simplify_speech(expected, "zh"), expected)

    def test_conversion_keeps_original_on_failure(self):
        text = "明晚七點開會"
        with patch("ambient_calendar.audio.shutil.which", return_value=None):
            self.assertEqual(simplify_speech(text, "zh"), text)
        with patch("ambient_calendar.audio.shutil.which", return_value="uconv"), \
             patch("ambient_calendar.audio.subprocess.run", side_effect=subprocess.TimeoutExpired("uconv", 1)), \
             self.assertLogs("ambient_calendar.audio", level="WARNING") as logs:
            self.assertEqual(simplify_speech(text, "zh"), text)
        self.assertNotIn(text, str(logs.output))

    def test_non_chinese_and_empty_input_skip_conversion(self):
        with patch("ambient_calendar.audio.shutil.which", side_effect=AssertionError):
            for text, language in [("", "zh"), ("Zoom 9:30", "zh"), ("What’s next today?", "en"),
                                   ("會議", "zh-TW"), ("東京", "ja")]:
                self.assertEqual(simplify_speech(text, language), text)

    def test_server_url_stays_local_and_does_not_repeat_endpoint(self):
        self.assertEqual(local_whisper_endpoint("http://127.0.0.1:8081"),
                         "http://127.0.0.1:8081/inference")
        self.assertEqual(local_whisper_endpoint("http://192.168.1.30:8081/inference/"),
                         "http://192.168.1.30:8081/inference")
        self.assertEqual(local_whisper_endpoint("http://[::1]:8081"),
                         "http://[::1]:8081/inference")
        for value in ("https://api.example.com", "http://8.8.8.8", "http://localhost@evil.com",
                      "file:///tmp/file", "http://127.0.0.1?token=x"):
            with self.subTest(url=value), self.assertRaises(ValueError):
                local_whisper_endpoint(value)

    def test_channel_selection_does_not_average_processed_and_raw_channels(self):
        stereo = _encode_pcm16(array("h", [100, -1000, 200, -2000, 300, -3000]))
        self.assertEqual(list(_decode_pcm16(select_channel(stereo, 2, 1))), [-1000, -2000, -3000])
        with self.assertRaises(ValueError):
            select_channel(stereo, 2, 2)
        with self.assertRaises(ValueError):
            select_channel(stereo[:-2], 2, 0)

    def test_resampling_preserves_duration_and_constant_level(self):
        source = pcm(1234, 480)
        output = _decode_pcm16(resample_pcm16(source, 48000))
        self.assertEqual(len(output), 160)
        self.assertTrue(all(sample == 1234 for sample in output))
        self.assertEqual(resample_pcm16(source, 16000), source)
        self.assertEqual(resample_pcm16(b"", 48000), b"")

    def test_downsampling_attenuates_out_of_band_audio(self):
        def tone(frequency):
            samples = array("h", (round(12000 * math.sin(2 * math.pi * frequency * i / 48000))
                                  for i in range(4800)))
            output = _decode_pcm16(resample_pcm16(_encode_pcm16(samples), 48000))[32:-32]
            return math.sqrt(sum(value * value for value in output) / len(output))
        self.assertLess(tone(12000), tone(1000) * 0.05)

    def test_wav_has_required_format(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.wav"
            write_whisper_wav(path, pcm(-300, 800), 8000)
            with wave.open(str(path), "rb") as handle:
                self.assertEqual((handle.getnchannels(), handle.getsampwidth(), handle.getframerate()),
                                 (1, 2, 16000))
                self.assertEqual(handle.getnframes(), 1600)

    def test_parse_text_drops_timestamps_and_empty_audio_markers(self):
        text = "\ufeff[00:00:00.000 --> 00:00:02.000] 明天下午三点开会\n[BLANK_AUDIO]\n地点是实验室\n"
        self.assertEqual(parse_whisper_text(text), "明天下午三点开会 地点是实验室")
        self.assertEqual(parse_whisper_text("[music]\nMusic class at 9 AM\n(applause)"), "Music class at 9 AM")
        self.assertEqual(parse_whisper_text("[MUSIC] [INAUDIBLE]\n[background noise]"), "")


class SegmentTests(unittest.TestCase):
    def segmenter(self, **kwargs):
        config = {"sample_rate": 1000, "silence_seconds": 0.1,
                  "segment_seconds": 0.2, "max_segment_seconds": 0.4}
        config.update(kwargs)
        return EnergySegmenter(**config)

    def test_silence_alone_never_becomes_a_job(self):
        detector = self.segmenter()
        self.assertEqual(detector.feed(pcm(0, 1000), "passive", 100), [])
        self.assertEqual(detector.flush(), [])

    def test_passive_speech_ends_at_silence(self):
        detector = self.segmenter()
        self.assertEqual(detector.feed(pcm(2000, 120), "passive", 100), [])
        jobs = detector.feed(pcm(0, 200), "passive", 100.12)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(len(jobs[0].pcm) // 2, 220)
        self.assertEqual(jobs[0].started_at, 100)
        self.assertEqual(detector.flush(), [])

    def test_continuous_speech_is_bounded_without_lost_or_reused_samples(self):
        detector = self.segmenter()
        jobs = detector.feed(pcm(1500, 950), "passive", 100)
        jobs.extend(detector.flush())
        self.assertEqual([len(job.pcm) // 2 for job in jobs], [400, 400, 150])
        self.assertEqual(b"".join(job.pcm for job in jobs), pcm(1500, 950))
        self.assertAlmostEqual(jobs[1].started_at, 100.4)

    def test_ptt_waits_for_release_despite_silence(self):
        detector = self.segmenter(max_segment_seconds=2)
        self.assertEqual(detector.feed(pcm(2000, 100) + pcm(0, 300), "ptt", 100), [])
        jobs = detector.change_mode(None)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].mode, "ptt")
        self.assertEqual(len(jobs[0].pcm) // 2, 400)

    def test_ptt_and_passive_have_disjoint_audio(self):
        detector = self.segmenter()
        jobs = detector.feed(pcm(1000, 100), "passive", 100)
        jobs.extend(detector.feed(pcm(2000, 100), "ptt", 100.1))
        jobs.extend(detector.feed(pcm(3000, 100), "passive", 100.2))
        jobs.extend(detector.change_mode(None))
        self.assertEqual([job.mode for job in jobs], ["passive", "ptt", "passive"])
        self.assertEqual([job.pcm for job in jobs], [pcm(1000, 100), pcm(2000, 100), pcm(3000, 100)])
        self.assertTrue(jobs[1].recorded_at.endswith("+00:00"))


class QueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_ptt_runs_before_queued_passive_audio(self):
        queue = _SegmentQueue(3)
        passive = AudioSegment(pcm(1000, 10), 16000, "passive", 1)
        active = AudioSegment(pcm(2000, 10), 16000, "ptt", 2)
        queue.put(passive)
        queue.put(active)
        self.assertEqual(await queue.get(), active)
        self.assertEqual(await queue.get(), passive)

    async def test_full_queue_evicts_passive_but_never_ptt_for_passive(self):
        queue = _SegmentQueue(2)
        passive = AudioSegment(b"", 16000, "passive", 1)
        active = AudioSegment(b"", 16000, "ptt", 2)
        queue.put(passive)
        queue.put(active)
        self.assertEqual(queue.put(active), (True, 1))
        self.assertEqual(queue.put(passive), (False, 1))
        self.assertEqual(len(queue), 2)
        self.assertEqual((await queue.get()).mode, "ptt")


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_does_not_import_or_open_audio(self):
        service = AudioService({}, AsyncMock())
        with patch("ambient_calendar.audio.importlib.import_module", side_effect=AssertionError("imported")):
            await service.start()
            self.assertIsNone(service._stream)
            self.assertFalse(service._ambient)
            self.assertFalse(service._ptt)
            await service.stop()

    async def test_one_shared_stream_for_passive_and_ptt(self):
        streams = []
        class FakeStream:
            def __init__(self, **kwargs):
                self.settings = kwargs
                self.active = False
                self.closed = False
                streams.append(self)
            def start(self):
                self.active = True
            def stop(self):
                self.active = False
            def close(self):
                self.closed = True
        fake_sounddevice = SimpleNamespace(RawInputStream=FakeStream, check_input_settings=lambda **kwargs: None)
        service = AudioService({"enabled": True}, AsyncMock())
        with patch.object(service, "_availability_error", return_value=None), \
             patch("ambient_calendar.audio.importlib.import_module", return_value=fake_sounddevice):
            await service.start()
            self.assertEqual(streams, [])
            await service.set_ambient(True)
            await service.ptt_start()
            await service.ptt_stop()
            self.assertEqual(len(streams), 1)
            self.assertTrue(streams[0].active)
            await service.set_ambient(False)
            self.assertFalse(streams[0].active)
            self.assertTrue(streams[0].closed)
            await service.stop()

    async def test_capture_packets_are_bounded(self):
        service = AudioService({"capture_queue_size": 4}, AsyncMock())
        service._running = True
        service._capture_mode = "passive"
        for _ in range(20):
            service._capture_callback(pcm(1000, 100), 100, None, None)
        self.assertEqual(len(service._packets), 4)
        self.assertEqual(service._dropped_frames, 16)
        await service.stop()
        self.assertEqual(len(service._packets), 0)

    async def test_local_cli_uses_argument_array_and_cleans_temporary_files(self):
        service = AudioService({"whisper_binary": "/tools/whisper-cli",
                                "whisper_model": "/models/model with spaces;$literal.bin"}, AsyncMock())
        seen = {}
        class FakeProcess:
            returncode = 0
            async def communicate(self):
                return None, None
        async def create(*args, **kwargs):
            seen["args"] = args
            seen["kwargs"] = kwargs
            path = Path(args[args.index("-f") + 1])
            seen["directory"] = path.parent
            self.assertTrue(path.is_file())
            prefix = args[args.index("-of") + 1]
            Path(prefix + ".txt").write_text("明天下午三点开会\n", encoding="utf-8")
            return FakeProcess()
        with patch("ambient_calendar.audio.asyncio.create_subprocess_exec", side_effect=create):
            result = await service._transcribe(AudioSegment(pcm(1000, 100), 16000, "ptt", 100))
        self.assertEqual(result, "明天下午三点开会")
        self.assertIn("/models/model with spaces;$literal.bin", seen["args"])
        self.assertNotIn("shell", seen["kwargs"])
        self.assertFalse(seen["directory"].exists())

    async def test_cancelled_transcription_terminates_process_and_removes_audio(self):
        service = AudioService({}, AsyncMock())
        started = asyncio.Event()
        seen = {}
        class FakeProcess:
            returncode = None
            terminated = False
            async def communicate(self):
                started.set()
                await asyncio.Event().wait()
            def terminate(self):
                self.terminated = True
                self.returncode = -15
            async def wait(self):
                return self.returncode
        process = FakeProcess()
        async def create(*args, **kwargs):
            seen["directory"] = Path(args[args.index("-f") + 1]).parent
            return process
        with patch("ambient_calendar.audio.asyncio.create_subprocess_exec", side_effect=create):
            task = asyncio.create_task(service._transcribe(AudioSegment(pcm(1000, 100), 16000, "ptt", 100)))
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(process.terminated)
        self.assertFalse(seen["directory"].exists())
        self.assertIsNone(service._process)


class PTTTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.delivered = asyncio.Event()
        self.callback = AsyncMock(side_effect=lambda *args: self.delivered.set())
        self.service = AudioService({"ptt_timeout_seconds": 1}, self.callback)
        self.streams = []

        class FakeStream:
            active = True
            closed = False
            def stop(self):
                self.active = False
            def close(self):
                self.closed = True

        async def open_capture():
            if self.service._stream is None:
                stream = FakeStream()
                self.streams.append(stream)
                self.service._stream = stream
        self.opener = patch.object(self.service, "_open_capture", side_effect=open_capture)
        self.transcriber = patch.object(self.service, "_transcribe", return_value="明天下午开会")
        self.opener.start()
        self.transcriber.start()

    async def asyncTearDown(self):
        await self.service.stop()
        self.opener.stop()
        self.transcriber.stop()

    async def test_timeout_releases_segment_and_stops_capture_without_browser(self):
        await self.service.ptt_start()
        timer = self.service._ptt_timeout_task
        self.service._capture_callback(pcm(2000, 1600), 1600, None, None)
        await asyncio.wait_for(asyncio.shield(timer), 2)
        await asyncio.wait_for(self.delivered.wait(), 1)
        self.assertFalse(self.service._ptt)
        self.assertIsNone(self.service._capture_mode)
        self.assertIsNone(self.service._stream)
        self.assertTrue(self.streams[0].closed)
        self.assertIn("automatically", self.service.status()["warning"])
        self.assertEqual(self.callback.await_args.args[1], "ptt")
        self.service._capture_callback(pcm(2000, 1600), 1600, None, None)
        self.assertEqual(len(self.service._packets), 0)

    async def test_timeout_restores_existing_passive_mode(self):
        await self.service.set_ambient(True)
        await self.service.ptt_start()
        timer = self.service._ptt_timeout_task
        await asyncio.wait_for(asyncio.shield(timer), 2)
        self.assertFalse(self.service._ptt)
        self.assertTrue(self.service._ambient)
        self.assertEqual(self.service._capture_mode, "passive")
        self.assertTrue(self.streams[0].active)
        self.assertFalse(self.streams[0].closed)

    async def test_service_stop_cancels_pending_timeout_task(self):
        await self.service.ptt_start()
        timer = self.service._ptt_timeout_task
        await self.service.stop()
        self.assertTrue(timer.done())
        self.assertTrue(timer.cancelled())
        self.assertIsNone(self.service._ptt_timeout_task)
        self.assertIsNone(self.service._ptt_deadline)
        self.assertIsNone(self.service._stream)

    async def test_normal_release_cancels_pending_timeout_task(self):
        await self.service.ptt_start()
        timer = self.service._ptt_timeout_task
        await self.service.ptt_stop()
        self.assertTrue(timer.done())
        self.assertTrue(timer.cancelled())
        self.assertIsNone(self.service._ptt_timeout_task)
        self.assertIsNone(self.service._capture_warning)


class ServerBackendTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        try:
            import httpx
        except ImportError:
            self.skipTest("httpx is an optional dependency of the server backend")
        self.httpx = httpx
        self.original_client = httpx.AsyncClient
        self.service = AudioService({"enabled": True, "whisper_backend": "server"}, AsyncMock())

    def client_factory(self, handler, options):
        def create(**kwargs):
            options.update(kwargs)
            kwargs["transport"] = self.httpx.MockTransport(handler)
            return self.original_client(**kwargs)
        return create

    async def test_server_mode_needs_neither_local_binary_nor_model(self):
        with patch("ambient_calendar.audio.importlib.util.find_spec", return_value=object()), \
             patch("ambient_calendar.audio.shutil.which", side_effect=AssertionError("checked CLI")), \
             patch("ambient_calendar.audio.Path.is_file", side_effect=AssertionError("checked model")):
            self.assertIsNone(self.service._availability_error())
        self.assertEqual(self.service.whisper_backend, "server")

    async def test_server_multipart_json_and_temporary_wav_cleanup(self):
        options, written = {}, []
        async def handler(request):
            self.assertEqual(str(request.url), "http://127.0.0.1:8081/inference")
            self.assertEqual(request.method, "POST")
            self.assertIn("multipart/form-data", request.headers["content-type"])
            body = await request.aread()
            self.assertIn(b"RIFF", body)
            self.assertIn(b'name="file"; filename="input.wav"', body)
            self.assertIn(b'name="language"', body)
            self.assertIn(b'name="response_format"', body)
            return self.httpx.Response(200, json={"text": "明天下午三点开会\n"})
        def write(path, data, rate):
            written.append(path)
            write_whisper_wav(path, data, rate)
        with patch("httpx.AsyncClient", side_effect=self.client_factory(handler, options)), \
             patch("ambient_calendar.audio.write_whisper_wav", side_effect=write):
            result = await self.service._transcribe(AudioSegment(pcm(1000, 100), 16000, "ptt", 100))
        self.assertEqual(result, "明天下午三点开会")
        self.assertFalse(options["trust_env"])
        self.assertFalse(options["follow_redirects"])
        self.assertFalse(written[0].parent.exists())

    async def test_server_receives_per_segment_language_and_keeps_no_context(self):
        languages = []
        async def handler(request):
            body = await request.aread()
            self.assertIn(b'name="no_context"\r\n\r\ntrue\r\n', body)
            languages.append(body.split(b'name="language"\r\n\r\n')[1].split(b"\r\n")[0])
            return self.httpx.Response(200, json={"text": "Project meeting at 7 PM"})
        with patch("httpx.AsyncClient", side_effect=self.client_factory(handler, {})):
            for mode, language in (("ptt", "en"), ("passive", "en"), ("passive", None)):
                audio = AudioSegment(pcm(1000, 100), 16000, mode, 100, language=language)
                self.assertEqual(await self.service._transcribe(audio), "Project meeting at 7 PM")
        self.assertEqual(languages, [b"en", b"en", b"zh"])

    async def test_plain_text_with_timestamps_is_not_mistaken_for_json(self):
        def handler(request):
            return self.httpx.Response(200, text="[00:00:00.000 --> 00:00:01.000] 明天交报告\n")
        with patch("httpx.AsyncClient", side_effect=self.client_factory(handler, {})):
            result = await self.service._transcribe(AudioSegment(pcm(1000, 100), 16000, "ptt", 100))
        self.assertEqual(result, "明天交报告")

    async def test_chinese_speech_normalized_after_whisper_for_both_modes(self):
        traditional, simplified = "明天早上八點上課", "明天早上八点上课"
        with patch.object(self.service, "_transcribe_server", return_value=traditional), \
             patch("ambient_calendar.audio.shutil.which", return_value="/usr/bin/uconv"), \
             patch("ambient_calendar.audio.subprocess.run", return_value=SimpleNamespace(stdout=simplified.encode())) as run:
            for mode, language in (("ptt", "zh"), ("passive", None), ("passive", "en")):
                result = await self.service._transcribe(AudioSegment(pcm(1000, 100), 16000, mode, 100, language=language))
                self.assertEqual(result, simplified)
                self.assertEqual(run.call_args.kwargs["input"], traditional.encode())
                self.assertNotIn(traditional, str(run.call_args.args))

    async def test_vad_filters_only_passive_audio_without_detected_speech(self):
        def handler(request):
            return self.httpx.Response(200, json={"text": "明天九点"})

        detector = AsyncMock(side_effect=[b"\nDetected 0 speech segments:\n", b"\nDetected 1 speech segments:\n"])
        passive = AudioSegment(pcm(1000, 100), 16000, "passive", 100, language="en")
        active = AudioSegment(pcm(1000, 100), 16000, "ptt", 100)
        with patch("httpx.AsyncClient", side_effect=self.client_factory(handler, {})), \
             patch.object(self.service, "_run_audio_process", detector):
            self.assertEqual(await self.service._transcribe(passive), "明天九点")
            self.service.config["whisper_vad_model"] = "/models/silero.bin"
            self.assertEqual(await self.service._transcribe(passive), "")
            self.assertEqual(await self.service._transcribe(passive), "明天九点")
            self.assertEqual(await self.service._transcribe(active), "明天九点")

        self.assertEqual(detector.await_count, 2)

    async def test_non_200_response_is_an_explicit_error_including_redirect(self):
        for status in (302, 503):
            def handler(request):
                return self.httpx.Response(status, headers={"location": "https://example.com"})
            with self.subTest(status=status), \
                 patch("httpx.AsyncClient", side_effect=self.client_factory(handler, {})), \
                 self.assertRaisesRegex(RuntimeError, f"HTTP {status}"):
                await self.service._transcribe(AudioSegment(pcm(1000, 100), 16000, "ptt", 100))

    async def test_timeout_has_clear_error(self):
        def handler(request):
            raise self.httpx.ReadTimeout("no response", request=request)
        with patch("httpx.AsyncClient", side_effect=self.client_factory(handler, {})), \
             self.assertRaisesRegex(RuntimeError, "whisper-server exceeded.*timeout"):
            await self.service._transcribe(AudioSegment(pcm(1000, 100), 16000, "ptt", 100))

    async def test_malformed_json_and_html_are_not_delivered_as_transcripts(self):
        responses = [self.httpx.Response(200, content=b"{not json", headers={"content-type": "application/json"}),
                     self.httpx.Response(200, json={"error": "inference failed"}),
                     self.httpx.Response(200, text="<html>Login</html>", headers={"content-type": "text/html"})]
        for response in responses:
            with self.subTest(response=response), \
                 patch("httpx.AsyncClient", side_effect=self.client_factory(lambda request: response, {})), \
                 self.assertRaises(RuntimeError):
                await self.service._transcribe(AudioSegment(pcm(1000, 100), 16000, "ptt", 100))

    async def test_cancelled_http_request_removes_its_temporary_wav(self):
        started, written = asyncio.Event(), []
        async def handler(request):
            started.set()
            await asyncio.Event().wait()
        def write(path, data, rate):
            written.append(path)
            write_whisper_wav(path, data, rate)
        with patch("httpx.AsyncClient", side_effect=self.client_factory(handler, {})), \
             patch("ambient_calendar.audio.write_whisper_wav", side_effect=write):
            task = asyncio.create_task(self.service._transcribe(AudioSegment(pcm(1000, 100), 16000, "ptt", 100)))
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(written[0].parent.exists())


if __name__ == "__main__":
    unittest.main()
