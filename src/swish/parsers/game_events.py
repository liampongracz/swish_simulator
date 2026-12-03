"""One game's event tables: steps 5 to 9 of the design's nine.

``build`` takes a game's actions, with the NBA's later fixes and the corrections kept by hand on them,
and its spells, and gives back the rows of core.events, core.possessions, core.chances, core.stints and
core.stint_players, with the checks it ran. The rows are there only when every step passed:

5. **On the floor.** The spells put ten players on every action. A game is held when a player
   shoots, rebounds, fouls or loses the ball while off the floor. For a game with no usable rotation
   the spells are worked out from the box score's starters and the play-by-play's substitutions, and
   must put five a side on the floor and match every player's box score minutes.
6. **Possessions and chances.** Held when possessions don't alternate between the teams in a period.
7. **Stints.** Held when a stint has no time and still has possessions.
8. **The box score test.** Held when any count differs.
9. **Load.** The rows.

Every step is run even after one has failed, so that one load of a game says everything that is wrong
with it. The game is held at the first step that failed.

A line of the corrections file can accept one named difference: an action from off the floor, a break
in alternation, or a team's count of rebounds or turnovers. The check then passes and says what was
accepted.

Nothing here opens a file or the database.
"""

import json
from dataclasses import dataclass, field
from typing import Any

from swish.parsers import box_test, corrections, on_floor, possessions, stints
from swish.parsers.box_test import TeamLine
from swish.parsers.checks import Check
from swish.parsers.corrections import NO_LINES, Hand
from swish.parsers.on_floor import Floor
from swish.parsers.possessions import Built
from swish.parsers.sources.box_scores import BoxScore
from swish.parsers.sources.events import EventLog
from swish.parsers.sources.rotation import Rotation
from swish.parsers.sources.stats_events import StatsLog
from swish.parsers.stints import Stints

ON_FLOOR_STEP = "on_floor"
POSSESSIONS_STEP = "possessions"
STINTS_STEP = "stints"
BOX_SCORE_TEST_STEP = "box_score_test"

# Where a game's spells came from, as the spells_source check says.
FROM_ROTATION = "rotation"
FROM_PLAY_BY_PLAY = "play_by_play"

# How many action numbers a message spells out.
SPELLED_OUT = 5

Row = tuple[Any, ...]


@dataclass
class EventTables:
    """What steps 5 to 9 made of one game."""

    # The step the game is held at, and why. Both None when the event tables load.
    held_at_step: str | None = None
    message: str | None = None
    checks: list[Check] = field(default_factory=list)
    # False for a game with no usable rotation whose play-by-play doesn't give usable spells either:
    # nothing was built, and the game stays held at the rotation.
    has_spells: bool = True
    # The spells worked out from the play-by-play, for a game with no usable rotation. None when the
    # rotation was used.
    feed_spells: Rotation | None = None
    # Rows in the order of each table's insert statement in queries, without the four stamp columns.
    events: list[Row] = field(default_factory=list)
    possessions: list[Row] = field(default_factory=list)
    chances: list[Row] = field(default_factory=list)
    stints: list[Row] = field(default_factory=list)
    stint_players: list[Row] = field(default_factory=list)

    def hold(self, step: str, why: str) -> None:
        """Hold the game at a step, unless an earlier step already holds it."""
        if self.held_at_step is None:
            self.held_at_step, self.message = step, why


def numbered(game_id: str, seq: int) -> str:
    """The ID of a game's stint or possession: the game and its order in it."""
    return f"{game_id}-{seq:03d}"


def _feed_spells(log: EventLog, box: BoxScore, slack: float) -> tuple[Rotation | None, list[str]]:
    """The spells the play-by-play gives, or why they can't be used."""
    spells = on_floor.feed_spells(log, box)
    problems = spells.problems(box.game_seconds or 0)
    if not problems:
        played = spells.seconds_by_player()
        apart = [
            player.player_id
            for player in box.players
            if player.played and abs(played.get(player.player_id, 0.0) - (player.seconds or 0)) > slack
        ]
        if apart:
            problems = [f"{len(apart)} players' time on the floor isn't their box score minutes"]
    return (None, problems) if problems else (spells, [])


def build(
    log: EventLog,
    box: BoxScore,
    rotation: Rotation | None,
    lines: list[TeamLine],
    stats: StatsLog | None,
    failed_before: list[str],
    slack: float,
    hand: Hand = NO_LINES,
) -> EventTables:
    """The event tables of one game whose play-by-play's running score follows its actions.

    ``rotation`` is the game's spells where they put five a side on the floor, ``stats`` the second
    play-by-play where its fixes were used, and ``failed_before`` the checks of the box score test
    that the earlier steps ran and that failed. ``slack`` is how far a player's time on the floor may
    be from his box score minutes. ``hand`` is the game's lines of the corrections file, which can
    accept a difference a check finds.
    """
    tables = EventTables()
    home, away = box.home.team_id, box.away.team_id
    from_feed = on_floor.feed_spells(log, box)
    if rotation is None:
        spells, problems = _feed_spells(log, box, slack)
        if spells is None:
            tables.checks.append(Check("play_by_play_spells", False, problems))
            tables.has_spells = False
            return tables
        tables.feed_spells = spells
        tables.checks.append(Check("spells_source", True, FROM_PLAY_BY_PLAY))
    else:
        spells = rotation
        tables.checks.append(Check("spells_source", True, FROM_ROTATION))

    # Step 5: the ten players on every action.
    floor = on_floor.place(log, spells, box.periods or log.periods)
    if rotation is not None:
        apart = on_floor.seconds_apart(from_feed, rotation)
        said = {"seconds_apart": apart, "changes_with_no_substitution": floor.unmatched}
        tables.checks.append(
            Check("spells_agree", apart <= on_floor.SLACK, {k: v for k, v in said.items() if v} or None)
        )
    off_floor = hand.waive_actions(corrections.ON_FLOOR, floor.off_floor)
    accepted = [number for number in floor.off_floor if number not in off_floor]
    tables.checks.append(
        Check(
            corrections.ON_FLOOR,
            not off_floor,
            off_floor[:SPELLED_OUT] or ({"waived": accepted} if accepted else None),
        )
    )
    if off_floor:
        tables.hold(
            ON_FLOOR_STEP,
            "A player shoots, rebounds, fouls or loses the ball while off the floor: "
            + _actions(off_floor)
            + ".",
        )

    # Step 6: possessions and chances.
    built = possessions.build(log, floor, home, away)
    alternate = box_test.alternation(built, hand)
    tables.checks.append(alternate)
    if not alternate.ok:
        breaks = alternate.detail["breaks_at_actions"]
        where = f": {_actions(breaks, alternate.detail['breaks'])}" if breaks else ""
        tables.hold(
            POSSESSIONS_STEP, f"Possessions don't alternate between the teams within a period{where}."
        )

    # Step 7: stints.
    made = stints.build(log, floor, built, home)
    tables.checks.append(Check("stints", not made.problems, list(made.problems) or None))
    if made.problems:
        tables.hold(
            STINTS_STEP, "A stint has no time and still has possessions: " + "; ".join(made.problems) + "."
        )

    # Step 8: the box score test.
    test = box_test.run(log, built, lines, hand)
    tables.checks += test
    tables.checks += box_test.notes(built)
    if stats is not None:
        tables.checks.append(box_test.scoring_plays(log, stats))
    failed = [*failed_before, *(check.name for check in test if not check.ok)]
    if failed:
        tables.hold(BOX_SCORE_TEST_STEP, "The box score test fails: " + ", ".join(failed) + ".")

    # Step 9: the rows.
    if tables.held_at_step is None:
        _rows(tables, log, floor, built, made, home, away)
    return tables


def _actions(numbers: list[int], count: int | None = None) -> str:
    """The first few of some actions by number, and how many more there are."""
    more = (len(numbers) if count is None else count) - SPELLED_OUT
    spelled = ", ".join(str(number) for number in numbers[:SPELLED_OUT])
    return f"actions {spelled}" + (f" and {more} more" if more > 0 else "")


def _rows(
    tables: EventTables, log: EventLog, floor: Floor, built: Built, made: Stints, home: int, away: int
) -> None:
    game_id = log.game_id

    def stint_id(stretch: int) -> str | None:
        place = made.stint_of[stretch]
        return None if place is None else numbered(game_id, made.stints[place].seq)

    for stint in made.stints:
        this = numbered(game_id, stint.seq)
        tables.stints.append(
            (
                this,
                game_id,
                stint.seq,
                stint.start_seconds,
                stint.end_seconds,
                list(stint.home),
                list(stint.away),
                stints.lineup_key(stint.home),
                stints.lineup_key(stint.away),
                stint.home_possessions,
                stint.away_possessions,
                stint.home_points,
                stint.away_points,
                stint.start_margin,
            )
        )
        for team_id, five in ((home, stint.home), (away, stint.away)):
            tables.stint_players += [
                (this, game_id, player_id, team_id, team_id == home) for player_id in five
            ]

    for seq, possession in enumerate(built.possessions, start=1):
        this = numbered(game_id, seq)
        tables.possessions.append(
            (
                this,
                game_id,
                stint_id(possession.stretch),
                possession.period,
                possession.start_seconds,
                possession.end_seconds,
                possession.offense_team_id,
                possession.defense_team_id,
                possession.start_type,
                possession.end_type,
                possession.points,
                possession.fga,
                possession.fg3a,
                possession.fta,
                possession.oreb,
                possession.tov,
                possession.start_margin,
                possession.is_defense_in_bonus,
            )
        )
        for order, chance in enumerate(possession.chances, start=1):
            tables.chances.append(
                (
                    f"{this}-{order}",
                    this,
                    game_id,
                    stint_id(chance.stretch),
                    order,
                    chance.start_seconds,
                    chance.end_seconds,
                    chance.start_type,
                    chance.end_type,
                    chance.player_id,
                    chance.zone,
                    chance.shot_value,
                    chance.is_made,
                    chance.is_shooting_foul,
                    chance.turnover_type,
                    chance.assist_player_id,
                    chance.block_player_id,
                    chance.steal_player_id,
                    chance.foul_player_id,
                    list(chance.other_foul_actions),
                    chance.fta,
                    chance.ftm,
                    chance.rebound_type,
                    chance.rebound_player_id,
                    chance.is_sub_during_fts,
                    chance.is_heave,
                )
            )

    for event, stretch, possession_place in zip(
        log.events, floor.stretch_of, built.possession_of, strict=True
    ):
        tables.events.append(
            (
                game_id,
                event.action_number,
                event.order_number,
                event.period,
                event.clock_seconds,
                event.elapsed_seconds,
                event.wall_clock_at,
                event.team_id,
                event.action_type,
                event.sub_type,
                list(event.qualifiers),
                event.player_id,
                event.assist_player_id,
                event.block_player_id,
                event.steal_player_id,
                event.foul_drawn_player_id,
                event.official_id,
                event.x_ft,
                event.y_ft,
                event.area,
                event.shot_distance_ft,
                event.shot_value,
                event.is_made,
                event.home_score,
                event.away_score,
                None if possession_place is None else numbered(game_id, possession_place + 1),
                stint_id(stretch),
                event.description,
                json.dumps(event.extra, sort_keys=True),
            )
        )
