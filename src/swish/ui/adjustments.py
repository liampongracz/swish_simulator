"""Why a projection moved, in words: the rows the Game page shows of the account a run keeps
(``swish.simulator.adjustments``).

Every number here is one the run wrote. The page adds nothing up: the steps of a player's minutes come
to his simulated average because the run took them so.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from swish.ui import format

# What each step is called, by its name in the file. tests/ui/test_adjustments.py holds the names to the
# simulator's.
MINUTES = {
    "usual": "Usual minutes, with everyone available",
    "teammates": "Teammates who may sit",
    "share": "Return, listing, heavy night or blowout",
    "override": "Your cap or target",
    "team_total": "Sharing out the team's minutes",
    "game_kind": "Postseason, or nothing to play for",
    "rotation": "The team's own rotations",
    "anchor": "Held toward the baseline",
    "played": "Fouls, blowouts and overtime as simulated",
}
SCORING = {
    "offense": "{team} offense",
    "opponent": "{other} defense",
    "lineup": "Who plays for {team}",
    "opponent_lineup": "Who plays for {other}",
    "conditions": "{team} rest, travel and altitude",
    "opponent_conditions": "{other} rest, travel and altitude",
    "home_edge": "Home court",
}
PACE = {
    "league": "The league's pace",
    "home": "{home} pace",
    "away": "{away} pace",
    "length": "Chance of overtime",
}
# A step that rounds to nothing isn't shown, unless it is the one the others start from.
_LEAST = 0.05
# How many of the teammates behind a player's extra minutes are named.
_NAMED = 3

type Rows = list[tuple[str, str]]


def _name(names: Mapping[int, str], player_id: Any) -> str:
    return names.get(player_id, f"Player {player_id}")


def _steps(steps: Iterable[Mapping[str, Any]], called: Mapping[str, str], **teams: str) -> Rows:
    """Each step that moves anything: the first as it is, and the others by how much they add."""
    return [
        (
            called.get(one["step"], format.words(one["step"])).format(**teams),
            format.average(one["by"]) if number == 0 else format.margin(one["by"]),
        )
        for number, one in enumerate(steps)
        if number == 0 or abs(one["by"]) >= _LEAST
    ]


def minutes_rows(found: Mapping[str, Any], player_id: int, names: Mapping[int, str]) -> Rows:
    """How a player's average minutes came about, down to the average itself. None for a player who is in
    no simulated game."""
    mine = next((one for one in found["players"] if one["player_id"] == player_id), None)
    if mine is None:
        return []
    rows = _steps(mine["minutes"], MINUTES)
    gains = [one for one in mine["teammates"] if abs(one["by"]) >= _LEAST][:_NAMED]
    if gains:
        by = ", ".join(f"{_name(names, one['player_id'])} {format.margin(one['by'])}" for one in gains)
        rows = [(f"{what} ({by})" if what == MINUTES["teammates"] else what, said) for what, said in rows]
    return [*rows, ("Simulated average", format.average(mine["simulated"]))]


def scoring_rows(found: Mapping[str, Any], team_id: int | None, teams: Mapping[int, str]) -> Rows:
    """How the points a team is expected to score for each 100 possessions came about, down to where the
    run landed."""
    mine = next((one for one in found["scoring"] if one["team_id"] == team_id), None)
    if mine is None or team_id is None:
        return []
    other = next((name for one, name in teams.items() if one != team_id), "")
    rows = _steps(mine["steps"], SCORING, team=teams.get(team_id, ""), other=other)
    return [*rows, ("Team ratings", format.average(mine["ratings"])), *_held(mine)]


def pace_rows(found: Mapping[str, Any], home: str, away: str) -> Rows:
    """How the possessions of each team came about."""
    pace = found["pace"]
    if pace is None:
        return []
    rows = _steps(pace["steps"], PACE, home=home, away=away)
    return [*rows, (f"Team ratings ({_times(pace['times'])})", format.average(pace["ratings"])), *_held(pace)]


def _times(factor: float) -> str:
    return f"times {factor:.3f}"


def _held(one: Mapping[str, Any]) -> Rows:
    held = one.get("held")
    if held is None:
        return []
    return [
        ("Simulated, before reconciling", format.average(held["own"])),
        (f"Reconciled to ({_times(held['times'])})", format.average(held["target"])),
        ("Simulated average", format.average(held["landed"])),
    ]


def also_said(found: Mapping[str, Any], names: Mapping[int, str]) -> list[str]:
    """What else moved the run: the referees and the user's own words."""
    said = []
    fouls = found["fouls"]
    if fouls is not None:
        said.append(
            f"Tonight's referees multiply the odds of a shooting foul by {fouls['shooting']:.2f} and of "
            f"another foul by {fouls['other']:.2f}."
        )
    entered = [
        f"{_name(names, one['player_id'])} {format.override(one['kind'], one['value'], None)}"
        for one in found["overrides"]
    ]
    if entered:
        said.append(f"Your overrides in this run: {', '.join(entered)}.")
    return said
