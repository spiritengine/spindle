"""Relay Spindle's stop to Kimi across bubblewrap's PID namespace.

Run by absolute path with Python isolated mode. Keep this helper independent of
the Spindle server and of packages or scripts from the spool's working directory.
"""

import contextlib
import ctypes
import json
import os
import re
import select
import signal
import socket
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path

# Leave time for reaping and lock retirement before the owner's 5s escalation.
STOP_GRACE = 3.0
CONTAINMENT_GRACE = STOP_GRACE + 1.5


def is_relay_command(command: list[str]) -> bool:
    """Recognize only the packaged relay for the owner's bounded crash grace."""
    return command[:3] == [sys.executable, "-I", str(Path(__file__).resolve())]


RELAY_HOSTNAME = re.compile(r"spindle-kimi-v1-[0-9a-f]{32}")
LEGACY_HOSTNAME = re.compile(r"spindle-kimi-[0-9a-f]{32}")


def _process_stat(pid: int) -> tuple[str, str]:
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return fields[0], fields[19]  # state and start time in boot-relative ticks


def _relay_scope() -> dict:
    try:
        machine = Path("/etc/machine-id").read_text().strip()
    except OSError:
        machine = ""
    return {
        "machine": machine,
        "boot": str(uuid.UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip())),
        "pid_namespace": os.readlink("/proc/self/ns/pid"),
    }


def _process_is_gone(identity: object) -> bool:
    if not isinstance(identity, dict):
        return False
    pid, start = identity.get("pid"), identity.get("start")
    if type(pid) is not int or pid <= 0 or not isinstance(start, str) or not start.isascii() or not start.isdigit():
        return False
    try:
        state, observed_start = _process_stat(pid)
    except FileNotFoundError:
        return True
    except (OSError, IndexError, ValueError):
        return False
    return observed_start != start or state in {"Z", "X"}


def _relay_is_gone(record: object, scope: dict) -> bool:
    if not isinstance(record, dict) or record.get("machine") != scope["machine"]:
        return False
    try:
        boot = str(uuid.UUID(record["boot"]))
    except (KeyError, TypeError, AttributeError, ValueError):
        return False
    if boot != scope["boot"]:
        return bool(scope["machine"])
    if record.get("pid_namespace") != scope["pid_namespace"]:
        return False
    # A box can still be exiting via --die-with-parent after its relay dies.
    return _process_is_gone(record.get("relay")) and _process_is_gone(record.get("box"))


def _legacy_sweep_allowed() -> bool:
    """Old UUID-only hostnames can be attributed only with a host process view."""
    # Linux reserves this proc namespace inode for the initial PID namespace.
    # A child namespace cannot establish that no legacy relay is visible.
    try:
        if os.readlink("/proc/self/ns/pid") != "pid:[4026531836]":
            return False
        for process in Path("/proc").iterdir():
            if not process.name.isdecimal() or int(process.name) == os.getpid():
                continue
            try:
                args = (process / "cmdline").read_bytes().split(b"\0")
                if (
                    any(arg.endswith(b"/kimi_box.py") for arg in args[:3])
                    or any(arg.startswith(b"spindle-kimi-") for arg in args)
                    or (args and Path(os.fsdecode(args[0])).name in {"kimi", "kimi-code"})
                ):
                    # Keep all UUID-only locks while a legacy relay could still
                    # own one, including a CLI whose monitor is exiting.
                    return False
            except FileNotFoundError:
                continue
            except OSError:
                return False
    except OSError:
        return False
    return True


def _retire_locks(state: Path, should_retire: Callable[[str], bool]) -> bool:
    """Make matching dead locks reclaimable by Kimi itself.

    Kimi publishes new lock inodes via link(2). Modify only the already-open
    inode, since unlinking by name after a check could remove a concurrent
    interactive client's new lock. An empty holder is stale to Kimi.
    """
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        locks_fd = os.open(state / "locks", directory_flags)
    except FileNotFoundError:
        return True
    complete = True
    with contextlib.ExitStack() as stack:
        stack.callback(os.close, locks_fd)
        try:
            session_fd = os.open("sessions", directory_flags, dir_fd=locks_fd)
        except FileNotFoundError:
            return True
        stack.callback(os.close, session_fd)
        for name in os.listdir(session_fd):
            if not name.endswith((".lock", ".lock.reclaim")):
                continue
            try:
                fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=session_fd)
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
                        continue
                    holder = json.loads(os.read(fd, 4096))
                    if isinstance(holder, dict) and holder.get("pid") == 1:
                        hostname = holder.get("hostname")
                        if isinstance(hostname, str) and should_retire(hostname):
                            os.ftruncate(fd, 0)
                finally:
                    os.close(fd)
            except (FileNotFoundError, ValueError, RecursionError):
                continue
            except OSError as exc:
                complete = False
                print(f"Kimi box: could not inspect/retire {name}: {exc}", file=sys.stderr)
    return complete


def _recover_stale_locks(state: Path, registry: Path, scope: dict) -> None:
    stale = {}
    for record_path in registry.glob("*.json"):
        hostname = record_path.stem
        if not RELAY_HOSTNAME.fullmatch(hostname):
            continue
        try:
            fd = os.open(record_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as record_file:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    continue
                record = json.loads(record_file.read(4096))
        except (OSError, ValueError, RecursionError):
            continue
        if _relay_is_gone(record, scope):
            stale[hostname] = record_path

    def should_retire(hostname: str) -> bool:
        # Inspect the process table after reading the legacy holder from its
        # open inode. A previously checked lock could have been replaced.
        return hostname in stale or bool(LEGACY_HOSTNAME.fullmatch(hostname) and _legacy_sweep_allowed())

    if _retire_locks(state, should_retire):
        for record_path in stale.values():
            record_path.unlink(missing_ok=True)


def _publish_relay(registration: Path, scope: dict, box_pid: int) -> None:
    relay_pid = os.getpid()
    record = {
        **scope,
        "relay": {"pid": relay_pid, "start": _process_stat(relay_pid)[1]},
        "box": {"pid": box_pid, "start": _process_stat(box_pid)[1]},
    }
    fd = os.open(registration, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(record, stream)
        stream.flush()
        os.fsync(stream.fileno())
    for directory in (registration.parent, registration.parent.parent):
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)


def _signal(pidfd: int, sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError):
        signal.pidfd_send_signal(pidfd, sig)


def _run(state: Path, command: list[str]) -> int:
    stopping = False

    def stop(_signum=None, _frame=None):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    hostname = f"spindle-kimi-v1-{uuid.uuid4().hex}"
    with contextlib.ExitStack() as stack:
        owner_fd = os.environ.pop("SPINDLE_PROVIDER_CONTROL_FD", None)
        control = stack.enter_context(socket.socket(fileno=int(owner_fd))) if owner_fd is not None else None
        if control is not None:
            # This helper inherits the owner's SIGKILL parent-death setting.
            # Switch to EOF on the existing private owner socket so owner
            # death still stops the box, but leaves time for Kimi to unlock.
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.prctl(1, 0, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
                raise OSError(ctypes.get_errno(), "cannot clear Kimi relay parent-death signal")

        scope = _relay_scope()
        # The relay records identity outside the sandbox's six writable paths.
        registry = state / ".spindle-relays"
        registry.mkdir(mode=0o700, exist_ok=True)
        if registry.is_symlink():
            raise ValueError(f"Kimi relay registry must not be a symlink: {registry}")
        _recover_stale_locks(state, registry, scope)
        registration = registry / f"{hostname}.json"

        info_read, info_write = os.pipe()
        gate_read, gate_write = os.pipe()
        for fd in (info_read, gate_write):
            stack.callback(os.close, fd)
        wrapper, *options = command
        argument_start = options.index("--")
        setup, payload = options[:argument_start], options[argument_start + 1 :]
        inherited_fds = [info_write]
        try:
            # Kimi replaces projects.json atomically even on normal startup.
            # Seed the private state root with the catalog, keeping host projects
            # and its lock untouched. This file contains workspace metadata only.
            projects = state / "projects.json"
            if projects.is_file():
                projects_fd = os.open(projects, os.O_RDONLY | os.O_NOFOLLOW)
                inherited_fds.append(projects_fd)
                setup.extend(["--file", str(projects_fd), str(projects)])
            box = subprocess.Popen(
                [
                    wrapper,
                    "--as-pid-1",
                    "--hostname",
                    hostname,
                    "--info-fd",
                    str(info_write),
                    *setup,
                    "--",
                    "/bin/sh",
                    "-c",
                    'IFS= read -r ready && [ "$ready" = ready ] || exit 125; exec "$@" </dev/null',
                    "spindle-kimi-gate",
                    *payload,
                ],
                stdin=gate_read,
                start_new_session=True,
                pass_fds=tuple(inherited_fds),
            )
        finally:
            os.close(gate_read)
            for fd in inherited_fds:
                os.close(fd)

        pidfd = None
        try:
            with os.fdopen(info_read, "rb", closefd=False) as info:
                data = info.read(4096)
            if data:
                # The PID 1 gate execs Kimi only after an explicit release.
                # EOF on relay death cannot let an unregistered box run.
                box_pid = json.loads(data)["child-pid"]
                pidfd = os.pidfd_open(box_pid)
                stack.callback(os.close, pidfd)
                # Record both identities durably before Kimi can take a lock.
                _publish_relay(registration, scope, box_pid)
                with contextlib.suppress(BrokenPipeError):
                    os.write(gate_write, b"ready\n")

            deadline = None
            while box.poll() is None:
                if stopping and deadline is None:
                    if pidfd is None:
                        box.kill()
                    else:
                        _signal(pidfd, signal.SIGTERM)
                    deadline = time.monotonic() + STOP_GRACE
                if deadline is not None and time.monotonic() >= deadline:
                    if pidfd is not None:
                        _signal(pidfd, signal.SIGKILL)
                    box.wait(timeout=1)
                    break
                fds = [item for item in (control, pidfd) if item is not None]
                ready, _, _ = select.select(fds, [], [], 0.05)
                if control in ready:
                    # Both an explicit cancel and owner EOF mean stop. The
                    # owner observes our exit after Kimi and the box are gone.
                    data = control.recv(4096)
                    if data:
                        with contextlib.suppress(OSError):
                            control.sendall(b'{"type":"ack"}\n')
                    stop()
                    control.close()
                    control = None
                if pidfd in ready:
                    box.wait(timeout=1)
            return box.returncode if box.returncode >= 0 else 128 - box.returncode
        finally:
            if box.poll() is None:
                if pidfd is not None:
                    _signal(pidfd, signal.SIGKILL)
                else:
                    box.kill()
                box.wait()
            if pidfd is not None:
                # If the bwrap monitor died separately, its child may still
                # be exiting via --die-with-parent. Confirm exit before touching
                # files. A normal CLI shutdown already removed its locks.
                if not select.select([pidfd], [], [], 0)[0]:
                    _signal(pidfd, signal.SIGKILL)
                    select.select([pidfd], [], [])
                if _retire_locks(state, lambda holder: holder == hostname):
                    registration.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        sys.exit(_run(Path(sys.argv[1]), sys.argv[2:]))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Kimi box: {error}")
