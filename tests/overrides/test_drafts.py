"""A what-if run's drafts: asked for with the run that tries them, then saved or dropped."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any

import pytest

from swish.common import Paths
from swish.db import visit
from swish.db.run_queue import Request
from swish.overrides import (
    OverrideError,
    OverrideInput,
    ask_what_if,
    drop_drafts,
    open_drafts,
    promote_drafts,
)
from tests.features.helpers import eastern
from tests.overrides.test_rules_and_store import (
    FAR,
    GAME,
    GUARD,
    NOW,
    SOON,
    STAR,
    TIP,
    count,
    minutes,
    out,
    paths,
    save,
    standing,
    waiting,
)

__all__ = ["paths"]

CUTOFF = NOW - timedelta(hours=2)
LATER = NOW + timedelta(minutes=5)


def try_out(paths: Paths, *entries: OverrideInput, now: datetime = NOW) -> Request:
    with visit(paths) as db:
        return ask_what_if(db, GAME, "run_1", CUTOFF, entries, now)


def stored(paths: Paths) -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(
            """
            SELECT override_id, player_id, override_type, value, is_draft, is_active, entered_at
            FROM model.overrides ORDER BY override_id
            """
        ).fetchall()


def test_asking_saves_the_drafts_and_one_request_that_names_them(paths: Paths) -> None:
    saved = save(paths, out(value=0.5)).override.override_id
    asked = try_out(paths, out(), minutes(GUARD, "minutes_cap", 24))
    assert (asked.kind, asked.base_run_id, asked.cutoff_at) == ("what_if", "run_1", CUTOFF)
    assert asked.override_ids == (2, 3)
    assert stored(paths)[1:] == [
        (2, STAR, "availability", 0.0, True, True, NOW),
        (3, GUARD, "minutes_cap", 24.0, True, True, NOW),
    ]
    # None of them is in force, and the one there was still is. The news run is of the saved one.
    assert standing(paths, LATER) == [saved]
    assert [(game, kind) for game, kind, *_ in waiting(paths)] == [(GAME, "news"), (GAME, "what_if")]


@pytest.mark.parametrize(
    ("entries", "words"),
    [
        ((), "Choose a change"),
        ((out(game_id=SOON),), "is of one game"),
        ((out(game_id=None, expires_at=TIP),), "is of one game"),
        ((out(override_type="note", value=None, value_text="Tired?"),), "changes no run"),
        ((out(), out(value=1)), "said twice"),
        ((minutes(GUARD, "minutes_cap", 24), out(value=2)), "2"),
        ((minutes(GUARD, "minutes_cap", 24), out(31)), "roster"),
    ],
)
def test_what_cannot_be_tried_is_refused_and_nothing_is_kept(
    paths: Paths, entries: tuple[OverrideInput, ...], words: str
) -> None:
    with pytest.raises(OverrideError, match=words):
        try_out(paths, *entries)
    assert count(paths, "model.overrides") == count(paths, "ops.run_requests") == 0


def test_saving_the_drafts_puts_them_in_force_from_that_moment_and_asks_for_one_run(paths: Paths) -> None:
    older = save(paths, out(value=0.5), enqueue_rerun=False).override.override_id
    asked = try_out(paths, out(), minutes(GUARD, "minutes_cap", 24))
    with visit(paths) as db:
        db.execute("DELETE FROM ops.run_requests")
        saved = promote_drafts(
            db, asked.override_ids, LATER, reason=" He is in a boot. ", source="news_report"
        )
        assert open_drafts(db, asked.override_ids) == []
    assert [one.override.override_id for one in saved] == [4, 5]
    assert [one.override_id for one in saved[0].replaced] == [older]
    assert {(one.override.reason, one.override.source) for one in saved} == {
        ("He is in a boot.", "news_report")
    }
    assert [row[4:] for row in stored(paths)] == [
        (False, False, NOW), (True, False, NOW), (True, False, NOW),
        (False, True, LATER), (False, True, LATER),
    ]  # fmt: skip
    # At a cutoff before they were saved the older one still applies, and from then on they do.
    assert standing(paths, NOW + timedelta(minutes=1)) == [older]
    assert sorted(standing(paths, LATER)) == [4, 5]
    assert waiting(paths) == [(GAME, "news", "override", "ui", LATER)]


def test_each_draft_is_warned_of_as_things_stand_once_all_are_saved(paths: Paths) -> None:
    save(paths, minutes(STAR, "minutes_cap", 20), enqueue_rerun=False)
    # The target is over the cap there was, and the cap saved after it takes that one's place.
    asked = try_out(paths, minutes(STAR, "minutes_target", 26), minutes(STAR, "minutes_cap", 28))
    with visit(paths) as db:
        target, cap = promote_drafts(db, asked.override_ids, LATER)
    assert target.warnings == ()
    [replaced] = cap.warnings
    assert replaced.kind == "replaced" and "minutes cap of 20" in replaced.message
    assert not replaced.is_of_team
    # Where the two saved together don't agree, both say so in the same words.
    asked = try_out(paths, minutes(GUARD, "minutes_target", 30), minutes(GUARD, "minutes_cap", 24))
    with visit(paths) as db:
        target, cap = promote_drafts(db, asked.override_ids, LATER)
    assert [one.kind for one in target.warnings] == ["target_over_cap"] and target.warnings == cap.warnings


def test_drafts_dropped_leave_nothing_in_force_and_ask_for_nothing(paths: Paths) -> None:
    asked = try_out(paths, out(), minutes(GUARD, "minutes_cap", 24))
    other = try_out(paths, out(value=0.5))
    with visit(paths) as db:
        assert drop_drafts(db, asked.override_ids, LATER) == 2
        assert drop_drafts(db, asked.override_ids, LATER) == 0
        # Another what-if run's draft of the same player is still there to try.
        assert [one.override_id for one in open_drafts(db, other.override_ids)] == [3]
    assert standing(paths, LATER) == []
    assert [kind for _, kind, *_ in waiting(paths)] == ["what_if", "what_if"]


def test_drafts_are_saved_once_and_never_after_the_tip(paths: Paths) -> None:
    asked = try_out(paths, out(), minutes(GUARD, "minutes_cap", 24))
    with visit(paths) as db:
        with pytest.raises(OverrideError, match="tipped"):
            promote_drafts(db, asked.override_ids, TIP)
        # Nothing was kept of it, so the drafts can still be dropped.
        assert len(open_drafts(db, asked.override_ids)) == 2
        drop_drafts(db, asked.override_ids[:1], LATER)
        for ids in (asked.override_ids, asked.override_ids[:1], ()):
            with pytest.raises(OverrideError, match="saved or dropped already"):
                promote_drafts(db, ids, LATER)
    assert count(paths, "model.overrides") == 2


def test_no_draft_reaches_a_live_run_by_either_of_the_ways_overrides_are_read(paths: Paths) -> None:
    asked = try_out(paths, out(), replace(out(GUARD), override_type="starter", value=1))
    assert len(asked.override_ids) == 2
    for game in (GAME, SOON, FAR):
        for moment in (NOW, LATER, TIP, eastern(date(2025, 12, 7), 9)):
            assert standing(paths, moment, game) == []
