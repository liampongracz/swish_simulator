"""The injury report reader: the rows of a report, from its PDF.

Three real reports are saved, one from each layout the NBA has used, with the rows a person reads off
each. The rest of the tests lay a small table out by hand, as a page of words and ruled lines, to show
what the reader does with each thing the real reports do.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import pytest

from swish.parsers.errors import ParserError
from swish.parsers.sources import injury_reports
from swish.parsers.sources.injury_reports import EASTERN, GEMBOX, ITEXT, Entry, _Reader
from tests.parsers.helpers import REPORT_2022, REPORT_2024, REPORT_2026, injury_report, injury_rows


def as_read(entry: Entry) -> tuple[str, ...]:
    return (
        entry.game_date.isoformat(),
        entry.game_time or "",
        f"{entry.away_code}@{entry.home_code}",
        entry.team_name,
        entry.player_name,
        entry.status,
        entry.reason or "",
    )


# --- the saved reports


def test_a_report_from_the_first_layout_is_read_exactly() -> None:
    report = injury_reports.read_report(injury_report(REPORT_2022))
    # The file is named for 12 PM and the report prints 12:30 PM. The printed time is the one kept.
    assert report.report_at == datetime(2022, 4, 17, 12, 30, tzinfo=EASTERN)
    assert (report.layout, report.pages, report.rows_joined) == (ITEXT, 2, 0)
    assert [as_read(entry) for entry in report.entries] == injury_rows(REPORT_2022)
    # Six teams hadn't filed, and a long reason wrapped onto a second line.
    assert sum(entry.status == injury_reports.NOT_SUBMITTED for entry in report.entries) == 6
    assert report.entries[10].reason == (
        "Injury/Illness - N/a; Return to Competition Reconditioning/Back Soreness"
    )


def test_a_report_from_the_second_layout_is_read_exactly() -> None:
    report = injury_reports.read_report(injury_report(REPORT_2024))
    assert report.report_at == datetime(2024, 5, 10, 17, 30, tzinfo=EASTERN)
    assert (report.layout, report.pages, report.rows_joined) == (GEMBOX, 2, 0)
    assert [as_read(entry) for entry in report.entries] == injury_rows(REPORT_2024)


def test_a_report_with_no_space_characters_and_a_row_cut_by_a_page_break_is_read_exactly() -> None:
    report = injury_reports.read_report(injury_report(REPORT_2026))
    assert report.report_at == datetime(2026, 5, 7, 18, 0, tzinfo=EASTERN)
    assert (report.layout, report.pages, report.rows_joined) == (GEMBOX, 2, 1)
    assert [as_read(entry) for entry in report.entries] == injury_rows(REPORT_2026)
    # The first page ends with "Right Achilles Tendon;" and the second starts with "Repair".
    assert report.entries[13].reason == "Injury/Illness - Right Achilles Tendon; Repair"


def test_the_saved_rows_have_every_status_the_reports_use() -> None:
    seen = {row[5] for name in (REPORT_2022, REPORT_2024, REPORT_2026) for row in injury_rows(name)}
    assert seen == {*injury_reports.STATUSES.values(), injury_reports.NOT_SUBMITTED}


def test_a_file_that_isnt_a_pdf_is_refused() -> None:
    with pytest.raises(ParserError, match="can't be opened as a PDF"):
        injury_reports.read_report(b"<html>Not found</html>")


def test_the_layout_is_known_from_the_program_that_made_the_file() -> None:
    assert injury_reports.layout_of("iTextSharp™ 5.5.0 ©2000-2013 iText Group NV") == ITEXT
    assert injury_reports.layout_of("GemBox.Document 3.1 for .NET Framework 3.5 - 4.8") == GEMBOX
    with pytest.raises(ParserError, match="a program the parser doesn't know: Quartz PDFContext"):
        injury_reports.layout_of("Quartz PDFContext")
    with pytest.raises(ParserError, match="none named"):
        injury_reports.layout_of(None)


# --- a table laid out by hand

# Where each of the seven columns starts, in points from the left.
STARTS = (30.0, 140.0, 250.0, 360.0, 560.0, 760.0, 920.0)
RIGHT = 1250.0
TITLE = "Injury Report: 05/07/26 06:00 PM"
HEADER = ("Game Date", "Game Time", "Matchup", "Team", "Player Name", "Current Status", "Reason")
ROW_HEIGHT = 30.0


def words_of(text: str, x0: float, middle: float) -> list[dict[str, Any]]:
    """The words of one line of a cell, as pdfplumber gives them."""
    found = []
    for word in text.split():
        found.append({"text": word, "x0": x0, "top": middle - 4, "bottom": middle + 4})
        x0 += 6.0 * (len(word) + 1)
    return found


@dataclass
class Page:
    """One page of a report: its words and its ruled lines."""

    words: list[dict[str, Any]] = field(default_factory=list)
    lines: list[dict[str, float]] = field(default_factory=list)
    rects: list[dict[str, float]] = field(default_factory=list)

    def extract_words(self, **_: Any) -> list[dict[str, Any]]:
        return self.words


def page(
    rows: list[tuple[str, ...]],
    *,
    title: str = TITLE,
    header: tuple[str, ...] | None = HEADER,
    footer: str | None = "Page 1 of 1",
    below: str | None = None,
) -> Page:
    """A page with the given rows, each a tuple of seven cells. A cell with a line break in it wraps.
    As in a real report, the ruled line under a row starts at the first column the next row fills, so
    a date, a time, a matchup or a team printed once sits in one tall cell."""
    made = Page(words=words_of(title, 400.0, 20.0))
    if header is not None:
        for name, start in zip(header, STARTS, strict=False):
            made.words += words_of(name, start, 60.0)
    top = 75.0
    for place, cells in enumerate(rows):
        height = ROW_HEIGHT * max(len(cell.split("\n")) for cell in cells)
        for cell, start in zip(cells, STARTS, strict=True):
            lines = cell.split("\n") if cell else []
            first = top + height / 2 - 6.0 * (len(lines) - 1)
            for number, line in enumerate(lines):
                made.words += words_of(line, start, first + 12.0 * number)
        top += height
        following = rows[place + 1] if place + 1 < len(rows) else None
        filled = [column for column, cell in enumerate(following or ("x",)) if cell]
        made.lines.append({"x0": STARTS[min(filled)], "x1": RIGHT, "top": top, "bottom": top})
    if below is not None:
        made.words += words_of(below, 30.0, top + 40.0)
    if footer is not None:
        made.words += words_of(footer, 600.0, 880.0)
    return made


def read(*pages: Page) -> _Reader:
    reader = _Reader()
    for number, one in enumerate(pages, start=1):
        reader.page(number, len(pages), one)
    return reader


CAVS = ("05/07/2026", "07:00 (ET)", "CLE@DET", "Cleveland Cavaliers")
A_ROW = (*CAVS, "Merrill, Sam", "Questionable", "Injury/Illness - Left Hamstring; Strain")


def test_a_row_gives_the_game_the_team_the_player_the_status_and_the_reason() -> None:
    reader = read(page([A_ROW]))
    assert reader.report_at == datetime(2026, 5, 7, 18, 0, tzinfo=EASTERN)
    assert reader.entries == [
        Entry(
            game_date=date(2026, 5, 7),
            game_time="07:00 (ET)",
            away_code="CLE",
            home_code="DET",
            team_name="Cleveland Cavaliers",
            player_name="Merrill, Sam",
            status="questionable",
            reason="Injury/Illness - Left Hamstring; Strain",
        )
    ]


def test_a_date_a_time_a_matchup_and_a_team_printed_once_hold_for_the_rows_below() -> None:
    reader = read(
        page(
            [
                A_ROW,
                ("", "", "", "", "Mobley, Evan", "Out", "Rest"),
                ("", "", "", "Detroit Pistons", "Huerter, Kevin", "Doubtful", "Personal Reasons"),
                ("", "09:30 (ET)", "LAL@OKC", "Los Angeles Lakers", "Doncic, Luka", "Out", "Rest"),
                ("05/08/2026", "07:00 (ET)", "NYK@PHI", "New York Knicks", "Hart, Josh", "Probable", "-"),
            ]
        )
    )
    assert [as_read(entry)[:5] for entry in reader.entries] == [
        ("2026-05-07", "07:00 (ET)", "CLE@DET", "Cleveland Cavaliers", "Merrill, Sam"),
        ("2026-05-07", "07:00 (ET)", "CLE@DET", "Cleveland Cavaliers", "Mobley, Evan"),
        ("2026-05-07", "07:00 (ET)", "CLE@DET", "Detroit Pistons", "Huerter, Kevin"),
        ("2026-05-07", "09:30 (ET)", "LAL@OKC", "Los Angeles Lakers", "Doncic, Luka"),
        ("2026-05-08", "07:00 (ET)", "NYK@PHI", "New York Knicks", "Hart, Josh"),
    ]


def test_games_that_tip_at_the_same_time_share_one_printed_time() -> None:
    reader = read(
        page(
            [
                A_ROW,
                ("", "", "LAL@OKC", "Los Angeles Lakers", "Doncic, Luka", "Out", "Rest"),
            ]
        )
    )
    assert [(entry.away_code, entry.game_time) for entry in reader.entries] == [
        ("CLE", "07:00 (ET)"),
        ("LAL", "07:00 (ET)"),
    ]


def test_a_game_whose_time_isnt_set_has_none_and_doesnt_take_the_time_above_it() -> None:
    made = page(
        [
            A_ROW,
            ("", "", "LAL@OKC", "Los Angeles Lakers", "Doncic, Luka", "Out", "Rest"),
        ]
    )
    # The time column has a ruled line under the first game: the second game's time cell is its own,
    # and it is empty.
    made.lines[0]["x0"] = STARTS[1]
    reader = read(made)
    assert [(entry.away_code, entry.game_time) for entry in reader.entries] == [
        ("CLE", "07:00 (ET)"),
        ("LAL", None),
    ]


def test_a_long_reason_that_wraps_is_one_reason_and_one_row() -> None:
    reader = read(
        page(
            [
                (*CAVS, "Merrill, Sam", "Out", "Injury/Illness - Right Ankle; Sprain;\nRight Hip Soreness"),
                (
                    "",
                    "",
                    "",
                    "",
                    "Mobley, Evan",
                    "Out",
                    "Injury/Illness - Left Knee; Non-\nDisplaced Fracture",
                ),
                ("", "", "", "", "Allen, Jarrett", "Out", "G League -\nTwo-Way"),
            ]
        )
    )
    assert [entry.reason for entry in reader.entries] == [
        "Injury/Illness - Right Ankle; Sprain; Right Hip Soreness",
        "Injury/Illness - Left Knee; Non-Displaced Fracture",
        "G League - Two-Way",
    ]


def test_a_team_that_hasnt_filed_is_a_row_with_no_player() -> None:
    reader = read(page([(*CAVS, "", "", "NOT YET SUBMITTED")]))
    [entry] = reader.entries
    assert (entry.team_name, entry.player_name, entry.status, entry.reason) == (
        "Cleveland Cavaliers",
        "",
        "not_submitted",
        None,
    )


def test_a_table_runs_on_across_pages_with_or_without_a_header_on_the_later_ones() -> None:
    more = ("", "", "", "", "Mobley, Evan", "Out", "Rest")
    for header in (HEADER, None):
        reader = read(
            page([A_ROW], footer="Page 1 of 2"),
            page([more], header=header, footer="Page 2 of 2"),
        )
        assert [as_read(entry)[2:5] for entry in reader.entries] == [
            ("CLE@DET", "Cleveland Cavaliers", "Merrill, Sam"),
            ("CLE@DET", "Cleveland Cavaliers", "Mobley, Evan"),
        ]


def test_a_reason_cut_by_a_page_break_is_put_back_together() -> None:
    reader = read(
        page(
            [(*CAVS, "Merrill, Sam", "Out", "Injury/Illness - Right Achilles Tendon;")], footer="Page 1 of 2"
        ),
        page(
            [("", "", "", "", "", "", "Repair"), ("", "", "", "", "Mobley, Evan", "Out", "Rest")],
            header=None,
            footer="Page 2 of 2",
        ),
    )
    assert [(entry.player_name, entry.reason) for entry in reader.entries] == [
        ("Merrill, Sam", "Injury/Illness - Right Achilles Tendon; Repair"),
        ("Mobley, Evan", "Rest"),
    ]
    assert reader.rows_joined == 1


def test_a_page_with_a_title_and_no_rows_adds_nothing() -> None:
    reader = read(page([A_ROW], footer="Page 1 of 2"), page([], footer="Page 2 of 2"))
    assert len(reader.entries) == 1


def test_a_player_with_no_reason_printed_has_none() -> None:
    [entry] = read(page([(*CAVS, "Merrill, Sam", "Available", "")])).entries
    assert (entry.status, entry.reason) == ("available", None)


@pytest.mark.parametrize(
    ("pages", "problem"),
    [
        (
            [page([(*CAVS, "Merrill, Sam", "Day-To-Day", "Rest")])],
            "the status 'Day-To-Day', which the parser doesn't know",
        ),
        ([page([(*CAVS, "Merrill, Sam", "", "Rest")])], "has no player or no status"),
        ([page([(*CAVS, "", "Out", "Rest")])], "has no player or no status"),
        ([page([("", "", "", "", "Merrill, Sam", "Out", "Rest")])], "has no date, matchup or team above it"),
        (
            [page([("05/07/2026", "07:00 (ET)", "CLE@DET", "", "Merrill, Sam", "Out", "Rest")])],
            "has no date, matchup or team above it",
        ),
        ([page([("May 7", *A_ROW[1:])])], "a game date that isn't a date"),
        ([page([(A_ROW[0], "7 PM", *A_ROW[2:])])], "a game time that isn't a time"),
        ([page([(*A_ROW[:2], "Cavs at Pistons", *A_ROW[3:])])], "a matchup that isn't two team codes"),
        (
            [page([A_ROW], header=(*HEADER[:5], "Status", "Reason"))],
            "The header on page 1 isn't the seven columns",
        ),
        ([page([A_ROW], header=HEADER[:6])], "The header on page 1 isn't the seven columns"),
        ([page([A_ROW], header=None)], "The first page has no header row"),
        ([page([A_ROW], title="Injury Report")], "Page 1 doesn't start with the report's date and time"),
        ([page([A_ROW], footer="Page 2 of 3")], "Page 1 of 1 calls itself page 2 of 3"),
        ([page([A_ROW], below="Updated 6:05 PM")], "Page 1 has text below its table: Updated 6:05 PM"),
        (
            [
                page([A_ROW], footer="Page 1 of 2"),
                page([A_ROW], title="Injury Report: 05/07/26 06:15 PM", footer="Page 2 of 2"),
            ],
            "Page 2 is of another report than the first page",
        ),
        (
            [
                page([(*CAVS, "", "", "NOT YET SUBMITTED")], footer="Page 1 of 2"),
                page([("", "", "", "", "", "", "Repair")], header=None, footer="Page 2 of 2"),
            ],
            "has no player and no status",
        ),
        ([Page()], "Page 1 has no text"),
    ],
)
def test_anything_the_reader_doesnt_expect_fails_the_whole_report(pages: list[Page], problem: str) -> None:
    with pytest.raises(ParserError, match=problem):
        read(*pages)


def test_rows_with_no_ruled_lines_to_tell_them_apart_fail_the_report() -> None:
    made = page([A_ROW])
    made.lines.clear()
    with pytest.raises(ParserError, match="rows and no ruled lines"):
        read(made)


def test_columns_that_move_between_pages_fail_the_report() -> None:
    second = page([A_ROW], footer="Page 2 of 2")
    for word in second.words:
        word["x0"] += 40.0
    with pytest.raises(ParserError, match="The columns on page 2 aren't where the first page has them"):
        read(page([A_ROW], footer="Page 1 of 2"), second)
