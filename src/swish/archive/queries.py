"""Every SQL statement the archive runs. The table itself is in database/migrations."""

_INSERT_SOURCE_FILES = """
    INSERT INTO ops.source_files (
        file_id, source, endpoint, params, game_id, game_date, fetched_at, path, http_status,
        content_hash, parse_status, parse_error, is_backfill, pull_id
    )
    VALUES {rows}
    ON CONFLICT (file_id) DO NOTHING
"""
_ONE_ROW = "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"


def insert_source_files(rows: int) -> str:
    """One statement that adds ``rows`` manifest rows, with the columns in the order ``manifest.row_of``
    gives them. A file that already has its row is left as it is. One statement for a whole batch is
    many times faster in DuckDB than one for each row.
    """
    return _INSERT_SOURCE_FILES.format(rows=", ".join([_ONE_ROW] * rows))


# The rows that have one of these file IDs or one of these paths. Takes the two as lists.
ROWS_LIKE = """
    SELECT file_id, path, content_hash FROM ops.source_files
    WHERE file_id IN (SELECT unnest(?::BIGINT[])) OR path IN (SELECT unnest(?::VARCHAR[]))
"""


KNOWN_FILES = "SELECT file_id, path, content_hash FROM ops.source_files"

COUNT_FILES = "SELECT count(*) FROM ops.source_files"

FILE_BY_ID = "SELECT path FROM ops.source_files WHERE file_id = ?"

# Only for dev's database, whose list may still hold the files of dev's own archive.
FORGET_FILES = "DELETE FROM ops.source_files"

# The facts a companion file holds, for comparing a rebuilt manifest with the one before it.
ARCHIVE_FACTS = """
    SELECT file_id, source, endpoint, params, game_id, game_date, fetched_at, path, http_status,
           content_hash, is_backfill, pull_id
    FROM ops.source_files
    ORDER BY file_id
"""
