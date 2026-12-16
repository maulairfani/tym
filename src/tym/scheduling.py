"""Deterministic scheduling rules: overlap, free windows, shifting & trimming.

All functions here are pure and operate in local wall-clock minutes (HH:MM).
The active day window is 07:00–23:00. Only statuses in ``ACTIVE_STATUSES``
occupy time; ``skipped`` and ``rolled_over`` blocks do not block slots.
"""

from __future__ import annotations

import re
from datetime import date

DAY_START_MINUTES = 7 * 60  # 07:00
DAY_END_MINUTES = 23 * 60  # 23:00
ACTIVE_STATUSES: tuple[str, ...] = ("planned", "locked", "active", "done")
INACTIVE_STATUSES: tuple[str, ...] = ("skipped", "rolled_over")

_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_time(value: str) -> int:
    """Parse strict HH:MM (24h) into minutes since midnight."""
    if not isinstance(value, str) or not _HHMM_RE.match(value):
        raise ValueError(f"Invalid time '{value}': expected HH:MM (24h)")
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def format_time(minutes: int) -> str:
    """Format minutes since midnight as HH:MM."""
    if not isinstance(minutes, int) or minutes < 0 or minutes > 24 * 60:
        raise ValueError(f"Invalid minutes value: {minutes}")
    hours, mins = divmod(minutes, 60)
    return f"{hours:02d}:{mins:02d}"


def parse_date(value: str) -> date:
    """Validate a strict YYYY-MM-DD calendar date."""
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise ValueError(f"Invalid date '{value}': expected YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Invalid date '{value}': expected YYYY-MM-DD") from exc


def validate_interval(
    start_time: str,
    end_time: str,
    *,
    day_start: int = DAY_START_MINUTES,
    day_end: int = DAY_END_MINUTES,
) -> tuple[int, int]:
    """Return (start_min, end_min) or raise ValueError with a clear reason."""
    start = parse_time(start_time)
    end = parse_time(end_time)
    if end <= start:
        raise ValueError("end_time must be after start_time")
    if start < day_start or end > day_end:
        raise ValueError(
            f"Time block must be within {format_time(day_start)}–{format_time(day_end)}"
        )
    return start, end


def minutes_between(start_time: str, end_time: str) -> int:
    start, end = validate_interval(start_time, end_time)
    return end - start


def intervals_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    """Two blocks overlap iff a_start < b_end AND a_end > b_start."""
    return a_start < b_end and a_end > b_start


def find_conflict(
    start_min: int,
    end_min: int,
    blocks: list[dict],
    *,
    ignore_block_id: int | None = None,
) -> dict | None:
    """Return the first active block overlapping [start_min, end_min), if any."""
    for block in sorted(blocks, key=lambda b: (b.get("start_time", ""), b.get("id", 0))):
        if block.get("status") not in ACTIVE_STATUSES:
            continue
        if ignore_block_id is not None and block.get("id") == ignore_block_id:
            continue
        b_start = parse_time(block["start_time"])
        b_end = parse_time(block["end_time"])
        if intervals_overlap(start_min, end_min, b_start, b_end):
            return block
    return None


def calculate_free_windows(
    blocks: list[dict],
    *,
    day_start: int = DAY_START_MINUTES,
    day_end: int = DAY_END_MINUTES,
) -> list[dict]:
    """Free gaps between active blocks within the day window."""
    if day_end <= day_start:
        return []
    busy: list[tuple[int, int]] = []
    for block in blocks:
        if block.get("status") not in ACTIVE_STATUSES:
            continue
        b_start = parse_time(block["start_time"])
        b_end = parse_time(block["end_time"])
        b_start = max(day_start, b_start)
        b_end = min(day_end, b_end)
        if b_end > b_start:
            busy.append((b_start, b_end))
    busy.sort()

    windows: list[dict] = []
    cursor = day_start

    def _append_gap(gap_start: int, gap_end: int) -> None:
        if gap_end > gap_start:
            windows.append(
                {
                    "start_time": format_time(gap_start),
                    "end_time": format_time(gap_end),
                    "duration_minutes": gap_end - gap_start,
                }
            )

    for b_start, b_end in busy:
        if b_end <= cursor:
            continue
        if b_start > cursor:
            _append_gap(cursor, min(b_start, day_end))
        cursor = max(cursor, b_end)
        if cursor >= day_end:
            break
    if cursor < day_end:
        _append_gap(cursor, day_end)
    return windows


def find_suggested_slots(
    blocks: list[dict],
    duration_minutes: int,
    requested_start: int | str = DAY_START_MINUTES,
    *,
    day_start: int = DAY_START_MINUTES,
    day_end: int = DAY_END_MINUTES,
    limit: int = 3,
) -> list[dict]:
    """Up to ``limit`` nearest free slots of equal duration within the day."""
    if isinstance(requested_start, str):
        requested_start = parse_time(requested_start)
    if duration_minutes <= 0 or duration_minutes > (day_end - day_start) or limit <= 0:
        return []

    candidates: set[int] = set()
    for window in calculate_free_windows(blocks, day_start=day_start, day_end=day_end):
        w_start = parse_time(window["start_time"])
        w_end = parse_time(window["end_time"])
        if w_end - w_start < duration_minutes:
            continue
        latest = w_end - duration_minutes
        ideal = min(max(requested_start, w_start), latest)
        candidates.update({w_start, latest, ideal})

    ordered = sorted(candidates, key=lambda start: (abs(start - requested_start), start))
    return [
        {
            "start_time": format_time(start),
            "end_time": format_time(start + duration_minutes),
            "duration_minutes": duration_minutes,
        }
        for start in ordered[:limit]
    ]


def shift_or_resize_interval(
    start_time: str,
    end_time: str,
    offset_minutes: int = 0,
    new_duration_minutes: int | None = None,
    *,
    day_start: int = DAY_START_MINUTES,
    day_end: int = DAY_END_MINUTES,
) -> tuple[str, str]:
    """Shift a block by ``offset_minutes`` and/or set a new duration."""
    start = parse_time(start_time)
    end = parse_time(end_time)
    new_start = start + int(offset_minutes)
    if new_duration_minutes is not None:
        if int(new_duration_minutes) <= 0:
            raise ValueError("new_duration_minutes must be greater than 0")
        new_end = new_start + int(new_duration_minutes)
    else:
        new_end = end + int(offset_minutes)
    if new_end <= new_start:
        raise ValueError("Resulting end_time must be after start_time")
    if new_start < day_start or new_end > day_end:
        raise ValueError(
            f"Time block must stay within {format_time(day_start)}–{format_time(day_end)}"
        )
    return format_time(new_start), format_time(new_end)
