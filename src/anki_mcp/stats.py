"""Review statistics: numbers only, so an answer stays small however big the collection is.

Runs on the store's worker thread. Dates are Anki's days: they start at the collection's rollover hour (4:00 unless
changed), in the server's time zone, so set TZ to the user's.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Literal

from anki.collection import Collection, SearchNode
from anki.utils import ids2str

MATURE_DAYS = 21
STATES = ("new", "learning", "young", "mature", "suspended")
# revlog.type: learning, review, relearning, filtered deck. The rest are manual reschedules, not answers.
ANSWER_TYPES = (0, 1, 2, 3)


def today(col: Collection) -> date:
    return _anki_day(datetime.now().timestamp(), _rollover(col))


def review_history(
    col: Collection,
    start: date,
    end: date,
    group_by: Literal["day", "week"],
    deck: str | None,
    tag: str | None,
) -> dict[str, Any]:
    """Answers per day or week (from Monday), both dates included. Correct is anything but 'again'."""
    rollover = _rollover(col)
    since = datetime(start.year, start.month, start.day, rollover)
    until = datetime(end.year, end.month, end.day, rollover) + timedelta(days=1)
    sql = f"select id, ease from revlog where id >= ? and id < ? and ease > 0 and type in {ids2str(ANSWER_TYPES)}"
    if deck or tag:
        sql += f" and cid in {ids2str(_card_ids(col, deck, tag))}"

    periods: dict[date, list[int]] = defaultdict(lambda: [0, 0])
    for ms, ease in col.db.execute(sql, int(since.timestamp() * 1000), int(until.timestamp() * 1000)):
        day = _anki_day(ms / 1000, rollover)
        if group_by == "week":
            day -= timedelta(days=day.weekday())
        periods[day][0] += 1
        periods[day][1] += ease > 1

    total = [sum(p[i] for p in periods.values()) for i in (0, 1)]
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "group_by": group_by,
        "total": _score(*total),
        "periods": [{"start": day.isoformat()} | _score(*periods[day]) for day in sorted(periods)],
    }


def card_counts(col: Collection, deck: str | None, tag: str | None) -> dict[str, Any]:
    """Cards by state, in total and per tag. A card with several tags counts under each of them."""
    cids = ids2str(_card_ids(col, deck, tag))
    due = set(col.find_cards("is:due"))
    total = _empty_counts()
    untagged = _empty_counts()
    tags: dict[str, dict[str, int]] = defaultdict(_empty_counts)
    rows = col.db.execute(
        f"select c.id, c.type, c.queue, c.ivl, n.tags from cards c join notes n on n.id = c.nid where c.id in {cids}"
    )
    for cid, ctype, queue, ivl, note_tags in rows:
        state = _state(ctype, queue, ivl)
        names = note_tags.split()
        for counts in [total, *(tags[name] for name in names)] if names else [total, untagged]:
            counts["cards"] += 1
            counts[state] += 1
            counts["due"] += cid in due
    out: dict[str, Any] = {"total": total, "tags": {name: tags[name] for name in sorted(tags)}}
    return out | ({"untagged": untagged} if untagged["cards"] else {})


def _rollover(col: Collection) -> int:
    return int(col.get_config("rollover", 4))


def _anki_day(timestamp: float, rollover: int) -> date:
    return (datetime.fromtimestamp(timestamp) - timedelta(hours=rollover)).date()


def _card_ids(col: Collection, deck: str | None, tag: str | None) -> list[int]:
    """Subdecks and subtags are included, as in Anki's own search."""
    nodes = [SearchNode(deck=deck)] if deck else []
    if tag:
        nodes.append(SearchNode(tag=tag))
    return list(col.find_cards(col.build_search_string(*nodes) if nodes else ""))


def _state(ctype: int, queue: int, ivl: int) -> str:
    if queue == -1:
        return "suspended"
    if ctype == 0:
        return "new"
    if ctype in (1, 3):
        return "learning"
    return "mature" if ivl >= MATURE_DAYS else "young"


def _empty_counts() -> dict[str, int]:
    return dict.fromkeys(("cards", *STATES, "due"), 0)


def _score(reviews: int, correct: int) -> dict[str, Any]:
    return {
        "reviews": reviews,
        "correct": correct,
        "correct_pct": round(100 * correct / reviews, 1) if reviews else None,
    }
