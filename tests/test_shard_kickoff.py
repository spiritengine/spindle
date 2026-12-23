"""The prompt handed to each harness versus the coordinator's stored message."""

import json
from pathlib import Path

import pytest

import spindle

HARNESSES = ["claude-code", "codex", "gemini"]
SESSION = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
TASK = "Check the draft.\n" + "ø" * 110
FOLLOW_UP = "  Keep ‘this’ verbatim.\n\n--resume someone-else\n"
REMINDER = (
    "This continues your earlier session. Keep your SKEIN name; do not ignite, torch or complete again unless asked."
)
FIRST = "If this session is continued later, do not ignite again. Keep using the same name, even though it is retired."
KICKOFF = f"""You are working in an isolated SHARD worktree.

Before starting work, orient yourself with SKEIN:
1. Run: skein ignite --message "{TASK[:100]}..."
2. Then: skein --agent NAME ready, using the name ignite printed

After completing work:
1. Commit: git add -A && git commit -m "Your commit message"
2. Tender: skein shard tender example-20261222-001 --summary "What you did" --confidence N
   (confidence 1-10: 10=safe/isolated, 5=needs review, 1=risky)
3. Retire: skein --agent NAME torch && skein --agent NAME complete

{FIRST}

Your task:
{TASK}"""
OLD = KICKOFF.replace(FIRST + "\n\n", "")


@pytest.fixture
def launches(tmp_path, monkeypatch):
    """Run the real launch and store paths, stopping at the process boundary."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(spindle, "SPINDLE_ENV_FILE", tmp_path / "env")
    monkeypatch.setattr(spindle, "_has_skein", lambda _: True)
    monkeypatch.setattr(spindle, "_detect_default_branch", lambda _: "main")
    shard = {"shard_id": "example-20261222-001", "worktree_path": str(tmp_path)}
    monkeypatch.setattr(spindle, "_detect_existing_shard", lambda _: shard)
    monkeypatch.setattr(spindle, "_resolve_codex_binary", lambda *_: "codex")
    monkeypatch.setattr(spindle, "_codex_cli_version", lambda *_: "test")
    monkeypatch.setattr(spindle, "_codex_auth_mode", lambda *_: None)
    monkeypatch.setattr(spindle, "_codex_sandbox_refusal", lambda *_: None)
    monkeypatch.setattr(spindle, "_codex_shard_sandbox_refusal", lambda *_: None)
    monkeypatch.setattr(spindle, "_start_spool_monitor", lambda _: None)
    monkeypatch.setattr(spindle, "_run_store_maintenance", lambda: None)
    monkeypatch.setattr(spindle, "_count_running", lambda: 0)
    captured = {}

    def capture(sid, cmd, cwd, env=None, stdin_path=None):
        if stdin_path:
            prompt = stdin_path.read_text()
        elif "--prompt-file" in cmd:
            prompt = Path(cmd[cmd.index("--prompt-file") + 1]).read_text()
        elif "--prompt" in cmd:
            prompt = cmd[cmd.index("--prompt") + 1]
        elif "-p" in cmd:
            prompt = cmd[cmd.index("-p") + 1]
        else:
            prompt = cmd[-1]
        captured[sid] = (cmd, prompt)
        return 99999

    monkeypatch.setattr(spindle, "_spawn_detached", capture)
    return captured


async def spin(harness, tmp_path, **kwargs):
    result = await spindle.spin.fn(TASK, harness=harness, working_dir=str(tmp_path), wait=False, **kwargs)
    sid = result.content[0].text
    assert spindle._read_spool(sid), sid
    return sid


def finish(sid, session=SESSION):
    record = spindle._read_spool(sid)
    record.update(status="complete", session_id=session)
    spindle._write_spool(sid, record)


@pytest.mark.parametrize("harness", HARNESSES)
async def test_kickoff_and_two_continuations_then_fresh_retry(harness, launches, tmp_path, monkeypatch):
    sid = await spin(harness, tmp_path, shard=True)
    assert launches[sid][1] == KICKOFF
    assert spindle._read_spool(sid)["prompt"] == TASK
    finish(sid)

    # The project can change, and a new process must be able to use the record alone.
    monkeypatch.setattr(spindle, "_has_skein", lambda _: pytest.fail("rechecked on respin"))
    for message in (FOLLOW_UP, "one more"):
        sid = spindle._respin_sync(sid, message)
        cmd, prompt = launches[sid]
        assert cmd[cmd.index("resume" if harness == "codex" else "--resume") + 1] == SESSION
        assert prompt == REMINDER + "\n\n" + message
        stored = f"Continue {SESSION}: {message}"
        assert spindle._read_spool(sid)["prompt"] == stored
        assert json.loads(await spindle.spool_info.fn(sid))["prompt"] == stored
        assert json.loads(await spindle.spools.fn())[sid]["prompt"] == stored[:100]
        finish(sid)

    monkeypatch.setattr(spindle, "_has_skein", lambda _: True)
    retry = await spindle.spool_retry.fn(sid)
    cmd, prompt = launches[retry]
    assert "resume" not in cmd and "--resume" not in cmd
    assert prompt == KICKOFF.replace(TASK[:100] + "...", stored + "...").replace(TASK, stored)
    assert spindle._read_spool(retry)["prompt"] == stored


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("case", ["unsharded", "skeinless", "no-skein", "file", "dir", "site"])
async def test_only_sessions_given_kickoff_get_reminder(harness, case, launches, tmp_path, monkeypatch):
    monkeypatch.setattr(spindle, "_has_skein", lambda _: case != "no-skein")
    options = {}
    if case in {"file", "dir", "site"}:
        target = f"{case}:{tmp_path / 'report'}" if case != "site" else "site:dev"
        options = {"permission": "research+shard", "research_target": target}
        if case == "site":
            monkeypatch.setattr(
                spindle, "_validate_research_target", lambda value, _: spindle._parse_research_target(value)
            )
    sid = await spin(harness, tmp_path, shard=case != "unsharded", skeinless=case == "skeinless", **options)
    # Claude and Gemini still give site researchers the kickoff. Codex does not.
    eligible = case == "site" and harness != "codex"
    assert (FIRST in launches[sid][1]) == eligible
    finish(sid)
    monkeypatch.setattr(spindle, "_has_skein", lambda _: True)
    child = spindle._respin_sync(SESSION, FOLLOW_UP)
    assert launches[child][1] == (REMINDER + "\n\n" if eligible else "") + FOLLOW_UP
    if case != "no-skein":
        retry = await spindle.spool_retry.fn(child)
        assert (FIRST in launches[retry][1]) == eligible
        assert REMINDER not in launches[retry][1]


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("oversized", [True, False])
async def test_rebuild_starts_with_reminder_even_without_session(launches, tmp_path, monkeypatch, stream, oversized):
    monkeypatch.setenv(spindle.CLAUDE_STREAM_DRIVER_ENV, str(int(stream)))
    sid = await spin("claude-code", tmp_path, shard=True)
    finish(sid, None)
    path = spindle._get_transcript_path(sid)
    path.parent.mkdir()
    history = "Earlier work" + ("." * spindle.PROMPT_ARGV_LIMIT if oversized else "")
    path.write_text(json.dumps([{"type": "assistant", "message": {"content": history}}]))
    child = spindle._respin_sync(sid, FOLLOW_UP, rebuild=True)
    cmd, prompt = launches[child]
    assert "--resume" not in cmd
    assert prompt == REMINDER + "\n\n" + spindle._build_transcript_continuation_prompt(
        path.read_text(), FOLLOW_UP, [{"id": "unknown", "source": "forced_rebuild"}]
    )
    assert spindle._get_prompt_path(child).is_file() == oversized
    assert spindle._read_spool(child)["prompt"] == f"Continue {sid} (parked recovery): {FOLLOW_UP}"
    finish(child)
    assert launches[spindle._respin_sync(child, "again")][1] == REMINDER + "\n\nagain"


def legacy_record(tmp_path, harness):
    record = {
        "id": "old",
        "harness": harness,
        "shard": {"shard_id": "example-20261222-001", "worktree_path": str(tmp_path)},
        "session_id": SESSION,
        "prompt": TASK,
        "status": "complete",
        "working_dir": str(tmp_path),
    }
    spindle._write_spool("old", record)
    return record


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("kickoff", [True, False])
def test_legacy_recognizes_only_opening_prompt_for_this_shard(harness, kickoff, tmp_path, launches):
    legacy_record(tmp_path, harness)
    first = OLD if kickoff else "You are working in an isolated SHARD worktree.\n\nAfter completing work:\n" + OLD
    if harness == "codex":
        path = tmp_path / f".codex/sessions/2026/12/22/rollout-date-{SESSION}.jsonl"
        events = [{"type": "session_meta", "payload": {"id": SESSION}}]
        for text in (first, OLD):
            item = {"type": "UserMessage", "content": [{"type": "text", "text": text}]}
            events.append({"type": "event_msg", "payload": {"type": "item_completed", "item": item}})
    elif harness == "gemini":
        path = tmp_path / f".gemini/tmp/project/chats/session-date-{SESSION[:8]}.jsonl"
        events = [{"sessionId": SESSION}]
        events.extend(
            {"type": "user", "content": [{"text": "System instructions: Be brief\n\n" + text}]} for text in (first, OLD)
        )
    else:
        path = tmp_path / f".claude/projects/project/{SESSION}.jsonl"
        events = [{"type": "user", "message": {"content": text}} for text in (first, OLD)]
    path.parent.mkdir(parents=True)
    path.write_text("\n".join(map(json.dumps, events)))
    child = spindle._respin_sync("old", FOLLOW_UP)
    assert launches[child][1] == (REMINDER + "\n\n" if kickoff else "") + FOLLOW_UP
    path.unlink()
    finish(child)
    again = spindle._respin_sync(child, "next")
    assert launches[again][1] == (REMINDER + "\n\n" if kickoff else "") + "next"


def test_legacy_gemini_checks_full_session_and_shard(tmp_path, launches):
    legacy_record(tmp_path, "gemini")
    path = tmp_path / f".gemini/tmp/project/chats/session-date-{SESSION[:8]}.json"
    path.parent.mkdir(parents=True)
    for session, text, expected in [
        (SESSION + "other", OLD, False),
        (SESSION, OLD.replace("example-", "another-"), False),
        (SESSION, OLD, True),
    ]:
        path.write_text(json.dumps({"sessionId": session, "messages": [{"type": "user", "content": text}]}))
        child = spindle._respin_sync("old", FOLLOW_UP)
        assert launches[child][1] == (REMINDER + "\n\n" if expected else "") + FOLLOW_UP


def test_legacy_claude_rebuild_uses_transcript_even_without_session(tmp_path, launches):
    legacy_record(tmp_path, "claude-code")
    finish("old", None)
    path = spindle._get_transcript_path("old")
    path.parent.mkdir()
    path.write_text(json.dumps({"type": "user", "message": {"content": [{"type": "text", "text": OLD}]}}))
    child = spindle._respin_sync("old", FOLLOW_UP, rebuild=True)
    assert launches[child][1].startswith(REMINDER + "\n\nPrevious conversation transcript")


@pytest.mark.parametrize("harness", HARNESSES)
def test_legacy_shard_and_coordinator_text_alone_do_not_prove_kickoff(tmp_path, launches, harness):
    record = legacy_record(tmp_path, harness)
    record["prompt"] = OLD
    spindle._write_spool("old", record)
    child = spindle._respin_sync("old", FOLLOW_UP)
    assert launches[child][1] == FOLLOW_UP


async def test_rebuilding_a_respin_does_not_repeat_the_replayed_reminder(tmp_path, launches):
    original = await spin("claude-code", tmp_path, shard=True)
    finish(original)
    continued = spindle._respin_sync(original, "look at this")
    finish(continued)
    path = spindle._get_transcript_path(continued)
    path.parent.mkdir()
    path.write_text(json.dumps({"type": "user", "message": {"content": launches[continued][1]}}))
    rebuilt = spindle._respin_sync(continued, FOLLOW_UP, rebuild=True)
    prompt = launches[rebuilt][1]
    assert prompt.startswith(REMINDER + "\n\n")
    assert prompt.count(REMINDER) == 1
    assert "[user] look at this" in prompt
    assert prompt.endswith(FOLLOW_UP)


def test_legacy_codex_respin_checks_the_original_thread_even_if_first_spool_is_gone(tmp_path, launches):
    record = legacy_record(tmp_path, "codex")
    record.update(prompt=f"Continue {SESSION}: a later task", tags=["codex", "respin"])
    spindle._write_spool("old", record)
    path = tmp_path / f".codex/sessions/2026/12/22/rollout-date-{SESSION}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"type": "event_msg", "payload": {"type": "user_message", "message": OLD}}))
    again = spindle._respin_sync("old", "next")
    assert launches[again][1] == REMINDER + "\n\nnext"


@pytest.mark.parametrize("contents", [b"{broken", b"\xff", b'{"type":"user","message":12}'])
def test_legacy_bad_history_does_not_block_resume(tmp_path, launches, contents):
    legacy_record(tmp_path, "claude-code")
    path = tmp_path / f".claude/projects/project/{SESSION}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes(contents)
    assert launches[spindle._respin_sync("old", FOLLOW_UP)][1] == FOLLOW_UP


@pytest.mark.parametrize("reuse", [False, True])
async def test_gemini_session_directory_survives_both_respins(tmp_path, launches, monkeypatch, reuse):
    worktree = tmp_path / "worktrees" / "example-20261222-001"
    subdir = worktree / "pkg"
    subdir.mkdir(parents=True)
    shard = {"shard_id": worktree.name, "worktree_path": str(worktree)}
    monkeypatch.setattr(spindle, "_detect_existing_shard", lambda _: shard if reuse else None)
    monkeypatch.setattr(spindle, "_spawn_shard", lambda *a, **kw: (shard, None))
    captured = spindle._spawn_detached
    directories = []

    def capture(sid, cmd, cwd, env=None):
        directories.append(cwd)
        return captured(sid, cmd, cwd, env)

    monkeypatch.setattr(spindle, "_spawn_detached", capture)
    first = await spin("gemini", subdir if reuse else tmp_path, shard=True)
    finish(first)
    child = spindle._respin_sync(first, "again")
    finish(child)
    second = spindle._respin_sync(child, FOLLOW_UP)
    assert directories == [str(subdir if reuse else worktree)] * 3
    assert launches[second][1] == REMINDER + "\n\n" + FOLLOW_UP


@pytest.mark.parametrize("harness", HARNESSES)
async def test_retry_original_is_a_new_session_with_exactly_one_kickoff(harness, tmp_path, launches):
    original = await spin(harness, tmp_path, shard=True)
    finish(original)
    retry = await spindle.spool_retry.fn(original)
    assert launches[retry][1] == KICKOFF
    assert spindle._read_spool(retry)["session_id"] is None


@pytest.mark.parametrize("harness", HARNESSES)
async def test_recovery_and_search_use_original_respin_record(harness, tmp_path, launches):
    original = await spin(harness, tmp_path, shard=True)
    finish(original)
    child = spindle._respin_sync(original, FOLLOW_UP)
    spindle._PROC_HANDLES.clear()
    spindle._recovery_pass()
    record = spindle._read_spool(child)
    assert record["session_id"] == SESSION
    assert record["prompt"] == f"Continue {SESSION}: {FOLLOW_UP}"
    assert record["skein_kickoff"] is True
    hits = json.loads(await spindle.spool_search.fn("verbatim", field="prompt"))
    assert [hit["id"] for hit in hits] == [child]
    assert (await spindle.spool_search.fn(REMINDER, field="prompt")).startswith("No spools found")


def test_legacy_gemini_quoted_kickoff_in_system_prompt_is_not_a_kickoff(tmp_path, launches):
    record = legacy_record(tmp_path, "gemini")
    record["system_prompt"] = "Discuss this example:\n" + OLD
    spindle._write_spool("old", record)
    prompt = f"System instructions: {record['system_prompt']}\n\nYou are working in an isolated SHARD worktree.\n\nAfter completing work:"
    path = tmp_path / f".gemini/tmp/project/chats/session-date-{SESSION[:8]}.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"sessionId": SESSION, "messages": [{"type": "user", "content": prompt}]}))
    assert launches[spindle._respin_sync("old", FOLLOW_UP)][1] == FOLLOW_UP


def test_legacy_unreadable_claude_replay_still_resumes(tmp_path, launches):
    legacy_record(tmp_path, "claude-code")
    path = spindle._get_transcript_path("old")
    path.parent.mkdir()
    path.write_bytes(b"\xff")
    assert launches[spindle._respin_sync("old", FOLLOW_UP)][1] == FOLLOW_UP


@pytest.mark.parametrize("role", ["user", "assistant"])
def test_legacy_rebuilt_session_checks_only_opening_user_text(tmp_path, launches, role):
    record = legacy_record(tmp_path, "claude-code")
    record.update(parked_recovery_of="parent", tags=["respin"], prompt="Continue parent (parked recovery): again")
    spindle._write_spool("old", record)
    history = json.dumps([{"type": role, "message": {"content": OLD}}])
    opening = spindle._build_transcript_continuation_prompt(history, "again")
    path = spindle._get_transcript_path("old")
    path.parent.mkdir()
    path.write_text(json.dumps({"type": "user", "message": {"content": opening}}))
    child = spindle._respin_sync("old", FOLLOW_UP)
    assert launches[child][1] == (REMINDER + "\n\n" if role == "user" else "") + FOLLOW_UP
