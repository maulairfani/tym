"""Renderer layout, color, NOW-line, and sample PNG generation tests."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PIL import Image

from tym.renderer import (
    AMBER,
    BG,
    CONTAINER,
    EMERALD,
    RED,
    WIB,
    format_indonesian_date,
    render_card,
    render_sample,
)

SAMPLE_PATH = Path(__file__).parent / "sample_card.png"


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


SAMPLE_BLOCKS = [
    {
        "id": 1,
        "block_date": "2026-12-16",
        "title": "Fokus Kerja (Blok 1)",
        "category": "work",
        "start_time": "09:00",
        "end_time": "12:00",
        "planned_minutes": 180,
        "actual_minutes": 0,
        "status": "done",
    },
    {
        "id": 2,
        "block_date": "2026-12-16",
        "title": "Deep Work: Side Project",
        "category": "deep_work",
        "start_time": "13:30",
        "end_time": "15:00",
        "planned_minutes": 90,
        "actual_minutes": 0,
        "status": "active",
    },
    {
        "id": 3,
        "block_date": "2026-12-16",
        "title": "Weekly Review & Planning",
        "category": "personal",
        "start_time": "15:30",
        "end_time": "16:15",
        "planned_minutes": 45,
        "actual_minutes": 0,
        "status": "planned",
    },
    {
        "id": 4,
        "block_date": "2026-12-16",
        "title": "Fokus Kerja (Blok 2)",
        "category": "routine",
        "start_time": "16:30",
        "end_time": "17:30",
        "planned_minutes": 60,
        "actual_minutes": 0,
        "status": "skipped",
    },
]


def test_render_sample_writes_900x1150_png():
    png = render_sample(SAMPLE_PATH)
    assert isinstance(png, bytes)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert SAMPLE_PATH.exists()
    assert SAMPLE_PATH.read_bytes() == png
    with Image.open(SAMPLE_PATH) as image:
        assert image.format == "PNG"
        assert image.size == (900, 1150)
        assert image.mode == "RGB"


def test_card_background_container_and_category_colors():
    now = datetime(2026, 12, 16, 14, 25, tzinfo=WIB)
    png = render_card(
        "2026-12-16", SAMPLE_BLOCKS, inbox_count=3, is_locked=False, now=now
    )
    import io

    with Image.open(io.BytesIO(png)) as image:
        rgb = image.convert("RGB")
        assert rgb.getpixel((5, 5)) == _hex_to_rgb(BG)
        # Just inside the timeline container above the first hour gridline
        assert rgb.getpixel((450, 200)) == _hex_to_rgb(CONTAINER)
        # Category fills: work block 09:00–12:00, deep_work 13:30–15:00,
        # personal 15:30–16:15, routine/skipped 16:30–17:30.
        assert rgb.getpixel((700, 340)) == _hex_to_rgb("#3B82F6")
        assert rgb.getpixel((700, 570)) == _hex_to_rgb("#8B5CF6")
        assert rgb.getpixel((700, 685)) in {
            _hex_to_rgb("#10B981"),
            _hex_to_rgb("#E5E7EB"),
            _hex_to_rgb("#FFFFFF"),
        }
        skipped_pixel = rgb.getpixel((700, 765))
        # Skipped routine block is dimmed blend of #64748B with #0F1117
        assert skipped_pixel != _hex_to_rgb("#64748B")


def test_status_pill_draft_and_locked_colors():
    now = datetime(2026, 12, 16, 10, 0, tzinfo=WIB)
    draft_png = render_card("2026-12-16", [], 0, is_locked=False, now=now)
    locked_png = render_card("2026-12-16", [], 0, is_locked=True, now=now)
    import io

    with Image.open(io.BytesIO(draft_png)) as draft, Image.open(io.BytesIO(locked_png)) as locked:
        # Pill center area (text has dark pixels, sample near pill edge interior)
        draft_colors = {draft.convert("RGB").getpixel((x, 40)) for x in range(750, 850)}
        locked_colors = {locked.convert("RGB").getpixel((x, 40)) for x in range(750, 850)}
        assert _hex_to_rgb(AMBER) in draft_colors
        assert _hex_to_rgb(EMERALD) in locked_colors


def test_now_line_only_for_today_within_timeline_window():
    import io

    def red_count(png: bytes) -> int:
        with Image.open(io.BytesIO(png)) as image:
            rgb = image.convert("RGB")
            red = _hex_to_rgb(RED)
            pixels = rgb.get_flattened_data() if hasattr(rgb, "get_flattened_data") else rgb.getdata()
            return sum(1 for pixel in pixels if pixel == red)

    in_window = render_card(
        "2026-12-16",
        SAMPLE_BLOCKS,
        inbox_count=1,
        now=datetime(2026, 12, 16, 14, 25, tzinfo=WIB),
    )
    assert red_count(in_window) > 500
    # Same clock but another date -> no NOW line
    other_day = render_card(
        "2026-12-17",
        SAMPLE_BLOCKS,
        inbox_count=1,
        now=datetime(2026, 12, 16, 14, 25, tzinfo=WIB),
    )
    assert red_count(other_day) == 0
    # Today but outside 07:00–22:00 -> no NOW line
    before_window = render_card(
        "2026-12-16",
        SAMPLE_BLOCKS,
        inbox_count=1,
        now=datetime(2026, 12, 16, 6, 30, tzinfo=WIB),
    )
    after_window = render_card(
        "2026-12-16",
        SAMPLE_BLOCKS,
        inbox_count=1,
        now=datetime(2026, 12, 16, 22, 30, tzinfo=WIB),
    )
    assert red_count(before_window) == 0
    assert red_count(after_window) == 0


def test_now_line_converts_other_timezone_to_wib():
    import io
    from zoneinfo import ZoneInfo

    # 07:25 UTC == 14:25 WIB on 2026-12-16
    now_utc = datetime(2026, 12, 16, 7, 25, tzinfo=ZoneInfo("UTC"))
    png = render_card("2026-12-16", SAMPLE_BLOCKS, inbox_count=0, now=now_utc)
    with Image.open(io.BytesIO(png)) as image:
        red = _hex_to_rgb(RED)
        # NOW line at 14:25 WIB maps to y = 212 + (865-420)*0.9 = 612.5
        column = [image.convert("RGB").getpixel((500, y)) for y in range(608, 618)]
        assert red in column


def test_indonesian_date_formatting():
    assert format_indonesian_date("2026-12-16") == "Rabu, 16 Des 2026"
    assert format_indonesian_date("2026-08-17") == "Senin, 17 Agu 2026"
    assert format_indonesian_date("not-a-date") == "not-a-date"
