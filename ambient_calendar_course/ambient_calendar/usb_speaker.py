"""Local speech for a single visible agenda card. No shell, audio files or CAN."""
import asyncio
from array import array
from datetime import datetime
import os
from pathlib import Path
import re
import unicodedata
from zoneinfo import ZoneInfo


PIPER = Path.home() / ".local/share/piper/piper"
VOICE = PIPER / "en_US-lessac-medium.onnx"
PACTL, PAPLAY = "/usr/bin/pactl", "/usr/bin/paplay"

# Conservative local names for common calendar labels. A partial match could
# change the meaning of someone's title, so leave unfamiliar titles on screen.
ENGLISH_LABELS = {
    "小组讨论": "Group discussion", "组会": "Group meeting", "小组会议": "Group meeting",
    "项目会议": "Project meeting", "开会": "Meeting", "会议": "Meeting", "周会": "Weekly meeting",
    "例会": "Regular meeting", "项目展示": "Project presentation", "课程展示": "Class presentation",
    "读书会": "Book club", "大学物理": "University physics", "大学物理课": "University physics",
    "上课": "Class", "考试": "Exam", "午饭": "Lunch", "午餐": "Lunch", "晚饭": "Dinner",
    "晚餐": "Dinner", "面试": "Interview", "健身": "Workout", "跑步": "Run",
}


def english_label(title):
    title = " ".join(unicodedata.normalize("NFKC", title).split()).strip("。.!！")
    title = re.sub(r"[\[\]<>\x00-\x1f]", " ", title).strip()
    if title in ENGLISH_LABELS:
        return ENGLISH_LABELS[title]
    if len(title) <= 120 and re.search("[a-zA-Z]", title) and all(
            not char.isalpha() or "LATIN" in unicodedata.name(char, "") for char in title):
        return title
    return None


def card_text(agenda, index):
    """Speak English only, using a server-side agenda card."""
    if not agenda["items"]:
        return "en", "Your calendar is clear for the day."
    item = agenda["items"][index]
    title = english_label(item["title"])
    stamp = item.get("start_at") or item.get("due_at")
    when = "Time to be confirmed"
    if stamp:
        dt = datetime.fromisoformat(stamp).astimezone(ZoneInfo(agenda["timezone"]))
        prior = dt.date().isoformat() < agenda["date"]
        when = ("Previous day, " if prior else "") + str(dt.hour % 12 or 12)
        when += (f":{dt.minute:02d}" if dt.minute else "") + (" AM" if dt.hour < 12 else " PM")
    task = item["kind"] == "task"
    parts = [when, title or ("Task due" if task else "Scheduled event")]
    if task and title:
        parts.append("deadline")
    if stamp and item["status"] == "needs_clarification":
        parts.append("time to be confirmed")
    return "en", ", ".join(parts) + "."


async def _run(*args, data=b"", timeout=3):
    # Titles and PCM travel over stdin only. Never inherit an external sound server.
    env = dict(os.environ, LC_ALL="C.UTF-8", PULSE_SERVER=f"unix:/run/user/{os.getuid()}/pulse/native")
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=env)
    try:
        async with asyncio.timeout(timeout):
            audio, _ = await proc.communicate(data)
        if proc.returncode:
            raise OSError("local audio unavailable")
        return audio
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


async def render_card(agenda, index):
    _, text = card_text(agenda, index)
    line = (text + "\n").encode("utf-8")
    pcm = await _run(PIPER / "piper", "--model", VOICE, "--config", str(VOICE) + ".json",
                     "--output-raw", data=line, timeout=8)
    rate = 22050
    if not 0 < len(pcm) <= rate * 36:
        raise ValueError("unsupported speech length")
    samples = array("h", pcm)
    peak = max(map(abs, samples))
    if peak < 16:
        raise ValueError("silent audio")
    gain = min(.55, 12500 / peak)
    return rate, array("h", (round(x * gain) for x in samples)).tobytes()


async def play_card(agenda, index):
    rate, pcm = await render_card(agenda, index)
    sink = (await _run(PACTL, "get-default-sink")).decode().strip()
    # Pin playback to the verified USB output. Never fall through to HDMI or unmute.
    if not re.fullmatch(r"alsa_output\.usb-Generic_USB2\.0_Device_[\w.-]+\.analog-stereo", sink):
        return "unavailable"
    if (await _run(PACTL, "get-sink-mute", sink)).strip() != b"Mute: no":
        return "unavailable"
    if (await _run(PACTL, "list", "short", "sink-inputs")).strip():
        return "busy"
    await _run(PAPLAY, "--raw", "--format=s16le", "--channels=1", f"--rate={rate}",
               "--device=" + sink, "--client-name=Meridian", "--stream-name=Agenda",
               data=pcm, timeout=len(pcm) / (2 * rate) + 3)
    return "done"


class USBSpeaker:
    """One shared output, no queue. Only its owning turn can interrupt it."""
    def __init__(self):
        self.owner = self.task = None
        self.pending = None

    def cancel(self, owner):
        if self.pending and self.pending[0] is owner:
            self.pending = None
        if self.owner is owner and self.task and not self.task.done():
            if not self.task.cancelling():
                self.task.cancel()

    async def play(self, owner, agenda, index):
        if self.pending and self.pending[0] is not owner:
            return "busy"
        self.pending = None
        if self.task and not self.task.done():
            if self.owner is not owner:
                return "busy"
            self.cancel(owner)
            # The phone may be hidden or change cards while paplay exits.
            ticket = self.pending = (owner, object())
            try:
                await asyncio.gather(self.task, return_exceptions=True)
                if self.pending is not ticket:
                    return "cancelled"
            finally:
                if self.pending is ticket:
                    self.pending = None
        task = self.task = asyncio.create_task(play_card(agenda, index))
        self.owner = owner
        try:
            return await task
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            return "cancelled"
        except (OSError, TimeoutError, ValueError, KeyError):
            return "unavailable"
        finally:
            if self.task is task:
                self.task = self.owner = None

    async def stop(self):
        self.pending = None
        if self.task:
            self.cancel(self.owner)
            await asyncio.gather(self.task, return_exceptions=True)
