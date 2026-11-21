"""Relay Spindle's stop to Kimi across bubblewrap's PID namespace.

Run by absolute path with Python isolated mode. Keep this helper independent of
the Spindle server and of packages or scripts from the spool's working directory.
"""

import contextlib
import ctypes
import json
import os
import select
import signal
import socket
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

# Leave time for reaping and lock retirement before the owner's 5s escalation.
STOP_GRACE = 3.0
CONTAINMENT_GRACE = STOP_GRACE + 1.5


def is_relay_command(command: list[str]) -> bool:
    """Recognize only the packaged relay for the owner's bounded crash grace."""
    return command[:3] == [sys.executable, "-I", str(Path(__file__).resolve())]


def _retire_locks(state: Path, hostname: str) -> None:
    """Make any lock left by a hard-killed box reclaimable by Kimi itself.

    Kimi publishes a new inode via link(2) when it takes a lock. Modify only
    our dead box's already-open inode. Unlinking by name after a token check
    could delete an interactive client's new lock after a concurrent takeover.
    An empty holder is treated as stale by Kimi's native claim/reclaim code.
    If death interrupted lock publication, the temporary hard link to this
    same inode also becomes inert.
    """
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        locks_fd = os.open(state / "locks", directory_flags)
    except FileNotFoundError:
        return
    with contextlib.ExitStack() as stack:
        stack.callback(os.close, locks_fd)
        try:
            session_fd = os.open("sessions", directory_flags, dir_fd=locks_fd)
        except FileNotFoundError:
            return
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
                    if isinstance(holder, dict) and holder.get("hostname") == hostname and holder.get("pid") == 1:
                        os.ftruncate(fd, 0)
                finally:
                    os.close(fd)
            except (OSError, ValueError) as exc:
                if not isinstance(exc, (FileNotFoundError, ValueError)):
                    print(f"Kimi box: could not inspect/retire {name}: {exc}", file=sys.stderr)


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
    hostname = f"spindle-kimi-{uuid.uuid4().hex}"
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

        info_read, info_write = os.pipe()
        gate_read, gate_write = os.pipe()
        for fd in (info_read, gate_write):
            stack.callback(os.close, fd)
        wrapper, *options = command
        argument_start = options.index("--")
        setup, payload = options[:argument_start], options[argument_start + 1 :]
        inherited_fds = [info_write, gate_read]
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
                    "--block-fd",
                    str(gate_read),
                    *setup,
                    "--",
                    *payload,
                ],
                start_new_session=True,
                pass_fds=tuple(inherited_fds),
            )
        finally:
            for fd in inherited_fds:
                os.close(fd)

        pidfd = None
        try:
            with os.fdopen(info_read, "rb", closefd=False) as info:
                data = info.read(4096)
            if data:
                # bwrap keeps its child behind the setup gate until we hold
                # a pidfd. The fd always refers to this box, even after exit.
                pidfd = os.pidfd_open(json.loads(data)["child-pid"])
                stack.callback(os.close, pidfd)
                with contextlib.suppress(BrokenPipeError):
                    os.write(gate_write, b"x")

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
                _retire_locks(state, hostname)


if __name__ == "__main__":
    try:
        sys.exit(_run(Path(sys.argv[1]), sys.argv[2:]))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Kimi box: {error}")
