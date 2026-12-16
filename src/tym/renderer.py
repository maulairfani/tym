"""Dynamic 900x1150 PNG timeline card renderer powered by Pillow."""

from __future__ import annotations

import io
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

from .scheduling import parse_date, parse_time

WIDTH = 900
HEIGHT = 1150
WIB = ZoneInfo("Asia/Jakarta")

BG = "#0F1117"
CONTAINER = "#181B24"
GRID = "#262A36"
TEXT_PRIMARY = "#F3F4F6"
TEXT_SECONDARY = "#9CA3AF"
AMBER = "#F59E0B"
EMERALD = "#10B981"
RED = "#EF4444"
WHITE = "#FFFFFF"

CATEGORY_COLORS = {
    "work": "#3B82F6",
    "deep_work": "#8B5CF6",
    "personal": "#10B981",
    "routine": "#64748B",
}
DEFAULT_CATEGORY_COLOR = "#64748B"

# Timeline geometry: y 190..1040 container, inner grid maps 07:00 -> 22:00.
TIMELINE_TOP = 212
TIMELINE_BOTTOM = 1022
TIMELINE_START_HOUR = 7
TIMELINE_END_HOUR = 22
TIMELINE_SPAN_MINUTES = (TIMELINE_END_HOUR - TIMELINE_START_HOUR) * 60
PX_PER_MINUTE = (TIMELINE_BOTTOM - TIMELINE_TOP) / TIMELINE_SPAN_MINUTES

GRID_LEFT = 108
GRID_RIGHT = 852
BLOCK_LEFT = 120
BLOCK_RIGHT = 852

FONT_DIR = Path(__file__).resolve().parents[2] / "assets" / "fonts"

DAYS_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
MONTHS_ID = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]

_FALLBACK_FONTS = {
    "regular": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ],
    "bold": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ],
    "mono": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    ],
}

_BUNDLED_FONTS = {
    "regular": "Inter-Regular.ttf",
    "bold": "Inter-Bold.ttf",
    "mono": "JetBrainsMono-Regular.ttf",
}


@lru_cache(maxsize=64)
def load_font(style: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load bundled font, falling back to system fonts / Pillow default."""
    style = style if style in _BUNDLED_FONTS else "regular"
    candidates: list[Path | str] = [
        FONT_DIR / _BUNDLED_FONTS[style],
        Path(__file__).resolve().parent / "assets" / "fonts" / _BUNDLED_FONTS[style],
    ]
    candidates.extend(_FALLBACK_FONTS[style])
    if style != "regular":
        candidates.append(FONT_DIR / _BUNDLED_FONTS["regular"])
    for candidate in candidates:
        try:
            return ImageFont.truetype(str(candidate), size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - very old Pillow
        return ImageFont.load_default()


def format_indonesian_date(date_str: str) -> str:
    """Format YYYY-MM-DD as e.g. ``Rabu, 16 Des 2026``."""
    try:
        parsed = parse_date(date_str)
    except ValueError:
        return date_str
    return f"{DAYS_ID[parsed.weekday()]}, {parsed.day} {MONTHS_ID[parsed.month - 1]} {parsed.year}"


def _wib(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(WIB)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=WIB)
    return dt.astimezone(WIB)


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _mix(color_a: str, color_b: str, amount: float) -> str:
    """Blend color_b into color_a by ``amount`` (0..1)."""
    a = _hex_to_rgb(color_a)
    b = _hex_to_rgb(color_b)
    mixed = tuple(round(a[i] + (b[i] - a[i]) * amount) for i in range(3))
    return "#{:02X}{:02X}{:02X}".format(*mixed)


def _fit_text(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: float
) -> str:
    """Truncate text with an ellipsis so it fits within max_width."""
    if max_width <= 0:
        return ""
    if draw.textlength(text, font=font) <= max_width:
        return text
    ellipsis = "…"
    if draw.textlength(ellipsis, font=font) > max_width:
        return ""
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        candidate = text[:mid].rstrip() + ellipsis
        if draw.textlength(candidate, font=font) <= max_width:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + ellipsis


def _format_hours(minutes: int) -> str:
    value = minutes / 60
    text = f"{value:.1f}".rstrip("0").rstrip(".")
    return f"{text}j"


def _summary_stats(blocks: list[dict]) -> tuple[int, int, int]:
    total = len(blocks)
    completed = sum(1 for b in blocks if b.get("status") == "done")
    planned_minutes = sum(int(b.get("planned_minutes") or 0) for b in blocks)
    return total, completed, planned_minutes


def _select_next_block(blocks: list[dict], now_wib: datetime, block_date: str) -> int | None:
    """Pick the id of the next upcoming planned/locked block."""
    scheduled = [
        b for b in sorted(blocks, key=lambda x: (x["start_time"], x["id"]))
        if b.get("status") in ("planned", "locked")
    ]
    if not scheduled:
        return None
    if now_wib.date().isoformat() == block_date:
        now_minutes = now_wib.hour * 60 + now_wib.minute + now_wib.second / 60
        for block in scheduled:
            if parse_time(block["start_time"]) > now_minutes:
                return block["id"]
        return None
    return scheduled[0]["id"]


def _status_tag(block: dict, next_id: int | None) -> str:
    status = block.get("status", "planned")
    if status == "done":
        return "[DONE]"
    if status == "active":
        return "[LIVE]"
    if status in ("skipped", "rolled_over"):
        return "[SKIP]"
    if block.get("id") == next_id:
        return "[NEXT]"
    if status == "locked":
        return "[LOCK]"
    return "[PLAN]"


def _draw_block(
    draw: ImageDraw.ImageDraw,
    block: dict,
    next_id: int | None,
) -> None:
    start_min = parse_time(block["start_time"])
    end_min = parse_time(block["end_time"])
    timeline_start = TIMELINE_START_HOUR * 60
    timeline_end = TIMELINE_END_HOUR * 60

    # Clip to the visible 07:00–22:00 timeline.
    visible_start = max(start_min, timeline_start)
    visible_end = min(end_min, timeline_end)
    if visible_end <= visible_start:
        return

    y1 = TIMELINE_TOP + (visible_start - timeline_start) * PX_PER_MINUTE + 1
    y2 = TIMELINE_TOP + (visible_end - timeline_start) * PX_PER_MINUTE - 1
    height = max(8.0, y2 - y1)
    y2 = y1 + height

    status = block.get("status", "planned")
    dimmed = status in ("skipped", "rolled_over")
    base_color = CATEGORY_COLORS.get(block.get("category", "work"), DEFAULT_CATEGORY_COLOR)
    color = _mix(base_color, BG, 0.55) if dimmed else base_color
    text_color = TEXT_SECONDARY if dimmed else WHITE
    subtle_color = "#CBD5E1" if not dimmed else "#94A3B8"

    radius = int(min(12, max(4, height / 3)))
    draw.rounded_rectangle(
        (BLOCK_LEFT, y1, BLOCK_RIGHT, y2), radius=radius, fill=color
    )

    tag = _status_tag(block, next_id)
    title = str(block.get("title", ""))
    time_range = f"{block['start_time']} - {block['end_time']}"
    pad_x = 14
    max_text_width = BLOCK_RIGHT - BLOCK_LEFT - pad_x * 2

    if height >= 64:
        tag_font = load_font("bold", 12)
        title_font = load_font("bold", 18)
        time_font = load_font("mono", 13)
        draw.text(
            (BLOCK_LEFT + pad_x, y1 + 8), tag, font=tag_font, fill=subtle_color
        )
        draw.text(
            (BLOCK_LEFT + pad_x, y1 + 25),
            _fit_text(draw, title, title_font, max_text_width),
            font=title_font,
            fill=text_color,
        )
        draw.text(
            (BLOCK_LEFT + pad_x, y1 + 49),
            time_range,
            font=time_font,
            fill=subtle_color,
        )
    elif height >= 40:
        small_tag = load_font("bold", 10)
        title_font = load_font("bold", 14)
        time_font = load_font("mono", 10)
        tag_width = draw.textlength(tag + "  ", font=small_tag)
        draw.text(
            (BLOCK_LEFT + pad_x, y1 + 6), tag, font=small_tag, fill=subtle_color
        )
        draw.text(
            (BLOCK_LEFT + pad_x + tag_width, y1 + 4),
            _fit_text(draw, title, title_font, max_text_width - tag_width),
            font=title_font,
            fill=text_color,
        )
        if height >= 52:
            draw.text(
                (BLOCK_LEFT + pad_x, y1 + 26),
                time_range,
                font=time_font,
                fill=subtle_color,
            )
    else:
        # Compact block (e.g. 15–30 minutes): single line with adaptive font.
        font_size = 11 if height >= 22 else 9
        compact_font = load_font("bold", font_size)
        compact_text = f"{tag} {title}  {time_range}"
        text_y = y1 + max(1, (height - font_size - 3) / 2)
        draw.text(
            (BLOCK_LEFT + 10, text_y),
            _fit_text(draw, compact_text, compact_font, max_text_width + 8),
            font=compact_font,
            fill=text_color,
        )


def render_card(
    block_date: str,
    blocks: list[dict],
    inbox_count: int = 0,
    is_locked: bool = False,
    now: datetime | None = None,
    output_path: str | Path | None = None,
) -> bytes:
    """Render the daily timeline card and return PNG bytes.

    ``now`` is converted to Asia/Jakarta (WIB). The red NOW line is drawn only
    when ``now`` falls on ``block_date`` between 07:00 and 22:00.
    """
    now_wib = _wib(now)
    image = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(image)

    # ---------------------------------------------------------------- header
    date_font = load_font("bold", 36)
    subtitle_font = load_font("regular", 18)
    summary_font = load_font("bold", 18)
    pill_font = load_font("bold", 17)

    draw.text((44, 26), format_indonesian_date(block_date), font=date_font, fill=TEXT_PRIMARY)
    draw.text((44, 80), "Tym Daily Timeline", font=subtitle_font, fill=TEXT_SECONDARY)

    pill_text = "LOCKED" if is_locked else "DRAFT"
    pill_color = EMERALD if is_locked else AMBER
    pill_text_width = draw.textlength(pill_text, font=pill_font)
    pill_width = max(108, int(pill_text_width) + 38)
    pill_left = WIDTH - 44 - pill_width
    draw.rounded_rectangle((pill_left, 32, WIDTH - 44, 74), radius=21, fill=pill_color)
    draw.text(
        (pill_left + pill_width / 2, 53),
        pill_text,
        font=pill_font,
        fill=BG,
        anchor="mm",
    )

    total, completed, planned_minutes = _summary_stats(blocks)
    summary = f"{completed}/{total} Blok Selesai  •  {_format_hours(planned_minutes)} Terjadwal"
    draw.text((44, 112), summary, font=summary_font, fill=TEXT_PRIMARY)

    bar_left, bar_top, bar_right = 44, 146, WIDTH - 44
    bar_height = 8
    draw.rounded_rectangle(
        (bar_left, bar_top, bar_right, bar_top + bar_height),
        radius=bar_height // 2,
        fill=GRID,
    )
    progress = (completed / total) if total else 0.0
    if progress > 0:
        fill_right = bar_left + max(bar_height, int((bar_right - bar_left) * min(progress, 1.0)))
        draw.rounded_rectangle(
            (bar_left, bar_top, fill_right, bar_top + bar_height),
            radius=bar_height // 2,
            fill=EMERALD,
        )

    # -------------------------------------------------------------- timeline
    draw.rounded_rectangle((28, 190, WIDTH - 28, 1040), radius=24, fill=CONTAINER)

    hour_font = load_font("mono", 15)
    for hour in range(TIMELINE_START_HOUR, TIMELINE_END_HOUR + 1):
        offset_minutes = (hour - TIMELINE_START_HOUR) * 60
        y = TIMELINE_TOP + offset_minutes * PX_PER_MINUTE
        draw.line((GRID_LEFT, y, GRID_RIGHT, y), fill=GRID, width=1)
        draw.text(
            (96, y),
            f"{hour:02d}:00",
            font=hour_font,
            fill=TEXT_SECONDARY,
            anchor="rm",
        )

    sorted_blocks = sorted(blocks, key=lambda b: (b["start_time"], b.get("id", 0)))
    next_id = _select_next_block(sorted_blocks, now_wib, block_date)
    for block in sorted_blocks:
        _draw_block(draw, block, next_id)

    # NOW line (only for today's card during 07:00–22:00 WIB)
    is_today = now_wib.date().isoformat() == block_date
    minutes_now = now_wib.hour * 60 + now_wib.minute + now_wib.second / 60
    if (
        is_today
        and TIMELINE_START_HOUR * 60 <= minutes_now <= TIMELINE_END_HOUR * 60
    ):
        now_y = TIMELINE_TOP + (minutes_now - TIMELINE_START_HOUR * 60) * PX_PER_MINUTE
        draw.line((GRID_LEFT, now_y, GRID_RIGHT, now_y), fill=RED, width=3)
        draw.ellipse((GRID_LEFT - 5, now_y - 5, GRID_LEFT + 5, now_y + 5), fill=RED)
        badge_font = load_font("bold", 12)
        badge_text = now_wib.strftime("%H:%M")
        badge_left, badge_right = 34, 102
        badge_top, badge_bottom = now_y - 11, now_y + 11
        # Keep the badge inside the timeline container.
        if badge_top < 196:
            shift = 196 - badge_top
            badge_top += shift
            badge_bottom += shift
        if badge_bottom > 1034:
            shift = badge_bottom - 1034
            badge_top -= shift
            badge_bottom -= shift
        draw.rounded_rectangle(
            (badge_left, badge_top, badge_right, badge_bottom), radius=8, fill=RED
        )
        draw.text(
            ((badge_left + badge_right) / 2, (badge_top + badge_bottom) / 2),
            badge_text,
            font=badge_font,
            fill=WHITE,
            anchor="mm",
        )

    # ---------------------------------------------------------------- footer
    draw.line((44, 1062, WIDTH - 44, 1062), fill=GRID, width=1)
    footer_font = load_font("regular", 18)
    updated_font = load_font("mono", 14)
    dot_color = AMBER if inbox_count > 0 else EMERALD
    draw.ellipse((44, 1087, 56, 1099), fill=dot_color)
    draw.text(
        (68, 1084),
        f"Inbox aktif: {inbox_count} item",
        font=footer_font,
        fill=TEXT_PRIMARY,
    )
    draw.text(
        (WIDTH - 44, 1087),
        f"Updated {now_wib.strftime('%H:%M')} WIB",
        font=updated_font,
        fill=TEXT_SECONDARY,
        anchor="ra",
    )

    buffer = io.BytesIO()
    image.save(buffer, format="PNG", compress_level=1)
    png_bytes = buffer.getvalue()
    if output_path is not None:
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(png_bytes)
    return png_bytes


def render_sample(output_path: str | Path | None = None) -> bytes:
    """Render a deterministic sample card for layout previews/tests."""
    sample_blocks = [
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
    sample_now = datetime(2026, 12, 16, 14, 25, tzinfo=WIB)
    return render_card(
        "2026-12-16",
        sample_blocks,
        inbox_count=3,
        is_locked=False,
        now=sample_now,
        output_path=output_path,
    )
