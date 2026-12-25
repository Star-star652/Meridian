"""Pure weekly recurrence planning; no database or calendar side effects."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .schemas import WeeklySeriesCreate, iso


class WeeklyPlan:
    def __init__(self, incoming: WeeklySeriesCreate):
        self.incoming = incoming
        self.zone = ZoneInfo(incoming.timezone)
        self.start = self._local(incoming.start_at)
        self.end = self._local(incoming.end_at)
        self.start_wall = self.start.replace(tzinfo=None)
        self.end_wall = self.end.replace(tzinfo=None)
        self.first_monday = self.start_wall.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=self.start.weekday())
        self._validate_interval(self.start, self.end, 1)
        self.overrides = {}
        for entry in incoming.overrides:
            start, end = self._local(entry.start_at), self._local(entry.end_at)
            self._validate_interval(start, end, entry.week)
            self.overrides[entry.week] = (start, end)

    def _local(self, value):
        supplied = datetime.fromisoformat(value)
        local = supplied.astimezone(self.zone)
        # UTC is an unambiguous instant (native clients send it). A supplied
        # nonzero wall-clock offset must agree with the selected timezone.
        if supplied.utcoffset() != timedelta(0) and supplied.utcoffset() != local.utcoffset():
            raise ValueError("时间的 UTC 偏移与所选 IANA 时区不一致，可能处于夏令时缺失时段")
        return local

    def _validate_interval(self, start, end, week):
        monday = self.first_monday + timedelta(weeks=week - 1)
        if end.astimezone(timezone.utc) <= start.astimezone(timezone.utc):
            raise ValueError(f"第 {week} 周结束时间必须晚于开始时间")
        # An occurrence belongs to the local week in which it starts. Its end
        # may cross Sunday midnight; chronological order is checked in UTC above.
        if not (monday <= start.replace(tzinfo=None) < monday + timedelta(days=7)):
            raise ValueError(f"第 {week} 周开始时间必须位于对应的本地周一至周日内")

    def _unique_local(self, wall):
        candidates = {}
        for fold in (0, 1):
            candidate = wall.replace(tzinfo=self.zone, fold=fold)
            instant = candidate.astimezone(timezone.utc)
            if instant.astimezone(self.zone).replace(tzinfo=None) == wall:
                candidates[instant] = candidate
        return next(iter(candidates.values())) if len(candidates) == 1 else None

    def indices(self, now):
        if self.incoming.weeks is not None:
            return range(1, self.incoming.weeks + 1)
        current = max(1, (now.astimezone(self.zone).replace(tzinfo=None) - self.first_monday).days // 7 + 1)
        # Include the current week plus eight future local-calendar weeks.
        # Explicit far-future exceptions are materialized immediately as well.
        return sorted(set(range(current, current + 9)) | set(self.overrides))

    def occurrence(self, week):
        start_wall = self.start_wall + timedelta(weeks=week - 1)
        end_wall = self.end_wall + timedelta(weeks=week - 1)
        original_start = self.start if week == 1 else self._unique_local(start_wall)
        original_end = self.end if week == 1 else self._unique_local(end_wall)
        start, end = self.overrides.get(week, (original_start, original_end))
        if start is None or end is None:
            raise ValueError(f"第 {week} 周处于夏令时缺失或重复时段，请为该周明确指定带偏移的替代时间")
        self._validate_interval(start, end, week)
        offset = self.incoming.reminder_minutes_before
        return {
            "start_at": iso(start), "end_at": iso(end),
            "remind_at": iso(start.astimezone(timezone.utc) - timedelta(minutes=offset)) if offset is not None else None,
            "week_index": week,
            "week_start": (self.first_monday + timedelta(weeks=week - 1)).date().isoformat(),
            "original_start_at": iso(original_start) if original_start else None,
            "original_end_at": iso(original_end) if original_end else None,
            "original_local_start": start_wall.isoformat(),
            "original_local_end": end_wall.isoformat(),
        }

    def definition(self):
        return {
            "title": self.incoming.title,
            "start_at": iso(self.start), "end_at": iso(self.end),
            "timezone": self.incoming.timezone, "weeks": self.incoming.weeks,
            "reminder_minutes_before": self.incoming.reminder_minutes_before,
            "overrides": [{"week": week, "start_at": iso(start), "end_at": iso(end)}
                          for week, (start, end) in sorted(self.overrides.items())],
        }
