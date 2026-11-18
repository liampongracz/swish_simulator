"""Each checkout runs from its own environment and its own code.

The working clone and the live copy sit side by side and must never share an environment or pick up
each other's code. These tests fail if the suite runs from anything but this checkout's ``.venv``.
"""

import sys
from pathlib import Path

import swish

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_python_is_this_checkouts_own_environment() -> None:
    assert Path(sys.prefix).resolve() == REPO_ROOT / ".venv", (
        "The tests are not running from this checkout's .venv. Run them with `uv run pytest`."
    )


def test_swish_is_this_checkouts_own_code() -> None:
    assert Path(swish.__file__).resolve() == REPO_ROOT / "src" / "swish" / "__init__.py", (
        "The installed swish package is not this checkout's src/swish. Run `uv sync` here."
    )
