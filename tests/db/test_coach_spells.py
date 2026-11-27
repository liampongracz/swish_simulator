"""The hand-kept list of who coached each team when gives every game since 2021-22 exactly one coach."""

from datetime import date, timedelta
from itertools import pairwise
from pathlib import Path

from swish.db import load_seeds, migrate, visit
from tests.helpers import repo_paths

# The first game of 2021-22, the first season in the archive.
FIRST_GAME = date(2021, 10, 19)


def spells(home: Path) -> dict[str, list[tuple[str, date, date | None, bool]]]:
    paths = repo_paths(home)
    migrate(paths)
    load_seeds(paths)
    with visit(paths) as db:
        rows = db.execute(
            "SELECT team, coach, from_date, to_date, is_interim FROM ref.coach_spells "
            "ORDER BY team, from_date"
        ).fetchall()
    by_team: dict[str, list[tuple[str, date, date | None, bool]]] = {}
    for team, *rest in rows:
        by_team.setdefault(team, []).append((rest[0], rest[1], rest[2], rest[3]))
    return by_team


def is_off_season(day: date) -> bool:
    """A day no team plays on: after the regular season for a team that changes coach, before the next."""
    return (4, 10) <= (day.month, day.day) <= (10, 15)


def test_every_team_has_one_coach_now_and_one_at_the_first_game(home: Path) -> None:
    by_team = spells(home)

    assert len(by_team) == 30
    for team, rows in by_team.items():
        assert [to_date for _, _, to_date, _ in rows].count(None) == 1, team
        assert rows[-1][2] is None, team
        assert not rows[-1][3], f"{team}: the coach in charge now is not interim in the list"
        assert rows[0][1] <= FIRST_GAME, team


def test_spells_never_overlap_and_only_leave_gaps_out_of_season(home: Path) -> None:
    for team, rows in spells(home).items():
        for (_, start, end, _), (_, next_start, _, _) in pairwise(rows):
            assert end is not None and start <= end < next_start, team
            day = end + timedelta(days=1)
            while day < next_start:
                assert is_off_season(day), f"{team} has no coach on {day}"
                day += timedelta(days=1)


def test_one_team_and_one_id_go_together(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    load_seeds(paths)
    with visit(paths) as db:
        pairs = db.execute("SELECT DISTINCT team_id, team FROM ref.coach_spells").fetchall()

    assert len(pairs) == 30
    assert len({team_id for team_id, _ in pairs}) == 30
