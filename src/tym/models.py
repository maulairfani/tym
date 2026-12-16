"""Pydantic models and enums shared across Tym."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class BlockStatus(StrEnum):
    PLANNED = "planned"
    LOCKED = "locked"
    ACTIVE = "active"
    DONE = "done"
    SKIPPED = "skipped"
    ROLLED_OVER = "rolled_over"


class Category(StrEnum):
    WORK = "work"
    DEEP_WORK = "deep_work"
    PERSONAL = "personal"
    ROUTINE = "routine"


class InboxStatus(StrEnum):
    UNPROCESSED = "unprocessed"
    SCHEDULED = "scheduled"
    ARCHIVED = "archived"


class TimeBlock(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    block_date: str
    title: str
    category: str = Category.WORK.value
    start_time: str
    end_time: str
    planned_minutes: int
    actual_minutes: int = 0
    status: str = BlockStatus.PLANNED.value
    notified_pre: int = 0
    created_at: str = ""


class InboxItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    content: str
    status: str = InboxStatus.UNPROCESSED.value
    created_at: str = ""


class DailyLog(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    log_date: str
    is_locked: int = 0
    morning_sent: int = 0
    evening_sent: int = 0
    card_message_id: int | None = None
    reflection_note: str | None = None


class RoutineTemplate(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    day_of_week: int
    title: str
    category: str = Category.WORK.value
    start_time: str
    end_time: str
    is_active: int = 1


class FreeWindow(BaseModel):
    start_time: str
    end_time: str
    duration_minutes: int


class SuggestedSlot(BaseModel):
    start_time: str
    end_time: str
    duration_minutes: int


class AgendaStats(BaseModel):
    total_blocks: int = 0
    completed_blocks: int = 0
    planned_minutes: int = 0
    actual_minutes: int = 0


class Agenda(BaseModel):
    date: str
    is_locked: bool = False
    blocks: list[TimeBlock] = Field(default_factory=list)
    free_windows: list[FreeWindow] = Field(default_factory=list)
    stats: AgendaStats = Field(default_factory=AgendaStats)
    unprocessed_inbox_count: int = 0
