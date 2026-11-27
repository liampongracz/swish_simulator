"""Turns what the reference probe measured into one page."""

from typing import Any

NOT_RUN = "Not measured yet."


def build(results: dict[str, Any]) -> str:
    """The summary, as Markdown. ``results`` maps a check's name to what it returned."""
    parts = [
        "# Reference probe: what the roster, coach, draft and player calls serve",
        "",
        *_section("A finished season's team rosters", results.get("rosters"), _rosters),
        *_section("One team's roster in older seasons and now", results.get("seasons"), _seasons),
        *_section("Draft history and the combine", results.get("draft"), _draft),
        *_section("Calls that list many players, and season totals", results.get("players"), _players),
    ]
    return "\n".join(parts) + "\n"


def _section(title: str, result: dict[str, Any] | None, render: Any) -> list[str]:
    if result is None:
        body = [NOT_RUN]
    elif result.get("failed"):
        body = [f"Stopped early and can be run again: {result['failed']}"]
    else:
        body = render(result)
    return [f"## {title}", "", *body, ""]


def _table(header: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
    lines += ["| " + " | ".join("" if cell is None else str(cell) for cell in row) + " |" for row in rows]
    return lines


def _filled(found: dict[str, str]) -> str:
    return ", ".join(f"{field} {count}" for field, count in found.items())


def _rosters(result: dict[str, Any]) -> list[str]:
    lines = [
        f"Season {result['season']}, all 30 teams. Statuses: {result['statuses']}.",
        f"- **Players listed:** {result['players']} different players in {result['rows']} rows.",
        f"- **On two or more rosters:** {len(result['on_two_or_more'])}."
        + (f" {'; '.join(result['on_two_or_more'][:10])}." if result["on_two_or_more"] else ""),
        f"- **Played that season but on no roster:** {result['played_not_listed']} of {result['played']}"
        + (
            f", such as {', '.join(result['played_not_listed_examples'])}."
            if result["played_not_listed_examples"]
            else "."
        ),
        f"- **On a roster without having played:** {result['listed_not_played']}.",
        f"- **Fields filled:** {_filled(result['filled'])}.",
        f"- **Roster columns:** {', '.join(result['roster_columns'])}.",
        f"- **Coach columns:** {', '.join(result['coach_columns'])}.",
        f"- **Coach types:** {result['coach_types']}.",
        f"- **Teams by number of head coaches listed:** {result['teams_by_head_coaches_listed']}.",
        "",
        "Players traded during the season:",
        "",
        *_table(
            ["Player", "Left", "Joined", "Listed on"],
            [
                [name, move["left"], move["joined"], ", ".join(move["listed_on"]) or "no roster"]
                for name, move in result["traded"].items()
            ],
        ),
        "",
        "Teams that changed head coach during the season:",
        "",
    ]
    for team, found in result["coach_changes"].items():
        people = [f"{person}: {where}" for person, where in found.items() if person != "all"]
        lines.append(f"- **{team}:** {'. '.join(people)}. Everyone listed: {', '.join(found['all'])}.")
    return lines


def _seasons(result: dict[str, Any]) -> list[str]:
    return _table(
        ["Season", "Status", "Players", "Coaches", "Head coaches", "Fields filled"],
        [
            [
                f"{result['team']} {row['season']}",
                row["status"],
                row["players"],
                row["coaches"],
                ", ".join(row["head_coaches"]) or "none",
                _filled(row["filled"]),
            ]
            for row in result["seasons"]
        ],
    )


def _draft(result: dict[str, Any]) -> list[str]:
    return [
        f"- **Draft history:** status {result['history_status']}, {result['picks']} picks from "
        f"{result['first_year']} to {result['last_year']}. Recent years: {result['picks_by_recent_year']}.",
        f"- **Columns:** {', '.join(result['columns'])}.",
        f"- **Combine columns:** {', '.join(result.get('combine_shape', {}).get('columns', []))}.",
        "",
        "DraftCombineStats:",
        "",
        *_table(
            ["Season", "Status", "Players", "Fields filled"],
            [
                [row["season"], row["status"], row["players"], _filled(row["filled"])]
                for row in result["combine"]
            ],
        ),
        "",
        "DraftCombinePlayerAnthro:",
        "",
        *_table(
            ["Season", "Status", "Players", "Fields filled"],
            [
                [row["season"], row["status"], row["players"], _filled(row["filled"])]
                for row in result["anthro"]
            ],
        ),
    ]


def _players(result: dict[str, Any]) -> list[str]:
    return [
        f"- **PlayerIndex, {result['season']}, historical on:** status {result['index_status']}, "
        f"{result['index_players']} players. Without it: {result['index_without_historical_players']}.",
        f"- **Its fields filled:** {_filled(result['index_filled'])}.",
        f"- **Its columns:** {', '.join(result['index_columns'])}.",
        f"- **Of the {result['played']} who played that season it holds:** {result['played_and_in_index']}.",
        f"- **CommonAllPlayers:** status {result['all_players_status']}, {result['all_players']} players. "
        f"Columns: {', '.join(result['all_players_columns'])}.",
        f"- **CommonPlayerInfo, one player:** status {result['one_player_status']}. {result['one_player']}.",
        f"- **Its columns:** {', '.join(result['one_player_columns'])}.",
        "",
        "LeagueDashPlayerStats, season totals:",
        "",
        *_table(
            ["Season", "Status", "Players", "Columns"],
            [
                [row["season"], row["status"], row["players"], ", ".join(row["columns"])]
                for row in result["totals"]
            ],
        ),
    ]
