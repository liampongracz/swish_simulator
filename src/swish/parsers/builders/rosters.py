"""The rosters builder: who was on each team, and when each arrival and each leaving could be known.

``ref.rosters`` has a row for each spell a player had on a team under one kind of contract. A player is
on a team's roster at a cutoff when the spell's ``known_at`` is at or before it and its
``end_known_at`` is empty or after it. The decision note docs/decisions/2026-12-01-past-rosters.md says
why, and 2026-12-05-building-the-rosters.md gives the rules below with their reasons.

**The records.** Four things say who was on a team, and each has a time it could first be known:

- *The NBA's transaction log,* ``ref.transactions``. A signing, a trade or a waiver claim starts a
  spell, and a waiver ends one. A signing or a conversion also names the contract.
- *A box score's list,* ``core.player_games``: everyone the team had that night, whether or not he
  played. It is known 20 minutes before the tip, when the inactive players are posted.
- *A live roster pull,* ``ref.roster_pulls``, known when it was fetched.
- *An injury report* that names a player under a team, known at the time printed on it.

**How they are put together.** Every record is taken in the order it could be known, and the builder
keeps each player's spell as it stood at that moment. So a change is dated by its earliest record, and
what the table says of any moment is what could be known then:

- A record that shows a player on a team he has no spell with starts one, and ends the spell he had
  with another team.
- A list or a pull that doesn't show a player ends his spell with that team. An injury report names
  only the injured, so it never ends one. It also never puts a player back on the team he last left,
  or on one he left in the week before, since a report can lag a move.
- A 10-day contract ends when its ten days are up, at the midnight after the tenth day. That is known
  from the signing, so the row is written with its end. A record that shows him still there afterwards
  starts another spell.
- When a spell's contract becomes known, or changes, the spell ends and another starts the next day,
  with the same ``joined_date``. So nothing on a row but its end is ever learned after its
  ``known_at``. A traded player keeps the contract he had with the team that sent him, and a claimed
  one the contract he was waived on.

**The offseason.** A contract that runs out is in no log, and the archive has no preseason games. So a
player who isn't on his team's first list of a season, with nothing since June to say where he was, is
taken to have left when contracts end on June 30, known from midnight. Without this, the morning run
of a past opening night would project every free agent who had left in July.

It reads tables and never a file. Every spell is worked out again on each run, and only the rows that
changed are written.
"""

import heapq
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import astuple, dataclass, field
from datetime import date, datetime, time, timedelta

from swish.common import EASTERN, Paths
from swish.db import transaction, visit
from swish.parsers import queries
from swish.parsers.errors import ParserError
from swish.parsers.sources.transactions import (
    CLAIM,
    CONVERSION,
    SIGNING,
    TEN_DAY,
    TRADE,
    WAIVER,
    group_number,
)

# The records and rules that show a spell's start or end, as ref.codes has them under roster_record.
LOG, BOX_SCORE, ROSTER_PULL, INJURY_REPORT = "transaction_log", "box_score", "roster_pull", "injury_report"
TEN_DAY_RULE, OFFSEASON_RULE = "ten_day_rule", "offseason_rule"

# A box score's list is known this long before the game's tip, when the inactive players are posted.
LIST_BEFORE_TIP = timedelta(minutes=20)
# How many days a 10-day contract runs, the day it is signed among them.
TEN_DAYS = 10
# The last day of a contract that runs out, in the year a season starts.
CONTRACTS_END = (6, 30)
# A player claimed off waivers this long after his last spell ended keeps the contract he had.
CLAIMED_WITHIN = timedelta(days=7)
# An injury report can name a player under a team this long after he left it, where he has been on another
# since. Under the team he last left, it can at any time.
REPORT_LAG = timedelta(days=7)
# Why a morning roster lacked a player who then played. The log dates his arrival that day, so it
# showed the next morning. Or it dates it up to this many days after the game. Or the roster had him
# and took him off. Or nothing named him with the team before that day.
JOINED_THAT_DAY, LOGGED_LATER, TAKEN_OFF, NO_RECORD = "joined_that_day", "logged_later", "taken_off", "none"
LOGGED_WITHIN = timedelta(days=3)
# The hour, Eastern, of the morning run the check asks about.
MORNING_RUN_HOUR = 10

_DAY = timedelta(days=1)


@dataclass(frozen=True)
class Spell:
    """One row of ref.rosters, without the time it was loaded."""

    player_id: int
    team_id: int
    start_date: date
    end_date: date | None
    joined_date: date
    contract_type: str | None
    known_at: datetime
    known_from: str
    end_known_at: datetime | None
    end_known_from: str | None

    @property
    def key(self) -> tuple[int, int, date]:
        return (self.player_id, self.team_id, self.start_date)

    def on_roster_at(self, cutoff: datetime) -> bool:
        return self.known_at <= cutoff and (self.end_known_at is None or self.end_known_at > cutoff)


@dataclass(frozen=True)
class LoggedMove:
    """One move of the transaction log."""

    log_group: str
    team_id: int
    player_id: int
    move_date: date
    kind: str
    from_team_id: int | None
    contract_type: str | None
    known_at: datetime


@dataclass(frozen=True)
class TeamList:
    """Everyone a box score or a roster pull shows on a team."""

    team_id: int
    day: date
    known_at: datetime
    players: frozenset[int]
    # BOX_SCORE or ROSTER_PULL.
    record: str
    # The starting year of the game's season, for a box score.
    season: int | None = None


@dataclass(frozen=True)
class Named:
    """A player an injury report names under a team."""

    team_id: int
    player_id: int
    known_at: datetime


@dataclass
class _Open:
    """A spell that hasn't ended yet, as the records so far have it."""

    player_id: int
    team_id: int
    start_date: date
    joined_date: date
    contract_type: str | None
    known_at: datetime
    known_from: str
    # The newest record that shows him on the team.
    seen_at: datetime
    # The day a 10-day contract was signed.
    signed_on: date | None = None
    # Which contract of which spell this is, so that a 10-day contract's end finds the right one.
    serial: int = 0


def midnight(day: date) -> datetime:
    """The start of a day, Eastern."""
    return datetime.combine(day, time(0), tzinfo=EASTERN)


def list_known_at(day: date, tip_at: datetime | None) -> datetime:
    """When a game's list could be known: 20 minutes before its tip. For a game with no tip time it is
    the end of the game's day, which is late and never early."""
    return tip_at - LIST_BEFORE_TIP if tip_at is not None else midnight(day + _DAY)


class _Timeline:
    """Every player's spells, as the records are taken one by one in the order they could be known."""

    def __init__(self) -> None:
        self.open: dict[int, _Open] = {}
        self.on_team: dict[int, set[int]] = defaultdict(set)
        self.ended: list[Spell] = []
        # Each player's last ended spell, his last on a team he isn't on now, and his last with each team.
        self.last: dict[int, Spell] = {}
        self.last_left: dict[int, Spell] = {}
        self.last_with: dict[tuple[int, int], Spell] = {}
        # The 10-day contracts still running, by the moment each runs out.
        self.running_out: list[tuple[datetime, int, int]] = []
        self.seasons_listed: set[tuple[int, int]] = set()
        self._serial = 0

    def _start(
        self, player_id: int, team_id: int, day: date, at: datetime, record: str, contract: str | None
    ) -> None:
        before = self.last_with.get((player_id, team_id))
        start = day
        if before is not None and before.end_date is not None and before.end_date >= start:
            # Two spells with one team can't share a day: the key is the start date.
            start = before.end_date + _DAY
        unbroken = (
            before is not None
            and before is self.last.get(player_id)
            and before.end_date is not None
            and before.end_date + _DAY >= start
        )
        spell = _Open(
            player_id=player_id,
            team_id=team_id,
            start_date=start,
            joined_date=before.joined_date if before is not None and unbroken else start,
            contract_type=contract,
            known_at=at,
            known_from=record,
            seen_at=at,
        )
        last = self.last.get(player_id)
        if last is not None and last.team_id != team_id:
            self.last_left[player_id] = last
        self.open[player_id] = spell
        self.on_team[team_id].add(player_id)
        self._contract(spell, contract, day)

    def _contract(self, spell: _Open, contract: str | None, day: date) -> None:
        """Put a spell on a contract signed on ``day``, and note when a 10-day one runs out."""
        self._serial += 1
        spell.contract_type, spell.serial = contract, self._serial
        spell.signed_on = day if contract == TEN_DAY else None
        if contract == TEN_DAY:
            heapq.heappush(self.running_out, (midnight(day + TEN_DAYS * _DAY), spell.player_id, spell.serial))

    def _end(self, player_id: int, last_day: date, at: datetime, record: str) -> None:
        spell = self.open.pop(player_id)
        self.on_team[spell.team_id].discard(player_id)
        ended = Spell(
            player_id=player_id,
            team_id=spell.team_id,
            start_date=spell.start_date,
            end_date=max(spell.start_date, last_day),
            joined_date=spell.joined_date,
            contract_type=spell.contract_type,
            known_at=spell.known_at,
            known_from=spell.known_from,
            end_known_at=at,
            end_known_from=record,
        )
        self.ended.append(ended)
        self.last[player_id] = ended
        self.last_with[player_id, spell.team_id] = ended

    def run_out(self, until: datetime | None) -> None:
        """End the 10-day contracts whose ten days are up by ``until``, or all of them."""
        while self.running_out and (until is None or self.running_out[0][0] <= until):
            at, player_id, serial = heapq.heappop(self.running_out)
            spell = self.open.get(player_id)
            if spell is not None and spell.serial == serial:
                self._end(player_id, at.date() - _DAY, at, TEN_DAY_RULE)

    def _contract_kept(self, move: LoggedMove, spell: _Open | None, at: datetime) -> str | None:
        """The contract a traded or claimed player brings with him: the one he had with the team that
        sent him, or was waived on. A 10-day contract is never kept."""
        before = (
            spell if spell is not None and spell.team_id != move.team_id else self.last.get(move.player_id)
        )
        if before is None or before.contract_type in (None, TEN_DAY):
            return None
        if move.kind == TRADE:
            return before.contract_type if before.team_id == move.from_team_id else None
        still_open = isinstance(before, _Open)
        lately = (
            isinstance(before, Spell)
            and before.end_known_at is not None
            and (at - before.end_known_at <= CLAIMED_WITHIN)
        )
        return before.contract_type if still_open or lately else None

    def move(self, move: LoggedMove) -> None:
        at, player_id, day = move.known_at, move.player_id, move.move_date
        spell = self.open.get(player_id)
        with_team = spell is not None and spell.team_id == move.team_id
        if move.kind == WAIVER:
            if with_team:
                self._end(player_id, day - _DAY, at, LOG)
            return
        if move.kind in (SIGNING, CONVERSION):
            contract = move.contract_type
        elif move.kind in (TRADE, CLAIM):
            contract = self._contract_kept(move, spell, at)
        else:
            # A kind of move the parser doesn't know says nothing here.
            return
        if spell is not None and with_team:
            spell.seen_at = at
            same = contract == spell.contract_type
            # A 10-day contract signed on a later day than the one he is on is a second one.
            again = contract == TEN_DAY and spell.signed_on is not None and day > spell.signed_on
            if contract is None or (same and not again):
                return
            if spell.known_at == at:
                # Known at the same moment as the spell itself, as when a player is claimed and his
                # contract changed on one day: the spell has had this contract for as long as it
                # has been known.
                self._contract(spell, contract, day)
                return
        if spell is not None:
            self._end(player_id, day - _DAY, at, LOG)
        self._start(player_id, move.team_id, day, at, LOG, contract)

    def named(self, named: Named) -> None:
        """An injury report names a player under a team."""
        player_id, at = named.player_id, named.known_at
        spell = self.open.get(player_id)
        if spell is not None and spell.team_id == named.team_id:
            spell.seen_at = at
            return
        if self._has_just_left(player_id, named.team_id, at):
            return
        day = at.astimezone(EASTERN).date()
        if spell is not None:
            self._end(player_id, day - _DAY, at, INJURY_REPORT)
        self._start(player_id, named.team_id, day, at, INJURY_REPORT, None)

    def _has_just_left(self, player_id: int, team_id: int, at: datetime) -> bool:
        """Whether a report that names a player under a team he isn't on may only lag a move: he last left
        that team, or left it lately. A contract that ends and is followed by another with the same team
        isn't leaving it."""
        last = self.last_left.get(player_id) if player_id in self.open else self.last.get(player_id)
        if last is not None and last.team_id == team_id:
            return True
        before = self.last_with.get((player_id, team_id))
        return (
            before is not None and before.end_known_at is not None and at - before.end_known_at <= REPORT_LAG
        )

    def listed(self, team: TeamList) -> None:
        """A box score or a roster pull shows who is on a team, and so who isn't."""
        at, day = team.known_at, team.day
        first_of_season = False
        if team.record == BOX_SCORE and team.season is not None:
            first_of_season = (team.team_id, team.season) not in self.seasons_listed
            self.seasons_listed.add((team.team_id, team.season))
        for player_id in sorted(team.players):
            spell = self.open.get(player_id)
            if spell is not None and spell.team_id == team.team_id:
                spell.seen_at = at
                continue
            if spell is not None:
                self._end(player_id, day - _DAY, at, team.record)
            self._start(player_id, team.team_id, day, at, team.record, None)
        for player_id in sorted(self.on_team[team.team_id] - team.players):
            spell = self.open[player_id]
            if first_of_season and team.season is not None:
                contracts_end = date(team.season, *CONTRACTS_END)
                if spell.seen_at < midnight(contracts_end + _DAY):
                    self._end(player_id, contracts_end, midnight(contracts_end + _DAY), OFFSEASON_RULE)
                    continue
            self._end(player_id, day - _DAY, at, team.record)

    def spells(self) -> list[Spell]:
        """Every spell, ended or not."""
        current = [
            Spell(
                player_id=spell.player_id,
                team_id=spell.team_id,
                start_date=spell.start_date,
                end_date=None,
                joined_date=spell.joined_date,
                contract_type=spell.contract_type,
                known_at=spell.known_at,
                known_from=spell.known_from,
                end_known_at=None,
                end_known_from=None,
            )
            for spell in self.open.values()
        ]
        return sorted(self.ended + current, key=lambda spell: spell.key)


def _move_order(move: LoggedMove) -> tuple[date, int, int, int, int]:
    """Sorts the moves known at one moment in the order they were made: by day, then trades before the
    rest, then by the log's own number."""
    return (
        move.move_date,
        0 if move.kind == TRADE else 1,
        group_number(move.log_group),
        move.team_id,
        move.player_id,
    )


def spells(moves: Iterable[LoggedMove], lists: Iterable[TeamList], named: Iterable[Named]) -> list[Spell]:
    """Every spell the records show, by player, team and start date."""
    # Records known at the same moment are taken in this order: the log, the pulls and the reports,
    # then the box score lists.
    # Nothing is left to the order the records were read in, so the same records give the same spells.
    records: list[tuple[datetime, int, tuple[int, ...] | tuple[date, int, int, int, int], object]] = []
    for move in moves:
        records.append((move.known_at, 0, _move_order(move), move))
    for team in lists:
        rank = 1 if team.record == ROSTER_PULL else 3
        records.append((team.known_at, rank, (team.team_id, *sorted(team.players)), team))
    for one in named:
        records.append((one.known_at, 2, (one.team_id, one.player_id), one))
    records.sort(key=lambda record: record[:3])

    timeline = _Timeline()
    for at, _, _, record in records:
        timeline.run_out(at)
        if isinstance(record, LoggedMove):
            timeline.move(record)
        elif isinstance(record, TeamList):
            timeline.listed(record)
        elif isinstance(record, Named):
            timeline.named(record)
    # A 10-day contract's end is known from its signing, so it is written even when it is still to come.
    timeline.run_out(None)
    found = timeline.spells()
    keys = Counter(spell.key for spell in found)
    doubled = [key for key, count in keys.items() if count > 1]
    if doubled:
        raise ParserError(f"The rosters builder made two spells with one key: {doubled[0]}.")
    return found


@dataclass(frozen=True)
class MorningCheck:
    """One season's regular season games, each team's list set against the roster known that morning."""

    season: int
    team_games: int
    # Team-games whose list has a player the morning roster lacks, and those where one of them played
    # 10 minutes or more.
    lacking: int
    lacking_a_regular: int
    # Team-games whose morning roster has a player the list lacks.
    with_extra: int
    # The players behind those counts.
    players_lacking: int
    players_extra: int


@dataclass(frozen=True)
class Lacked:
    """One time a morning roster lacked a player who then played 10 minutes or more, and why.

    ``why`` is one of JOINED_THAT_DAY, LOGGED_LATER, TAKEN_OFF and NO_RECORD. For a player the roster
    had taken off, ``taken_off_by`` is the record or rule that ended his spell and ``taken_off_on``
    the Eastern day that was known.
    """

    season: int
    game_id: str
    game_date: date
    team_id: int
    player_id: int
    team: str | None
    player: str | None
    why: str
    taken_off_by: str | None = None
    taken_off_on: date | None = None


def why_lacked(
    game_date: date, cutoff: datetime, with_team: Iterable[Spell], arrivals: Iterable[date]
) -> tuple[str, str | None, date | None]:
    """Why a roster lacked a player at a cutoff on the day of a game he played in.

    ``with_team`` is his spells with that team, and ``arrivals`` the dates of the log's moves that
    brought him to it. The first reason that holds is given: the log dates an arrival that day, the
    log dates one in the few days after, the roster had taken him off, or nothing named him before.
    """
    arrivals = list(arrivals)
    if game_date in arrivals:
        return JOINED_THAT_DAY, None, None
    if any(game_date < arrived <= game_date + LOGGED_WITHIN for arrived in arrivals):
        return LOGGED_LATER, None, None
    ended = [spell for spell in with_team if spell.end_known_at is not None and spell.end_known_at <= cutoff]
    if ended:
        last = max(ended, key=lambda spell: (spell.end_known_at, spell.start_date))
        assert last.end_known_at is not None
        return TAKEN_OFF, last.end_known_from, last.end_known_at.astimezone(EASTERN).date()
    return NO_RECORD, None, None


@dataclass
class Built:
    """What the builder did."""

    spells: int = 0
    current: int = 0
    # Rows written and rows removed, of those that differ from the table as it stood.
    written: int = 0
    removed: int = 0
    # Spells by the record that showed the start, and ended spells by what showed the end.
    started_by: Counter[str] = field(default_factory=Counter)
    ended_by: Counter[str] = field(default_factory=Counter)
    by_contract: Counter[str | None] = field(default_factory=Counter)
    # The records read.
    moves: int = 0
    box_score_lists: int = 0
    roster_pulls: int = 0
    report_names: int = 0
    check: list[MorningCheck] = field(default_factory=list)
    # Each time a morning roster lacked a player of 10 minutes or more, oldest first.
    lacked: list[Lacked] = field(default_factory=list)


def _lacked(
    missed: Iterable[tuple[int, str, date, int, int, datetime, str | None, str | None]],
    found: Iterable[Spell],
    moves: Iterable[LoggedMove],
) -> list[Lacked]:
    with_team: defaultdict[tuple[int, int], list[Spell]] = defaultdict(list)
    for spell in found:
        with_team[spell.player_id, spell.team_id].append(spell)
    arrivals: defaultdict[tuple[int, int], list[date]] = defaultdict(list)
    for move in moves:
        if move.kind in (SIGNING, CLAIM, TRADE):
            arrivals[move.player_id, move.team_id].append(move.move_date)
    return [
        Lacked(
            season,
            game_id,
            game_date,
            team_id,
            player_id,
            team,
            player,
            *why_lacked(game_date, cutoff, with_team[player_id, team_id], arrivals[player_id, team_id]),
        )
        for season, game_id, game_date, team_id, player_id, cutoff, team, player in missed
    ]


def build(paths: Paths, now: datetime) -> Built:
    """Make ref.rosters again from the transaction log, the box score lists, the roster pulls and the
    injury reports. ``now`` is written on the rows that changed as the time they were loaded."""
    built = Built()
    with visit(paths) as db, transaction(db):
        moves = [LoggedMove(*row) for row in db.execute(queries.ROSTER_MOVES).fetchall()]
        lists = [
            TeamList(team_id, day, list_known_at(day, tip_at), frozenset(players), BOX_SCORE, season)
            for season, day, tip_at, team_id, players in db.execute(queries.BOX_SCORE_LISTS).fetchall()
        ]
        built.box_score_lists = len(lists)
        pulls = [
            TeamList(team_id, at.astimezone(EASTERN).date(), at, frozenset(players), ROSTER_PULL)
            for team_id, at, players in db.execute(queries.ROSTER_PULL_LISTS).fetchall()
        ]
        named = [Named(*row) for row in db.execute(queries.INJURY_REPORT_SIGHTINGS).fetchall()]
        built.moves, built.roster_pulls, built.report_names = len(moves), len(pulls), len(named)

        found = {spell.key: spell for spell in spells(moves, lists + pulls, named)}
        stored = {
            spell.key: spell for spell in (Spell(*row) for row in db.execute(queries.ROSTERS).fetchall())
        }
        gone = [key for key in stored if key not in found]
        changed = [spell for key, spell in found.items() if stored.get(key) != spell]
        if gone:
            db.execute(queries.DELETE_ROSTER_SPELLS, [list(column) for column in zip(*gone, strict=True)])
        if changed:
            columns = [list(column) for column in zip(*(astuple(spell) for spell in changed), strict=True)]
            db.execute(queries.UPSERT_ROSTERS, [*columns, [now] * len(changed)])
        checked = db.execute(queries.MORNING_ROSTER_CHECK, [MORNING_RUN_HOUR]).fetchall()
        built.check = [MorningCheck(*row) for row in checked]
        missed = db.execute(queries.MORNING_ROSTER_MISSES, [MORNING_RUN_HOUR]).fetchall()
        built.lacked = _lacked(missed, found.values(), moves)

    built.spells, built.written, built.removed = len(found), len(changed), len(gone)
    for spell in found.values():
        built.started_by[spell.known_from] += 1
        built.by_contract[spell.contract_type] += 1
        if spell.end_known_from is None:
            built.current += 1
        else:
            built.ended_by[spell.end_known_from] += 1
    return built
