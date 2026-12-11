"""Step 2.1c scored: what a coach does with a player who fouls, and the minutes it costs him.

The design is in the Minutes and rotation tab, under "Order of building". Step 2.1c is scored by
minutes after early fouls against actual. What was chosen here is in
docs/decisions/2026-12-11-foul-trouble.md.

For each team of each finished game the context is built at the run's cutoff, and the game is then
followed along **the fouls that were called**: the simulator will draw its own, and this scores
what the model does given one. The players in uniform are those who were available in the box
score, as in the rotations' backtest.

**Whether he sat.** Every personal foul of regulation charged to a player on the floor, his second
to his fifth, with two half-minute steps of its period left, is a row: the share the table (E6)
has for that foul, period and time left, against whether he was off the floor two steps later. The
reference is one share for every row, the league's over all such fouls as the same table has it.

**The minutes after.** A foul is in trouble where it runs ahead of the period: a second in the
first quarter, a third by the half, a fourth by the end of the third, a fifth at any time. For
each, the player's minutes in the rest of the period are set beside what the templates give him,
alone and with the benching played. The templates are those that have him on the floor at the
foul, since he was. With the chance that he is benched he sits until he is due back, and with the
rest he plays what the templates have.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

import duckdb

from swish.backtest.benching import MinutesPlayed
from swish.backtest.draws import Draw, Expected
from swish.backtest.rotation import TeamGame, walked
from swish.backtest.walk import REGULAR_SEASON
from swish.features import Registry
from swish.features.fouls import COUNTED, PERIOD_STEPS, PERIODS, FoulTrouble, cell_of, fouls_counted
from swish.models.errors import RotationError
from swish.models.foul_trouble import Trouble, chance_of_sitting, trouble_of
from swish.models.rotation import STEPS_A_MINUTE, Templates, templates_for

_ORDINALS = ("first", "second", "third", "fourth", "fifth")


def foul_of(number: int, period: int) -> str:
    """Which of a player's fouls and the quarter it was called in, in words."""
    return f"{_ORDINALS[number - 1]} foul in the {_ORDINALS[period - 1]} quarter"


def in_trouble(number: int, period: int) -> bool:
    """Whether a foul runs ahead of the period: a second in the first quarter, a third by the
    half, a fourth by the end of the third, and a fifth at any time."""
    return number > period or number == COUNTED


# Every foul and quarter a row can be in, and those of them that are in trouble.
FOULS = tuple(foul_of(number, period) for number in range(2, COUNTED + 1) for period in range(1, PERIODS + 1))
TROUBLE = tuple(
    foul_of(number, period)
    for period in range(1, PERIODS + 1)
    for number in range(2, COUNTED + 1)
    if in_trouble(number, period)
)


@dataclass
class Troubled:
    """What a walk of the fouls gives.

    ``sat`` has the table's share for each foul as a ``Draw``'s players and the one league share
    as its league, and ``by_foul`` how often a player was expected to sit and how often he did, by
    ``foul_of``. ``after`` has, for each foul in trouble by ``foul_of``, the player's minutes in
    the rest of the period: what he played, what the templates alone gave him and what they gave
    him with the benching played.

    ``teams`` counts the team-games scored, ``without_stints`` those with no whole rotation
    loaded, ``without_table`` those whose context had no table of E6, and ``without_library``
    those the templates couldn't be made for, which are left out of the minutes only.
    """

    run: str
    sat: Draw = field(default_factory=Draw)
    by_foul: dict[str, Expected] = field(default_factory=lambda: {name: Expected() for name in FOULS})
    after: dict[str, MinutesPlayed] = field(
        default_factory=lambda: {name: MinutesPlayed() for name in TROUBLE}
    )
    games: int = 0
    dates: int = 0
    teams: int = 0
    without_stints: int = 0
    without_table: int = 0
    without_library: int = 0


def minutes_after(
    templates: Templates, trouble: Trouble, place: int, number: int, step: int
) -> tuple[float, float]:
    """What a team's templates give a player in the rest of a period after a foul at a step, in
    minutes: alone, and with the benching played. The templates are those with him on the floor
    at the step, each by its weight, and all of them where none has him on."""
    on = (templates.fives == place).any(axis=2)
    weights = templates.weights * on[:, step]
    if weights.sum() <= 0:
        weights = templates.weights
    weights = weights / weights.sum()
    end = (step // PERIOD_STEPS + 1) * PERIOD_STEPS
    back = min(int(trouble.back[step]), end)
    alone = float(weights @ on[:, step + 1 : end].sum(axis=1))
    once_back = float(weights @ on[:, back:end].sum(axis=1))
    chance = chance_of_sitting(trouble, number, step)
    return alone / STEPS_A_MINUTE, ((1.0 - chance) * alone + chance * once_back) / STEPS_A_MINUTE


def score_team(troubled: Troubled, one: TeamGame, table: FoulTrouble, trouble: Trouble) -> None:
    """Score one team's game: whether each player who fouled sat, and his minutes after."""
    assert one.played is not None
    counted = [row for row in fouls_counted(one.played, one.fouls) if row[1] >= 2]
    for _, number, step, sat in counted:
        _, period, band = cell_of(number, step)
        share = table.sat[number - 1][period][band]
        troubled.sat.add(
            one.day, share if sat else 1.0 - share, table.overall if sat else 1.0 - table.overall
        )
        troubled.by_foul[foul_of(number, period + 1)].add(share, table.overall, sat)
    troubled.teams += 1
    early = [row for row in counted if in_trouble(row[1], row[2] // PERIOD_STEPS + 1)]
    if not early:
        return
    player_ids = sorted({*one.in_uniform, *(player_id for five in one.played for player_id in five)})
    try:
        templates = templates_for(one.context, one.team_id, player_ids, [True] * len(player_ids))
    except RotationError:
        troubled.without_library += 1
        return
    for player_id, number, step, _ in early:
        end = (step // PERIOD_STEPS + 1) * PERIOD_STEPS
        played = sum(player_id in five for five in one.played[step + 1 : end]) / STEPS_A_MINUTE
        alone, benched = minutes_after(templates, trouble, player_ids.index(player_id), number, step)
        troubled.after[foul_of(number, step // PERIOD_STEPS + 1)].add(played, alone, benched)


def walk_fouls(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Troubled:
    """Score what each team of the finished games from ``first`` to ``last`` did with a player
    who fouled, date by date, each from its game's context at the run's cutoff.

    ``db`` is a connection from ``swish.db.read_copy``, and the registry one from
    ``rotation_registry`` with E6 beside the rotations.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    troubled = Troubled(run)
    for team_games in walked(db, first, last, run, registry, season_types=season_types, holdout=holdout):
        for one in team_games:
            table = one.context.table("E6", FoulTrouble)
            trouble = trouble_of(one.context)
            if one.played is None:
                troubled.without_stints += 1
            elif table is None or trouble is None:
                troubled.without_table += 1
            else:
                score_team(troubled, one, table, trouble)
        troubled.games += len(team_games) // 2
        troubled.dates += 1
    return troubled
