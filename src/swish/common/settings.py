"""Settings: one loader that reads every settings file and stops on anything it doesn't know.

Two kinds of file hold settings:

- ``config/<name>.toml`` in the repository, one for each component that has settings.
- ``settings/config.toml`` in the home folder, outside the repository: keys and this Mac's own settings.

Each file has a model here that names every key, its type and its range. A key without a place in a
model stops the program when it starts, so a typing mistake fails at once and not at 5:00 PM.
"""

import os
import tomllib
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal, get_args, overload

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator

from swish.common.errors import SettingsError
from swish.common.paths import Paths

EXAMPLE_FILE = "config.example.toml"
_LOCAL = "local"

# A key or a secret address. It is never shown when settings are printed or logged.
Secret = Annotated[SecretStr, Field(min_length=1)]


class SettingsModel(BaseModel):
    """The base of every settings model: unknown keys are refused, types are never guessed, and a number
    is a finite one."""

    # TOML can write nan and inf, and a range such as "at least 0" lets both through.
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class OddsApiSettings(SettingsModel):
    key: Secret | None = None


class PushoverSettings(SettingsModel):
    app_token: Secret | None = None
    user_key: Secret | None = None


class HealthchecksSettings(SettingsModel):
    morning_chain_url: Secret | None = None
    game_day_pulse_url: Secret | None = None
    # Lets the fetch lane pause the game-day check after the last tip. Without it the check is never
    # paused, and healthchecks.io emails every evening once the pulse stops.
    api_key: Secret | None = None


class BackupSettings(SettingsModel):
    target: Annotated[Path, Field(strict=False)] | None = None


class UiSettings(SettingsModel):
    """What the user's own pages start with."""

    # The books the user bets at, by their keys in market.books. Unset, the UI starts with its own
    # two. An empty list means every bettable book.
    my_books: list[Annotated[str, Field(min_length=1)]] | None = None


class LocalSettings(SettingsModel):
    """The outside file, ``settings/config.toml``. Every value is optional until a component needs it."""

    odds_api: OddsApiSettings = OddsApiSettings()
    pushover: PushoverSettings = PushoverSettings()
    healthchecks: HealthchecksSettings = HealthchecksSettings()
    backup: BackupSettings = BackupSettings()
    ui: UiSettings = UiSettings()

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
_SEASON = r"^\d{4}-\d{2}$"


class TimedSettings(SettingsModel):
    """The pulls that happen at a set minute: injury reports, the lineups file and the referee page."""

    # The NBA issues an injury report this often, on the hour and at each step after it.
    injury_every_minutes: Annotated[int, Field(ge=5, le=60)]
    # A report is asked for this long after its time, and again at each later wait while it isn't
    # there. Still not there at the last one, it is marked unavailable.
    injury_try_after_seconds: Annotated[list[Annotated[float, Field(ge=0, le=86400)]], Field(min_length=1)]
    # Only the reports between these Eastern times of day are collected, both times included. Teams
    # file through the day, and what little is filed overnight is in the morning's first report.
    injury_from: Annotated[str, Field(pattern=_CLOCK_TIME)]
    injury_to: Annotated[str, Field(pattern=_CLOCK_TIME)]
    # The backfill fetches the reports of every season from this one on.
    injury_history_from: Annotated[str, Field(pattern=_SEASON)]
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
        if self.injury_to < self.injury_from:
            raise ValueError("injury_to must not be before injury_from")
        if self.lineups_every_minute_to > self.lineups_every_minute_from:
            raise ValueError("lineups_every_minute_to must not be more than lineups_every_minute_from")
        return self


_GROUPS = list[Annotated[str, Field(pattern=r"^props_[a-z0-9_]+$")]]


class PropsSettings(SettingsModel):
    """Which groups of player prop markets are asked for at each of a game's prop snapshots.

    A group is the ``collect_group`` of a row in the markets seed file. An empty list means no call.
    """

    # The morning snapshot is bought for past seasons only, so the live table leaves it out.
    morning: _GROUPS = []
    afternoon: _GROUPS
    pre_tip: _GROUPS
    closing: _GROUPS


class BackfillStepSettings(SettingsModel):
    """One step of the odds backfill: the game lines, or some prop groups at some of a game's snapshots."""

    name: Annotated[str, Field(min_length=1, max_length=60)]
    # The game lines on the whole grid, with each game's pre-tip and closing snapshots.
    lines: bool = False
    # The prop groups asked for at each snapshot. An empty list means no call.
    morning: _GROUPS = []
    afternoon: _GROUPS = []
    pre_tip: _GROUPS = []
    closing: _GROUPS = []
    # The step is bought only while The Odds API says at least this many credits remain.
    needs_credits: Annotated[int, Field(ge=0)] = 0

    @property
    def props(self) -> PropsSettings:
        return PropsSettings(
            morning=self.morning, afternoon=self.afternoon, pre_tip=self.pre_tip, closing=self.closing
        )

    @model_validator(mode="after")
    def _buys_one_thing(self) -> "BackfillStepSettings":
        groups = [*self.morning, *self.afternoon, *self.pre_tip, *self.closing]
        if self.lines == bool(groups):
            raise ValueError("a step buys either the game lines or prop groups, and not both or neither")
        return self


class OddsBackfillSettings(SettingsModel):
    """The odds backfill: which past seasons are bought, how fast, and in which order."""

    # The seasons bought when the command names none, in the order they are bought.
    seasons: list[Annotated[str, Field(pattern=_SEASON)]]
    # The wait between two calls. The Odds API allows far more than the NBA's hosts do.
    gap_seconds: Annotated[float, Field(ge=0, le=60)]
    # The backfill stops before a day that would leave fewer credits than this, so that the live
    # snapshots of the rest of the month are never short.
    keep_credits: Annotated[int, Field(ge=0)]
    # What is bought, in order. The most useful comes first, and the purchase can stop after any step.
    steps: Annotated[list[BackfillStepSettings], Field(min_length=1)]

    @model_validator(mode="after")
    def _names_differ(self) -> "OddsBackfillSettings":
        names = [step.name for step in self.steps]
        if len(set(names)) != len(names):
            raise ValueError("two steps of the odds backfill have the same name")
        return self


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
    # The Eastern times of the morning and afternoon cutoffs. A game that tips sooner than this many
    # minutes after the afternoon cutoff has its own, this many minutes before its tip.
    morning_at: Annotated[str, Field(pattern=_CLOCK_TIME)]
    afternoon_at: Annotated[str, Field(pattern=_CLOCK_TIME)]
    afternoon_before_tip_minutes: Annotated[int, Field(ge=30, le=240)]
    # A morning or afternoon run is priced against the snapshot this many minutes after its cutoff, once
    # the market has had time to see the news the run has read.
    priced_after_minutes: Annotated[int, Field(ge=0, le=60)]
    # While fewer credits than this remain, only the labeled snapshots and the props are pulled.
    reserve_credits: Annotated[int, Field(ge=0)]
    # A labeled game-line snapshot that was missed is bought from the historical endpoint if its day is
    # at most this many days back. 0 buys nothing back.
    buy_back_days: Annotated[int, Field(ge=0, le=30)]
    props: PropsSettings
    backfill: OddsBackfillSettings

    @model_validator(mode="after")
    def _in_order(self) -> "OddsSettings":
        if 60 % self.grid_every_minutes:
            raise ValueError("grid_every_minutes must divide an hour evenly, such as 15")
        if self.closing_minutes >= self.pre_tip_minutes:
            raise ValueError("closing_minutes must be less than pre_tip_minutes")
        if self.priced_after_minutes + self.pre_tip_minutes >= self.afternoon_before_tip_minutes:
            raise ValueError(
                "priced_after_minutes and pre_tip_minutes together must be less than "
                "afternoon_before_tip_minutes, so that an early game is priced before its pre-tip snapshot"
            )
        return self


Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
WEEKDAYS: tuple[Weekday, ...] = get_args(Weekday)


class ReferenceSettings(SettingsModel):
    """Reference data: the team rosters polled each morning, the files that change slowly, and how far
    back the backfill goes."""

    # The day of the week whose plan holds the files that change slowly: the list of every player, the
    # draft history, and the season's draft combine and season totals.
    weekly_on: Weekday
    # `swish collect backfill reference` fetches the team rosters and the season totals of every
    # finished season from this one on,
    history_from: Annotated[str, Field(pattern=_SEASON)]
    # and the draft combine from this one on.
    combine_from: Annotated[str, Field(pattern=_SEASON)]
    # The NBA's transaction log is pulled with the rosters each morning, and again at this Eastern time,
    # so that a move made during the day reaches the afternoon run.
    transactions_again_at: Annotated[str, Field(pattern=_CLOCK_TIME)]


class GapSettings(SettingsModel):
    """Game files that are missing or incomplete: how long they are asked for again, and when they are
    listed as gaps without a person."""

    # A file that is missing or incomplete is asked for once a day until it has been asked for on this
    # many different days. Still the same then, it is added to the list of known gaps.
    list_after_days: Annotated[int, Field(ge=2, le=60)]
    # At most this many files are asked for again in one day, the oldest games first, so that a long
    # time without collecting never becomes a burst of requests.
    recheck_at_most: Annotated[int, Field(ge=0, le=500)]
    # A file listed as unavailable is asked for again once this many days have passed since it was last
    # asked for, in case the NBA has repaired it,
    reask_after_days: Annotated[int, Field(ge=7, le=3660)]
    # and at most this many such files are asked for in one day.
    reask_at_most: Annotated[int, Field(ge=0, le=100)]


class CollectorsSettings(SettingsModel):
    """``config/collectors.toml``."""

    hosts: dict[str, HostSettings]
    daily: DailySettings
    timed: TimedSettings
    reference: ReferenceSettings
    gaps: GapSettings
    odds: OddsSettings


Lane = Literal["fetch", "react", "run", "bulk"]
LANES: tuple[Lane, ...] = ("fetch", "react", "run", "bulk")
_JOB_NAME = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?$"


class LaneSettings(SettingsModel):
    """One of the four lanes. A lane that works longer than its limit ends itself."""

    time_limit_seconds: Annotated[int, Field(ge=1, le=86400)]


class DailyJobsSettings(SettingsModel):
    """The rules every daily job shares."""

    # A job that failed is tried again after each of these waits, counted from when it failed. After
    # the last it is left for the next morning.
    retry_after_seconds: list[Annotated[float, Field(ge=0, le=86400)]] = [300.0, 900.0, 3600.0]
    # After days asleep, a daily job is run for each day it missed, oldest first, this far back.
    catch_up_days: Annotated[int, Field(ge=0, le=60)] = 7


class JobSettings(SettingsModel):
    """One job: the lane that runs it, when it is due, what it waits for, and its command."""

    lane: Lane
    # every_minute: each time cron starts the lane. daily: once for each day, from the time in `at`.
    due: Literal["every_minute", "daily"]
    # For a daily job, the Eastern time it is due, as HH:MM.
    at: Annotated[str, Field(pattern=_CLOCK_TIME)] | None = None
    # The swish command that does the work, as its words: ["collect", "daily"] is `swish collect daily`.
    command: Annotated[list[Annotated[str, Field(min_length=1)]], Field(min_length=1)]
    # For a daily job that runs once a week, the day it is due. Left out: every day.
    on: Weekday | None = None
    # Daily jobs that must have succeeded for the same day before this one starts.
    waits_for: list[str] = []
    # For a daily job: whether it is also run for the days it missed while the laptop was asleep. Off,
    # it is due for today only.
    catch_up: bool = True

    @model_validator(mode="after")
    def _fits_its_rule(self) -> "JobSettings":
        if self.due == "daily" and self.at is None:
            raise ValueError("a daily job needs `at`, the Eastern time it is due")
        if self.due == "every_minute" and (self.at is not None or self.waits_for or self.on is not None):
            raise ValueError("a job due every minute has no `at` and no `on`, and waits for nothing")
        if self.due == "every_minute" and not self.catch_up:
            raise ValueError("only a daily job can be kept from catching up")
        return self


def _design_lanes() -> dict[Lane, LaneSettings]:
    # The limits in the Scheduler tab, section "The four lanes".
    limits: dict[Lane, int] = {"fetch": 300, "react": 300, "run": 1200, "bulk": 10800}
    return {lane: LaneSettings(time_limit_seconds=limit) for lane, limit in limits.items()}


class LaptopSettings(SettingsModel):
    """When the laptop wakes, and how long it is then held awake."""

    # The one repeating wake macOS allows, in the laptop's own time zone. `swish doctor` checks that
    # it is set, and `swish cron install` prints the command that sets it.
    wake_at: Annotated[str, Field(pattern=_CLOCK_TIME)] = "05:55"
    # The fetch lane holds the laptop awake for this long after the wake, which carries it to the
    # morning chain and to the day's plan. On a game day the plan then holds it to the last tip.
    awake_after_wake_minutes: Annotated[int, Field(ge=0, le=240)] = 20
    # On a game day it is held this long past the last timed pull, for the closing snapshots to land.
    awake_after_last_pull_minutes: Annotated[int, Field(ge=0, le=240)] = 10
    # Daily jobs it stays awake for from the wake on, on every day, until each has had its turn. A daily
    # job that is due or waits to be tried again always holds it, named here or not.
    awake_for: list[str] = []


class AlertSettings(SettingsModel):
    """When a problem goes to the phone, and the limits the scheduler's own checks use."""

    # Nothing goes to the phone between these Eastern times. What is still open goes out with the
    # morning message.
    quiet_from: Annotated[str, Field(pattern=_CLOCK_TIME)] = "23:00"
    quiet_until: Annotated[str, Field(pattern=_CLOCK_TIME)] = "07:30"
    # At most this many messages reach the phone in an hour. When more problems are waiting, the last
    # of them gives the count.
    max_per_hour: Annotated[int, Field(ge=1, le=60)] = 3
    # A problem that is still open is sent again after this long.
    repeat_after_hours: Annotated[int, Field(ge=1, le=168)] = 24
    # A lane that cron hasn't started for this long has stopped.
    lane_stopped_minutes: Annotated[int, Field(ge=2, le=120)] = 5
    # A job due every minute that has only failed for this long is a problem.
    job_failing_minutes: Annotated[int, Field(ge=1, le=1440)] = 15
    # A host the collectors have left alone for this long is a problem.
    host_stopped_hours: Annotated[float, Field(gt=0, le=48)] = 3
    # No source answering for this long, on a game day, is a problem. It is sent as one alert.
    unreachable_minutes: Annotated[int, Field(ge=1, le=1440)] = 60
    min_free_gb: Annotated[int, Field(ge=1, le=1000)] = 20
    # The health summary warns when the newest copy of the archive in the backup is older than this.
    backup_old_hours: Annotated[int, Field(ge=1)] = 36
    # The game-day pulse to healthchecks.io: from this Eastern time to the last tip, this often.
    pulse_from: Annotated[str, Field(pattern=_CLOCK_TIME)] = "09:00"
    pulse_every_minutes: Annotated[int, Field(ge=1, le=60)] = 5
    # A news run's request that has waited this long past its time is a problem, and a scored run's
    # that has waited this long.
    queue_wait_minutes: Annotated[int, Field(ge=1, le=240)] = 15
    scored_wait_minutes: Annotated[int, Field(ge=1, le=240)] = 5


class TidySettings(SettingsModel):
    """What the weekly tidy step keeps, and how much of the archive it checks."""

    # A day's folder of job logs is deleted once it is this old.
    keep_logs_days: Annotated[int, Field(ge=1)] = 30
    # This many weekly exports are kept, here and in the backup.
    keep_exports: Annotated[int, Field(ge=1)] = 8
    # This many archive files are compared with their hashes each week.
    check_files: Annotated[int, Field(ge=0)] = 200
    # A what-if run's folder, and a draft override, is deleted once it is this many days old.
    keep_what_if_days: Annotated[int, Field(ge=1)] = 7
    # A news run's folder is deleted once it is this many days old and its game has been played or
    # run again. The three scored runs of a game are kept.
    keep_news_days: Annotated[int, Field(ge=1)] = 2


class RunsSettings(SettingsModel):
    """The run queue: the stage the live runs simulate at, and when a request is made, started and
    given up."""

    # The stage every live run simulates at: 1 the baseline, 2 the stint simulator, 3 the possession
    # simulator.
    stage: Literal[1, 2, 3] = 2
    # A change in what a game depends on asks for a run of the game if it tips within this many days.
    news_days: Annotated[int, Field(ge=0, le=7)] = 2
    # A scored run starts once the files pulled for its cutoff are read, and no later than this
    # many minutes after it.
    start_within_minutes: Annotated[int, Field(ge=0, le=60)] = 5
    # A scored run that hasn't started this many minutes after its cutoff is missed: it is left out
    # of live scoring, and a news run is made in its place.
    late_after_minutes: Annotated[int, Field(ge=1, le=120)] = 15
    # The projection job takes no new request once it has worked this long, so that the run it is on
    # ends before its lane's time limit. The next minute's start takes up what is left.
    stop_after_seconds: Annotated[int, Field(ge=1, le=86400)] = 900
    # The projection job plays this many games at once, each in a process of its own. With 1 it plays
    # them itself, one after the other.
    games_at_once: Annotated[int, Field(ge=1, le=16)] = 1
    # Around a scored cutoff a projection job with nothing to do waits this long for the cutoff's runs
    # to be asked for. Cron would start the next one only at the next minute.
    stand_by_seconds: Annotated[int, Field(ge=0, le=300)] = 0


def _stage_asked_for(command: list[str]) -> str | None:
    """The stage a job's command names with ``--stage 2`` or ``--stage=2``, or None if it names none."""
    for word, after in zip(command, [*command[1:], ""], strict=True):
        if word == "--stage":
            return after
        if word.startswith("--stage="):
            return word.removeprefix("--stage=")
    return None


class JobsSettings(SettingsModel):
    """``config/jobs.toml``: the four lanes and the scheduler's list of jobs."""

    lanes: dict[Lane, LaneSettings] = Field(default_factory=_design_lanes)
    laptop: LaptopSettings = LaptopSettings()
    alerts: AlertSettings = AlertSettings()
    tidy: TidySettings = TidySettings()
    runs: RunsSettings = RunsSettings()
    daily: DailyJobsSettings = DailyJobsSettings()
    # In the order the file lists them, which is the order a lane starts them in.
    jobs: dict[Annotated[str, Field(pattern=_JOB_NAME)], JobSettings] = {}

    @model_validator(mode="after")
    def _fit_together(self) -> "JobsSettings":
        missing = [lane for lane in LANES if lane not in self.lanes]
        if missing:
            raise ValueError(f"every lane needs a table under [lanes]; missing: {', '.join(missing)}")
        if self.runs.stop_after_seconds >= self.lanes["run"].time_limit_seconds:
            raise ValueError("runs.stop_after_seconds must be below the run lane's time limit")
        if self.runs.start_within_minutes >= self.runs.late_after_minutes:
            raise ValueError("runs.start_within_minutes must be below runs.late_after_minutes")
        for name in self.laptop.awake_for:
            if name not in self.jobs or self.jobs[name].due != "daily":
                raise ValueError(f"laptop.awake_for names {name}, which isn't a daily job")
        seen: set[str] = set()
        for name, job in self.jobs.items():
            for other in job.waits_for:
                if other not in self.jobs:
                    raise ValueError(f"{name} waits for {other}, which isn't a job")
                if other not in seen:
                    raise ValueError(f"{name} waits for {other}, which must be listed before it")
                if self.jobs[other].due != "daily":
                    raise ValueError(f"{name} waits for {other}, which isn't a daily job")
                if self.jobs[other].on not in (None, job.on):
                    raise ValueError(f"{name} waits for {other}, which runs only on {self.jobs[other].on}s")
                if job.catch_up and not self.jobs[other].catch_up:
                    raise ValueError(
                        f"{name} catches up on missed days and waits for {other}, which doesn't, so it "
                        "would wait for ever"
                    )
                if job.on and job.catch_up and not self.jobs[other].on and self.daily.catch_up_days < 6:
                    # It is due until its day comes round again, and what it waits for no longer would be.
                    raise ValueError(
                        f"{name} is due on {job.on}s and waits for {other}, which runs every day, so "
                        "daily.catch_up_days must be 6 or more"
                    )
            stage = _stage_asked_for(job.command)
            if stage is not None and stage != str(self.runs.stage):
                raise ValueError(
                    f"{name} is run with --stage {stage}, and runs.stage is {self.runs.stage}. The two "
                    "change together"
                )
            seen.add(name)
        return self


class ParserVersions(SettingsModel):
    """The version of each parser and builder. Raising one marks what it read for parsing again."""

    schedule: Annotated[int, Field(ge=1)] = 1
    reference: Annotated[int, Field(ge=1)] = 1
    transactions: Annotated[int, Field(ge=1)] = 1
    box_scores: Annotated[int, Field(ge=1)] = 1
    rotation: Annotated[int, Field(ge=1)] = 1
    events: Annotated[int, Field(ge=1)] = 1
    injury_reports: Annotated[int, Field(ge=1)] = 1
    referees: Annotated[int, Field(ge=1)] = 1
    lineups: Annotated[int, Field(ge=1)] = 1
    odds: Annotated[int, Field(ge=1)] = 1


class InjuryReportSettings(SettingsModel):
    """How the injury report parser runs."""

    # Processes that read a long work list of reports at once. One reads them in turn.
    workers: Annotated[int, Field(ge=1, le=32)] = 4


class OddsParserSettings(SettingsModel):
    """How the odds parser runs."""

    # Processes that read a long work list of responses at once. One reads them in turn.
    workers: Annotated[int, Field(ge=1, le=32)] = 4


class ParsersSettings(SettingsModel):
    """``config/parsers.toml``: the parser versions, and how the injury report and odds parsers run."""

    versions: ParserVersions = ParserVersions()
    injury_reports: InjuryReportSettings = InjuryReportSettings()
    odds: OddsParserSettings = OddsParserSettings()


# The models a feature can feed: the components of model.model_versions.
ModelComponent = Literal[
    "baseline",
    "availability",
    "minutes",
    "rotation",
    "possession",
    "lineup_effects",
    "state",
    "context",
    "spread",
    "reconciliation",
    "fitted_features",
    "pricer",
]
# A feature's letter and number in the catalog of the Features tab, such as C3 or P1.
_FEATURE_ID = r"^[A-IP][1-9][0-9]?$"
_SNAKE_NAME = r"^[a-z][a-z0-9_]*$"
_Words = Annotated[str, Field(min_length=1)]


class FeatureSettings(SettingsModel):
    """One feature of the catalog, as the registry declares it."""

    name: _Words
    # The stage it enters at: 1 the baseline, 2 the stint simulator, 3 the possession simulator.
    stage: Literal[1, 2, 3]
    # How it is computed, and which draw it informs with the direction its effect should have. The
    # purpose is written down before the feature is tested.
    definition: _Words
    purpose: _Words
    # The views of the feature builder's reader that its code reads. Reading any other stops the build.
    sources: Annotated[list[Annotated[str, Field(pattern=r"^known_[a-z0-9_]+$")]], Field(min_length=1)]
    # Its recency window in words, such as "Current" or "Two seasons",
    window: _Words
    # and, where its games are weighted by age, the number of games after which a game counts half.
    half_life_games: Annotated[float, Field(gt=0)] | None = None
    # The prior it shrinks toward, in words, and the number of opportunities at which the estimate is
    # half the player's own rate and half the prior.
    prior: _Words | None = None
    k: Annotated[float, Field(gt=0)] | None = None
    # The models that use it.
    models: Annotated[list[ModelComponent], Field(min_length=1)]
    # Raise by one whenever the code that computes it changes what it gives.
    version: Annotated[int, Field(ge=1)] = 1
    # Every feature starts as a candidate. A dropped feature stays declared and is no longer built.
    status: Literal["candidate", "kept", "dropped"] = "candidate"
    # Any further numbers its code is tuned by, each by the name the code asks for.
    tuned: dict[Annotated[str, Field(pattern=_SNAKE_NAME)], float] = {}


class FeaturesSettings(SettingsModel):
    """``config/features.toml``: the feature registry. Every feature is declared once here."""

    # What changed from the registry before. It is written beside the feature set in the database.
    description: _Words
    features: dict[Annotated[str, Field(pattern=_FEATURE_ID)], FeatureSettings] = {}


class Stage2Numbers(SettingsModel):
    """``[stage_2]`` of ``config/simulator.toml``: the settings stage 2 was signed off with, for each
    one stage 3's calibration set again or may."""

    rate_weight: Annotated[float, Field(ge=0, le=1)]
    pace_weight: Annotated[float, Field(ge=0, le=1)]
    reconcile_points_per_log_odds: Annotated[float, Field(gt=0)]
    reconcile_possessions_per_log_odds: float
    team_night_spread: Annotated[float, Field(ge=0)]
    game_pace_spread: Annotated[float, Field(ge=0, le=0.5)]
    game_night_spread: Annotated[float, Field(ge=0)]


class SimulatorSettings(SettingsModel):
    """``config/simulator.toml``: the seed every run's own seed is made from, how many games a run
    simulates and in what blocks, stage 1's starting value for the spread of a total, how many
    rosters stage 2 draws for a run, whether it sits a player for his fouls, the reconciliation's
    pilot, weights and conversions, the players' anchor, and the spreads of the team's night and
    the game's pace."""

    # A run's seed is worked out from this and the game's ID, so every run of a game shares it.
    base_seed: Annotated[int, Field(ge=0)] = 20261211
    # Simulations run in blocks of this many, each with random numbers of its own.
    block_size: Annotated[int, Field(ge=1)] = 2000
    # A live run and a sign-off backtest simulate this many games, and a screening backtest this many.
    sims: Annotated[int, Field(ge=1)] = 10000
    screening_sims: Annotated[int, Field(ge=1)] = 2000
    # How far a game's total falls from what the team anchors say, in points, where the game's
    # context doesn't give it. Stage 1 draws its scores this wide.
    total_spread: Annotated[float, Field(gt=0)] = 18.5
    # Stage 2 draws a run's rosters once, this many for each team, and each game plays one of them.
    roster_scenarios: Annotated[int, Field(ge=1)] = 64
    # The personal foul from which stage 2 may sit a player for his fouls (E6): 2 is the whole of
    # E6, 5 only his fifth, and 6 none, as a sixth puts him out. The templates, real rotations, hold
    # their own sits for earlier fouls, which a sit drawn in the game would count twice. A player
    # in foul trouble who stays on is careful whatever this says.
    foul_trouble_from: Annotated[int, Field(ge=2, le=6)] = 5
    # The reconciliation (S5): how many games the pilot plays to say what the run's own scoring and
    # pace are, how far the target is moved from them toward the team anchors' for the scoring rates
    # and for the pace, and what moving every attempt's log odds by 1 adds to a team's points for
    # each possession and, for both teams, to a team's possessions.
    reconcile_sims: Annotated[int, Field(ge=1)] = 1000
    rate_weight: Annotated[float, Field(ge=0, le=1)] = 0.5
    pace_weight: Annotated[float, Field(ge=0, le=1)] = 0.5
    reconcile_points_per_log_odds: Annotated[float, Field(gt=0)] = 0.44
    reconcile_possessions_per_log_odds: float = -6.0
    # The players' anchor: the share of a player's minutes and of his points held to the pilot's, the
    # rest to stage 1's line, and the count added to both sides of each of his ratios, so a player
    # with little in the pilot is barely moved.
    anchor_minutes_weight: Annotated[float, Field(ge=0, le=1)] = 0.5
    anchor_points_weight: Annotated[float, Field(ge=0, le=1)] = 0.5
    anchor_pseudo_count: Annotated[float, Field(gt=0)] = 3.0
    # Step 2.6b, drawn once for each simulated game: how far a team's night moves its scoring, in
    # points for each 100 possessions (one standard deviation), drawn for each team by itself, how far
    # the game's pace moves the length of every chance, as a share, and how far the game's night moves
    # the scoring of both teams together, in points for each 100 possessions. 0 draws none.
    team_night_spread: Annotated[float, Field(ge=0)] = 0.0
    game_pace_spread: Annotated[float, Field(ge=0, le=0.5)] = 0.0
    game_night_spread: Annotated[float, Field(ge=0)] = 0.0
    # How far a player's usage moves from one simulated game to the next, as the standard deviation of
    # the log of his usage strength, drawn for each player of each game. 0 draws none.
    usage_night_spread: Annotated[float, Field(ge=0, le=1)] = 0.0
    # The same for his rebounding shares.
    rebounding_night_spread: Annotated[float, Field(ge=0, le=1)] = 0.0
    # What stage 2 is played with in place of the numbers above, which are stage 3's. Without it the
    # two stages share them.
    stage_2: Stage2Numbers | None = None

    def at_stage(self, stage: int) -> "SimulatorSettings":
        """The settings a run at ``stage`` is played with: these, with stage 2's own numbers in place
        where there are some and the run is at stage 2."""
        if stage != 2 or self.stage_2 is None:
            return self
        return self.model_copy(update=self.stage_2.model_dump())


# How the vig is taken out of a book's two prices: in proportion to each, or by raising both to the
# power that makes them sum to one, which takes more of it from the long shot.
VigMethod = Literal["proportional", "power"]
_Share = Annotated[float, Field(ge=0, le=1)]


class PricingRules(SettingsModel):
    """The pricer's thresholds for one group of markets, game lines or player props. Each is a share
    of one, so 0.03 is 3 percentage points, or a number of points of a line."""

    # A book's market is dropped when its margin, its two implied probabilities' sum less one, is
    # above this.
    max_vig: _Share
    # With fewer books than this at the market's line, the market is thin and nothing is flagged.
    min_books: Annotated[int, Field(ge=1)] = 3
    # The vig method of the market probability that edges are measured against, where both are
    # stored: moneylines among the game lines, and every prop. Spreads and totals are always priced
    # in proportion. Build step P5 chose power for the moneylines, in config/pricer.toml; the props
    # keep proportional.
    vig_method: VigMethod = "proportional"
    # A bet is flagged when the blend of model and market at the best price's line beats the
    # price's break-even by this much, and by more than this many sampling errors of the blend: the
    # model's chance's, times the market's blend weight. A market with no blend weight isn't flagged.
    flag_edge: Annotated[float, Field(gt=0, lt=1)] = 0.03
    flag_sampling_errors: Annotated[float, Field(ge=0)] = 3.0
    # The model's own edge at the market's line above this holds the flag back as large_gap.
    large_gap: Annotated[float, Field(gt=0, lt=1)] = 0.08
    # A best price this much better than the market is marked off-market.
    off_market_gap: Annotated[float, Field(gt=0, lt=1)] = 0.03
    # The market has moved since the snapshot a run was priced against when its probability has moved
    # by more than this, or its line by this many points or more.
    moved_prob: Annotated[float, Field(gt=0, lt=1)] = 0.03
    moved_line: Annotated[float, Field(gt=0)] = 2.0


class PricerSettings(SettingsModel):
    """``config/pricer.toml``: how the pricer reads the market and when it flags a bet."""

    # A book's market is dropped when its last update is more than this many minutes older than the
    # snapshot.
    stale_minutes: Annotated[int, Field(ge=0)] = 15
    # How many times a book marked sharp in market.books counts in the market probability's median.
    sharp_weight: Annotated[float, Field(ge=1, le=10)] = 1.0
    # A morning or afternoon run is priced against the snapshot made this many minutes after its
    # cutoff, and that pricing decides its flags.
    price_lag_minutes: Annotated[int, Field(ge=0, le=120)] = 15
    # Where no pull was made for that time, or it was missed, the first pull at most this many minutes
    # after it stands in. Kept below the 30 minutes between two cutoffs' props pulls.
    stand_in_minutes: Annotated[int, Field(ge=0, le=25)] = 15
    # A game line is priced at every half point within this many points of the market's line, or of
    # the model's fair line where there are no odds.
    line_range: Annotated[float, Field(ge=0, le=30)] = 6.0
    # A player's statistic is marked as having two peaks when an uncertain teammate's availability
    # moves its average by more than this many of its standard deviations. A teammate is uncertain
    # when he is in uniform in more than ``uncertain_from`` and less than ``uncertain_to`` of the
    # simulated games, and each side of the split needs ``bimodal_min_games`` of the player's.
    bimodal_shift: Annotated[float, Field(gt=0)] = 0.5
    uncertain_from: _Share = 0.05
    uncertain_to: _Share = 0.95
    bimodal_min_games: Annotated[int, Field(ge=1)] = 100
    # The first day whose live flags were made by the rule and the thresholds as they are now. The
    # bets of the live days before it are another rule's, and are left out of every live day
    # scored as one. Without it every live day counts.
    live_test_from: date | None = None
    game_lines: PricingRules = PricingRules(max_vig=0.12)
    props: PricingRules = PricingRules(max_vig=0.15, moved_line=1.0, large_gap=0.30)
    # The blend's weight on the model, by market key: logit(blend) = w * logit(model) + (1 - w) *
    # logit(market). A market without one has no blend, and no flag. The backtest's market weight
    # test fits them.
    blend: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")], _Share] = {}
    # The same for the runs of stage 2, where ``blend`` is stage 3's. Stage 1's runs, which had none of
    # their own, were priced with them too. Without it every stage shares one.
    blend_stage_2: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")], _Share] | None = None

    def at_stage(self, stage: int) -> "PricerSettings":
        """The settings a run made at ``stage`` is priced with: these, with stage 2's own blend in
        place where there is one and the run is at stage 2 or stage 1."""
        if stage > 2 or self.blend_stage_2 is None:
            return self
        return self.model_copy(update={"blend": self.blend_stage_2})

    @model_validator(mode="after")
    def _uncertain_in_order(self) -> "PricerSettings":
        if self.uncertain_from >= self.uncertain_to:
            raise ValueError("uncertain_from must be below uncertain_to")
        return self


class Settings(SettingsModel):
    """Every setting. ``local`` is the outside file; each other field is ``config/<field>.toml``.

    A component adds its settings by adding its model here as a field named after its file.
    """

    local: LocalSettings = LocalSettings()
    collectors: CollectorsSettings
    # Its file must exist like any other. The default only spares a test that builds Settings by hand.
    jobs: JobsSettings = JobsSettings()
    parsers: ParsersSettings = ParsersSettings()
    features: FeaturesSettings = FeaturesSettings(description="No features yet.")
    simulator: SimulatorSettings = SimulatorSettings()
    pricer: PricerSettings = PricerSettings()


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
            elif os.path.lexists(file):
                problems.append(f"{file}: is not a file, or is a link to one that isn't there.")
                unread.add(name)
            continue
        try:
            raw[name] = tomllib.loads(file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
            problems.append(f"{file}: can't be read as TOML: {error}")
            unread.add(name)

    known = {file.name for name, file in files.items() if name != _LOCAL} | {EXAMPLE_FILE}
    if paths.config_dir.is_dir():
        for file in sorted(paths.config_dir.glob("*.toml")):
            if file.name == paths.settings_file.name:
                problems.append(
                    f"{file}: the file with the keys belongs outside the repository, at "
                    f"{paths.settings_file}. Move it there, so that it is never committed."
                )
            elif file.name not in known:
                problems.append(f"{file}: not a settings file swish knows.")

    try:
        settings = model.model_validate(raw)
    except ValidationError as error:
        # Only the place and the reason are reported. The value is left out, because it may be a key.
        for detail in error.errors(include_input=False, include_url=False):
            if not detail["loc"]:
                problems.append(f"The settings files don't fit together: {detail['msg']}.")
                continue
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
