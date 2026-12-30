"""What a person says of a miss the nightly audit flagged: whether they have looked at it, and a note.

The audit is the backtest's (``swish.backtest.audit``) and the note is written on a page, and the UI may
not import the backtest. So the one thing they share is here, next to the door they both use, as
``swish.db.run_queue`` is for the runs. The audit never writes these two columns, and nothing else here
does.
"""

import duckdb

from swish.db import queries
from swish.db.connection import transaction
from swish.db.errors import DatabaseError

__all__ = ["update_review_note"]


def update_review_note(
    db: duckdb.DuckDBPyConnection,
    run_id: str,
    entity_id: str,
    stat_name: str,
    is_reviewed: bool,
    note: str | None,
) -> None:
    """Keep the reviewed mark and the note of one flagged miss, in place of what it had. A note of
    nothing but spaces is no note.

    Raises DatabaseError where the miss isn't flagged any more: a box score corrected since took it away
    before anybody had said a word of it."""
    words = (note or "").strip() or None
    with transaction(db):
        found = db.execute(queries.NOTE_FLAG, [is_reviewed, words, run_id, entity_id, stat_name]).fetchall()
        if not found:
            raise DatabaseError(
                "That miss isn't flagged any more, so nothing was saved. The box score was corrected, and "
                "the audit took the flag away."
            )
