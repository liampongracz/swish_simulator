"""Group A of the catalog: availability. Who is on the team tonight and how likely each is to play.

The design is in the Models tab, under "Part 1: who plays". The choices it left open are in
docs/decisions/2026-12-05-who-plays.md.

Built so far: A1, and A2 as a penalized logistic regression that starts from the league's rate for
each injury status and adds the reason, the time until the tip and the status's history. That is
steps 1.2a and 1.2b. Each player's and each team's own adjustment and back-to-back rest (A4) come
with 1.2c, and A5 and A6 after them.

One statement gives a player's status and history, for tonight's game and for the past games the
chance is fitted on. A fit and a projection that read a player differently would be wrong in a way no
test of either alone would show.
"""

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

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
LISTED = (OUT, DOUBTFUL, QUESTIONABLE, PROBABLE, AVAILABLE)
STATUSES = (*LISTED, NOT_LISTED, NOT_SUBMITTED, NO_REPORT)

# The chance of playing is learned from this season's games and last season's.
SEASONS = 2
# How long before the tip a moment is, in three bands: within the hour, as the pre-tip run is; one to
# six hours, as the afternoon run is; and longer, as the morning run of an evening game is.
WITHIN_THE_HOUR, HOURS_AHEAD, HALF_A_DAY_AHEAD = "within_1h", "1h_to_6h", "over_6h"
_HOURS_AHEAD_FROM, _HALF_A_DAY_FROM = 1.0, 6.0
# The games a player has missed in a row, in bands. Past the last band's start they count alike.
_MISSED_BANDS = ((1, "1_to_2"), (3, "3_to_9"), (10, "10_or_more"))
MISSED_CAP = _MISSED_BANDS[-1][0]
# A player played through a listing if the game he did it in was within this many days.
LOOKBACK_DAYS = 30
# The name a game is asked about under at its tip, as the statement knows it, and at tonight's cutoff.
_AT_TIP, _NOW = "tip", "now"
# The switches of the regression's three groups of terms, by their names in the registry. One that
# is 0 leaves its terms out, and the chance falls back on what is left.
REASON, HOURS, HISTORY = "use_reason", "use_hours", "use_history"


def ahead_of(moment: datetime, tip_at: datetime | None) -> str | None:
    """The band of how long before the tip a moment is, or None for a game with no tip time."""
    if tip_at is None:
        return None
    hours = (tip_at - moment).total_seconds() / 3600
    if hours < _HOURS_AHEAD_FROM:
        return WITHIN_THE_HOUR
    return HOURS_AHEAD if hours < _HALF_A_DAY_FROM else HALF_A_DAY_AHEAD


def missed_band(games_missed: int) -> str | None:
    """The band of a number of games missed in a row, or None for none."""
    return next((name for start, name in reversed(_MISSED_BANDS) if games_missed >= start), None)


@dataclass(frozen=True)
class Standing:
    """What is known of one player going into one game: what the report says of him and what he did
    in the games before."""

    status: str
    reason: str | None = None
    games_missed: int = 0
    played_through: bool = False

    def terms(self, ahead: str | None, uses: Mapping[str, bool]) -> list[fits.Term]:
        """The regression's terms this player has, of the groups in use. Every term is of his status,
        since what a reason or a wait means depends on it."""
        terms: list[fits.Term] = []
        if uses[REASON] and self.status in LISTED and self.reason is not None:
            terms.append(("reason", self.status, self.reason))
        if uses[HOURS] and ahead is not None:
            terms.append(("ahead", self.status, ahead))
        if uses[HISTORY]:
            band = missed_band(self.games_missed)
            if band is not None:
                terms.append(("missed", self.status, band))
            if self.played_through:
                terms.append(("played_through", self.status))
        return terms


def _tips(asked: Asked, first_season: int, before: date) -> list[tuple[str, date, datetime]]:
    """The finished games from a season on that were played before a day, each with its date and tip."""
    rows = asked.known.rows(queries.GAMES_BEFORE, [first_season, asked.game.season, before])
    return [(game_id, game_date, tip_at) for game_id, game_date, tip_at in rows]


@dataclass(frozen=True)
class _Rostered:
    """One player on a roster tonight: his team, his standing and the time of the report it is from."""

    team_id: int
    player_id: int
    standing: Standing
    report_at: datetime | None


def _tonight(asked: Asked) -> list[_Rostered]:
    """Every rostered player of tonight's game. One statement answers for every game of the date,
    since a reader is usually asked for all of a night's games."""
    day, season = asked.game.game_date, asked.game.season

    def read() -> dict[str, list[_Rostered]]:
        tonight = [game_id for (game_id,) in asked.known.rows(queries.GAMES_ON, [day])]
        game_ids, labels, moments = list(tonight), [_NOW] * len(tonight), [asked.cutoff] * len(tonight)
        # The games a player may have played last, each as the report stood at its tip.
        for game_id, game_date, tip_at in _tips(asked, season, day):
            if game_date >= day - timedelta(days=LOOKBACK_DAYS):
                game_ids.append(game_id)
                labels.append(_AT_TIP)
                moments.append(tip_at)
        found: defaultdict[str, list[_Rostered]] = defaultdict(list)
        for game_id, team_id, player_id, status, reason, report_at, missed, through in asked.known.rows(
            queries.STATUS_AND_HISTORY, [game_ids, labels, moments, [""] * len(game_ids), LOOKBACK_DAYS]
        ):
            standing = Standing(status, reason, int(missed), bool(through))
            found[game_id].append(_Rostered(team_id, player_id, standing, report_at))
        return dict(found)

    return asked.known.once(("status and history", day), read).get(asked.game.game_id, [])


@feature("A1")
def injury_status(asked: Asked) -> Iterator[Value]:
    """Injury status: what the latest injury report at or before the cutoff says of each player on
    the two rosters, and what he did in the games before.

    ``status`` is one of ``STATUSES``. ``reason_category`` is given for a player the report lists,
    and is missing where his reason fits no category. ``games_missed`` is how many of his games in a
    row he wasn't available for going into this one, and ``played_through`` is 1 if he was available
    in his last game with the final report before it listing him as doubtful, questionable or
    probable. ``report_age_hours`` is how long before the cutoff the report was printed, and is
    missing with no report.
    """
    players = _tonight(asked)
    report_at = players[0].report_at if players else None
    age = None if report_at is None else (asked.cutoff - report_at).total_seconds() / 3600
    yield asked.value("report_age_hours", age)
    for player in players:
        standing, team_id, player_id = player.standing, player.team_id, player.player_id
        yield asked.value("status", text=standing.status, team_id=team_id, player_id=player_id)
        if standing.status in LISTED:
            yield asked.value("reason_category", text=standing.reason, team_id=team_id, player_id=player_id)
        yield asked.value("games_missed", standing.games_missed, team_id=team_id, player_id=player_id)
        yield asked.value(
            "played_through", float(standing.played_through), team_id=team_id, player_id=player_id
        )


# One group of players alike in everything the chance is fitted on, with how many they were and how
# many of them were available.
Counted = tuple[str, Standing, int, int]


def _counted(asked: Asked) -> list[Counted]:
    """Count, over the past games, how often players alike in everything were available.

    A past game is read as it stood at each of the three runs' cutoffs, so a player-game is counted
    three times, each with the status he had then and how long before the tip it was. Each game is
    also read at its tip, for the status a player went into his last game with. The counts don't
    depend on the feature's settings, so every setting of a week shares them.
    """
    season = asked.game.season

    def read() -> list[Counted]:
        game_ids: list[str] = []
        labels: list[str] = []
        moments: list[datetime] = []
        ahead: list[str] = []
        for game_id, game_date, tip_at in _tips(asked, season - SEASONS + 1, refit_day(asked.cutoff)):
            for run in runs.RUNS:
                cutoff = runs.cutoff_of(run, game_date, tip_at)
                game_ids.append(game_id)
                labels.append(run)
                moments.append(cutoff)
                ahead.append(ahead_of(cutoff, tip_at) or "")
            game_ids.append(game_id)
            labels.append(_AT_TIP)
            moments.append(tip_at)
            ahead.append("")
        if not game_ids:
            # A statement can't tell the type of an empty list, and with no game there is nothing to count.
            return []
        return [
            (band, Standing(status, reason, int(missed), bool(through)), int(players), int(available))
            for band, status, reason, missed, through, players, available in asked.known.rows(
                queries.WHO_PLAYED, [game_ids, labels, moments, ahead, LOOKBACK_DAYS, MISSED_CAP]
            )
        ]

    return asked.known.weekly(("who played", season), read)


@dataclass(frozen=True)
class Chances:
    """What a fit gives: how often a player was available in the league and by status, with the
    number of player-games behind the league's rate, and the effect of each term on the log odds."""

    league: float | None
    players: int
    by_status: Mapping[str, Estimate]
    effects: Mapping[fits.Term, float]

    def of(self, standing: Standing, terms: Sequence[fits.Term]) -> Estimate | None:
        """The chance for one player, with the players of his status behind it, or None with no past
        game to learn from. With no term in use it is his status's rate as counted."""
        base = self.by_status.get(standing.status)
        if base is None or not terms:
            return base
        odds = fits.log_odds(base.rate) + sum(self.effects.get(term, 0.0) for term in terms)
        return Estimate(round(fits.chance_of(odds), fits.DECIMALS), base.sample)


def _uses(asked: Asked) -> dict[str, bool]:
    return {name: asked.tuned(name) != 0 for name in (REASON, HOURS, HISTORY)}


def _fit(asked: Asked) -> Chances:
    """The league's rate for each status, pulled toward the league's over all by k players, and from
    there a regression on the terms in use.

    The regression starts each player at his status's rate and fits what the terms add. A term's
    effect is pulled toward nothing about as hard as k players of its status would pull a rate.
    """
    k, uses, counted = fits.penalty_of(asked), _uses(asked), _counted(asked)
    players: dict[str, int] = dict.fromkeys(STATUSES, 0)
    available: dict[str, int] = dict.fromkeys(STATUSES, 0)
    for _, standing, count, were_available in counted:
        players[standing.status] += count
        available[standing.status] += were_available
    everyone = tally([sum(available.values())], [sum(players.values())])
    league = everyone.rate
    by_status: dict[str, Estimate] = {}
    for status in STATUSES:
        shrunk = shrink(tally([available[status]], [players[status]]), league, k)
        if shrunk is not None:
            by_status[status] = Estimate(
                round(shrunk.rate, fits.DECIMALS), round(shrunk.sample, fits.DECIMALS)
            )

    rows = [standing.terms(band or None, uses) for band, standing, _, _ in counted]
    spread = {
        status: fits.held(rate.rate) * (1.0 - fits.held(rate.rate)) for status, rate in by_status.items()
    }
    penalties = {term: k * spread[term[1]] for row in rows for term in row}
    effects = fits.logistic(
        rows,
        [were_available for *_, were_available in counted],
        [count for _, _, count, _ in counted],
        [fits.log_odds(by_status[standing.status].rate) for _, standing, _, _ in counted],
        penalties,
    )
    return Chances(
        None if league is None else round(league, fits.DECIMALS),
        int(everyone.opportunities),
        by_status,
        effects,
    )


@feature("A2", needs=("A1",), tuned=(REASON, HOURS, HISTORY))
def chance_of_playing(asked: Asked) -> Iterator[Value]:
    """Chance of playing: the probability that each player on the two rosters is available tonight,
    which is that he plays or sits by the coach's decision.

    It starts from the league's rate for the player's injury status: of the players who had that
    status going into a past game, the share who were available. A regression then adds what the
    reason, the time until the tip, and the games he has missed and played through say, each where
    the registry has it in use. It is refitted each Monday on the games before it.
    ``league_chance`` is the rate over every player whatever his status, which is what the step is
    scored against.
    """
    chances, uses = fits.fitted_once(asked, _fit), _uses(asked)
    yield asked.value(
        "league_chance", chances.league, sample=chances.players if chances.league is not None else None
    )
    ahead = ahead_of(asked.cutoff, asked.game.tip_at)
    for team_id, player_id, standing in _standings(asked.built["A1"]):
        chance = chances.of(standing, standing.terms(ahead, uses))
        yield asked.value(
            "chance",
            None if chance is None else chance.rate,
            team_id=team_id,
            player_id=player_id,
            sample=None if chance is None else chance.sample,
        )


def _standings(values: Sequence[Value]) -> list[tuple[int | None, int | None, Standing]]:
    """Each player's standing, read back from the values A1 gave."""
    of: defaultdict[tuple[int | None, int | None], dict[str, Value]] = defaultdict(dict)
    for value in values:
        if value.player_id is not None:
            of[value.team_id, value.player_id][value.name] = value
    found = []
    for (team_id, player_id), named in of.items():
        status = named["status"].text
        if status is None:
            continue
        reason = named["reason_category"].text if "reason_category" in named else None
        missed, through = named["games_missed"].number or 0, named["played_through"].number or 0
        found.append((team_id, player_id, Standing(status, reason, int(missed), bool(through))))
    return found
