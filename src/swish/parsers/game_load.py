"""One finished game: from what its files say to the rows that are written for it.

``assemble`` takes what the readers found in a game's newest files and gives back every row of the
game, the checks it ran and how far the game got. It follows the list of known gaps: a file the list
calls hollow or partial is read and its statistics are left out, so they are missing and never zero,
and in a file it calls flawed the part that is wrong is left out and the rest is used.

A game gets through the design's nine steps here. The first three are in this module:

1. **Box scores.** The traditional box score must be there, be of the teams the schedule has, and have
   player lines that add up to its team lines. Otherwise nothing of the game is loaded.
2. **Rotation.** The spells must put five players a side on the floor at every moment of the game.
   Otherwise the game is loaded without spells.
3. **Events.** The live play-by-play must be there, and the score it gives after each action must be
   the one its actions add up to. The NBA's later fixes are then put on the actions, from the second
   play-by-play, and each player's counts from the actions are compared with his box score line.

Step 4 is the corrections kept by hand, in ``corrections``: the game's lines of the corrections file
are put on its actions, and a check that finds a difference asks them whether it is accepted. The
reorder lines are made first of all, on the feed as it arrives, since the running score is checked on
the actions in order. A game with a line that no longer fits it is held at this step.

Steps 5 to 9 are in ``game_events``: who is on the floor, possessions and chances, stints, the box
score test, and the rows of the event tables. A game that passes them all is loaded in full. One that
doesn't keeps its box scores and spells, and is held at the first step that failed.

Nothing here opens a file or the database, and nothing reads a clock.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any

from swish.parsers import corrections, event_fixes, game_events
from swish.parsers.box_test import TeamLine
from swish.parsers.checks import Check
from swish.parsers.corrections import Correction, Hand
from swish.parsers.game_events import BOX_SCORE_TEST_STEP, ON_FLOOR_STEP, POSSESSIONS_STEP, STINTS_STEP
from swish.parsers.sources import box_scores, events, rotation, stats_events
from swish.parsers.sources.box_scores import BoxScore, GameFacts, Matchup, PlayerStats
from swish.parsers.sources.events import EventLog
from swish.parsers.sources.rotation import Rotation
from swish.parsers.sources.stats_events import StatsLog
from swish.parsers.worklist import ListedFile

# How much of a game is loaded, as in core.games.load_status and ops.game_loads.status.
BOX_ONLY = "box_only"
FULL = "full"
FAILED = "failed"

# The steps a game can be held at, in order.
BOX_SCORES_STEP = "box_scores"
ROTATION_STEP = "rotation"
EVENTS_STEP = "events"
CORRECTIONS_STEP = "corrections"
STEPS = (
    BOX_SCORES_STEP,
    ROTATION_STEP,
    EVENTS_STEP,
    CORRECTIONS_STEP,
    ON_FLOOR_STEP,
    POSSESSIONS_STEP,
    STINTS_STEP,
    BOX_SCORE_TEST_STEP,
)

# The kinds of gap, as in ops.source_gaps.
UNAVAILABLE = "unavailable"
HOLLOW = "hollow"
PARTIAL = "partial"
FLAWED = "flawed"
# A file of these kinds was not measured for the whole game, so none of its statistics is used.
_NOT_MEASURED = (HOLLOW, PARTIAL)

# How far a player's time on the floor may be from his box score minutes, in seconds.
SPELL_SECONDS_SLACK = 2.0
# How many breaks in the running score, and how many players whose counts differ, a check spells out.
SPELLED_OUT = 5

Row = tuple[Any, ...]


@dataclass(frozen=True)
class KnownGame:
    """A game as the schedule has it, in core.games."""

    game_id: str
    season: int
    game_date: date
    home_team_id: int
    away_team_id: int
    venue_id: int | None
    home_score: int | None
    away_score: int | None


@dataclass(frozen=True)
class Read[T]:
    """What a reader found in a file, and the file."""

    value: T
    file: ListedFile


@dataclass(frozen=True)
class GameFiles:
    """What was read of one game. A file the archive has no good copy of is None."""

    box: Read[BoxScore]
    tracking: Read[PlayerStats] | None = None
    hustle: Read[PlayerStats] | None = None
    matchups: Read[list[Matchup]] | None = None
    summary: Read[GameFacts] | None = None
    live: Read[GameFacts] | None = None
    rotation: Read[Rotation] | None = None
    events: Read[EventLog] | None = None
    stats_events: Read[StatsLog] | None = None

    @property
    def file_ids(self) -> list[int]:
        reads = (
            self.box,
            self.tracking,
            self.hustle,
            self.matchups,
            self.summary,
            self.live,
            self.rotation,
            self.events,
            self.stats_events,
        )
        return sorted(read.file.file_id for read in reads if read is not None)


@dataclass
class GameLoad:
    """Everything one attempt to load a game writes."""

    game_id: str
    status: str
    held_at_step: str | None
    message: str | None = None
    checks: list[Check] = field(default_factory=list)
    # What the list of known gaps says of the game's files, by "source/endpoint".
    gaps: dict[str, str] = field(default_factory=dict)
    file_ids: list[int] = field(default_factory=list)
    periods: int | None = None
    attendance: int | None = None
    duration_minutes: int | None = None
    # Rows in the order of each table's insert statement in queries. A team's line has no game or
    # team in it: it is the values of an update.
    team_lines: dict[int, Row] = field(default_factory=dict)
    player_games: list[Row] = field(default_factory=list)
    stats: list[Row] = field(default_factory=list)
    matchups: list[Row] = field(default_factory=list)
    officials: list[Row] = field(default_factory=list)
    spells: list[Row] = field(default_factory=list)
    unknown_statuses: tuple[str, ...] = ()
    # Whether the live play-by-play's running score follows its actions, and the NBA's later fixes
    # that were put on them.
    events_follow: bool = False
    fixes: list[dict[str, Any]] = field(default_factory=list)
    # The game's lines of the corrections file: whether each was used, and what it changed.
    corrections: list[dict[str, Any]] = field(default_factory=list)
    # Action types and kinds of foul the event parser doesn't know, as they arrived.
    unknown_actions: tuple[str, ...] = ()
    # What the box score and the summary say of each team, for the box score test.
    lines: list[TeamLine] = field(default_factory=list)
    # Whether the spells were worked out from the play-by-play, for a game with no usable rotation.
    spells_from_play_by_play: bool = False
    # Whether the game, loaded in full before and held now, was left the spells it had.
    kept_spells: bool = False
    # The rows of the event tables. Empty unless the game is loaded in full.
    events: list[Row] = field(default_factory=list)
    possessions: list[Row] = field(default_factory=list)
    chances: list[Row] = field(default_factory=list)
    stints: list[Row] = field(default_factory=list)
    stint_players: list[Row] = field(default_factory=list)

    @property
    def loaded(self) -> bool:
        return self.status != FAILED

    @property
    def failed_checks(self) -> list[str]:
        return [check.name for check in self.checks if not check.ok]

    @property
    def lines_used(self) -> int:
        return sum(entry["used"] for entry in self.corrections)


def gap_key(source: str, endpoint: str) -> str:
    return f"{source}/{endpoint}"


def held(
    game_id: str, why: str, gaps: dict[str, str], file_ids: list[int], lines: Sequence[Correction] = ()
) -> GameLoad:
    """A game whose box score can't be loaded. Nothing of it is written but the attempt. ``lines`` is
    the game's lines of the corrections file, none of which was used."""
    return GameLoad(
        game_id=game_id,
        status=FAILED,
        held_at_step=BOX_SCORES_STEP,
        message=why,
        checks=[Check("box_score", False, why)],
        gaps=gaps,
        file_ids=file_ids,
        corrections=Hand(lines).log(),
    )


def box_score_problem(game: KnownGame, box: BoxScore) -> str | None:
    """Why a traditional box score can't be loaded for the game, or None when it can."""
    if box.game_id != game.game_id:
        return f"The traditional box score is of game {box.game_id}."
    if (box.away.team_id, box.home.team_id) != (game.away_team_id, game.home_team_id):
        return (
            f"The traditional box score has team {box.away.team_id} at team {box.home.team_id}, and the "
            f"schedule has team {game.away_team_id} at team {game.home_team_id}."
        )
    problems = box.problems()
    if problems:
        return "The traditional box score doesn't add up: " + "; ".join(problems) + "."
    return None


def _stamp(file: ListedFile, version: int, now: datetime) -> Row:
    return (file.source, file.file_id, version, now)


def _facts(files: GameFiles) -> list[Read[GameFacts]]:
    """The summary and the live box score that are of this game and its two teams, the summary first."""
    box = files.box.value
    teams = {team.team_id for team in box.teams}
    return [
        read
        for read in (files.summary, files.live)
        if read is not None
        and read.value.game_id == box.game_id
        and {team.team_id for team in read.value.teams} == teams
    ]


def _first[T](values: list[T | None]) -> T | None:
    return next((value for value in values if value is not None), None)


def assemble(
    game: KnownGame,
    files: GameFiles,
    gaps: dict[str, str],
    arenas: dict[int, int],
    box_version: int,
    rotation_version: int,
    events_version: int,
    now: datetime,
    lines: Sequence[Correction] = (),
) -> GameLoad:
    """The rows of one game whose traditional box score ``box_score_problem`` found nothing wrong with.

    ``gaps`` is what the list of known gaps says of the game's files, ``arenas`` gives the building
    in ref.venues for each of the NBA's arena IDs, and ``lines`` is the game's lines of the corrections
    file.
    """
    box = files.box.value
    if files.events is not None and files.stats_events is not None:
        stats = event_fixes.renumbered(files.stats_events.value, files.events.value)
        files = replace(files, stats_events=replace(files.stats_events, value=stats))
    load = GameLoad(
        game_id=game.game_id,
        status=BOX_ONLY,
        held_at_step=EVENTS_STEP,
        gaps=gaps,
        file_ids=files.file_ids,
        periods=box.periods,
        unknown_statuses=box.unknown,
    )
    load.checks.append(Check("box_score", True))
    if box.unknown:
        load.checks.append(Check("player_status", False, list(box.unknown)))
    box_stamp = _stamp(files.box.file, box_version, now)
    played = {player.player_id for player in box.players if player.played}

    _player_lines(load, files, box_version, now)
    _team_lines(load, game, files, box_stamp)
    _game_facts(load, game, files, arenas, box_version, now)
    for read in (files.tracking, files.hustle):
        if read is not None:
            _stats(load, read, played, gaps, box_version, now)
    if files.matchups is not None:
        _matchups(load, files.matchups, played, gaps, box_version, now)
    spells = _spells(load, files, gaps, rotation_version, now)
    hand = Hand(lines)
    log = _events(load, files, gaps, hand)
    if log is not None and files.events is not None:
        _event_tables(load, files, log, spells, _stamp(files.events.file, events_version, now), hand)
    load.corrections = hand.log()
    return load


def _player_lines(load: GameLoad, files: GameFiles, version: int, now: datetime) -> None:
    box = files.box.value
    stamp = _stamp(files.box.file, version, now)
    listed = set()
    for player in box.players:
        listed.add(player.player_id)
        counts = player.counts or dict.fromkeys(box_scores.COUNTS)
        load.player_games.append(
            (
                load.game_id,
                player.player_id,
                player.team_id,
                player.is_starter,
                player.status,
                player.status_reason,
                player.seconds,
                *(counts[name] for name in box_scores.COUNTS),
                player.plus_minus,
                *stamp,
            )
        )
    # The players who weren't in uniform. The live box score says why, so its word comes first.
    teams = {team.team_id for team in box.teams}
    for read in reversed(_facts(files)):
        for inactive in read.value.inactives:
            if inactive.player_id in listed or inactive.team_id not in teams:
                continue
            listed.add(inactive.player_id)
            load.player_games.append(
                (
                    load.game_id,
                    inactive.player_id,
                    inactive.team_id,
                    False,
                    box_scores.INACTIVE,
                    inactive.reason,
                    None,
                    *(None for _ in box_scores.COUNTS),
                    None,
                    *_stamp(read.file, version, now),
                )
            )


def _team_lines(load: GameLoad, game: KnownGame, files: GameFiles, stamp: Row) -> None:
    box = files.box.value
    facts = [read.value for read in _facts(files)]
    for team in box.teams:
        said = [next(one for one in each.teams if one.team_id == team.team_id) for each in facts]
        period_points = _first([list(one.period_points) or None for one in said])
        line = TeamLine(
            team_id=team.team_id,
            points=team.counts["points"],
            period_points=None if period_points is None else tuple(period_points),
            team_rebounds=_first([one.team_rebounds for one in said]),
            team_turnovers=_first([one.team_turnovers for one in said]),
        )
        load.lines.append(line)
        load.team_lines[team.team_id] = (
            *(team.counts[name] for name in box_scores.COUNTS),
            line.team_rebounds,
            line.team_turnovers,
            period_points,
            *stamp,
        )
        for one in said:
            if one.score != team.counts["points"] or (
                one.period_points and sum(one.period_points) != team.counts["points"]
            ):
                load.checks.append(
                    Check(
                        "summary_score",
                        False,
                        f"The {team.side} team has {team.counts['points']} points in the box score and "
                        f"{one.score} in the summary, {list(one.period_points)} by period.",
                    )
                )
        if period_points is not None and len(period_points) != box.periods:
            load.checks.append(
                Check(
                    "periods",
                    False,
                    f"The {team.side} team's minutes make {box.periods} periods and its points are given "
                    f"for {len(period_points)}.",
                )
            )
    scheduled = (game.away_score, game.home_score)
    counted = (box.away.counts["points"], box.home.counts["points"])
    if None not in scheduled and scheduled != counted:
        load.checks.append(
            Check(
                "schedule_score",
                False,
                f"The box score ends {counted[0]} to {counted[1]}, away team first, and the schedule has "
                f"{scheduled[0]} to {scheduled[1]}.",
            )
        )


def _game_facts(
    load: GameLoad, game: KnownGame, files: GameFiles, arenas: dict[int, int], version: int, now: datetime
) -> None:
    facts = _facts(files)
    if not facts:
        load.checks.append(Check("summary", False, "The archive has no summary and no live box score."))
        return
    said = [read.value for read in facts]
    load.attendance = _first([one.attendance for one in said])
    load.duration_minutes = _first([one.duration_minutes for one in said])
    officials = next((read for read in facts if read.value.officials), None)
    if officials is None:
        load.checks.append(Check("officials", False, "No file lists the officials."))
    else:
        stamp = _stamp(officials.file, version, now)
        load.officials = [
            (load.game_id, official.official_id, official.full_name, official.jersey_num, *stamp)
            for official in officials.value.officials
        ]
    arena_id = _first([one.arena_id for one in said])
    if arena_id is not None and arenas.get(arena_id) != game.venue_id:
        name = _first([one.arena_name for one in said])
        if arena_id in arenas:
            why = f"building {arenas[arena_id]} in ref.venues, and the schedule has {game.venue_id}"
        else:
            why = "not in ref.venue_names"
        load.checks.append(
            Check("arena", False, f"The summary's arena, {name} with ID {arena_id}, is {why}.")
        )


def _stats(
    load: GameLoad,
    read: Read[PlayerStats],
    played: set[int],
    gaps: dict[str, str],
    version: int,
    now: datetime,
) -> None:
    kind = gaps.get(gap_key(read.file.source, read.file.endpoint))
    if kind in _NOT_MEASURED:
        return
    # In a flawed file, a statistic that is zero for every player, or far too low, wasn't measured.
    left_out = read.value.not_measured() if kind == FLAWED else set()
    stamp = _stamp(read.file, version, now)
    for player_id, statistics in sorted(read.value.players.items()):
        if player_id not in played:
            continue
        for name, value in sorted(statistics.items()):
            if name not in left_out:
                load.stats.append((load.game_id, player_id, read.value.group, name, value, *stamp))


def _matchups(
    load: GameLoad,
    read: Read[list[Matchup]],
    played: set[int],
    gaps: dict[str, str],
    version: int,
    now: datetime,
) -> None:
    if gaps.get(gap_key(read.file.source, read.file.endpoint)) in _NOT_MEASURED:
        return
    stamp = _stamp(read.file, version, now)
    strangers = 0
    for matchup in read.value:
        strangers += not {matchup.off_player_id, matchup.def_player_id} <= played
        load.matchups.append(
            (
                load.game_id,
                matchup.off_player_id,
                matchup.def_player_id,
                matchup.seconds,
                matchup.partial_possessions,
                *(matchup.counts[name] for name in box_scores.MATCHUP_COUNTS),
                json.dumps(matchup.extra, sort_keys=True),
                *stamp,
            )
        )
    if strangers:
        load.checks.append(
            Check("matchup_players", False, f"{strangers} matchups name a player who didn't play.")
        )


def _spells(
    load: GameLoad, files: GameFiles, gaps: dict[str, str], version: int, now: datetime
) -> Rotation | None:
    """Step 2: the spells of the rotation. None, with the game held, when they can't be used."""
    box = files.box.value
    kind = gaps.get(gap_key(rotation.SOURCE, rotation.ROTATION))
    if files.rotation is None:
        load.held_at_step = ROTATION_STEP
        load.message = (
            "The NBA has no usable rotation for this game."
            if kind == UNAVAILABLE
            else "The archive has no good copy of the rotation."
        )
        load.checks.append(Check("five_a_side", False, load.message))
        return None
    found = files.rotation.value
    game_seconds = box.game_seconds or 0
    problems = []
    if found.game_id != box.game_id or (found.away_team_id, found.home_team_id) != (
        box.away.team_id,
        box.home.team_id,
    ):
        problems = ["the rotation is of another game or of other teams"]
    problems = problems or found.problems(game_seconds)
    if problems:
        load.held_at_step = ROTATION_STEP
        load.message = "The rotation doesn't fit the game: " + "; ".join(problems) + "."
        load.checks.append(Check("five_a_side", False, problems))
        return None
    load.checks.append(Check("five_a_side", True))

    # Each player's time on the floor against his minutes in the box score.
    on_floor = found.seconds_by_player()
    box_seconds = {player.player_id: player.seconds or 0 for player in box.players if player.played}
    differ = {
        player_id: [box_seconds.get(player_id), round(on_floor.get(player_id, 0.0), 1)]
        for player_id in sorted(set(on_floor) | set(box_seconds))
        if abs(box_seconds.get(player_id, 0) - on_floor.get(player_id, 0.0)) > SPELL_SECONDS_SLACK
    }
    load.checks.append(Check("spell_seconds", not differ, differ or None))

    # The points are used only where they add up to the score, and never from a file listed as flawed.
    credited = found.points_by_team()
    wrong = [
        f"the {team.side} team's spells credit {credited[team.team_id]} points and the box score has "
        f"{team.counts['points']}"
        for team in box.teams
        if credited[team.team_id] != team.counts["points"]
    ]
    points_hold = kind != FLAWED and not wrong
    if not points_hold:
        why = "; ".join(wrong) or "the list of known gaps says the rotation's points are wrong"
        load.checks.append(Check("spell_points", False, why[0].upper() + why[1:] + "."))
    stamp = _stamp(files.rotation.file, version, now)
    load.spells = [
        (
            load.game_id,
            spell.player_id,
            spell.team_id,
            spell.in_seconds,
            spell.out_seconds,
            spell.points if points_hold else None,
            spell.point_diff if points_hold else None,
            *stamp,
        )
        for spell in found.spells
    ]
    return found


def _events(load: GameLoad, files: GameFiles, gaps: dict[str, str], hand: Hand) -> EventLog | None:
    """Step 3: the live play-by-play, with the NBA's later fixes on it, against the box score, and the
    lines of the corrections file that change an action. None, with the game held, when the
    play-by-play can't be used."""
    box = files.box.value
    home, away = box.home.team_id, box.away.team_id
    if files.events is None:
        why = (
            "The NBA has no usable live play-by-play for this game."
            if gaps.get(gap_key(events.SOURCE, events.PLAY_BY_PLAY)) == UNAVAILABLE
            else "The archive has no good copy of the live play-by-play."
        )
        _hold_at_events(load, why, why)
        return None
    # A line that moves an action is made first: the running score is checked on the actions in order.
    log = hand.reorder(files.events.value)
    load.unknown_actions = (*log.unknown, *(f"foul: {kind}" for kind in log.unknown_fouls))
    if load.unknown_actions:
        load.checks.append(Check("action_types", False, list(load.unknown_actions)))
    problems = (
        ["the play-by-play has a team that isn't in the game"]
        if set(log.team_ids) - {home, away}
        else log.score_problems(home, away)
    )
    if problems:
        more = len(problems) - SPELLED_OUT
        _hold_at_events(
            load,
            "The play-by-play's running score doesn't follow its actions: "
            + "; ".join(problems[:SPELLED_OUT])
            + (f"; and {more} more" if more > 0 else "")
            + ".",
            problems[:SPELLED_OUT],
        )
        return None
    load.checks.append(Check("running_score", True))
    load.events_follow = True

    # The other lines are made after the NBA's own fixes, which would undo them.
    fixed = hand.change(_fixed(load, files, log), home, away)
    differ = count_differences(fixed, box)
    found = {
        (int(player), name): (box_count, counted)
        for player, counts in differ.items()
        for name, (box_count, counted) in counts.items()
    }
    waived = hand.waive(corrections.EVENT_COUNTS, found)
    left: dict[str, dict[str, list[int]]] = {}
    accepted: dict[str, dict[str, list[int]]] = {}
    for player, counts in differ.items():
        for name, numbers in counts.items():
            (accepted if (int(player), name) in waived else left).setdefault(player, {})[name] = numbers
    spelled = dict(list(left.items())[:SPELLED_OUT])
    load.checks.append(
        Check(corrections.EVENT_COUNTS, not left, spelled or ({"waived": accepted} if accepted else None))
    )
    return fixed


def _event_tables(
    load: GameLoad, files: GameFiles, log: EventLog, spells: Rotation | None, stamp: Row, hand: Hand
) -> None:
    """Steps 5 to 9: who is on the floor, possessions and chances, stints, the box score test, and the
    rows of the event tables. Then step 4's own check, which waits for them: every line of the
    corrections file was used."""
    passed = {check.name: check.ok for check in load.checks}
    # The checks of the box score test that the steps before this one ran.
    failed_before = [name for name in ("event_counts", "spell_seconds") if passed.get(name) is False]
    stats = files.stats_events.value if passed.get("second_play_by_play") and files.stats_events else None
    tables = game_events.build(
        log, files.box.value, spells, load.lines, stats, failed_before, SPELL_SECONDS_SLACK, hand
    )
    load.checks += tables.checks
    if not tables.has_spells:
        # No usable rotation, and the play-by-play's substitutions don't give the spells either.
        load.message = (load.message or "") + " The play-by-play's substitutions don't give them either."
        return
    if tables.feed_spells is not None:
        load.spells_from_play_by_play = True
        # The play-by-play gives the times and not the points of a spell.
        load.spells = [
            (
                load.game_id,
                spell.player_id,
                spell.team_id,
                spell.in_seconds,
                spell.out_seconds,
                None,
                None,
                *stamp,
            )
            for spell in tables.feed_spells.spells
        ]
    load.held_at_step, load.message = tables.held_at_step, tables.message
    hand.finished = True
    if hand:
        unused = hand.unused()
        load.checks.append(Check("corrections", not unused, unused or None))
        if unused:
            # An earlier step than any that game_events holds a game at.
            load.held_at_step = CORRECTIONS_STEP
            load.message = (
                f"{len(unused)} of the game's {len(hand.lines)} lines in the corrections file no longer "
                f"fit it. Remove or rewrite: {'; '.join(unused)}."
            )
    if load.held_at_step is not None:
        return
    load.status = FULL
    load.events = [(*row, *stamp) for row in tables.events]
    load.possessions = [(*row, *stamp) for row in tables.possessions]
    load.chances = [(*row, *stamp) for row in tables.chances]
    load.stints = [(*row, *stamp) for row in tables.stints]
    load.stint_players = [(*row, *stamp) for row in tables.stint_players]


def _hold_at_events(load: GameLoad, why: str, detail: Any) -> None:
    load.checks.append(Check("running_score", False, detail))
    if load.held_at_step == EVENTS_STEP:
        load.message = why


def _fixed(load: GameLoad, files: GameFiles, log: EventLog) -> EventLog:
    """The actions with the NBA's later fixes on them, where the second play-by-play can be used."""
    box = files.box.value
    if files.stats_events is None:
        load.checks.append(
            Check("second_play_by_play", False, "The archive has no good copy of the second play-by-play.")
        )
        return log
    stats = files.stats_events.value
    points = stats.points_by_team()
    if stats.periods != box.periods or any(
        points.get(team.team_id) != team.counts["points"] for team in box.teams
    ):
        load.checks.append(
            Check(
                "second_play_by_play",
                False,
                f"The second play-by-play has {stats.periods} periods and ends "
                f"{points.get(box.away.team_id)} to {points.get(box.home.team_id)}, away team first, which "
                "isn't the box score. Its fixes aren't used.",
            )
        )
        return log
    load.checks.append(Check("second_play_by_play", True))
    stats = event_fixes.credited_to_players(stats, log, {player.player_id for player in box.players})
    fixed = event_fixes.apply_fixes(log, stats, box.home.team_id, box.away.team_id)
    source = {"from": stats_events.PLAY_BY_PLAY}
    load.fixes = [source | fix.as_json() for fix in fixed.fixes]
    return fixed.log


def count_differences(log: EventLog, box: BoxScore) -> dict[str, dict[str, list[int]]]:
    """Where a player's counts from the actions aren't his box score line: for each such player, each
    count that differs as the box score's number and the actions'. Empty when every line is equal."""
    counted = log.tally().players
    nothing = dict.fromkeys(events.COUNTS, 0)
    differ: dict[str, dict[str, list[int]]] = {}
    lines = {player.player_id: player.counts or nothing for player in box.players if player.played}
    for player_id in sorted(set(lines) | set(counted)):
        line, actions = lines.get(player_id, nothing), counted.get(player_id, nothing)
        off = {name: [line[name], actions[name]] for name in events.COUNTS if line[name] != actions[name]}
        if off:
            differ[str(player_id)] = off
    return differ
