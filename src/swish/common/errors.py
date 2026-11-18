"""The errors swish raises on purpose. Each message is written for a person to read."""


class SwishError(Exception):
    """The base of every error swish raises on purpose."""


class StartupError(SwishError):
    """A program must not start: a bad environment, the wrong folder or bad settings."""


class SettingsError(StartupError):
    """A settings file has an unknown key, a bad value or can't be read."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


class WrongEnvironmentError(SwishError):
    """Code tried to write under another environment's data folder."""
