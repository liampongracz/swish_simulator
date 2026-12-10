"""The baseline's minutes walked forward and scored against the naive references."""

from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.backtest import Scored, absolute_error, compare_by_date, mean, signed_error, walk_each
from swish.backtest import baseline as baseline_module
from swish.backtest.baseline import (
    baseline_minutes,
    first_games_back,
    heavy_nights,
    listed_players,
    lopsided_games,
    minutes_steps,
    recent_minutes,
)
from swish.backtest.references import last_five, season_average
from swish.backtest.walk import AFTERNOON, MINUTES, Projector, Walked
from swish.cli import app
from swish.common import FeatureSettings, Paths
from swish.db import visit
from swish.features import Registry, build_context, read_registry
from swish.models import player_minutes
from tests.backtest.test_baseline import run
from tests.backtest.test_walk import add_game
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_injury_row,
    add_player_game,
    add_roster_spell,
    eastern,
    repo_registry,
)
from tests.helpers import repo_paths

LEBRON, AUSTIN, RUI = 11, 12, 13
NIKOLA, JAMAL, AARON = 21, 22, 23
ROSTER = {LAKERS: (LEBRON, AUSTIN, RUI), NUGGETS: (NIKOLA, JAMAL, AARON)}
MONDAY, WEDNESDAY, SUNDAY = date(2025, 1, 13), date(2025, 1, 15), date(2025, 1, 19)
MONDAY_GAME, WEDNESDAY_GAME = "0022400501", "0022400503"
# The minutes each played in the four games, oldest first: two the week before, then Monday's and
# Wednesday's. None is a game he was inactive for.
PLAYED: dict[int, tuple[int | None, ...]] = {
    LEBRON: (36, 38, None, 34),
    AUSTIN: (30, 28, 40, 30),
    RUI: (20, 22, 30, 24),
    NIKOLA: (34, 36, 35, 33),
    JAMAL: (32, 30, 31, None),
    AARON: (12, 14, 10, 20),
}


@pytest.fixture
def paths(home: Path) -> Paths:
    """Two weeks of the 2024-25 season, three players a team: two games the week before, and one on
    Monday and one on Wednesday of the week walked."""
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    for team, players in ROSTER.items():
        for player in players:
            add_roster_spell(paths, player, team, eastern(date(2024, 10, 1), 12))
    games = (
        ("0022400460", date(2025, 1, 7)),
        ("0022400475", date(2025, 1, 9)),
        (MONDAY_GAME, MONDAY),
        (WEDNESDAY_GAME, WEDNESDAY),
    )
    for place, (game_id, day) in enumerate(games):
        add_game(paths, game_id, day, LAKERS, NUGGETS)
        for team, players in ROSTER.items():
            for player in players:
                minutes = PLAYED[player][place]
                if minutes is None:
                    add_player_game(paths, game_id, player, team, status="inactive")
                else:
                    add_player_game(paths, game_id, player, team, seconds=minutes * 60)
    return paths


def test_recent_minutes_are_projected_for_each_rostered_player_and_scored_on_those_who_played(
    paths: Paths,
) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        [recent] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [recent_minutes(registry)], [MINUTES])
        context = build_context(db, paths, registry, MONDAY_GAME, eastern(MONDAY, 17), cached=False)
    assert (recent.games, recent.dates, dict(recent.missing)) == (2, 2, {})
    # LeBron was projected on Monday and Jamal on Wednesday, and neither then played.
    assert recent.not_played[MINUTES] == 2 and len(recent.rows) == 10
    monday = {row.player_id: (row.projected, row.actual) for row in recent.rows if row.game_id == MONDAY_GAME}
    assert monday == {
        player: (context.number("B1", "minutes", team_id=team, player_id=player), PLAYED[player][2])
        for team, players in ROSTER.items()
        for player in players
        if player != LEBRON
    }
    # Austin had played 30 and 28, and is projected between them, nearer the later.
    assert 28 < monday[AUSTIN][0] < 29


def test_the_baselines_minutes_are_what_the_model_makes_of_each_games_context(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        [ours] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [baseline_minutes(registry)], [MINUTES])
        context = build_context(db, paths, registry, WEDNESDAY_GAME, eastern(WEDNESDAY, 17), cached=False)
    wednesday = {row.player_id: row.projected for row in ours.rows if row.game_id == WEDNESDAY_GAME}
    made = {player.player_id: player for player in player_minutes(context)}
    assert wednesday == {player: made[player].minutes for player in made if player != JAMAL}
    assert set(made) - set(wednesday) == {JAMAL}
    # Three players can't fill 240 minutes, so each is at his ceiling: the high end of his role or
    # his own, whichever is the higher.
    assert all(player.minutes == player.ceiling >= player.start for player in made.values())


def test_the_minutes_command_scores_each_step_against_the_one_before_and_the_last_five(paths: Paths) -> None:
    run("db", "copy")
    registry = read_registry(repo_registry())
    steps = minutes_steps(repo_registry())
    projectors = [season_average, last_five, *(projector for _, projector in steps)]
    markers = [
        first_games_back(registry),
        listed_players(registry),
        heavy_nights(registry),
        lopsided_games(registry),
    ]
    with visit(paths) as db:
        *walked, back, listed, second, apart = walk_each(
            db, MONDAY, SUNDAY, AFTERNOON, [*projectors, *markers], [MINUTES]
        )
    names = ("season average", "last five games", *(name for name, _ in steps))
    assert names[2:] == (
        "recent minutes",
        "scaled minutes",
        "with the shifts",
        "with the ramp",
        "with listings",
        "with entry",
        "the baseline",
    )
    lines = run("backtest", "minutes", "--from", "2025-01-13", "--to", "2025-01-19").splitlines()

    def scored(name: str, rows: list[Scored]) -> str:
        return (
            f"  {name:<16}{len(rows):>7,} projected. Mean absolute error {mean(rows, absolute_error):.3f}, "
            f"bias {mean(rows, signed_error):+.3f}."
        )

    def compared(new: str, old: str, new_rows: list[Scored], old_rows: list[Scored]) -> str:
        found = compare_by_date(new_rows, old_rows, absolute_error)
        assert found is not None
        return (
            f"    {new.capitalize()} against {old}, on the {len(new_rows)} both projected: "
            f"{found.difference:+.3f} ({found.low:+.3f} to {found.high:+.3f} in 90% of resamples of the "
            f"dates). Better in {found.wins:.1%} of them."
        )

    def by_step(rows: list[list[Scored]]) -> list[str]:
        shown = [scored(names[0], rows[0]), scored(names[1], rows[1])]
        for place in range(2, len(names)):
            shown.append(scored(names[place], rows[place]))
            shown.append(compared(names[place], names[place - 1], rows[place], rows[place - 1]))
            if place > 2:
                shown.append(compared(names[place], names[1], rows[place], rows[1]))
        return shown

    def marked(marker: Walked, words: str) -> list[str]:
        keys = {(row.game_id, row.player_id) for row in marker.rows}
        shown = [f"The same, for the {len(keys):,} times {words} played:"]
        if not keys:
            return [*shown, "  None in these games."]
        return [
            *shown,
            *by_step([[row for row in one.rows if (row.game_id, row.player_id) in keys] for one in walked]),
        ]

    # LeBron missed Monday's game and Jamal Wednesday's, and each had averaged 20 minutes or more.
    short = {(MONDAY_GAME, LAKERS), (WEDNESDAY_GAME, NUGGETS)}
    assert lines == [
        "Walked 2025-01-13 to 2025-01-19 at the afternoon cutoff: 2 games on 2 dates, with feature set "
        f"{registry.feature_set_id}.",
        "Minutes, for each player who played:",
        *by_step([one.rows for one in walked]),
        "  2 times the baseline projected a rostered player who then didn't play. Those are left out.",
        "The same, for the 2 times a team was missing a regular. A regular had averaged 20 minutes or more "
        "in the season's games he played:",
        *by_step([[row for row in one.rows if (row.game_id, row.team_id) in short] for one in walked]),
        *marked(back, "players in their first five games back from an absence of three games or more"),
        *marked(
            listed, "players listed as doubtful, questionable or probable, outside their first games back,"
        ),
        *marked(second, "players on the second night of a back-to-back"),
        *marked(apart, "players in games the baseline expected to end 8 points apart or more"),
    ]
    # The two teammates of each of them who played.
    [place] = [at for at, line in enumerate(lines) if "a team was missing a regular" in line]
    assert lines[place + 1].startswith("  season average        4 projected.")


def test_the_listed_players_are_those_given_a_share_for_their_listing(paths: Paths) -> None:
    # Austin was listed as questionable on Wednesday morning, and Rui as out.
    for player_id, name, status in (
        (AUSTIN, "Reaves, Austin", "questionable"),
        (RUI, "Hachimura, Rui", "out"),
    ):
        add_injury_row(
            paths, eastern(WEDNESDAY, 8), WEDNESDAY_GAME, LAKERS, name, status, player_id=player_id
        )
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        [listed] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [listed_players(registry)], [MINUTES])
    assert {(row.game_id, row.player_id) for row in listed.rows} == {(WEDNESDAY_GAME, AUSTIN)}


def test_the_minutes_are_built_up_by_the_steps_the_registry_uses() -> None:
    whole = repo_registry()
    # The margin's two parts come last and are taken up at the end: until then both are off.
    by_margin = {"B1": "enter_by_margin", "B10": "margin_minutes"}
    features = whole.model_copy(
        update={
            "features": whole.features
            | {
                feature_id: whole.features[feature_id].model_copy(
                    update={"tuned": whole.features[feature_id].tuned | {switch: 0.0}}
                )
                for feature_id, switch in by_margin.items()
            }
        }
    )

    recent, starter = features.features["B1"], features.features["B2"]
    no_entry = recent.model_copy(update={"tuned": recent.tuned | {"enter_by_rank": 0.0}})
    last_role = starter.model_copy(update={"tuned": starter.tuned | {"projected_role": 0.0}})

    def names(**changed: FeatureSettings) -> list[str]:
        """The steps' names, with step 1.3e's two switched off unless ``changed`` has them."""
        entries = features.features | {"B1": no_entry, "B2": last_role} | changed
        return [name for name, _ in minutes_steps(features.model_copy(update={"features": entries}))]

    shifts, pool = features.features["B4"], features.features["B5"]
    by_position = shifts.model_copy(update={"tuned": shifts.tuned | {"position_weight": 1.0}})
    pooled = pool.model_copy(update={"status": "candidate"})
    first = ["recent minutes", "scaled minutes"]
    # The registry gives the ramp's share and the listing's, and not workload's, so the step with
    # listings is the baseline.
    shares = ["with the ramp", "the baseline"]
    # The registry has left position out of the prior and dropped the pool.
    assert names() == [*first, "with the shifts", *shares]
    # With both, each is a step. With no pool, the step before the shares is the one with position.
    # With no position in the prior, the pool is the one step after the shifts.
    assert names(B4=by_position, B5=pooled) == [
        *first,
        "with the shifts",
        "with position",
        "with the pool",
        *shares,
    ]
    assert names(B4=by_position) == [*first, "with the shifts", "with position", *shares]
    assert names(B5=pooled) == [*first, "with the shifts", "with the pool", *shares]
    # Each of step 1.3d's shares the registry doesn't use is left out, and the last step in use is the
    # baseline.
    ramp, listing, workload = (features.features[feature_id] for feature_id in ("A3", "A1", "B10"))
    no_ramp = ramp.model_copy(update={"status": "dropped"})
    no_listing = listing.model_copy(update={"tuned": listing.tuned | {"listing_minutes": 0.0}})
    on_workload = workload.model_copy(update={"tuned": workload.tuned | {"workload_minutes": 1.0}})
    no_workload = workload.model_copy(update={"status": "dropped"})
    before = [*first, "with the shifts"]
    assert names(B10=on_workload) == [*before, "with the ramp", "with listings", "the baseline"]
    assert names(B10=no_workload) == [*before, "with the ramp", "the baseline"]
    assert names(A3=no_ramp) == [*before, "the baseline"]
    assert names(A3=no_ramp, B10=on_workload) == [*before, "with listings", "the baseline"]
    assert names(A1=no_listing, B10=on_workload) == [*before, "with the ramp", "the baseline"]
    assert names(A3=no_ramp, A1=no_listing, B10=no_workload, B5=pooled) == [
        *first,
        "with the shifts",
        "the baseline",
    ]
    # Step 1.3e's two come last, each where the registry uses it. The registry uses entry by rank,
    # and not the projected five's ceilings.
    so_far = [*before, "with the ramp", "with listings"]
    by_five = starter.model_copy(update={"tuned": starter.tuned | {"projected_role": 1.0}})
    assert names(B1=recent) == [*so_far, "the baseline"]
    assert names(B2=by_five) == [*so_far, "the baseline"]
    assert names(B1=recent, B2=by_five) == [*so_far, "with entry", "the baseline"]
    assert [name for name, _ in minutes_steps(features)] == [*so_far, "the baseline"]
    # At the pre-tip run the posted lineup is the last step, and the one before it is without it.
    assert [name for name, _ in minutes_steps(features, posted=True)] == [
        *so_far,
        "with entry",
        "the baseline",
    ]
    no_lineup = features.features["A5"].model_copy(update={"status": "dropped"})
    dropped = features.model_copy(update={"features": features.features | {"A5": no_lineup}})
    assert [name for name, _ in minutes_steps(dropped, posted=True)] == [*so_far, "the baseline"]
    # The margin's two come after step 1.3e's: a deep reserve's chance of entering, then each
    # player's share of his minutes. The registry uses the first and not the second.
    assert [name for name, _ in minutes_steps(whole)] == [*so_far, "with entry", "the baseline"]
    assert [name for name, _ in minutes_steps(whole, posted=True)] == [
        *so_far,
        "with entry",
        "with blowouts",
        "the baseline",
    ]
    share = whole.features["B10"]
    by_share = share.model_copy(update={"tuned": share.tuned | {"margin_minutes": 1.0}})
    shared = whole.model_copy(update={"features": whole.features | {"B10": by_share}})
    assert [name for name, _ in minutes_steps(shared)] == [
        *so_far,
        "with entry",
        "with blowouts",
        "the baseline",
    ]
    assert [name for name, _ in minutes_steps(shared, posted=True)] == [
        *so_far,
        "with entry",
        "with blowouts",
        "with the margin",
        "the baseline",
    ]
    # A deep reserve's chance by the margin moves his chance by rank, so without that it is no step.
    rank_off = whole.features["B1"].model_copy(
        update={"tuned": whole.features["B1"].tuned | {"enter_by_rank": 0.0}}
    )
    no_rank = shared.model_copy(update={"features": shared.features | {"B1": rank_off}})
    assert [name for name, _ in minutes_steps(no_rank)] == [*so_far, "the baseline"]
    # Workload's share and the margin's are two switches of one feature, and each is its own step.
    both = by_share.model_copy(update={"tuned": by_share.tuned | {"workload_minutes": 1.0}})
    loaded = whole.model_copy(update={"features": whole.features | {"B10": both}})
    assert [name for name, _ in minutes_steps(loaded)] == [
        *so_far,
        "with workload",
        "with entry",
        "with blowouts",
        "the baseline",
    ]


def test_at_the_pre_tip_run_only_the_last_step_has_the_posted_lineup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each step's registry, as the ladder hands it to the projector it makes.
    handed: list[tuple[bool, Registry]] = []

    def record(registry: Registry, *, full_strength: bool = True) -> Projector:
        handed.append((full_strength, registry))
        return baseline_minutes(registry, full_strength=full_strength)

    monkeypatch.setattr(baseline_module, "baseline_minutes", record)

    def with_the_lineup(*, posted: bool) -> dict[str, bool]:
        handed.clear()
        names = [name for name, _ in minutes_steps(repo_registry(), posted=posted)]
        # Recent minutes are B1's own value and read no chance of playing, so they have no registry
        # to hold here.
        assert names[0] == "recent minutes" and len(names) == len(handed) + 1
        return {
            name: any(declared.feature_id == "A5" for declared in registry.features)
            for name, (_, registry) in zip(names[1:], handed, strict=True)
        }

    # The scaled minutes take each player's chance of playing, which the posted lineup replaces, so
    # they are without it too. Only the baseline, the step that adds the lineup, has it.
    pre_tip = with_the_lineup(posted=True)
    assert handed[0][0] is False and pre_tip["scaled minutes"] is False
    assert [name for name, has in pre_tip.items() if has] == ["the baseline"]
    assert len(pre_tip) > 3
    # At an earlier run the lineup is no step, and every step has it.
    assert all(with_the_lineup(posted=False).values())


def test_the_scaled_minutes_start_from_recent_minutes_and_the_baselines_from_full_strength(
    paths: Paths,
) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        context = build_context(db, paths, registry, WEDNESDAY_GAME, eastern(WEDNESDAY, 17), cached=False)
    scaled = {player.player_id: player.start for player in player_minutes(context, full_strength=False)}
    assert scaled == {
        player: context.number("B1", "minutes", team_id=team, player_id=player)
        for team, players in ROSTER.items()
        for player in players
    }
    # Austin played 40 minutes on Monday with LeBron out. At full strength he is projected for
    # fewer than his recent minutes, which count that game as it was.
    full = {player.player_id: player.start for player in player_minutes(context)}
    assert full[AUSTIN] < scaled[AUSTIN]
    assert context.number("B4", "without_11", team_id=LAKERS, player_id=AUSTIN) is not None


def test_the_tune_command_can_list_a_features_settings_by_the_baselines_minutes(paths: Paths) -> None:
    run("db", "copy")
    asked = ("backtest", "tune", "B1", "--from", "2025-01-13", "--to", "2025-01-19", "--by", "minutes")
    lines = run(*asked, "--half-life", "2,8,none").splitlines()
    assert lines[:3] == [
        "Tried 3 settings of B1 over 2025-01-13 to 2025-01-19 at the afternoon cutoff: 2 games on 2 dates.",
        "The baseline's mean absolute error under each, the best on the minutes first:",
        "     half_life_games           minutes",
    ]
    assert sorted(line.split()[0] for line in lines[3:6]) == ["2", "8", "none"]
    errors = [float(line.split()[1]) for line in lines[3:6]]
    assert errors == sorted(errors)
    assert [line.endswith("   the registry's") for line in lines[3:6]].count(True) == 1
    assert lines[6].startswith("Minutes: ")


def test_the_tune_command_can_try_the_pull_and_the_prior_of_the_shifts(paths: Paths) -> None:
    run("db", "copy")
    asked = ("backtest", "tune", "B4", "--from", "2025-01-13", "--to", "2025-01-19", "--by", "minutes")
    lines = run(*asked, "--set", "prior_share=0,1").splitlines()
    assert lines[2].split() == ["prior_share", "minutes"]
    assert sorted(line.split()[0] for line in lines[3:5]) == ["0", "1"]
    # The registry's prior hands the whole of an absent regular's minutes out.
    [registrys] = [line for line in lines[3:5] if line.endswith("   the registry's")]
    assert registrys.split()[0] == "1"


def test_the_minutes_command_says_plainly_what_it_cannot_do(paths: Paths) -> None:
    run("db", "copy")
    message = run("backtest", "minutes", "--from", "2025-03-01", "--to", "2025-03-07", code=1)
    assert "No finished regular season game from 2025-03-01 to 2025-03-07 is in the database." in message
    message = run(
        "backtest", "minutes", "--from", "2025-01-13", "--to", "2025-01-19", "--run", "noon", code=1
    )
    assert "There is no noon run." in message
