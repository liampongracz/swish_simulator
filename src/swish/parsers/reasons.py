"""Sorting an injury report's printed reason into a category.

The report prints a reason as free text, such as ``Injury/Illness - Left Ankle; Sprain`` or
``G League - Two-Way``. The category is set from keywords in the seed file ``ref.reason_keywords``,
and from nothing else in the text:

- A keyword fits when the reason holds it as whole words. Case doesn't matter. ``rest`` fits ``Rest``
  and not ``Forest``.
- Where several fit, the one with the lowest sort order wins.
- A reason labeled ``Injury/Illness`` is searched after its label, so that the label itself doesn't
  make every such reason an illness. If no keyword fits, it is an injury.
- Any other reason that no keyword fits has no category, and the loader reports it. The fix is a line
  in the seed file.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from swish.parsers.errors import ParserError

INJURY = "injury"
CATEGORIES = ("injury", "illness", "rest", "g_league", "personal", "suspension", "other")

_INJURY_OR_ILLNESS = re.compile(r"\s*injury\s*/\s*illness(?![a-z0-9])", re.IGNORECASE)
_LETTER = re.compile(r"[a-z]", re.IGNORECASE)


@dataclass(frozen=True)
class Reasons:
    """The keywords, in the order they are tried."""

    _keywords: tuple[tuple[re.Pattern[str], str], ...]

    @classmethod
    def of(cls, rows: Iterable[tuple[str, str]]) -> "Reasons":
        """Build the sorter from the ``(keyword, reason_category)`` lines of the seed file, in order.

        Raises ParserError when a line gives a category that isn't one.
        """
        keywords: list[tuple[re.Pattern[str], str]] = []
        for keyword, category in rows:
            if category not in CATEGORIES:
                raise ParserError(
                    f'ref.reason_keywords gives "{keyword}" the category {category}, which isn\'t one of '
                    f"{', '.join(CATEGORIES)}."
                )
            words = r"\s+".join(re.escape(word) for word in keyword.split())
            keywords.append((re.compile(rf"(?<![a-z0-9]){words}(?![a-z0-9])", re.IGNORECASE), category))
        return cls(tuple(keywords))

    def says_nothing(self, reason: str | None) -> bool:
        """Whether there is no reason to sort: none printed, or only a dash."""
        return reason is None or _LETTER.search(reason) is None

    def category(self, reason: str | None) -> str | None:
        """The category of a reason as printed, or None where it says nothing or no keyword fits."""
        if reason is None or self.says_nothing(reason):
            return None
        label = _INJURY_OR_ILLNESS.match(reason)
        text = reason[label.end() :] if label else reason
        for pattern, category in self._keywords:
            if pattern.search(text):
                return category
        return INJURY if label else None
