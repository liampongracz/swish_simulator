"""Group A of the catalog: availability. Who is on the team tonight and how likely each is to play.

The design is in the Models tab, under "Part 1: who plays". The choices it left open are in
docs/decisions/2026-12-05-who-plays.md.

Built so far: A1, and A2 as the league's rate for each injury status, which is step 1.2a. The reason,
the hours until the tip and the status's history come with step 1.2b, each player's and team's own
adjustment and back-to-back rest (A4) with 1.2c, and A5 and A6 after them.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime

from swish.common import runs
from swish.features import fits, queries
from swish.features.arithmetic import Estimate, shrink, tally
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day

# A player's status going into a game. The first five are the injury report's own words for a player
# it lists. The other three are for a player it doesn't list: his team filed and left him off, his
# team hasn't filed yet, or no report that covers the game's date has been printed.
OUT, DOUBTFUL, QUESTIONABLE, PROBABLE, AVAILABLE = "out", "doubtful", "questionable", "probable", "available"
NOT_LISTED, NOT_SUBMITTED, NO_REPORT = "not_listed", "not_submitted", "no_report"
STATUSES = (OUT, DOUBTFUL, QUESTIONABLE, PROBABLE, AVAILABLE, NOT_LISTED, NOT_SUBMITTED, NO_REPORT)

# The chance of playing is learned from this season's games and last season's.
SEASONS = 2

Listing = tuple[int, int, str, str | None, datetime | None]


def _statuses(asked: Asked) -> list[Listing]:
    """Each rostered player's team, status, reason category and report time for this game. One
    statement answers for every game of the date, since a reader is usually asked for all of them."""
    day = asked.game.game_date
    by_game = asked.known.once(
        ("injury statuses", day), lambda: asked.known.rows(queries.INJURY_STATUSES, [day])
    )
    return [
        (team_id, player_id, status, reason, report_at)
        for game_id, team_id, player_id, status, reason, report_at in by_game
        if game_id == asked.game.game_id
    ]


@feature("A1")
def injury_status(asked: Asked) -> Iterator[Value]:
    """Injury status: what the latest injury report at or before the cutoff says of each player on
    the two rosters.

    ``status`` is one of ``STATUSES``. ``reason_category`` is given for a player the report lists,
    and is missing where his reason fits no category. ``report_age_hours`` is how long before the
    cutoff that report was printed, and is missing with no report.
    """
    listings = _statuses(asked)
    report_at = next((printed for *_, printed in listings), None)
    age = None if report_at is None else (asked.cutoff - report_at).total_seconds() / 3600
    yield asked.value("report_age_hours", age)
    for team_id, player_id, status, reason, _ in listings:
        yield asked.value("status", text=status, team_id=team_id, player_id=player_id)
        if status in (OUT, DOUBTFUL, QUESTIONABLE, PROBABLE, AVAILABLE):
            yield asked.value("reason_category", text=reason, team_id=team_id, player_id=player_id)


@dataclass(frozen=True)
class Rates:
    """How often a player was available, in the league and by status, with the number of
    player-games behind the league's rate."""

    league: float | None
    players: int
    by_status: Mapping[str, Estimate]

    def of(self, status: str) -> Estimate | None:
        """The rate for one status, or None with no past game to learn from. A status nobody has had
        is at the league's rate."""
        return self.by_status.get(status)


def _fit_rates(asked: Asked) -> Rates:
    """Count, over the past games, how often a player with each status was available.

    A past game is read as it stood at each of the three runs' cutoffs, so the rate of a status is
    over the mornings, the afternoons and the minutes before the tip alike. Each rate is pulled
    toward the league's by k players.
    """
    season, k = asked.game.season, fits.penalty_of(asked)
    game_ids: list[str] = []
    names: list[str] = []
    cutoffs: list[datetime] = []
    for game_id, game_date, tip_at in asked.known.rows(
        queries.GAMES_TO_LEARN_WHO_PLAYED, [season - SEASONS + 1, season, refit_day(asked.cutoff)]
    ):
        for run in runs.RUNS:
            game_ids.append(game_id)
            names.append(run)
            cutoffs.append(runs.cutoff_of(run, game_date, tip_at))
    players: dict[str, int] = dict.fromkeys(STATUSES, 0)
    available: dict[str, int] = dict.fromkeys(STATUSES, 0)
    # A statement can't tell the type of an empty list, and with no game there is nothing to count.
    counted = asked.known.rows(queries.WHO_PLAYED_BY_STATUS, [game_ids, names, cutoffs]) if game_ids else []
    for _, status, count, were_available in counted:
        players[status] += count
        available[status] += were_available
    everyone = tally([sum(available.values())], [sum(players.values())])
    league = everyone.rate
    by_status: dict[str, Estimate] = {}
    for status in STATUSES:
        shrunk = shrink(tally([available[status]], [players[status]]), league, k)
        if shrunk is not None:
            by_status[status] = Estimate(
                round(shrunk.rate, fits.DECIMALS), round(shrunk.sample, fits.DECIMALS)
            )
    return Rates(
        None if league is None else round(league, fits.DECIMALS), int(everyone.opportunities), by_status
    )


@feature("A2", needs=("A1",))
def chance_of_playing(asked: Asked) -> Iterator[Value]:
    """Chance of playing: the probability that each player on the two rosters is available tonight.

    At this step it is the league's rate for the player's injury status: of the players who had that
    status going into a past game, the share who then played or sat by the coach's decision. It is
    refitted each Monday on the games before it. ``league_chance`` is the rate over every player
    whatever his status, which is what the step is scored against.
    """
    rates = fits.fitted_once(asked, _fit_rates)
    yield asked.value(
        "league_chance", rates.league, sample=rates.players if rates.league is not None else None
    )
    for listed in asked.built["A1"]:
        if listed.name != "status" or listed.text is None:
            continue
        rate = rates.of(listed.text)
        yield asked.value(
            "chance",
            None if rate is None else rate.rate,
            team_id=listed.team_id,
            player_id=listed.player_id,
            sample=None if rate is None else rate.sample,
        )
