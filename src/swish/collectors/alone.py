"""One program at a time for work that must not be done twice at once, such as a backfill.

A backfill looks at what the archive holds, works out what is missing and then fetches it. Two that run
at once would each find the same files missing and fetch them all twice, and past odds are paid for.
"""

import fcntl
from collections.abc import Callable
from functools import wraps
from typing import Concatenate

from swish.collectors.errors import CollectorError
from swish.common import Paths


def one_at_a_time[**Given, Made](
    name: str,
) -> Callable[[Callable[Concatenate[Paths, Given], Made]], Callable[Concatenate[Paths, Given], Made]]:
    """Have a backfill's ``run`` refuse to start while another program runs the same backfill in the same
    environment. It holds the lock until it ends, however it ends. A run with ``dry_run`` only looks, so
    it neither waits for the lock nor takes it."""

    def refusing(run: Callable[Concatenate[Paths, Given], Made]) -> Callable[Concatenate[Paths, Given], Made]:
        @wraps(run)
        def alone(paths: Paths, /, *args: Given.args, **kwargs: Given.kwargs) -> Made:
            if kwargs.get("dry_run"):
                return run(paths, *args, **kwargs)
            file = paths.writable(paths.backfill_lock_file(name))
            file.parent.mkdir(parents=True, exist_ok=True)
            with file.open("a") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise CollectorError(
                        f"Another program is already running the {name} backfill in {paths.environment}, and "
                        "two at once would fetch the same files twice. Wait for it to end, or stop it "
                        "with Ctrl-C where it runs."
                    ) from None
                return run(paths, *args, **kwargs)

        return alone

    return refusing
