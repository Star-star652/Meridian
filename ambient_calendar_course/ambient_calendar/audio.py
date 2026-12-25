"""Opt-in USB audio capture and local whisper.cpp transcription.

``start()`` starts workers, NEVER the microphone.  The HTTP application must call
``set_ambient(True)`` or ``ptt_start()`` after an explicit user action.  One
sounddevice RawInputStream serves both modes; samples captured during PTT are
excluded from passive processing.  PTT jobs precede queued passive jobs, but do
not interrupt a whisper process already running.

Only the Python standard library is imported here.  ``sounddevice`` (and its
PortAudio system library) is optional and loaded only when capture is requested.
Temporary WAV/transcript files are deleted on success, failure and cancellation.
No audio history is kept by this module.  The energy gate is intentionally a
course-project baseline, not speaker recognition or a neural speech detector.

Use ``whisper_backend=server`` for a separately started, model-resident local
whisper-server.  The default ``cli`` backend remains useful for initial setup.
The HTTP client ignores environment proxy settings and never follows redirects.

CLI/server flags are from the upstream examples, checked 2026-11-17:
https://github.com/ggml-org/whisper.cpp/blob/master/examples/cli/README.md
https://github.com/ggml-org/whisper.cpp/blob/master/examples/server/README.md
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import io
import ipaddress
import logging
import math
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import wave
from array import array
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable, Literal, get_args
from urllib.parse import urlsplit, urlunsplit


TranscriptCallback = Callable[..., Awaitable[None]]
UploadStatusCallback = Callable[[str, str, str], Awaitable[None]]
BROWSER_AUDIO_MAX_BYTES = 1024 * 1024
SpeechLanguage = Literal["zh", "en"]
UPLOAD_LANGUAGES = get_args(SpeechLanguage)


def _decode_pcm16(pcm: bytes) -> array:
    if len(pcm) % 2:
        raise ValueError("PCM16 data must contain complete 16-bit samples")
    result = array("h")
    result.frombytes(pcm)
    if sys.byteorder != "little":
        result.byteswap()
    return result


def _encode_pcm16(samples: array) -> bytes:
    result = array("h", samples)
    if sys.byteorder != "little":
        result.byteswap()
    return result.tobytes()


def select_channel(pcm: bytes, channels: int = 1, channel: int = 0) -> bytes:
    """Select one zero-based input channel from interleaved little-endian PCM16."""
    if channels < 1 or not 0 <= channel < channels:
        raise ValueError("channel must be in the range 0..channels-1")
    if len(pcm) % (2 * channels):
        raise ValueError("PCM data ends inside an interleaved frame")
    if channels == 1:
        return pcm
    return _encode_pcm16(_decode_pcm16(pcm)[channel::channels])


def resample_pcm16(pcm: bytes, source_rate: int, target_rate: int = 16000) -> bytes:
    """Band-limited, windowed-sinc mono resampling without optional packages.

    This deliberately favors correctness over speed.  Capture at 16 kHz when
    the USB device supports it to avoid conversion.  Conversion is run off the
    event loop, and filter phases are reused for rational sample-rate ratios.
    """
    if source_rate <= 0 or target_rate <= 0:
        raise ValueError("sample rates must be positive")
    samples = _decode_pcm16(pcm)
    if source_rate == target_rate or not samples:
        return pcm
    count = max(1, round(len(samples) * target_rate / source_rate))
    ratio = source_rate / target_rate
    radius = max(8, math.ceil(8 * ratio))
    cutoff = min(1.0, 1.0 / ratio) * 0.95
    phases: dict[int, list[tuple[int, float]]] = {}
    output = array("h")
    for index in range(count):
        center, phase = divmod(index * source_rate, target_rate)
        kernel = phases.get(phase)
        if kernel is None:
            fraction = phase / target_rate
            kernel = []
            for offset in range(-radius + 1, radius + 1):
                distance = offset - fraction
                if abs(distance) >= radius:
                    continue
                sinc = cutoff if abs(distance) < 1e-12 else (
                    math.sin(math.pi * cutoff * distance) / (math.pi * distance)
                )
                window = 0.5 * (1.0 + math.cos(math.pi * distance / radius))
                kernel.append((offset, sinc * window))
            phases[phase] = kernel
        value = weight_sum = 0.0
        for offset, weight in kernel:
            source_index = center + offset
            if 0 <= source_index < len(samples):
                value += samples[source_index] * weight
                weight_sum += weight
        value = value / weight_sum if weight_sum else 0.0
        output.append(max(-32768, min(32767, round(value))))
    return _encode_pcm16(output)


def write_whisper_wav(path: str | Path, pcm: bytes, sample_rate: int) -> None:
    """Write mono, 16-bit, 16 kHz WAV for the whisper.cpp CLI."""
    converted = resample_pcm16(pcm, sample_rate, 16000)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(converted)


def parse_whisper_text(text: str) -> str:
    """Parse the CLI's text *file*, never its diagnostic stderr."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", text).lstrip("\ufeff")
    lines = []
    for line in text.splitlines():
        line = re.sub(r"^\s*\[[\d:,.]+\s*-->\s*[\d:,.]+\]\s*", "", line).strip()
        # Keep spoken words (including "music" in a meeting title), but skip
        # standalone non-speech markers in both push-to-talk and ambient mode.
        if line and not re.fullmatch(
            r"(?:[\[(](?:blank_audio|silence|(?:upbeat )?music|applause|background noise|inaudible)[\])]\s*)+",
            line, re.IGNORECASE,
        ):
            lines.append(line)
    return " ".join(lines)


def simplify_speech(text: str, language: str) -> str:
    """Simplify Han characters in zh/en speech, including mixed-language names."""
    if (language.lower().replace("_", "-") not in {"zh", "zh-cn", "zh-hans", "en"}
            or not re.search(r"[\u3400-\u9fff]", text)):
        return text
    # The Jetson ships ICU's uconv. Pass the phrase on stdin, never in argv
    # or logs, and keep the recognizer result if conversion is unavailable.
    tool = shutil.which("uconv")
    if not tool:
        return text
    try:
        result = subprocess.run(
            [tool, "-f", "UTF-8", "-t", "UTF-8", "-x", "Traditional-Simplified"],
            input=text.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=1, check=True,
        ).stdout.decode("utf-8")
        if result.strip() and "\ufffd" not in result:
            return result
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    logging.getLogger(__name__).warning("Chinese speech conversion failed; keeping Whisper text")
    return text


_EN_CAPTION = re.compile(
    r"(?:thanks|thank you)(?: so much)? for (?:watching|listening)"
    r"|(?:subtitles|captions) (?:made |created |provided )?by (?:the )?amara\.org(?: community)?"
    r"|(?:please )?(?:like and subscribe|subscribe to (?:my|our|the) channel)"
)


def is_subtitle_boilerplate(text: str) -> bool:
    """Match standalone caption credits and video endings in passive transcripts."""
    phrase = unicodedata.normalize("NFKC", text).strip(" \t\r\n。.!！")
    if phrase.startswith("(") and phrase.endswith(")"):
        phrase = phrase[1:-1].strip().rstrip("。.!！")
    # Only whole credits or sign-offs qualify. Never discard a request just
    # because it also contains "thanks for watching" or mentions subtitles.
    english = " ".join(phrase.casefold().split())
    if all(_EN_CAPTION.fullmatch(part) for part in re.split(r"[.!?]+ ", english)):
        return True
    compact = re.sub(r"\s+", "", phrase)
    if re.fullmatch(r"(?:谢谢|謝謝|感谢|感謝)(?:大家)?(?:观看|觀看|收看)", compact):
        return True
    if re.fullmatch(r"(?:字幕由|由)amara\.org(?:社区|社區|社群)提供(?:的字幕)?", compact, re.IGNORECASE):
        return True
    return re.fullmatch(r"字幕(?:[制製]作)?:(?:贝尔|貝爾|jchong)", compact, re.IGNORECASE) is not None


def local_whisper_endpoint(url: str) -> str:
    """Validate an explicitly configured local address; never route to a cloud API.

    Accept localhost, loopback, RFC1918 IPv4 and IPv6 ULA literals.  DNS names
    other than localhost are deliberately excluded: use the board's private IP.
    This also makes the audio destination visible in configuration without DNS.
    """
    parsed = urlsplit(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("whisper_url must be an http(s) URL for a local whisper-server")
    if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
        raise ValueError("whisper_url must not contain credentials, query parameters or fragments")
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError("whisper_url has an invalid port")
    host = parsed.hostname.lower()
    if host != "localhost":
        try:
            address = ipaddress.ip_address(host)
        except ValueError as exc:
            raise ValueError("whisper_url must use localhost or a private IP, not a public/DNS service") from exc
        private_networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
        if not (address.is_loopback or any(address in ipaddress.ip_network(net)
                                          for net in private_networks)):
            raise ValueError("whisper_url must point to a loopback or private-network address")
    path = parsed.path.rstrip("/")
    if not path.endswith("/inference"):
        path += "/inference"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


@dataclass(frozen=True)
class AudioSegment:
    pcm: bytes
    sample_rate: int
    mode: str
    started_at: float
    request_id: str | None = None
    # Immutable per recording. Device capture and Web Node keep their own
    # configured default even when a Mac queues recordings in both languages.
    language: SpeechLanguage | None = None

    @property
    def recorded_at(self) -> str:
        return datetime.fromtimestamp(self.started_at, timezone.utc).isoformat()


def browser_audio_segment(data: bytes, mode: str, recorded_at: str, request_id: str,
                          language: SpeechLanguage | None = None) -> AudioSegment:
    """Decode only bounded PCM16 mono 16 kHz WAV uploads; never arbitrary media."""
    if len(data) > BROWSER_AUDIO_MAX_BYTES:
        raise ValueError("音频不得超过 1 MiB")
    if mode not in {"passive", "ptt"}:
        raise ValueError("mode 必须为 passive 或 ptt")
    if language is not None and language not in UPLOAD_LANGUAGES:
        raise ValueError("language 必须为 zh 或 en")
    moment = datetime.fromisoformat(recorded_at.replace("Z", "+00:00"))
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("recorded_at 必须包含时区")
    try:
        with wave.open(io.BytesIO(data), "rb") as handle:
            if (handle.getnchannels(), handle.getsampwidth(), handle.getframerate(), handle.getcomptype()) != (1, 2, 16000, "NONE"):
                raise ValueError("只接受 PCM16、单声道、16 kHz 的 WAV 音频")
            frames = handle.getnframes()
            if not 1600 <= frames <= 480000:
                raise ValueError("每段音频必须为 0.1 至 30 秒")
            pcm = handle.readframes(frames + 1)
            if len(pcm) != frames * 2:
                raise ValueError("WAV 音频数据不完整")
    except (wave.Error, EOFError) as exc:
        raise ValueError("无效的 WAV 音频") from exc
    return AudioSegment(pcm, 16000, mode, moment.timestamp(), request_id, language)


class EnergySegmenter:
    """20 ms energy windows, silence endpointing and a hard duration bound.

    Passive speech ends after ``silence_seconds``.  After the preferred duration
    it may end at a shorter 200 ms pause; continuous speech is cut at the maximum
    duration.  PTT only ends on release/mode change or at the maximum duration.
    Mode changes flush the old buffer and never reuse its samples in the new one.
    """

    def __init__(self, sample_rate: int, *, silence_seconds: float = 1.0,
                 segment_seconds: float = 15.0, max_segment_seconds: float = 30.0,
                 rms_threshold: float = 0.012):
        if sample_rate <= 0 or not 0 < silence_seconds <= max_segment_seconds:
            raise ValueError("invalid sample rate or silence duration")
        if not 0 < segment_seconds <= max_segment_seconds <= 300:
            raise ValueError("require 0 < segment_seconds <= max_segment_seconds <= 300")
        if not 0 < rms_threshold <= 1:
            raise ValueError("rms_threshold must be between 0 and 1")
        self.sample_rate = sample_rate
        self.target_samples = max(1, round(segment_seconds * sample_rate))
        self.max_samples = max(1, round(max_segment_seconds * sample_rate))
        self.silence_samples = max(1, round(silence_seconds * sample_rate))
        self.short_pause_samples = min(self.silence_samples, max(1, round(0.2 * sample_rate)))
        self.threshold = rms_threshold
        self.window_samples = max(1, round(0.02 * sample_rate))
        self.last_rms = 0.0
        self.mode: str | None = None
        self._reset()

    def _reset(self) -> None:
        self._samples = array("h")
        self._silence = 0
        self._voiced = 0
        self._started_at = 0.0

    def flush(self) -> list[AudioSegment]:
        segment = None
        if self.mode and self._samples and self._voiced:
            segment = AudioSegment(_encode_pcm16(self._samples), self.sample_rate,
                                   self.mode, self._started_at)
        self._reset()
        return [segment] if segment else []

    def change_mode(self, mode: str | None) -> list[AudioSegment]:
        if mode not in (None, "passive", "ptt"):
            raise ValueError("audio mode must be passive, ptt, or None")
        if mode == self.mode:
            return []
        ready = self.flush()
        self.mode = mode
        return ready

    def discard(self) -> None:
        self._reset()
        self.mode = None

    def feed(self, pcm: bytes, mode: str, started_at: float) -> list[AudioSegment]:
        ready = self.change_mode(mode)
        samples = _decode_pcm16(pcm)
        cursor = 0
        while cursor < len(samples):
            remaining = self.max_samples - len(self._samples)
            length = min(self.window_samples, remaining, len(samples) - cursor)
            block = samples[cursor:cursor + length]
            rms = math.sqrt(sum(value * value for value in block) / len(block)) / 32768.0
            self.last_rms = rms
            voiced = rms >= self.threshold
            if mode == "ptt" or voiced or self._samples:
                if not self._samples:
                    self._started_at = started_at + cursor / self.sample_rate
                self._samples.extend(block)
                if voiced:
                    self._voiced += len(block)
                    self._silence = 0
                else:
                    self._silence += len(block)
                endpoint = mode == "passive" and (
                    self._silence >= self.silence_samples or
                    (len(self._samples) >= self.target_samples and
                     self._silence >= self.short_pause_samples)
                )
                if len(self._samples) >= self.max_samples or endpoint:
                    ready.extend(self.flush())
            cursor += length
        return ready


class _SegmentQueue:
    """Bounded queues; PTT evicts queued passive work when capacity is reached."""

    def __init__(self, capacity: int):
        self.capacity = capacity
        self.passive: deque[AudioSegment] = deque()
        self.ptt: deque[AudioSegment] = deque()
        self.ready = asyncio.Event()

    def __len__(self) -> int:
        return len(self.passive) + len(self.ptt)

    def put(self, segment: AudioSegment, *, evict_passive: bool = True) -> tuple[bool, int]:
        dropped = 0
        if len(self) >= self.capacity:
            if not evict_passive:
                return False, 0
            if self.passive:
                self.passive.popleft()
                dropped = 1
            else:
                return False, 1
        (self.ptt if segment.mode == "ptt" else self.passive).append(segment)
        self.ready.set()
        return True, dropped

    async def get(self) -> AudioSegment:
        while not len(self):
            self.ready.clear()
            await self.ready.wait()
        segment = self.ptt.popleft() if self.ptt else self.passive.popleft()
        if not len(self):
            self.ready.clear()
        return segment

    def clear(self) -> None:
        self.passive.clear()
        self.ptt.clear()
        self.ready.clear()


class AudioService:
    """Opt-in capture service.  Callback modes are exactly ``passive``/``ptt``.

    ``available`` means dependencies/configuration are present; the device is
    only opened and verified when recording is explicitly requested.  A capture
    error is exposed in status, never silently replaced by simulated audio.
    """

    def __init__(self, config: dict, on_transcript: TranscriptCallback,
                 on_upload_status: UploadStatusCallback | None = None):
        self.config = dict(config)
        self.on_transcript = on_transcript
        self.on_upload_status = on_upload_status
        self.input = str(config.get("input", "device"))
        if self.input not in {"device", "browser"}:
            raise ValueError("audio input must be device or browser")
        self._browser_pending: set[str] = set()
        self._asr_status = "unverified"
        configured_ptt_timeout = float(config.get("ptt_timeout_seconds", 60))
        if not math.isfinite(configured_ptt_timeout):
            raise ValueError("ptt_timeout_seconds must be finite")
        self.ptt_timeout_seconds = max(1.0, configured_ptt_timeout)
        self.whisper_backend = str(config.get("whisper_backend", "cli")).strip().lower()
        if self.whisper_backend not in {"cli", "server"}:
            raise ValueError("whisper_backend must be cli or server")
        self._whisper_endpoint = None
        if self.whisper_backend == "server":
            self._whisper_endpoint = local_whisper_endpoint(
                str(config.get("whisper_url", "http://127.0.0.1:8081")))
        self.sample_rate = int(config.get("sample_rate", 16000))
        self.channels = int(config.get("channels", 1))
        self.channel = int(config.get("channel", 0))
        if not 8000 <= self.sample_rate <= 192000:
            raise ValueError("sample_rate must be between 8000 and 192000")
        if not 1 <= self.channels <= 32 or not 0 <= self.channel < self.channels:
            raise ValueError("invalid input channels/channel selection")
        self._segmenter = EnergySegmenter(
            self.sample_rate,
            silence_seconds=float(config.get("silence_seconds", 1.0)),
            segment_seconds=float(config.get("segment_seconds", 15.0)),
            max_segment_seconds=float(config.get("max_segment_seconds", 30.0)),
            rms_threshold=float(config.get("rms_threshold", 0.012)),
        )
        self._queue = _SegmentQueue(max(1, min(32, int(config.get("queue_size", 6)))))
        self._packet_limit = max(4, min(256, int(config.get("capture_queue_size", 64))))
        # Packets are (mode, PCM-or-None-for-a-boundary, start-time).
        self._packets: deque[tuple[str | None, bytes | None, float]] = deque()
        self._capture_lock = threading.Lock()
        self._control_lock = asyncio.Lock()
        self._transcription_lock = asyncio.Lock()
        self._capture_mode: str | None = None
        self._stream = None
        self._running = False
        self._ambient = False
        self._ptt = False
        self._ptt_timeout_task: asyncio.Task | None = None
        self._ptt_deadline: float | None = None
        self._consumer: asyncio.Task | None = None
        self._worker: asyncio.Task | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._busy = False
        self._error: str | None = None
        self._capture_warning: str | None = None
        self._capture_gap = False
        self._dropped_frames = 0
        self._dropped_segments = 0
        self._transcripts = 0
        self._last_transcript_at: str | None = None

    def _availability_error(self) -> str | None:
        if not self.config.get("enabled", False):
            return "Audio is disabled in configuration."
        if self.input == "device":
            try:
                if importlib.util.find_spec("sounddevice") is None:
                    return "Install the optional sounddevice package and PortAudio library."
            except (ImportError, ValueError):
                return "The optional sounddevice package is unavailable."
        if self.whisper_backend == "server":
            try:
                if importlib.util.find_spec("httpx") is None:
                    return "Install httpx to use the local whisper-server backend."
            except (ImportError, ValueError):
                return "The httpx package is unavailable."
            # Server owns the model/binary.  Its reachability is tested only by
            # a transcription request, not by application startup or status.
            return None
        binary = str(self.config.get("whisper_binary", "whisper-cli"))
        if not shutil.which(binary):
            return "whisper.cpp executable was not found; configure whisper_binary."
        model = Path(str(self.config.get("whisper_model", ""))).expanduser()
        if not model.is_file():
            return "Whisper model file was not found; configure whisper_model."
        return None

    def status(self) -> dict:
        unavailable = self._availability_error()
        with self._capture_lock:
            pending_frames = len(self._packets)
        try:
            capture_active = bool(self._stream is not None and self._stream.active)
        except Exception:
            capture_active = False
        return {
            "input": self.input,
            "languages": list(UPLOAD_LANGUAGES) if self.input == "browser" else [],
            "available": unavailable is None,
            "asr_status": self._asr_status,
            "availability_error": unavailable,
            "enabled": bool(self.config.get("enabled", False)),
            "running": self._running,
            "ambient": self._ambient,
            "ptt": self._ptt,
            "ptt_timeout_seconds": self.ptt_timeout_seconds,
            "ptt_remaining_seconds": (max(0, math.ceil(self._ptt_deadline - time.monotonic()))
                                      if self._ptt_deadline is not None else None),
            "capture_active": capture_active,
            "transcribing": self._busy,
            "error": self._error,
            "warning": self._capture_warning,
            "queued_segments": len(self._queue),
            "queued_frames": pending_frames,
            "dropped_frames": self._dropped_frames,
            "dropped_segments": self._dropped_segments,
            "transcripts": self._transcripts,
            "last_transcript_at": self._last_transcript_at,
            "rms": round(self._segmenter.last_rms, 5),
            "device": self.config.get("device"),
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "channel": self.channel,
            "whisper_backend": self.whisper_backend,
            "whisper_url": self._whisper_endpoint,
        }

    async def list_devices(self) -> list[dict]:
        """List input devices without opening a microphone stream."""
        if self.input == "browser":
            return []
        def query() -> list[dict]:
            sounddevice = importlib.import_module("sounddevice")
            return [{"index": index, "name": str(device["name"]),
                     "channels": int(device["max_input_channels"]),
                     "default_sample_rate": float(device["default_samplerate"])}
                    for index, device in enumerate(sounddevice.query_devices())
                    if device["max_input_channels"] > 0]
        try:
            return await asyncio.to_thread(query)
        except Exception as exc:
            self._error = f"Cannot list audio devices: {exc}"
            return []

    async def start(self) -> None:
        async with self._control_lock:
            self._start_workers()

    def _start_workers(self) -> None:
        if self._running:
            return
        self._running = True
        self._consumer = asyncio.create_task(self._consume(), name="audio-segmenter")
        self._worker = asyncio.create_task(self._transcribe_worker(), name="audio-whisper")

    async def stop(self) -> None:
        async with self._control_lock:
            self._running = False
            self._ambient = self._ptt = False
            ptt_timer, self._ptt_timeout_task = self._ptt_timeout_task, None
            self._ptt_deadline = None
            if ptt_timer:
                ptt_timer.cancel()
            with self._capture_lock:
                self._capture_mode = None
                self._packets.clear()
                self._capture_gap = False
            await self._close_capture()
            tasks = [task for task in (self._consumer, self._worker, ptt_timer) if task]
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._consumer = self._worker = None
            self._queue.clear()
            self._browser_pending.clear()
            self._segmenter.discard()
            self._busy = False

    async def _open_capture(self) -> None:
        self._require_device_input()
        if self._stream is not None:
            return
        reason = self._availability_error()
        if reason:
            self._error = reason
            raise RuntimeError(reason)

        def open_stream():
            sounddevice = importlib.import_module("sounddevice")
            settings = {"device": self.config.get("device"), "channels": self.channels,
                        "samplerate": self.sample_rate, "dtype": "int16"}
            sounddevice.check_input_settings(**settings)
            stream = sounddevice.RawInputStream(
                **settings, blocksize=max(1, self.sample_rate // 20),
                callback=self._capture_callback, finished_callback=self._capture_finished)
            try:
                stream.start()
            except Exception:
                stream.close()
                raise
            return stream

        opener = asyncio.create_task(asyncio.to_thread(open_stream))
        try:
            self._stream = await asyncio.shield(opener)
            self._error = None
        except asyncio.CancelledError:
            # A request cancelled while PortAudio opens must not leave a live
            # microphone whose stream object was lost by the coroutine.
            try:
                self._stream = await opener
                await self._close_capture()
            except Exception:
                pass
            raise
        except Exception as exc:
            self._error = f"Cannot open microphone: {exc}"
            raise RuntimeError(self._error) from exc

    async def _close_capture(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        def close() -> None:
            try:
                stream.stop()
            finally:
                stream.close()
        try:
            await asyncio.to_thread(close)
        except Exception as exc:
            self._error = f"Microphone close failed: {exc}"

    def _put_packet_locked(self, packet: tuple[str | None, bytes | None, float]) -> None:
        if len(self._packets) >= self._packet_limit:
            self._packets.popleft()
            self._dropped_frames += 1
            self._capture_gap = True
            self._capture_warning = "Audio input backlog overflowed; some audio was dropped."
        self._packets.append(packet)

    def _switch_mode(self, mode: str | None) -> None:
        with self._capture_lock:
            self._capture_mode = mode
            self._put_packet_locked((mode, None, time.time()))

    def _capture_callback(self, indata, frames: int, time_info, status) -> None:
        # Called by PortAudio's thread; never run ASR, disk IO or asyncio here.
        pcm = bytes(indata)
        if sys.byteorder != "little":
            native = array("h")
            native.frombytes(pcm)
            native.byteswap()
            pcm = native.tobytes()
        with self._capture_lock:
            if status:
                self._capture_warning = f"PortAudio: {status}"
            if not self._running or self._capture_mode is None:
                return
            self._put_packet_locked((self._capture_mode, pcm, time.time() - frames / self.sample_rate))

    def _capture_finished(self) -> None:
        with self._capture_lock:
            if self._capture_mode is not None:
                self._error = "Microphone stream stopped; turn recording off and on to reconnect."

    async def set_ambient(self, enabled: bool) -> None:
        self._require_device_input()
        async with self._control_lock:
            self._start_workers()
            if enabled == self._ambient:
                return
            if enabled:
                await self._open_capture()
            self._ambient = bool(enabled)
            self._switch_mode("ptt" if self._ptt else "passive" if enabled else None)
            self._drain_capture()
            if not self._ambient and not self._ptt:
                await self._close_capture()

    async def ptt_start(self) -> None:
        self._require_device_input()
        async with self._control_lock:
            self._start_workers()
            if self._ptt:
                return
            await self._open_capture()
            self._ptt = True
            self._switch_mode("ptt")
            self._drain_capture()
            self._ptt_deadline = time.monotonic() + self.ptt_timeout_seconds
            self._ptt_timeout_task = asyncio.create_task(
                self._ptt_auto_stop(), name="audio-ptt-timeout")

    async def ptt_stop(self) -> None:
        self._require_device_input()
        async with self._control_lock:
            await self._release_ptt_locked()

    def _require_device_input(self) -> None:
        if self.input != "device":
            raise RuntimeError("当前使用浏览器麦克风，请在网页控制电脑录音")

    def require_browser_input(self) -> None:
        if self.input != "browser":
            raise RuntimeError("浏览器音频上传需要 AUDIO_INPUT=browser")
        reason = self._availability_error()
        if reason:
            raise RuntimeError(reason)
        if not self._running:
            raise RuntimeError("音频服务未启动")

    def browser_request_pending(self, request_id: str) -> bool:
        return request_id in self._browser_pending

    def enqueue_browser(self, segment: AudioSegment) -> None:
        """Accept atomically or reject; accepted uploads are never evicted."""
        self.require_browser_input()
        if not segment.request_id:
            raise ValueError("浏览器音频缺少 request_id")
        if segment.request_id in self._browser_pending:
            return
        accepted, _ = self._queue.put(segment, evict_passive=False)
        if not accepted:
            raise asyncio.QueueFull("转写队列已满，请稍后重传同一段音频")
        self._browser_pending.add(segment.request_id)

    async def _release_ptt_locked(self) -> None:
        """Release normally or on timeout, with the control lock already held."""
        if not self._ptt:
            return
        self._ptt = False
        self._ptt_deadline = None
        timer, self._ptt_timeout_task = self._ptt_timeout_task, None
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()
            await asyncio.gather(timer, return_exceptions=True)
        self._switch_mode("passive" if self._ambient else None)
        self._drain_capture()
        if not self._ambient:
            await self._close_capture()

    async def _ptt_auto_stop(self) -> None:
        """A lost browser release request must not leave PTT recording forever."""
        await asyncio.sleep(self.ptt_timeout_seconds)
        async with self._control_lock:
            if not self._ptt or self._ptt_timeout_task is not asyncio.current_task():
                return
            await self._release_ptt_locked()
            suffix = "Passive recording remains enabled." if self._ambient else "Microphone is off."
            self._capture_warning = (
                f"PTT stopped automatically after {self.ptt_timeout_seconds:g}s. {suffix}")

    def _drain_capture(self) -> None:
        with self._capture_lock:
            packets = list(self._packets)
            self._packets.clear()
            had_gap = self._capture_gap
            self._capture_gap = False
        if had_gap:
            # Never splice the beginning of an old utterance to audio that
            # follows a dropped interval (a missing negation could reverse it).
            self._segmenter.discard()
        for mode, pcm, started_at in packets:
            try:
                if pcm is None:
                    segments = self._segmenter.change_mode(mode)
                elif mode:
                    mono = select_channel(pcm, self.channels, self.channel)
                    segments = self._segmenter.feed(mono, mode, started_at)
                else:
                    continue
                for segment in segments:
                    accepted, dropped = self._queue.put(segment)
                    self._dropped_segments += dropped
                    if dropped:
                        self._capture_warning = "Transcription backlog overflowed; a segment was dropped."
                    if not accepted and segment.mode == "ptt":
                        self._error = "PTT queue is full; please retry after transcription finishes."
            except Exception as exc:
                self._error = f"Audio segmentation failed: {exc}"

    async def _consume(self) -> None:
        while self._running:
            self._drain_capture()
            await asyncio.sleep(0.02)

    async def _transcribe_worker(self) -> None:
        while self._running:
            segment = await self._queue.get()
            self._busy = True
            self._asr_status = "working"
            try:
                if segment.request_id and self.on_upload_status:
                    await self.on_upload_status(segment.request_id, "processing", "")
                text = await self._transcribe(segment)
                if segment.request_id:
                    await self.on_transcript(text, segment.mode, segment.recorded_at, segment.request_id)
                if text:
                    if not segment.request_id:
                        await self.on_transcript(text, segment.mode, segment.recorded_at)
                    self._transcripts += 1
                    self._last_transcript_at = segment.recorded_at
                self._asr_status = "ready"
                self._error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._error = f"Transcription failed: {exc}"
                self._asr_status = "error"
                if segment.request_id and self.on_upload_status:
                    try:
                        await self.on_upload_status(segment.request_id, "failed", self._error[:500])
                    except Exception:
                        self._error = "转写失败且无法保存失败记录，请检查本地数据库"
            finally:
                if segment.request_id:
                    self._browser_pending.discard(segment.request_id)
                self._busy = False
                # Do not retain the last raw segment while waiting for the next
                # queue item; pending/in-flight buffers are the only audio held.
                segment = None

    async def _terminate_process(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        try:
            process.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(process.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()

    async def _transcribe(self, segment: AudioSegment, on_started=None) -> str:
        # Web Node's ASR-only requests share the resident recognizer with Mac
        # uploads, but do not enter on_transcript or the OpenClaw work queue.
        async with self._transcription_lock:
            if on_started:
                on_started()
            return await self._transcribe_unlocked(segment)

    async def transcribe_only(self, data: bytes, recorded_at: str, request_id: str, on_started=None) -> str:
        self.require_browser_input()
        segment = browser_audio_segment(data, "passive", recorded_at, request_id)
        text = await self._transcribe(segment, on_started=on_started)
        return "" if is_subtitle_boilerplate(text) else text

    async def _transcribe_unlocked(self, segment: AudioSegment) -> str:
        binary = str(self.config.get("whisper_binary", "whisper-cli"))
        model = str(Path(str(self.config.get("whisper_model", ""))).expanduser())
        language = segment.language or str(self.config.get("language", "zh"))
        timeout = max(1.0, min(3600.0, float(self.config.get("transcription_timeout", 180))))
        with tempfile.TemporaryDirectory(prefix="ambient-calendar-audio-") as directory:
            wav_path = Path(directory) / "input.wav"
            output_prefix = Path(directory) / "transcript"
            # Shield conversion so cancellation waits for the writer before the
            # temporary directory is removed (there is no abandoned IO thread).
            writer = asyncio.create_task(asyncio.to_thread(
                write_whisper_wav, wav_path, segment.pcm, segment.sample_rate))
            try:
                await asyncio.shield(writer)
            except asyncio.CancelledError:
                await writer
                raise
            vad_model = str(self.config.get("whisper_vad_model", "")).strip()
            if segment.mode == "passive" and vad_model and not await self._has_speech(wav_path, vad_model):
                return ""
            if self.whisper_backend == "server":
                text = await self._transcribe_server(wav_path, language, timeout)
            else:
                command = [binary, "-m", model, "-f", str(wav_path), "-l", language,
                           "-otxt", "-of", str(output_prefix), "-nt"]
                await self._run_audio_process(command, timeout, "whisper.cpp")
                text_path = Path(str(output_prefix) + ".txt")
                if not text_path.is_file():
                    raise RuntimeError("whisper.cpp did not create its requested .txt output")
                text = parse_whisper_text(text_path.read_text(encoding="utf-8", errors="replace"))
        return await asyncio.to_thread(simplify_speech, text, language)

    async def _run_audio_process(self, command: list[str], timeout: float, name: str, *,
                                 capture_stdout: bool = False) -> bytes | None:
        launcher = asyncio.create_task(asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE if capture_stdout else asyncio.subprocess.DEVNULL))
        try:
            process = await asyncio.shield(launcher)
        except asyncio.CancelledError:
            process = await launcher
            await self._terminate_process(process)
            raise
        self._process = process
        try:
            try:
                output, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
            except asyncio.TimeoutError as exc:
                await self._terminate_process(process)
                raise RuntimeError(f"{name} exceeded its {timeout:g}s timeout") from exc
            except asyncio.CancelledError:
                await self._terminate_process(process)
                raise
            if process.returncode:
                raise RuntimeError(f"{name} exited with status {process.returncode}")
            return output
        finally:
            self._process = None

    async def _has_speech(self, wav_path: Path, model: str) -> bool:
        """Run Silero separately and send the original WAV to Whisper when speech is present."""
        binary = str(Path(self.config.get("whisper_vad_binary", "vad-speech-segments")).expanduser())
        command = [binary, "--file", str(wav_path), "--vad-model", str(Path(model).expanduser()),
                   "--threads", "1", "--no-prints"]
        output = await self._run_audio_process(command, 5, "Silero VAD", capture_stdout=True)
        result = re.search(rb"(?m)^Detected (\d+) speech segments:\s*$", output or b"")
        if result is None:
            raise RuntimeError("Silero VAD did not report a speech segment count")
        return int(result[1]) > 0

    async def _transcribe_server(self, wav_path: Path, language: str, timeout: float) -> str:
        """Send WAV only to the configured local model-resident HTTP service."""
        try:
            httpx = importlib.import_module("httpx")
        except ImportError as exc:
            raise RuntimeError("Install httpx for the whisper-server backend") from exc
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout, connect=min(5.0, timeout)),
                trust_env=False, follow_redirects=False,
            ) as client:
                with wav_path.open("rb") as audio_file:
                    response = await asyncio.wait_for(client.post(
                        self._whisper_endpoint,
                        files={"file": ("input.wav", audio_file, "audio/wav")},
                        data={"language": language, "response_format": "json",
                              "temperature": "0.0", "no_context": "true"},
                    ), timeout=timeout)
        except (asyncio.TimeoutError, httpx.TimeoutException) as exc:
            raise RuntimeError(f"whisper-server exceeded its {timeout:g}s timeout") from exc
        except httpx.RequestError as exc:
            raise RuntimeError(f"Cannot reach local whisper-server ({type(exc).__name__})") from exc
        if response.status_code != 200:
            raise RuntimeError(f"whisper-server returned HTTP {response.status_code}")
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        body = response.text.strip()
        if "json" in content_type or (not content_type and body.startswith("{")):
            try:
                payload = response.json()
            except ValueError as exc:
                raise RuntimeError("whisper-server returned malformed JSON") from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
                raise RuntimeError("whisper-server JSON response must contain a text string")
            if payload.get("error"):
                raise RuntimeError("whisper-server reported an inference error")
            return parse_whisper_text(payload["text"])
        if content_type not in {"", "text/plain"}:
            raise RuntimeError(f"whisper-server returned unsupported content type: {content_type}")
        return parse_whisper_text(body)
