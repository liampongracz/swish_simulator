"""A database built once for a file is never handed to a test: each test gets a copy of its own.

A fixture named ``built`` makes such a database, with ``scope="module"``. If a test took it and
changed it, the tests after it in the file would see the change, and pass or fail by their order.
So ``built`` is taken only by a fixture, which hands the test a copy from ``tests.helpers.copy_of``.
"""

import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parent


def _takes_built(function: ast.FunctionDef) -> bool:
    return any(argument.arg == "built" for argument in function.args.args + function.args.kwonlyargs)


def _is_fixture(function: ast.FunctionDef) -> bool:
    return any("fixture" in ast.unparse(decorator) for decorator in function.decorator_list)


def _functions_taking_built() -> list[tuple[Path, ast.FunctionDef]]:
    found = []
    for file in sorted(TESTS.rglob("test_*.py")):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        found += [
            (file.relative_to(TESTS), node)
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and _takes_built(node)
        ]
    return found


def test_a_database_built_once_for_a_file_reaches_a_test_only_as_a_copy() -> None:
    taking = _functions_taking_built()
    fixtures = [(file, function) for file, function in taking if _is_fixture(function)]
    # The files of made-up games that take seconds to build each have one.
    assert len(fixtures) >= 5
    for file, function in taking:
        where = f"{file}, {function.name}"
        assert not function.name.startswith("test_"), f"{where} takes `built` itself. A test takes a copy."
    for file, function in fixtures:
        where = f"{file}, {function.name}"
        copies = [
            call
            for call in ast.walk(function)
            if isinstance(call, ast.Call) and ast.unparse(call.func) == "copy_of"
        ]
        assert copies, f"{where} takes `built` and makes no copy of it with `copy_of`."
        assert all(ast.unparse(call.args[0]) == "built" for call in copies), where
