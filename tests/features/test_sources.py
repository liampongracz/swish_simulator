"""A feature's declared sources are the views its code can read, and no others.

The builder stops a feature that reads a view its entry doesn't list, but only on a path that runs.
Nothing stopped the other mistake: an entry that lists a view the code no longer reads, which the
registry then says the feature depends on. Whether the code reads a view can turn on a setting or on
what the database holds, so both are told here from the code itself: the statements a feature's
function names, and those of every function of ``swish.features`` it can reach.
"""

import ast
import re
from pathlib import Path

import swish.features
from swish.features import queries
from swish.features.known import VIEWS
from tests.features.helpers import repo_registry

PACKAGE = "swish.features"


def _modules() -> dict[str, ast.Module]:
    folder = Path(swish.features.__file__).parent
    return {path.stem: ast.parse(path.read_text()) for path in sorted(folder.glob("*.py"))}


def _imports(tree: ast.Module) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    """The names a module takes from the package's other modules, each with its module and its name
    there, and the modules of the package it takes whole, by the name it calls them."""
    names: dict[str, tuple[str, str]] = {}
    whole: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.module is None:
            continue
        for alias in node.names:
            if node.module == PACKAGE:
                whole[alias.asname or alias.name] = alias.name
            elif node.module.startswith(PACKAGE + "."):
                names[alias.asname or alias.name] = (node.module.removeprefix(PACKAGE + "."), alias.name)
    return names, whole


def _feature_id(node: ast.FunctionDef) -> str | None:
    for decorator in node.decorator_list:
        if (
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Name)
            and decorator.func.id == "feature"
            and isinstance(decorator.args[0], ast.Constant)
        ):
            return str(decorator.args[0].value)
    return None


def statements_by_feature() -> dict[str, set[str]]:
    """The statements of ``swish.features.queries`` each feature's code can reach, by feature."""
    modules = _modules()
    # Each module's functions and classes, with the statements named inside and what else is named.
    named: dict[tuple[str, str], set[str]] = {}
    others: dict[tuple[str, str], set[tuple[str, str]]] = {}
    features: dict[str, tuple[str, str]] = {}
    for module, tree in modules.items():
        names, whole = _imports(tree)
        own = {node.name for node in tree.body if isinstance(node, ast.FunctionDef | ast.ClassDef)}
        for top in tree.body:
            if not isinstance(top, ast.FunctionDef | ast.ClassDef):
                continue
            key = (module, top.name)
            named[key], others[key] = set(), set()
            if isinstance(top, ast.FunctionDef) and (feature_id := _feature_id(top)) is not None:
                features[feature_id] = key
            # A name the function gives a value of its own is that value, not the package's function.
            local = {
                node.id
                for node in ast.walk(top)
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
            } | {node.arg for node in ast.walk(top) if isinstance(node, ast.arg)}
            for node in ast.walk(top):
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "queries"
                ):
                    named[key].add(node.attr)
                if not isinstance(node, ast.Call):
                    continue
                # What it calls, and any function it hands to what it calls, as a fit is handed to
                # the reader to be worked out once a week.
                for called in (node.func, *node.args, *(keyword.value for keyword in node.keywords)):
                    if isinstance(called, ast.Name) and called.id not in local:
                        if called.id in own:
                            others[key].add((module, called.id))
                        elif called.id in names:
                            others[key].add(names[called.id])
                    elif (
                        isinstance(called, ast.Attribute)
                        and isinstance(called.value, ast.Name)
                        and called.value.id in whole
                    ):
                        others[key].add((whole[called.value.id], called.attr))
                # The reader's own way to one game of the schedule.
                if isinstance(node.func, ast.Attribute) and node.func.attr == "game":
                    named[key].add("GAME")

    def reached(key: tuple[str, str], seen: set[tuple[str, str]]) -> set[str]:
        if key in seen or key not in named:
            return set()
        seen.add(key)
        return named[key].union(*(reached(other, seen) for other in others[key]))

    return {feature_id: reached(key, set()) for feature_id, key in features.items()}


def views_by_feature() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for feature_id, statements in statements_by_feature().items():
        found[feature_id] = set()
        for name in statements:
            sql = getattr(queries, name)
            if isinstance(sql, str):
                found[feature_id] |= set(re.findall(r"\bknown_\w+\b", sql)) & VIEWS
    return found


def test_a_features_sources_are_the_views_its_code_can_reach_and_no_others() -> None:
    views = views_by_feature()
    entries = repo_registry().features
    # Every entry has code to read, the dropped one too.
    assert set(views) == set(entries)
    unread = {
        feature_id: sorted(set(entry.sources) - views[feature_id])
        for feature_id, entry in entries.items()
        if set(entry.sources) - views[feature_id]
    }
    assert unread == {}, (
        "These entries of config/features.toml list a source the feature's code never reads. Take "
        f"it out of the entry's sources: {unread}"
    )
    # The other way round. The builder refuses a feature that reads a view its entry doesn't list,
    # but only on a path that runs: a statement behind a switch that is off is read by nobody until
    # the switch is turned on.
    unlisted = {
        feature_id: sorted(views[feature_id] - set(entry.sources))
        for feature_id, entry in entries.items()
        if views[feature_id] - set(entry.sources)
    }
    assert unlisted == {}, (
        "The code of these features can reach a statement that reads a view their entry of "
        f"config/features.toml doesn't list. Add it to the entry's sources: {unlisted}"
    )


def test_the_statements_a_feature_reaches_are_found_through_the_functions_it_calls() -> None:
    reached = statements_by_feature()
    # Rest reads its own statement, and the schedule's rest and travel for its effects through
    # the function it shares with travel and altitude.
    assert "REST" in reached["G1"] and "TEAM_CONTEXT" in reached["G1"]
    # Team offense and defense reads the league's games through ``swish.features.fits``.
    assert "known_games" in views_by_feature()["I1"]
