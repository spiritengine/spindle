"""Antigravity tests use captured protocol shapes, fake agy, and local mounts."""

import json
import os
import shutil
import subprocess
import sys

import pytest

import spindle
from spindle import antigravity

SESSION = "31b1656d-2bd7-4fd8-93e9-03b0ddffd93c"
USAGE = {
    "input_tokens": 13042,
    "output_tokens": 270,
    "thinking_tokens": 192,
    "cache_read_tokens": 0,
    "total_tokens": 13312,
}
DENIAL_STDERR = (
    'jetski: no output produced — a tool required the "command" permission that headless mode '
    "cannot prompt for, so it was auto-denied. Add an allow-rule under permissions.allow in settings.json."
)


def stream(*events, **final_fields):
    final = {
        "conversation_id": SESSION,
        "status": "SUCCESS",
        "response": "worker result",
        "duration_seconds": 1.5,
        "num_turns": 1,
        "usage": USAGE,
    }
    final.update(final_fields)
    events = (
        {"event": "init", "conversation_id": SESSION, "init": {"model": "gemini-4-hydrogen-low"}},
        *events,
        {"event": "result", "result": final},
    )
    return "".join(json.dumps(event) + "\n" for event in events)


def tool_error(message):
    return {
        "event": "step_update",
        "step_update": {
            "state": "ERROR",
            "step_type": "tool",
            "tool_info": {"error": {"type": "TOOL_ERROR", "message": message}},
        },
    }


@pytest.mark.parametrize(
    ("stdout", "stderr", "code", "reason"),
    [
        (stream(), "", 0, None),
        (stream(response="This text discusses permission check failed for write_file."), "", 0, None),
        (stream(tool_error("Permission denied (os error 13)")), "", 0, None),
        (
            stream(response="", denied_actions=[{"action": "command", "display_name": "Bash"}]),
            "",
            0,
            "explicitly refused",
        ),
        (stream(), DENIAL_STDERR, 0, "explicitly refused"),
        (
            stream(tool_error('permission check failed for write_file "/fixture": Matches user-configured deny rule.')),
            "",
            0,
            "explicitly refused",
        ),
        (stream(status="ERROR", error={"message": "quota exhausted"}), "", 0, "quota exhausted"),
        (stream(), "provider quit", 1, "exited with code 1"),
        (stream(), "", None, "exit status unavailable"),
        (stream(response=" \n"), "", 0, "without an assistant answer"),
        (stream(conversation_id="other"), "", 0, "consistent conversation ID"),
        (stream() + "{", "", 0, "malformed stream-json"),
        (stream() + stream(), "", 0, "malformed stream-json"),
    ],
)
def test_natural_result(stdout, stderr, code, reason):
    parsed = antigravity.natural_result(stdout, stderr, code)
    assert parsed["status"] == ("error" if reason else "complete")
    if reason:
        assert reason in parsed["error"]
    else:
        assert parsed["error"] is None
    assert parsed["session_id"]
    assert parsed["cost"] == USAGE


@pytest.mark.parametrize("stdout", ["", "noise\n", '{"event":"result","result":{}}\n', '{"event":"init"}\n'])
def test_missing_terminal_result_fails(stdout):
    parsed = antigravity.natural_result(stdout, "", 0)
    assert parsed["status"] == "error"
    assert parsed["cost"] is None


def test_usage_keeps_exact_valid_fields_without_resumming():
    usage = {**USAGE, "total_tokens": 9999, "cache_read_tokens": 10555, "thinking_tokens": True}
    parsed = antigravity.natural_result(stream(usage=usage), "", 1)
    assert parsed["cost"] == {key: value for key, value in usage.items() if key != "thinking_tokens"}


@pytest.mark.parametrize("tier", ["careful", "readonly", "research", "full"])
def test_invocation_pins_policy(tier):
    model = antigravity.model_slug("gemini-4-neon-xhigh")
    command = antigravity.argv("/usr/bin/agy", model, tier, "/literal prompt")
    assert command[-2:] == ["-p", "/literal prompt"]
    assert {"--no-server", "--disable-slash-commands", "stream-json"} <= set(command)
    assert command[command.index("--model") + 1] == "gemini-4-neon-xhigh"
    settings = json.loads(command[command.index("--settings") + 1])
    assert settings["useG1Credits"] is False
    assert settings["modelProvider"] == ""
    assert settings["agentMode"] == ("" if tier == "full" else "auto")
    assert settings["enableTerminalSandbox"] is (tier != "full")
    assert settings["permissions"]["allow"] == (["read_url(*)"] if tier == "research" else [])
    assert settings["permissions"]["deny"] == (["write_file(*)"] if tier == "readonly" else [])
    if tier == "full":
        assert "--sandbox=false" in command and "--dangerously-skip-permissions" in command
        assert "--sandbox" not in command and "--mode" not in command
    else:
        assert command[command.index("--mode") + 1] == "auto"
        assert "--sandbox" in command and "--dangerously-skip-permissions" not in command


@pytest.fixture
def fake_agy(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "agy"
    fake.write_text(
        "#!/usr/bin/python3\n"
        "import errno, json, os, subprocess, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "assert args and '--no-server' in args\n"
        "assert json.loads(args[args.index('--settings') + 1])['useG1Credits'] is False\n"
        "assert not any(key in os.environ for key in ("
        "'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'GOOGLE_APPLICATION_CREDENTIALS', 'AGY_ADC_AUTH'))\n"
        "if args[-2:] == ['login', '--status']:\n"
        "    print('Signed in as fixture@example.invalid (Google OAuth).')\n"
        "    sys.exit(0)\n"
        "assert '--conversation' not in args and '--resume' not in args\n"
        "if args[-1] == 'refuse':\n"
        f"    print({DENIAL_STDERR!r}, file=sys.stderr)\n"
        f"    print({stream(response='', denied_actions=[{'action': 'command'}])!r}, end='')\n"
        "elif args[-1] == 'quota':\n"
        f"    print({stream(status='ERROR', error={'message': 'quota exhausted'})!r}, end='')\n"
        "    sys.exit(1)\n"
        "elif args[-1] == 'timeout':\n"
        f"    print({stream()!r}, end='', flush=True)\n"
        "    import time\n"
        "    time.sleep(30)\n"
        "else:\n"
        f"    print({stream()!r}, end='')\n"
    )
    fake.chmod(0o700)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-only")
    env_file = tmp_path / "inherited-env"
    env_file.write_text("GOOGLE_API_KEY=fixture-only\nAGY_ADC_AUTH=1\n")
    monkeypatch.setattr(spindle, "SPINDLE_ENV_FILE", env_file)
    home = tmp_path / "home"
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    cwd = tmp_path / "project"
    cwd.mkdir()
    return fake, cwd, home


@pytest.mark.parametrize(
    ("prompt", "status", "origin", "exit_code"),
    [
        ("normal", "complete", "natural_success", 0),
        ("refuse", "error", "natural_failure", 0),
        ("quota", "error", "natural_failure", 1),
        ("timeout", "timeout", "accepted_timeout", None),
    ],
)
async def test_owner_converges_through_mcp(fake_agy, prompt, status, origin, exit_code):
    _, cwd, _ = fake_agy
    reply = await spindle.spin.fn(
        prompt,
        working_dir=str(cwd),
        harness="antigravity",
        permission="full",
        model="gemini-4-neon-high",
        timeout=3 if prompt == "timeout" else 30,
        wait_timeout=20,
        env={"GOOGLE_APPLICATION_CREDENTIALS": "/never-forward", "AGY_ADC_AUTH": "1"},
    )
    info = reply.structured_content
    assert info["status"] == status, info
    record = spindle._read_spool(info["spool_id"])
    assert record["model"] == "gemini-4-neon-high"
    assert record["session_id"] == SESSION
    assert record["cost"] == USAGE
    assert record["execution_cwd"] == str(cwd)
    assert record["terminal_origin"] == origin
    assert record["owner_episode"]["phase"] == "released"
    if exit_code is not None:
        assert record["exit_code"] == exit_code
    if status == "complete":
        assert spindle._unspool_sync(record["id"]) == "worker result"
    if prompt == "refuse":
        assert record["error_kind"] == "permission_refused"
    assert spindle._respin_sync(record["id"], "resume").startswith("Error: Antigravity respin is unavailable")
    assert spindle._respin_sync(SESSION, "resume").startswith("Error: Antigravity respin is unavailable")
    before = spindle._get_spool_path(record["id"]).read_bytes()
    assert spindle._check_and_finalize_spool(record["id"])
    assert spindle._get_spool_path(record["id"]).read_bytes() == before


def _spin(cwd, **kwargs):
    return spindle._antigravity_spin_sync("fixture", str(cwd), None, None, 20, None, None, **kwargs)


def test_uncontained_rejects_configured_alternate_provider(fake_agy, monkeypatch):
    _, cwd, home = fake_agy
    settings = home / ".gemini/antigravity-cli/settings.json"
    settings.write_text('{"modelProvider":"gemini","useG1Credits":true}')
    monkeypatch.setattr(antigravity, "startup_probe", lambda *args: pytest.fail("probe ran"))
    assert "no alternate provider" in _spin(cwd, permission="full")
    assert settings.read_text() == '{"modelProvider":"gemini","useG1Credits":true}'


def test_cli_discovery_and_dispatch(fake_agy, monkeypatch, capsys):
    _, cwd, _ = fake_agy
    assert spindle._get_harnesses()["antigravity"]["default_model"] == antigravity.DEFAULT_MODEL
    monkeypatch.setattr(
        sys,
        "argv",
        ["spindle", "spin", "fixture", "--harness", "antigravity", "--permission", "full", "--working-dir", str(cwd)],
    )
    seen = []

    def launch(*args, **kwargs):
        seen.append((args, kwargs))
        return "antigravity-fixture"

    monkeypatch.setattr(spindle, "_antigravity_spin_sync", launch)
    with pytest.raises(SystemExit) as outcome:
        spindle.main()
    assert outcome.value.code == 0
    assert seen[0][0][:2] == ("fixture", str(cwd))
    assert seen[0][1]["permission"] == "full"
    assert json.loads(capsys.readouterr().out)["spool_id"] == "antigravity-fixture"


def _bwrap():
    binary = shutil.which("bwrap")
    if not binary:
        pytest.skip("bubblewrap is unavailable")
    probe = subprocess.run(
        [binary, "--ro-bind", "/", "/", "--unshare-pid", "--", "/bin/true"],
        capture_output=True,
        timeout=5,
    )
    if probe.returncode:
        pytest.skip(f"bubblewrap PID namespaces unavailable: {probe.stderr.decode().strip()}")
    return binary


@pytest.mark.ns_required
@pytest.mark.parametrize("kind", [None, "site", "file", "dir"])
def test_readonly_and_research_mounts_enforce_writes(fake_agy, kind):
    binary, cwd, home = fake_agy
    bwrap = _bwrap()
    state = home / ".gemini/antigravity-cli"
    config = state / "settings.json"
    config.write_text("interactive settings")
    sample = cwd / "readme"
    sample.write_text("fixture")
    (cwd / "reports").mkdir()
    report = cwd / "reports" / ("result.txt" if kind == "file" else "new-dir")
    denied = cwd / "reports" / "sibling"
    target = {"type": kind, "path": str(report)} if kind else None
    prefix, paths = antigravity.containment(bwrap, str(cwd), state, [], [binary, spindle.SPINDLE_DIR], target)
    destination = report / "result.txt" if kind == "dir" else report
    script = (
        'test "$(cat "$1")" = fixture || exit 6\n'
        'touch "$2" 2>/dev/null && exit 7\n'
        'touch "$TMPDIR/scratch" && printf private > "$3" || exit 8\n'
        'if [ "$4" -eq 1 ]; then printf report > "$5"; fi\n'
    )
    command = [
        "/bin/sh",
        "-c",
        script,
        "probe",
        str(sample),
        str(denied),
        str(config),
        str(int(kind in {"file", "dir"})),
        str(destination),
    ]
    probe = subprocess.run(
        [*prefix, *antigravity.checked_command(str(cwd), state, paths, command)],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert probe.returncode == 0, probe.stderr
    assert not denied.exists()
    assert config.read_text() == "interactive settings"
    if kind in {"file", "dir"}:
        assert destination.read_text() == "report"
    else:
        assert not destination.exists()


def test_mount_grants_reject_aliased_file(fake_agy):
    binary, cwd, home = fake_agy
    state = home / ".gemini/antigravity-cli"
    source = cwd / "protected"
    source.write_text("fixture")
    target = cwd / "aliased"
    target.symlink_to(source)
    args = ("/usr/bin/bwrap", str(cwd), state, [], [binary], {"type": "file", "path": str(target)})
    with pytest.raises(ValueError, match="symlinks"):
        antigravity.containment(*args)
    target.unlink()
    target.hardlink_to(source)
    with pytest.raises(ValueError, match="one link"):
        antigravity.containment(*args)


def test_containment_failure_never_starts_provider(fake_agy, monkeypatch):
    _, cwd, _ = fake_agy
    find = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, **kwargs: None if name == "bwrap" else find(name, **kwargs))
    monkeypatch.setattr(spindle, "_start_spool_process", lambda *args: pytest.fail("provider was started"))
    assert "require bubblewrap" in _spin(cwd, permission="readonly")
    assert "require bubblewrap" in _spin(cwd, permission="full", shard=True)


def test_probe_failure_keeps_readonly_retry_policy(fake_agy, monkeypatch):
    _, cwd, _ = fake_agy

    def failed_probe(*args):
        raise ValueError("fixture containment failure")

    find = shutil.which
    monkeypatch.setattr(
        shutil, "which", lambda name, **kwargs: "/fake/bwrap" if name == "bwrap" else find(name, **kwargs)
    )
    monkeypatch.setattr(antigravity, "startup_probe", failed_probe)
    monkeypatch.setattr(spindle, "_start_spool_process", lambda *args: pytest.fail("provider was started"))
    assert _spin(cwd, permission="readonly") == "Error: fixture containment failure"
    (record_path,) = spindle.SPINDLE_DIR.glob("antigravity-*.json")
    record = json.loads(record_path.read_text())
    assert record["permission"] == "readonly"
    assert record["status"] == "error"
    assert record["model"] == antigravity.DEFAULT_MODEL


async def test_retry_repeats_policy_and_shard_intent_after_startup_failure(fake_agy, monkeypatch):
    _, cwd, _ = fake_agy
    before = {
        "harness": "antigravity",
        "permission": "research+shard",
        "research_target": "site:fixture",
        "shard_requested": True,
        "working_dir": str(cwd),
        "status": "error",
        "prompt": "research task",
        "model": "gemini-4-neon-xhigh",
        "timeout_disabled": True,
        "skeinless": True,
    }
    monkeypatch.setattr(spindle, "_lookup_spool", lambda _: before)
    seen = []

    def launch(*args, **kwargs):
        seen.append((args, kwargs))
        return "antigravity-retry"

    monkeypatch.setattr(spindle, "_antigravity_spin_sync", launch)
    assert await spindle.spool_retry.fn("old") == "antigravity-retry"
    args, kwargs = seen[0]
    assert args[:5] == ("research task", str(cwd), "gemini-4-neon-xhigh", None, 0)
    assert kwargs["shard"] is True
    assert kwargs["skeinless"] is True
    assert kwargs["permission"] == "research+shard"
    assert kwargs["research_target"] == "site:fixture"


def test_research_site_preamble_and_outer_mount_policy(fake_agy, monkeypatch):
    _, cwd, _ = fake_agy
    monkeypatch.setattr(spindle, "_validate_research_target", lambda target, _: spindle._parse_research_target(target))
    monkeypatch.setattr(antigravity, "startup_probe", lambda *args: None)
    find = shutil.which
    monkeypatch.setattr(
        shutil, "which", lambda name, **kwargs: "/fake/bwrap" if name == "bwrap" else find(name, **kwargs)
    )
    launched = []
    monkeypatch.setattr(spindle, "_start_spool_process", lambda *args: launched.append(args))
    assert _spin(cwd, permission="research", research_target="site:fixture").startswith("antigravity-")
    record, command, actual_cwd, _ = launched[0]
    assert actual_cwd == str(cwd)
    assert record["filesystem_boundary"]["writable_paths"] == []
    assert command[0] == "/fake/bwrap"
    assert command[-2] == "-p"
    assert "skein post <type> fixture" in command[-1]
    assert "host Python" in command[-1] and "ModuleNotFoundError" in command[-1] and "ordinary review" in command[-1]


@pytest.mark.ns_required
@pytest.mark.parametrize("permission", ["careful", "full"])
async def test_shard_owner_uses_actual_worktree_and_required_wrapper(fake_agy, permission):
    _bwrap()
    fake, repo, _ = fake_agy
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True, timeout=5)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "--allow-empty",
            "-m",
            "base",
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        timeout=5,
    )
    sibling = repo / "protected"
    sibling.write_text("base")
    # Make the fixture perform a normal workspace write and report its actual
    # result. The write beside the worktree must fail under both modes.
    script = fake.read_text().replace(
        "else:\n    print",
        "else:\n"
        "    Path('from-worker').write_text(os.getcwd())\n"
        f"    assert Path({str(sibling)!r}).read_text() == 'base'\n"
        "    try:\n"
        f"        Path({str(sibling)!r}).write_text('changed')\n"
        "    except OSError as exc:\n"
        "        assert exc.errno == errno.EROFS\n"
        "    else:\n"
        "        raise AssertionError('host write succeeded')\n"
        "    subprocess.run(['git', 'add', 'from-worker'], check=True, capture_output=True)\n"
        "    subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',\n"
        "                    'commit', '-m', 'worker commit'], check=True, capture_output=True)\n"
        "    print",
    )
    fake.write_text(script)
    reply = await spindle.spin.fn(
        "shard fixture",
        working_dir=str(repo),
        harness="antigravity",
        permission=permission,
        shard=True,
        skeinless=True,
        base_branch="main",
        timeout=30,
        wait_timeout=15,
    )
    assert reply.structured_content["status"] == "complete", reply.structured_content
    record = spindle._read_spool(reply.structured_content["spool_id"])
    worktree = repo / "worktrees" / record["id"]
    assert record["execution_cwd"] == str(worktree)
    assert record["shard_created_by_spool"] is True
    assert record["filesystem_boundary"]["kind"] == "bwrap"
    assert str(worktree) in record["filesystem_boundary"]["writable_paths"]
    assert (worktree / "from-worker").read_text() == str(worktree)
    assert sibling.read_text() == "base"
    log = subprocess.check_output(["git", "log", "-1", "--format=%s"], cwd=worktree, text=True, timeout=5)
    assert log.strip() == "worker commit"
