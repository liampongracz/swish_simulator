"""The archive writer saves each response once, whole, with its companion, and never overwrites."""

import gzip
import json
import os
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from swish.archive import (
    Archive,
    ArchiveError,
    Pull,
    Reply,
    Saved,
    Unchanged,
    companion_files,
    content_hash,
    problem_with,
    read_companion,
    read_content,
)
from swish.archive.writer import highest_file_id
from swish.common import Environment, WrongEnvironmentError
from tests.archive.helpers import GAME_DAY, GAME_ID, game_pull, json_reply, lineups_pull
from tests.helpers import REPO_ROOT, FakeClock, repo_paths


def saved(result: Saved | Unchanged) -> Saved:
    assert isinstance(result, Saved)
    return result


def test_a_response_is_saved_compressed_under_its_folder_with_a_companion(home: Path) -> None:
    paths = repo_paths(home)
    reply = json_reply({"game": {"gameId": GAME_ID, "homeTeam": "PHI"}}, headers={"X-Requests-Used": "3"})
    result = saved(Archive(paths, FakeClock(), written_by="abc1234").save(game_pull(pull_id=7), reply))

    folder = paths.archive / "nba_stats" / "boxscoretraditionalv3" / "2025-26" / "2025-11-18"
    assert result.file == folder / "BOS-at-PHI_0022500123_20251119T110512Z.json.gz"
    assert result.companion_file == folder / "BOS-at-PHI_0022500123_20251119T110512Z.json.gz.meta.json"
    # The content is exactly what arrived, and any tool that reads gzip can read it.
    assert gzip.decompress(result.file.read_bytes()) == reply.content
    assert read_content(paths, result.companion) == reply.content

    on_disk = json.loads(result.companion_file.read_text())
    assert on_disk == {
        "version": 1,
        "file_id": 1,
        "path": result.file.relative_to(paths.archive).as_posix(),
        "source": "nba_stats",
        "endpoint": "boxscoretraditionalv3",
        "params": {"GameID": GAME_ID},
        "url": None,
        "season": "2025-26",
        "game_date": "2025-11-18",
        "game_id": GAME_ID,
        "label": "BOS-at-PHI_0022500123",
        "fetched_at": "2025-11-19T11:05:12Z",
        "slot_at": None,
        "reason": "scheduled",
        "is_backfill": False,
        "pull_id": 7,
        "http_status": 200,
        "headers": {"x-requests-used": "3"},
        "content_hash": content_hash(reply.content),
        "content_bytes": len(reply.content),
        "compression": "gzip",
        "rejected": None,
        "written_by": "abc1234",
    }
    assert read_companion(result.companion_file) == result.companion


def test_files_are_read_only_and_a_note_explains_the_folder(home: Path) -> None:
    paths = repo_paths(home)
    result = saved(Archive(paths, FakeClock()).save(game_pull(), json_reply()))
    for file in (result.file, result.companion_file):
        assert stat.S_IMODE(file.stat().st_mode) == 0o444
    assert "<source>/<endpoint>/<season>/<date>/" in paths.archive_readme.read_text()
    # Nothing is left behind in the staging folder.
    assert list(paths.archive_staging.iterdir()) == []


def test_a_pdf_is_stored_as_it_arrived(home: Path) -> None:
    paths = repo_paths(home)
    pull = Pull(
        source="nba_injury",
        endpoint="injury_report",
        params={"report": "2025-11-18_05_15PM"},
        season="2025-26",
        game_date=GAME_DAY,
        label="report-0515PM",
    )
    content = b"%PDF-1.7\n" + bytes(range(256)) * 20
    result = saved(Archive(paths, FakeClock()).save(pull, Reply(content, "pdf", 200)))
    assert result.file.name == "report-0515PM_20251119T110512Z.pdf"
    assert result.file.read_bytes() == content
    assert result.companion.compression == "none"
    assert problem_with(paths, result.companion) is None


def test_a_repeat_pull_is_a_new_file_and_nothing_is_overwritten(home: Path) -> None:
    paths = repo_paths(home)
    clock = FakeClock()
    archive = Archive(paths, clock)
    first = saved(archive.save(game_pull(), json_reply({"version": 1})))
    # The same second: the second file gets a name of its own.
    second = saved(archive.save(game_pull(), json_reply({"version": 2})))
    clock.advance(48 * 3600)
    third = saved(archive.save(game_pull(reason="repull"), json_reply({"version": 3})))

    assert [first.file.name, second.file.name, third.file.name] == [
        "BOS-at-PHI_0022500123_20251119T110512Z.json.gz",
        "BOS-at-PHI_0022500123_20251119T110512Z-2.json.gz",
        "BOS-at-PHI_0022500123_20251121T110512Z.json.gz",
    ]
    # Every pull of the game sits in the one folder, and each still holds what it held.
    assert {first.file.parent, second.file.parent, third.file.parent} == {first.file.parent}
    assert [
        json.loads(read_content(paths, each.companion))["version"] for each in (first, second, third)
    ] == [
        1,
        2,
        3,
    ]
    assert [each.companion.file_id for each in (first, second, third)] == [1, 2, 3]


def test_a_polled_page_is_saved_only_when_it_changes(home: Path) -> None:
    paths = repo_paths(home)
    clock = FakeClock()
    archive = Archive(paths, clock)
    expected = json_reply({"games": [{"starters": "expected"}]})
    first = saved(archive.save(lineups_pull(), expected, only_if_changed=True))
    clock.advance(300)
    again = archive.save(lineups_pull(), expected, only_if_changed=True)
    assert isinstance(again, Unchanged)
    assert again.same_as == first.companion
    clock.advance(300)
    confirmed = json_reply({"games": [{"starters": "confirmed"}]})
    changed = saved(archive.save(lineups_pull(), confirmed, only_if_changed=True))
    assert changed.companion.file_id == 2
    # Going back to an earlier version is a change too, because it differs from the last saved copy.
    clock.advance(300)
    assert isinstance(archive.save(lineups_pull(), expected, only_if_changed=True), Saved)
    assert len(list(companion_files(paths))) == 3


def test_a_polled_page_whose_file_was_deleted_is_saved_again(home: Path) -> None:
    clock = FakeClock()
    archive = Archive(repo_paths(home), clock)
    first = saved(archive.save(lineups_pull(), json_reply({"games": []}), only_if_changed=True))
    first.file.unlink()
    clock.advance(60)

    again = saved(archive.save(lineups_pull(), json_reply({"games": []}), only_if_changed=True))

    assert again.file.is_file()
    assert archive.save(lineups_pull(), json_reply({"games": []}), only_if_changed=True) == Unchanged(
        again.companion
    )


def test_a_response_that_was_turned_down_is_kept_even_if_it_has_not_changed(home: Path) -> None:
    archive = Archive(repo_paths(home), FakeClock())
    first, second = (
        saved(archive.save(lineups_pull(), json_reply({}), only_if_changed=True, rejected="it is empty"))
        for _ in range(2)
    )
    assert first.file != second.file and second.file.is_file()


def test_a_different_request_in_the_same_folder_is_not_the_same_page(home: Path) -> None:
    paths = repo_paths(home)
    archive = Archive(paths, FakeClock())
    reply = json_reply({"same": "content"})
    assert isinstance(archive.save(game_pull("gamerotation"), reply, only_if_changed=True), Saved)
    other_game = game_pull("gamerotation", params={"GameID": "0022500124"}, game_id="0022500124", label=None)
    assert isinstance(archive.save(other_game, reply, only_if_changed=True), Saved)


def test_a_rejected_response_is_kept_apart_for_inspection(home: Path) -> None:
    paths = repo_paths(home)
    archive = Archive(paths, FakeClock())
    cut_short = Reply(b'{"game": ', "json", 200)
    result = saved(archive.save(game_pull("playbyplay"), cut_short, rejected="not valid JSON"))
    assert result.file.relative_to(paths.archive).as_posix() == (
        "_rejected/nba_stats/playbyplay/2025-26/2025-11-18/BOS-at-PHI_0022500123_20251119T110512Z.json.gz"
    )
    assert result.companion.rejected == "not valid JSON"
    assert read_content(paths, result.companion) == cut_short.content
    # The folder of good files for that endpoint has nothing in it.
    assert not (paths.archive / "nba_stats" / "playbyplay").exists()


def test_the_fetch_time_can_come_from_the_collector(home: Path) -> None:
    paths = repo_paths(home)
    arrived = datetime(2025, 11, 19, 0, 4, 59, 250000, tzinfo=UTC)
    result = saved(Archive(paths, FakeClock()).save(game_pull(), json_reply(fetched_at=arrived)))
    assert result.companion.fetched_at == arrived
    assert result.file.name == "BOS-at-PHI_0022500123_20251119T000459Z.json.gz"


def test_a_key_is_never_written_to_a_companion_file(home: Path) -> None:
    paths = repo_paths(home)
    archive = Archive(paths, FakeClock())
    with pytest.raises(ArchiveError, match="carries a key in the parameter apiKey"):
        archive.save(Pull("odds_api", "odds", {"apiKey": "x", "regions": "us"}), json_reply())
    with pytest.raises(ArchiveError, match="carries a key in the address"):
        archive.save(Pull("odds_api", "odds", url="https://example.com/v4/odds?apiKey=x"), json_reply())
    assert list(companion_files(paths)) == []


@pytest.mark.parametrize(
    ("params", "where"),
    [
        ({"key": "hunter2"}, "the parameter key"),
        ({"access_key": "hunter2"}, "the parameter access_key"),
        ({"Cookie": "hunter2"}, "the parameter Cookie"),
        ({"filters": {"auth": [{"token": "hunter2"}]}}, "the parameter filters auth token"),
        ({"next": "/v4/odds?regions=us&apiKey=hunter2"}, "the value of the parameter next"),
        ({"pages": ["/a", ("/b?key=hunter2",)]}, "the value of the parameter pages"),
        ({"sent": {"as": "Bearer hunter2"}}, "the value of the parameter sent as"),
        ({"body": '{"password": "hunter2"}'}, "the value of the parameter body"),
    ],
)
def test_a_key_is_found_wherever_in_the_request_it_is(
    home: Path, params: dict[str, object], where: str
) -> None:
    paths = repo_paths(home)
    with pytest.raises(ArchiveError, match=f"carries a key in {where}\\. ") as refused:
        Archive(paths, FakeClock()).save(Pull("odds_api", "odds", params), json_reply())
    assert "hunter2" not in str(refused.value)
    assert list(companion_files(paths)) == []


@pytest.mark.parametrize(
    ("headers", "where"),
    [
        ({"Set-Cookie": "session=hunter2"}, "the header Set-Cookie"),
        ({"X-Api-Key": "hunter2"}, "the header X-Api-Key"),
        ({"Link": "<https://example.com/v4?apiKey=hunter2>; rel=next"}, "the value of the header Link"),
    ],
)
def test_a_key_in_the_responses_headers_is_never_written_either(
    home: Path, headers: dict[str, str], where: str
) -> None:
    paths = repo_paths(home)
    with pytest.raises(ArchiveError, match=f"carries a key in {where}\\. ") as refused:
        Archive(paths, FakeClock()).save(game_pull(), json_reply(headers=headers))
    assert "hunter2" not in str(refused.value)
    assert list(companion_files(paths)) == []


def test_a_request_that_only_has_a_word_like_key_in_it_is_saved(home: Path) -> None:
    """A pull at a set minute can't be made again, so nothing may be refused that holds no key."""
    params = {"markets": "player_points,h2h", "keypad": "1", "note": "key games", "monkey": ["key", 7, None]}
    headers = {
        "Content-Type": "text/html; charset=utf-8",
        "ETag": 'W/"5f3-key"',
        "X-Requests-Remaining": "419",
        "Date": "Wed, 19 Nov 2025 11:05:12 GMT",
    }
    pull = game_pull(params=params, url="https://example.com/key-games/keynote?day=2025-11-18")

    kept = saved(Archive(repo_paths(home), FakeClock()).save(pull, json_reply(headers=headers)))

    assert kept.companion.params == params and len(kept.companion.headers) == 4


def test_dev_cannot_write_to_the_live_archive(home: Path) -> None:
    live = repo_paths(home, Environment.LIVE)
    dev = repo_paths(home, Environment.DEV)
    saved(Archive(dev, FakeClock()).save(game_pull(), json_reply()))
    assert not (live.archive / "nba_stats").exists()
    # Even a link from the dev archive into the live one is seen through.
    dev_other = repo_paths(home / "second", Environment.DEV)
    live_other = repo_paths(home / "second", Environment.LIVE)
    dev_other.archive.rmdir()
    dev_other.archive.symlink_to(live_other.archive)
    with pytest.raises(WrongEnvironmentError):
        Archive(dev_other, FakeClock())


def test_a_missing_data_folder_gives_a_clear_error(home: Path) -> None:
    paths = repo_paths(home)
    paths.archive.rmdir()
    with pytest.raises(ArchiveError, match="swish doctor"):
        Archive(paths, FakeClock()).save(game_pull(), json_reply())


# File IDs.


def test_file_ids_carry_on_from_the_files_when_the_counter_is_lost(home: Path) -> None:
    paths = repo_paths(home)
    archive = Archive(paths, FakeClock())
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoresummaryv3"):
        archive.save(game_pull(endpoint), json_reply())
    assert paths.archive_file_id_file.read_text() == "4\n"
    paths.archive_file_id_file.unlink()
    assert saved(archive.save(game_pull("boxscorehustlev2"), json_reply())).companion.file_id == 4
    paths.archive_file_id_file.write_text("not a number")
    assert saved(archive.save(game_pull("boxscorematchupsv3"), json_reply())).companion.file_id == 5
    assert highest_file_id(paths) == 5


def test_the_counter_is_on_the_disk_before_its_file_id_is_used(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = repo_paths(home)
    archive = Archive(paths, FakeClock())
    archive.save(game_pull("playbyplayv3"), json_reply())
    steps: list[str] = []
    fsync, replace = os.fsync, os.replace

    def flushed(handle: int) -> None:
        there = os.fstat(handle)
        if stat.S_ISDIR(there.st_mode):
            steps.append("flush the folder" if there.st_ino == paths.archive.stat().st_ino else "elsewhere")
        else:
            steps.append("flush a file")
        fsync(handle)

    def replaced(source: Path, target: Path) -> None:
        steps.append(f"put {target.name} in place")
        replace(source, target)

    monkeypatch.setattr(os, "fsync", flushed)
    monkeypatch.setattr(os, "replace", replaced)
    assert archive.take_file_id() == 2
    # A counter that came back from a power cut behind its files would hand out the same ID twice.
    assert steps == ["flush a file", "put _next_file_id in place", "flush the folder"]
    assert paths.archive_file_id_file.read_text() == "3\n"
    assert os.access(paths.archive_file_id_file, os.W_OK)
    assert list(paths.archive_staging.iterdir()) == []


def test_a_full_disk_leaves_nothing_of_the_counter_behind(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = repo_paths(home)
    archive = Archive(paths, FakeClock())
    archive.save(game_pull(), json_reply())

    def full(*_: object) -> int:
        raise OSError(28, "No space left on device")

    for step in ("write", "fsync", "replace"):
        with monkeypatch.context() as patch, pytest.raises(OSError, match="No space left"):
            patch.setattr(os, step, full)
            archive.take_file_id()
        assert list(paths.archive_staging.iterdir()) == [], step
    # The note on the layout is staged the same way.
    paths.archive_readme.unlink()
    with monkeypatch.context() as patch, pytest.raises(OSError, match="No space left"):
        patch.setattr(os, "write", full)
        archive.save(game_pull("gamerotation"), json_reply())
    assert list(paths.archive_staging.iterdir()) == []
    assert archive.take_file_id() == 2


def test_a_counter_behind_the_files_can_be_moved_past_them(home: Path) -> None:
    paths = repo_paths(home)
    archive = Archive(paths, FakeClock())
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoresummaryv3"):
        archive.save(game_pull(endpoint), json_reply())
    paths.archive_file_id_file.write_text("2\n")  # As if restored from an older backup than the files.
    assert archive.raise_next_file_id(highest_file_id(paths)) is True
    assert archive.raise_next_file_id(highest_file_id(paths)) is False
    assert saved(archive.save(game_pull("boxscorehustlev2"), json_reply())).companion.file_id == 4


def test_two_programs_saving_at_once_never_share_a_file_id_or_a_name(home: Path) -> None:
    paths = repo_paths(home)
    script = (
        "import sys\n"
        "from datetime import UTC, datetime\n"
        "from pathlib import Path\n"
        "from swish.archive import Archive\n"
        "from swish.common import Environment, Paths\n"
        "from tests.archive.helpers import game_pull, json_reply\n"
        "archive = Archive(Paths(Environment.TEST, Path(sys.argv[1]), Path(sys.argv[2])))\n"
        "same_second = datetime(2025, 11, 19, 11, 5, 12, tzinfo=UTC)\n"
        "for number in range(12):\n"
        "    reply = json_reply({'from': sys.argv[3], 'number': number}, fetched_at=same_second)\n"
        "    archive.save(game_pull(), reply)\n"
    )
    programs = [
        subprocess.Popen([sys.executable, "-c", script, str(home), str(REPO_ROOT), name], cwd=REPO_ROOT)
        for name in ("first", "second", "third")
    ]
    assert [program.wait(timeout=60) for program in programs] == [0, 0, 0]
    companions = [read_companion(file) for file in companion_files(paths)]
    assert sorted(companion.file_id for companion in companions) == list(range(1, 37))
    assert len({companion.path for companion in companions}) == 36
    assert all(problem_with(paths, companion) is None for companion in companions)


# Leftovers.


def test_old_staged_files_are_cleared_and_new_ones_are_left(home: Path) -> None:
    paths = repo_paths(home)
    archive = Archive(paths, FakeClock())
    archive.save(game_pull(), json_reply())
    old = paths.archive_staging / "killed.data"
    new = paths.archive_staging / "in-progress.data"
    old.write_bytes(b"half a file")
    new.write_bytes(b"half a file")
    two_hours_ago = time.time() - 7200
    os.utime(old, (two_hours_ago, two_hours_ago))
    assert archive.clear_stale_staging() == 1
    assert not old.exists()
    assert new.exists()


# What can't be saved is refused before it uses anything up.


@pytest.mark.parametrize(
    ("pull", "reply", "words"),
    [
        ({}, {"fetched_at": datetime(2025, 11, 19, 6, 5)}, "doesn't say its time zone"),
        ({"slot_at": datetime(2025, 11, 19, 6, 5)}, {}, "a time must carry its time zone"),
        ({"params": {"day": object()}}, {}, "can't be written in a companion file"),
        ({}, {"http_status": "OK"}, "http_status"),
    ],
)
def test_a_save_that_cant_have_a_companion_takes_no_file_id(
    home: Path, pull: dict[str, Any], reply: dict[str, Any], words: str
) -> None:
    paths = repo_paths(home)
    archive = Archive(paths, FakeClock())
    with pytest.raises(ArchiveError, match=words):
        archive.save(game_pull(**pull), json_reply(**reply))
    assert saved(archive.save(game_pull(), json_reply())).companion.file_id == 1
    assert list(paths.archive_staging.iterdir()) == []


def test_a_companion_whose_file_was_deleted_keeps_its_name(home: Path) -> None:
    """A save in the same second gets the next name, and not the one beside another file's companion."""
    archive = Archive(repo_paths(home), FakeClock())
    first = saved(archive.save(game_pull(), json_reply({"number": 1})))
    before = first.companion_file.read_bytes()
    first.file.unlink()

    second = saved(archive.save(game_pull(), json_reply({"number": 2})))

    assert second.file.name == "BOS-at-PHI_0022500123_20251119T110512Z-2.json.gz"
    assert not first.file.exists() and first.companion_file.read_bytes() == before
    assert read_companion(second.companion_file) == second.companion


# The counter, when some of the files that would give it back can't be read.


def test_a_companion_that_cant_be_read_stops_no_save_when_the_counter_is_lost(home: Path) -> None:
    paths = repo_paths(home)
    archive = Archive(paths, FakeClock())
    newest = [saved(archive.save(game_pull(name), json_reply())) for name in ("a", "b", "c")][-1]
    for entry in paths.archive_pending.iterdir():
        entry.unlink()
    text = newest.companion_file.read_text()
    newest.companion_file.chmod(0o644)

    # Its ID can still be made out.
    newest.companion_file.write_text(text[: text.index("source")])
    paths.archive_file_id_file.unlink()
    assert saved(archive.save(game_pull("d"), json_reply())).companion.file_id == 4

    # It can't, so the IDs jump past any it can have had.
    newest.companion_file.write_text("")
    paths.archive_file_id_file.unlink()
    assert saved(archive.save(game_pull("e"), json_reply())).companion.file_id == 1005


def test_a_waiting_entry_gives_back_the_id_of_a_file_whose_companion_cant_be_read(home: Path) -> None:
    paths = repo_paths(home)
    archive = Archive(paths, FakeClock())
    for name in ("a", "b"):
        archive.save(game_pull(name), json_reply())
    (paths.archive_pending / "000000000007.meta.json").write_text("")
    (paths.archive_pending / "\u00b2.meta.json").write_text("not an entry")
    paths.archive_file_id_file.unlink()
    assert highest_file_id(paths) == 7


# Copying a file in.


def test_a_scratch_archive_gets_no_waiting_entry_for_a_file_copied_in(home: Path) -> None:
    test, dev = repo_paths(home), repo_paths(home, Environment.DEV)
    file = saved(Archive(test, FakeClock()).save(game_pull(), json_reply()))
    copied = Archive(dev, FakeClock()).copy_in(file.companion, file.file.read_bytes())
    assert copied.file.read_bytes() == file.file.read_bytes()
    assert list(dev.archive_pending.iterdir()) == []


@pytest.mark.parametrize(
    "path",
    [
        "_rejected/nba_stats/gamerotation/2025-26/file.json.gz",  # No date folder.
        "_rejected/nba_stats/gamerotation/2025-26/2025-11-18/more/file.json.gz",
        "nba_stats/gamerotation/2025-26/2025-11-18/more/file.json.gz",
        "nba_stats/gamerotation/2025-26/file.json.gz",
        "_pending/a/b/c/file.json.gz",
        "/nba_stats/gamerotation/2025-26/2025-11-18/file.json.gz",
        "",
    ],
)
def test_a_file_is_copied_in_only_to_a_place_the_layout_has(home: Path, path: str) -> None:
    archive = Archive(repo_paths(home), FakeClock())
    companion = saved(archive.save(game_pull(), json_reply())).companion
    with pytest.raises(ArchiveError, match=r"is not a place in the archive|archive's own folders"):
        archive.copy_in(companion.model_copy(update={"path": path}), b"")
