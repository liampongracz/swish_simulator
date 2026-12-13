"""The table of allowed imports in src/swish/README.md, checked by import-linter.

The contracts are in pyproject.toml, one for each component folder.
"""

import logging
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest
from importlinter.cli import lint_imports

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = REPO_ROOT / "pyproject.toml"


@pytest.fixture
def _loggers_left_on() -> Iterator[None]:
    """import-linter sets up its own logging with ``dictConfig``, which switches off every logger made
    before it, swish's own among them. A later test in the same program that checks what swish logs
    would then see nothing. The tests run in that order only when they run in parallel, but the
    loggers are switched back on either way."""
    on = [
        logger
        for logger in logging.root.manager.loggerDict.values()
        if isinstance(logger, logging.Logger) and not logger.disabled
    ]
    yield
    for logger in on:
        logger.disabled = False


@pytest.mark.usefixtures("_loggers_left_on")
def test_no_component_imports_from_a_folder_it_may_not() -> None:
    assert lint_imports(config_filename=str(PYPROJECT), no_cache=True) == 0, (
        "An import breaks the table in src/swish/README.md. Run `uv run lint-imports` for the details."
    )


def test_every_component_folder_has_a_contract() -> None:
    folders = {path.parent.name for path in (REPO_ROOT / "src" / "swish").glob("*/__init__.py")}
    contracts = tomllib.loads(PYPROJECT.read_text())["tool"]["importlinter"]["contracts"]
    covered = {
        module.removeprefix("swish.") for contract in contracts for module in contract["source_modules"]
    }
    assert folders == covered, "Add a contract to pyproject.toml for each new component folder."
