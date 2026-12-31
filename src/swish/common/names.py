"""How a person's name is written. The parsers match names with it, and the UI prints the line that
matches one by hand."""

# What can follow a name after a comma without being a first name.
_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "v"})


def first_name_first(name: str) -> str:
    """A name printed last name first, as the injury report does, the other way around:
    ``Ernest Udeh, Jr.`` for ``Udeh, Jr., Ernest`` and for ``Udeh, Ernest, Jr.``. A name with no comma
    is returned as it is, and so is one whose only comma comes before a suffix. A comma with nothing on
    one side of it is dropped."""
    parts = [part.strip() for part in name.split(",")]
    after = f", {parts.pop()}" if parts[-1].rstrip(".").casefold() in _SUFFIXES else ""
    if len(parts) <= 1:
        return name
    last = ", ".join(part for part in parts[:-1] if part)
    return f"{parts[-1]} {last}".strip() + after
