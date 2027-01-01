"""Where everything sits on disk. No other module in swish joins folder names together."""

import os
import sys
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path

from swish.common.environment import ENV_VARIABLE, Environment, current_environment
from swish.common.errors import StartupError, WrongEnvironmentError

HOME_VARIABLE = "SWISH_HOME"
DEFAULT_HOME = Path("~/projects/NBA_SIM")
WORKING_CLONE = "swish_sim"
LIVE_COPY = "swish_sim_live"
DATABASE_FILE = "swish.duckdb"

# The folders inside data/live and data/dev, as the Repository layout tab lists them.
DATA_FOLDERS = (
    "db",
    "archive",
    "plans",
    "models",
    "features",
    "contexts",
    "runs",
    "backtests",
    "exports",
    "state",
    "logs",
)

# A Mac's disk takes DATA/live and data/live for the same folder, however it was first written.
_ANY_CASE = sys.platform == "darwin"


def _parts(path: Path) -> tuple[str, ...]:
    """A path's folder names, in a form in which two names for one folder are equal."""
    if not _ANY_CASE:
        return path.parts
    return tuple(unicodedata.normalize("NFC", part).casefold() for part in path.parts)


def _on_disk(path: Path) -> tuple[int, int] | None:
    """What the disk knows a file or folder by, whatever its name. None if it isn't there."""
    try:
        found = path.stat()
    except OSError:
        return None
    return found.st_dev, found.st_ino


def is_within(path: Path, folder: Path) -> bool:
    """Whether ``path`` is ``folder`` or something below it, however either is written.

    Symbolic links and ``..`` are followed first. Neither has to exist. On a Mac capital letters make no
    difference, and where the folder exists it is also known by more than its name.
    """
    path, folder = path.expanduser().resolve(), folder.expanduser().resolve()
    outer = _parts(folder)
    if _parts(path)[: len(outer)] == outer:
        return True
    known = _on_disk(folder)
    return known is not None and any(_on_disk(each) == known for each in (path, *path.parents))


def is_same_folder(one: Path, other: Path) -> bool:
    """Whether two paths lead to the same folder, however they are written."""
    return is_within(one, other) and is_within(other, one)


def user_home(environ: Mapping[str, str]) -> Path:
    """The user's home directory, which ``~`` stands for."""
    return Path(environ["HOME"]) if environ.get("HOME") else Path.home()


@dataclass(frozen=True)
class Paths:
    """Every path swish uses, for one environment.

    ``home`` is the NBA_SIM folder and ``checkout`` is the copy of the repository this code runs from.
    ``read_only`` marks the paths of another environment, which a program may read and never write.
    """

    environment: Environment
    home: Path
    checkout: Path
    read_only: bool = False

    # The home folder.

    @property
    def working_clone(self) -> Path:
        return self.home / WORKING_CLONE

    @property
    def live_copy(self) -> Path:
        return self.home / LIVE_COPY

    @property
    def live_hold_file(self) -> Path:
        """While this file exists, nothing starts from the live copy.

        The deploy command makes it before it moves the live copy to a new commit and removes it once the
        live copy is ready. It sits beside the live copy, where a person wondering why nothing runs sees it.
        """
        return self.home / f"{LIVE_COPY}.hold"

    @property
    def deploy_lock_file(self) -> Path:
        """The file a deploy locks while it works, so two never move the live copy together."""
        return self.live_copy / ".git" / "swish_deploy.lock"

    @property
    def settings_dir(self) -> Path:
        return self.home / "settings"

    @property
    def settings_file(self) -> Path:
        """The outside settings file: keys and this Mac's own settings. Never in git."""
        return self.settings_dir / "config.toml"

    # The data, which is separate for each environment.

    @property
    def data_root(self) -> Path:
        """The folder that holds every environment's data folder."""
        return self.home / "data"

    @property
    def data(self) -> Path:
        """This environment's data folder. Everything a program writes goes below it."""
        return self.data_root / self.environment.value

    @property
    def data_folders(self) -> tuple[Path, ...]:
        return tuple(self.data / name for name in DATA_FOLDERS)

    @property
    def db(self) -> Path:
        return self.data / "db"

    @property
    def database_file(self) -> Path:
        return self.db / DATABASE_FILE

    @property
    def database_lock_file(self) -> Path:
        """The file a program locks before it opens the database, so programs take turns.

        The program that holds it writes its name inside, for a program that waits long to report.
        """
        return self.db / f"{DATABASE_FILE}.lock"

    @property
    def database_working_file(self) -> Path:
        """The working copy of the database, which long readers open read-only. It is replaced whole."""
        return self.db / "swish.working.duckdb"

    def database_snapshot_file(self, pid: int, number: int) -> Path:
        """One reader's own copy of the database, which is there only while it is read. It is named after
        the program that made it, with a number for each it makes."""
        return self.db / f"swish.snapshot.{pid}.{number}.duckdb"

    def database_visits_file(self, day: date) -> Path:
        """The day's long waits for the database and slow visits to it, a line for each."""
        return self.logs / day.isoformat() / "database.jsonl"

    @property
    def database_view_file(self) -> Path:
        """The copy of the database that `swish db view` shows. It exists only while a viewer is open."""
        return self.db / "swish.view.duckdb"

    @property
    def database_view_lock_file(self) -> Path:
        """The file a viewer locks, so one viewer is open at a time."""
        return self.db / "swish.view.duckdb.lock"

    @property
    def archive(self) -> Path:
        """This environment's own archive, where its collectors save. In dev it is only a scratch space."""
        return self.data / "archive"

    @property
    def keeps_the_record(self) -> bool:
        """Whether this environment's own archive is the archive of record, which databases are built
        from. Live's is. Dev's is a scratch space for trying collectors, and dev reads live's. A test
        keeps its own."""
        return self.environment is not Environment.DEV

    def of_record(self) -> "Paths":
        """The paths whose ``archive`` is the archive of record: these paths themselves, or in dev the
        live environment's, for reading only."""
        return self if self.keeps_the_record else self.for_reading(Environment.LIVE)

    # The raw archive. Its folders for sources, endpoints, seasons and dates are laid out by
    # swish.archive.layout; the folders and files below are the archive's own bookkeeping.

    @property
    def archive_rejected(self) -> Path:
        """Files a collector's check turned down, kept for inspection in the same layout as the rest."""
        return self.archive / "_rejected"

    @property
    def archive_staging(self) -> Path:
        """Where a file is written in full before it appears in the archive under its own name."""
        return self.archive / "_staging"

    @property
    def archive_pending(self) -> Path:
        """One link for each companion file that the manifest hasn't loaded yet."""
        return self.archive / "_pending"

    @property
    def archive_file_id_file(self) -> Path:
        """The next file ID to hand out."""
        return self.archive / "_next_file_id"

    @property
    def archive_lock_file(self) -> Path:
        """The file a program locks while it takes a file ID, so two programs never take the same one."""
        return self.archive / "_lock"

    @property
    def archive_imports(self) -> Path:
        """The record of each import from another environment's archive: one line for each file, which
        pairs its ID there with its ID here."""
        return self.archive / "_imports"

    def archive_import_record(self, source: Environment) -> Path:
        """The record of the files imported from ``source``'s archive."""
        return self.archive_imports / f"from_{source.value}.jsonl"

    @property
    def archive_listed_gaps_file(self) -> Path:
        """The game files swish has listed as gaps by itself, one line for each time one was listed or
        taken off again. It sits in the archive because it says what the archive's files are worth."""
        return self.archive / "_listed_gaps.jsonl"

    @property
    def archive_import_lock_file(self) -> Path:
        """The file an import locks while it works, so two imports never run together."""
        return self.state / "archive_import.lock"

    @property
    def archive_readme(self) -> Path:
        """A short note for a person browsing the archive by hand."""
        return self.archive / "README.txt"

    @property
    def plans(self) -> Path:
        return self.data / "plans"

    def plan_file(self, day: date) -> Path:
        """The plan of one day's pulls."""
        return self.plans / f"{day.isoformat()}.json"

    def attempts_file(self, day: date) -> Path:
        """What happened each time one of that day's pulls was tried, one line for each try."""
        return self.plans / f"{day.isoformat()}.attempts.jsonl"

    @property
    def plans_pull_id_file(self) -> Path:
        """The next pull ID to hand out."""
        return self.plans / "_next_pull_id"

    @property
    def plans_loaded_file(self) -> Path:
        """How each day's plan and record of tries stood when the pull log was last loaded from them."""
        return self.plans / "_loaded"

    @property
    def plans_lock_file(self) -> Path:
        """The file a program locks while it writes a plan, so two programs never take the same pull ID."""
        return self.plans / "_lock"

    @property
    def models(self) -> Path:
        return self.data / "models"

    def league_rates_file(self, season: int, season_type: str) -> Path:
        """The league's rates counted from one season's games of one type, kept for the live runs."""
        return self.models / "league_rates" / f"{season}.{season_type}.json"

    @property
    def features(self) -> Path:
        """The feature cache: one folder for each feature set."""
        return self.data / "features"

    def feature_set_folder(self, feature_set_id: str) -> Path:
        """The cached feature files of one feature set."""
        return self.features / feature_set_id

    def feature_file(
        self, feature_set_id: str, season: int, game_id: str, cutoff: datetime, stage: int
    ) -> Path:
        """The features of one game as they stood at one cutoff, built for one stage."""
        moment = cutoff.astimezone(UTC)
        stamp = moment.strftime("%Y%m%dT%H%M%S") + (
            f".{moment.microsecond:06d}" if moment.microsecond else ""
        )
        name = f"{stamp}Z.stage{stage}.parquet"
        return self.feature_set_folder(feature_set_id) / str(season) / game_id / name

    def table_file(self, feature_set_id: str, feature: str, name: str, digest: str) -> Path:
        """One table a feature fitted across the league, which the games of its week share. The
        folder is beside the seasons' and the file is named by what the table holds."""
        return self.feature_set_folder(feature_set_id) / "tables" / f"{feature}.{name}.{digest[:32]}.pickle"

    @property
    def contexts(self) -> Path:
        return self.data / "contexts"

    @property
    def runs(self) -> Path:
        return self.data / "runs"

    def run_folder(self, game_id: str, run_id: str) -> Path:
        """The files of one simulation run: its simulated games and its record."""
        return self.runs / game_id / run_id

    @property
    def backtests(self) -> Path:
        return self.data / "backtests"

    @property
    def exports(self) -> Path:
        return self.data / "exports"

    @property
    def state(self) -> Path:
        return self.data / "state"

    @property
    def running(self) -> Path:
        """One file for each live program that is running, which it keeps locked until it ends."""
        return self.state / "running"

    @property
    def lanes(self) -> Path:
        """Each lane's lock, its heartbeat and its pause mark."""
        return self.state / "lanes"

    def lane_lock_file(self, lane: str) -> Path:
        """The file a lane locks while it works, so a second start of that lane ends at once."""
        return self.lanes / f"{lane}.lock"

    def lane_heartbeat_file(self, lane: str) -> Path:
        """When cron last started a lane, which is how the other lanes know it is alive."""
        return self.lanes / f"{lane}.heartbeat.json"

    def lane_pause_file(self, lane: str) -> Path:
        """While this file exists, the lane starts each minute and does no work."""
        return self.lanes / f"{lane}.paused"

    @property
    def job_runs(self) -> Path:
        """The run log as the lanes write it: plain files, which the database's copy is loaded from."""
        return self.state / "job_runs"

    def job_runs_file(self, day: date, lane: str) -> Path:
        """The runs one lane started on one Eastern day, a line for each start and each finish."""
        return self.job_runs / f"{day.isoformat()}.{lane}.jsonl"

    @property
    def job_runs_id_file(self) -> Path:
        """The next run ID to hand out."""
        return self.job_runs / "_next_run_id"

    @property
    def job_runs_first_day_file(self) -> Path:
        """The day the lanes first started here. No daily job is caught up for a day before it."""
        return self.job_runs / "_first_day"

    @property
    def job_runs_loaded_file(self) -> Path:
        """How much of each run log file the database's copy already holds."""
        return self.job_runs / "_loaded.json"

    @property
    def job_runs_lock_file(self) -> Path:
        """The file a lane locks while it takes a run ID, so two lanes never take the same one."""
        return self.job_runs / "_lock"

    @property
    def alerts_file(self) -> Path:
        """Every problem the watch job has found that is open or closed lately, and what was sent."""
        return self.state / "alerts" / "alerts.json"

    @property
    def alerts_lock_file(self) -> Path:
        """The file a program locks while it changes the alerts file."""
        return self.state / "alerts" / "_lock"

    def messages_file(self, day: date) -> Path:
        """Every message made for the phone on one Eastern day, and whether it went out."""
        return self.logs / day.isoformat() / "messages.jsonl"

    def health_file(self, day: date) -> Path:
        """One day's health summary, which the database's copy is loaded from."""
        return self.state / "health" / f"{day.isoformat()}.json"

    @property
    def drift_file(self) -> Path:
        """The live results of the last 30 days and whether they have drifted, as the morning's scoring
        left them. The health summary and the Performance page read it, so neither works it out again."""
        return self.state / "drift.json"

    @property
    def pulse_file(self) -> Path:
        """When the outside watcher last got each signal, and whether the game-day check is paused."""
        return self.state / "pulse.json"

    @property
    def pulse_lock_file(self) -> Path:
        """The file a program locks while it changes the pulse file, since two lanes write to it."""
        return self.state / "pulse.lock"

    @property
    def backup_state_file(self) -> Path:
        """When the archive was last copied to the backup, and when the last weekly export went."""
        return self.state / "backup.json"

    def job_log_file(self, day: date, job_name: str, run_id: int) -> Path:
        """Everything one run of a job printed, with the full error if it failed."""
        return self.logs / day.isoformat() / f"{job_name}-{run_id}.log"

    @property
    def host_state(self) -> Path:
        """One lock file and one state file for each host the collectors call."""
        return self.state / "hosts"

    @property
    def timed_run_lock_file(self) -> Path:
        """The file a timed run locks while it works, so two never fetch the same pulls together."""
        return self.state / "timed_run.lock"

    @property
    def odds_credits_file(self) -> Path:
        """The Odds API's last word on how many credits are used and how many remain."""
        return self.state / "odds_credits.json"

    @property
    def odds_credits_lock_file(self) -> Path:
        """The file a program locks while it records the credits, so an older count never replaces a
        newer one."""
        return self.state / "odds_credits.lock"

    def backfill_lock_file(self, name: str) -> Path:
        """The file a backfill locks while it runs, so that two of the same kind never run at once."""
        return self.state / f"{name}_backfill.lock"

    @property
    def parse_failures_file(self) -> Path:
        """The files fetched lately that a parser couldn't read, as the parsers last counted them."""
        return self.state / "parse_failures.json"

    @property
    def request_runs_file(self) -> Path:
        """What the request_runs job last saw of each upcoming game: its injury report, its lineups,
        its referees and its place in the schedule, so that the next minute can tell what changed."""
        return self.state / "request_runs.json"

    @property
    def run_queue_file(self) -> Path:
        """The run queue as it last stood: what waits, and today's requests that were missed or
        failed. The watch job and `swish status` read it, so neither opens the database."""
        return self.state / "run_queue.json"

    @property
    def run_queue_lock_file(self) -> Path:
        """The file the projection job locks while it works through the queue, so two never do."""
        return self.state / "run_queue.lock"

    @property
    def odds_backfill_log(self) -> Path:
        """The asks of the odds backfill that The Odds API answered without anything to save, one to a
        line, so that a later run doesn't ask them again."""
        return self.state / "odds_backfill.jsonl"

    @property
    def injury_backfill_log(self) -> Path:
        """The past injury reports the NBA said it doesn't have, one to a line, so that a later run of
        the backfill doesn't ask for them again."""
        return self.state / "injury_backfill.jsonl"

    def host_lock_file(self, host: str) -> Path:
        """The file a program locks while it calls ``host``, so two programs never call it together."""
        return self.host_state / f"{host}.lock"

    def host_state_file(self, host: str) -> Path:
        """When ``host`` was last called, and whether it has been stopped after failures."""
        return self.host_state / f"{host}.json"

    @property
    def logs(self) -> Path:
        return self.data / "logs"

    # The checkout, which the code reads and never writes.

    @property
    def config_dir(self) -> Path:
        return self.checkout / "config"

    @property
    def migrations_dir(self) -> Path:
        return self.checkout / "database" / "migrations"

    @property
    def seeds_dir(self) -> Path:
        return self.checkout / "database" / "seeds"

    @property
    def data_dictionary_file(self) -> Path:
        return self.checkout / "database" / "data_dictionary.toml"

    @property
    def corrections_file(self) -> Path:
        """The corrections kept by hand for single games, which the games loader reads."""
        return self.checkout / "database" / "corrections.toml"

    def writable(self, target: Path) -> Path:
        """Return ``target`` if this environment may write there, and raise if it may not.

        A program writes data only below its own environment's data folder. Symbolic links and ``..``
        are followed first, so a link from data/dev into data/live doesn't get around the rule, and nor
        does another way to write the same folder's name. Everything that writes a file calls this.
        """
        if self.read_only:
            raise WrongEnvironmentError(
                f"These are the {self.environment.value} environment's paths as another environment "
                f"reads them, so nothing may be written through them: {target}."
            )
        others = [self.data_root / env.value for env in Environment if env is not self.environment]
        for other in others:
            if is_within(target, other):
                raise WrongEnvironmentError(
                    f"A program in the {self.environment.value} environment can't write to {target}, "
                    f"which is under {other}."
                )
        if is_within(target, self.data_root) and not is_within(target, self.data):
            raise WrongEnvironmentError(
                f"A program in the {self.environment.value} environment can't write to {target}. "
                f"It writes data only below {self.data}."
            )
        return target

    def for_reading(self, environment: Environment) -> "Paths":
        """Another environment's paths, to read its data. Nothing can be written through them.

        Development reads the live archive this way, and the deploy command reads the live database
        to rehearse a migration on a copy. Paths that are for reading only stay so, whichever
        environment is asked for: no second call gives back the right to write.
        """
        read_only = self.read_only or environment is not self.environment
        return replace(self, environment=environment, read_only=read_only)


def find_checkout() -> Path:
    """The copy of the repository this code runs from. The package is always installed from one."""
    checkout = Path(__file__).resolve().parents[3]
    if not (checkout / "pyproject.toml").is_file():
        raise StartupError(
            f"swish isn't running from a checkout of the repository: {checkout} has no pyproject.toml. "
            "Run `uv sync` inside the checkout."
        )
    return checkout


def resolve_paths(environ: Mapping[str, str] | None = None) -> Paths:
    """Work out the environment and every path from SWISH_ENV and SWISH_HOME."""
    environ = os.environ if environ is None else environ
    environment = current_environment(environ)
    home_value = environ.get(HOME_VARIABLE, "")
    if environment is Environment.TEST and not home_value:
        raise StartupError(
            f"{ENV_VARIABLE}=test needs {HOME_VARIABLE} set to a temporary folder, "
            "so a test can never write under the real home folder."
        )
    home = Path(home_value) if home_value else DEFAULT_HOME
    if home.parts[:1] == ("~",):
        home = user_home(environ).joinpath(*home.parts[1:])
    home = home.expanduser()
    if not home.is_absolute():
        raise StartupError(f'{HOME_VARIABLE} is "{home_value}". It must be a full path.')
    return Paths(environment=environment, home=home, checkout=find_checkout())
