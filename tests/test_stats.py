"""Review statistics and card counts, checked against reviews made on the phone."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastmcp.exceptions import ToolError

from .conftest import call, serving

ALICE = "alice@example.com"
# Rollover is 4:00, so an answer at 2:00 belongs to the day before.
MONDAY = datetime(2026, 11, 2, 12)
ANSWERS = [
    (MONDAY, "hola", 3, 0),
    (MONDAY + timedelta(minutes=1), "hola", 1, 1),
    (MONDAY + timedelta(days=1, hours=-10), "adiós", 3, 1),  # Tuesday 2:00
    (MONDAY + timedelta(days=2), "adiós", 2, 2),
    (MONDAY + timedelta(days=7), "hola", 4, 1),
    (MONDAY + timedelta(days=7, minutes=1), "hola", 0, 4),  # manual reschedule, not an answer
]


@pytest.fixture
def reviewed(phone):
    col = phone.col
    for front, tags in (("hola", ["greeting", "a1::basics"]), ("adiós", ["greeting"])):
        note = col.get_note(col.find_notes(f"front:{front}")[0])
        note.tags = tags
        col.update_note(note)
    for when, front, ease, kind in ANSWERS:
        cid = col.find_cards(f"front:{front}")[0]
        col.db.execute(
            "insert into revlog values (?, ?, -1, ?, 1, 1, 2500, 1000, ?)",
            int(when.timestamp() * 1000),
            cid,
            ease,
            kind,
        )
    phone.sync()
    return phone


async def history(settings, **args):
    async with serving(settings) as server, server.as_user(ALICE) as c:
        return await call(c, "review_history", **{"date_from": "2026-11-02", "date_to": "2026-11-30"} | args)


async def test_history_by_day(settings, reviewed):
    out = await history(settings)
    assert [(p["start"], p["reviews"], p["correct"]) for p in out["periods"]] == [
        ("2026-11-02", 3, 2),
        ("2026-11-04", 1, 1),
        ("2026-11-09", 1, 1),
    ]
    assert out["total"] == {"reviews": 5, "correct": 4, "correct_pct": 80.0}


async def test_history_by_week_and_range(settings, reviewed):
    out = await history(settings, group_by="week")
    assert [(p["start"], p["reviews"]) for p in out["periods"]] == [("2026-11-02", 4), ("2026-11-09", 1)]
    out = await history(settings, date_from="2026-11-03", date_to="2026-11-04")
    assert out["total"]["reviews"] == 1


async def test_history_by_deck_and_tag(settings, reviewed):
    assert (await history(settings, tag="a1"))["total"]["reviews"] == 3  # subtag a1::basics
    assert (await history(settings, tag="greeting"))["total"]["reviews"] == 5
    assert (await history(settings, tag="missing"))["total"] == {"reviews": 0, "correct": 0, "correct_pct": None}
    assert (await history(settings, deck="Default"))["total"]["reviews"] == 0
    async with serving(settings) as server, server.as_user(ALICE) as c:
        with pytest.raises(ToolError, match="no deck"):
            await call(c, "review_history", deck="Nope")


async def test_history_rejects_bad_ranges(settings, reviewed):
    async with serving(settings) as server, server.as_user(ALICE) as c:
        with pytest.raises(ToolError, match="after"):
            await call(c, "review_history", date_from="2026-12-01", date_to="2026-11-30")
        with pytest.raises(ToolError, match="week"):
            await call(c, "review_history", date_from="2024-01-01", date_to="2026-11-30")


async def test_card_counts(settings, reviewed):
    col = reviewed.col
    reviewed.add("Spanish", "gato", "cat")
    hola = col.get_card(col.find_cards("front:hola")[0])
    hola.type, hola.queue, hola.ivl, hola.due = 2, 2, 21, col.sched.today
    adios = col.get_card(col.find_cards("front:adiós")[0])
    adios.type, adios.queue, adios.ivl, adios.due = 2, 2, 20, col.sched.today + 3
    col.update_cards([hola, adios])
    reviewed.sync()

    async with serving(settings) as server, server.as_user(ALICE) as c:
        out = await call(c, "card_counts_by_tag")
        only_a1 = await call(c, "card_counts_by_tag", tag="a1")
    zero = {"new": 0, "learning": 0, "young": 0, "mature": 0, "suspended": 0}
    assert out["total"] == zero | {"cards": 3, "new": 1, "young": 1, "mature": 1, "due": 1}
    assert out["tags"]["greeting"] == zero | {"cards": 2, "young": 1, "mature": 1, "due": 1}
    assert out["tags"]["a1::basics"] == zero | {"cards": 1, "mature": 1, "due": 1}
    assert out["untagged"] == zero | {"cards": 1, "new": 1, "due": 0}
    assert only_a1["total"]["cards"] == 1
