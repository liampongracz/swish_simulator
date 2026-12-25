"""What can be entered as an override, what saving and withdrawing one does, and what is in force."""

import random
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from swish.common import Paths
from swish.db import visit
from swish.overrides import (
    ENABLED_TYPES,
    KNOWN_TYPES,
    VALID_SOURCES,
    CoveredGame,
    InForceOverride,
    OverrideError,
    OverrideInput,
    SavedOverride,
    WithdrawnOverride,
    for_game,
    in_force,
    looked_at,
    save_override,
    warnings_before,
    withdraw_override,
)
from swish.overrides import queries as override_queries
from tests.features.helpers import (
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_game,
    add_injury_row,
    add_lineup_row,
    add_player,
    add_roster_spell,
    batch,
    database,
    eastern,
)

DAY = date(2025, 12, 5)
# Tonight's game, the home team's next one two nights on, and one of theirs a week away.
GAME, SOON, FAR, OTHER = "0022500401", "0022500420", "0022500470", "0022500402"
TIP = eastern(DAY, 19, 30)
NOW = eastern(DAY, 12)
JOINED = eastern(date(2025, 10, 1), 12)
STAR, GUARD, WING, VISITOR, ELSEWHERE, NOBODY = 11, 12, 13, 21, 31, 99


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, DAY, KNICKS, CELTICS, status="scheduled")
        add_game(paths, OTHER, DAY, NUGGETS, LAKERS, status="scheduled")
        add_game(paths, SOON, date(2025, 12, 7), CELTICS, NUGGETS, status="scheduled", tip_hour=11)
        add_game(paths, FAR, date(2025, 12, 12), CELTICS, LAKERS, status="scheduled")
        for player_id, team in (
            (STAR, CELTICS), (GUARD, CELTICS), (WING, CELTICS), (VISITOR, KNICKS), (ELSEWHERE, LAKERS),
        ):  # fmt: skip
            add_player(paths, player_id)
            add_roster_spell(paths, player_id, team, JOINED)
        add_player(paths, NOBODY)
    return paths


def out(player_id: int | None = STAR, **change: Any) -> OverrideInput:
    """A player ruled out of tonight's game."""
    entry = OverrideInput(
        "availability", "A beat writer said so.", "news_report", player_id=player_id, game_id=GAME, value=0
    )
    return replace(entry, **change)


def save(paths: Paths, entry: OverrideInput, now: datetime = NOW, **how: Any) -> SavedOverride:
    with visit(paths) as db:
        return save_override(db, entry, now, **how)


def withdraw(paths: Paths, override_id: int, now: datetime, **how: Any) -> WithdrawnOverride:
    with visit(paths) as db:
        return withdraw_override(db, override_id, now, **how)


def standing(paths: Paths, cutoff: datetime, game_id: str = GAME) -> list[int]:
    with visit(paths) as db:
        return [row.override_id for row in for_game(db, game_id, cutoff)]


def listed(paths: Paths, now: datetime) -> list[InForceOverride]:
    with visit(paths) as db:
        return in_force(db, now)


def count(paths: Paths, table: str) -> int:
    with visit(paths) as db:
        [(rows,)] = db.execute(f"SELECT count(*) FROM {table}").fetchall()
    return int(rows)


def waiting(paths: Paths) -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(
            """
            SELECT game_id, kind, reason, requested_by, cutoff_at
            FROM ops.run_requests WHERE status = 'waiting' ORDER BY game_id
            """
        ).fetchall()


REFUSED: tuple[tuple[str, dict[str, Any], str], ...] = (
    ("a type there isn't", {"override_type": "pace"}, "no override type"),
    ("half a place in the five", {"override_type": "starter", "value": 0.5}, "0.5 is neither"),
    ("no word on whether he starts", {"override_type": "starter", "value": None}, "needs whether"),
    ("a share of the chances", {"override_type": "usage_shift", "value": -15}, "isn't read by the model"),
    ("no reason", {"reason": "  "}, "needs a reason"),
    ("a source there isn't", {"source": "a friend"}, "source is one of"),
    ("a chance above 1", {"value": 1.01}, "from 0 to 1"),
    ("a chance below 0", {"value": -0.01}, "from 0 to 1"),
    ("no chance", {"value": None}, "needs a chance"),
    ("a chance that is no number", {"value": float("nan")}, "needs a chance"),
    ("a cap of nothing", {"override_type": "minutes_cap", "value": 0}, "above 0 and at most 48"),
    ("a target past regulation", {"override_type": "minutes_target", "value": 48.5}, "at most 48"),
    ("a note with no words", {"override_type": "note", "value": None, "value_text": " "}, "some words"),
    ("a note with a number", {"override_type": "note", "value_text": "Rest night"}, "no number"),
    ("nobody", {"player_id": None}, "for a player, or for a team"),
    ("a player and a team", {"team_id": CELTICS}, "not for both"),
    ("a chance for a whole team", {"player_id": None, "team_id": CELTICS}, "Only a note"),
    ("a game there isn't", {"game_id": "0022509999"}, "There is no game"),
    ("a player of another team", {"player_id": ELSEWHERE}, "isn't on either team's roster"),
    ("a player on no roster", {"player_id": NOBODY}, "isn't on a roster"),
    ("an end of its own for one game", {"expires_at": TIP + timedelta(hours=1)}, "ends at its tip"),
    ("no game and no end", {"game_id": None}, "needs a date"),
    ("an end gone by", {"game_id": None, "expires_at": NOW}, "still to come"),
    ("an end with no zone", {"game_id": None, "expires_at": datetime(2025, 12, 9)}, "time zone"),
    ("over 30 days", {"game_id": None, "expires_at": NOW + timedelta(days=30, seconds=1)}, "at most 30"),
    (
        "a note on a team that doesn't play",
        {"override_type": "note", "player_id": None, "team_id": LAKERS, "value": None, "value_text": "Rest"},
        "doesn't play in game",
    ),
)


@pytest.mark.parametrize(
    ("change", "words"), [case[1:] for case in REFUSED], ids=[case[0] for case in REFUSED]
)
def test_what_cannot_be_entered_is_refused_and_nothing_is_kept(
    paths: Paths, change: dict[str, Any], words: str
) -> None:
    with pytest.raises(OverrideError, match=words):
        save(paths, out(**change))
    assert count(paths, "model.overrides") == count(paths, "ops.run_requests") == 0


def test_the_types_and_the_sources_are_those_of_the_codes(paths: Paths) -> None:
    with visit(paths) as db:
        codes = db.execute(
            """
            SELECT list(code ORDER BY sort_order) FROM ref.codes
            WHERE code_type IN ('override_type', 'override_source') GROUP BY code_type ORDER BY code_type
            """
        ).fetchall()
    assert [tuple(codes[0][0]), tuple(codes[1][0])] == [VALID_SOURCES, KNOWN_TYPES]
    assert set(ENABLED_TYPES) < set(KNOWN_TYPES)


def test_nothing_can_be_entered_for_a_game_from_its_tip_on(paths: Paths) -> None:
    just_before = save(paths, out(), TIP - timedelta(seconds=1))
    assert just_before.override.entered_at == TIP - timedelta(seconds=1)
    for late in (TIP, TIP + timedelta(minutes=5)):
        with pytest.raises(OverrideError, match="has tipped"):
            save(paths, out(GUARD), late)


@pytest.mark.parametrize("status", ["final", "in_progress", "postponed"])
def test_nothing_can_be_entered_for_a_game_that_is_not_coming(paths: Paths, status: str) -> None:
    with visit(paths) as db:
        db.execute("UPDATE core.games SET status = ? WHERE game_id = ?", [status, GAME])
    with pytest.raises(OverrideError, match=status.replace("_", " ")):
        save(paths, out())


def test_a_game_with_no_tip_time_takes_no_override_of_its_own(paths: Paths) -> None:
    with visit(paths) as db:
        db.execute("UPDATE core.games SET tip_at = NULL WHERE game_id = ?", [GAME])
    with pytest.raises(OverrideError, match="no tip time yet"):
        save(paths, out())


def test_an_entry_is_stamped_with_the_clock_and_ends_at_the_tip(paths: Paths) -> None:
    assert not hasattr(out(), "entered_at")
    saved = save(paths, out(reason=" He is in a boot. "))
    row = saved.override
    assert (row.override_id, row.entered_at, row.expires_at) == (1, NOW, TIP)
    assert (row.value, row.reason, row.is_active, row.withdrawn_at) == (0.0, "He is in a boot.", True, None)
    assert (saved.replaced, saved.warnings) == ((), ())
    # A run whose cutoff came before the entry doesn't have it. One at that moment does.
    assert standing(paths, NOW - timedelta(seconds=1)) == []
    assert standing(paths, NOW) == [1]
    with visit(paths) as db:
        [active] = for_game(db, GAME, NOW)
    assert (active.team_id, active.player_id, active.value, active.affects_model) == (CELTICS, STAR, 0, True)


def test_a_new_entry_withdraws_the_old_one_and_never_edits_it(paths: Paths) -> None:
    first = save(paths, out(value=0.5)).override
    later = NOW + timedelta(hours=1)
    saved = save(paths, out(value=0), later)
    assert [older.override_id for older in saved.replaced] == [first.override_id]
    [warning] = saved.warnings
    assert warning.kind == "replaced" and "availability of 0.5" in warning.message
    with visit(paths) as db:
        rows = db.execute("SELECT * FROM model.overrides ORDER BY override_id").fetchall()
        names = [column[0] for column in db.description or ()]
    before = dict(zip(names, rows[0], strict=True))
    # Only the two columns that say it stopped applying have changed.
    changed = {name for name, value in before.items() if value != getattr(first, name)}
    assert changed == {"withdrawn_at", "is_active"}
    assert (before["withdrawn_at"], before["is_active"]) == (later, False)
    # A run between the two entries was given the first, and one after them the second.
    assert standing(paths, later - timedelta(seconds=1)) == [1]
    assert standing(paths, later) == [2]


def test_an_entry_replaces_only_the_same_player_game_and_type(paths: Paths) -> None:
    until = NOW + timedelta(days=5)
    save(paths, out())
    for other in (
        out(GUARD),
        out(override_type="minutes_cap", value=24),
        out(game_id=None, expires_at=until),
        out(override_type="note", value=None, value_text="Watch his knee."),
        out(override_type="note", value=None, value_text="Back to back.", player_id=None, team_id=CELTICS),
    ):
        assert save(paths, other).replaced == ()
    assert len(listed(paths, NOW)) == 6


def test_a_withdrawn_override_still_applies_at_the_cutoffs_before(paths: Paths) -> None:
    save(paths, out())
    gone = NOW + timedelta(hours=2)
    withdrawn = withdraw(paths, 1, gone)
    assert (withdrawn.override.is_active, withdrawn.override.withdrawn_at) == (False, gone)
    assert standing(paths, gone - timedelta(seconds=1)) == [1]
    assert standing(paths, gone) == [] == listed(paths, gone)
    assert count(paths, "model.overrides") == 1


def test_only_an_override_in_force_can_be_withdrawn(paths: Paths) -> None:
    save(paths, out())
    save(paths, out(GUARD))
    save(paths, out(WING, is_draft=True))
    withdraw(paths, 1, NOW + timedelta(minutes=1))
    for override_id, at, words in (
        (1, NOW + timedelta(minutes=2), "withdrawn already"),
        (2, TIP, "ended already"),
        (3, NOW + timedelta(minutes=2), "a draft"),
        (7, NOW + timedelta(minutes=2), "There is no override 7"),
    ):
        with pytest.raises(OverrideError, match=words):
            withdraw(paths, override_id, at)


def test_an_override_until_a_date_covers_each_game_before_it(paths: Paths) -> None:
    thirty = NOW + timedelta(days=30)
    saved = save(paths, out(override_type="minutes_cap", value=24, game_id=None, expires_at=thirty))
    assert saved.override.expires_at == thirty
    assert standing(paths, NOW) == standing(paths, NOW, SOON) == standing(paths, NOW, FAR) == [1]
    assert standing(paths, NOW, OTHER) == []
    [one] = listed(paths, NOW)
    assert [(game.game_id, game.matchup) for game in one.games] == [
        (GAME, "NYK @ BOS"), (SOON, "BOS @ DEN"), (FAR, "BOS @ LAL"),
    ]  # fmt: skip


def test_a_draft_is_never_in_force_and_asks_for_nothing(paths: Paths) -> None:
    save(paths, out(value=0.5))
    drafted = save(paths, out(value=0, is_draft=True), NOW + timedelta(minutes=1))
    assert (drafted.replaced, drafted.requests, drafted.warnings) == ((), (), ())
    assert standing(paths, NOW + timedelta(minutes=2)) == [1]
    assert [one.override.override_id for one in listed(paths, NOW + timedelta(minutes=2))] == [1]
    # The one request is the saved override's.
    assert count(paths, "ops.run_requests") == 1


def minutes(player_id: int, kind: str, value: float, **change: Any) -> OverrideInput:
    return out(player_id, override_type=kind, value=value, **change)


def test_a_target_above_the_same_players_cap_is_saved_with_a_warning(paths: Paths) -> None:
    assert save(paths, minutes(STAR, "minutes_cap", 24)).warnings == ()
    assert save(paths, minutes(GUARD, "minutes_target", 30)).warnings == ()
    over = save(paths, minutes(STAR, "minutes_target", 30))
    assert [one.kind for one in over.warnings] == ["target_over_cap"]
    assert "30 is above the same player's cap of 24" in over.warnings[0].message
    # The other way round, by lowering the cap below a target there is.
    lower = save(paths, minutes(GUARD, "minutes_cap", 20))
    assert [one.kind for one in lower.warnings] == ["target_over_cap"]
    assert save(paths, minutes(GUARD, "minutes_cap", 30)).warnings[0].kind == "replaced"


def test_targets_past_what_a_game_holds_are_saved_with_a_warning(paths: Paths) -> None:
    with batch(paths):
        for player_id in range(101, 107):
            add_player(paths, player_id)
            add_roster_spell(paths, player_id, CELTICS, JOINED)
    for player_id in range(101, 106):
        assert save(paths, minutes(player_id, "minutes_target", 48)).warnings == ()
    # The other team's targets are its own.
    assert save(paths, minutes(VISITOR, "minutes_target", 40)).warnings == ()
    [warning] = save(paths, minutes(106, "minutes_target", 1)).warnings
    assert warning.kind == "team_minutes" and "add up to 241 in NYK @ BOS" in warning.message


def test_a_starter_entry_is_saved_asks_for_a_run_and_says_what_it_replaces(paths: Paths) -> None:
    def starter(player_id: int, value: float, **change: Any) -> OverrideInput:
        return out(player_id, override_type="starter", value=value, **change)

    saved = save(paths, starter(STAR, 1))
    assert (saved.override.value, saved.warnings) == (1.0, ())
    assert waiting(paths) == [(GAME, "news", "override", "ui", NOW)]
    [warning] = save(paths, starter(STAR, 0), NOW + timedelta(minutes=1)).warnings
    assert warning.kind == "replaced" and "the starter override (starts) entered before" in warning.message
    # Whether he plays is another entry's to say, and neither takes the other's place.
    assert save(paths, out(value=0.5), NOW + timedelta(minutes=2)).replaced == ()
    assert sorted(standing(paths, NOW + timedelta(minutes=2))) == [2, 3]


def test_a_sixth_player_said_to_start_is_saved_with_a_warning(paths: Paths) -> None:
    with batch(paths):
        for player_id in range(101, 107):
            add_player(paths, player_id)
            add_roster_spell(paths, player_id, CELTICS, JOINED)
    for player_id in range(101, 106):
        assert save(paths, out(player_id, override_type="starter", value=1)).warnings == ()
    # One who comes off the bench takes no place, and the other team has five of its own.
    assert save(paths, out(STAR, override_type="starter", value=0)).warnings == ()
    assert save(paths, out(VISITOR, override_type="starter", value=1)).warnings == ()
    [warning] = save(paths, out(106, override_type="starter", value=1)).warnings
    assert warning.kind == "team_starters" and "6 of the team's players" in warning.message


def test_a_starter_entry_is_marked_once_the_team_confirms_its_five(paths: Paths) -> None:
    save(paths, out(GUARD, override_type="starter", value=1))
    [one] = listed(paths, NOW)
    assert (one.is_applied, one.is_overtaken, one.caught_up_by_report) == (True, False, False)
    # The five leaves him on the bench and says nothing new of whether he plays.
    for player_id in (STAR, WING):
        add_lineup_row(paths, eastern(DAY, 19, 8), GAME, CELTICS, player_id, "confirmed")
    add_lineup_row(paths, eastern(DAY, 19, 8), GAME, CELTICS, GUARD, "confirmed", starter=False)
    [one] = listed(paths, eastern(DAY, 19, 10))
    assert (one.is_applied, one.is_overtaken) == (True, True)


def test_an_entry_for_one_game_outranks_one_until_a_date_and_the_user_is_told(paths: Paths) -> None:
    save(paths, minutes(STAR, "minutes_cap", 20))
    dated = save(
        paths, minutes(STAR, "minutes_cap", 28, game_id=None, expires_at=NOW + timedelta(days=9)),
        NOW + timedelta(hours=1),
    )  # fmt: skip
    [warning] = dated.warnings
    assert warning.kind == "outranked"
    assert "minutes cap of 20 entered for NYK @ BOS alone outranks it" in warning.message
    assert standing(paths, NOW + timedelta(hours=2)) == [1]
    assert standing(paths, NOW + timedelta(hours=2), SOON) == [2]
    by_id = {one.override.override_id: one for one in listed(paths, NOW + timedelta(hours=2))}
    assert (by_id[1].is_applied, by_id[2].is_applied) == (True, False)


def test_what_the_form_warns_of_before_is_what_saving_warns_of(paths: Paths) -> None:
    """The form says it while the entry is being typed, from what is in force, with nothing written."""
    teams = {STAR: CELTICS, GUARD: CELTICS, VISITOR: KNICKS}
    ends = NOW + timedelta(days=9)
    note = out(None, team_id=CELTICS, override_type="note", value=None, value_text="Rest night")
    pick = random.Random(3)
    entries = [
        minutes(
            pick.choice(list(teams)),
            pick.choice(("minutes_cap", "minutes_target")),
            pick.choice((20, 30, 48)),
            **pick.choice(({}, {}, {"game_id": None, "expires_at": ends})),
        )
        for _ in range(40)
    ]
    entries += [out(override_type="starter", value=value) for value in (1, 0)]
    entries += [out(), out(value=0.5), out(game_id=None, expires_at=ends), note] * 2
    seen: set[str] = set()
    for number, entry in enumerate(entries):
        now = NOW + timedelta(minutes=number)
        team_id = entry.team_id or teams[entry.player_id or 0]
        with visit(paths) as db:
            games = [
                CoveredGame(*row)
                for row in db.execute(
                    override_queries.GAMES_AHEAD, [now, entry.expires_at or TIP, team_id, entry.game_id]
                ).fetchall()
            ]
            near = {game: for_game(db, game.game_id, now) for game in looked_at(games, now, 2)}
            stands = [one.override for one in in_force(db, now)]
            before = warnings_before(entry, team_id, entry.expires_at or TIP, now, stands, near)
            assert before == save_override(db, entry, now).warnings
        seen |= {one.kind for one in before}
    assert seen == {"replaced", "outranked", "target_over_cap"}


def test_saving_asks_for_a_run_of_each_game_that_tips_soon(paths: Paths) -> None:
    until = NOW + timedelta(days=9)
    saved = save(paths, minutes(STAR, "minutes_cap", 24, game_id=None, expires_at=until))
    # The game a week away is made with the override in time, at its own scored runs.
    assert waiting(paths) == [
        (GAME, "news", "override", "ui", NOW), (SOON, "news", "override", "ui", NOW),
    ]  # fmt: skip
    assert [request.game_id for request in saved.requests] == [GAME, SOON]
    far = save(paths, minutes(STAR, "minutes_cap", 24, game_id=FAR))
    assert far.requests == ()
    assert save(paths, minutes(GUARD, "minutes_cap", 24, game_id=FAR), news_days=8).requests != ()


def test_a_game_never_has_two_requests_waiting_for_its_overrides(paths: Paths) -> None:
    save(paths, out())
    save(paths, out(GUARD), NOW + timedelta(seconds=20))
    last = NOW + timedelta(seconds=40)
    assert [request.game_id for request in withdraw(paths, 1, last).requests] == [GAME]
    assert waiting(paths) == [(GAME, "news", "override", "ui", last)]
    assert count(paths, "ops.run_requests") == 3


def test_a_note_never_asks_for_a_run(paths: Paths) -> None:
    note = out(override_type="note", value=None, value_text="Rest night?", player_id=None, team_id=CELTICS)
    saved = save(paths, note)
    assert (saved.override.team_id, saved.override.value_text, saved.requests) == (CELTICS, "Rest night?", ())
    with visit(paths) as db:
        [active] = for_game(db, GAME, NOW)
    assert (active.player_id, active.affects_model) == (None, False)
    assert withdraw(paths, saved.override.override_id, NOW + timedelta(minutes=1)).requests == ()
    assert count(paths, "ops.run_requests") == 0


def test_a_rerun_can_be_left_out(paths: Paths) -> None:
    assert save(paths, out(), enqueue_rerun=False).requests == ()
    assert withdraw(paths, 1, NOW + timedelta(minutes=1), enqueue_rerun=False).requests == ()
    assert count(paths, "ops.run_requests") == 0


def test_an_override_and_its_requests_are_saved_together_or_not_at_all(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = save(paths, out(value=0.5)).override

    def broken(*_: Any) -> None:
        raise RuntimeError("The power went out.")

    monkeypatch.setattr("swish.db.run_queue.add_news", broken)
    actions: tuple[Callable[[], object], ...] = (
        lambda: save(paths, out(value=0), NOW + timedelta(minutes=1)),
        lambda: withdraw(paths, first.override_id, NOW + timedelta(minutes=1)),
    )
    for act in actions:
        with pytest.raises(RuntimeError, match="power"):
            act()
    [one] = listed(paths, NOW + timedelta(minutes=2))
    assert one.override == first


def test_an_override_is_marked_once_the_injury_report_says_the_same(paths: Paths) -> None:
    save(paths, out())
    save(paths, out(GUARD, value=1))
    save(paths, out(WING, value=0.5))
    save(paths, out(VISITOR, override_type="minutes_cap", value=20))

    def marks(at: datetime) -> dict[int | None, bool]:
        return {one.override.player_id: one.caught_up_by_report for one in listed(paths, at)}

    assert set(marks(NOW).values()) == {False}
    first, second = NOW + timedelta(hours=1), NOW + timedelta(hours=2)
    with batch(paths):
        for player_id, status in ((STAR, "questionable"), (GUARD, "probable"), (WING, "questionable")):
            add_injury_row(paths, first, GAME, CELTICS, f"P{player_id}", status, player_id=player_id)
        for player_id, status in ((STAR, "out"), (GUARD, "available"), (WING, "out")):
            add_injury_row(paths, second, GAME, CELTICS, f"P{player_id}", status, player_id=player_id)
        add_injury_row(paths, second, GAME, KNICKS, "Visitor", "out", player_id=VISITOR)
    assert set(marks(first).values()) == {False}
    # The report gives no chance between 0 and 1, and says nothing of minutes.
    assert marks(second) == {STAR: True, GUARD: True, WING: False, VISITOR: False}
    # It stays in force all the same.
    assert len(standing(paths, second)) == 4


def test_the_mark_goes_once_a_newer_report_no_longer_names_the_player(paths: Paths) -> None:
    """A report leaves out a game with nobody to list, so the newest is the last of any game that day.
    He was the only one listed for his game, and the next report is of the other game alone."""
    save(paths, out())
    first, second = NOW + timedelta(hours=1), NOW + timedelta(hours=2)
    with batch(paths):
        add_injury_row(paths, first, GAME, CELTICS, "Star", "out", player_id=STAR)
        add_injury_row(paths, first, OTHER, LAKERS, "Elsewhere", "out", player_id=ELSEWHERE)
        # A report of another day's game says nothing of tonight's.
        add_injury_row(paths, second, SOON, CELTICS, "Guard", "out", player_id=GUARD)

    def marked(at: datetime) -> bool:
        [one] = listed(paths, at)
        return one.caught_up_by_report

    assert (marked(NOW), marked(first), marked(second)) == (False, True, True)
    third = NOW + timedelta(hours=3)
    add_injury_row(paths, third, OTHER, LAKERS, "Elsewhere", "out", player_id=ELSEWHERE)
    assert (marked(third - timedelta(seconds=1)), marked(third)) == (True, False)


def test_an_override_the_lineups_file_has_overtaken_is_marked(paths: Paths) -> None:
    save(paths, out())
    posted = NOW + timedelta(hours=3)
    add_lineup_row(paths, posted, GAME, CELTICS, STAR, active=True)
    [before], [after] = listed(paths, posted - timedelta(seconds=1)), listed(paths, posted)
    assert (before.is_overtaken, after.is_overtaken) == (False, True)


def test_what_is_in_force_is_listed_by_its_next_game_with_its_words(paths: Paths) -> None:
    save(paths, out(game_id=SOON))
    save(paths, out(ELSEWHERE, game_id=OTHER))
    save(paths, out(override_type="note", value=None, value_text="Rest", player_id=None, team_id=CELTICS))
    # One that ends before the player's next game does nothing, and is listed last so it can be seen.
    save(paths, out(GUARD, game_id=None, expires_at=TIP - timedelta(hours=1)))
    found = listed(paths, NOW)
    assert [(one.player_name, one.team, one.games[0].game_id if one.games else None) for one in found] == [
        (None, "BOS", GAME), ("Player 31", "LAL", OTHER), ("Player 11", "BOS", SOON),
        ("Player 12", "BOS", None),
    ]  # fmt: skip
    assert [one.is_applied for one in found] == [True, True, True, False]
    # Once a game tips, its overrides have ended and aren't listed.
    assert [one.override.game_id for one in listed(paths, TIP)] == [SOON]
