"""Launch policy and stream-json result handling for the official Antigravity CLI."""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from collections import Counter
from pathlib import Path

DEFAULT_MODEL = "gemini-4-hydrogen-low"
MODEL_ALIASES = {
    "hydrogen": DEFAULT_MODEL,
    "helium": "gemini-helium-low",
    "neon": "gemini-4-neon-low",
    "carbon": "gemini-4-carbon-low",
}

# Keep the operating context and local SKEIN access, while excluding provider,
# loader and CLI configuration overrides from both the server and spin callers.
_ENV_NAMES = {
    "HOME",
    "PATH",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LANGUAGE",
    "TZ",
    "TERM",
    "COLORTERM",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
}


def child_env(source: dict[str, str], home: Path) -> dict[str, str]:
    env = {key: value for key, value in source.items() if key in _ENV_NAMES or key.startswith(("LC_", "SKEIN_"))}
    env.update(HOME=str(home), AGY_CLI_DISABLE_AUTO_UPDATE="1")
    return env


def model_slug(model: str | None) -> str:
    resolved = MODEL_ALIASES.get(model, model) if model else DEFAULT_MODEL
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", resolved):
        raise ValueError("Antigravity requires a personal catalog model slug; see agy models")
    return resolved


_PERSONAL_SETTINGS = {"useG1Credits": False, "modelProvider": ""}


def argv(binary: str, model: str, tier: str, prompt: str, *, target: dict | None = None) -> list[str]:
    full = tier == "full"
    settings = {
        **_PERSONAL_SETTINGS,
        "agentMode": "" if full else "auto",
        "enableTerminalSandbox": not full,
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "permissions": {
            "allow": ["read_url(*)"] if tier == "research" else [],
            "ask": [],
            "deny": ["write_file(*)"] if tier == "readonly" or (target and target["type"] == "site") else [],
        },
    }
    directories = []
    if target and target["type"] in {"file", "dir"}:
        path = Path(target["path"])
        directories = ["--add-dir", str(path.parent if target["type"] == "file" else path)]
    mode = ["--dangerously-skip-permissions", "--sandbox=false"] if full else ["--mode", "auto", "--sandbox"]
    return [
        binary,
        "--no-server",
        "--log-file",
        "/dev/null",
        "--disable-slash-commands",
        "--output-format",
        "stream-json",
        "--model",
        model,
        "--settings",
        json.dumps(settings),
        *directories,
        *mode,
        "-p",
        prompt,
    ]


def check_interactive_provider(state: Path) -> None:
    """Reject explicit alternate billing configuration when reading the user's settings."""
    try:
        settings = json.loads((state / "settings.json").read_text())
    except FileNotFoundError:
        return
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError("Cannot validate personal Antigravity provider in settings.json") from exc
    if not isinstance(settings, dict) or settings.get("modelProvider") not in (None, "") or settings.get("gcp"):
        raise ValueError("Antigravity requires personal Google sign-in with no alternate provider in settings.json")


def _overlap(first: Path, second: Path) -> bool:
    return first.is_relative_to(second) or second.is_relative_to(first)


def _check_writable(path: Path, protected: list[Path]) -> None:
    try:
        try:
            path.lstat()
        except FileNotFoundError:
            canonical = path.parent.resolve(strict=True) / path.name
        else:
            canonical = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"Cannot resolve Antigravity writable path {path}: {exc}") from exc
    if not path.is_absolute() or canonical != path:
        raise ValueError(f"Antigravity writable path must be absolute and must not traverse symlinks: {path}")
    if path in {Path("/"), Path("/tmp"), Path("/var/tmp")} or any(_overlap(path, root) for root in protected):
        raise ValueError(f"Antigravity writable path overlaps a protected location: {path}")


def validate_target(target: dict | None) -> None:
    if target and target["type"] in {"file", "dir"}:
        _check_writable(Path(target["path"]), [Path("/dev"), Path("/proc"), Path("/run"), Path("/sys")])


def containment(
    bwrap: str,
    cwd: str,
    state: Path,
    writable: list[Path],
    protected: list[Path],
    target: dict | None,
    *,
    binary: str | None = None,
    workspace: str | None = None,
) -> tuple[list[str], list[str]]:
    """Build the strict Spindle wrapper, with an invocation-local agy data root."""
    # Refuse layouts where masking the CLI root would also change the actual cwd.
    if state.resolve() != state or Path(cwd).is_relative_to(state):
        raise ValueError(f"Antigravity CLI state overlaps the execution directory or traverses a symlink: {state}")
    protected = [
        *protected,
        state,
        Path("/dev"),
        Path("/proc"),
        Path("/run"),
        Path("/sys"),
    ]
    paths = list(dict.fromkeys(writable))
    for path in paths:
        _check_writable(path, protected)
        if not path.is_dir():
            raise ValueError(f"Antigravity writable directory is unavailable: {path}")

    if target and target["type"] in {"file", "dir"}:
        path = Path(target["path"])
        _check_writable(path, protected)
        if target["type"] == "dir":
            path.mkdir(mode=0o700, exist_ok=True)
            if not path.is_dir():
                raise ValueError(f"Antigravity research target is not a directory: {path}")
        else:
            # Bind only the named file. Creating it here keeps the enclosing
            # directory read-only even for a new report.
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(f"Antigravity research file must be a regular file with one link: {path}")
        paths.append(path)

    command = [
        bwrap,
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-ipc",
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
        "--tmpfs",
        "/run",
        "--setenv",
        "TMPDIR",
        "/tmp",
        "--tmpfs",
        str(state),
    ]
    runtime = Path("/run")
    resolver = Path("/etc/resolv.conf").resolve()
    if resolver.is_relative_to(runtime):
        if not resolver.is_file():
            raise ValueError(f"Antigravity cannot restore the resolver from {resolver}")
        command.extend(["--ro-bind", str(resolver), str(resolver)])
    # An explicit working directory or installation can live below host /tmp.
    # The rest of host /tmp stays hidden. The child also cannot open Unix sockets.
    for source in dict.fromkeys((workspace, cwd, binary)):
        if source and Path(source).is_relative_to("/tmp"):
            if source == "/tmp":
                raise ValueError("Antigravity cannot expose all of host /tmp as a workspace")
            command.extend(["--ro-bind", source, source])
    for path in paths:
        command.extend(["--bind", str(path), str(path)])
    command.extend(["--chdir", cwd, "--"])
    return command, list(map(str, paths))


def runtime_command(
    prefix: list[str],
    binary: str,
    cwd: str,
    state: Path,
    writable: list[str],
    terminal_sandbox: bool,
    command: list[str],
) -> list[str]:
    runtime = Path(__file__).resolve().with_name("antigravity_runtime.py")
    config = json.dumps([prefix, binary, cwd, str(state), writable, terminal_sandbox])
    return [sys.executable, "-I", "-B", str(runtime), "outside", config, *command]


def _probe(command: list[str], cwd: str, env: dict[str, str], label: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=10)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"Antigravity {label} probe could not run: {exc}") from exc


def startup_probe(
    binary: str,
    cwd: str,
    env: dict[str, str],
    terminal_sandbox: bool,
) -> None:
    if terminal_sandbox:
        unshare = shutil.which("unshare", path=os.defpath)
        if not unshare:
            raise ValueError("Antigravity auto mode needs the Linux unshare command for its startup probe")
        result = _probe(
            [unshare, "--user", "--map-root-user", "--mount", "--net", "--", "/bin/true"],
            cwd,
            env,
            "terminal sandbox",
        )
        if result.returncode != 0:
            raise ValueError(f"Antigravity terminal sandbox prerequisites failed: {result.stderr.strip()[:500]}")

    result = _probe(
        [
            binary,
            "--no-server",
            "--log-file",
            "/dev/null",
            "--settings",
            json.dumps(_PERSONAL_SETTINGS),
            "login",
            "--status",
        ],
        cwd,
        env,
        "personal sign-in",
    )
    # agy 1.6.1 reports "Google OAuth" for the consumer sign-in on this host.
    # Keep account identifiers out of spool errors.
    if result.returncode != 0 or not re.fullmatch(r"Signed in as [^\r\n]+ \(Google OAuth\)\.", result.stdout.strip()):
        raise ValueError(
            "Antigravity could not verify personal Google OAuth in the worker context (agy login --status)"
        )


_USAGE_FIELDS = ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens")


def _valid_usage(usage: object) -> dict[str, int]:
    if not isinstance(usage, dict):
        return {}
    return {field: usage[field] for field in _USAGE_FIELDS if type(usage.get(field)) is int and usage[field] >= 0}


_HEADLESS_DENIAL = re.compile(
    r'^jetski: no output produced — a tool required the "[^"\n]+" permission that headless mode '
    r"cannot prompt for, so it was auto-denied\.",
    re.MULTILINE,
)


def _tool_denial(event: dict) -> bool:
    step = event.get("step_update")
    if not isinstance(step, dict) or step.get("step_type") != "tool" or step.get("state") != "ERROR":
        return False
    info = step.get("tool_info")
    error = info.get("error") if isinstance(info, dict) else None
    if not isinstance(error, dict):
        return False
    message = error.get("message")
    return (
        error.get("type") == "TOOL_ERROR"
        and isinstance(message, str)
        and message.startswith(("permission check failed for ", "Permission check failed for "))
    )


def natural_result(stdout: str, stderr: str, exit_code: int | None) -> dict:
    """Classify the final agy result, preserving provider usage on failures."""
    final = {}
    init_id = None
    usage_by_step = {}
    malformed = False
    denied = bool(_HEADLESS_DENIAL.search(stderr))
    # Stream-json records are LF-delimited. str.splitlines() also treats valid
    # JSON characters U+0085/U+2028/U+2029 as record boundaries.
    for line in stdout.split("\n"):
        if not line.strip():
            continue
        if re.search(r"[\udc80-\udcff]", line):
            malformed = True
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            malformed = True
            continue
        if not isinstance(event, dict) or final:
            malformed = True
            continue
        kind = event.get("event")
        if kind == "init":
            init_id = event.get("conversation_id")
        elif kind == "step_update":
            denied |= _tool_denial(event)
            step = event.get("step_update")
            if (
                isinstance(step, dict)
                and step.get("state") == "DONE"
                and step.get("step_type") == "agent_response"
                and type(step.get("step_index")) is int
                and step["step_index"] >= 0
            ):
                usage = _valid_usage(step.get("usage"))
                if usage:
                    key = (step.get("conversation_id"), step["step_index"])
                    if isinstance(key[0], str) and key[0]:
                        usage_by_step.setdefault(key, {}).update(usage)
        elif kind == "result":
            payload = event.get("result")
            if isinstance(payload, dict) and payload:
                final = payload
            else:
                malformed = True

    final_id = final.get("conversation_id")
    session_id = final_id if isinstance(final_id, str) and final_id.strip() else init_id
    if not isinstance(session_id, str) or not session_id.strip():
        session_id = None
    totals: Counter[str] = Counter()
    for (conversation_id, _), usage in usage_by_step.items():
        if conversation_id == session_id:
            totals.update(usage)
    # The provider's final fields take precedence over the completed step totals.
    cost = {**totals, **_valid_usage(final.get("usage"))} or None
    response = final.get("response")
    response = response if isinstance(response, str) and response.strip() else None
    status = final.get("status")
    detail = final.get("error")
    if isinstance(detail, dict):
        detail = detail.get("message")
    detail = detail.strip()[:1000] if isinstance(detail, str) else ""
    denied_actions = final.get("denied_actions")
    if denied_actions is not None and not isinstance(denied_actions, list):
        malformed = True
    denied |= isinstance(denied_actions, list) and bool(denied_actions)
    error = None
    error_kind = None
    if denied:
        error = "Antigravity explicitly refused a requested tool action"
        error_kind = "permission_refused"
    elif exit_code is None:
        error = "Antigravity exit status unavailable"
    elif exit_code != 0:
        diagnostic = detail or stderr.strip()[-1000:]
        error = f"Antigravity exited with code {exit_code}" + (f": {diagnostic}" if diagnostic else "")
    elif malformed or (final and not isinstance(status, str)):
        error = "Antigravity returned a malformed stream-json result"
    elif not final:
        error = stderr.strip()[-1000:] or "Antigravity exited without a final result"
    elif status != "SUCCESS" or detail:
        error = f"Antigravity reported {status}" + (f": {detail}" if detail else "")
    elif not isinstance(final_id, str) or not final_id.strip() or (init_id and init_id != final_id):
        error = "Antigravity result lacks a consistent conversation ID"
    elif response is None:
        error = "Antigravity exited without an assistant answer"
    return {
        "status": "error" if error else "complete",
        "error": error,
        "error_kind": error_kind,
        "result": response,
        "session_id": session_id,
        "cost": cost,
    }
