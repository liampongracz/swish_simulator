"""G6 and G7 of the catalog at stage 2: the kind of game, and what the season still has at stake.

Step 2.1e of the minutes and rotation model. The design is in the Features tab, rows G6 and G7, and
in the Minutes and rotation tab, under "Part 5: game events". What was chosen here is in
docs/decisions/2026-12-13-the-kind-of-game.md.

- **G7, game type:** whether tonight is a playoff, play-in or NBA Cup game, and for each team how
  many games of this season's play-in and playoffs it has played before tonight and, in the
  playoffs, its wins and losses in tonight's series. Coaches shorten their rotations in the
  postseason, and stage 1's minutes, which are its players' recent nights, take a few of those
  games to show it (B11).
- **G6, season phase:** for each team, the days since the regular season opened, its regular
  season games left, whether it is out of contention, whether its seed is settled, and how many
  wins behind the tenth seed it is for each game left, from the results before tonight by wins
  and losses alone, tiebreaks ignored. A team with nothing left to play for rests its regulars.

G6 also gives the tuned numbers ``swish.models.depth`` eases a team's minutes by, as values about
the game. How far the postseason tightens them is rotation depth's (B11).
"""

from collections.abc import Iterator

from swish.features import queries
from swish.features.context import Value
from swish.features.define import Asked, feature

# The kinds of game the schedule has, as core.games names them.
PLAYOFFS, PLAY_IN, REGULAR = "playoffs", "play_in", "regular"
# How many teams of a conference reach the play-in: a team that can't catch the tenth is out.
CONTENDERS = 10
# G6's tuned numbers: what tonight's minutes are raised to for a team with nothing left to play
# for, and how many wins behind the tenth seed for each game left counts as that, out or not.
EASE_POWER, EASE_BEHIND = "ease_power", "ease_behind"


@feature("G7")
def game_type(asked: Asked) -> Iterator[Value]:
    """Game type: ``playoffs``, ``play_in`` and ``cup`` for the game, each 1 or 0, and for each team
    ``postseason_games``, its games of this season's play-in and playoffs before tonight whose results
    were known, with ``series_wins`` and ``series_losses`` against tonight's opponent in a playoff
    game."""
    game = asked.game
    [(is_cup,)] = asked.known.rows(queries.IS_CUP, [game.game_id])
    yield asked.value("playoffs", float(game.season_type == PLAYOFFS))
    yield asked.value("play_in", float(game.season_type == PLAY_IN))
    yield asked.value("cup", float(bool(is_cup)))
    rows = asked.known.rows(
        queries.POSTSEASON_SO_FAR, [game.season, game.game_date, game.home_team_id, game.away_team_id]
    )
    found = {int(team_id): (games, wins, losses) for team_id, games, wins, losses in rows}
    for team_id in (game.home_team_id, game.away_team_id):
        games, wins, losses = found.get(team_id, (0, 0, 0))
        yield asked.value("postseason_games", games, team_id=team_id)
        if game.season_type == PLAYOFFS:
            yield asked.value("series_wins", wins, team_id=team_id)
            yield asked.value("series_losses", losses, team_id=team_id)


@feature("G6", tuned=(EASE_POWER, EASE_BEHIND))
def season_phase(asked: Asked) -> Iterator[Value]:
    """Season phase, for each team: ``days_in``, the days since its season's regular season opened,
    and in a regular season game ``games_left``, its regular season games from tonight on, ``out``
    and ``settled``, each 1 or 0, and ``behind``, the wins it is behind the tenth seed of its
    conference for each game left, 0 at or above it. With them are ``ease_power`` and
    ``ease_behind``.

    A team is out when ten teams of its conference already have more wins than it can reach, and its
    seed is settled when no team of its conference can still pass it or be passed by it. Both are
    from the results known before tonight, by wins and losses alone."""
    game = asked.game
    yield asked.value(EASE_POWER, asked.tuned(EASE_POWER))
    yield asked.value(EASE_BEHIND, asked.tuned(EASE_BEHIND))
    rows = asked.known.rows(queries.STANDINGS, [game.season, game.game_date])
    if not rows:
        return
    opened = rows[0][5]
    standings = {
        int(team_id): (conference, int(scheduled), int(played), int(wins))
        for team_id, conference, scheduled, played, wins, _ in rows
    }
    for team_id in (game.home_team_id, game.away_team_id):
        yield asked.value("days_in", max((game.game_date - opened).days, 0), team_id=team_id)
        if game.season_type != REGULAR or team_id not in standings:
            continue
        conference, scheduled, played, wins = standings[team_id]
        left = max(scheduled - played, 0)
        best = wins + left
        rivals = [
            (their_wins, their_wins + max(their_scheduled - their_played, 0))
            for other, (their_conference, their_scheduled, their_played, their_wins) in standings.items()
            if their_conference == conference and other != team_id
        ]
        out = sum(their_wins > best for their_wins, _ in rivals) >= CONTENDERS
        settled = all(their_best <= wins or best <= their_wins for their_wins, their_best in rivals)
        ranked = sorted([wins, *(their_wins for their_wins, _ in rivals)], reverse=True)
        tenth = ranked[CONTENDERS - 1] if len(ranked) >= CONTENDERS else 0
        yield asked.value("games_left", left, team_id=team_id)
        yield asked.value("out", float(out), team_id=team_id)
        yield asked.value("settled", float(settled), team_id=team_id)
        yield asked.value("behind", max(tenth - wins, 0) / max(left, 1), team_id=team_id)
