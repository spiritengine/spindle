"""Antigravity tests use captured protocol shapes, fake agy, and local mounts."""

import asyncio
import fcntl
import json
import os
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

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


def usage_step(index, usage, *, state="DONE", conversation_id=SESSION):
    return {
        "event": "step_update",
        "step_update": {
            "conversation_id": conversation_id,
            "step_index": index,
            "state": state,
            "step_type": "agent_response",
            "usage": usage,
        },
    }


PARTIAL_STREAM = stream(usage_step(1, USAGE)).rsplit('{"event": "result"', 1)[0]
TRUNCATED_EVENT = b'{"event":"step_update","text":"\xe2\x82'
ENSURE_SUPERVISOR = spindle._ensure_store_supervisor_locked


def test_usage_sums_each_done_step_once_when_final_is_absent():
    stdout = stream(
        usage_step(1, USAGE),
        usage_step(1, USAGE),
        usage_step(2, {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13}),
        usage_step(2, {"total_tokens": True}),
        usage_step(3, {"total_tokens": 1}, state="RUNNING"),
        usage_step(4, {"total_tokens": 1}, conversation_id="other"),
        usage_step(5, {"input_tokens": -1}),
    ).rsplit('{"event": "result"', 1)[0]
    facts = antigravity.natural_result(stdout + '{"partial":', "", None)
    assert facts["session_id"] == SESSION
    assert facts["cost"] == {
        **USAGE,
        "input_tokens": USAGE["input_tokens"] + 10,
        "output_tokens": USAGE["output_tokens"] + 3,
        "total_tokens": USAGE["total_tokens"] + 13,
    }


def test_invalid_utf8_cannot_turn_into_a_successful_result():
    stdout = stream(usage_step(1, USAGE)).replace("worker result", "worker \udce2 result")
    facts = antigravity.natural_result(stdout, "", 0)
    assert facts["status"] == "error"
    assert facts["session_id"] == SESSION
    assert facts["cost"] == USAGE


def test_json_unicode_separators_are_not_stream_record_boundaries():
    stdout = stream().replace("worker result", "worker \u0085 \u2028 \u2029 result")
    facts = antigravity.natural_result(stdout, "", 0)
    assert facts["status"] == "complete"
    assert facts["error"] is None
    assert facts["result"] == "worker \u0085 \u2028 \u2029 result"
    assert facts["cost"] == USAGE


def test_model_alias_selects_catalog_helium_low():
    assert antigravity.model_slug("helium") == "gemini-helium-low"
    assert antigravity.model_slug("gemini-helium-xhigh") == "gemini-helium-xhigh"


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
        "    if os.environ.get('SKEIN_FIXTURE_AUTH_FAIL'):\n"
        "        sys.exit(1)\n"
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
        f"    print({PARTIAL_STREAM!r}, end='', flush=True)\n"
        "    os.write(2, b'partial log: \\xe2\\x82')\n"
        f"    os.write(1, {TRUNCATED_EVENT!r})\n"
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


@pytest.fixture
def fake_bwrap(monkeypatch):
    find = shutil.which
    monkeypatch.setattr(
        shutil, "which", lambda name, **kwargs: "/fake/bwrap" if name == "bwrap" else find(name, **kwargs)
    )


@pytest.fixture
def keyring(tmp_path, monkeypatch):
    daemon = shutil.which("dbus-daemon", path=os.defpath)
    check = subprocess.run(["/usr/bin/python3", "-c", "import dbus, gi"], capture_output=True)
    if not daemon or check.returncode:
        pytest.skip("private Secret Service fixture needs dbus-daemon and system Python dbus and gi")
    # Keep the Unix socket path within Linux's sockaddr_un length limit.
    directory = tempfile.TemporaryDirectory(prefix="agy-test-bus-", dir="/tmp")
    bus = subprocess.Popen(
        [daemon, "--session", "--nofork", "--print-address=1", f"--address=unix:path={directory.name}/bus"],
        stdout=subprocess.PIPE,
        text=True,
    )
    service = None
    try:
        assert select.select([bus.stdout], [], [], 5)[0], "D-Bus fixture did not start"
        address = bus.stdout.readline().strip()
        assert address.startswith("unix:path=")
        mock = tmp_path / "secret_service.py"
        mock.write_text(
            "import dbus, dbus.service\n"
            "from dbus.mainloop.glib import DBusGMainLoop\n"
            "from gi.repository import GLib\n"
            "DBusGMainLoop(set_as_default=True)\n"
            "bus = dbus.SessionBus()\n"
            "name = dbus.service.BusName('org.freedesktop.secrets', bus=bus)\n"
            "other = dbus.service.BusName('org.freedesktop.systemd1', bus=bus)\n"
            "path = '/org/freedesktop/secrets/collection/login'\n"
            "class Collection(dbus.service.Object):\n"
            "    @dbus.service.method('org.freedesktop.DBus.Properties', in_signature='ss', out_signature='v')\n"
            "    def Get(self, interface, prop):\n"
            "        assert (interface, prop) == ('org.freedesktop.Secret.Collection', 'Locked')\n"
            "        return dbus.Boolean(False)\n"
            "    @dbus.service.method('org.freedesktop.Secret.Collection', in_signature='a{ss}', out_signature='ao')\n"
            "    def SearchItems(self, attrs):\n"
            "        if dict(attrs) == {'username':'antigravity-unified', 'service':'gemini'}:\n"
            "            return [path + '/fixture_oauth']\n"
            "        return [path + '/other_app']\n"
            "class Service(dbus.service.Object):\n"
            "    @dbus.service.method('org.freedesktop.Secret.Service', in_signature='ao', out_signature='aoo')\n"
            "    def Unlock(self, paths):\n"
            "        raise RuntimeError('Unlock reached the host')\n"
            "class Item(dbus.service.Object):\n"
            "    @dbus.service.method('org.freedesktop.Secret.Item', in_signature='o', out_signature='s')\n"
            "    def GetSecret(self, session):\n"
            "        return self.__dbus_object_path__.rsplit('/', 1)[1]\n"
            "    @dbus.service.method('org.freedesktop.Secret.Item', in_signature='s')\n"
            "    def SetSecret(self, secret):\n"
            "        raise RuntimeError('SetSecret reached the host')\n"
            "root = Service(name, '/org/freedesktop/secrets')\n"
            "collection = Collection(name, path)\n"
            "oauth = Item(name, path + '/fixture_oauth')\n"
            "unrelated = Item(name, path + '/other_app')\n"
            "print('ready', flush=True)\n"
            "GLib.MainLoop().run()\n"
        )
        env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": address}
        service = subprocess.Popen(["/usr/bin/python3", str(mock)], env=env, stdout=subprocess.PIPE, text=True)
        assert select.select([service.stdout], [], [], 5)[0], "Secret Service fixture did not start"
        assert service.stdout.readline().strip() == "ready"
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", address)
        return_address = address.removeprefix("unix:path=").split(",")[0]
        yield address, return_address
    finally:
        if service is not None:
            service.terminate()
            service.communicate(timeout=5)
        bus.terminate()
        bus.communicate(timeout=5)
        directory.cleanup()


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
    if prompt == "timeout":
        assert spindle._get_output_path(record["id"]).read_bytes().endswith(TRUNCATED_EVENT)
        assert spindle._get_stderr_path(record["id"]).read_bytes().endswith(b"\xe2\x82")
    assert spindle._respin_sync(record["id"], "resume").startswith("Error: Antigravity respin is unavailable")
    assert spindle._respin_sync(SESSION, "resume").startswith("Error: Antigravity respin is unavailable")
    before = spindle._get_spool_path(record["id"]).read_bytes()
    assert spindle._check_and_finalize_spool(record["id"])
    assert spindle._get_spool_path(record["id"]).read_bytes() == before


async def test_drop_converges_with_truncated_utf8_without_bwrap(fake_agy):
    _, cwd, _ = fake_agy
    reply = await spindle.spin.fn(
        "timeout", working_dir=str(cwd), harness="antigravity", permission="full", timeout=20, wait=False
    )
    spool_id = reply.structured_content["result"]
    assert spool_id.startswith("antigravity-"), reply.structured_content
    path = spindle._get_output_path(spool_id)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (not path.exists() or not path.read_bytes().endswith(TRUNCATED_EVENT)):
        await asyncio.sleep(0.02)
    assert path.read_bytes().endswith(TRUNCATED_EVENT)
    assert spindle._spin_drop_sync(spool_id).startswith("Cancellation requested")
    while not spindle._check_and_finalize_spool(spool_id) and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    record = spindle._read_spool(spool_id)
    assert (record["status"], record["terminal_origin"], record["owner_episode"]["phase"]) == (
        "error",
        "accepted_drop",
        "released",
    )
    assert record["session_id"] == SESSION and record["cost"] == USAGE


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


@pytest.fixture
def pre_antigravity(tmp_path):
    source = Path(spindle.__file__).resolve().parent.parent
    revision = "829dc118d0e7d15725be55878739ba80bc7a8171"
    if (
        not shutil.which("git")
        or subprocess.run(
            ["git", "cat-file", "-e", f"{revision}^{{commit}}"],
            cwd=source,
            capture_output=True,
        ).returncode
    ):
        pytest.skip("the pre-Antigravity Git revision is unavailable in this checkout")
    old = tmp_path / "pre-antigravity"
    old.mkdir()
    archive = subprocess.check_output(["git", "archive", revision, "spindle", "spindle_supervisor.py"], cwd=source)
    subprocess.run(["tar", "-xf", "-", "-C", str(old)], input=archive, check=True)
    return old


def test_pre_antigravity_supervisor_refuses_reservation(fake_agy, pre_antigravity):
    _, cwd, _ = fake_agy
    old = pre_antigravity
    source = Path(spindle.__file__).resolve().parent.parent
    store = spindle.SPINDLE_DIR
    env = {
        **os.environ,
        "_SPINDLE_STORE_SUPERVISOR": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "SPINDLE_SUPERVISOR_IDLE_GRACE": "30",
    }
    fd = os.open(spindle._supervisor_lifetime_lock_path(), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        base_owner = subprocess.Popen(
            [sys.executable, str(old / "spindle_supervisor.py"), "--store", str(store), "--lock-fd", str(fd)],
            cwd=old,
            env={**env, "PYTHONPATH": str(old)},
            pass_fds=(fd,),
        )
    finally:
        os.close(fd)
    try:
        handshake = spindle._supervisor_record_path()
        deadline = time.monotonic() + 6
        while not handshake.exists() and base_owner.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        base = json.loads(handshake.read_text())
        assert base["pid"] == base_owner.pid
        assert spindle._ANTIGRAVITY_SUPERVISOR_CAPABILITY not in base["supervisor_capabilities"]
        launch = """
import sys
from pathlib import Path
import spindle
spindle.SPINDLE_DIR = Path(sys.argv[1])
assert spindle._supervisor_compatibility_error(spindle._read_supervisor_record(), harness="codex") is None
def unexpected(*args, **kwargs):
    raise AssertionError("launch reached provider")
spindle.antigravity.startup_probe = unexpected
spindle._start_spool_process = unexpected
result = spindle._antigravity_spin_sync("refuse", sys.argv[2], None, None, 15, None, None, permission="full")
print(result)
"""
        result = subprocess.run(
            [sys.executable, "-c", launch, str(store), str(cwd)],
            cwd=source,
            env={**env, "PYTHONPATH": str(source)},
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert "Error: active store supervisor capabilities are incompatible" in result.stdout
        assert spindle._ANTIGRAVITY_SUPERVISOR_CAPABILITY in result.stdout
        assert not list(store.glob("antigravity-*.json"))
        assert base_owner.poll() is None
    finally:
        base_owner.terminate()
        base_owner.wait(timeout=6)


@pytest.mark.parametrize("harness", ["antigravity", "codex"])
def test_fresh_launch_waits_for_old_entry_points_own_record(monkeypatch, pre_antigravity, harness):
    monkeypatch.setattr(spindle, "_ensure_store_supervisor_locked", ENSURE_SUPERVISOR)
    monkeypatch.setattr(spindle, "_supervisor_script_path", lambda: pre_antigravity / "spindle_supervisor.py")
    monkeypatch.setattr(spindle, "_reap_supervisor_handle_later", lambda *args: None)
    launch = spindle._launch_store_supervisor
    children = []

    def capture_child(fd):
        child = launch(fd)
        children.append(child)
        return child

    monkeypatch.setattr(spindle, "_launch_store_supervisor", capture_child)
    try:
        reserved, error = spindle._try_reserve_slot_and_create("fixture", reservation_metadata={"harness": harness})
        (child,) = children
        record = spindle._read_supervisor_record()
        assert record["pid"] == child.pid
        assert spindle._ANTIGRAVITY_SUPERVISOR_CAPABILITY not in record["supervisor_capabilities"]
        if harness == "codex":
            assert reserved and error is None
            assert spindle._read_spool("fixture")["status"] == "pending"
        else:
            assert not reserved and spindle._ANTIGRAVITY_SUPERVISOR_CAPABILITY in error
            assert spindle._read_spool("fixture") is None
            assert child.poll() is not None
            with spindle._supervisor_lifetime_lock_path().open("r") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        for child in children:
            child.terminate()
            child.wait(timeout=6)


@pytest.mark.parametrize("handshake", [b"", b"\xff"])
def test_fresh_launch_rejects_missing_or_invalid_child_handshake(monkeypatch, tmp_path, handshake):
    monkeypatch.setattr(spindle, "_ensure_store_supervisor_locked", ENSURE_SUPERVISOR)
    monkeypatch.setattr(spindle, "_SUPERVISOR_START_TIMEOUT", 1)
    script = tmp_path / "silent-supervisor.py"
    script.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "store = Path(sys.argv[sys.argv.index('--store') + 1])\n"
        f"data = {handshake!r}\n"
        "if data:\n"
        "    (store / '.supervisor.json').write_bytes(data)\n"
        "time.sleep(30)\n"
    )
    monkeypatch.setattr(spindle, "_supervisor_script_path", lambda: script)
    spindle._write_supervisor_record({**spindle._supervisor_identity(os.getpid()), "opaque": True})
    reserved, error = spindle._try_reserve_slot_and_create("fixture", reservation_metadata={"harness": "antigravity"})
    assert not reserved and "did not publish a valid startup record" in error
    assert spindle._read_spool("fixture") is None
    if not handshake:
        assert spindle._read_supervisor_record() == {"opaque": True}
    with spindle._supervisor_lifetime_lock_path().open("r") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_old_client_cannot_finalize_antigravity_refusal(fake_agy, pre_antigravity, monkeypatch):
    _, cwd, _ = fake_agy
    monkeypatch.setattr(spindle, "_start_spool_monitor", lambda _: None)
    check = """
import sys
import time
from pathlib import Path
import spindle

spindle.SPINDLE_DIR = Path(sys.argv[1])
print('ready', flush=True)
deadline = time.monotonic() + 10
while time.monotonic() < deadline:
    for path in spindle.SPINDLE_DIR.glob('antigravity-*.json'):
        spool = spindle._read_spool(path.stem)
        if spool['owner_episode']['phase'] == 'cleanup_proven':
            before = path.read_bytes()
            assert not spindle._check_and_finalize_spool(path.stem)
            assert path.read_bytes() == before
            print('refused', flush=True)
            while time.monotonic() < deadline:
                spindle._check_and_finalize_spool(path.stem)
                if spindle._read_spool(path.stem)['status'] == 'error':
                    sys.exit(0)
                time.sleep(0.01)
    time.sleep(0.01)
sys.exit('Antigravity refusal did not converge')
"""
    with subprocess.Popen(
        [sys.executable, "-c", check, str(spindle.SPINDLE_DIR)],
        cwd=pre_antigravity,
        env={**os.environ, "_SPINDLE_STORE_SUPERVISOR": "1", "PYTHONDONTWRITEBYTECODE": "1"},
        stdout=subprocess.PIPE,
        text=True,
    ) as old:
        try:
            assert select.select([old.stdout], [], [], 10)[0] and old.stdout.readline().strip() == "ready"
            spool_id = spindle._antigravity_spin_sync("refuse", str(cwd), None, None, 20, None, None, permission="full")
            assert spool_id.startswith("antigravity-"), spool_id
            # Let the old client reach the same publication window it used to
            # win, then run the current applicator while that client polls.
            assert select.select([old.stdout], [], [], 10)[0] and old.stdout.readline().strip() == "refused"
            deadline = time.monotonic() + 6
            while not spindle._check_and_finalize_spool(spool_id) and time.monotonic() < deadline:
                time.sleep(0.02)
            record = spindle._read_spool(spool_id)
            assert (record["status"], record["terminal_origin"], record["error_kind"]) == (
                "error",
                "natural_failure",
                "permission_refused",
            )
            assert record["owner_episode"]["phase"] == "released"
            assert old.wait(timeout=6) == 0
        finally:
            if old.poll() is None:
                old.kill()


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


def _boxed(fake_agy, keyring, target=None, grants=(), command=()):
    binary, cwd, home = fake_agy
    state = home / ".gemini" / "antigravity-cli"
    prefix, paths = antigravity.containment(
        _bwrap(), str(cwd), state, list(grants), [binary, spindle.SPINDLE_DIR], target, binary=str(binary)
    )
    wrapped = antigravity.runtime_command(prefix, str(binary), str(cwd), state, paths, True, list(command))
    return subprocess.run(
        wrapped, cwd=cwd, env=antigravity.child_env(os.environ, home), capture_output=True, text=True, timeout=20
    )


@pytest.mark.ns_required
@pytest.mark.parametrize("kind", [None, "site", "file", "dir"])
def test_readonly_and_research_mounts_enforce_writes(fake_agy, keyring, kind):
    _, cwd, home = fake_agy
    state = home / ".gemini/antigravity-cli"
    config = state / "settings.json"
    config.write_text("interactive settings")
    sample = cwd / "readme"
    sample.write_text("fixture")
    (cwd / "reports").mkdir()
    report = cwd / "reports" / ("result.txt" if kind == "file" else "new-dir")
    denied = cwd / "reports" / "sibling"
    target = {"type": kind, "path": str(report)} if kind else None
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
    probe = _boxed(fake_agy, keyring, target, command=command)
    assert probe.returncode == 0, probe.stderr
    assert not denied.exists()
    assert config.read_text() == "interactive settings"
    if kind in {"file", "dir"}:
        assert destination.read_text() == "report"
    else:
        assert not destination.exists()


@pytest.mark.ns_required
@pytest.mark.parametrize("kind", ["research-dir", "worktree", "git-objects"])
def test_real_mount_rejects_existing_hardlink_at_any_depth(fake_agy, keyring, kind):
    _, cwd, _ = fake_agy
    protected = cwd / "protected"
    protected.write_text("outside")
    grant = cwd / kind
    nested = grant / "nested"
    nested.mkdir(parents=True)
    linked = nested / "report"
    linked.hardlink_to(protected)
    target = {"type": "dir", "path": str(grant)} if kind == "research-dir" else None
    grants = [] if target else [grant]
    probe = _boxed(fake_agy, keyring, target, grants, ["/bin/true"])
    assert probe.returncode != 0
    assert "one hard link" in probe.stderr and str(linked) in probe.stderr
    assert protected.read_text() == "outside"


@pytest.mark.ns_required
def test_private_ipc_and_shared_ip_network(fake_agy, keyring):
    _, cwd, _ = fake_agy
    _, bus_path = keyring
    # A socket in the read-only workspace remains visible, so hiding the
    # usual runtime directories alone would not pass this test.
    pathname = str(cwd / "host-ipc")
    abstract = f"spindle-agy-ipc-{os.getpid()}"
    with socket.socket(socket.AF_UNIX) as filesystem, socket.socket(socket.AF_UNIX) as anonymous:
        filesystem.bind(pathname)
        filesystem.listen()
        anonymous.bind("\0" + abstract)
        anonymous.listen()
        with socket.socket() as local_network:
            local_network.bind(("127.0.0.1", 0))
            local_network.listen()
            script = """
import errno, os, socket, sys
assert not os.path.exists(sys.argv[1])
assert os.path.exists(sys.argv[2])
assert os.environ['DBUS_SESSION_BUS_ADDRESS'].startswith('nonce-tcp:host=127.0.0.1,')
assert os.environ['XDG_RUNTIME_DIR'] == '/run/spindle-agy'
try:
    socket.socket(socket.AF_UNIX)
except OSError as error:
    assert error.errno == errno.EPERM
else:
    raise AssertionError('Unix socket creation succeeded')
with socket.create_connection(('127.0.0.1', int(sys.argv[3])), timeout=2):
    pass
"""
            probe = _boxed(
                fake_agy,
                keyring,
                command=[
                    sys.executable,
                    "-I",
                    "-c",
                    script,
                    bus_path,
                    pathname,
                    str(local_network.getsockname()[1]),
                ],
            )
    assert probe.returncode == 0, probe.stderr


@pytest.mark.ns_required
def test_secret_proxy_restricts_keyring_object_and_other_bus_services(fake_agy, keyring):
    script = """
import os, subprocess
bus = os.environ["DBUS_SESSION_BUS_ADDRESS"]
def call(dest, path, method, *args):
    return subprocess.run(
        ["/usr/bin/dbus-send", "--print-reply", "--bus=" + bus, "--dest=" + dest, path, method, *args],
        capture_output=True, text=True, timeout=4,
    )
service = "org.freedesktop.secrets"
method = "org.freedesktop.Secret.Item.GetSecret"
collection = "/org/freedesktop/secrets/collection/login/"
permitted = call(service, collection + "fixture_oauth", method, "objpath:/")
assert permitted.returncode == 0 and "fixture_oauth" in permitted.stdout, permitted.stderr
blocked = call(service, collection + "other_app", method, "objpath:/")
assert blocked.returncode != 0 and "AccessDenied" in blocked.stderr, blocked.stderr
blocked = call(service, collection + "fixture_oauth", "org.freedesktop.Secret.Item.SetSecret", "string:fixture")
assert blocked.returncode != 0 and "AccessDenied" in blocked.stderr, blocked.stderr
unlock = "org.freedesktop.Secret.Service.Unlock"
root = "/org/freedesktop/secrets"
for path in (collection.rstrip("/"), collection + "fixture_oauth"):
    unlocked = call(service, root, unlock, "array:objpath:" + path)
    assert unlocked.returncode == 0 and path in unlocked.stdout, unlocked.stderr
blocked = call(service, root, unlock, "array:objpath:" + collection + "fixture_oauth," + collection + "other_app")
assert blocked.returncode != 0 and "AccessDenied" in blocked.stderr, blocked.stderr
blocked = call("org.freedesktop.DBus", "/org/freedesktop/DBus",
               "org.freedesktop.DBus.GetNameOwner", "string:org.freedesktop.systemd1")
assert blocked.returncode != 0, blocked.stdout
"""
    probe = _boxed(fake_agy, keyring, command=[sys.executable, "-I", "-c", script])
    assert probe.returncode == 0, probe.stderr


@pytest.mark.ns_required
def test_runtime_imports_from_temporary_install(fake_agy, keyring, tmp_path, monkeypatch):
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=10)
    package = next(venv.glob("lib/python*")) / "site-packages" / "spindle"
    package.mkdir(parents=True)
    for name in ("antigravity.py", "antigravity_runtime.py"):
        shutil.copy(Path(antigravity.__file__).with_name(name), package)
    monkeypatch.setattr(antigravity, "__file__", str(package / "antigravity.py"))
    monkeypatch.setattr(sys, "executable", str(venv / "bin" / "python"))
    probe = _boxed(fake_agy, keyring, command=["/bin/true"])
    assert probe.returncode == 0, probe.stderr


def _proxy_pids(address):
    pids = set()
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            argv = path.read_bytes().split(b"\0")
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if argv[0].endswith(b"/xdg-dbus-proxy") and address.encode() in argv[1:]:
            pids.add(int(path.parent.name))
    return pids


@pytest.mark.ns_required
@pytest.mark.parametrize(
    ("condition", "status", "origin"),
    [
        ("normal", "complete", "natural_success"),
        ("quota", "error", "natural_failure"),
        ("auth", "error", "natural_failure"),
        ("timeout", "timeout", "accepted_timeout"),
        ("drop", "error", "accepted_drop"),
    ],
)
async def test_contained_owner_cleans_proxy_and_keeps_partial_usage(fake_agy, keyring, condition, status, origin):
    _bwrap()
    _, cwd, _ = fake_agy
    address, _ = keyring
    prompt = "timeout" if condition == "drop" else condition
    reply = await spindle.spin.fn(
        prompt,
        working_dir=str(cwd),
        harness="antigravity",
        permission="readonly",
        timeout=4 if condition == "timeout" else 20,
        wait=False,
        env={"SKEIN_FIXTURE_AUTH_FAIL": "1"} if condition == "auth" else None,
    )
    spool_id = reply.structured_content["result"]
    assert spool_id.startswith("antigravity-"), reply.structured_content
    deadline = time.monotonic() + 14
    if condition in {"drop", "timeout"}:
        stdout = spindle.SPINDLE_DIR / f"{spool_id}.stdout"
        while time.monotonic() < deadline and (not stdout.exists() or TRUNCATED_EVENT not in stdout.read_bytes()):
            await asyncio.sleep(0.02)
        assert _proxy_pids(address), (spindle.SPINDLE_DIR / f"{spool_id}.stderr").read_bytes()
        assert TRUNCATED_EVENT in stdout.read_bytes()
        assert b'"event": "result"' not in stdout.read_bytes()
    if condition == "drop":
        await spindle.spin_drop.fn(spool_id)
    while time.monotonic() < deadline and not spindle._check_and_finalize_spool(spool_id):
        await asyncio.sleep(0.03)
    record = spindle._read_spool(spool_id)
    assert (record["status"], record["terminal_origin"]) == (status, origin), record
    assert record["owner_episode"]["phase"] == "released"
    assert not _proxy_pids(address)
    if condition == "auth":
        assert "could not verify personal Google OAuth" in record["error"]
        assert not record.get("cost")
    else:
        assert record["session_id"] == SESSION
        assert record["cost"] == USAGE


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


def test_pre_spawn_failure_keeps_readonly_retry_policy(fake_agy, fake_bwrap, monkeypatch):
    _, cwd, _ = fake_agy

    def failed_probe(*args):
        raise ValueError("fixture containment failure")

    monkeypatch.setattr(antigravity, "containment", lambda *args, **kwargs: failed_probe())
    monkeypatch.setattr(spindle, "_start_spool_process", lambda *args: pytest.fail("provider was started"))
    assert _spin(cwd, permission="readonly") == "Error: fixture containment failure"
    (record_path,) = spindle.SPINDLE_DIR.glob("antigravity-*.json")
    record = json.loads(record_path.read_text())
    assert record["permission"] == "readonly"
    assert record["status"] == "error"
    assert record["model"] == antigravity.DEFAULT_MODEL


@pytest.mark.parametrize("target", ["file:loop", "dir:loop", "file:loop/report", "dir:loop/output"])
def test_research_symlink_loop_is_rejected_before_reservation(fake_agy, fake_bwrap, monkeypatch, target):
    _, cwd, _ = fake_agy
    loop = cwd / "loop"
    loop.symlink_to(loop.name)
    monkeypatch.setattr(spindle, "_try_reserve_slot_and_create", lambda *args, **kwargs: pytest.fail("slot reserved"))
    kind, name = target.split(":")
    result = _spin(cwd, permission="research", research_target=f"{kind}:{cwd / name}")
    assert result.startswith("Error:") and str(loop) in result
    assert not list(spindle.SPINDLE_DIR.glob("antigravity-*.json"))


def test_shard_resolution_failure_settles_reserved_launch(fake_agy, fake_bwrap, monkeypatch):
    _, cwd, _ = fake_agy
    loop = cwd / "loop"
    loop.symlink_to(loop.name)
    monkeypatch.setattr(spindle, "_detect_existing_shard", lambda _: None)
    monkeypatch.setattr(spindle, "_spawn_shard", lambda *args, **kwargs: ({"worktree_path": str(loop)}, None))
    monkeypatch.setattr(spindle, "_start_spool_process", lambda *args: pytest.fail("provider was started"))
    assert _spin(cwd, permission="careful+shard").startswith("Error:")
    (path,) = spindle.SPINDLE_DIR.glob("antigravity-*.json")
    record = json.loads(path.read_text())
    assert record["status"] == "error"
    assert record["terminal_origin"] == "launcher_pre_spawn_failure"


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


def test_research_site_preamble_and_outer_mount_policy(fake_agy, fake_bwrap, monkeypatch):
    _, cwd, _ = fake_agy
    monkeypatch.setattr(spindle, "_validate_research_target", lambda target, _: spindle._parse_research_target(target))
    monkeypatch.setattr(antigravity, "startup_probe", lambda *args: None)
    launched = []
    monkeypatch.setattr(spindle, "_start_spool_process", lambda *args: launched.append(args))
    assert _spin(cwd, permission="research", research_target="site:fixture").startswith("antigravity-")
    record, command, actual_cwd, _ = launched[0]
    assert actual_cwd == str(cwd)
    assert record["filesystem_boundary"]["writable_paths"] == []
    assert json.loads(command[5])[0][0] == "/fake/bwrap"
    assert command[-2] == "-p"
    assert "skein post <type> fixture" in command[-1]
    assert "host Python" in command[-1] and "ModuleNotFoundError" in command[-1] and "ordinary review" in command[-1]


@pytest.mark.ns_required
@pytest.mark.parametrize("permission", ["careful", "full"])
async def test_shard_owner_uses_actual_worktree_and_required_wrapper(fake_agy, keyring, permission):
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
        "    assert '--mode' in args and '--dangerously-skip-permissions' not in args\n"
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
