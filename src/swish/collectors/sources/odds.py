"""The odds collector: game lines and player props from The Odds API, which charges credits.

Four kinds of call, each filed under its own endpoint name:

- ``odds``                   game lines. One call returns the moneyline, spread and total of every
                             listed game, and costs one credit for each market.
- ``event_odds``             player props. One call returns one game, and costs one credit for each
                             market that comes back with prices.
- ``historical_odds``        a past game-line snapshot: one that was missed and is bought back, or one
                             of a past season. It costs ten times a live call.
- ``historical_event_odds``  a past snapshot of one game's player props, which only the backfill buys.
                             It costs ten times a live call too.

A past snapshot is the one The Odds API took at or before the time asked for. It keeps one every five
minutes, and the answer says which it is.

Every ten books asked for are charged as one region, so a call's cost is its markets times its regions.
The books are the rows marked active in database/seeds/market.books.csv, and the markets are the rows
of database/seeds/market.markets.csv, by their group. A planned pull holds the books and the markets it
asks for, so a plan file says what each of its calls costs.

When the snapshots are taken:

- on a grid, every 15 minutes from the morning to the last tip of the day. A snapshot that can't be
  fetched within five minutes of its time is missed;
- 15 minutes before each tip time on the NBA's schedule, which is when the pre-tip run is priced;
- 5 minutes and 1 minute before the start time the books give each game. The NBA lists a game on the
  hour or the half hour, and the books usually have it start 10 minutes later and take bets until
  then, so the last snapshot before that is the closing line. The books' start time is read from the
  day's saved game-line responses, the newest first, so these two are planned once a response lists the
  game, and planned again when the books move its start. The ones planned before stay in the plan. A
  game the books never list has no line to close.

The labeled snapshots are the ones the backtests and the scoring use: the morning and afternoon
cutoffs, the snapshots 15 minutes after them that the morning and afternoon runs are priced against, and
each game's pre-tip and closing snapshots. A game that tips before 6:00 PM has its afternoon cutoff 60
minutes before its tip. Labeled snapshots are never held back to save credits, and one that is missed is
bought back.

Props are pulled for each game when its afternoon run is priced, if it tips after the 5:00 PM cutoff,
and at its pre-tip and closing snapshots. A props call needs The Odds API's own ID for the game, which
also comes from the saved game-line responses.

The key is never here. A request names the settings table that holds it, and the fetcher adds it.
"""

import fcntl
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from swish.archive import game_label, read_content, saved_on
from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Check, Job, Request
from swish.collectors.plans import PlannedPull
from swish.collectors.sources.schedule import Game
from swish.common import EASTERN, OddsSettings, Paths, write_whole
from swish.db import read_seed

HOST = "api.the-odds-api.com"
SOURCE = "odds_api"
# The name a plan file gives this collector.
COLLECTOR = "odds"
SPORT = "basketball_nba"

GAME_LINES = "odds"
PROPS = "event_odds"
BOUGHT_BACK = "historical_odds"
PAST_PROPS = "historical_event_odds"
# The two endpoints that sell past snapshots, and the one for each that had them live.
PAST = frozenset({BOUGHT_BACK, PAST_PROPS})
LIVE_OF = {BOUGHT_BACK: GAME_LINES, PAST_PROPS: PROPS}

# The group of the three game-line markets in the markets seed file.
LINES_GROUP = "game_lines"
# A past snapshot costs this many times a live one.
PAST_TIMES = 10
BOOKS_IN_A_REGION = 10

# The settings table that holds the key, and the query parameter the key is sent as.
KEY_TABLE = "odds_api"
_KEY_PARAM = "apiKey"

# The credit counts every response carries: what is left this month, what is used, and what this call
# cost.
REMAINING, USED, LAST = "x-requests-remaining", "x-requests-used", "x-requests-last"
CREDIT_HEADERS = frozenset({REMAINING, USED, LAST})

# A game-line snapshot counts only if it is fetched within this long of its time. Later than that it
# is missed, and the next one is never far off. A labeled one that is missed is bought back.
SNAPSHOT_WITHIN = timedelta(minutes=5)
# A bought-back snapshot that still isn't fetched after this long is left to the backfill.
BUY_BACK_WITHIN = timedelta(days=7)
# The books' start time is taken as a game's only when it is this close to the NBA's listed time.
_SAME_GAME_WITHIN = timedelta(hours=3)
# A snapshot taken this close to a game's start says nothing of the start: the books are by then setting
# the minute the game really starts.
_SETTLING = timedelta(minutes=5)
# A response that fails its check and was charged all the same is not asked for a second time: this wait
# is longer than any odds pull stays open. The response is kept under _rejected for a look. One that
# wasn't charged counts as a call that failed, and the planner leaves this wait out.
_ASK_AGAIN_SECONDS = (BUY_BACK_WITHIN + timedelta(days=1)).total_seconds()

_BASE = f"https://{HOST}/v4"
# Statuses that asking again won't change: the key is refused or out of credits, or the request is wrong.
_REFUSED = frozenset({401, 403, 422})
_KEY = re.compile(r"[a-z0-9_]+")
_EVENT_ID = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class Catalog:
    """Which books and markets are asked for, read from the two seed files."""

    books: tuple[str, ...]
    # The market keys of each group, such as game_lines and props_standard, in the file's order.
    groups: Mapping[str, tuple[str, ...]]

    def markets(self, groups: Iterable[str]) -> tuple[str, ...]:
        """The markets of the named groups together."""
        return tuple(market for group in groups for market in self.groups.get(group, ()))


def catalog(paths: Paths) -> Catalog:
    """Read the books and the markets from database/seeds."""
    books_file = paths.seeds_dir / "market.books.csv"
    markets_file = paths.seeds_dir / "market.markets.csv"
    books_seed, markets_seed = read_seed(books_file), read_seed(markets_file)
    try:
        key, active = books_seed.columns.index("book_key"), books_seed.columns.index("is_active")
        market, group = markets_seed.columns.index("market_key"), markets_seed.columns.index("collect_group")
    except ValueError:
        raise CollectorError(
            f"{books_file} needs the columns book_key and is_active, and {markets_file} needs market_key "
            "and collect_group."
        ) from None
    books = tuple(str(row[key]) for row in books_seed.rows if str(row[active]).lower() == "true")
    groups: dict[str, tuple[str, ...]] = {}
    for row in markets_seed.rows:
        if row[group]:
            groups[str(row[group])] = (*groups.get(str(row[group]), ()), str(row[market]))
    named = [*books, *(each for markets in groups.values() for each in markets)]
    odd = [name for name in named if not _KEY.fullmatch(name)]
    if odd:
        raise CollectorError(
            f'"{odd[0]}" in database/seeds is not a key The Odds API could have. Its keys are lowercase '
            "letters, digits and underscores."
        )
    if not books:
        raise CollectorError(f"{books_file} marks no book active, so there are no odds to ask for.")
    if not groups.get(LINES_GROUP):
        raise CollectorError(f"{markets_file} has no market in the {LINES_GROUP} group.")
    return Catalog(books=books, groups=groups)


def check_groups(rules: OddsSettings, known: Catalog) -> None:
    """Refuse a prop group in the settings that the markets seed file doesn't have."""
    props = rules.props
    for name in (*props.morning, *props.afternoon, *props.pre_tip, *props.closing):
        if not known.groups.get(name):
            raise CollectorError(
                f'config/collectors.toml asks for the prop group "{name}", and no market in '
                "database/seeds/market.markets.csv belongs to it."
            )


# Credits.


@dataclass(frozen=True)
class Credits:
    """What The Odds API last said of the month's credits."""

    remaining: int
    used: int
    at: datetime


def _count(value: str | None) -> int | None:
    try:
        count = int(float(value)) if value is not None else None
    except ValueError:
        return None
    return count if count is not None and count >= 0 else None


def charged(headers: Mapping[str, str]) -> int | None:
    """The credits a call cost, from its response headers. None when the response didn't say."""
    return _count(headers.get(LAST))


def credits_in(headers: Mapping[str, str], at: datetime) -> Credits | None:
    """The credit counts in a response's headers, or None if it carries none."""
    remaining, used = _count(headers.get(REMAINING)), _count(headers.get(USED))
    if remaining is None or used is None:
        return None
    return Credits(remaining=remaining, used=used, at=at.astimezone(UTC))


def read_credits(paths: Paths) -> Credits | None:
    """The last credit counts a response gave, or None if none has been recorded here."""
    try:
        raw = json.loads(paths.odds_credits_file.read_text())
        return Credits(int(raw["remaining"]), int(raw["used"]), datetime.fromisoformat(raw["at"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def note_credits(paths: Paths, headers: Mapping[str, str], at: datetime) -> Credits | None:
    """Record the credit counts of a response, and return the newest counts on record. None when the
    response carries none.

    The timed run, the daily run and the backfill can all be calling The Odds API at once. Each records
    its counts under a lock, and counts older than the ones on record are left out. The newer ones are
    returned then, so that a program with a limit to keep holds it against what really remains.
    """
    counts = credits_in(headers, at)
    if counts is None:
        return None
    file = paths.writable(paths.odds_credits_file)
    lock = paths.writable(paths.odds_credits_lock_file)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        held = read_credits(paths)
        if held is not None and held.at > counts.at:
            return held
        said = {"remaining": counts.remaining, "used": counts.used, "at": counts.at.isoformat()}
        write_whole(file, json.dumps(said) + "\n")
    return counts


def cost(pull: PlannedPull) -> int:
    """The most a planned odds pull can cost: its markets times its regions, and ten times that for a
    past snapshot. A props call is charged only for the markets that come back."""
    markets = len(str(pull.params.get("markets", "")).split(","))
    regions = math.ceil(len(str(pull.params.get("bookmakers", "")).split(",")) / BOOKS_IN_A_REGION)
    return markets * regions * (PAST_TIMES if pull.endpoint in PAST else 1)


# What a saved game-line response says of a game.


@dataclass(frozen=True)
class Listed:
    """A game as The Odds API lists it: its ID there, and when the books have it start."""

    event_id: str
    starts_at: datetime


def _time(text: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _is_team(full: Any, name: str) -> bool:
    """Whether a full team name, such as Philadelphia 76ers, is the team the schedule calls 76ers."""
    full, name = str(full).casefold(), name.casefold()
    return bool(name) and (full == name or full.endswith(" " + name))


def match(
    games: Sequence[Game], events: Any, fetched_at: datetime, lead: timedelta = timedelta(0)
) -> dict[str, Listed]:
    """Find the schedule's games in a game-line response, by their teams and their time.

    A game that had started when the response was fetched is left out: by then its start time is the
    real one and no longer the one the books planned for. With ``lead``, so is a game due to start
    within that long of the fetch.
    """
    found: dict[str, Listed] = {}
    if not isinstance(events, list):
        return found
    for event in events:
        if not isinstance(event, dict):
            continue
        starts_at, event_id = _time(event.get("commence_time")), str(event.get("id"))
        if starts_at is None or starts_at <= fetched_at + lead or not _EVENT_ID.fullmatch(event_id):
            continue
        for game in games:
            if (
                game.game_id not in found
                and game.tip_at is not None
                and abs(starts_at - game.tip_at) <= _SAME_GAME_WITHIN
                and _is_team(event.get("home_team"), game.home_name)
                and _is_team(event.get("away_team"), game.away_name)
            ):
                found[game.game_id] = Listed(event_id=event_id, starts_at=starts_at)
                break
    return found


def listings(paths: Paths, season: str, day: date, games: Sequence[Game]) -> dict[str, Listed]:
    """What the day's saved game-line responses say of each game, by its NBA game ID.

    The newest response that lists a game decides, because the books move a start during the day, now and
    then by an hour, and the closing snapshot goes with it. In the last five minutes before the start it
    stays as it was: by then the books are setting the minute the game really starts, and following that
    would take the closing snapshot again and again. A game first listed within those minutes has the
    start it was first listed with.
    """
    found: dict[str, Listed] = {}
    wanted = [game for game in games if game.tip_at is not None]
    saved = saved_on(paths, SOURCE, GAME_LINES, season, day)
    for in_order, lead in ((saved[::-1], _SETTLING), (saved, timedelta(0))):
        for companion in in_order:
            left = [game for game in wanted if game.game_id not in found]
            if not left:
                return found
            try:
                events = json.loads(read_content(paths, companion))
            except ValueError:
                continue
            found.update(match(left, events, companion.fetched_at, lead))
    return found


def last_listed_at(paths: Paths, season: str, day: date) -> datetime | None:
    """When the day's newest game-line response was fetched, or None if none is saved."""
    saved = saved_on(paths, SOURCE, GAME_LINES, season, day)
    return saved[-1].fetched_at if saved else None


# Planning.


def _clock(day: date, text: str) -> datetime:
    return datetime.combine(day, time.fromisoformat(text), EASTERN).astimezone(UTC)


def cutoffs(day: date, tip: datetime, rules: OddsSettings) -> tuple[datetime, datetime]:
    """A game's morning and afternoon cutoffs. The afternoon one is earlier for a game that tips soon after
    it: ``afternoon_before_tip_minutes`` before the tip. Each run is priced ``priced_after_minutes`` later."""
    early = tip - timedelta(minutes=rules.afternoon_before_tip_minutes)
    return _clock(day, rules.morning_at), min(_clock(day, rules.afternoon_at), early)


def _start(game: Game, listed: Mapping[str, Listed], assume_from: datetime | None) -> datetime | None:
    """The start time a game's last snapshots are planned around: the books', once it is known.

    A game the books haven't listed gets none while its day is still going. Once ``assume_from`` has
    passed the NBA's listed time, that time stands in. That is how a day that is over gets the
    snapshots it should have had, and how a day that is only being priced gets its whole plan.
    """
    assert game.tip_at is not None
    if game.game_id in listed:
        # To the minute. A start of 5:01:10 PM would put the closing snapshot ten seconds after the one of
        # 5:00 PM, which would then have to be fetched within those ten seconds.
        return listed[game.game_id].starts_at.replace(second=0, microsecond=0)
    return game.tip_at if assume_from is not None and assume_from >= game.tip_at else None


def _planned(
    endpoint: str, day: date, season: str, at: datetime, end: datetime, markets: Iterable[str], books: Catalog
) -> PlannedPull:
    return PlannedPull(
        collector=COLLECTOR,
        source=SOURCE,
        endpoint=endpoint,
        params={"bookmakers": ",".join(books.books), "markets": ",".join(markets)},
        season=season,
        game_date=day,
        slot_at=at,
        reason="scheduled",
        due_at=at,
        expires_at=end,
        not_before=at,
        timed=True,
        retry_turned_down_seconds=_ASK_AGAIN_SECONDS,
    )


def planned(
    day: date,
    games: Sequence[Game],
    rules: OddsSettings,
    books: Catalog,
    season: str,
    listed: Mapping[str, Listed],
    assume_from: datetime | None = None,
) -> list[PlannedPull]:
    """The day's odds pulls: every game-line snapshot, and each game's prop snapshots.

    ``games`` are the games played on ``day``, and ``listed`` is what the saved game-line responses say
    of them. Empty on a day without games.
    """
    playing = [game for game in games if game.tip_at is not None]
    if not playing:
        return []
    tips = sorted({game.tip_at for game in playing if game.tip_at is not None})
    step = timedelta(minutes=rules.grid_every_minutes)
    pre_tip, closing = timedelta(minutes=rules.pre_tip_minutes), timedelta(minutes=rules.closing_minutes)
    priced = timedelta(minutes=rules.priced_after_minutes)

    # Game lines. Each time maps to whether it is labeled, and to a time it must be fetched by.
    labeled: dict[datetime, bool] = {}
    by: dict[datetime, datetime] = {}

    def add(at: datetime, is_labeled: bool, end: datetime | None = None) -> None:
        labeled[at] = labeled.get(at, False) or is_labeled
        if end is not None:
            by[at] = min(by.get(at, end), end)

    first = _clock(day, rules.grid_from)
    at = first
    while at <= tips[-1]:
        add(at, False)
        at += step
    for tip in tips:
        # Each run's cutoff and the snapshot it is priced against, for a game that hasn't tipped by then.
        for cutoff in cutoffs(day, tip, rules):
            for at in (cutoff, cutoff + priced):
                if first <= at < tip:
                    add(at, True)
        add(tip - pre_tip, True)
    starts = {game.game_id: _start(game, listed, assume_from) for game in playing}
    for start in sorted({start for start in starts.values() if start is not None}):
        for minutes in rules.also_before_start_minutes:
            add(start - timedelta(minutes=minutes), False, start)
        add(start - closing, True, start)

    lines = books.markets([LINES_GROUP])
    times = sorted(labeled)
    pulls: list[PlannedPull] = []
    for at, following in zip(times, [*times[1:], times[-1] + step], strict=True):
        # A snapshot must be close to its time, and gives way to the next one if that comes sooner.
        end = min(following, by.get(at, following), at + SNAPSHOT_WITHIN)
        pull = _planned(GAME_LINES, day, season, at, end, lines, books)
        pulls.append(pull.model_copy(update={"labeled": labeled[at]}))

    # Props, one call for each game at each of its snapshots: when its morning and afternoon runs are
    # priced, and at its pre-tip and closing snapshots. Live, the morning has no prop groups. A game that
    # tips by afternoon_at gets no afternoon props, as before the runs were priced later, so moving them
    # adds no calls.
    afternoon_at = _clock(day, rules.afternoon_at)
    for game in sorted(playing, key=lambda game: (game.tip_at, game.game_id)):
        assert game.tip_at is not None
        if not (game.away and game.home):
            # A game whose teams aren't known yet, such as a final before its semifinals are played.
            continue
        morning, afternoon = cutoffs(day, game.tip_at, rules)
        asks: list[tuple[datetime, list[str], datetime]] = []
        if game.tip_at > morning + priced:
            asks.append((morning + priced, rules.props.morning, morning + priced + step))
        if game.tip_at > afternoon_at:
            asks.append((afternoon + priced, rules.props.afternoon, afternoon + priced + step))
        asks.append((game.tip_at - pre_tip, rules.props.pre_tip, game.tip_at - pre_tip + step))
        game_start = starts[game.game_id]
        if game_start is not None:
            asks.append((game_start - closing, rules.props.closing, game_start))
        # Two snapshots at the same minute, as for a game that tips at a quarter past five, are one call.
        groups: dict[datetime, list[str]] = {}
        ends: dict[datetime, datetime] = {}
        for at, names, end in asks:
            groups[at] = [*groups.get(at, []), *(name for name in names if name not in groups.get(at, []))]
            ends[at] = min(ends.get(at, end), end)
        for at in sorted(groups):
            if not groups[at]:
                continue
            pull = _planned(PROPS, day, season, at, ends[at], books.markets(groups[at]), books)
            label = game_label(game.away, game.home, game.game_id)
            pulls.append(pull.model_copy(update={"game_id": game.game_id, "label": label, "labeled": True}))
    return pulls


def buy_back(missed: PlannedPull, due_at: datetime) -> PlannedPull:
    """The pull that buys a missed game-line snapshot from the historical endpoint.

    It asks for the snapshot as it stood at the missed pull's time, and is due the next morning.
    """
    if missed.endpoint != GAME_LINES or missed.slot_at is None:
        raise CollectorError(
            f"The pull {missed.key} is not a game-line snapshot, so it can't be bought back."
        )
    return PlannedPull(
        collector=COLLECTOR,
        source=SOURCE,
        endpoint=BOUGHT_BACK,
        params={**missed.params, "date": f"{missed.slot_at.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"},
        season=missed.season,
        game_date=missed.game_date,
        slot_at=missed.slot_at,
        reason="buy_back",
        due_at=due_at,
        expires_at=due_at + BUY_BACK_WITHIN,
        retry_turned_down_seconds=_ASK_AGAIN_SECONDS,
        labeled=True,
    )


def past(pull: PlannedPull, reason: str = "backfill") -> PlannedPull:
    """A game-line or props snapshot as the historical endpoints sell it: as it stood at its time."""
    if pull.endpoint not in (GAME_LINES, PROPS) or pull.slot_at is None:
        raise CollectorError(f"The pull {pull.key} is not an odds snapshot, so it can't be bought later.")
    return PlannedPull(
        collector=COLLECTOR,
        source=SOURCE,
        endpoint=BOUGHT_BACK if pull.endpoint == GAME_LINES else PAST_PROPS,
        params={**pull.params, "date": f"{pull.slot_at.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"},
        season=pull.season,
        game_date=pull.game_date,
        game_id=pull.game_id,
        label=pull.label,
        slot_at=pull.slot_at,
        reason=reason,
        due_at=pull.slot_at,
        retry_turned_down_seconds=_ASK_AGAIN_SECONDS,
        labeled=pull.labeled,
    )


def past_listings(paths: Paths, season: str, day: date, games: Sequence[Game]) -> dict[str, Listed]:
    """What a past day's saved game-line snapshots say of each game, by its NBA game ID.

    The whole day is known, so the last snapshot taken before a game started decides. When the books
    moved a game's start during the day, as they do when they had it at the wrong time, the closing
    snapshot is then planned around the start they settled on. A snapshot's own time stands in for the
    fetch time. A snapshot taken in the last five minutes before a game's start doesn't count for it:
    by then the books are setting the minute the game really starts, which would move the closing
    snapshot by a minute and buy the same snapshot twice.

    The live collectors' own snapshots of the day count like the ones bought since. Both give a game the
    same ID.
    """
    found: dict[str, Listed] = {}
    wanted = [game for game in games if game.tip_at is not None]
    saved = [
        companion
        for endpoint in (GAME_LINES, BOUGHT_BACK)
        for companion in saved_on(paths, SOURCE, endpoint, season, day)
    ]
    newest_first = sorted(
        saved, key=lambda each: (each.slot_at or each.fetched_at, each.file_id), reverse=True
    )
    for companion in newest_first:
        left = [game for game in wanted if game.game_id not in found]
        if not left:
            break
        try:
            whole = json.loads(read_content(paths, companion))
        except ValueError:
            continue
        if companion.endpoint == GAME_LINES:
            # A live response is the list of games itself, as it stood when it was fetched.
            found.update(match(left, whole, companion.fetched_at, _SETTLING))
            continue
        taken_at = _time(whole.get("timestamp")) if isinstance(whole, dict) else None
        if taken_at is not None:
            found.update(match(left, whole.get("data"), taken_at, _SETTLING))
    return found


# Checks.


def _is_event(event: Any) -> bool:
    return (
        isinstance(event, dict)
        and isinstance(event.get("id"), str)
        and _time(event.get("commence_time")) is not None
        and isinstance(event.get("home_team"), str)
        and isinstance(event.get("away_team"), str)
        and isinstance(event.get("bookmakers"), list)
    )


def check_lines(content: bytes) -> str | None:
    """Valid JSON, and a list of games. An empty list is an answer: no game is listed."""
    try:
        events = json.loads(content)
    except ValueError:
        return "it is not valid JSON"
    if not isinstance(events, list):
        return "it is not a list of games"
    if not all(_is_event(event) for event in events):
        return "one of its games lacks an ID, a start time, its teams or its list of books"
    return None


def check_props(event_id: str) -> Check:
    """The check for one game's props: valid JSON, and the one game that was asked for."""

    def check(content: bytes) -> str | None:
        try:
            event = json.loads(content)
        except ValueError:
            return "it is not valid JSON"
        if not _is_event(event):
            return "it is not one game with its ID, its start time, its teams and its list of books"
        if event["id"] != event_id:
            return "it is a different game from the one asked for"
        return None

    return check


def check_bought_back(content: bytes) -> str | None:
    """Valid JSON: a past snapshot, with its time and its list of games."""
    try:
        whole = json.loads(content)
    except ValueError:
        return "it is not valid JSON"
    if not isinstance(whole, dict) or _time(whole.get("timestamp")) is None:
        return "it doesn't say which snapshot it is"
    return check_lines(json.dumps(whole.get("data")).encode())


def check_past_props(event_id: str) -> Check:
    """The check for a past snapshot of one game's props: it says which snapshot it is, and holds the
    one game that was asked for."""
    check_event = check_props(event_id)

    def check(content: bytes) -> str | None:
        try:
            whole = json.loads(content)
        except ValueError:
            return "it is not valid JSON"
        if not isinstance(whole, dict) or _time(whole.get("timestamp")) is None:
            return "it doesn't say which snapshot it is"
        return check_event(json.dumps(whole.get("data")).encode())

    return check


# Jobs.


def _job(pull: PlannedPull, path: str, check: Check, extra: Mapping[str, str] | None = None) -> Job:
    books, markets = str(pull.params.get("bookmakers", "")), str(pull.params.get("markets", ""))
    if not all(_KEY.fullmatch(name) for name in (*books.split(","), *markets.split(","))):
        raise CollectorError(f"The planned pull {pull.key} doesn't name its books and its markets.")
    params = {"bookmakers": books, "markets": markets, "oddsFormat": "american", "dateFormat": "iso"}
    request = Request(
        host=HOST,
        url=f"{_BASE}/{path}",
        params=params | dict(extra or {}),
        key_from=KEY_TABLE,
        key_param=_KEY_PARAM,
        follow_redirects=False,
    )
    return Job(
        pull=replace(
            pull.archive_pull(),
            params=dict(request.params),
            url=request.url,
            # A past snapshot's fetch time says nothing about when its prices were known.
            is_backfill=pull.endpoint in PAST,
        ),
        request=request,
        check=check,
        final_statuses=_REFUSED,
        needs_headers=CREDIT_HEADERS,
    )


def job_for_pull(pull: PlannedPull, event_id: str | None = None) -> Job:
    """The job that carries out one planned odds pull. A props pull needs the game's Odds API ID."""
    if pull.endpoint == GAME_LINES:
        return _job(pull, f"sports/{SPORT}/odds", check_lines)
    asked = str(pull.params.get("date", ""))
    if pull.endpoint in PAST and _time(asked) is None:
        raise CollectorError(f"The planned pull {pull.key} doesn't say which past snapshot to buy.")
    if pull.endpoint == BOUGHT_BACK:
        return _job(pull, f"historical/sports/{SPORT}/odds", check_bought_back, {"date": asked})
    if pull.endpoint in (PROPS, PAST_PROPS):
        if event_id is None or not _EVENT_ID.fullmatch(event_id):
            raise CollectorError(
                f"The props pull {pull.key} needs The Odds API's ID for its game, which comes from a saved "
                "game-line response that lists the game."
            )
        if pull.endpoint == PROPS:
            return _job(pull, f"sports/{SPORT}/events/{event_id}/odds", check_props(event_id))
        path = f"historical/sports/{SPORT}/events/{event_id}/odds"
        return _job(pull, path, check_past_props(event_id), {"date": asked})
    raise CollectorError(f'The odds collector has no endpoint called "{pull.endpoint}".')
