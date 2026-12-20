"""The snapshot labels builder: which odds snapshots hold in-play prices, and what each of the others
is for.

Two things can't be known when a response is read, so they are worked out here, after every load:

- **The real tip.** The books give a game a start time, and the real tip can come before it. It is
  known the morning after, from the play-by-play. A snapshot taken at or after it holds in-play
  prices, and it is removed with its prices.
- **The labels.** A snapshot is labeled by the time its pull was made for, its ``slot_at``, since its
  own time never equals a cutoff (docs/decisions/2026-11-30-the-cutoff-and-the-price.md). The times
  are in config/collectors.toml.

  - Game lines: the snapshot made for 10:00 AM Eastern on the game's day is ``morning``, the one made
    for the game's afternoon cutoff ``afternoon`` and the one made for 15 minutes before its listed tip
    ``pre_tip``. The afternoon cutoff is 5:00 PM, or 60 minutes before the tip of a game that tips
    before 6:00 PM.
  - Props are pulled when a run is priced, 15 minutes after its cutoff, and not at the cutoff. So a
    game's props made for 10:15 AM are ``morning`` and those made for 15 minutes after its afternoon
    cutoff ``afternoon``. Until 30 November 2026 the live props were pulled at the cutoff itself, and
    those have the label too. ``pre_tip`` is as for game lines.
  - A live snapshot counts for its slot only when it was fetched within 5 minutes after it. A bought
    one always does: it is what The Odds API held at that time.
  - The game's last snapshot is ``closing`` once the game has started, and is marked late when it was
    taken more than 10 minutes before the start. The start is the books' one or the real tip,
    whichever came first, so the mark is looked at again once the real tip is known. The backfill
    buys a game's closing props in up to three calls, one for each group of markets, so every
    snapshot made for the same time as the last one is ``closing`` with it. ``closing`` replaces
    whatever label the snapshot had.
  - Every other snapshot is ``interval``.

  Game lines and props are labeled apart.

The rules for the close are in ``swish.parsers.closing``.
"""

from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from swish.common import EASTERN, OddsSettings, Paths
from swish.db import transaction, visit
from swish.parsers import queries
from swish.parsers.closing import LATE_CLOSE, closing, is_pre_game
from swish.parsers.sources.odds import PROPS

MORNING, AFTERNOON, PRE_TIP, CLOSING, INTERVAL = "morning", "afternoon", "pre_tip", "closing", "interval"
LABELS = (MORNING, AFTERNOON, PRE_TIP, CLOSING, INTERVAL)

# A live snapshot counts for the time it was made for when it was fetched no later than this after it.
# The collectors count one fetched later as missed, and buy it back.
WITHIN_SLOT = timedelta(minutes=5)


@dataclass(frozen=True)
class Taken:
    """One snapshot of a game, with what its label is worked out from."""

    snapshot_id: int
    # The time the pull was made for.
    slot_at: datetime | None
    taken_at: datetime
    # The books' start for the game, as this snapshot gave it.
    starts_at: datetime
    # Bought from the historical endpoint.
    is_historical: bool = False


@dataclass(frozen=True)
class Built:
    """What the builder did."""

    # Snapshots removed because they were taken at or after their game's real tip.
    in_play: int
    # Snapshots whose label changed.
    relabeled: int


def _clock(day: date, text: str) -> datetime:
    return datetime.combine(day, time.fromisoformat(text), EASTERN)


def _slot_label(each: Taken, slots: dict[datetime, str]) -> str:
    if each.slot_at is None:
        return INTERVAL
    if not each.is_historical and each.taken_at - each.slot_at > WITHIN_SLOT:
        return INTERVAL
    return slots.get(each.slot_at, INTERVAL)


def labels(
    taken: Sequence[Taken],
    market_set: str,
    game_date: date,
    tip_at: datetime | None,
    tipped_at: datetime | None,
    rules: OddsSettings,
    now: datetime,
) -> dict[int, tuple[str, bool]]:
    """Each snapshot's label, and whether it is a late close. ``taken`` are one game's snapshots of one
    market set, ``tip_at`` the tip the NBA lists and ``tipped_at`` the real one, once it is known."""
    morning, afternoon = _clock(game_date, rules.morning_at), _clock(game_date, rules.afternoon_at)
    if tip_at is not None:
        afternoon = min(afternoon, tip_at - timedelta(minutes=rules.afternoon_before_tip_minutes))
    slots = {morning: MORNING, afternoon: AFTERNOON}
    if market_set == PROPS:
        # Props are pulled when a run is priced, which is this long after its cutoff.
        priced = timedelta(minutes=rules.priced_after_minutes)
        slots |= {morning + priced: MORNING, afternoon + priced: AFTERNOON}
    if tip_at is not None:
        slots[tip_at - timedelta(minutes=rules.pre_tip_minutes)] = PRE_TIP
    found = {each.snapshot_id: (_slot_label(each, slots), False) for each in taken}
    close = closing(taken, tipped_at)
    # The last snapshot so far is the close only once no later one can come.
    if close is not None and now >= close.snapshot.taken_at + close.before_start:
        last = close.snapshot
        for each in taken:
            # A close bought in several calls is several snapshots made for the same time.
            same_pull = each is last or (each.slot_at is not None and each.slot_at == last.slot_at)
            if same_pull and is_pre_game(each.taken_at, each.starts_at, tipped_at):
                found[each.snapshot_id] = (CLOSING, close.is_late)
    return found


def build(paths: Paths, rules: OddsSettings, games: Collection[str], now: datetime) -> Built:
    """Remove the snapshots taken after a real tip, and label the snapshots of ``games``, of the games
    that lost a snapshot, of every game that has no close yet, and of every game whose close is marked
    late and whose real tip has since come in close enough after it that the mark no longer holds.

    The last of these is the morning after a game: its close was judged the evening before by the
    books' start alone, and the play-by-play then gives a real tip a few minutes before that start.
    Without it the close would stay marked late, and scoring leaves a late close out."""
    with visit(paths) as db, transaction(db):
        in_play = db.execute(queries.SNAPSHOTS_IN_PLAY).fetchall()
        if in_play:
            removed = [snapshot_id for snapshot_id, _ in in_play]
            db.execute(queries.DELETE_ODDS_OF_SNAPSHOTS, [removed])
            db.execute(queries.DELETE_SNAPSHOTS, [removed])
        scope = {
            *games,
            *(game_id for _, game_id in in_play),
            *(game_id for (game_id,) in db.execute(queries.GAMES_WITH_NO_CLOSE).fetchall()),
            *(
                game_id
                for (game_id,) in db.execute(
                    queries.GAMES_WITH_LATE_CLOSE_TO_CHECK, [LATE_CLOSE.total_seconds()]
                ).fetchall()
            ),
        }
        tips = dict(db.execute(queries.REAL_TIPS).fetchall()) if scope else {}
        by_game: dict[tuple[str, str], list[Taken]] = defaultdict(list)
        about: dict[str, tuple[date, datetime | None]] = {}
        now_labeled: dict[int, tuple[str, bool]] = {}
        for (
            snapshot_id,
            game_id,
            market_set,
            slot_at,
            snapshot_at,
            starts_at,
            is_historical,
            label,
            is_late,
            game_date,
            tip_at,
        ) in db.execute(queries.SNAPSHOTS_TO_LABEL, [sorted(scope)]).fetchall():
            by_game[game_id, market_set].append(
                Taken(snapshot_id, slot_at, snapshot_at, starts_at, is_historical)
            )
            about[game_id] = (game_date, tip_at)
            now_labeled[snapshot_id] = (label, is_late)
        changed: dict[int, tuple[str, bool]] = {}
        for (game_id, market_set), taken in by_game.items():
            game_date, tip_at = about[game_id]
            new_labels = labels(taken, market_set, game_date, tip_at, tips.get(game_id), rules, now)
            for snapshot_id, new in new_labels.items():
                if now_labeled[snapshot_id] != new:
                    changed[snapshot_id] = new
        if changed:
            db.execute(
                queries.SET_SNAPSHOT_LABELS,
                [
                    list(changed),
                    [label for label, _ in changed.values()],
                    [is_late for _, is_late in changed.values()],
                ],
            )
    return Built(len(in_play), len(changed))
