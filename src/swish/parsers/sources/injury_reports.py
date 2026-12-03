"""The injury report parser's reader: the rows of one report, from its PDF.

The NBA's injury report is a table of seven columns: game date, game time, matchup, team, player name,
current status and reason. The date, the time, the matchup and the team are printed once and apply to
the rows below them, a long reason wraps onto several lines, and the table runs across pages. A team
that hasn't filed has one row that says NOT YET SUBMITTED and names no player.

The reader takes each letter and its position from the PDF and rebuilds the table from positions:

- **Columns** are found from the header row, and never from fixed coordinates. The first page always
  has the header. Where a later page has none, it uses the first page's.
- **Rows** are the bands between the table's ruled lines under the player's name. A player's name and
  status are printed once, level with the middle of his reason, so the lines of text alone don't say
  where a row ends.
- **Words** are letters with no gap between them. Some reports have no space characters at all, only
  gaps, so the gap decides.

A report is read whole or not at all. Anything the reader doesn't expect raises an error that says
what and where: a header that isn't the seven columns, a status it doesn't know, text outside the
table, a row with no team above it.

Nothing here opens a file or the database.
"""

import io
import re
from dataclasses import dataclass, replace
from datetime import date, datetime
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo

import pdfplumber

from swish.parsers.errors import ParserError

PARSER = "injury_reports"

SOURCE = "nba_injury"
INJURY_REPORT = "injury_report"
FILES = ((SOURCE, INJURY_REPORT),)

EASTERN = ZoneInfo("America/New_York")

# The seven columns, as the header names them.
COLUMNS = ("Game Date", "Game Time", "Matchup", "Team", "Player Name", "Current Status", "Reason")
_DATE, _TIME, _MATCHUP, _TEAM, _NAME, _STATUS, _REASON = range(7)

# A player's status as the report prints it, and as pregame.injury_reports has it.
STATUSES = {
    "Out": "out",
    "Doubtful": "doubtful",
    "Questionable": "questionable",
    "Probable": "probable",
    "Available": "available",
}
# The row of a team that hasn't filed its report.
NOT_SUBMITTED = "not_submitted"
_NOT_YET_SUBMITTED = "NOT YET SUBMITTED"

# The two programs the NBA has made the report with, by the name each leaves in the file. They lay
# the table out differently: the older one prints the header on every page.
ITEXT = "itext"
GEMBOX = "gembox"
_PRODUCERS = (("itext", ITEXT), ("gembox", GEMBOX))

# Letters closer together than this, in points, are one word. The gap between two words is 2 or more.
_WORD_GAP = 1.0
# How far left of its column's header a word may start, in points.
_COLUMN_SLACK = 3.0
# A ruled line is horizontal when its two ends are this close in height, in points.
_FLAT = 1.0

_TITLE = re.compile(r"^InjuryReport:(\d\d/\d\d/\d\d)(\d\d:\d\d)([AP]M)$")
_FOOTER = re.compile(r"^Page(\d+)of(\d+)$")
_MATCHUP_TEXT = re.compile(r"^([A-Z]{3})@([A-Z]{3})$")
_GAME_TIME = re.compile(r"^\d\d:\d\d \(ET\)$")


@dataclass(frozen=True)
class Entry:
    """One row of a report: a player and his status, or a team that hasn't filed."""

    game_date: date
    # As printed, such as "07:30 (ET)". The report doesn't say morning or evening, and prints a time
    # once for the games that share it. None where the report leaves it blank, as for a playoff game
    # whose time isn't set.
    game_time: str | None
    away_code: str
    home_code: str
    team_name: str
    # As printed, last name first: "Irving, Kyrie". Empty on a not_submitted row.
    player_name: str
    status: str
    # As printed. None on a not_submitted row and where the report gives none.
    reason: str | None


@dataclass(frozen=True)
class Report:
    """One injury report."""

    # The time printed at the top of the report.
    report_at: datetime
    layout: str
    pages: int
    entries: tuple[Entry, ...]
    # Rows that a page break cut in two and the reader put back together.
    rows_joined: int = 0


@dataclass(frozen=True)
class _Word:
    text: str
    x0: float
    top: float
    bottom: float

    @property
    def middle(self) -> float:
        return (self.top + self.bottom) / 2


def _lines(words: list[_Word]) -> list[list[_Word]]:
    """Words in lines of text, top to bottom, each left to right."""
    lines: list[list[_Word]] = []
    for word in sorted(words, key=lambda word: (word.middle, word.x0)):
        if lines and abs(lines[-1][0].middle - word.middle) <= 2.0:
            lines[-1].append(word)
        else:
            lines.append([word])
    return [sorted(line, key=lambda word: word.x0) for line in lines]


def _joined(words: list[_Word]) -> str:
    return "".join(word.text for word in words)


def _text(words: list[_Word]) -> str:
    """The text of one cell. A line that ends inside a hyphenated word runs on into the next."""
    text = ""
    for line in _lines(words):
        text = _run_on(text, " ".join(word.text for word in line))
    return text


def _run_on(text: str, more: str) -> str:
    """One line of a cell after another. A line that ends inside a hyphenated word, as in "Non-",
    takes the next with no space. A hyphen that stands alone is kept apart."""
    if not text:
        return more
    inside_a_word = text.endswith("-") and not text.endswith(" -")
    return text + more if inside_a_word else f"{text} {more}"


def _column_starts(header: list[_Word], page: int) -> list[float]:
    """Where each of the seven columns starts, from the header row."""
    wanted = [name.replace(" ", "") for name in COLUMNS]
    if _joined(header) != "".join(wanted):
        said = " ".join(word.text for word in header)
        raise ParserError(f"The header on page {page} isn't the seven columns. It says: {said}.")
    starts: list[float] = []
    offset, edges = 0, []
    for name in wanted:
        edges.append(offset)
        offset += len(name)
    offset = 0
    for word in header:
        if offset in edges:
            starts.append(word.x0)
        offset += len(word.text)
    if len(starts) != len(COLUMNS):
        raise ParserError(f"The header on page {page} runs two column names together.")
    return starts


class _Reader:
    def __init__(self) -> None:
        self.report_at: datetime | None = None
        self.starts: list[float] | None = None
        self.entries: list[Entry] = []
        self.rows_joined = 0
        self.game_date: date | None = None
        self.game_time: str | None = None
        self.matchup: tuple[str, str] | None = None
        self.team: str | None = None

    # --- one page

    def page(self, number: int, of: int, page: Any) -> None:
        words = [
            _Word(found["text"], found["x0"], found["top"], found["bottom"])
            for found in page.extract_words(x_tolerance=_WORD_GAP, keep_blank_chars=False)
        ]
        lines = _lines(words)
        if not lines:
            raise ParserError(f"Page {number} has no text.")
        self._title(number, lines[0])
        top = max(word.bottom for word in lines[0])
        rest = lines[1:]
        if rest and _joined(rest[0]).startswith("GameDate"):
            starts = _column_starts(rest[0], number)
            if self.starts is not None and any(
                abs(mine - theirs) > _COLUMN_SLACK for mine, theirs in zip(self.starts, starts, strict=True)
            ):
                raise ParserError(f"The columns on page {number} aren't where the first page has them.")
            self.starts = self.starts or starts
            top = max(word.bottom for word in rest[0])
            rest = rest[1:]
        if self.starts is None:
            raise ParserError("The first page has no header row.")
        if rest and (footer := _FOOTER.match(_joined(rest[-1]))):
            if (int(footer[1]), int(footer[2])) != (number, of):
                raise ParserError(f"Page {number} of {of} calls itself page {footer[1]} of {footer[2]}.")
            rest = rest[:-1]
        table = [word for line in rest for word in line]
        if not table:
            return
        rules = self._rules(page, top, _NAME)
        time_rules = self._rules(page, top, _TIME)
        if not rules:
            raise ParserError(f"Page {number} has rows and no ruled lines to tell them apart.")
        if stray := [word.text for word in table if word.middle > rules[-1]]:
            raise ParserError(f"Page {number} has text below its table: {' '.join(stray[:8])}.")
        edges = [top, *rules]
        first = True
        for above, below in pairwise(edges):
            band = [word for word in table if above < word.middle <= below]
            if band:
                # A ruled line above the row in the time column starts a new cell there. The first row
                # of a page may be in a cell that began on the page before.
                new_time = not first and any(abs(height - above) <= _FLAT for height in time_rules)
                self._row(number, band, first, new_time)
                first = False

    def _title(self, number: int, line: list[_Word]) -> None:
        found = _TITLE.match(_joined(line))
        if found is None:
            said = " ".join(word.text for word in line)
            raise ParserError(
                f"Page {number} doesn't start with the report's date and time. It says: {said}."
            )
        printed = datetime.strptime(f"{found[1]} {found[2]} {found[3]}", "%m/%d/%y %I:%M %p")
        report_at = printed.replace(tzinfo=EASTERN)
        if self.report_at is not None and report_at != self.report_at:
            raise ParserError(f"Page {number} is of another report than the first page.")
        self.report_at = report_at

    def _rules(self, page: Any, top: float, column: int) -> list[float]:
        """The heights of the ruled lines across one column, below ``top``, top to bottom."""
        assert self.starts is not None
        across = self.starts[column] + _COLUMN_SLACK
        heights: list[float] = []
        for line in page.lines:
            flat = abs(line["top"] - line["bottom"]) <= _FLAT
            if flat and line["x0"] <= across < line["x1"] and line["top"] > top:
                heights.append(float(line["top"]))
        for rect in page.rects:
            if rect["x0"] <= across < rect["x1"] and rect["bottom"] > top + _FLAT:
                heights.append(float(rect["bottom"]))
        merged: list[float] = []
        for height in sorted(heights):
            if not merged or height - merged[-1] > _FLAT:
                merged.append(height)
        return merged

    # --- one row

    def _cells(self, band: list[_Word]) -> list[str]:
        assert self.starts is not None
        cells: list[list[_Word]] = [[] for _ in COLUMNS]
        for word in band:
            column = max(
                (place for place, start in enumerate(self.starts) if word.x0 >= start - _COLUMN_SLACK),
                default=None,
            )
            if column is None:
                raise ParserError(f"The word {word.text} is left of the table's first column.")
            cells[column].append(word)
        return [_text(cell) for cell in cells]

    def _row(self, page: int, band: list[_Word], first: bool, new_time: bool) -> None:
        cells = self._cells(band)
        where = f"On page {page}, the row that reads '{' '.join(cell for cell in cells if cell)}'"
        if cells[_DATE]:
            try:
                self.game_date = datetime.strptime(cells[_DATE], "%m/%d/%Y").date()
            except ValueError:
                raise ParserError(f"{where} has a game date that isn't a date.") from None
            self.game_time = self.matchup = self.team = None
        if cells[_TIME]:
            if not _GAME_TIME.match(cells[_TIME]):
                raise ParserError(f"{where} has a game time that isn't a time.")
            self.game_time = cells[_TIME]
            self.matchup = self.team = None
        elif new_time and cells[_MATCHUP]:
            # A game with no time set yet. The time above it is another game's.
            self.game_time = None
        if cells[_MATCHUP]:
            found = _MATCHUP_TEXT.match(cells[_MATCHUP])
            if found is None:
                raise ParserError(f"{where} has a matchup that isn't two team codes.")
            self.matchup = (found[1], found[2])
            self.team = None
        if cells[_TEAM]:
            self.team = cells[_TEAM]

        name, status, reason = cells[_NAME], cells[_STATUS], cells[_REASON]
        if not name and not status and reason and reason != _NOT_YET_SUBMITTED and first and self.entries:
            # A row the page break cut in two: the rest of the reason of the last row of the page before.
            if any(cells[:_NAME]):
                raise ParserError(f"{where} has no player and no status.")
            last = self.entries[-1]
            if last.status == NOT_SUBMITTED:
                raise ParserError(f"{where} has no player and no status.")
            self.entries[-1] = replace(last, reason=_run_on(last.reason or "", reason))
            self.rows_joined += 1
            return
        if self.game_date is None or self.matchup is None or self.team is None:
            raise ParserError(f"{where} has no date, matchup or team above it.")
        if not name and not status and reason == _NOT_YET_SUBMITTED:
            status, kept = NOT_SUBMITTED, None
        elif name and status in STATUSES:
            status, kept = STATUSES[status], reason or None
        elif name and status:
            raise ParserError(f"{where} has the status '{status}', which the parser doesn't know.")
        else:
            raise ParserError(f"{where} has no player or no status.")
        self.entries.append(
            Entry(
                game_date=self.game_date,
                game_time=self.game_time,
                away_code=self.matchup[0],
                home_code=self.matchup[1],
                team_name=self.team,
                player_name=name,
                status=status,
                reason=kept,
            )
        )


def layout_of(producer: str | None) -> str:
    """Which program made a report, from the name it left in the file."""
    said = (producer or "").lower()
    for word, layout in _PRODUCERS:
        if word in said:
            return layout
    raise ParserError(
        f"The report was made by a program the parser doesn't know: {producer or 'none named'}."
    )


def read_report(content: bytes) -> Report:
    """The rows of one injury report."""
    try:
        pdf = pdfplumber.open(io.BytesIO(content))
    except Exception as error:
        raise ParserError(f"The report can't be opened as a PDF: {error}.") from error
    with pdf:
        layout = layout_of((pdf.metadata or {}).get("Producer"))
        reader = _Reader()
        pages = len(pdf.pages)
        if not pages:
            raise ParserError("The report has no pages.")
        for number, page in enumerate(pdf.pages, start=1):
            reader.page(number, pages, page)
            page.flush_cache()
    assert reader.report_at is not None
    return Report(
        report_at=reader.report_at,
        layout=layout,
        pages=pages,
        entries=tuple(reader.entries),
        rows_joined=reader.rows_joined,
    )
