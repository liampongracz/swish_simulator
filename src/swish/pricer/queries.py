"""Every SQL statement of the pricer.

The pricer reads the market's seed tables, the odds of a snapshot, a run's row and the confirmed
starters, and writes market.consensus and the output tables. A statement returns plain values in a
stated order, and the Python that reads it does the arithmetic.
"""

SET_UTC = "SET TimeZone = 'UTC'"


def _insert_lists(table: str, columns: tuple[str, ...]) -> str:
    """One statement that inserts any number of rows: each value is a list with one entry a row, as
    the parsers insert theirs. Row by row is a thousand times slower."""
    names = ", ".join(column.split()[0] for column in columns)
    lists = ", ".join(f"unnest(CAST(? AS {column.split(maxsplit=1)[1]}[]))" for column in columns)
    return f"INSERT INTO {table} ({names}) SELECT {lists}"


MARKETS = """
    SELECT market_key, scope, period, stat_name, settle_rule, collect_group
    FROM market.markets
    ORDER BY market_key
"""

BOOKS = "SELECT book_key, is_sharp, is_bettable FROM market.books ORDER BY book_key"

# The snapshots asked for: their game, market set, the time their prices were known and the time
# they were made for.
SNAPSHOTS = """
    SELECT snapshot_id, game_id, market_set, snapshot_at, slot_at, snapshot_label, is_late_close
    FROM market.odds_snapshots
    WHERE snapshot_id IN (SELECT unnest(?))
    ORDER BY snapshot_id
"""

ODDS = """
    SELECT snapshot_id, book_key, market_key, player_id, outcome, line, price_decimal, book_updated_at
    FROM market.odds
    WHERE snapshot_id IN (SELECT unnest(?))
"""

# A game's snapshots made for one time. A live one counts for its time only when fetched within 5
# minutes after it (docs/decisions/2026-11-30-the-cutoff-and-the-price.md).
SLOT_SNAPSHOTS = """
    SELECT snapshot_id
    FROM market.odds_snapshots
    WHERE game_id = ? AND slot_at = ?
        AND (is_historical OR snapshot_at <= slot_at + INTERVAL 5 MINUTE)
    ORDER BY snapshot_id
"""

# The snapshots whose pricing decides a run's flags: of each market set, the first pull with prices
# made for the run's pricing time or after it, up to a time. A pull is the snapshots made for one
# time, as the calls of one props pull are, and is found by that time whenever it was fetched. Where
# no pull was made for the pricing time, as for the game lines of a tip off the 15-minute grid, or it
# was missed, the next one before the bound stands in. A close stands in only when it was made for
# the time itself: a snapshot is labelled the close once the game has started, so a close found as a
# stand-in would decide flags after the fact.
REFERENCE_SNAPSHOTS = """
    SELECT snapshot_id
    FROM market.odds_snapshots
    WHERE game_id = ? AND prices > 0 AND coalesce(slot_at, snapshot_at) BETWEEN ? AND ?
        AND (snapshot_label <> 'closing' OR slot_at = ?)
    QUALIFY coalesce(slot_at, snapshot_at)
        = min(coalesce(slot_at, snapshot_at)) OVER (PARTITION BY market_set)
    ORDER BY snapshot_id
"""

# A game's newest snapshots of each market set taken at or before a time, with prices: what a run made
# at no slot of its own, such as a news run, is priced against. The snapshots of one pull share its
# slot.
LATEST_SNAPSHOTS = """
    SELECT snapshot_id
    FROM market.odds_snapshots
    WHERE game_id = ? AND snapshot_at <= ? AND prices > 0
    QUALIFY coalesce(slot_at, snapshot_at)
        = max(coalesce(slot_at, snapshot_at)) OVER (PARTITION BY market_set)
    ORDER BY snapshot_id
"""

# Of some snapshots, those the pricer has read, whether or not they gave it a market.
READ_SNAPSHOTS = """
    SELECT snapshot_id
    FROM market.consensus_reads
    WHERE snapshot_id IN (SELECT unnest(?))
    ORDER BY snapshot_id
"""

# A game's closing snapshots: one of game lines, and up to three of props.
CLOSING_SNAPSHOTS = """
    SELECT snapshot_id
    FROM market.odds_snapshots
    WHERE game_id = ? AND snapshot_label = 'closing'
    ORDER BY snapshot_id
"""

# A game's snapshots taken from a time on, for pricing a run against what came after it.
SNAPSHOTS_FROM = """
    SELECT snapshot_id
    FROM market.odds_snapshots
    WHERE game_id = ? AND snapshot_at >= ?
    ORDER BY snapshot_at, snapshot_id
"""

# The snapshots with prices the pricer hasn't read, taken from a time on, or of any age.
WITHOUT_CONSENSUS = """
    SELECT snapshots.snapshot_id
    FROM market.odds_snapshots AS snapshots
    WHERE snapshots.prices > 0 AND (CAST(? AS TIMESTAMPTZ) IS NULL OR snapshots.snapshot_at >= ?)
        AND NOT EXISTS (
            SELECT 1 FROM market.consensus_reads AS reads WHERE reads.snapshot_id = snapshots.snapshot_id
        )
    ORDER BY snapshots.snapshot_id
"""

# Of some snapshots, those the pricer read a market from.
WITH_CONSENSUS = """
    SELECT snapshot_id
    FROM market.consensus_reads
    WHERE snapshot_id IN (SELECT unnest(?)) AND consensus_rows > 0
    ORDER BY snapshot_id
"""

# Every snapshot of some games, or of every game, for a rebuild.
GAME_SNAPSHOTS = """
    SELECT snapshot_id FROM market.odds_snapshots
    WHERE game_id IN (SELECT unnest(?)) AND prices > 0
    ORDER BY snapshot_id
"""
EVERY_SNAPSHOT = "SELECT snapshot_id FROM market.odds_snapshots WHERE prices > 0 ORDER BY snapshot_id"

CONSENSUS = """
    SELECT snapshot_id, market_key, player_id, outcome, line, market_prob, market_prob_power, n_books,
        avg_vig, is_thin, is_one_sided
    FROM market.consensus
    WHERE snapshot_id IN (SELECT unnest(?))
    ORDER BY snapshot_id, market_key, player_id NULLS FIRST, outcome, line NULLS FIRST
"""

DELETE_CONSENSUS = "DELETE FROM market.consensus WHERE snapshot_id IN (SELECT unnest(?))"

DELETE_READS = "DELETE FROM market.consensus_reads WHERE snapshot_id IN (SELECT unnest(?))"

# Each snapshot read, with the rows it gave.
INSERT_READS = """
    INSERT INTO market.consensus_reads (snapshot_id, consensus_rows, read_at, code_commit)
    SELECT asked.snapshot_id, count(consensus.snapshot_id), current_timestamp, ?
    FROM (SELECT unnest(CAST(? AS BIGINT[])) AS snapshot_id) AS asked
    LEFT JOIN market.consensus AS consensus ON consensus.snapshot_id = asked.snapshot_id
    GROUP BY asked.snapshot_id
"""

INSERT_CONSENSUS = _insert_lists(
    "market.consensus",
    (
        "snapshot_id BIGINT", "market_key VARCHAR", "player_id INTEGER", "outcome VARCHAR", "line DOUBLE",
        "market_prob DOUBLE", "market_prob_power DOUBLE", "n_books INTEGER", "avg_vig DOUBLE",
        "is_thin BOOLEAN", "is_one_sided BOOLEAN", "code_commit VARCHAR",
    ),
)  # fmt: skip

# The teams of a game with five confirmed starters known at a cutoff.
CONFIRMED_TEAMS = """
    WITH latest AS (
        SELECT team_id, max(known_at) AS known_at
        FROM pregame.lineups
        WHERE game_id = ? AND lineup_type = 'confirmed' AND known_at <= ?
        GROUP BY team_id
    )
    SELECT lineups.team_id
    FROM pregame.lineups AS lineups
    JOIN latest ON latest.team_id = lineups.team_id AND latest.known_at = lineups.known_at
    WHERE lineups.game_id = ? AND lineups.lineup_type = 'confirmed' AND lineups.is_starter
    GROUP BY lineups.team_id
    HAVING count(*) >= 5
"""

RUN_COLUMNS = (
    "run_id", "game_id", "run_type", "cutoff_at", "run_at", "feature_set_id", "model_versions",
    "override_ids", "n_sims", "seed", "sims_path", "backtest_run_id", "stage", "base_run_id",
    "context_hash", "code_commit", "runtime_seconds", "checks_passed", "checks", "cutoff_label",
    "request_id", "stale_inputs",
)  # fmt: skip

RUN = f"SELECT {', '.join(RUN_COLUMNS)} FROM output.projection_runs WHERE run_id = ?"

DELETE_RUN = "DELETE FROM output.projection_runs WHERE run_id = ?"

INSERT_RUN = f"""
    INSERT INTO output.projection_runs ({", ".join(RUN_COLUMNS)})
    VALUES ({", ".join("?" for _ in RUN_COLUMNS)})
"""

# The newest live run of each of some games that passed its checks and kept its simulated games.
NEWEST_RUNS = """
    SELECT latest.game_id, latest.run_id
    FROM api.latest_runs AS latest
    JOIN output.projection_runs AS runs USING (run_id)
    WHERE latest.is_newest AND latest.game_id IN (SELECT unnest(?)) AND runs.sims_path IS NOT NULL
    ORDER BY latest.game_id
"""

# The newest run of each scored cutoff of each of some games that a later run has overtaken, where it
# kept its simulated games. A news run made between such a run's cutoff and the pull that decides its
# flags becomes the game's newest, and the scored run still waits for that pull. For a morning or
# afternoon run that is minutes, by design. A pre-tip run waits only where its pull was read late.
OVERTAKEN_SCORED_RUNS = """
    SELECT latest.game_id, latest.run_id
    FROM api.latest_runs AS latest
    JOIN output.projection_runs AS runs USING (run_id)
    WHERE NOT latest.is_newest AND latest.cutoff_label IN ('morning', 'afternoon', 'pre_tip')
        AND latest.game_id IN (SELECT unnest(?)) AND runs.sims_path IS NOT NULL
    ORDER BY latest.game_id, latest.run_id
"""

# The newest shadow run of each scored cutoff of each of some games, where it passed its checks and
# kept its simulated games: the scored run made again with its overrides left out. No view of the
# newest runs has a shadow run, so it is found here, to be priced by the snapshots its scored run is.
# The run it repeats has to be the newest of its cutoff still. A scored run made again by hand leaves
# the old one's shadow with nothing to be scored beside.
SHADOW_SCORED_RUNS = """
    SELECT shadow.game_id, shadow.run_id
    FROM output.projection_runs AS shadow
    JOIN api.latest_runs AS latest
        ON latest.run_id = shadow.base_run_id AND latest.cutoff_label = shadow.cutoff_label
    WHERE shadow.run_type = 'shadow' AND shadow.checks_passed AND shadow.sims_path IS NOT NULL
        AND shadow.cutoff_label IN ('morning', 'afternoon', 'pre_tip')
        AND shadow.game_id IN (SELECT unnest(?))
    QUALIFY row_number() OVER (
        PARTITION BY shadow.game_id, shadow.cutoff_label ORDER BY shadow.run_at DESC, shadow.run_id DESC
    ) = 1
    ORDER BY shadow.game_id, shadow.run_id
"""

DELETE_PROJECTIONS = "DELETE FROM output.projections WHERE run_id = ?"

INSERT_PROJECTIONS = _insert_lists(
    "output.projections",
    (
        "run_id VARCHAR", "entity_type VARCHAR", "entity_id VARCHAR", "stat_name VARCHAR", "period VARCHAR",
        "mean DOUBLE", "sd DOUBLE", "p10 DOUBLE", "p25 DOUBLE", "p50 DOUBLE", "p75 DOUBLE", "p90 DOUBLE",
        "p_plays DOUBLE", "is_bimodal BOOLEAN",
    ),
)  # fmt: skip

DELETE_MARKET_PROJECTIONS = "DELETE FROM output.market_projections WHERE run_id = ?"

MARKET_PROJECTION_KEYS = """
    SELECT market_key, player_id, outcome, line FROM output.market_projections WHERE run_id = ?
"""

INSERT_MARKET_PROJECTIONS = _insert_lists(
    "output.market_projections",
    (
        "run_id VARCHAR", "market_key VARCHAR", "player_id INTEGER", "outcome VARCHAR", "line DOUBLE",
        "model_prob DOUBLE", "push_prob DOUBLE", "fair_price_american INTEGER", "n_games INTEGER",
    ),
)  # fmt: skip

DELETE_EDGES = "DELETE FROM output.market_edges WHERE run_id = ? AND snapshot_id IN (SELECT unnest(?))"

PRICED_SNAPSHOTS = "SELECT DISTINCT snapshot_id FROM output.market_edges WHERE run_id = ?"

INSERT_EDGES = _insert_lists(
    "output.market_edges",
    (
        "run_id VARCHAR", "snapshot_id BIGINT", "market_key VARCHAR", "player_id INTEGER", "outcome VARCHAR",
        "line DOUBLE", "model_prob DOUBLE", "market_prob DOUBLE", "edge DOUBLE", "blend_prob DOUBLE",
        "best_book_key VARCHAR", "best_line DOUBLE", "best_price_decimal DOUBLE", "best_model_prob DOUBLE",
        "prob_se DOUBLE", "ev DOUBLE", "is_off_market BOOLEAN", "status VARCHAR", "priced_at TIMESTAMPTZ",
        "code_commit VARCHAR", "best_blend_prob DOUBLE", "blend_ev DOUBLE",
    ),
)  # fmt: skip

MODEL_VERSION_EXISTS = "SELECT 1 FROM model.model_versions WHERE model_version_id = ?"

INSERT_MODEL_VERSION = """
    INSERT INTO model.model_versions (
        model_version_id, component, feature_set_id, train_start, train_end, code_commit, params_path,
        metrics, status, fitted_at
    ) VALUES (?, 'pricer', NULL, NULL, NULL, ?, 'config/pricer.toml', ?, 'active', ?)
"""
