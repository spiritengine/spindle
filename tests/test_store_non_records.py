"""JSON in the spool store that is not a spool record never breaks Spindle.

A spool record is a JSON object. Anything else in ``<store>/*.json`` (the list
a default ``spool_export`` used to write there, a stray string or number) is
skipped by every scan and lookup, reported once per process, and left in place.
The default export itself goes to ``$SPINDLE_HOME/export.<format>``, as
``spool_export`` documents, never into the store.
"""

import asyncio
import json
import logging
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

import spindle

REPO_ROOT = Path(__file__).resolve().parents[1]

# The first is the shape a default spool_export used to write into the store.
NON_RECORDS = {
    "list": [{"id": "x1234567", "status": "complete", "result": "exported"}],
    "string": "not a spool record",
    "number": 42,
    "null": None,
}


def store() -> Path:
    return Path(spindle.SPINDLE_DIR)


def tool(name):
    obj = getattr(spindle, name)
    return getattr(obj, "fn", obj)


def record(sid: str, **fields) -> dict:
    data = {
        "id": sid,
        "status": "complete",
        "prompt": "the prompt",
        "result": "the result",
        "session_id": f"session-{sid}",
        "created_at": datetime.now().isoformat(),
        "completed_at": datetime.now().isoformat(),
        "tags": ["kept"],
        "working_dir": "/work",
        "harness": "claude-code",
    }
    data.update(fields)
    spindle._write_spool(sid, data)
    return data


@pytest.fixture(autouse=True)
def fresh_report_memory(monkeypatch):
    # raising=False so these tests can show the failures on a tree without it.
    monkeypatch.setattr(spindle, "_NON_RECORD_FILES_REPORTED", set(), raising=False)


def warnings_naming(caplog, name: str) -> list:
    return [r for r in caplog.records if r.levelno >= logging.WARNING and name in r.getMessage()]


# --- spool_export's default file ---------------------------------------------


@pytest.mark.parametrize("fmt", ["json", "md"])
def test_default_export_is_written_beside_the_store_not_into_it(fmt):
    record("abc12345")
    answer = asyncio.run(tool("spool_export")("abc12345", format=fmt))
    expected = store().parent / f"export.{fmt}"
    assert answer == f"Exported 1 spools to {expected}"
    assert expected.is_file()
    assert sorted(p.name for p in store().glob("export.*")) == []


def test_default_json_export_holds_the_records_and_leaves_the_store_listing_alone():
    kept = record("abc12345")
    asyncio.run(tool("spool_export")("all"))
    exported = json.loads((store().parent / "export.json").read_text())
    assert [item["id"] for item in exported] == [kept["id"]]
    assert [spool["id"] for spool in spindle._list_spools()] == ["abc12345"]
    assert spindle._count_running() == 0


def test_an_explicit_output_path_is_still_used(tmp_path):
    record("abc12345")
    target = tmp_path / "elsewhere" / "results.json"
    answer = asyncio.run(tool("spool_export")("abc12345", output_path=str(target)))
    assert answer == f"Exported 1 spools to {target}"
    assert json.loads(target.read_text())[0]["id"] == "abc12345"


# --- every scan and lookup skips a non-record --------------------------------


def _ids(spools) -> set:
    return {spool["id"] for spool in spools}


SCANS = {
    "list_spools": lambda: _ids(spindle._list_spools()) == {"abc12345"},
    "list_spools_with_archive": lambda: _ids(spindle._list_spools(include_archived=True)) == {"abc12345"},
    "count_running": lambda: spindle._count_running() == 0,
    "store_health_failures": lambda: spindle._store_health_failures() == [],
    "recovery_pass": lambda: spindle._recovery_pass() == [],
    "store_supervision_required": lambda: spindle._store_supervision_required() is False,
    "drain_blockers": lambda: spindle._drain_blockers() == [],
    # A miss reads every record; a hit can return before reaching the stray file.
    "find_by_session": lambda: (
        spindle._find_spool_by_session("no-such-session") is None
        and spindle._find_spool_by_session("session-abc12345")["id"] == "abc12345"
    ),
    "supervisor_pass": lambda: spindle._supervisor_pass({}) is False,
    "store_maintenance": lambda: spindle._run_store_maintenance(cleanup=True) is None,
    "doctor_abandoned_custody": lambda: spindle._doctor_abandoned_custody_check()["status"] == "ok",
    "spools_tool": lambda: set(json.loads(asyncio.run(tool("spools")()))) == {"abc12345"},
    "spool_search": lambda: "abc12345" in asyncio.run(tool("spool_search")("prompt")),
    "spool_results": lambda: "abc12345" in asyncio.run(tool("spool_results")()),
    "spool_grep": lambda: "abc12345" in asyncio.run(tool("spool_grep")("result")),
    "spool_stats": lambda: json.loads(asyncio.run(tool("spool_stats")()))["total"] == 1,
    "spool_dashboard": lambda: json.loads(asyncio.run(tool("spool_dashboard")()))["summary"]["total_spools"] == 1,
    "lookup_by_its_name": lambda: spindle._lookup_spool("export") is None,
    "unspool_by_its_name": lambda: asyncio.run(tool("unspool")("export")).startswith(
        "Error: Unknown spool_id 'export'"
    ),
    "unspool_real_record": lambda: asyncio.run(tool("unspool")("abc12345")) == "the result",
}


@pytest.mark.parametrize("shape", sorted(NON_RECORDS))
@pytest.mark.parametrize("scan", sorted(SCANS))
def test_every_scan_skips_a_non_record_and_leaves_it_in_place(scan, shape):
    record("abc12345")
    stray = store() / "export.json"
    stray.write_text(json.dumps(NON_RECORDS[shape]))
    before = stray.read_bytes()
    assert SCANS[scan]()
    assert stray.read_bytes() == before


def test_retention_with_a_limit_skips_a_non_record(monkeypatch):
    old = record("abc12345", created_at="2000-01-01T00:00:00")
    stray = store() / "export.json"
    stray.write_text(json.dumps(NON_RECORDS["list"]))
    monkeypatch.setattr(spindle, "SPOOL_RETENTION_HOURS", 24)
    spindle._cleanup_old_spools()
    assert stray.read_text() == json.dumps(NON_RECORDS["list"])
    assert not spindle._get_spool_path(old["id"]).exists()  # the real record still ages out


def test_a_non_record_is_reported_once_per_process_with_its_path(caplog):
    caplog.set_level(logging.WARNING, logger="spindle")
    record("abc12345")
    stray = store() / "export.json"
    stray.write_text(json.dumps(NON_RECORDS["list"]))
    for _ in range(3):
        spindle._list_spools()
        spindle._count_running()
        spindle._recovery_pass()
        spindle._lookup_spool("export")
        spindle._supervisor_pass({})
    reports = warnings_naming(caplog, "export.json")
    assert len(reports) == 1
    assert str(stray) in reports[0].getMessage()
    assert "not a spool record" in reports[0].getMessage()


@pytest.mark.parametrize(("contents", "warnings"), [("null", 1), ("[]", 1), ("{", 0)])
def test_direct_lookup_validates_live_json_before_archive_fallback(caplog, contents, warnings):
    sid = "shadowed"
    archived = store() / "archive" / sid
    archived.mkdir(parents=True)
    (archived / f"{sid}.json").write_text(json.dumps({"id": sid, "status": "complete"}))
    path = spindle._get_spool_path(sid)
    path.write_text(contents)
    raw = spindle._read_spool(sid)
    assert raw == ([] if contents == "[]" else None)
    assert warnings_naming(caplog, str(path)) == []
    for _ in range(2):
        assert asyncio.run(tool("unspool")(sid)).startswith(f"Error: Unknown spool_id '{sid}'")
        assert len(warnings_naming(caplog, str(path))) == warnings
    spindle._list_spools()
    assert len(warnings_naming(caplog, str(path))) == warnings
    path.unlink()
    assert spindle._lookup_spool(sid) == {"id": sid, "status": "complete"}


def test_each_non_record_file_is_reported_once(caplog):
    caplog.set_level(logging.WARNING, logger="spindle")
    for name, shape in (("export", "list"), ("stray", "number")):
        (store() / f"{name}.json").write_text(json.dumps(NON_RECORDS[shape]))
    spindle._list_spools()
    spindle._list_spools()
    assert len(warnings_naming(caplog, "export.json")) == 1
    assert len(warnings_naming(caplog, "stray.json")) == 1


def test_a_corrupt_record_is_still_skipped_quietly(caplog):
    caplog.set_level(logging.WARNING, logger="spindle")
    record("abc12345")
    (store() / "torn.json").write_text('{"id": "torn", "status": ')
    assert _ids(spindle._list_spools()) == {"abc12345"}
    assert spindle._lookup_spool("torn") is None
    assert warnings_naming(caplog, "torn.json") == []


# --- a fresh process: import, the CLI, the stdio service ---------------------


@pytest.fixture
def stray_store(tmp_path):
    """A real store on disk with one real record and a list-shaped export.json."""
    home = tmp_path / "home"
    spools = home / "spools"
    spools.mkdir(parents=True)
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()
    kept = {
        "id": "abc12345",
        "status": "complete",
        "prompt": "the prompt",
        "result": "the result",
        "created_at": datetime.now().isoformat(),
        "harness": "claude-code",
    }
    (spools / "abc12345.json").write_text(json.dumps(kept))
    (spools / "export.json").write_text(json.dumps(NON_RECORDS["list"]))
    env = os.environ.copy()
    env.update(
        {
            "HOME": str(fake_home),
            "SPINDLE_HOME": str(home),
            "PYTHONPATH": str(REPO_ROOT),
            "PYTHONUNBUFFERED": "1",
        }
    )
    env.pop("SPINDLE_SPOOL_RETENTION_HOURS", None)
    return env, spools


def _run(env, *args, timeout=120):
    return subprocess.run(
        [sys.executable, *args], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=timeout
    )


def _stray_reports(stderr: str) -> list:
    return [line for line in stderr.splitlines() if "export.json" in line]


def test_import_spindle_works_with_a_non_record_in_the_store(stray_store):
    env, spools = stray_store
    done = _run(env, "-c", "import spindle; print('imported', spindle.__version__)")
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("imported ")
    assert len(_stray_reports(done.stderr)) == 1, done.stderr
    assert json.loads((spools / "export.json").read_text()) == NON_RECORDS["list"]


def test_cli_lists_and_reads_real_spools_with_a_non_record_in_the_store(stray_store):
    env, _spools = stray_store
    listed = _run(env, "-m", "spindle", "spools")
    assert listed.returncode == 0, listed.stderr
    assert set(json.loads(listed.stdout)) == {"abc12345"}
    assert len(_stray_reports(listed.stderr)) == 1, listed.stderr
    read = _run(env, "-m", "spindle", "unspool", "abc12345")
    assert read.returncode == 0, read.stderr
    assert json.loads(read.stdout) == {"result": "the result"}


async def test_stdio_service_starts_and_serves_with_a_non_record_in_the_store(stray_store):
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    env, _spools = stray_store
    transport = StdioTransport(
        sys.executable, ["-m", "spindle", "serve"], env=env, cwd=str(REPO_ROOT), keep_alive=False
    )
    async with asyncio.timeout(120):
        async with Client(transport) as client:
            listed = await client.call_tool("spools", {})
            read = await client.call_tool("unspool", {"spool_id": "abc12345"})
    assert set(json.loads(listed.content[0].text)) == {"abc12345"}
    assert read.content[0].text == "the result"
