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

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator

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


class HostSettings(SettingsModel):
    """How one host is called: its pace, its timeout and what happens after a failure."""

    # The wait between two requests is picked at random between these two.
    min_gap_seconds: Annotated[float, Field(ge=0, le=3600)]
    max_gap_seconds: Annotated[float, Field(ge=0, le=3600)]
    timeout_seconds: Annotated[float, Field(gt=0, le=300)]
    # The wait before each further try of a failed pull. Empty means it isn't tried again.
    retry_after_seconds: list[Annotated[float, Field(ge=0, le=86400)]]
    # Failed pulls in a row before the host is left alone, and for how long. Unset means never.
    stop_after_failures: Annotated[int, Field(ge=1)] | None = None
    stop_for_seconds: Annotated[float, Field(gt=0, le=86400)] = 3600.0

    @model_validator(mode="after")
    def _gap_is_a_range(self) -> "HostSettings":
        if self.max_gap_seconds < self.min_gap_seconds:
            raise ValueError("max_gap_seconds must not be less than min_gap_seconds")
        return self


class DailySettings(SettingsModel):
    """The daily run: when a collecting day starts, and how long a pull that isn't there is tried."""

    # A collecting day starts at this Eastern time, written as HH:MM, and runs for 24 hours.
    starts_at: Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
    # A game's files are pulled again this many days after the game, once the NBA has corrected them.
    repull_after_days: Annotated[int, Field(ge=2, le=14)]
    # A file that failed its check is tried again after this long, and given up on once it is turned
    # down again that long after the first time.
    retry_turned_down_seconds: Annotated[float, Field(gt=0, le=86400)]
    give_up_after_seconds: Annotated[float, Field(gt=0, le=30 * 86400)]
    # Every run checks the plans of this many past days against the files in the archive.
    recheck_days: Annotated[int, Field(ge=0, le=366)]


_CLOCK_TIME = r"^([01]\d|2[0-3]):[0-5]\d$"


class TimedSettings(SettingsModel):
    """The pulls that happen at a set minute: injury reports, the lineups file and the referee page."""

    # The NBA issues an injury report this often, on the hour and at each step after it.
    injury_every_minutes: Annotated[int, Field(ge=5, le=60)]
    # A report is asked for this long after its time, and again at each later wait while it isn't
    # there. Still not there at the last one, it is marked unavailable.
    injury_try_after_seconds: Annotated[list[Annotated[float, Field(ge=0, le=86400)]], Field(min_length=1)]
    # The lineups file is polled this often from this Eastern time to the last tip of the day,
    lineups_from: Annotated[str, Field(pattern=_CLOCK_TIME)]
    lineups_every_minutes: Annotated[int, Field(ge=1, le=60)]
    # and every minute between these two numbers of minutes before each tip.
    lineups_every_minute_from: Annotated[int, Field(ge=1, le=240)]
    lineups_every_minute_to: Annotated[int, Field(ge=0, le=240)]
    # The referee page is polled this often from this Eastern time to the first tip of the day. Until
    # it shows the day's assignments it is asked for again after the retry wait.
    referees_from: Annotated[str, Field(pattern=_CLOCK_TIME)]
    referees_every_minutes: Annotated[int, Field(ge=10, le=240)]
    referees_retry_seconds: Annotated[float, Field(ge=60, le=86400)]

    @model_validator(mode="after")
    def _in_order(self) -> "TimedSettings":
        if 60 % self.injury_every_minutes:
            raise ValueError("injury_every_minutes must divide an hour evenly, such as 15")
        if sorted(self.injury_try_after_seconds) != self.injury_try_after_seconds:
            raise ValueError("injury_try_after_seconds must run from the shortest wait to the longest")
        if self.lineups_every_minute_to > self.lineups_every_minute_from:
            raise ValueError("lineups_every_minute_to must not be more than lineups_every_minute_from")
        return self


_GROUPS = list[Annotated[str, Field(pattern=r"^props_[a-z0-9_]+$")]]


class PropsSettings(SettingsModel):
    """Which groups of player prop markets are asked for at each of a game's three prop snapshots.

    A group is the ``collect_group`` of a row in the markets seed file. An empty list means no call.
    """

    afternoon: _GROUPS
    pre_tip: _GROUPS
    closing: _GROUPS


class OddsSettings(SettingsModel):
    """The Odds API: when game lines and player props are pulled, and what is kept back."""

    # Game lines are pulled this often from this Eastern time to the last tip of the day,
    grid_from: Annotated[str, Field(pattern=_CLOCK_TIME)]
    grid_every_minutes: Annotated[int, Field(ge=5, le=60)]
    # this many minutes before each game's listed tip time, for the final run,
    pre_tip_minutes: Annotated[int, Field(ge=2, le=180)]
    # and this many minutes before the start time the books give the game. The closing snapshot is
    # the last of them.
    also_before_start_minutes: list[Annotated[int, Field(ge=2, le=180)]]
    closing_minutes: Annotated[int, Field(ge=1, le=30)]
    # The Eastern times of the morning and afternoon snapshots, which the backtest cutoffs use.
    morning_at: Annotated[str, Field(pattern=_CLOCK_TIME)]
    afternoon_at: Annotated[str, Field(pattern=_CLOCK_TIME)]
    # While fewer credits than this remain, only the labeled snapshots and the props are pulled.
    reserve_credits: Annotated[int, Field(ge=0)]
    # A labeled game-line snapshot that was missed is bought from the historical endpoint if its day is
    # at most this many days back. 0 buys nothing back.
    buy_back_days: Annotated[int, Field(ge=0, le=30)]
    props: PropsSettings

    @model_validator(mode="after")
    def _in_order(self) -> "OddsSettings":
        if 60 % self.grid_every_minutes:
            raise ValueError("grid_every_minutes must divide an hour evenly, such as 15")
        if self.closing_minutes >= self.pre_tip_minutes:
            raise ValueError("closing_minutes must be less than pre_tip_minutes")
        return self


class CollectorsSettings(SettingsModel):
    """``config/collectors.toml``."""

    hosts: dict[str, HostSettings]
    daily: DailySettings
    timed: TimedSettings
    odds: OddsSettings


class Settings(SettingsModel):
    """Every setting. ``local`` is the outside file; each other field is ``config/<field>.toml``.

    A component adds its settings by adding its model here as a field named after its file.
    """

    local: LocalSettings = LocalSettings()
    collectors: CollectorsSettings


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
    unread: set[str] = set()
    for name, file in files.items():
        if not file.is_file():
            # The outside file may be missing: every value in it is optional. A component's file may not.
            if name != _LOCAL:
                problems.append(f"{file}: the file is missing.")
                unread.add(name)
            continue
        try:
            raw[name] = tomllib.loads(file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
            problems.append(f"{file}: can't be read as TOML: {error}")
            unread.add(name)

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
            if name in unread and not keys:
                continue  # Already reported: the file is missing or can't be read.
            where = ".".join(keys)
            if detail["type"] == "extra_forbidden":
                problems.append(f"{files[name]}: unknown setting {where}.")
            else:
                problems.append(f"{files[name]}: {where}: {detail['msg']}.")
    else:
        if not problems:
            return settings
    raise SettingsError(problems)
