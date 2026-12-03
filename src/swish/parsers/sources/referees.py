"""The referee parser's reader: the crews of one day, from the NBA's referee assignments page.

The page shows the current day only. It has a section for each league, each with a heading, the day's
date and a table: one row a game, with the game as ``Memphis @ Detroit`` and a column for the crew
chief, the referee, the umpire and the alternate, each written as ``Scott Foster (#48)``. Only the NBA's
section is read. Early in the morning the table is there with no rows, since the crews are posted at
about 9 AM Eastern.

A page is read whole or not at all. A page with no NBA section, a table whose columns aren't the five
expected, a game that isn't two teams or an official with no number raises an error that says what.

Nothing here opens a file or the database.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from html.parser import HTMLParser

from swish.parsers.errors import ParserError

PARSER = "referees"

SOURCE = "nba_officials"
REFEREE_PAGE = "referee_assignments"
FILES = ((SOURCE, REFEREE_PAGE),)

# The heading of the section that is read.
NBA_SECTION = "NBA Referee Assignments"

CREW_CHIEF = "crew_chief"
REFEREE = "referee"
UMPIRE = "umpire"
ALTERNATE = "alternate"
# The table's columns after the game, as the page names them, and the role each gives.
ROLES = {"Crew Chief": CREW_CHIEF, "Referee": REFEREE, "Umpire": UMPIRE, "Alternate": ALTERNATE}
_COLUMNS = ("Game", *ROLES)

_OFFICIAL = re.compile(r"^(.+?)\s*\(#\s*(\d+)\)$")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class Official:
    """One official in one game's crew."""

    role: str
    # As the page writes it, such as "Scott Foster".
    name: str
    number: int


@dataclass(frozen=True)
class Crew:
    """One game's crew."""

    # The two teams as the page names them, such as "L.A. Lakers" and "New Orleans".
    away_name: str
    home_name: str
    officials: tuple[Official, ...]


@dataclass(frozen=True)
class RefereePage:
    """The NBA crews the page showed."""

    # The day the page says its crews are for.
    day: date
    crews: tuple[Crew, ...]


@dataclass
class _Section:
    title: str
    day_text: str | None = None
    # The first table under the heading, as rows of cells. None until a table starts.
    table: list[list[str]] | None = None
    header: list[str] = field(default_factory=list)


class _Page(HTMLParser):
    """Collects each section's heading, date and first table."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sections: list[_Section] = []
        self._text: list[str] | None = None
        self._kind: str | None = None
        self._in_table = False
        self._table_done = False
        self._in_head = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        classes = (dict(attrs).get("class") or "").split()
        if tag == "h1" and "entry-title" in classes:
            self._start("title")
        elif tag == "div" and "entry-meta" in classes and self.sections and self._kind is None:
            self._start("day")
        elif tag == "table" and self.sections and not self._table_done and not self._in_table:
            self._in_table = True
            self.sections[-1].table = []
        elif self._in_table and tag == "thead":
            self._in_head = True
        elif self._in_table and tag == "tr" and not self._in_head:
            assert self.sections[-1].table is not None
            self.sections[-1].table.append([])
        elif self._in_table and tag in ("td", "th"):
            self._start("cell")

    def handle_endtag(self, tag: str) -> None:
        if self._kind == "title" and tag == "h1":
            self.sections.append(_Section(self._end()))
            self._table_done = False
        elif self._kind == "day" and tag == "div":
            self.sections[-1].day_text = self._end()
        elif self._kind == "cell" and tag in ("td", "th"):
            section = self.sections[-1]
            assert section.table is not None
            if self._in_head:
                section.header.append(self._end())
            elif section.table:
                section.table[-1].append(self._end())
            else:
                self._end()
        elif tag == "thead":
            self._in_head = False
        elif tag == "table" and self._in_table:
            self._in_table = False
            self._table_done = True

    def handle_data(self, data: str) -> None:
        if self._text is not None:
            self._text.append(data)

    def _start(self, kind: str) -> None:
        self._kind, self._text = kind, []

    def _end(self) -> str:
        text = _SPACE.sub(" ", "".join(self._text or [])).strip()
        self._kind = self._text = None
        return text


def _official(role: str, cell: str, game: str) -> Official:
    found = _OFFICIAL.match(cell)
    if found is None:
        raise ParserError(
            f'The {role.replace("_", " ")} of {game} is written "{cell}", which isn\'t a name and a number.'
        )
    return Official(role, found[1], int(found[2]))


def read_referee_page(content: bytes) -> RefereePage:
    """The NBA crews on one copy of the referee assignments page."""
    page = _Page()
    page.feed(content.decode("utf-8", errors="replace"))
    page.close()
    section = next((one for one in page.sections if one.title == NBA_SECTION), None)
    if section is None:
        raise ParserError(f'The page has no section headed "{NBA_SECTION}".')
    try:
        day = datetime.strptime(section.day_text or "", "%B %d, %Y").date()
    except ValueError:
        raise ParserError(
            f'The NBA section gives its day as "{section.day_text or ""}", which isn\'t a date.'
        ) from None
    if section.table is None:
        raise ParserError("The NBA section has no table.")
    if tuple(section.header) != _COLUMNS:
        raise ParserError(
            f"The NBA table's columns aren't {', '.join(_COLUMNS)}. They are: {', '.join(section.header)}."
        )
    crews: list[Crew] = []
    for row in section.table:
        if len(row) != len(_COLUMNS):
            raise ParserError(f"A row of the NBA table has {len(row)} cells, not {len(_COLUMNS)}: {row}.")
        away, at, home = row[0].partition(" @ ")
        if not at or not away.strip() or not home.strip():
            raise ParserError(f'The NBA table has a game written "{row[0]}", which isn\'t two teams.')
        officials = tuple(
            _official(role, cell, row[0]) for role, cell in zip(ROLES.values(), row[1:], strict=True) if cell
        )
        if not officials:
            raise ParserError(f"The NBA table lists {row[0]} with no officials.")
        crews.append(Crew(away.strip(), home.strip(), officials))
    return RefereePage(day, tuple(crews))
