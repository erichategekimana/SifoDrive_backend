from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Optional

from django.utils import timezone


@dataclass(frozen=True)
class TimeWindow:
    timeframe: str
    label: str
    start: Optional[datetime]
    end: datetime
    previous_start: Optional[datetime]
    previous_end: Optional[datetime]
    bucket: str  # "day" | "week" | "month"
    year: int

    def to_meta(self) -> dict:
        return {
            "timeframe": self.timeframe,
            "label": self.label,
            "start": self.start.isoformat() if self.start else None,
            "end": self.end.isoformat(),
            "previous_start": self.previous_start.isoformat() if self.previous_start else None,
            "previous_end": self.previous_end.isoformat() if self.previous_end else None,
            "bucket": self.bucket,
            "year": self.year,
        }


def _start_of_day(d: date) -> datetime:
    return timezone.make_aware(datetime.combine(d, time.min), timezone.get_current_timezone())


def _end_of_day(d: date) -> datetime:
    return timezone.make_aware(datetime.combine(d, time.max), timezone.get_current_timezone())


def _quarter_bounds(year: int, quarter: int) -> tuple[date, date]:
    start_month = (quarter - 1) * 3 + 1
    start_date = date(year, start_month, 1)
    if quarter == 4:
        end_date = date(year, 12, 31)
    else:
        end_date = date(year, start_month + 3, 1) - timedelta(days=1)
    return start_date, end_date


def _choose_bucket(start: Optional[datetime], end: datetime) -> str:
    if start is None:
        return "month"
    days = max(1, (end - start).days)
    if days <= 31:
        return "day"
    if days <= 120:
        return "week"
    return "month"


def _parse_iso_date(val: Optional[str]) -> Optional[date]:
    if not val:
        return None
    try:
        return date.fromisoformat(val.strip()[:10])
    except ValueError:
        return None


def resolve_time_window(
    timeframe: str = "30d",
    year_param: Optional[str] = None,
    start_param: Optional[str] = None,
    end_param: Optional[str] = None,
) -> TimeWindow:
    """
    Resolve a flexible analytics TimeWindow supporting:
      - Presets: 7d, 30d, 90d, 1y, all
      - Quarters: q1, q2, q3, q4 (with optional year=YYYY)
      - Custom range: start=YYYY-MM-DD & end=YYYY-MM-DD
    """
    now = timezone.now()
    today = timezone.localdate(now)
    tf = (timeframe or "30d").strip().lower()

    try:
        year = int(year_param) if year_param else today.year
        if year < 2020 or year > today.year + 2:
            year = today.year
    except (TypeError, ValueError):
        year = today.year

    # Custom date range takes precedence when both start and end are provided
    custom_start = _parse_iso_date(start_param)
    custom_end = _parse_iso_date(end_param)
    if tf == "custom" and custom_start and custom_end:
        if custom_start > custom_end:
            custom_start, custom_end = custom_end, custom_start
        start_dt = _start_of_day(custom_start)
        end_dt = _end_of_day(custom_end)
        span = end_dt - start_dt
        return TimeWindow(
            timeframe="custom",
            label=f"{custom_start.isoformat()} to {custom_end.isoformat()}",
            start=start_dt,
            end=end_dt,
            previous_start=start_dt - span - timedelta(seconds=1),
            previous_end=start_dt - timedelta(seconds=1),
            bucket=_choose_bucket(start_dt, end_dt),
            year=custom_start.year,
        )

    # Quarter support: q1, q2, q3, q4
    if tf in ("q1", "q2", "q3", "q4"):
        q_num = int(tf[1])
        q_start, q_end = _quarter_bounds(year, q_num)
        start_dt = _start_of_day(q_start)
        end_dt = _end_of_day(q_end)
        prev_year, prev_q = (year - 1, 4) if q_num == 1 else (year, q_num - 1)
        pq_start, pq_end = _quarter_bounds(prev_year, prev_q)
        return TimeWindow(
            timeframe=tf,
            label=f"Q{q_num} {year}",
            start=start_dt,
            end=end_dt,
            previous_start=_start_of_day(pq_start),
            previous_end=_end_of_day(pq_end),
            bucket="week",
            year=year,
        )

    if tf == "all":
        return TimeWindow(
            timeframe="all",
            label="All Time",
            start=None,
            end=now,
            previous_start=None,
            previous_end=None,
            bucket="month",
            year=year,
        )

    day_map = {
        "7d": (7, "Past 7 Days"),
        "30d": (30, "Past 30 Days"),
        "90d": (90, "Past 90 Days"),
        "1y": (365, "Past 12 Months"),
    }
    days, label = day_map.get(tf, (30, "Past 30 Days"))
    canonical_tf = tf if tf in day_map else "30d"

    start_dt = now - timedelta(days=days)
    prev_end = start_dt
    prev_start = start_dt - timedelta(days=days)

    return TimeWindow(
        timeframe=canonical_tf,
        label=label,
        start=start_dt,
        end=now,
        previous_start=prev_start,
        previous_end=prev_end,
        bucket=_choose_bucket(start_dt, now),
        year=year,
    )


def pct_change(current: float, previous: float) -> Optional[float]:
    """Compute percentage delta vs previous period; returns None when baseline is 0."""
    if previous is None or previous == 0:
        return None
    return round(((current - previous) / previous) * 100, 1)


def bucket_label(dt: datetime, bucket: str) -> str:
    local_dt = timezone.localtime(dt) if timezone.is_aware(dt) else dt
    if bucket == "day":
        return local_dt.strftime("%b %d")
    if bucket == "week":
        iso_year, iso_week, _ = local_dt.isocalendar()
        return f"W{iso_week:02d} '{str(iso_year)[-2:]}"
    return local_dt.strftime("%b %Y")
