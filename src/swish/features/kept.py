"""The week's fits, kept on disk for the builds of one feature set.

A fitted feature is as of the latest Monday: it reads only games of before that day, so it is the same
for every game of the week. A backtest keeps a week's fits in memory while it walks the week's dates.
A live system builds in many short programs over the week, one for each run, so its fits are kept in
files: the daily update works them out each morning, and each run that day reads them back.

There is a folder for each feature set and, in it, one for each Monday. A file holds one fit and the
key it was kept under, which names the Monday, the last day whose results the fit could use, the
feature, the season and the feature's tuning. The file's name is made from the key, so a fit is found
again only by the same key, and a new registry never reads an older registry's fits.

The files are written and read with pickle. They are this program's own, below its own environment's
data folder, and nothing else writes there.
"""

import hashlib
import os
import pickle
import shutil
from collections.abc import Hashable, Iterator, MutableMapping
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from swish.common import Paths
from swish.features.errors import FeatureError

# The folder below the environment's models folder that holds the fits, a folder for each feature set.
FOLDER = "fitted_features"
# How many weeks' fits are kept: this week's, and last week's for a look back.
KEEP_WEEKS = 2
_DAY = "%Y%m%d"


def fits_folder(paths: Paths, feature_set_id: str) -> Path:
    """Where one feature set's fits are kept."""
    return paths.models / FOLDER / feature_set_id


def week_folder(paths: Paths, feature_set_id: str, monday: date) -> Path:
    """Where one feature set's fits as of one Monday are kept."""
    return fits_folder(paths, feature_set_id) / f"{monday:{_DAY}}"


class KeptFits(MutableMapping[Hashable, Any]):
    """A place on disk for what the reader's ``weekly`` works out, for one feature set. Hand it to
    every reader of a live build, as a backtest hands its readers one dictionary.

    A key is the reader's: the Monday, the last day whose results the fit could use, and the work's
    own key. With ``afresh`` nothing kept before is read, so every fit asked for is worked out again
    and its file replaced. That is the daily update's, which is how a game loaded late or a corrected
    box score of before the Monday reaches the week's fits.
    """

    def __init__(self, paths: Paths, feature_set_id: str, *, afresh: bool = False) -> None:
        self._paths = paths
        self._folder = fits_folder(paths, feature_set_id)
        self._afresh = afresh
        self._held: dict[Hashable, Any] = {}
        # The keys worked out and written through this one, for the update to count.
        self.written: list[Hashable] = []

    def _file(self, key: Hashable) -> Path:
        if not (isinstance(key, tuple) and len(key) == 3 and all(isinstance(day, date) for day in key[:2])):
            raise FeatureError(
                f"A week's fit is kept under its Monday, the last day of results it could use and its "
                f"own key, and this key isn't those three: {key!r}."
            )
        monday, through, work = key
        name = hashlib.sha256(repr(work).encode("utf-8")).hexdigest()[:32]
        return self._folder / f"{monday:{_DAY}}" / f"{through:{_DAY}}.{name}.pickle"

    def __getitem__(self, key: Hashable) -> Any:
        if key in self._held:
            return self._held[key]
        if self._afresh:
            raise KeyError(key)
        try:
            with self._file(key).open("rb") as file:
                kept_under, fit = pickle.load(file)
        except FileNotFoundError:
            raise KeyError(key) from None
        # Two keys could share a name. The key in the file says whose fit it is.
        if kept_under != key:
            raise KeyError(key)
        self._held[key] = fit
        return fit

    def __setitem__(self, key: Hashable, fit: Any) -> None:
        target = self._paths.writable(self._file(key))
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        try:
            with temporary.open("wb") as file:
                pickle.dump((key, fit), file, protocol=pickle.HIGHEST_PROTOCOL)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
        self._held[key] = fit
        self.written.append(key)

    def __delitem__(self, key: Hashable) -> None:
        self._paths.writable(self._file(key)).unlink(missing_ok=True)
        del self._held[key]

    def __contains__(self, key: object) -> bool:
        try:
            self[key]
        except KeyError:
            return False
        return True

    def __iter__(self) -> Iterator[Hashable]:
        """The keys read or written through this one. The folder isn't listed: a file's key is inside it."""
        return iter(self._held)

    def __len__(self) -> int:
        return len(self._held)

    def forget_before(self, monday: date) -> int:
        """Delete the fits of the weeks before the last ``KEEP_WEEKS`` up to ``monday``'s, and say how
        many weeks' folders went."""
        oldest_kept = f"{monday - timedelta(weeks=KEEP_WEEKS - 1):{_DAY}}"
        gone = 0
        if not self._folder.is_dir():
            return gone
        for week in sorted(self._folder.iterdir()):
            is_a_week = week.is_dir() and len(week.name) == len(oldest_kept) and week.name.isdigit()
            if is_a_week and week.name < oldest_kept:
                shutil.rmtree(self._paths.writable(week))
                gone += 1
        return gone
