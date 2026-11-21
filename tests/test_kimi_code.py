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


@pytest.mark.parametrize(
    "error",
    [
        "Error code: 429 suspended due to insufficient balance",
        "401 authentication failed",
        "Model does-not-exist is not configured",
    ],
)
@pytest.mark.parametrize("partial", [False, True])
def test_provider_failure_with_stdout_is_error(error, partial):
    events = [VERSION]
    if partial:
        events.append({"role": "assistant", "content": "partial answer"})
    result = _natural_proposal(RECORD, stream(*events), error, 1)
    assert result["status"] == "error"
    assert error in result["error"]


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
def test_wrong_cli_refuses_before_inference(version, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(spindle.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=version))
    assert "not Kimi Code CLI 2.x" in spindle._kimi_binary_error("/old/kimi")


def test_cli_2_version_accepted(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(spindle.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="2.7.0\n"))
    assert spindle._kimi_binary_error("/new/kimi") is None


def test_registered_unknown_model_cannot_reach_permissive_provider(monkeypatch):
    monkeypatch.setattr(spindle, "_kimi_registered_models", lambda *args: {"kimi-code/invented"})
    assert "outside Spindle's verified subscription catalog" in spindle._kimi_validate_model("kimi-code/invented")
