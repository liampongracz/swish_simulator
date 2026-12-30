"""The players' anchor: each player's simulated averages held to stage 1's line.

Stage 2's averages for a player are made chance by chance from the chance-level rates, and on 2024-25
they tied stage 1's lines and didn't beat them, a little worse on most statistics: the chance-level
rates pull a player toward the middle more than stage 1's tuned per-minute rates do. What was
chosen is in docs/decisions/2026-12-14-the-players-anchor.md.

As the reconciliation (``swish.simulator.reconcile``) holds each team's scoring to a blend of its
own and the team anchors', the anchor holds each player's line to stage 1's, one level down. A pilot
of the run's games says what each player does in a game he enters, and his minutes and draws are
moved so that he does what stage 1 says instead, the same in every game of the run. What is kept of
stage 2 is everything else: who is on the floor when, how the statistics move together, and the
game as it goes.

**What is held, and by what.** A player's line is his average over the simulated games he enters,
as stage 1's is his line if he plays.

- **Minutes** by his minutes in tonight's templates (``more_minutes``), held to a blend of the
  pilot's and stage 1's (``anchor_minutes_weight`` of the pilot's), as the two together beat either
  on 2024-25. The team's minutes are the game's.
- **Points** by his usage strength, which says who ends a chance among the five. His points are
  held to a blend too (``anchor_points_weight``), as his share of his team's: the team's points are
  the reconciliation's.
- **Rebounds, assists and steals** by his rebounding shares, his assist rate and his steals. Each is a
  share among the players on the floor, so his share of his team's is held to stage 1's. The team's
  rebounds and assists are left where the loop has them; its steals are held to the sum of its
  players' lines by the share of the other team's turnovers that are stolen (``live``).
- **Threes, turnovers and blocks** by the share of his attempts that are threes, his turnovers for
  each chance he ends and his blocks for each miss, which are held to stage 1's outright, beyond
  what his minutes and his usage move.

A player's number is what stage 1 gives him over the games he entered in the pilot against what the
pilot gave him, once his minutes are moved, each with ``anchor_pseudo_count`` added, so a player
with little in the pilot is barely moved. A share among the five moves by more than its strength
does, as a fifth of it is his own, so a share's ratio is raised to ``SHARE_POWER``, and then the
team's numbers are scaled to average 1 over what its players did, so the team's own count stays
where it was. Each number is held between ``LEAST`` and ``MOST``. A player stage 1 has no line for
is left alone, and so is a statistic it has no rate for.

**Two rounds.** The first pilot plays with nothing moved, before the reconciliation. The
reconciliation then moves the makes and the length of every chance, and with them the misses, the
blocks and the threes, so a second pilot, played with everything in, moves each player the rest of
the way to the same aim (``refined``). His minutes are moved in the first round only.
"""

from dataclasses import dataclass, replace

import numpy as np

from swish.features import Context
from swish.features.offense import ZONES
from swish.models import player_lines
from swish.models.depth import power_of, reshaped
from swish.models.draws import value_of
from swish.models.laid_out import LaidOut
from swish.simulator.output import Simulations
from swish.simulator.rotation import Roster

__all__ = [
    "LEAST",
    "MOST",
    "SHARE_POWER",
    "STATISTICS",
    "Anchored",
    "Anchors",
    "Pilot",
    "anchored",
    "anchors_of",
    "lines_of",
    "pilot_of",
    "refined",
]

# What stage 1 calls each statistic, and what the loop counts it from.
COUNTED = {
    "points": ("points",),
    "rebounds": ("oreb", "dreb"),
    "assists": ("ast",),
    "threes": ("fg3m",),
    "steals": ("stl",),
    "blocks": ("blk",),
    "turnovers": ("tov",),
}
STATISTICS = tuple(COUNTED)
# The statistics held as a share of the team's.
SHARED = ("points", "rebounds", "assists", "steals")
# A share among the five moves by more than its strength: by about 1 / (1 - 1/5).
SHARE_POWER = 1.25
# No number moves a draw by less than this or more than its inverse.
LEAST, MOST = 0.25, 4.0
_THREES = np.array([value_of(zone) == 3 for zone in ZONES])
_NUMBERS = ("usage", "threes", "turnovers", "assists", "rebounds", "steals", "blocks", "live")
# A share of attempts that are threes, and a chance of a turnover, is held below this.
_MOST = 0.95


@dataclass(frozen=True)
class Anchors:
    """Each player's numbers, by place in the models' one list of both teams' players: what his usage
    strength, the weight of his threes among his attempts, his turnovers, assist rate, rebounding
    shares, steals and blocks are multiplied by, and the share of his turnovers that are stolen,
    which holds the other team's steals. 1 moves nothing."""

    usage: np.ndarray
    threes: np.ndarray
    turnovers: np.ndarray
    assists: np.ndarray
    rebounds: np.ndarray
    steals: np.ndarray
    blocks: np.ndarray
    live: np.ndarray

    @classmethod
    def none(cls, players: int) -> "Anchors":
        ones = np.ones(players)
        return cls(ones, ones, ones, ones, ones, ones, ones, ones)

    def times(self, other: "Anchors") -> "Anchors":
        """These numbers and ``other``'s together, each held between ``LEAST`` and ``MOST``."""
        return Anchors(
            **{name: np.clip(getattr(self, name) * getattr(other, name), LEAST, MOST) for name in _NUMBERS}
        )


@dataclass(frozen=True)
class Pilot:
    """What a pilot gave each player, by team and place: the games he entered, his minutes and his
    count of each statistic of ``STATISTICS`` summed over them (by team, place and statistic), and
    the share of his field goal attempts that were threes."""

    entered: np.ndarray
    minutes: np.ndarray
    counts: np.ndarray
    three_share: np.ndarray


@dataclass(frozen=True)
class Anchored:
    """What the anchor worked out: each player's numbers, his minutes a game he entered in the pilot
    and the minutes added to his in tonight's templates, both by team and place, which players were
    held, by place in the models' one list, and what each is aimed at, his count of each statistic
    of ``STATISTICS`` a game he enters, by team, place and statistic (NaN where it isn't held)."""

    anchors: Anchors
    usual: np.ndarray
    more_minutes: np.ndarray
    held: np.ndarray
    aimed: np.ndarray

    def written(self) -> dict[str, object]:
        """For the run's record: how many players were held, and how far their minutes and each
        draw were moved, as the mean of the absolute minutes and of the absolute log of a number."""
        held = self.held
        moved = np.abs(self.more_minutes.reshape(-1)[held])
        found: dict[str, object] = {
            "players": int(held.sum()),
            "minutes": round(float(moved.mean()), 3) if held.any() else 0.0,
        }
        for name in _NUMBERS:
            numbers = getattr(self.anchors, name)[held]
            found[name] = round(float(np.abs(np.log(numbers)).mean()), 4) if held.any() else 0.0
        return found


def lines_of(context: Context, roster: Roster) -> tuple[np.ndarray, np.ndarray]:
    """Stage 1's line for each player: his minutes by team and place, and his count of each statistic
    of ``STATISTICS`` by team, place and statistic. NaN where stage 1 has no line for him or no
    rate for the statistic.

    His minutes are reshaped for the kind of game and the season's phase as tonight's minutes are
    (``swish.models.depth``), and his counts with them, so the anchor doesn't pull a team's
    postseason or late-season rotation back to its usual one."""
    found = player_lines(context)
    minutes = np.full((2, roster.places), np.nan)
    counts = np.full((2, roster.places, len(STATISTICS)), np.nan)
    for team, team_id in enumerate(roster.team_ids):
        mine = {one.player_id: one for one in found if one.team_id == int(team_id)}
        shaped = reshaped(
            {player_id: one.minutes for player_id, one in mine.items()},
            {player_id: one.chance for player_id, one in mine.items()},
            power_of(context, int(team_id)),
        )
        for place, player_id in enumerate(roster.player_ids[team]):
            line = mine.get(int(player_id)) if player_id else None
            if line is None or line.minutes <= 0:
                continue
            minutes[team, place] = shaped[line.player_id]
            stretched = shaped[line.player_id] / line.minutes
            for at, name in enumerate(STATISTICS):
                count = line.counts.get(name)
                if count is not None:
                    counts[team, place, at] = count * stretched
    return minutes, counts


def pilot_of(sims: Simulations) -> Pilot:
    """What a pilot's simulated games gave each player."""
    seconds = sims.stat("seconds").astype(float)
    counts = np.stack(
        [sum(sims.stat(name).astype(float).sum(axis=0) for name in COUNTED[stat]) for stat in STATISTICS],
        axis=-1,
    )
    attempts = sims.stat("fga").astype(float).sum(axis=0)
    threes = sims.stat("fg3a").astype(float).sum(axis=0)
    return Pilot(
        entered=(seconds > 0).sum(axis=0).astype(float),
        minutes=seconds.sum(axis=0) / 60,
        counts=counts,
        three_share=np.where(attempts > 0, threes / np.maximum(attempts, 1.0), 0.0),
    )


def anchors_of(
    pilot: Pilot,
    minutes_line: np.ndarray,
    counts_line: np.ndarray,
    *,
    minutes_weight: float,
    points_weight: float,
    pseudo: float,
) -> Anchored:
    """Each player's minutes and numbers from what the pilot gave him (``pilot_of``) and stage 1's
    line (``lines_of``)."""
    places = pilot.minutes.shape[1]
    entered = pilot.entered
    played = entered > 0
    # Minutes a game he enters, the pilot's and the target, and what moving them does to his counts.
    usual = np.where(played, pilot.minutes / np.maximum(entered, 1.0), 0.0)
    timed = played & ~np.isnan(minutes_line) & (usual > 0)
    line = np.nan_to_num(minutes_line)
    aimed = np.where(timed, minutes_weight * usual + (1 - minutes_weight) * line, usual)
    stretched = np.where(timed, aimed / np.where(usual > 0, usual, 1.0), 1.0)
    known = ~np.isnan(counts_line) & played[..., None]
    held = known.any(axis=-1) | timed
    # A game he enters: stage 1's line, and his points on a blend with the pilot's.
    per_game = np.where(known, counts_line, np.nan)
    at = STATISTICS.index("points")
    his = pilot.counts[..., at] * stretched / np.maximum(entered, 1.0)
    per_game[..., at] = np.where(
        known[..., at], points_weight * his + (1 - points_weight) * per_game[..., at], np.nan
    )
    return Anchored(
        _numbers(pilot, per_game, stretched, pseudo), usual, aimed - usual, held.reshape(2 * places), per_game
    )


def refined(found: Anchored, pilot: Pilot, *, pseudo: float) -> Anchored:
    """``found`` with each player's numbers moved the rest of the way to what he is aimed at, from a
    pilot played with them in and everything else the run does: the reconciliation moves the
    makes and the lengths of the chances after the first pilot, and with them the misses, the
    blocks and the threes. His minutes aren't moved again."""
    more = _numbers(pilot, found.aimed, np.ones_like(pilot.entered), pseudo)
    return replace(found, anchors=found.anchors.times(more))


def _numbers(pilot: Pilot, per_game: np.ndarray, stretched: np.ndarray, pseudo: float) -> Anchors:
    """The numbers that take what the pilot gave each player, his counts multiplied by how far his
    minutes are stretched, to what he is aimed at a game."""
    places = pilot.minutes.shape[1]
    entered = pilot.entered
    have = pilot.counts * stretched[..., None]
    known = ~np.isnan(per_game) & (entered > 0)[..., None]
    wanted = np.where(known, np.nan_to_num(per_game) * entered[..., None], have)
    ratio = (wanted + pseudo) / (have + pseudo)
    # A team's steals are the other team's stolen turnovers, which are moved to hold them.
    stolen = STATISTICS.index("steals")
    steals = (wanted[..., stolen].sum(axis=1) + pseudo) / (have[..., stolen].sum(axis=1) + pseudo)
    # A team's own ratio, over the players who entered the pilot: a place nobody filled moves nothing.
    played = entered > 0
    for name in SHARED:
        one = STATISTICS.index(name)
        over = np.where(played, wanted[..., one] + pseudo, 0.0).sum(axis=1)
        under = np.where(played, have[..., one] + pseudo, 0.0).sum(axis=1)
        team = np.where(under > 0, over / np.where(under > 0, under, 1.0), 1.0)
        ratio[..., one] /= team[:, None]

    def of(name: str) -> np.ndarray:
        return ratio[..., STATISTICS.index(name)]

    def has(name: str) -> np.ndarray:
        return known[..., STATISTICS.index(name)]

    def shared(name: str) -> np.ndarray:
        # Raised for a share of the five, then scaled so the team's average over what its players
        # did is 1, which leaves the team's own count where it was.
        raised = of(name) ** SHARE_POWER
        did = have[..., STATISTICS.index(name)]
        mean = (raised * did).sum(axis=1) / np.maximum(did.sum(axis=1), 1e-9)
        scaled: np.ndarray = raised / np.where(mean > 0, mean, 1.0)[:, None]
        return scaled

    # The chances a player ends move by his usage's ratio; what is held outright is moved beyond it,
    # and only where stage 1 has a rate for it.
    usage = of("points")
    more_threes = of("threes") / usage
    share = np.clip(pilot.three_share, 0.0, _MOST)
    weight = more_threes * (1 - share) / np.maximum(1 - more_threes * share, 1 - _MOST)
    numbers = {
        "usage": shared("points"),
        "threes": np.where(has("threes") & (share > 0), weight, 1.0),
        "turnovers": np.where(has("turnovers"), of("turnovers") / usage, 1.0),
        "assists": shared("assists"),
        "rebounds": shared("rebounds"),
        "steals": shared("steals"),
        "blocks": of("blocks"),
        "live": np.broadcast_to(steals[::-1, None], (2, places)),
    }
    flat = {name: np.clip(one, LEAST, MOST).reshape(2 * places) for name, one in numbers.items()}
    return Anchors(**flat)


def anchored(laid: LaidOut, anchors: Anchors) -> LaidOut:
    """The players' draws with each player's numbers applied. His turnovers move together, and the
    share of them stolen moves by ``live`` within them."""
    mix = laid.mix * np.where(_THREES, anchors.threes[:, None, None], 1.0)
    either = np.minimum(laid.turnovers.sum(axis=1) * anchors.turnovers, _MOST)
    live = np.minimum(laid.turnovers[:, 0] * anchors.turnovers * anchors.live, either)
    turnovers = np.column_stack([live, either - live])
    return replace(
        laid,
        strength=laid.strength * anchors.usage,
        mix=mix,
        turnovers=turnovers,
        assists=laid.assists * anchors.assists,
        offensive=laid.offensive * anchors.rebounds,
        defensive=laid.defensive * anchors.rebounds,
        steals=laid.steals * anchors.steals,
        blocks=laid.blocks * anchors.blocks[:, None],
    )
