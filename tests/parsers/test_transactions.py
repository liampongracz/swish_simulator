"""The transaction log parser: what one copy of the NBA's log says, read from 33 rows of the real one."""

import json
from collections import Counter
from datetime import date
from typing import Any

import pytest

from swish.parsers.errors import ParserError
from swish.parsers.sources.transactions import (
    CLAIM,
    CONVERSION,
    SIGNING,
    STANDARD,
    TEN_DAY,
    TRADE,
    TWO_WAY,
    WAIVER,
    Move,
    contract_named,
    group_number,
    read_log,
)
from tests.parsers.helpers import changed, raw

LOG = "nba_transactions/player_movement_some_moves"
PELICANS, SUNS, GRIZZLIES, CAVALIERS = 1610612740, 1610612756, 1610612763, 1610612739
JALEN_GREEN, TAJ_GIBSON, DREW_TIMME, LAWSON_LOVERING = 1630224, 201959, 1631166, 1643133


def rows_of(whole: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = whole["NBA_Player_Movement"]["rows"]
    return rows


def by_group(moves: list[Move]) -> dict[str, list[Move]]:
    found: dict[str, list[Move]] = {}
    for move in moves:
        found.setdefault(move.log_group, []).append(move)
    return found


def test_a_copy_gives_each_players_move_and_leaves_out_the_picks() -> None:
    log = read_log(raw(LOG))

    assert (len(log.moves), log.without_player) == (31, 2)
    assert (log.unknown_kinds, log.unknown_contracts) == (Counter(), Counter())
    assert Counter(move.kind for move in log.moves) == {
        SIGNING: 16,
        WAIVER: 6,
        TRADE: 6,
        CONVERSION: 2,
        CLAIM: 1,
    }
    # Newest first, as the log has them.
    assert log.moves[0] == Move(
        log_group="Trade 2026019",
        team_id=PELICANS,
        player_id=JALEN_GREEN,
        move_date=date(2026, 12, 3),
        kind=TRADE,
        from_team_id=SUNS,
        contract_type=None,
        description="New Orleans Pelicans received guard Jalen Green from Phoenix Suns.",
    )


def test_a_signing_and_a_conversion_name_the_contract_and_no_other_move_does() -> None:
    moves = by_group(read_log(raw(LOG)).moves)

    contracts = {
        "Signing 1158904": STANDARD,  # a Rest-of-Season Contract
        "Signing 1158839": TEN_DAY,
        "Signing 1158582": TWO_WAY,
        "Signing 1155760": STANDARD,  # a Veteran Extension
        "Signing 1154655": STANDARD,  # a Contract
        "Signing 1153251": STANDARD,  # a Rookie Scale Contract
        "Signing 1031019": STANDARD,  # a Substitute Player Contract
        "ContractConverted 1155977": TWO_WAY,
        "ContractConverted 1025521": STANDARD,  # an NBA Contract
        "Waive 1158906": None,
        "AwardedOnWaivers 1155740": None,
    }
    assert {group: moves[group][0].contract_type for group in contracts} == contracts
    assert all(move.from_team_id is None for move in read_log(raw(LOG)).moves if move.kind != TRADE)


def test_the_rows_of_one_trade_share_its_label_and_each_has_the_team_that_sent_the_player() -> None:
    trade = by_group(read_log(raw(LOG)).moves)["Trade 2026014"]

    assert sorted((move.team_id, move.from_team_id) for move in trade) == [
        (PELICANS, GRIZZLIES),
        (PELICANS, GRIZZLIES),
        (GRIZZLIES, PELICANS),
        (GRIZZLIES, PELICANS),
    ]
    assert len({move.key for move in trade}) == 4


def test_the_moves_of_one_day_sort_in_the_order_they_were_made() -> None:
    moves = read_log(raw(LOG)).moves

    def of_day(player_id: int, day: date) -> list[str]:
        his = [move for move in moves if move.player_id == player_id and move.move_date == day]
        return [move.kind for move in sorted(his, key=lambda move: move.order)]

    # Traded to New Orleans and waived there: the log numbers trades apart, and they come first.
    assert of_day(TAJ_GIBSON, date(2026, 9, 8)) == [TRADE, WAIVER]
    # Claimed, then his contract changed.
    assert of_day(DREW_TIMME, date(2026, 10, 19)) == [CLAIM, CONVERSION]
    # Signed and waived by Cleveland on one day.
    assert of_day(1629712, date(2022, 10, 17)) == [SIGNING, WAIVER]


def test_the_words_for_a_contract_are_read_from_the_end_of_the_sentence() -> None:
    assert contract_named("Utah Jazz signed guard Cam Thomas to a Rest-of-Season Contract.") == (
        "Rest-of-Season Contract"
    )
    assert contract_named("Cleveland converted the contract of Tyler Cook to an NBA Contract.") == (
        "NBA Contract"
    )
    assert contract_named("New York Knicks waived guard Duane Washington Jr..") is None
    assert group_number("AwardedOnWaivers 1155740") == 1155740


def test_a_kind_or_a_contract_the_parser_doesnt_know_is_kept_and_counted() -> None:
    def alter(whole: Any) -> None:
        rows = rows_of(whole)
        rows[3]["TRANSACTION_DESCRIPTION"] = "Utah Jazz signed guard Cam Thomas to a Hardship Contract."
        rows[4]["Transaction_Type"] = "Suspension"

    log = read_log(changed(raw(LOG), alter))

    assert log.unknown_contracts == {"Hardship Contract": 1}
    assert log.unknown_kinds == {"Suspension": 1}
    assert [(move.kind, move.contract_type) for move in log.moves[2:4]] == [
        (SIGNING, None),
        ("Suspension", None),
    ]


def test_a_row_written_twice_is_read_once_and_two_rows_that_differ_fail_the_copy() -> None:
    def twice(whole: Any) -> None:
        rows_of(whole).append(dict(rows_of(whole)[0]))

    def differing(whole: Any) -> None:
        rows_of(whole).append(dict(rows_of(whole)[0]) | {"TRANSACTION_DATE": "2026-12-04T00:00:00"})

    assert len(read_log(changed(raw(LOG), twice)).moves) == 31
    with pytest.raises(ParserError, match="two rows labeled Trade 2026019"):
        read_log(changed(raw(LOG), differing))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"TRANSACTION_DATE": "soon"}, "'soon' as its day"),
        ({"TEAM_ID": 0.0}, "a row with no team"),
        ({"TEAM_ID": "the Jazz"}, "'the Jazz' as its team"),
        ({"PLAYER_ID": 1.5}, "1.5 as its player"),
        ({"GroupSort": "Signing"}, "labeled 'Signing', which has no number"),
    ],
)
def test_a_row_that_cant_be_read_fails_the_copy(change: dict[str, Any], message: str) -> None:
    def alter(whole: Any) -> None:
        rows_of(whole)[3].update(change)

    with pytest.raises(ParserError, match=message):
        read_log(changed(raw(LOG), alter))


def test_a_file_that_isnt_the_log_fails() -> None:
    def no_column(whole: Any) -> None:
        del rows_of(whole)[0]["GroupSort"]

    with pytest.raises(ParserError, match="no list of transactions"):
        read_log(b"<html>Access Denied</html>")
    with pytest.raises(ParserError, match="no list of transactions"):
        read_log(json.dumps({"NBA_Player_Movement": {"rows": []}}).encode())
    with pytest.raises(ParserError, match="a row without one of"):
        read_log(changed(raw(LOG), no_column))
