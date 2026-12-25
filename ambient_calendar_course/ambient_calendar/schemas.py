from datetime import date, datetime, timezone
import math
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def utc_now():
    return datetime.now(timezone.utc)


def iso(value: datetime | str) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("时间必须包含时区，例如 2026-11-17T15:00:00+08:00")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TranscriptInput(StrictModel):
    text: str = Field(min_length=1, max_length=8000)
    mode: Literal["passive", "ptt"] = "passive"
    recorded_at: str | None = None
    idempotency_key: str = Field(min_length=1, max_length=180)

    @field_validator("recorded_at")
    @classmethod
    def date_valid(cls, value):
        return iso(value) if value else value


class ItemCreate(StrictModel):
    kind: Literal["event", "task"] = "event"
    title: str = Field(min_length=1, max_length=180)
    status: Literal["active", "needs_clarification"] = "active"
    start_at: str | None = None
    end_at: str | None = None
    due_at: str | None = None
    remind_at: str | None = None
    source_text: str = Field(default="", max_length=8000)
    source_transcript_id: str | None = None

    scheduled_date: str | None = None

    @field_validator("scheduled_date")
    @classmethod
    def calendar_day(cls, value):
        return date.fromisoformat(value).isoformat() if value else None

    @field_validator("start_at", "end_at", "due_at", "remind_at")
    @classmethod
    def date_valid(cls, value):
        return iso(value) if value else None

    @model_validator(mode="after")
    def validate_times(self):
        if self.kind == "event":
            if self.due_at:
                raise ValueError("会议使用开始和结束时间，不使用截止时间")
            if self.status == "active" and (not self.start_at or not self.end_at):
                raise ValueError("有效会议需要开始与结束时间；不完整时请选择待明确")
            if self.start_at and self.end_at and self.end_at <= self.start_at:
                raise ValueError("结束时间必须晚于开始时间")
        elif self.start_at or self.end_at:
            raise ValueError("截止任务使用 due_at，不生成虚构会议时段")
        elif self.status == "active" and not self.due_at:
            raise ValueError("有效任务需要截止时间；不完整时请选择待明确")
        return self


class ItemPatch(StrictModel):
    expected_version: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=180)
    status: Literal["active", "needs_clarification"] | None = None
    start_at: str | None = None
    end_at: str | None = None
    due_at: str | None = None
    remind_at: str | None = None

    scheduled_date: str | None = None

    @field_validator("scheduled_date")
    @classmethod
    def calendar_day(cls, value):
        return date.fromisoformat(value).isoformat() if value else None

    @field_validator("start_at", "end_at", "due_at", "remind_at")
    @classmethod
    def date_valid(cls, value):
        return iso(value) if value else None


class VersionInput(StrictModel):
    expected_version: int = Field(ge=1)


class WeeklyOverride(StrictModel):
    week: int = Field(strict=True, ge=1, le=52)
    start_at: str
    end_at: str

    @field_validator("start_at", "end_at")
    @classmethod
    def aware_date(cls, value):
        # Preserve the supplied offset so a nonexistent local wall time cannot
        # silently become a different time when checked against the IANA zone.
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        iso(parsed)
        return parsed.isoformat(timespec="microseconds")


class WeeklySeriesCreate(StrictModel):
    title: str = Field(min_length=1, max_length=180)
    start_at: str
    end_at: str
    timezone: str = "Asia/Shanghai"
    weeks: int | None = Field(default=None, strict=True, ge=1, le=52)
    reminder_minutes_before: float | None = Field(default=0.0, ge=0, le=525600)
    overrides: list[WeeklyOverride] = Field(default_factory=list, max_length=52)
    request_id: str = Field(min_length=1, max_length=200)
    source_text: str = Field(default="", max_length=8000)
    source_transcript_id: str | None = None

    _aware_dates = field_validator("start_at", "end_at")(WeeklyOverride.aware_date.__func__)

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("timezone 必须是有效 IANA 时区，例如 Asia/Shanghai") from exc
        return value

    @field_validator("reminder_minutes_before", mode="before")
    @classmethod
    def numeric_reminder(cls, value):
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)):
            raise ValueError("提前提醒分钟数必须是有限数字，或用 null 关闭提醒")
        return value

    @model_validator(mode="after")
    def unique_weeks(self):
        weeks = [entry.week for entry in self.overrides]
        if len(weeks) != len(set(weeks)):
            raise ValueError("同一周只能指定一次替代时间")
        if self.weeks is not None and any(week > self.weeks for week in weeks):
            raise ValueError("替代时间的周次不能超过总周数")
        return self


class SeriesEnd(StrictModel):
    from_week: int = Field(strict=True, ge=1, le=2147483647)


class AmbientInput(StrictModel):
    enabled: bool
