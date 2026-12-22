"""How a person's name is written. The parsers match names with it, and the UI prints the line that
matches one by hand."""


def first_name_first(name: str) -> str:
    """A name printed last name first, as the injury report does, the other way around:
    ``Ernest Udeh, Jr.`` for ``Udeh, Jr., Ernest``. A name with no comma is returned as it is."""
    last, comma, first = name.rpartition(",")
    return f"{first.strip()} {last.strip()}" if comma else name
