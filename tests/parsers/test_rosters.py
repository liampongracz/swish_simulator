"""The rosters builder: each player's spells on each team, with the time each arrival and each leaving
could first be known, worked out from the transaction log, the box score lists, the roster pulls and
the injury reports."""

from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from swish.common import EASTERN, Paths
from swish.db import visit
from swish.parsers.builders import rosters
from swish.parsers.builders.rosters import (
    BOX_SCORE,
    INJURY_REPORT,
    JOINED_THAT_DAY,
    LOG,
    LOGGED_LATER,
    NO_RECORD,
    OFFSEASON_RULE,
    ROSTER_PULL,
    TAKEN_OFF,
    TEN_DAY_RULE,
    Lacked,
    LoggedMove,
    Named,
    Spell,
    TeamList,
    midnight,
    spells,
    why_lacked,
)
from swish.parsers.load_transactions import known_at
from swish.parsers.sources.transactions import (
    CLAIM,
    CONVERSION,
    SIGNING,
    STANDARD,
    TEN_DAY,
    TRADE,
    TWO_WAY,
    WAIVER,
)
from tests.parsers.helpers import (
    CELTICS,
    KNICKS,
    NOW,
    SPURS,
    SavedGame,
    database,
    rows,
    schedule_game,
)

LAKERS, GRIZZLIES, JAZZ = 1610612747, 1610612763, 1610612762
SMITH, JONES, BROWN, GREEN, WHITE = 101, 102, 103, 104, 105
SECOND = timedelta(seconds=1)

# A long way off, so the log's rule gives every move the morning after its date.
FETCHED_LATER = datetime(2030, 1, 1, tzinfo=EASTERN)


def eastern(day: date, hour: int = 0, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=EASTERN)


class Log:
    """Moves written as the log has them, each numbered in the order it is made here."""

    def __init__(self) -> None:
        self.moves: list[LoggedMove] = []

    def add(
        self,
        kind: str,
        day: date,
        team_id: int,
        player_id: int,
        contract: str | None = None,
        sent_by: int | None = None,
        fetched_at: datetime = FETCHED_LATER,
    ) -> LoggedMove:
        number = 1000 + len(self.moves)
        move = LoggedMove(
            f"{kind.title()} {number}",
            team_id,
            player_id,
            day,
            kind,
            sent_by,
            contract,
            known_at(day, fetched_at)[0],
        )
        self.moves.append(move)
        return move


def box_score(team_id: int, day: date, *players: int, season: int = 2025, tip_hour: int = 19) -> TeamList:
    """A team's list in a game that tips at ``tip_hour`` Eastern."""
    tip_at = eastern(day, tip_hour)
    return TeamList(team_id, day, rosters.list_known_at(day, tip_at), frozenset(players), BOX_SCORE, season)


def pull(team_id: int, at: datetime, *players: int) -> TeamList:
    return TeamList(team_id, at.astimezone(EASTERN).date(), at, frozenset(players), ROSTER_PULL)


def of(found: list[Spell], player_id: int) -> list[Spell]:
    """One player's spells in the order he had them."""
    his = [spell for spell in found if spell.player_id == player_id]
    return sorted(
        his, key=lambda spell: (spell.known_at, spell.end_known_at or datetime.max.replace(tzinfo=EASTERN))
    )


def roster(found: list[Spell], team_id: int, cutoff: datetime) -> set[int]:
    return {spell.player_id for spell in found if spell.team_id == team_id and spell.on_roster_at(cutoff)}


# The transaction log.


def test_a_signing_starts_a_spell_known_from_the_morning_after_and_a_waiver_ends_it() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 11, 3), LAKERS, SMITH, TWO_WAY)
    log.add(WAIVER, date(2025, 12, 9), LAKERS, SMITH)

    [spell] = spells(log.moves, [], [])

    assert spell == Spell(
        player_id=SMITH,
        team_id=LAKERS,
        start_date=date(2025, 11, 3),
        end_date=date(2025, 12, 8),
        joined_date=date(2025, 11, 3),
        contract_type=TWO_WAY,
        known_at=eastern(date(2025, 11, 4), 6),
        known_from=LOG,
        end_known_at=eastern(date(2025, 12, 10), 6),
        end_known_from=LOG,
    )


def test_a_player_is_on_the_roster_from_the_second_his_arrival_is_known_until_his_leaving_is() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 11, 3), LAKERS, SMITH, STANDARD)
    log.add(WAIVER, date(2025, 12, 9), LAKERS, SMITH)
    found = spells(log.moves, [], [])
    arrival, leaving = eastern(date(2025, 11, 4), 6), eastern(date(2025, 12, 10), 6)

    # A run whose cutoff is a second before the arrival was known doesn't have him.
    assert roster(found, LAKERS, arrival - SECOND) == set()
    assert roster(found, LAKERS, arrival) == {SMITH}
    # A run whose cutoff is a second before the leaving was known still has him.
    assert roster(found, LAKERS, leaving - SECOND) == {SMITH}
    assert roster(found, LAKERS, leaving) == set()


def test_a_move_the_log_shows_live_is_known_from_the_pull_that_shows_it() -> None:
    log = Log()
    shown = eastern(date(2026, 12, 3), 16, 30)
    log.add(TRADE, date(2026, 12, 3), LAKERS, SMITH, sent_by=JAZZ, fetched_at=shown)

    [spell] = spells(log.moves, [], [])

    assert (spell.known_at, spell.start_date) == (shown, date(2026, 12, 3))


def test_a_traded_player_leaves_one_team_for_the_other_and_keeps_his_contract() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 7, 8), JAZZ, SMITH, TWO_WAY)
    log.add(TRADE, date(2026, 2, 5), LAKERS, SMITH, sent_by=JAZZ)

    jazz, lakers = of(spells(log.moves, [], []), SMITH)

    assert (jazz.team_id, jazz.end_date, jazz.end_known_at, jazz.end_known_from) == (
        JAZZ,
        date(2026, 2, 4),
        eastern(date(2026, 2, 6), 6),
        LOG,
    )
    assert (lakers.team_id, lakers.start_date, lakers.contract_type, lakers.known_at) == (
        LAKERS,
        date(2026, 2, 5),
        TWO_WAY,
        eastern(date(2026, 2, 6), 6),
    )
    assert lakers.end_known_at is None


def test_a_player_traded_and_waived_on_one_day_ends_the_day_with_no_team() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 7, 8), GRIZZLIES, SMITH, STANDARD)
    # The log numbers trades apart from the rest, so the waiver can have the lower number.
    waiver = log.add(WAIVER, date(2026, 9, 8), LAKERS, SMITH)
    trade = log.add(TRADE, date(2026, 9, 8), LAKERS, SMITH, sent_by=GRIZZLIES)
    assert waiver.known_at == trade.known_at

    grizzlies, lakers = of(spells(log.moves, [], []), SMITH)

    assert (lakers.start_date, lakers.end_date) == (date(2026, 9, 8), date(2026, 9, 8))
    assert lakers.end_known_at == lakers.known_at
    assert roster([grizzlies, lakers], LAKERS, lakers.known_at) == set()


def test_a_player_traded_twice_in_a_day_ends_it_with_the_second_team() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 7, 8), GRIZZLIES, SMITH, STANDARD)
    log.add(TRADE, date(2026, 2, 5), KNICKS, SMITH, sent_by=GRIZZLIES)
    log.add(TRADE, date(2026, 2, 5), LAKERS, SMITH, sent_by=KNICKS)

    found = of(spells(log.moves, [], []), SMITH)

    assert [spell.team_id for spell in found] == [GRIZZLIES, KNICKS, LAKERS]
    assert found[-1].end_known_at is None
    # The contract goes with him through both trades.
    assert found[-1].contract_type == STANDARD


def test_a_player_signed_and_waived_on_one_day_has_a_spell_of_that_day() -> None:
    log = Log()
    log.add(SIGNING, date(2022, 10, 17), LAKERS, SMITH, TWO_WAY)
    log.add(WAIVER, date(2022, 10, 17), LAKERS, SMITH)

    [spell] = spells(log.moves, [], [])

    assert (spell.start_date, spell.end_date) == (date(2022, 10, 17), date(2022, 10, 17))
    assert spell.end_known_at == spell.known_at


def test_a_signing_logged_twice_and_a_new_deal_of_the_same_kind_change_nothing() -> None:
    log = Log()
    log.add(SIGNING, date(2026, 7, 1), LAKERS, SMITH, TWO_WAY)
    log.add(SIGNING, date(2026, 7, 1), LAKERS, SMITH, TWO_WAY)
    log.add(SIGNING, date(2026, 10, 19), LAKERS, JONES, STANDARD)
    # An extension: a standard contract after a standard contract.
    log.add(SIGNING, date(2027, 10, 18), LAKERS, JONES, STANDARD)

    found = spells(log.moves, [], [])

    assert [(spell.player_id, spell.start_date, spell.end_date) for spell in found] == [
        (SMITH, date(2026, 7, 1), None),
        (JONES, date(2026, 10, 19), None),
    ]


def test_a_change_of_contract_ends_the_spell_and_starts_another_with_the_same_joined_date() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 7, 10), LAKERS, SMITH, TWO_WAY)
    log.add(CONVERSION, date(2026, 1, 3), LAKERS, SMITH, STANDARD)

    two_way, standard = of(spells(log.moves, [], []), SMITH)

    changed = eastern(date(2026, 1, 4), 6)
    assert (two_way.contract_type, two_way.end_date, two_way.end_known_at) == (
        TWO_WAY,
        date(2026, 1, 2),
        changed,
    )
    assert (standard.contract_type, standard.start_date, standard.known_at) == (
        STANDARD,
        date(2026, 1, 3),
        changed,
    )
    assert standard.joined_date == two_way.joined_date == date(2025, 7, 10)
    # He is on the roster throughout, on one row or the other.
    assert roster([two_way, standard], LAKERS, changed - SECOND) == {SMITH}
    assert roster([two_way, standard], LAKERS, changed) == {SMITH}


def test_a_claimed_player_keeps_the_contract_he_was_waived_on() -> None:
    log = Log()
    log.add(SIGNING, date(2026, 7, 10), JAZZ, SMITH, STANDARD)
    log.add(WAIVER, date(2026, 10, 17), JAZZ, SMITH)
    log.add(CLAIM, date(2026, 10, 19), LAKERS, SMITH)
    # Claimed long after his last spell ended: nothing says what he is on.
    log.add(SIGNING, date(2025, 7, 10), JAZZ, JONES, STANDARD)
    log.add(WAIVER, date(2025, 10, 17), JAZZ, JONES)
    log.add(CLAIM, date(2026, 10, 19), LAKERS, JONES)

    found = spells(log.moves, [], [])

    assert of(found, SMITH)[-1].contract_type == STANDARD
    assert of(found, JONES)[-1].contract_type is None


def test_a_player_claimed_and_put_on_another_contract_in_one_day_has_one_spell() -> None:
    log = Log()
    log.add(CLAIM, date(2026, 10, 19), LAKERS, SMITH)
    log.add(CONVERSION, date(2026, 10, 19), LAKERS, SMITH, TWO_WAY)
    # Claimed and given ten days, which run from the day of the claim.
    log.add(CLAIM, date(2026, 10, 19), LAKERS, JONES)
    log.add(CONVERSION, date(2026, 10, 19), LAKERS, JONES, TEN_DAY)

    smith, jones = spells(log.moves, [], [])

    assert (smith.start_date, smith.contract_type, smith.end_date) == (date(2026, 10, 19), TWO_WAY, None)
    assert (jones.contract_type, jones.end_date, jones.end_known_from) == (
        TEN_DAY,
        date(2026, 10, 28),
        TEN_DAY_RULE,
    )


def test_a_move_of_a_kind_the_parser_doesnt_know_changes_nothing() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 7, 10), LAKERS, SMITH, STANDARD)
    log.add("Suspended", date(2025, 12, 1), LAKERS, SMITH)
    log.add("Suspended", date(2025, 12, 1), JAZZ, JONES)

    [spell] = spells(log.moves, [], [])

    assert (spell.player_id, spell.end_date) == (SMITH, None)


# The 10-day contract.


def test_a_ten_day_contract_ends_at_the_midnight_after_its_tenth_day() -> None:
    log = Log()
    log.add(SIGNING, date(2026, 2, 9), LAKERS, SMITH, TEN_DAY)

    [spell] = spells(log.moves, [], [])

    assert (spell.start_date, spell.end_date) == (date(2026, 2, 9), date(2026, 2, 18))
    assert (spell.end_known_at, spell.end_known_from) == (eastern(date(2026, 2, 19)), TEN_DAY_RULE)
    # On the tenth day he is on the roster, and after midnight he isn't.
    assert roster([spell], LAKERS, eastern(date(2026, 2, 18), 17)) == {SMITH}
    assert roster([spell], LAKERS, eastern(date(2026, 2, 19), 10)) == set()


def test_a_second_ten_day_contract_is_a_second_spell_with_the_same_joined_date() -> None:
    log = Log()
    log.add(SIGNING, date(2026, 2, 9), LAKERS, SMITH, TEN_DAY)
    log.add(SIGNING, date(2026, 2, 19), LAKERS, SMITH, TEN_DAY)
    log.add(SIGNING, date(2026, 3, 1), LAKERS, SMITH, STANDARD)

    first, second, rest = of(spells(log.moves, [], []), SMITH)

    assert (first.end_date, second.start_date, second.end_date) == (
        date(2026, 2, 18),
        date(2026, 2, 19),
        date(2026, 2, 28),
    )
    assert (rest.start_date, rest.contract_type, rest.end_date) == (date(2026, 3, 1), STANDARD, None)
    assert first.joined_date == second.joined_date == rest.joined_date == date(2026, 2, 9)
    # Each signing is known the morning after, so the roster lacks him for those six hours.
    assert roster([first, second, rest], LAKERS, eastern(date(2026, 2, 19), 3)) == set()
    assert roster([first, second, rest], LAKERS, eastern(date(2026, 2, 20), 6)) == {SMITH}


def test_a_second_ten_day_contract_known_before_the_first_runs_out_leaves_no_gap() -> None:
    log = Log()
    log.add(SIGNING, date(2026, 2, 9), LAKERS, SMITH, TEN_DAY)
    shown = eastern(date(2026, 2, 18), 16, 30)
    log.add(SIGNING, date(2026, 2, 18), LAKERS, SMITH, TEN_DAY, fetched_at=shown)

    first, second = of(spells(log.moves, [], []), SMITH)

    assert (first.end_date, first.end_known_at, first.end_known_from) == (date(2026, 2, 17), shown, LOG)
    assert (second.start_date, second.end_date) == (date(2026, 2, 18), date(2026, 2, 27))
    assert second.end_known_at == eastern(date(2026, 2, 28))
    assert roster([first, second], LAKERS, shown) == {SMITH}


def test_a_list_that_shows_a_player_after_his_ten_days_starts_another_spell() -> None:
    log = Log()
    log.add(SIGNING, date(2026, 2, 9), LAKERS, SMITH, TEN_DAY)
    game = box_score(LAKERS, date(2026, 2, 20), SMITH)

    first, second = of(spells(log.moves, [game], []), SMITH)

    assert first.end_known_from == TEN_DAY_RULE
    assert (second.start_date, second.known_at, second.known_from, second.contract_type) == (
        date(2026, 2, 20),
        eastern(date(2026, 2, 20), 18, 40),
        BOX_SCORE,
        None,
    )


def test_a_ten_day_contract_still_running_is_written_with_the_end_it_will_have() -> None:
    log = Log()
    shown = eastern(date(2026, 11, 27), 16, 30)
    log.add(SIGNING, date(2026, 11, 27), GRIZZLIES, SMITH, TEN_DAY, fetched_at=shown)
    # The newest record of anything is from the day after the signing.
    game = box_score(GRIZZLIES, date(2026, 11, 28), SMITH, season=2026)

    [spell] = spells(log.moves, [game], [])

    assert (spell.end_date, spell.end_known_at) == (date(2026, 12, 6), eastern(date(2026, 12, 7)))


# The box score lists.


def test_a_list_shows_an_arrival_twenty_minutes_before_the_tip_and_the_log_then_names_the_contract() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 11, 22), LAKERS, SMITH, TWO_WAY)
    game = box_score(LAKERS, date(2025, 11, 22), SMITH, JONES)

    listed, signed = of(spells(log.moves, [game], []), SMITH)

    posted, logged = eastern(date(2025, 11, 22), 18, 40), eastern(date(2025, 11, 23), 6)
    assert (listed.known_at, listed.known_from, listed.contract_type) == (posted, BOX_SCORE, None)
    assert (listed.end_date, listed.end_known_at, listed.end_known_from) == (date(2025, 11, 22), logged, LOG)
    assert (signed.start_date, signed.known_at, signed.contract_type) == (date(2025, 11, 23), logged, TWO_WAY)
    assert signed.joined_date == date(2025, 11, 22)
    # The afternoon run of that day doesn't have him, and the pre-tip run does.
    assert roster([listed, signed], LAKERS, eastern(date(2025, 11, 22), 17)) == set()
    assert roster([listed, signed], LAKERS, eastern(date(2025, 11, 22), 18, 45)) == {SMITH}


def test_a_list_without_a_player_ends_his_spell_and_the_waiver_logged_later_adds_nothing() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 7, 10), LAKERS, SMITH, STANDARD)
    log.add(WAIVER, date(2025, 12, 9), LAKERS, SMITH)
    before = box_score(LAKERS, date(2025, 12, 7), SMITH, JONES)
    after = box_score(LAKERS, date(2025, 12, 9), JONES)

    [spell] = of(spells(log.moves, [before, after], []), SMITH)

    assert (spell.end_date, spell.end_known_at, spell.end_known_from) == (
        date(2025, 12, 8),
        eastern(date(2025, 12, 9), 18, 40),
        BOX_SCORE,
    )


def test_a_list_that_shows_a_player_on_another_team_ends_his_spell_with_the_first() -> None:
    first = box_score(JAZZ, date(2026, 2, 3), SMITH)
    then = box_score(LAKERS, date(2026, 2, 6), SMITH, tip_hour=22)

    jazz, lakers = of(spells([], [first, then], []), SMITH)

    moved = eastern(date(2026, 2, 6), 21, 40)
    assert (jazz.end_date, jazz.end_known_at, jazz.end_known_from) == (date(2026, 2, 5), moved, BOX_SCORE)
    assert (lakers.start_date, lakers.known_at) == (date(2026, 2, 6), moved)


def test_a_game_with_no_tip_time_makes_its_list_known_at_the_end_of_its_day() -> None:
    assert rosters.list_known_at(date(2026, 2, 6), None) == eastern(date(2026, 2, 7))


# The roster pulls.


def test_a_roster_pull_shows_an_arrival_and_a_leaving_when_it_is_fetched() -> None:
    monday, tuesday = eastern(date(2026, 12, 7), 6, 4), eastern(date(2026, 12, 8), 6, 3)
    pulls = [pull(LAKERS, monday, SMITH), pull(LAKERS, tuesday, JONES)]

    found = spells([], pulls, [])

    [smith], [jones] = of(found, SMITH), of(found, JONES)
    assert (smith.known_at, smith.known_from, smith.start_date) == (monday, ROSTER_PULL, date(2026, 12, 7))
    assert (smith.end_known_at, smith.end_known_from, smith.end_date) == (
        tuesday,
        ROSTER_PULL,
        date(2026, 12, 7),
    )
    assert (jones.known_at, jones.end_known_at) == (tuesday, None)


# The injury reports.


def test_an_injury_report_that_names_a_player_under_a_new_team_shows_the_move_before_the_log_does() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 7, 10), JAZZ, SMITH, STANDARD)
    log.add(TRADE, date(2026, 2, 5), LAKERS, SMITH, sent_by=JAZZ)
    reported = eastern(date(2026, 2, 5), 17, 30)

    jazz, named, traded = of(spells(log.moves, [], [Named(LAKERS, SMITH, reported)]), SMITH)

    assert (jazz.end_known_at, jazz.end_known_from) == (reported, INJURY_REPORT)
    assert (named.team_id, named.known_at, named.known_from, named.contract_type) == (
        LAKERS,
        reported,
        INJURY_REPORT,
        None,
    )
    # The log then gives the contract he brought with him.
    assert (traded.contract_type, traded.joined_date) == (STANDARD, date(2026, 2, 5))


def test_an_injury_report_never_puts_a_player_back_on_the_team_of_his_last_spell() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 7, 10), JAZZ, SMITH, STANDARD)
    log.add(TRADE, date(2026, 2, 5), LAKERS, SMITH, sent_by=JAZZ)
    log.add(SIGNING, date(2025, 7, 10), JAZZ, JONES, STANDARD)
    log.add(WAIVER, date(2026, 2, 5), JAZZ, JONES)
    # Reports of the next afternoon still print both under Utah.
    stale = eastern(date(2026, 2, 6), 13, 30)

    found = spells(log.moves, [], [Named(JAZZ, SMITH, stale), Named(JAZZ, JONES, stale)])

    assert [spell.team_id for spell in of(found, SMITH)] == [JAZZ, LAKERS]
    assert roster(found, JAZZ, stale) == set()
    assert roster(found, LAKERS, stale) == {SMITH}


def test_a_late_report_is_passed_over_after_the_contract_is_known_too() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 7, 10), JAZZ, SMITH, STANDARD)
    log.add(TRADE, date(2026, 2, 5), LAKERS, SMITH, sent_by=JAZZ)
    # He is on his new team's list that night, and the log names his contract the next morning. That ends
    # one spell with the Lakers and starts another.
    game = box_score(LAKERS, date(2026, 2, 5), SMITH)
    for stale in (eastern(date(2026, 2, 6), 13, 30), eastern(date(2026, 3, 20), 13, 30)):
        found = spells(log.moves, [game], [Named(JAZZ, SMITH, stale)])

        assert [(spell.team_id, spell.contract_type) for spell in of(found, SMITH)] == [
            (JAZZ, STANDARD),
            (LAKERS, None),
            (LAKERS, STANDARD),
        ]
        assert roster(found, LAKERS, stale) == {SMITH}


def test_a_late_report_is_passed_over_for_every_team_a_player_left_in_the_week_before() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 7, 10), JAZZ, SMITH, STANDARD)
    log.add(TRADE, date(2026, 2, 5), GRIZZLIES, SMITH, sent_by=JAZZ)
    log.add(TRADE, date(2026, 2, 5), LAKERS, SMITH, sent_by=GRIZZLIES)
    stale = eastern(date(2026, 2, 6), 13, 30)

    for team in (JAZZ, GRIZZLIES):
        found = spells(log.moves, [], [Named(team, SMITH, stale)])
        assert roster(found, LAKERS, stale) == {SMITH} and roster(found, team, stale) == set()

    # Weeks on, Utah is a team he can have gone back to, and Memphis is still the one he last left.
    later = eastern(date(2026, 3, 20), 13, 30)
    assert roster(spells(log.moves, [], [Named(JAZZ, SMITH, later)]), JAZZ, later) == {SMITH}
    assert roster(spells(log.moves, [], [Named(GRIZZLIES, SMITH, later)]), LAKERS, later) == {SMITH}


def test_an_injury_report_never_ends_a_spell() -> None:
    log = Log()
    log.add(SIGNING, date(2025, 7, 10), LAKERS, SMITH, STANDARD)
    log.add(SIGNING, date(2025, 7, 10), LAKERS, JONES, STANDARD)

    found = spells(log.moves, [], [Named(LAKERS, SMITH, eastern(date(2025, 12, 1), 17))])

    assert all(spell.end_known_at is None for spell in found)


# The offseason.


def test_a_player_missing_from_the_first_list_of_a_season_left_when_contracts_ended_in_june() -> None:
    log = Log()
    log.add(SIGNING, date(2024, 7, 10), LAKERS, SMITH, STANDARD)
    log.add(SIGNING, date(2023, 7, 10), LAKERS, JONES, STANDARD)
    last = box_score(LAKERS, date(2025, 4, 13), SMITH, JONES, season=2024)
    opener = box_score(LAKERS, date(2025, 10, 21), JONES, season=2025)

    found = spells(log.moves, [last, opener], [])

    [smith] = of(found, SMITH)
    assert (smith.end_date, smith.end_known_at, smith.end_known_from) == (
        date(2025, 6, 30),
        eastern(date(2025, 7, 1)),
        OFFSEASON_RULE,
    )
    # The morning run of opening night has the roster without him.
    assert roster(found, LAKERS, eastern(date(2025, 10, 21), 10)) == {JONES}


def test_the_offseason_rule_leaves_a_player_a_record_showed_on_the_team_after_june() -> None:
    log = Log()
    log.add(SIGNING, date(2024, 7, 10), LAKERS, SMITH, STANDARD)
    # He re-signed in July, and was let go in October without the log saying so.
    log.add(SIGNING, date(2025, 7, 6), LAKERS, SMITH, STANDARD)
    opener = box_score(LAKERS, date(2025, 10, 21), JONES, season=2025)

    [smith] = of(spells(log.moves, [opener], []), SMITH)

    assert (smith.end_date, smith.end_known_at, smith.end_known_from) == (
        date(2025, 10, 20),
        eastern(date(2025, 10, 21), 18, 40),
        BOX_SCORE,
    )


def test_the_offseason_rule_is_for_a_teams_first_list_of_a_season_only() -> None:
    log = Log()
    log.add(SIGNING, date(2024, 7, 10), LAKERS, SMITH, STANDARD)
    opener = box_score(LAKERS, date(2025, 10, 21), SMITH, JONES, season=2025)
    second = box_score(LAKERS, date(2025, 10, 23), JONES, season=2025)

    [smith] = of(spells(log.moves, [opener, second], []), SMITH)

    assert (smith.end_known_at, smith.end_known_from) == (eastern(date(2025, 10, 23), 18, 40), BOX_SCORE)


# What could be known.


def season_of_records() -> tuple[list[LoggedMove], list[TeamList], list[Named]]:
    """A stretch of a season with every kind of record in it."""
    log = Log()
    log.add(SIGNING, date(2025, 7, 10), LAKERS, SMITH, STANDARD)
    log.add(SIGNING, date(2025, 7, 12), LAKERS, JONES, TWO_WAY)
    log.add(SIGNING, date(2025, 7, 15), JAZZ, BROWN, STANDARD)
    log.add(SIGNING, date(2025, 11, 22), LAKERS, GREEN, TEN_DAY)
    log.add(CONVERSION, date(2025, 11, 25), LAKERS, JONES, STANDARD)
    log.add(TRADE, date(2025, 11, 28), LAKERS, BROWN, sent_by=JAZZ)
    log.add(WAIVER, date(2025, 11, 28), LAKERS, SMITH)
    log.add(SIGNING, date(2025, 12, 2), LAKERS, GREEN, TEN_DAY)
    log.add(SIGNING, date(2025, 12, 5), JAZZ, SMITH, STANDARD, fetched_at=eastern(date(2025, 12, 5), 16, 30))
    lists = [
        box_score(LAKERS, date(2025, 11, 20), SMITH, JONES),
        box_score(LAKERS, date(2025, 11, 22), SMITH, JONES, GREEN),
        box_score(JAZZ, date(2025, 11, 22), BROWN),
        box_score(LAKERS, date(2025, 11, 28), JONES, GREEN, BROWN),
        box_score(JAZZ, date(2025, 11, 29)),
        pull(LAKERS, eastern(date(2025, 12, 1), 6, 5), JONES, GREEN, BROWN),
        box_score(LAKERS, date(2025, 12, 3), JONES, GREEN, BROWN),
        box_score(JAZZ, date(2025, 12, 5), SMITH),
    ]
    named = [
        Named(LAKERS, BROWN, eastern(date(2025, 11, 28), 13, 30)),
        Named(LAKERS, GREEN, eastern(date(2025, 12, 2), 17, 30)),
    ]
    return log.moves, lists, named


@pytest.mark.parametrize(
    "cutoff",
    [
        eastern(date(2025, 11, 22), 10),
        eastern(date(2025, 11, 22), 18, 45),
        eastern(date(2025, 11, 23), 10),
        eastern(date(2025, 11, 26), 10),
        eastern(date(2025, 11, 28), 14),
        eastern(date(2025, 11, 28), 18, 45),
        eastern(date(2025, 11, 29), 10),
        eastern(date(2025, 12, 2), 10),
        eastern(date(2025, 12, 2), 18),
        eastern(date(2025, 12, 5), 17),
        eastern(date(2025, 12, 13), 10),
    ],
)
def test_what_the_table_says_of_a_cutoff_is_what_the_records_known_by_then_give(cutoff: datetime) -> None:
    moves, lists, named = season_of_records()
    whole = spells(moves, lists, named)

    known_then = spells(
        [move for move in moves if move.known_at <= cutoff],
        [team for team in lists if team.known_at <= cutoff],
        [one for one in named if one.known_at <= cutoff],
    )

    def as_known(found: list[Spell]) -> set[tuple[object, ...]]:
        # What a run at the cutoff may read of a spell: everything but its end.
        return {
            (spell.player_id, spell.team_id, spell.start_date, spell.joined_date, spell.contract_type)
            for spell in found
            if spell.on_roster_at(cutoff)
        }

    assert as_known(whole) == as_known(known_then)
    assert as_known(whole)


def test_the_order_the_records_are_read_in_changes_nothing() -> None:
    moves, lists, named = season_of_records()
    # Two lists of one team known at one moment, which only a fault in the schedule could give.
    lists += [box_score(KNICKS, date(2025, 12, 6), SMITH), box_score(KNICKS, date(2025, 12, 6), JONES)]

    forwards = spells(moves, lists, named)
    backwards = spells(moves[::-1], lists[::-1], named[::-1])

    assert forwards == backwards


def test_the_stretch_of_a_season_gives_each_team_its_roster_at_each_run() -> None:
    found = spells(*season_of_records())

    # The morning of the trade and the waiver, which the log dates that day and shows the next morning.
    assert roster(found, LAKERS, eastern(date(2025, 11, 28), 10)) == {SMITH, JONES, GREEN}
    # The injury report of 1:30 PM names Brown under the Lakers.
    assert roster(found, LAKERS, eastern(date(2025, 11, 28), 17)) == {SMITH, JONES, GREEN, BROWN}
    assert roster(found, JAZZ, eastern(date(2025, 11, 28), 17)) == set()
    # The night's list drops Smith.
    assert roster(found, LAKERS, eastern(date(2025, 11, 28), 18, 45)) == {JONES, GREEN, BROWN}
    # Green's ten days are up at midnight on 2 December. The report of that evening names him under
    # the Lakers, and a report can't put a player back, so he returns when the log shows his second
    # signing the next morning.
    assert roster(found, LAKERS, eastern(date(2025, 12, 2), 18)) == {JONES, BROWN}
    assert roster(found, LAKERS, eastern(date(2025, 12, 3), 18, 45)) == {JONES, GREEN, BROWN}
    # Utah's signing of Smith shows in the afternoon pull of the log.
    assert roster(found, JAZZ, eastern(date(2025, 12, 5), 17)) == {SMITH}
    assert len({spell.key for spell in found}) == len(found)


# The table.

LAKERS_CELTICS = SavedGame("0022500301", 2025, date(2025, 12, 1), CELTICS, LAKERS, 0, 101, 99)
SPURS_KNICKS = SavedGame("0022500320", 2025, date(2025, 12, 4), SPURS, KNICKS, 30, 101, 99)
STORED = (
    "SELECT player_id, team_id, start_date, end_date, joined_date, contract_type, known_at, known_from, "
    "end_known_at, end_known_from FROM ref.rosters ORDER BY known_at, player_id, team_id"
)


def add_move(paths: Paths, move: LoggedMove, withdrawn_at: datetime | None = None) -> None:
    with visit(paths) as db:
        db.execute(
            "INSERT INTO ref.transactions VALUES (?, ?, ?, ?, ?, ?, ?, 'A sentence.', ?, true, ?, "
            "'nba_transactions', 1, 1, ?)",
            [
                move.log_group,
                move.team_id,
                move.player_id,
                move.move_date,
                move.kind,
                move.from_team_id,
                move.contract_type,
                move.known_at,
                withdrawn_at,
                NOW,
            ],
        )


def add_to_list(paths: Paths, game: SavedGame, team_id: int, player_id: int, seconds: int | None) -> None:
    with visit(paths) as db:
        db.execute(
            "INSERT INTO core.player_games (game_id, player_id, team_id, is_starter, status, seconds, "
            "source, source_file_id, parser_version, loaded_at) "
            "VALUES (?, ?, ?, false, ?, ?, 'nba_stats', 0, 1, ?)",
            [game.game_id, player_id, team_id, "played" if seconds else "inactive", seconds, NOW],
        )


def add_pull(paths: Paths, team_id: int, at: datetime, *players: int) -> None:
    with visit(paths) as db:
        for player_id in players:
            db.execute(
                "INSERT INTO ref.roster_pulls VALUES (?, ?, ?, 'nba_stats', 1, 1, ?)",
                [team_id, at, player_id, NOW],
            )


def add_report_row(paths: Paths, game: SavedGame, team_id: int, player_id: int, at: datetime) -> None:
    with visit(paths) as db:
        db.execute(
            "INSERT INTO pregame.injury_reports (report_at, game_id, team_id, player_id, player_name_raw, "
            "status, source, source_file_id, parser_version, loaded_at) "
            "VALUES (?, ?, ?, ?, ?, 'out', 'nba_injury', 0, 1, ?)",
            [at, game.game_id, team_id, player_id, f"Player, {player_id}", NOW],
        )


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return database(tmp_path)


def test_the_builder_reads_the_four_records_from_the_tables_and_writes_the_spells(paths: Paths) -> None:
    log = Log()
    add_move(paths, log.add(SIGNING, date(2025, 7, 10), LAKERS, SMITH, STANDARD))
    add_move(paths, log.add(SIGNING, date(2025, 7, 12), LAKERS, JONES, TWO_WAY))
    # A move the log took back: the builder passes over it.
    add_move(paths, log.add(WAIVER, date(2025, 11, 2), LAKERS, JONES), withdrawn_at=NOW)
    tip_at = eastern(date(2025, 12, 1), 19, 30)
    schedule_game(paths, LAKERS_CELTICS, tip_at=tip_at)
    add_to_list(paths, LAKERS_CELTICS, LAKERS, SMITH, 1800)
    add_to_list(paths, LAKERS_CELTICS, LAKERS, GREEN, None)
    schedule_game(paths, SPURS_KNICKS, tip_at=eastern(date(2025, 12, 4), 19))
    fetched = eastern(date(2025, 12, 2), 6, 4)
    add_pull(paths, LAKERS, fetched, SMITH, GREEN)
    reported = eastern(date(2025, 12, 3), 17, 30)
    for hour in (17, 18):
        add_report_row(paths, SPURS_KNICKS, KNICKS, BROWN, eastern(date(2025, 12, 3), hour, 30))

    built = rosters.build(paths, NOW)

    posted = tip_at - timedelta(minutes=20)
    july_10, july_12, december_1, december_3 = (
        date(2025, 7, 10),
        date(2025, 7, 12),
        date(2025, 12, 1),
        date(2025, 12, 3),
    )
    assert rows(paths, STORED) == [
        (SMITH, LAKERS, july_10, None, july_10, STANDARD, eastern(date(2025, 7, 11), 6), LOG, None, None),
        (
            JONES,
            LAKERS,
            july_12,
            date(2025, 11, 30),
            july_12,
            TWO_WAY,
            eastern(date(2025, 7, 13), 6),
            LOG,
            posted,
            BOX_SCORE,
        ),
        (GREEN, LAKERS, december_1, None, december_1, None, posted, BOX_SCORE, None, None),
        (BROWN, KNICKS, december_3, None, december_3, None, reported, INJURY_REPORT, None, None),
    ]
    assert (built.spells, built.current, built.written, built.removed) == (4, 3, 4, 0)
    assert (built.moves, built.box_score_lists, built.roster_pulls, built.report_names) == (2, 1, 1, 1)
    assert built.started_by == {LOG: 2, BOX_SCORE: 1, INJURY_REPORT: 1}
    assert built.ended_by == {BOX_SCORE: 1}
    assert built.by_contract == {STANDARD: 1, TWO_WAY: 1, None: 2}


def test_a_second_run_writes_only_the_spells_that_changed(paths: Paths) -> None:
    log = Log()
    add_move(paths, log.add(SIGNING, date(2025, 7, 10), LAKERS, SMITH, STANDARD))
    add_move(paths, log.add(SIGNING, date(2025, 7, 12), LAKERS, JONES, TWO_WAY))
    rosters.build(paths, NOW)
    later = NOW + timedelta(days=1)

    assert rosters.build(paths, later).written == 0

    add_move(paths, log.add(WAIVER, date(2025, 12, 9), LAKERS, JONES))
    built = rosters.build(paths, later)

    assert (built.written, built.removed) == (1, 0)
    assert rows(paths, "SELECT player_id, end_date, loaded_at FROM ref.rosters ORDER BY player_id") == [
        (SMITH, None, NOW),
        (JONES, date(2025, 12, 8), later),
    ]

    # A record that changes the past takes a spell away.
    with visit(paths) as db:
        db.execute("DELETE FROM ref.transactions WHERE player_id = ?", [SMITH])
    assert rosters.build(paths, later).removed == 1
    assert rows(paths, "SELECT player_id FROM ref.rosters") == [(JONES,)]


def test_the_check_sets_each_list_against_the_roster_known_that_morning(paths: Paths) -> None:
    log = Log()
    add_move(paths, log.add(SIGNING, date(2025, 7, 10), LAKERS, SMITH, STANDARD))
    add_move(paths, log.add(SIGNING, date(2025, 7, 12), LAKERS, JONES, TWO_WAY))
    # Signed on the day of the game, so the log shows it the next morning.
    add_move(paths, log.add(SIGNING, date(2025, 12, 1), LAKERS, GREEN, STANDARD))
    add_move(paths, log.add(SIGNING, date(2025, 7, 12), CELTICS, BROWN, STANDARD))
    schedule_game(paths, LAKERS_CELTICS, tip_at=eastern(date(2025, 12, 1), 19, 30))
    add_to_list(paths, LAKERS_CELTICS, LAKERS, SMITH, 1800)
    add_to_list(paths, LAKERS_CELTICS, LAKERS, GREEN, 700)
    add_to_list(paths, LAKERS_CELTICS, CELTICS, BROWN, 1800)

    [check] = rosters.build(paths, NOW).check

    # The Lakers' morning roster lacked Green, who played 11 minutes, and had Jones, who was gone.
    assert check == rosters.MorningCheck(
        season=2025,
        team_games=2,
        lacking=1,
        lacking_a_regular=1,
        with_extra=1,
        players_lacking=1,
        players_extra=1,
    )


def test_the_check_says_why_the_roster_lacked_each_player_who_then_played(paths: Paths) -> None:
    log = Log()
    add_move(paths, log.add(SIGNING, date(2025, 7, 10), LAKERS, SMITH, STANDARD))
    # Signed on the day of the game, so the log shows it the next morning.
    add_move(paths, log.add(SIGNING, date(2025, 12, 1), LAKERS, GREEN, STANDARD))
    # Waived in November, and back in the box score with no signing in the log.
    add_move(paths, log.add(SIGNING, date(2025, 7, 12), LAKERS, JONES, TWO_WAY))
    add_move(paths, log.add(WAIVER, date(2025, 11, 2), LAKERS, JONES))
    schedule_game(paths, LAKERS_CELTICS, tip_at=eastern(date(2025, 12, 1), 19, 30))
    add_to_list(paths, LAKERS_CELTICS, LAKERS, SMITH, 1800)
    add_to_list(paths, LAKERS_CELTICS, LAKERS, GREEN, 700)
    add_to_list(paths, LAKERS_CELTICS, LAKERS, JONES, 600)
    # In no record before the game's own list. One who played under 10 minutes isn't counted.
    add_to_list(paths, LAKERS_CELTICS, CELTICS, BROWN, 1800)
    add_to_list(paths, LAKERS_CELTICS, CELTICS, WHITE, 599)

    lacked = rosters.build(paths, NOW).lacked

    game = (2025, LAKERS_CELTICS.game_id, date(2025, 12, 1))
    assert lacked == [
        Lacked(*game, CELTICS, BROWN, "BOS", None, NO_RECORD),
        Lacked(*game, LAKERS, JONES, "LAL", None, TAKEN_OFF, LOG, date(2025, 11, 3)),
        Lacked(*game, LAKERS, GREEN, "LAL", None, JOINED_THAT_DAY),
    ]


def spell_of(known: date, ended: date | None = None, by: str | None = None) -> Spell:
    """A Lakers spell known from one morning, and ended on another."""
    end_known_at = eastern(ended, 6) if ended else None
    return Spell(SMITH, LAKERS, known, ended, known, STANDARD, eastern(known, 6), LOG, end_known_at, by)


def test_why_a_roster_lacked_a_player_is_the_first_reason_that_holds() -> None:
    game_day = date(2025, 12, 1)
    morning = eastern(game_day, 10)
    gone = spell_of(date(2025, 7, 10), date(2025, 11, 3), TEN_DAY_RULE)

    # The log dates his arrival that day, whatever went before.
    assert why_lacked(game_day, morning, [gone], [game_day]) == (JOINED_THAT_DAY, None, None)
    # The log dates it in the three days after the game, and not on the fourth.
    assert why_lacked(game_day, morning, [], [date(2025, 12, 4)]) == (LOGGED_LATER, None, None)
    assert why_lacked(game_day, morning, [], [date(2025, 12, 5)]) == (NO_RECORD, None, None)
    # The roster had him and took him off: the spell whose end was known last says by what.
    earlier = spell_of(date(2024, 7, 10), date(2025, 7, 1), OFFSEASON_RULE)
    assert why_lacked(game_day, morning, [earlier, gone], [date(2025, 7, 9)]) == (
        TAKEN_OFF,
        TEN_DAY_RULE,
        date(2025, 11, 3),
    )
    # A spell that ended after that morning didn't take him off the morning's roster.
    later = spell_of(date(2025, 12, 1), date(2025, 12, 20), LOG)
    assert why_lacked(game_day, morning, [later], []) == (NO_RECORD, None, None)


def test_midnight_is_the_start_of_an_eastern_day() -> None:
    assert midnight(date(2025, 7, 1)).isoformat() == "2025-07-01T00:00:00-04:00"
