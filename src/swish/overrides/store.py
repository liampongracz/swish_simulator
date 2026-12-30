"""Saving and withdrawing overrides, and reading which ones apply.

Every function takes an open connection, so a page decides how long it waits for the database
(``swish.db.visit``) and how long it keeps it. ``now`` is the caller's clock, read once the visit has
started: an entry is stamped with the moment it is saved, never with one the user gave.

- **A saved row is never edited.** A correction stamps the older row as withdrawn and saves a new
  one, so a run's record points at exactly what it used. A run at an earlier cutoff still applies the
  older one.
- **Saving and withdrawing ask for the runs at once**, in the same transaction: a news request for
  each game the override covers that tips within ``news_days``. A game further away is run with the
  override in time, at its scored runs. A note and a draft ask for none, since no live run reads either.
- **A what-if run is asked for with drafts** (``ask_what_if``), which nothing but that run reads. They are
  then saved, each as an override of its own in force from that moment (``promote_drafts``), or dropped
  (``drop_drafts``). Either way the draft is stamped as withdrawn, so it is dealt with once.
"""

from collections.abc import Sequence
from dataclasses import replace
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
    OverrideWarning,
    SavedOverride,
    WithdrawnOverride,
)

__all__ = [
    "ask_what_if",
    "drop_drafts",
    "for_game",
    "in_force",
    "open_drafts",
    "promote_drafts",
    "save_override",
    "withdraw_override",
]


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


def _games_of(db: duckdb.DuckDBPyConnection, override: Override, now: datetime) -> tuple[CoveredGame, ...]:
    """``_covered``, by the team its player is on now where it is of a player."""
    team_id = override.team_id
    if override.player_id is not None:
        team_id = _team_of(db, override.player_id, now)
    return _covered(db, override, team_id, now)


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
        return _save(db, entry, now, enqueue_rerun, news_days)


def _save(
    db: duckdb.DuckDBPyConnection, entry: OverrideInput, now: datetime, enqueue_rerun: bool, news_days: int
) -> SavedOverride:
    """``save_override`` inside a transaction the caller holds, for an entry that has been checked."""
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
    warnings = () if saved.is_draft else _warnings(db, saved, replaced, games, now, news_days)
    return SavedOverride(saved, tuple(replaced), requests, warnings)


def _warnings(
    db: duckdb.DuckDBPyConnection,
    saved: Override,
    replaced: Sequence[Override],
    games: Sequence[CoveredGame],
    now: datetime,
    news_days: int,
) -> tuple[OverrideWarning, ...]:
    """What the user should know of a saved entry beside the overrides that stand now."""
    near = rules.looked_at(games, now, news_days)
    return rules.warnings_of(saved, replaced, {game: for_game(db, game.game_id, now) for game in near})


def open_drafts(db: duckdb.DuckDBPyConnection, override_ids: Sequence[int]) -> list[Override]:
    """The drafts among some overrides that have been neither saved nor dropped."""
    return [Override(*row) for row in db.execute(queries.OPEN_DRAFTS, [list(override_ids)]).fetchall()]


def ask_what_if(
    db: duckdb.DuckDBPyConnection,
    game_id: str,
    base_run_id: str,
    cutoff_at: datetime,
    entries: Sequence[OverrideInput],
    now: datetime,
) -> Request:
    """Save some changes as drafts and ask for the run that tries them: the run ``base_run_id`` made
    again, on the data of its cutoff, with the drafts beside its own overrides. All of it is kept or none.

    Raises OverrideError where there is nothing to try, or a change can't be entered. Each is held to the
    rules of an override for the game, so what is tried can be saved."""
    if not entries:
        raise OverrideError("Choose a change to try.")
    drafts = [replace(entry, is_draft=True) for entry in entries]
    for entry in drafts:
        rules.check_entry(entry)
        if entry.game_id != game_id:
            raise OverrideError(f"A what-if run is of one game, so each change names game {game_id}.")
        if entry.override_type not in MODEL_TYPES:
            raise OverrideError("A note changes no run, so there is nothing to try.")
    if len({(entry.player_id, entry.override_type) for entry in drafts}) < len(drafts):
        raise OverrideError("The same thing is said twice of one player. Take one of the two out.")
    with transaction(db):
        saved = [_save(db, entry, now, False, 0).override.override_id for entry in drafts]
        return run_queue.add_what_if(db, game_id, base_run_id, cutoff_at, saved, now)


def promote_drafts(
    db: duckdb.DuckDBPyConnection,
    override_ids: Sequence[int],
    now: datetime,
    news_days: int = 2,
    *,
    reason: str | None = None,
    source: str | None = None,
) -> tuple[SavedOverride, ...]:
    """Save a what-if run's drafts as overrides in force from ``now``, each in place of the one there was
    for the same player, game and type, and ask for a news run of each game they cover. The drafts are
    withdrawn. ``reason`` and ``source`` are what the user says of them where a draft was entered with
    none of its own. All of it is kept or none of it. Each one's warnings are of how things stand once all
    of them are saved.

    Raises OverrideError where one was saved or dropped before, and where the game has tipped."""
    with transaction(db):
        drafts = open_drafts(db, override_ids)
        if not drafts or len(drafts) < len(set(override_ids)):
            raise OverrideError("These changes were saved or dropped already.")
        saved = []
        for draft in drafts:
            entry = OverrideInput(
                override_type=draft.override_type,
                reason=reason or draft.reason,
                source=source or draft.source,
                player_id=draft.player_id,
                team_id=draft.team_id,
                game_id=draft.game_id,
                value=draft.value,
                value_text=draft.value_text,
                expires_at=None if draft.game_id is not None else draft.expires_at,
            )
            rules.check_entry(entry)
            db.execute(queries.WITHDRAW, [now, draft.override_id])
            # The games' runs are asked for with the last of them, once for each game.
            saved.append(_save(db, entry, now, draft is drafts[-1], news_days))
        # A warning of one may no longer be true with the next in force, as of a target over a cap that
        # is replaced too.
        judged = []
        for one in saved:
            games = _games_of(db, one.override, now)
            warnings = _warnings(db, one.override, one.replaced, games, now, news_days)
            judged.append(replace(one, warnings=warnings))
        return tuple(judged)


def drop_drafts(db: duckdb.DuckDBPyConnection, override_ids: Sequence[int], now: datetime) -> int:
    """Withdraw a what-if run's drafts, which were never in force. Gives how many there were left."""
    with transaction(db):
        drafts = open_drafts(db, override_ids)
        for draft in drafts:
            db.execute(queries.WITHDRAW, [now, draft.override_id])
        return len(drafts)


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
        games = _games_of(db, withdrawn, now)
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
