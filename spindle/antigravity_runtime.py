"""Own the single contained agy launch, its credential proxy, and its preflight."""

from __future__ import annotations

import ctypes
import errno
import hmac
import json
import os
import re
import select
import shutil
import signal
import socket
import socketserver
import stat
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NoReturn

_SERVICE = "org.freedesktop.secrets"
_ROOT = "/org/freedesktop/secrets"
_COLLECTION = _ROOT + "/collection/login"
_OAUTH_ATTRS = "{'username': 'antigravity-unified', 'service': 'gemini'}"
_PROXY = "/run/spindle-agy/secret-service"
_NONCE = "/run/spindle-agy/nonce"


def _session_address() -> str:
    address = os.environ.get("DBUS_SESSION_BUS_ADDRESS") or f"unix:path=/run/user/{os.getuid()}/bus"
    match = re.fullmatch(r"unix:path=(/[^,;\r\n]+)(?:,guid=[0-9a-fA-F]+)?", address)
    if not match or not Path(match[1]).is_socket():
        raise ValueError("Antigravity requires a local session bus socket for its Google OAuth keyring")
    return address


def _keyring_rules(address: str) -> tuple[str, list[str]]:
    """Resolve only the OAuth item's object path, without fetching its secret."""
    gdbus = shutil.which("gdbus", path=os.defpath)
    if not gdbus:
        raise ValueError("Antigravity needs gdbus to locate the Google OAuth keyring item")

    def collection_call(method: str, *args: str) -> str:
        result = subprocess.run(
            [
                gdbus,
                "call",
                "--address",
                address,
                "--dest",
                _SERVICE,
                "--object-path",
                _COLLECTION,
                "--method",
                method,
                *args,
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode:
            raise ValueError("Antigravity could not query the Secret Service login keyring")
        return result.stdout.strip()

    if (
        collection_call("org.freedesktop.DBus.Properties.Get", "org.freedesktop.Secret.Collection", "Locked")
        != "(<false>,)"
    ):
        raise ValueError("Antigravity requires an unlocked Secret Service login keyring")
    lookup = collection_call("org.freedesktop.Secret.Collection.SearchItems", _OAUTH_ATTRS)
    item = re.fullmatch(r"\(\[objectpath '(" + _COLLECTION + r"/[a-zA-Z0-9_]+)'\],\)", lookup)
    if not item:
        raise ValueError("Antigravity requires one existing Google OAuth item in the Secret Service login keyring")
    rules = [
        f"org.freedesktop.DBus.Properties.Get@{_ROOT}",
        f"org.freedesktop.Secret.Service.OpenSession@{_ROOT}",
        f"org.freedesktop.Secret.Collection.SearchItems@{_COLLECTION}",
        f"org.freedesktop.Secret.Item.GetSecret@{item[1]}",
        f"org.freedesktop.Secret.Session.Close@{_ROOT}/session/*",
    ]
    return item[1], [f"--call={_SERVICE}={rule}" for rule in rules]


def _ready(fd: int, label: str) -> bytes:
    if not select.select([fd], [], [], 5)[0] or not (message := os.read(fd, 4096)):
        raise ValueError(f"Antigravity {label} did not become ready")
    return message


def _outside(configuration: list, command: list[str]) -> int:
    prefix, binary, cwd, state, writable, terminal_sandbox = configuration
    proxy_binary = shutil.which("xdg-dbus-proxy", path=os.defpath)
    if not proxy_binary:
        raise ValueError("Antigravity requires xdg-dbus-proxy for contained Google OAuth")
    address = _session_address()
    item, rules = _keyring_rules(address)
    runtime = Path(__file__).resolve()
    # The runtime has no venv dependencies. The venv entry point itself may
    # live in host /tmp, which disappears inside the container.
    python = str(Path(sys._base_executable).resolve())
    imports = []
    if runtime.is_relative_to("/tmp"):
        # Private /tmp hides a temporary install or checkout. Expose only the
        # trusted launcher and its startup-probe module, both read-only.
        for source in (runtime, runtime.with_name("antigravity.py")):
            imports.extend(["--ro-bind", str(source), str(source)])
    # The proxy watches a socket held solely by this process, including if
    # the owner has to kill this process without running Python's cleanup.
    with tempfile.TemporaryDirectory(prefix="spindle-agy-", dir="/tmp") as directory:
        socket_path = Path(directory) / "bus"
        local, child = socket.socketpair()
        mount_read, mount_write = os.pipe()
        with local, child, os.fdopen(mount_read, "rb") as mounted, os.fdopen(mount_write, "wb") as publish:
            proxy = subprocess.Popen(
                [proxy_binary, f"--fd={child.fileno()}", address, str(socket_path), "--filter", *rules],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                pass_fds=(child.fileno(),),
            )
            worker = None
            try:
                child.close()
                _ready(local.fileno(), "filtered Secret Service proxy")
                inside = json.dumps([binary, cwd, state, writable, terminal_sandbox, mount_write, item])
                worker = subprocess.Popen(
                    [
                        *prefix[:-1],
                        *imports,
                        "--tmpfs",
                        str(Path(_PROXY).parent),
                        "--ro-bind",
                        str(socket_path),
                        _PROXY,
                        "--unsetenv",
                        "XDG_RUNTIME_DIR",
                        "--unsetenv",
                        "DBUS_SESSION_BUS_ADDRESS",
                        "--",
                        python,
                        "-I",
                        "-S",
                        "-B",
                        str(runtime),
                        "inside",
                        inside,
                        *command,
                    ],
                    pass_fds=(mount_write,),
                )
                publish.close()
                _ready(mounted.fileno(), "private Bubblewrap runtime")
                # The namespace pins the socket inode. Remove the host path
                # before the worker can outlive the launcher's cleanup.
                socket_path.unlink()
                while True:
                    try:
                        code = worker.wait(timeout=0.2)
                        return code if code >= 0 else 128 - code
                    except subprocess.TimeoutExpired:
                        if proxy.poll() is not None:
                            raise ValueError("Antigravity filtered Secret Service proxy exited during the launch")
            finally:
                local.close()
                if worker is not None and worker.poll() is None:
                    worker.kill()
                    worker.wait()
                try:
                    proxy.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proxy.kill()
                    proxy.wait()


def _verify_mounts(cwd: str, state: str, writable: list[str]) -> None:
    def readonly(path: str) -> bool:
        return bool(os.statvfs(path).f_flag & os.ST_RDONLY)

    if cwd != os.getcwd() or not readonly("/"):
        raise ValueError("Antigravity protected root or working directory mount is invalid")
    if not any(os.path.commonpath((cwd, path)) == path for path in writable) and not readonly(cwd):
        raise ValueError("Antigravity protected working directory is writable")
    mounts = []
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        path = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), line.split()[4])
        mounts.append(Path(path))
    if not {Path("/tmp"), Path("/run"), Path(state)}.issubset(mounts):
        raise ValueError("Antigravity private runtime mounts are missing")
    for path in (state, "/tmp", "/run", *writable):
        if readonly(path) or not os.access(path, os.W_OK):
            raise ValueError(f"Antigravity write mount is unavailable: {path}")
    for grant in map(Path, writable):
        if grant not in mounts or grant.resolve(strict=True) != grant:
            raise ValueError(f"Antigravity writable bind is unavailable at its canonical path: {grant}")
        if any(mount != grant and mount.is_relative_to(grant) for mount in mounts):
            raise ValueError(f"Antigravity writable directory contains another mount: {grant}")
        _verify_grant(grant)


def _verify_grant(grant: Path) -> None:
    # A worker cannot link across bind mount boundaries (EXDEV). It must also
    # start without any existing inode that can be written via a grant and is
    # reachable through an alias outside it. Refuse all multiply linked files.
    def check(info: os.stat_result, path: Path) -> None:
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise ValueError(f"Antigravity writable file must have one hard link: {path}")
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ValueError(f"Antigravity writable grant contains a special file: {path}")

    def unreadable(error: OSError) -> NoReturn:
        raise error

    info = grant.lstat()
    check(info, grant)
    if stat.S_ISDIR(info.st_mode):
        for parent, dirs, files, fd in os.fwalk(grant, onerror=unreadable):
            for name in (*dirs, *files):
                check(os.stat(name, dir_fd=fd, follow_symlinks=False), Path(parent) / name)


class _UnlockReply:
    """Agy asks to unlock even an unlocked collection and item. Reply locally."""

    def __init__(self, item: str):
        self.paths = {_COLLECTION.encode(), item.encode()}
        self.gio = ctypes.CDLL("libgio-2.0.so.0")  # Also required by gdbus.
        ptr, size, string, uint, integer = (
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_uint,
            ctypes.c_int,
        )
        signatures = {
            "g_dbus_message_new_from_blob": (ptr, [ptr, size, integer, ptr]),
            "g_dbus_message_get_member": (string, [ptr]),
            "g_dbus_message_get_interface": (string, [ptr]),
            "g_dbus_message_get_destination": (string, [ptr]),
            "g_dbus_message_get_path": (string, [ptr]),
            "g_dbus_message_get_body": (ptr, [ptr]),
            "g_dbus_message_new_method_reply": (ptr, [ptr]),
            "g_dbus_message_set_serial": (None, [ptr, uint]),
            "g_dbus_message_set_sender": (None, [ptr, string]),
            "g_dbus_message_set_body": (None, [ptr, ptr]),
            "g_dbus_message_to_blob": (ptr, [ptr, ctypes.POINTER(size), integer, ptr]),
            "g_variant_get_type_string": (string, [ptr]),
            "g_variant_get_child_value": (ptr, [ptr, size]),
            "g_variant_get_objv": (ctypes.POINTER(string), [ptr, ctypes.POINTER(size)]),
            "g_variant_parse": (ptr, [ptr, string, ptr, ptr, ptr]),
            "g_variant_unref": (None, [ptr]),
            "g_object_unref": (None, [ptr]),
            "g_free": (None, [ptr]),
        }
        for name, (restype, argtypes) in signatures.items():
            function = getattr(self.gio, name)
            function.restype = restype
            function.argtypes = argtypes

    def for_message(self, frame: bytes) -> bytes | None:
        if frame[1] != 1 or b"Unlock\x00" not in frame:  # METHOD_CALL
            return None
        gio = self.gio
        message = gio.g_dbus_message_new_from_blob(frame, len(frame), 0, None)
        if not message:
            raise ValueError("Malformed D-Bus message")
        try:
            if (
                gio.g_dbus_message_get_destination(message) != _SERVICE.encode()
                or gio.g_dbus_message_get_path(message) != _ROOT.encode()
                or gio.g_dbus_message_get_interface(message) not in (None, b"org.freedesktop.Secret.Service")
                or gio.g_dbus_message_get_member(message) != b"Unlock"
            ):
                return None
            body = gio.g_dbus_message_get_body(message)
            if not body or gio.g_variant_get_type_string(body) != b"(ao)":
                return None
            paths = gio.g_variant_get_child_value(body, 0)
            count = ctypes.c_size_t()
            values = gio.g_variant_get_objv(paths, ctypes.byref(count))
            try:
                if not 0 < count.value <= len(self.paths) or not set(values[: count.value]) <= self.paths:
                    return None  # The upstream proxy denies this call.
                unlocked = b", ".join(b"objectpath '" + path + b"'" for path in values[: count.value])
            finally:
                gio.g_free(values)
                gio.g_variant_unref(paths)
            return self._serialize(message, b"([" + unlocked + b"], objectpath '/')")
        finally:
            gio.g_object_unref(message)

    def _serialize(self, message: int, body: bytes) -> bytes:
        gio = self.gio
        reply = gio.g_dbus_message_new_method_reply(message)
        try:
            gio.g_dbus_message_set_sender(reply, _SERVICE.encode())
            gio.g_dbus_message_set_serial(reply, 1)
            gio.g_dbus_message_set_body(reply, gio.g_variant_parse(None, body, None, None, None))
            size = ctypes.c_size_t()
            blob = gio.g_dbus_message_to_blob(reply, ctypes.byref(size), 0, None)
            if not blob:
                raise ValueError("Cannot serialize Secret Service Unlock reply")
            try:
                return ctypes.string_at(blob, size.value)
            finally:
                gio.g_free(blob)
        finally:
            gio.g_object_unref(reply)


class _SecretConnection(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        incoming = self.request
        incoming.settimeout(2)
        received = b""
        while len(received) < len(self.server.nonce):
            data = incoming.recv(len(self.server.nonce) - len(received))
            if not data:
                return
            received += data
        if not hmac.compare_digest(received, self.server.nonce):
            return
        incoming.settimeout(5)
        with socket.socket(socket.AF_UNIX) as outgoing:
            outgoing.settimeout(5)
            outgoing.connect(_PROXY)
            self.relay(incoming, outgoing)

    def relay(self, incoming: socket.socket, outgoing: socket.socket) -> None:
        buffer = bytearray()
        authenticating = True
        while ready := select.select([incoming, outgoing], [], [])[0]:
            for source in ready:
                data = source.recv(65536)
                if not data:
                    return
                if source is outgoing:
                    incoming.sendall(data)
                    continue
                buffer.extend(data)
                while authenticating and (end := buffer.find(b"\r\n")) >= 0:
                    line = bytes(buffer[:end])
                    del buffer[: end + 2]
                    outgoing.sendall(line + b"\r\n")
                    authenticating = line != b"BEGIN"
                if authenticating:
                    if len(buffer) > 4096:
                        return
                    continue
                while len(buffer) >= 16:
                    endian = {ord("l"): "<", ord("B"): ">"}.get(buffer[0])
                    if endian is None:
                        return
                    body, _, headers = struct.unpack_from(endian + "III", buffer, 4)
                    size = ((16 + headers + 7) & ~7) + body
                    if size > 1024 * 1024:
                        return
                    if len(buffer) < size:
                        break
                    frame = bytes(buffer[:size])
                    del buffer[:size]
                    reply = self.server.unlock.for_message(frame)
                    if reply is not None:
                        incoming.sendall(reply)
                    else:
                        outgoing.sendall(frame)


class _SecretBridge(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, nonce: bytes, item: str):
        self.nonce = nonce
        self.unlock = _UnlockReply(item)
        super().__init__(("127.0.0.1", 0), _SecretConnection)

    def handle_error(self, request: socket.socket, client_address: tuple) -> None:
        # A disconnected client cannot affect the next authenticated connection.
        pass


def _prctl(option: int, argument: int) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(option, argument, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "Antigravity cannot protect its temporary runtime")


def _start_bridge(item: str) -> str:
    # agy's D-Bus client supports nonce-tcp. Keep IP networking intact and
    # reach the mounted Unix socket from this trusted relay. The worker itself
    # cannot open Unix sockets, including abstract addresses on the host.
    nonce = os.urandom(16)
    Path(_NONCE).parent.chmod(0o700)
    fd = os.open(_NONCE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(nonce)
    parent = os.getpid()
    with _SecretBridge(nonce, item) as bridge:
        if os.fork() == 0:
            try:
                _prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
                if os.getppid() == parent:
                    _prctl(4, 0)  # PR_SET_DUMPABLE
                    bridge.serve_forever()
            finally:
                os._exit(0)
        return f"nonce-tcp:host=127.0.0.1,port={bridge.server_address[1]},noncefile={_NONCE}"


class _Argument(ctypes.Structure):
    _fields_ = [
        ("index", ctypes.c_uint),
        ("op", ctypes.c_int),
        ("value", ctypes.c_uint64),
        ("mask_result", ctypes.c_uint64),
    ]


def _deny_unix_ipc() -> None:
    """Filter socket creation without changing the network namespace."""
    lib = ctypes.CDLL("libseccomp.so.2", use_errno=True)
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add_array.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.POINTER(_Argument),
    ]
    context = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not context:
        raise ValueError("Antigravity could not initialize its Unix IPC filter")

    def deny(syscall: bytes, comparison: _Argument | None = None) -> None:
        number = lib.seccomp_syscall_resolve_name(syscall)
        if number == -1 or lib.seccomp_rule_add_array(
            context,
            0x00050000 | errno.EPERM,
            number,
            int(comparison is not None),
            comparison,
        ):
            raise ValueError(f"Antigravity could not add the Unix IPC rule for {syscall.decode()}")

    try:
        # The kernel consumes an int even when callers set the high bits.
        deny(b"socket", _Argument(0, 7, 0xFFFFFFFF, socket.AF_UNIX))  # SCMP_CMP_MASKED_EQ
        # Stream socket pairs keep stdin/stdout plumbing usable and cannot
        # connect or send to another address. Unix RAW is treated as DGRAM.
        for kind in (socket.SOCK_DGRAM, socket.SOCK_RAW):
            deny(b"socketpair", _Argument(1, 7, 0xF, kind))  # SCMP_CMP_MASKED_EQ
        deny(b"io_uring_setup")
        deny(b"pidfd_getfd")
        if lib.seccomp_load(context):
            raise ValueError("Antigravity could not activate its Unix IPC filter")
    finally:
        lib.seccomp_release(context)


def _inside(configuration: list, command: list[str]) -> int:
    # Only the trusted launcher and its read-only sibling are imported here.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from antigravity import startup_probe

    binary, cwd, state, writable, terminal_sandbox, mount_ready, item = configuration
    with os.fdopen(mount_ready, "wb") as ready:
        if not Path(_PROXY).is_socket():
            raise ValueError("Antigravity filtered Secret Service socket is missing")
        ready.write(b"ready")
    _verify_mounts(cwd, state, writable)
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = _start_bridge(item)
    os.environ["XDG_RUNTIME_DIR"] = str(Path(_NONCE).parent)
    _deny_unix_ipc()
    startup_probe(binary, cwd, dict(os.environ), terminal_sandbox)
    if command:
        os.execv(command[0], command)
    return 0


def _terminate(_number: int, _frame: object) -> NoReturn:
    raise SystemExit(143)


if __name__ == "__main__":
    mode, config, *argv = sys.argv[1:]
    try:
        if mode == "outside":
            signal.signal(signal.SIGTERM, _terminate)
            result = _outside(json.loads(config), argv)
        else:
            result = _inside(json.loads(config), argv)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"Antigravity runtime startup failed: {exc}")
    sys.exit(result)
