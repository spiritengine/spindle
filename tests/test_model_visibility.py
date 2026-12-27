"""Model observations are per execution and never feed back into selection."""

import json
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastmcp import Client

import spindle
from spindle import model_visibility as visibility
from tests.owner_convergence_fixtures import causal_episode, cleanup_fact, localize_identities, scenario_clock

# UUIDv7 from the shape of a Codex 0.170 thread created on December 18 UTC.
THREAD = "01a28ad4-5be4-7eb2-9e1c-45577847eabc"
START = datetime(2026, 12, 18, 20, 25, tzinfo=timezone.utc)
LATER = START + timedelta(days=9)
OLD = "gpt-6.2-astra"
NEW = "gpt-6.3-astra"


def lines(*events):
    return "".join(json.dumps(e) + "\n" for e in events)


def capture(thread=THREAD, count=1):
    return lines(
        {"type": "thread.started", "thread_id": thread},
        *[{"type": "turn.started"}] * count,
        {"type": "item.completed", "item": {"type": "agent_message", "text": "answer"}},
        {"type": "turn.completed", "usage": {"output_tokens": 2}},
    )


def header(thread=THREAD):
    return lines({"type": "session_meta", "payload": {"id": thread, "base_instructions": "private content"}})


def started(turn, at=START):
    return lines(
        {"timestamp": at.isoformat(), "type": "event_msg", "payload": {"type": "task_started", "turn_id": turn}}
    )


def context(turn, model, at=START):
    return lines({"timestamp": at.isoformat(), "type": "turn_context", "payload": {"turn_id": turn, "model": model}})


@pytest.fixture
def rollout(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "wrong-home"))
    home = tmp_path / "child"
    path = home / "sessions/2026/12/18" / f"rollout-2026-12-18T15-25-02-{THREAD}.jsonl"
    path.parent.mkdir(parents=True)
    return path


def finish(episode_store, sid, instant):
    clock = scenario_clock(instant)
    episode = causal_episode(
        "released", generation=1, cleanup=cleanup_fact("natural_exit", provider_exit_code=0, clock=clock), clock=clock
    )
    episode_store.bind_lock(sid, localize_identities(episode))
    record = episode_store.read(sid)
    record.update(status="running", owner_episode=episode)
    spindle._write_spool(sid, record)
    spindle._get_output_path(sid).write_text(capture())
    spindle._get_exit_path(sid).write_text("0\n")
    assert spindle._check_and_finalize_spool(sid)
    record = episode_store.read(sid)
    assert record["status"] == "complete" and record["result"] == "answer"
    assert record["cost"] == {"output_tokens": 2}
    assert "_codex_cursor" not in record and "private content" not in json.dumps(record)
    return record


async def test_codex_spin_respin_and_no_new_turn(episode_store, rollout, tmp_path, monkeypatch, capsys):
    commands = {}

    def spawn(sid, cmd, cwd, env):
        commands[sid] = cmd
        return 99999999

    now = START
    monkeypatch.setattr(visibility, "time", SimpleNamespace(time=lambda: now.timestamp()))
    monkeypatch.setattr(spindle, "_resolve_codex_binary", lambda *_: "/fake/codex")
    monkeypatch.setattr(spindle, "_codex_cli_version", lambda *_: "0.170.0")
    monkeypatch.setattr(spindle, "_codex_auth_mode", lambda *_: None)
    monkeypatch.setattr(spindle, "_codex_sandbox_refusal", lambda *_: None)
    monkeypatch.setattr(spindle, "_detect_default_branch", lambda _: "main")
    monkeypatch.setattr(spindle, "_spawn_detached", spawn)
    monkeypatch.setattr(spindle, "_start_spool_monitor", lambda _: None)
    monkeypatch.setattr(spindle, "_run_store_maintenance", lambda **kw: None)
    env = {"CODEX_HOME": str(tmp_path / "child")}
    first = spindle._codex_spin_sync("task", str(tmp_path), "6.2-astra", None, None, None, env)
    assert commands[first][commands[first].index("--model") + 1] == OLD
    assert episode_store.read(first)["observed_model"] is None
    rollout.write_text(header() + started("one") + context("one", OLD))
    original = finish(episode_store, first, START)
    assert original["model"] == original["observed_model"] == OLD

    now = LATER
    second = spindle._respin_sync(first, "continue")
    assert "--model" not in commands[second]
    assert commands[second][-4:-1] == ["resume", THREAD, "--json"]
    with rollout.open("a") as stream:
        stream.write(started("two", LATER) + context("two", NEW, LATER) * 2)
    resumed = finish(episode_store, second, LATER)
    assert "model" not in resumed
    assert resumed["observed_model"] == NEW

    # Even a successful stdout with no corresponding append stays unknown.
    third = spindle._respin_sync(second, "again")
    assert finish(episode_store, third, LATER)["observed_model"] is None
    assert episode_store.read(first)["observed_model"] == OLD

    monkeypatch.setattr(visibility, "_rollout", lambda *_: pytest.fail("listing read a rollout"))
    async with Client(spindle.mcp) as client:
        info = await client.call_tool("spool_info", {"spool_id": second})
        listing = await client.call_tool("spools", {})
    assert json.loads(info.content[0].text)["observed_model"] == NEW
    expected = {first: OLD, second: NEW, third: None}
    assert {k: v["observed_model"] for k, v in json.loads(listing.content[0].text).items()} == expected
    for args in ([], ["--human"]):
        monkeypatch.setattr(sys, "argv", ["spindle", "spools", *args])
        with pytest.raises(SystemExit) as exc:
            spindle.main()
        assert exc.value.code == 0
        output = capsys.readouterr().out
        if args:
            assert "Observed model" in output
            for sid, model in expected.items():
                assert any(sid in row and (model or "unknown") in row for row in output.splitlines())
        else:
            assert {k: v["observed_model"] for k, v in json.loads(output).items()} == expected

    retry = await spindle.spool_retry.fn(second)
    assert commands[retry][commands[retry].index("--model") + 1] == spindle.CODEX_DEFAULT_MODEL


@pytest.fixture
def record(rollout, tmp_path):
    cursor = visibility.codex_cursor({"HOME": str(tmp_path), "CODEX_HOME": "child"}, str(tmp_path), None)
    cursor["start"] = START.timestamp()
    return {
        "harness": "codex",
        "model": "requested",
        "_codex_cursor": cursor,
        "owner_episode": {"cleanup": {"child_exit_observed_at": (LATER + timedelta(seconds=5)).isoformat()}},
    }


def test_repeated_turns_and_delayed_finalization(rollout, record):
    rollout.write_text(header() + started("a") + context("a", OLD) + started("b", LATER) + context("b", NEW, LATER))
    assert visibility.observed_model(record, capture(count=2)) == NEW
    assert visibility.observed_model(record, capture()) is None  # ambiguous extra start
    record["owner_episode"]["cleanup"]["child_exit_observed_at"] = (START + timedelta(seconds=5)).isoformat()
    assert visibility.observed_model(record, capture()) == OLD


@pytest.mark.parametrize(
    "extra",
    [
        "",
        started("b"),
        started("b") + context("a", OLD),
        started("b") + context("b", None),
        started("b") + context("b", ["unexpected"]),
        started("b") + context("b", "bad\nname"),
        started("b") + context("b", NEW) + '{"type":"turn_context",',
        started("b") + context("b", NEW) + context("b", ""),
        started("b") + context("b", NEW, START - timedelta(seconds=1)),
    ],
)
def test_latest_turn_has_no_trustworthy_model(rollout, record, extra):
    rollout.write_text(header() + started("a") + context("a", OLD) + extra)
    assert visibility.observed_model(record, capture(count=2)) is None


def test_exact_session_and_current_execution_required(rollout, record, monkeypatch):
    assert visibility.observed_model(record, capture()) is None
    rollout.write_text(header("wrong") + started("a") + context("a", OLD))
    assert visibility.observed_model(record, capture()) is None
    rollout.write_text(header() + started("a") + context("a", OLD))
    assert visibility.observed_model(record, capture(count=0)) is None
    assert visibility.observed_model(record, capture("../invalid")) is None
    assert visibility.observed_model(record, capture()) == OLD
    assert (
        visibility.observed_model(record, capture().replace('"turn.started"', '"turn.started","turn_id":"b"')) is None
    )
    record["_codex_cursor"]["start"] = LATER.timestamp()
    assert visibility.observed_model(record, capture()) is None
    record["_codex_cursor"]["start"] = START.timestamp()
    monkeypatch.setattr(visibility, "_MAX_TURN_BYTES", 1)
    assert visibility.observed_model(record, capture()) is None


def test_resume_rejects_changed_identity_or_missing_baseline(rollout, record, tmp_path):
    env = {"CODEX_HOME": str(tmp_path / "child")}
    assert visibility.codex_cursor(env, str(tmp_path), THREAD) is None
    rollout.write_text(header() + started("a") + context("a", OLD))
    cursor = visibility.codex_cursor(env, str(tmp_path), THREAD)
    cursor["start"] = START.timestamp()
    record["_codex_cursor"] = cursor
    old = rollout.rename(tmp_path / "old")
    rollout.write_text(old.read_text() + started("b") + context("b", NEW))
    assert visibility.observed_model(record, capture()) is None


@pytest.mark.parametrize(
    "harness,data,expected",
    [
        ("claude-code", [{"type": "system", "subtype": "init", "model": "init-model"}], "init-model"),
        ("claude-code", {"type": "result", "modelUsage": {"only": {}}}, "only"),
        ("claude-code", {"type": "result", "modelUsage": {"a": {}, "b": {}}}, None),
        ("gemini", {"stats": {"models": {"gemini-flash": {}}}}, "gemini-flash"),
        ("gemini", {"stats": {"models": {"a": {}, "b": {}}}}, None),
        ("gemini", {"stats": {"models": {"b": {"roles": {"tool": {}}}}}}, None),
        ("gemini", {"stats": {"models": {"a": {"roles": {"main": {}}}, "b": {"roles": {"tool": {}}}}}}, "a"),
        (
            "antigravity",
            {"event": "init", "conversation_id": "abc", "init": {"model": "gemini-helium-low"}},
            "gemini-helium-low",
        ),
        ("kimi", {"role": "assistant", "content": "model: untrusted"}, None),
    ],
)
def test_non_codex_observations(harness, data, expected):
    record = {"harness": harness, "model": "requested"}
    assert visibility.observed_model(record, json.dumps(data)) == expected
    assert visibility.observed_model(record, "not json") is None


def test_claude_driver_prefers_main_assistant_over_init_subagent_and_aggregate_usage():
    stdout = lines(
        {"type": "system", "subtype": "init", "model": "at-init"},
        {"type": "assistant", "message": {"model": "main"}},
        {"type": "assistant", "parent_tool_use_id": "sub", "message": {"model": "child"}},
        {"type": "result", "modelUsage": {"child": {}, "main": {}}},
    )
    record = {"claude_protocol": spindle.CLAUDE_PROTOCOL_STREAM_V1, "model": "requested", "profile": "alternate"}
    assert visibility.observed_model(record, stdout) == "main"
