from datetime import date
from zoneinfo import ZoneInfo

from bot.jobs.outages import has_meaningful_change
from bot.services.outages import dtek, yasno
from bot.services.outages.base import DayStatus, Interval, merge_slots

TZ = ZoneInfo("Europe/Kyiv")


def test_merge_slots_joins_adjacent():
    assert merge_slots([(60, 90, False), (90, 120, False), (200, 230, True)]) == [
        Interval(60, 120),
        Interval(200, 230, True),
    ]


def test_yasno_parse():
    data = {
        "3.1": {
            "today": {
                "slots": [
                    {"start": 0, "end": 330, "type": "NotPlanned"},
                    {"start": 330, "end": 630, "type": "Definite"},
                    {"start": 630, "end": 1440, "type": "NotPlanned"},
                ],
                "date": "2026-12-18T00:00:00+02:00",
                "status": "ScheduleApplies",
            },
            "tomorrow": {"slots": [], "date": "2026-12-19T00:00:00+02:00", "status": "WaitingForSchedule"},
        }
    }
    sch = yasno.parse(data, "3.1")
    assert sch.today.day == date(2026, 12, 18)
    assert sch.today.intervals == [Interval(330, 630)]
    assert sch.today.format().startswith("05:30–10:30")
    assert sch.tomorrow.status == DayStatus.WAITING
    assert yasno.parse(data, "99.1") is None


def test_dtek_parse_half_hours():
    today = 1797544800  # 2026-12-18 00:00 Kyiv
    hours = {str(h): "yes" for h in range(1, 25)}
    hours.update({"8": "second", "9": "no", "10": "first", "20": "maybe"})
    data = {"fact": {"today": today, "data": {str(today): {"GPV6.2": hours}}}}
    sch = dtek.parse(data, "6.2", TZ)
    assert sch.today.day == date(2026, 12, 18)
    # 07:30-09:30 definite, 19:00-20:00 possible
    assert sch.today.intervals == [Interval(450, 570), Interval(1140, 1200, True)]
    assert sch.tomorrow.status == DayStatus.WAITING


def test_change_detection_ignores_rollover():
    old = {"2026-12-18": ["applies", [[330, 630, False]]], "2026-12-19": ["waiting", []]}
    rolled = {"2026-12-19": ["waiting", []], "2026-12-20": ["waiting", []]}
    assert not has_meaningful_change(old, rolled)
    published = {"2026-12-18": ["applies", [[330, 630, False]]], "2026-12-19": ["applies", [[0, 60, False]]]}
    assert has_meaningful_change(old, published)
    changed = {"2026-12-18": ["applies", [[330, 660, False]]], "2026-12-19": ["waiting", []]}
    assert has_meaningful_change(old, changed)
    assert not has_meaningful_change(old, dict(old))
