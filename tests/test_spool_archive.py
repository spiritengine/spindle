"""Settled spool records move into an archive the full-store scans do not read.

issue-20261104-bvs8: records are kept indefinitely, and _count_running,
_recovery_pass, _store_supervision_required and _find_spool_by_session read
every record in the live store, so their cost grew with history. A settled
record (finished, owing nothing, holding nothing, unchanged for the grace
period) now moves with its files into SPINDLE_DIR/archive/<id>/. Lookups by ID
fall back to the archive, so callers see an archived spool exactly as a kept
one; the scans read only the live store. The invariant is written out beside
SPOOL_ARCHIVE_AFTER_SECONDS in spindle/__init__.py.
"""

import asyncio
import errno
import json
import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import spindle
import spindle.archive_locations as locations
import spindle.owner_episode_convergence as convergence
import spindle.reap as reap
from spindle.namespace_owner import ProcessIdentity, acquire_ownership_lock, capture_pid_namespace, mailbox_guard
from tests.owner_convergence_fixtures import ORIGINS, build_scenario, converge_to_fixed_point

BY_EVIDENCE = {row.evidence: row for row in ORIGINS}
OLD_DAYS = 8
SUFFIXES = (".json", ".stdout", ".stderr", ".exit", ".prompt", ".process") + tuple(
    spindle.namespace_owner.OWNER_ARTIFACT_SUFFIXES
)
PENDING_OBLIGATION = {
    "format": "spindle.owner-convergence/1",
    "obligations": {
        "natural_transcript": {
            "kind": "natural_transcript",
            "idempotency_key": "1/transcript/example",
            "intent": {},
            "progress": "pending",
            "completion": None,
            "error": "OSError: transient write failure",
        }
    },
}


@pytest.fixture(autouse=True)
def no_settle_margin(monkeypatch):
    # Archiving applies the supervisor's settled-record test, which includes a
    # two-second margin on the file's ctime; a test's files are seconds old by
    # ctime whatever their backdated mtime. The margin has its own tests.
    monkeypatch.setattr(spindle, "SUPERVISOR_SETTLE_MARGIN_NS", 0)


class SimulatedCrash(BaseException):
    """The process dies here: no cleanup handler for ordinary errors runs."""


def tool(name):
    obj = getattr(spindle, name)
    return getattr(obj, "fn", obj)


def store() -> Path:
    return Path(spindle.SPINDLE_DIR)


def archived_dir(sid: str) -> Path:
    return store() / "archive" / sid


def age(path: Path, days: float = OLD_DAYS) -> None:
    """Backdate a file or tree. Archiving keys on mtime, which a test can set."""
    when = time.time() - days * 86400
    if path.is_dir() and not path.is_symlink():
        for child in path.rglob("*"):
            os.utime(child, (when, when), follow_symlinks=False)
    os.utime(path, (when, when), follow_symlinks=False)


def live_artifacts(sid: str) -> list[Path]:
    return [store() / f"{sid}{suffix}" for suffix in SUFFIXES if os.path.lexists(store() / f"{sid}{suffix}")]


def age_spool(sid: str, days: float = OLD_DAYS) -> None:
    for path in live_artifacts(sid):
        age(path, days)


def tree_bytes(root: Path, sid: str) -> dict:
    """Every file of one spool under *root*, by relative name, with its bytes."""
    files = {}
    for suffix in SUFFIXES:
        path = root / f"{sid}{suffix}"
        if path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_file():
                    files[str(child.relative_to(root))] = child.read_bytes()
        elif path.is_file():
            files[path.name] = path.read_bytes()
    return files


def authoritative_files(sid: str) -> dict:
    """The files a reader sees: beside the live record, else in the archive."""
    if spindle._get_spool_path(sid).exists():
        return tree_bytes(store(), sid)
    return tree_bytes(archived_dir(sid), sid)


def legacy(sid: str, *, days: float = OLD_DAYS, **fields) -> dict:
    record = {
        "id": sid,
        "status": "complete",
        "result": f"result of {sid}\nsecond line",
        "prompt": f"prompt of {sid}",
        "created_at": (datetime.now() - timedelta(days=30)).isoformat(),
        "session_id": f"session-{sid}",
        "harness": "claude-code",
        **fields,
    }
    spindle._write_spool(sid, record)
    spindle._get_output_path(sid).write_text(f"stdout of {sid}\nline two\n")
    spindle._get_stderr_path(sid).write_text(f"stderr of {sid}")
    spindle._get_exit_path(sid).write_text("0")
    if days:
        age_spool(sid, days)
    return spindle._read_spool(sid)


@pytest.fixture
def episode(episode_store):
    """A converged owner episode with real lock inode and a settled mailbox request."""

    def make(sid: str, *, days: float = OLD_DAYS) -> dict:
        build_scenario(episode_store, BY_EVIDENCE["natural"], spool_id=sid, with_handle=False, extra_request="cancel")
        converge_to_fixed_point(sid)
        if days:
            age_spool(sid, days)
        return spindle._read_spool(sid)

    return make


def archive(sid: str) -> None:
    assert spindle._archive_settled_spool(sid) is None
    assert not spindle._get_spool_path(sid).exists()
    assert (archived_dir(sid) / f"{sid}.json").exists()


def _write_reap_message(sid: str, message: str) -> None:
    event = {"type": "item.completed", "item": {"type": "agent_message", "text": message}}
    spindle._get_output_path(sid).write_text(json.dumps(event) + "\n")


def test_reap_reads_archived_stdout_and_transcripts_alongside_live_runs(monkeypatch, capsys):
    legacy("first", harness="codex", session_id="shared", created_at="2026-11-01T00:00:00")
    _write_reap_message("first", "archived π")
    age_spool("first")
    archive("first")

    legacy("second", harness="codex", session_id="shared", created_at="2026-11-02T00:00:00")
    _write_reap_message("second", "saved transcript")
    transcript = store() / "transcripts" / "second.txt"
    transcript.parent.mkdir(exist_ok=True)
    spindle._get_output_path("second").rename(transcript)
    archive("second")
    legacy("third", harness="codex", session_id="shared", created_at="2026-11-03T00:00:00", days=0)
    _write_reap_message("third", "live")

    for handle in ("shared", "first"):
        result = reap.reap_store(store(), handle, session=True, filters="message")
        assert result["ok"]
        assert [entry["content"] for entry in result["entries"]] == ["archived π", "saved transcript", "live"]
        assert [run["capture"]["source"] for run in result["runs"]] == [
            "archive/first/first.stdout",
            "transcripts/second.txt",
            "third.stdout",
        ]

    selectors = ["third/messages/-1", "first/messages/-1"]
    mcp_tool = asyncio.run(spindle.mcp.get_tool("spool_reap"))
    wire = asyncio.run(mcp_tool.fn(selectors[0], addresses=selectors[1], format="json"))
    monkeypatch.setattr(sys, "argv", ["spindle", "reap", *selectors, "--json"])
    with pytest.raises(SystemExit) as exc:
        spindle.main()
    assert exc.value.code == 0
    assert capsys.readouterr().out == wire + "\n"
    assert [entry["content"] for entry in json.loads(wire)["entries"]] == ["live", "archived π"]
    assert not spindle._get_spool_path("first").exists()
    assert not spindle._get_spool_path("second").exists()


@pytest.mark.parametrize("suffix", [".json", ".stdout"])
def test_reap_follows_restore_before_open_even_if_maintenance_attempts_rearchive(monkeypatch, suffix):
    sid = "moving"
    legacy(sid, harness="codex")
    _write_reap_message(sid, "capture survives the move")
    age_spool(sid)
    archive(sid)
    open_file = reap._open_store_file
    restored = []

    def restore_before_open(root, relative):
        if relative == Path("archive", sid, sid + suffix):
            restored.append(relative)
            _restore_by_repair(sid)
            assert spindle._archive_settled_spools() == 0
        return open_file(root, relative)

    monkeypatch.setattr(reap, "_open_store_file", restore_before_open)
    result = reap.reap_store(store(), f"{sid}/messages/-1")
    assert len(restored) == 1
    assert result["ok"] and result["entries"][0]["content"] == "capture survives the move"
    archive(sid)


def _restore_by_repair(sid):
    answer = spindle._repair_abandoned_custody(sid, attest_dead=True, source="cli")
    assert "already terminal" in answer
    assert spindle._get_spool_path(sid).is_file()
    assert not archived_dir(sid).exists()


@pytest.mark.parametrize("suffix", [".json", ".stdout"])
def test_reap_reads_its_open_fd_through_two_complete_moves(monkeypatch, suffix):
    sid = "bouncing"
    legacy(sid, harness="codex")
    _write_reap_message(sid, "original bytes")
    age_spool(sid)
    archive(sid)
    read = reap._read_observed_prefix
    opened = []

    def move_before_read(stream):
        if Path(stream.name) == archived_dir(sid) / (sid + suffix):
            opened.append(stream.name)
            _restore_by_repair(sid)
            archive(sid)
        return read(stream)

    monkeypatch.setattr(reap, "_read_observed_prefix", move_before_read)
    result = reap.reap_store(store(), f"{sid}/messages/-1")
    assert len(opened) == 1
    assert result["ok"] and result["entries"][0]["content"] == "original bytes"


@pytest.mark.parametrize("reader", ["session", "list", "search"])
def test_history_includes_run_restored_during_archive_scan_and_eligible_to_move_again(monkeypatch, reader):
    sid = "restoring"
    for handle in (sid, "sibling"):
        legacy(handle, days=0, harness="codex", session_id="shared")
        _write_reap_message(handle, handle)
    age_spool(sid)
    archive(sid)
    missed = []

    def restore_and_miss():
        _restore_by_repair(sid)
        assert not archived_dir(sid).exists()  # the archive scan misses it
        missed.append(sid)
        assert spindle._archive_settled_spools() == 0  # eligible, but a history read holds the live location

    if reader == "session":
        safe_file = reap._safe_store_file

        def file_during_scan(directory, name):
            if directory == archived_dir(sid):
                restore_and_miss()
            return safe_file(directory, name)

        monkeypatch.setattr(reap, "_safe_store_file", file_during_scan)
        result = reap.reap_store(store(), "shared", session=True, filters="message")
        assert result["ok"]
        found = [entry["content"] for entry in result["entries"]]
    else:
        read = spindle._read_archived_spool

        def record_during_scan(handle):
            if handle == sid and not missed:
                restore_and_miss()
            return read(handle)

        monkeypatch.setattr(spindle, "_read_archived_spool", record_during_scan)
        if reader == "list":
            records = spindle._list_spools(include_archived=True)
        else:
            records = json.loads(asyncio.run(tool("spool_search")("result of")))
        found = [record["id"] for record in records]

    assert missed == [sid]
    assert sorted(found) == [sid, "sibling"]
    archive(sid)


def test_history_contention_times_out_explicitly_and_maintenance_can_retry(monkeypatch):
    legacy("subject")
    settled = {}
    refused = {}
    spindle._supervisor_pass(settled)
    with locations.archive_location_guard(store()):
        assert spindle._supervisor_archive_settled(settled, refused) == 0
        assert refused == {}
    assert spindle._supervisor_archive_settled(settled, refused) == 1

    with locations.archive_location_guard(store(), moving=True) as acquired:
        assert acquired
        monkeypatch.setattr(locations, "_READ_WAIT_SECONDS", 0)
        with pytest.raises(locations.ArchiveReadBusy):
            spindle._list_spools(include_archived=True)
        response = reap.reap_store(store(), "subject", session=True)
        assert response["ok"] is False
        assert response["error"]["code"] == "archive_busy"


def test_reap_prefers_live_record_and_never_uses_stale_archived_stdout(monkeypatch):
    sid = "reused"
    record = legacy(sid, harness="codex", session_id="archived-session")
    _write_reap_message(sid, "superseded capture")
    age_spool(sid)

    def crash_before_removing_live_files(_spool_id):
        raise SimulatedCrash()

    with monkeypatch.context() as interrupted:
        interrupted.setattr(spindle, "_drop_live_copies", crash_before_removing_live_files)
        with pytest.raises(SimulatedCrash):
            spindle._archive_settled_spool(sid)

    spindle._write_spool(sid, dict(record, session_id="live-session"))
    spindle._get_output_path(sid).unlink()
    _write_reap_message(sid, "live transcript")
    transcript = store() / "transcripts" / f"{sid}.txt"
    transcript.parent.mkdir(exist_ok=True)
    spindle._get_output_path(sid).rename(transcript)

    result = reap.reap_store(store(), "live-session", session=True, filters="message")
    assert result["ok"]
    assert [entry["content"] for entry in result["entries"]] == ["live transcript"]
    assert not reap.reap_store(store(), "archived-session", session=True)["ok"]


# --- what moves ------------------------------------------------------------


def test_a_settled_legacy_record_moves_with_its_captures():
    record = legacy("plain")
    before = tree_bytes(store(), "plain")
    archive("plain")
    assert live_artifacts("plain") == []
    assert tree_bytes(archived_dir("plain"), "plain") == before
    assert spindle._lookup_spool("plain") == record
    # The record lock stays where every locker opens it.
    assert not (archived_dir("plain") / "plain.lock").exists()


def test_a_converged_owner_episode_moves_with_its_owner_artifacts_and_mailbox(episode):
    record = episode("owned")
    before = tree_bytes(store(), "owned")
    assert "owned.process-owner" in before and "owned.journal-guard" in before
    assert any(name.startswith("owned.control-mailbox/") for name in before)
    lock_inode = os.stat(store() / "owned.process-owner").st_ino
    archive("owned")
    assert live_artifacts("owned") == []
    assert tree_bytes(archived_dir("owned"), "owned") == before
    # Hard links: the ownership lock keeps the inode its episode records.
    assert os.stat(archived_dir("owned") / "owned.process-owner").st_ino == lock_inode
    assert spindle._lookup_spool("owned") == record
    # Transcripts stay in transcripts/, which no scan reads.
    assert spindle._get_transcript_path("owned").exists()


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"status": "pending"}, "not finished"),
        ({"status": "running"}, "not finished"),
        ({"status": "paused"}, "not finished"),
        ({"owner_convergence": PENDING_OBLIGATION}, "owes owner duties"),
        ({"process_group_cleanup_warning": "group 4242 may survive"}, "process group cleanup"),
        ({"shard_cleanup_preserved": True}, "shard cleanup"),
        ({"shard_cleanup_pending": True}, "shard cleanup"),
        ({"shard": {"worktree_path": "/nonexistent/wt", "merge_in_progress": True}}, "shard merge in progress"),
        ({"shard": {"worktree_path": "/nonexistent/wt", "merge_failed": True}}, "shard merge failed"),
        ({"shard": {"worktree_path": "/nonexistent/wt", "abandon_in_progress": True}}, "shard abandon in progress"),
        ({"shard": {"worktree_path": "/nonexistent/wt", "startup_failure_preserved": True}}, "shard startup failure"),
        ({"shard": "not a mapping"}, "shard record malformed"),
        ({"id": "someone-else"}, "id does not match"),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_each_unsettled_shape_stays_live(fields, reason):
    legacy("subject", **fields)
    before = tree_bytes(store(), "subject")
    refusal = spindle._archive_settled_spool("subject")
    assert refusal is not None and reason in refusal
    assert tree_bytes(store(), "subject") == before
    assert not archived_dir("subject").exists()


def test_a_record_without_an_id_stays_live():
    legacy("anonymous")
    record = spindle._read_spool("anonymous")
    del record["id"]
    spindle._get_spool_path("anonymous").write_text(json.dumps(record))
    age_spool("anonymous")
    assert "id does not match" in spindle._archive_settled_spool("anonymous")
    assert spindle._get_spool_path("anonymous").exists()


def test_a_shard_worktree_still_on_disk_stays_live(tmp_path):
    worktree = tmp_path / "worktrees" / "subject"
    worktree.mkdir(parents=True)
    legacy("subject", shard={"worktree_path": str(worktree), "branch_name": "shard-subject"})
    assert "worktree still exists" in spindle._archive_settled_spool("subject")
    assert spindle._get_spool_path("subject").exists()


@pytest.mark.parametrize(
    "shard",
    [
        {"worktree_path": "/nonexistent/merged", "merged": True},
        {"worktree_path": "/nonexistent/abandoned", "abandoned": True},
        {"worktree_path": "/nonexistent/removed-outside-spindle"},
    ],
)
def test_a_resolved_or_removed_shard_does_not_hold_a_record_live(shard):
    legacy("subject", shard=shard)
    archive("subject")


def test_a_record_written_inside_the_grace_period_stays_live():
    legacy("fresh", days=0)
    assert "grace period" in spindle._archive_settled_spool("fresh")
    assert spindle._get_spool_path("fresh").exists()


def test_a_capture_written_inside_the_grace_period_keeps_the_record_live():
    legacy("late-output")
    spindle._get_stderr_path("late-output").write_text("written just now")
    assert "grace period" in spindle._archive_settled_spool("late-output")
    assert spindle._get_spool_path("late-output").exists()


def test_a_file_that_is_not_regular_keeps_the_record_live(tmp_path):
    legacy("linked")
    target = tmp_path / "elsewhere"
    target.write_text("outside the store")
    spindle._get_output_path("linked").unlink()
    spindle._get_output_path("linked").symlink_to(target)
    assert "not a regular file" in spindle._archive_settled_spool("linked")
    assert spindle._get_spool_path("linked").exists()
    assert spindle._get_output_path("linked").is_symlink()


def test_json_that_is_not_a_spool_record_is_never_archived():
    path = store() / "export.json"
    path.write_text(json.dumps([{"id": "a"}, {"id": "b"}]))
    age(path)
    assert "not a spool record" in spindle._archive_settled_spool("export")
    corrupt = store() / "corrupt.json"
    corrupt.write_text("{not json")
    age(corrupt)
    assert "not a spool record" in spindle._archive_settled_spool("corrupt")
    assert path.exists() and corrupt.exists()


def test_a_status_only_terminal_is_never_archived(episode):
    record = episode("status-only")
    record.pop("terminal_origin")
    spindle._write_spool("status-only", record)
    age_spool("status-only")
    refusal = spindle._archive_settled_spool("status-only")
    assert refusal is not None and ("status-only" in refusal or "owes owner duties" in refusal)
    assert spindle._get_spool_path("status-only").exists()


def test_a_record_holding_capacity_is_never_archived(episode, episode_store):
    episode("held")
    episode_store.hold_lock("held")
    assert "holds capacity" in spindle._archive_settled_spool("held")
    assert spindle._get_spool_path("held").exists()


def test_unreleased_ownership_is_never_archived():
    legacy("unproven")
    identity = spindle._get_owner_identity_path("unproven")
    identity.write_text("{not an identity")
    age(identity)
    assert "ownership" in spindle._archive_settled_spool("unproven")
    assert spindle._get_spool_path("unproven").exists()


def test_a_process_handle_in_this_process_keeps_the_record_live(monkeypatch):
    legacy("handled")
    monkeypatch.setitem(spindle._PROC_HANDLES, "handled", object())
    assert "process handle" in spindle._archive_settled_spool("handled")


def test_a_busy_record_lock_or_mailbox_guard_defers_the_move():
    legacy("busy")
    with spindle._spool_lock("busy") as acquired:
        assert acquired
        assert "record lock busy" in spindle._archive_settled_spool("busy")
    with mailbox_guard(spindle.SPINDLE_DIR, "busy"):
        assert "mailbox guard busy" in spindle._archive_settled_spool("busy")
    age_spool("busy")
    archive("busy")


# --- crashes ---------------------------------------------------------------

MUTATIONS = ("link", "rename", "replace", "unlink", "mkdir", "rmdir", "fsync")


def crash_at(step: int, operation) -> bool:
    """Run *operation*, dying at its *step*-th filesystem mutation; True if it died."""
    seen = {"count": 0}
    real = {name: getattr(os, name) for name in MUTATIONS}

    def guarded(name):
        def call(*args, **kwargs):
            seen["count"] += 1
            if seen["count"] == step:
                raise SimulatedCrash(f"{name} at step {step}")
            return real[name](*args, **kwargs)

        return call

    with pytest.MonkeyPatch.context() as patch:
        for name in MUTATIONS:
            patch.setattr(os, name, guarded(name))
        try:
            operation()
        except SimulatedCrash:
            return True
    return False


def assert_whole(sid: str, record: dict, files: dict) -> None:
    """Readable from one place with every file intact; never two live records."""
    assert spindle._lookup_spool(sid) == record
    assert authoritative_files(sid) == files
    assert [spool.get("id") for spool in spindle._list_spools()].count(sid) <= 1


def assert_settled_in_archive(sid: str, record: dict, files: dict) -> None:
    assert spindle._lookup_spool(sid) == record
    assert not spindle._get_spool_path(sid).exists()
    assert live_artifacts(sid) == []
    assert tree_bytes(archived_dir(sid), sid) == files
    work = store() / ".archive-work"
    assert not work.exists() or list(work.iterdir()) == []


@pytest.mark.parametrize("kind", ["legacy", "episode"])
def test_a_crash_at_every_step_of_a_move_loses_nothing(kind, episode):
    make = legacy if kind == "legacy" else episode
    step = 0
    while True:
        step += 1
        sid = f"move{step}"
        record = make(sid)
        files = tree_bytes(store(), sid)
        if not crash_at(step, lambda: spindle._archive_settled_spool(sid)):
            break
        assert_whole(sid, record, files)
        # The next maintenance pass finishes the move (or redoes it).
        spindle._archive_settled_spools()
        assert_settled_in_archive(sid, record, files)
    assert step > 10  # every link, the commit, and each unlink was a crash point
    assert_settled_in_archive(sid, record, files)


@pytest.mark.parametrize("kind", ["legacy", "episode"])
def test_a_crash_at_every_step_of_a_restore_loses_nothing(kind, episode):
    make = legacy if kind == "legacy" else episode

    def restore(sid):
        with spindle._spool_lock(sid) as acquired:
            assert acquired
            assert spindle._restore_archived_spool(sid) is True

    step = 0
    while True:
        step += 1
        sid = f"restore{step}"
        record = make(sid)
        files = tree_bytes(store(), sid)
        archive(sid)
        if not crash_at(step, lambda: restore(sid)):
            break
        assert_whole(sid, record, files)
        spindle._archive_settled_spools()
        assert_settled_in_archive(sid, record, files)
    assert step > 5
    assert spindle._get_spool_path(sid).exists()
    assert not archived_dir(sid).exists()
    assert tree_bytes(store(), sid) == files


@pytest.mark.parametrize("owned", [False, True], ids=["unowned", "owned"])
def test_a_crash_while_pruning_an_archived_record_leaves_it_whole_or_gone(monkeypatch, episode, owned):
    monkeypatch.setattr(spindle, "SPOOL_RETENTION_HOURS", 24)
    cutoff = datetime.now() - timedelta(hours=24)
    step = 0
    while True:
        step += 1
        sid = f"prune{step}"
        record = episode(sid) if owned else legacy(sid)
        record["created_at"] = "2000-01-01T00:00:00"
        spindle._write_spool(sid, record)
        transcript = spindle._get_transcript_path(sid)
        transcript.parent.mkdir(exist_ok=True)
        transcript.write_text("saved transcript")
        age_spool(sid)
        files = tree_bytes(store(), sid)
        archive(sid)
        if not crash_at(step, lambda: spindle._prune_archived_spools(cutoff)):
            assert transcript.exists() == (not owned)
            break
        if archived_dir(sid).exists():
            assert_whole(sid, record, files)
        else:
            assert spindle._lookup_spool(sid) is None
        spindle._cleanup_old_spools()
        assert spindle._lookup_spool(sid) is None
        assert not archived_dir(sid).exists()
        assert list((store() / ".archive-work").iterdir()) == []
        assert transcript.exists() == (not owned)
    assert spindle._lookup_spool(sid) is None


@pytest.mark.parametrize("direction", ["archive", "restore"])
def test_expiry_retries_interrupted_copy_cleanup_before_retiring_inode_evidence(episode, monkeypatch, direction):
    sid = "interrupted"
    record = episode(sid)
    record["created_at"] = "2000-01-01T00:00:00"
    spindle._write_spool(sid, record)
    transcript = spindle._get_transcript_path(sid)
    assert transcript.is_file()
    # Exercise the complete set of file names and the real nested mailbox.
    for suffix in spindle._ARCHIVED_SPOOL_SUFFIXES:
        path = store() / f"{sid}{suffix}"
        if not path.exists():
            path.write_text("{}")
    age_spool(sid)
    live_record = spindle._get_spool_path(sid)
    if direction == "archive":

        def stopped_after_record_unlink(*args):
            raise SimulatedCrash

        with monkeypatch.context() as stop:
            stop.setattr(spindle, "_drop_live_tree", stopped_after_record_unlink)
            with pytest.raises(SimulatedCrash):
                spindle._archive_settled_spool(sid)
    else:
        archive(sid)
        link = os.link

        def stopped_before_record_link(source, target):
            if target == live_record:
                raise SimulatedCrash
            link(source, target)

        with monkeypatch.context() as stop:
            stop.setattr(os, "link", stopped_before_record_link)
            with spindle._spool_lock(sid), pytest.raises(SimulatedCrash):
                spindle._restore_archived_spool(sid)

    assert not live_record.exists()
    archived = archived_dir(sid)
    assert all(
        (store() / name).samefile(archived / name) for name in tree_bytes(archived, sid) if name != live_record.name
    )
    # An unrelated replacement at a known name and an extra mailbox entry survive.
    replaced = spindle._get_stderr_path(sid)
    replaced.unlink()
    replaced.write_text("different inode")
    replaced_dir = spindle._get_prompt_path(sid)
    replaced_dir.unlink()
    replaced_dir.mkdir()
    extra = store() / f"{sid}.control-mailbox" / "extra"
    extra.write_text("different entry")
    monkeypatch.setattr(spindle, "SPOOL_RETENTION_HOURS", 24)
    cutoff = datetime.now() - timedelta(days=1)
    with mailbox_guard(store(), sid):
        spindle._prune_archived_spools(cutoff)
        assert (archived / live_record.name).exists() and transcript.exists()

    unlink = os.unlink

    def stopped_partway(path, *args, **kwargs):
        if path == spindle._get_exit_path(sid):
            raise SimulatedCrash
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as stop:
        stop.setattr(os, "unlink", stopped_partway)
        with pytest.raises(SimulatedCrash):
            spindle._prune_archived_spools(cutoff)
    assert not spindle._get_output_path(sid).exists()
    assert (archived / live_record.name).is_file() and transcript.exists()

    rmdir = os.rmdir

    def directory_io_error(path, *args, **kwargs):
        if path == extra.parent:
            raise OSError(errno.EIO, "mailbox directory I/O failure")
        return rmdir(path, *args, **kwargs)

    with monkeypatch.context() as stop:
        stop.setattr(os, "rmdir", directory_io_error)
        spindle._prune_archived_spools(cutoff)
    assert (archived / live_record.name).is_file() and transcript.exists()

    spindle._cleanup_old_spools()
    assert not archived.exists() and not transcript.exists()
    assert replaced_dir.is_dir()
    assert tree_bytes(store(), sid) == {
        replaced.name: b"different inode",
        str(extra.relative_to(store())): b"different entry",
    }


def test_a_record_rewritten_after_a_stopped_move_wins_over_its_archived_copy():
    record = legacy("both")
    files = tree_bytes(store(), "both")
    # Stop the move right after its commit, before the live record goes.
    calls = []
    real_unlink = os.unlink

    def stop_before_record_unlink(path, *args, **kwargs):
        if Path(path) == spindle._get_spool_path("both"):
            calls.append(path)
            raise SimulatedCrash("before unlinking the live record")
        return real_unlink(path, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "unlink", stop_before_record_unlink)
        with pytest.raises(SimulatedCrash):
            spindle._archive_settled_spool("both")
    assert calls and archived_dir("both").exists()
    # A writer that holds the record lock rewrites the live record.
    with spindle._spool_lock("both"):
        spindle._write_spool("both", {**record, "note": "written after the stopped move"})
    assert spindle._lookup_spool("both")["note"] == "written after the stopped move"
    with spindle._spool_lock("both"):
        assert spindle._restore_archived_spool("both") is True
    assert not archived_dir("both").exists()
    assert spindle._read_spool("both")["note"] == "written after the stopped move"
    assert {name: data for name, data in tree_bytes(store(), "both").items() if name != "both.json"} == {
        name: data for name, data in files.items() if name != "both.json"
    }


# --- lookups by ID answer an archived spool like a kept one --------------------


def lookups(tmp_path, captured):
    export_path = tmp_path / "exported.json"

    def export(sid):
        message = asyncio.run(tool("spool_export")(sid, output_path=str(export_path)))
        return message, export_path.read_text()

    def retry(sid):
        captured.clear()
        message = asyncio.run(tool("spool_retry")(sid))
        return message, list(captured)

    return {
        "unspool_sync": lambda sid: spindle._unspool_sync(sid),
        "codex_unspool": lambda sid: spindle._codex_unspool_sync(sid),
        "gemini_unspool": lambda sid: spindle._gemini_unspool_sync(sid),
        "kimi_unspool": lambda sid: spindle._kimi_unspool_sync(sid),
        "mcp_unspool": lambda sid: asyncio.run(tool("unspool")(sid)),
        "mcp_unspool_page": lambda sid: asyncio.run(tool("unspool")(sid, offset=3, limit=7)),
        "peek_sync": lambda sid: spindle._spool_peek_sync(sid),
        "mcp_peek": lambda sid: asyncio.run(tool("spool_peek")(sid, lines=1)),
        "wait_gather_sync": lambda sid: spindle._spin_wait_sync(sid, mode="gather"),
        "wait_yield_sync": lambda sid: spindle._spin_wait_sync(sid, mode="yield"),
        "mcp_wait_gather": lambda sid: asyncio.run(tool("spin_wait")(sid, mode="gather")),
        "mcp_wait_yield": lambda sid: asyncio.run(tool("spin_wait")(sid, mode="yield")),
        "drop_sync": lambda sid: spindle._spin_drop_sync(sid),
        "mcp_drop": lambda sid: asyncio.run(tool("spin_drop")(sid)),
        "mcp_info": lambda sid: asyncio.run(tool("spool_info")(sid)),
        "mcp_grep_one": lambda sid: asyncio.run(tool("spool_grep")("line", spool_id=sid)),
        "mcp_export": export,
        "mcp_retry": retry,
        "mcp_shard_status": lambda sid: asyncio.run(tool("shard_status")(sid)),
        "mcp_shard_merge": lambda sid: asyncio.run(tool("shard_merge")(sid, caller_cwd="/nonexistent-caller")),
        "repair": lambda sid: spindle._repair_abandoned_custody(sid, attest_dead=True, source="cli"),
    }


LOOKUP_NAMES = sorted(lookups(Path("/unused"), []))


@pytest.mark.parametrize("kind", ["legacy", "episode"])
@pytest.mark.parametrize("lookup", LOOKUP_NAMES)
def test_every_lookup_answers_an_archived_spool_like_a_kept_one(lookup, kind, episode, tmp_path, monkeypatch):
    monkeypatch.setattr(spindle, "_run_store_maintenance", lambda **kwargs: None)
    captured = []
    monkeypatch.setattr(spindle, "_spin_sync", lambda *args, **kwargs: captured.append((args, kwargs)) or "retried1")
    if kind == "legacy":
        legacy("subject", shard={"worktree_path": str(tmp_path / "gone"), "branch_name": "shard-subject"})
    else:
        episode("subject")
    run = lookups(tmp_path, captured)[lookup]
    kept = run("subject")
    age_spool("subject")  # a kept-path lookup may have created a guard file
    archive("subject")
    assert run("subject") == kept


def test_spool_info_reports_requested_or_sibling_transcript_through_session_moves():
    for sid in ("first", "resumed"):
        legacy(sid, session_id="same", harness="codex")
    legacy("other", session_id="unrelated", harness="codex")
    first = spindle._get_transcript_path("first")
    first.parent.mkdir(exist_ok=True)
    spindle._get_transcript_path("other").write_text("wrong session")
    spindle._get_transcript_path("orphan").write_text("no record")

    def info(sid):
        return json.loads(asyncio.run(tool("spool_info")(sid)))

    for sid in ("first", "resumed"):
        result = info(sid)
        assert not result["_transcript_available"] and "_transcript_size" not in result
    first.write_text("first π")
    for move in (None, "first", "resumed"):
        if move is not None:
            archive(move)
        for sid in ("first", "resumed"):
            result = info(sid)
            assert result["_transcript_available"] and result["_transcript_size"] == len("first π")
    spindle._get_transcript_path("resumed").write_text("resumed transcript")
    assert info("resumed")["_transcript_size"] == len("resumed transcript")
    assert info("first")["_transcript_size"] == len("first π")
    legacy("live", session_id="same", harness="codex")
    spindle._get_transcript_path("live").write_text("live")
    legacy("newest", session_id="same", harness="codex")
    assert info("newest")["_transcript_size"] == len("live")


def run_cli(monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["spindle", *argv])
    with pytest.raises(SystemExit) as exc:
        spindle.main()
    return exc.value.code, capsys.readouterr().out


@pytest.mark.parametrize("argv", [["unspool"], ["wait"], ["wait", "--mode", "yield"], ["peek"], ["drop"]])
def test_cli_lookups_answer_an_archived_spool_like_a_kept_one(argv, monkeypatch, capsys):
    legacy("subject")
    kept = run_cli(monkeypatch, capsys, *argv[:1], "subject", *argv[1:])
    age_spool("subject")
    archive("subject")
    assert run_cli(monkeypatch, capsys, *argv[:1], "subject", *argv[1:]) == kept


def test_respin_by_spool_id_finds_an_archived_spool_without_scanning_the_archive(monkeypatch):
    legacy("original", harness="gemini")
    archive("original")
    monkeypatch.setattr(spindle, "_find_archived_spool_by_session", lambda session_id: pytest.fail("scanned"))
    seen = []
    monkeypatch.setattr(spindle, "_gemini_respin_sync", lambda sid, prompt, original: seen.append(original) or "ok")
    assert spindle._respin_sync("original", "next") == "ok"
    assert seen == [spindle._lookup_spool("original")]


def test_respin_by_session_id_searches_the_archive_only_without_a_live_match(monkeypatch):
    legacy("original", harness="gemini", session_id="shared-session")
    archive("original")
    seen = []
    monkeypatch.setattr(spindle, "_gemini_respin_sync", lambda sid, prompt, original: seen.append(original) or "ok")
    assert spindle._respin_sync("shared-session", "next") == "ok"
    assert seen[-1]["id"] == "original"

    # A live record with the same session (a respin child) is found first and
    # the archive is never read.
    legacy("child", harness="gemini", session_id="shared-session", days=0)
    monkeypatch.setattr(spindle, "_find_archived_spool_by_session", lambda session_id: pytest.fail("scanned"))
    assert spindle._respin_sync("shared-session", "next") == "ok"
    assert seen[-1]["id"] == "child"


def test_codex_respin_of_an_archived_spool_keeps_its_recorded_tier(monkeypatch):
    legacy("codexed", harness="codex", session_id="thread-1", permission="readonly", sandbox="read-only")
    archive("codexed")
    seen = []

    class Stop(Exception):
        pass

    def capture(original):
        seen.append(original)
        raise Stop

    monkeypatch.setattr(spindle, "_codex_respin_sandbox", capture)
    with pytest.raises(Stop):
        spindle._respin_sync("codexed", "next")
    assert seen == [spindle._lookup_spool("codexed")]


def test_shard_abandon_restores_an_archived_spool_before_writing(tmp_path, monkeypatch):
    # The worktree is already gone; Git cleanup of it is not what this tests.
    monkeypatch.setattr(spindle, "_cleanup_shard", lambda *args, **kwargs: True)
    shard = {"worktree_path": str(tmp_path / "gone"), "branch_name": "shard-x", "shard_id": "x"}
    legacy("kept-twin", shard=shard)
    kept = asyncio.run(tool("shard_abandon")("kept-twin", caller_cwd=str(tmp_path)))
    legacy("subject", shard=shard)
    files = tree_bytes(store(), "subject")
    archive("subject")
    answer = asyncio.run(tool("shard_abandon")("subject", caller_cwd=str(tmp_path)))
    assert answer == kept.replace("kept-twin", "subject")
    assert not archived_dir("subject").exists()
    record = spindle._read_spool("subject")
    assert record["shard"]["abandoned"] is True
    restored = tree_bytes(store(), "subject")
    # Every archived file is back unchanged; abandonment adds its mailbox guard
    # file, as it does for a kept spool.
    assert {name: restored[name] for name in files if name != "subject.json"} == {
        name: data for name, data in files.items() if name != "subject.json"
    }
    assert set(restored) - set(files) == {"subject.journal-guard"}
    assert "kept-twin.journal-guard" in tree_bytes(store(), "kept-twin")


def test_a_refused_shard_abandon_leaves_no_guard_file_behind(tmp_path):
    legacy("subject", shard={"worktree_path": str(tmp_path / "gone"), "branch_name": "shard-x"})
    files = tree_bytes(store(), "subject")
    archive("subject")
    # Refused after it took the mailbox guard, which creates the guard file.
    assert asyncio.run(tool("shard_abandon")("subject", caller_cwd=None)).startswith("Error: caller_cwd required")
    assert (store() / "subject.journal-guard").exists()
    assert spindle._archive_settled_spools() == 0
    assert not (store() / "subject.journal-guard").exists()
    assert tree_bytes(archived_dir("subject"), "subject") == files


@pytest.mark.parametrize("owned", [False, True], ids=["legacy", "owned"])
@pytest.mark.parametrize("after_unlink", [False, True], ids=["before-unlink", "after-unlink"])
def test_expiry_retries_guard_cleanup_after_archived_shard_abandon(episode, monkeypatch, tmp_path, owned, after_unlink):
    sid = "subject"
    record = episode(sid) if owned else legacy(sid)
    record["created_at"] = "2000-01-01T00:00:00"
    spindle._write_spool(sid, record)
    age_spool(sid)
    archive(sid)

    guard = store() / f"{sid}.journal-guard"
    assert not guard.exists()
    answer = asyncio.run(tool("shard_abandon")(sid, caller_cwd=str(tmp_path)))
    assert answer == f"Error: Spool {sid} has no shard"
    assert guard.read_bytes() == b""
    assert not spindle._get_spool_path(sid).exists()
    archived_guard = archived_dir(sid) / guard.name
    assert not archived_guard.exists() or not guard.samefile(archived_guard)

    monkeypatch.setattr(spindle, "SPOOL_RETENTION_HOURS", 24)
    unlink = os.unlink

    def interrupted_unlink(path, *args, **kwargs):
        if path == guard:
            if after_unlink:
                unlink(path)
            raise SimulatedCrash
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(os, "unlink", interrupted_unlink)
        with pytest.raises(SimulatedCrash):
            spindle._cleanup_old_spools()
    assert (archived_dir(sid) / f"{sid}.json").is_file()
    assert guard.exists() == (not after_unlink)

    spindle._cleanup_old_spools()
    assert not archived_dir(sid).exists()
    assert not guard.exists()


@pytest.mark.parametrize("symlink", [False, True], ids=["nonempty", "symlink-to-empty"])
def test_expiry_preserves_other_live_files_at_the_guard_path(monkeypatch, tmp_path, symlink):
    sid = "subject"
    legacy(sid)
    archive(sid)
    guard = store() / f"{sid}.journal-guard"
    if symlink:
        target = tmp_path / "empty"
        target.touch()
        guard.symlink_to(target)
    else:
        guard.write_bytes(b"keep")

    spindle._archive_settled_spools()
    monkeypatch.setattr(spindle, "SPOOL_RETENTION_HOURS", 24)
    spindle._cleanup_old_spools()
    assert not archived_dir(sid).exists()
    if symlink:
        assert guard.readlink() == target and target.is_file()
    else:
        assert guard.read_bytes() == b"keep"


def test_spools_lists_live_records_unless_asked_for_archived_ones(monkeypatch, capsys):
    monkeypatch.setattr(spindle, "_run_store_maintenance", lambda **kwargs: None)
    legacy("old")
    legacy("recent", days=0)
    archive("old")
    assert sorted(json.loads(asyncio.run(tool("spools")()))) == ["recent"]
    assert sorted(json.loads(asyncio.run(tool("spools")(include_archived=True)))) == ["old", "recent"]
    assert sorted(json.loads(run_cli(monkeypatch, capsys, "spools")[1])) == ["recent"]
    assert sorted(json.loads(run_cli(monkeypatch, capsys, "spools", "--include-archived")[1])) == ["old", "recent"]


def test_history_tools_read_archived_records(tmp_path):
    legacy("old")
    legacy("recent", days=0)
    archive("old")
    found = json.loads(asyncio.run(tool("spool_search")("result of old")))
    assert [match["id"] for match in found] == ["old"]
    grep = json.loads(asyncio.run(tool("spool_grep")("result of (old|recent)")))
    assert sorted(match["id"] for match in grep) == ["old", "recent"]
    results = json.loads(asyncio.run(tool("spool_results")(limit=10)))
    assert sorted(item["id"] for item in results) == ["old", "recent"]
    assert json.loads(asyncio.run(tool("spool_stats")()))["total"] == 2
    out = tmp_path / "all.json"
    asyncio.run(tool("spool_export")("all", output_path=str(out)))
    assert sorted(item["id"] for item in json.loads(out.read_text())) == ["old", "recent"]


def test_a_missing_spool_is_still_reported_as_missing():
    legacy("present")
    archive("present")
    assert spindle._unspool_sync("absent12").startswith("Error: Unknown spool_id 'absent12': no record exists")
    assert spindle._spool_record_absent("absent12")
    assert not spindle._spool_record_absent("present")


def test_an_unreadable_archived_record_keeps_the_bare_message():
    legacy("garbled")
    archive("garbled")
    (archived_dir("garbled") / "garbled.json").write_text("{not json")
    assert spindle._unspool_sync("garbled") == "Error: Unknown spool_id 'garbled'"


def test_reservation_never_reuses_an_archived_id():
    legacy("taken")
    archive("taken")
    ok, error = spindle._try_reserve_slot_and_create("taken")
    assert ok is False and "already occupied" in error
    assert not spindle._get_spool_path("taken").exists()


# --- the scans read only the live store --------------------------------------


def test_full_store_scans_read_only_the_live_store(episode, monkeypatch):
    for index in range(4):
        episode(f"old-episode{index}")
        legacy(f"old-legacy{index}")
    legacy("recent", days=0, session_id="recent-session")
    assert spindle._archive_settled_spools() == 8
    capacity, duties = [], []
    real_capacity = spindle._spool_holds_capacity
    real_duties = convergence.discoverable_duties_outstanding
    monkeypatch.setattr(
        spindle, "_spool_holds_capacity", lambda spool: capacity.append(spool["id"]) or real_capacity(spool)
    )
    monkeypatch.setattr(
        convergence,
        "discoverable_duties_outstanding",
        lambda sid, record: duties.append(sid) or real_duties(sid, record),
    )
    assert spindle._count_running() == 0
    assert capacity == ["recent"]
    assert spindle._store_supervision_required() is False
    assert set(capacity) == {"recent"} and set(duties) == {"recent"}
    assert spindle._recovery_pass() == []
    assert [spool["id"] for spool in spindle._list_spools()] == ["recent"]
    assert spindle._find_spool_by_session("session-old-legacy0") is None
    assert spindle._find_spool_by_session("recent-session")["id"] == "recent"
    settled = {}
    spindle._supervisor_pass(settled)
    assert all(name == "recent.json" for name in settled)


# --- a move landing inside a scan (fell r1, finding-20261104-3rq8) -----------------
#
# Full-store scans read every live record first and probe ownership after. A
# move takes the record and then its ownership files, so probing a snapshot
# read before the move finds the .process-owner path missing, which reads as
# broken (store_unhealthy) or held (capacity) ownership.


def archive_during_first_probe(monkeypatch, probe_name: str, sid: str) -> dict:
    """Archive *sid* the first time a scan probes it, so the probe sees a stale snapshot."""
    real = getattr(spindle, probe_name)
    state = {"moved": False, "inside": False}

    def probe(spool, *args, **kwargs):
        if not state["moved"] and not state["inside"] and isinstance(spool, dict) and spool.get("id") == sid:
            state["inside"] = True  # the move runs the same probes on the live record
            try:
                assert spindle._archive_settled_spool(sid) is None
            finally:
                state["inside"] = False
            state["moved"] = True
        return real(spool, *args, **kwargs)

    monkeypatch.setattr(spindle, probe_name, probe)
    return state


def test_a_record_archived_inside_the_capacity_scan_does_not_count(episode, monkeypatch):
    episode("moving")
    state = archive_during_first_probe(monkeypatch, "_spool_holds_capacity", "moving")
    assert spindle._count_running() == 0
    assert state["moved"]


def test_a_record_archived_inside_the_health_scan_is_not_unhealthy(episode, monkeypatch):
    episode("moving")
    state = archive_during_first_probe(monkeypatch, "_reconcile_spool_ownership", "moving")
    assert spindle._store_health_failures() == []
    assert state["moved"]


@pytest.mark.parametrize("probe_name", ["_reconcile_spool_ownership", "_spool_holds_capacity"])
def test_a_reservation_is_not_refused_by_a_record_archived_inside_its_checks(episode, monkeypatch, probe_name):
    episode("moving")
    state = archive_during_first_probe(monkeypatch, probe_name, "moving")
    monkeypatch.setattr(spindle, "MAX_CONCURRENT", 1)
    assert spindle._try_reserve_slot_and_create("newspool") == (True, None)
    assert state["moved"]


def test_a_live_record_with_broken_ownership_still_makes_the_store_unhealthy(episode):
    # The re-check confirms what is really there: a lock file missing beside a
    # record that is still live is a real defect, and a reservation refuses.
    episode("broken")
    (store() / "broken.process-owner").unlink()
    failures = spindle._store_health_failures()
    assert [failure["spool_id"] for failure in failures] == ["broken"]
    assert spindle._count_running() == 1
    ok, error = spindle._try_reserve_slot_and_create("newspool")
    assert ok is False and "Spool store unhealthy" in error


def test_a_running_spool_still_holds_capacity():
    legacy("working", status="running", pid=os.getpid())
    assert spindle._count_running() == 1


@pytest.mark.parametrize("operation", ["shard_abandon", "shard_merge"])
def test_a_record_archived_inside_a_shard_operations_scan_is_not_running_there(
    operation, episode, tmp_path, monkeypatch
):
    worktree = tmp_path / "repo" / "worktrees" / "target"
    worktree.mkdir(parents=True)
    legacy("target", days=0, shard={"worktree_path": str(worktree), "branch_name": "shard-target"})
    record = episode("neighbour")
    record["working_dir"] = str(worktree)
    spindle._write_spool("neighbour", record)
    age_spool("neighbour")
    monkeypatch.setattr(spindle, "_cleanup_shard", lambda *args, **kwargs: True)
    state = archive_during_first_probe(monkeypatch, "_spool_blocks_destructive_action", "neighbour")
    answer = asyncio.run(tool(operation)("target", caller_cwd=str(tmp_path)))
    assert state["moved"]
    assert "neighbour" not in answer, answer


def test_the_supervisor_does_not_stay_awake_for_a_record_archived_inside_its_pass(episode, monkeypatch):
    episode("moving")
    stale = list(spindle._unsettled_spool_records({}))
    assert spindle._archive_settled_spool("moving") is None
    monkeypatch.setattr(spindle, "_unsettled_spool_records", lambda settled, seen=None: iter(stale))
    assert spindle._supervisor_pass({}) is False


def test_reservation_checks_racing_a_concurrent_archiver_see_a_healthy_idle_store(episode):
    # The reviewer's probe: 5 of 30 reservation checks refused as unhealthy
    # while a supervisor-style archiver moved a backlog.
    ids = [f"backlog{index:02d}" for index in range(30)]
    for sid in ids:
        episode(sid)
    done = threading.Event()
    errors, refusals = [], []

    def archiver():
        # Like a pass, retry a refusal later. A refusal here is a probe of the
        # same ownership lock by the checker at the same instant (both take it
        # without blocking to test it), which reads as held for that instant.
        try:
            for sid in ids:
                for _attempt in range(50):
                    refusal = spindle._archive_settled_spool(sid)
                    if refusal is None:
                        break
                    refusals.append(refusal)
                    time.sleep(0.001)
                time.sleep(0.002)
        except BaseException as exc:  # surfaced below
            errors.append(exc)
        finally:
            done.set()

    worker = threading.Thread(target=archiver)
    worker.start()
    checks, unhealthy, counted = 0, [], []
    while not done.is_set() or checks == 0:
        failures = spindle._store_health_failures()
        running = spindle._count_running()
        checks += 1
        if failures:
            unhealthy.append(failures)
        if running:
            counted.append(running)
    worker.join()
    assert errors == []
    assert set(refusals) <= {"holds capacity", "ownership is not released"}
    assert all(spindle._spool_is_archived(sid) for sid in ids)
    assert (unhealthy, counted) == ([], []), f"{len(unhealthy)} unhealthy and {len(counted)} over-counted of {checks}"


def test_lookup_reads_again_when_the_record_vanished_and_came_back(monkeypatch):
    # _read_spool checks existence and then opens: a move between the two and a
    # restore before _lookup_spool's own check made a present spool "unknown".
    record = legacy("bouncing")
    record_path = spindle._get_spool_path("bouncing")
    real_open = open
    opens = []

    def missing_once(path, *args, **kwargs):
        if path == record_path:
            opens.append(path)
            if len(opens) == 1:
                raise FileNotFoundError(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", missing_once)
    assert spindle._lookup_spool("bouncing") == record
    assert len(opens) == 2


def test_a_record_the_checks_cannot_assess_stays_live_and_does_not_stop_the_pass():
    legacy("malformed", owner_convergence={"format": "x", "obligations": {"natural_transcript": "not a mapping"}})
    legacy("fine")
    assert "could not be assessed" in spindle._archive_settled_spool("malformed")
    assert spindle._archive_settled_spools() == 1
    assert spindle._get_spool_path("malformed").exists()
    assert spindle._spool_is_archived("fine")


def test_a_file_that_is_no_spool_record_gets_no_lock_file():
    for name, text in (("export", json.dumps([{"id": "a"}])), ("garbled", "{not json")):
        (store() / f"{name}.json").write_text(text)
        age(store() / f"{name}.json")
    assert spindle._archive_settled_spools() == 0
    assert not (store() / "export.lock").exists()
    assert not (store() / "garbled.lock").exists()


def test_records_that_stay_live_for_record_level_reasons_cost_no_lock_and_no_probe(tmp_path, monkeypatch, episode):
    worktree = tmp_path / "still-here"
    worktree.mkdir()
    legacy("pinned", process_group_cleanup_warning="unresolved")
    legacy("sharded", shard={"worktree_path": str(worktree)})
    legacy("owing", owner_convergence=PENDING_OBLIGATION)
    legacy("young", days=0)
    record = episode("status-only")
    record.pop("terminal_origin")
    spindle._write_spool("status-only", record)
    age_spool("status-only")
    monkeypatch.setattr(spindle, "_spool_lock", lambda *args, **kwargs: pytest.fail("locked"))
    monkeypatch.setattr(spindle, "_spool_holds_capacity", lambda spool: pytest.fail("probed"))
    assert spindle._archive_settled_spools() == 0


# --- an archived spool keeps its ID (fell r2, finding-20261104-1ml7) ---------------
#
# Spool IDs are eight random hex digits, and records are kept for good, so a
# new launch can draw an archived spool's ID. Every path that creates a record
# must treat that ID as taken, and nothing may merge two different spools.

COLLIDING_UUID = uuid.UUID("abcdef12-1234-4567-8123-123456789abc")


def collide(monkeypatch):
    monkeypatch.setattr(spindle.uuid, "uuid4", lambda: COLLIDING_UUID)


def archived_original(sid: str, **fields) -> tuple[dict, dict]:
    record = legacy(sid, **fields)
    archive(sid)
    return record, tree_bytes(archived_dir(sid), sid)


def codex_ready(monkeypatch, refusal=None):
    monkeypatch.setattr(spindle, "_resolve_codex_binary", lambda *args, **kwargs: "/fake/codex")
    monkeypatch.setattr(spindle, "_codex_cli_version", lambda *args, **kwargs: "test")
    monkeypatch.setattr(spindle, "_codex_auth_mode", lambda *args, **kwargs: "unknown")
    monkeypatch.setattr(spindle, "_codex_sandbox_refusal", lambda *args, **kwargs: refusal)


def launch_claude_spin(tmp_path, monkeypatch):
    return spindle._spin_sync("p", "careful", False, None, str(tmp_path), None, None, None, None, True, None)


def launch_claude_respin(tmp_path, monkeypatch):
    legacy("claude-original", days=0, session_id="claude-session", working_dir=str(tmp_path))
    return spindle._respin_sync("claude-original", "next")


def launch_retry(tmp_path, monkeypatch):
    legacy("retry-original", days=0, working_dir=str(tmp_path), permission="careful")
    return asyncio.run(tool("spool_retry")("retry-original"))


def launch_codex_spin(tmp_path, monkeypatch):
    codex_ready(monkeypatch)
    return spindle._codex_spin_sync("p", str(tmp_path), None, "workspace-write", None, None, None, permission="careful")


def launch_codex_respin(tmp_path, monkeypatch):
    codex_ready(monkeypatch)
    original = legacy(
        "codex-original",
        days=0,
        harness="codex",
        session_id="thread-1",
        sandbox="workspace-write",
        permission="careful",
        working_dir=str(tmp_path),
    )
    return spindle._codex_respin_sync("thread-1", "next", original)


def launch_gemini_spin(tmp_path, monkeypatch):
    return spindle._gemini_spin_sync("p", str(tmp_path), None, None, None, None, None)


def launch_gemini_respin(tmp_path, monkeypatch):
    original = legacy("gemini-original", days=0, harness="gemini", session_id="g-1", working_dir=str(tmp_path))
    return spindle._gemini_respin_sync("g-1", "next", original)


def kimi_ready(monkeypatch):
    monkeypatch.setattr(spindle, "_kimi_registered_models", lambda *args: {spindle.KIMI_DEFAULT_MODEL})
    monkeypatch.setattr(spindle, "_kimi_binary", lambda: "/fake/kimi")
    monkeypatch.setattr(spindle, "_kimi_binary_error", lambda _binary: None)


def launch_kimi_spin(tmp_path, monkeypatch):
    kimi_ready(monkeypatch)
    return spindle._kimi_spin_sync("p", str(tmp_path), None, None, None, None, None, permission="full")


def launch_kimi_respin(tmp_path, monkeypatch):
    kimi_ready(monkeypatch)
    session_id = "session_00000000-0000-4000-8000-000000000001"
    original = legacy(
        "kimi-original",
        days=0,
        harness="kimi",
        kimi_protocol="code-2",
        model=spindle.KIMI_DEFAULT_MODEL,
        session_id=session_id,
        working_dir=str(tmp_path),
        permission="full",
    )
    return spindle._kimi_respin_sync(session_id, "next", original)


def launch_triage(tmp_path, monkeypatch):
    return asyncio.run(tool("triage")(str(tmp_path)))


RESERVING_LAUNCHES = {
    "claude_spin": ("abcdef12", launch_claude_spin),
    "triage": ("abcdef12", launch_triage),
    "claude_respin": ("abcdef12", launch_claude_respin),
    "retry": ("abcdef12", launch_retry),
    "codex_spin": ("codex-abcdef12", launch_codex_spin),
    "codex_respin": ("codex-abcdef12", launch_codex_respin),
    "gemini_spin": ("gemini-abcdef12", launch_gemini_spin),
    "gemini_respin": ("gemini-abcdef12", launch_gemini_respin),
    "kimi_spin": ("kimi-abcdef12", launch_kimi_spin),
    "kimi_respin": ("kimi-abcdef12", launch_kimi_respin),
}


@pytest.mark.parametrize("path", sorted(RESERVING_LAUNCHES))
def test_every_launch_path_refuses_an_archived_spools_id(path, tmp_path, monkeypatch):
    sid, launch = RESERVING_LAUNCHES[path]
    record, files = archived_original(sid, harness=sid.partition("-")[0] if "-" in sid else "claude-code")
    collide(monkeypatch)
    answer = launch(tmp_path, monkeypatch)
    assert f"Spool ID '{sid}' is already occupied" in answer, answer
    assert not spindle._get_spool_path(sid).exists()
    assert spindle._lookup_spool(sid) == record
    assert tree_bytes(archived_dir(sid), sid) == files


def refused_codex_spin(tmp_path, monkeypatch):
    codex_ready(monkeypatch, refusal="admission refused")
    return spindle._codex_spin_sync("p", str(tmp_path), None, "workspace-write", None, None, None, permission="careful")


def refused_codex_respin(tmp_path, monkeypatch):
    codex_ready(monkeypatch, refusal="admission refused")
    original = legacy(
        "codex-original",
        days=0,
        harness="codex",
        session_id="thread-1",
        sandbox="workspace-write",
        permission="careful",
        working_dir=str(tmp_path),
    )
    return spindle._codex_respin_sync("thread-1", "next", original)


@pytest.mark.parametrize("refuse", [refused_codex_spin, refused_codex_respin], ids=["spin", "respin"])
def test_a_refused_codex_launch_never_claims_an_archived_spools_id(refuse, tmp_path, monkeypatch):
    # The refusal record is created before any reservation; on a collision it
    # used to hide the archived spool, and later replace it for good.
    sid = "codex-abcdef12"
    record, files = archived_original(sid, harness="codex", result="the original result")
    collide(monkeypatch)
    answer = refuse(tmp_path, monkeypatch)
    assert answer.startswith("Error: admission refused (")
    assert f"(spool {sid})" not in answer
    assert "occupied" in answer
    assert not spindle._get_spool_path(sid).exists()
    assert spindle._unspool_sync(sid) == "the original result"
    for _ in range(2):
        spindle._archive_settled_spools()
    assert tree_bytes(archived_dir(sid), sid) == files


def test_a_writer_never_creates_a_record_over_an_archived_spool():
    record, files = archived_original("taken")
    with pytest.raises(FileExistsError):
        spindle._write_spool("taken", {"id": "taken", "status": "pending"})
    assert not spindle._get_spool_path("taken").exists()
    assert spindle._lookup_spool("taken") == record
    assert tree_bytes(archived_dir("taken"), "taken") == files


def test_an_archived_spool_is_never_replaced_by_a_different_spool_with_its_id(monkeypatch):
    # Only a Spindle older than the archive reserves without checking it, but
    # a record it creates must still never cost the archived spool its files.
    record, files = archived_original("shared", result="the original result")
    other = {
        "id": "shared",
        "status": "error",
        "error": "a different spool",
        "created_at": datetime.now().isoformat(),
    }
    spindle._get_spool_path("shared").write_text(json.dumps(other))
    spindle._get_output_path("shared").write_text("the other spool's output")
    age_spool("shared")
    with spindle._spool_lock("shared"):
        assert spindle._restore_archived_spool("shared") is False
    assert "different spool" in spindle._archive_settled_spool("shared")
    for _ in range(2):
        spindle._archive_settled_spools()
    monkeypatch.setattr(spindle, "SPOOL_RETENTION_HOURS", 24)
    spindle._cleanup_old_spools()  # the original is 30 days old, but a live record holds the ID
    assert tree_bytes(archived_dir("shared"), "shared") == files
    assert spindle._read_archived_spool("shared") == record
    assert json.loads(spindle._get_spool_path("shared").read_text()) == other
    assert spindle._get_output_path("shared").read_text() == "the other spool's output"


def test_a_copy_left_in_both_places_by_a_stopped_move_is_still_settled():
    # The sameness test must not block the ordinary recovery: same inode.
    record = legacy("stopped")
    files = tree_bytes(store(), "stopped")
    real_unlink = os.unlink

    def stop_before_record_unlink(path, *args, **kwargs):
        if Path(path) == spindle._get_spool_path("stopped"):
            raise SimulatedCrash("before unlinking the live record")
        return real_unlink(path, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "unlink", stop_before_record_unlink)
        with pytest.raises(SimulatedCrash):
            spindle._archive_settled_spool("stopped")
    assert spindle._archive_settled_spool("stopped") is None
    assert_settled_in_archive("stopped", record, files)


@pytest.mark.parametrize("public", [False, True])
def test_peek_reresolves_a_capture_that_moved_after_its_path_was_chosen(monkeypatch, public):
    legacy("moving")
    archive("moving")
    real = spindle._spool_artifact_path
    stale = []

    def chosen_before_the_move(sid, suffix):
        if not stale:
            stale.append(suffix)
            return spindle.SPINDLE_DIR / f"{sid}{suffix}"  # the live path, as before the move
        return real(sid, suffix)

    monkeypatch.setattr(spindle, "_spool_artifact_path", chosen_before_the_move)
    answer = asyncio.run(tool("spool_peek")("moving", lines=1)) if public else spindle._spool_peek_sync("moving")
    assert stale
    assert "line two" in answer, answer


# --- who moves records, and how much per pass ------------------------------------


def test_a_maintenance_pass_moves_a_bounded_batch_oldest_first(monkeypatch):
    monkeypatch.setattr(spindle, "SPOOL_ARCHIVE_BATCH", 3)
    for index in range(5):
        legacy(f"spool{index}", days=OLD_DAYS + 5 - index)
    spindle._cleanup_old_spools()
    assert sorted(path.name for path in (store() / "archive").iterdir()) == ["spool0", "spool1", "spool2"]
    spindle._cleanup_old_spools()
    assert len(list((store() / "archive").iterdir())) == 5


def test_a_maintenance_pass_reads_a_bounded_number_of_records(monkeypatch):
    monkeypatch.setattr(spindle, "SPOOL_ARCHIVE_EVALUATIONS", 4)
    for index in range(6):
        legacy(f"pinned{index}", process_group_cleanup_warning="unresolved")
    evaluated = []
    real = spindle._archive_settled_spool
    monkeypatch.setattr(spindle, "_archive_settled_spool", lambda sid: evaluated.append(sid) or real(sid))
    assert spindle._archive_settled_spools() == 0
    assert len(evaluated) == 4


def test_a_store_that_refuses_hard_links_logs_once_per_pass_and_loses_nothing(monkeypatch, caplog):
    for index in range(4):
        legacy(f"spool{index}")
    before = {f"spool{index}": tree_bytes(store(), f"spool{index}") for index in range(4)}

    def no_links(*args, **kwargs):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "link", no_links)
    with caplog.at_level(logging.WARNING, logger=spindle.logger.name):
        assert spindle._archive_settled_spools() == 0
    assert caplog.text.count("could not archive") == 1
    for sid, files in before.items():
        assert tree_bytes(store(), sid) == files
    assert list((store() / ".archive-work").iterdir()) == []


def test_an_unusable_archive_path_stops_the_pass_with_one_warning(caplog):
    for index in range(3):
        legacy(f"spool{index}")
    (store() / "archive").write_text("not a directory")
    with caplog.at_level(logging.WARNING, logger=spindle.logger.name):
        assert spindle._archive_settled_spools() == 0
    assert caplog.text.count("could not archive") == 1
    assert all(spindle._get_spool_path(f"spool{index}").exists() for index in range(3))


def test_a_fresh_store_pass_takes_no_lock_and_reads_no_record(monkeypatch):
    legacy("recent", days=0)
    monkeypatch.setattr(spindle, "_spool_lock", lambda *args, **kwargs: pytest.fail("locked"))
    monkeypatch.setattr(spindle, "_archive_settled_spool", lambda sid: pytest.fail("read"))
    assert spindle._archive_settled_spools() == 0


def test_the_idle_supervisor_archives_a_bounded_number_and_remembers_refusals(monkeypatch):
    monkeypatch.setattr(spindle, "SUPERVISOR_ARCHIVE_BATCH", 2)
    for index in range(3):
        legacy(f"done{index}")
    legacy("pinned", process_group_cleanup_warning="unresolved")
    settled = {}
    assert spindle._supervisor_pass(settled) is False
    assert len(settled) == 4
    calls = []
    real = spindle._archive_settled_spool
    monkeypatch.setattr(spindle, "_archive_settled_spool", lambda sid: calls.append(sid) or real(sid))
    refused = {}
    assert spindle._supervisor_archive_settled(settled, refused) == 2
    assert spindle._supervisor_archive_settled(settled, refused) == 1
    assert spindle._supervisor_archive_settled(settled, refused) == 0
    assert calls.count("pinned") == 1
    assert sorted(refused) == ["pinned.json"]
    assert sorted(path.name for path in (store() / "archive").iterdir()) == ["done0", "done1", "done2"]


def test_the_supervisor_loop_archives_while_idle(monkeypatch):
    legacy("done")
    monkeypatch.setattr(spindle, "SUPERVISOR_IDLE_GRACE", 5)
    monkeypatch.setattr(spindle.time, "sleep", lambda _seconds: None)
    ticks = iter(range(100))
    monkeypatch.setattr(spindle.time, "monotonic", lambda: next(ticks))
    lock_fd = os.open(spindle.SPINDLE_DIR / ".supervisor.lock", os.O_CREAT | os.O_RDWR)
    spindle._run_store_supervisor(str(spindle.SPINDLE_DIR), lock_fd)
    assert spindle._spool_is_archived("done")


def test_an_archiving_failure_never_stops_the_supervisor(monkeypatch, caplog):
    legacy("done")
    settled = {}
    spindle._supervisor_pass(settled)

    def explode(sid):
        raise OSError("disk trouble")

    monkeypatch.setattr(spindle, "_archive_settled_spool", explode)
    refused = {}
    assert spindle._supervisor_archive_settled(settled, refused) == 0
    assert "disk trouble" in caplog.text


def test_import_time_maintenance_archives_old_records_in_a_fresh_process(tmp_path):
    home = tmp_path / "home"
    spools = home / "spools"
    spools.mkdir(parents=True)
    old = time.time() - OLD_DAYS * 86400
    for sid, status in (("done", "complete"), ("failed", "error"), ("starting", "pending")):
        path = spools / f"{sid}.json"
        path.write_text(json.dumps({"id": sid, "status": status, "created_at": "2026-01-01T00:00:00"}))
        (spools / f"{sid}.stdout").write_text(f"output of {sid}")
        for each in (path, spools / f"{sid}.stdout"):
            os.utime(each, (old, old))
    # Backdating sets ctime to now; let the supervisor's settle margin pass.
    time.sleep(spindle.SUPERVISOR_SETTLE_MARGIN_NS / 1e9 + 0.2 if spindle.SUPERVISOR_SETTLE_MARGIN_NS else 2.2)
    program = (
        "import spindle, json; "
        "print(json.dumps({sid: (spindle._lookup_spool(sid) or {}).get('status') for sid in ('done', 'failed')}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", program],
        capture_output=True,
        text=True,
        cwd=str(Path(spindle.__file__).parent.parent),
        env={**os.environ, "SPINDLE_HOME": str(home)},
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == {"done": "complete", "failed": "error"}
    assert sorted(path.name for path in (spools / "archive").iterdir()) == ["done", "failed"]
    assert (spools / "archive" / "done" / "done.stdout").read_text() == "output of done"
    assert (spools / "starting.json").exists()


# --- retention --------------------------------------------------------------


@pytest.mark.parametrize("archived", [False, True], ids=["live", "archived"])
def test_retention_removes_saved_transcript_of_released_pre_episode_owner(monkeypatch, archived):
    sid = "legacy-owner"
    record = legacy(sid, days=0)
    lock = acquire_ownership_lock(spindle._get_owner_lock_path(sid))
    try:
        with subprocess.Popen(["sleep", "30"]) as owner:
            try:
                identity = ProcessIdentity(
                    pid=owner.pid,
                    birth_token=spindle._process_start_time(owner.pid),
                    namespace=capture_pid_namespace(),
                    owner_generation=1,
                    child_pgid=None,
                    lock_device=lock.device,
                    lock_inode=lock.inode,
                    lock_created=True,
                )
            finally:
                owner.terminate()
    finally:
        lock.close()
    spindle._get_owner_identity_path(sid).write_text(json.dumps(identity.to_dict()))
    spindle._get_owner_exit_path(sid).write_text(
        json.dumps({"owner_generation": 1, "provider_reaped": True, "cleanup_outcome": "cleaned"})
    )
    assert "owner_episode" not in record
    assert spindle._read_current_owner_identity(sid) == identity
    assert spindle._reconcile_spool_ownership(record).state == "terminalizable"
    transcript = spindle._get_transcript_path(sid)
    transcript.parent.mkdir(exist_ok=True)
    transcript.write_bytes(spindle._get_output_path(sid).read_bytes())
    if archived:
        age_spool(sid)
        archive(sid)
        assert transcript.is_file()
    monkeypatch.setattr(spindle, "SPOOL_RETENTION_HOURS", 24)
    spindle._cleanup_old_spools()
    assert spindle._lookup_spool(sid) is None
    assert not transcript.exists()


def test_a_retention_limit_applies_to_archived_records(episode, monkeypatch):
    legacy("ancient", created_at=(datetime.now() - timedelta(days=60)).isoformat())
    legacy("younger", created_at=(datetime.now() - timedelta(days=9)).isoformat())
    episode("ancient-episode")
    record = spindle._read_spool("ancient-episode")
    record["created_at"] = (datetime.now() - timedelta(days=60)).isoformat()
    spindle._write_spool("ancient-episode", record)
    age_spool("ancient-episode")
    transcripts = {sid: spindle._get_transcript_path(sid) for sid in ("ancient", "ancient-episode", "orphan")}
    for sid, transcript in transcripts.items():
        transcript.parent.mkdir(exist_ok=True)
        transcript.write_text(f"saved transcript for {sid}")
    for sid in ("ancient", "younger", "ancient-episode"):
        archive(sid)
    monkeypatch.setattr(spindle, "SPOOL_RETENTION_HOURS", 24 * 30)
    spindle._cleanup_old_spools()
    assert spindle._lookup_spool("ancient") is None
    assert spindle._lookup_spool("ancient-episode") is None
    assert not transcripts["ancient-episode"].exists()
    for sid in ("ancient", "orphan"):
        assert transcripts[sid].read_text() == f"saved transcript for {sid}"
    assert spindle._lookup_spool("younger")["id"] == "younger"


def test_without_a_limit_archived_records_are_kept(monkeypatch):
    monkeypatch.setattr(spindle, "SPOOL_RETENTION_HOURS", None)
    legacy("ancient", created_at="2020-01-01T00:00:00")
    archive("ancient")
    spindle._cleanup_old_spools()
    assert spindle._lookup_spool("ancient")["id"] == "ancient"


# --- the record lock file -----------------------------------------------------


def test_a_lock_file_removed_between_open_and_flock_is_not_trusted(monkeypatch):
    # The orphaned-lock sweep removes record-less lock files. A locker that
    # opened the old file must not believe it holds the lock afterwards.
    path = spindle._get_lock_path("contended")
    path.write_text("")
    real_flock = spindle.fcntl.flock
    removed = []

    def flock(fd, operation):
        if not removed and operation & spindle.fcntl.LOCK_EX:
            removed.append(fd)
            os.unlink(path)
        return real_flock(fd, operation)

    monkeypatch.setattr(spindle.fcntl, "flock", flock)
    with spindle._spool_lock("contended") as acquired:
        assert acquired and removed
        monkeypatch.setattr(spindle.fcntl, "flock", real_flock)
        with spindle._spool_lock("contended", blocking=False) as second:
            assert second is False


def test_the_orphaned_lock_sweep_never_removes_a_held_lock():
    path = spindle._get_lock_path("orphan")
    path.write_text("")
    age(path, 2)
    with spindle._spool_lock("orphan") as acquired:
        assert acquired
        spindle._cleanup_old_spools()
        assert path.exists()
    spindle._cleanup_old_spools()
    assert not path.exists()


def test_doctor_counts_archived_records():
    legacy("old")
    legacy("recent", days=0)
    archive("old")
    report = spindle._doctor_storage_check()
    assert report["status"] == "ok"
    assert report["data"]["spools"] == 1
    assert report["data"]["archived_spools"] == 1
    assert "1 archived" in report["detail"]


# --- migration of a mixed legacy store ------------------------------------------


def test_migration_of_a_mixed_legacy_store_is_bounded_and_loses_nothing(episode, tmp_path, monkeypatch):
    monkeypatch.setattr(spindle, "SPOOL_RETENTION_HOURS", None)
    eligible, ineligible = set(), set()
    for index in range(40):
        episode(f"ep{index:03d}")
        eligible.add(f"ep{index:03d}")
    for index in range(360):
        sid = f"lg{index:03d}"
        legacy(sid, status=("complete", "error", "timeout", "abandoned")[index % 4])
        eligible.add(sid)
    for index in range(30):
        legacy(f"young{index:02d}", days=0)
        ineligible.add(f"young{index:02d}")
    for index in range(10):
        episode(f"so{index:02d}")
        record = spindle._read_spool(f"so{index:02d}")
        record.pop("terminal_origin")
        spindle._write_spool(f"so{index:02d}", record)
        age_spool(f"so{index:02d}")
        ineligible.add(f"so{index:02d}")
    for index in range(20):
        sid = f"noid{index:02d}"
        legacy(sid)
        record = spindle._read_spool(sid)
        del record["id"]
        spindle._get_spool_path(sid).write_text(json.dumps(record))
        age_spool(sid)
        ineligible.add(sid)
    for index in range(20):
        legacy(f"live{index:02d}", status=("pending", "running")[index % 2])
        ineligible.add(f"live{index:02d}")
    worktree = tmp_path / "worktrees" / "kept"
    worktree.mkdir(parents=True)
    for index in range(10):
        legacy(f"shard{index:02d}", shard={"worktree_path": str(worktree)})
        ineligible.add(f"shard{index:02d}")
    for index in range(10):
        legacy(f"owing{index:02d}", owner_convergence=PENDING_OBLIGATION)
        ineligible.add(f"owing{index:02d}")
    for name, text in (("export", json.dumps([{"id": "x"}])), ("garbled", "{not json")):
        (store() / f"{name}.json").write_text(text)
        age(store() / f"{name}.json")
    assert (len(eligible), len(ineligible)) == (400, 100)

    before = {sid: (spindle._read_spool(sid), tree_bytes(store(), sid)) for sid in eligible | ineligible}
    passes, durations = 0, []
    while True:
        moved_before = len(list((store() / "archive").iterdir())) if (store() / "archive").exists() else 0
        started = time.perf_counter()
        spindle._cleanup_old_spools()
        durations.append(time.perf_counter() - started)
        moved = len(list((store() / "archive").iterdir())) - moved_before
        assert moved <= spindle.SPOOL_ARCHIVE_BATCH
        passes += 1
        if moved == 0:
            break
        assert passes < 100
    assert {path.name for path in (store() / "archive").iterdir()} == eligible
    assert {spool.get("id") for spool in spindle._list_spools() if isinstance(spool, dict)} - {None} == (
        ineligible - {f"noid{index:02d}" for index in range(20)}
    )
    for sid, (record, files) in before.items():
        assert spindle._lookup_spool(sid) == record
        assert authoritative_files(sid) == files
    assert (store() / "export.json").exists() and (store() / "garbled.json").exists()
    print(f"\nmigration: {passes} passes, slowest {max(durations) * 1000:.0f} ms")
