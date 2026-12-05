"""The transaction log parser: what one copy of the NBA's transaction log says.

The log is one file, the one behind nba.com's transactions page. It lists every move since July 2015,
newest first. A row gives the kind of move, the day with no time of day, the team, the player and a
sentence. The copy of 5 December 2026 holds 10,160 rows of five kinds:

- **Signing** (4,678): "Utah Jazz signed guard Cam Thomas to a Rest-of-Season Contract." The verb is
  signed or re-signed, and the sentence ends with one of eight names for the contract.
- **Waive** (3,453): "Utah Jazz waived center Tony Bradley."
- **Trade** (1,817): "New Orleans Pelicans received guard Jalen Green from Phoenix Suns." There is a
  row for each player a team received, under that team, with the sending team's ID beside it. The 522
  rows for picks and cash say "received draft consideration" and name no player.
- **ContractConverted** (139): "Phoenix Suns converted the contract of forward Drew Timme to a Two-Way
  Contract."
- **AwardOnWaivers** (73): "Phoenix Suns claimed forward Drew Timme off waivers."

Every row has a label such as ``Signing 1158839`` or ``Trade 2026019``. A label, a team and a player
name one row, and no two rows of the copy share all three. The rows of one trade share its label. The
number in a label runs in the order the moves were made: a player signed and waived on one day has
the lower number on his signing, and one traded twice in a day has the lower number on the first trade.

Nothing here opens a file or the database.
"""

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from swish.parsers.errors import ParserError

PARSER = "transactions"

SOURCE = "nba_transactions"
ENDPOINT = "player_movement"
FILES = ((SOURCE, ENDPOINT),)

# The kinds of move, as ref.codes has them under transaction_kind, by the log's word for each.
SIGNING, WAIVER, TRADE, CLAIM, CONVERSION = "signing", "waiver", "trade", "claim", "conversion"
KINDS = {
    "Signing": SIGNING,
    "Waive": WAIVER,
    "Trade": TRADE,
    "AwardOnWaivers": CLAIM,
    "ContractConverted": CONVERSION,
}

# The kinds of contract, as ref.codes has them under contract_type, by the words a sentence ends with.
STANDARD, TWO_WAY, TEN_DAY = "standard", "two_way", "ten_day"
CONTRACTS = {
    "Contract": STANDARD,
    "NBA Contract": STANDARD,
    "Rest-of-Season Contract": STANDARD,
    "Rookie Scale Contract": STANDARD,
    "Rookie Scale Extension": STANDARD,
    "Veteran Extension": STANDARD,
    # The players signed for the 2020 restart in place of those who stayed home.
    "Substitute Player Contract": STANDARD,
    "Two-Way Contract": TWO_WAY,
    "10-Day Contract": TEN_DAY,
}

_NEEDED = (
    "Transaction_Type", "TRANSACTION_DATE", "TRANSACTION_DESCRIPTION", "TEAM_ID", "PLAYER_ID",
    "Additional_Sort", "GroupSort",
)  # fmt: skip
_GROUP = re.compile(r"[A-Za-z]+ (\d+)")
_CONTRACT = re.compile(r" to an? (.+?)\.*$")


@dataclass(frozen=True)
class Move:
    """One player's row of the log."""

    # The log's label for the move, such as Signing 1158839. With the team and the player it names
    # the row.
    log_group: str
    # The team that signed, waived, claimed or received the player, or changed his contract.
    team_id: int
    player_id: int
    move_date: date
    # One of the kinds above, or the log's own word for a kind this parser doesn't know.
    kind: str
    # The team that sent him, on a trade.
    from_team_id: int | None
    # On a signing or a conversion. None where the sentence ends in words this parser doesn't know.
    contract_type: str | None
    description: str

    @property
    def key(self) -> tuple[str, int, int]:
        return (self.log_group, self.team_id, self.player_id)

    @property
    def order(self) -> tuple[int, int]:
        """Sorts the moves of one day in the order they were made. Trades are numbered apart from the
        rest, and come first: a player can be traded and then waived in a day, never the other way."""
        return (0 if self.kind == TRADE else 1, group_number(self.log_group))


@dataclass(frozen=True)
class Log:
    """What one copy of the log holds."""

    moves: list[Move]
    # Rows that name no player: the picks and cash of a trade.
    without_player: int = 0
    # Rows of a kind this parser doesn't know, by the log's word for it.
    unknown_kinds: Counter[str] = field(default_factory=Counter)
    # Signings and conversions whose contract this parser doesn't know, by the words.
    unknown_contracts: Counter[str] = field(default_factory=Counter)


def group_number(log_group: str) -> int:
    """The number in a label such as Signing 1158839."""
    found = _GROUP.fullmatch(log_group)
    if found is None:
        raise ParserError(f"The transaction log has a row labeled {log_group!r}, which has no number.")
    return int(found.group(1))


def _whole(value: Any, what: str) -> int:
    """A whole number the log writes as a decimal, such as 1610612740.0."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value != int(value) or value < 0:
        raise ParserError(f"The transaction log has a row with {value!r} as its {what}.")
    return int(value)


def _day(value: Any) -> date:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        raise ParserError(f"The transaction log has a row with {value!r} as its day.") from None


def contract_named(description: str) -> str | None:
    """The words a sentence gives a contract, such as Two-Way Contract. None when it names none."""
    found = _CONTRACT.search(description)
    return found.group(1) if found else None


def read_log(content: bytes) -> Log:
    """Every player's move in one copy of the log, newest first as the log has them."""
    try:
        rows = json.loads(content)["NBA_Player_Movement"]["rows"]
    except (ValueError, KeyError, TypeError) as error:
        raise ParserError(f"The file has no list of transactions: {type(error).__name__}: {error}") from error
    if not isinstance(rows, list) or not rows:
        raise ParserError("The file has no list of transactions.")

    moves: dict[tuple[str, int, int], Move] = {}
    without_player = 0
    unknown_kinds: Counter[str] = Counter()
    unknown_contracts: Counter[str] = Counter()
    for row in rows:
        if not isinstance(row, dict) or any(name not in row for name in _NEEDED):
            raise ParserError(f"The transaction log has a row without one of {', '.join(_NEEDED)}.")
        player_id = _whole(row["PLAYER_ID"], "player")
        if not player_id:
            without_player += 1
            continue
        written = str(row["Transaction_Type"])
        kind = KINDS.get(written, written)
        description = str(row["TRANSACTION_DESCRIPTION"]).strip()
        log_group = str(row["GroupSort"]).strip()
        group_number(log_group)
        team_id = _whole(row["TEAM_ID"], "team")
        if not team_id:
            raise ParserError(f"The transaction log has a row with no team: {description}")
        contract = None
        if kind in (SIGNING, CONVERSION):
            named = contract_named(description)
            contract = CONTRACTS.get(named or "")
            if contract is None:
                unknown_contracts[named or description] += 1
        if kind not in KINDS.values():
            unknown_kinds[written] += 1
        move = Move(
            log_group=log_group,
            team_id=team_id,
            player_id=player_id,
            move_date=_day(row["TRANSACTION_DATE"]),
            kind=kind,
            from_team_id=(_whole(row["Additional_Sort"], "sending team") or None) if kind == TRADE else None,
            contract_type=contract,
            description=description,
        )
        if moves.setdefault(move.key, move) != move:
            raise ParserError(
                f"The transaction log has two rows labeled {log_group} for player {player_id} and team "
                f"{team_id} that say different things."
            )
    return Log(list(moves.values()), without_player, unknown_kinds, unknown_contracts)
