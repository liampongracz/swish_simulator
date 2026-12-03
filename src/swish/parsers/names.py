"""Matching the names a source uses to the NBA's IDs.

A name is cleaned before it is compared: case, accents and punctuation are removed. Two spellings that
clean to the same text are the same name, so ``L.A. Clippers`` and ``LA Clippers`` need one line in
the seed file between them. Nothing is ever matched by being close: a name with no line has no match.

Teams are matched here, from ``ref.team_names``. A line is for one source or for ``all`` of them, and
a source's own line wins.

Officials are matched here too, by name. A number is printed beside the name, and an official's number
changes from one season to the next, so the number is used only to tell two officials with one name
apart.

Players are matched here as well. The injury report and the books print a player's name and no ID. A
name is looked for only among the players it could mean, the ones on the team or in the game, and it
is matched when exactly one of them fits:

1. a line of the seed file ``ref.player_names`` gives him that name, for a nickname or another
   spelling;
2. it is his name in ``ref.players``, with a suffix such as Jr. or III set aside when the whole name
   fits nobody;
3. the first name is cut short, as ``G Antetokounmpo`` or ``Mil. Bridges``, and the rest is his.

Two players who fit leave the name with no match. A note in brackets, as in ``Daniel Theis (IND)``,
is set aside.
"""

import re
import unicodedata
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from swish.parsers.errors import ParserError

# The source name on a seed line that holds for every source.
EVERY_SOURCE = "all"

# Dropped with nothing in their place, so that P.J. is PJ and O'Neal is ONeal.
_DROPPED = re.compile("[.'`\u2019]")
_NOT_A_LETTER_OR_DIGIT = re.compile(r"[^a-z0-9]+")


def clean(name: str) -> str:
    """A name with its case, accents and punctuation removed, such as ``luka doncic``."""
    text = unicodedata.normalize("NFKD", name)
    text = "".join(letter for letter in text if not unicodedata.combining(letter)).casefold()
    return _NOT_A_LETTER_OR_DIGIT.sub(" ", _DROPPED.sub("", text)).strip()


# A note a book puts in a player's name, such as (IND) or (2001).
_NOTE = re.compile(r"\([^)]*\)")

# What follows a person's name and isn't part of it.
SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv"})

# How a name was matched to a player. SHARED is for a name in ref.id_map that means one player on one
# team and another elsewhere.
EXACT, MANUAL, SHORTENED, SHARED = "exact", "manual", "shortened", "shared"
MATCH_METHODS = (EXACT, MANUAL, SHORTENED, SHARED)


def without_suffix(cleaned: str) -> str:
    """A cleaned name with a suffix such as Jr. or III set aside: ``jaren jackson`` for
    ``jaren jackson jr``."""
    words = cleaned.split()
    while len(words) > 1 and words[-1] in SUFFIXES:
        words.pop()
    return " ".join(words)


def first_name_first(name: str) -> str:
    """A name printed last name first, as the injury report does, the other way around:
    ``Ernest Udeh, Jr.`` for ``Udeh, Jr., Ernest``. A name with no comma is returned as it is."""
    last, comma, first = name.rpartition(",")
    return f"{first.strip()} {last.strip()}" if comma else name


def _cut_short(name: str) -> tuple[str, str] | None:
    """The start of the first name and the rest of the name, both cleaned, when the first name is
    printed cut short: one letter, or a few that end in a period. None for any other name."""
    first, _, rest = _NOTE.sub(" ", name).strip().partition(" ")
    start, rest = clean(first), without_suffix(clean(rest))
    if not start or not rest or not (len(start) == 1 or first.endswith(".")):
        return None
    return start, rest


@dataclass(frozen=True)
class TeamNames:
    """Every name each source uses for a team, from the seed file."""

    _teams: dict[tuple[str, str], int]
    team_ids: frozenset[int]

    @classmethod
    def of(cls, team_ids: Iterable[int], rows: Iterable[tuple[str, str, int]]) -> "TeamNames":
        """Build the matcher from the teams and the ``(source, name, team_id)`` lines of the seed file.

        Raises ParserError when two lines give one cleaned name to two teams, or name a team that
        isn't one.
        """
        known = frozenset(team_ids)
        teams: dict[tuple[str, str], int] = {}
        for source, name, team_id in rows:
            if team_id not in known:
                raise ParserError(
                    f'ref.team_names gives "{name}" to team {team_id}, which isn\'t in ref.teams.'
                )
            key = (source, clean(name))
            if teams.setdefault(key, team_id) != team_id:
                raise ParserError(
                    f'ref.team_names gives "{name}" to two teams, {teams[key]} and {team_id}. '
                    "A name can belong to one."
                )
        return cls(teams, known)

    def team_id(self, source: str, name: str) -> int | None:
        """The team a source means by a name or a code, or None when the seed file has no line for it."""
        key = clean(name)
        found = self._teams.get((source, key))
        return found if found is not None else self._teams.get((EVERY_SOURCE, key))


@dataclass(frozen=True)
class OfficialNames:
    """Every official by his cleaned name, from ref.officials."""

    _by_name: dict[str, tuple[tuple[int, int | None], ...]]

    @classmethod
    def of(cls, rows: Iterable[tuple[int, str, int | None]]) -> "OfficialNames":
        """Build the matcher from the ``(official_id, full_name, jersey_num)`` rows of ref.officials."""
        by_name: dict[str, list[tuple[int, int | None]]] = {}
        for official_id, name, number in rows:
            by_name.setdefault(clean(name), []).append((official_id, number))
        return cls({name: tuple(found) for name, found in by_name.items()})

    def official_id(self, name: str, number: int | None) -> int | None:
        """The official a page means by a name and a number, or None when no official has the name
        or the number doesn't settle which of several does."""
        found = self._by_name.get(clean(name), ())
        if len(found) == 1:
            return found[0][0]
        same = [official_id for official_id, theirs in found if number is not None and theirs == number]
        return same[0] if len(same) == 1 else None


@dataclass(frozen=True)
class FoundPlayer:
    """The player a name means, and how he was found."""

    player_id: int
    method: str


@dataclass(frozen=True)
class PlayerNames:
    """Every player by his cleaned name, from ref.players, and by the other names the seed file gives
    him."""

    _by_name: dict[str, frozenset[int]]
    _without_suffix: dict[str, frozenset[int]]
    _by_other_name: dict[tuple[str, str], frozenset[int]]
    _names: dict[int, str]

    @classmethod
    def of(
        cls, players: Iterable[tuple[int, str]], other_names: Iterable[tuple[str, str, int]]
    ) -> "PlayerNames":
        """Build the matcher from the ``(player_id, full_name)`` rows of ref.players and the
        ``(source, name, player_id)`` lines of ref.player_names."""
        by_name: dict[str, set[int]] = {}
        plain: dict[str, set[int]] = {}
        names: dict[int, str] = {}
        for player_id, name in players:
            names[player_id] = name
            by_name.setdefault(clean(name), set()).add(player_id)
            plain.setdefault(without_suffix(clean(name)), set()).add(player_id)
        other: dict[tuple[str, str], set[int]] = {}
        for source, name, player_id in other_names:
            other.setdefault((source, without_suffix(clean(name))), set()).add(player_id)
        return cls(
            {name: frozenset(found) for name, found in by_name.items()},
            {name: frozenset(found) for name, found in plain.items()},
            {key: frozenset(found) for key, found in other.items()},
            names,
        )

    def name(self, player_id: int) -> str | None:
        """A player's name in ref.players."""
        return self._names.get(player_id)

    def _plain(self, player_id: int) -> str:
        return without_suffix(clean(self._names.get(player_id, "")))

    def fits(self, source: str, name: str, among: Collection[int]) -> tuple[str, list[int]] | None:
        """Everyone among ``among`` that a source could mean by a name, with the way the name fits
        them, or None when it fits nobody. ``name`` is first name first. A seed line is looked at
        first, then the whole name, then the name with its suffix set aside, then a first name cut
        short. The first of these that fits anyone decides."""
        cleaned = clean(_NOTE.sub(" ", name))
        plain = without_suffix(cleaned)
        nobody: frozenset[int] = frozenset()
        steps = (
            (
                MANUAL,
                self._by_other_name.get((source, plain), nobody)
                | self._by_other_name.get((EVERY_SOURCE, plain), nobody),
            ),
            (EXACT, self._by_name.get(cleaned, nobody)),
            (EXACT, self._without_suffix.get(plain, nobody)),
        )
        for method, players in steps:
            fits = sorted(player_id for player_id in players if player_id in among)
            if fits:
                return method, fits
        cut = _cut_short(name)
        if cut is None:
            return None
        start, rest = cut
        fits = sorted(
            player_id
            for player_id in among
            if (theirs := self._plain(player_id)).startswith(start) and theirs.endswith(f" {rest}")
        )
        return (SHORTENED, fits) if fits else None

    def find(self, source: str, name: str, among: Collection[int]) -> FoundPlayer | None:
        """The one player among ``among`` that a source means by a name, or None when nobody fits or
        more than one does."""
        fit = self.fits(source, name, among)
        if fit is None or len(fit[1]) != 1:
            return None
        return FoundPlayer(fit[1][0], fit[0])

    def nearest(self, name: str, among: Collection[int]) -> int | None:
        """The nearest player to a name that fits nobody, to show on the review list: the one player
        among ``among`` with the same last name and the same first letter, or failing that the one
        with the same last name. It is never used as a match."""
        plain = without_suffix(clean(_NOTE.sub(" ", name)))
        last = plain.rpartition(" ")[2]
        if not last:
            return None
        same_last = sorted(
            player_id for player_id in among if self._plain(player_id).rpartition(" ")[2] == last
        )
        same_start = [player_id for player_id in same_last if self._plain(player_id)[0] == plain[0]]
        for players in (same_start, same_last):
            if len(players) == 1:
                return players[0]
        return None
