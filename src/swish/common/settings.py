"""Settings: one loader that reads every settings file and stops on anything it doesn't know.

Two kinds of file hold settings:

- ``config/<name>.toml`` in the repository, one for each component that has settings.
- ``settings/config.toml`` in the home folder, outside the repository: keys and this Mac's own settings.

Each file has a model here that names every key, its type and its range. A key without a place in a
model stops the program when it starts, so a typing mistake fails at once and not at 5:00 PM.
"""

import tomllib
from pathlib import Path
from typing import Annotated, Any, overload

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from swish.common.errors import SettingsError
from swish.common.paths import Paths

EXAMPLE_FILE = "config.example.toml"
_LOCAL = "local"

# A key or a secret address. It is never shown when settings are printed or logged.
Secret = Annotated[SecretStr, Field(min_length=1)]


class SettingsModel(BaseModel):
    """The base of every settings model: unknown keys are refused, and types are never guessed."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class OddsApiSettings(SettingsModel):
    key: Secret | None = None


class PushoverSettings(SettingsModel):
    app_token: Secret | None = None
    user_key: Secret | None = None


class HealthchecksSettings(SettingsModel):
    morning_chain_url: Secret | None = None
    game_day_pulse_url: Secret | None = None


class BackupSettings(SettingsModel):
    target: Annotated[Path, Field(strict=False)] | None = None


class LocalSettings(SettingsModel):
    """The outside file, ``settings/config.toml``. Every value is optional until a component needs it."""

    odds_api: OddsApiSettings = OddsApiSettings()
    pushover: PushoverSettings = PushoverSettings()
    healthchecks: HealthchecksSettings = HealthchecksSettings()
    backup: BackupSettings = BackupSettings()

    def unset(self) -> list[str]:
        """The names of the values that are not set, such as ``odds_api.key``. Never the values."""
        names: list[str] = []
        for table_name in type(self).model_fields:
            table = getattr(self, table_name)
            names.extend(
                f"{table_name}.{key}" for key in type(table).model_fields if getattr(table, key) is None
            )
        return names


class Settings(SettingsModel):
    """Every setting. ``local`` is the outside file; each other field is ``config/<field>.toml``.

    A component adds its settings by adding its model here as a field named after its file.
    """

    local: LocalSettings = LocalSettings()


@overload
def load_settings(paths: Paths) -> Settings: ...
@overload
def load_settings[S: Settings](paths: Paths, model: type[S]) -> S: ...
def load_settings(paths: Paths, model: type[Settings] = Settings) -> Settings:
    """Read and check every settings file. Raises SettingsError listing every problem found."""
    problems: list[str] = []
    files = {_LOCAL: paths.settings_file}
    files.update({name: paths.config_dir / f"{name}.toml" for name in model.model_fields if name != _LOCAL})

    raw: dict[str, Any] = {}
    for name, file in files.items():
        if not file.is_file():
            # The outside file may be missing: every value in it is optional. A component's file may not.
            if name != _LOCAL:
                problems.append(f"{file}: the file is missing.")
            continue
        try:
            raw[name] = tomllib.loads(file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
            problems.append(f"{file}: can't be read as TOML: {error}")

    known = {file.name for file in files.values()} | {EXAMPLE_FILE}
    if paths.config_dir.is_dir():
        problems.extend(
            f"{file}: not a settings file swish knows."
            for file in sorted(paths.config_dir.glob("*.toml"))
            if file.name not in known
        )

    try:
        settings = model.model_validate(raw)
    except ValidationError as error:
        # Only the place and the reason are reported. The value is left out, because it may be a key.
        for detail in error.errors(include_input=False, include_url=False):
            name, *keys = (str(part) for part in detail["loc"])
            where = ".".join(keys)
            if detail["type"] == "extra_forbidden":
                problems.append(f"{files[name]}: unknown setting {where}.")
            else:
                problems.append(f"{files[name]}: {where}: {detail['msg']}.")
    else:
        if not problems:
            return settings
    raise SettingsError(problems)
