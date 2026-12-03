"""Matching the names a source uses to the NBA's IDs.

A name is cleaned before it is compared: case, accents and punctuation are removed. Two spellings that
clean to the same text are the same name, so ``L.A. Clippers`` and ``LA Clippers`` need one line in
the seed file between them. Nothing is ever matched by being close: a name with no line has no match.

Teams are matched here, from ``ref.team_names``. A line is for one source or for ``all`` of them, and
a source's own line wins.
"""

import re
import unicodedata
from collections.abc import Iterable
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
