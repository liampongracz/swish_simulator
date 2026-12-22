"""Group A of the catalog: availability. Who is on the team tonight and how likely each is to play.

The design is in the Models tab, under "Part 1: who plays". The choices it left open are in
docs/decisions/2026-12-05-who-plays.md.

Built so far: A1, A4, and A2 as a penalized logistic regression that starts from the league's rate for
each injury status and adds the reason, the time until the tip, the status's history and the second
night of a back-to-back, with an adjustment of its own for each team and each player on top. That is
steps 1.2a to 1.2c. A3, and A1's share of minutes played through a listing, are part of step 1.3d,
the minutes model's adjustments: the shares are fitted together at the end of this module. A5 is what
the NBA's lineups file says of tonight's game: the five a team has posted and its active list.
A6 is the user's own word on a player: a chance of playing, and whether he starts.
``swish.models.playing`` puts A5 and A6 on the chance of playing, and ``swish.models.starters`` on who
starts.

One statement gives a player's status and history, for tonight's game and for the past games the
chance is fitted on. A fit and a projection that read a player differently would be wrong in a way no
test of either alone would show.
"""

import math
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from swish.common import runs
from swish.features import fits, queries
from swish.features.arithmetic import NOTHING, Estimate, Tally, layered, shrink, tally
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
# The listings that leave a player in doubt. A team and a player each have an adjustment of their own
# for these, since some teams list far more players than others and some players are listed every
# night and always play.
IN_DOUBT = (DOUBTFUL, QUESTIONABLE, PROBABLE)
# The statuses of a player whose team hasn't yet filed for tonight. On the second night of a
# back-to-back a player has his own adjustment under these, for how often he sits such nights out.
# It is for a player who was available for his last game. One who is already missing games is out
# for another reason, and his nights say nothing of rest.
UNFILED = (NOT_SUBMITTED, NO_REPORT)

# The chance of playing is learned from this season's games and last season's.
SEASONS = 2
# How long before the tip a moment is, in three bands: within the hour, as the pre-tip run is; one to
# six hours, as the afternoon run is; and longer, as the morning run of an evening game is.
WITHIN_THE_HOUR, HOURS_AHEAD, HALF_A_DAY_AHEAD = "within_1h", "1h_to_6h", "over_6h"
_HOURS_AHEAD_FROM, _HALF_A_DAY_FROM = 1.0, 6.0
# The games a player has missed in a row, in bands. Past the last band's start they count alike.
_MISSED_BANDS = ((1, "1_to_2"), (3, "3_to_9"), (10, "10_or_more"))
MISSED_CAP = _MISSED_BANDS[-1][0]
# A player's usual minutes on a second night, in bands. Below the first band's start they count alike.
_MINUTES_BANDS = ((24.0, "24_to_31"), (32.0, "32_or_more"))
# A player played through a listing if the game he did it in was within this many days.
LOOKBACK_DAYS = 30
# The name a game is asked about under at its tip, as the statement knows it, and at tonight's cutoff.
_AT_TIP, _NOW = "tip", "now"
# The switches of the fit's groups, by their names in the registry: three groups of the regression's
# terms, each team's adjustment, each player's, and rest on second nights, which is terms of the
# regression and an adjustment for each player. One that is 0 leaves its group out, and the chance
# falls back on what is left.
REASON, HOURS, HISTORY = "use_reason", "use_hours", "use_history"
TEAM, PLAYER, REST = "use_team", "use_player", "use_rest"
SWITCHES = (REASON, HOURS, HISTORY, TEAM, PLAYER, REST)
# The registry's names for how hard each adjustment is pulled toward nothing: by this many of the
# team's or the player's own player-games. They are apart from the feature's k, and from each other,
# because a player has far fewer listings behind him than a status has players, and fewer second
# nights still.
TEAM_K, PLAYER_K, REST_K = "team_k", "player_k", "rest_k"
_GROUPS_OF_TERMS = (REASON, HOURS, HISTORY, REST)
# A3. A player's first games back from an absence are a ramp for this many games, after which his
# minutes are taken as back to his level. The length of an absence counts in bands, each named by the
# first length in it.
RAMP_GAMES = 5
ABSENCE_BANDS = ((queries.RETURN_AFTER, "3_to_5"), (6, "6_to_10"), (11, "11_to_20"), (21, "21_or_more"))
# A player-game counts toward a share of minutes only where the player's level was at least this many
# minutes. Below it a share says little: two minutes against an average of three is two thirds.
LEAST_LEVEL = 10.0
# A1's switch for the share of minutes a player plays through a listing. 0 leaves it out.
LISTING_MINUTES = "listing_minutes"
# A5. A team's posted five is expected from the morning and confirmed about 22 minutes before the tip.
EXPECTED, CONFIRMED = "expected", "confirmed"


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


def minutes_band(usual_minutes: float | None) -> str | None:
    """The band of a player's usual minutes, or None for a player below the first band or with none."""
    if usual_minutes is None:
        return None
    return next((name for start, name in reversed(_MINUTES_BANDS) if usual_minutes >= start), None)


@dataclass(frozen=True)
class Standing:
    """What is known of one player going into one game: what the report says of him, what he did in
    the games before, and whether it is his team's second night of a back-to-back, with the band of
    his usual minutes if it is."""

    status: str
    reason: str | None = None
    games_missed: int = 0
    played_through: bool = False
    second_night: bool = False
    minutes: str | None = None

    @property
    def may_rest(self) -> bool:
        """Whether tonight is one he may be rested for with nothing yet said of it: a second night his
        team hasn't filed for, which he comes into having been available for his last game."""
        return self.second_night and self.status in UNFILED and self.games_missed == 0

    def terms(self, ahead: str | None, uses: Mapping[str, bool]) -> list[fits.Term]:
        """The regression's terms this player has, of the groups in use. Every term is of his status,
        since what a reason or a wait means depends on it.

        The first is one every player of his status has, where any group is in use. Without it the
        players a group gives no term to, such as those on no second night, would be left at their
        status's rate, which is the rate of the players with a term and without one together.
        """
        terms: list[fits.Term] = []
        if any(uses[group] for group in _GROUPS_OF_TERMS):
            terms.append(("status", self.status))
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
        if uses[REST] and self.second_night:
            terms.append(("second_night", self.status))
            if self.minutes is not None:
                terms.append(("second_night_minutes", self.status, self.minutes))
        return terms


def _tips(asked: Asked, first_season: int, before: date) -> list[tuple[str, date, datetime]]:
    """The finished games from a season on that were played before a day, each with its date and tip."""
    rows = asked.known.rows(queries.GAMES_BEFORE, [first_season, asked.game.season, before])
    return [(game_id, game_date, tip_at) for game_id, game_date, tip_at in rows]


@dataclass(frozen=True)
class _Rostered:
    """One player on a roster tonight: his team, his standing, the time of the report it is from, and
    the minutes he has averaged in the season's games he played."""

    team_id: int
    player_id: int
    standing: Standing
    report_at: datetime | None
    usual_minutes: float | None
    games_back: int | None = None
    absence_games: int | None = None
    # Whether he started the last game he played before his last absence.
    started_before: bool = False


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
        for row in asked.known.rows(
            queries.STATUS_AND_HISTORY, [game_ids, labels, moments, [""] * len(game_ids), LOOKBACK_DAYS]
        ):
            game_id, team_id, player_id, status, reason, report_at, missed, through, second, *rest = row
            minutes, back, absence, _, started = rest
            band = minutes_band(minutes) if second else None
            standing = Standing(status, reason, int(missed), bool(through), bool(second), band)
            found[game_id].append(
                _Rostered(team_id, player_id, standing, report_at, minutes, back, absence, bool(started))
            )
        return dict(found)

    return asked.known.once(("status and history", day), read).get(asked.game.game_id, [])


@feature("A1", tuned=(LISTING_MINUTES,))
def injury_status(asked: Asked) -> Iterator[Value]:
    """Injury status: what the latest injury report at or before the cutoff says of each player on
    the two rosters, and what he did in the games before.

    ``status`` is one of ``STATUSES``. ``reason_category`` is given for a player the report lists,
    and is missing where his reason fits no category. ``games_missed`` is how many of his games in a
    row he wasn't available for going into this one, and ``played_through`` is 1 if he was available
    in his last game with the final report before it listing him as doubtful, questionable or
    probable. ``report_age_hours`` is how long before the cutoff the report was printed, and is
    missing with no report.

    ``minutes_share`` is for a player listed as doubtful, questionable or probable: the share of his
    usual minutes a player with his status and reason has played in a game he played through such a
    listing, against what players not listed played. It is fitted across the league each Monday,
    with A3's shares, and given only where the registry has ``listing_minutes`` in use.
    """
    players = _tonight(asked)
    report_at = players[0].report_at if players else None
    age = None if report_at is None else (asked.cutoff - report_at).total_seconds() / 3600
    yield asked.value("report_age_hours", age)
    shares = fits.fitted_once(asked, _fit_shares) if asked.tuned(LISTING_MINUTES) != 0 else None
    for player in players:
        standing, team_id, player_id = player.standing, player.team_id, player.player_id
        yield asked.value("status", text=standing.status, team_id=team_id, player_id=player_id)
        if standing.status in LISTED:
            yield asked.value("reason_category", text=standing.reason, team_id=team_id, player_id=player_id)
        yield asked.value("games_missed", standing.games_missed, team_id=team_id, player_id=player_id)
        yield asked.value(
            "played_through", float(standing.played_through), team_id=team_id, player_id=player_id
        )
        if shares is not None and standing.status in IN_DOUBT:
            share = shares.listing(standing.status, standing.reason)
            yield asked.value(
                "minutes_share",
                None if share is None else share.rate,
                team_id=team_id,
                player_id=player_id,
                sample=None if share is None else share.sample,
            )


@feature("A3")
def return_from_absence(asked: Asked) -> Iterator[Value]:
    """Return from absence: where each player on the two rosters stands after his last absence this
    season of three games in a row or more.

    ``games_back`` is which game back tonight is if he plays: 1 for the first game after the absence,
    and one more for each game since that he was available for. One who has missed three or more
    games going into tonight is in his first game back. ``absence_games`` is how long the absence
    was. Both are given only for a player who has had such an absence.

    ``minutes_share`` is for a player in his first five games back: the share of his minutes before
    the absence that players in the same game back from an absence of about the same length have
    played, against what players not coming back played of theirs. It is a league curve fitted each
    Monday, with A1's shares.

    ``start_share`` is for a player in his first five games back who started the last game he played
    before the absence: the share of such players who started in the same game back from an absence
    of about the same length. A regular back from a long absence often comes off the bench for a
    game or two. It is fitted with the minutes' shares.
    """
    shares = fits.fitted_once(asked, _fit_shares)
    for player in _tonight(asked):
        back, absence = player.games_back, player.absence_games
        if back is None or absence is None:
            continue
        team_id, player_id = player.team_id, player.player_id
        yield asked.value("games_back", back, team_id=team_id, player_id=player_id)
        yield asked.value("absence_games", absence, team_id=team_id, player_id=player_id)
        if back <= RAMP_GAMES:
            share = shares.ramp(absence, back)
            yield asked.value(
                "minutes_share",
                None if share is None else share.rate,
                team_id=team_id,
                player_id=player_id,
                sample=None if share is None else share.sample,
            )
            starts = shares.start(absence, back) if player.started_before else None
            if starts is not None:
                yield asked.value(
                    "start_share", starts.rate, team_id=team_id, player_id=player_id, sample=starts.sample
                )


@feature("A4")
def rest_on_back_to_backs(asked: Asked) -> Iterator[Value]:
    """Rest on back-to-backs: what the chance of playing knows a second night by.

    ``second_night`` is 1 for a team playing the second night of a back-to-back. ``usual_minutes``
    is the minutes a player has averaged in the season's games he played before this one, and is
    missing until he has played one. How often each player has sat out second nights is fitted with
    the chance of playing, as his own adjustment, since it has to be measured against what his
    status already says.
    """
    players = _tonight(asked)
    for team_id in sorted({player.team_id for player in players}):
        second = any(player.standing.second_night for player in players if player.team_id == team_id)
        yield asked.value("second_night", float(second), team_id=team_id)
    for player in players:
        yield asked.value(
            "usual_minutes", player.usual_minutes, team_id=player.team_id, player_id=player.player_id
        )


@feature("A5")
def posted_lineup(asked: Asked) -> Iterator[Value]:
    """Confirmed starters: what the latest version of each team's entry in the NBA's lineups file, at
    or before the cutoff, says of tonight's game. A team with no entry yet has no value.

    ``five`` is for a team whose entry names a five, and its text says which: ``expected`` from the
    morning, and ``confirmed`` from about 22 minutes before the tip. ``starter`` is for each player a
    confirmed entry names: 1 for the five, and 0 for the others. ``expected_starter`` is 1 for each of
    an expected five. ``active`` is for each player the entry's active list names, which comes about
    50 minutes before the tip: 1 for an active player and 0 for an inactive one.

    ``active_chance`` is the league's chance that an active player is available: of the players who
    dressed in the games of this season and last before the latest Monday, the share who played or
    sat by the coach's decision. The rest dressed and sat for another reason, such as an injury. A
    box score's list of who dressed stands in for the active list, which has no history before
    collection began.
    """
    dressed = asked.known.weekly(("available when dressed", asked.game.season), lambda: _dressed(asked))
    rate = dressed.rate
    yield asked.value(
        "active_chance",
        None if rate is None else round(rate, fits.DECIMALS),
        sample=None if rate is None else dressed.opportunities,
    )
    rows = asked.known.rows(queries.POSTED_LINEUPS, [asked.game.game_id])
    posted = {team_id: kind for team_id, _, kind, is_starter, _ in rows if is_starter}
    for team_id, kind in sorted(posted.items()):
        yield asked.value("five", text=kind, team_id=team_id)
    for team_id, player_id, kind, is_starter, is_active in rows:
        if kind == CONFIRMED and team_id in posted:
            yield asked.value("starter", float(bool(is_starter)), team_id=team_id, player_id=player_id)
        elif is_starter:
            yield asked.value("expected_starter", 1.0, team_id=team_id, player_id=player_id)
        if is_active is not None:
            yield asked.value("active", float(is_active), team_id=team_id, player_id=player_id)


@feature("A6")
def manual_availability(asked: Asked) -> Iterator[Value]:
    """Manual availability: the availability override and the starter override in force for each
    player on the two rosters, as the user entered them in ``model.overrides``.

    ``chance`` is the chance of playing the override gives, from 0 to 1. It is of the override that
    applies to tonight's game at the cutoff: entered by then, not withdrawn or expired, for this game
    or for every game until a time at or after the tip. One for this game outranks one for every
    game, and of two alike the later entry stands.

    ``overtaken`` is 1, and no chance is given, where the team's posted lineup changed what it says
    of the player after the override was entered: he went on the active list as in or out, or into
    the confirmed five. The team's own word, said later, is taken over the user's. What the lineup
    said before the entry the user could see, so an override entered after it stands.

    ``starts`` is 1 where the user has said that the player starts, and 0 where he comes off the
    bench, of the starter override that applies by the same rule. ``starts_overtaken`` is 1, and
    ``starts`` isn't given, where his team confirmed its five, or changed it, after the entry.
    """
    for team_id, player_id, value, is_overtaken in asked.known.rows(
        queries.AVAILABILITY_OVERRIDES, [asked.game.game_id]
    ):
        if is_overtaken:
            yield asked.value("overtaken", 1.0, team_id=team_id, player_id=player_id)
        else:
            yield asked.value("chance", value, team_id=team_id, player_id=player_id)
    for team_id, player_id, value, is_overtaken in asked.known.rows(
        queries.STARTER_OVERRIDES, [asked.game.game_id]
    ):
        if is_overtaken:
            yield asked.value("starts_overtaken", 1.0, team_id=team_id, player_id=player_id)
        else:
            yield asked.value("starts", value, team_id=team_id, player_id=player_id)


def _dressed(asked: Asked) -> Tally:
    """The players who dressed in the league's games of this season and last before the latest
    Monday, and how many of them were available."""
    season = asked.game.season
    ((dressed, available),) = asked.known.rows(
        queries.DRESSED_AND_AVAILABLE, [season - SEASONS + 1, season, refit_day(asked.cutoff)]
    )
    return Tally(float(available), float(dressed), float(dressed)) if dressed else NOTHING


@dataclass(frozen=True)
class Counted:
    """One group of players alike in everything the chance is fitted on: how long before the tip,
    their standing, and for those with an adjustment of their own the team and the player. With it
    are how many they were and how many of them were available."""

    ahead: str | None
    standing: Standing
    team_id: int | None
    player_id: int | None
    players: int
    available: int


def _past_moments(asked: Asked) -> list[list[str] | list[datetime]]:
    """The past games a fit learns from, each as it stood at each of the three runs' cutoffs and at its
    tip: four lists of one length, the games, the names of the moments, the moments, and how long
    before the tip each is. They are the first four parameters of the statements of status and
    history, and empty with no past game."""
    season = asked.game.season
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
    return [game_ids, labels, moments, ahead]


def _counted(asked: Asked) -> list[Counted]:
    """Count, over the past games, how often players alike in everything were available.

    A past game is read as it stood at each of the three runs' cutoffs, so a player-game is counted
    three times, each with the status he had then and how long before the tip it was. Each game is
    also read at its tip, for the status a player went into his last game with. The counts don't
    depend on the feature's settings, so every setting of a week shares them.
    """
    season = asked.game.season

    def read() -> list[Counted]:
        moments = _past_moments(asked)
        if not moments[0]:
            # A statement can't tell the type of an empty list, and with no game there is nothing to count.
            return []
        found = []
        for row in asked.known.rows(
            queries.WHO_PLAYED,
            [*moments, LOOKBACK_DAYS, MISSED_CAP, [start for start, _ in _MINUTES_BANDS]],
        ):
            band, status, reason, missed, through, second, reached, team_id, player_id, players, available = (
                row
            )
            minutes = _MINUTES_BANDS[reached - 1][1] if reached else None
            standing = Standing(status, reason, int(missed), bool(through), bool(second), minutes)
            found.append(Counted(band or None, standing, team_id, player_id, int(players), int(available)))
        return found

    return asked.known.weekly(("who played", season), read)


@dataclass(frozen=True)
class Chances:
    """What a fit gives: how often a player was available in the league and by status, with the
    number of player-games behind the league's rate, the effect of each term on the log odds, and
    the adjustments of their own: each team's and each player's for a listing in doubt, and each
    player's for a second night his team hasn't filed for."""

    league: float | None
    players: int
    by_status: Mapping[str, Estimate]
    effects: Mapping[fits.Term, float]
    of_team: Mapping[int, float]
    of_player: Mapping[int, float]
    of_rest: Mapping[int, float]

    def of(
        self, standing: Standing, terms: Sequence[fits.Term], team_id: int | None, player_id: int | None
    ) -> Estimate | None:
        """The chance for one player, with the players of his status behind it, or None with no past
        game to learn from. Where nothing is added to it, it is his status's rate as counted."""
        base = self.by_status.get(standing.status)
        if base is None:
            return None
        added = math.fsum(self.effects.get(term, 0.0) for term in terms)
        if standing.status in IN_DOUBT:
            added += _own(self.of_team, team_id) + _own(self.of_player, player_id)
        if standing.may_rest:
            added += _own(self.of_rest, player_id)
        if added == 0.0:
            return base
        return Estimate(round(fits.chance_of(fits.log_odds(base.rate) + added), fits.DECIMALS), base.sample)


def _own(effects: Mapping[int, float], owner: int | None) -> float:
    return 0.0 if owner is None else effects.get(owner, 0.0)


def _uses(asked: Asked) -> dict[str, bool]:
    return {name: asked.tuned(name) != 0 for name in SWITCHES}


def _fit(asked: Asked) -> Chances:
    """The league's rate for each status, pulled toward the league's over all by k players, from
    there a regression on the terms in use, and on top of it the adjustments in use.

    The regression starts each player at his status's rate and fits what the terms add. A term's
    effect is pulled toward nothing about as hard as k players of its status would pull a rate.

    The adjustments are fitted after it, each on what is already fitted: a team's for its listings
    in doubt, then a player's for his, and a player's for the second nights he might have been
    rested for with his team yet to file. Each is pulled toward nothing by a number of its own
    player-games, ``team_k``, ``player_k`` or ``rest_k``, so a player listed a few times is hardly
    moved, and one who is listed every night and always plays is.
    """
    k, uses, counted = fits.penalty_of(asked), _uses(asked), _counted(asked)
    players: dict[str, int] = dict.fromkeys(STATUSES, 0)
    available: dict[str, int] = dict.fromkeys(STATUSES, 0)
    for cell in counted:
        players[cell.standing.status] += cell.players
        available[cell.standing.status] += cell.available
    everyone = tally([sum(available.values())], [sum(players.values())])
    league = everyone.rate
    by_status: dict[str, Estimate] = {}
    for status in STATUSES:
        shrunk = shrink(tally([available[status]], [players[status]]), league, k)
        if shrunk is not None:
            by_status[status] = Estimate(
                round(shrunk.rate, fits.DECIMALS), round(shrunk.sample, fits.DECIMALS)
            )

    # The regression is fitted on the players alike in their terms, however many cells they came in.
    alike: dict[tuple[str, tuple[fits.Term, ...]], list[int]] = {}
    of_cell = []
    for cell in counted:
        key = (cell.standing.status, tuple(cell.standing.terms(cell.ahead, uses)))
        both = alike.setdefault(key, [0, 0])
        both[0] += cell.players
        both[1] += cell.available
        of_cell.append(key)
    spread = {
        status: fits.held(rate.rate) * (1.0 - fits.held(rate.rate)) for status, rate in by_status.items()
    }
    effects = fits.logistic(
        [terms for _, terms in alike],
        [were_available for _, were_available in alike.values()],
        [count for count, _ in alike.values()],
        [fits.log_odds(by_status[status].rate) for status, _ in alike],
        {term: k * spread[term[1]] for _, terms in alike for term in terms},
    )
    odds = {
        (status, terms): fits.log_odds(by_status[status].rate) + math.fsum(effects[term] for term in terms)
        for status, terms in alike
    }

    def adjusted(
        cells: Sequence[tuple[Counted, float]], owner: Callable[[Counted], int | None], pull: str
    ) -> dict[int, float]:
        """Each owner's adjustment over some cells, each cell with the log odds fitted so far. It is
        pulled toward nothing by the tuned number named."""
        owned = [(name, cell, at) for cell, at in cells if (name := owner(cell)) is not None]
        return fits.own_effects(
            [name for name, _, _ in owned],
            [cell.available for _, cell, _ in owned],
            [cell.players for _, cell, _ in owned],
            [at for _, _, at in owned],
            asked.tuned(pull),
        )

    fitted = [(cell, odds[key]) for cell, key in zip(counted, of_cell, strict=True)]
    in_doubt = [(cell, at) for cell, at in fitted if cell.standing.status in IN_DOUBT]
    of_team = adjusted(in_doubt, lambda cell: cell.team_id, TEAM_K) if uses[TEAM] else {}
    with_team = [(cell, at + _own(of_team, cell.team_id)) for cell, at in in_doubt]
    of_player = adjusted(with_team, lambda cell: cell.player_id, PLAYER_K) if uses[PLAYER] else {}
    may_rest = [(cell, at) for cell, at in fitted if cell.standing.may_rest]
    of_rest = adjusted(may_rest, lambda cell: cell.player_id, REST_K) if uses[REST] else {}
    return Chances(
        None if league is None else round(league, fits.DECIMALS),
        int(everyone.opportunities),
        by_status,
        effects,
        of_team,
        of_player,
        of_rest,
    )


@feature("A2", needs=("A1", "A4"), tuned=(*SWITCHES, TEAM_K, PLAYER_K, REST_K))
def chance_of_playing(asked: Asked) -> Iterator[Value]:
    """Chance of playing: the probability that each player on the two rosters is available tonight,
    which is that he plays or sits by the coach's decision.

    It starts from the league's rate for the player's injury status: of the players who had that
    status going into a past game, the share who were available. A regression then adds what the
    reason, the time until the tip, the games he has missed and played through, and the second
    night of a back-to-back say. On top come the adjustments of their own: his team's and his for a
    listing in doubt, and his for a second night his team hasn't filed for. Each of these is used
    where the registry has it in use. It is refitted each Monday on the games before it.
    ``league_chance`` is the rate over every player whatever his status, which is what the step is
    scored against.
    """
    chances, uses = fits.fitted_once(asked, _fit), _uses(asked)
    yield asked.value(
        "league_chance", chances.league, sample=chances.players if chances.league is not None else None
    )
    ahead = ahead_of(asked.cutoff, asked.game.tip_at)
    for team_id, player_id, standing in _standings(asked.built["A1"], asked.built["A4"]):
        chance = chances.of(standing, standing.terms(ahead, uses), team_id, player_id)
        yield asked.value(
            "chance",
            None if chance is None else chance.rate,
            team_id=team_id,
            player_id=player_id,
            sample=None if chance is None else chance.sample,
        )


def _standings(
    status: Sequence[Value], rest: Sequence[Value]
) -> list[tuple[int | None, int | None, Standing]]:
    """Each player's standing, read back from the values A1 and A4 gave."""
    second_night = {value.team_id for value in rest if value.name == "second_night" and value.number}
    usual = {value.player_id: value.number for value in rest if value.name == "usual_minutes"}
    of: defaultdict[tuple[int | None, int | None], dict[str, Value]] = defaultdict(dict)
    for value in status:
        if value.player_id is not None:
            of[value.team_id, value.player_id][value.name] = value
    found = []
    for (team_id, player_id), named in of.items():
        word = named["status"].text
        if word is None:
            continue
        reason = named["reason_category"].text if "reason_category" in named else None
        missed, through = named["games_missed"].number or 0, named["played_through"].number or 0
        second = team_id in second_night
        minutes = minutes_band(usual.get(player_id)) if second else None
        found.append(
            (team_id, player_id, Standing(word, reason, int(missed), bool(through), second, minutes))
        )
    return found


# The shares of a player's minutes, for A1 and A3.


@dataclass(frozen=True)
class Measured:
    """One group of player-games alike in what the shares are fitted on: the status at a run's cutoff,
    the reason's category, and in a ramp which game back it was and the band of the absence's length.
    With them are how many player-games there were, their minutes and their levels. In a ramp there is
    also how many were of a player who started before the absence, and how many of those he started."""

    status: str
    reason: str | None
    game_back: int | None
    absence_band: int | None
    games: int
    minutes: float
    levels: float
    starters: int = 0
    started: int = 0


def absence_band(absence_games: int) -> int:
    """The band of an absence's length, counted from 1 for the first of ``ABSENCE_BANDS``."""
    return sum(1 for start, _ in ABSENCE_BANDS if start <= absence_games)


def _measured(asked: Asked) -> list[Measured]:
    """What players played against their level, over the past games, by everything a share is fitted
    on. Like the counts of who played, each game is read at each run's cutoff, and the counts don't
    depend on the feature's settings."""
    season = asked.game.season

    def read() -> list[Measured]:
        moments = _past_moments(asked)
        if not moments[0]:
            return []
        rows = asked.known.rows(
            queries.MINUTES_BY_STANDING,
            [*moments, LOOKBACK_DAYS, RAMP_GAMES, [start for start, _ in ABSENCE_BANDS], LEAST_LEVEL],
        )
        return [
            Measured(
                status,
                reason,
                back,
                band,
                int(games),
                seconds / 60,
                float(levels),
                int(starters),
                int(started),
            )
            for status, reason, back, band, games, seconds, levels, starters, started in rows
        ]

    return asked.known.weekly(("minutes by standing", season), read)


@dataclass(frozen=True)
class Shares:
    """What the fit of the shares gives: the share of his level a player plays in each game back from
    each band of absence, and through each listing, by status and by status and reason. With them is
    the share of the players who started before an absence who start in each game back from it."""

    by_game_back: Mapping[tuple[int, int], Estimate]
    by_status: Mapping[str, Estimate]
    by_reason: Mapping[tuple[str, str], Estimate]
    starts_by_game_back: Mapping[tuple[int, int], Estimate] = field(default_factory=dict)

    def ramp(self, absence_games: int, game_back: int) -> Estimate | None:
        """The share for a player in one game back from an absence of some length."""
        return self.by_game_back.get((absence_band(absence_games), game_back))

    def start(self, absence_games: int, game_back: int) -> Estimate | None:
        """The share of the players who started before an absence of some length who start in one
        game back from it."""
        return self.starts_by_game_back.get((absence_band(absence_games), game_back))

    def listing(self, status: str, reason: str | None) -> Estimate | None:
        """The share for a player who plays through a listing with some status and reason."""
        if reason is not None and (status, reason) in self.by_reason:
            return self.by_reason[status, reason]
        return self.by_status.get(status)


def _share_tally(groups: Sequence[Measured], normal: float) -> Tally:
    """Some groups' minutes as a share of their levels, against the share of the normal games, as a
    tally of player-games. A player-game read at each run's cutoff counts once."""
    games = math.fsum(group.games for group in groups) / len(runs.RUNS)
    levels = math.fsum(group.levels for group in groups)
    if games <= 0 or levels <= 0 or normal <= 0:
        return NOTHING
    share = math.fsum(group.minutes for group in groups) / levels / normal
    return Tally(games * share, games, games)


def _start_tally(groups: Sequence[Measured]) -> Tally:
    """How many of some groups' returning starters started, as a tally of player-games. A player-game
    read at each run's cutoff counts once."""
    starters = math.fsum(group.starters for group in groups) / len(runs.RUNS)
    started = math.fsum(group.started for group in groups) / len(runs.RUNS)
    return Tally(started, starters, starters) if starters > 0 else NOTHING


def _rounded(estimate: Estimate | None) -> Estimate | None:
    if estimate is None:
        return None
    return Estimate(round(estimate.rate, fits.DECIMALS), round(estimate.sample, fits.DECIMALS))


def _fit_shares(asked: Asked) -> Shares:
    """Fit the shares of a player's level he plays in his first games back and through a listing.

    Each share is his minutes over his level, against the same over the normal player-games: those
    of players neither in a ramp nor listed as out, doubtful, questionable or probable. So a share of
    1 is a game like any other. A ramp's share for one game back and one band of absence is pulled
    toward the share for that game back over every band, and that toward 1, each by k player-games.
    A listing's share for one status and reason is pulled toward the status's, and that toward 1, the
    same way. The listings are measured on players not in a ramp, since a player coming back is
    often listed and his ramp already says what he plays.

    The share of returning starters who start is layered the same way: one game back and one band of
    absence toward that game back over every band, and that toward 1, which is a starter who starts.
    """
    k, measured = fits.penalty_of(asked), _measured(asked)
    normal_groups = [
        group for group in measured if group.game_back is None and group.status not in (OUT, *IN_DOUBT)
    ]
    levels = math.fsum(group.levels for group in normal_groups)
    normal = math.fsum(group.minutes for group in normal_groups) / levels if levels > 0 else 0.0
    in_ramp = [group for group in measured if group.game_back is not None]
    by_game_back: dict[tuple[int, int], Estimate] = {}
    starts_by_game_back: dict[tuple[int, int], Estimate] = {}
    for back in range(1, RAMP_GAMES + 1):
        of_back = [group for group in in_ramp if group.game_back == back]
        pooled = _share_tally(of_back, normal)
        for band in range(1, len(ABSENCE_BANDS) + 1):
            cell = [group for group in of_back if group.absence_band == band]
            share = _rounded(layered(1.0, [(pooled, k), (_share_tally(cell, normal), k)]))
            if share is not None:
                by_game_back[band, back] = share
            starts = _rounded(layered(1.0, [(_start_tally(of_back), k), (_start_tally(cell), k)]))
            if starts is not None:
                starts_by_game_back[band, back] = starts
    listed = [group for group in measured if group.game_back is None and group.status in IN_DOUBT]
    by_status: dict[str, Estimate] = {}
    by_reason: dict[tuple[str, str], Estimate] = {}
    for status in IN_DOUBT:
        of_status = [group for group in listed if group.status == status]
        pooled = _share_tally(of_status, normal)
        share = _rounded(layered(1.0, [(pooled, k)]))
        if share is not None:
            by_status[status] = share
        for reason in sorted({group.reason for group in of_status if group.reason is not None}):
            cell = [group for group in of_status if group.reason == reason]
            share = _rounded(layered(1.0, [(pooled, k), (_share_tally(cell, normal), k)]))
            if share is not None:
                by_reason[status, reason] = share
    return Shares(by_game_back, by_status, by_reason, starts_by_game_back)
