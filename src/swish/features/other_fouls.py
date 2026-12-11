"""C6 of the catalog at stage 2, and what D7 reads for its other half: the fouls that aren't on a
shot.

The design is in the Possession model tab, under "The draws": the tenth is the "non-shooting
fouls during the chance, who commits them and who draws them", which starts from the fouls drawn
(C6) and committed (D7). What was chosen here is in docs/decisions/2026-12-11-other-fouls.md.

**A foul that isn't on a shot** is a personal foul of the team without the ball that the feed
doesn't call a shooting foul: a reach, a hold, a loose-ball foul by the defense, a take foul. An
offensive foul is the offense's own and is in the turnovers, and a double foul gives nobody
anything. It is counted from the reader's view of fouls, with the five on the floor of each side
from the stint the foul was called in.

**A rate is for each chance on the floor.** C6 is the fouls a player drew over the chances his
team had while he was on the floor, and D7's other half the fouls he was charged with over the
chances the opponents had. A chance is any but a heave or one in garbage time, whoever ended it
or nobody: a foul in the penalty ends one at the line. Each is this season's, the newest game
counting most, pulled toward last season's, which is pulled toward the league's for one of five.

**An offensive foul** is a turnover without a steal for the player who committed it, and a
personal foul. D7's third part is the share of a player's turnovers without a steal that were his
offensive fouls, counted from the fouls themselves and pulled toward the league's share.

**The league's numbers**, as of the latest Monday over this season and last, are given with C6 for
the model (``swish.models.other_fouls``): how often a chance has such a foul, how often a chance
ends at the line with no shooting foul, as in the penalty, and how often it ends with the
offense's own foul.
"""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from swish.features import fits, queries
from swish.features.arithmetic import Estimate, Tally, games_ago, layered, recency_weights, tally
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.offense import ON_THE_FLOOR, PRIOR_K, SEASONS, garbage_time_rule, given_rate, over

# How much of the five's rates, set against the league's, moves the chance of a foul: 0 is none of
# it and 1 all of it. It is the model's number, given with the feature that it weighs.
LINEUP_WEIGHT = "lineup_weight"
DRAWN_RATE = "other_foul_drawn_rate"
CHARGED_RATE = "other_foul_rate"
OFFENSIVE_SHARE = "offensive_foul_share"


@dataclass(frozen=True)
class FoulNight:
    """One game a player played: the chances his team had while he was on the floor and the fouls
    not on a shot he drew in them, the chances the opponents had and those he was charged with,
    and the turnovers without a steal he was charged with and his offensive fouls."""

    season: int
    offense: int
    drawn: int
    defense: int
    charged: int
    lost: int
    offensive: int


def nights_of_the_day(asked: Asked) -> dict[str, dict[tuple[int, int], list[FoulNight]]]:
    """Every rostered player of each game of tonight's date with the games he played of this
    season and last, oldest first, by game and then by team and player. One statement answers for
    every game of the date, and for C6 and D7 both."""
    day = asked.game.game_date

    def read() -> dict[str, dict[tuple[int, int], list[FoulNight]]]:
        tonight = [game_id for (game_id,) in asked.known.rows(queries.GAMES_ON, [day])]
        found: defaultdict[str, dict[tuple[int, int], list[FoulNight]]] = defaultdict(dict)
        for game_id, team_id, player_id, season, *counts in asked.known.rows(
            queries.OTHER_FOULS_OF_ROSTERS, [tonight, *garbage_time_rule()]
        ):
            mine = found[game_id].setdefault((team_id, player_id), [])
            if season is not None:
                mine.append(FoulNight(season, *(int(count or 0) for count in counts)))
        return dict(found)

    return asked.known.once(("other fouls of rosters", day), read)


@dataclass(frozen=True)
class LeagueFouls:
    """The league's chances over this season and last, as of a Monday, and the fouls in them: how
    many chances there were, how many ended at the line with no shooting foul, how many with the
    offense's own foul, and how many were turnovers without a steal charged to a player. Then how
    many fouls not on a shot there were, how many have a player of the offense named as drawing
    them and how many were charged to one of the five on defense, and how many offensive fouls
    there were."""

    chances: int
    at_the_line: int
    own_fouls: int
    dead_turnovers: int
    fouls: int
    drawn: int
    charged: int
    offensive: int


def league_fouls(asked: Asked) -> LeagueFouls:
    """The league's counts, as of the latest Monday."""
    season = asked.game.season

    def read() -> LeagueFouls:
        parameters = [season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule()]
        ((*chances,),) = asked.known.rows(queries.LEAGUE_OTHER_CHANCES, parameters)
        ((*fouls,),) = asked.known.rows(queries.LEAGUE_OTHER_FOULS, parameters)
        return LeagueFouls(*(int(count or 0) for count in (*chances, *fouls)))

    return asked.known.weekly(("league other fouls", season), read)


def rates_on_the_floor(
    asked: Asked,
    name: str,
    league: float | None,
    counts: tuple[str, str],
    ks: tuple[float, float],
) -> Iterator[Value]:
    """One rate for every player on either roster: what he was credited with over his chances on
    the floor in this season's games, the newest counting most, pulled toward his rate last season
    by the second of ``ks``, which is pulled toward the league's by the first. ``counts`` names
    the two counts of a night: his credits and his chances."""
    credited, chances = counts
    season = asked.game.season
    players = nights_of_the_day(asked).get(asked.game.game_id, {})
    for (team_id, player_id), nights in sorted(players.items()):
        before = [night for night in nights if night.season == season - 1]
        now = [night for night in nights if night.season == season]
        weights = recency_weights(
            games_ago([night.season for night in now], season), asked.settings.half_life_games
        )
        last = _tallied(before, credited, chances)
        this = _tallied(now, credited, chances, weights)
        rate: Estimate | None = layered(league, [(last, ks[0]), (this, ks[1])])
        yield given_rate(asked, name, rate, team_id, player_id)


def _tallied(
    nights: Sequence[FoulNight], credited: str, chances: str, weights: Sequence[float] | None = None
) -> Tally:
    return tally(
        [getattr(night, credited) for night in nights], [getattr(night, chances) for night in nights], weights
    )


def _rounded(number: float | None) -> float | None:
    return None if number is None else round(number, fits.DECIMALS)


@feature("C6", tuned=(PRIOR_K, LINEUP_WEIGHT))
def other_fouls_drawn(asked: Asked) -> Iterator[Value]:
    """Other fouls drawn (C6): how often a player draws a foul that isn't on a shot while his team
    has the ball.

    ``other_foul_drawn_rate`` is given for every player on either roster: the fouls not on a shot
    that he drew over the chances his team had while he was on the floor, in this season's games,
    the newest counting most, pulled toward his rate last season by k chances. Last season's is
    pulled toward the league's by ``prior_k``. The sample is the chances behind it, the priors'
    among them.

    The game has the league's numbers over this season and last: ``league_other_foul_drawn_rate``,
    the fouls with a player of the offense named as drawing them over five times the chances;
    ``league_other_fouls``, such fouls for each chance; ``league_at_the_line``, the share of
    chances that ended at the line with no shooting foul, as in the penalty; and
    ``league_own_fouls``, the share that ended with the offense's own foul. With them is
    ``lineup_weight``, how much of the five's rates against the league's the model moves the
    chance of a foul by. A rate is missing before the league has had a chance.
    """
    totals = league_fouls(asked)
    league = over(totals.drawn, ON_THE_FLOOR * totals.chances)
    yield asked.value("league_other_foul_drawn_rate", _rounded(league))
    yield asked.value("league_other_fouls", _rounded(over(totals.fouls, totals.chances)))
    yield asked.value("league_at_the_line", _rounded(over(totals.at_the_line, totals.chances)))
    yield asked.value("league_own_fouls", _rounded(over(totals.own_fouls, totals.chances)))
    yield asked.value(LINEUP_WEIGHT, asked.tuned(LINEUP_WEIGHT))
    ks = (asked.tuned(PRIOR_K), fits.penalty_of(asked))
    yield from rates_on_the_floor(asked, DRAWN_RATE, league, ("drawn", "offense"), ks)
