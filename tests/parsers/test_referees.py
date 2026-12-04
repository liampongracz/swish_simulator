"""The referee parser's reader: the crews of one day, from the referee assignments page."""

from datetime import date

import pytest

from swish.parsers.errors import ParserError
from swish.parsers.sources import referees
from swish.parsers.sources.referees import Crew, Official
from tests.parsers.helpers import REFEREE_PAGE_EMPTY, referee_page

HEADER = "<th>Game</th><th>Crew Chief</th><th>Referee</th><th>Umpire</th><th>Alternate</th>"
A_ROW = (
    "<tr><td>Memphis @ Detroit</td><td><a href='x.pdf'> Scott Foster (#48) </a></td>"
    "<td>Ray Acosta (#54)</td><td>Nate Cearley (#84)</td><td></td></tr>"
)


def section(title: str, day: str, header: str, rows: str) -> str:
    return (
        f'<article><header><h1 class="entry-title">{title}</h1><div class="entry-meta">{day}</div></header>'
        f"<table><thead><tr>{header}</tr></thead><tbody>{rows}</tbody></table></article>"
    )


def a_page(
    rows: str = A_ROW,
    *,
    title: str = "NBA Referee Assignments",
    day: str = "December 2, 2026",
    header: str = HEADER,
) -> bytes:
    g_league = section("G League Referee Assignments", day, HEADER, A_ROW.replace("Memphis", "Maine"))
    return f"<html><body>{section(title, day, header, rows)}{g_league}</body></html>".encode()


def test_the_saved_page_gives_the_day_and_each_games_crew() -> None:
    page = referees.read_referee_page(referee_page())
    assert page.day == date(2026, 12, 2)
    assert len(page.crews) == 11
    assert page.crews[0] == Crew(
        "Memphis",
        "Detroit",
        (
            Official("crew_chief", "Scott Foster", 48),
            Official("referee", "Ray Acosta", 54),
            Official("umpire", "Nate Cearley", 84),
        ),
    )
    assert [(crew.away_name, crew.home_name) for crew in page.crews[5:9]] == [
        ("L.A. Lakers", "New Orleans"),
        ("Brooklyn", "Oklahoma City"),
        ("Sacramento", "Phoenix"),
        ("Minnesota", "LA Clippers"),
    ]
    # Three officials a game, and nobody from the G League's table below.
    assert {len(crew.officials) for crew in page.crews} == {3}
    assert "Maine" not in {crew.away_name for crew in page.crews}


def test_a_page_from_before_the_crews_are_posted_has_the_day_and_no_crews() -> None:
    page = referees.read_referee_page(referee_page(REFEREE_PAGE_EMPTY))
    assert (page.day, page.crews) == (date(2026, 12, 2), ())


def test_only_the_nba_section_is_read() -> None:
    page = referees.read_referee_page(a_page())
    assert [(crew.away_name, crew.home_name) for crew in page.crews] == [("Memphis", "Detroit")]


def test_an_alternate_is_read_with_his_role() -> None:
    row = A_ROW.replace("<td></td>", "<td>JD Ralls (#80)</td>")
    [crew] = referees.read_referee_page(a_page(row)).crews
    assert crew.officials[3] == Official("alternate", "JD Ralls", 80)


def test_a_name_with_brackets_of_its_own_keeps_them() -> None:
    row = A_ROW.replace("Ray Acosta (#54)", "Ray Acosta (Jr.) (#54)")
    [crew] = referees.read_referee_page(a_page(row)).crews
    assert crew.officials[1] == Official("referee", "Ray Acosta (Jr.)", 54)


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (a_page(title="WNBA Referee Assignments"), 'no section headed "NBA Referee Assignments"'),
        (a_page(day="Today"), 'gives its day as "Today", which isn\'t a date'),
        (
            a_page(header=HEADER.replace("<th>Alternate</th>", "")),
            "The NBA table's columns aren't Game, Crew Chief",
        ),
        (
            a_page(header=HEADER.replace("Umpire", "Third")),
            "They are: Game, Crew Chief, Referee, Third, Alternate",
        ),
        (
            a_page(A_ROW.replace("Memphis @ Detroit", "Memphis at Detroit")),
            'a game written "Memphis at Detroit"',
        ),
        (
            a_page(A_ROW.replace(" (#48)", "")),
            'The crew chief of Memphis @ Detroit is written "Scott Foster"',
        ),
        (a_page(A_ROW.replace("<td></td>", "")), "A row of the NBA table has 4 cells, not 5"),
        (
            a_page("<tr><td>Memphis @ Detroit</td><td></td><td></td><td></td><td></td></tr>"),
            "lists Memphis @ Detroit with no officials",
        ),
        (
            b"<html><body><h1 class='entry-title'>NBA Referee Assignments</h1></body></html>",
            "which isn't a date",
        ),
        (b"", 'no section headed "NBA Referee Assignments"'),
    ],
)
def test_a_page_the_reader_doesnt_expect_is_refused(content: bytes, problem: str) -> None:
    with pytest.raises(ParserError, match=problem):
        referees.read_referee_page(content)


def test_a_section_with_a_day_and_no_table_is_refused() -> None:
    content = (
        b'<h1 class="entry-title">NBA Referee Assignments</h1><div class="entry-meta">December 2, 2026</div>'
    )
    with pytest.raises(ParserError, match="The NBA section has no table"):
        referees.read_referee_page(content)
