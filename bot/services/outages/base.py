"""Normalized outage schedule model shared by all providers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from bot.utils import hhmm


class DayStatus(StrEnum):
    APPLIES = "applies"  # schedule is published and in effect
    WAITING = "waiting"  # not published yet
    NO_OUTAGES = "no_outages"  # published, no outages planned
    EMERGENCY = "emergency"  # emergency outages, schedules don't apply
    UNKNOWN = "unknown"


STATUS_TEXT = {
    DayStatus.WAITING: "графік ще не опубліковано",
    DayStatus.NO_OUTAGES: "відключень не заплановано ✅",
    DayStatus.EMERGENCY: "🚨 екстрені відключення, графіки не діють",
    DayStatus.UNKNOWN: "немає даних",
}


@dataclass(slots=True, frozen=True)
class Interval:
    """Outage interval in minutes since local midnight, [start, end)."""

    start: int
    end: int
    possible: bool = False

    def format(self) -> str:
        text = f"{hhmm(self.start)}–{hhmm(self.end)}"
        return f"{text} (можливо)" if self.possible else text

    @property
    def minutes(self) -> int:
        return self.end - self.start


@dataclass(slots=True)
class DaySchedule:
    day: date
    status: DayStatus
    intervals: list[Interval] = field(default_factory=list)

    def format(self) -> str:
        if self.status == DayStatus.APPLIES:
            if not self.intervals:
                return STATUS_TEXT[DayStatus.NO_OUTAGES]
            total = sum(i.minutes for i in self.intervals if not i.possible)
            return ", ".join(i.format() for i in self.intervals) + f"  <i>(≈{total / 60:.1f} год без світла)</i>"
        return STATUS_TEXT.get(self.status, "немає даних")

    def signature(self) -> list:
        return [self.day.isoformat(), self.status.value, [[i.start, i.end, i.possible] for i in self.intervals]]

    def interval_at(self, minute: int) -> Interval | None:
        if self.status != DayStatus.APPLIES:
            return None
        return next((i for i in self.intervals if i.start <= minute < i.end), None)

    def next_interval(self, minute: int) -> Interval | None:
        if self.status != DayStatus.APPLIES:
            return None
        return next((i for i in self.intervals if i.start > minute), None)


@dataclass(slots=True)
class GroupSchedule:
    provider: str
    group: str
    today: DaySchedule | None
    tomorrow: DaySchedule | None

    def signature(self) -> list:
        return [
            self.today.signature() if self.today else None,
            self.tomorrow.signature() if self.tomorrow else None,
        ]


def merge_slots(slots: list[tuple[int, int, bool]]) -> list[Interval]:
    """Merge adjacent/overlapping (start, end, possible) slots with the same `possible` flag."""
    result: list[Interval] = []
    for start, end, possible in sorted(slots):
        if result and result[-1].end >= start and result[-1].possible == possible:
            last = result.pop()
            result.append(Interval(last.start, max(last.end, end), possible))
        else:
            result.append(Interval(start, end, possible))
    return result
