"""Every SQL statement the collectors run. The tables themselves are in database/migrations."""

_UPSERT_PULLS = """
    INSERT INTO ops.pulls (
        pull_id, source, endpoint, params, game_id, slot_at, reason, due_at, expires_at, status,
        attempts, last_error, finished_at, credits_used
    )
    VALUES {rows}
    ON CONFLICT (pull_id) DO UPDATE SET
        status = EXCLUDED.status,
        attempts = EXCLUDED.attempts,
        last_error = EXCLUDED.last_error,
        finished_at = EXCLUDED.finished_at,
        credits_used = EXCLUDED.credits_used
"""
_ONE_PULL = "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"


def upsert_pulls(rows: int) -> str:
    """One statement that adds ``rows`` pulls to the pull log, with the columns in the order
    ``pull_log.row_of`` gives them. A pull that is already there has its status brought up to date.
    """
    return _UPSERT_PULLS.format(rows=", ".join([_ONE_PULL] * rows))


_PULLS_HELD = """
    SELECT pull_id, source, endpoint, game_id, reason, due_at
    FROM ops.pulls
    WHERE pull_id IN ({ids})
"""


def pulls_held(ids: int) -> str:
    """Which pull each of ``ids`` pull IDs already belongs to in the pull log."""
    return _PULLS_HELD.format(ids=", ".join("?" * ids))


COUNT_PULLS_BY_STATUS = "SELECT status, count(*) FROM ops.pulls GROUP BY status ORDER BY status"

# The whole pull log, for comparing a rebuilt one with the one before it.
PULLS = """
    SELECT pull_id, source, endpoint, game_id, slot_at, reason, due_at, expires_at, status, attempts,
           last_error, finished_at, credits_used
    FROM ops.pulls
    ORDER BY pull_id
"""

# The list of known gaps, which `swish db seed` loads from its seed file. The collectors load it again
# with the rows swish listed by itself.
DELETE_SOURCE_GAPS = "DELETE FROM ops.source_gaps"
INSERT_SOURCE_GAP = """
    INSERT INTO ops.source_gaps (source, endpoint, game_id, game_date, game, kind, reason, checked_on)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""
