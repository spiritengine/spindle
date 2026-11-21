"""Kimi Code 2.7 prompt protocol and subscription configuration regressions."""

import json
from pathlib import Path

import pytest

import spindle
from spindle.owner_episode_convergence import _natural_proposal


def stream(*events):
    return "\n".join(json.dumps(event) for event in events)


VERSION = {"role": "meta", "type": "system.version", "version": "2.7.0"}
HINT = {
    "role": "meta",
    "type": "session.resume_hint",
    "session_id": "session_test",
    "content": "To resume: kimi -r session_test",
}
RECORD = {"harness": "kimi", "kimi_protocol": "code-2"}


def test_code_answer_and_session_are_extracted_without_ui_or_tool_text():
    answer = ("Unicode brick 🧱; literal • bullet belongs to answer.\n" * 200) + "END"
    stdout = stream(
        VERSION,
        {"role": "assistant", "content": "I will run it", "tool_calls": [{"id": "call1"}]},
        {"role": "tool", "content": "shell output"},
        {"role": "assistant", "content": answer},
        HINT,
    )
    result = _natural_proposal(RECORD, stdout, "benign warning", 0)
    assert result["status"] == "complete"
    assert result["result"] == answer
    assert result["session_id"] == "session_test"


FAILED_TURN_STDERR = """Warning: [loop_control] 'max_retries_per_step' is deprecated and no longer used; rename it to 'max_attempts_per_step'. Run /update-config to fix it.
error: failed to run prompt: Prompt turn ended with reason: failed
See log: /home/example/.kimi-code/logs/kimi-code.log
"""


def test_failed_login_uses_last_retry_cause_from_capture():
    # Kimi 2.7.0 failed-login capture from the reviewer (token label redacted).
    captured = (
        '{"role":"meta","type":"turn.step.retrying","failed_attempt":1,"next_attempt":2,'
        '"max_attempts":10,"delay_ms":615.773111919087,"error_name":"provider",'
        '"error_message":"Error: The provided authorization grant is invalid"}\n'
        '{"role":"meta","type":"turn.step.retrying","failed_attempt":9,"next_attempt":10,'
        '"max_attempts":10,"delay_ms":32453.16369091648,"error_name":"provider",'
        '"error_message":"Error: Stored token for \\"redacted\\" was rejected; re-login required."}'
    )
    result = _natural_proposal(RECORD, stream(VERSION) + "\n" + captured, FAILED_TURN_STDERR, 1)
    assert result["status"] == "error"
    assert result["error"] == 'Error: Stored token for "redacted" was rejected; re-login required.'


def test_rate_limit_retry_source_fixture():
    # Synthetic 429 from Kimi's prompt-render.ts writeRetrying and the
    # APIProviderRateLimitError status field. This was not a live 429 capture.
    event = {
        "role": "meta",
        "type": "turn.step.retrying",
        "failed_attempt": 1,
        "next_attempt": 2,
        "max_attempts": 2,
        "delay_ms": 500,
        "error_name": "provider",
        "error_message": "Rate limit exceeded",
        "status_code": 429,
    }
    result = _natural_proposal(RECORD, stream(VERSION, event), FAILED_TURN_STDERR, 1)
    assert result["status"] == "error"
    assert result["error"] == "HTTP 429: Rate limit exceeded"
    recovered = _natural_proposal(
        RECORD, stream(VERSION, event, {"role": "assistant", "content": "recovered"}, HINT), "", 0
    )
    assert recovered["status"] == "complete"


def test_kimi_rejected_model_uses_specific_stderr():
    error = 'error: failed to run prompt: Model "does-not-exist" is not configured in config.toml.'
    result = _natural_proposal(RECORD, stream(VERSION), error, 1)
    assert result["status"] == "error"
    assert result["error"] == error


@pytest.mark.parametrize(
    "stdout,exit_code",
    [
        (stream(VERSION, HINT), 0),
        (stream(VERSION, {"role": "assistant", "content": "answer"}), 0),
        (stream(VERSION, {"role": "assistant", "content": "answer"}, HINT), None),
        (stream(VERSION, {"role": "assistant", "content": "tool preamble", "tool_calls": [{}]}, HINT), 0),
        ("Error code: 429", 0),
    ],
)
def test_incomplete_protocol_never_succeeds(stdout, exit_code):
    assert _natural_proposal(RECORD, stdout, "", exit_code)["status"] == "error"


def test_structured_error_beats_answer():
    result = _natural_proposal(
        RECORD,
        stream(
            VERSION,
            {"role": "assistant", "content": "partial"},
            {"role": "error", "message": "authentication failed"},
            HINT,
        ),
        "",
        0,
    )
    assert result["status"] == "error"
    assert result["error"] == "authentication failed"


def test_config_override_and_alias_identity(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    config = state / "config.toml"
    config.write_text("""[providers."managed:kimi-code"]
type = "kimi"
base_url = "https://api.kimi.ai/coding/v1"
[models."kimi-code/k3"]
provider = "managed:kimi-code"
model = "k3"
[models."kimi-code/k3.1-pro"]
provider = "managed:kimi-code"
model = "k3"
[models."moonshot-ai/kimi-k3"]
provider = "managed:moonshot-ai"
model = "kimi-k3"
""")
    env = {"KIMI_CODE_HOME": "state"}
    assert spindle._kimi_config_path(env, str(tmp_path)) == config
    assert spindle._kimi_registered_models(env, str(tmp_path)) == {"kimi-code/k3"}
    assert spindle._kimi_validate_model("kimi-code/k3", env, str(tmp_path)) is None
    assert "not registered" in spindle._kimi_validate_model("kimi-code/k3.1-pro", env, str(tmp_path))
    config.write_text("bad toml[")
    assert "Cannot read" in spindle._kimi_validate_model("kimi-code/k3", env, str(tmp_path))


def test_binary_prefers_code_installer_over_path(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    installed = tmp_path / ".kimi-code/bin/kimi"
    installed.parent.mkdir(parents=True)
    installed.write_text("binary")
    monkeypatch.setattr(spindle.shutil, "which", lambda cmd: "/old/bin/kimi")
    assert spindle._kimi_binary() == str(installed)
    installed.unlink()
    assert spindle._kimi_binary() == "/old/bin/kimi"


@pytest.mark.parametrize("version", ["1.49.0", "unrelated", "3.0.0", ""])
def test_wrong_cli_refuses_before_inference(tmp_path, version):
    binary = tmp_path / "kimi"
    binary.write_text(f"#!/bin/sh\nprintf '%s' '{version}'\n")
    binary.chmod(0o700)
    assert "not Kimi Code CLI 2.x" in spindle._kimi_binary_error(str(binary))


def test_kimi_version_cached_across_cli_processes_until_executable_changes(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys

    binary = tmp_path / "kimi"
    count = tmp_path / "probes"
    binary.write_text(f"#!/bin/sh\necho hit >> '{count}'\necho 2.7.0\n")
    binary.chmod(0o700)
    spindle_home = tmp_path / "spindle"
    monkeypatch.setattr(spindle, "SPINDLE_DIR", spindle_home / "spools")
    assert spindle._kimi_binary_error(str(binary)) is None
    env = {**os.environ, "SPINDLE_HOME": str(spindle_home), "_SPINDLE_STORE_SUPERVISOR": "1"}
    subprocess.run(
        [sys.executable, "-c", "import spindle, sys; sys.exit(spindle._kimi_binary_error(sys.argv[1]))", str(binary)],
        env=env,
        check=True,
        timeout=10,
    )
    assert count.read_text().splitlines() == ["hit"]
    # Keep the size fixed to exercise the mtime invalidation separately.
    binary.write_text(binary.read_text().replace("2.7.0", "1.9.0"))
    assert "not Kimi Code CLI 2.x" in spindle._kimi_binary_error(str(binary))
    assert count.read_text().splitlines() == ["hit", "hit"]


def test_kimi_version_timeout_reports_failed_probe(tmp_path, monkeypatch):
    import subprocess

    binary = tmp_path / "kimi"
    binary.touch()

    def timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(spindle.subprocess, "run", timeout)
    error = spindle._kimi_binary_error(str(binary))
    assert "version check timed out after 20s" in error
    assert "install" not in error


def test_kimi_restores_existing_alias_meanings():
    for alias in ("latest", "thinking", "k3.1", "k3.1-pro"):
        assert spindle.KIMI_MODEL_ALIASES[alias] == "kimi-code/k3.1-pro"
    assert spindle.KIMI_DEFAULT_MODEL == "kimi-code/k3.1-pro"
    assert spindle.KIMI_MODEL_ALIASES["code"] == "kimi-code/kimi-for-coding"


def test_registered_unknown_model_cannot_reach_permissive_provider(monkeypatch):
    monkeypatch.setattr(spindle, "_kimi_registered_models", lambda *args: {"kimi-code/invented"})
    assert "outside Spindle's verified subscription catalog" in spindle._kimi_validate_model("kimi-code/invented")


@pytest.fixture
def kimi_box_files(tmp_path):
    work = tmp_path / "work"
    state = tmp_path / "state"
    work.mkdir()
    state.mkdir()
    env = {"KIMI_CODE_HOME": str(state)}
    paths = spindle._kimi_boundary_write_paths(str(work), None, None, env)
    return work, state, env, paths


def test_kimi_mount_arguments_keep_executable_config_and_hooks_read_only(kimi_box_files):
    work, state, env, paths = kimi_box_files
    for name in ("config.toml", "mcp.json", "tui.toml", "device_id"):
        (state / name).touch()
    for name in ("bin", "hooks", "plugins", "skills", "updates", "cache"):
        (state / name).mkdir()
    binary = state / "bin/kimi"
    binary.touch()
    command = spindle._kimi_bwrap_wrap(
        [str(binary)], str(work), paths, env, bwrap_bin="/usr/bin/bwrap", state_dir=state
    )
    writes = {command[index + 1] for index, flag in enumerate(command) if flag == "--bind"}
    reads = {command[index + 1] for index, flag in enumerate(command) if flag == "--ro-bind"}
    assert writes == {
        str(work),
        *(str(state / name) for name in ("sessions", "locks", "credentials", "oauth", "logs", "session_index.jsonl")),
    }
    assert reads >= {
        str(state / name)
        for name in ("config.toml", "bin", "hooks", "plugins", "skills", "mcp.json", "tui.toml", "device_id", "updates")
    }
    assert str(state / "cache") not in reads | writes
    assert ["--tmpfs", str(state)] in [command[i : i + 2] for i in range(len(command) - 1)]


def test_kimi_refuses_overlapping_project_or_redirected_state_mount(kimi_box_files):
    work, state, env, _ = kimi_box_files
    with pytest.raises(ValueError, match="overlaps protected state"):
        spindle._kimi_boundary_write_paths(str(state.parent), None, None, env)
    (state / "oauth").rmdir()
    (state / "oauth").symlink_to(work, target_is_directory=True)
    with pytest.raises(ValueError, match="must not be a symlink"):
        spindle._kimi_boundary_write_paths(str(work), None, None, env)


@pytest.mark.ns_required
@pytest.mark.parametrize("stop", ["group signal", "owner EOF", "CLI SIGKILL"])
def test_kimi_relay_releases_only_its_box_lock(kimi_box_files, stop):
    import os
    import shutil
    import signal
    import socket
    import subprocess
    import sys
    import time

    work, state, env, paths = kimi_box_files
    bwrap = shutil.which("bwrap")
    if not bwrap:
        pytest.skip("bubblewrap is not installed")
    locks = state / "locks/sessions"
    locks.mkdir()
    interactive = locks / "interactive.lock"
    interactive.write_text(json.dumps({"hostname": socket.gethostname(), "pid": os.getpid()}))
    live_content = interactive.read_bytes()

    # Simulate Kimi's lock persistence and its native TERM handler without an
    # installed CLI or network. The pid-namespace init is the test provider.
    payload = """
import json, os, signal, socket, sys, time
from pathlib import Path
lock = Path(sys.argv[1])
def clean(*_):
    lock.unlink()
    sys.exit(143)
signal.signal(signal.SIGTERM, clean)
assert os.getpid() == 1
temporary = lock.with_suffix('.tmp')
temporary.write_text(json.dumps({'hostname': socket.gethostname(), 'pid': os.getpid()}))
os.link(temporary, lock)
if sys.argv[2] != 'CLI SIGKILL':
    temporary.unlink()
while True:
    time.sleep(0.05)
"""
    held = locks / "held.lock"
    cmd = spindle._kimi_bwrap_wrap(
        [sys.executable, "-I", "-c", payload, str(held), stop],
        str(work),
        paths,
        env,
        bwrap_bin=bwrap,
        state_dir=state,
    )
    # Closing the owner end is the EOF a Spindle owner crash produces.
    owner_control, relay_control = socket.socketpair()
    try:
        proc = subprocess.Popen(
            cmd,
            env={**os.environ, **env, "SPINDLE_PROVIDER_CONTROL_FD": str(relay_control.fileno())},
            start_new_session=True,
            pass_fds=(relay_control.fileno(),),
            stderr=subprocess.PIPE,
        )
        relay_control.close()
        try:
            deadline = time.monotonic() + 6
            while not held.exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.025)
            assert held.exists(), proc.stderr.read() if proc.poll() is not None else "no lock published"
            if stop == "group signal":
                os.killpg(proc.pid, signal.SIGTERM)
            elif stop == "owner EOF":
                owner_control.close()
            else:
                # SIGKILL the namespace init through bwrap's parent chain.
                monitor = Path(f"/proc/{proc.pid}/task/{proc.pid}/children").read_text().split()[0]
                init = Path(f"/proc/{monitor}/task/{monitor}/children").read_text().split()[0]
                os.kill(int(init), signal.SIGKILL)
            assert proc.wait(timeout=7) == (137 if stop == "CLI SIGKILL" else 143)
            if stop == "CLI SIGKILL":
                assert held.read_bytes() == b""
            else:
                assert not held.exists()
            assert interactive.read_bytes() == live_content
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            proc.stderr.close()
    finally:
        owner_control.close()
        relay_control.close()
