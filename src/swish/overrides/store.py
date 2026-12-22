"""Saving and withdrawing overrides, and reading which ones apply.

Every function takes an open connection, so a page decides how long it waits for the database
(``swish.db.visit``) and how long it keeps it. ``now`` is the caller's clock, read once the visit has
started: an entry is stamped with the moment it is saved, never with one the user gave.

- **A saved row is never edited.** A correction stamps the older row as withdrawn and saves a new
  one, so a run's record points at exactly what it used. A run at an earlier cutoff still applies the
  older one.
- **Saving and withdrawing ask for the runs at once**, in the same transaction: a news request for
  each game the override covers that tips within ``news_days``. A game further away is run with the
  override in time, at its scored runs. A note and a draft ask for none, since no run reads either.
"""

from collections.abc import Sequence
from datetime import datetime, timedelta

import duckdb

from swish.db import run_queue, transaction
from swish.db.run_queue import Request
from swish.overrides import queries, rules
from swish.overrides.errors import OverrideError
from swish.overrides.types import (
    AVAILABILITY,
    MODEL_TYPES,
    ActiveOverride,
    CoveredGame,
    InForceOverride,
    Override,
    OverrideInput,
    SavedOverride,
    WithdrawnOverride,
)

__all__ = ["for_game", "in_force", "save_override", "withdraw_override"]


def for_game(db: duckdb.DuckDBPyConnection, game_id: str, cutoff_at: datetime) -> list[ActiveOverride]:
    """The saved overrides that apply to a game at a cutoff, the notes among them."""
    return [ActiveOverride(*row) for row in db.execute(queries.ASOF, [game_id, cutoff_at]).fetchall()]


def _team_of(db: duckdb.DuckDBPyConnection, player_id: int, now: datetime) -> int | None:
    found = db.execute(queries.TEAM_OF_PLAYER, [player_id, now]).fetchone()
    return None if found is None else int(found[0])


def _covered(
    db: duckdb.DuckDBPyConnection, override: Override, team_id: int | None, now: datetime
) -> tuple[CoveredGame, ...]:
    """The games an override covers that haven't tipped, soonest first: the one it names, or the
    team's games that tip by its end."""
    if team_id is None:
        return ()
    rows = db.execute(queries.GAMES_AHEAD, [now, override.expires_at, team_id, override.game_id])
    return tuple(CoveredGame(*row) for row in rows.fetchall())


def _ask_for_runs(
    db: duckdb.DuckDBPyConnection,
    override: Override,
    games: Sequence[CoveredGame],
    now: datetime,
    news_days: int,
) -> tuple[Request, ...]:
    """Ask for a news run of each game the override covers that tips soon enough to have one. The
    caller holds the transaction."""
    if override.is_draft or override.override_type not in MODEL_TYPES:
        return ()
    until = now + timedelta(days=news_days)
    return tuple(
        run_queue.add_news(db, game.game_id, run_queue.OVERRIDE, now, run_queue.UI)
        for game in games
        if game.tip_at <= until
    )


def _checked_subject(
    db: duckdb.DuckDBPyConnection, entry: OverrideInput, now: datetime
) -> tuple[int, datetime | None]:
    """The team an entry is about and the tip of the game it names. Raises OverrideError for a
    game, a team or a player it can't be about."""
    game: rules.GameState | None = None
    tip_at: datetime | None = None
    if entry.game_id is not None:
        found = db.execute(queries.GAME, [entry.game_id]).fetchone()
        if found is None:
            raise OverrideError(f"There is no game {entry.game_id}.")
        game = rules.GameState(entry.game_id, *found)
        tip_at = rules.check_game(game, now)
    if entry.player_id is not None:
        named = db.execute(queries.PLAYER, [entry.player_id]).fetchone()
        name = f"Player {entry.player_id}" if named is None else str(named[0])
        team_id = _team_of(db, entry.player_id, now)
        if team_id is None:
            raise OverrideError(f"{name} isn't on a roster, so an override would do nothing.")
        if game is not None and team_id not in (game.home_team_id, game.away_team_id):
            raise OverrideError(f"{name} isn't on either team's roster in game {game.game_id}.")
        return team_id, tip_at
    team_id = entry.team_id
    if team_id is None or db.execute(queries.TEAM, [team_id]).fetchone() is None:
        raise OverrideError(f"There is no team {team_id}.")
    if game is not None and team_id not in (game.home_team_id, game.away_team_id):
        raise OverrideError(f"Team {team_id} doesn't play in game {game.game_id}.")
    return team_id, tip_at


def save_override(
    db: duckdb.DuckDBPyConnection,
    entry: OverrideInput,
    now: datetime,
    *,
    enqueue_rerun: bool = True,
    news_days: int = 2,
) -> SavedOverride:
    """Save an entry, stamped with ``now``, in place of the one there was for the same player, game
    and type, and ask for the runs it changes. All of it is kept or none of it.

    Raises OverrideError, with words for the form, where the entry can't be saved."""
    rules.check_entry(entry)
    with transaction(db):
        team_id, tip_at = _checked_subject(db, entry, now)
        expires_at = rules.end_of(entry, tip_at, now)
        replaced: list[Override] = []
        if not entry.is_draft:
            same = [entry.player_id, entry.team_id, entry.game_id, entry.override_type, now]
            replaced = [Override(*row) for row in db.execute(queries.SAME_SUBJECT, same).fetchall()]
            for older in replaced:
                db.execute(queries.WITHDRAW, [now, older.override_id])
        (override_id,) = db.execute(queries.NEXT_ID).fetchone() or (1,)
        words = (entry.value_text or "").strip()
        saved = Override(
            override_id=int(override_id),
            game_id=entry.game_id,
            team_id=entry.team_id,
            player_id=entry.player_id,
            override_type=entry.override_type,
            value=None if entry.value is None else float(entry.value),
            value_text=words or None,
            reason=entry.reason.strip(),
            entered_at=now,
            expires_at=expires_at,
            is_active=True,
            withdrawn_at=None,
            source=entry.source,
            is_draft=entry.is_draft,
        )
        db.execute(queries.INSERT, [getattr(saved, name) for name in queries.COLUMNS])
        games = _covered(db, saved, team_id, now)
        requests = _ask_for_runs(db, saved, games, now, news_days) if enqueue_rerun else ()
        # The warnings are of the games a run is asked for, or of the next one where none is so near.
        near = [game for game in games if game.tip_at <= now + timedelta(days=news_days)] or games[:1]
        standing = {} if saved.is_draft else {game: for_game(db, game.game_id, now) for game in near}
        return SavedOverride(saved, tuple(replaced), requests, rules.warnings_of(saved, replaced, standing))


def withdraw_override(
    db: duckdb.DuckDBPyConnection,
    override_id: int,
    now: datetime,
    *,
    enqueue_rerun: bool = True,
    news_days: int = 2,
) -> WithdrawnOverride:
    """Stop an override applying from ``now`` on, and ask for the runs that changes. The row is
    kept, and a run at an earlier cutoff still applies it.

    Raises OverrideError for one that isn't there, or was withdrawn or ended before."""
    with transaction(db):
        found = db.execute(queries.ONE, [override_id]).fetchone()
        if found is None:
            raise OverrideError(f"There is no override {override_id}.")
        rules.check_withdrawal(Override(*found), now)
        db.execute(queries.WITHDRAW, [now, override_id])
        row = db.execute(queries.ONE, [override_id]).fetchone()
        assert row is not None
        withdrawn = Override(*row)
        team_id = withdrawn.team_id
        if withdrawn.player_id is not None:
            team_id = _team_of(db, withdrawn.player_id, now)
        games = _covered(db, withdrawn, team_id, now)
        requests = _ask_for_runs(db, withdrawn, games, now, news_days) if enqueue_rerun else ()
        return WithdrawnOverride(withdrawn, requests)


def in_force(db: duckdb.DuckDBPyConnection, now: datetime) -> list[InForceOverride]:
    """Every saved override that hasn't been withdrawn and hasn't ended, the ones whose next game is
    soonest first. One that covers no coming game is listed last: it does nothing, and the user may
    want to know that and withdraw it."""
    applying: dict[str, dict[int, ActiveOverride]] = {}
    found: list[InForceOverride] = []
    for override in [Override(*row) for row in db.execute(queries.IN_FORCE, [now]).fetchall()]:
        team_id, name = override.team_id, None
        if override.player_id is not None:
            team_id = _team_of(db, override.player_id, now)
            named = db.execute(queries.PLAYER, [override.player_id]).fetchone()
            name = f"Player {override.player_id}" if named is None else str(named[0])
        team = None if team_id is None else db.execute(queries.TEAM, [team_id]).fetchone()
        games = _covered(db, override, team_id, now)
        stands: ActiveOverride | None = None
        reported: str | None = None
        if games:
            game_id = games[0].game_id
            if game_id not in applying:
                applying[game_id] = {row.override_id: row for row in for_game(db, game_id, now)}
            stands = applying[game_id].get(override.override_id)
            if override.override_type == AVAILABILITY:
                said = db.execute(queries.REPORTED_STATUS, [game_id, override.player_id, now]).fetchone()
                reported = None if said is None else str(said[0])
        found.append(
            InForceOverride(
                override=override,
                player_name=name,
                team_id=team_id,
                team=None if team is None else str(team[0]),
                games=games,
                is_applied=stands is not None,
                is_overtaken=stands is not None and stands.is_overtaken,
                caught_up_by_report=rules.is_caught_up(override, reported),
            )
        )
    found.sort(
        key=lambda one: (not one.games, one.games[0].tip_at if one.games else now, -one.override.override_id)
    )
    return found
