"""A stretch of play written action by action, in the live feed's own layout.

The possession rules are easiest to pin down on a few actions at a time. ``Play`` writes them as the
feed does, keeps the running score, and has the real reader read them, so a test says what happened on
the floor and the builders are given what they get from a real file.
"""

import json
from typing import Any

from swish.parsers import on_floor, possessions
from swish.parsers.on_floor import Floor
from swish.parsers.possessions import Built
from swish.parsers.sources.events import EventLog, read_events
from swish.parsers.sources.rotation import Rotation, Spell

HOME, AWAY = 1610612745, 1610612759
HOME_FIVE = (101, 102, 103, 104, 105)
AWAY_FIVE = (201, 202, 203, 204, 205)
# Seconds in a quarter.
QUARTER = 720


class Play:
    """One game's actions so far. Each verb adds an action and gives back its number.

    ``at`` is the seconds left in the period, and stays where the last action put it. A player left
    out is the first of his team's five, and ``player=None`` credits the action to the team.
    """

    def __init__(self, periods: int = 1) -> None:
        self.actions: list[dict[str, Any]] = []
        self.periods = periods
        self.period = 1
        self.at = float(QUARTER)
        self.score = {HOME: 0, AWAY: 0}

    def _add(self, kind: str, sub: str | None = None, team: int | None = None, **fields: Any) -> int:
        at = fields.pop("at", None)
        if at is not None:
            self.at = float(at)
        number = len(self.actions) + 1
        action = {
            "actionNumber": number,
            "orderNumber": number * 10000,
            "period": self.period,
            "clock": f"PT{int(self.at // 60):02d}M{self.at % 60:05.2f}S",
            "actionType": kind,
            "subType": sub,
            "teamId": team,
            "scoreHome": str(self.score[HOME]),
            "scoreAway": str(self.score[AWAY]),
        }
        if team is not None and "personId" not in fields:
            fields["personId"] = (HOME_FIVE if team == HOME else AWAY_FIVE)[0]
        action.update({name: value for name, value in fields.items() if value is not None})
        self.actions.append(action)
        return number

    def start(self, period: int = 1) -> int:
        self.period, self.at = period, float(QUARTER)
        return self._add("period", "start")

    def end(self) -> int:
        return self._add("period", "end", at=0)

    def tip(self, team: int, at: float = 718) -> int:
        """The jump ball that starts a period."""
        return self._add("jumpball", "recovered", team, at=at, descriptor="startperiod")

    def jump(self, team: int, at: float | None = None) -> int:
        """A jump ball in the run of play, and the team that comes up with it."""
        return self._add("jumpball", "recovered", team, at=at, descriptor="heldball")

    def shot(self, team: int, made: bool, value: int = 2, at: float | None = None, **fields: Any) -> int:
        if made:
            self.score[team] += value
        fields.setdefault("personId", (HOME_FIVE if team == HOME else AWAY_FIVE)[0])
        return self._add(
            f"{value}pt", "Jump Shot", team, at=at, shotResult="Made" if made else "Missed", **fields
        )

    def make(self, team: int, value: int = 2, at: float | None = None, **fields: Any) -> int:
        return self.shot(team, True, value, at, **fields)

    def miss(self, team: int, value: int = 2, at: float | None = None, **fields: Any) -> int:
        return self.shot(team, False, value, at, **fields)

    def heave(self, team: int, at: float = 0) -> int:
        """A heave the feed credits to the team."""
        return self._add("heave", None, team, at=at, personId=None, shotDistance=60.0)

    def free_throw(
        self,
        team: int,
        which: str,
        made: bool = True,
        at: float | None = None,
        descriptor: str | None = None,
        **fields: Any,
    ) -> int:
        """One free throw: ``which`` is the feed's "1 of 2"."""
        if made:
            self.score[team] += 1
        return self._add(
            "freethrow",
            which,
            team,
            at=at,
            shotResult="Made" if made else "Missed",
            descriptor=descriptor,
            **fields,
        )

    def rebound(
        self, team: int, kind: str, at: float | None = None, of: int | None = None, **fields: Any
    ) -> int:
        """A rebound, ``kind`` offensive or defensive. ``player=None`` makes it the team's."""
        if "player" in fields:
            fields["personId"] = fields.pop("player") or 0
        return self._add("rebound", kind, team, at=at, shotActionNumber=of, **fields)

    def turnover(self, team: int, sub: str = "bad pass", at: float | None = None, **fields: Any) -> int:
        if "player" in fields:
            fields["personId"] = fields.pop("player") or 0
        return self._add("turnover", sub, team, at=at, **fields)

    def foul(
        self,
        team: int,
        descriptor: str = "",
        at: float | None = None,
        kind: str = "personal",
        tags: tuple[str, ...] = (),
        **fields: Any,
    ) -> int:
        return self._add("foul", kind, team, at=at, descriptor=descriptor, qualifiers=list(tags), **fields)

    def substitution(self, team: int, out: int, on: int, at: float | None = None) -> None:
        self._add("substitution", "out", team, at=at, personId=out)
        self._add("substitution", "in", team, personId=on)

    def other(self, kind: str, sub: str | None = None, team: int | None = None, **fields: Any) -> int:
        """Any other action: a timeout, a violation, a replay."""
        return self._add(kind, sub, team, **fields)

    def log(self) -> EventLog:
        return read_events(json.dumps({"game": {"gameId": "0029900001", "actions": self.actions}}).encode())

    def spells(self, changes: tuple[tuple[int, int, int, float], ...] = ()) -> Rotation:
        """The two fives on the floor for the whole game, but for ``changes``: a team, the player who
        goes off, the one who comes on, and the seconds since the tip."""
        end = float(self.periods * QUARTER)
        spells = []
        for team, five in ((AWAY, AWAY_FIVE), (HOME, HOME_FIVE)):
            for player in five:
                went_off = next((change for change in changes if change[:2] == (team, player)), None)
                if went_off is None:
                    spells.append(Spell(player, team, 0.0, end, None, None))
                else:
                    spells.append(Spell(player, team, 0.0, went_off[3], None, None))
                    spells.append(Spell(went_off[2], team, went_off[3], end, None, None))
        return Rotation("0029900001", AWAY, HOME, tuple(spells))

    def floor(self, changes: tuple[tuple[int, int, int, float], ...] = ()) -> Floor:
        return on_floor.place(self.log(), self.spells(changes), self.periods)

    def built(self) -> Built:
        """The possessions the builder makes of the play."""
        return possessions.build(self.log(), self.floor(), HOME, AWAY)


def ends(built: Built) -> list[tuple[Any, ...]]:
    """Each possession in a few words: its team, how it started, how it ended and its points."""
    return [
        ("home" if one.offense_team_id == HOME else "away", one.start_type, one.end_type, one.points)
        for one in built.possessions
    ]


def chances(built: Built) -> list[list[tuple[str, str]]]:
    """How each chance of each possession started and ended."""
    return [[(chance.start_type, chance.end_type) for chance in one.chances] for one in built.possessions]
